/**
 * Deterministic A-share fee, rounding, lot-sizing, signal evaluation, and local paper ledger kernel.
 * Designed for 100% numerical parity with src/ashare/engine/screener.py & src/ashare/account/paper.py.
 */

export const DEFAULT_ACCOUNT_CFG = Object.freeze({
  max_positions: 2,
  lot_size: 100,
  fees: {
    commission_rate: 0.0005,
    commission_min: 5.0,
    transfer_fee_rate: 0.00001,
    sell_stamp_duty_rate: 0.0005,
    max_roundtrip_fee_pct: 0.0040,
    slippage_one_way_pct: 0.0010,
  },
  risk: {
    sizing_mode: "small_cap_monotonic",
    elastic_single_lot_max_equity_pct: 0.65,
    normal_single_position_max_pct: 0.65,
    defensive_max_total_exposure_pct: 0.50,
    defensive_max_single_position_pct: 0.50,
    caution_drawdown_pct: 0.08,
    max_drawdown_pause_pct: 0.15,
    cooldown_trading_days: 10,
    resume_min_sentiment: 50.0,
    resume_require_attack_regime: true,
    risk_budget_pct_per_trade: 0.01,
  },
});

export const DEFAULT_STRATEGY_CFG = Object.freeze({
  market_regime_indices: ["000001", "000300", "399006", "000688"],
  market_regime_ma_window: 20,
  market_regime_attack_min_above: 2,
  market_regime_deep_bear_ma_window: 60,
  market_regime_deep_bear_attack_min_above: 3,
  sentiment_buy_min: 45,
  sentiment_buy_max: 82,
  min_stock_score: 72,
  stop_loss_min_pct: 0.03,
  stop_loss_max_pct: 0.06,
  take_profit_mode: "trailing",
  take_profit_pct: 0.0,
  breakeven_trigger_pct: 0.06,
  breakeven_buffer_pct: 0.002,
  trailing_tier1_trigger_pct: 0.10,
  trailing_tier1_drawdown_pct: 0.07,
  trailing_tier1_min_lock_pct: 0.02,
  trailing_tier2_trigger_pct: 0.20,
  trailing_tier2_drawdown_pct: 0.06,
  ma10_exit_enabled: true,
  max_hold_trading_days: 0,
  midday: Object.freeze({
    enabled: true,
    sentiment_buy_min: 58,
    sentiment_buy_max: 82,
    sentiment_buy_min_if_no_zb: 65,
    max_zb_rate: 0.35,
    min_vol_ratio_20d: 0.90,
    min_stock_score: 76,
    min_pct_chg: 1.5,
    max_pullback_from_high: 0.025,
    min_close_loc: 0.55,
    min_vwap_dev: -0.003,
    max_open_pct_if_red_candle: 0.04,
    min_open_ratio: 0.995,
  }),
});

export const BENCHMARK_CODES = Object.freeze(["000001", "000300", "399001", "399006", "000688"]);
export const MARKET_REGIME_INDICES = Object.freeze(["000001", "000300", "399006", "000688"]);
export const TRAILING_STAGE_ORDER = Object.freeze({ initial: 0, breakeven: 1, trailing_1: 2, trailing_2: 3 });
export const ATTACK_STAGES = new Set(["刚启动", "走强"]);

function toPlainDecimalString(num) {
  if (!Number.isFinite(num)) return "0";
  // Match Python str(float) precision without binary float noise at the 16th digit
  const s = Number(num).toPrecision(15);
  if (!s.includes("e") && !s.includes("E")) {
    return s;
  }
  const [mantissa, expStr] = s.toLowerCase().split("e");
  const exp = parseInt(expStr, 10);
  const neg = mantissa.startsWith("-");
  const unsigned = neg ? mantissa.slice(1) : mantissa;
  const [intPart, fracPart = ""] = unsigned.split(".");
  const digits = intPart + fracPart;
  const decPos = intPart.length + exp;
  let out;
  if (decPos <= 0) {
    out = "0." + "0".repeat(-decPos) + digits;
  } else if (decPos >= digits.length) {
    out = digits + "0".repeat(decPos - digits.length);
  } else {
    out = digits.slice(0, decPos) + "." + digits.slice(decPos);
  }
  return neg ? "-" + out : out;
}

/**
 * Exact Decimal ROUND_HALF_UP matching Python's ashare.sources.market.round_half_up.
 */
export function roundHalfUp(value, ndigits = 2) {
  const num = Number(value);
  if (!Number.isFinite(num)) return 0;
  const raw = toPlainDecimalString(num);
  const neg = raw.startsWith("-");
  const body = neg ? raw.slice(1) : raw;
  const [intStr, fracStr = ""] = body.split(".");
  const padded = fracStr.padEnd(ndigits + 2, "0");
  const keepFrac = ndigits > 0 ? padded.slice(0, ndigits) : "";
  const nextDigit = parseInt(padded[ndigits] || "0", 10);

  let scaled = BigInt((intStr || "0") + keepFrac);
  if (nextDigit >= 5) {
    scaled += 1n;
  }
  if (scaled === 0n) return 0;
  const scaleStr = scaled.toString();
  let formatted;
  if (ndigits <= 0) {
    formatted = scaleStr;
  } else if (scaleStr.length <= ndigits) {
    formatted = "0." + "0".repeat(ndigits - scaleStr.length) + scaleStr;
  } else {
    const splitAt = scaleStr.length - ndigits;
    formatted = scaleStr.slice(0, splitAt) + "." + scaleStr.slice(splitAt);
  }
  return Number((neg ? "-" : "") + formatted);
}

export function validateCapitalInput(raw) {
  if (raw === null || raw === undefined) {
    return { ok: false, value: null, error: "请输入大于 0 的本金金额" };
  }
  const s = String(raw).trim().replace(/,/g, "");
  if (!s) {
    return { ok: false, value: null, error: "请输入大于 0 的本金金额" };
  }
  const num = Number(s);
  if (!Number.isFinite(num) || num <= 0) {
    return { ok: false, value: null, error: "本金必须是大于 0 的有效数字" };
  }
  if (num > 1e11) {
    return { ok: false, value: null, error: "输入金额超出合理范围" };
  }
  return { ok: true, value: roundHalfUp(num, 2), error: "" };
}

export function buildEtfFeesCfg(feesCfg) {
  return {
    ...(feesCfg || {}),
    sell_stamp_duty_rate: 0.0,
    transfer_fee_rate: 0.0,
  };
}

export function calcBuyFee(gross, feesCfg) {
  if (gross <= 0) {
    return { commission: 0.0, transfer_fee: 0.0, total: 0.0 };
  }
  const rC = Number(feesCfg.commission_rate ?? 0.0005);
  const cMin = Number(feesCfg.commission_min ?? 5.0);
  const rT = Number(feesCfg.transfer_fee_rate ?? 0.00001);
  const comm = Math.max(roundHalfUp(gross * rC, 2), cMin);
  const transfer = roundHalfUp(gross * rT, 2);
  return {
    commission: comm,
    transfer_fee: transfer,
    total: roundHalfUp(comm + transfer, 2),
  };
}

export function calcSellFee(gross, feesCfg) {
  if (gross <= 0) {
    return { commission: 0.0, transfer_fee: 0.0, stamp_duty: 0.0, total: 0.0 };
  }
  const rC = Number(feesCfg.commission_rate ?? 0.0005);
  const cMin = Number(feesCfg.commission_min ?? 5.0);
  const rT = Number(feesCfg.transfer_fee_rate ?? 0.00001);
  const rS = Number(feesCfg.sell_stamp_duty_rate ?? 0.0005);
  const comm = Math.max(roundHalfUp(gross * rC, 2), cMin);
  const transfer = roundHalfUp(gross * rT, 2);
  const stamp = roundHalfUp(gross * rS, 2);
  return {
    commission: comm,
    transfer_fee: transfer,
    stamp_duty: stamp,
    total: roundHalfUp(comm + transfer + stamp, 2),
  };
}

export function roundtripFeePct(gross, feesCfg) {
  if (gross <= 0) return Infinity;
  const totalFee = calcBuyFee(gross, feesCfg).total + calcSellFee(gross, feesCfg).total;
  return totalFee / gross;
}

export function calcMinEconomicAmount(feesCfg) {
  const fMax = Number(feesCfg.max_roundtrip_fee_pct ?? 0.0040);
  const cMin = Number(feesCfg.commission_min ?? 5.0);
  const rC = Number(feesCfg.commission_rate ?? 0.0005);
  const rT = Number(feesCfg.transfer_fee_rate ?? 0.00001);
  const rS = Number(feesCfg.sell_stamp_duty_rate ?? 0.0005);

  // Free-5 ("免5") fast path: if proportional roundtrip rate already satisfies fMax, return 1 cleanly
  if (cMin <= 0) {
    const propRt = 2 * rC + 2 * rT + rS;
    if (propRt <= fMax + 1e-12) {
      return 1;
    }
  }

  let lo = 1;
  let hi = Math.max(10000, Math.floor((2 * cMin) / Math.max(fMax - (2 * rT + rS), 1e-6)) + 500);
  let guard = 0;
  while (roundtripFeePct(hi, feesCfg) > fMax + 1e-12 && guard < 30) {
    hi *= 2;
    guard += 1;
  }
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2);
    if (roundtripFeePct(mid, feesCfg) <= fMax + 1e-12) {
      hi = mid;
    } else {
      lo = mid + 1;
    }
  }
  return lo;
}

export function maxAffordableLots(bufferedPrice, budget, feesCfg, lotSize = 100) {
  if (bufferedPrice <= 0 || budget <= 0) return 0;
  let lots = Math.floor(budget / (bufferedPrice * lotSize));
  while (lots > 0) {
    const shares = lots * lotSize;
    const gross = roundHalfUp(shares * bufferedPrice, 2);
    if (gross + calcBuyFee(gross, feesCfg).total <= budget + 1e-9) {
      return shares;
    }
    lots -= 1;
  }
  return 0;
}

export function computeMarketRegime(
  indexMaInputs,
  { attackMinAbove = 2, deepBearMaWindow = 60, deepBearAttackMinAbove = 3 } = {}
) {
  const details = {};
  let aboveCount = 0;
  let totalCount = 0;
  let aboveMa60Count = 0;
  let ma60TotalCount = 0;
  const ma60Win = Math.max(20, Number(deepBearMaWindow || 60));
  for (const [code, item] of Object.entries(indexMaInputs || {})) {
    const prior = (item?.prior_closes || item?.priorCloses || []).map(Number).filter(v => Number.isFinite(v) && v > 0);
    const curClose = Number(item?.current_close ?? item?.currentClose ?? 0);
    if (prior.length < 19 || !Number.isFinite(curClose) || curClose <= 0) continue;
    const win = [...prior.slice(-19), curClose];
    const ma20 = roundHalfUp(win.reduce((a, b) => a + b, 0) / 20.0, 4);
    const above = ma20 > 0 && curClose > ma20;
    if (above) aboveCount += 1;
    totalCount += 1;
    const det = {
      close: roundHalfUp(curClose, 2),
      ma20,
      above_ma20: above,
    };
    if (prior.length >= ma60Win - 1) {
      const win60 = [...prior.slice(-(ma60Win - 1)), curClose];
      const ma60 = roundHalfUp(win60.reduce((a, b) => a + b, 0) / ma60Win, 4);
      const above60 = ma60 > 0 && curClose > ma60;
      if (above60) aboveMa60Count += 1;
      ma60TotalCount += 1;
      det.ma60 = ma60;
      det.above_ma60 = above60;
    }
    details[String(code)] = det;
  }
  if (totalCount <= 0) {
    return {
      regime: "bear",
      regime_code: 0,
      above_count: 0,
      total_count: 0,
      above_ma60_count: 0,
      ma60_total_count: 0,
      deep_bear_active: false,
      required_above: Number(attackMinAbove),
      label: "退潮空头",
      details,
    };
  }
  const deepBearActive = ma60TotalCount >= 3 && aboveMa60Count === 0;
  const requiredAbove = deepBearActive
    ? Math.max(Number(attackMinAbove), Number(deepBearAttackMinAbove))
    : Number(attackMinAbove);
  let regime = "bear";
  let regimeCode = 0;
  let label = "退潮空头";
  if (aboveCount >= requiredAbove) {
    regime = "attack";
    regimeCode = 2;
    label = "进攻期";
  } else if (aboveCount >= 1) {
    regime = "caution";
    regimeCode = 1;
    label = deepBearActive ? "深熊观望" : "偏弱观望";
  }
  return {
    regime,
    regime_code: regimeCode,
    above_count: aboveCount,
    total_count: totalCount,
    above_ma60_count: aboveMa60Count,
    ma60_total_count: ma60TotalCount,
    deep_bear_active: deepBearActive,
    required_above: requiredAbove,
    label,
    details,
  };
}

export function resolveEffectiveMaxPositions({
  baseMaxPositions = 2,
  regime = "attack",
  liveCycleDd = 0,
  buyPaused = false,
  drawdownMode = "cooldown",
  riskCfg = {},
} = {}) {
  const sizingMode = String(riskCfg?.sizing_mode || "small_cap_monotonic").trim();
  const cautionDd = Number(riskCfg?.caution_drawdown_pct ?? 0.08);
  const maxDd = Number(riskCfg?.max_drawdown_pause_pct ?? 0.15);
  const normalSingle = Number(riskCfg?.normal_single_position_max_pct ?? riskCfg?.elastic_single_lot_max_equity_pct ?? 0.65);
  const defTotal = Number(riskCfg?.defensive_max_total_exposure_pct ?? 0.50);
  const defSingle = Number(riskCfg?.defensive_max_single_position_pct ?? 0.50);
  const baseMax = Number(baseMaxPositions) === 1 ? 1 : 2;

  if (buyPaused) {
    return {
      effective_max_positions: 0,
      defensive_single_slot: false,
      max_total_exposure_pct: 0.0,
      max_single_position_pct: 0.0,
      blocked_reason: "回撤熔断冷静期中，暂停新开仓",
    };
  }
  if (regime !== "attack") {
    const msg =
      regime === "bear"
        ? "四大指数全线跌破20日线，退潮空头期空仓观望"
        : "核心指数站上20日线数量未达进攻门槛，偏弱观望不开新仓";
    return {
      effective_max_positions: 0,
      defensive_single_slot: false,
      max_total_exposure_pct: 0.0,
      max_single_position_pct: 0.0,
      blocked_reason: msg,
    };
  }
  const ddVal = Math.max(0.0, Number(liveCycleDd || 0));
  if (drawdownMode !== "off" && ddVal > maxDd + 1e-12) {
    return {
      effective_max_positions: 0,
      defensive_single_slot: false,
      max_total_exposure_pct: 0.0,
      max_single_position_pct: 0.0,
      blocked_reason: `本轮回撤${(ddVal * 100).toFixed(1)}%超15%红线，暂停新开仓`,
    };
  }

  if (sizingMode === "risk_budget") {
    if (drawdownMode === "off" || ddVal < 0.05 - 1e-12) {
      return { effective_max_positions: baseMax, defensive_single_slot: false, max_total_exposure_pct: 0.80, max_single_position_pct: 0.30, blocked_reason: "" };
    }
    if (ddVal < 0.08 - 1e-12) {
      return { effective_max_positions: baseMax, defensive_single_slot: false, max_total_exposure_pct: 0.60, max_single_position_pct: 0.25, blocked_reason: "" };
    }
    if (ddVal < 0.12 - 1e-12) {
      return { effective_max_positions: baseMax, defensive_single_slot: true, max_total_exposure_pct: 0.30, max_single_position_pct: 0.15, blocked_reason: "" };
    }
    return { effective_max_positions: baseMax, defensive_single_slot: true, max_total_exposure_pct: 0.15, max_single_position_pct: 0.10, blocked_reason: "" };
  }

  if (drawdownMode !== "off" && ddVal >= cautionDd - 1e-12) {
    return {
      effective_max_positions: 1,
      defensive_single_slot: true,
      max_total_exposure_pct: Math.min(1.0, defTotal),
      max_single_position_pct: Math.min(1.0, defSingle, defTotal),
      blocked_reason: "",
    };
  }
  return {
    effective_max_positions: baseMax,
    defensive_single_slot: false,
    max_total_exposure_pct: 1.0,
    max_single_position_pct: baseMax === 1 ? 1.0 : Math.min(1.0, normalSingle),
    blocked_reason: "",
  };
}

export function updateTrailingStop({
  avgCost,
  peakPrice,
  currentStopLoss,
  currentStage = "initial",
  strategyCfg = {},
} = {}) {
  const curSl = roundHalfUp(Number(currentStopLoss || 0), 2);
  const curS = Object.prototype.hasOwnProperty.call(TRAILING_STAGE_ORDER, currentStage) ? currentStage : "initial";
  const cost = Number(avgCost || 0);
  const peak = Number(peakPrice || 0);
  if (cost <= 0 || peak <= 0) {
    return { stop_loss: curSl, trailing_stage: curS, ratcheted: false };
  }

  const beTrig = Number(strategyCfg?.breakeven_trigger_pct ?? 0.06);
  const beBuf = Number(strategyCfg?.breakeven_buffer_pct ?? 0.002);
  const t1Trig = Number(strategyCfg?.trailing_tier1_trigger_pct ?? 0.10);
  const t1Dd = Number(strategyCfg?.trailing_tier1_drawdown_pct ?? 0.07);
  const t1Lock = Number(strategyCfg?.trailing_tier1_min_lock_pct ?? 0.02);
  const t2Trig = Number(strategyCfg?.trailing_tier2_trigger_pct ?? 0.20);
  const t2Dd = Number(strategyCfg?.trailing_tier2_drawdown_pct ?? 0.06);

  const gain = peak / cost - 1.0;
  let candSl = curSl;
  let candStage = "initial";

  if (gain >= t2Trig - 1e-12) {
    candSl = roundHalfUp(peak * (1.0 - t2Dd), 2);
    candStage = "trailing_2";
  } else if (gain >= t1Trig - 1e-12) {
    candSl = roundHalfUp(Math.max(cost * (1.0 + t1Lock), peak * (1.0 - t1Dd)), 2);
    candStage = "trailing_1";
  } else if (gain >= beTrig - 1e-12) {
    candSl = roundHalfUp(cost * (1.0 + beBuf), 2);
    candStage = "breakeven";
  }

  const newSl = Math.max(curSl, candSl);
  const newStage = TRAILING_STAGE_ORDER[candStage] > TRAILING_STAGE_ORDER[curS] ? candStage : curS;
  const ratcheted = newSl > curSl + 1e-9 || TRAILING_STAGE_ORDER[newStage] > TRAILING_STAGE_ORDER[curS];
  return { stop_loss: newSl, trailing_stage: newStage, ratcheted };
}

export function classifyStopExit(trailingStage, { isGapOpen = false } = {}) {
  const stage = String(trailingStage || "initial");
  if (stage === "trailing_1" || stage === "trailing_2") {
    return { triggerSource: "trailing_profit", reason: isGapOpen ? "跳空移动止盈" : "盘中触及移动止盈" };
  }
  if (stage === "breakeven") {
    return { triggerSource: "breakeven_exit", reason: isGapOpen ? "跳空保本离场" : "盘中触及保本线" };
  }
  return { triggerSource: "stop_loss", reason: isGapOpen ? "跳空低开止损" : "盘中触及止损" };
}

export function calcSingleOrderSize(
  refPrice,
  {
    remainingCash,
    remainingSlots,
    totalEquity,
    accountCfg = DEFAULT_ACCOUNT_CFG,
    priceDecimals = 2,
    maxSinglePositionPct = null,
    maxTotalExposurePct = null,
    currentExposureValue = 0.0,
    frozenPendingBuyCash = 0.0,
    sameStockExposureValue = 0.0,
    stopLossPrice = 0.0,
    maxBuyPrice = 0.0,
    limitCeilingPrice = 0.0,
    sizingMode = null,
  }
) {
  const feesCfg = accountCfg.fees;
  const riskCfg = accountCfg.risk || DEFAULT_ACCOUNT_CFG.risk;
  const effMode = String(sizingMode || riskCfg.sizing_mode || "small_cap_monotonic").trim();
  const elasticPct = Number(riskCfg.elastic_single_lot_max_equity_pct ?? 0.65);
  const riskBudgetPct = Number(riskCfg.risk_budget_pct_per_trade ?? 0.01);
  const lotSize = Number(accountCfg.lot_size ?? 100);
  const slip = Number(feesCfg.slippage_one_way_pct ?? 0.0010);
  const fMax = Number(feesCfg.max_roundtrip_fee_pct ?? 0.0040);
  const aMin = calcMinEconomicAmount(feesCfg);

  const availableCash = roundHalfUp(Math.max(0.0, Number(remainingCash || 0) - Number(frozenPendingBuyCash || 0)), 2);

  const reject = (code, msg, rtPct = Infinity) => ({
    eligible: false,
    shares: 0,
    cash_needed: 0.0,
    available_cash: availableCash,
    rt_fee_pct: rtPct,
    consolidated: false,
    high_fee_warning: false,
    a_min: aMin,
    blocked_code: code,
    reason: msg,
  });

  if (Number(remainingSlots) <= 0 || availableCash <= 0 || Number(refPrice) <= 0) {
    return reject("NO_SLOT_OR_CASH", "当前无可开仓名额或资金");
  }

  const eq = Math.max(Number(totalEquity || 0), 0.0);
  const curExp = Math.max(Number(currentExposureValue || 0), 0.0);
  const frozenBuy = Math.max(Number(frozenPendingBuyCash || 0), 0.0);
  const sameExp = Math.max(Number(sameStockExposureValue || 0), 0.0);

  let roomTotal = availableCash;
  if (maxTotalExposurePct !== null && maxTotalExposurePct !== undefined) {
    const maxTotalYuan = roundHalfUp(eq * Number(maxTotalExposurePct), 2);
    if (curExp >= maxTotalYuan - 1e-6) {
      return reject(
        "OVER_DEFENSIVE_EXPOSURE",
        `当前持仓已达/超过总仓上限(${(Number(maxTotalExposurePct) * 100).toFixed(0)}%)，禁止超限增仓（已有超限持仓按风控线持有或由用户自行决定是否减仓）`
      );
    }
    roomTotal = roundHalfUp(Math.max(0.0, maxTotalYuan - curExp - frozenBuy), 2);
  }

  const capSingle =
    maxSinglePositionPct !== null && maxSinglePositionPct !== undefined
      ? roundHalfUp(Math.max(0.0, eq * Number(maxSinglePositionPct) - sameExp), 2)
      : availableCash;

  const effectiveBudget = roundHalfUp(Math.min(availableCash, roomTotal, capSingle), 2);
  if (effectiveBudget <= 0) {
    return reject("EXPOSURE_CAP_REACHED", "剩余仓位上限不足，暂停新增");
  }

  const dec = Number.isInteger(priceDecimals) && priceDecimals >= 2 && priceDecimals <= 4 ? priceDecimals : 2;
  let pBuf = roundHalfUp(Number(refPrice) * (1.0 + slip), dec);
  if (Number(limitCeilingPrice || 0) > 0) {
    pBuf = roundHalfUp(Math.max(pBuf, Number(limitCeilingPrice)), dec);
  }

  if (effMode === "risk_budget") {
    const worstBuyPx = roundHalfUp(Math.max(pBuf, Number(maxBuyPrice || 0)), dec);
    const slPx = roundHalfUp(Number(stopLossPrice || 0), dec);
    if (slPx <= 0 || slPx >= worstBuyPx - 1e-6) {
      return reject("INVALID_STOP_LOSS", "严格风险预算模式要求止损价必须存在且低于允许的最高含滑点买价");
    }
    const stopSellPx = roundHalfUp(slPx * (1.0 - slip), dec);
    const riskBudgetYuan = roundHalfUp(eq * riskBudgetPct, 2);

    let shares = maxAffordableLots(worstBuyPx, effectiveBudget, feesCfg, lotSize);
    let plannedLoss = 0.0;
    while (shares >= lotSize) {
      const bGross = roundHalfUp(shares * worstBuyPx, 2);
      const bFee = calcBuyFee(bGross, feesCfg).total;
      const sGross = roundHalfUp(shares * stopSellPx, 2);
      const sFee = calcSellFee(sGross, feesCfg).total;
      const lossTry = roundHalfUp(bGross + bFee - (sGross - sFee), 2);
      if (lossTry <= riskBudgetYuan + 1e-9 && bGross + bFee <= effectiveBudget + 1e-9) {
        plannedLoss = lossTry;
        break;
      }
      shares -= lotSize;
    }

    if (shares < lotSize) {
      return reject(
        "RISK_BUDGET_LOT_EXCEEDED",
        `按最高成交价${worstBuyPx.toFixed(dec)}与止损${slPx.toFixed(dec)}测算，一手计划损失超过风险预算${riskBudgetYuan.toFixed(2)}元或单股上限`
      );
    }

    const grossWorst = roundHalfUp(shares * worstBuyPx, 2);
    const rtPct = roundtripFeePct(grossWorst, feesCfg);
    const highFeeWarning = rtPct > fMax + 1e-12;
    if (highFeeWarning && eq >= aMin) {
      return reject(
        "FEE_CAP_EXCEEDED",
        `严格风控定额后金额${Math.round(grossWorst)}元往返费率${(rtPct * 100).toFixed(2)}%超上限${(fMax * 100).toFixed(2)}%`,
        Math.round(rtPct * 1e6) / 1e6
      );
    }
    const buyFeeWorst = calcBuyFee(grossWorst, feesCfg).total;
    const cashNeeded = roundHalfUp(grossWorst + buyFeeWorst, 2);
    return {
      eligible: true,
      shares,
      p_buf: worstBuyPx,
      worst_buy_px: worstBuyPx,
      cash_needed: cashNeeded,
      available_cash: availableCash,
      planned_loss: plannedLoss,
      risk_budget_yuan: riskBudgetYuan,
      rt_fee_pct: Math.round(rtPct * 1e6) / 1e6,
      consolidated: false,
      high_fee_warning: highFeeWarning,
      a_min: aMin,
      blocked_code: "",
      reason: "",
    };
  }

  if (eq >= aMin && availableCash < aMin - 1e-9) {
    return reject(
      "FRAGMENT_CASH",
      `可用现金${Math.round(availableCash)}元低于最低经济成交额${aMin}元，不开碎片仓`
    );
  }
  if (eq >= aMin && effectiveBudget < aMin - 1e-9) {
    return reject(
      "DEFENSIVE_FEE_CAP",
      `当前仓位上限${Math.round(effectiveBudget)}元低于最低经济成交额${aMin}元（往返费率>${(fMax * 100).toFixed(2)}%），本阶段自动空仓观望（免5券商可在设置调整最低佣金）`
    );
  }

  const slots = Math.max(Number(remainingSlots), 1);
  const budgetSplit = roundHalfUp(Math.min(availableCash / slots, effectiveBudget), 2);
  let shares = maxAffordableLots(pBuf, budgetSplit, feesCfg, lotSize);
  let consolidated = false;

  if (slots > 1 && (shares < lotSize || roundHalfUp(shares * refPrice, 2) < aMin)) {
    let elasticLots = 1;
    while (elasticLots < 1000 && roundHalfUp(elasticLots * lotSize * refPrice, 2) < aMin) {
      elasticLots += 1;
    }
    const elasticShares = elasticLots * lotSize;
    const elasticGrossBuf = roundHalfUp(elasticShares * pBuf, 2);
    const elasticCash = roundHalfUp(elasticGrossBuf + calcBuyFee(elasticGrossBuf, feesCfg).total, 2);
    const elasticGrossRef = roundHalfUp(elasticShares * refPrice, 2);
    const elasticRt = roundtripFeePct(elasticGrossRef, feesCfg);
    const hardSingleCap = roundHalfUp(Math.min(eq * elasticPct, effectiveBudget), 2);
    const leftover = roundHalfUp(availableCash - elasticCash, 2);

    if (
      elasticCash <= availableCash + 1e-9 &&
      elasticCash <= hardSingleCap + 1e-9 &&
      leftover >= aMin &&
      (elasticRt <= fMax + 1e-12 || eq < aMin)
    ) {
      shares = elasticShares;
      consolidated = false;
    } else if (effectiveBudget >= aMin || eq < aMin) {
      const boundedCap = roundHalfUp(Math.min(availableCash, hardSingleCap), 2);
      shares = maxAffordableLots(pBuf, boundedCap, feesCfg, lotSize);
      consolidated = shares >= lotSize && availableCash - roundHalfUp(shares * pBuf, 2) < aMin;
    }
  }

  if (shares < lotSize) {
    const oneLotCost = roundHalfUp(lotSize * pBuf + calcBuyFee(roundHalfUp(lotSize * pBuf, 2), feesCfg).total, 2);
    const rejectCap = slots > 1 ? roundHalfUp(Math.min(effectiveBudget, eq * elasticPct), 2) : effectiveBudget;
    if (oneLotCost > rejectCap + 1e-9 && oneLotCost <= availableCash + 1e-9) {
      return reject(
        "EXCEEDS_SINGLE_CAP",
        `一手需约${Math.round(oneLotCost)}元超过单股/防御仓位上限${Math.round(rejectCap)}元，严守仓位红线不超配`
      );
    }
    return reject("INSUFFICIENT_FOR_ONE_LOT", "可用现金不足买入一手（含滑点与佣金）");
  }

  const grossRef = roundHalfUp(shares * refPrice, 2);
  const rtPct = roundtripFeePct(grossRef, feesCfg);
  const highFeeWarning = rtPct > fMax + 1e-12;

  if (highFeeWarning && eq >= aMin) {
    return reject(
      "FEE_CAP_EXCEEDED",
      `单笔投入${Math.round(grossRef)}元往返费率${(rtPct * 100).toFixed(2)}%超${(fMax * 100).toFixed(2)}%上限`,
      Math.round(rtPct * 1e6) / 1e6
    );
  }

  const grossBuf = roundHalfUp(shares * pBuf, 2);
  const cashNeeded = roundHalfUp(grossBuf + calcBuyFee(grossBuf, feesCfg).total, 2);
  if (cashNeeded > effectiveBudget + 1e-9) {
    return reject("EXCEEDS_SINGLE_CAP", `单笔资金${Math.round(cashNeeded)}元超过仓位上限${Math.round(effectiveBudget)}元`);
  }
  return {
    eligible: true,
    shares,
    cash_needed: cashNeeded,
    available_cash: availableCash,
    rt_fee_pct: Math.round(rtPct * 1e6) / 1e6,
    consolidated,
    high_fee_warning: highFeeWarning,
    a_min: aMin,
    blocked_code: "",
    reason: "",
  };
}

