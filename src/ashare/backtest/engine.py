"""Unified no-lookahead historical backtest kernel & local baostock loader.

Design invariants:
- Single Source of Truth: extract_backtest_pack() extracts capital-agnostic daily sentiment,
  5-benchmark series, all qualifying SH+SZ Main-Board candidates, unadjusted bars + causal HFQ MAs,
  and dividends; run_pack_backtest_simulation() is the sole Python portfolio matching & risk kernel
  (strictly two-phase causal: Phase A 09:30 Open -> Phase B Intraday & Close).
- Dual-price alignment: unadjusted raw bars for fills, lot thresholds & limit checks;
  backward-adjusted HFQ bars ONLY for Main-Board indicators converted to Day-T raw coordinates via
  raw_ma_equiv = raw_close * (hfq_ma / hfq_close).
- Corporate actions applied BEFORE stop-loss/take-profit (even on suspended days with explicit events).
- All monetary, NAV, drawdown, return, win-rate, and share-split calculations use round_half_up
  for 100% numerical parity with site/js/backtest.js.
- Never auto-overwrites config/settings.json live composite thresholds.
"""

from __future__ import annotations

import copy
import csv
import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping

from ashare.backtest.risk_status import (
    BAR_FLAG_BUY_RISK_UNKNOWN,
    BAR_FLAG_BUY_RISK_WARNING,
    BAR_FLAG_LIMIT_ST_5PCT,
    BAR_FLAG_LIMIT_UNKNOWN,
    BAR_FLAG_TRADABLE,
)
from ashare.calendar import TradingCalendar
from ashare.config import DATA_DIR, load_account_config, load_settings
from ashare.engine.screener import (
    MARKET_REGIME_INDICES,
    calc_buy_fee,
    calc_min_economic_amount,
    calc_sell_fee,
    calc_single_order_size,
    calc_trade_levels,
    classify_stop_exit,
    compute_market_regime,
    resolve_effective_max_positions,
    roundtrip_fee_pct,
    score_stock_5dim,
    update_trailing_stop,
)
from ashare.engine.sentiment import clamp
from ashare.sources.market import calc_limit_prices, is_main_board_stock, round_half_up

DEFAULT_CACHE_DIR = DATA_DIR / "backtest_cache"

BENCHMARK_TO_BS_CODE: dict[str, str] = {
    "000001": "sh.000001",
    "000300": "sh.000300",
    "399001": "sz.399001",
    "399006": "sz.399006",
    "000688": "sh.000688",
}

BENCHMARK_CODES: tuple[str, ...] = ("000001", "000300", "399001", "399006", "000688")


def to_bs_code(code: str) -> str:
    c = str(code).strip()
    if "." in c:
        return c.lower()
    return f"sh.{c}" if c.startswith(("6", "5")) else f"sz.{c}"


def from_bs_code(bs_code: str) -> str:
    return str(bs_code).split(".")[-1].strip()


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "" or val == "-":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "" or val == "-":
        return default
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def build_effective_account_cfg(
    account_cfg: Mapping[str, Any] | None = None,
    *,
    commission_rate: float | None = None,
    commission_min: float | None = None,
    max_positions: int | None = None,
) -> dict[str, Any]:
    """Normalize account config matching site/js/engine.js::buildEffectiveAccountCfg (uplifts f_max on high rates & preserves rules)."""
    base = copy.deepcopy(dict(account_cfg if account_cfg is not None else load_account_config()))
    base_fees = dict(base.get("fees") or {})
    r_c = max(0.0, float(commission_rate if commission_rate is not None else base_fees.get("commission_rate", 0.0005)))
    c_min = max(0.0, float(commission_min if commission_min is not None else base_fees.get("commission_min", 5.0)))
    r_t = float(base_fees.get("transfer_fee_rate", 0.00001))
    r_s = float(base_fees.get("sell_stamp_duty_rate", 0.0005))
    min_theo = 2.0 * r_c + 2.0 * r_t + r_s
    f_max = max(float(base_fees.get("max_roundtrip_fee_pct", 0.0040)), round_half_up(min_theo + 0.0010, 6))

    base_fees["commission_rate"] = r_c
    base_fees["commission_min"] = c_min
    base_fees["max_roundtrip_fee_pct"] = f_max

    raw_max_pos = max_positions if max_positions is not None else base.get("max_positions", 2)
    eff_max_pos = 1 if int(raw_max_pos) == 1 else 2

    base_risk = dict(base.get("risk") or {})
    merged_risk = {
        "sizing_mode": str(base_risk.get("sizing_mode") or "small_cap_monotonic"),
        "elastic_single_lot_max_equity_pct": float(base_risk.get("elastic_single_lot_max_equity_pct", 0.65)),
        "normal_single_position_max_pct": float(
            base_risk.get("normal_single_position_max_pct", base_risk.get("elastic_single_lot_max_equity_pct", 0.65))
        ),
        "defensive_max_total_exposure_pct": float(base_risk.get("defensive_max_total_exposure_pct", 0.50)),
        "defensive_max_single_position_pct": float(base_risk.get("defensive_max_single_position_pct", 0.50)),
        "caution_drawdown_pct": float(base_risk.get("caution_drawdown_pct", 0.08)),
        "max_drawdown_pause_pct": float(base_risk.get("max_drawdown_pause_pct", 0.15)),
        "cooldown_trading_days": int(base_risk.get("cooldown_trading_days", 10)),
        "resume_min_sentiment": float(base_risk.get("resume_min_sentiment", 50.0)),
        "resume_require_attack_regime": bool(base_risk.get("resume_require_attack_regime", True)),
        "risk_budget_pct_per_trade": float(base_risk.get("risk_budget_pct_per_trade", 0.01)),
    }

    return {
        "max_positions": eff_max_pos,
        "lot_size": int(base.get("lot_size", 100)),
        "fees": base_fees,
        "rules": dict(base.get("rules") or {"st_limit_change_date": "2026-07-06"}),
        "risk": merged_risk,
    }


