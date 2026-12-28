"""Two-stage low-frequency stock screener, exact fee/sizing calculator, and 14:30 signal generator."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable, Mapping

from ashare.calendar import TradingCalendar
from ashare.engine.boards import ATTACK_STAGES, STAGE_RETREAT
from ashare.engine.sentiment import clamp, estimate_full_day_value
from ashare.sources.market import (
    calc_limit_prices,
    is_main_board_stock,
    is_st_name,
    round_half_up,
)


def build_etf_fees_cfg(fees_cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Return ETF-exempt fee config (zero stamp duty and zero transfer fee on SSE/SZSE)."""
    out = dict(fees_cfg)
    out["sell_stamp_duty_rate"] = 0.0
    out["transfer_fee_rate"] = 0.0
    return out


def calc_buy_fee(gross: float, fees_cfg: Mapping[str, Any]) -> dict[str, float]:
    """Exact A-share buy-side commission (min 5 RMB) + transfer fee."""
    if gross <= 0:
        return {"commission": 0.0, "transfer_fee": 0.0, "total": 0.0}
    r_c = float(fees_cfg["commission_rate"])
    c_min = float(fees_cfg["commission_min"])
    r_t = float(fees_cfg["transfer_fee_rate"])
    comm = max(round_half_up(gross * r_c, 2), round_half_up(c_min, 2))
    tr = round_half_up(gross * r_t, 2)
    return {"commission": comm, "transfer_fee": tr, "total": round_half_up(comm + tr, 2)}


def calc_sell_fee(gross: float, fees_cfg: Mapping[str, Any]) -> dict[str, float]:
    """Exact A-share sell-side commission (min 5 RMB) + transfer fee + stamp duty."""
    if gross <= 0:
        return {"commission": 0.0, "transfer_fee": 0.0, "stamp_duty": 0.0, "total": 0.0}
    r_c = float(fees_cfg["commission_rate"])
    c_min = float(fees_cfg["commission_min"])
    r_t = float(fees_cfg["transfer_fee_rate"])
    r_s = float(fees_cfg["sell_stamp_duty_rate"])
    comm = max(round_half_up(gross * r_c, 2), round_half_up(c_min, 2))
    tr = round_half_up(gross * r_t, 2)
    stamp = round_half_up(gross * r_s, 2)
    return {
        "commission": comm,
        "transfer_fee": tr,
        "stamp_duty": stamp,
        "total": round_half_up(comm + tr + stamp, 2),
    }


def roundtrip_fee_pct(gross: float, fees_cfg: Mapping[str, Any]) -> float:
    """Exact discrete round-trip fee ratio using identical cent-rounded fee formulas."""
    if gross <= 0:
        return float("inf")
    total_fee = calc_buy_fee(gross, fees_cfg)["total"] + calc_sell_fee(gross, fees_cfg)["total"]
    return total_fee / gross


def calc_min_economic_amount(fees_cfg: Mapping[str, Any]) -> int:
    """Return smallest positive integer RMB amount whose cent-rounded roundtrip_fee_pct <= F_max."""
    r_c = float(fees_cfg["commission_rate"])
    c_min = float(fees_cfg["commission_min"])
    r_t = float(fees_cfg["transfer_fee_rate"])
    r_s = float(fees_cfg["sell_stamp_duty_rate"])
    f_max = float(fees_cfg["max_roundtrip_fee_pct"])
    if f_max <= 2.0 * r_c + 2.0 * r_t + r_s:
        raise ValueError("fees.max_roundtrip_fee_pct must exceed 2*commission + 2*transfer + stamp_duty")

    denom = f_max - 2.0 * r_t - r_s
    approx = max(1, int((2.0 * c_min) / denom)) if denom > 0 else 1
    start = max(1, approx - 20)
    for amt in range(start, approx + 5000):
        if roundtrip_fee_pct(float(amt), fees_cfg) <= f_max + 1e-12:
            return amt
    return approx