export function buildEffectiveAccountCfg(userSettings = {}, accountDefaults = DEFAULT_ACCOUNT_CFG) {
  const baseFees = accountDefaults.fees || DEFAULT_ACCOUNT_CFG.fees;
  const rC = Math.max(0, Number(userSettings.commissionRate ?? baseFees.commission_rate));
  const cMin = Math.max(0, Number(userSettings.commissionMin ?? baseFees.commission_min));
  const rT = Number(baseFees.transfer_fee_rate ?? 0.00001);
  const rS = Number(baseFees.sell_stamp_duty_rate ?? 0.0005);
  const minTheo = 2 * rC + 2 * rT + rS;
  const fMax = Math.max(Number(baseFees.max_roundtrip_fee_pct ?? 0.0040), roundHalfUp(minTheo + 0.0010, 6));
  return {
    max_positions: Math.min(2, Math.max(1, parseInt(userSettings.maxPositions ?? accountDefaults.max_positions ?? 2, 10) || 2)),
    lot_size: Number(accountDefaults.lot_size ?? 100),
    fees: {
      commission_rate: rC,
      commission_min: cMin,
      transfer_fee_rate: rT,
      sell_stamp_duty_rate: rS,
      max_roundtrip_fee_pct: fMax,
      slippage_one_way_pct: Number(baseFees.slippage_one_way_pct ?? 0.0010),
    },
    rules: {
      st_limit_change_date: String((accountDefaults.rules || {}).st_limit_change_date || "2026-07-06"),
    },
    risk: {
      sizing_mode: String(userSettings.sizingMode || (accountDefaults.risk || {}).sizing_mode || "small_cap_monotonic"),
      elastic_single_lot_max_equity_pct: Number((accountDefaults.risk || {}).elastic_single_lot_max_equity_pct ?? 0.65),
      normal_single_position_max_pct: Number((accountDefaults.risk || {}).normal_single_position_max_pct ?? 0.65),
      defensive_max_total_exposure_pct: Number((accountDefaults.risk || {}).defensive_max_total_exposure_pct ?? 0.50),
      defensive_max_single_position_pct: Number((accountDefaults.risk || {}).defensive_max_single_position_pct ?? 0.50),
      caution_drawdown_pct: Number((accountDefaults.risk || {}).caution_drawdown_pct ?? 0.08),
      max_drawdown_pause_pct: Number((accountDefaults.risk || {}).max_drawdown_pause_pct ?? 0.15),
      cooldown_trading_days: Number((accountDefaults.risk || {}).cooldown_trading_days ?? 10),
      resume_min_sentiment: Number((accountDefaults.risk || {}).resume_min_sentiment ?? 50.0),
      resume_require_attack_regime: Boolean((accountDefaults.risk || {}).resume_require_attack_regime ?? true),
      risk_budget_pct_per_trade: Number((accountDefaults.risk || {}).risk_budget_pct_per_trade ?? 0.01),
    },
  };
}

export function calcLimitPrices(prevClose, code, isSt = false, tradeDate = "", stChangeDate = "2026-07-06", name = "") {
  const pc = Number(prevClose);
  if (!Number.isFinite(pc) || pc <= 0) {
    return { limitDown: 0.0, limitUp: 0.0 };
  }
  const c = String(code || "").trim().slice(-6);
  let pct = 0.10;
  let dec = 2;
  if (isEtfCode(c)) {
    pct = isEtf20Pct(c, name) ? 0.20 : 0.10;
    dec = 3;
  } else if (c.startsWith("30") || c.startsWith("68")) {
    pct = 0.20;
  } else if (c.startsWith("4") || c.startsWith("8") || c.startsWith("92")) {
    pct = 0.30;
  } else if (isSt) {
    pct = tradeDate && tradeDate >= stChangeDate ? 0.10 : 0.05;
  }
  return {
    limitDown: roundHalfUp(pc * (1.0 - pct), dec),
    limitUp: roundHalfUp(pc * (1.0 + pct), dec),
  };
}

export function calcTradeLevels({
  refPrice,
  prevClose,
  code,
  ma5 = 0,
  strategyCfg = {},
  tradeDate = "",
  stChangeDate = "2026-07-06",
  name = "",
  limitUpOverride = 0,
  limitDownOverride = 0,
}) {
  const dec = isEtfCode(code) ? 3 : 2;
  const fallback = calcLimitPrices(prevClose, code, false, tradeDate, stChangeDate, name);
  const limitUp = Number(limitUpOverride) > 0 ? roundHalfUp(Number(limitUpOverride), dec) : fallback.limitUp;
  const limitDown = Number(limitDownOverride) > 0 ? roundHalfUp(Number(limitDownOverride), dec) : fallback.limitDown;
  const maxBuyPrice = Math.min(roundHalfUp(refPrice * 1.015, dec), roundHalfUp(limitUp * 0.99, dec));
  const minStop = Number(strategyCfg.stop_loss_min_pct ?? 0.03);
  const maxStop = Number(strategyCfg.stop_loss_max_pct ?? 0.06);
  const tpMode = String(strategyCfg.take_profit_mode || "").trim().toLowerCase();
  const tpPct = Number(strategyCfg.take_profit_pct ?? (tpMode === "trailing" ? 0.0 : 0.08));
  const bePct = Number(strategyCfg.breakeven_trigger_pct ?? 0.06);

  const lowerBound = refPrice * (1.0 - maxStop);
  const upperBound = refPrice * (1.0 - minStop);
  const ma5Stop = ma5 > 0 ? ma5 * 0.99 : lowerBound;
  const stopLoss = roundHalfUp(Math.min(Math.max(lowerBound, ma5Stop), upperBound), dec);
  const takeProfit = tpMode === "trailing" || tpPct <= 0 ? 0.0 : roundHalfUp(refPrice * (1.0 + tpPct), dec);
  const breakevenTriggerPrice = roundHalfUp(refPrice * (1.0 + bePct), dec);

  return { limitDown, limitUp, maxBuyPrice, stopLoss, takeProfit, breakevenTriggerPrice };
}

export function computeCorporateActionAdjustment({
  shares,
  avgCost,
  lastClose,
  prevClose,
  stopLoss,
  takeProfit,
  peakPrice = 0,
  divEvent = null,
}) {
  const oldShares = Number(shares);
  if (!Number.isFinite(oldShares) || oldShares <= 0) return null;

  const lc = Number(lastClose || 0);
  const pc = Number(prevClose || 0);
  const hasGap = lc > 0 && pc > 0 && lc - pc > 0.005;
  let ev = divEvent;
  if (!ev && !hasGap) return null;

  let cashPs = 0;
  let stockPs = 0;
  let cashDivTotal = 0;
  let newShares = oldShares;
  let exFactor = 1.0;
  let isGapFallback = false;

  if (ev) {
    cashPs = Number(ev.cash_div_per_share ?? ev.cashDivPerShare ?? 0);
    stockPs = Number(ev.stock_div_per_share ?? ev.stockDivPerShare ?? 0);
    if (cashPs <= 0 && stockPs <= 0) {
      if (!hasGap) return null;
      ev = null;
    } else {
      cashDivTotal = roundHalfUp(oldShares * cashPs, 2);
      newShares = Math.trunc(roundHalfUp(oldShares * (1.0 + stockPs), 0));
      if (pc > 0 && lc > 0) {
        exFactor = pc / lc;
      } else {
        exFactor = 1.0 + stockPs > 0 ? 1.0 / (1.0 + stockPs) : 1.0;
      }
      isGapFallback = false;
    }
  }

  if (!ev) {
    exFactor = pc / lc;
    if (!(exFactor >= 0.05 && exFactor < 1.0)) return null;
    cashPs = 0;
    stockPs = 0;
    cashDivTotal = roundHalfUp((lc - pc) * oldShares, 2);
    newShares = oldShares;
    isGapFallback = true;
  }

  const newAvgCost = roundHalfUp(
    Math.max(0.01, (Number(avgCost) * oldShares - cashDivTotal) / Math.max(newShares, 1)),
    4
  );
  const newStopLoss = Number(stopLoss) > 0 ? roundHalfUp(Number(stopLoss) * exFactor, 2) : 0.0;
  const newTakeProfit = Number(takeProfit) > 0 ? roundHalfUp(Number(takeProfit) * exFactor, 2) : 0.0;
  const newPeakPrice = Number(peakPrice) > 0 ? roundHalfUp(Number(peakPrice) * exFactor, 2) : 0.0;
  const newLastClose = pc > 0 ? roundHalfUp(pc, 2) : roundHalfUp(lc, 2);

  return {
    applied: true,
    newShares,
    deltaShares: newShares - oldShares,
    cashDivTotal,
    newAvgCost,
    newStopLoss,
    newTakeProfit,
    newPeakPrice,
    newLastClose,
    exFactor,
    cashPerShare: cashPs,
    stockPerShare: stockPs,
    isGapFallback,
  };
}

export function initLocalAccount(capital, asOfDate, lastSettledDate = "") {
  const valid = validateCapitalInput(capital);
  if (!valid.ok) {
    throw new Error(valid.error);
  }
  const cap = valid.value;
  return {
    schemaVersion: 1,
    createdDate: asOfDate,
    asOfDate,
    lastSettledDate: String(lastSettledDate || ""),
    initialCapital: cap,
    cash: cap,
    totalSharesUnits: cap,
    unitNav: 1.0,
    peakUnitNav: 1.0,
    allTimePeakUnitNav: 1.0,
    currentDrawdownPct: 0.0,
    globalDrawdownPct: 0.0,
    buyPaused: false,
    pauseReason: "",
    pauseTradingDays: 0,
    pauseEventsCount: 0,
    resumeEventsCount: 0,
    unlockedAt: null,
    benchmarkBaseCloses: {},
    positions: [],
    pendingOrders: [],
    trades: [],
    navHistory: [],
  };
}

function ensureLocalRiskFields(account) {
  const unitNav = Number(account.unitNav || 1.0);
  const peakNav = Number(account.peakUnitNav || 1.0);
  const allTime = Math.max(Number(account.allTimePeakUnitNav || 0), peakNav, unitNav);
  account.allTimePeakUnitNav = Number(allTime.toFixed(6));
  account.globalDrawdownPct = allTime > 0 ? Number(Math.max(0, (allTime - unitNav) / allTime).toFixed(6)) : 0.0;
  if (!Number.isFinite(Number(account.pauseTradingDays))) account.pauseTradingDays = 0;
  if (!Number.isFinite(Number(account.pauseEventsCount))) account.pauseEventsCount = 0;
  if (!Number.isFinite(Number(account.resumeEventsCount))) account.resumeEventsCount = 0;
}

function ensureLocalPosTrailingFields(pos) {
  if (!Number.isFinite(Number(pos.peakPrice)) || Number(pos.peakPrice) <= 0) {
    pos.peakPrice = roundHalfUp(Math.max(Number(pos.avgCost || 0), Number(pos.lastClose || 0)), 2);
  }
  if (!pos.trailingStage) {
    pos.trailingStage = "initial";
  }
}

function recomputeLocalNav(account, priceByCode = null, maxDrawdownPausePct = 0.15, updatePause = false) {
  let mv = 0;
  for (const pos of account.positions || []) {
    const px = Number((priceByCode && priceByCode[pos.code]) || pos.lastClose || pos.avgCost);
    mv += Number(pos.shares) * px;
  }
  const marketValue = roundHalfUp(mv, 2);
  const cash = roundHalfUp(Number(account.cash || 0), 2);
  const totalEquity = roundHalfUp(cash + marketValue, 2);
  const units = Number(account.totalSharesUnits || 0);
  const unitNav = units > 0 ? Number((totalEquity / units).toFixed(6)) : 1.0;
  const peakUnitNav = Math.max(Number(account.peakUnitNav || 1.0), unitNav);
  const ddPct = peakUnitNav > 0 ? Number(Math.max(0, (peakUnitNav - unitNav) / peakUnitNav).toFixed(6)) : 0.0;
  const allTimePeak = Math.max(Number(account.allTimePeakUnitNav || 0), peakUnitNav, unitNav);
  const globalDd = allTimePeak > 0 ? Number(Math.max(0, (allTimePeak - unitNav) / allTimePeak).toFixed(6)) : 0.0;

  account.cash = cash;
  account.unitNav = unitNav;
  account.peakUnitNav = peakUnitNav;
  account.allTimePeakUnitNav = Number(allTimePeak.toFixed(6));
  account.currentDrawdownPct = ddPct;
  account.globalDrawdownPct = globalDd;

  if (updatePause && ddPct > maxDrawdownPausePct && !account.buyPaused) {
    account.buyPaused = true;
    account.pauseTradingDays = 0;
    account.pauseEventsCount = Number(account.pauseEventsCount || 0) + 1;
    account.pauseReason = `个人模拟账净值回撤${(ddPct * 100).toFixed(2)}%超15%红线，已暂停新买入`;
  }
  return { cash, marketValue, totalEquity, unitNav, peakUnitNav, allTimePeakUnitNav: allTimePeak, drawdownPct: ddPct, globalDrawdownPct: globalDd };
}

function isMiddayRetreatSellConfirmed(quote) {
  if (!quote || typeof quote !== "object") return true;
  const price = Number(quote.price || quote.close || 0);
  const prevClose = Number(quote.prev_close || 0);
  const pctChg =
    quote.pct_chg !== undefined && quote.pct_chg !== null
      ? Number(quote.pct_chg)
      : price > 0 && prevClose > 0
        ? ((price - prevClose) / prevClose) * 100
        : null;
  const vwap = quote.vwap !== undefined && quote.vwap !== null && Number(quote.vwap) > 0 ? Number(quote.vwap) : null;
  if (pctChg === null && vwap === null) return true;
  if (pctChg !== null && pctChg < 0) return true;
  if (vwap !== null && price > 0 && price < vwap) return true;
  return false;
}

/**
 * Evaluate personalized 11:35 midday or 14:30 close_decision signals from capital-agnostic public Top 15 candidates.
 * Strictly follows: filter Top 15 by 1-lot affordability FIRST -> cap to Top 5 -> sequential greedy sizing.
 */
export function evaluateUserSignals({
  slot,
  latestData,
  trackedQuotes,
  localAccount,
  userSettings = {},
  accountDefaults = DEFAULT_ACCOUNT_CFG,
}) {
  const accountCfg = buildEffectiveAccountCfg(userSettings, accountDefaults);
  const feesCfg = accountCfg.fees;
  const lotSize = accountCfg.lot_size;
  const slip = feesCfg.slippage_one_way_pct;
  const maxPositions = accountCfg.max_positions;
  const maxDdPct = accountCfg.risk.max_drawdown_pause_pct;
  const aMin = calcMinEconomicAmount(feesCfg);

  const isMidday = slot === "midday";
  const middayEnabled = userSettings.enableMiddayTrading !== false;
  const isTradingSlot = slot === "close_decision" || (isMidday && middayEnabled);

  const candidates = Array.isArray(latestData?.candidates) ? latestData.candidates : [];
  const gates = latestData?.decision_gates || {};
  const quotesMap = trackedQuotes?.quotes_by_code || {};
  const boardsMap = trackedQuotes?.boards_by_code || {};
  const targetDate = String(latestData?.target_trade_date || "");

  const hasAccount = Boolean(localAccount && localAccount.initialCapital > 0);
  const positions = hasAccount ? (localAccount.positions || []) : [];
  const sameDayPending = hasAccount
    ? (localAccount.pendingOrders || []).filter(o => String(o.tradeDate || "") === targetDate)
    : [];
  const sameDayPendingBuys = sameDayPending.filter(o => String(o.side || "").toUpperCase() === "BUY");
  const sameDayPendingSellCodes = new Set(
    sameDayPending.filter(o => String(o.side || "").toUpperCase() === "SELL").map(o => String(o.code))
  );
  const pendingBuyCodes = sameDayPendingBuys.map(o => String(o.code));

  const availableCash = hasAccount ? Number(localAccount.cash || 0) : 0;
  const totalUnits = hasAccount ? Number(localAccount.totalSharesUnits || 0) : 0;
  const peakNav = hasAccount ? Number(localAccount.peakUnitNav || 1.0) : 1.0;

  // 1. Live position valuation & midday / 14:30 sell alerts (manual-confirm opt-in)
  let liveMv = 0;
  const sellAlerts = [];
  for (const pos of positions) {
    const q = quotesMap[pos.code];
    const suspended = Boolean(q && q.suspended);
    const livePrice = q && !suspended && Number(q.price || q.close) > 0
      ? Number(q.price || q.close)
      : Number(pos.lastClose || pos.avgCost);
    liveMv += Number(pos.shares) * livePrice;

    const rawSellable =
      pos.lastBuyDate && pos.lastBuyDate >= targetDate
        ? Number(pos.sellableShares || 0)
        : pos.buyDate < targetDate
        ? Number(pos.shares)
        : Number(pos.sellableShares || 0);
    const frozenSell = hasAccount ? getFrozenSellShares(localAccount, pos.code) : 0;
    const sellable = Math.max(0, rawSellable - frozenSell);
    if (isTradingSlot && sellable > 0 && !suspended && !gates.sell_cutoff_hit && !sameDayPendingSellCodes.has(pos.code)) {
      let reason = "";
      let actionLabel = "卖出";
      const stage = String(pos.trailingStage || "initial");
      const ma10Q = Number(q?.ma10 || 0);
      if (pos.stopLoss > 0 && livePrice <= pos.stopLoss) {
        if (stage === "trailing_1" || stage === "trailing_2") {
          actionLabel = "移动止盈";
          reason = `现价${livePrice.toFixed(2)}触发移动止盈线${pos.stopLoss.toFixed(2)}`;
        } else if (stage === "breakeven") {
          actionLabel = "保本离场";
          reason = `现价${livePrice.toFixed(2)}触发保本线${pos.stopLoss.toFixed(2)}`;
        } else {
          actionLabel = "止损";
          reason = `现价${livePrice.toFixed(2)}跌破止损价${pos.stopLoss.toFixed(2)}`;
        }
      } else if (pos.takeProfit > 0 && livePrice >= pos.takeProfit) {
        reason = `现价${livePrice.toFixed(2)}达到止盈价${pos.takeProfit.toFixed(2)}`;
        actionLabel = "止盈";
      } else if (!isMidday && ma10Q > 0 && livePrice < ma10Q) {
        reason = `现价${livePrice.toFixed(2)}跌破10日线${ma10Q.toFixed(2)}`;
        actionLabel = "破10日线";
      } else if (pos.boardCode && boardsMap[pos.boardCode]) {
        const b = boardsMap[pos.boardCode];
        const boardWeak = b.stage === "退潮" || (!b.in_top20 && Number(b.excess_pct) < -0.5);
        if (boardWeak && (!isMidday || isMiddayRetreatSellConfirmed(q))) {
          if (b.stage === "退潮") {
            reason = `所属板块${b.board_name}转入退潮${isMidday ? "且个股走弱" : ""}`;
          } else {
            reason = `所属板块${b.board_name}跌出前20且跑输大盘${Number(b.excess_pct).toFixed(1)}%`;
          }
        }
      }
      if (reason) {
        sellAlerts.push({
          code: pos.code,
          name: pos.name,
          shares: sellable,
          ref_price: roundHalfUp(livePrice, 2),
          action_label: actionLabel,
          reason,
        });
      }
    }
  }

  const liveEquity = hasAccount ? roundHalfUp(availableCash + liveMv, 2) : 0;
  const liveUnitNav = hasAccount && totalUnits > 0 ? Number((liveEquity / totalUnits).toFixed(4)) : 1.0;
  const effPeak = Math.max(peakNav, liveUnitNav);
  const liveDrawdownPct = hasAccount && effPeak > 0 ? Number(Math.max(0, (effPeak - liveUnitNav) / effPeak).toFixed(4)) : 0;
  const liveBuyPaused = hasAccount && (Boolean(localAccount.buyPaused) || liveDrawdownPct > maxDdPct);

  // Reserve cash & slots already committed to same-day pending BUY orders (e.g. midday -> close_decision)
  let reservedCash = 0;
  for (const po of sameDayPendingBuys) {
    const pShares = Number(po.shares || 0);
    const pRef = Number(po.refPrice || 0);
    if (pShares > 0 && pRef > 0) {
      const g = roundHalfUp(roundHalfUp(pRef * (1 + slip), 2) * pShares, 2);
      reservedCash += g + calcBuyFee(g, feesCfg).total;
    }
  }

  // 2. Filter Top 15 by 1-lot affordability FIRST (when capital set), then cap to Top 5!
  const unaffordableList = [];
  const affordableAll = [];
  for (const cand of candidates) {
    const refPx = Number(cand.ref_price ?? cand.price ?? 0);
    if (!hasAccount) {
      affordableAll.push(cand);
      continue;
    }
    const pBuf = roundHalfUp(refPx * (1.0 + slip), 2);
    const gross1 = roundHalfUp(pBuf * lotSize, 2);
    const cost1 = roundHalfUp(gross1 + calcBuyFee(gross1, feesCfg).total, 2);
    if (cost1 <= liveEquity + 1e-9) {
      affordableAll.push(cand);
    } else {
      unaffordableList.push({
        ...cand,
        missing_conditions: [`本金不足一手（需约${Math.ceil(cost1)}元）`],
      });
    }
  }
  const affordableTop5 = affordableAll.slice(0, 5);

  const regimeObj = latestData?.market_regime || gates.market_regime || null;
  const regimeStr = String(regimeObj?.regime || "attack");
  const regEff = resolveEffectiveMaxPositions({
    baseMaxPositions: maxPositions,
    regime: regimeStr,
    liveCycleDd: liveDrawdownPct,
    buyPaused: hasAccount && Boolean(localAccount.buyPaused),
    drawdownMode: "cooldown",
    riskCfg: accountCfg.risk,
  });
  const effMaxPositions = regEff.effective_max_positions;
  const slotsLeft = Math.max(effMaxPositions - positions.length - sameDayPendingBuys.length, 0);
  const blockedReasons = [];
  if (!hasAccount) {
    blockedReasons.push("尚未填写个人本金（填写后自动计算买几百股）");
  }
  if (isMidday && !middayEnabled) {
    blockedReasons.push("已关闭11:35午盘操作（可在右上角“设置”开启），当前只看不下单");
  } else if (!isTradingSlot) {
    blockedReasons.push(`${slot} 时段不生成买入指令`);
  }
  if (liveBuyPaused) {
    if (localAccount?.buyPaused) {
      blockedReasons.push(`个人账本处于15%回撤熔断冷静期（已冷静${Number(localAccount.pauseTradingDays || 0)}/10交易日），暂停新买入`);
    } else {
      blockedReasons.push(`个人账本回撤${(liveDrawdownPct * 100).toFixed(1)}%超15%暂停新买入`);
    }
  } else if (hasAccount && effMaxPositions <= 0 && regEff.blocked_reason) {
    blockedReasons.push(regEff.blocked_reason);
  } else if (hasAccount && slotsLeft <= 0) {
    blockedReasons.push(`当前已满仓（持仓+挂单${positions.length + sameDayPendingBuys.length}/${effMaxPositions}只）`);
  }
  if (isTradingSlot && gates.buy_cutoff_hit) {
    blockedReasons.push(isMidday ? "已超过午盘买入截止线(12:55)" : "已超过尾盘买入截止线(14:45)");
  }
  if (isTradingSlot && (gates.market_ok === false || gates.sentiment_ok === false)) {
    for (const r of gates.blocked_reasons || ["大盘未满足开仓门槛"]) {
      if (!blockedReasons.includes(r)) blockedReasons.push(r);
    }
  }

  const heldCodes = new Set([...positions.map(p => p.code), ...pendingBuyCodes]);
  const occupiedBoards = new Set([
    ...positions.map(p => p.boardCode).filter(Boolean),
    ...sameDayPendingBuys.map(o => o.boardCode).filter(Boolean),
  ]);
  const buySignals = [];
  const watchlist = [];

  let frozenCashRunning = roundHalfUp(Math.max(0, reservedCash), 2);
  let remainingCash = roundHalfUp(Math.max(0, availableCash - frozenCashRunning), 2);
  let remainingSlots = slotsLeft;
  let canBuy = isTradingSlot && hasAccount && blockedReasons.length === 0;

  for (const cand of affordableTop5) {
    const code = String(cand.code);
    const bk = String(cand.board_code || "");
    const refPrice = Number(cand.ref_price ?? cand.price);
    const missing = [...(cand.rule_block_reasons || [])];
    if (pendingBuyCodes.includes(code)) missing.push("今日已挂单该股");
    else if (heldCodes.has(code)) missing.push("已持有该股");
    if (bk && occupiedBoards.has(bk)) missing.push(`同板块(${cand.board_name})已有持仓/买单`);

    let selected = false;
    if (canBuy && remainingSlots > 0 && missing.length === 0 && cand.qualifies_public_rules) {
      const sizing = calcSingleOrderSize(refPrice, {
        remainingCash: availableCash,
        remainingSlots,
        totalEquity: liveEquity,
        accountCfg,
        maxSinglePositionPct: regEff.max_single_position_pct,
        maxTotalExposurePct: regEff.max_total_exposure_pct,
        currentExposureValue: liveMv,
        frozenPendingBuyCash: frozenCashRunning,
        stopLossPrice: Number(cand.stop_loss || 0),
        maxBuyPrice: Number(cand.max_buy_price || 0),
      });
      if (sizing.eligible) {
        let reasonTxt = String(cand.reason || "");
        if (sizing.high_fee_warning) {
          reasonTxt += `（小本金提醒：单笔往返费率约${(sizing.rt_fee_pct * 100).toFixed(2)}%）`;
        }
        buySignals.push({
          ...cand,
          shares: sizing.shares,
          cash_needed: sizing.cash_needed,
          rt_fee_pct: sizing.rt_fee_pct,
          high_fee_warning: sizing.high_fee_warning,
          consolidated: sizing.consolidated,
          reason: reasonTxt,
        });
        frozenCashRunning = roundHalfUp(frozenCashRunning + sizing.cash_needed, 2);
        remainingCash = roundHalfUp(Math.max(0, availableCash - frozenCashRunning), 2);
        remainingSlots -= 1;
        if (bk) occupiedBoards.add(bk);
        selected = true;
        if (sizing.consolidated || remainingSlots === 0 || (liveEquity >= aMin && remainingCash < aMin)) {
          canBuy = false;
        }
      } else {
        missing.push(sizing.reason);
      }
    }

    if (!selected) {
      const watchMissing = [...missing];
      if (watchMissing.length === 0 && blockedReasons.length > 0) {
        watchMissing.push(blockedReasons[0]);
      } else if (watchMissing.length === 0) {
        watchMissing.push("今日仓位已分配完毕，作观察备选");
      }
      watchlist.push({ ...cand, missing_conditions: watchMissing });
    }
  }

  const postCutoffMode = Boolean(
    gates.buy_cutoff_hit ||
      slot === "afterhours" ||
      (trackedQuotes?.is_closed && targetDate && String(trackedQuotes?.latest_eod_date || "") >= targetDate)
  );
  return {
    hasAccount,
    isTradingSlot,
    middayEnabled,
    pendingBuyCodes,
    affordableTop5,
    unaffordableList,
    buySignals,
    sellAlerts,
    watchlist: [...watchlist, ...unaffordableList].slice(0, 8),
    blockedReasons,
    liveEquity,
    liveUnitNav,
    liveDrawdownPct,
    liveBuyPaused,
    effectiveMaxPositions: effMaxPositions,
    defensiveSingleSlot: Boolean(regEff.defensive_single_slot),
    postCutoffMode,
    aMin,
  };
}

