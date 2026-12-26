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
    elastic_single_lot_max_equity_pct: 0.65,
    caution_drawdown_pct: 0.08,
    max_drawdown_pause_pct: 0.15,
    cooldown_trading_days: 10,
    resume_min_sentiment: 50.0,
    resume_require_attack_regime: true,
  },
});

export const DEFAULT_STRATEGY_CFG = Object.freeze({
  market_regime_indices: ["000001", "000300", "399006", "000688"],
  market_regime_ma_window: 20,
  market_regime_attack_min_above: 2,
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

export function computeMarketRegime(indexMaInputs, { attackMinAbove = 2 } = {}) {
  const details = {};
  let aboveCount = 0;
  let totalCount = 0;
  for (const [code, item] of Object.entries(indexMaInputs || {})) {
    const prior = (item?.prior_closes || item?.priorCloses || []).map(Number).filter(v => Number.isFinite(v) && v > 0);
    const curClose = Number(item?.current_close ?? item?.currentClose ?? 0);
    if (prior.length < 19 || !Number.isFinite(curClose) || curClose <= 0) continue;
    const win = [...prior.slice(-19), curClose];
    const ma20 = roundHalfUp(win.reduce((a, b) => a + b, 0) / 20.0, 4);
    const above = ma20 > 0 && curClose > ma20;
    if (above) aboveCount += 1;
    totalCount += 1;
    details[String(code)] = {
      close: roundHalfUp(curClose, 2),
      ma20,
      above_ma20: above,
    };
  }
  if (totalCount <= 0) {
    return { regime: "bear", regime_code: 0, above_count: 0, total_count: 0, label: "退潮空头", details };
  }
  let regime = "bear";
  let regimeCode = 0;
  let label = "退潮空头";
  if (aboveCount >= Number(attackMinAbove)) {
    regime = "attack";
    regimeCode = 2;
    label = "进攻期";
  } else if (aboveCount === 1) {
    regime = "caution";
    regimeCode = 1;
    label = "偏弱观望";
  }
  return { regime, regime_code: regimeCode, above_count: aboveCount, total_count: totalCount, label, details };
}

export function resolveEffectiveMaxPositions({
  baseMaxPositions = 2,
  regime = "attack",
  liveCycleDd = 0,
  buyPaused = false,
  drawdownMode = "cooldown",
  riskCfg = {},
} = {}) {
  const cautionDd = Number(riskCfg?.caution_drawdown_pct ?? 0.08);
  const maxDd = Number(riskCfg?.max_drawdown_pause_pct ?? 0.15);
  const baseMax = Number(baseMaxPositions) === 1 ? 1 : 2;

  if (buyPaused) {
    return { effective_max_positions: 0, defensive_single_slot: false, blocked_reason: "回撤熔断冷静期中，暂停新开仓" };
  }
  if (regime !== "attack") {
    const msg =
      regime === "bear"
        ? "四大指数全线跌破20日线，退潮空头期空仓观望"
        : "仅1/4核心指数站上20日线，偏弱观望不开新仓";
    return { effective_max_positions: 0, defensive_single_slot: false, blocked_reason: msg };
  }
  if (drawdownMode !== "off" && Number(liveCycleDd) > maxDd) {
    return {
      effective_max_positions: 0,
      defensive_single_slot: false,
      blocked_reason: `本轮回撤${(Number(liveCycleDd) * 100).toFixed(1)}%超15%红线，暂停新开仓`,
    };
  }
  if (drawdownMode !== "off" && Number(liveCycleDd) >= cautionDd) {
    return { effective_max_positions: 1, defensive_single_slot: true, blocked_reason: "" };
  }
  return { effective_max_positions: baseMax, defensive_single_slot: false, blocked_reason: "" };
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
  { remainingCash, remainingSlots, totalEquity, accountCfg = DEFAULT_ACCOUNT_CFG }
) {
  const feesCfg = accountCfg.fees;
  const riskCfg = accountCfg.risk || DEFAULT_ACCOUNT_CFG.risk;
  const elasticPct = Number(riskCfg.elastic_single_lot_max_equity_pct ?? 0.65);
  const lotSize = Number(accountCfg.lot_size ?? 100);
  const slip = Number(feesCfg.slippage_one_way_pct ?? 0.0010);
  const fMax = Number(feesCfg.max_roundtrip_fee_pct ?? 0.0040);
  const aMin = calcMinEconomicAmount(feesCfg);

  if (Number(remainingSlots) <= 0 || Number(remainingCash) <= 0 || Number(refPrice) <= 0) {
    return {
      eligible: false,
      shares: 0,
      cash_needed: 0.0,
      rt_fee_pct: Infinity,
      consolidated: false,
      high_fee_warning: false,
      a_min: aMin,
      reason: "当前无可开仓名额或资金",
    };
  }

  const pBuf = roundHalfUp(refPrice * (1.0 + slip), 2);
  const slots = Math.max(Number(remainingSlots), 1);
  const budgetSplit = remainingCash / slots;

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
    const elasticLimit = roundHalfUp(totalEquity * elasticPct, 2);
    const leftover = roundHalfUp(remainingCash - elasticCash, 2);

    if (
      elasticCash <= remainingCash + 1e-9 &&
      elasticCash <= elasticLimit + 1e-9 &&
      leftover >= aMin &&
      (elasticRt <= fMax + 1e-12 || totalEquity < aMin)
    ) {
      shares = elasticShares;
      consolidated = false;
    } else if (remainingCash >= aMin || totalEquity < aMin) {
      shares = maxAffordableLots(pBuf, remainingCash, feesCfg, lotSize);
      consolidated = true;
    }
  }

  if (shares < lotSize) {
    return {
      eligible: false,
      shares: 0,
      cash_needed: 0.0,
      rt_fee_pct: Infinity,
      consolidated: false,
      high_fee_warning: false,
      a_min: aMin,
      reason: "可用现金不足买入一手（含滑点与佣金）",
    };
  }

  const grossRef = roundHalfUp(shares * refPrice, 2);
  const rtPct = roundtripFeePct(grossRef, feesCfg);
  const highFeeWarning = rtPct > fMax + 1e-12;

  if (highFeeWarning && totalEquity >= aMin) {
    return {
      eligible: false,
      shares: 0,
      cash_needed: 0.0,
      rt_fee_pct: Math.round(rtPct * 1e6) / 1e6,
      consolidated: false,
      high_fee_warning: false,
      a_min: aMin,
      reason: `单笔投入${Math.round(grossRef)}元往返费率${(rtPct * 100).toFixed(2)}%超${(fMax * 100).toFixed(2)}%上限`,
    };
  }

  const grossBuf = roundHalfUp(shares * pBuf, 2);
  const cashNeeded = roundHalfUp(grossBuf + calcBuyFee(grossBuf, feesCfg).total, 2);
  return {
    eligible: true,
    shares,
    cash_needed: cashNeeded,
    rt_fee_pct: Math.round(rtPct * 1e6) / 1e6,
    consolidated,
    high_fee_warning: highFeeWarning,
    a_min: aMin,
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
      elastic_single_lot_max_equity_pct: Number((accountDefaults.risk || {}).elastic_single_lot_max_equity_pct ?? 0.65),
      caution_drawdown_pct: Number((accountDefaults.risk || {}).caution_drawdown_pct ?? 0.08),
      max_drawdown_pause_pct: Number((accountDefaults.risk || {}).max_drawdown_pause_pct ?? 0.15),
      cooldown_trading_days: Number((accountDefaults.risk || {}).cooldown_trading_days ?? 10),
      resume_min_sentiment: Number((accountDefaults.risk || {}).resume_min_sentiment ?? 50.0),
      resume_require_attack_regime: Boolean((accountDefaults.risk || {}).resume_require_attack_regime ?? true),
    },
  };
}

