/**
 * Zero-dependency browser historical backtest kernel & monthly shard stitcher.
 * Engineered for 100% bit-for-bit numerical parity with src/ashare/backtest/engine.py & pack.py.
 */

import {
  BENCHMARK_CODES,
  DEFAULT_ACCOUNT_CFG,
  buildEffectiveAccountCfg,
  calcBuyFee,
  calcLimitPrices,
  calcMinEconomicAmount,
  calcSellFee,
  calcSingleOrderSize,
  calcTradeLevels,
  computeCorporateActionAdjustment,
  roundHalfUp,
  roundtripFeePct,
  validateCapitalInput,
} from "./engine.js";

const DEFAULT_BENCHMARK_NAMES = Object.freeze({
  "000001": "上证指数",
  "000300": "沪深300",
  "399001": "深证成指",
  "399006": "创业板指",
  "000688": "科创50",
});

const PRESET_DAYS = Object.freeze({
  "1m": 30,
  "3m": 90,
  "6m": 180,
  "1y": 365,
});

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

function subtractUtcCalendarDays(ymd, daysDelta) {
  const [y, m, d] = String(ymd).split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d - daysDelta));
  const yy = dt.getUTCFullYear();
  const mm = String(dt.getUTCMonth() + 1).padStart(2, "0");
  const dd = String(dt.getUTCDate()).padStart(2, "0");
  return `${yy}-${mm}-${dd}`;
}

export function getIndexDateBounds(index) {
  if (!index || typeof index !== "object") {
    return { minDate: "", maxDate: "", totalDays: 0, updatedAtBj: "", months: [] };
  }
  const tds = Array.isArray(index.trading_days) ? index.trading_days : [];
  return {
    minDate: String(index.start_date || tds[0] || ""),
    maxDate: String(index.end_date || tds[tds.length - 1] || ""),
    totalDays: tds.length,
    updatedAtBj: String(index.updated_at_bj || ""),
    months: Array.isArray(index.months) ? index.months : [],
  };
}

export function resolveBacktestDateRange(index, { startDate = "", endDate = "", preset = "3m" } = {}) {
  const bounds = getIndexDateBounds(index);
  const tds = Array.isArray(index?.trading_days) ? index.trading_days : [];
  if (!bounds.minDate || !bounds.maxDate || tds.length < 2) {
    return {
      ok: false,
      startDate: "",
      endDate: "",
      tradingDaysCount: 0,
      requiredMonths: [],
      error: "历史回测数据包尚未就绪",
    };
  }

  let reqStart = "";
  let reqEnd = "";
  const isCustom = preset === "custom" || !Object.prototype.hasOwnProperty.call(PRESET_DAYS, preset);

  if (!isCustom) {
    const spanDays = PRESET_DAYS[preset];
    reqEnd = bounds.maxDate;
    const rawStart = subtractUtcCalendarDays(reqEnd, spanDays);
    reqStart = rawStart < bounds.minDate ? bounds.minDate : rawStart;
  } else {
    reqStart = String(startDate || "").trim();
    reqEnd = String(endDate || "").trim();
    if (!DATE_RE.test(reqStart) || !DATE_RE.test(reqEnd)) {
      return {
        ok: false,
        startDate: reqStart,
        endDate: reqEnd,
        tradingDaysCount: 0,
        requiredMonths: [],
        error: "请选择完整的开始日期与结束日期",
      };
    }
    if (reqStart > reqEnd) {
      return {
        ok: false,
        startDate: reqStart,
        endDate: reqEnd,
        tradingDaysCount: 0,
        requiredMonths: [],
        error: "开始日期不能晚于结束日期",
      };
    }
    if (reqStart < bounds.minDate || reqEnd > bounds.maxDate) {
      return {
        ok: false,
        startDate: reqStart,
        endDate: reqEnd,
        tradingDaysCount: 0,
        requiredMonths: [],
        error: `日期超出历史样本区间 ${bounds.minDate} 至 ${bounds.maxDate}`,
      };
    }
  }

  const inRange = tds.filter(d => d >= reqStart && d <= reqEnd);
  if (inRange.length < 2) {
    return {
      ok: false,
      startDate: reqStart,
      endDate: reqEnd,
      tradingDaysCount: inRange.length,
      requiredMonths: [],
      error: "所选区间内有效交易日不足 2 天，请放宽日期范围",
    };
  }

  const effStart = inRange[0];
  const effEnd = inRange[inRange.length - 1];
  const requiredMonths = (bounds.months || [])
    .filter(m => String(m.end_date || "") >= effStart && String(m.start_date || "") <= effEnd)
    .map(m => String(m.ym));

  return {
    ok: true,
    startDate: effStart,
    endDate: effEnd,
    tradingDaysCount: inRange.length,
    requiredMonths,
    error: "",
  };
}