function ensurePositionShareBuckets(pos, asOfDate = "") {
  const total = Math.max(0, parseInt(pos.shares, 10) || 0);
  if (!Number.isFinite(Number(pos.lockedTodayShares))) {
    const curSellable = Number.isFinite(Number(pos.sellableShares))
      ? Math.min(total, Math.max(0, parseInt(pos.sellableShares, 10) || 0))
      : asOfDate && String(pos.buyDate || "") < asOfDate
        ? total
        : 0;
    pos.sellableShares = curSellable;
    pos.lockedTodayShares = Math.max(0, total - curSellable);
  } else {
    pos.sellableShares = Math.min(total, Math.max(0, parseInt(pos.sellableShares, 10) || 0));
    pos.lockedTodayShares = Math.max(0, total - pos.sellableShares);
  }
  pos.shares = pos.sellableShares + pos.lockedTodayShares;
}

export function unlockPositionsForTradingDay(account, tradingDate) {
  const next = structuredClone(account);
  const td = String(tradingDate || "").trim();
  for (const pos of next.positions || []) {
    ensurePositionShareBuckets(pos, td);
    const lockDate = String(pos.lastBuyDate || pos.buyDate || "");
    if (td && lockDate && lockDate < td) {
      pos.sellableShares = pos.shares;
      pos.lockedTodayShares = 0;
    }
  }
  if (td && (!next.asOfDate || td > String(next.asOfDate))) {
    next.asOfDate = td;
  }
  return next;
}

export function getFrozenSellShares(account, code) {
  const c6 = String(code || "").trim().slice(-6);
  let total = 0;
  for (const o of account?.pendingOrders || []) {
    if (String(o.side || "").toUpperCase() !== "SELL") continue;
    if (String(o.code || "").trim().slice(-6) !== c6) continue;
    const status = String(o.orderStatus || "PENDING").toUpperCase();
    if (status !== "PENDING" && status !== "PENDING_UNCONFIRMED") continue;
    const rem = Number.isFinite(Number(o.remainingShares)) ? Number(o.remainingShares) : Number(o.shares || 0);
    if (rem > 0) total += rem;
  }
  return total;
}

export function getAvailableSellableShares(account, code) {
  const c6 = String(code || "").trim().slice(-6);
  const pos = (account?.positions || []).find(p => String(p.code || "").trim().slice(-6) === c6);
  if (!pos) return 0;
  const copy = { ...pos };
  ensurePositionShareBuckets(copy, String(account?.asOfDate || ""));
  return Math.max(0, Number(copy.sellableShares || 0) - getFrozenSellShares(account, c6));
}

export function cancelPendingOrder(account, orderId) {
  const next = structuredClone(account);
  const oid = String(orderId || "").trim();
  next.pendingOrders = (next.pendingOrders || []).filter(o => String(o.orderId || "") !== oid);
  return next;
}

export function queuePendingOrder(account, order) {
  const next = structuredClone(account);
  const side = String(order.side || "BUY").toUpperCase();
  const code = String(order.code || "").trim().slice(-6);
  const tradeDate = String(order.tradeDate || next.asOfDate || "");
  const sourceSlot = String(order.sourceSlot || "close_decision");
  const orderId = String(order.orderId || `${tradeDate}:${side}:${code}:${sourceSlot}`).trim();

  // Idempotent by orderId: duplicate submission of the exact same orderId leaves queue unchanged
  if ((next.pendingOrders || []).some(o => String(o.orderId || "") === orderId)) {
    return next;
  }

  const reqShares = parseInt(order.shares, 10) || 0;
  if (side === "SELL") {
    const availSell = getAvailableSellableShares(next, code);
    if (reqShares <= 0 || reqShares > availSell) {
      throw new Error(`可卖股数不足（申请卖出${reqShares}股，当前可卖余额仅${availSell}股，T+1当日买入不可卖）`);
    }
  }

  next.pendingOrders = next.pendingOrders || [];
  next.pendingOrders.push({
    ...order,
    orderId,
    tradeDate,
    side,
    code,
    shares: reqShares,
    remainingShares: reqShares,
    orderStatus: "PENDING",
    sourceSlot,
  });
  return next;
}

export function applyManualBuy(account, params, feesCfg) {
  const next = structuredClone(account);
  const code = String(params.code || "").trim().slice(-6);
  const shares = parseInt(params.shares, 10);
  const price = roundHalfUp(Number(params.price), 2);
  if (!/^\d{6}$/.test(code)) throw new Error("请输入 6 位股票代码");
  if (!Number.isInteger(shares) || shares <= 0 || shares % 100 !== 0) throw new Error("股数必须为 100 的正整数倍");
  if (!Number.isFinite(price) || price <= 0) throw new Error("买入价必须大于 0");

  const gross = roundHalfUp(shares * price, 2);
  const fees = calcBuyFee(gross, feesCfg);
  const net = roundHalfUp(gross + fees.total, 2);
  if (net > Number(next.cash) + 1e-9) {
    throw new Error(`可用现金不足（需${net.toFixed(2)}元，当前仅${Number(next.cash).toFixed(2)}元）`);
  }

  const sl = params.stopLoss > 0 ? roundHalfUp(params.stopLoss, 2) : roundHalfUp(price * 0.95, 2);
  const tp = params.takeProfit > 0 ? roundHalfUp(params.takeProfit, 2) : 0.0;
  if (sl >= price) throw new Error("止损价必须低于买入价");

  next.cash = roundHalfUp(Number(next.cash) - net, 2);
  const buyDate = String(params.buyDate || next.asOfDate);
  const avgCost = roundHalfUp(net / shares, 4);

  const existing = next.positions.find(p => p.code === code);
  if (existing) {
    ensurePositionShareBuckets(existing, buyDate);
    const prevEntryTotal =
      Number.isFinite(Number(existing.entryCostTotal)) && Number(existing.entryCostTotal) > 0
        ? Number(existing.entryCostTotal)
        : roundHalfUp(Number(existing.avgCost) * Number(existing.shares), 2);
    const totShares = existing.shares + shares;
    existing.avgCost = roundHalfUp((existing.avgCost * existing.shares + net) / totShares, 4);
    existing.entryCostTotal = roundHalfUp(prevEntryTotal + net, 2);
    existing.shares = totShares;
    // T+1 invariant: newly added shares on buyDate enter lockedTodayShares ONLY if bought on/after asOfDate
    if (buyDate < String(next.asOfDate || "")) {
      existing.sellableShares += shares;
    } else {
      existing.lockedTodayShares += shares;
      existing.lastBuyDate = buyDate;
    }
    existing.lastClose = price;
    existing.peakPrice = roundHalfUp(Math.max(Number(existing.peakPrice || 0), price), 2);
    existing.trailingStage = existing.trailingStage || "initial";
    existing.stopLoss = sl;
    existing.takeProfit = tp;
  } else {
    const isPriorDay = Boolean(next.asOfDate && buyDate < String(next.asOfDate));
    next.positions.push({
      code,
      name: String(params.name || code),
      boardCode: String(params.boardCode || ""),
      boardName: String(params.boardName || ""),
      roundId: `${buyDate}:${code}:R01`,
      shares,
      sellableShares: isPriorDay ? shares : 0,
      lockedTodayShares: isPriorDay ? 0 : shares,
      lastBuyDate: buyDate,
      avgCost,
      entryCostTotal: net,
      hadCorporateAction: false,
      buyDate,
      lastClose: price,
      peakPrice: price,
      trailingStage: "initial",
      stopLoss: sl,
      takeProfit: tp,
      pendingSellRollover: false,
      rolloverReason: "",
      trackingStatus: "tracked",
    });
  }

  next.trades.unshift({
    tradeId: `${buyDate}:BUY:${code}:${Date.now()}`,
    tradeDate: buyDate,
    side: "BUY",
    code,
    name: String(params.name || code),
    shares,
    execPrice: price,
    commission: fees.commission,
    transferFee: fees.transfer_fee,
    stampDuty: 0,
    netAmount: net,
    realizedPnl: 0,
    triggerSource: params.triggerSource || "manual",
    reason: String(params.reason || "手动确认买入"),
  });
  recomputeLocalNav(next, null, 0.15, false);
  return next;
}

export function applyManualSell(account, params, feesCfg) {
  const next = structuredClone(account);
  const code = String(params.code || "").trim().slice(-6);
  const idx = next.positions.findIndex(p => p.code === code);
  if (idx < 0) throw new Error(`当前未持有 ${code}`);
  const pos = next.positions[idx];
  const sellDate = String(params.sellDate || next.asOfDate || "");
  ensurePositionShareBuckets(pos, sellDate);
  if (sellDate && String(pos.lastBuyDate || pos.buyDate || "") < sellDate) {
    pos.sellableShares = pos.shares;
    pos.lockedTodayShares = 0;
  }
  const price = roundHalfUp(Number(params.price), 2);
  if (!Number.isFinite(price) || price <= 0) throw new Error("卖出价必须大于 0");

  const availSell = Math.max(0, Number(pos.sellableShares || 0) - getFrozenSellShares(next, code));
  const reqShares = params.shares !== undefined && params.shares !== null ? parseInt(params.shares, 10) : availSell;
  if (!Number.isInteger(reqShares) || reqShares <= 0) {
    throw new Error("T+1 限制：当前无可用可卖股数（当日买入次日可卖）");
  }
  if (reqShares > availSell) {
    throw new Error(`可卖股数不足（申请卖出${reqShares}股，当前可卖余额${availSell}股）`);
  }

  const shares = reqShares;
  const gross = roundHalfUp(shares * price, 2);
  const fees = calcSellFee(gross, feesCfg);
  const net = roundHalfUp(gross - fees.total, 2);
  const costPrice = roundHalfUp(Number(pos.avgCost), 4);
  const costBasis = Number(pos.avgCost) * shares;
  const fullEntryTotal =
    Number.isFinite(Number(pos.entryCostTotal)) && Number(pos.entryCostTotal) > 0
      ? Number(pos.entryCostTotal)
      : roundHalfUp(Number(pos.avgCost) * Number(pos.shares), 2);
  const soldRatio = Number(pos.shares) > 0 ? shares / Number(pos.shares) : 1;
  const entryCostDenom = roundHalfUp(fullEntryTotal * soldRatio, 2);
  const pnl = roundHalfUp(net - costBasis, 2);
  const returnPct = entryCostDenom > 0 ? roundHalfUp((pnl / entryCostDenom) * 100, 2) : 0;

  next.cash = roundHalfUp(Number(next.cash) + net, 2);
  const leftover = pos.shares - shares;
  if (leftover > 0) {
    pos.entryCostTotal = roundHalfUp(Math.max(0.01, fullEntryTotal - entryCostDenom), 2);
    pos.sellableShares = Math.max(0, pos.sellableShares - shares);
    pos.shares = leftover;
  } else {
    next.positions.splice(idx, 1);
  }
  next.trades.unshift({
    tradeId: `${sellDate}:SELL:${code}:${Date.now()}`,
    orderId: `${sellDate}:MANUAL_SELL:${code}`,
    roundId: pos.roundId || `${pos.buyDate}:${code}:R01`,
    tradeDate: sellDate,
    side: "SELL",
    code,
    name: pos.name,
    shares,
    execPrice: price,
    costPrice,
    commission: fees.commission,
    transferFee: fees.transfer_fee,
    stampDuty: fees.stamp_duty,
    netAmount: net,
    realizedPnl: pnl,
    returnPct,
    orderStatus: "FILLED",
    pricingBasis: "manual",
    triggerSource: params.triggerSource || "manual",
    reason: String(params.reason || "手动确认卖出"),
  });
  recomputeLocalNav(next, null, 0.15, false);
  return next;
}

export function updateManualPositionPrice(account, code, newPrice) {
  const next = structuredClone(account);
  const px = roundHalfUp(Number(newPrice), 2);
  if (!Number.isFinite(px) || px <= 0) throw new Error("现价必须大于 0");
  const pos = next.positions.find(p => p.code === code);
  if (!pos) throw new Error(`未找到持仓 ${code}`);
  pos.lastClose = px;
  recomputeLocalNav(next, null, 0.15, false);
  return next;
}

export function applyDeposit(account, amount, asOfDate, note = "") {
  const valid = validateCapitalInput(amount);
  if (!valid.ok) throw new Error(valid.error);
  const next = structuredClone(account);
  const navBefore = Number(next.unitNav || 1.0);
  const deltaUnits = valid.value / navBefore;
  next.initialCapital = roundHalfUp(Number(next.initialCapital || 0) + valid.value, 2);
  next.cash = roundHalfUp(Number(next.cash) + valid.value, 2);
  next.totalSharesUnits = Number((Number(next.totalSharesUnits) + deltaUnits).toFixed(6));
  next.asOfDate = asOfDate;
  recomputeLocalNav(next, null, 0.15, false);
  next.trades.unshift({
    tradeId: `${asOfDate}:DEPOSIT:${Date.now()}`,
    tradeDate: asOfDate,
    side: "DEPOSIT",
    code: "CASH",
    name: "追加本金",
    shares: 0,
    execPrice: roundHalfUp(navBefore, 4),
    commission: 0,
    transferFee: 0,
    stampDuty: 0,
    netAmount: valid.value,
    realizedPnl: 0,
    triggerSource: "manual",
    reason: note || `份额法追加${valid.value}元`,
  });
  return next;
}

export function applyWithdraw(account, amount, asOfDate, note = "") {
  const valid = validateCapitalInput(amount);
  if (!valid.ok) throw new Error(valid.error);
  const next = structuredClone(account);
  if (valid.value > Number(next.cash) + 1e-9) {
    throw new Error(`转出金额超出现有可用现金(${Number(next.cash).toFixed(2)}元)`);
  }
  const navBefore = Number(next.unitNav || 1.0);
  const deltaUnits = valid.value / navBefore;
  if (Number(next.totalSharesUnits) - deltaUnits <= 1e-6) {
    throw new Error("不能把全部份额清零，如需重设空仓请直接重置本金");
  }
  next.initialCapital = roundHalfUp(Math.max(0.01, Number(next.initialCapital || 0) - valid.value), 2);
  next.cash = roundHalfUp(Number(next.cash) - valid.value, 2);
  next.totalSharesUnits = Number((Number(next.totalSharesUnits) - deltaUnits).toFixed(6));
  next.asOfDate = asOfDate;
  recomputeLocalNav(next, null, 0.15, false);
  next.trades.unshift({
    tradeId: `${asOfDate}:WITHDRAW:${Date.now()}`,
    tradeDate: asOfDate,
    side: "WITHDRAW",
    code: "CASH",
    name: "转出资金",
    shares: 0,
    execPrice: roundHalfUp(navBefore, 4),
    commission: 0,
    transferFee: 0,
    stampDuty: 0,
    netAmount: -valid.value,
    realizedPnl: 0,
    triggerSource: "manual",
    reason: note || `份额法转出${valid.value}元`,
  });
  return next;
}

export function applyUnlockDrawdown(account, reason, asOfDate) {
  const clean = String(reason || "").trim();
  if (!clean) throw new Error("请填写人工复盘说明后再解除熔断");
  const next = structuredClone(account);
  ensureLocalRiskFields(next);
  next.buyPaused = false;
  next.pauseReason = "";
  next.pauseTradingDays = 0;
  next.peakUnitNav = next.unitNav;
  next.currentDrawdownPct = 0;
  next.unlockedAt = asOfDate;
  next.trades.unshift({
    tradeId: `${asOfDate}:UNLOCK:${Date.now()}`,
    tradeDate: asOfDate,
    side: "SYNC_AUDIT",
    code: "RISK",
    name: "解除回撤熔断",
    shares: 0,
    execPrice: next.unitNav,
    commission: 0,
    transferFee: 0,
    stampDuty: 0,
    netAmount: 0,
    realizedPnl: 0,
    triggerSource: "manual",
    reason: `复盘解锁: ${clean}`,
  });
  return next;
}

// =====================================================================
// Full-Day 1-Minute OHLCV Intraday Timeline Simulator (100% parity with intraday_sim.py)
// =====================================================================

const CONTINUOUS_M1_HHMMS = (() => {
  const out = [];
  for (let m = 9 * 60 + 31; m <= 11 * 60 + 30; m++) {
    out.push(`${String(Math.floor(m / 60)).padStart(2, "0")}${String(m % 60).padStart(2, "0")}`);
  }
  for (let m = 13 * 60 + 1; m <= 14 * 60 + 57; m++) {
    out.push(`${String(Math.floor(m / 60)).padStart(2, "0")}${String(m % 60).padStart(2, "0")}`);
  }
  return Object.freeze(out);
})();
const CONTINUOUS_M1_SET = new Set(CONTINUOUS_M1_HHMMS);

function parseTsToSeconds(tsBj) {
  let s = String(tsBj || "").trim();
  if (s.includes(" ")) s = s.split(" ").pop().trim();
  if (s.length === 4 && /^\d{4}$/.test(s)) {
    return parseInt(s.slice(0, 2), 10) * 3600 + parseInt(s.slice(2, 4), 10) * 60;
  }
  const parts = s.split(":");
  const hh = parts[0] && /^\d+$/.test(parts[0]) ? parseInt(parts[0], 10) : 0;
  const mm = parts[1] && /^\d+$/.test(parts[1]) ? parseInt(parts[1], 10) : 0;
  const ss = parts[2] && /^\d+$/.test(parts[2]) ? parseInt(parts[2], 10) : 0;
  return hh * 3600 + mm * 60 + ss;
}

function hhmmToTimeBj(hhmm) {
  const s = String(hhmm || "").trim();
  return s.length === 4 && /^\d{4}$/.test(s) ? `${s.slice(0, 2)}:${s.slice(2, 4)}:00` : s;
}

function maxTimeBj(...timestamps) {
  let best = "";
  let bestSec = -1;
  for (const raw of timestamps) {
    const s = String(raw || "").trim();
    if (!s) continue;
    const tail = s.includes(" ") ? s.split(" ").pop().trim() : s;
    if (!/^\d{2}:\d{2}(:\d{2})?$/.test(tail)) continue;
    const sec = parseTsToSeconds(tail);
    if (sec > bestSec) {
      bestSec = sec;
      best = tail.length === 5 ? `${tail}:00` : tail;
    }
  }
  return best;
}

export function firstEligibleContinuousHhmm(effectiveTsBj) {
  const sec = parseTsToSeconds(effectiveTsBj);
  const startMin = Math.floor((sec + 59) / 60);
  if (startMin <= 9 * 60 + 30) return "0931";
  if (startMin <= 11 * 60 + 29) {
    const endM = startMin + 1;
    return `${String(Math.floor(endM / 60)).padStart(2, "0")}${String(endM % 60).padStart(2, "0")}`;
  }
  if (startMin <= 13 * 60) return "1301";
  if (startMin <= 14 * 60 + 56) {
    const endM = startMin + 1;
    return `${String(Math.floor(endM / 60)).padStart(2, "0")}${String(endM % 60).padStart(2, "0")}`;
  }
  return null;
}

function lastEligibleContinuousHhmm(execEndTs) {
  const endMin = Math.floor(parseTsToSeconds(execEndTs) / 60);
  const hhmm = `${String(Math.floor(endMin / 60)).padStart(2, "0")}${String(endMin % 60).padStart(2, "0")}`;
  return hhmm > "1457" ? "1457" : hhmm;
}

export function isM1DayComplete(m1Bars) {
  if (!Array.isArray(m1Bars) || m1Bars.length === 0) return false;
  const present = new Set();
  for (const b of m1Bars) {
    if (Array.isArray(b) && b.length >= 6) present.add(String(b[0]));
  }
  if (!present.has("0930")) return false;
  for (const h of CONTINUOUS_M1_HHMMS) {
    if (!present.has(h)) return false;
  }
  return true;
}

function barPriceAtOrBefore(m1Bars, targetHhmm) {
  if (!Array.isArray(m1Bars) || m1Bars.length === 0) return null;
  let best = null;
  for (const b of m1Bars) {
    if (!Array.isArray(b) || b.length < 5) continue;
    const h = String(b[0]);
    if (h <= targetHhmm) {
      const px = Number(b[4]);
      if (px > 0) best = px;
    } else {
      break;
    }
  }
  return best;
}