def max_affordable_lots(
    price_buf: float,
    budget: float,
    fees_cfg: Mapping[str, Any],
    *,
    lot_size: int = 100,
) -> int:
    """Return largest integer multiple of lot_size affordable under budget (including buy-side fees)."""
    if price_buf <= 0 or budget <= 0 or lot_size <= 0:
        return 0
    lot_cost_approx = price_buf * lot_size
    hi_lots = int(budget // lot_cost_approx)
    while hi_lots > 0:
        shares = hi_lots * lot_size
        gross = round_half_up(shares * price_buf, 2)
        needed = round_half_up(gross + calc_buy_fee(gross, fees_cfg)["total"], 2)
        if needed <= budget + 1e-9:
            return shares
        hi_lots -= 1
    return 0


MARKET_REGIME_INDICES: tuple[str, ...] = ("000001", "000300", "399006", "000688")
TRAILING_STAGE_ORDER: dict[str, int] = {
    "initial": 0,
    "breakeven": 1,
    "trailing_1": 2,
    "trailing_2": 3,
}


def compute_market_regime(
    index_ma_inputs: Mapping[str, Mapping[str, Any]],
    *,
    attack_min_above: int = 2,
    deep_bear_ma_window: int = 60,
    deep_bear_attack_min_above: int = 3,
) -> dict[str, Any]:
    """Compute causal 4-index MA20 trend regime with KHunter deep-bear MA60 escalation (attack=2, caution=1, bear=0).

    Normal market (>=1 index above MA60 or MA60 unavailable): >= attack_min_above (2/4) above MA20 -> attack.
    Deep bear (all valid MA60 indices below MA60, i.e. 0/4 > MA60): escalates attack gate to >= 3/4 above MA20.
    """
    details: dict[str, dict[str, Any]] = {}
    above_count = 0
    total_count = 0
    above_ma60_count = 0
    ma60_total_count = 0
    ma60_win = max(20, int(deep_bear_ma_window))
    for code, item in index_ma_inputs.items():
        prior = [float(x) for x in (item.get("prior_closes") or []) if float(x) > 0]
        cur_close = float(item.get("current_close") or 0.0)
        if len(prior) < 19 or cur_close <= 0:
            continue
        window = prior[-19:] + [cur_close]
        ma20 = round_half_up(sum(window) / 20.0, 4)
        above = bool(ma20 > 0 and cur_close > ma20)
        if above:
            above_count += 1
        total_count += 1
        det: dict[str, Any] = {
            "close": round_half_up(cur_close, 2),
            "ma20": ma20,
            "above_ma20": above,
        }
        if len(prior) >= ma60_win - 1:
            win60 = prior[-(ma60_win - 1) :] + [cur_close]
            ma60 = round_half_up(sum(win60) / float(ma60_win), 4)
            above60 = bool(ma60 > 0 and cur_close > ma60)
            if above60:
                above_ma60_count += 1
            ma60_total_count += 1
            det["ma60"] = ma60
            det["above_ma60"] = above60
        details[str(code)] = det

    if total_count <= 0:
        return {
            "regime": "bear",
            "regime_code": 0,
            "above_count": 0,
            "total_count": 0,
            "above_ma60_count": 0,
            "ma60_total_count": 0,
            "deep_bear_active": False,
            "required_above": int(attack_min_above),
            "label": "退潮空头",
            "details": details,
        }

    deep_bear_active = bool(ma60_total_count >= 3 and above_ma60_count == 0)
    required_above = max(int(attack_min_above), int(deep_bear_attack_min_above)) if deep_bear_active else int(attack_min_above)

    if above_count >= required_above:
        regime, code_num, label = "attack", 2, "进攻期"
    elif above_count >= 1:
        regime, code_num = "caution", 1
        label = "深熊观望" if deep_bear_active else "偏弱观望"
    else:
        regime, code_num, label = "bear", 0, "退潮空头"

    return {
        "regime": regime,
        "regime_code": code_num,
        "above_count": above_count,
        "total_count": total_count,
        "above_ma60_count": above_ma60_count,
        "ma60_total_count": ma60_total_count,
        "deep_bear_active": deep_bear_active,
        "required_above": required_above,
        "label": label,
        "details": details,
    }


def resolve_effective_max_positions(
    *,
    base_max_positions: int,
    regime: str,
    live_cycle_dd: float,
    buy_paused: bool,
    drawdown_mode: str = "cooldown",
    risk_cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve effective slot limit and strictly monotonic exposure caps under 4-index gate & drawdown defense."""
    rcfg = risk_cfg or {}
    sizing_mode = str(rcfg.get("sizing_mode") or "small_cap_monotonic").strip()
    caution_dd = float(rcfg.get("caution_drawdown_pct", 0.08))
    max_dd = float(rcfg.get("max_drawdown_pause_pct", 0.15))
    normal_single = float(rcfg.get("normal_single_position_max_pct", rcfg.get("elastic_single_lot_max_equity_pct", 0.65)))
    def_total = float(rcfg.get("defensive_max_total_exposure_pct", 0.50))
    def_single = float(rcfg.get("defensive_max_single_position_pct", 0.50))
    base_max = 1 if int(base_max_positions) == 1 else 2

    if buy_paused:
        return {
            "effective_max_positions": 0,
            "defensive_single_slot": False,
            "max_total_exposure_pct": 0.0,
            "max_single_position_pct": 0.0,
            "blocked_reason": "回撤熔断冷静期中，暂停新开仓",
        }
    if regime != "attack":
        msg = (
            "四大指数全线跌破20日线，退潮空头期空仓观望"
            if regime == "bear"
            else "核心指数站上20日线数量未达进攻门槛，偏弱观望不开新仓"
        )
        return {
            "effective_max_positions": 0,
            "defensive_single_slot": False,
            "max_total_exposure_pct": 0.0,
            "max_single_position_pct": 0.0,
            "blocked_reason": msg,
        }
    dd_val = max(0.0, float(live_cycle_dd))
    if drawdown_mode != "off" and dd_val > max_dd + 1e-12:
        return {
            "effective_max_positions": 0,
            "defensive_single_slot": False,
            "max_total_exposure_pct": 0.0,
            "max_single_position_pct": 0.0,
            "blocked_reason": f"本轮回撤{dd_val*100:.1f}%超15%红线，暂停新开仓",
        }

    if sizing_mode == "risk_budget":
        if drawdown_mode == "off" or dd_val < 0.05 - 1e-12:
            return {
                "effective_max_positions": base_max,
                "defensive_single_slot": False,
                "max_total_exposure_pct": 0.80,
                "max_single_position_pct": 0.30,
                "blocked_reason": "",
            }
        if dd_val < 0.08 - 1e-12:
            return {
                "effective_max_positions": base_max,
                "defensive_single_slot": False,
                "max_total_exposure_pct": 0.60,
                "max_single_position_pct": 0.25,
                "blocked_reason": "",
            }
        if dd_val < 0.12 - 1e-12:
            return {
                "effective_max_positions": base_max,
                "defensive_single_slot": True,
                "max_total_exposure_pct": 0.30,
                "max_single_position_pct": 0.15,
                "blocked_reason": "",
            }
        return {
            "effective_max_positions": base_max,
            "defensive_single_slot": True,
            "max_total_exposure_pct": 0.15,
            "max_single_position_pct": 0.10,
            "blocked_reason": "",
        }

    if drawdown_mode != "off" and dd_val >= caution_dd - 1e-12:
        return {
            "effective_max_positions": 1,
            "defensive_single_slot": True,
            "max_total_exposure_pct": min(1.0, def_total),
            "max_single_position_pct": min(1.0, def_single, def_total),
            "blocked_reason": "",
        }
    return {
        "effective_max_positions": base_max,
        "defensive_single_slot": False,
        "max_total_exposure_pct": 1.0,
        "max_single_position_pct": 1.0 if base_max == 1 else min(1.0, normal_single),
        "blocked_reason": "",
    }


def update_trailing_stop(
    *,
    avg_cost: float,
    peak_price: float,
    current_stop_loss: float,
    current_stage: str = "initial",
    strategy_cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Monotonic EOD trailing stop / take-profit ratchet (strictly causal for next trading day)."""
    scfg = strategy_cfg or {}
    cur_sl = round_half_up(float(current_stop_loss or 0.0), 2)
    cur_s = current_stage if current_stage in TRAILING_STAGE_ORDER else "initial"
    if avg_cost <= 0 or peak_price <= 0:
        return {"stop_loss": cur_sl, "trailing_stage": cur_s, "ratcheted": False}

    be_trig = float(scfg.get("breakeven_trigger_pct", 0.06))
    be_buf = float(scfg.get("breakeven_buffer_pct", 0.002))
    t1_trig = float(scfg.get("trailing_tier1_trigger_pct", 0.10))
    t1_dd = float(scfg.get("trailing_tier1_drawdown_pct", 0.07))
    t1_lock = float(scfg.get("trailing_tier1_min_lock_pct", 0.02))
    t2_trig = float(scfg.get("trailing_tier2_trigger_pct", 0.20))
    t2_dd = float(scfg.get("trailing_tier2_drawdown_pct", 0.06))

    gain = (float(peak_price) / float(avg_cost)) - 1.0
    cand_sl = cur_sl
    cand_stage = "initial"

    if gain >= t2_trig - 1e-12:
        cand_sl = round_half_up(float(peak_price) * (1.0 - t2_dd), 2)
        cand_stage = "trailing_2"
    elif gain >= t1_trig - 1e-12:
        cand_sl = round_half_up(max(float(avg_cost) * (1.0 + t1_lock), float(peak_price) * (1.0 - t1_dd)), 2)
        cand_stage = "trailing_1"
    elif gain >= be_trig - 1e-12:
        cand_sl = round_half_up(float(avg_cost) * (1.0 + be_buf), 2)
        cand_stage = "breakeven"

    new_sl = max(cur_sl, cand_sl)
    new_stage = cand_stage if TRAILING_STAGE_ORDER[cand_stage] > TRAILING_STAGE_ORDER[cur_s] else cur_s
    ratcheted = (new_sl > cur_sl + 1e-9) or (TRAILING_STAGE_ORDER[new_stage] > TRAILING_STAGE_ORDER[cur_s])
    return {"stop_loss": new_sl, "trailing_stage": new_stage, "ratcheted": ratcheted}


def classify_stop_exit(trailing_stage: str, *, is_gap_open: bool = False) -> tuple[str, str]:
    """Map trailing_stage at trigger time to (trigger_source, plain_chinese_reason)."""
    stage = str(trailing_stage or "initial")
    if stage in ("trailing_1", "trailing_2"):
        return ("trailing_profit", "跳空移动止盈" if is_gap_open else "盘中触及移动止盈")
    if stage == "breakeven":
        return ("breakeven_exit", "跳空保本离场" if is_gap_open else "盘中触及保本线")
    return ("stop_loss", "跳空低开止损" if is_gap_open else "盘中触及止损")


def calc_single_order_size(
    ref_price: float,
    *,
    remaining_cash: float,
    remaining_slots: int,
    total_equity: float,
    account_cfg: Mapping[str, Any],
    max_single_position_pct: float | None = None,
    max_total_exposure_pct: float | None = None,
    current_exposure_value: float = 0.0,
    frozen_pending_buy_cash: float = 0.0,
    same_stock_exposure_value: float = 0.0,
    stop_loss_price: float = 0.0,
    max_buy_price: float = 0.0,
    limit_ceiling_price: float = 0.0,
    sizing_mode: str | None = None,
) -> dict[str, Any]:
    """Lot-aware monotonic position sizing supporting Revised Option A (small_cap_monotonic) & risk_budget contrast.

    Contract:
      - `remaining_cash` is pre-freeze ledger cash when `frozen_pending_buy_cash > 0` (single deduction point!).
      - In 2-slot mode or defensive mode (`max_single_position_pct < 1.0`), fallback NEVER breaches single/total caps.
      - In `risk_budget` mode, discrete 100-share lots are verified against worst allowed fill price (`max(p_buf, max_buy_price)`)
        with exact cent-rounded buy/sell fees and two-way slippage so planned loss never exceeds risk_budget_yuan.
    """
    fees_cfg = account_cfg["fees"]
    risk_cfg = account_cfg.get("risk") or {}
    eff_mode = str(sizing_mode or risk_cfg.get("sizing_mode") or "small_cap_monotonic").strip()
    elastic_pct = float(risk_cfg.get("elastic_single_lot_max_equity_pct", 0.65))
    risk_budget_pct = float(risk_cfg.get("risk_budget_pct_per_trade", 0.01))
    lot_size = int(account_cfg.get("lot_size", 100))
    slip = float(fees_cfg.get("slippage_one_way_pct", 0.0010))
    f_max = float(fees_cfg["max_roundtrip_fee_pct"])
    a_min = calc_min_economic_amount(fees_cfg)

    available_cash = round_half_up(max(0.0, float(remaining_cash) - float(frozen_pending_buy_cash)), 2)

    def _reject(code: str, msg: str, *, rt_pct: float = float("inf")) -> dict[str, Any]:
        return {
            "eligible": False,
            "shares": 0,
            "cash_needed": 0.0,
            "available_cash": available_cash,
            "a_min": a_min,
            "rt_fee_pct": rt_pct,
            "consolidated": False,
            "high_fee_warning": False,
            "blocked_code": code,
            "reason": msg,
        }

    if remaining_slots <= 0 or available_cash <= 0 or ref_price <= 0:
        return _reject("NO_SLOT_OR_CASH", "无可用仓位或资金")

    eq = max(float(total_equity), 0.0)
    cur_exp = max(float(current_exposure_value), 0.0)
    frozen_buy = max(float(frozen_pending_buy_cash), 0.0)
    same_exp = max(float(same_stock_exposure_value), 0.0)

    if max_total_exposure_pct is not None:
        max_total_yuan = round_half_up(eq * float(max_total_exposure_pct), 2)
        if cur_exp >= max_total_yuan - 1e-6:
            return _reject(
                "OVER_DEFENSIVE_EXPOSURE",
                f"当前持仓已达/超过总仓上限({float(max_total_exposure_pct)*100:.0f}%)，禁止超限增仓（已有超限持仓按风控线持有或由用户自行决定是否减仓）",
            )
        room_total = round_half_up(max(0.0, max_total_yuan - cur_exp - frozen_buy), 2)
    else:
        room_total = available_cash

    if max_single_position_pct is not None:
        cap_single = round_half_up(max(0.0, eq * float(max_single_position_pct) - same_exp), 2)
    else:
        cap_single = available_cash

    effective_budget = round_half_up(min(available_cash, room_total, cap_single), 2)
    if effective_budget <= 0:
        return _reject("EXPOSURE_CAP_REACHED", "剩余仓位上限不足，暂停新增")

    p_buf = round_half_up(ref_price * (1.0 + slip), 2)
    if float(limit_ceiling_price or 0.0) > 0:
        p_buf = round_half_up(max(p_buf, float(limit_ceiling_price)), 2)

    # ---- Mode 2: Strict Risk-Budget Contrast Mode (exact post-lot discrete loss verification) ----
    if eff_mode == "risk_budget":
        worst_buy_px = round_half_up(max(p_buf, float(max_buy_price or 0.0)), 2)
        sl_px = round_half_up(float(stop_loss_price or 0.0), 2)
        if sl_px <= 0 or sl_px >= worst_buy_px - 1e-6:
            return _reject("INVALID_STOP_LOSS", "严格风险预算模式要求止损价必须存在且低于允许的最高含滑点买价")
        stop_sell_px = round_half_up(sl_px * (1.0 - slip), 2)
        risk_budget_yuan = round_half_up(eq * risk_budget_pct, 2)

        shares = max_affordable_lots(worst_buy_px, effective_budget, fees_cfg, lot_size=lot_size)
        planned_loss = 0.0
        while shares >= lot_size:
            b_gross = round_half_up(shares * worst_buy_px, 2)
            b_fee = calc_buy_fee(b_gross, fees_cfg)["total"]
            s_gross = round_half_up(shares * stop_sell_px, 2)
            s_fee = calc_sell_fee(s_gross, fees_cfg)["total"]
            loss_try = round_half_up((b_gross + b_fee) - (s_gross - s_fee), 2)
            if loss_try <= risk_budget_yuan + 1e-9 and (b_gross + b_fee) <= effective_budget + 1e-9:
                planned_loss = loss_try
                break
            shares -= lot_size

        if shares < lot_size:
            return _reject(
                "RISK_BUDGET_LOT_EXCEEDED",
                f"按最高成交价{worst_buy_px:.2f}与止损{sl_px:.2f}测算，一手计划损失超过风险预算{risk_budget_yuan:.2f}元或单股上限",
            )

        gross_worst = round_half_up(shares * worst_buy_px, 2)
        rt_pct = roundtrip_fee_pct(gross_worst, fees_cfg)
        high_fee_warning = rt_pct > f_max + 1e-12
        if high_fee_warning and eq >= a_min:
            return _reject(
                "FEE_CAP_EXCEEDED",
                f"严格风控定额后金额{gross_worst:.0f}元往返费率{rt_pct*100:.2f}%超上限{f_max*100:.2f}%",
                rt_pct=round(rt_pct, 6),
            )
        buy_fee_worst = calc_buy_fee(gross_worst, fees_cfg)["total"]
        cash_needed = round_half_up(gross_worst + buy_fee_worst, 2)
        return {
            "eligible": True,
            "shares": shares,
            "p_buf": worst_buy_px,
            "worst_buy_px": worst_buy_px,
            "gross_ref": round_half_up(shares * ref_price, 2),
            "cash_needed": cash_needed,
            "available_cash": available_cash,
            "planned_loss": planned_loss,
            "risk_budget_yuan": risk_budget_yuan,
            "rt_fee_pct": round(rt_pct, 6),
            "consolidated": False,
            "high_fee_warning": high_fee_warning,
            "a_min": a_min,
            "blocked_code": "",
            "reason": "",
        }

    # ---- Mode 1: Revised Option A (small_cap_monotonic — zero 65%/50% breach, explicit fee-cap notice) ----
    if eq >= a_min and available_cash < a_min - 1e-9:
        return _reject(
            "FRAGMENT_CASH",
            f"可用现金{available_cash:.0f}元低于最低经济成交额{a_min}元，不开碎片仓",
        )
    if eq >= a_min and effective_budget < a_min - 1e-9:
        return _reject(
            "DEFENSIVE_FEE_CAP",
            f"当前仓位上限{effective_budget:.0f}元低于最低经济成交额{a_min}元（往返费率>{f_max*100:.2f}%），本阶段自动空仓观望（免5券商可在设置调整最低佣金）",
        )

    budget_split = round_half_up(min(available_cash / remaining_slots, effective_budget), 2)
    shares = max_affordable_lots(p_buf, budget_split, fees_cfg, lot_size=lot_size)
    consolidated = False

    if remaining_slots > 1 and (shares < lot_size or round_half_up(shares * ref_price, 2) < a_min):
        # Elastic step respecting hard single-stock cap (NEVER breaches effective_budget!)
        elastic_lots = 1
        while elastic_lots < 1000 and round_half_up(elastic_lots * lot_size * ref_price, 2) < a_min:
            elastic_lots += 1
        elastic_shares = elastic_lots * lot_size
        elastic_gross_buf = round_half_up(elastic_shares * p_buf, 2)
        elastic_cash = round_half_up(elastic_gross_buf + calc_buy_fee(elastic_gross_buf, fees_cfg)["total"], 2)
        elastic_gross_ref = round_half_up(elastic_shares * ref_price, 2)
        elastic_rt = roundtrip_fee_pct(elastic_gross_ref, fees_cfg)
        hard_single_cap = round_half_up(min(eq * elastic_pct, effective_budget), 2)
        leftover = round_half_up(available_cash - elastic_cash, 2)

        if (
            elastic_cash <= available_cash + 1e-9
            and elastic_cash <= hard_single_cap + 1e-9
            and leftover >= a_min
            and (elastic_rt <= f_max + 1e-12 or eq < a_min)
        ):
            shares = elastic_shares
            consolidated = False
        elif effective_budget >= a_min or eq < a_min:
            # Bounded single-slot fallback strictly capped by effective_budget (NO 100% breach in 2-slot mode!)
            bounded_cap = round_half_up(min(available_cash, hard_single_cap), 2)
            shares = max_affordable_lots(p_buf, bounded_cap, fees_cfg, lot_size=lot_size)
            consolidated = shares >= lot_size and (available_cash - round_half_up(shares * p_buf, 2)) < a_min

    if shares < lot_size:
        one_lot_cost = round_half_up(lot_size * p_buf + calc_buy_fee(round_half_up(lot_size * p_buf, 2), fees_cfg)["total"], 2)
        reject_cap = round_half_up(min(effective_budget, eq * elastic_pct), 2) if remaining_slots > 1 else effective_budget
        if one_lot_cost > reject_cap + 1e-9 and one_lot_cost <= available_cash + 1e-9:
            return _reject(
                "EXCEEDS_SINGLE_CAP",
                f"一手需约{one_lot_cost:.0f}元超过单股/防御仓位上限{reject_cap:.0f}元，严守仓位红线不超配",
            )
        return _reject("INSUFFICIENT_FOR_ONE_LOT", "可用现金买不起一手（已预留滑点与买方手续费）")

    gross_ref = round_half_up(shares * ref_price, 2)
    rt_pct = roundtrip_fee_pct(gross_ref, fees_cfg)
    high_fee_warning = False
    if rt_pct > f_max + 1e-12:
        if eq < a_min:
            high_fee_warning = True
        else:
            return _reject(
                "FEE_CAP_EXCEEDED",
                f"单笔{gross_ref:.0f}元往返费率{rt_pct*100:.2f}%超过上限{f_max*100:.2f}%，不开碎片仓",
                rt_pct=round(rt_pct, 6),
            )

    gross_buf = round_half_up(shares * p_buf, 2)
    buy_fee_buf = calc_buy_fee(gross_buf, fees_cfg)["total"]
    cash_needed = round_half_up(gross_buf + buy_fee_buf, 2)
    if cash_needed > effective_budget + 1e-9:
        return _reject(
            "EXCEEDS_SINGLE_CAP",
            f"单笔资金{cash_needed:.0f}元超过仓位上限{effective_budget:.0f}元",
        )
    return {
        "eligible": True,
        "shares": shares,
        "p_buf": p_buf,
        "gross_ref": gross_ref,
        "cash_needed": cash_needed,
        "available_cash": available_cash,
        "rt_fee_pct": round(rt_pct, 6),
        "consolidated": consolidated,
        "high_fee_warning": high_fee_warning,
        "a_min": a_min,
        "blocked_code": "",
        "reason": "",
    }


def stage1_filter_candidates(
    *,
    attack_boards: list[dict[str, Any]],
    constituents_by_board: Mapping[str, list[dict[str, Any]]],
    total_equity: float | None = None,
    account_cfg: Mapping[str, Any],
    filters_cfg: Mapping[str, Any],
    quote_time_bj: str | datetime | None = None,
    is_closed: bool = False,
    top_n: int = 20,
) -> list[dict[str, Any]]:
    """Stage 1 watchlist pre-filter (supports capital-agnostic cloud mode when total_equity=None)."""
    fees_cfg = account_cfg["fees"]
    lot_size = int(account_cfg.get("lot_size", 100))
    slip = float(fees_cfg.get("slippage_one_way_pct", 0.0010))
    min_turnover = float(filters_cfg.get("min_avg_turnover_5d_yuan", 1e8))
    min_tr = float(filters_cfg.get("min_turnover_rate_pct", 1.5))

    # Boards are expected sorted by strength_score descending; keep highest-strength board per stock.
    best_by_code: dict[str, dict[str, Any]] = {}
    for board in attack_boards:
        bk = str(board["board_code"])
        bname = str(board["board_name"])
        bstage = str(board["stage"])
        bstrength = float(board.get("strength_score", 0.0))
        members = constituents_by_board.get(bk) or []

        # Compute Main-Board-only rank within this board by pct_chg descending
        mb_members = [
            m
            for m in members
            if is_main_board_stock(str(m.get("code", "")))
            and not is_st_name(str(m.get("name", "")))
            and not m.get("suspended")
            and float(m.get("price", 0.0)) > 0
        ]
        mb_sorted = sorted(mb_members, key=lambda x: (-float(x.get("pct_chg", 0.0)), -float(x.get("amount_yuan", 0.0))))
        rank_in_board = {str(m["code"]): idx + 1 for idx, m in enumerate(mb_sorted)}

        for m in mb_sorted:
            code = str(m["code"])
            price = float(m.get("price", 0.0))
            amount_yuan = float(m.get("amount_yuan", 0.0))
            tr_pct = float(m.get("turnover_rate_pct", 0.0))
            pct_chg = float(m.get("pct_chg", 0.0))

            est_turnover = estimate_full_day_value(amount_yuan, quote_time_bj, is_closed=is_closed)
            est_tr = estimate_full_day_value(tr_pct, quote_time_bj, is_closed=is_closed)
            if est_turnover < min_turnover or est_tr < min_tr:
                continue

            # Affordability against total_equity (skipped in capital-agnostic public cloud mode)
            if total_equity is not None:
                p_buf = round_half_up(price * (1.0 + slip), 2)
                gross_1lot = round_half_up(p_buf * lot_size, 2)
                if gross_1lot + calc_buy_fee(gross_1lot, fees_cfg)["total"] > total_equity + 1e-9:
                    continue

            pre_rank_score = est_turnover * (1.0 + clamp(pct_chg, -3.0, 10.0) / 20.0)
            cand = dict(m)
            cand.update(
                {
                    "board_code": bk,
                    "board_name": bname,
                    "board_stage": bstage,
                    "board_strength_score": bstrength,
                    "board_main_rank": rank_in_board.get(code, 99),
                    "est_turnover_yuan": round(est_turnover, 2),
                    "est_turnover_rate_pct": round(est_tr, 2),
                    "pre_rank_score": round(pre_rank_score, 2),
                }
            )
            prev = best_by_code.get(code)
            if prev is None or bstrength > float(prev["board_strength_score"]):
                best_by_code[code] = cand

    ranked = sorted(best_by_code.values(), key=lambda x: (-x["pre_rank_score"], x["code"]))
    return ranked[:top_n]


def score_stock_5dim(
    *,
    close: float,
    ma5: float,
    ma10: float,
    ma20: float,
    high10_close: float,
    vol_ratio_5d: float,
    est_turnover_rate_pct: float,
    amount_yuan: float,
    main_net_inflow_yuan: float | None,
    board_main_rank: int,
    lhb_net_buy_yi: float | None,
) -> dict[str, Any]:
    """Exact 5-dimensional stock score (0-100) matching v4 plan."""
    # 1. Trend & volume pattern (30 pts)
    if ma5 > 0 and ma10 > 0 and close > ma5 > ma10:
        ma_score = 12.0
        ma_tag = "均线多头"
    elif ma20 > 0 and close > ma20:
        ma_score = 6.0
        ma_tag = "站上20日线"
    else:
        ma_score = 0.0
        ma_tag = "均线偏弱"

    ma5_dev = ((close - ma5) / ma5) if ma5 > 0 else 9.9
    breakout_full = high10_close > 0 and close >= high10_close and vol_ratio_5d >= 1.3
    pullback_full = -0.01 <= ma5_dev <= 0.02 and vol_ratio_5d <= 0.9
    breakout_near = high10_close > 0 and close >= high10_close * 0.98 and vol_ratio_5d >= 1.0
    pullback_near = -0.02 <= ma5_dev <= 0.04 and vol_ratio_5d <= 1.1

    if breakout_full or pullback_full:
        pattern_score = 18.0
        pattern_tag = "放量突破" if breakout_full else "缩量回踩5日线"
    elif breakout_near or pullback_near:
        pattern_score = 9.0
        pattern_tag = "贴近突破" if breakout_near else "回踩接近5日线"
    else:
        pattern_score = 0.0
        pattern_tag = "形态一般"
    trend_vol_score = ma_score + pattern_score

    # 2. Turnover rate health (20 pts)
    tr = float(est_turnover_rate_pct)
    if 4.0 <= tr <= 15.0:
        tr_score = 20.0
    elif 1.5 <= tr < 4.0:
        tr_score = 5.0 + 15.0 * (tr - 1.5) / 2.5
    elif 15.0 < tr <= 28.0:
        tr_score = 20.0 - 15.0 * (tr - 15.0) / 13.0
    else:
        tr_score = 0.0

    # 3. Main net inflow (20 pts)
    if main_net_inflow_yuan is None:
        flow_score = 10.0
    else:
        flow_ratio = float(main_net_inflow_yuan) / max(float(amount_yuan), 1.0)
        flow_score = 20.0 * clamp((flow_ratio + 0.03) / 0.09, 0.0, 1.0)

    # 4. Intra-board Main-Board rank (20 pts)
    if board_main_rank == 1:
        rank_score = 20.0
    elif board_main_rank in (2, 3):
        rank_score = 15.0
    elif board_main_rank in (4, 5):
        rank_score = 10.0
    else:
        rank_score = 5.0

    # 5. Dragon-Tiger List 5d net buy (10 pts, continuous across [-0.2, 0])
    if lhb_net_buy_yi is None:
        lhb_score = 5.0
    elif lhb_net_buy_yi > 0:
        lhb_score = 5.0 + 5.0 * clamp(lhb_net_buy_yi / 0.5, 0.0, 1.0)
    elif lhb_net_buy_yi >= -0.2:
        lhb_score = 5.0 * (1.0 + lhb_net_buy_yi / 0.2)
    else:
        lhb_score = 0.0

    total = round(clamp(trend_vol_score + tr_score + flow_score + rank_score + lhb_score, 0.0, 100.0), 1)
    return {
        "score": total,
        "components": {
            "trend_vol_30": round(trend_vol_score, 2),
            "turnover_20": round(tr_score, 2),
            "fundflow_20": round(flow_score, 2),
            "board_rank_20": round(rank_score, 2),
            "lhb_10": round(lhb_score, 2),
        },
        "tags": {
            "ma_tag": ma_tag,
            "pattern_tag": pattern_tag,
        },
    }


def compute_intraday_microstructure(quote: Mapping[str, Any] | None) -> dict[str, Any]:
    """Compute deterministic morning microstructure features (VWAP, upper shadow, close location, candle)."""
    if not quote:
        return {
            "vwap": None,
            "vwap_dev": None,
            "pullback_from_high": None,
            "close_loc": None,
            "open_pct": None,
            "open_ratio": None,
        }
    price = float(quote.get("price") or 0.0)
    prev_close = float(quote.get("prev_close") or 0.0)
    open_p = float(quote.get("open") or 0.0)
    high_p = float(quote.get("high") or 0.0)
    low_p = float(quote.get("low") or 0.0)
    vol_lots = float(quote.get("volume_lots") or 0.0)
    amount_yuan = float(quote.get("amount_yuan") or 0.0)

    vwap: float | None = None
    if vol_lots > 0 and amount_yuan > 0:
        raw_vwap = amount_yuan / (vol_lots * 100.0)
        if high_p > 0 and low_p > 0:
            if low_p * 0.98 <= raw_vwap <= high_p * 1.02:
                vwap = round(raw_vwap, 4)
        elif raw_vwap > 0:
            vwap = round(raw_vwap, 4)

    vwap_dev = round((price - vwap) / vwap, 5) if (vwap is not None and vwap > 0 and price > 0) else None
    pullback = round(max(0.0, high_p - price) / prev_close, 5) if (high_p > 0 and price > 0 and prev_close > 0) else None
    if high_p > low_p > 0 and price > 0:
        close_loc: float | None = round(clamp((price - low_p) / (high_p - low_p), 0.0, 1.0), 4)
    elif high_p > 0 and high_p == low_p and price > 0:
        close_loc = 1.0
    else:
        close_loc = None
    open_pct = round((open_p - prev_close) / prev_close, 5) if (open_p > 0 and prev_close > 0) else None
    open_ratio = round(price / open_p, 5) if (open_p > 0 and price > 0) else None

    return {
        "vwap": vwap,
        "vwap_dev": vwap_dev,
        "pullback_from_high": pullback,
        "close_loc": close_loc,
        "open_pct": open_pct,
        "open_ratio": open_ratio,
    }


def evaluate_midday_market_gates(
    sentiment: Mapping[str, Any],
    strategy_cfg: Mapping[str, Any],
) -> dict[str, Any]:
    """Evaluate strict 4-gate market filter for 11:35 midday offensive buys."""
    m_cfg = strategy_cfg.get("midday") or {}
    enabled = bool(m_cfg.get("enabled", True))
    sent_min = float(m_cfg.get("sentiment_buy_min", 58))
    sent_max = float(m_cfg.get("sentiment_buy_max", 82))
    sent_min_no_zb = float(m_cfg.get("sentiment_buy_min_if_no_zb", 65))
    max_zb_rate = float(m_cfg.get("max_zb_rate", 0.35))
    min_vol_ratio = float(m_cfg.get("min_vol_ratio_20d", 0.90))

    metrics = sentiment.get("metrics") or {}
    score = sentiment.get("score")
    zb_rate_pct = metrics.get("zb_rate_pct")
    vol_ratio_20d = metrics.get("vol_ratio_20d")

    blocked: list[str] = []
    if not enabled:
        blocked.append("系统配置已关闭午盘买入策略")

    eff_sent_min = sent_min_no_zb if zb_rate_pct is None else sent_min
    sentiment_ok = score is not None and (eff_sent_min <= float(score) <= sent_max)
    if not sentiment_ok:
        if zb_rate_pct is None:
            blocked.append(f"炸板数据缺失且午盘大盘情绪{score}低于降级门槛{eff_sent_min:.0f}")
        else:
            blocked.append(f"午盘大盘情绪{score}不在严格开仓区间[{sent_min:.0f}, {sent_max:.0f}]")

    zb_rate_ok = True
    if zb_rate_pct is not None and (float(zb_rate_pct) / 100.0) > max_zb_rate + 1e-9:
        zb_rate_ok = False
        blocked.append(f"早盘炸板率{float(zb_rate_pct):.1f}%超红线{max_zb_rate*100:.0f}%，防午后跳水")

    vol_ratio_ok = True
    if vol_ratio_20d is not None and float(vol_ratio_20d) < min_vol_ratio - 1e-9:
        vol_ratio_ok = False
        blocked.append(f"早盘折算量能{float(vol_ratio_20d):.2f}倍低于20日均量门槛{min_vol_ratio:.2f}倍")
    elif vol_ratio_20d is None and (score is None or float(score) < sent_min_no_zb):
        vol_ratio_ok = False
        blocked.append(f"早盘量能数据缺失且情绪不足{sent_min_no_zb:.0f}分")

    market_ok = enabled and sentiment_ok and zb_rate_ok and vol_ratio_ok
    return {
        "market_ok": market_ok,
        "sentiment_ok": sentiment_ok,
        "zb_rate_ok": zb_rate_ok,
        "vol_ratio_ok": vol_ratio_ok,
        "blocked_reasons": blocked,
    }


def score_stock_midday_6dim(
    *,
    close: float,
    ma5: float,
    ma10: float,
    ma20: float,
    high10_close: float,
    vol_ratio_5d: float,
    est_turnover_rate_pct: float,
    amount_yuan: float,
    main_net_inflow_yuan: float | None,
    board_main_rank: int,
    lhb_net_buy_yi: float | None,
    microstructure: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Midday 6-dimensional anti-trap stock score (0-100): 25 micro + 20 trend/vol + 15 TR + 15 flow + 15 rank + 10 LHB."""
    ms = microstructure or {}
    vwap_dev = ms.get("vwap_dev")
    pullback = ms.get("pullback_from_high")
    close_loc = ms.get("close_loc")
    open_pct = ms.get("open_pct")
    open_ratio = ms.get("open_ratio")

    # 1. Morning intraday microstructure (25 pts)
    if vwap_dev is None:
        vwap_score = 5.0
        vwap_tag = "均价线暂缺"
    elif 0.0 <= float(vwap_dev) <= 0.025:
        vwap_score = 10.0
        vwap_tag = "站稳均价线"
    elif (-0.003 <= float(vwap_dev) < 0.0) or (0.025 < float(vwap_dev) <= 0.04):
        vwap_score = 6.0
        vwap_tag = "贴近均价线" if float(vwap_dev) < 0.0 else "偏离均价偏高"
    elif float(vwap_dev) > 0.04:
        vwap_score = 3.0
        vwap_tag = "远离均价防回踩"
    else:
        vwap_score = 0.0
        vwap_tag = "跌破早盘均价"

    if pullback is None or close_loc is None:
        shadow_score = 5.0
        shadow_tag = "分时形态暂缺"
    elif float(pullback) <= 0.010 and float(close_loc) >= 0.80:
        shadow_score = 10.0
        shadow_tag = "光头强承接"
    elif float(pullback) <= 0.020 and float(close_loc) >= 0.65:
        shadow_score = 7.0
        shadow_tag = "早盘承接稳"
    elif float(pullback) <= 0.025 and float(close_loc) >= 0.55:
        shadow_score = 4.0
        shadow_tag = "小幅上影"
    else:
        shadow_score = 0.0
        shadow_tag = "长上影回落"

    if open_ratio is None or open_pct is None:
        candle_score = 2.5
    elif float(open_ratio) > 1.0 and float(open_pct) <= 0.04:
        candle_score = 5.0
    elif float(open_ratio) >= 1.0:
        candle_score = 3.0
    else:
        candle_score = 0.0

    micro_score = vwap_score + shadow_score + candle_score
    micro_tag = f"{vwap_tag}/{shadow_tag}"

    # 2. Daily trend & volume pattern (20 pts)
    if ma5 > 0 and ma10 > 0 and close > ma5 > ma10:
        ma_score = 8.0
        ma_tag = "均线多头"
    elif ma20 > 0 and close > ma20:
        ma_score = 4.0
        ma_tag = "站上20日线"
    else:
        ma_score = 0.0
        ma_tag = "均线偏弱"

    ma5_dev = ((close - ma5) / ma5) if ma5 > 0 else 9.9
    breakout_full = high10_close > 0 and close >= high10_close and vol_ratio_5d >= 1.3
    pullback_full = -0.01 <= ma5_dev <= 0.02 and vol_ratio_5d <= 0.9
    breakout_near = high10_close > 0 and close >= high10_close * 0.98 and vol_ratio_5d >= 1.0
    pullback_near = -0.02 <= ma5_dev <= 0.04 and vol_ratio_5d <= 1.1

    if breakout_full or pullback_full:
        pattern_score = 12.0
        pattern_tag = "放量突破" if breakout_full else "缩量回踩5日线"
    elif breakout_near or pullback_near:
        pattern_score = 6.0
        pattern_tag = "贴近突破" if breakout_near else "回踩接近5日线"
    else:
        pattern_score = 0.0
        pattern_tag = "形态一般"
    trend_vol_score = ma_score + pattern_score

    # 3. Projected full-day turnover rate health (15 pts)
    tr = float(est_turnover_rate_pct)
    if 5.0 <= tr <= 16.0:
        tr_score = 15.0
    elif 1.5 <= tr < 5.0:
        tr_score = 3.0 + 12.0 * (tr - 1.5) / 3.5
    elif 16.0 < tr <= 28.0:
        tr_score = 15.0 - 12.0 * (tr - 16.0) / 12.0
    else:
        tr_score = 0.0

    # 4. Morning main net inflow ratio (15 pts)
    if main_net_inflow_yuan is None:
        flow_score = 7.5
    else:
        flow_ratio = float(main_net_inflow_yuan) / max(float(amount_yuan), 1.0)
        flow_score = 15.0 * clamp((flow_ratio + 0.03) / 0.09, 0.0, 1.0)

    # 5. Intra-board Main-Board rank (15 pts)
    if board_main_rank == 1:
        rank_score = 15.0
    elif board_main_rank in (2, 3):
        rank_score = 12.0
    elif board_main_rank in (4, 5):
        rank_score = 8.0
    else:
        rank_score = 4.0

    # 6. Dragon-Tiger List 5d net buy (10 pts)
    if lhb_net_buy_yi is None:
        lhb_score = 5.0
    elif lhb_net_buy_yi > 0:
        lhb_score = 5.0 + 5.0 * clamp(lhb_net_buy_yi / 0.5, 0.0, 1.0)
    elif lhb_net_buy_yi >= -0.2:
        lhb_score = 5.0 * (1.0 + lhb_net_buy_yi / 0.2)
    else:
        lhb_score = 0.0

    total = round(clamp(micro_score + trend_vol_score + tr_score + flow_score + rank_score + lhb_score, 0.0, 100.0), 1)
    return {
        "score": total,
        "components": {
            "micro_25": round(micro_score, 2),
            "trend_vol_20": round(trend_vol_score, 2),
            "turnover_15": round(tr_score, 2),
            "fundflow_15": round(flow_score, 2),
            "board_rank_15": round(rank_score, 2),
            "lhb_10": round(lhb_score, 2),
        },
        "tags": {
            "ma_tag": ma_tag,
            "pattern_tag": pattern_tag,
            "micro_tag": micro_tag,
        },
    }


def score_etf_close(
    *,
    close: float,
    ma5: float,
    ma10: float,
    ma20: float,
    high10_close: float,
    vol_ratio_5d: float,
    avg5d_turnover_yuan: float,
    amount_yuan: float,
    main_net_inflow_yuan: float | None,
) -> dict[str, Any]:
    """Dedicated 4-dimensional ETF close score (0-100): trend 30 + pattern 30 + flow 20 + liquidity 20."""
    # 1. Trend & MA alignment (30 pts)
    if ma5 > 0 and ma10 > 0 and ma20 > 0 and close > ma5 > ma10 > ma20:
        trend_score = 30.0
        ma_tag = "均线完美多头"
    elif ma5 > 0 and ma10 > 0 and close > ma5 > ma10:
        trend_score = 24.0
        ma_tag = "均线多头"
    elif ma20 > 0 and close > ma20:
        trend_score = 14.0
        ma_tag = "站上20日线"
    else:
        trend_score = 0.0
        ma_tag = "均线偏弱"

    # 2. Breakout / pullback pattern (30 pts)
    ma5_dev = ((close - ma5) / ma5) if ma5 > 0 else 9.9
    vr = float(vol_ratio_5d)
    breakout_full = high10_close > 0 and close >= high10_close and vr >= 1.25
    pullback_full = -0.01 <= ma5_dev <= 0.02 and vr <= 0.90
    breakout_near = high10_close > 0 and close >= high10_close * 0.985 and vr >= 1.0
    pullback_near = -0.02 <= ma5_dev <= 0.035 and vr <= 1.10

    if breakout_full or pullback_full:
        pattern_score = 30.0
        pattern_tag = "放量突破" if breakout_full else "缩量回踩5日线"
    elif breakout_near or pullback_near:
        pattern_score = 18.0
        pattern_tag = "贴近突破" if breakout_near else "回踩接近5日线"
    elif ma5 > 0 and close >= ma5 and ma5_dev <= 0.05:
        pattern_score = 10.0
        pattern_tag = "站稳5日线"
    else:
        pattern_score = 0.0
        pattern_tag = "形态一般"

    # 3. Main net inflow (20 pts)
    if main_net_inflow_yuan is None:
        flow_score = 10.0
    else:
        flow_ratio = float(main_net_inflow_yuan) / max(float(amount_yuan), 1.0)
        flow_score = 20.0 * clamp((flow_ratio + 0.03) / 0.09, 0.0, 1.0)

    # 4. ETF liquidity & volume activity (20 pts)
    avg5 = float(avg5d_turnover_yuan)
    if avg5 >= 5e8:
        liq_base = 10.0
    elif avg5 >= 2e8:
        liq_base = 8.0
    elif avg5 >= 1e8:
        liq_base = 6.0
    elif avg5 >= 5e7:
        liq_base = 4.0
    else:
        liq_base = 0.0

    if 1.1 <= vr <= 2.5:
        vol_act = 10.0
        vol_tag = "温和放量"
    elif 0.85 <= vr < 1.1:
        vol_act = 7.0
        vol_tag = "量能平稳"
    elif 2.5 < vr <= 4.0:
        vol_act = 6.0
        vol_tag = "显著放量"
    elif vr > 4.0:
        vol_act = 3.0
        vol_tag = "放量分歧"
    else:
        vol_act = 2.0
        vol_tag = "缩量偏淡"

    liq_score = liq_base + vol_act
    total = round(clamp(trend_score + pattern_score + flow_score + liq_score, 0.0, 100.0), 1)
    return {
        "score": total,
        "components": {
            "trend_30": round(trend_score, 2),
            "pattern_30": round(pattern_score, 2),
            "fundflow_20": round(flow_score, 2),
            "liquidity_20": round(liq_score, 2),
        },
        "tags": {
            "ma_tag": ma_tag,
            "pattern_tag": pattern_tag,
            "vol_tag": vol_tag,
        },
    }


def score_etf_midday(
    *,
    close: float,
    ma5: float,
    ma10: float,
    ma20: float,
    high10_close: float,
    vol_ratio_5d: float,
    avg5d_turnover_yuan: float,
    amount_yuan: float,
    main_net_inflow_yuan: float | None,
    microstructure: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Dedicated 5-dimensional ETF midday anti-trap score (0-100): 25 micro + 25 trend + 20 pattern + 15 flow + 15 liq."""
    ms = microstructure or {}
    vwap_dev = ms.get("vwap_dev")
    pullback = ms.get("pullback_from_high")
    close_loc = ms.get("close_loc")
    open_pct = ms.get("open_pct")
    open_ratio = ms.get("open_ratio")

    if vwap_dev is None:
        vwap_score = 5.0
        vwap_tag = "均价线暂缺"
    elif 0.0 <= float(vwap_dev) <= 0.025:
        vwap_score = 10.0
        vwap_tag = "站稳均价线"
    elif (-0.003 <= float(vwap_dev) < 0.0) or (0.025 < float(vwap_dev) <= 0.04):
        vwap_score = 6.0
        vwap_tag = "贴近均价线" if float(vwap_dev) < 0.0 else "偏离均价偏高"
    elif float(vwap_dev) > 0.04:
        vwap_score = 3.0
        vwap_tag = "远离均价防回踩"
    else:
        vwap_score = 0.0
        vwap_tag = "跌破早盘均价"

    if pullback is None or close_loc is None:
        shadow_score = 5.0
        shadow_tag = "分时形态暂缺"
    elif float(pullback) <= 0.010 and float(close_loc) >= 0.80:
        shadow_score = 10.0
        shadow_tag = "光头强承接"
    elif float(pullback) <= 0.020 and float(close_loc) >= 0.65:
        shadow_score = 7.0
        shadow_tag = "早盘承接稳"
    elif float(pullback) <= 0.025 and float(close_loc) >= 0.55:
        shadow_score = 4.0
        shadow_tag = "小幅上影"
    else:
        shadow_score = 0.0
        shadow_tag = "长上影回落"

    if open_ratio is None or open_pct is None:
        candle_score = 2.5
    elif float(open_ratio) > 1.0 and float(open_pct) <= 0.04:
        candle_score = 5.0
    elif float(open_ratio) >= 1.0:
        candle_score = 3.0
    else:
        candle_score = 0.0

    micro_score = vwap_score + shadow_score + candle_score
    micro_tag = f"{vwap_tag}/{shadow_tag}"

    if ma5 > 0 and ma10 > 0 and ma20 > 0 and close > ma5 > ma10 > ma20:
        trend_score = 25.0
        ma_tag = "均线完美多头"
    elif ma5 > 0 and ma10 > 0 and close > ma5 > ma10:
        trend_score = 20.0
        ma_tag = "均线多头"
    elif ma20 > 0 and close > ma20:
        trend_score = 12.0
        ma_tag = "站上20日线"
    else:
        trend_score = 0.0
        ma_tag = "均线偏弱"

    ma5_dev = ((close - ma5) / ma5) if ma5 > 0 else 9.9
    vr = float(vol_ratio_5d)
    breakout_full = high10_close > 0 and close >= high10_close and vr >= 1.25
    pullback_full = -0.01 <= ma5_dev <= 0.02 and vr <= 0.90
    breakout_near = high10_close > 0 and close >= high10_close * 0.985 and vr >= 1.0
    pullback_near = -0.02 <= ma5_dev <= 0.035 and vr <= 1.10

    if breakout_full or pullback_full:
        pattern_score = 20.0
        pattern_tag = "放量突破" if breakout_full else "缩量回踩5日线"
    elif breakout_near or pullback_near:
        pattern_score = 12.0
        pattern_tag = "贴近突破" if breakout_near else "回踩接近5日线"
    elif ma5 > 0 and close >= ma5 and ma5_dev <= 0.05:
        pattern_score = 6.0
        pattern_tag = "站稳5日线"
    else:
        pattern_score = 0.0
        pattern_tag = "形态一般"

    if main_net_inflow_yuan is None:
        flow_score = 7.5
    else:
        flow_ratio = float(main_net_inflow_yuan) / max(float(amount_yuan), 1.0)
        flow_score = 15.0 * clamp((flow_ratio + 0.03) / 0.09, 0.0, 1.0)

    avg5 = float(avg5d_turnover_yuan)
    if avg5 >= 5e8:
        liq_base = 7.5
    elif avg5 >= 2e8:
        liq_base = 6.0
    elif avg5 >= 1e8:
        liq_base = 4.5
    elif avg5 >= 5e7:
        liq_base = 3.0
    else:
        liq_base = 0.0

    if 1.1 <= vr <= 2.5:
        vol_act = 7.5
        vol_tag = "温和放量"
    elif 0.85 <= vr < 1.1:
        vol_act = 5.5
        vol_tag = "量能平稳"
    elif 2.5 < vr <= 4.0:
        vol_act = 4.5
        vol_tag = "显著放量"
    elif vr > 4.0:
        vol_act = 2.5
        vol_tag = "放量分歧"
    else:
        vol_act = 1.5
        vol_tag = "缩量偏淡"

    liq_score = liq_base + vol_act
    total = round(clamp(micro_score + trend_score + pattern_score + flow_score + liq_score, 0.0, 100.0), 1)
    return {
        "score": total,
        "components": {
            "micro_25": round(micro_score, 2),
            "trend_25": round(trend_score, 2),
            "pattern_20": round(pattern_score, 2),
            "fundflow_15": round(flow_score, 2),
            "liquidity_15": round(liq_score, 2),
        },
        "tags": {
            "ma_tag": ma_tag,
            "pattern_tag": pattern_tag,
            "micro_tag": micro_tag,
            "vol_tag": vol_tag,
        },
    }


def check_midday_microstructure_vetoes(
    cand: Mapping[str, Any],
    microstructure: Mapping[str, Any] | None,
    strategy_cfg: Mapping[str, Any],
) -> list[str]:
    """Hard anti-trap vetoes for 11:35 midday buys (VWAP, upper shadow, close location, fake red candle, min pct_chg)."""
    m_cfg = strategy_cfg.get("midday") or {}
    min_pct = float(m_cfg.get("min_pct_chg", 1.5))
    max_pb = float(m_cfg.get("max_pullback_from_high", 0.025))
    min_loc = float(m_cfg.get("min_close_loc", 0.55))
    min_vwap_dev = float(m_cfg.get("min_vwap_dev", -0.003))
    max_open_pct = float(m_cfg.get("max_open_pct_if_red_candle", 0.04))
    min_open_ratio = float(m_cfg.get("min_open_ratio", 0.995))

    reasons: list[str] = []
    pct_chg = float(cand.get("pct_chg") or 0.0)
    if pct_chg < min_pct - 1e-9:
        reasons.append(f"早盘涨幅{pct_chg:.1f}%低于启动门槛{min_pct:.1f}%")

    ms = microstructure or {}
    vwap_dev = ms.get("vwap_dev")
    pullback = ms.get("pullback_from_high")
    close_loc = ms.get("close_loc")
    open_pct = ms.get("open_pct")
    open_ratio = ms.get("open_ratio")

    if vwap_dev is not None and float(vwap_dev) < min_vwap_dev - 1e-9:
        reasons.append(f"跌破早盘分时均价({float(vwap_dev)*100:.2f}%)")
    if pullback is not None and float(pullback) > max_pb + 1e-9:
        reasons.append(f"早盘冲高回落{float(pullback)*100:.1f}%超{max_pb*100:.1f}%红线(长上影)")
    if close_loc is not None and float(close_loc) < min_loc - 1e-9:
        reasons.append(f"11:30收于早盘振幅下半区({float(close_loc)*100:.0f}%)")
    if open_pct is not None and open_ratio is not None:
        if float(open_pct) > max_open_pct + 1e-9 and float(open_ratio) < 1.0 - 1e-9:
            reasons.append(f"高开{float(open_pct)*100:.1f}%后高开低走(假阴线)")
        elif float(open_ratio) < min_open_ratio - 1e-9:
            reasons.append("早盘走低收阴(低于开盘价)")
    return reasons


def is_midday_retreat_sell_confirmed(quote: Mapping[str, Any] | None) -> bool:
    """Anti-washout guard for midday board-retreat sells: require stock itself to be red (<0%) or below VWAP."""
    if not quote:
        return True
    price = float(quote.get("price") or 0.0)
    prev_close = float(quote.get("prev_close") or 0.0)
    pct_raw = quote.get("pct_chg")
    pct_chg: float | None = float(pct_raw) if pct_raw is not None else (
        ((price - prev_close) / prev_close * 100.0) if (price > 0 and prev_close > 0) else None
    )
    ms = compute_intraday_microstructure(quote)
    vwap = ms.get("vwap")

    if pct_chg is None and vwap is None:
        return True
    if pct_chg is not None and pct_chg < 0.0:
        return True
    if vwap is not None and price > 0 and price < float(vwap):
        return True
    return False


def _compute_kline_indicators(
    bars: list[dict[str, Any]],
    *,
    target_trade_date: str,
    live_price: float,
    est_turnover_yuan: float,
) -> dict[str, Any] | None:
    prior = [b for b in bars if str(b.get("date", "")) < target_trade_date and float(b.get("close", 0.0)) > 0]
    if len(prior) < 20:
        return None
    prev_5 = prior[-5:]
    prev_5d_avg_turnover = sum(float(b.get("amount_yuan", 0.0)) for b in prev_5) / len(prev_5)
    high10_close = max(float(b["close"]) for b in prior[-10:])

    # Include today's live price as the latest close when computing MA5/MA10/MA20
    closes = [float(b["close"]) for b in prior] + [float(live_price)]
    ma5 = round(sum(closes[-5:]) / 5.0, 4)
    ma10 = round(sum(closes[-10:]) / 10.0, 4)
    ma20 = round(sum(closes[-20:]) / 20.0, 4)
    vol_ratio_5d = (est_turnover_yuan / prev_5d_avg_turnover) if prev_5d_avg_turnover > 0 else 0.0
    return {
        "ma5": round(ma5, 2),
        "ma10": round(ma10, 2),
        "ma20": round(ma20, 2),
        "high10_close": round(high10_close, 2),
        "prev_5d_avg_turnover_yuan": round(prev_5d_avg_turnover, 2),
        "vol_ratio_5d": round(vol_ratio_5d, 2),
        "bar_count": len(bars),
    }


def stage2_screen_and_rank(
    *,
    stage1_candidates: list[dict[str, Any]],
    klines_by_code: Mapping[str, list[dict[str, Any]]],
    kline_failed_codes: Iterable[str] = (),
    risk_results: Mapping[str, Mapping[str, Any]] = {},
    lhb_by_code: Mapping[str, Mapping[str, Any]] = {},
    target_trade_date: str,
    filters_cfg: Mapping[str, Any],
    cal: TradingCalendar | None = None,
    max_picks: int = 5,
    slot: str = "close_decision",
    realtime_quotes_by_code: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run Stage 2 K-line + risk + 5-dim scoring; never pad picks when <3 qualify."""
    total_s1 = len(stage1_candidates)
    failed_list = list(kline_failed_codes)
    if total_s1 > 0 and (len(failed_list) / total_s1) > 0.20:
        raise RuntimeError(
            f"Stage 2 K线请求失败率过高 ({len(failed_list)}/{total_s1})，触发异常中止"
        )

    min_listed_days = int(filters_cfg.get("min_listed_trading_days", 60))
    min_avg_5d = float(filters_cfg.get("min_avg_turnover_5d_yuan", 1e8))

    scored: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for cand in stage1_candidates:
        code = str(cand["code"])
        name = str(cand["name"])

        # 1. Listing age >= 60 trading days
        listed_days = cal.listed_trading_days(cand.get("list_date"), target_trade_date) if cal else None
        bars = klines_by_code.get(code) or []
        if listed_days is not None and listed_days < min_listed_days:
            rejected.append({"code": code, "name": name, "reason": f"上市不足{min_listed_days}个交易日({listed_days}天)"})
            continue
        if listed_days is None and len(bars) < min_listed_days:
            rejected.append({"code": code, "name": name, "reason": f"历史K线不足{min_listed_days}根"})
            continue

        # 2. Targeted risk screening
        rk = risk_results.get(code)
        if not rk or not rk.get("passed"):
            reasons = rk.get("reasons") if rk else ["排雷数据缺失"]
            rejected.append({"code": code, "name": name, "reason": "; ".join(reasons)})
            continue

        # 3. K-line indicators & 5d average turnover >= 1e8
        ind = _compute_kline_indicators(
            bars,
            target_trade_date=target_trade_date,
            live_price=float(cand["price"]),
            est_turnover_yuan=float(cand["est_turnover_yuan"]),
        )
        if ind is None:
            rejected.append({"code": code, "name": name, "reason": "K线样本不足20日"})
            continue
        if ind["prev_5d_avg_turnover_yuan"] < min_avg_5d:
            rejected.append(
                {
                    "code": code,
                    "name": name,
                    "reason": f"近5日均额{ind['prev_5d_avg_turnover_yuan']/1e8:.2f}亿低于1亿门槛",
                }
            )
            continue

        lhb_rec = lhb_by_code.get(code)
        lhb_net_yi = float(lhb_rec["net_buy_yi"]) if lhb_rec is not None else None
        main_flow = cand.get("main_net_inflow_yuan")

        micro: dict[str, Any] = {}
        if slot == "midday":
            rt_q = (realtime_quotes_by_code or {}).get(code)
            merged_q = dict(cand)
            if rt_q:
                merged_q.update(rt_q)
            micro = compute_intraday_microstructure(merged_q)
            s_out = score_stock_midday_6dim(
                close=float(cand["price"]),
                ma5=ind["ma5"],
                ma10=ind["ma10"],
                ma20=ind["ma20"],
                high10_close=ind["high10_close"],
                vol_ratio_5d=ind["vol_ratio_5d"],
                est_turnover_rate_pct=float(cand["est_turnover_rate_pct"]),
                amount_yuan=float(cand["amount_yuan"]),
                main_net_inflow_yuan=float(main_flow) if main_flow is not None else None,
                board_main_rank=int(cand["board_main_rank"]),
                lhb_net_buy_yi=lhb_net_yi,
                microstructure=micro,
            )
        else:
            s_out = score_stock_5dim(
                close=float(cand["price"]),
                ma5=ind["ma5"],
                ma10=ind["ma10"],
                ma20=ind["ma20"],
                high10_close=ind["high10_close"],
                vol_ratio_5d=ind["vol_ratio_5d"],
                est_turnover_rate_pct=float(cand["est_turnover_rate_pct"]),
                amount_yuan=float(cand["amount_yuan"]),
                main_net_inflow_yuan=float(main_flow) if main_flow is not None else None,
                board_main_rank=int(cand["board_main_rank"]),
                lhb_net_buy_yi=lhb_net_yi,
            )

        item = dict(cand)
        item.update(ind)
        item.update(
            {
                "score": s_out["score"],
                "score_components": s_out["components"],
                "ma_tag": s_out["tags"]["ma_tag"],
                "pattern_tag": s_out["tags"]["pattern_tag"],
                "micro_tag": s_out["tags"].get("micro_tag", ""),
                "microstructure": micro,
                "lhb_net_buy_yi": lhb_net_yi,
            }
        )
        scored.append(item)

    scored.sort(key=lambda x: (-x["score"], -x["est_turnover_yuan"], x["code"]))
    return {
        "picks": scored[:max_picks],
        "all_scored": scored,
        "rejected": rejected,
    }


def calc_trade_levels(
    *,
    ref_price: float,
    prev_close: float,
    code: str,
    ma5: float,
    strategy_cfg: Mapping[str, Any],
    trade_date: str | None = None,
    slot: str = "close_decision",
) -> dict[str, Any]:
    """Compute stop-loss (strictly clamped < ref_price), take-profit, chase cap, and abandon rule."""
    limit_down, limit_up = calc_limit_prices(prev_close, code, is_st=False, trade_date=trade_date)
    headroom = ((limit_up - ref_price) / prev_close) if prev_close > 0 else 0.0
    max_buy_price = min(
        round_half_up(ref_price * 1.015, 2),
        round_half_up(limit_up * 0.99, 2),
    )

    min_stop = float(strategy_cfg.get("stop_loss_min_pct", 0.03))
    max_stop = float(strategy_cfg.get("stop_loss_max_pct", 0.06))
    tp_mode = str(strategy_cfg.get("take_profit_mode") or "").strip().lower()
    tp_pct = float(strategy_cfg.get("take_profit_pct", 0.0 if tp_mode == "trailing" else 0.08))
    be_pct = float(strategy_cfg.get("breakeven_trigger_pct", 0.06))

    # Clamp stop_loss strictly within [-max_stop, -min_stop], never >= ref_price even on deep pullback.
    lower_bound = ref_price * (1.0 - max_stop)
    upper_bound = ref_price * (1.0 - min_stop)
    ma5_stop = ma5 * 0.99 if ma5 > 0 else lower_bound
    stop_loss = round_half_up(min(max(lower_bound, ma5_stop), upper_bound), 2)
    take_profit = 0.0 if (tp_mode == "trailing" or tp_pct <= 0) else round_half_up(ref_price * (1.0 + tp_pct), 2)
    breakeven_trigger_price = round_half_up(ref_price * (1.0 + be_pct), 2)

    if slot == "midday":
        abandon_rule = (
            f"13:00午后开盘突破追高上限({max_buy_price:.2f}) / 封死涨停({limit_up:.2f})则放弃"
        )
    else:
        abandon_rule = (
            f"14:50前突破追高上限({max_buy_price:.2f}) / 封死涨停({limit_up:.2f}) / "
            f"尾盘收盘跌破5日线({ma5:.2f})则放弃"
        )
    return {
        "limit_down": limit_down,
        "limit_up": limit_up,
        "headroom_to_limit": round(headroom, 4),
        "max_buy_price": max_buy_price,
        "stop_loss": stop_loss,
        "take_profit": take_profit,
        "breakeven_trigger_price": breakeven_trigger_price,
        "abandon_rule": abandon_rule,
    }


def _build_plain_buy_reason(cand: Mapping[str, Any]) -> str:
    parts = [
        f"{cand['board_name']}({cand['board_stage']})",
        f"板内主板第{cand['board_main_rank']}名",
        f"{cand['ma_tag']}/{cand['pattern_tag']}",
    ]
    if cand.get("micro_tag"):
        parts.append(str(cand["micro_tag"]))
    parts.extend(
        [
            f"折算换手{cand['est_turnover_rate_pct']:.1f}%",
            f"量比{cand['vol_ratio_5d']:.2f}",
        ]
    )
    flow = cand.get("main_net_inflow_yuan")
    if flow is not None:
        parts.append(f"主力净{'流入' if flow >= 0 else '流出'}{abs(flow)/1e8:.2f}亿")
    lhb = cand.get("lhb_net_buy_yi")
    if lhb is not None and lhb > 0:
        parts.append(f"近5日龙虎榜净买{lhb:.2f}亿")
    return "，".join(parts)


def _time_gt(now_hhmmss: str, cutoff_hhmmss: str) -> bool:
    return str(now_hhmmss).strip()[:8] > str(cutoff_hhmmss).strip()[:8]


def prepare_public_candidates(
    *,
    scored_candidates: list[dict[str, Any]],
    strategy_cfg: Mapping[str, Any],
    target_trade_date: str,
    limit: int = 15,
    slot: str = "close_decision",
) -> list[dict[str, Any]]:
    """Enrich up to Top 15 scored Main Board candidates with capital-agnostic levels and public rule status."""
    m_cfg = strategy_cfg.get("midday") or {}
    min_score = float(m_cfg.get("min_stock_score", 76)) if slot == "midday" else float(strategy_cfg.get("min_stock_score", 72))
    out: list[dict[str, Any]] = []

    for cand in scored_candidates[:limit]:
        code = str(cand["code"])
        ref_price = round_half_up(float(cand["price"]), 2)
        prev_close = float(cand.get("prev_close") or ref_price)
        ma5 = round_half_up(float(cand.get("ma5") or 0.0), 2)
        score = float(cand.get("score") or 0.0)
        bstage = str(cand.get("board_stage") or "")
        micro = dict(cand.get("microstructure") or {})

        levels = calc_trade_levels(
            ref_price=ref_price,
            prev_close=prev_close,
            code=code,
            ma5=ma5,
            strategy_cfg=strategy_cfg,
            trade_date=target_trade_date,
            slot=slot,
        )

        block_reasons: list[str] = []
        if bstage not in ATTACK_STAGES:
            block_reasons.append(f"板块处于{bstage}非进攻阶段")
        if score < min_score:
            block_reasons.append(f"个股得分{score:.1f}低于门槛{min_score:.0f}")
        if levels["headroom_to_limit"] < 0.02 - 1e-9:
            block_reasons.append(f"距涨停空间仅{levels['headroom_to_limit']*100:.1f}%不足2%")
        if slot == "midday":
            block_reasons.extend(check_midday_microstructure_vetoes(cand, micro, strategy_cfg))

        out.append(
            {
                "code": code,
                "name": str(cand.get("name") or code),
                "board_code": str(cand.get("board_code") or ""),
                "board_name": str(cand.get("board_name") or ""),
                "board_stage": bstage,
                "board_main_rank": int(cand.get("board_main_rank") or 99),
                "price": ref_price,
                "ref_price": ref_price,
                "prev_close": round_half_up(prev_close, 2),
                "pct_chg": round(float(cand.get("pct_chg") or 0.0), 2),
                "est_turnover_yuan": round(float(cand.get("est_turnover_yuan") or 0.0), 2),
                "est_turnover_rate_pct": round(float(cand.get("est_turnover_rate_pct") or 0.0), 2),
                "ma5": ma5,
                "ma10": round_half_up(float(cand.get("ma10") or 0.0), 2),
                "ma20": round_half_up(float(cand.get("ma20") or 0.0), 2),
                "vol_ratio_5d": round(float(cand.get("vol_ratio_5d") or 0.0), 2),
                "main_net_inflow_yuan": cand.get("main_net_inflow_yuan"),
                "lhb_net_buy_yi": cand.get("lhb_net_buy_yi"),
                "score": round(score, 1),
                "score_components": cand.get("score_components") or {},
                "ma_tag": str(cand.get("ma_tag") or ""),
                "pattern_tag": str(cand.get("pattern_tag") or ""),
                "micro_tag": str(cand.get("micro_tag") or ""),
                "microstructure": micro,
                "limit_down": levels["limit_down"],
                "limit_up": levels["limit_up"],
                "headroom_to_limit": levels["headroom_to_limit"],
                "max_buy_price": levels["max_buy_price"],
                "stop_loss": levels["stop_loss"],
                "take_profit": levels["take_profit"],
                "breakeven_trigger_price": levels["breakeven_trigger_price"],
                "abandon_rule": levels["abandon_rule"],
                "reason": _build_plain_buy_reason(cand),
                "qualifies_public_rules": len(block_reasons) == 0,
                "rule_block_reasons": block_reasons,
            }
        )
    return out


def generate_close_decision_signals(
    *,
    slot: str,
    target_trade_date: str,
    now_time_bj: str,
    sentiment: Mapping[str, Any],
    candidates: list[dict[str, Any]],
    board_lookup: Mapping[str, Mapping[str, Any]],
    account_state: Mapping[str, Any],
    live_position_quotes: Mapping[str, Mapping[str, Any]],
    account_cfg: Mapping[str, Any],
    settings_cfg: Mapping[str, Any],
    market_regime: Mapping[str, Any] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Generate 11:35 midday or 14:30 close_decision SELL & BUY signals with drawdown guard & dual cutoffs.

    Strictly forbids generating BUY/SELL orders on any slot other than 'midday' and 'close_decision'.
    """
    if slot not in ("midday", "close_decision"):
        return {
            "buy_signals": [],
            "sell_signals": [],
            "intraday_triggered": [],
            "watchlist": candidates[:5],
            "buy_blocked_reasons": [f"{slot} 时段不生成买卖指令"],
            "live_drawdown_pct": float(account_state.get("current_drawdown_pct", 0.0)),
            "live_buy_paused": bool(account_state.get("buy_paused", False)),
        }

    is_midday = slot == "midday"
    strategy_cfg = settings_cfg.get("strategy") or {}
    m_cfg = strategy_cfg.get("midday") or {}
    slot_cfg = (settings_cfg.get("slots") or {}).get(slot) or {}
    buy_cutoff = str(slot_cfg.get("buy_cutoff_bj") or ("12:55:00" if is_midday else "14:45:00"))
    sell_cutoff = str(slot_cfg.get("sell_cutoff_bj") or ("13:05:00" if is_midday else "14:54:00"))
    buy_cutoff_hit = (not force) and _time_gt(now_time_bj, buy_cutoff)
    sell_cutoff_hit = (not force) and _time_gt(now_time_bj, sell_cutoff)

    positions = list(account_state.get("positions") or [])
    existing_pending = [
        o for o in (account_state.get("pending_orders") or [])
        if str(o.get("trade_date", "")) == target_trade_date and str(o.get("source_slot") or "close_decision") != slot
    ]
    pending_sell_codes = {str(o["code"]) for o in existing_pending if str(o.get("side", "")).upper() == "SELL"}
    pending_buy_orders = [o for o in existing_pending if str(o.get("side", "")).upper() == "BUY"]

    available_cash = float(account_state.get("cash", 0.0))
    total_units = float(account_state.get("total_shares_units", 0.0))
    peak_nav = float(account_state.get("peak_unit_nav", 1.0))
    max_positions = int(account_cfg.get("max_positions", 2))
    max_dd_pct = float((account_cfg.get("risk") or {}).get("max_drawdown_pause_pct", 0.15))

    # Recompute live market value & real-time drawdown
    live_mv = 0.0
    intraday_triggered: list[dict[str, Any]] = []
    sell_signals: list[dict[str, Any]] = []

    for pos in positions:
        code = str(pos["code"])
        shares = int(pos["shares"])
        sellable = int(pos.get("sellable_shares", 0))
        q = live_position_quotes.get(code) or {}
        live_price = float(q.get("price") or pos.get("last_close") or pos["avg_cost"])
        low_p = float(q.get("low") or live_price)
        high_p = float(q.get("high") or live_price)
        suspended = bool(q.get("suspended", False))
        live_mv += shares * live_price

        stop_loss = float(pos.get("stop_loss") or 0.0)
        take_profit = float(pos.get("take_profit") or 0.0)

        # Sync intraday conditional triggers (low <= stop_loss or high >= take_profit)
        if sellable > 0 and not suspended:
            if stop_loss > 0 and low_p <= stop_loss:
                trig_src, trig_reason = classify_stop_exit(str(pos.get("trailing_stage") or "initial"), is_gap_open=False)
                trig_label = "移动止盈" if trig_src == "trailing_profit" else ("保本" if trig_src == "breakeven_exit" else "止损")
                intraday_triggered.append(
                    {
                        "code": code,
                        "name": pos.get("name", code),
                        "trigger_type": trig_label,
                        "trigger_price": stop_loss,
                        "intraday_extreme": low_p,
                        "live_price": live_price,
                        "note": f"盘中最低{low_p:.2f}已触及{trig_label}线{stop_loss:.2f}（{trig_reason}）",
                    }
                )
            elif take_profit > 0 and high_p >= take_profit:
                intraday_triggered.append(
                    {
                        "code": code,
                        "name": pos.get("name", code),
                        "trigger_type": "止盈",
                        "trigger_price": take_profit,
                        "intraday_extreme": high_p,
                        "live_price": live_price,
                        "note": f"盘中最高{high_p:.2f}已触及止盈{take_profit:.2f}（盘中已触发条件单）",
                    }
                )

        if sellable <= 0 or suspended or sell_cutoff_hit or code in pending_sell_codes:
            continue

        sell_reason = ""
        sell_action = "卖出"
        stage = str(pos.get("trailing_stage") or "initial")
        ma10_q = float(q.get("ma10") or 0.0)
        ma10_enabled = bool(strategy_cfg.get("ma10_exit_enabled", True))
        if stop_loss > 0 and live_price <= stop_loss:
            if stage in ("trailing_1", "trailing_2"):
                sell_action = "移动止盈"
                sell_reason = f"现价{live_price:.2f}触发移动止盈线{stop_loss:.2f}"
            elif stage == "breakeven":
                sell_action = "保本离场"
                sell_reason = f"现价{live_price:.2f}触发保本线{stop_loss:.2f}"
            else:
                sell_action = "止损"
                sell_reason = f"现价{live_price:.2f}跌破止损价{stop_loss:.2f}"
        elif take_profit > 0 and live_price >= take_profit:
            sell_reason = f"现价{live_price:.2f}达到止盈价{take_profit:.2f}"
            sell_action = "止盈"
        elif (not is_midday) and ma10_enabled and ma10_q > 0 and live_price < ma10_q:
            sell_reason = f"现价{live_price:.2f}跌破10日线{ma10_q:.2f}"
            sell_action = "破10日线"
        else:
            bk = str(pos.get("board_code") or "").strip()
            if bk:
                binfo = board_lookup.get(bk)
                if binfo is not None:
                    board_weak = binfo.get("stage") == STAGE_RETREAT or (
                        not binfo.get("in_top20", True) and float(binfo.get("excess_pct", 0.0)) < -0.5
                    )
                    if board_weak and (not is_midday or is_midday_retreat_sell_confirmed(q)):
                        if binfo.get("stage") == STAGE_RETREAT:
                            sell_reason = f"所属板块{binfo['board_name']}转入退潮" + ("且个股走弱" if is_midday else "")
                        else:
                            sell_reason = f"所属板块{binfo['board_name']}跌出前20且跑输大盘{binfo['excess_pct']:.1f}%"

        if sell_reason:
            sell_signals.append(
                {
                    "order_id": f"{target_trade_date}:SELL:{code}",
                    "trade_date": target_trade_date,
                    "source_slot": slot,
                    "signal_time_bj": now_time_bj,
                    "side": "SELL",
                    "action_label": sell_action,
                    "code": code,
                    "name": str(pos.get("name") or code),
                    "board_code": str(pos.get("board_code") or ""),
                    "board_name": str(pos.get("board_name") or ""),
                    "score": 0.0,
                    "ma5": 0.0,
                    "shares": sellable,
                    "ref_price": round_half_up(live_price, 2),
                    "max_buy_price": 0.0,
                    "stop_loss": stop_loss,
                    "take_profit": take_profit,
                    "abandon_rule": "若收盘封死跌停卖不出则顺延次日开盘卖出",
                    "reason": sell_reason,
                }
            )

    total_equity = round_half_up(available_cash + live_mv, 2)
    live_unit_nav = (total_equity / total_units) if total_units > 0 else 1.0
    eff_peak = max(peak_nav, live_unit_nav)
    live_dd_pct = max(0.0, (eff_peak - live_unit_nav) / eff_peak) if eff_peak > 0 else 0.0
    live_buy_paused = bool(account_state.get("buy_paused", False)) or (live_dd_pct > max_dd_pct)

    # Account for cash/slots already reserved by earlier same-day pending BUYs (e.g. midday -> close_decision)
    fees_cfg = account_cfg["fees"]
    slip = float(fees_cfg.get("slippage_one_way_pct", 0.0010))
    reserved_cash = 0.0
    for po in pending_buy_orders:
        p_shares = int(po.get("shares") or 0)
        p_ref = float(po.get("ref_price") or 0.0)
        if p_shares > 0 and p_ref > 0:
            g = round_half_up(round_half_up(p_ref * (1.0 + slip), 2) * p_shares, 2)
            reserved_cash += g + calc_buy_fee(g, fees_cfg)["total"]

    # BUY decision gates (strictly uses settled cash & slots_left; never recycles same-day SELL proceeds)
    buy_blocked_reasons: list[str] = []
    min_stock_score = float(m_cfg.get("min_stock_score", 76)) if is_midday else float(strategy_cfg.get("min_stock_score", 72))
    regime_str = str((market_regime or {}).get("regime") or "attack")
    reg_eff = resolve_effective_max_positions(
        base_max_positions=max_positions,
        regime=regime_str,
        live_cycle_dd=live_dd_pct,
        buy_paused=bool(account_state.get("buy_paused", False)),
        drawdown_mode="cooldown",
        risk_cfg=account_cfg.get("risk"),
    )
    eff_max_positions = int(reg_eff["effective_max_positions"])
    slots_left = max(eff_max_positions - len(positions) - len(pending_buy_orders), 0)

    if live_buy_paused:
        if bool(account_state.get("buy_paused", False)):
            buy_blocked_reasons.append(
                f"回撤熔断冷静期中（已冷静{int(account_state.get('pause_trading_days') or 0)}/10交易日，暂停新买入）"
            )
        else:
            buy_blocked_reasons.append(f"回撤熔断中（当前回撤{live_dd_pct*100:.1f}%，超15%暂停新买入）")
    elif eff_max_positions <= 0 and reg_eff["blocked_reason"]:
        buy_blocked_reasons.append(reg_eff["blocked_reason"])
    elif slots_left <= 0:
        buy_blocked_reasons.append(f"当前已满仓（持仓+挂单{len(positions) + len(pending_buy_orders)}/{eff_max_positions}只）")
    if buy_cutoff_hit:
        label = "午盘" if is_midday else "尾盘"
        buy_blocked_reasons.append(f"已超过{label}买入截止线({buy_cutoff})，禁止生成新买单")

    if is_midday:
        mg = evaluate_midday_market_gates(sentiment, strategy_cfg)
        if not mg["market_ok"]:
            buy_blocked_reasons.extend(mg["blocked_reasons"])
    else:
        sent_score = sentiment.get("score")
        sent_min = float(strategy_cfg.get("sentiment_buy_min", 45))
        sent_max = float(strategy_cfg.get("sentiment_buy_max", 82))
        if sent_score is None or not (sent_min <= float(sent_score) <= sent_max):
            buy_blocked_reasons.append(
                f"大盘情绪{sent_score}不在开仓区间[{sent_min:.0f}, {sent_max:.0f}]"
            )

    held_codes = {str(p["code"]) for p in positions} | {str(o["code"]) for o in pending_buy_orders}
    occupied_boards = {
        str(p.get("board_code") or "").strip() for p in positions if str(p.get("board_code") or "").strip()
    } | {
        str(o.get("board_code") or "").strip() for o in pending_buy_orders if str(o.get("board_code") or "").strip()
    }
    buy_signals: list[dict[str, Any]] = []
    watchlist: list[dict[str, Any]] = []

    frozen_cash_running = round_half_up(max(0.0, reserved_cash), 2)
    remaining_slots = slots_left
    a_min = calc_min_economic_amount(fees_cfg)
    can_buy_globally = len(buy_blocked_reasons) == 0

    for cand in candidates:
        code = str(cand["code"])
        bk = str(cand.get("board_code") or "").strip()
        ref_price = float(cand["price"])
        prev_close = float(cand.get("prev_close") or ref_price)
        ma5 = float(cand.get("ma5") or 0.0)
        score = float(cand.get("score") or 0.0)
        bstage = str(cand.get("board_stage") or "")

        levels = calc_trade_levels(
            ref_price=ref_price,
            prev_close=prev_close,
            code=code,
            ma5=ma5,
            strategy_cfg=strategy_cfg,
            trade_date=target_trade_date,
            slot=slot,
        )

        missing: list[str] = []
        if code in held_codes:
            missing.append("已持有或已挂单该股")
        if bk and bk in occupied_boards:
            missing.append(f"同板块({cand['board_name']})已有持仓/买单")
        if bstage not in ATTACK_STAGES:
            missing.append(f"板块处于{bstage}非进攻阶段")
        if score < min_stock_score:
            missing.append(f"个股得分{score:.1f}低于门槛{min_stock_score:.0f}")
        if levels["headroom_to_limit"] < 0.02 - 1e-9:
            missing.append(f"距涨停空间仅{levels['headroom_to_limit']*100:.1f}%不足2%")
        if is_midday:
            missing.extend(check_midday_microstructure_vetoes(cand, cand.get("microstructure"), strategy_cfg))

        selected_as_buy = False
        if can_buy_globally and remaining_slots > 0 and not missing:
            sizing = calc_single_order_size(
                ref_price,
                remaining_cash=available_cash,
                remaining_slots=remaining_slots,
                total_equity=total_equity,
                account_cfg=account_cfg,
                max_single_position_pct=reg_eff["max_single_position_pct"],
                max_total_exposure_pct=reg_eff["max_total_exposure_pct"],
                current_exposure_value=live_mv,
                frozen_pending_buy_cash=frozen_cash_running,
                stop_loss_price=levels["stop_loss"],
                max_buy_price=levels["max_buy_price"],
            )
            if sizing["eligible"]:
                reason_txt = _build_plain_buy_reason(cand)
                if sizing["high_fee_warning"]:
                    reason_txt += f"（小本金提醒：单笔往返费率约{sizing['rt_fee_pct']*100:.2f}%）"
                buy_signals.append(
                    {
                        "order_id": f"{target_trade_date}:BUY:{code}:O01",
                        "trade_date": target_trade_date,
                        "source_slot": slot,
                        "signal_time_bj": now_time_bj,
                        "side": "BUY",
                        "code": code,
                        "name": str(cand["name"]),
                        "board_code": bk,
                        "board_name": str(cand["board_name"]),
                        "score": score,
                        "ma5": ma5,
                        "shares": int(sizing["shares"]),
                        "ref_price": round_half_up(ref_price, 2),
                        "max_buy_price": levels["max_buy_price"],
                        "stop_loss": levels["stop_loss"],
                        "take_profit": levels["take_profit"],
                        "breakeven_trigger_price": levels["breakeven_trigger_price"],
                        "abandon_rule": levels["abandon_rule"],
                        "reason": reason_txt,
                        "rt_fee_pct": sizing["rt_fee_pct"],
                        "high_fee_warning": sizing["high_fee_warning"],
                        "consolidated": sizing["consolidated"],
                    }
                )
                frozen_cash_running = round_half_up(frozen_cash_running + sizing["cash_needed"], 2)
                remaining_cash = round_half_up(max(0.0, available_cash - frozen_cash_running), 2)
                remaining_slots -= 1
                if bk:
                    occupied_boards.add(bk)
                selected_as_buy = True
                # Stop greedy loop if consolidated, slots exhausted, or remaining cash is fragment (< A_min)
                if sizing["consolidated"] or remaining_slots == 0 or (total_equity >= a_min and remaining_cash < a_min):
                    can_buy_globally = False
            else:
                missing.append(sizing["reason"])

        if not selected_as_buy:
            watch_missing = list(missing)
            if not watch_missing and buy_blocked_reasons:
                watch_missing.extend(buy_blocked_reasons[:1])
            elif not watch_missing:
                watch_missing.append("今日仓位已分配完毕，作观察备选")
            watch_item = dict(cand)
            watch_item["missing_conditions"] = watch_missing
            watchlist.append(watch_item)

    return {
        "buy_signals": buy_signals,
        "sell_signals": sell_signals,
        "intraday_triggered": intraday_triggered,
        "watchlist": watchlist[:5],
        "buy_blocked_reasons": buy_blocked_reasons,
        "live_total_equity": total_equity,
        "live_unit_nav": round(live_unit_nav, 4),
        "live_drawdown_pct": round(live_dd_pct, 4),
        "live_buy_paused": live_buy_paused,
        "effective_max_positions": eff_max_positions,
        "defensive_single_slot": bool(reg_eff["defensive_single_slot"]),
        "buy_cutoff_hit": buy_cutoff_hit,
        "sell_cutoff_hit": sell_cutoff_hit,
    }


generate_decision_signals = generate_close_decision_signals