export function mergeBacktestShards(index, shardsInput) {
  const shards = Array.isArray(shardsInput)
    ? [...shardsInput].sort((a, b) => String(a?.ym || "").localeCompare(String(b?.ym || "")))
    : Object.keys(shardsInput || {})
        .sort()
        .map(k => shardsInput[k]);

  if (shards.length === 0) {
    throw new Error("待合并的月度分片列表不能为空");
  }

  const idxMonths = Array.isArray(index?.months) ? index.months.map(m => String(m.ym)) : [];
  const shardYms = shards.map(s => String(s?.ym || ""));
  if (idxMonths.length > 0) {
    const positions = shardYms.map(ym => idxMonths.indexOf(ym));
    if (positions.some(p => p < 0)) {
      throw new Error(`分片月份不在索引列表中: ${shardYms.join(",")}`);
    }
    const minP = Math.min(...positions);
    const maxP = Math.max(...positions);
    const expected = idxMonths.slice(minP, maxP + 1);
    if (expected.length !== shardYms.length || expected.some((ym, i) => ym !== shardYms[i])) {
      throw new Error(`月度分片不连续: 期望 ${expected.join(",")}, 实际 ${shardYms.join(",")}`);
    }
  }

  const days = [];
  const sentiment = [];
  const benchmarks = {};
  const stocks = {};
  const daily_candidates = [];
  const bars = {};
  const dividends = {};

  let dayOffset = 0;
  for (const sh of shards) {
    const shDays = Array.isArray(sh.days) ? sh.days : [];
    for (const d of shDays) days.push(d);
    for (const s of sh.sentiment || []) sentiment.push(Number(s));
    for (const c of sh.daily_candidates || []) daily_candidates.push(c);

    for (const [bc, vals] of Object.entries(sh.benchmarks || {})) {
      if (!benchmarks[bc]) benchmarks[bc] = [];
      for (const v of vals || []) benchmarks[bc].push(Number(v));
    }

    for (const [code, name] of Object.entries(sh.stocks || {})) {
      if (name || !(code in stocks)) {
        stocks[code] = String(name || code);
      }
    }

    for (const [code, blist] of Object.entries(sh.bars || {})) {
      if (!bars[code]) bars[code] = [];
      for (const b of blist || []) {
        bars[code].push([Number(b[0]) + dayOffset, b[1], b[2], b[3], b[4], b[5], b[6], b[7]]);
      }
    }

    for (const [code, dlist] of Object.entries(sh.dividends || {})) {
      if (!dividends[code]) dividends[code] = [];
      for (const dv of dlist || []) {
        dividends[code].push([Number(dv[0]) + dayOffset, dv[1], dv[2]]);
      }
    }

    dayOffset += shDays.length;
  }

  return {
    schema_version: Number(index?.schema_version || 1),
    start_date: days[0] || "",
    end_date: days[days.length - 1] || "",
    score_benchmark: String(index?.score_benchmark || "000001"),
    max_hold_trading_days: Number(index?.max_hold_trading_days ?? 10),
    strategy: { ...(index?.strategy || {}) },
    days,
    sentiment,
    benchmarks,
    stocks,
    daily_candidates,
    bars,
    dividends,
  };
}