export function resolveOrderFillFromM1(
  m1Bars,
  { side, effectiveStartTs, execEndTs, orderShares = 0, maxBuyPrice = 0, limitDown = 0, limitUp = 0, slip = 0.001, allowOpenAuction = false }
) {
  if (!Array.isArray(m1Bars) || m1Bars.length === 0) {
    return { orderStatus: "MISSING_QUOTE", pricingBasis: "insufficient_evidence", reason: "缺少1分钟行情数据" };
  }
  const sideU = String(side || "BUY").toUpperCase();
  const byHhmm = new Map();
  for (const b of m1Bars) {
    if (Array.isArray(b) && b.length >= 6) byHhmm.set(String(b[0]), b);
  }
  const reqLots = orderShares > 0 ? Math.max(1, Math.floor(orderShares / 100)) : 1;

  const candidateHhmms = [];
  if (allowOpenAuction && byHhmm.has("0930")) candidateHhmms.push("0930");
  const startH = firstEligibleContinuousHhmm(effectiveStartTs);
  const endH = lastEligibleContinuousHhmm(execEndTs);
  if (startH !== null && startH <= endH) {
    for (const h of CONTINUOUS_M1_HHMMS) {
      if (h >= startH && h <= endH && byHhmm.has(h)) candidateHhmms.push(h);
    }
  }
  if (candidateHhmms.length === 0) {
    return { orderStatus: "WINDOW_EXPIRED", pricingBasis: isM1DayComplete(m1Bars) ? "minute_sim" : "insufficient_evidence", reason: "生效时间超出连续竞价执行窗" };
  }

  let lastStatus = "NO_VOLUME";
  let lastReason = "执行窗口内无合格成交分钟";
  for (const h of candidateHhmms) {
    const b = byHhmm.get(h);
    const op = Number(b[1]);
    const hi = Number(b[2]);
    const lo = Number(b[3]);
    const vol = Math.round(Number(b[5]));
    if (vol <= 0) {
      lastStatus = "NO_VOLUME";
      lastReason = `${hhmmToTimeBj(h)} 成交量为0`;
      continue;
    }
    if (orderShares > 0 && vol < reqLots) {
      lastStatus = "INSUFFICIENT_BAR_VOLUME";
      lastReason = `${hhmmToTimeBj(h)} 成交量${vol}手小于整单${reqLots}手`;
      continue;
    }
    if (sideU === "BUY") {
      if (limitUp > 0 && op >= limitUp - 1e-6 && lo >= limitUp - 1e-6) {
        lastStatus = "LIMIT_UP_LOCKED";
        lastReason = `${hhmmToTimeBj(h)} 封死涨停`;
        continue;
      }
      let execPx = roundHalfUp(op * (1 + slip), 2);
      if (limitUp > 0) execPx = Math.min(execPx, limitUp);
      if (limitDown > 0) execPx = Math.max(execPx, limitDown);
      if (maxBuyPrice > 0 && execPx > maxBuyPrice + 1e-6) {
        lastStatus = "ABOVE_MAX_BUY";
        lastReason = `${hhmmToTimeBj(h)} 含滑点买价${execPx.toFixed(2)}超上限${maxBuyPrice.toFixed(2)}`;
        continue;
      }
      return {
        orderStatus: "FILLED",
        pricingBasis: "minute_sim",
        execHhmm: h,
        execTimeBj: h === "0930" ? "09:25:00" : hhmmToTimeBj(h),
        rawPrice: op,
        execPrice: execPx,
        barVolLots: vol,
        reason: "",
      };
    } else {
      if (limitDown > 0 && op <= limitDown + 1e-6 && hi <= limitDown + 1e-6) {
        lastStatus = "LIMIT_DOWN_LOCKED";
        lastReason = `${hhmmToTimeBj(h)} 封死跌停`;
        continue;
      }
      let execPx = roundHalfUp(op * (1 - slip), 2);
      if (limitDown > 0) execPx = Math.max(execPx, limitDown);
      if (limitUp > 0) execPx = Math.min(execPx, limitUp);
      return {
        orderStatus: "FILLED",
        pricingBasis: "minute_sim",
        execHhmm: h,
        execTimeBj: h === "0930" ? "09:25:00" : hhmmToTimeBj(h),
        rawPrice: op,
        execPrice: execPx,
        barVolLots: vol,
        reason: "",
      };
    }
  }
  return { orderStatus: lastStatus, pricingBasis: isM1DayComplete(m1Bars) ? "minute_sim" : "insufficient_evidence", reason: lastReason };
}

export function simulatePositionDayM1(
  m1Bars,
  {
    stopLoss = 0,
    takeProfit = 0,
    sellableShares = 0,
    pendingSellRollover = false,
    sellOrders = [],
    limitDown = 0,
    limitUp = 0,
    slip = 0.001,
    trailingStage = "initial",
    rolloverReason = "",
  }
) {
  if (!isM1DayComplete(m1Bars)) {
    return {
      pricingBasis: "insufficient_evidence",
      fills: [],
      cancelledSellOrderIds: [],
      remainingSellableShares: Number(sellableShares || 0),
      pendingSellRolloverNext: Boolean(pendingSellRollover),
      rolloverReasonNext: rolloverReason,
    };
  }
  const byHhmm = new Map();
  for (const b of m1Bars) {
    if (Array.isArray(b) && b.length >= 6) byHhmm.set(String(b[0]), b);
  }
  let remSellable = Math.max(0, parseInt(sellableShares, 10) || 0);
  const fills = [];
  const cancelledSellOrderIds = [];
  let rolloverNext = false;
  let rolloverWhyNext = "";

  let activeOrders = [];
  for (let i = 0; i < (sellOrders || []).length; i++) {
    const o = sellOrders[i];
    const effStart = maxTimeBj(
      o.effectiveStartTs,
      o.signalVisibleTimeBj,
      o.confirmedAtBj,
      o.sourceSlot === "midday" ? "13:00:00" : "14:30:00"
    );
    const execEnd = String(o.execEndTs || (o.sourceSlot === "midday" ? "13:15:00" : "14:56:00"));
    const startH = firstEligibleContinuousHhmm(effStart);
    const endH = lastEligibleContinuousHhmm(execEnd);
    const rawShVal = o.remainingShares !== undefined && o.remainingShares !== null ? o.remainingShares : o.shares;
    const reqSh = rawShVal !== undefined && rawShVal !== null ? parseInt(rawShVal, 10) : remSellable;
    if (startH === null || startH > endH || !Number.isFinite(reqSh) || reqSh <= 0) continue;
    activeOrders.push({
      orderId: String(o.orderId || `SELL_ORD_${i + 1}`),
      sourceSlot: String(o.sourceSlot || "close_decision"),
      startHhmm: startH,
      endHhmm: endH,
      remainingShares: reqSh,
      reason: String(o.reason || "盘中信号卖出"),
      fillCount: 0,
    });
  }
  activeOrders.sort((a, b) => (a.startHhmm !== b.startHhmm ? a.startHhmm.localeCompare(b.startHhmm) : a.orderId.localeCompare(b.orderId)));

  const clampSell = rawPx => {
    let px = roundHalfUp(rawPx * (1 - slip), 2);
    if (limitDown > 0) px = Math.max(px, limitDown);
    if (limitUp > 0) px = Math.min(px, limitUp);
    return px;
  };

  if (pendingSellRollover && remSellable > 0) {
    const b0 = byHhmm.get("0930");
    const op0 = Number(b0[1]);
    const hi0 = Number(b0[2]);
    const vol0 = Math.round(Number(b0[5]));
    const reqLots = Math.max(1, Math.ceil(remSellable / 100));
    const lockedLd0 = limitDown > 0 && op0 <= limitDown + 1e-6 && hi0 <= limitDown + 1e-6;
    if (!lockedLd0 && vol0 >= reqLots) {
      fills.push({
        orderId: "ROLLOVER_OPEN",
        fillIndex: 1,
        execHhmm: "0930",
        execTimeBj: "09:25:00",
        rawPrice: op0,
        execPrice: clampSell(op0),
        shares: remSellable,
        triggerSource: "rollover_sell",
        reason: rolloverReason || "前日顺延开盘集合竞价卖出",
        pathAmbiguous: false,
        pricingBasis: "minute_sim",
      });
      remSellable = 0;
      for (const ao of activeOrders) cancelledSellOrderIds.push(ao.orderId);
      activeOrders = [];
    } else {
      rolloverNext = true;
      rolloverWhyNext = rolloverReason || "开盘集合竞价跌停或量不足顺延";
    }
  }

  if (remSellable > 0) {
    for (const h of CONTINUOUS_M1_HHMMS) {
      if (remSellable <= 0) break;
      const b = byHhmm.get(h);
      const op = Number(b[1]);
      const hi = Number(b[2]);
      const lo = Number(b[3]);
      const vol = Math.round(Number(b[5]));
      const lockedLd = limitDown > 0 && op <= limitDown + 1e-6 && hi <= limitDown + 1e-6;
      if (vol <= 0 || lockedLd) {
        if ((pendingSellRollover || (stopLoss > 0 && lo <= stopLoss + 1e-6)) && lockedLd) {
          rolloverNext = true;
          rolloverWhyNext = rolloverWhyNext || "盘中跌停封死卖不出顺延";
        }
        continue;
      }

      if (rolloverNext && remSellable > 0) {
        const reqLots = Math.max(1, Math.ceil(remSellable / 100));
        if (vol >= reqLots) {
          fills.push({
            orderId: "ROLLOVER_CONT",
            fillIndex: 1,
            execHhmm: h,
            execTimeBj: hhmmToTimeBj(h),
            rawPrice: op,
            execPrice: clampSell(op),
            shares: remSellable,
            triggerSource: pendingSellRollover ? "rollover_sell" : "stop_loss",
            reason: pendingSellRollover ? (rolloverReason || "开盘顺延连续竞价卖出") : (rolloverWhyNext || "跌停打开后顺延止损卖出"),
            pathAmbiguous: false,
            pricingBasis: "minute_sim",
          });
          remSellable = 0;
          rolloverNext = false;
          rolloverWhyNext = "";
          for (const ao of activeOrders) cancelledSellOrderIds.push(ao.orderId);
          activeOrders = [];
          break;
        }
      }

      const hitSl = stopLoss > 0 && lo <= stopLoss + 1e-6;
      const hitTp = takeProfit > 0 && hi >= takeProfit - 1e-6;

      if (hitSl) {
        const reqLots = Math.max(1, Math.ceil(remSellable / 100));
        if (vol >= reqLots) {
          const isGap = h === "0931" && op <= stopLoss + 1e-6;
          const rawPx = op <= stopLoss + 1e-6 ? op : stopLoss;
          const cls = classifyStopExit(trailingStage, { isGapOpen: isGap });
          fills.push({
            orderId: `SYS_${cls.triggerSource.toUpperCase()}_${h}`,
            fillIndex: 1,
            execHhmm: h,
            execTimeBj: hhmmToTimeBj(h),
            rawPrice: rawPx,
            execPrice: clampSell(rawPx),
            shares: remSellable,
            triggerSource: cls.triggerSource,
            reason: `${cls.reason}(${hhmmToTimeBj(h)} 触发线${stopLoss.toFixed(2)})`,
            pathAmbiguous: Boolean(hitSl && hitTp),
            pricingBasis: "minute_sim",
          });
          remSellable = 0;
          for (const ao of activeOrders) cancelledSellOrderIds.push(ao.orderId);
          activeOrders = [];
          break;
        }
      } else if (hitTp) {
        const reqLots = Math.max(1, Math.ceil(remSellable / 100));
        if (vol >= reqLots) {
          const rawPx = op >= takeProfit - 1e-6 ? op : takeProfit;
          fills.push({
            orderId: `SYS_TAKE_PROFIT_${h}`,
            fillIndex: 1,
            execHhmm: h,
            execTimeBj: hhmmToTimeBj(h),
            rawPrice: rawPx,
            execPrice: clampSell(rawPx),
            shares: remSellable,
            triggerSource: "take_profit",
            reason: `盘中触及止盈价(${hhmmToTimeBj(h)} 触发线${takeProfit.toFixed(2)})`,
            pathAmbiguous: false,
            pricingBasis: "minute_sim",
          });
          remSellable = 0;
          for (const ao of activeOrders) cancelledSellOrderIds.push(ao.orderId);
          activeOrders = [];
          break;
        }
      }

      let volLeft = vol;
      for (const ordObj of activeOrders) {
        if (remSellable <= 0) break;
        if (ordObj.remainingShares <= 0) continue;
        if (h < ordObj.startHhmm || h > ordObj.endHhmm) continue;
        const sh = Math.min(ordObj.remainingShares, remSellable);
        const reqLots = Math.max(1, Math.ceil(sh / 100));
        if (volLeft < reqLots) continue;
        ordObj.fillCount += 1;
        ordObj.remainingShares -= sh;
        remSellable -= sh;
        volLeft -= reqLots;
        fills.push({
          orderId: ordObj.orderId,
          fillIndex: ordObj.fillCount,
          execHhmm: h,
          execTimeBj: hhmmToTimeBj(h),
          rawPrice: op,
          execPrice: clampSell(op),
          shares: sh,
          triggerSource: ordObj.sourceSlot,
          reason: ordObj.reason,
          pathAmbiguous: false,
          pricingBasis: "minute_sim",
        });
      }
    }
  }

  return {
    pricingBasis: "minute_sim",
    fills,
    cancelledSellOrderIds,
    remainingSellableShares: remSellable,
    pendingSellRolloverNext: rolloverNext,
    rolloverReasonNext: rolloverWhyNext,
  };
}

/**
 * Settle one trading day's EOD on the user's local paper account.
 * - Chronological m1 minute_sim when complete 1-min OHLCV bars exist; daily_approx otherwise.
 * - Multi-sell order_id support with system stop-loss conflict arbitration (total sold <= sellableShares).
 * - Personal orders start no earlier than max(signalVisibleTimeBj, confirmedAtBj).
 * - Filled buys are NEVER retroactively cancelled by 15:00 close < MA5; EOD MA10 exit rolls to next open.
 */
export function settleLocalAccountDay(
  account,
  eodSettlement,
  { tradeDate, feesCfg, maxPositions = 2, maxDrawdownPausePct = 0.15, riskCfg = null, strategyCfg = {} }
) {
  if (!eodSettlement || typeof eodSettlement !== "object") {
    return { account: structuredClone(account), settled: false };
  }
  const next = structuredClone(account);
  ensureLocalRiskFields(next);
  for (const pos of next.positions) {
    ensureLocalPosTrailingFields(pos);
    ensurePositionShareBuckets(pos, tradeDate);
  }
  const wasPausedBeforeEod = Boolean(next.buyPaused);
  const effRisk = riskCfg || DEFAULT_ACCOUNT_CFG.risk;
  const effMaxDd = Number(effRisk.max_drawdown_pause_pct ?? maxDrawdownPausePct ?? 0.15);
  const cooldownDays = Number(effRisk.cooldown_trading_days ?? 10);
  const resumeMinSent = Number(effRisk.resume_min_sentiment ?? 50.0);
  const resumeReqAttack = Boolean(effRisk.resume_require_attack_regime ?? true);
  const effStrategyCfg = { ...DEFAULT_STRATEGY_CFG, ...(strategyCfg || {}) };
  const ma10ExitEnabled = effStrategyCfg.ma10_exit_enabled !== false;

  const slip = Number(feesCfg.slippage_one_way_pct ?? 0.0010);
  const fMax = Number(feesCfg.max_roundtrip_fee_pct ?? 0.0040);
  const aMin = calcMinEconomicAmount(feesCfg);
  const quotes = eodSettlement.quotes_by_code || {};
  const ztSet = new Set(eodSettlement.zt_codes || []);

  // 0. T+1 unlock & corporate actions
  for (const pos of next.positions) {
    if (String(pos.lastBuyDate || pos.buyDate || "") < tradeDate) {
      pos.sellableShares = pos.shares;
      pos.lockedTodayShares = 0;
    }
    const q = quotes[pos.code];
    if (!q || q.suspended) continue;
    if (pos.lastExDivDate === tradeDate) continue;

    const matched = (q.corporate_actions || []).find(ev => ev.ex_dividend_date === tradeDate) || null;
    const adj = computeCorporateActionAdjustment({
      shares: pos.shares,
      avgCost: pos.avgCost,
      lastClose: pos.lastClose,
      prevClose: q.prev_close,
      stopLoss: pos.stopLoss,
      takeProfit: pos.takeProfit,
      peakPrice: pos.peakPrice,
      divEvent: matched,
    });
    if (adj) {
      if (!(Number.isFinite(Number(pos.entryCostTotal)) && Number(pos.entryCostTotal) > 0)) {
        pos.entryCostTotal = roundHalfUp(Number(pos.avgCost) * Number(pos.shares), 2);
      }
      pos.hadCorporateAction = true;
      next.cash = roundHalfUp(next.cash + adj.cashDivTotal, 2);
      pos.avgCost = adj.newAvgCost;
      pos.shares = adj.newShares;
      if (String(pos.lastBuyDate || pos.buyDate || "") < tradeDate) {
        pos.sellableShares = adj.newShares;
        pos.lockedTodayShares = 0;
      } else {
        pos.lockedTodayShares = Math.max(0, adj.newShares - pos.sellableShares);
      }
      pos.stopLoss = adj.newStopLoss;
      pos.takeProfit = adj.newTakeProfit;
      if (adj.newPeakPrice > 0) pos.peakPrice = adj.newPeakPrice;
      pos.lastClose = adj.newLastClose;
      pos.lastExDivDate = tradeDate;
      const divId = `${tradeDate}:DIV:${pos.code}`;
      if (!next.trades.some(t => t.tradeId === divId)) {
        next.trades.unshift({
          tradeId: divId,
          orderId: divId,
          roundId: pos.roundId || `${pos.buyDate}:${pos.code}:R01`,
          tradeDate,
          execTimeBj: "09:15:00",
          side: "DIVIDEND",
          code: pos.code,
          name: pos.name,
          shares: adj.deltaShares,
          execPrice: pos.lastClose,
          commission: 0,
          transferFee: 0,
          stampDuty: 0,
          netAmount: adj.cashDivTotal,
          realizedPnl: 0,
          orderStatus: "APPLIED",
          pricingBasis: "corporate_action",
          triggerSource: "dividend",
          reason: "除权除息自动调整",
        });
      }
    }
  }

  const pendingSellsByCode = new Map();
  for (const o of (next.pendingOrders || []).filter(x => String(x.side || "").toUpperCase() === "SELL" && x.tradeDate <= tradeDate)) {
    const arr = pendingSellsByCode.get(o.code) || [];
    arr.push(o);
    pendingSellsByCode.set(o.code, arr);
  }

  const posByCode = new Map();
  for (const p of next.positions) posByCode.set(p.code, p);
  const eodHighCloseByCode = new Map();
  const intradayEvents = [];

  // 1. Resolve SELL events chronologically (minute_sim when complete m1_bars exist; daily_approx otherwise)
  for (const pos of next.positions) {
    const q = quotes[pos.code];
    if (!q) {
      pos.trackingStatus = "manual_required";
      continue;
    }
    if (q.suspended) {
      pos.trackingStatus = "suspended";
      continue;
    }
    pos.trackingStatus = "tracked";
    const openP = Number(q.open);
    const highP = Number(q.high);
    const lowP = Number(q.low);
    const closeP = Number(q.close);
    const limitDown = Number(q.limit_down || 0);
    const limitUp = Number(q.limit_up || 0);
    const oneWordLD = limitDown > 0 && highP <= limitDown + 1e-6;
    const closedLD = limitDown > 0 && closeP <= limitDown + 1e-6;
    const sellOrdersForCode = pendingSellsByCode.get(pos.code) || [];

    if (pos.sellableShares > 0 && isM1DayComplete(q.m1_bars)) {
      const sim = simulatePositionDayM1(q.m1_bars, {
        stopLoss: pos.stopLoss,
        takeProfit: pos.takeProfit,
        sellableShares: pos.sellableShares,
        pendingSellRollover: Boolean(pos.pendingSellRollover),
        sellOrders: sellOrdersForCode,
        limitDown,
        limitUp,
        slip,
        trailingStage: pos.trailingStage || "initial",
        rolloverReason: pos.rolloverReason || "",
      });
      for (const f of sim.fills) {
        intradayEvents.push({
          hhmm: f.execHhmm,
          sideOrd: 0,
          tieKey: `${pos.code}:${f.orderId}:${f.fillIndex}`,
          kind: "SELL",
          code: pos.code,
          fill: f,
        });
      }
      if (sim.fills.length === 0 && sim.pendingSellRolloverNext) {
        pos.pendingSellRollover = true;
        pos.rolloverReason = sim.rolloverReasonNext;
      }
    } else if (pos.sellableShares > 0) {
      const sellOrder = sellOrdersForCode[0] || null;
      let rawSellPrice = null;
      let triggerSource = "";
      let reason = "";
      let execHhmm = "1500";
      let execTimeBj = "15:00:00";
      let ordId = sellOrder ? String(sellOrder.orderId || `${tradeDate}:SELL:${pos.code}:O01`) : `${tradeDate}:SELL:${pos.code}:SYS`;
      let sellQty = pos.sellableShares;

      if (oneWordLD) {
        const hitMa10Ld = ma10ExitEnabled && Number(q.ma10 || 0) > 0 && closeP < Number(q.ma10);
        if (pos.pendingSellRollover || sellOrder || (pos.stopLoss > 0 && openP <= pos.stopLoss) || hitMa10Ld) {
          pos.pendingSellRollover = true;
          pos.rolloverReason =
            pos.rolloverReason ||
            (sellOrder ? sellOrder.reason : hitMa10Ld && !(pos.stopLoss > 0 && openP <= pos.stopLoss) ? "一字跌停且收盘跌破10日线，顺延次日开盘卖出" : "一字跌停卖不出，顺延次日开盘卖出");
        }
      } else if (pos.pendingSellRollover) {
        rawSellPrice = openP;
        triggerSource = "rollover_sell";
        reason = pos.rolloverReason || "前日跌停顺延开盘卖出";
        execHhmm = "0930";
        execTimeBj = "09:25:00";
      } else if (pos.stopLoss > 0 && openP <= pos.stopLoss) {
        rawSellPrice = openP;
        const cls = classifyStopExit(pos.trailingStage, { isGapOpen: true });
        triggerSource = cls.triggerSource;
        reason = `${cls.reason}(${openP.toFixed(2)}<=触发线${pos.stopLoss.toFixed(2)})`;
        execHhmm = "0931";
        execTimeBj = "09:31:00";
      } else if (pos.takeProfit > 0 && openP >= pos.takeProfit) {
        rawSellPrice = openP;
        triggerSource = "take_profit";
        reason = `高开越过止盈(${openP.toFixed(2)}>=止盈${pos.takeProfit.toFixed(2)})`;
        execHhmm = "0931";
        execTimeBj = "09:31:00";
      } else if (pos.stopLoss > 0 && lowP <= pos.stopLoss) {
        rawSellPrice = pos.stopLoss;
        const cls = classifyStopExit(pos.trailingStage, { isGapOpen: false });
        triggerSource = cls.triggerSource;
        reason = `${cls.reason}(最低${lowP.toFixed(2)}<=触发线${pos.stopLoss.toFixed(2)})`;
        execHhmm = "1130";
        execTimeBj = "11:30:00";
      } else if (pos.takeProfit > 0 && highP >= pos.takeProfit) {
        rawSellPrice = pos.takeProfit;
        triggerSource = "take_profit";
        reason = `盘中最高${highP.toFixed(2)}触及止盈价${pos.takeProfit.toFixed(2)}`;
        execHhmm = "1130";
        execTimeBj = "11:30:00";
      } else if (sellOrdersForCode.length > 0) {
        if (closedLD) {
          pos.pendingSellRollover = true;
          pos.rolloverReason = sellOrder.reason || "卖出挂单收盘封死跌停顺延";
        } else {
          let rem = pos.sellableShares;
          for (const so of sellOrdersForCode) {
            if (rem <= 0) break;
            const sh = Math.min(parseInt(so.remainingShares ?? so.shares, 10) || rem, rem);
            rem -= sh;
            const sSlot = String(so.sourceSlot || "close_decision");
            let ePx = roundHalfUp(Number(so.refPrice) * (1 - slip), 2);
            if (limitDown > 0) ePx = Math.max(ePx, limitDown);
            if (limitUp > 0) ePx = Math.min(ePx, limitUp);
            const sHhmm = sSlot === "midday" ? "1301" : "1432";
            const oidS = String(so.orderId || `${tradeDate}:SELL:${pos.code}:O01`);
            intradayEvents.push({
              hhmm: sHhmm,
              sideOrd: 0,
              tieKey: `${pos.code}:${oidS}:1`,
              kind: "SELL",
              code: pos.code,
              fill: {
                orderId: oidS,
                fillIndex: 1,
                execHhmm: sHhmm,
                execTimeBj: hhmmToTimeBj(sHhmm),
                execPrice: ePx,
                shares: sh,
                triggerSource: sSlot,
                reason: so.reason || (sSlot === "midday" ? "确认午盘信号卖出" : "确认尾盘信号卖出"),
                pathAmbiguous: false,
                pricingBasis: "daily_approx",
              },
            });
          }
        }
      }

      if (rawSellPrice !== null) {
        let execPrice = roundHalfUp(rawSellPrice * (1 - slip), 2);
        if (limitDown > 0) execPrice = Math.max(execPrice, limitDown);
        if (limitUp > 0) execPrice = Math.min(execPrice, limitUp);
        intradayEvents.push({
          hhmm: execHhmm,
          sideOrd: 0,
          tieKey: `${pos.code}:${ordId}:1`,
          kind: "SELL",
          code: pos.code,
          fill: {
            orderId: ordId,
            fillIndex: 1,
            execHhmm,
            execTimeBj,
            execPrice,
            shares: sellQty,
            triggerSource,
            reason,
            pathAmbiguous: Boolean(pos.stopLoss > 0 && lowP <= pos.stopLoss && pos.takeProfit > 0 && highP >= pos.takeProfit),
            pricingBasis: "daily_approx",
          },
        });
      }
    }
  }

  // 2. Resolve BUY candidate events (personal effectiveStart = max(signalVisibleTimeBj, confirmedAtBj))
  const buyOrders = (next.pendingOrders || []).filter(o => String(o.side || "").toUpperCase() === "BUY" && o.tradeDate === tradeDate);
  for (const order of buyOrders) {
    const q = quotes[order.code];
    if (!q || q.suspended) continue;
    const orderSlot = String(order.sourceSlot || "close_decision");
    const limitUp = Number(q.limit_up || 0);
    const limitDown = Number(q.limit_down || 0);
    const lowP = Number(q.low || q.close);
    const ordId = String(order.orderId || `${tradeDate}:BUY:${order.code}:O01`);

    let execHhmm = orderSlot === "midday" ? "1301" : "1432";
    let execTimeBj = hhmmToTimeBj(execHhmm);
    let execPrice = 0;
    let pricingBasis = "daily_approx";

    if (isM1DayComplete(q.m1_bars)) {
      const slotStart = orderSlot === "midday" ? "13:00:00" : "14:30:00";
      const effStart = maxTimeBj(slotStart, order.effectiveStartTs, order.signalVisibleTimeBj, order.confirmedAtBj);
      const effEnd = String(order.execEndTs || (orderSlot === "midday" ? "13:15:00" : "14:56:00"));
      const fRes = resolveOrderFillFromM1(q.m1_bars, {
        side: "BUY",
        effectiveStartTs: effStart,
        execEndTs: effEnd,
        orderShares: Number(order.shares || 0),
        maxBuyPrice: Number(order.maxBuyPrice || 0),
        limitDown,
        limitUp,
        slip,
      });
      if (fRes.orderStatus !== "FILLED") continue;
      execHhmm = fRes.execHhmm;
      execTimeBj = fRes.execTimeBj;
      execPrice = fRes.execPrice;
      pricingBasis = fRes.pricingBasis;
    } else {
      if (limitUp > 0 && ztSet.has(order.code) && lowP >= limitUp - 1e-6) continue;
      execPrice = roundHalfUp(Number(order.refPrice) * (1 + slip), 2);
      if (limitUp > 0) execPrice = Math.min(execPrice, limitUp);
      if (limitDown > 0) execPrice = Math.max(execPrice, limitDown);
      if (order.maxBuyPrice > 0 && execPrice > Number(order.maxBuyPrice) + 1e-6) continue;
    }

    intradayEvents.push({
      hhmm: execHhmm,
      sideOrd: 1,
      tieKey: `${String(999 - Number(order.score || 0)).padStart(6, "0")}:${order.code}:${ordId}`,
      kind: "BUY",
      code: order.code,
      order,
      ordId,
      orderSlot,
      execHhmm,
      execTimeBj,
      execPrice,
      pricingBasis,
    });
  }

  // 3. Execute all intraday events strictly in chronological order
  intradayEvents.sort((a, b) => {
    if (a.hhmm !== b.hhmm) return a.hhmm.localeCompare(b.hhmm);
    if (a.sideOrd !== b.sideOrd) return a.sideOrd - b.sideOrd;
    return a.tieKey.localeCompare(b.tieKey);
  });

  const intradayPosPrice = (posObj, atHhmm) => {
    const pq = quotes[posObj.code];
    const m1Px = barPriceAtOrBefore(pq?.m1_bars, atHhmm);
    if (m1Px !== null && m1Px > 0) return m1Px;
    return Number(pq?.open || pq?.prev_close || posObj.lastClose || posObj.avgCost);
  };

  for (const ev of intradayEvents) {
    if (ev.kind === "SELL") {
      const pos = posByCode.get(ev.code);
      if (!pos || pos.sellableShares <= 0) continue;
      const f = ev.fill;
      const sellShares = Math.min(Number(f.shares || pos.sellableShares), pos.sellableShares);
      if (sellShares <= 0) continue;
      const execPrice = Number(f.execPrice);
      const gross = roundHalfUp(sellShares * execPrice, 2);
      const fees = calcSellFee(gross, feesCfg);
      const net = roundHalfUp(gross - fees.total, 2);
      const costPrice = roundHalfUp(Number(pos.avgCost), 4);
      const costBasis = Number(pos.avgCost) * sellShares;
      const posEntryTotal =
        Number.isFinite(Number(pos.entryCostTotal)) && Number(pos.entryCostTotal) > 0
          ? Number(pos.entryCostTotal)
          : roundHalfUp(Number(pos.avgCost) * Number(pos.shares), 2);
      const soldRatio = Number(pos.shares) > 0 ? sellShares / Number(pos.shares) : 1;
      const entryCostDenom = roundHalfUp(posEntryTotal * soldRatio, 2);
      const pnl = roundHalfUp(net - costBasis, 2);
      const returnPct = entryCostDenom > 0 ? roundHalfUp((pnl / entryCostDenom) * 100, 2) : 0;

      next.cash = roundHalfUp(next.cash + net, 2);
      const tradeId = `${f.orderId}:F${String(f.fillIndex || 1).padStart(2, "0")}`;
      if (!next.trades.some(t => t.tradeId === tradeId)) {
        next.trades.unshift({
          tradeId,
          orderId: f.orderId,
          roundId: pos.roundId || `${pos.buyDate}:${pos.code}:R01`,
          tradeDate,
          execTimeBj: f.execTimeBj,
          side: "SELL",
          code: pos.code,
          name: pos.name,
          shares: sellShares,
          execPrice,
          costPrice,
          commission: fees.commission,
          transferFee: fees.transfer_fee,
          stampDuty: fees.stamp_duty,
          netAmount: net,
          realizedPnl: pnl,
          returnPct,
          orderStatus: "FILLED",
          pricingBasis: f.pricingBasis,
          pathAmbiguous: Boolean(f.pathAmbiguous),
          triggerSource: f.triggerSource,
          reason: f.reason,
        });
      }
      const leftover = pos.shares - sellShares;
      if (leftover > 0) {
        pos.entryCostTotal = roundHalfUp(Math.max(0.01, posEntryTotal - entryCostDenom), 2);
        pos.shares = leftover;
        pos.sellableShares = Math.max(0, pos.sellableShares - sellShares);
        pos.lockedTodayShares = Math.max(0, pos.shares - pos.sellableShares);
        pos.pendingSellRollover = false;
      } else {
        posByCode.delete(ev.code);
      }
    } else {
      const order = ev.order;
      if (posByCode.size >= maxPositions) continue;
      if (posByCode.has(order.code)) continue;
      const execPrice = Number(ev.execPrice);
      const preBuyMv = [...posByCode.values()].reduce((acc, p) => acc + p.shares * intradayPosPrice(p, ev.execHhmm), 0);
      const preBuyEquity = roundHalfUp(next.cash + preBuyMv, 2);

      let shares = Number(order.shares);
      while (shares >= 100) {
        const g = roundHalfUp(shares * execPrice, 2);
        if (g + calcBuyFee(g, feesCfg).total <= next.cash + 1e-9) break;
        shares -= 100;
      }
      if (shares < 100) continue;
      const gross = roundHalfUp(shares * execPrice, 2);
      if (roundtripFeePct(gross, feesCfg) > fMax + 1e-12 && preBuyEquity >= aMin) continue;

      const fees = calcBuyFee(gross, feesCfg);
      const net = roundHalfUp(gross + fees.total, 2);
      next.cash = roundHalfUp(next.cash - net, 2);
      const avgCostNew = roundHalfUp(net / shares, 4);
      const rid = `${tradeDate}:${order.code}:R01`;
      const initSl = Number(order.stopLoss || roundHalfUp(execPrice * 0.95, 2));
      const initTp = order.takeProfit !== undefined && order.takeProfit !== null ? Number(order.takeProfit) : 0.0;
      posByCode.set(order.code, {
        code: order.code,
        name: order.name,
        boardCode: order.boardCode || "",
        boardName: order.boardName || "",
        roundId: rid,
        shares,
        sellableShares: 0,
        lockedTodayShares: shares,
        lastBuyDate: tradeDate,
        avgCost: avgCostNew,
        entryCostTotal: net,
        hadCorporateAction: false,
        buyDate: tradeDate,
        lastClose: execPrice,
        peakPrice: execPrice,
        trailingStage: "initial",
        stopLoss: initSl,
        takeProfit: initTp,
        pendingSellRollover: false,
        rolloverReason: "",
        trackingStatus: "tracked",
      });
      const tradeId = `${ev.ordId}:F01`;
      if (!next.trades.some(t => t.tradeId === tradeId)) {
        next.trades.unshift({
          tradeId,
          orderId: ev.ordId,
          roundId: rid,
          tradeDate,
          execTimeBj: ev.execTimeBj,
          side: "BUY",
          code: order.code,
          name: order.name,
          shares,
          execPrice,
          commission: fees.commission,
          transferFee: fees.transfer_fee,
          stampDuty: 0,
          netAmount: net,
          realizedPnl: 0,
          orderStatus: "FILLED",
          pricingBasis: ev.pricingBasis,
          pathAmbiguous: false,
          triggerSource: ev.orderSlot,
          reason: order.reason || (ev.orderSlot === "midday" ? "确认11:35午盘信号买入" : "确认14:30尾盘信号买入"),
        });
      }
    }
  }

  // 4. 15:00 EOD mark-to-market, causal trailing ratchet & next-day rollover for EOD MA10 break
  next.positions = [...posByCode.values()];
  for (const pos of next.positions) {
    const q = quotes[pos.code];
    if (!q || q.suspended) continue;
    const highP = Number(q.high || q.close);
    const closeP = Number(q.close);
    const limitDown = Number(q.limit_down || 0);
    const closedLD = limitDown > 0 && closeP <= limitDown + 1e-6;
    pos.lastClose = roundHalfUp(closeP, 2);
    if (pos.buyDate < tradeDate) {
      eodHighCloseByCode.set(pos.code, { highP, closeP });
      if (pos.sellableShares > 0 && ma10ExitEnabled && Number(q.ma10 || 0) > 0 && closeP < Number(q.ma10)) {
        const ma10V = Number(q.ma10);
        pos.pendingSellRollover = true;
        pos.rolloverReason = closedLD
          ? `收盘${closeP.toFixed(2)}跌破10日线${ma10V.toFixed(2)}，封跌停顺延`
          : `收盘${closeP.toFixed(2)}跌破10日线${ma10V.toFixed(2)}，次日开盘集合竞价卖出`;
      }
    } else {
      const initPeak = roundHalfUp(Math.max(Number(pos.peakPrice || closeP), closeP), 2);
      const trNew = updateTrailingStop({
        avgCost: pos.avgCost,
        peakPrice: initPeak,
        currentStopLoss: pos.stopLoss,
        currentStage: "initial",
        strategyCfg: effStrategyCfg,
      });
      pos.peakPrice = initPeak;
      pos.stopLoss = trNew.stop_loss;
      pos.trailingStage = trNew.trailing_stage;
    }
  }

  next.pendingOrders = (next.pendingOrders || []).filter(o => o.tradeDate > tradeDate);

  // 2.5 Strictly causal EOD trailing stop ratchet for surviving positions held from BEFORE today
  for (const pos of next.positions) {
    if (pos.buyDate < tradeDate && eodHighCloseByCode.has(pos.code)) {
      const { highP, closeP } = eodHighCloseByCode.get(pos.code);
      pos.peakPrice = roundHalfUp(Math.max(Number(pos.peakPrice || pos.avgCost), highP, closeP), 2);
      const tr = updateTrailingStop({
        avgCost: pos.avgCost,
        peakPrice: pos.peakPrice,
        currentStopLoss: pos.stopLoss,
        currentStage: pos.trailingStage || "initial",
        strategyCfg: effStrategyCfg,
      });
      pos.stopLoss = tr.stop_loss;
      pos.trailingStage = tr.trailing_stage;
    }
  }

  // 3. NAV, drawdown pause + 10-day cooldown auto-restart, and 5-benchmark anchoring
  const metrics = recomputeLocalNav(next, null, effMaxDd, false);
  const regimeStr = String(eodSettlement.market_regime?.regime || "");
  const sentVal = eodSettlement.sentiment_score;
  const hasSent = sentVal !== undefined && sentVal !== null && Number.isFinite(Number(sentVal));

  if (!wasPausedBeforeEod) {
    if (metrics.drawdownPct > effMaxDd) {
      next.buyPaused = true;
      next.pauseTradingDays = 0;
      next.pauseEventsCount = Number(next.pauseEventsCount || 0) + 1;
      next.pauseReason = `个人模拟账净值回撤${(metrics.drawdownPct * 100).toFixed(2)}%超15%红线，进入${cooldownDays}交易日冷静期`;
      next.trades.unshift({
        tradeId: `${tradeDate}:RISK_PAUSE`,
        tradeDate,
        side: "RISK_PAUSE",
        code: "RISK",
        name: "回撤熔断",
        shares: 0,
        execPrice: roundHalfUp(metrics.unitNav, 4),
        commission: 0,
        transferFee: 0,
        stampDuty: 0,
        netAmount: 0,
        realizedPnl: 0,
        triggerSource: "risk_pause",
        reason: next.pauseReason,
      });
    }
  } else {
    next.pauseTradingDays = Number(next.pauseTradingDays || 0) + 1;
    const regimeOk = !resumeReqAttack || regimeStr === "attack";
    const sentOk = hasSent && Number(sentVal) >= resumeMinSent;
    if (next.pauseTradingDays >= cooldownDays && regimeOk && sentOk) {
      next.buyPaused = false;
      next.pauseTradingDays = 0;
      next.pauseReason = "";
      next.peakUnitNav = metrics.unitNav;
      next.currentDrawdownPct = 0.0;
      next.unlockedAt = tradeDate;
      next.resumeEventsCount = Number(next.resumeEventsCount || 0) + 1;
      metrics.peakUnitNav = metrics.unitNav;
      metrics.drawdownPct = 0.0;
      next.trades.unshift({
        tradeId: `${tradeDate}:RISK_RESUME`,
        tradeDate,
        side: "RISK_RESUME",
        code: "RISK",
        name: "冷静期重启",
        shares: 0,
        execPrice: roundHalfUp(metrics.unitNav, 4),
        commission: 0,
        transferFee: 0,
        stampDuty: 0,
        netAmount: 0,
        realizedPnl: 0,
        triggerSource: "risk_resume",
        reason: `冷静满${cooldownDays}交易日且大盘回归进攻期，自动重启开仓`,
      });
    }
  }
  const bCloses = eodSettlement.benchmark_closes || {};
  const bPrevs = eodSettlement.benchmark_prev_closes || {};
  const benchmarks = {};
  for (const bcode of BENCHMARK_CODES) {
    const c = Number(bCloses[bcode] || 0);
    if (!next.benchmarkBaseCloses[bcode] && c > 0) {
      const anchor = Number(bPrevs[bcode] || c);
      if (anchor > 0) next.benchmarkBaseCloses[bcode] = roundHalfUp(anchor, 4);
    }
    const base = Number(next.benchmarkBaseCloses[bcode] || 0);
    const bnav = c > 0 && base > 0 ? Number((c / base).toFixed(4)) : 1.0;
    benchmarks[bcode] = {
      nav: bnav,
      excess_pct: roundHalfUp((metrics.unitNav - bnav) * 100, 2),
    };
  }

  next.asOfDate = tradeDate;
  next.lastSettledDate = tradeDate;
  const exposurePct = metrics.totalEquity > 0 ? roundHalfUp((metrics.marketValue / metrics.totalEquity) * 100, 2) : 0.0;
  const navPoint = {
    trade_date: tradeDate,
    unit_nav: roundHalfUp(metrics.unitNav, 4),
    drawdown_pct: roundHalfUp(metrics.drawdownPct * 100, 2),
    cycle_drawdown_pct: roundHalfUp(metrics.drawdownPct * 100, 2),
    global_drawdown_pct: roundHalfUp(metrics.globalDrawdownPct * 100, 2),
    ledger_cash: metrics.cash,
    frozen_cash: 0.0,
    available_cash: metrics.cash,
    market_value: metrics.marketValue,
    total_equity: metrics.totalEquity,
    exposure_pct: exposurePct,
    benchmarks,
  };
  next.navHistory = [...(next.navHistory || []).filter(r => r.trade_date !== tradeDate), navPoint].slice(-180);
  next.trades = next.trades.slice(0, 500);

  return { account: next, settled: true };
}

