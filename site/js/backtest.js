/**
 * Zero-dependency browser historical backtest kernel & monthly shard stitcher.
 * Engineered for 100% bit-for-bit numerical parity with src/ashare/backtest/engine.py & pack.py.
 */

import {
  BENCHMARK_CODES,
  DEFAULT_ACCOUNT_CFG,
  DEFAULT_STRATEGY_CFG,
  MARKET_REGIME_INDICES,
  buildEffectiveAccountCfg,
  calcBuyFee,
  calcLimitPrices,
  calcMinEconomicAmount,
  calcSellFee,
  calcSingleOrderSize,
  calcTradeLevels,
  classifyStopExit,
  computeCorporateActionAdjustment,
  resolveEffectiveMaxPositions,
  roundHalfUp,
  roundtripFeePct,
  updateTrailingStop,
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

// Canonical bar flags bitmask matching src/ashare/backtest/risk_status.py (backward compatible with bits 0 & 1!)
export const BAR_FLAG_TRADABLE = 1;
export const BAR_FLAG_LIMIT_ST_5PCT = 2;
export const BAR_FLAG_BUY_RISK_WARNING = 4;
export const BAR_FLAG_BUY_RISK_UNKNOWN = 8;
export const BAR_FLAG_LIMIT_UNKNOWN = 16;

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

  const idxMonthsMeta = Array.isArray(index?.months) ? index.months : [];
  const idxMonths = idxMonthsMeta.map(m => String(m.ym));
  const idxMetaByYm = new Map(idxMonthsMeta.map(m => [String(m.ym), m]));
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
    // Cross-version shard anti-mix guard: every shard's build_id/version MUST match index.months metadata!
    for (const sh of shards) {
      const ym = String(sh?.ym || "");
      const meta = idxMetaByYm.get(ym);
      if (!meta) continue;
      const expBuild = String(meta.build_id || "");
      const gotBuild = String(sh?.build_id || "");
      if (expBuild && gotBuild !== expBuild) {
        throw new Error(`SHARD_VERSION_MISMATCH: ${ym} 期望 build_id=${expBuild}，实际=${gotBuild || "缺失"}`);
      }
      const expVer = String(meta.version || "");
      const gotVer = String(sh?.version || "");
      if (expVer && gotVer && gotVer !== expVer) {
        throw new Error(`SHARD_VERSION_MISMATCH: ${ym} 期望 version=${expVer}，实际=${gotVer}`);
      }
    }
  }

  const days = [];
  const sentiment = [];
  const marketRegime = [];
  let allHaveRegime = true;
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
    if (Array.isArray(sh.market_regime) && sh.market_regime.length === shDays.length) {
      for (const r of sh.market_regime) marketRegime.push(Number(r));
    } else {
      allHaveRegime = false;
    }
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

  const mergedOut = {
    schema_version: Number(index?.schema_version || 1),
    start_date: days[0] || "",
    end_date: days[days.length - 1] || "",
    score_benchmark: String(index?.score_benchmark || "000001"),
    max_hold_trading_days: Number(index?.max_hold_trading_days ?? 0),
    strategy: { ...(index?.strategy || {}) },
    days,
    sentiment,
    benchmarks,
    stocks,
    daily_candidates,
    bars,
    dividends,
  };
  if (allHaveRegime && marketRegime.length === days.length) {
    mergedOut.market_regime = marketRegime;
  }
  return mergedOut;
}

function regimeCodeToStr(code) {
  const n = Number(code);
  if (n >= 2) return "attack";
  if (n === 1) return "caution";
  return "bear";
}