export function runBacktestFromPack(
  pack,
  {
    startDate = "",
    endDate = "",
    initialCapital,
    benchmarkCode = "000001",
    benchmarkNames = DEFAULT_BENCHMARK_NAMES,
    entryMode = "close_t",
    userSettings = {},
    accountDefaults = DEFAULT_ACCOUNT_CFG,
    maxHoldTradingDays = null,
  } = {}
) {
  const fail = error => ({ ok: false, error, summary: null, navHistory: [], trades: [] });

  if (!pack || !Array.isArray(pack.days) || pack.days.length === 0) {
    return fail("回测数据包为空");
  }
  if (entryMode !== "close_t" && entryMode !== "open_t1") {
    return fail(`不支持的入场方式: ${entryMode}`);
  }

  const capCheck = validateCapitalInput(initialCapital);
  if (!capCheck.ok) {
    return fail(capCheck.error);
  }
  const initCap = capCheck.value;

  const rawRate = userSettings.commissionRate;
  if (rawRate !== undefined && rawRate !== null && (!Number.isFinite(Number(rawRate)) || Number(rawRate) < 0 || Number(rawRate) > 0.003 + 1e-9)) {
    return fail("佣金率须在 0 到 0.003 之间");
  }

  const packMaxHold = Number(pack.max_hold_trading_days ?? 10);
  const effMaxHold = maxHoldTradingDays === null || maxHoldTradingDays === undefined ? packMaxHold : Number(maxHoldTradingDays);
  if (!Number.isInteger(effMaxHold) || effMaxHold <= 0 || effMaxHold > packMaxHold) {
    return fail(`持仓天数上限须在 1 到 ${packMaxHold} 之间`);
  }

  const days = pack.days;
  const effStart = String(startDate || "").trim() || days[0];
  const effEnd = String(endDate || "").trim() || days[days.length - 1];
  const simIndices = [];
  for (let i = 0; i < days.length; i += 1) {
    if (days[i] >= effStart && days[i] <= effEnd) {
      simIndices.push(i);
    }
  }
  if (simIndices.length === 0) {
    return fail(`回测区间 ${effStart} 至 ${effEnd} 内无交易日`);
  }

  const cfg = buildEffectiveAccountCfg(userSettings, accountDefaults);
  const feesCfg = cfg.fees;
  const slip = Number(feesCfg.slippage_one_way_pct ?? 0.0010);
  const fMax = Number(feesCfg.max_roundtrip_fee_pct ?? 0.0040);
  const maxPositions = Number(cfg.max_positions ?? 2);
  const maxDdPct = Number((cfg.risk || {}).max_drawdown_pause_pct ?? 0.15);
  const packStrategy = pack.strategy || {};
  const stChangeDate = String(packStrategy.st_limit_change_date || (cfg.rules || {}).st_limit_change_date || "2026-07-06");
  const aMin = calcMinEconomicAmount(feesCfg);

  const sentiments = pack.sentiment || [];
  const benchmarks = pack.benchmarks || {};
  const stocksMap = pack.stocks || {};
  const dailyCandsAll = pack.daily_candidates || [];

  // Pre-index bars & dividends by (code -> Map<dayIdx, row>)
  const barsIdx = new Map();
  for (const [code, blist] of Object.entries(pack.bars || {})) {
    const m = new Map();
    for (const b of blist || []) {
      m.set(Number(b[0]), b);
    }
    barsIdx.set(code, m);
  }

  const divsIdx = new Map();
  for (const [code, dlist] of Object.entries(pack.dividends || {})) {
    const m = new Map();
    for (const dv of dlist || []) {
      m.set(Number(dv[0]), dv);
    }
    divsIdx.set(code, m);
  }

  const state = {
    cash: roundHalfUp(initCap, 2),
    totalSharesUnits: roundHalfUp(initCap, 2),
    unitNavExact: 1.0,
    peakUnitNavExact: 1.0,
    buyPaused: false,
    positions: [],
  };
  let pendingT1Buys = [];
  const trades = [];
  const navHistory = [];
  let totalFeesPaid = 0.0;

  const benchBases = {};
  for (const bc of BENCHMARK_CODES) benchBases[bc] = 0.0;

  const stockName = c => String(stocksMap[c] || c);

  const recordSell = (pos, td, rawSellPx, ld, lu, triggerSrc, sellReason) => {
    const code = pos.code;
    const sellable = pos.sellable_shares;
    let execPx = roundHalfUp(rawSellPx * (1.0 - slip), 2);
    if (ld > 0) execPx = Math.max(execPx, ld);
    if (lu > 0) execPx = Math.min(execPx, lu);
    const gross = roundHalfUp(sellable * execPx, 2);
    const f = calcSellFee(gross, feesCfg);
    const netAmt = roundHalfUp(gross - f.total, 2);
    const pnl = roundHalfUp(netAmt - pos.avg_cost * sellable, 2);
    state.cash = roundHalfUp(state.cash + netAmt, 2);
    totalFeesPaid = roundHalfUp(totalFeesPaid + f.total, 2);
    trades.push({
      trade_id: `${td}:SELL:${code}`,
      trade_date: td,
      side: "SELL",
      code,
      name: stockName(code),
      shares: sellable,
      exec_price: execPx,
      gross_amount: gross,
      fee_total: f.total,
      net_amount: netAmt,
      realized_pnl: pnl,
      trigger_source: triggerSrc,
      reason: sellReason,
    });
  };

  for (const dayIdx of simIndices) {
    const td = days[dayIdx];
    const sentimentScore = dayIdx < sentiments.length ? Number(sentiments[dayIdx]) : 50.0;

    for (const bc of BENCHMARK_CODES) {
      const arr = benchmarks[bc] || [];
      const bCl = dayIdx < arr.length ? Number(arr[dayIdx]) : 0.0;
      if (benchBases[bc] <= 0 && bCl > 0) {
        benchBases[bc] = bCl;
      }
    }

    // =========================================================================
    // PHASE A (09:30 OPEN)
    // =========================================================================
    // A1. T+1 unlock & hold_days increment
    for (const pos of state.positions) {
      if (pos.buy_date < td) {
        pos.sellable_shares = pos.shares;
        pos.hold_days += 1;
      }
    }

    // A2. Corporate actions (all holdings, including suspended days with explicit dividend event)
    for (const pos of state.positions) {
      const code = pos.code;
      if (pos.last_ex_div_date === td) continue;
      const bar = barsIdx.get(code)?.get(dayIdx);
      if (!bar) {
        return fail(`回测数据包缺失持仓股行情: ${code} @ ${td}`);
      }
      const pc = Number(bar[5]);
      const dv = divsIdx.get(code)?.get(dayIdx);
      const divEv = dv ? { cash_div_per_share: Number(dv[1]), stock_div_per_share: Number(dv[2]) } : null;
      const adj = computeCorporateActionAdjustment({
        shares: pos.shares,
        avgCost: pos.avg_cost,
        lastClose: pos.last_close,
        prevClose: pc,
        stopLoss: pos.stop_loss,
        takeProfit: pos.take_profit,
        divEvent: divEv,
      });
      if (adj) {
        state.cash = roundHalfUp(state.cash + adj.cashDivTotal, 2);
        pos.shares = adj.newShares;
        if (pos.buy_date < td) pos.sellable_shares = adj.newShares;
        pos.avg_cost = adj.newAvgCost;
        pos.stop_loss = adj.newStopLoss;
        pos.take_profit = adj.newTakeProfit;
        pos.last_close = adj.newLastClose;
        pos.last_ex_div_date = td;
        const reasonTxt = adj.isGapFallback
          ? "除权缺口兜底调整"
          : `除权调整 派${adj.cashPerShare.toFixed(4)}元/股 送转${adj.stockPerShare.toFixed(4)}股/股`;
        trades.push({
          trade_id: `${td}:DIVIDEND:${code}`,
          trade_date: td,
          side: "DIVIDEND",
          code,
          name: stockName(code),
          shares: adj.deltaShares,
          exec_price: adj.newLastClose,
          gross_amount: adj.cashDivTotal,
          fee_total: 0.0,
          net_amount: adj.cashDivTotal,
          realized_pnl: 0.0,
          trigger_source: "dividend",
          reason: reasonTxt,
        });
      }
    }

    // A3. Open-only exits
    const afterOpenPositions = [];
    for (const pos of state.positions) {
      const code = pos.code;
      const bar = barsIdx.get(code)?.get(dayIdx);
      if (!bar) {
        return fail(`回测数据包缺失持仓股行情: ${code} @ ${td}`);
      }
      const flags = Number(bar[7]);
      if (!(flags & 1)) {
        afterOpenPositions.push(pos);
        continue;
      }

      const openP = Number(bar[1]);
      const highP = Number(bar[2]);
      const pc = Number(bar[5]) || pos.last_close;
      const isStPos = Boolean(flags & 2);
      const { limitDown: ld, limitUp: lu } = calcLimitPrices(pc, code, isStPos, td, stChangeDate);
      const oneWordLd = ld > 0 && highP <= ld + 1e-6;

      let soldAtOpen = false;
      if (pos.sellable_shares > 0) {
        if (oneWordLd) {
          if (pos.pending_sell_rollover || openP <= pos.stop_loss) {
            pos.pending_sell_rollover = true;
            pos.rollover_reason = pos.rollover_reason || "一字跌停卖不出顺延";
          }
        } else if (pos.pending_sell_rollover) {
          recordSell(pos, td, openP, ld, lu, "rollover_sell", pos.rollover_reason || "跌停顺延开盘卖出");
          soldAtOpen = true;
        } else if (pos.stop_loss > 0 && openP <= pos.stop_loss) {
          recordSell(pos, td, openP, ld, lu, "stop_loss", "跳空低开止损");
          soldAtOpen = true;
        } else if (pos.take_profit > 0 && openP >= pos.take_profit) {
          recordSell(pos, td, openP, ld, lu, "take_profit", "高开止盈");
          soldAtOpen = true;
        }
      }
      if (!soldAtOpen) afterOpenPositions.push(pos);
    }
    state.positions = afterOpenPositions;

    // A4. open_t1 buys strictly using 09:30 open equity & cash
    if (entryMode === "open_t1" && pendingT1Buys.length > 0 && !state.buyPaused) {
      let openMv = 0.0;
      for (const p of state.positions) {
        const pb = barsIdx.get(p.code)?.get(dayIdx);
        const pVal = pb && (Number(pb[7]) & 1) && Number(pb[1]) > 0 ? Number(pb[1]) : p.last_close;
        openMv += p.shares * pVal;
      }
      const curEqOpen = roundHalfUp(state.cash + openMv, 2);

      for (const order of pendingT1Buys) {
        if (state.positions.length >= maxPositions) break;
        const code = String(order.code);
        if (state.positions.some(p => p.code === code)) continue;
        const bar = barsIdx.get(code)?.get(dayIdx);
        if (!bar) continue;
        const flags = Number(bar[7]);
        if (!(flags & 1) || Boolean(flags & 2)) continue;

        const openP = Number(bar[1]);
        const lowP = Number(bar[3]);
        const closeP = Number(bar[4]);
        const pc = Number(bar[5]) || openP;
        const { limitUp: lu } = calcLimitPrices(pc, code, false, td, stChangeDate);
        if (lu > 0 && lowP >= lu - 1e-6) continue;

        // Ex-dividend coordinate conversion on Day T+1
        const sigClose = Number(order.signal_close);
        const dv = divsIdx.get(code)?.get(dayIdx);
        const hasDiv = Boolean(dv && (Number(dv[1]) > 0 || Number(dv[2]) > 0));
        const hasGap = sigClose > 0 && pc > 0 && sigClose - pc > 0.005 && pc / sigClose >= 0.05 && pc / sigClose < 1.0;
        let adjMaxBuy = Number(order.max_buy_price);
        let adjMa5 = Number(order.raw_ma5_equiv);
        if (hasDiv || hasGap) {
          const stockPs = hasDiv ? Number(dv[2]) : 0.0;
          const exFactor = pc > 0 && sigClose > 0 ? pc / sigClose : 1.0 + stockPs > 0 ? 1.0 / (1.0 + stockPs) : 1.0;
          adjMaxBuy = roundHalfUp(adjMaxBuy * exFactor, 2);
          adjMa5 = roundHalfUp(adjMa5 * exFactor, 4);
        }

        if (adjMaxBuy > 0 && openP > adjMaxBuy + 1e-6) continue;

        const slotsLeftOpen = maxPositions - state.positions.length;
        const sizing = calcSingleOrderSize(openP, {
          remainingCash: state.cash,
          remainingSlots: slotsLeftOpen,
          totalEquity: curEqOpen,
          accountCfg: cfg,
        });
        if (!sizing.eligible) continue;

        let execPx = roundHalfUp(openP * (1.0 + slip), 2);
        if (lu > 0) execPx = Math.min(execPx, lu);
        const shares = sizing.shares;
        const gross = roundHalfUp(shares * execPx, 2);
        const f = calcBuyFee(gross, feesCfg);
        const netAmt = roundHalfUp(gross + f.total, 2);
        if (netAmt > state.cash + 1e-9) continue;
        if (roundtripFeePct(gross, feesCfg) > fMax + 1e-12 && curEqOpen >= aMin) continue;

        state.cash = roundHalfUp(state.cash - netAmt, 2);
        totalFeesPaid = roundHalfUp(totalFeesPaid + f.total, 2);
        const lv = calcTradeLevels({
          refPrice: execPx,
          prevClose: pc,
          code,
          ma5: adjMa5,
          strategyCfg: packStrategy,
          tradeDate: td,
          stChangeDate,
        });
        state.positions.push({
          code,
          shares,
          sellable_shares: 0,
          avg_cost: roundHalfUp(netAmt / shares, 4),
          buy_date: td,
          hold_days: 0,
          last_close: roundHalfUp(closeP, 2),
          stop_loss: lv.stopLoss,
          take_profit: lv.takeProfit,
          pending_sell_rollover: false,
          rollover_reason: "",
          last_ex_div_date: "",
        });
        trades.push({
          trade_id: `${td}:BUY:${code}`,
          trade_date: td,
          side: "BUY",
          code,
          name: stockName(code),
          shares,
          exec_price: execPx,
          gross_amount: gross,
          fee_total: f.total,
          net_amount: netAmt,
          realized_pnl: 0.0,
          trigger_source: "open_t1",
          reason: `代理分${Number(order.score).toFixed(1)} 次日开盘`,
        });
        if (sizing.consolidated || (curEqOpen >= aMin && state.cash < aMin)) break;
      }
    }

    // A5. Unconditionally clear pendingT1Buys at end of Opening Phase
    pendingT1Buys = [];

    // =========================================================================
    // PHASE B (INTRADAY & CLOSE)
    // =========================================================================
    const remainingPositions = [];
    for (const pos of state.positions) {
      const code = pos.code;
      const bar = barsIdx.get(code)?.get(dayIdx);
      if (!bar) {
        return fail(`回测数据包缺失持仓股行情: ${code} @ ${td}`);
      }
      const flags = Number(bar[7]);
      if (!(flags & 1)) {
        remainingPositions.push(pos);
        continue;
      }

      const highP = Number(bar[2]);
      const lowP = Number(bar[3]);
      const closeP = Number(bar[4]);
      const pc = Number(bar[5]) || pos.last_close;
      const rawMa10 = Number(bar[6]);
      const isStPos = Boolean(flags & 2);
      const { limitDown: ld, limitUp: lu } = calcLimitPrices(pc, code, isStPos, td, stChangeDate);
      const oneWordLd = ld > 0 && highP <= ld + 1e-6;
      const closedLd = ld > 0 && closeP <= ld + 1e-6;

      let rawSellPx = null;
      let sellReason = "";
      let triggerSrc = "";

      if (pos.sellable_shares > 0 && !oneWordLd) {
        if (pos.stop_loss > 0 && lowP <= pos.stop_loss) {
          rawSellPx = pos.stop_loss;
          triggerSrc = "stop_loss";
          sellReason = "盘中触及止损";
        } else if (pos.take_profit > 0 && highP >= pos.take_profit) {
          rawSellPx = pos.take_profit;
          triggerSrc = "take_profit";
          sellReason = "盘中达到止盈";
        } else if ((rawMa10 > 0 && closeP < rawMa10) || pos.hold_days >= effMaxHold) {
          const why = rawMa10 > 0 && closeP < rawMa10 ? "收盘跌破10日线" : `持仓满${effMaxHold}交易日`;
          if (closedLd) {
            pos.pending_sell_rollover = true;
            pos.rollover_reason = `${why} 收盘封跌停顺延`;
          } else {
            rawSellPx = closeP;
            triggerSrc = "close_exit";
            sellReason = why;
          }
        }
      }

      if (rawSellPx !== null) {
        recordSell(pos, td, rawSellPx, ld, lu, triggerSrc, sellReason);
      } else {
        pos.last_close = roundHalfUp(closeP, 2);
        remainingPositions.push(pos);
      }
    }
    state.positions = remainingPositions;

    // B2. Day-T close_t buys OR open_t1 queue
    const curMv = state.positions.reduce((acc, p) => acc + p.shares * p.last_close, 0);
    const curEq = roundHalfUp(state.cash + curMv, 2);
    const slotsLeft = Math.max(maxPositions - state.positions.length, 0);
    const heldCodes = new Set(state.positions.map(p => p.code));

    const rawDayCands = dayIdx < dailyCandsAll.length ? dailyCandsAll[dayIdx] || [] : [];
    const nonHeldCands = rawDayCands.filter(c => !heldCodes.has(String(c[0])));

    if (!state.buyPaused && slotsLeft > 0 && nonHeldCands.length > 0) {
      if (entryMode === "close_t") {
        let remCash = state.cash;
        let remSlots = slotsLeft;
        for (const cRow of nonHeldCands) {
          if (remSlots <= 0) break;
          const code = String(cRow[0]);
          const score = Number(cRow[1]);
          const stopLossV = Number(cRow[4]);
          const takeProfitV = Number(cRow[5]);
          const bar = barsIdx.get(code)?.get(dayIdx);
          if (!bar) {
            return fail(`回测数据包缺失候选股行情: ${code} @ ${td}`);
          }
          const rawClose = Number(bar[4]);
          const rawPc = Number(bar[5]) || rawClose;
          const { limitUp: lu } = calcLimitPrices(rawPc, code, false, td, stChangeDate);

          const sizing = calcSingleOrderSize(rawClose, {
            remainingCash: remCash,
            remainingSlots: remSlots,
            totalEquity: curEq,
            accountCfg: cfg,
          });
          if (!sizing.eligible) continue;

          let execPx = roundHalfUp(rawClose * (1.0 + slip), 2);
          if (lu > 0) execPx = Math.min(execPx, lu);
          const shares = sizing.shares;
          const gross = roundHalfUp(shares * execPx, 2);
          const f = calcBuyFee(gross, feesCfg);
          const netAmt = roundHalfUp(gross + f.total, 2);
          if (netAmt > state.cash + 1e-9) continue;
          if (roundtripFeePct(gross, feesCfg) > fMax + 1e-12 && curEq >= aMin) continue;

          state.cash = roundHalfUp(state.cash - netAmt, 2);
          remCash = state.cash;
          remSlots -= 1;
          totalFeesPaid = roundHalfUp(totalFeesPaid + f.total, 2);
          state.positions.push({
            code,
            shares,
            sellable_shares: 0,
            avg_cost: roundHalfUp(netAmt / shares, 4),
            buy_date: td,
            hold_days: 0,
            last_close: roundHalfUp(rawClose, 2),
            stop_loss: stopLossV,
            take_profit: takeProfitV,
            pending_sell_rollover: false,
            rollover_reason: "",
            last_ex_div_date: "",
          });
          trades.push({
            trade_id: `${td}:BUY:${code}`,
            trade_date: td,
            side: "BUY",
            code,
            name: stockName(code),
            shares,
            exec_price: execPx,
            gross_amount: gross,
            fee_total: f.total,
            net_amount: netAmt,
            realized_pnl: 0.0,
            trigger_source: "close_t",
            reason: `代理分${score.toFixed(1)} 情绪${roundHalfUp(sentimentScore, 0)}`,
          });
          if (sizing.consolidated || (curEq >= aMin && remCash < aMin)) break;
        }
      } else {
        const queued = [];
        for (const cRow of nonHeldCands) {
          const code = String(cRow[0]);
          const bar = barsIdx.get(code)?.get(dayIdx);
          if (!bar) continue;
          queued.push({
            code,
            score: Number(cRow[1]),
            raw_ma5_equiv: Number(cRow[2]),
            max_buy_price: Number(cRow[3]),
            signal_close: Number(bar[4]),
          });
        }
        pendingT1Buys = queued;
      }
    }

    // B3. EOD mark-to-market, drawdown gate & 5-benchmark NAVs
    const eodMv = roundHalfUp(
      state.positions.reduce((acc, p) => acc + p.shares * p.last_close, 0),
      2
    );
    const eodEq = roundHalfUp(state.cash + eodMv, 2);
    const unitNavExact = eodEq / state.totalSharesUnits;
    const peakNavExact = Math.max(state.peakUnitNavExact, unitNavExact);
    const ddRatio = peakNavExact > 0 ? Math.max(0.0, (peakNavExact - unitNavExact) / peakNavExact) : 0.0;
    state.unitNavExact = unitNavExact;
    state.peakUnitNavExact = peakNavExact;
    if (ddRatio > maxDdPct) state.buyPaused = true;

    const benchDict = {};
    for (const bc of BENCHMARK_CODES) {
      const arr = benchmarks[bc] || [];
      const bCl = dayIdx < arr.length ? Number(arr[dayIdx]) : 0.0;
      const bNavExact = bCl > 0 && benchBases[bc] > 0 ? bCl / benchBases[bc] : 1.0;
      benchDict[bc] = {
        nav: roundHalfUp(bNavExact, 4),
        excess_pct: roundHalfUp((unitNavExact - bNavExact) * 100.0, 2),
      };
    }

    navHistory.push({
      trade_date: td,
      equity: eodEq,
      unit_nav: roundHalfUp(unitNavExact, 4),
      drawdown_pct: roundHalfUp(ddRatio * 100.0, 2),
      sentiment: roundHalfUp(sentimentScore, 1),
      positions: state.positions.length,
      buy_paused: Boolean(state.buyPaused),
      benchmarks: benchDict,
    });
  }

  // Summary statistics matching Python run_pack_backtest_simulation bit-for-bit
  const lastRow = navHistory[navHistory.length - 1];
  const finalNavExact = state.unitNavExact;
  const lastIdx = simIndices[simIndices.length - 1];
  const bArr = benchmarks[benchmarkCode] || [];
  const lastBCl = lastIdx < bArr.length ? Number(bArr[lastIdx]) : 0.0;
  const finalBenchExact = lastBCl > 0 && benchBases[benchmarkCode] > 0 ? lastBCl / benchBases[benchmarkCode] : 1.0;

  const finalNav = roundHalfUp(finalNavExact, 4);
  const totalReturnPct = roundHalfUp((finalNavExact - 1.0) * 100.0, 2);
  const benchReturnPct = roundHalfUp((finalBenchExact - 1.0) * 100.0, 2);
  const excessReturnPct = roundHalfUp((finalNavExact - finalBenchExact) * 100.0, 2);
  const maxDrawdownPct = roundHalfUp(Math.max(...navHistory.map(r => r.drawdown_pct)), 2);

  const sellTrades = trades.filter(t => t.side === "SELL");
  const wins = sellTrades.filter(t => t.realized_pnl > 0);
  const losses = sellTrades.filter(t => t.realized_pnl <= 0);
  const winRatePct = sellTrades.length > 0 ? roundHalfUp((wins.length / sellTrades.length) * 100.0, 1) : 0.0;
  const avgWin = wins.length > 0 ? wins.reduce((a, t) => a + t.realized_pnl, 0) / wins.length : 0.0;
  const avgLoss = losses.length > 0 ? Math.abs(losses.reduce((a, t) => a + t.realized_pnl, 0)) / losses.length : 0.0;
  const profitLossRatio = avgLoss > 0 ? roundHalfUp(avgWin / avgLoss, 2) : 0.0;
  const feeDragPct = roundHalfUp((totalFeesPaid / initCap) * 100.0, 2);

  const summary = {
    start_date: days[simIndices[0]],
    end_date: days[simIndices[simIndices.length - 1]],
    trading_days_count: simIndices.length,
    initial_capital: roundHalfUp(initCap, 2),
    entry_mode: entryMode,
    benchmark_code: benchmarkCode,
    benchmark_name: String((benchmarkNames && benchmarkNames[benchmarkCode]) || DEFAULT_BENCHMARK_NAMES[benchmarkCode] || benchmarkCode),
    final_equity: lastRow.equity,
    final_nav: finalNav,
    total_return_pct: totalReturnPct,
    benchmark_return_pct: benchReturnPct,
    excess_return_pct: excessReturnPct,
    underperformed_benchmark: excessReturnPct < 0,
    max_drawdown_pct: maxDrawdownPct,
    triggered_drawdown_pause: Boolean(state.buyPaused),
    open_positions_count: state.positions.length,
    total_buys: trades.filter(t => t.side === "BUY").length,
    total_sells: sellTrades.length,
    win_rate_pct: winRatePct,
    profit_loss_ratio: profitLossRatio,
    total_fees_paid: totalFeesPaid,
    fee_drag_pct: feeDragPct,
  };

  return { ok: true, error: "", summary, navHistory, trades };
}