const POST_CLOSE_SLOTS = new Set(["afterhours", "weekend"]);

/**
 * Determine the latest trading date that MUST already have an EOD settlement archive.
 * During intraday slots (premarket / auction / midday / close_decision) before 15:20 afterhours,
 * today's session has not closed yet, so EOD settlement is only expected through the prior trading day.
 */
export function resolveExpectedSettledEndDate(manifest, tradingCalendar = null) {
  const latestDate = String(manifest?.latest_trade_date || "");
  const latestSlot = String(manifest?.latest_slot || "");
  const settledSorted = [...(manifest?.settled_dates || [])].map(String).filter(Boolean).sort();
  const settledSet = new Set(settledSorted);
  if (!latestDate) {
    return settledSorted.length > 0 ? settledSorted[settledSorted.length - 1] : "";
  }
  if (settledSet.has(latestDate) || POST_CLOSE_SLOTS.has(latestSlot)) {
    return latestDate;
  }
  if (Array.isArray(tradingCalendar) && tradingCalendar.length > 0) {
    const prevDays = tradingCalendar.map(String).filter(d => d < latestDate).sort();
    if (prevDays.length > 0) return prevDays[prevDays.length - 1];
  }
  const prevSettled = settledSorted.filter(d => d < latestDate);
  return prevSettled.length > 0 ? prevSettled[prevSettled.length - 1] : "";
}

/**
 * Chronologically replay all missed settled EOD days (> account.lastSettledDate),
 * strictly pausing on any missing intermediate trading day or batch_id mismatch.
 */
export function replayMissedEodDays(account, historyDays, options = {}) {
  let curr = structuredClone(account);
  const settledDates = [];
  const lastSettled = String(curr.lastSettledDate || "");
  const docByDate = new Map();
  for (const d of historyDays || []) {
    if (d && d.trade_date) docByDate.set(String(d.trade_date), d);
  }

  const cal = Array.isArray(options?.tradingCalendar) ? [...options.tradingCalendar].map(String).sort() : null;
  const oldestArchiveDate = options?.oldestArchiveDate ? String(options.oldestArchiveDate) : "";

  let expectedDates = [];
  if (cal && cal.length > 0) {
    const latestDocDate = docByDate.size > 0 ? [...docByDate.keys()].sort().slice(-1)[0] : "";
    const hasExplicitEnd = Boolean(options && Object.prototype.hasOwnProperty.call(options, "latestTradeDate"));
    const targetEnd = hasExplicitEnd ? String(options.latestTradeDate || "") : latestDocDate;
    if (!targetEnd) {
      expectedDates = [];
    } else if (lastSettled) {
      expectedDates = cal.filter(d => d > lastSettled && d <= targetEnd);
    } else {
      const startFloor = String(curr.createdDate || curr.asOfDate || oldestArchiveDate || "");
      expectedDates = cal.filter(d => (!startFloor || d >= startFloor) && d <= targetEnd);
    }
  } else {
    expectedDates = [...docByDate.keys()].filter(d => d > lastSettled).sort();
  }

  if (oldestArchiveDate && expectedDates.length > 0 && expectedDates[0] < oldestArchiveDate) {
    return {
      account: curr,
      settledDates,
      blockedDate: expectedDates[0],
      blockedReason: "OUT_OF_ARCHIVE_WINDOW",
      pendingVerification: true,
    };
  }

  for (const td of expectedDates) {
    const dayDoc = docByDate.get(td);
    if (!dayDoc || !dayDoc.eod_settlement) {
      // Strictly pause on missing intermediate trading day; NEVER skip ahead and corrupt lastSettledDate!
      return {
        account: curr,
        settledDates,
        blockedDate: td,
        blockedReason: "MISSING_HISTORY_DAY",
        pendingVerification: true,
      };
    }
    const eodBatch = String(dayDoc.eod_settlement.batch_id || "");
    const minBatch = dayDoc.minute_batch_id === undefined ? null : String(dayDoc.minute_batch_id);
    if (eodBatch && minBatch !== null && eodBatch !== minBatch) {
      return {
        account: curr,
        settledDates,
        blockedDate: td,
        blockedReason: "BATCH_MISMATCH",
        pendingVerification: true,
      };
    }
    const res = settleLocalAccountDay(curr, dayDoc.eod_settlement, {
      ...options,
      tradeDate: td,
    });
    if (!res.settled) {
      return {
        account: curr,
        settledDates,
        blockedDate: td,
        blockedReason: res.blockedReason || "SETTLEMENT_FAILED",
        pendingVerification: true,
      };
    }
    curr = res.account;
    settledDates.push(td);
  }
  return {
    account: curr,
    settledDates,
    blockedDate: "",
    blockedReason: "",
    pendingVerification: false,
  };
}

// =====================================================================
// Single-Stock Quant Diagnosis (100% parity with src/ashare/engine/screener.py & risk_news.py)
// =====================================================================

const INTRADAY_VOLUME_CURVE = Object.freeze([
  [9 * 60 + 30, 0.0],
  [9 * 60 + 45, 0.14],
  [10 * 60 + 0, 0.26],
  [10 * 60 + 30, 0.4],
  [11 * 60 + 0, 0.5],
  [11 * 60 + 30, 0.58],
  [13 * 60 + 0, 0.58],
  [13 * 60 + 30, 0.68],
  [14 * 60 + 0, 0.79],
  [14 * 60 + 30, 0.87],
  [14 * 60 + 45, 0.93],
  [15 * 60 + 0, 1.0],
]);

export const ANNOUNCEMENT_RISK_KEYWORDS = Object.freeze([
  "减持",
  "立案",
  "立案调查",
  "行政处罚",
  "终止上市",
  "退市风险",
  "实施退市",
]);

export const ANNOUNCEMENT_WHITELIST_PHRASES = Object.freeze([
  "期限届满未减持",
  "未减持",
  "终止减持",
  "提前终止减持",
  "承诺不减持",
  "不减持承诺",
  "取消减持",
]);

export const PRELOSS_PREDICT_TYPES = Object.freeze(["首亏", "续亏", "略减", "预亏"]);

function clampVal(v, lo = 0.0, hi = 1.0) {
  return Math.max(lo, Math.min(hi, Number(v)));
}

const VALID_ETF_CODE_RE = /^(?:15[89]|51[0-35-8]|52\d|53\d|55\d|56\d|58[189])\d{3}$/;
const CASH_BOND_ETF_NAME_RE = /(?:货币|保证金|快线|添益|日利|国债|政金债|可转债|城投债|信用债|短融|地方债|基准做市债|科创债|公司债|国开债|农发债|债ETF|存单)/;
const ETF_20PCT_NAME_RE = /(?:科创|创业板|创业综指|创业大盘|双创|创50|创100|创成长|创大盘|创科技|创医药|创精选)/;
const ETF_10PCT_EXCLUDE_RE = /(?:央企科创)/;

function cleanMarketCode(code) {
  return String(code || "").trim().toUpperCase().replace(/^(?:SH|SZ|BJ|\.)+/, "");
}

export function isMainBoardStock(code) {
  const c = cleanMarketCode(code);
  return c.length === 6 && /^\d{6}$/.test(c) && (c.startsWith("60") || c.startsWith("00"));
}

export function isEtfCode(code) {
  return VALID_ETF_CODE_RE.test(cleanMarketCode(code));
}

export function isCashOrBondEtf(code, name = "") {
  const c = cleanMarketCode(code);
  if (!isEtfCode(c)) return false;
  if (c.startsWith("511") || c === "159001" || c === "159003" || c === "159005") return true;
  return CASH_BOND_ETF_NAME_RE.test(String(name || "").trim());
}

export function isEtf20Pct(code, name = "") {
  const c = cleanMarketCode(code);
  const n = String(name || "").trim();
  if (!isEtfCode(c) || isCashOrBondEtf(c, n)) return false;
  if (ETF_10PCT_EXCLUDE_RE.test(n)) return false;
  if (c.startsWith("588") || c.startsWith("589")) return true;
  return ETF_20PCT_NAME_RE.test(n);
}

export function isStName(name) {
  const s = String(name || "").toUpperCase();
  return s.includes("ST") || s.includes("退");
}

function parseHhmmssMinutes(quoteTimeBj) {
  if (!quoteTimeBj) return null;
  const s = String(quoteTimeBj).trim();
  if (!s) return null;
  let tp = s.includes(" ") ? s.split(" ").pop() : s;
  if (tp.includes("T")) tp = tp.split("T").pop();
  tp = tp.split("+")[0].trim();
  const parts = tp.split(":");
  if (parts.length < 2) return null;
  const hh = parseInt(parts[0], 10);
  const mm = parseInt(parts[1], 10);
  const ss = parts.length >= 3 && parts[2] ? parseInt(parts[2].slice(0, 2), 10) : 0;
  if (!Number.isInteger(hh) || !Number.isInteger(mm) || !Number.isInteger(ss)) return null;
  if (hh < 0 || hh > 23 || mm < 0 || mm > 59 || ss < 0 || ss > 59) return null;
  return hh * 60.0 + mm + ss / 60.0;
}

export function intradayVolumeFraction(quoteTimeBj) {
  const mins = parseHhmmssMinutes(quoteTimeBj);
  if (mins === null) return null;
  if (mins < 9 * 60 + 35) return null;
  if (mins >= 15 * 60) return 1.0;
  for (let i = 0; i < INTRADAY_VOLUME_CURVE.length - 1; i += 1) {
    const [t0, v0] = INTRADAY_VOLUME_CURVE[i];
    const [t1, v1] = INTRADAY_VOLUME_CURVE[i + 1];
    if (mins >= t0 && mins <= t1) {
      if (t1 === t0) return v1;
      const ratio = (mins - t0) / (t1 - t0);
      return Number((v0 + (v1 - v0) * ratio).toFixed(6));
    }
  }
  return 1.0;
}

export function estimateFullDayValue(currentValue, quoteTimeBj, isClosed = false) {
  const cur = Number(currentValue || 0);
  if (cur <= 0 || isClosed) return cur;
  const frac = intradayVolumeFraction(quoteTimeBj);
  if (frac === null || frac <= 0) return cur;
  return Number((cur / frac).toFixed(4));
}

export function matchAnnouncementRisk(title) {
  const t = String(title || "").trim();
  if (!t) return null;
  for (const kw of ANNOUNCEMENT_RISK_KEYWORDS) {
    if (t.includes(kw)) {
      if (kw === "减持" && ANNOUNCEMENT_WHITELIST_PHRASES.some(w => t.includes(w))) {
        continue;
      }
      return kw;
    }
  }
  return null;
}

export function computeIntradayMicrostructure(quote) {
  if (!quote || typeof quote !== "object") {
    return {
      vwap: null,
      vwap_dev: null,
      pullback_from_high: null,
      close_loc: null,
      open_pct: null,
      open_ratio: null,
    };
  }
  const price = Number(quote.price || 0);
  const prevClose = Number(quote.prev_close || 0);
  const openP = Number(quote.open || 0);
  const highP = Number(quote.high || 0);
  const lowP = Number(quote.low || 0);
  const volLots = Number(quote.volume_lots || 0);
  const amountYuan = Number(quote.amount_yuan || 0);

  let vwap = null;
  if (volLots > 0 && amountYuan > 0) {
    const rawVwap = amountYuan / (volLots * 100.0);
    if (highP > 0 && lowP > 0) {
      if (rawVwap >= lowP * 0.98 && rawVwap <= highP * 1.02) {
        vwap = Number(rawVwap.toFixed(4));
      }
    } else if (rawVwap > 0) {
      vwap = Number(rawVwap.toFixed(4));
    }
  }
  const vwapDev = vwap !== null && vwap > 0 && price > 0 ? Number(((price - vwap) / vwap).toFixed(5)) : null;
  const pullback = highP > 0 && price > 0 && prevClose > 0 ? Number((Math.max(0.0, highP - price) / prevClose).toFixed(5)) : null;
  let closeLoc = null;
  if (highP > lowP && lowP > 0 && price > 0) {
    closeLoc = Number(clampVal((price - lowP) / (highP - lowP), 0.0, 1.0).toFixed(4));
  } else if (highP > 0 && highP === lowP && price > 0) {
    closeLoc = 1.0;
  }
  const openPct = openP > 0 && prevClose > 0 ? Number(((openP - prevClose) / prevClose).toFixed(5)) : null;
  const openRatio = openP > 0 && price > 0 ? Number((price / openP).toFixed(5)) : null;
  return {
    vwap,
    vwap_dev: vwapDev,
    pullback_from_high: pullback,
    close_loc: closeLoc,
    open_pct: openPct,
    open_ratio: openRatio,
  };
}