function computeFallbackPackRegimes(daysLen, benchmarks, attackMinAbove = 2, deepBearMinAbove = 3) {
  const out = [];
  for (let i = 0; i < daysLen; i += 1) {
    if (i < 4) {
      out.push(2);
      continue;
    }
    const win = i >= 19 ? 20 : 5;
    let above = 0;
    let total = 0;
    let above60 = 0;
    let total60 = 0;
    for (const bc of MARKET_REGIME_INDICES) {
      const arr = benchmarks[bc] || [];
      if (i < arr.length) {
        const seg = [];
        for (let k = i - win + 1; k <= i; k += 1) {
          const v = Number(arr[k]);
          if (v > 0) seg.push(v);
        }
        if (seg.length === win) {
          const ma = roundHalfUp(seg.reduce((a, b) => a + b, 0) / win, 4);
          if (seg[seg.length - 1] > ma) above += 1;
          total += 1;
        }
        if (i >= 59) {
          const seg60 = [];
          for (let k = i - 59; k <= i; k += 1) {
            const v = Number(arr[k]);
            if (v > 0) seg60.push(v);
          }
          if (seg60.length === 60) {
            const ma60 = roundHalfUp(seg60.reduce((a, b) => a + b, 0) / 60, 4);
            if (seg60[seg60.length - 1] > ma60) above60 += 1;
            total60 += 1;
          }
        }
      }
    }
    const deepBear = total60 >= 3 && above60 === 0;
    const reqAbove = deepBear ? Math.max(attackMinAbove, deepBearMinAbove) : attackMinAbove;
    if (total === 0) out.push(2);
    else if (above >= reqAbove) out.push(2);
    else if (above >= 1) out.push(1);
    else out.push(0);
  }
  return out;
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
    exitMode = null,
    drawdownMode = "cooldown",
    maxPositions = null,
    userSettings = {},
    accountCfg = null,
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
  const effExitMode = exitMode === null || exitMode === undefined ? entryMode : String(exitMode);
  if (effExitMode !== "close_t" && effExitMode !== "open_t1") {
    return fail(`不支持的离场方式: ${effExitMode}`);
  }
  if (drawdownMode !== "cooldown" && drawdownMode !== "lock" && drawdownMode !== "off") {
    return fail(`不支持的风控熔断模式: ${drawdownMode}`);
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

  const packMaxHold = Number(pack.max_hold_trading_days ?? 0);
  const effMaxHold = maxHoldTradingDays === null || maxHoldTradingDays === undefined ? packMaxHold : Number(maxHoldTradingDays);
  if (!Number.isInteger(effMaxHold) || effMaxHold < 0) {
    return fail("持仓天数上限不能为负数");
  }
  if (packMaxHold > 0 && (effMaxHold === 0 || effMaxHold > packMaxHold)) {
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

  const effDefaults = accountCfg || accountDefaults;
  const effUserSettings =
    maxPositions !== null && maxPositions !== undefined
      ? { ...(userSettings || {}), maxPositions }
      : { ...(userSettings || {}) };
  const cfg = buildEffectiveAccountCfg(effUserSettings, effDefaults);
  const feesCfg = cfg.fees;
  const riskCfg = cfg.risk || DEFAULT_ACCOUNT_CFG.risk;
  const slip = Number(feesCfg.slippage_one_way_pct ?? 0.0010);
  const fMax = Number(feesCfg.max_roundtrip_fee_pct ?? 0.0040);
  const maxPositionsEff = Number(cfg.max_positions ?? 2);
  const lotSize = Number(cfg.lot_size ?? 100);
  const maxDdPct = Number(riskCfg.max_drawdown_pause_pct ?? 0.15);
  const cooldownDays = Number(riskCfg.cooldown_trading_days ?? 10);
  const resumeMinSent = Number(riskCfg.resume_min_sentiment ?? 50.0);
  const resumeReqAttack = Boolean(riskCfg.resume_require_attack_regime ?? true);
  const packStrategy = { ...DEFAULT_STRATEGY_CFG, ...(pack.strategy || {}) };
  const ma10ExitEnabled = packStrategy.ma10_exit_enabled !== false;
  const stChangeDate = String(packStrategy.st_limit_change_date || (cfg.rules || {}).st_limit_change_date || "2026-07-06");
  const enforcePriceLimits = (cfg.rules || {}).enforce_price_limits !== false;
  const aMin = calcMinEconomicAmount(feesCfg);

  const sentiments = pack.sentiment || [];
  const benchmarks = pack.benchmarks || {};
  const regimeCodes =
    Array.isArray(pack.market_regime) && pack.market_regime.length === days.length
      ? pack.market_regime.map(Number)
      : computeFallbackPackRegimes(days.length, benchmarks);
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
    allTimePeakUnitNavExact: 1.0,
    buyPaused: false,
    pauseTradingDays: 0,
    pauseEventsCount: 0,
    resumeEventsCount: 0,
    positions: [],
  };
  let pendingT1Buys = [];
  let pendingT1Regime = "bear";
  const trades = [];
  const navHistory = [];
  const pendingReviewEvents = [];
  let totalFeesPaid = 0.0;
  let openLimitBlockedCount = 0;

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
    const costPrice = roundHalfUp(Number(pos.avg_cost), 4);
    const pnl = roundHalfUp(netAmt - pos.avg_cost * sellable, 2);
    const entryCostTotal = Number(pos.entry_cost_total || roundHalfUp(costPrice * sellable, 2));
    const retPct = entryCostTotal > 0 ? roundHalfUp((pnl / entryCostTotal) * 100.0, 2) : 0.0;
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
      buy_date: String(pos.buy_date),
      buy_price: roundHalfUp(Number(pos.entry_price || costPrice), 2),
      cost_price: costPrice,
      gross_amount: gross,
      fee_total: f.total,
      net_amount: netAmt,
      realized_pnl: pnl,
      return_pct: retPct,
      hold_trading_days: Number(pos.hold_days || 0),
      had_corporate_action: Boolean(pos.had_corporate_action),
      cash_div_received: roundHalfUp(Number(pos.cash_div_received || 0.0), 2),
      trigger_source: triggerSrc,
      reason: sellReason,
    });
  };

  for (const dayIdx of simIndices) {
    const td = days[dayIdx];
    const sentimentScore = dayIdx < sentiments.length ? Number(sentiments[dayIdx]) : 50.0;
    const regimeCodeToday = dayIdx < regimeCodes.length ? Number(regimeCodes[dayIdx]) : 2;
    const regimeToday = regimeCodeToStr(regimeCodeToday);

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
        peakPrice: pos.peak_price || 0,
        divEvent: divEv,
      });
      if (adj) {
        state.cash = roundHalfUp(state.cash + adj.cashDivTotal, 2);
        pos.shares = adj.newShares;
        if (pos.buy_date < td) pos.sellable_shares = adj.newShares;
        pos.avg_cost = adj.newAvgCost;
        pos.stop_loss = adj.newStopLoss;
        pos.take_profit = adj.newTakeProfit;
        if (adj.newPeakPrice > 0) pos.peak_price = adj.newPeakPrice;
        pos.last_close = adj.newLastClose;
        pos.last_ex_div_date = td;
        pos.had_corporate_action = true;
        pos.cash_div_received = roundHalfUp(Number(pos.cash_div_received || 0.0) + Number(adj.cashDivTotal || 0.0), 2);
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
      if (!(flags & BAR_FLAG_TRADABLE)) {
        afterOpenPositions.push(pos);
        continue;
      }
      if (Boolean(flags & BAR_FLAG_LIMIT_UNKNOWN)) {
        pos.pending_review = true;
        pendingReviewEvents.push({
          trade_date: td,
          code,
          phase: "open",
          reason: "涨跌停规则证据不足(LIMIT_UNKNOWN)，暂停退出判定待复核",
        });
        afterOpenPositions.push(pos);
        continue;
      }
      pos.pending_review = false;

      const openP = Number(bar[1]);
      const pc = Number(bar[5]) || pos.last_close;
      // Strictly bit 1 (BAR_FLAG_LIMIT_ST_5PCT) ONLY; NEVER apply 5% ST limit to RISK_UNKNOWN!
      const isStPos = Boolean(flags & BAR_FLAG_LIMIT_ST_5PCT);
      const { limitDown: ld, limitUp: lu } = enforcePriceLimits
        ? calcLimitPrices(pc, code, isStPos, td, stChangeDate)
        : { limitDown: 0, limitUp: 0 };
      // Strictly 09:30 open-only limit-down check (NEVER peek at afternoon highP!)
      const openLd = ld > 0 && openP <= ld + 1e-6;

      let soldAtOpen = false;
      if (pos.sellable_shares > 0) {
        if (openLd) {
          if (pos.pending_sell_rollover || (pos.stop_loss > 0 && openP <= pos.stop_loss)) {
            pos.pending_sell_rollover = true;
            pos.rollover_reason = pos.rollover_reason || "开盘封跌停卖不出顺延";
            openLimitBlockedCount += 1;
          }
        } else if (pos.pending_sell_rollover) {
          recordSell(pos, td, openP, ld, lu, "rollover_sell", pos.rollover_reason || "跌停顺延开盘卖出");
          soldAtOpen = true;
        } else if (pos.stop_loss > 0 && openP <= pos.stop_loss) {
          const cls = classifyStopExit(pos.trailing_stage, { isGapOpen: true });
          recordSell(pos, td, openP, ld, lu, cls.triggerSource, cls.reason);
          soldAtOpen = true;
        } else if (pos.take_profit > 0 && openP >= pos.take_profit) {
          recordSell(pos, td, openP, ld, lu, "take_profit", "高开止盈");
          soldAtOpen = true;
        }
      }
      if (!soldAtOpen) afterOpenPositions.push(pos);
    }
    state.positions = afterOpenPositions;

    // A4. Execute pre-committed open_t1 buys strictly using 09:30 open price (NO afternoon lowP peek, NO open re-sizing!)
    if (entryMode === "open_t1" && pendingT1Buys.length > 0 && !state.buyPaused) {
      let openMv = 0.0;
      for (const p of state.positions) {
        const pb = barsIdx.get(p.code)?.get(dayIdx);
        const pVal = pb && (Number(pb[7]) & 1) && Number(pb[1]) > 0 ? Number(pb[1]) : p.last_close;
        openMv += p.shares * pVal;
      }
      const curEqOpen = roundHalfUp(state.cash + openMv, 2);
      const openNavExact = curEqOpen / state.totalSharesUnits;
      const effOpenPeak = Math.max(state.peakUnitNavExact, openNavExact);
      const openCycleDd = effOpenPeak > 0 ? Math.max(0.0, (effOpenPeak - openNavExact) / effOpenPeak) : 0.0;
      const regOpen = resolveEffectiveMaxPositions({
        baseMaxPositions: maxPositionsEff,
        regime: pendingT1Regime,
        liveCycleDd: openCycleDd,
        buyPaused: Boolean(state.buyPaused),
        drawdownMode,
        riskCfg,
      });
      const effMaxOpen = regOpen.effective_max_positions;

      for (const order of pendingT1Buys) {
        if (state.positions.length >= effMaxOpen) break;
        const code = String(order.code);
        if (state.positions.some(p => p.code === code)) continue;
        const bar = barsIdx.get(code)?.get(dayIdx);
        if (!bar) continue;
        const flags = Number(bar[7]);
        if (!(flags & BAR_FLAG_TRADABLE) || Boolean(flags & (BAR_FLAG_LIMIT_ST_5PCT | BAR_FLAG_BUY_RISK_WARNING | BAR_FLAG_BUY_RISK_UNKNOWN))) continue;

        const openP = Number(bar[1]);
        const closeP = Number(bar[4]);
        const pc = Number(bar[5]) || openP;
        const { limitUp: lu } = enforcePriceLimits
          ? calcLimitPrices(pc, code, false, td, stChangeDate)
          : { limitUp: 0 };
        // Strictly 09:30 open-only limit-up check (NEVER peek at afternoon lowP!)
        if (lu > 0 && openP >= lu - 1e-6) {
          openLimitBlockedCount += 1;
          continue;
        }

        // Ex-dividend coordinate conversion on Day T+1 (100% known BEFORE 09:15 open!)
        const sigClose = Number(order.signal_close);
        const dv = divsIdx.get(code)?.get(dayIdx);
        const hasDiv = Boolean(dv && (Number(dv[1]) > 0 || Number(dv[2]) > 0));
        const hasGap = sigClose > 0 && pc > 0 && sigClose - pc > 0.005 && pc / sigClose >= 0.05 && pc / sigClose < 1.0;
        let adjSigClose = sigClose;
        let adjMaxBuy = Number(order.max_buy_price);
        let adjMa5 = Number(order.raw_ma5_equiv);
        let adjStop = Number(order.stop_loss || 0);
        let adjLimitCeil = Number(order.limit_ceiling_px || 0);
        if (hasDiv || hasGap) {
          const stockPs = hasDiv ? Number(dv[2]) : 0.0;
          const exFactor = pc > 0 && sigClose > 0 ? pc / sigClose : 1.0 + stockPs > 0 ? 1.0 / (1.0 + stockPs) : 1.0;
          adjSigClose = roundHalfUp(sigClose * exFactor, 2);
          adjMaxBuy = roundHalfUp(adjMaxBuy * exFactor, 2);
          adjMa5 = roundHalfUp(adjMa5 * exFactor, 4);
          adjStop = roundHalfUp(adjStop * exFactor, 2);
          adjLimitCeil = roundHalfUp(adjLimitCeil * exFactor, 2);
        }

        let execPx = roundHalfUp(openP * (1.0 + slip), 2);
        if (lu > 0) execPx = Math.min(execPx, lu);
        if (adjMaxBuy > 0 && execPx > adjMaxBuy + 1e-6) continue;

        // Pre-committed sizing strictly from Day-T equity & pre-09:15 ex-div limit ceiling (NEVER uses openP!)
        const slotsLeftOpen = effMaxOpen - state.positions.length;
        const curExpOpen = roundHalfUp(
          state.positions.reduce((acc, p) => acc + p.shares * Number(p.buy_date === td ? p.entry_price : p.last_close), 0),
          2
        );
        const sizingOpen = calcSingleOrderSize(adjSigClose > 0 ? adjSigClose : sigClose, {
          remainingCash: state.cash,
          remainingSlots: slotsLeftOpen,
          totalEquity: Number(order.signal_equity || curEqOpen),
          accountCfg: cfg,
          maxSinglePositionPct: Math.min(
            Number(regOpen.max_single_position_pct),
            Number(order.max_single_position_pct ?? regOpen.max_single_position_pct)
          ),
          maxTotalExposurePct: Math.min(
            Number(regOpen.max_total_exposure_pct),
            Number(order.max_total_exposure_pct ?? regOpen.max_total_exposure_pct)
          ),
          currentExposureValue: curExpOpen,
          stopLossPrice: adjStop,
          maxBuyPrice: adjMaxBuy,
          limitCeilingPrice: adjLimitCeil,
        });
        if (!sizingOpen.eligible) continue;

        const shares = Number(sizingOpen.shares || 0);
        if (shares < lotSize) continue;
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
        let posStopLoss = lv.stopLoss;
        if (String(riskCfg.sizing_mode || "") === "risk_budget" && adjStop > 0 && adjStop < execPx) {
          posStopLoss = Math.max(posStopLoss, adjStop);
        }
        state.positions.push({
          code,
          shares,
          sellable_shares: 0,
          avg_cost: roundHalfUp(netAmt / shares, 4),
          entry_price: execPx,
          entry_cost_total: netAmt,
          had_corporate_action: false,
          cash_div_received: 0.0,
          buy_date: td,
          hold_days: 0,
          last_close: roundHalfUp(closeP, 2),
          peak_price: roundHalfUp(execPx, 2),
          trailing_stage: "initial",
          entry_is_open_t1_today: true,
          stop_loss: posStopLoss,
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
        if (Boolean(sizingOpen.consolidated) || (curEqOpen >= aMin && state.cash < aMin)) break;
      }
    }

    // A5. Unconditionally clear pendingT1Buys at end of Opening Phase
    pendingT1Buys = [];
    pendingT1Regime = "bear";

    // =========================================================================
    // PHASE B (INTRADAY & CLOSE)
    // =========================================================================
    const remainingPositions = [];
    const eodHighCloseByCode = new Map();
    for (const pos of state.positions) {
      const code = pos.code;
      const bar = barsIdx.get(code)?.get(dayIdx);
      if (!bar) {
        return fail(`回测数据包缺失持仓股行情: ${code} @ ${td}`);
      }
      const flags = Number(bar[7]);
      if (!(flags & BAR_FLAG_TRADABLE)) {
        remainingPositions.push(pos);
        continue;
      }
      if (Boolean(flags & BAR_FLAG_LIMIT_UNKNOWN)) {
        pos.pending_review = true;
        pos.last_close = roundHalfUp(Number(bar[4]), 2);
        remainingPositions.push(pos);
        continue;
      }
      pos.pending_review = false;

      const highP = Number(bar[2]);
      const lowP = Number(bar[3]);
      const closeP = Number(bar[4]);
      const pc = Number(bar[5]) || pos.last_close;
      const rawMa10 = Number(bar[6]);
      const isStPos = Boolean(flags & BAR_FLAG_LIMIT_ST_5PCT);
      const { limitDown: ld, limitUp: lu } = enforcePriceLimits
        ? calcLimitPrices(pc, code, isStPos, td, stChangeDate)
        : { limitDown: 0, limitUp: 0 };
      const oneWordLd = ld > 0 && highP <= ld + 1e-6;
      const closedLd = ld > 0 && closeP <= ld + 1e-6;

      let rawSellPx = null;
      let sellReason = "";
      let triggerSrc = "";

      if (pos.sellable_shares > 0) {
        if (oneWordLd) {
          const hitMa10 = ma10ExitEnabled && rawMa10 > 0 && closeP < rawMa10;
          const hitHold = effMaxHold > 0 && pos.hold_days >= effMaxHold;
          if (hitMa10 || hitHold) {
            pos.pending_sell_rollover = true;
            if (!pos.rollover_reason) {
              const why = hitMa10 ? "收盘跌破10日线" : `持仓满${effMaxHold}交易日`;
              pos.rollover_reason = `${why} 一字跌停顺延`;
            }
          }
        } else if (pos.stop_loss > 0 && lowP <= pos.stop_loss) {
          rawSellPx = pos.stop_loss;
          const cls = classifyStopExit(pos.trailing_stage, { isGapOpen: false });
          triggerSrc = cls.triggerSource;
          sellReason = cls.reason;
        } else if (pos.take_profit > 0 && highP >= pos.take_profit) {
          rawSellPx = pos.take_profit;
          triggerSrc = "take_profit";
          sellReason = "盘中达到止盈";
        } else {
          const hitMa10 = ma10ExitEnabled && rawMa10 > 0 && closeP < rawMa10;
          const hitHold = effMaxHold > 0 && pos.hold_days >= effMaxHold;
          if (hitMa10 || hitHold) {
            const why = hitMa10 ? "收盘跌破10日线" : `持仓满${effMaxHold}交易日`;
            if (effExitMode === "open_t1") {
              pos.pending_sell_rollover = true;
              pos.rollover_reason = `${why}，次日开盘卖出`;
            } else if (closedLd) {
              pos.pending_sell_rollover = true;
              pos.rollover_reason = `${why} 收盘封跌停顺延`;
            } else {
              rawSellPx = closeP;
              triggerSrc = "close_exit";
              sellReason = why;
            }
          }
        }
      }

      if (rawSellPx !== null) {
        recordSell(pos, td, rawSellPx, ld, lu, triggerSrc, sellReason);
      } else {
        pos.last_close = roundHalfUp(closeP, 2);
        eodHighCloseByCode.set(code, { highP, closeP });
        remainingPositions.push(pos);
      }
    }
    state.positions = remainingPositions;

    // B2. Day-T close_t buys OR open_t1 queue using post-exit cycle_dd & Day-T regime
    const curMv = state.positions.reduce((acc, p) => acc + p.shares * p.last_close, 0);
    const curEq = roundHalfUp(state.cash + curMv, 2);
    const b2NavExact = curEq / state.totalSharesUnits;
    const effB2Peak = Math.max(state.peakUnitNavExact, b2NavExact);
    const b2CycleDd = effB2Peak > 0 ? Math.max(0.0, (effB2Peak - b2NavExact) / effB2Peak) : 0.0;
    const regB2 = resolveEffectiveMaxPositions({
      baseMaxPositions: maxPositionsEff,
      regime: regimeToday,
      liveCycleDd: b2CycleDd,
      buyPaused: Boolean(state.buyPaused),
      drawdownMode,
      riskCfg,
    });
    const effMaxB2 = regB2.effective_max_positions;
    const slotsLeft = Math.max(effMaxB2 - state.positions.length, 0);
    const heldCodes = new Set(state.positions.map(p => p.code));

    const rawDayCands = dayIdx < dailyCandsAll.length ? dailyCandsAll[dayIdx] || [] : [];
    const nonHeldCands = rawDayCands.filter(c => !heldCodes.has(String(c[0])));

    if (!state.buyPaused && effMaxB2 > 0 && slotsLeft > 0 && nonHeldCands.length > 0) {
      if (entryMode === "close_t") {
        let remCash = state.cash;
        let remSlots = slotsLeft;
        let curExpRunning = curMv;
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
          const { limitUp: lu } = enforcePriceLimits
            ? calcLimitPrices(rawPc, code, false, td, stChangeDate)
            : { limitUp: 0 };

          const sizing = calcSingleOrderSize(rawClose, {
            remainingCash: remCash,
            remainingSlots: remSlots,
            totalEquity: curEq,
            accountCfg: cfg,
            maxSinglePositionPct: regB2.max_single_position_pct,
            maxTotalExposurePct: regB2.max_total_exposure_pct,
            currentExposureValue: curExpRunning,
            stopLossPrice: stopLossV,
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
          curExpRunning = roundHalfUp(curExpRunning + gross, 2);
          remSlots -= 1;
          totalFeesPaid = roundHalfUp(totalFeesPaid + f.total, 2);
          state.positions.push({
            code,
            shares,
            sellable_shares: 0,
            avg_cost: roundHalfUp(netAmt / shares, 4),
            entry_price: execPx,
            entry_cost_total: netAmt,
            had_corporate_action: false,
            cash_div_received: 0.0,
            buy_date: td,
            hold_days: 0,
            last_close: roundHalfUp(rawClose, 2),
            peak_price: roundHalfUp(Math.max(execPx, rawClose), 2),
            trailing_stage: "initial",
            entry_is_open_t1_today: false,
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
            reason: `代理分${roundHalfUp(score, 1).toFixed(1)} 情绪${roundHalfUp(sentimentScore, 0)}`,
          });
          if (sizing.consolidated || (curEq >= aMin && remCash < aMin)) break;
        }
      } else {
        const queued = [];
        for (const cRow of nonHeldCands) {
          const code = String(cRow[0]);
          const bar = barsIdx.get(code)?.get(dayIdx);
          if (!bar) continue;
          const rawClose = Number(bar[4]);
          const maxBuyV = Number(cRow[3]);
          const stopLossV = Number(cRow[4]);
          const pBufClose = roundHalfUp(rawClose * (1.0 + slip), 2);
          const limitCeilingPx = maxBuyV > 0 ? roundHalfUp(Math.max(pBufClose, maxBuyV), 2) : pBufClose;
          queued.push({
            code,
            score: Number(cRow[1]),
            raw_ma5_equiv: Number(cRow[2]),
            max_buy_price: maxBuyV,
            stop_loss: stopLossV,
            take_profit: Number(cRow[5]),
            signal_close: rawClose,
            signal_equity: curEq,
            max_single_position_pct: Number(regB2.max_single_position_pct),
            max_total_exposure_pct: Number(regB2.max_total_exposure_pct),
            limit_ceiling_px: limitCeilingPx,
          });
        }
        pendingT1Buys = queued;
        pendingT1Regime = regimeToday;
      }
    }

    // B2.5 Strictly causal EOD trailing stop ratchet for next trading day
    for (const pos of state.positions) {
      if ((pos.buy_date < td || pos.entry_is_open_t1_today) && eodHighCloseByCode.has(pos.code)) {
        const { highP, closeP } = eodHighCloseByCode.get(pos.code);
        pos.peak_price = roundHalfUp(Math.max(Number(pos.peak_price || 0), highP, closeP), 2);
      }
      pos.entry_is_open_t1_today = false;
      const tr = updateTrailingStop({
        avgCost: pos.avg_cost,
        peakPrice: pos.peak_price,
        currentStopLoss: pos.stop_loss,
        currentStage: pos.trailing_stage || "initial",
        strategyCfg: packStrategy,
      });
      pos.stop_loss = tr.stop_loss;
      pos.trailing_stage = tr.trailing_stage;
    }

    // B3. EOD mark-to-market, immutable global peak drawdown, cooldown restart & 5-benchmark NAVs
    const wasPaused = Boolean(state.buyPaused);
    const eodMv = roundHalfUp(
      state.positions.reduce((acc, p) => acc + p.shares * p.last_close, 0),
      2
    );
    const eodEq = roundHalfUp(state.cash + eodMv, 2);
    const unitNavExact = eodEq / state.totalSharesUnits;
    const peakNavExact = Math.max(state.peakUnitNavExact, unitNavExact);
    const cycleDdRatio = peakNavExact > 0 ? Math.max(0.0, (peakNavExact - unitNavExact) / peakNavExact) : 0.0;
    const allTimePeakExact = Math.max(state.allTimePeakUnitNavExact, peakNavExact, unitNavExact);
    const globalDdRatio = allTimePeakExact > 0 ? Math.max(0.0, (allTimePeakExact - unitNavExact) / allTimePeakExact) : 0.0;

    state.unitNavExact = unitNavExact;
    state.peakUnitNavExact = peakNavExact;
    state.allTimePeakUnitNavExact = allTimePeakExact;

    if (drawdownMode !== "off") {
      if (!wasPaused) {
        if (cycleDdRatio > maxDdPct) {
          state.buyPaused = true;
          state.pauseTradingDays = 0;
          state.pauseEventsCount += 1;
          trades.push({
            trade_id: `${td}:RISK_PAUSE`,
            trade_date: td,
            side: "RISK_PAUSE",
            code: "RISK",
            name: "回撤熔断",
            shares: 0,
            exec_price: roundHalfUp(unitNavExact, 4),
            gross_amount: 0.0,
            fee_total: 0.0,
            net_amount: 0.0,
            realized_pnl: 0.0,
            trigger_source: "risk_pause",
            reason: `本轮回撤${roundHalfUp(cycleDdRatio * 100.0, 2).toFixed(2)}%超15%触发熔断`,
          });
        }
      } else {
        state.pauseTradingDays += 1;
        if (drawdownMode === "cooldown") {
          const regimeOk = !resumeReqAttack || regimeToday === "attack";
          const sentOk = sentimentScore >= resumeMinSent;
          if (state.pauseTradingDays >= cooldownDays && regimeOk && sentOk) {
            state.buyPaused = false;
            state.pauseTradingDays = 0;
            state.peakUnitNavExact = unitNavExact;
            state.resumeEventsCount += 1;
            trades.push({
              trade_id: `${td}:RISK_RESUME`,
              trade_date: td,
              side: "RISK_RESUME",
              code: "RISK",
              name: "冷静期重启",
              shares: 0,
              exec_price: roundHalfUp(unitNavExact, 4),
              gross_amount: 0.0,
              fee_total: 0.0,
              net_amount: 0.0,
              realized_pnl: 0.0,
              trigger_source: "risk_resume",
              reason: `冷静满${cooldownDays}交易日且大盘回归进攻期，自动重启`,
            });
          }
        }
      }
    }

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
      cash: roundHalfUp(state.cash, 2),
      market_value: eodMv,
      equity: eodEq,
      exposure_pct: eodEq > 0 ? roundHalfUp((eodMv / eodEq) * 100.0, 2) : 0.0,
      unit_nav: roundHalfUp(unitNavExact, 4),
      drawdown_pct: roundHalfUp(globalDdRatio * 100.0, 2),
      cycle_drawdown_pct: roundHalfUp(cycleDdRatio * 100.0, 2),
      global_drawdown_pct: roundHalfUp(globalDdRatio * 100.0, 2),
      sentiment: roundHalfUp(sentimentScore, 1),
      market_regime: regimeCodeToday,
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
    exit_mode: effExitMode,
    drawdown_mode: drawdownMode,
    open_limit_blocked_count: openLimitBlockedCount,
    pending_review_count: pendingReviewEvents.length,
    benchmark_code: benchmarkCode,
    benchmark_name: String((benchmarkNames && benchmarkNames[benchmarkCode]) || DEFAULT_BENCHMARK_NAMES[benchmarkCode] || benchmarkCode),
    final_equity: lastRow.equity,
    final_nav: finalNav,
    total_return_pct: totalReturnPct,
    benchmark_return_pct: benchReturnPct,
    excess_return_pct: excessReturnPct,
    underperformed_benchmark: excessReturnPct < 0,
    max_drawdown_pct: maxDrawdownPct,
    triggered_drawdown_pause: Boolean(state.pauseEventsCount > 0),
    currently_buy_paused: Boolean(state.buyPaused),
    pause_events_count: state.pauseEventsCount,
    resume_events_count: state.resumeEventsCount,
    open_positions_count: state.positions.length,
    total_buys: trades.filter(t => t.side === "BUY").length,
    total_sells: sellTrades.length,
    win_rate_pct: winRatePct,
    profit_loss_ratio: profitLossRatio,
    total_fees_paid: totalFeesPaid,
    fee_drag_pct: feeDragPct,
  };

  const openPositions = state.positions.map(pos => {
    const opCode = String(pos.code);
    const opShares = Number(pos.shares);
    const opLastClose = roundHalfUp(Number(pos.last_close), 2);
    const opCostPrice = roundHalfUp(Number(pos.avg_cost), 4);
    const opEntryCostTotal = Number(pos.entry_cost_total || roundHalfUp(opCostPrice * opShares, 2));
    const opMtmVal = roundHalfUp(opShares * opLastClose, 2);
    const opUnrealizedPnl = roundHalfUp(opMtmVal - Number(pos.avg_cost) * opShares, 2);
    const opRetPct = opEntryCostTotal > 0 ? roundHalfUp((opUnrealizedPnl / opEntryCostTotal) * 100.0, 2) : 0.0;
    return {
      code: opCode,
      name: stockName(opCode),
      shares: opShares,
      buy_date: String(pos.buy_date),
      buy_price: roundHalfUp(Number(pos.entry_price || opCostPrice), 2),
      cost_price: opCostPrice,
      last_close: opLastClose,
      unrealized_pnl: opUnrealizedPnl,
      return_pct: opRetPct,
      hold_trading_days: Number(pos.hold_days || 0),
      trailing_stage: String(pos.trailing_stage || "initial"),
      stop_loss: roundHalfUp(Number(pos.stop_loss || 0.0), 2),
      had_corporate_action: Boolean(pos.had_corporate_action),
      cash_div_received: roundHalfUp(Number(pos.cash_div_received || 0.0), 2),
    };
  });

  return { ok: true, error: "", summary, navHistory, trades, openPositions, pendingReviewEvents };
}