def compute_corporate_action_adjustment(
    *,
    shares: int,
    avg_cost: float,
    last_close: float,
    prev_close: float,
    stop_loss: float,
    take_profit: float,
    peak_price: float = 0.0,
    div_event: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Stateless pure corporate-action calculator shared by Python backtest & mirrored in site/js/engine.js."""
    old_shares = int(shares)
    if old_shares <= 0:
        return None

    has_gap = last_close > 0 and prev_close > 0 and (last_close - prev_close) > 0.005
    if div_event is None and not has_gap:
        return None

    if div_event is not None:
        cash_ps = float(div_event.get("cash_div_per_share") or 0.0)
        stock_ps = float(div_event.get("stock_div_per_share") or 0.0)
        if cash_ps <= 0 and stock_ps <= 0:
            if not has_gap:
                return None
            div_event = None
        else:
            cash_div_total = round_half_up(old_shares * cash_ps, 2)
            new_shares = int(round_half_up(old_shares * (1.0 + stock_ps), 0))
            if prev_close > 0 and last_close > 0:
                ex_factor = prev_close / last_close
            else:
                ex_factor = (1.0 / (1.0 + stock_ps)) if (1.0 + stock_ps) > 0 else 1.0
            is_gap_fallback = False

    if div_event is None:
        ex_factor = prev_close / last_close
        if not (0.05 <= ex_factor < 1.0):
            return None
        cash_ps = 0.0
        stock_ps = 0.0
        cash_div_total = round_half_up((last_close - prev_close) * old_shares, 2)
        new_shares = old_shares
        is_gap_fallback = True

    new_avg_cost = round_half_up(
        max(0.01, (float(avg_cost) * old_shares - cash_div_total) / max(new_shares, 1)),
        4,
    )
    new_stop_loss = round_half_up(float(stop_loss) * ex_factor, 2) if float(stop_loss) > 0 else 0.0
    new_take_profit = round_half_up(float(take_profit) * ex_factor, 2) if float(take_profit) > 0 else 0.0
    new_peak_price = round_half_up(float(peak_price) * ex_factor, 2) if float(peak_price) > 0 else 0.0
    new_last_close = round_half_up(prev_close, 2) if prev_close > 0 else round_half_up(last_close, 2)
    return {
        "applied": True,
        "new_shares": new_shares,
        "delta_shares": new_shares - old_shares,
        "cash_div_total": cash_div_total,
        "new_avg_cost": new_avg_cost,
        "new_stop_loss": new_stop_loss,
        "new_take_profit": new_take_profit,
        "new_peak_price": new_peak_price,
        "new_last_close": new_last_close,
        "ex_factor": ex_factor,
        "cash_per_share": cash_ps,
        "stock_per_share": stock_ps,
        "is_gap_fallback": is_gap_fallback,
    }


def compute_proxy_sentiment(
    *,
    up_count: int,
    down_count: int,
    flat_count: int,
    zt_count: int,
    dt_count: int,
    max_lb: int,
    sh_sz_turnover_yuan: float,
    avg_20d_turnover_yuan: float,
) -> float:
    """Daily proxy market sentiment (0-100): breadth(35) + zt/dt net(30) + max_lb(15) + 20d volume ratio(20)."""
    total = max(up_count + down_count + flat_count, 1)
    up_ratio = up_count / total
    s_breadth = 35.0 * clamp((up_ratio - 0.15) / 0.70, 0.0, 1.0)
    s_zt = 30.0 * clamp((zt_count - dt_count * 2 + 20.0) / 100.0, 0.0, 1.0)
    eff_lb = max_lb if zt_count > 0 else 0
    s_lb = 15.0 * clamp((eff_lb - 1.0) / 6.0, 0.0, 1.0)
    if avg_20d_turnover_yuan > 0 and sh_sz_turnover_yuan > 0:
        vol_ratio = sh_sz_turnover_yuan / avg_20d_turnover_yuan
        s_vol = 20.0 * clamp((vol_ratio - 0.65) / 0.70, 0.0, 1.0)
    else:
        s_vol = 10.0
    return round_half_up(clamp(s_breadth + s_zt + s_lb + s_vol, 0.0, 100.0), 1)


def compute_proxy_stock_score(
    *,
    hfq_close: float,
    hfq_ma5: float,
    hfq_ma10: float,
    hfq_ma20: float,
    hfq_high10_close: float,
    vol_ratio_5d: float,
    turnover_rate_pct: float,
    excess_5d_pct: float,
) -> float:
    """Daily proxy stock score (0-100): 45*(trend_vol_30/30) + 30*(turnover_20/20) + 25*excess_5d."""
    s5 = score_stock_5dim(
        close=hfq_close,
        ma5=hfq_ma5,
        ma10=hfq_ma10,
        ma20=hfq_ma20,
        high10_close=hfq_high10_close,
        vol_ratio_5d=vol_ratio_5d,
        est_turnover_rate_pct=turnover_rate_pct,
        amount_yuan=1.0,
        main_net_inflow_yuan=None,
        board_main_rank=1,
        lhb_net_buy_yi=None,
    )
    trend_45 = 45.0 * (s5["components"]["trend_vol_30"] / 30.0)
    turn_30 = 30.0 * (s5["components"]["turnover_20"] / 20.0)
    excess_25 = 25.0 * clamp((excess_5d_pct + 2.0) / 12.0, 0.0, 1.0)
    return round_half_up(clamp(trend_45 + turn_30 + excess_25, 0.0, 100.0), 1)


def convert_hfq_ma_to_raw(raw_close: float, hfq_close: float, hfq_ma: float) -> float:
    """Convert backward-adjusted MA into Day-T unadjusted coordinate: raw_close * (hfq_ma / hfq_close)."""
    if raw_close <= 0 or hfq_close <= 0 or hfq_ma <= 0:
        return 0.0
    return round_half_up(raw_close * (hfq_ma / hfq_close), 4)


@dataclass
class BacktestDataset:
    """In-memory historical SH+SZ dataset consumed by extract_backtest_pack()."""

    trading_days: list[str]
    raw_bars: dict[str, dict[str, dict[str, Any]]]  # code -> {date -> bar}
    hfq_bars: dict[str, dict[str, dict[str, Any]]]  # main_board code -> {date -> bar}
    ipo_dates: dict[str, str]  # code -> YYYY-MM-DD
    dividends: dict[str, list[dict[str, Any]]]  # code -> list of ex-div events
    benchmarks: dict[str, dict[str, dict[str, Any]]]  # bench_code -> {date -> {close, amount}}
    stock_names: dict[str, str] = field(default_factory=dict)  # code -> Chinese short name
    delist_dates: dict[str, str] = field(default_factory=dict)  # code -> YYYY-MM-DD (empty if active)


def _build_sorted_dates_per_code(bars_by_code: Mapping[str, Mapping[str, dict[str, Any]]]) -> dict[str, list[str]]:
    return {code: sorted(dmap.keys()) for code, dmap in bars_by_code.items()}


def _listed_days_for_backtest(
    code: str,
    trade_date: str,
    ipo_dates: Mapping[str, str],
    cal: TradingCalendar | None,
    code_dates_upto_t: list[str],
) -> int:
    ipo = ipo_dates.get(code, "")
    if ipo and cal is not None:
        try:
            d = cal.listed_trading_days(ipo, trade_date)
            if d is not None:
                return d
        except Exception:  # noqa: BLE001
            pass
    if ipo:
        if trade_date < ipo:
            return 0
        diff_cal = (date.fromisoformat(trade_date) - date.fromisoformat(ipo)).days
        return max(len(code_dates_upto_t), int(diff_cal * 0.68))
    return len(code_dates_upto_t)


def _regime_code_to_str(code: int) -> str:
    if int(code) >= 2:
        return "attack"
    if int(code) == 1:
        return "caution"
    return "bear"


def _compute_fallback_pack_regimes(
    days_len: int,
    benchmarks: Mapping[str, list[float]],
    *,
    attack_min_above: int = 2,
) -> list[int]:
    """Backward-compatible fallback when a synthetic pack omits precomputed market_regime."""
    out: list[int] = []
    for i in range(days_len):
        if i < 4:
            out.append(2)
            continue
        win = 20 if i >= 19 else 5
        above = 0
        total = 0
        for bc in MARKET_REGIME_INDICES:
            arr = benchmarks.get(bc) or []
            if i < len(arr):
                seg = [float(x) for x in arr[i - win + 1 : i + 1] if float(x) > 0]
                if len(seg) == win:
                    ma = round_half_up(sum(seg) / win, 4)
                    if seg[-1] > ma:
                        above += 1
                    total += 1
        if total == 0:
            out.append(2)
        elif above >= attack_min_above:
            out.append(2)
        elif above == 1:
            out.append(1)
        else:
            out.append(0)
    return out


def extract_backtest_pack(
    dataset: BacktestDataset,
    *,
    start_date: str,
    end_date: str,
    score_benchmark_code: str = "000001",
    settings_cfg: Mapping[str, Any] | None = None,
    account_cfg: Mapping[str, Any] | None = None,
    cal: TradingCalendar | None = None,
    max_hold_trading_days: int | None = None,
    extra_codes: set[str] | None = None,
) -> dict[str, Any]:
    """Strictly causal capital-agnostic feature extractor producing the unified in-memory backtest pack.

    - Keeps ALL qualifying Main-Board candidates per day (no arbitrary Top-40 truncation).
    - Precomputes exact 4-index MA20 market_regime across warmup+sim_days.
    - Preserves 4-decimal precision for raw_ma5_equiv and raw_ma10_equiv.
    - Keeps full bars from first appearance (or day 0 for extra_codes) through end_date.
    """
    cfg = account_cfg if account_cfg is not None else load_account_config()
    settings = settings_cfg if settings_cfg is not None else load_settings()
    rules_cfg = cfg.get("rules") or {}
    filters_cfg = settings.get("filters") or {}
    strategy_cfg = settings.get("strategy") or {}

    eff_pack_max_hold = (
        int(strategy_cfg.get("max_hold_trading_days", 0))
        if max_hold_trading_days is None
        else int(max_hold_trading_days)
    )
    st_change_date = str(rules_cfg.get("st_limit_change_date") or "2026-07-06")
    min_listed_days = int(filters_cfg.get("min_listed_trading_days", 60))
    min_turnover_5d = float(filters_cfg.get("min_avg_turnover_5d_yuan", 1e8))
    min_tr_pct = float(filters_cfg.get("min_turnover_rate_pct", 1.5))
    sent_min = float(strategy_cfg.get("sentiment_buy_min", 45))
    sent_max = float(strategy_cfg.get("sentiment_buy_max", 82))
    min_stock_score = float(strategy_cfg.get("min_stock_score", 72))
    regime_indices = list(strategy_cfg.get("market_regime_indices") or MARKET_REGIME_INDICES)
    attack_min_above = int(strategy_cfg.get("market_regime_attack_min_above", 2))
    deep_bear_ma_window = int(strategy_cfg.get("market_regime_deep_bear_ma_window", 60))
    deep_bear_attack_min_above = int(strategy_cfg.get("market_regime_deep_bear_attack_min_above", 3))

    all_days = sorted(d for d in dataset.trading_days if d <= end_date)
    sim_days = [d for d in all_days if start_date <= d <= end_date]
    if not sim_days:
        raise ValueError(f"回测区间 [{start_date}, {end_date}] 内无交易日")

    sh_bench = dataset.benchmarks.get("000001") or {}
    sz_bench = dataset.benchmarks.get("399001") or {}
    eff_score_bench_code = score_benchmark_code if dataset.benchmarks.get(score_benchmark_code) else "000001"
    if not dataset.benchmarks.get(eff_score_bench_code) and dataset.benchmarks:
        eff_score_bench_code = next(iter(dataset.benchmarks.keys()))
    score_bench_map = dataset.benchmarks.get(eff_score_bench_code) or {}

    raw_dates_by_code = _build_sorted_dates_per_code(dataset.raw_bars)
    hfq_dates_by_code = _build_sorted_dates_per_code(dataset.hfq_bars)

    prev_lbc: dict[str, int] = {}
    daily_turnover_hist: list[float] = []
    score_bench_dates_seen: list[str] = []
    idx_close_hist: dict[str, list[float]] = {bc: [] for bc in regime_indices}

    sentiments: list[float] = []
    market_regimes_out: list[int] = []
    benchmarks_out: dict[str, list[float]] = {bc: [] for bc in BENCHMARK_CODES}
    last_bench_close: dict[str, float] = {bc: 0.0 for bc in BENCHMARK_CODES}
    daily_candidates_out: list[list[list[Any]]] = []

    # Track earliest sim_day index where each stock must have bars
    first_needed_idx: dict[str, int] = {str(c): 0 for c in (extra_codes or ()) if str(c) in dataset.raw_bars}
    sim_idx = 0

    for td in all_days:
        # 1. SH+SZ daily market turnover strictly on Day td
        sh_amt = float((sh_bench.get(td) or {}).get("amount", 0.0))
        sz_amt = float((sz_bench.get(td) or {}).get("amount", 0.0))
        market_turnover = sh_amt + sz_amt
        if market_turnover <= 0:
            market_turnover = sum(
                float((dmap.get(td) or {}).get("amount", 0.0))
                for dmap in dataset.raw_bars.values()
                if td in dmap
            )

        # 2. SH+SZ breadth, ZT/DT (non-ST & listed >5d), max_lb
        up_cnt = down_cnt = flat_cnt = zt_cnt = dt_cnt = 0
        cur_lbc: dict[str, int] = {}

        for code, dmap in dataset.raw_bars.items():
            bar = dmap.get(td)
            if bar is None or _safe_int(bar.get("tradestatus"), 1) != 1 or _safe_float(bar.get("volume")) <= 0:
                continue
            cl = _safe_float(bar.get("close"))
            pc = _safe_float(bar.get("preclose"))
            if cl <= 0 or pc <= 0:
                continue
            if cl > pc + 1e-6:
                up_cnt += 1
            elif cl < pc - 1e-6:
                down_cnt += 1
            else:
                flat_cnt += 1

            if bool(_safe_int(bar.get("isST"), 0)):
                continue
            dates_upto = [x for x in raw_dates_by_code[code] if x <= td]
            listed_d = _listed_days_for_backtest(code, td, dataset.ipo_dates, cal, dates_upto)
            if listed_d <= 5:
                continue

            ld, lu = calc_limit_prices(pc, code, is_st=False, trade_date=td, st_change_date=st_change_date)
            if lu > 0 and cl >= lu - 1e-6:
                zt_cnt += 1
                cur_lbc[code] = prev_lbc.get(code, 0) + 1
            elif ld > 0 and cl <= ld + 1e-6:
                dt_cnt += 1

        max_lb = max(cur_lbc.values(), default=0)
        avg_20d = (sum(daily_turnover_hist[-20:]) / len(daily_turnover_hist[-20:])) if daily_turnover_hist else 0.0
        sentiment_score = compute_proxy_sentiment(
            up_count=up_cnt,
            down_count=down_cnt,
            flat_count=flat_cnt,
            zt_count=zt_cnt,
            dt_count=dt_cnt,
            max_lb=max_lb,
            sh_sz_turnover_yuan=market_turnover,
            avg_20d_turnover_yuan=avg_20d,
        )

        prev_lbc = cur_lbc
        if market_turnover > 0:
            daily_turnover_hist.append(market_turnover)
        if td in score_bench_map and _safe_float(score_bench_map[td].get("close")) > 0:
            score_bench_dates_seen.append(td)

        for bc in BENCHMARK_CODES:
            b_cl = _safe_float(((dataset.benchmarks.get(bc) or {}).get(td) or {}).get("close"))
            if b_cl > 0:
                last_bench_close[bc] = round_half_up(b_cl, 2)

        # Causal 4-index MA20 regime with KHunter deep-bear MA60 escalation (uses strictly prior closes + Day td close)
        ma_inputs: dict[str, dict[str, Any]] = {}
        short_above = 0
        short_total = 0
        prior_cap = max(19, deep_bear_ma_window - 1)
        for bc in regime_indices:
            cur_bc = last_bench_close.get(bc, 0.0)
            hist_bc = idx_close_hist[bc]
            if len(hist_bc) >= 19 and cur_bc > 0:
                ma_inputs[bc] = {"prior_closes": hist_bc[-prior_cap:], "current_close": cur_bc}
            elif len(hist_bc) >= 4 and cur_bc > 0:
                ma5_b = round_half_up((sum(hist_bc[-4:]) + cur_bc) / 5.0, 4)
                if cur_bc > ma5_b:
                    short_above += 1
                short_total += 1
            if cur_bc > 0:
                hist_bc.append(cur_bc)

        if ma_inputs:
            regime_code_td = int(
                compute_market_regime(
                    ma_inputs,
                    attack_min_above=attack_min_above,
                    deep_bear_ma_window=deep_bear_ma_window,
                    deep_bear_attack_min_above=deep_bear_attack_min_above,
                )["regime_code"]
            )
        elif short_total > 0:
            regime_code_td = 2 if short_above >= attack_min_above else (1 if short_above == 1 else 0)
        else:
            regime_code_td = 2

        if td < start_date:
            continue

        sentiments.append(sentiment_score)
        market_regimes_out.append(regime_code_td)
        for bc in BENCHMARK_CODES:
            benchmarks_out[bc].append(last_bench_close[bc])

        # 3. Capital-agnostic Main Board candidate screening (all qualifying stocks, no held_codes filter!)
        score_bench_5d_pct = 0.0
        if len(score_bench_dates_seen) >= 6:
            c_now = _safe_float(score_bench_map[score_bench_dates_seen[-1]].get("close"))
            c_5 = _safe_float(score_bench_map[score_bench_dates_seen[-6]].get("close"))
            if c_5 > 0:
                score_bench_5d_pct = (c_now - c_5) / c_5 * 100.0

        day_cands: list[tuple[float, float, str, list[Any]]] = []
        if sent_min <= sentiment_score <= sent_max:
            for code, hfq_dmap in dataset.hfq_bars.items():
                if not is_main_board_stock(code):
                    continue
                raw_bar = (dataset.raw_bars.get(code) or {}).get(td)
                hfq_bar = hfq_dmap.get(td)
                if raw_bar is None or hfq_bar is None:
                    continue
                if _safe_int(raw_bar.get("tradestatus"), 1) != 1:
                    continue
                buy_risk_v = _safe_int(raw_bar.get("buy_risk_flag"), -1)
                if buy_risk_v > 0 or (buy_risk_v < 0 and _safe_int(raw_bar.get("isST"), 0) != 0):
                    continue
                if _safe_float(raw_bar.get("volume")) <= 0:
                    continue
                raw_close = _safe_float(raw_bar["close"])
                raw_pc = _safe_float(raw_bar.get("preclose") or raw_close)
                amt = _safe_float(raw_bar.get("amount"))
                tr = _safe_float(raw_bar.get("turn"))
                if raw_close <= 0 or raw_pc <= 0 or amt < min_turnover_5d or tr < min_tr_pct:
                    continue

                dates_upto = [x for x in hfq_dates_by_code.get(code, []) if x <= td]
                listed_d = _listed_days_for_backtest(code, td, dataset.ipo_dates, cal, dates_upto)
                if listed_d < min_listed_days or len(dates_upto) < 21:
                    continue

                prior_5_dates = dates_upto[-6:-1]
                prior_5_amts = [
                    _safe_float((dataset.raw_bars.get(code) or {}).get(d, {}).get("amount")) for d in prior_5_dates
                ]
                avg_5d_amt = sum(prior_5_amts) / len(prior_5_amts) if prior_5_amts else 0.0
                if avg_5d_amt < min_turnover_5d:
                    continue

                hfq_closes_20 = [_safe_float(hfq_dmap[d]["close"]) for d in dates_upto[-20:]]
                hfq_c = hfq_closes_20[-1]
                hfq_ma5 = sum(hfq_closes_20[-5:]) / 5.0
                hfq_ma10 = sum(hfq_closes_20[-10:]) / 10.0
                hfq_ma20 = sum(hfq_closes_20) / 20.0
                hfq_high10 = max(_safe_float(hfq_dmap[d]["close"]) for d in dates_upto[-11:-1])
                hfq_c5_ago = _safe_float(hfq_dmap[dates_upto[-6]]["close"])
                stock_5d_pct = ((hfq_c - hfq_c5_ago) / hfq_c5_ago * 100.0) if hfq_c5_ago > 0 else 0.0
                vol_ratio_5d = amt / avg_5d_amt if avg_5d_amt > 0 else 0.0

                score = compute_proxy_stock_score(
                    hfq_close=hfq_c,
                    hfq_ma5=hfq_ma5,
                    hfq_ma10=hfq_ma10,
                    hfq_ma20=hfq_ma20,
                    hfq_high10_close=hfq_high10,
                    vol_ratio_5d=vol_ratio_5d,
                    turnover_rate_pct=tr,
                    excess_5d_pct=stock_5d_pct - score_bench_5d_pct,
                )
                if score < min_stock_score:
                    continue

                _, lu = calc_limit_prices(raw_pc, code, is_st=False, trade_date=td, st_change_date=st_change_date)
                if lu > 0 and raw_close >= lu - 1e-6:
                    continue
                headroom = (lu - raw_close) / raw_pc if raw_pc > 0 else 0.0
                if headroom < 0.02 - 1e-9:
                    continue

                raw_ma5_equiv = convert_hfq_ma_to_raw(raw_close, hfq_c, hfq_ma5)
                lv = calc_trade_levels(
                    ref_price=raw_close,
                    prev_close=raw_pc,
                    code=code,
                    ma5=raw_ma5_equiv,
                    strategy_cfg=strategy_cfg,
                    trade_date=td,
                )
                day_cands.append(
                    (
                        -score,
                        -amt,
                        code,
                        [
                            code,
                            score,
                            raw_ma5_equiv,
                            lv["max_buy_price"],
                            lv["stop_loss"],
                            lv["take_profit"],
                        ],
                    )
                )
                if code not in first_needed_idx:
                    first_needed_idx[code] = sim_idx

        day_cands.sort(key=lambda x: (x[0], x[1], x[2]))
        daily_candidates_out.append([x[3] for x in day_cands])
        sim_idx += 1

    # 4. Collect bars (from first_needed_idx through end of sim_days) & dividends for every involved stock
    sim_date_to_idx = {d: i for i, d in enumerate(sim_days)}
    stocks_out: dict[str, str] = {}
    bars_out: dict[str, list[list[Any]]] = {}
    dividends_out: dict[str, list[list[Any]]] = {}

    for code in sorted(first_needed_idx.keys()):
        stocks_out[code] = str(dataset.stock_names.get(code) or code)
        raw_dmap = dataset.raw_bars.get(code) or {}
        hfq_dmap = dataset.hfq_bars.get(code) or {}
        hfq_all_dts = hfq_dates_by_code.get(code) or []

        # Maintain rolling pointer on hfq_all_dts for fast O(N) MA10 calculation
        hfq_ptr = 0
        c_bars: list[list[Any]] = []
        start_i = first_needed_idx[code]
        for idx in range(start_i, len(sim_days)):
            td = sim_days[idx]
            while hfq_ptr < len(hfq_all_dts) and hfq_all_dts[hfq_ptr] <= td:
                hfq_ptr += 1
            rb = raw_dmap.get(td)
            if rb is None:
                continue
            o = round_half_up(_safe_float(rb.get("open")), 2)
            h = round_half_up(_safe_float(rb.get("high")), 2)
            lo = round_half_up(_safe_float(rb.get("low")), 2)
            c = round_half_up(_safe_float(rb.get("close")), 2)
            pc = round_half_up(_safe_float(rb.get("preclose") or c), 2)
            is_trading = _safe_int(rb.get("tradestatus"), 1) == 1 and _safe_float(rb.get("volume")) > 0
            if "bar_flags_mask" in rb:
                flags = (BAR_FLAG_TRADABLE if is_trading else 0) | int(rb["bar_flags_mask"])
            else:
                is_st = bool(_safe_int(rb.get("isST"), 0))
                flags = (BAR_FLAG_TRADABLE if is_trading else 0) | (BAR_FLAG_LIMIT_ST_5PCT if is_st else 0)

            raw_ma10_equiv = 0.0
            if hfq_ptr >= 10 and td in hfq_dmap and c > 0:
                hfq_closes_10 = [_safe_float(hfq_dmap[x]["close"]) for x in hfq_all_dts[hfq_ptr - 10 : hfq_ptr]]
                hfq_c = hfq_closes_10[-1]
                hfq_ma10 = sum(hfq_closes_10) / 10.0
                raw_ma10_equiv = convert_hfq_ma_to_raw(c, hfq_c, hfq_ma10)

            c_bars.append([idx, o, h, lo, c, pc, raw_ma10_equiv, flags])
        if c_bars:
            bars_out[code] = c_bars

        c_divs: list[list[Any]] = []
        seen_div_days: set[int] = set()
        for ev in dataset.dividends.get(code) or []:
            ex_d = str(ev.get("ex_dividend_date") or "")[:10]
            if ex_d in sim_date_to_idx:
                d_idx = sim_date_to_idx[ex_d]
                if d_idx >= start_i and d_idx not in seen_div_days:
                    cash_ps = round_half_up(_safe_float(ev.get("cash_div_per_share")), 6)
                    stock_ps = round_half_up(_safe_float(ev.get("stock_div_per_share")), 6)
                    if cash_ps > 0 or stock_ps > 0:
                        seen_div_days.add(d_idx)
                        c_divs.append([d_idx, cash_ps, stock_ps])
        if c_divs:
            c_divs.sort(key=lambda x: x[0])
            dividends_out[code] = c_divs

    return {
        "schema_version": 1,
        "start_date": sim_days[0],
        "end_date": sim_days[-1],
        "score_benchmark": eff_score_bench_code,
        "max_hold_trading_days": int(eff_pack_max_hold),
        "strategy": {
            "sentiment_buy_min": sent_min,
            "sentiment_buy_max": sent_max,
            "min_stock_score": min_stock_score,
            "stop_loss_min_pct": float(strategy_cfg.get("stop_loss_min_pct", 0.03)),
            "stop_loss_max_pct": float(strategy_cfg.get("stop_loss_max_pct", 0.06)),
            "take_profit_mode": str(strategy_cfg.get("take_profit_mode", "trailing")),
            "take_profit_pct": float(strategy_cfg.get("take_profit_pct", 0.0)),
            "breakeven_trigger_pct": float(strategy_cfg.get("breakeven_trigger_pct", 0.06)),
            "breakeven_buffer_pct": float(strategy_cfg.get("breakeven_buffer_pct", 0.002)),
            "trailing_tier1_trigger_pct": float(strategy_cfg.get("trailing_tier1_trigger_pct", 0.10)),
            "trailing_tier1_drawdown_pct": float(strategy_cfg.get("trailing_tier1_drawdown_pct", 0.07)),
            "trailing_tier1_min_lock_pct": float(strategy_cfg.get("trailing_tier1_min_lock_pct", 0.02)),
            "trailing_tier2_trigger_pct": float(strategy_cfg.get("trailing_tier2_trigger_pct", 0.20)),
            "trailing_tier2_drawdown_pct": float(strategy_cfg.get("trailing_tier2_drawdown_pct", 0.06)),
            "ma10_exit_enabled": bool(strategy_cfg.get("ma10_exit_enabled", True)),
            "market_regime_deep_bear_ma_window": deep_bear_ma_window,
            "market_regime_deep_bear_attack_min_above": deep_bear_attack_min_above,
            "st_limit_change_date": st_change_date,
        },
        "days": sim_days,
        "sentiment": sentiments,
        "market_regime": market_regimes_out,
        "benchmarks": benchmarks_out,
        "stocks": stocks_out,
        "daily_candidates": daily_candidates_out,
        "bars": bars_out,
        "dividends": dividends_out,
    }


def run_pack_backtest_simulation(
    pack: Mapping[str, Any],
    *,
    start_date: str = "",
    end_date: str = "",
    initial_capital: float,
    benchmark_code: str = "000001",
    entry_mode: str = "close_t",
    exit_mode: str | None = None,
    drawdown_mode: str = "cooldown",
    max_positions: int | None = None,
    account_cfg: Mapping[str, Any] | None = None,
    settings_cfg: Mapping[str, Any] | None = None,
    max_hold_trading_days: int | None = None,
) -> dict[str, Any]:
    """Sole Python portfolio matching & risk-control kernel operating directly on a unified pack.

    Strictly two-phase causal per trading day:
      Phase A (09:30 Open): T+1 unlock & hold_days -> corporate actions -> open exits -> open_t1 buys -> clear pending_t1_buys
      Phase B (Intraday & Close): intraday/close exits -> close_t buys (or open_t1 pre-commit queue) -> EOD trailing ratchet -> EOD NAV & cooldown state machine
    """
    if entry_mode not in ("close_t", "open_t1"):
        raise ValueError(f"Unsupported entry_mode: {entry_mode}")
    eff_exit_mode = entry_mode if exit_mode is None else str(exit_mode)
    if eff_exit_mode not in ("close_t", "open_t1"):
        raise ValueError(f"Unsupported exit_mode: {eff_exit_mode}")
    if drawdown_mode not in ("cooldown", "lock", "off"):
        raise ValueError(f"Unsupported drawdown_mode: {drawdown_mode}")
    if initial_capital <= 0:
        raise ValueError("initial_capital 必须大于 0")

    pack_max_hold = int(pack.get("max_hold_trading_days", 0))
    eff_max_hold = pack_max_hold if max_hold_trading_days is None else int(max_hold_trading_days)
    if eff_max_hold < 0:
        raise ValueError(f"max_hold_trading_days ({eff_max_hold}) 不能为负数")
    if pack_max_hold > 0 and (eff_max_hold == 0 or eff_max_hold > pack_max_hold):
        raise ValueError(f"max_hold_trading_days ({eff_max_hold}) 必须在 [1, {pack_max_hold}] 范围内")

    days: list[str] = list(pack.get("days") or [])
    if not days:
        raise ValueError("回测数据包无交易日")

    eff_start = start_date.strip() if start_date else days[0]
    eff_end = end_date.strip() if end_date else days[-1]
    sim_indices = [i for i, d in enumerate(days) if eff_start <= d <= eff_end]
    if not sim_indices:
        raise ValueError(f"回测区间 [{eff_start}, {eff_end}] 内无交易日")

    cfg = build_effective_account_cfg(account_cfg, max_positions=max_positions)
    settings = settings_cfg if settings_cfg is not None else load_settings()
    pack_strategy = dict(pack.get("strategy") or {})
    strategy_cfg = dict(settings.get("strategy") or {})
    for k in (
        "stop_loss_min_pct",
        "stop_loss_max_pct",
        "take_profit_mode",
        "take_profit_pct",
        "breakeven_trigger_pct",
        "breakeven_buffer_pct",
        "trailing_tier1_trigger_pct",
        "trailing_tier1_drawdown_pct",
        "trailing_tier1_min_lock_pct",
        "trailing_tier2_trigger_pct",
        "trailing_tier2_drawdown_pct",
        "ma10_exit_enabled",
    ):
        if k in pack_strategy:
            strategy_cfg[k] = pack_strategy[k]

    fees_cfg = cfg["fees"]
    rules_cfg = cfg.get("rules") or {}
    risk_cfg = cfg.get("risk") or {}
    slip = float(fees_cfg.get("slippage_one_way_pct", 0.0010))
    f_max = float(fees_cfg["max_roundtrip_fee_pct"])
    max_positions_eff = int(cfg.get("max_positions", 2))
    lot_size = int(cfg.get("lot_size", 100))
    max_dd_pct = float(risk_cfg.get("max_drawdown_pause_pct", 0.15))
    cooldown_days = int(risk_cfg.get("cooldown_trading_days", 10))
    resume_min_sent = float(risk_cfg.get("resume_min_sentiment", 50.0))
    resume_req_attack = bool(risk_cfg.get("resume_require_attack_regime", True))
    ma10_exit_enabled = bool(strategy_cfg.get("ma10_exit_enabled", True))
    st_change_date = str(pack_strategy.get("st_limit_change_date") or rules_cfg.get("st_limit_change_date") or "2026-07-06")
    enforce_price_limits = bool(rules_cfg.get("enforce_price_limits", True))
    a_min = calc_min_economic_amount(fees_cfg)

    sentiments: list[float] = list(pack.get("sentiment") or [])
    benchmarks: Mapping[str, list[float]] = pack.get("benchmarks") or {}
    raw_regimes = pack.get("market_regime")
    if isinstance(raw_regimes, list) and len(raw_regimes) == len(days):
        regime_codes = [int(x) for x in raw_regimes]
    else:
        regime_codes = _compute_fallback_pack_regimes(len(days), benchmarks)
    stocks_map: Mapping[str, str] = pack.get("stocks") or {}
    daily_candidates_all: list[list[list[Any]]] = list(pack.get("daily_candidates") or [])

    # Pre-index bars & dividends by (code, day_idx) for O(1) lookup
    bars_idx: dict[str, dict[int, list[Any]]] = {}
    for code, blist in (pack.get("bars") or {}).items():
        bars_idx[str(code)] = {int(b[0]): b for b in blist}

    divs_idx: dict[str, dict[int, list[Any]]] = {}
    for code, dlist in (pack.get("dividends") or {}).items():
        divs_idx[str(code)] = {int(dv[0]): dv for dv in dlist}

    state: dict[str, Any] = {
        "cash": round_half_up(initial_capital, 2),
        "total_shares_units": round_half_up(initial_capital, 2),
        "unit_nav_exact": 1.0,
        "peak_unit_nav_exact": 1.0,
        "all_time_peak_unit_nav_exact": 1.0,
        "current_drawdown_ratio": 0.0,
        "buy_paused": False,
        "pause_trading_days": 0,
        "pause_events_count": 0,
        "resume_events_count": 0,
        "positions": [],
    }
    pending_t1_buys: list[dict[str, Any]] = []
    pending_t1_regime = "bear"
    trades: list[dict[str, Any]] = []
    nav_curve: list[dict[str, Any]] = []
    daily_signals: dict[str, list[str]] = {}
    pending_review_events: list[dict[str, Any]] = []
    total_fees_paid = 0.0
    open_limit_blocked_count = 0

    # Benchmark bases anchored at first valid close > 0 within [startIdx, endIdx] (both curves start cleanly at 1.0000)
    bench_bases: dict[str, float] = {bc: 0.0 for bc in BENCHMARK_CODES}

    def _stock_name(c: str) -> str:
        return str(stocks_map.get(c) or c)

    def _record_sell(pos: dict[str, Any], td: str, raw_sell_px: float, ld: float, lu: float, trigger_src: str, sell_reason: str) -> None:
        nonlocal total_fees_paid
        code = pos["code"]
        sellable = int(pos["sellable_shares"])
        exec_px = max(round_half_up(raw_sell_px * (1.0 - slip), 2), ld) if ld > 0 else round_half_up(raw_sell_px * (1.0 - slip), 2)
        if lu > 0:
            exec_px = min(exec_px, lu)
        gross = round_half_up(sellable * exec_px, 2)
        f = calc_sell_fee(gross, fees_cfg)
        net_amt = round_half_up(gross - f["total"], 2)
        cost_price = round_half_up(float(pos["avg_cost"]), 4)
        pnl = round_half_up(net_amt - pos["avg_cost"] * sellable, 2)
        entry_cost_total = float(pos.get("entry_cost_total") or round_half_up(cost_price * sellable, 2))
        ret_pct = round_half_up((pnl / entry_cost_total) * 100.0, 2) if entry_cost_total > 0 else 0.0
        state["cash"] = round_half_up(state["cash"] + net_amt, 2)
        total_fees_paid = round_half_up(total_fees_paid + f["total"], 2)
        trades.append(
            {
                "trade_id": f"{td}:SELL:{code}",
                "trade_date": td,
                "side": "SELL",
                "code": code,
                "name": _stock_name(code),
                "shares": sellable,
                "exec_price": exec_px,
                "buy_date": str(pos["buy_date"]),
                "buy_price": round_half_up(float(pos.get("entry_price") or cost_price), 2),
                "cost_price": cost_price,
                "gross_amount": gross,
                "fee_total": f["total"],
                "net_amount": net_amt,
                "realized_pnl": pnl,
                "return_pct": ret_pct,
                "hold_trading_days": int(pos.get("hold_days", 0)),
                "had_corporate_action": bool(pos.get("had_corporate_action", False)),
                "cash_div_received": round_half_up(float(pos.get("cash_div_received", 0.0)), 2),
                "trigger_source": trigger_src,
                "reason": sell_reason,
            }
        )

    for day_idx in sim_indices:
        td = days[day_idx]
        sentiment_score = float(sentiments[day_idx]) if day_idx < len(sentiments) else 50.0
        regime_code_today = regime_codes[day_idx] if day_idx < len(regime_codes) else 2
        regime_today = _regime_code_to_str(regime_code_today)

        # Anchor benchmarks on first valid close > 0
        for bc in BENCHMARK_CODES:
            b_arr = benchmarks.get(bc) or []
            b_cl = float(b_arr[day_idx]) if day_idx < len(b_arr) else 0.0
            if bench_bases[bc] <= 0 and b_cl > 0:
                bench_bases[bc] = b_cl

        # =====================================================================
        # PHASE A (09:30 OPEN): Unlock -> Corporate Actions -> Open Exits -> open_t1 Buys -> Clear Queue
        # =====================================================================
        # A1. T+1 unlock & hold_days increment (strictly before suspension check)
        for pos in state["positions"]:
            if pos["buy_date"] < td:
                pos["sellable_shares"] = int(pos["shares"])
                pos["hold_days"] = int(pos.get("hold_days", 0)) + 1

        # A2. Corporate actions on ALL holdings (including suspended days with explicit dividend event)
        for pos in state["positions"]:
            code = pos["code"]
            if pos.get("last_ex_div_date") == td:
                continue
            bar = (bars_idx.get(code) or {}).get(day_idx)
            if bar is None:
                raise ValueError(f"回测数据包缺失持仓股行情: {code} @ {td}")
            pc = float(bar[5])
            dv = (divs_idx.get(code) or {}).get(day_idx)
            div_ev = {"cash_div_per_share": float(dv[1]), "stock_div_per_share": float(dv[2])} if dv is not None else None
            adj = compute_corporate_action_adjustment(
                shares=int(pos["shares"]),
                avg_cost=float(pos["avg_cost"]),
                last_close=float(pos["last_close"]),
                prev_close=pc,
                stop_loss=float(pos["stop_loss"]),
                take_profit=float(pos["take_profit"]),
                peak_price=float(pos.get("peak_price") or 0.0),
                div_event=div_ev,
            )
            if adj is not None:
                state["cash"] = round_half_up(state["cash"] + adj["cash_div_total"], 2)
                pos["shares"] = adj["new_shares"]
                if pos["buy_date"] < td:
                    pos["sellable_shares"] = adj["new_shares"]
                pos["avg_cost"] = adj["new_avg_cost"]
                pos["stop_loss"] = adj["new_stop_loss"]
                pos["take_profit"] = adj["new_take_profit"]
                if adj["new_peak_price"] > 0:
                    pos["peak_price"] = adj["new_peak_price"]
                pos["last_close"] = adj["new_last_close"]
                pos["last_ex_div_date"] = td
                pos["had_corporate_action"] = True
                pos["cash_div_received"] = round_half_up(
                    float(pos.get("cash_div_received", 0.0)) + float(adj["cash_div_total"]), 2
                )
                reason_txt = (
                    "除权缺口兜底调整"
                    if adj["is_gap_fallback"]
                    else f"除权调整 派{adj['cash_per_share']:.4f}元/股 送转{adj['stock_per_share']:.4f}股/股"
                )
                trades.append(
                    {
                        "trade_id": f"{td}:DIVIDEND:{code}",
                        "trade_date": td,
                        "side": "DIVIDEND",
                        "code": code,
                        "name": _stock_name(code),
                        "shares": adj["delta_shares"],
                        "exec_price": adj["new_last_close"],
                        "gross_amount": adj["cash_div_total"],
                        "fee_total": 0.0,
                        "net_amount": adj["cash_div_total"],
                        "realized_pnl": 0.0,
                        "trigger_source": "dividend",
                        "reason": reason_txt,
                    }
                )

        # A3. Open-only exits (rollover_sell / gap stop_loss / gap take_profit)
        after_open_positions: list[dict[str, Any]] = []
        for pos in state["positions"]:
            code = pos["code"]
            bar = (bars_idx.get(code) or {}).get(day_idx)
            if bar is None:
                raise ValueError(f"回测数据包缺失持仓股行情: {code} @ {td}")
            flags = int(bar[7])
            if not (flags & BAR_FLAG_TRADABLE):
                after_open_positions.append(pos)
                continue
            if bool(flags & BAR_FLAG_LIMIT_UNKNOWN):
                pos["pending_review"] = True
                pending_review_events.append(
                    {"trade_date": td, "code": code, "phase": "open", "reason": "涨跌停规则证据不足(LIMIT_UNKNOWN)，暂停退出判定待复核"}
                )
                after_open_positions.append(pos)
                continue
            pos["pending_review"] = False

            open_p = float(bar[1])
            pc = float(bar[5]) or float(pos["last_close"])
            # Strictly bit 1 (BAR_FLAG_LIMIT_ST_5PCT) ONLY; NEVER apply 5% ST limit to RISK_UNKNOWN!
            is_st_pos = bool(flags & BAR_FLAG_LIMIT_ST_5PCT)
            ld, lu = (
                calc_limit_prices(pc, code, is_st=is_st_pos, trade_date=td, st_change_date=st_change_date)
                if enforce_price_limits
                else (0.0, 0.0)
            )
            # Strictly 09:30 open-only limit-down check (NEVER peek at afternoon high_p!)
            open_ld = ld > 0 and open_p <= ld + 1e-6

            sellable = int(pos["sellable_shares"])
            sold_at_open = False
            if sellable > 0:
                if open_ld:
                    if pos.get("pending_sell_rollover") or (pos["stop_loss"] > 0 and open_p <= pos["stop_loss"]):
                        pos["pending_sell_rollover"] = True
                        pos["rollover_reason"] = pos.get("rollover_reason") or "开盘封跌停卖不出顺延"
                        open_limit_blocked_count += 1
                elif pos.get("pending_sell_rollover"):
                    _record_sell(pos, td, open_p, ld, lu, "rollover_sell", pos.get("rollover_reason") or "跌停顺延开盘卖出")
                    sold_at_open = True
                elif pos["stop_loss"] > 0 and open_p <= pos["stop_loss"]:
                    trig_src, stop_why = classify_stop_exit(str(pos.get("trailing_stage") or "initial"), is_gap_open=True)
                    _record_sell(pos, td, open_p, ld, lu, trig_src, stop_why)
                    sold_at_open = True
                elif pos["take_profit"] > 0 and open_p >= pos["take_profit"]:
                    _record_sell(pos, td, open_p, ld, lu, "take_profit", "高开止盈")
                    sold_at_open = True

            if not sold_at_open:
                after_open_positions.append(pos)
        state["positions"] = after_open_positions

        # A4. Execute pre-committed open_t1 buys strictly using 09:30 open price (NO afternoon low_p peek, NO open re-sizing!)
        if entry_mode == "open_t1" and pending_t1_buys and not state["buy_paused"]:
            open_mv = 0.0
            for p in state["positions"]:
                pb = (bars_idx.get(p["code"]) or {}).get(day_idx)
                p_val = float(pb[1]) if (pb is not None and (int(pb[7]) & 1) and float(pb[1]) > 0) else float(p["last_close"])
                open_mv += int(p["shares"]) * p_val
            cur_eq_open = round_half_up(state["cash"] + open_mv, 2)
            open_nav_exact = cur_eq_open / state["total_shares_units"]
            eff_open_peak = max(state["peak_unit_nav_exact"], open_nav_exact)
            open_cycle_dd = max(0.0, (eff_open_peak - open_nav_exact) / eff_open_peak) if eff_open_peak > 0 else 0.0
            reg_open = resolve_effective_max_positions(
                base_max_positions=max_positions_eff,
                regime=pending_t1_regime,
                live_cycle_dd=open_cycle_dd,
                buy_paused=bool(state["buy_paused"]),
                drawdown_mode=drawdown_mode,
                risk_cfg=risk_cfg,
            )
            eff_max_open = int(reg_open["effective_max_positions"])

            for order in pending_t1_buys:
                if len(state["positions"]) >= eff_max_open:
                    break
                code = str(order["code"])
                if any(p["code"] == code for p in state["positions"]):
                    continue
                bar = (bars_idx.get(code) or {}).get(day_idx)
                if bar is None:
                    continue
                flags = int(bar[7])
                if not (flags & BAR_FLAG_TRADABLE) or bool(flags & (BAR_FLAG_LIMIT_ST_5PCT | BAR_FLAG_BUY_RISK_WARNING | BAR_FLAG_BUY_RISK_UNKNOWN)):
                    continue  # Suspended, ST, or RISK_UNKNOWN on Day T+1 -> block new buy!

                open_p = float(bar[1])
                close_p = float(bar[4])
                pc = float(bar[5]) or open_p
                ld, lu = (
                    calc_limit_prices(pc, code, is_st=False, trade_date=td, st_change_date=st_change_date)
                    if enforce_price_limits
                    else (0.0, 0.0)
                )
                # Strictly 09:30 open-only limit-up check (NEVER peek at afternoon low_p!)
                if lu > 0 and open_p >= lu - 1e-6:
                    open_limit_blocked_count += 1
                    continue

                # Ex-dividend coordinate conversion on Day T+1 (100% known BEFORE 09:15 open!)
                sig_close = float(order["signal_close"])
                dv = (divs_idx.get(code) or {}).get(day_idx)
                has_div = dv is not None and (float(dv[1]) > 0 or float(dv[2]) > 0)
                has_gap = sig_close > 0 and pc > 0 and (sig_close - pc) > 0.005 and (0.05 <= pc / sig_close < 1.0)
                if has_div or has_gap:
                    stock_ps = float(dv[2]) if has_div else 0.0
                    ex_factor = (pc / sig_close) if (pc > 0 and sig_close > 0) else ((1.0 / (1.0 + stock_ps)) if (1.0 + stock_ps) > 0 else 1.0)
                    adj_sig_close = round_half_up(sig_close * ex_factor, 2)
                    adj_max_buy = round_half_up(float(order["max_buy_price"]) * ex_factor, 2)
                    adj_ma5 = round_half_up(float(order["raw_ma5_equiv"]) * ex_factor, 4)
                    adj_stop = round_half_up(float(order.get("stop_loss") or 0.0) * ex_factor, 2)
                    adj_limit_ceil = round_half_up(float(order.get("limit_ceiling_px") or 0.0) * ex_factor, 2)
                else:
                    adj_sig_close = sig_close
                    adj_max_buy = float(order["max_buy_price"])
                    adj_ma5 = float(order["raw_ma5_equiv"])
                    adj_stop = float(order.get("stop_loss") or 0.0)
                    adj_limit_ceil = float(order.get("limit_ceiling_px") or 0.0)

                exec_px = min(round_half_up(open_p * (1.0 + slip), 2), lu) if lu > 0 else round_half_up(open_p * (1.0 + slip), 2)
                if adj_max_buy > 0 and exec_px > adj_max_buy + 1e-6:
                    continue

                # Pre-committed sizing strictly from Day-T equity & pre-09:15 ex-div limit ceiling (NEVER uses open_p!)
                slots_left_open = eff_max_open - len(state["positions"])
                cur_exp_open = round_half_up(
                    sum(
                        int(p["shares"]) * float(p.get("entry_price") if p["buy_date"] == td else p["last_close"])
                        for p in state["positions"]
                    ),
                    2,
                )
                sizing_open = calc_single_order_size(
                    adj_sig_close if adj_sig_close > 0 else sig_close,
                    remaining_cash=state["cash"],
                    remaining_slots=slots_left_open,
                    total_equity=float(order.get("signal_equity") or cur_eq_open),
                    account_cfg=cfg,
                    max_single_position_pct=min(
                        float(reg_open["max_single_position_pct"]),
                        float(order.get("max_single_position_pct") or reg_open["max_single_position_pct"]),
                    ),
                    max_total_exposure_pct=min(
                        float(reg_open["max_total_exposure_pct"]),
                        float(order.get("max_total_exposure_pct") or reg_open["max_total_exposure_pct"]),
                    ),
                    current_exposure_value=cur_exp_open,
                    stop_loss_price=adj_stop,
                    max_buy_price=adj_max_buy,
                    limit_ceiling_price=adj_limit_ceil,
                )
                if not sizing_open["eligible"]:
                    continue

                shares = int(sizing_open["shares"])
                if shares < lot_size:
                    continue
                gross = round_half_up(shares * exec_px, 2)
                f = calc_buy_fee(gross, fees_cfg)
                net_amt = round_half_up(gross + f["total"], 2)
                if net_amt > state["cash"] + 1e-9:
                    continue
                if roundtrip_fee_pct(gross, fees_cfg) > f_max + 1e-12 and cur_eq_open >= a_min:
                    continue

                state["cash"] = round_half_up(state["cash"] - net_amt, 2)
                total_fees_paid = round_half_up(total_fees_paid + f["total"], 2)
                lv = calc_trade_levels(
                    ref_price=exec_px,
                    prev_close=pc,
                    code=code,
                    ma5=adj_ma5,
                    strategy_cfg=strategy_cfg,
                    trade_date=td,
                )
                pos_stop_loss = lv["stop_loss"]
                if str(risk_cfg.get("sizing_mode") or "") == "risk_budget" and adj_stop > 0 and adj_stop < exec_px:
                    pos_stop_loss = max(pos_stop_loss, adj_stop)
                state["positions"].append(
                    {
                        "code": code,
                        "shares": shares,
                        "sellable_shares": 0,
                        "avg_cost": round_half_up(net_amt / shares, 4),
                        "entry_price": exec_px,
                        "entry_cost_total": net_amt,
                        "had_corporate_action": False,
                        "cash_div_received": 0.0,
                        "buy_date": td,
                        "hold_days": 0,
                        "last_close": round_half_up(close_p, 2),
                        "peak_price": round_half_up(exec_px, 2),
                        "trailing_stage": "initial",
                        "entry_is_open_t1_today": True,
                        "stop_loss": pos_stop_loss,
                        "take_profit": lv["take_profit"],
                        "pending_sell_rollover": False,
                        "rollover_reason": "",
                        "last_ex_div_date": "",
                    }
                )
                trades.append(
                    {
                        "trade_id": f"{td}:BUY:{code}",
                        "trade_date": td,
                        "side": "BUY",
                        "code": code,
                        "name": _stock_name(code),
                        "shares": shares,
                        "exec_price": exec_px,
                        "gross_amount": gross,
                        "fee_total": f["total"],
                        "net_amount": net_amt,
                        "realized_pnl": 0.0,
                        "trigger_source": "open_t1",
                        "reason": f"代理分{float(order['score']):.1f} 次日开盘",
                    }
                )
                if bool(sizing_open["consolidated"]) or (cur_eq_open >= a_min and state["cash"] < a_min):
                    break

        # A5. Unconditionally clear pending_t1_buys at end of Opening Phase (even when buy_paused!)
        pending_t1_buys = []
        pending_t1_regime = "bear"

        # =====================================================================
        # PHASE B (INTRADAY & CLOSE): Intraday/Close Exits -> close_t Buys / open_t1 Queue -> EOD Trailing & NAV
        # =====================================================================
        # B1. Intraday & close exits on sellable holdings (bought BEFORE today) + update last_close
        remaining_positions: list[dict[str, Any]] = []
        eod_high_close_by_code: dict[str, tuple[float, float]] = {}
        for pos in state["positions"]:
            code = pos["code"]
            bar = (bars_idx.get(code) or {}).get(day_idx)
            if bar is None:
                raise ValueError(f"回测数据包缺失持仓股行情: {code} @ {td}")
            flags = int(bar[7])
            if not (flags & BAR_FLAG_TRADABLE):
                remaining_positions.append(pos)
                continue
            if bool(flags & BAR_FLAG_LIMIT_UNKNOWN):
                pos["pending_review"] = True
                pos["last_close"] = round_half_up(float(bar[4]), 2)
                remaining_positions.append(pos)
                continue
            pos["pending_review"] = False

            high_p = float(bar[2])
            low_p = float(bar[3])
            close_p = float(bar[4])
            pc = float(bar[5]) or float(pos["last_close"])
            raw_ma10_equiv = float(bar[6])
            is_st_pos = bool(flags & BAR_FLAG_LIMIT_ST_5PCT)
            ld, lu = (
                calc_limit_prices(pc, code, is_st=is_st_pos, trade_date=td, st_change_date=st_change_date)
                if enforce_price_limits
                else (0.0, 0.0)
            )
            one_word_ld = ld > 0 and high_p <= ld + 1e-6
            closed_ld = ld > 0 and close_p <= ld + 1e-6

            sellable = int(pos["sellable_shares"])
            raw_sell_px: float | None = None
            sell_reason = ""
            trigger_src = ""

            if sellable > 0:
                if one_word_ld:
                    hit_ma10 = ma10_exit_enabled and raw_ma10_equiv > 0 and close_p < raw_ma10_equiv
                    hit_hold = eff_max_hold > 0 and int(pos.get("hold_days", 0)) >= eff_max_hold
                    if hit_ma10 or hit_hold:
                        pos["pending_sell_rollover"] = True
                        if not pos.get("rollover_reason"):
                            why = "收盘跌破10日线" if hit_ma10 else f"持仓满{eff_max_hold}交易日"
                            pos["rollover_reason"] = f"{why} 一字跌停顺延"
                elif pos["stop_loss"] > 0 and low_p <= pos["stop_loss"]:
                    raw_sell_px = pos["stop_loss"]
                    trigger_src, sell_reason = classify_stop_exit(str(pos.get("trailing_stage") or "initial"), is_gap_open=False)
                elif pos["take_profit"] > 0 and high_p >= pos["take_profit"]:
                    raw_sell_px = pos["take_profit"]
                    trigger_src = "take_profit"
                    sell_reason = "盘中达到止盈"
                else:
                    hit_ma10 = ma10_exit_enabled and raw_ma10_equiv > 0 and close_p < raw_ma10_equiv
                    hit_hold = eff_max_hold > 0 and int(pos.get("hold_days", 0)) >= eff_max_hold
                    if hit_ma10 or hit_hold:
                        why = "收盘跌破10日线" if hit_ma10 else f"持仓满{eff_max_hold}交易日"
                        if eff_exit_mode == "open_t1":
                            pos["pending_sell_rollover"] = True
                            pos["rollover_reason"] = f"{why}，次日开盘卖出"
                        elif closed_ld:
                            pos["pending_sell_rollover"] = True
                            pos["rollover_reason"] = f"{why} 收盘封跌停顺延"
                        else:
                            raw_sell_px = close_p
                            trigger_src = "close_exit"
                            sell_reason = why

            if raw_sell_px is not None:
                _record_sell(pos, td, raw_sell_px, ld, lu, trigger_src, sell_reason)
            else:
                pos["last_close"] = round_half_up(close_p, 2)
                eod_high_close_by_code[code] = (high_p, close_p)
                remaining_positions.append(pos)

        state["positions"] = remaining_positions

        # B2. Day-T close_t buys OR open_t1 queueing using live post-exit cycle_dd & Day-T market_regime
        cur_mv = sum(int(p["shares"]) * float(p["last_close"]) for p in state["positions"])
        cur_eq = round_half_up(state["cash"] + cur_mv, 2)
        b2_nav_exact = cur_eq / state["total_shares_units"]
        eff_b2_peak = max(state["peak_unit_nav_exact"], b2_nav_exact)
        b2_cycle_dd = max(0.0, (eff_b2_peak - b2_nav_exact) / eff_b2_peak) if eff_b2_peak > 0 else 0.0
        reg_b2 = resolve_effective_max_positions(
            base_max_positions=max_positions_eff,
            regime=regime_today,
            live_cycle_dd=b2_cycle_dd,
            buy_paused=bool(state["buy_paused"]),
            drawdown_mode=drawdown_mode,
            risk_cfg=risk_cfg,
        )
        eff_max_b2 = int(reg_b2["effective_max_positions"])
        slots_left = max(eff_max_b2 - len(state["positions"]), 0)
        held_codes = {p["code"] for p in state["positions"]}

        raw_day_cands = daily_candidates_all[day_idx] if day_idx < len(daily_candidates_all) else []
        non_held_cands = [c for c in raw_day_cands if str(c[0]) not in held_codes]

        if not state["buy_paused"] and eff_max_b2 > 0 and slots_left > 0:
            daily_signals[td] = [str(c[0]) for c in non_held_cands[:5]]
        else:
            daily_signals[td] = []

        if not state["buy_paused"] and eff_max_b2 > 0 and slots_left > 0 and non_held_cands:
            if entry_mode == "close_t":
                rem_cash = state["cash"]
                rem_slots = slots_left
                cur_exp_running = cur_mv
                for c_row in non_held_cands:
                    if rem_slots <= 0:
                        break
                    code = str(c_row[0])
                    score = float(c_row[1])
                    stop_loss_v = float(c_row[4])
                    take_profit_v = float(c_row[5])
                    bar = (bars_idx.get(code) or {}).get(day_idx)
                    if bar is None:
                        raise ValueError(f"回测数据包缺失候选股行情: {code} @ {td}")
                    raw_close = float(bar[4])
                    raw_pc = float(bar[5]) or raw_close
                    _, lu = (
                        calc_limit_prices(raw_pc, code, is_st=False, trade_date=td, st_change_date=st_change_date)
                        if enforce_price_limits
                        else (0.0, 0.0)
                    )

                    sizing = calc_single_order_size(
                        raw_close,
                        remaining_cash=rem_cash,
                        remaining_slots=rem_slots,
                        total_equity=cur_eq,
                        account_cfg=cfg,
                        max_single_position_pct=reg_b2["max_single_position_pct"],
                        max_total_exposure_pct=reg_b2["max_total_exposure_pct"],
                        current_exposure_value=cur_exp_running,
                        stop_loss_price=stop_loss_v,
                    )
                    if not sizing["eligible"]:
                        continue
                    exec_px = min(round_half_up(raw_close * (1.0 + slip), 2), lu) if lu > 0 else round_half_up(raw_close * (1.0 + slip), 2)
                    shares = int(sizing["shares"])
                    gross = round_half_up(shares * exec_px, 2)
                    f = calc_buy_fee(gross, fees_cfg)
                    net_amt = round_half_up(gross + f["total"], 2)
                    if net_amt > state["cash"] + 1e-9:
                        continue
                    if roundtrip_fee_pct(gross, fees_cfg) > f_max + 1e-12 and cur_eq >= a_min:
                        continue

                    state["cash"] = round_half_up(state["cash"] - net_amt, 2)
                    rem_cash = state["cash"]
                    cur_exp_running = round_half_up(cur_exp_running + gross, 2)
                    rem_slots -= 1
                    total_fees_paid = round_half_up(total_fees_paid + f["total"], 2)
                    state["positions"].append(
                        {
                            "code": code,
                            "shares": shares,
                            "sellable_shares": 0,
                            "avg_cost": round_half_up(net_amt / shares, 4),
                            "entry_price": exec_px,
                            "entry_cost_total": net_amt,
                            "had_corporate_action": False,
                            "cash_div_received": 0.0,
                            "buy_date": td,
                            "hold_days": 0,
                            "last_close": round_half_up(raw_close, 2),
                            "peak_price": round_half_up(max(exec_px, raw_close), 2),
                            "trailing_stage": "initial",
                            "entry_is_open_t1_today": False,
                            "stop_loss": stop_loss_v,
                            "take_profit": take_profit_v,
                            "pending_sell_rollover": False,
                            "rollover_reason": "",
                            "last_ex_div_date": "",
                        }
                    )
                    trades.append(
                        {
                            "trade_id": f"{td}:BUY:{code}",
                            "trade_date": td,
                            "side": "BUY",
                            "code": code,
                            "name": _stock_name(code),
                            "shares": shares,
                            "exec_price": exec_px,
                            "gross_amount": gross,
                            "fee_total": f["total"],
                            "net_amount": net_amt,
                            "realized_pnl": 0.0,
                            "trigger_source": "close_t",
                            "reason": f"代理分{round_half_up(score, 1):.1f} 情绪{int(round_half_up(sentiment_score, 0))}",
                        }
                    )
                    if sizing["consolidated"] or (cur_eq >= a_min and rem_cash < a_min):
                        break
            else:
                # Queue ALL non-held candidates with Day-T pre-commit parameters (Phase A4 sizes strictly from Day-T limit ceiling & equity, zero open_p lookahead!)
                queued: list[dict[str, Any]] = []
                for c_row in non_held_cands:
                    code = str(c_row[0])
                    bar = (bars_idx.get(code) or {}).get(day_idx)
                    if bar is None:
                        continue
                    raw_close = float(bar[4])
                    max_buy_v = float(c_row[3])
                    stop_loss_v = float(c_row[4])
                    p_buf_close = round_half_up(raw_close * (1.0 + slip), 2)
                    limit_ceiling_px = round_half_up(max(p_buf_close, max_buy_v), 2) if max_buy_v > 0 else p_buf_close
                    queued.append(
                        {
                            "code": code,
                            "score": float(c_row[1]),
                            "raw_ma5_equiv": float(c_row[2]),
                            "max_buy_price": max_buy_v,
                            "stop_loss": stop_loss_v,
                            "take_profit": float(c_row[5]),
                            "signal_close": raw_close,
                            "signal_equity": cur_eq,
                            "max_single_position_pct": float(reg_b2["max_single_position_pct"]),
                            "max_total_exposure_pct": float(reg_b2["max_total_exposure_pct"]),
                            "limit_ceiling_px": limit_ceiling_px,
                        }
                    )
                pending_t1_buys = queued
                pending_t1_regime = regime_today

        # B2.5 Strictly causal EOD trailing stop ratchet (for next trading day!)
        for pos in state["positions"]:
            if (pos["buy_date"] < td or pos.get("entry_is_open_t1_today")) and pos["code"] in eod_high_close_by_code:
                hi_p, cl_p = eod_high_close_by_code[pos["code"]]
                pos["peak_price"] = round_half_up(max(float(pos["peak_price"]), hi_p, cl_p), 2)
            pos["entry_is_open_t1_today"] = False
            tr = update_trailing_stop(
                avg_cost=float(pos["avg_cost"]),
                peak_price=float(pos["peak_price"]),
                current_stop_loss=float(pos["stop_loss"]),
                current_stage=str(pos.get("trailing_stage") or "initial"),
                strategy_cfg=strategy_cfg,
            )
            pos["stop_loss"] = tr["stop_loss"]
            pos["trailing_stage"] = tr["trailing_stage"]

        # B3. EOD mark-to-market, immutable global peak drawdown, cooldown restart & 5-benchmark NAVs
        was_paused = bool(state["buy_paused"])
        eod_mv = round_half_up(sum(int(p["shares"]) * float(p["last_close"]) for p in state["positions"]), 2)
        eod_eq = round_half_up(state["cash"] + eod_mv, 2)
        unit_nav_exact = eod_eq / state["total_shares_units"]
        peak_nav_exact = max(state["peak_unit_nav_exact"], unit_nav_exact)
        cycle_dd_ratio = max(0.0, (peak_nav_exact - unit_nav_exact) / peak_nav_exact) if peak_nav_exact > 0 else 0.0
        all_time_peak_exact = max(state["all_time_peak_unit_nav_exact"], peak_nav_exact, unit_nav_exact)
        global_dd_ratio = max(0.0, (all_time_peak_exact - unit_nav_exact) / all_time_peak_exact) if all_time_peak_exact > 0 else 0.0

        state["unit_nav_exact"] = unit_nav_exact
        state["peak_unit_nav_exact"] = peak_nav_exact
        state["all_time_peak_unit_nav_exact"] = all_time_peak_exact
        state["current_drawdown_ratio"] = cycle_dd_ratio

        if drawdown_mode != "off":
            if not was_paused:
                if cycle_dd_ratio > max_dd_pct:
                    state["buy_paused"] = True
                    state["pause_trading_days"] = 0
                    state["pause_events_count"] += 1
                    trades.append(
                        {
                            "trade_id": f"{td}:RISK_PAUSE",
                            "trade_date": td,
                            "side": "RISK_PAUSE",
                            "code": "RISK",
                            "name": "回撤熔断",
                            "shares": 0,
                            "exec_price": round_half_up(unit_nav_exact, 4),
                            "gross_amount": 0.0,
                            "fee_total": 0.0,
                            "net_amount": 0.0,
                            "realized_pnl": 0.0,
                            "trigger_source": "risk_pause",
                            "reason": f"本轮回撤{round_half_up(cycle_dd_ratio * 100.0, 2):.2f}%超15%触发熔断",
                        }
                    )
            else:
                state["pause_trading_days"] += 1
                if drawdown_mode == "cooldown":
                    regime_ok = (not resume_req_attack) or (regime_today == "attack")
                    sent_ok = sentiment_score >= resume_min_sent
                    if state["pause_trading_days"] >= cooldown_days and regime_ok and sent_ok:
                        state["buy_paused"] = False
                        state["pause_trading_days"] = 0
                        state["peak_unit_nav_exact"] = unit_nav_exact
                        state["current_drawdown_ratio"] = 0.0
                        state["resume_events_count"] += 1
                        trades.append(
                            {
                                "trade_id": f"{td}:RISK_RESUME",
                                "trade_date": td,
                                "side": "RISK_RESUME",
                                "code": "RISK",
                                "name": "冷静期重启",
                                "shares": 0,
                                "exec_price": round_half_up(unit_nav_exact, 4),
                                "gross_amount": 0.0,
                                "fee_total": 0.0,
                                "net_amount": 0.0,
                                "realized_pnl": 0.0,
                                "trigger_source": "risk_resume",
                                "reason": f"冷静满{cooldown_days}交易日且大盘回归进攻期，自动重启",
                            }
                        )

        bench_dict: dict[str, dict[str, float]] = {}
        for bc in BENCHMARK_CODES:
            b_arr = benchmarks.get(bc) or []
            b_cl = float(b_arr[day_idx]) if day_idx < len(b_arr) else 0.0
            b_nav_exact = (b_cl / bench_bases[bc]) if (b_cl > 0 and bench_bases[bc] > 0) else 1.0
            bench_dict[bc] = {
                "nav": round_half_up(b_nav_exact, 4),
                "excess_pct": round_half_up((unit_nav_exact - b_nav_exact) * 100.0, 2),
            }

        nav_curve.append(
            {
                "trade_date": td,
                "cash": round_half_up(state["cash"], 2),
                "market_value": eod_mv,
                "equity": eod_eq,
                "exposure_pct": round_half_up((eod_mv / eod_eq) * 100.0, 2) if eod_eq > 0 else 0.0,
                "unit_nav": round_half_up(unit_nav_exact, 4),
                "drawdown_pct": round_half_up(global_dd_ratio * 100.0, 2),
                "cycle_drawdown_pct": round_half_up(cycle_dd_ratio * 100.0, 2),
                "global_drawdown_pct": round_half_up(global_dd_ratio * 100.0, 2),
                "sentiment": round_half_up(sentiment_score, 1),
                "market_regime": regime_code_today,
                "positions": len(state["positions"]),
                "buy_paused": bool(state["buy_paused"]),
                "benchmarks": bench_dict,
            }
        )

    # Summary statistics (100% round_half_up parity with site/js/backtest.js)
    last_row = nav_curve[-1]
    final_nav_exact = state["unit_nav_exact"]
    last_bench_cl = float((benchmarks.get(benchmark_code) or [0.0])[sim_indices[-1]]) if sim_indices[-1] < len(benchmarks.get(benchmark_code) or []) else 0.0
    final_bench_exact = (last_bench_cl / bench_bases.get(benchmark_code, 0.0)) if (last_bench_cl > 0 and bench_bases.get(benchmark_code, 0.0) > 0) else 1.0

    final_nav = round_half_up(final_nav_exact, 4)
    total_return_pct = round_half_up((final_nav_exact - 1.0) * 100.0, 2)
    bench_return_pct = round_half_up((final_bench_exact - 1.0) * 100.0, 2)
    excess_return_pct = round_half_up((final_nav_exact - final_bench_exact) * 100.0, 2)
    max_drawdown_pct = round_half_up(max(r["drawdown_pct"] for r in nav_curve), 2)

    sell_trades = [t for t in trades if t["side"] == "SELL"]
    wins = [t for t in sell_trades if float(t["realized_pnl"]) > 0]
    losses = [t for t in sell_trades if float(t["realized_pnl"]) <= 0]
    win_rate_pct = round_half_up((len(wins) / len(sell_trades)) * 100.0, 1) if sell_trades else 0.0
    avg_win = (sum(float(t["realized_pnl"]) for t in wins) / len(wins)) if wins else 0.0
    avg_loss = (abs(sum(float(t["realized_pnl"]) for t in losses)) / len(losses)) if losses else 0.0
    profit_loss_ratio = round_half_up(avg_win / avg_loss, 2) if avg_loss > 0 else 0.0
    fee_drag_pct = round_half_up((total_fees_paid / initial_capital) * 100.0, 2)

    bench_name = ((settings.get("benchmark") or {}).get("supported") or {}).get(benchmark_code, {}).get("name", benchmark_code)
    summary: dict[str, Any] = {
        "start_date": days[sim_indices[0]],
        "end_date": days[sim_indices[-1]],
        "trading_days_count": len(sim_indices),
        "initial_capital": round_half_up(initial_capital, 2),
        "entry_mode": entry_mode,
        "exit_mode": eff_exit_mode,
        "drawdown_mode": drawdown_mode,
        "open_limit_blocked_count": open_limit_blocked_count,
        "pending_review_count": len(pending_review_events),
        "benchmark_code": benchmark_code,
        "benchmark_name": bench_name,
        "final_equity": last_row["equity"],
        "final_nav": final_nav,
        "total_return_pct": total_return_pct,
        "benchmark_return_pct": bench_return_pct,
        "excess_return_pct": excess_return_pct,
        "underperformed_benchmark": excess_return_pct < 0,
        "max_drawdown_pct": max_drawdown_pct,
        "triggered_drawdown_pause": bool(state["pause_events_count"] > 0),
        "currently_buy_paused": bool(state["buy_paused"]),
        "pause_events_count": int(state["pause_events_count"]),
        "resume_events_count": int(state["resume_events_count"]),
        "open_positions_count": len(state["positions"]),
        "total_buys": sum(1 for t in trades if t["side"] == "BUY"),
        "total_sells": len(sell_trades),
        "win_rate_pct": win_rate_pct,
        "profit_loss_ratio": profit_loss_ratio,
        "total_fees_paid": total_fees_paid,
        "fee_drag_pct": fee_drag_pct,
    }
    open_positions: list[dict[str, Any]] = []
    for pos in state["positions"]:
        op_code = str(pos["code"])
        op_shares = int(pos["shares"])
        op_last_close = round_half_up(float(pos["last_close"]), 2)
        op_cost_price = round_half_up(float(pos["avg_cost"]), 4)
        op_entry_cost_total = float(pos.get("entry_cost_total") or round_half_up(op_cost_price * op_shares, 2))
        op_mtm_val = round_half_up(op_shares * op_last_close, 2)
        op_unrealized_pnl = round_half_up(op_mtm_val - float(pos["avg_cost"]) * op_shares, 2)
        op_ret_pct = round_half_up((op_unrealized_pnl / op_entry_cost_total) * 100.0, 2) if op_entry_cost_total > 0 else 0.0
        open_positions.append(
            {
                "code": op_code,
                "name": _stock_name(op_code),
                "shares": op_shares,
                "buy_date": str(pos["buy_date"]),
                "buy_price": round_half_up(float(pos.get("entry_price") or op_cost_price), 2),
                "cost_price": op_cost_price,
                "last_close": op_last_close,
                "unrealized_pnl": op_unrealized_pnl,
                "return_pct": op_ret_pct,
                "hold_trading_days": int(pos.get("hold_days", 0)),
                "trailing_stage": str(pos.get("trailing_stage", "initial")),
                "stop_loss": round_half_up(float(pos.get("stop_loss", 0.0)), 2),
                "had_corporate_action": bool(pos.get("had_corporate_action", False)),
                "cash_div_received": round_half_up(float(pos.get("cash_div_received", 0.0)), 2),
            }
        )

    return {
        **summary,
        "summary": summary,
        "daily_signals": daily_signals,
        "trades": trades,
        "nav_curve": nav_curve,
        "open_positions": open_positions,
        "pending_review_events": pending_review_events,
    }


def extract_research_dataset(
    dataset: BacktestDataset,
    *,
    start_date: str,
    end_date: str,
    build_id: str,
    score_benchmark_code: str = "000001",
    settings_cfg: Mapping[str, Any] | None = None,
    account_cfg: Mapping[str, Any] | None = None,
    cal: TradingCalendar | None = None,
) -> dict[str, Any]:
    """Extract local pre-scoring compliant Main-Board factor pool + full forward raw/HFQ close & dividend table for factor_audit.py."""
    cfg = account_cfg if account_cfg is not None else load_account_config()
    settings = settings_cfg if settings_cfg is not None else load_settings()
    rules_cfg = cfg.get("rules") or {}
    filters_cfg = settings.get("filters") or {}
    strategy_cfg = settings.get("strategy") or {}
    st_change_date = str(rules_cfg.get("st_limit_change_date") or "2026-07-06")
    min_listed_days = int(filters_cfg.get("min_listed_trading_days", 60))
    min_turnover_5d = float(filters_cfg.get("min_avg_turnover_5d_yuan", 1e8))
    min_tr_pct = float(filters_cfg.get("min_turnover_rate_pct", 1.5))

    all_days = sorted(d for d in dataset.trading_days if d <= end_date)
    sim_days = [d for d in all_days if start_date <= d <= end_date]
    eff_score_bench_code = score_benchmark_code if dataset.benchmarks.get(score_benchmark_code) else "000001"
    score_bench_map = dataset.benchmarks.get(eff_score_bench_code) or {}
    hfq_dates_by_code = _build_sorted_dates_per_code(dataset.hfq_bars)

    score_bench_dates_seen: list[str] = []
    pre_filter_by_day: dict[str, list[dict[str, Any]]] = {}
    involved_codes: set[str] = set()

    for td in all_days:
        if td in score_bench_map and _safe_float(score_bench_map[td].get("close")) > 0:
            score_bench_dates_seen.append(td)
        if td < start_date:
            continue

        score_bench_5d_pct = 0.0
        if len(score_bench_dates_seen) >= 6:
            c_now = _safe_float(score_bench_map[score_bench_dates_seen[-1]].get("close"))
            c_5 = _safe_float(score_bench_map[score_bench_dates_seen[-6]].get("close"))
            if c_5 > 0:
                score_bench_5d_pct = (c_now - c_5) / c_5 * 100.0

        day_rows: list[dict[str, Any]] = []
        for code, hfq_dmap in dataset.hfq_bars.items():
            if not is_main_board_stock(code):
                continue
            raw_bar = (dataset.raw_bars.get(code) or {}).get(td)
            hfq_bar = hfq_dmap.get(td)
            if raw_bar is None or hfq_bar is None:
                continue
            if _safe_int(raw_bar.get("tradestatus"), 1) != 1 or _safe_float(raw_bar.get("volume")) <= 0:
                continue
            buy_risk_v = _safe_int(raw_bar.get("buy_risk_flag"), -1)
            if buy_risk_v > 0 or (buy_risk_v < 0 and _safe_int(raw_bar.get("isST"), 0) != 0):
                continue
            raw_close = _safe_float(raw_bar["close"])
            raw_pc = _safe_float(raw_bar.get("preclose") or raw_close)
            amt = _safe_float(raw_bar.get("amount"))
            tr = _safe_float(raw_bar.get("turn"))
            if raw_close <= 0 or raw_pc <= 0 or amt < min_turnover_5d or tr < min_tr_pct:
                continue

            dates_upto = [x for x in hfq_dates_by_code.get(code, []) if x <= td]
            listed_d = _listed_days_for_backtest(code, td, dataset.ipo_dates, cal, dates_upto)
            if listed_d < min_listed_days or len(dates_upto) < 21:
                continue

            prior_5_dates = dates_upto[-6:-1]
            prior_5_amts = [_safe_float((dataset.raw_bars.get(code) or {}).get(d, {}).get("amount")) for d in prior_5_dates]
            avg_5d_amt = sum(prior_5_amts) / len(prior_5_amts) if prior_5_amts else 0.0
            if avg_5d_amt < min_turnover_5d:
                continue

            _, lu = calc_limit_prices(raw_pc, code, is_st=False, trade_date=td, st_change_date=st_change_date)
            if lu > 0 and raw_close >= lu - 1e-6:
                continue
            headroom = (lu - raw_close) / raw_pc if raw_pc > 0 else 0.0
            if headroom < 0.02 - 1e-9:
                continue

            hfq_closes_20 = [_safe_float(hfq_dmap[d]["close"]) for d in dates_upto[-20:]]
            hfq_c = hfq_closes_20[-1]
            hfq_ma5 = sum(hfq_closes_20[-5:]) / 5.0
            hfq_ma10 = sum(hfq_closes_20[-10:]) / 10.0
            hfq_ma20 = sum(hfq_closes_20) / 20.0
            hfq_high10 = max(_safe_float(hfq_dmap[d]["close"]) for d in dates_upto[-11:-1])
            hfq_c5_ago = _safe_float(hfq_dmap[dates_upto[-6]]["close"])
            stock_5d_pct = ((hfq_c - hfq_c5_ago) / hfq_c5_ago * 100.0) if hfq_c5_ago > 0 else 0.0
            vol_ratio_5d = amt / avg_5d_amt if avg_5d_amt > 0 else 0.0
            excess_5d = stock_5d_pct - score_bench_5d_pct
            orig_score = compute_proxy_stock_score(
                hfq_close=hfq_c,
                hfq_ma5=hfq_ma5,
                hfq_ma10=hfq_ma10,
                hfq_ma20=hfq_ma20,
                hfq_high10_close=hfq_high10,
                vol_ratio_5d=vol_ratio_5d,
                turnover_rate_pct=tr,
                excess_5d_pct=excess_5d,
            )
            raw_ma5_equiv = convert_hfq_ma_to_raw(raw_close, hfq_c, hfq_ma5)
            lv = calc_trade_levels(
                ref_price=raw_close,
                prev_close=raw_pc,
                code=code,
                ma5=raw_ma5_equiv,
                strategy_cfg=strategy_cfg,
                trade_date=td,
            )
            involved_codes.add(code)
            day_rows.append(
                {
                    "code": code,
                    "raw_close": round_half_up(raw_close, 2),
                    "raw_pc": round_half_up(raw_pc, 2),
                    "amount": round(amt, 2),
                    "turn": round(tr, 4),
                    "vol_ratio_5d": round(vol_ratio_5d, 4),
                    "excess_5d_pct": round(excess_5d, 4),
                    "hfq_close": round(hfq_c, 6),
                    "hfq_ma5": round(hfq_ma5, 6),
                    "hfq_ma10": round(hfq_ma10, 6),
                    "hfq_ma20": round(hfq_ma20, 6),
                    "hfq_high10": round(hfq_high10, 6),
                    "orig_score": orig_score,
                    "raw_ma5_equiv": raw_ma5_equiv,
                    "max_buy_price": lv["max_buy_price"],
                    "stop_loss": lv["stop_loss"],
                    "take_profit": lv["take_profit"],
                }
            )
        pre_filter_by_day[td] = day_rows

    # Full forward raw/HFQ prices & dividends table for every involved stock across all sim_days
    forward_bars: dict[str, dict[str, list[Any]]] = {}
    forward_divs: dict[str, list[dict[str, Any]]] = {}
    for code in sorted(involved_codes):
        raw_dmap = dataset.raw_bars.get(code) or {}
        hfq_dmap = dataset.hfq_bars.get(code) or {}
        c_fwd: dict[str, list[Any]] = {}
        for td in sim_days:
            rb = raw_dmap.get(td)
            if rb is None:
                continue
            hb = hfq_dmap.get(td)
            is_tr = _safe_int(rb.get("tradestatus"), 1) == 1 and _safe_float(rb.get("volume")) > 0
            mask = int(rb.get("bar_flags_mask", 0)) if "bar_flags_mask" in rb else (BAR_FLAG_LIMIT_ST_5PCT if _safe_int(rb.get("isST"), 0) else 0)
            c_fwd[td] = [
                round_half_up(_safe_float(rb.get("open")), 2),
                round_half_up(_safe_float(rb.get("high")), 2),
                round_half_up(_safe_float(rb.get("low")), 2),
                round_half_up(_safe_float(rb.get("close")), 2),
                round_half_up(_safe_float(rb.get("preclose")), 2),
                round(_safe_float((hb or {}).get("close")), 6),
                (BAR_FLAG_TRADABLE if is_tr else 0) | mask,
            ]
        if c_fwd:
            forward_bars[code] = c_fwd
        if dataset.dividends.get(code):
            forward_divs[code] = list(dataset.dividends[code])

    return {
        "schema_version": 1,
        "build_id": str(build_id),
        "start_date": sim_days[0] if sim_days else start_date,
        "end_date": sim_days[-1] if sim_days else end_date,
        "days": sim_days,
        "pre_filter_by_day": pre_filter_by_day,
        "forward_bars": forward_bars,
        "forward_divs": forward_divs,
    }


def run_backtest_simulation(
    dataset: BacktestDataset,
    *,
    start_date: str,
    end_date: str,
    initial_capital: float,
    benchmark_code: str = "000001",
    score_benchmark_code: str = "000001",
    entry_mode: str = "close_t",
    exit_mode: str | None = None,
    drawdown_mode: str = "cooldown",
    account_cfg: Mapping[str, Any] | None = None,
    settings_cfg: Mapping[str, Any] | None = None,
    cal: TradingCalendar | None = None,
    max_hold_trading_days: int = 0,
) -> dict[str, Any]:
    """Thin backward-compatible wrapper delegating to extract_backtest_pack -> run_pack_backtest_simulation."""
    pack = extract_backtest_pack(
        dataset,
        start_date=start_date,
        end_date=end_date,
        score_benchmark_code=score_benchmark_code,
        settings_cfg=settings_cfg,
        account_cfg=account_cfg,
        cal=cal,
        max_hold_trading_days=max_hold_trading_days,
    )
    return run_pack_backtest_simulation(
        pack,
        start_date=start_date,
        end_date=end_date,
        initial_capital=initial_capital,
        benchmark_code=benchmark_code,
        entry_mode=entry_mode,
        exit_mode=exit_mode,
        drawdown_mode=drawdown_mode,
        account_cfg=account_cfg,
        settings_cfg=settings_cfg,
        max_hold_trading_days=max_hold_trading_days,
    )


def format_backtest_report(
    primary_res: Mapping[str, Any],
    *,
    t1_open_res: Mapping[str, Any] | None = None,
) -> str:
    """Render concise Markdown report for reports/backtest_calibration.md (honest scope, zero auto-overwrite)."""
    under_warn = (
        f"\n> [!WARNING]\n> **跑输基准提醒**：当前回测区间累计收益 `{primary_res['total_return_pct']:+.2f}%` "
        f"跑输 {primary_res['benchmark_name']}（`{primary_res['benchmark_return_pct']:+.2f}%`），"
        f"超额收益 `{primary_res['excess_return_pct']:+.2f}%`。\n"
        if primary_res["underperformed_benchmark"]
        else ""
    )

    lines = [
        "# 本机离线历史回测与交易机制压测报告",
        "",
        "> [!NOTE]",
        "> 本报告仅用于在本机验证**共有交易与风控机制**（不复权撮合、除权送转、止损止盈、自定义本金整手费率拖累、15% 回撤熔断与纯量价基线 vs 基准）。",
        "> 东财板块成分历史、同花顺热榜、盘中炸板与公告排雷无法无偏历史拟合，因此本脚本**绝不自动覆写** `config/settings.json` 实盘综合打分阈值；实盘信号在满足 180 自然日且 120 有效快照前继续标注 `【未验证】`。",
        under_warn,
        "## 核心结果汇总",
        "",
        "| 指标 | 主口径（T日收盘近似14:35） |" + (" 敏感性对照（T+1日开盘） |" if t1_open_res else ""),
        "| :--- | ---: |" + (" ---: |" if t1_open_res else ""),
        f"| 回测区间 | {primary_res['start_date']} ~ {primary_res['end_date']} ({primary_res['trading_days_count']}交易日) |" + (" 同左 |" if t1_open_res else ""),
        f"| 自定义初始本金 | {primary_res['initial_capital']:.2f} 元 |" + (f" {t1_open_res['initial_capital']:.2f} 元 |" if t1_open_res else ""),
        f"| 期末权益 / 净值 | {primary_res['final_equity']:.2f} 元 ({primary_res['final_nav']:.4f}) |" + (f" {t1_open_res['final_equity']:.2f} 元 ({t1_open_res['final_nav']:.4f}) |" if t1_open_res else ""),
        f"| 策略累计收益 | {primary_res['total_return_pct']:+.2f}% |" + (f" {t1_open_res['total_return_pct']:+.2f}% |" if t1_open_res else ""),
        f"| 基准收益（{primary_res['benchmark_name']}） | {primary_res['benchmark_return_pct']:+.2f}% |" + (f" {t1_open_res['benchmark_return_pct']:+.2f}% |" if t1_open_res else ""),
        f"| 超额收益 | {primary_res['excess_return_pct']:+.2f}% |" + (f" {t1_open_res['excess_return_pct']:+.2f}% |" if t1_open_res else ""),
        f"| 最大回撤 | {primary_res['max_drawdown_pct']:.2f}% |" + (f" {t1_open_res['max_drawdown_pct']:.2f}% |" if t1_open_res else ""),
        f"| 是否触发15%熔断 | {'是' if primary_res['triggered_drawdown_pause'] else '否'} |" + (f" {'是' if t1_open_res['triggered_drawdown_pause'] else '否'} |" if t1_open_res else ""),
        f"| 买入/卖出笔数 | {primary_res['total_buys']} / {primary_res['total_sells']} |" + (f" {t1_open_res['total_buys']} / {t1_open_res['total_sells']} |" if t1_open_res else ""),
        f"| 胜率 / 盈亏比 | {primary_res['win_rate_pct']:.1f}% / {primary_res['profit_loss_ratio']:.2f} |" + (f" {t1_open_res['win_rate_pct']:.1f}% / {t1_open_res['profit_loss_ratio']:.2f} |" if t1_open_res else ""),
        f"| 累计手续费（费率拖累） | {primary_res['total_fees_paid']:.2f} 元 ({primary_res['fee_drag_pct']:.2f}%) |" + (f" {t1_open_res['total_fees_paid']:.2f} 元 ({t1_open_res['fee_drag_pct']:.2f}%) |" if t1_open_res else ""),
    ]
    return "\n".join(lines) + "\n"


class BaostockDataLoader:
    """Resumable single-threaded baostock SH+SZ data fetcher cached under data/backtest_cache/ (local research only)."""

    def __init__(self, cache_dir: Path = DEFAULT_CACHE_DIR) -> None:
        self.cache_dir = cache_dir
        self._bs = None

    def _login(self) -> Any:
        import baostock as bs  # Lazy import so Actions runtime stays zero-bloat

        self._bs = bs
        lg = bs.login()
        if lg.error_code != "0":
            raise RuntimeError(f"baostock login failed: {lg.error_msg}")
        return bs

    def _reconnect(self) -> Any:
        if self._bs is not None:
            try:
                self._bs.logout()
            except Exception:  # noqa: BLE001
                pass
        return self._login()

    def _query_rows(self, query_fn, *args, **kwargs) -> tuple[list[str], list[list[str]]]:
        for attempt in range(2):
            rs = query_fn(*args, **kwargs)
            if rs.error_code == "0":
                rows: list[list[str]] = []
                while rs.next():
                    rows.append(rs.get_row_data())
                return list(rs.fields), rows
            if attempt == 0:
                self._reconnect()
        raise RuntimeError(f"baostock query failed: {rs.error_msg}")

    def load_dataset(
        self,
        *,
        start_date: str,
        end_date: str,
        cal: TradingCalendar,
        max_stocks: int | None = None,
    ) -> BacktestDataset:
        """Download/resume SH+SZ monthly union (incl. delisted), IPO dates, dividends, raw & Main-Board HFQ bars."""
        bs = self._login()
        try:
            fetch_start = (date.fromisoformat(start_date) - timedelta(days=90)).isoformat()
            trading_days = [d for d in cal._days if fetch_start <= d <= end_date]

            uni_cache = self.cache_dir / f"universe_{start_date}_{end_date}.json"
            stock_names: dict[str, str] = {}
            if uni_cache.exists():
                cached_uni = json.loads(uni_cache.read_text(encoding="utf-8"))
                if isinstance(cached_uni, dict):
                    all_bs_codes = cached_uni["codes"]
                    stock_names = cached_uni.get("names") or {}
                else:
                    all_bs_codes = cached_uni
            else:
                sample_dates: list[str] = []
                seen_ym: set[str] = set()
                for d in trading_days:
                    ym = d[:7]
                    if ym not in seen_ym:
                        seen_ym.add(ym)
                        sample_dates.append(d)
                if trading_days and trading_days[-1] not in sample_dates:
                    sample_dates.append(trading_days[-1])

                union_set: set[str] = set()
                for sd in sample_dates:
                    _, rows = self._query_rows(bs.query_all_stock, day=sd)
                    for r in rows:
                        bc = str(r[0]).lower()
                        c6 = from_bs_code(bc)
                        if bc.startswith(("sh.60", "sh.68", "sz.00", "sz.30")) and len(c6) == 6:
                            union_set.add(bc)
                            if len(r) >= 3 and str(r[2]).strip():
                                stock_names[c6] = str(r[2]).strip()
                all_bs_codes = sorted(union_set)
                uni_cache.parent.mkdir(parents=True, exist_ok=True)
                uni_cache.write_text(
                    json.dumps({"codes": all_bs_codes, "names": stock_names}, ensure_ascii=False),
                    encoding="utf-8",
                )

            if max_stocks is not None:
                all_bs_codes = all_bs_codes[:max_stocks]

            ipo_cache = self.cache_dir / "ipo_dates.json"
            ipo_dates: dict[str, str] = json.loads(ipo_cache.read_text(encoding="utf-8")) if ipo_cache.exists() else {}
            missing_ipo = [bc for bc in all_bs_codes if from_bs_code(bc) not in ipo_dates]
            for bc in missing_ipo:
                _, rows = self._query_rows(bs.query_stock_basic, code=bc)
                if rows and len(rows[0]) >= 3:
                    ipo_dates[from_bs_code(bc)] = str(rows[0][2])[:10]
            if missing_ipo:
                ipo_cache.parent.mkdir(parents=True, exist_ok=True)
                ipo_cache.write_text(json.dumps(ipo_dates, ensure_ascii=False), encoding="utf-8")

            benchmarks: dict[str, dict[str, dict[str, Any]]] = {}
            for bcode, bs_bcode in BENCHMARK_TO_BS_CODE.items():
                cp = self.cache_dir / "benchmarks" / f"{bcode}_{fetch_start}_{end_date}.csv"
                benchmarks[bcode] = self._load_or_fetch_kline_csv(
                    bs,
                    bs_bcode,
                    fetch_start,
                    end_date,
                    adjustflag="3",
                    fields="date,open,high,low,close,preclose,volume,amount",
                    cache_path=cp,
                )

            raw_bars: dict[str, dict[str, dict[str, Any]]] = {}
            hfq_bars: dict[str, dict[str, dict[str, Any]]] = {}
            dividends: dict[str, list[dict[str, Any]]] = {}
            years = list(range(int(start_date[:4]), int(end_date[:4]) + 1))

            for bc in all_bs_codes:
                c6 = from_bs_code(bc)
                raw_cp = self.cache_dir / "raw" / f"{c6}_{fetch_start}_{end_date}.csv"
                raw_bars[c6] = self._load_or_fetch_kline_csv(
                    bs,
                    bc,
                    fetch_start,
                    end_date,
                    adjustflag="3",
                    fields="date,open,high,low,close,preclose,volume,amount,turn,tradestatus,isST",
                    cache_path=raw_cp,
                )
                if is_main_board_stock(c6):
                    hfq_cp = self.cache_dir / "hfq" / f"{c6}_{fetch_start}_{end_date}.csv"
                    hfq_bars[c6] = self._load_or_fetch_kline_csv(
                        bs,
                        bc,
                        fetch_start,
                        end_date,
                        adjustflag="1",
                        fields="date,open,high,low,close,preclose,volume,amount",
                        cache_path=hfq_cp,
                    )
                    div_cp = self.cache_dir / "dividends" / f"{c6}_{years[0]}_{years[-1]}.json"
                    dividends[c6] = self._load_or_fetch_dividends(bs, bc, years, div_cp)

            return BacktestDataset(
                trading_days=trading_days,
                raw_bars=raw_bars,
                hfq_bars=hfq_bars,
                ipo_dates=ipo_dates,
                dividends=dividends,
                benchmarks=benchmarks,
                stock_names=stock_names,
            )
        finally:
            try:
                bs.logout()
            except Exception:  # noqa: BLE001
                pass

    def _load_or_fetch_kline_csv(
        self,
        bs: Any,
        bs_code: str,
        start_date: str,
        end_date: str,
        *,
        adjustflag: str,
        fields: str,
        cache_path: Path,
    ) -> dict[str, dict[str, Any]]:
        if cache_path.exists():
            with cache_path.open("r", encoding="utf-8", newline="") as fh:
                return {r["date"]: r for r in csv.DictReader(fh) if r.get("date")}

        hdrs, rows = self._query_rows(
            bs.query_history_k_data_plus,
            bs_code,
            fields,
            start_date=start_date,
            end_date=end_date,
            frequency="d",
            adjustflag=adjustflag,
        )
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with cache_path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(hdrs)
            w.writerows(rows)
        return {r[0]: dict(zip(hdrs, r)) for r in rows if r and r[0]}

    def _load_or_fetch_dividends(
        self,
        bs: Any,
        bs_code: str,
        years: list[int],
        cache_path: Path,
    ) -> list[dict[str, Any]]:
        if cache_path.exists():
            return json.loads(cache_path.read_text(encoding="utf-8"))
        events: list[dict[str, Any]] = []
        c6 = from_bs_code(bs_code)
        for yr in years:
            hdrs, rows = self._query_rows(bs.query_dividend_data, code=bs_code, year=str(yr), yearType="operate")
            for row in rows:
                rec = dict(zip(hdrs, row))
                ex_dt = str(rec.get("dividOperateDate") or "")[:10]
                if not ex_dt:
                    continue
                cash_ps = _safe_float(rec.get("dividCashPsBeforeTax"))
                stock_ps = _safe_float(rec.get("dividStocksPs")) + _safe_float(rec.get("dividReserveToStockPs"))
                if cash_ps > 0 or stock_ps > 0:
                    events.append(
                        {
                            "code": c6,
                            "ex_dividend_date": ex_dt,
                            "cash_div_per_share": cash_ps,
                            "stock_div_per_share": stock_ps,
                            "plan_profile": f"派{cash_ps}送转{stock_ps}",
                        }
                    )
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(events, ensure_ascii=False), encoding="utf-8")
        return events