export function scoreStock5Dim({
  close,
  ma5,
  ma10,
  ma20,
  high10_close,
  vol_ratio_5d,
  est_turnover_rate_pct,
  amount_yuan,
  main_net_inflow_yuan = null,
  board_main_rank = 99,
  lhb_net_buy_yi = null,
}) {
  const c = Number(close || 0);
  const m5 = Number(ma5 || 0);
  const m10 = Number(ma10 || 0);
  const m20 = Number(ma20 || 0);
  const h10 = Number(high10_close || 0);
  const vr = Number(vol_ratio_5d || 0);

  let maScore = 0.0;
  let maTag = "均线偏弱";
  if (m5 > 0 && m10 > 0 && c > m5 && m5 > m10) {
    maScore = 12.0;
    maTag = "均线多头";
  } else if (m20 > 0 && c > m20) {
    maScore = 6.0;
    maTag = "站上20日线";
  }

  const ma5Dev = m5 > 0 ? (c - m5) / m5 : 9.9;
  const breakoutFull = h10 > 0 && c >= h10 && vr >= 1.3;
  const pullbackFull = ma5Dev >= -0.01 && ma5Dev <= 0.02 && vr <= 0.9;
  const breakoutNear = h10 > 0 && c >= h10 * 0.98 && vr >= 1.0;
  const pullbackNear = ma5Dev >= -0.02 && ma5Dev <= 0.04 && vr <= 1.1;

  let patternScore = 0.0;
  let patternTag = "形态一般";
  if (breakoutFull || pullbackFull) {
    patternScore = 18.0;
    patternTag = breakoutFull ? "放量突破" : "缩量回踩5日线";
  } else if (breakoutNear || pullbackNear) {
    patternScore = 9.0;
    patternTag = breakoutNear ? "贴近突破" : "回踩接近5日线";
  }
  const trendVolScore = maScore + patternScore;

  const tr = Number(est_turnover_rate_pct || 0);
  let trScore = 0.0;
  if (tr >= 4.0 && tr <= 15.0) trScore = 20.0;
  else if (tr >= 1.5 && tr < 4.0) trScore = 5.0 + (15.0 * (tr - 1.5)) / 2.5;
  else if (tr > 15.0 && tr <= 28.0) trScore = 20.0 - (15.0 * (tr - 15.0)) / 13.0;

  let flowScore = 10.0;
  if (main_net_inflow_yuan !== null && main_net_inflow_yuan !== undefined) {
    const flowRatio = Number(main_net_inflow_yuan) / Math.max(Number(amount_yuan || 0), 1.0);
    flowScore = 20.0 * clampVal((flowRatio + 0.03) / 0.09, 0.0, 1.0);
  }

  const rank = Number(board_main_rank || 99);
  const rankScore = rank === 1 ? 20.0 : rank === 2 || rank === 3 ? 15.0 : rank === 4 || rank === 5 ? 10.0 : 5.0;

  let lhbScore = 5.0;
  if (lhb_net_buy_yi !== null && lhb_net_buy_yi !== undefined) {
    const lv = Number(lhb_net_buy_yi);
    if (lv > 0) lhbScore = 5.0 + 5.0 * clampVal(lv / 0.5, 0.0, 1.0);
    else if (lv >= -0.2) lhbScore = 5.0 * (1.0 + lv / 0.2);
    else lhbScore = 0.0;
  }

  const total = Number(clampVal(trendVolScore + trScore + flowScore + rankScore + lhbScore, 0.0, 100.0).toFixed(1));
  return {
    score: total,
    components: {
      trend_vol_30: Number(trendVolScore.toFixed(2)),
      turnover_20: Number(trScore.toFixed(2)),
      fundflow_20: Number(flowScore.toFixed(2)),
      board_rank_20: Number(rankScore.toFixed(2)),
      lhb_10: Number(lhbScore.toFixed(2)),
    },
    tags: { ma_tag: maTag, pattern_tag: patternTag },
  };
}

export function scoreStockMidday6Dim({
  close,
  ma5,
  ma10,
  ma20,
  high10_close,
  vol_ratio_5d,
  est_turnover_rate_pct,
  amount_yuan,
  main_net_inflow_yuan = null,
  board_main_rank = 99,
  lhb_net_buy_yi = null,
  microstructure = null,
}) {
  const ms = microstructure || {};
  const vwapDev = ms.vwap_dev;
  const pullback = ms.pullback_from_high;
  const closeLoc = ms.close_loc;
  const openPct = ms.open_pct;
  const openRatio = ms.open_ratio;

  let vwapScore = 5.0;
  let vwapTag = "均价线暂缺";
  if (vwapDev !== null && vwapDev !== undefined) {
    const vd = Number(vwapDev);
    if (vd >= 0.0 && vd <= 0.025) {
      vwapScore = 10.0;
      vwapTag = "站稳均价线";
    } else if ((vd >= -0.003 && vd < 0.0) || (vd > 0.025 && vd <= 0.04)) {
      vwapScore = 6.0;
      vwapTag = vd < 0.0 ? "贴近均价线" : "偏离均价偏高";
    } else if (vd > 0.04) {
      vwapScore = 3.0;
      vwapTag = "远离均价防回踩";
    } else {
      vwapScore = 0.0;
      vwapTag = "跌破早盘均价";
    }
  }

  let shadowScore = 5.0;
  let shadowTag = "分时形态暂缺";
  if (pullback !== null && pullback !== undefined && closeLoc !== null && closeLoc !== undefined) {
    const pb = Number(pullback);
    const cl = Number(closeLoc);
    if (pb <= 0.01 && cl >= 0.8) {
      shadowScore = 10.0;
      shadowTag = "光头强承接";
    } else if (pb <= 0.02 && cl >= 0.65) {
      shadowScore = 7.0;
      shadowTag = "早盘承接稳";
    } else if (pb <= 0.025 && cl >= 0.55) {
      shadowScore = 4.0;
      shadowTag = "小幅上影";
    } else {
      shadowScore = 0.0;
      shadowTag = "长上影回落";
    }
  }

  let candleScore = 2.5;
  if (openRatio !== null && openRatio !== undefined && openPct !== null && openPct !== undefined) {
    const orv = Number(openRatio);
    const opv = Number(openPct);
    if (orv > 1.0 && opv <= 0.04) candleScore = 5.0;
    else if (orv >= 1.0) candleScore = 3.0;
    else candleScore = 0.0;
  }

  const microScore = vwapScore + shadowScore + candleScore;
  const microTag = `${vwapTag}/${shadowTag}`;

  const c = Number(close || 0);
  const m5 = Number(ma5 || 0);
  const m10 = Number(ma10 || 0);
  const m20 = Number(ma20 || 0);
  const h10 = Number(high10_close || 0);
  const vr = Number(vol_ratio_5d || 0);

  let maScore = 0.0;
  let maTag = "均线偏弱";
  if (m5 > 0 && m10 > 0 && c > m5 && m5 > m10) {
    maScore = 8.0;
    maTag = "均线多头";
  } else if (m20 > 0 && c > m20) {
    maScore = 4.0;
    maTag = "站上20日线";
  }

  const ma5Dev = m5 > 0 ? (c - m5) / m5 : 9.9;
  const breakoutFull = h10 > 0 && c >= h10 && vr >= 1.3;
  const pullbackFull = ma5Dev >= -0.01 && ma5Dev <= 0.02 && vr <= 0.9;
  const breakoutNear = h10 > 0 && c >= h10 * 0.98 && vr >= 1.0;
  const pullbackNear = ma5Dev >= -0.02 && ma5Dev <= 0.04 && vr <= 1.1;

  let patternScore = 0.0;
  let patternTag = "形态一般";
  if (breakoutFull || pullbackFull) {
    patternScore = 12.0;
    patternTag = breakoutFull ? "放量突破" : "缩量回踩5日线";
  } else if (breakoutNear || pullbackNear) {
    patternScore = 6.0;
    patternTag = breakoutNear ? "贴近突破" : "回踩接近5日线";
  }
  const trendVolScore = maScore + patternScore;

  const tr = Number(est_turnover_rate_pct || 0);
  let trScore = 0.0;
  if (tr >= 5.0 && tr <= 16.0) trScore = 15.0;
  else if (tr >= 1.5 && tr < 5.0) trScore = 3.0 + (12.0 * (tr - 1.5)) / 3.5;
  else if (tr > 16.0 && tr <= 28.0) trScore = 15.0 - (12.0 * (tr - 16.0)) / 12.0;

  let flowScore = 7.5;
  if (main_net_inflow_yuan !== null && main_net_inflow_yuan !== undefined) {
    const flowRatio = Number(main_net_inflow_yuan) / Math.max(Number(amount_yuan || 0), 1.0);
    flowScore = 15.0 * clampVal((flowRatio + 0.03) / 0.09, 0.0, 1.0);
  }

  const rank = Number(board_main_rank || 99);
  const rankScore = rank === 1 ? 15.0 : rank === 2 || rank === 3 ? 12.0 : rank === 4 || rank === 5 ? 8.0 : 4.0;

  let lhbScore = 5.0;
  if (lhb_net_buy_yi !== null && lhb_net_buy_yi !== undefined) {
    const lv = Number(lhb_net_buy_yi);
    if (lv > 0) lhbScore = 5.0 + 5.0 * clampVal(lv / 0.5, 0.0, 1.0);
    else if (lv >= -0.2) lhbScore = 5.0 * (1.0 + lv / 0.2);
    else lhbScore = 0.0;
  }

  const total = Number(clampVal(microScore + trendVolScore + trScore + flowScore + rankScore + lhbScore, 0.0, 100.0).toFixed(1));
  return {
    score: total,
    components: {
      micro_25: Number(microScore.toFixed(2)),
      trend_vol_20: Number(trendVolScore.toFixed(2)),
      turnover_15: Number(trScore.toFixed(2)),
      fundflow_15: Number(flowScore.toFixed(2)),
      board_rank_15: Number(rankScore.toFixed(2)),
      lhb_10: Number(lhbScore.toFixed(2)),
    },
    tags: { ma_tag: maTag, pattern_tag: patternTag, micro_tag: microTag },
  };
}

export function scoreEtfClose({
  close,
  ma5,
  ma10,
  ma20,
  high10_close,
  vol_ratio_5d,
  avg5d_turnover_yuan,
  amount_yuan,
  main_net_inflow_yuan = null,
}) {
  const c = Number(close || 0);
  const m5 = Number(ma5 || 0);
  const m10 = Number(ma10 || 0);
  const m20 = Number(ma20 || 0);
  const h10 = Number(high10_close || 0);
  const vr = Number(vol_ratio_5d || 0);

  let trendScore = 0.0;
  let maTag = "均线偏弱";
  if (m5 > 0 && m10 > 0 && m20 > 0 && c > m5 && m5 > m10 && m10 > m20) {
    trendScore = 30.0;
    maTag = "均线完美多头";
  } else if (m5 > 0 && m10 > 0 && c > m5 && m5 > m10) {
    trendScore = 24.0;
    maTag = "均线多头";
  } else if (m20 > 0 && c > m20) {
    trendScore = 14.0;
    maTag = "站上20日线";
  }

  const ma5Dev = m5 > 0 ? (c - m5) / m5 : 9.9;
  const breakoutFull = h10 > 0 && c >= h10 && vr >= 1.25;
  const pullbackFull = ma5Dev >= -0.01 && ma5Dev <= 0.02 && vr <= 0.90;
  const breakoutNear = h10 > 0 && c >= h10 * 0.985 && vr >= 1.0;
  const pullbackNear = ma5Dev >= -0.02 && ma5Dev <= 0.035 && vr <= 1.10;

  let patternScore = 0.0;
  let patternTag = "形态一般";
  if (breakoutFull || pullbackFull) {
    patternScore = 30.0;
    patternTag = breakoutFull ? "放量突破" : "缩量回踩5日线";
  } else if (breakoutNear || pullbackNear) {
    patternScore = 18.0;
    patternTag = breakoutNear ? "贴近突破" : "回踩接近5日线";
  } else if (m5 > 0 && c >= m5 && ma5Dev <= 0.05) {
    patternScore = 10.0;
    patternTag = "站稳5日线";
  }

  let flowScore = 10.0;
  if (main_net_inflow_yuan !== null && main_net_inflow_yuan !== undefined) {
    const flowRatio = Number(main_net_inflow_yuan) / Math.max(Number(amount_yuan || 0), 1.0);
    flowScore = 20.0 * clampVal((flowRatio + 0.03) / 0.09, 0.0, 1.0);
  }

  const avg5 = Number(avg5d_turnover_yuan || 0);
  const liqBase = avg5 >= 5e8 ? 10.0 : avg5 >= 2e8 ? 8.0 : avg5 >= 1e8 ? 6.0 : avg5 >= 5e7 ? 4.0 : 0.0;

  let volAct = 2.0;
  let volTag = "缩量偏淡";
  if (vr >= 1.1 && vr <= 2.5) {
    volAct = 10.0;
    volTag = "温和放量";
  } else if (vr >= 0.85 && vr < 1.1) {
    volAct = 7.0;
    volTag = "量能平稳";
  } else if (vr > 2.5 && vr <= 4.0) {
    volAct = 6.0;
    volTag = "显著放量";
  } else if (vr > 4.0) {
    volAct = 3.0;
    volTag = "放量分歧";
  }

  const liqScore = liqBase + volAct;
  const total = Number(clampVal(trendScore + patternScore + flowScore + liqScore, 0.0, 100.0).toFixed(1));
  return {
    score: total,
    components: {
      trend_30: Number(trendScore.toFixed(2)),
      pattern_30: Number(patternScore.toFixed(2)),
      fundflow_20: Number(flowScore.toFixed(2)),
      liquidity_20: Number(liqScore.toFixed(2)),
    },
    tags: { ma_tag: maTag, pattern_tag: patternTag, vol_tag: volTag },
  };
}

export function scoreEtfMidday({
  close,
  ma5,
  ma10,
  ma20,
  high10_close,
  vol_ratio_5d,
  avg5d_turnover_yuan,
  amount_yuan,
  main_net_inflow_yuan = null,
  microstructure = null,
}) {
  const ms = microstructure || {};
  const vwapDev = ms.vwap_dev;
  const pullback = ms.pullback_from_high;
  const closeLoc = ms.close_loc;
  const openPct = ms.open_pct;
  const openRatio = ms.open_ratio;

  let vwapScore = 5.0;
  let vwapTag = "均价线暂缺";
  if (vwapDev !== null && vwapDev !== undefined) {
    const vd = Number(vwapDev);
    if (vd >= 0.0 && vd <= 0.025) {
      vwapScore = 10.0;
      vwapTag = "站稳均价线";
    } else if ((vd >= -0.003 && vd < 0.0) || (vd > 0.025 && vd <= 0.04)) {
      vwapScore = 6.0;
      vwapTag = vd < 0.0 ? "贴近均价线" : "偏离均价偏高";
    } else if (vd > 0.04) {
      vwapScore = 3.0;
      vwapTag = "远离均价防回踩";
    } else {
      vwapScore = 0.0;
      vwapTag = "跌破早盘均价";
    }
  }

  let shadowScore = 5.0;
  let shadowTag = "分时形态暂缺";
  if (pullback !== null && pullback !== undefined && closeLoc !== null && closeLoc !== undefined) {
    const pb = Number(pullback);
    const cl = Number(closeLoc);
    if (pb <= 0.01 && cl >= 0.8) {
      shadowScore = 10.0;
      shadowTag = "光头强承接";
    } else if (pb <= 0.02 && cl >= 0.65) {
      shadowScore = 7.0;
      shadowTag = "早盘承接稳";
    } else if (pb <= 0.025 && cl >= 0.55) {
      shadowScore = 4.0;
      shadowTag = "小幅上影";
    } else {
      shadowScore = 0.0;
      shadowTag = "长上影回落";
    }
  }

  let candleScore = 2.5;
  if (openRatio !== null && openRatio !== undefined && openPct !== null && openPct !== undefined) {
    const orv = Number(openRatio);
    const opv = Number(openPct);
    if (orv > 1.0 && opv <= 0.04) candleScore = 5.0;
    else if (orv >= 1.0) candleScore = 3.0;
    else candleScore = 0.0;
  }

  const microScore = vwapScore + shadowScore + candleScore;
  const microTag = `${vwapTag}/${shadowTag}`;

  const c = Number(close || 0);
  const m5 = Number(ma5 || 0);
  const m10 = Number(ma10 || 0);
  const m20 = Number(ma20 || 0);
  const h10 = Number(high10_close || 0);
  const vr = Number(vol_ratio_5d || 0);

  let trendScore = 0.0;
  let maTag = "均线偏弱";
  if (m5 > 0 && m10 > 0 && m20 > 0 && c > m5 && m5 > m10 && m10 > m20) {
    trendScore = 25.0;
    maTag = "均线完美多头";
  } else if (m5 > 0 && m10 > 0 && c > m5 && m5 > m10) {
    trendScore = 20.0;
    maTag = "均线多头";
  } else if (m20 > 0 && c > m20) {
    trendScore = 12.0;
    maTag = "站上20日线";
  }

  const ma5Dev = m5 > 0 ? (c - m5) / m5 : 9.9;
  const breakoutFull = h10 > 0 && c >= h10 && vr >= 1.25;
  const pullbackFull = ma5Dev >= -0.01 && ma5Dev <= 0.02 && vr <= 0.90;
  const breakoutNear = h10 > 0 && c >= h10 * 0.985 && vr >= 1.0;
  const pullbackNear = ma5Dev >= -0.02 && ma5Dev <= 0.035 && vr <= 1.10;

  let patternScore = 0.0;
  let patternTag = "形态一般";
  if (breakoutFull || pullbackFull) {
    patternScore = 20.0;
    patternTag = breakoutFull ? "放量突破" : "缩量回踩5日线";
  } else if (breakoutNear || pullbackNear) {
    patternScore = 12.0;
    patternTag = breakoutNear ? "贴近突破" : "回踩接近5日线";
  } else if (m5 > 0 && c >= m5 && ma5Dev <= 0.05) {
    patternScore = 6.0;
    patternTag = "站稳5日线";
  }

  let flowScore = 7.5;
  if (main_net_inflow_yuan !== null && main_net_inflow_yuan !== undefined) {
    const flowRatio = Number(main_net_inflow_yuan) / Math.max(Number(amount_yuan || 0), 1.0);
    flowScore = 15.0 * clampVal((flowRatio + 0.03) / 0.09, 0.0, 1.0);
  }

  const avg5 = Number(avg5d_turnover_yuan || 0);
  const liqBase = avg5 >= 5e8 ? 7.5 : avg5 >= 2e8 ? 6.0 : avg5 >= 1e8 ? 4.5 : avg5 >= 5e7 ? 3.0 : 0.0;

  let volAct = 1.5;
  let volTag = "缩量偏淡";
  if (vr >= 1.1 && vr <= 2.5) {
    volAct = 7.5;
    volTag = "温和放量";
  } else if (vr >= 0.85 && vr < 1.1) {
    volAct = 5.5;
    volTag = "量能平稳";
  } else if (vr > 2.5 && vr <= 4.0) {
    volAct = 4.5;
    volTag = "显著放量";
  } else if (vr > 4.0) {
    volAct = 2.5;
    volTag = "放量分歧";
  }

  const liqScore = liqBase + volAct;
  const total = Number(clampVal(microScore + trendScore + patternScore + flowScore + liqScore, 0.0, 100.0).toFixed(1));
  return {
    score: total,
    components: {
      micro_25: Number(microScore.toFixed(2)),
      trend_25: Number(trendScore.toFixed(2)),
      pattern_20: Number(patternScore.toFixed(2)),
      fundflow_15: Number(flowScore.toFixed(2)),
      liquidity_15: Number(liqScore.toFixed(2)),
    },
    tags: { ma_tag: maTag, pattern_tag: patternTag, micro_tag: microTag, vol_tag: volTag },
  };
}

export function checkMiddayMicrostructureVetoes(cand, microstructure, strategyCfg = {}) {
  const mCfg = strategyCfg?.midday || {};
  const minPct = Number(mCfg.min_pct_chg ?? 1.5);
  const maxPb = Number(mCfg.max_pullback_from_high ?? 0.025);
  const minLoc = Number(mCfg.min_close_loc ?? 0.55);
  const minVwapDev = Number(mCfg.min_vwap_dev ?? -0.003);
  const maxOpenPct = Number(mCfg.max_open_pct_if_red_candle ?? 0.04);
  const minOpenRatio = Number(mCfg.min_open_ratio ?? 0.995);

  const reasons = [];
  const pctChg = Number(cand?.pct_chg || 0);
  if (pctChg < minPct - 1e-9) {
    reasons.push(`早盘涨幅${pctChg.toFixed(1)}%低于启动门槛${minPct.toFixed(1)}%`);
  }
  const ms = microstructure || {};
  const vwapDev = ms.vwap_dev;
  const pullback = ms.pullback_from_high;
  const closeLoc = ms.close_loc;
  const openPct = ms.open_pct;
  const openRatio = ms.open_ratio;

  if (vwapDev !== null && vwapDev !== undefined && Number(vwapDev) < minVwapDev - 1e-9) {
    reasons.push(`跌破早盘分时均价(${(Number(vwapDev) * 100).toFixed(2)}%)`);
  }
  if (pullback !== null && pullback !== undefined && Number(pullback) > maxPb + 1e-9) {
    reasons.push(`早盘冲高回落${(Number(pullback) * 100).toFixed(1)}%超${(maxPb * 100).toFixed(1)}%红线(长上影)`);
  }
  if (closeLoc !== null && closeLoc !== undefined && Number(closeLoc) < minLoc - 1e-9) {
    reasons.push(`11:30收于早盘振幅下半区(${(Number(closeLoc) * 100).toFixed(0)}%)`);
  }
  if (openPct !== null && openPct !== undefined && openRatio !== null && openRatio !== undefined) {
    if (Number(openPct) > maxOpenPct + 1e-9 && Number(openRatio) < 1.0 - 1e-9) {
      reasons.push(`高开${(Number(openPct) * 100).toFixed(1)}%后高开低走(假阴线)`);
    } else if (Number(openRatio) < minOpenRatio - 1e-9) {
      reasons.push("早盘走低收阴(低于开盘价)");
    }
  }
  return reasons;
}

function computeStockTechnicalsFromBars(bars, { targetDate, livePrice, estTurnoverYuan, priceDecimals = 2 }) {
  const clean = (Array.isArray(bars) ? bars : []).filter(b => b && Number(b.close) > 0);
  let prior = targetDate ? clean.filter(b => String(b.date || "") < targetDate) : clean.slice();
  if (prior.length < 20 && clean.length >= 21) {
    prior = clean.slice(0, -1);
  }
  if (prior.length < 20) return null;

  const dec = Number.isInteger(priceDecimals) && priceDecimals >= 2 && priceDecimals <= 4 ? priceDecimals : 2;
  const prev5 = prior.slice(-5);
  const prev5AvgTurnover = prev5.reduce((s, b) => s + Number(b.amount_yuan || 0), 0) / prev5.length;
  const high10Close = Math.max(...prior.slice(-10).map(b => Number(b.close)));
  const closes = [...prior.map(b => Number(b.close)), Number(livePrice)];
  const ma5 = roundHalfUp(closes.slice(-5).reduce((a, b) => a + b, 0) / 5.0, dec);
  const ma10 = roundHalfUp(closes.slice(-10).reduce((a, b) => a + b, 0) / 10.0, dec);
  const ma20 = roundHalfUp(closes.slice(-20).reduce((a, b) => a + b, 0) / 20.0, dec);
  const volRatio5d = prev5AvgTurnover > 0 ? roundHalfUp(estTurnoverYuan / prev5AvgTurnover, 2) : 0.0;

  // 14-day ATR% (informational rhythm hint)
  const atrBars = clean.slice(-15);
  let atrSum = 0;
  let atrCnt = 0;
  for (let i = 1; i < atrBars.length; i += 1) {
    const cur = atrBars[i];
    const prevC = Number(atrBars[i - 1].close || cur.open || 0);
    const hi = Number(cur.high || cur.close);
    const lo = Number(cur.low || cur.close);
    const tr = Math.max(hi - lo, Math.abs(hi - prevC), Math.abs(lo - prevC));
    if (Number.isFinite(tr) && tr >= 0) {
      atrSum += tr;
      atrCnt += 1;
    }
  }
  const atr14 = atrCnt > 0 ? atrSum / atrCnt : 0;
  const atr14Pct = livePrice > 0 && atr14 > 0 ? roundHalfUp((atr14 / livePrice) * 100, 2) : null;
  const bias5Pct = ma5 > 0 ? roundHalfUp(((livePrice - ma5) / ma5) * 100, 2) : null;
  const bias10Pct = ma10 > 0 ? roundHalfUp(((livePrice - ma10) / ma10) * 100, 2) : null;

  return {
    ma5,
    ma10,
    ma20,
    high10: roundHalfUp(high10Close, dec),
    prev5AvgTurnoverYuan: roundHalfUp(prev5AvgTurnover, 2),
    volRatio5d,
    barCount: clean.length,
    atr14Pct,
    bias5Pct,
    bias10Pct,
  };
}

/**
 * Run exact live-model quant diagnosis on any single A-share stock or on-exchange ETF.
 * Stocks 100% share scoring, risk rules, regime gates, stop/trailing levels, and position sizing with live trading;
 * on-exchange ETFs automatically switch to the dedicated ETF quant rules (3-decimal ticks, zero stamp duty, 50M liquidity).
 * Implements fail-closed data integrity (missing critical data blocks buy verdict).
 */