export function calcLimitPrices(prevClose, code, isSt = false, tradeDate = "", stChangeDate = "2026-07-06") {
  const pc = Number(prevClose);
  if (!Number.isFinite(pc) || pc <= 0) {
    return { limitDown: 0.0, limitUp: 0.0 };
  }
  const c = String(code || "").trim();
  let pct = 0.10;
  if (c.startsWith("30") || c.startsWith("68")) {
    pct = 0.20;
  } else if (c.startsWith("4") || c.startsWith("8") || c.startsWith("92")) {
    pct = 0.30;
  } else if (isSt) {
    pct = tradeDate && tradeDate >= stChangeDate ? 0.10 : 0.05;
  }
  return {
    limitDown: roundHalfUp(pc * (1.0 - pct), 2),
    limitUp: roundHalfUp(pc * (1.0 + pct), 2),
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
}) {
  const { limitDown, limitUp } = calcLimitPrices(prevClose, code, false, tradeDate, stChangeDate);
  const maxBuyPrice = Math.min(roundHalfUp(refPrice * 1.015, 2), roundHalfUp(limitUp * 0.99, 2));
  const minStop = Number(strategyCfg.stop_loss_min_pct ?? 0.03);
  const maxStop = Number(strategyCfg.stop_loss_max_pct ?? 0.06);
  const tpMode = String(strategyCfg.take_profit_mode || "").trim().toLowerCase();
  const tpPct = Number(strategyCfg.take_profit_pct ?? (tpMode === "trailing" ? 0.0 : 0.08));
  const bePct = Number(strategyCfg.breakeven_trigger_pct ?? 0.06);

  const lowerBound = refPrice * (1.0 - maxStop);
  const upperBound = refPrice * (1.0 - minStop);
  const ma5Stop = ma5 > 0 ? ma5 * 0.99 : lowerBound;
  const stopLoss = roundHalfUp(Math.min(Math.max(lowerBound, ma5Stop), upperBound), 2);
  const takeProfit = tpMode === "trailing" || tpPct <= 0 ? 0.0 : roundHalfUp(refPrice * (1.0 + tpPct), 2);
  const breakevenTriggerPrice = roundHalfUp(refPrice * (1.0 + bePct), 2);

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

    const sellable = pos.buyDate < targetDate ? Number(pos.shares) : Number(pos.sellableShares || 0);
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

  let remainingCash = roundHalfUp(Math.max(0, availableCash - reservedCash), 2);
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
        remainingCash,
        remainingSlots,
        totalEquity: liveEquity,
        accountCfg,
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
        remainingCash = roundHalfUp(remainingCash - sizing.cash_needed, 2);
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

export function queuePendingOrder(account, order) {
  const next = structuredClone(account);
  next.pendingOrders = (next.pendingOrders || []).filter(
    o => !(o.tradeDate === order.tradeDate && o.code === order.code && o.side === order.side)
  );
  next.pendingOrders.push({
    ...order,
    sourceSlot: String(order.sourceSlot || "close_decision"),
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
    const prevEntryTotal =
      Number.isFinite(Number(existing.entryCostTotal)) && Number(existing.entryCostTotal) > 0
        ? Number(existing.entryCostTotal)
        : roundHalfUp(Number(existing.avgCost) * Number(existing.shares), 2);
    const totShares = existing.shares + shares;
    existing.avgCost = roundHalfUp((existing.avgCost * existing.shares + net) / totShares, 4);
    existing.entryCostTotal = roundHalfUp(prevEntryTotal + net, 2);
    existing.shares = totShares;
    existing.lastClose = price;
    existing.peakPrice = roundHalfUp(Math.max(Number(existing.peakPrice || 0), price), 2);
    existing.trailingStage = existing.trailingStage || "initial";
    existing.stopLoss = sl;
    existing.takeProfit = tp;
  } else {
    next.positions.push({
      code,
      name: String(params.name || code),
      boardCode: String(params.boardCode || ""),
      boardName: String(params.boardName || ""),
      shares,
      sellableShares: buyDate < next.asOfDate ? shares : 0,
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
  const price = roundHalfUp(Number(params.price), 2);
  if (!Number.isFinite(price) || price <= 0) throw new Error("卖出价必须大于 0");

  const shares = Number(pos.shares);
  const gross = roundHalfUp(shares * price, 2);
  const fees = calcSellFee(gross, feesCfg);
  const net = roundHalfUp(gross - fees.total, 2);
  const costPrice = roundHalfUp(Number(pos.avgCost), 4);
  const costBasis = Number(pos.avgCost) * shares;
  const entryCostDenom =
    Number.isFinite(Number(pos.entryCostTotal)) && Number(pos.entryCostTotal) > 0
      ? Number(pos.entryCostTotal)
      : costBasis;
  const pnl = roundHalfUp(net - costBasis, 2);
  const returnPct = entryCostDenom > 0 ? roundHalfUp((pnl / entryCostDenom) * 100, 2) : 0;

  next.cash = roundHalfUp(Number(next.cash) + net, 2);
  next.positions.splice(idx, 1);
  const sellDate = String(params.sellDate || next.asOfDate);
  next.trades.unshift({
    tradeId: `${sellDate}:SELL:${code}:${Date.now()}`,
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

/**
 * Settle one trading day's EOD on the user's local paper account.
 * - Fixed stop-loss / take-profit settle automatically for tracked positions.
 * - Pending BUYs/SELLs only exist when user explicitly tapped confirm.
 * - Missing quote -> explicit trackingStatus="manual_required" (NEVER misclassified as suspended).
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
    if (pos.buyDate < tradeDate) {
      pos.sellableShares = pos.shares;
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
      if (pos.buyDate < tradeDate) pos.sellableShares = adj.newShares;
      pos.stopLoss = adj.newStopLoss;
      pos.takeProfit = adj.newTakeProfit;
      if (adj.newPeakPrice > 0) pos.peakPrice = adj.newPeakPrice;
      pos.lastClose = adj.newLastClose;
      pos.lastExDivDate = tradeDate;
      next.trades.unshift({
        tradeId: `${tradeDate}:DIVIDEND:${pos.code}`,
        tradeDate,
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
        triggerSource: "dividend",
        reason: "除权除息自动调整",
      });
    }
  }

  const pendingSellMap = new Map(
    (next.pendingOrders || [])
      .filter(o => o.side === "SELL" && o.tradeDate <= tradeDate)
      .map(o => [o.code, o])
  );

  // 1. Settle SELLs (auto trailing/stop-loss/take-profit/MA10 + user-confirmed pending SELLs)
  const keptPositions = [];
  const eodHighCloseByCode = new Map();
  for (const pos of next.positions) {
    const q = quotes[pos.code];
    if (!q) {
      // Explicit untracked state — NEVER misclassify as suspended
      pos.trackingStatus = "manual_required";
      keptPositions.push(pos);
      continue;
    }
    if (q.suspended) {
      pos.trackingStatus = "suspended";
      keptPositions.push(pos);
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
    const sellOrder = pendingSellMap.get(pos.code);

    let rawSellPrice = null;
    let triggerSource = "";
    let reason = "";

    if (pos.sellableShares > 0) {
      if (oneWordLD) {
        const hitMa10Ld = ma10ExitEnabled && Number(q.ma10 || 0) > 0 && closeP < Number(q.ma10);
        if (pos.pendingSellRollover || sellOrder || (pos.stopLoss > 0 && openP <= pos.stopLoss) || hitMa10Ld) {
          pos.pendingSellRollover = true;
          pos.rolloverReason =
            pos.rolloverReason ||
            (sellOrder ? sellOrder.reason : hitMa10Ld && !(pos.stopLoss > 0 && openP <= pos.stopLoss) ? `一字跌停且收盘跌破10日线，顺延次日开盘卖出` : "一字跌停卖不出，顺延次日开盘卖出");
        }
      } else if (pos.pendingSellRollover) {
        rawSellPrice = openP;
        triggerSource = "rollover_sell";
        reason = pos.rolloverReason || "前日跌停顺延开盘卖出";
      } else if (pos.stopLoss > 0 && openP <= pos.stopLoss) {
        rawSellPrice = openP;
        const cls = classifyStopExit(pos.trailingStage, { isGapOpen: true });
        triggerSource = cls.triggerSource;
        reason = `${cls.reason}(${openP.toFixed(2)}<=触发线${pos.stopLoss.toFixed(2)})`;
      } else if (pos.takeProfit > 0 && openP >= pos.takeProfit) {
        rawSellPrice = openP;
        triggerSource = "take_profit";
        reason = `高开越过止盈(${openP.toFixed(2)}>=止盈${pos.takeProfit.toFixed(2)})`;
      } else if (pos.stopLoss > 0 && lowP <= pos.stopLoss) {
        rawSellPrice = pos.stopLoss;
        const cls = classifyStopExit(pos.trailingStage, { isGapOpen: false });
        triggerSource = cls.triggerSource;
        reason = `${cls.reason}(最低${lowP.toFixed(2)}<=触发线${pos.stopLoss.toFixed(2)})`;
      } else if (pos.takeProfit > 0 && highP >= pos.takeProfit) {
        rawSellPrice = pos.takeProfit;
        triggerSource = "take_profit";
        reason = `盘中最高${highP.toFixed(2)}触及止盈价${pos.takeProfit.toFixed(2)}`;
      } else if (sellOrder) {
        const sellSlot = String(sellOrder.sourceSlot || "close_decision");
        if (closedLD) {
          pos.pendingSellRollover = true;
          pos.rolloverReason = sellOrder.reason || "卖出挂单收盘封死跌停顺延";
        } else {
          rawSellPrice = Number(sellOrder.refPrice);
          triggerSource = sellSlot;
          reason = sellOrder.reason || (sellSlot === "midday" ? "确认午盘信号卖出" : "确认尾盘信号卖出");
        }
      } else if (ma10ExitEnabled && Number(q.ma10 || 0) > 0 && closeP < Number(q.ma10)) {
        const ma10V = Number(q.ma10);
        if (closedLD) {
          pos.pendingSellRollover = true;
          pos.rolloverReason = `收盘${closeP.toFixed(2)}跌破10日线${ma10V.toFixed(2)}，封跌停顺延`;
        } else {
          rawSellPrice = closeP;
          triggerSource = "close_exit";
          reason = `收盘${closeP.toFixed(2)}跌破10日线${ma10V.toFixed(2)}`;
        }
      }
    }

    if (rawSellPrice !== null) {
      let execPrice = roundHalfUp(rawSellPrice * (1 - slip), 2);
      if (limitDown > 0) execPrice = Math.max(execPrice, limitDown);
      if (limitUp > 0) execPrice = Math.min(execPrice, limitUp);
      const sellShares = pos.sellableShares;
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
      next.trades.unshift({
        tradeId: `${tradeDate}:SELL:${pos.code}`,
        tradeDate,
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
        triggerSource,
        reason,
      });
      const leftover = pos.shares - sellShares;
      if (leftover > 0) {
        pos.entryCostTotal = roundHalfUp(Math.max(0.01, posEntryTotal - entryCostDenom), 2);
        pos.shares = leftover;
        pos.sellableShares = 0;
        pos.pendingSellRollover = false;
        pos.lastClose = roundHalfUp(closeP, 2);
        keptPositions.push(pos);
      }
    } else {
      pos.lastClose = roundHalfUp(closeP, 2);
      eodHighCloseByCode.set(pos.code, { highP, closeP });
      keptPositions.push(pos);
    }
  }
  next.positions = keptPositions;

  // 2. Settle user-confirmed pending BUY orders (midday first, then close_decision; anti-lookahead on midday)
  const buyOrders = (next.pendingOrders || [])
    .filter(o => o.side === "BUY" && o.tradeDate === tradeDate)
    .sort((a, b) => {
      const sa = String(a.sourceSlot || "close_decision") === "midday" ? 0 : 1;
      const sb = String(b.sourceSlot || "close_decision") === "midday" ? 0 : 1;
      if (sa !== sb) return sa - sb;
      return Number(b.score || 0) - Number(a.score || 0);
    });

  const preBuyMv = next.positions.reduce((acc, p) => acc + p.shares * p.lastClose, 0);
  const preBuyEquity = roundHalfUp(next.cash + preBuyMv, 2);

  for (const order of buyOrders) {
    const orderSlot = String(order.sourceSlot || "close_decision");
    if (next.positions.length >= maxPositions) continue;
    if (next.positions.some(p => p.code === order.code)) continue;
    const q = quotes[order.code];
    if (!q || q.suspended) continue;
    const closeP = Number(q.close);
    const lowP = Number(q.low || closeP);
    const limitUp = Number(q.limit_up || 0);
    const limitDown = Number(q.limit_down || 0);

    if (orderSlot === "midday") {
      // Anti-lookahead: 13:00 midday fills CANNOT be retroactively voided by an afternoon drop below ma5
      if (limitUp > 0 && ztSet.has(order.code) && lowP >= limitUp - 1e-6) continue;
    } else {
      if (limitUp > 0 && ztSet.has(order.code) && closeP >= limitUp - 1e-6) continue;
      if (order.maxBuyPrice > 0 && closeP > order.maxBuyPrice + 1e-6) continue;
      if (order.ma5 > 0 && closeP < order.ma5 - 1e-6) continue;
    }

    let execPrice = roundHalfUp(Number(order.refPrice) * (1 + slip), 2);
    if (limitUp > 0) execPrice = Math.min(execPrice, limitUp);
    if (limitDown > 0) execPrice = Math.max(execPrice, limitDown);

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
    const initPeak = roundHalfUp(Math.max(execPrice, closeP), 2);
    const initSl = Number(order.stopLoss || roundHalfUp(execPrice * 0.95, 2));
    const initTp = order.takeProfit !== undefined && order.takeProfit !== null ? Number(order.takeProfit) : 0.0;
    const trNew = updateTrailingStop({
      avgCost: avgCostNew,
      peakPrice: initPeak,
      currentStopLoss: initSl,
      currentStage: "initial",
      strategyCfg: effStrategyCfg,
    });
    next.positions.push({
      code: order.code,
      name: order.name,
      boardCode: order.boardCode || "",
      boardName: order.boardName || "",
      shares,
      sellableShares: 0,
      avgCost: avgCostNew,
      entryCostTotal: net,
      hadCorporateAction: false,
      buyDate: tradeDate,
      lastClose: roundHalfUp(closeP, 2),
      peakPrice: initPeak,
      trailingStage: trNew.trailing_stage,
      stopLoss: trNew.stop_loss,
      takeProfit: initTp,
      pendingSellRollover: false,
      rolloverReason: "",
      trackingStatus: "tracked",
    });
    next.trades.unshift({
      tradeId: `${tradeDate}:BUY:${order.code}`,
      tradeDate,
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
      triggerSource: orderSlot,
      reason: order.reason || (orderSlot === "midday" ? "确认11:35午盘信号买入" : "确认14:30尾盘信号买入"),
    });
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
  const navPoint = {
    trade_date: tradeDate,
    unit_nav: roundHalfUp(metrics.unitNav, 4),
    drawdown_pct: roundHalfUp(metrics.drawdownPct * 100, 2),
    total_equity: metrics.totalEquity,
    benchmarks,
  };
  next.navHistory = [...(next.navHistory || []).filter(r => r.trade_date !== tradeDate), navPoint].slice(-180);
  next.trades = next.trades.slice(0, 200);

  return { account: next, settled: true };
}

/**
 * Chronologically replay all missed settled EOD days (> account.lastSettledDate),
 * cleanly skipping any [异常] gap days where eod_settlement is null.
 */
export function replayMissedEodDays(account, historyDays, options) {
  let curr = structuredClone(account);
  const settledDates = [];
  const sorted = [...(historyDays || [])]
    .filter(d => d && d.trade_date && d.trade_date > String(curr.lastSettledDate || ""))
    .sort((a, b) => String(a.trade_date).localeCompare(String(b.trade_date)));

  for (const dayDoc of sorted) {
    if (!dayDoc.eod_settlement) {
      // [异常] error day -> skip without crashing or altering trackingStatus
      continue;
    }
    const res = settleLocalAccountDay(curr, dayDoc.eod_settlement, {
      ...options,
      tradeDate: dayDoc.trade_date,
    });
    if (res.settled) {
      curr = res.account;
      settledDates.push(dayDoc.trade_date);
    }
  }
  return { account: curr, settledDates };
}