export function diagnoseSingleStock({
  stockData,
  mode = "close",
  marketContext = {},
  localAccount = null,
  userSettings = {},
  accountDefaults = DEFAULT_ACCOUNT_CFG,
  strategyDefaults = DEFAULT_STRATEGY_CFG,
}) {
  const isMidday = mode === "midday";
  const accountCfg = buildEffectiveAccountCfg(userSettings, accountDefaults);
  const strat = { ...DEFAULT_STRATEGY_CFG, ...(strategyDefaults || {}) };
  const code = String(stockData?.code || "").trim().slice(-6);
  const name = String(stockData?.name || code);
  const isEtf = isEtfCode(code);
  const assetType = isEtf ? "etf" : "stock";
  const cashOrBondEtf = isEtf && isCashOrBondEtf(code, name);
  const priceDecimals = isEtf ? 3 : 2;
  const fmtPx = v => Number(v || 0).toFixed(priceDecimals);

  const price = roundHalfUp(Number(stockData?.price || 0), priceDecimals);
  const prevClose = roundHalfUp(Number(stockData?.prev_close || price), priceDecimals);
  const openP = roundHalfUp(Number(stockData?.open || price), priceDecimals);
  const highP = roundHalfUp(Number(stockData?.high || price), priceDecimals);
  const lowP = roundHalfUp(Number(stockData?.low || price), priceDecimals);
  const pctChg =
    stockData?.pct_chg !== null && stockData?.pct_chg !== undefined
      ? roundHalfUp(Number(stockData.pct_chg), 2)
      : prevClose > 0
      ? roundHalfUp(((price - prevClose) / prevClose) * 100, 2)
      : 0;
  const amountYuan = Number(stockData?.amount_yuan || 0);
  const trRaw = Number(stockData?.turnover_rate_pct || 0);
  const isClosed = Boolean(stockData?.is_closed);
  const quoteTime = String(stockData?.quote_time_bj || "");
  const rawQuoteDate = /^\d{4}-\d{2}-\d{2}/.test(quoteTime) ? quoteTime.slice(0, 10) : "";
  const marketTargetDate = String(marketContext?.targetTradeDate || "");
  const targetDate =
    rawQuoteDate && (!marketTargetDate || rawQuoteDate >= marketTargetDate)
      ? rawQuoteDate
      : marketTargetDate || rawQuoteDate;
  const estTurnoverYuan = estimateFullDayValue(amountYuan, quoteTime, isClosed);
  const estTurnoverRate = roundHalfUp(estimateFullDayValue(trRaw, quoteTime, isClosed), 2);

  const ds = stockData?.dataStatus || {};
  const missingDataLabels = [];
  const checkSource = (key, label) => {
    if (ds[key] && ds[key].ok === false) missingDataLabels.push(label);
  };
  checkSource("quote", "实时行情");
  checkSource("kline", "日K线");
  if (!isEtf) {
    checkSource("riskAnn", "近30天公告排雷");
    checkSource("riskUnlock", "解禁排雷");
    checkSource("riskPreloss", "业绩预亏排雷");
  }

  const tech = computeStockTechnicalsFromBars(stockData?.bars || [], {
    targetDate,
    livePrice: price,
    estTurnoverYuan,
    priceDecimals,
  });

  // 1. Hard Red-Line Checks (一票否决)
  const mainBoardOk = isMainBoardStock(code);
  const stFlag = !isEtf && isStName(name);
  const suspended = Boolean(stockData?.suspended) || price <= 0;
  let listedOk = false;
  let listedDetail = "";
  const barCnt = tech?.barCount ?? (Array.isArray(stockData?.bars) ? stockData.bars.length : 0);
  const listDateStr = String(stockData?.list_date || "");
  if (barCnt >= 60) {
    listedOk = true;
    listedDetail = `历史K线 ${barCnt} 根（满60交易日）`;
  } else if (listDateStr.length >= 10 && targetDate.length >= 10) {
    const calDiff = Math.floor((Date.parse(`${targetDate}T00:00:00Z`) - Date.parse(`${listDateStr.slice(0, 10)}T00:00:00Z`)) / (24 * 3600 * 1000));
    listedOk = calDiff >= 100;
    listedDetail = listedOk ? `上市日 ${listDateStr.slice(0, 10)}（满60交易日）` : `上市日 ${listDateStr.slice(0, 10)}，疑似不足60交易日`;
  } else {
    listedOk = false;
    listedDetail = `有效K线仅 ${barCnt} 根，不足60交易日`;
  }

  const avg5dYuan = tech?.prev5AvgTurnoverYuan ?? 0;
  const liqThresholdYuan = isEtf ? 5e7 : 1e8;
  const liqOk = tech !== null && avg5dYuan >= liqThresholdYuan;
  const trOk = isEtf ? true : estTurnoverRate >= 1.5;

  const riskMissing =
    !isEtf &&
    ((ds.riskAnn && ds.riskAnn.ok === false) ||
      (ds.riskUnlock && ds.riskUnlock.ok === false) ||
      (ds.riskPreloss && ds.riskPreloss.ok === false));
  const riskObj = stockData?.risk || { passed: false, reasons: ["排雷数据缺失"] };
  const riskPassed = isEtf ? true : !riskMissing && Boolean(riskObj.passed);

  const hardChecks = isEtf
    ? [
        {
          label: "ETF 品种校验",
          status: cashOrBondEtf ? "fail" : "pass",
          detail: cashOrBondEtf
            ? "货币/债券类 ETF 属现金或固收管理工具，不适用短线波段趋势模型"
            : `${code.startsWith("15") ? "深市" : "沪市"}场内 ETF（普通 A 股账户可买 · 免印花税 · 3位小数报价）`,
        },
        {
          label: "停牌校验",
          status: !suspended ? "pass" : "fail",
          detail: suspended ? "停牌或无有效成交价" : "正常交易",
        },
        {
          label: "上市满 60 交易日",
          status: ds.kline?.ok === false ? "missing" : listedOk ? "pass" : "fail",
          detail: ds.kline?.ok === false ? "日K线拉取失败，无法核验上市天数" : listedDetail,
        },
        {
          label: "流动性（近5日均额≥5000万）",
          status: ds.kline?.ok === false || tech === null ? "missing" : liqOk ? "pass" : "fail",
          detail:
            ds.kline?.ok === false || tech === null
              ? "日K线不足20日，无法计算近5日均额"
              : `近5日日均成交 ${(avg5dYuan / 1e8).toFixed(2)} 亿元（免受个股低换手误杀）`,
        },
        {
          label: "免公司公告雷",
          status: "pass",
          detail: "场内指数基金无 ST、大股东减持、限售解禁与业绩预亏风险",
        },
      ]
    : [
        {
          label: "沪深主板校验",
          status: mainBoardOk ? "pass" : "fail",
          detail: mainBoardOk ? "60/00 沪深主板合规" : `非沪深主板（${code.slice(0, 2)}开头），本模型红线禁止买入`,
        },
        {
          label: "ST 与停牌校验",
          status: !stFlag && !suspended ? "pass" : "fail",
          detail: stFlag ? "ST / 退市警示标的，直接剔除" : suspended ? "停牌或无有效成交价" : "正常交易，非ST",
        },
        {
          label: "上市满 60 交易日",
          status: ds.kline?.ok === false ? "missing" : listedOk ? "pass" : "fail",
          detail: ds.kline?.ok === false ? "日K线拉取失败，无法核验上市天数" : listedDetail,
        },
        {
          label: "流动性（近5日均额≥1亿）",
          status: ds.kline?.ok === false || tech === null ? "missing" : liqOk ? "pass" : "fail",
          detail:
            ds.kline?.ok === false || tech === null
              ? "日K线不足20日，无法计算近5日均额"
              : `近5日均额 ${(avg5dYuan / 1e8).toFixed(2)} 亿元`,
        },
        {
          label: "换手率（折算≥1.5%）",
          status: trOk ? "pass" : "fail",
          detail: `折算全天换手 ${estTurnoverRate.toFixed(2)}%`,
        },
        {
          label: "三合一排雷（公告/解禁/预亏）",
          status: riskMissing ? "missing" : riskPassed ? "pass" : "fail",
          detail: riskMissing
            ? `排雷接口部分失败（${missingDataLabels.filter(x => x.includes("排雷")).join("、")}），按 fail-closed 拦截`
            : riskPassed
            ? "近30天无减持/立案/退市公告，未来30天无大额解禁，最新业绩无预亏"
            : (riskObj.reasons || ["触发排雷规则"]).join("；"),
        },
      ];

  // 2. Microstructure & Scoring (exact parity with Python stock 5/6-dim and ETF close/midday)
  const micro = computeIntradayMicrostructure({
    price,
    prev_close: prevClose,
    open: openP,
    high: highP,
    low: lowP,
    volume_lots: stockData?.volume_lots,
    amount_yuan: amountYuan,
  });
  const board = stockData?.board || {
    board_code: "",
    board_name: isEtf ? (cashOrBondEtf ? "现金/固收ETF" : code.startsWith("15") ? "深市场内ETF" : "沪市场内ETF") : stockData?.industry_name || "未知板块",
    stage: isEtf ? "ETF专属口径" : "非当前主线前排",
    in_live_pool: isEtf,
    main_rank: 99,
  };
  const lhbNetYi =
    !isEtf && stockData?.lhb && stockData.lhb.net_buy_yi !== null && stockData.lhb.net_buy_yi !== undefined
      ? Number(stockData.lhb.net_buy_yi)
      : null;
  const mainFlowYuan =
    stockData?.main_net_inflow_yuan !== null && stockData?.main_net_inflow_yuan !== undefined
      ? Number(stockData.main_net_inflow_yuan)
      : null;

  let scoreRes = { score: 0, components: {}, tags: { ma_tag: "样本不足", pattern_tag: "样本不足", micro_tag: "", vol_tag: "" } };
  if (cashOrBondEtf) {
    scoreRes = { score: 0, components: {}, tags: { ma_tag: "固收/现金工具", pattern_tag: "不套波段模型", micro_tag: "", vol_tag: "" } };
  } else if (tech !== null && price > 0) {
    if (isEtf) {
      const etfInp = {
        close: price,
        ma5: tech.ma5,
        ma10: tech.ma10,
        ma20: tech.ma20,
        high10_close: tech.high10,
        vol_ratio_5d: tech.volRatio5d,
        avg5d_turnover_yuan: avg5dYuan,
        amount_yuan: amountYuan > 0 ? amountYuan : estTurnoverYuan,
        main_net_inflow_yuan: mainFlowYuan,
      };
      scoreRes = isMidday ? scoreEtfMidday({ ...etfInp, microstructure: micro }) : scoreEtfClose(etfInp);
    } else {
      const commonInp = {
        close: price,
        ma5: tech.ma5,
        ma10: tech.ma10,
        ma20: tech.ma20,
        high10_close: tech.high10,
        vol_ratio_5d: tech.volRatio5d,
        est_turnover_rate_pct: estTurnoverRate,
        amount_yuan: amountYuan > 0 ? amountYuan : estTurnoverYuan,
        main_net_inflow_yuan: mainFlowYuan,
        board_main_rank: Number(board.main_rank || 99),
        lhb_net_buy_yi: lhbNetYi,
      };
      scoreRes = isMidday ? scoreStockMidday6Dim({ ...commonInp, microstructure: micro }) : scoreStock5Dim(commonInp);
    }
  }
  const scoreThreshold = isMidday ? 76 : 72;
  const scoreBreakdown = cashOrBondEtf
    ? []
    : isEtf
    ? isMidday
      ? [
          { label: "早盘分时防骗炮", value: scoreRes.components.micro_25 ?? 0, max: 25, note: scoreRes.tags.micro_tag || "--" },
          { label: "趋势与均线结构", value: scoreRes.components.trend_25 ?? 0, max: 25, note: scoreRes.tags.ma_tag || "--" },
          { label: "量价突破与回踩", value: scoreRes.components.pattern_20 ?? 0, max: 20, note: scoreRes.tags.pattern_tag || "--" },
          { label: "主力资金净流入", value: scoreRes.components.fundflow_15 ?? 0, max: 15, note: mainFlowYuan !== null ? `${mainFlowYuan >= 0 ? "+" : ""}${(mainFlowYuan / 1e8).toFixed(2)}亿` : "中性计分" },
          { label: "成交活跃与流动性", value: scoreRes.components.liquidity_15 ?? 0, max: 15, note: `均额${(avg5dYuan / 1e8).toFixed(1)}亿 · ${scoreRes.tags.vol_tag || "--"}` },
        ]
      : [
          { label: "趋势与均线结构", value: scoreRes.components.trend_30 ?? 0, max: 30, note: scoreRes.tags.ma_tag || "--" },
          { label: "量价突破与回踩", value: scoreRes.components.pattern_30 ?? 0, max: 30, note: scoreRes.tags.pattern_tag || "--" },
          { label: "主力资金净流入", value: scoreRes.components.fundflow_20 ?? 0, max: 20, note: mainFlowYuan !== null ? `${mainFlowYuan >= 0 ? "+" : ""}${(mainFlowYuan / 1e8).toFixed(2)}亿` : "中性计分" },
          { label: "成交活跃与流动性", value: scoreRes.components.liquidity_20 ?? 0, max: 20, note: `均额${(avg5dYuan / 1e8).toFixed(1)}亿 · ${scoreRes.tags.vol_tag || "--"}` },
        ]
    : isMidday
    ? [
        { label: "早盘分时防骗炮", value: scoreRes.components.micro_25 ?? 0, max: 25, note: scoreRes.tags.micro_tag || "--" },
        { label: "趋势与量能形态", value: scoreRes.components.trend_vol_20 ?? 0, max: 20, note: `${scoreRes.tags.ma_tag}/${scoreRes.tags.pattern_tag}` },
        { label: "折算换手健康度", value: scoreRes.components.turnover_15 ?? 0, max: 15, note: `${estTurnoverRate.toFixed(1)}%` },
        { label: "主力净流入占比", value: scoreRes.components.fundflow_15 ?? 0, max: 15, note: mainFlowYuan !== null ? `${mainFlowYuan >= 0 ? "+" : ""}${(mainFlowYuan / 1e8).toFixed(2)}亿` : "中性计分" },
        { label: "板块内主板地位", value: scoreRes.components.board_rank_15 ?? 0, max: 15, note: board.main_rank < 99 ? `第${board.main_rank}名` : "未进前排" },
        { label: "近5日龙虎榜", value: scoreRes.components.lhb_10 ?? 0, max: 10, note: lhbNetYi !== null ? `${lhbNetYi >= 0 ? "+" : ""}${lhbNetYi.toFixed(2)}亿` : "未上榜(中性)" },
      ]
    : [
        { label: "趋势与量能形态", value: scoreRes.components.trend_vol_30 ?? 0, max: 30, note: `${scoreRes.tags.ma_tag}/${scoreRes.tags.pattern_tag}` },
        { label: "折算换手健康度", value: scoreRes.components.turnover_20 ?? 0, max: 20, note: `${estTurnoverRate.toFixed(1)}%` },
        { label: "主力净流入占比", value: scoreRes.components.fundflow_20 ?? 0, max: 20, note: mainFlowYuan !== null ? `${mainFlowYuan >= 0 ? "+" : ""}${(mainFlowYuan / 1e8).toFixed(2)}亿` : "中性计分" },
        { label: "板块内主板地位", value: scoreRes.components.board_rank_20 ?? 0, max: 20, note: board.main_rank < 99 ? `第${board.main_rank}名` : "未进前排" },
        { label: "近5日龙虎榜", value: scoreRes.components.lhb_10 ?? 0, max: 10, note: lhbNetYi !== null ? `${lhbNetYi >= 0 ? "+" : ""}${lhbNetYi.toFixed(2)}亿` : "未上榜(中性)" },
      ];

  // 3. Trade Levels & Stop/Trailing Rules
  const rawLevels = calcTradeLevels({
    refPrice: price,
    prevClose,
    code,
    ma5: tech?.ma5 || 0,
    strategyCfg: strat,
    tradeDate: targetDate,
    name,
    limitUpOverride: Number(stockData?.limit_up || 0),
    limitDownOverride: Number(stockData?.limit_down || 0),
  });
  const inferredLimitPct =
    prevClose > 0 && rawLevels.limitUp > prevClose
      ? Math.round(((rawLevels.limitUp - prevClose) / prevClose) * 100) >= 25
        ? 30
        : Math.round(((rawLevels.limitUp - prevClose) / prevClose) * 100) >= 15
        ? 20
        : 10
      : isEtf
      ? isEtf20Pct(code, name)
        ? 20
        : 10
      : code.startsWith("30") || code.startsWith("68")
      ? 20
      : code.startsWith("4") || code.startsWith("8") || code.startsWith("92")
      ? 30
      : 10;
  const headroom =
    prevClose > 0 && rawLevels.limitUp > 0 ? roundHalfUp((rawLevels.limitUp - price) / prevClose, 4) : 0;
  const abandonRule = isMidday
    ? `13:00午后开盘突破追高上限(${fmtPx(rawLevels.maxBuyPrice)}) / 封死涨停(${fmtPx(rawLevels.limitUp)})则放弃`
    : `14:50前突破追高上限(${fmtPx(rawLevels.maxBuyPrice)}) / 封死涨停(${fmtPx(rawLevels.limitUp)}) / 尾盘收盘跌破5日线(${fmtPx(tech?.ma5 || 0)})则放弃`;
  const levels = {
    ref_price: price,
    limit_down: rawLevels.limitDown,
    limit_up: rawLevels.limitUp,
    headroom_to_limit: headroom,
    max_buy_price: rawLevels.maxBuyPrice,
    stop_loss: rawLevels.stopLoss,
    take_profit: rawLevels.takeProfit,
    breakeven_trigger_price: rawLevels.breakevenTriggerPrice,
    abandon_rule: abandonRule,
  };

  // 4. Live Model Gate Checks (大盘 + 板块[个股] + 打分 + 涨停空间/午盘微结构)
  const regime = marketContext?.marketRegime || null;
  const hasRegime = Boolean(regime && regime.regime);
  const regimeOk = hasRegime && regime.regime === "attack";
  const reqAbove = Number(regime?.required_above || 2);
  const deepBear = Boolean(regime?.deep_bear_active);
  const regimeDetail = !hasRegime
    ? "暂无大盘指数20/60日线状态"
    : regimeOk
    ? `${regime.above_count}/${regime.total_count} 核心指数站上20日线（进攻期）`
    : deepBear
    ? `深熊强化（全线低于60日线）：仅 ${regime.above_count}/${regime.total_count} 站上20日线，需满 ${reqAbove}/4 才开仓`
    : `${regime.above_count}/${regime.total_count} 核心指数站上20日线（${regime.label || "观望"}），不开新仓`;

  const sent = marketContext?.sentiment || null;
  const sentScore = sent && sent.score !== null && sent.score !== undefined ? Number(sent.score) : null;
  const sentMetrics = sent?.metrics || {};
  const sentMin = isMidday ? (sentMetrics.zb_rate_pct == null ? 65 : 58) : 45;
  const sentMax = 82;
  let sentOk = sentScore !== null && sentScore >= sentMin && sentScore <= sentMax;
  const sentIssues = [];
  if (sentScore === null) {
    sentOk = false;
    sentIssues.push("暂无今日大盘情绪分");
  } else if (sentScore < sentMin || sentScore > sentMax) {
    sentIssues.push(`大盘情绪 ${Math.round(sentScore)} 不在 [${sentMin}, ${sentMax}] 开仓区间`);
  }
  if (isMidday) {
    if (sentMetrics.zb_rate_pct != null && Number(sentMetrics.zb_rate_pct) > 35) {
      sentOk = false;
      sentIssues.push(`炸板率 ${Number(sentMetrics.zb_rate_pct).toFixed(1)}% 超 35% 红线`);
    }
    if (sentMetrics.vol_ratio_20d != null && Number(sentMetrics.vol_ratio_20d) < 0.9) {
      sentOk = false;
      sentIssues.push(`量能 ${Number(sentMetrics.vol_ratio_20d).toFixed(2)} 倍低于 0.90 倍`);
    }
  }

  const boardAttackOk = isEtf ? true : Boolean(board.in_live_pool) && ATTACK_STAGES.has(String(board.stage || ""));
  const scoreOk = tech !== null && scoreRes.score >= scoreThreshold;
  const headroomOk = levels.headroom_to_limit >= 0.02 - 1e-9;
  const middayVetoes = isMidday ? checkMiddayMicrostructureVetoes({ pct_chg: pctChg }, micro, strat) : [];
  const microOk = headroomOk && middayVetoes.length === 0;

  const gateChecks = cashOrBondEtf
    ? []
    : [
    { label: "大盘趋势大门（20/60日线）", status: regimeOk ? "pass" : "fail", detail: regimeDetail },
    {
      label: isMidday ? "午盘情绪与生态大门" : "大盘情绪大门（45–82）",
      status: sentOk ? "pass" : "fail",
      detail: sentOk ? `大盘情绪 ${Math.round(sentScore)} 分，满足开仓环境` : sentIssues.join("；"),
    },
    ...(isEtf
      ? []
      : [
          {
            label: "所属板块主线阶段",
            status: boardAttackOk ? "pass" : "fail",
            detail: boardAttackOk
              ? `${board.board_name}（${board.stage}）· 主板第${board.main_rank}名`
              : `${board.board_name}（${board.stage || "非当前主线前排"}），不在今日前排主线进攻池，按实盘策略不开仓`,
          },
        ]),
    {
      label: isEtf ? `ETF 量化打分（≥${scoreThreshold}分）` : `量化打分（≥${scoreThreshold}分）`,
      status: scoreOk ? "pass" : "fail",
      detail: `当前 ${scoreRes.score.toFixed(1)} 分（${scoreRes.tags.ma_tag} / ${scoreRes.tags.pattern_tag}${scoreRes.tags.micro_tag ? ` / ${scoreRes.tags.micro_tag}` : ""}）`,
    },
    {
      label: isMidday ? "涨停空间与早盘防骗炮" : "距涨停安全空间（≥2%）",
      status: microOk ? "pass" : "fail",
      detail: microOk
        ? `距涨停空间 ${(levels.headroom_to_limit * 100).toFixed(1)}%${isEtf ? `（±${inferredLimitPct}%涨跌停）` : ""}${isMidday ? "，早盘微结构无骗炮信号" : ""}`
        : [
            !headroomOk ? `距涨停空间仅 ${(levels.headroom_to_limit * 100).toFixed(1)}% 不足 2%` : "",
            ...middayVetoes,
          ]
            .filter(Boolean)
            .join("；"),
    },
  ];

  // 5. Short-Term Rhythm Warning Hints (daily_stock_analysis style ⚠️ — informational only, NEVER overrides model)
  const warningHints = [];
  if (rawQuoteDate && marketTargetDate && rawQuoteDate > marketTargetDate) {
    warningHints.push({
      label: "云端大盘节点待同步",
      status: "warn",
      detail: `实时行情已更新至 ${rawQuoteDate}，云端大盘情绪与板块仍为 ${marketTargetDate} 上一节点，待下一交易节点刷新`,
    });
  }
  if (!isEtf && ds.board && ds.board.ok === false) {
    warningHints.push({
      label: "板块信息拉取降级",
      status: "warn",
      detail: `${ds.board.error || "板块接口超时"}，板块地位暂按中性/未进前排参考`,
    });
  }
  if (tech?.bias5Pct !== null && tech?.bias5Pct !== undefined && tech.bias5Pct > 8.0) {
    warningHints.push({
      label: "5日乖离偏高",
      status: "warn",
      detail: `BIAS5 +${tech.bias5Pct.toFixed(1)}% 偏离5日线较远，盘中严守追高上限 ${fmtPx(levels.max_buy_price)}`,
    });
  }
  if (tech?.bias10Pct !== null && tech?.bias10Pct !== undefined && tech.bias10Pct > 15.0) {
    warningHints.push({
      label: "10日乖离偏高",
      status: "warn",
      detail: `BIAS10 +${tech.bias10Pct.toFixed(1)}%，短线获利盘较厚，切勿情绪化追单`,
    });
  }
  const upperShadowPct = prevClose > 0 ? roundHalfUp((Math.max(0, highP - Math.max(openP, price)) / prevClose) * 100, 2) : 0;
  if (upperShadowPct > 2.5) {
    warningHints.push({
      label: "当日上影偏长",
      status: "warn",
      detail: `上影线 ${upperShadowPct.toFixed(1)}%，上方存在一定抛压`,
    });
  }
  if (tech?.atr14Pct !== null && tech?.atr14Pct !== undefined && tech.atr14Pct >= 4.5) {
    warningHints.push({
      label: isEtf ? "ETF 波动较宽" : "股性波动较宽",
      status: "warn",
      detail: `近14日日均波幅(ATR) ${tech.atr14Pct.toFixed(1)}%，盘中振幅较大请设好条件单`,
    });
  }

  // 6. Personal Account Sizing & Existing Holding Exit Checkup
  const hasAccount = Boolean(localAccount && localAccount.initialCapital > 0);
  const sizingAccountCfg = isEtf
    ? { ...accountCfg, fees: buildEtfFeesCfg(accountCfg.fees) }
    : accountCfg;
  let sizing = { hasAccount: false, eligible: false, shares: 0, cash_needed: 0, rt_fee_pct: 0, reason: "在顶部填写你的本金后自动计算可买几百股" };
  let holdingCheck = null;

  if (hasAccount) {
    const positions = localAccount.positions || [];
    const sameDayPendingBuys = (localAccount.pendingOrders || []).filter(
      o => String(o.tradeDate || "") === targetDate && String(o.side || "").toUpperCase() === "BUY"
    );
    const pendingBuyCodes = new Set(sameDayPendingBuys.map(o => String(o.code)));
    const feesCfg = accountCfg.fees;
    const slip = Number(feesCfg.slippage_one_way_pct ?? 0.0010);
    let reservedCash = 0;
    for (const po of sameDayPendingBuys) {
      const pShares = Number(po.shares || 0);
      const pRef = Number(po.refPrice || 0);
      if (pShares > 0 && pRef > 0) {
        const poIsEtf = isEtfCode(po.code);
        const poDec = poIsEtf ? 3 : 2;
        const poFees = poIsEtf ? buildEtfFeesCfg(feesCfg) : feesCfg;
        const g = roundHalfUp(roundHalfUp(pRef * (1 + slip), poDec) * pShares, 2);
        reservedCash += g + calcBuyFee(g, poFees).total;
      }
    }

    const heldPos = positions.find(p => p.code === code) || null;
    if (heldPos) {
      const shares = Number(heldPos.shares || 0);
      const avgCost = Number(heldPos.avgCost || 0);
      const mv = roundHalfUp(shares * price, 2);
      const costBasis = avgCost * shares;
      const entryDenom = Number(heldPos.entryCostTotal) > 0 ? Number(heldPos.entryCostTotal) : costBasis;
      const unrealizedPnl = roundHalfUp(mv - costBasis, 2);
      const retPct = entryDenom > 0 ? roundHalfUp((unrealizedPnl / entryDenom) * 100, 2) : 0;
      const sellTriggers = [];
      const sl = Number(heldPos.stopLoss || 0);
      const tp = Number(heldPos.takeProfit || 0);
      const stage = String(heldPos.trailingStage || "initial");
      const liveQuoteForRetreat = {
        price,
        prev_close: prevClose,
        open: openP,
        high: highP,
        low: lowP,
        pct_chg: pctChg,
        volume_lots: stockData?.volume_lots,
        amount_yuan: amountYuan,
      };
      if (sl > 0 && price <= sl) {
        const cls = classifyStopExit(stage, { isGapOpen: false });
        sellTriggers.push(`${cls.reason}（现价 ${fmtPx(price)} <= 触发线 ${fmtPx(sl)}）`);
      }
      if (tp > 0 && price >= tp) {
        sellTriggers.push(`达到止盈价（${fmtPx(price)} >= ${fmtPx(tp)}）`);
      }
      if (!isMidday && tech && tech.ma10 > 0 && price < tech.ma10) {
        sellTriggers.push(`现价 ${fmtPx(price)} 低于 10 日线 ${fmtPx(tech.ma10)}（若收盘未收回将触发趋势离场）`);
      }
      if (!isEtf) {
        const trackedBoardInfo = heldPos.boardCode && marketContext?.boardsByCode ? marketContext.boardsByCode[heldPos.boardCode] : null;
        const boardRetreat = board.stage === "退潮" || trackedBoardInfo?.stage === "退潮";
        const boardOutTop20 = Boolean(trackedBoardInfo && trackedBoardInfo.in_top20 === false && Number(trackedBoardInfo.excess_pct) < -0.5);
        if ((boardRetreat || boardOutTop20) && (!isMidday || isMiddayRetreatSellConfirmed(liveQuoteForRetreat))) {
          if (boardRetreat) {
            sellTriggers.push(`所属板块 ${trackedBoardInfo?.board_name || board.board_name} 转入退潮${isMidday ? "且个股走弱" : ""}`);
          } else {
            sellTriggers.push(`所属板块 ${trackedBoardInfo.board_name} 跌出前20且跑输大盘${Number(trackedBoardInfo.excess_pct).toFixed(1)}%`);
          }
        }
      }
      holdingCheck = {
        shares,
        avgCost: roundHalfUp(avgCost, 3),
        stopLoss: sl,
        trailingStage: stage,
        unrealizedPnl,
        returnPct: retPct,
        sellTriggers,
        actionAdvice: sellTriggers.length > 0 ? "已触及卖出提醒条件，请结合盘口按纪律离场" : "暂未触及止损/移动止盈/破10日线，继续按条件单持有",
      };
    }

    const totalMv = positions.reduce((s, p) => s + Number(p.shares) * (p.code === code ? price : Number(p.lastClose || p.avgCost)), 0);
    const liveEquity = roundHalfUp(Number(localAccount.cash || 0) + totalMv, 2);
    const liveNav = Number(localAccount.totalSharesUnits) > 0 ? liveEquity / Number(localAccount.totalSharesUnits) : 1.0;
    const effPeak = Math.max(Number(localAccount.peakUnitNav || 1.0), liveNav);
    const liveDd = effPeak > 0 ? Math.max(0, (effPeak - liveNav) / effPeak) : 0;
    const regEff = resolveEffectiveMaxPositions({
      baseMaxPositions: accountCfg.max_positions,
      regime: hasRegime ? regime.regime : "attack",
      liveCycleDd: liveDd,
      buyPaused: Boolean(localAccount.buyPaused),
      drawdownMode: "cooldown",
      riskCfg: accountCfg.risk,
    });
    const slotsLeft = Math.max(regEff.effective_max_positions - positions.length - sameDayPendingBuys.length, 0);
    const occupiedBoards = new Set([
      ...positions.map(p => p.boardCode).filter(Boolean),
      ...sameDayPendingBuys.map(o => o.boardCode).filter(Boolean),
    ]);
    const sameBoard = !isEtf && Boolean(board.board_code) && occupiedBoards.has(board.board_code);
    const remainingCash = roundHalfUp(Math.max(0, Number(localAccount.cash || 0) - reservedCash), 2);

    if (cashOrBondEtf) {
      sizing = { hasAccount: true, eligible: false, shares: 0, cash_needed: 0, rt_fee_pct: 0, reason: "货币/债券类 ETF 属现金或固收工具，不按短线波段模型计算买单" };
    } else if (heldPos) {
      sizing = { hasAccount: true, eligible: false, shares: 0, cash_needed: 0, rt_fee_pct: 0, reason: `你当前已持有该${isEtf ? " ETF" : "股"}，不重复开新仓` };
    } else if (pendingBuyCodes.has(code)) {
      sizing = { hasAccount: true, eligible: false, shares: 0, cash_needed: 0, rt_fee_pct: 0, reason: `今日已挂单该${isEtf ? " ETF" : "股"}，不重复开新仓` };
    } else if (sameBoard) {
      sizing = { hasAccount: true, eligible: false, shares: 0, cash_needed: 0, rt_fee_pct: 0, reason: `同板块（${board.board_name}）已有持仓或今日买单，防单一主线过度集中` };
    } else if (localAccount.buyPaused) {
      sizing = { hasAccount: true, eligible: false, shares: 0, cash_needed: 0, rt_fee_pct: 0, reason: "个人账本处于15%回撤熔断冷静期，暂停新开仓" };
    } else if (slotsLeft <= 0) {
      sizing = {
        hasAccount: true,
        eligible: false,
        shares: 0,
        cash_needed: 0,
        rt_fee_pct: 0,
        reason: regEff.blocked_reason || `当前已满仓（持仓+挂单${positions.length + sameDayPendingBuys.length}/${Math.max(1, regEff.effective_max_positions)}只）`,
      };
    } else {
      const sz = calcSingleOrderSize(price, {
        remainingCash,
        remainingSlots: slotsLeft,
        totalEquity: liveEquity,
        accountCfg: sizingAccountCfg,
        priceDecimals,
      });
      sizing = { hasAccount: true, ...sz };
    }
  }

  // 7. Final Fail-Closed Verdict
  const hardFailed = hardChecks.filter(c => c.status === "fail");
  const stockGatesPass = boardAttackOk && scoreOk && microOk;
  const marketGatesPass = regimeOk && sentOk;

  let verdictCode = "WATCH_ONLY";
  let verdictLabel = "暂不满足开仓 · 仅观察";
  let verdictTone = "warn";
  let verdictSummary = "";
  let canBuy = false;

  if (cashOrBondEtf) {
    verdictCode = "ETF_NON_EQUITY";
    verdictLabel = "现金/固收 ETF · 不套波段模型";
    verdictTone = "warn";
    verdictSummary = "该标的属货币/债券类 ETF，日常波动极小，主要作闲钱管理或稳健配置，不套用短线波段打分与买点判断。";
  } else if (hardFailed.length > 0) {
    verdictCode = "BLOCKED_REDLINE";
    verdictLabel = "硬红线否决 · 禁止买入";
    verdictTone = "down";
    verdictSummary = `触发 ${hardFailed.length} 项硬红线：${hardFailed.map(x => x.detail).join("；")}。以下打分与点位仅作看盘参考。`;
  } else if (missingDataLabels.length > 0 || tech === null) {
    verdictCode = "INCOMPLETE_DATA";
    verdictLabel = "关键数据缺失 · 禁止下单";
    verdictTone = "warn";
    verdictSummary = `缺少 ${missingDataLabels.join("、") || "足够日K线样本"}，按 fail-closed 原则不给买入建议。`;
  } else if (!stockGatesPass) {
    verdictCode = "WATCH_ONLY";
    verdictLabel = "暂不满足开仓 · 先观望";
    verdictTone = "warn";
    const unmet = gateChecks.slice(2).filter(c => c.status !== "pass").map(c => c.label);
    verdictSummary = isEtf
      ? `该 ETF 通过流动性与上市红线，但尚未满足：${unmet.join("、")}。`
      : `个股通过硬红线与排雷，但尚未满足：${unmet.join("、")}。`;
  } else if (!marketGatesPass) {
    verdictCode = "MARKET_BLOCKED";
    verdictLabel = isEtf ? "ETF 达标 · 但大盘未开门" : "个股达标 · 但大盘未开门";
    verdictTone = "warn";
    verdictSummary = isEtf
      ? `ETF 专属打分 ${scoreRes.score.toFixed(1)} 达标，但当前大盘环境不支持开仓，管住手先放观察池。`
      : `个股得分 ${scoreRes.score.toFixed(1)} 且属主线进攻板块，但当前大盘环境不支持开仓，管住手先放观察池。`;
  } else if (hasAccount && !sizing.eligible) {
    verdictCode = "ACCOUNT_LIMITED";
    verdictLabel = "标的达标 · 当前账本受限";
    verdictTone = "warn";
    verdictSummary = `标的与大盘均符合${isEtf ? " ETF 诊股" : "实盘模型"}条件，但受个人账本限制：${sizing.reason}。`;
  } else {
    verdictCode = "BUY_QUALIFIED";
    verdictLabel = isEtf ? "符合 ETF 诊股开仓条件" : "符合实盘开仓条件";
    verdictTone = "up";
    verdictSummary = isEtf
      ? `ETF 专属口径体检通过，${isMidday ? "午盘防骗炮" : "尾盘标准"}得分 ${scoreRes.score.toFixed(1)} 达标，大盘处进攻期（免印花税，仅限诊股自选参考）。`
      : `主板硬红线与排雷全通过，${isMidday ? "午盘防骗炮" : "尾盘标准"}得分 ${scoreRes.score.toFixed(1)} 达标，大盘与板块同处进攻期。`;
    canBuy = true;
  }

  return {
    code,
    name,
    mode,
    assetType,
    priceDecimals,
    limitPct: inferredLimitPct,
    price,
    prevClose,
    pctChg,
    quoteTime,
    verdictCode,
    verdictLabel,
    verdictTone,
    verdictSummary,
    canBuy,
    score: scoreRes.score,
    scoreThreshold,
    scoreBreakdown,
    board,
    hardChecks,
    gateChecks,
    warningHints,
    levels,
    sizing,
    holdingCheck,
    missingDataLabels,
    technicals: {
      ma5: tech?.ma5 ?? null,
      ma10: tech?.ma10 ?? null,
      ma20: tech?.ma20 ?? null,
      high10: tech?.high10 ?? null,
      volRatio5d: tech?.volRatio5d ?? null,
      estTurnoverRate,
      estTurnoverYi: roundHalfUp(estTurnoverYuan / 1e8, 2),
      prev5AvgTurnoverYi: tech ? roundHalfUp(avg5dYuan / 1e8, 2) : null,
      mainNetInflowYi: mainFlowYuan !== null ? roundHalfUp(mainFlowYuan / 1e8, 2) : null,
      lhbNetBuyYi: lhbNetYi !== null ? roundHalfUp(lhbNetYi, 2) : null,
      atr14Pct: tech?.atr14Pct ?? null,
      bias5Pct: tech?.bias5Pct ?? null,
      bias10Pct: tech?.bias10Pct ?? null,
      upperShadowPct,
      vwap: micro.vwap,
      closeLocPct: micro.close_loc !== null ? roundHalfUp(micro.close_loc * 100, 0) : null,
    },
  };
}

// =====================================================================
// Pre-truncation full-ledger versioned metrics & strict gap-halt mirror
// (100% numeric parity with Python src/ashare/engine/metrics.py)
// =====================================================================

const APPROX_PRICING_BASES = new Set([
  "daily_approx",
  "approx",
  "missing_minute_approx",
  "close_approx",
  "insufficient_evidence",
]);

function _mFloat(val, fallback = 0) {
  if (val === null || val === undefined || val === "") return fallback;
  const n = Number(val);
  return Number.isFinite(n) ? n : fallback;
}

function _mBool(val) {
  if (typeof val === "boolean") return val;
  const s = String(val ?? "").trim().toLowerCase();
  return s === "true" || s === "1" || s === "yes";
}

function _mDate(row) {
  return String(row?.trade_date || row?.tradeDate || row?.date || "").slice(0, 10);
}

function _mVer(row) {
  return String(row?.strategy_rule_version || row?.strategyRuleVersion || "").trim();
}

function _mCalDayDiff(dEnd, dStart) {
  if (!dEnd || !dStart) return 0;
  const a = Date.parse(`${dEnd}T00:00:00Z`);
  const b = Date.parse(`${dStart}T00:00:00Z`);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return 0;
  return Math.max(0, Math.round((a - b) / (24 * 3600 * 1000)));
}

function _aggregateClosedRoundsJs(trades) {
  const byRound = new Map();
  const order = [];
  for (let i = 0; i < trades.length; i += 1) {
    const t = trades[i];
    if (String(t?.side || "").toUpperCase() !== "SELL") continue;
    const rid = String(t?.round_id || t?.roundId || "").trim() || String(t?.trade_id || t?.tradeId || `LEGACY-${i}`);
    const td = _mDate(t);
    const ver = _mVer(t);
    let w = _mFloat(t?.slot_weight !== undefined ? t.slot_weight : t?.shares, 1.0);
    if (w <= 0) w = 1.0;
    const retPct = _mFloat(
      t?.realized_return_pct !== undefined
        ? t.realized_return_pct
        : t?.return_pct !== undefined
        ? t.return_pct
        : t?.returnPct,
      0.0
    );
    const pnl = _mFloat(t?.realized_pnl !== undefined ? t.realized_pnl : t?.realizedPnl, 0.0);
    const fee = _mFloat(t?.fee_total !== undefined ? t.fee_total : t?.feeTotal, 0.0);
    const amb = _mBool(t?.path_ambiguous !== undefined ? t.path_ambiguous : t?.pathAmbiguous);

    if (!byRound.has(rid)) {
      byRound.set(rid, {
        round_id: rid,
        close_date: td,
        code: String(t?.code || ""),
        strategy_rule_version: ver,
        weight_sum: 0,
        weighted_ret_sum: 0,
        realized_pnl: 0,
        fee_total: 0,
        path_ambiguous: false,
      });
      order.push(rid);
    }
    const rec = byRound.get(rid);
    if (td > rec.close_date) rec.close_date = td;
    if (ver && !rec.strategy_rule_version) rec.strategy_rule_version = ver;
    rec.weight_sum += w;
    rec.weighted_ret_sum += w * retPct;
    rec.realized_pnl += pnl;
    rec.fee_total += fee;
    if (amb) rec.path_ambiguous = true;
  }

  const rounds = order.map(rid => {
    const rec = byRound.get(rid);
    const ret = rec.weight_sum > 0 ? rec.weighted_ret_sum / rec.weight_sum : 0;
    return {
      round_id: rid,
      close_date: rec.close_date,
      code: rec.code,
      strategy_rule_version: rec.strategy_rule_version,
      return_pct: Number(ret.toFixed(4)),
      realized_pnl: Number(rec.realized_pnl.toFixed(2)),
      fee_total: Number(rec.fee_total.toFixed(2)),
      path_ambiguous: rec.path_ambiguous,
    };
  });
  rounds.sort((a, b) => (a.close_date !== b.close_date ? a.close_date.localeCompare(b.close_date) : a.round_id.localeCompare(b.round_id)));
  return rounds;
}

export function computeFullLedgerMetrics(navRows = [], trades = [], options = {}) {
  const sortedNav = (navRows || [])
    .filter(r => _mDate(r))
    .map(r => ({ ...r }))
    .sort((a, b) => _mDate(a).localeCompare(_mDate(b)));
  const sortedTrades = (trades || [])
    .map(t => ({ ...t }))
    .sort((a, b) => {
      const da = _mDate(a);
      const db = _mDate(b);
      if (da !== db) return da.localeCompare(db);
      return String(a.exec_time_bj || a.trade_id || "").localeCompare(String(b.exec_time_bj || b.trade_id || ""));
    });

  const curVer = String(options.currentStrategyRuleVersion || options.current_strategy_rule_version || "").trim();
  const minDays = Number(options.minVerifiedDays ?? options.min_verified_days ?? 180);
  const minSnaps = Number(options.minVerifiedSnapshots ?? options.min_verified_snapshots ?? 120);
  const minRounds = Number(options.minVerifiedRounds ?? options.min_verified_rounds ?? 30);
  const initialCapital = Number(options.initialCapital ?? options.initial_capital ?? 0);
  const positions = Array.isArray(options.positions) ? options.positions : [];
  const sv = options.snapshotVerification || options.snapshot_verification || {};

  const navDaysCount = sortedNav.length;
  const navVals = sortedNav.map(r => _mFloat(r.unit_nav !== undefined ? r.unit_nav : r.unitNav, 1.0));
  const navDates = sortedNav.map(_mDate);

  let cumulativeReturnPct = null;
  let annualizedReturnPct = null;
  let spanCalDays = 0;
  if (navDaysCount >= 1) {
    const endNav = navVals[navVals.length - 1];
    cumulativeReturnPct = Number(((endNav - 1.0) * 100.0).toFixed(2));
    if (navDaysCount >= 2) {
      spanCalDays = _mCalDayDiff(navDates[navDates.length - 1], navDates[0]);
      if (spanCalDays >= 60 && endNav > 0) {
        annualizedReturnPct = Number(((Math.pow(endNav, 365.0 / spanCalDays) - 1.0) * 100.0).toFixed(2));
      }
    }
  }

  let allPeak = 1.0;
  let globalMaxDdPct = 0.0;
  let cycleMaxDdPct = 0.0;
  let currentCycleDdPct = 0.0;
  const exposures = [];
  const regimeDailyRets = {};
  const dailyRets = [];
  let prevNav = 1.0;

  for (let i = 0; i < sortedNav.length; i += 1) {
    const row = sortedNav[i];
    const nv = navVals[i];
    if (nv > allPeak) allPeak = nv;
    const gdd = allPeak > 0 ? ((allPeak - nv) / allPeak) * 100.0 : 0.0;
    const recGdd = _mFloat(row.global_drawdown_pct !== undefined ? row.global_drawdown_pct : row.globalDrawdownPct, 0.0);
    const effGdd = Math.max(gdd, recGdd);
    if (effGdd > globalMaxDdPct) globalMaxDdPct = effGdd;

    const cdd = _mFloat(
      row.cycle_drawdown_pct !== undefined
        ? row.cycle_drawdown_pct
        : row.drawdown_pct !== undefined
        ? row.drawdown_pct
        : row.drawdownPct,
      gdd
    );
    if (cdd > cycleMaxDdPct) cycleMaxDdPct = cdd;
    currentCycleDdPct = cdd;

    exposures.push(_mFloat(row.exposure_pct !== undefined ? row.exposure_pct : row.exposurePct, 0.0));
    if (i > 0 && prevNav > 0) {
      const rDay = nv / prevNav - 1.0;
      dailyRets.push(rDay);
      const reg = String(row.market_regime || row.marketRegime || "unknown").trim().toLowerCase() || "unknown";
      if (!regimeDailyRets[reg]) regimeDailyRets[reg] = [];
      regimeDailyRets[reg].push(rDay);
    }
    prevNav = nv;
  }

  globalMaxDdPct = Number(globalMaxDdPct.toFixed(2));
  cycleMaxDdPct = Number(cycleMaxDdPct.toFixed(2));
  currentCycleDdPct = Number(currentCycleDdPct.toFixed(2));

  let sharpeRatio = null;
  if (dailyRets.length >= 2) {
    const meanR = dailyRets.reduce((a, b) => a + b, 0) / dailyRets.length;
    const varR = dailyRets.reduce((acc, r) => acc + (r - meanR) ** 2, 0) / (dailyRets.length - 1);
    const stdR = varR > 0 ? Math.sqrt(varR) : 0;
    if (stdR > 1e-12) {
      sharpeRatio = Number(((meanR / stdR) * Math.sqrt(252.0)).toFixed(3));
    }
  }

  const calmarRatio =
    annualizedReturnPct !== null && globalMaxDdPct > 1e-9 ? Number((annualizedReturnPct / globalMaxDdPct).toFixed(3)) : null;

  const avgExposurePct = exposures.length > 0 ? Number((exposures.reduce((a, b) => a + b, 0) / exposures.length).toFixed(2)) : 0.0;

  const regimeSplitReturns = {};
  for (const reg of Object.keys(regimeDailyRets).sort()) {
    const rlist = regimeDailyRets[reg];
    const comp = rlist.reduce((acc, r) => acc * (1.0 + r), 1.0);
    regimeSplitReturns[reg] = {
      days: rlist.length,
      compounded_return_pct: Number(((comp - 1.0) * 100.0).toFixed(2)),
    };
  }

  const closedRounds = _aggregateClosedRoundsJs(sortedTrades);
  const closedCount = closedRounds.length;
  const wins = closedRounds.filter(r => r.return_pct > 0).map(r => r.return_pct);
  const losses = closedRounds.filter(r => r.return_pct <= 0).map(r => r.return_pct);
  const winRatePct = closedCount > 0 ? Number(((wins.length / closedCount) * 100.0).toFixed(2)) : null;
  const avgWin = wins.length > 0 ? wins.reduce((a, b) => a + b, 0) / wins.length : null;
  const avgLoss = losses.length > 0 ? losses.reduce((a, b) => a + b, 0) / losses.length : null;
  const profitLossRatio =
    avgWin !== null && avgLoss !== null && Math.abs(avgLoss) > 1e-12 ? Number((avgWin / Math.abs(avgLoss)).toFixed(3)) : null;
  const expectancyPct =
    closedCount > 0 ? Number((closedRounds.reduce((a, r) => a + r.return_pct, 0) / closedCount).toFixed(3)) : null;

  let maxConsecLosses = 0;
  let curConsec = 0;
  for (const r of closedRounds) {
    if (r.return_pct <= 0) {
      curConsec += 1;
      if (curConsec > maxConsecLosses) maxConsecLosses = curConsec;
    } else {
      curConsec = 0;
    }
  }

  const execTrades = sortedTrades.filter(t => {
    const s = String(t?.side || "").toUpperCase();
    return s === "BUY" || s === "SELL";
  });
  const pathAmbCount = execTrades.filter(t => _mBool(t.path_ambiguous !== undefined ? t.path_ambiguous : t.pathAmbiguous)).length;
  const pathAmbSharePct = execTrades.length > 0 ? Number(((pathAmbCount / execTrades.length) * 100.0).toFixed(2)) : 0.0;
  const totalFeeYuan = Number(
    execTrades.reduce((acc, t) => acc + _mFloat(t.fee_total !== undefined ? t.fee_total : t.feeTotal, 0), 0).toFixed(2)
  );
  const totalFeeRatePct = Number(
    execTrades.reduce((acc, t) => acc + _mFloat(t.fee_rate_pct !== undefined ? t.fee_rate_pct : t.feeRatePct, 0), 0).toFixed(4)
  );
  const feeDragPct = initialCapital > 0 ? Number(((totalFeeYuan / initialCapital) * 100.0).toFixed(3)) : Number(totalFeeRatePct.toFixed(3));

  // Strict ledger gap detection
  const gapDates = [];
  for (const t of sortedTrades) {
    const pb = String(t.pricing_basis || t.pricingBasis || "").trim().toLowerCase();
    if (APPROX_PRICING_BASES.has(pb) && _mDate(t)) gapDates.push(_mDate(t));
  }
  for (const r of sortedNav) {
    const pb = String(r.pricing_basis || r.pricingBasis || "").trim().toLowerCase();
    if ((APPROX_PRICING_BASES.has(pb) || _mBool(r.strict_gap)) && _mDate(r)) gapDates.push(_mDate(r));
  }
  gapDates.sort();
  const haltDate = gapDates.length > 0 ? gapDates[0] : "";
  const strictHalted = Boolean(haltDate);
  const strictNav = strictHalted ? sortedNav.filter(r => _mDate(r) < haltDate) : sortedNav;
  const strictTrades = strictHalted ? sortedTrades.filter(t => _mDate(t) < haltDate) : sortedTrades;
  const strictRounds = _aggregateClosedRoundsJs(strictTrades);

  const strictAllSpan = strictNav.length >= 2 ? _mCalDayDiff(_mDate(strictNav[strictNav.length - 1]), _mDate(strictNav[0])) : 0;
  const allSpanDays = strictHalted ? strictAllSpan : Number(sv.span_days ?? spanCalDays);
  const allSnapDays = strictHalted ? strictNav.length : Number(sv.snapshot_days ?? strictNav.length);
  const curStrictNav = curVer ? strictNav.filter(r => _mVer(r) === curVer) : strictNav;
  const curStrictRounds = curVer ? strictRounds.filter(r => r.strategy_rule_version === curVer) : strictRounds;
  const curNavSpan = curStrictNav.length >= 2 ? _mCalDayDiff(_mDate(curStrictNav[curStrictNav.length - 1]), _mDate(curStrictNav[0])) : 0;
  const curSpanDays = strictHalted ? curNavSpan : Number(sv.current_version_span_days ?? curNavSpan);
  const curSnapDays = strictHalted ? curStrictNav.length : Number(sv.current_version_snapshot_days ?? curStrictNav.length);

  const allReached = !strictHalted && allSpanDays >= minDays && allSnapDays >= minSnaps && strictRounds.length >= minRounds;
  const curReached = !strictHalted && curSpanDays >= minDays && curSnapDays >= minSnaps && curStrictRounds.length >= minRounds;

  const crossVersionOpen = positions
    .filter(p => curVer && _mVer(p) && _mVer(p) !== curVer)
    .map(p => ({
      code: String(p.code || ""),
      name: String(p.name || ""),
      buy_date: String(p.buy_date || p.buyDate || ""),
      strategy_rule_version: _mVer(p),
    }));

  return {
    nav_days_count: navDaysCount,
    span_cal_days: spanCalDays,
    cumulative_return_pct: cumulativeReturnPct,
    annualized_return_pct: annualizedReturnPct,
    global_max_drawdown_pct: globalMaxDdPct,
    cycle_max_drawdown_pct: cycleMaxDdPct,
    current_cycle_drawdown_pct: currentCycleDdPct,
    sharpe_ratio: sharpeRatio,
    calmar_ratio: calmarRatio,
    closed_rounds_count: closedCount,
    win_rate_pct: winRatePct,
    profit_loss_ratio: profitLossRatio,
    expectancy_pct: expectancyPct,
    max_consecutive_losses: maxConsecLosses,
    avg_exposure_pct: avgExposurePct,
    total_fee_yuan: totalFeeYuan,
    fee_drag_pct: feeDragPct,
    regime_split_returns: regimeSplitReturns,
    exec_trades_count: execTrades.length,
    path_ambiguous_count: pathAmbCount,
    path_ambiguous_share_pct: pathAmbSharePct,
    strict_ledger: {
      halted: strictHalted,
      halt_date: haltDate,
      halt_reason: strictHalted ? `缺分钟行情走近似撮合分支，严格模拟验证账停在 ${haltDate} 之前停止累计严格样本，待补齐数据并从缺口前重算后恢复` : "",
      strict_sample_days: strictNav.length,
      strict_closed_rounds: strictRounds.length,
    },
    all_account_progress: {
      span_days: allSpanDays,
      min_days: minDays,
      snapshot_days: allSnapDays,
      min_snapshots: minSnaps,
      closed_rounds: strictRounds.length,
      min_rounds: minRounds,
      reached_min_sample_threshold: allReached,
      threshold_label: allReached ? "达到最低统计样本门槛" : "未达到最低统计样本门槛",
    },
    current_version_progress: {
      strategy_rule_version: curVer,
      span_days: curSpanDays,
      min_days: minDays,
      snapshot_days: curSnapDays,
      min_snapshots: minSnaps,
      closed_rounds: curStrictRounds.length,
      min_rounds: minRounds,
      reached_min_sample_threshold: curReached,
      threshold_label: curReached ? "达到最低统计样本门槛" : "未达到最低统计样本门槛",
    },
    cross_version_open_positions: crossVersionOpen,
  };
}
