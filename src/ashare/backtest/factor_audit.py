"""Offline factor audit, 4-cell entry/exit synthetic golden verification, timestamp-purged walk-forward, 4-arm ablation & Rank IC.

Online scoring weights remain strictly FROZEN until the user reviews `data/reports/factor_audit_latest.md`.
"""

from __future__ import annotations

import copy
import math
import random
from pathlib import Path
from typing import Any, Callable, Mapping

from ashare.backtest.engine import (
    BAR_FLAG_BUY_RISK_UNKNOWN,
    BAR_FLAG_BUY_RISK_WARNING,
    BAR_FLAG_LIMIT_ST_5PCT,
    BAR_FLAG_LIMIT_UNKNOWN,
    BAR_FLAG_TRADABLE,
    compute_proxy_stock_score,
    run_pack_backtest_simulation,
)
from ashare.config import load_account_config
from ashare.engine.screener import calc_buy_fee, calc_sell_fee
from ashare.engine.sentiment import clamp
from ashare.sources.market import calc_limit_prices, round_half_up

FOUR_CELL_SPECS: tuple[tuple[str, str, str, bool, str], ...] = (
    ("A", "close_t", "close_t", False, "研究对照（收盘买/收盘卖，含同收盘决策成交，非可执行收益）"),
    ("B", "open_t1", "close_t", False, "研究对照（次日开盘买/收盘卖，退出含同收盘成交，非可执行收益）"),
    ("C", "close_t", "open_t1", False, "研究对照（收盘买/次日开盘卖，买入含同收盘成交，非可执行收益）"),
    ("D", "open_t1", "open_t1", True, "可执行基准（T日收盘出信号，T+1开盘买且T+1开盘卖）"),
)

ARM_NAMES: tuple[str, ...] = (
    "arm_0_original",
    "arm_1_continuous_only",
    "arm_2_overextension_penalty_only",
    "arm_3_both",
)

ARM_LABELS: dict[str, str] = {
    "arm_0_original": "原版分段打分（线上冻结版）",
    "arm_1_continuous_only": "仅趋势形态连续化（无追高惩罚）",
    "arm_2_overextension_penalty_only": "仅加高位偏离/连涨追高惩罚（原版分段）",
    "arm_3_both": "连续化 + 追高惩罚",
}


def _quantile(sorted_vals: list[float], q: float) -> float | None:
    if not sorted_vals:
        return None
    n = len(sorted_vals)
    if n == 1:
        return round(sorted_vals[0], 4)
    pos = max(0.0, min(1.0, q)) * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return round(sorted_vals[lo], 4)
    w = pos - lo
    return round(sorted_vals[lo] * (1.0 - w) + sorted_vals[hi] * w, 4)


def _summarize_distribution(vals: list[float]) -> dict[str, Any]:
    s = sorted(float(v) for v in vals if math.isfinite(float(v)))
    if not s:
        return {"count": 0, "mean": None, "median": None, "p10": None, "p25": None, "p75": None, "p90": None}
    return {
        "count": len(s),
        "mean": round(sum(s) / len(s), 4),
        "median": _quantile(s, 0.50),
        "p10": _quantile(s, 0.10),
        "p25": _quantile(s, 0.25),
        "p75": _quantile(s, 0.75),
        "p90": _quantile(s, 0.90),
    }


def _average_ranks(values: list[float]) -> list[float]:
    """Compute 1-based average ranks (midranks) for tie-safe Spearman Rank IC."""
    n = len(values)
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        v = values[order[i]]
        while j + 1 < n and values[order[j + 1]] == v:
            j += 1
        avg_r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_r
        i = j + 1
    return ranks


def spearman_rank_ic(x: list[float], y: list[float]) -> float | None:
    """Average-rank Spearman correlation; returns None when len < 2 or either side has zero variance."""
    if len(x) != len(y) or len(x) < 2:
        return None
    rx = _average_ranks([float(v) for v in x])
    ry = _average_ranks([float(v) for v in y])
    n = len(rx)
    mx = sum(rx) / n
    my = sum(ry) / n
    num = 0.0
    vx = 0.0
    vy = 0.0
    for a, b in zip(rx, ry):
        da = a - mx
        db = b - my
        num += da * db
        vx += da * da
        vy += db * db
    if vx <= 1e-12 or vy <= 1e-12:
        return None
    return num / math.sqrt(vx * vy)


# =====================================================================
# 1. Four-cell entry/exit timing attribution + synthetic golden tables
# =====================================================================


def run_four_cell_attribution(
    pack: Mapping[str, Any],
    *,
    initial_capital: float,
    account_cfg: Mapping[str, Any] | None = None,
    settings_cfg: Mapping[str, Any] | None = None,
    drawdown_mode: str = "cooldown",
    start_date: str = "",
    end_date: str = "",
    sim_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run decoupled 2x2 entry/exit cells (A/B/C/D) and independently verify per-cell trades & exact decomposition."""
    runner = sim_fn if sim_fn is not None else run_pack_backtest_simulation
    cells: dict[str, dict[str, Any]] = {}
    for key, e_mode, x_mode, is_exec, label in FOUR_CELL_SPECS:
        res = runner(
            pack,
            start_date=start_date,
            end_date=end_date,
            initial_capital=initial_capital,
            entry_mode=e_mode,
            exit_mode=x_mode,
            drawdown_mode=drawdown_mode,
            account_cfg=account_cfg,
            settings_cfg=settings_cfg,
        )
        final_eq = round_half_up(float(res["final_equity"]), 2)
        pnl = round_half_up(final_eq - float(initial_capital), 2)
        trade_rows = [
            {
                "trade_date": str(t["trade_date"]),
                "side": str(t["side"]),
                "code": str(t["code"]),
                "shares": int(t["shares"]),
                "exec_price": round_half_up(float(t["exec_price"]), 2),
                "fee_total": round_half_up(float(t.get("fee_total", 0.0)), 2),
                "net_amount": round_half_up(float(t.get("net_amount", 0.0)), 2),
                "realized_pnl": round_half_up(float(t.get("realized_pnl", 0.0)), 2),
                "trigger_source": str(t.get("trigger_source", "")),
            }
            for t in (res.get("trades") or [])
        ]
        cells[key] = {
            "cell": key,
            "entry_mode": e_mode,
            "exit_mode": x_mode,
            "is_executable_reference": is_exec,
            "label": label,
            "initial_capital": round_half_up(float(initial_capital), 2),
            "final_equity": final_eq,
            "pnl": pnl,
            "total_return_pct": round_half_up(float(res["total_return_pct"]), 2),
            "max_drawdown_pct": round_half_up(float(res["max_drawdown_pct"]), 2),
            "total_buys": int(res["total_buys"]),
            "total_sells": int(res["total_sells"]),
            "total_fees_paid": round_half_up(float(res["total_fees_paid"]), 2),
            "trades": trade_rows,
        }

    pa = cells["A"]["pnl"]
    pb = cells["B"]["pnl"]
    pc = cells["C"]["pnl"]
    pd = cells["D"]["pnl"]
    entry_eff = round_half_up(pb - pa, 2)
    exit_eff = round_half_up(pc - pa, 2)
    interaction = round_half_up((pd - pc) - (pb - pa), 2)
    total_gap = round_half_up(pd - pa, 2)

    ra = cells["A"]["total_return_pct"]
    rb = cells["B"]["total_return_pct"]
    rc = cells["C"]["total_return_pct"]
    rd = cells["D"]["total_return_pct"]

    return {
        "initial_capital": round_half_up(float(initial_capital), 2),
        "cells": cells,
        "decomposition": {
            "entry_effect": entry_eff,
            "exit_effect": exit_eff,
            "interaction": interaction,
            "total_gap": total_gap,
            "entry_effect_pct": round_half_up(rb - ra, 2),
            "exit_effect_pct": round_half_up(rc - ra, 2),
            "interaction_pct": round_half_up((rd - rc) - (rb - ra), 2),
            "total_gap_pct": round_half_up(rd - ra, 2),
        },
        "research_disclaimer": "含收盘决策按同收盘成交的格子（A/B/C）仅作研究对照，不代表实盘可执行收益；仅 D（次日开盘买/次日开盘卖）为可执行基准。",
    }


def build_four_cell_synthetic_pack(*, realistic_limits: bool = False) -> dict[str, Any]:
    """Construct exact 4-day synthetic pack for 2x2 golden-table & fee/limit verification."""
    if not realistic_limits:
        # Exact isolated golden fixture: buy 10 vs 11, unlocked exit 12 vs 9, 100 shares
        return {
            "schema_version": 1,
            "start_date": "2026-01-05",
            "end_date": "2026-01-08",
            "score_benchmark": "000001",
            "max_hold_trading_days": 0,
            "strategy": {
                "sentiment_buy_min": 45.0,
                "sentiment_buy_max": 82.0,
                "min_stock_score": 72.0,
                "stop_loss_min_pct": 0.35,
                "stop_loss_max_pct": 0.35,
                "take_profit_mode": "trailing",
                "take_profit_pct": 0.0,
                "breakeven_trigger_pct": 0.60,
                "breakeven_buffer_pct": 0.002,
                "trailing_tier1_trigger_pct": 0.80,
                "trailing_tier1_drawdown_pct": 0.10,
                "trailing_tier1_min_lock_pct": 0.05,
                "trailing_tier2_trigger_pct": 1.20,
                "trailing_tier2_drawdown_pct": 0.08,
                "ma10_exit_enabled": True,
                "st_limit_change_date": "2026-07-06",
            },
            "days": ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"],
            "sentiment": [65.0, 40.0, 40.0, 40.0],
            "market_regime": [2, 2, 2, 2],
            "benchmarks": {
                bc: [3500.0, 3500.0, 3500.0, 3500.0]
                for bc in ("000001", "000300", "399001", "399006", "000688")
            },
            "stocks": {"600001": "四格合成检验股"},
            "daily_candidates": [
                [["600001", 90.0, 9.80, 11.00, 6.50, 0.0]],
                [],
                [],
                [],
            ],
            "bars": {
                "600001": [
                    [0, 10.00, 10.00, 10.00, 10.00, 10.00, 9.50, BAR_FLAG_TRADABLE],
                    [1, 11.00, 11.10, 10.90, 11.00, 10.00, 10.50, BAR_FLAG_TRADABLE],
                    [2, 12.00, 12.10, 11.90, 12.00, 11.00, 12.50, BAR_FLAG_TRADABLE],
                    [3, 9.00, 9.10, 8.90, 9.00, 12.00, 12.00, BAR_FLAG_TRADABLE],
                ]
            },
            "dividends": {},
        }

    # Realistic Main Board ±10% compliant fixture for real project fees + slippage + whole-lot re-test
    return {
        "schema_version": 1,
        "start_date": "2026-01-05",
        "end_date": "2026-01-08",
        "score_benchmark": "000001",
        "max_hold_trading_days": 0,
        "strategy": {
            "sentiment_buy_min": 45.0,
            "sentiment_buy_max": 82.0,
            "min_stock_score": 72.0,
            "stop_loss_min_pct": 0.15,
            "stop_loss_max_pct": 0.15,
            "take_profit_mode": "trailing",
            "take_profit_pct": 0.0,
            "breakeven_trigger_pct": 0.30,
            "breakeven_buffer_pct": 0.002,
            "trailing_tier1_trigger_pct": 0.50,
            "trailing_tier1_drawdown_pct": 0.07,
            "trailing_tier1_min_lock_pct": 0.02,
            "trailing_tier2_trigger_pct": 0.80,
            "trailing_tier2_drawdown_pct": 0.06,
            "ma10_exit_enabled": True,
            "st_limit_change_date": "2026-07-06",
        },
        "days": ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"],
        "sentiment": [65.0, 40.0, 40.0, 40.0],
        "market_regime": [2, 2, 2, 2],
        "benchmarks": {
            bc: [3500.0, 3500.0, 3500.0, 3500.0]
            for bc in ("000001", "000300", "399001", "399006", "000688")
        },
        "stocks": {"600001": "含费主板四格检验股"},
        "daily_candidates": [
            [["600001", 90.0, 49.00, 53.00, 42.50, 0.0]],
            [],
            [],
            [],
        ],
        "bars": {
            "600001": [
                [0, 50.00, 50.20, 49.80, 50.00, 50.00, 48.50, BAR_FLAG_TRADABLE],
                [1, 52.00, 52.50, 51.50, 52.00, 50.00, 50.50, BAR_FLAG_TRADABLE],  # +4.0% open (<10% limit)
                [2, 54.00, 54.50, 53.50, 54.00, 52.00, 55.00, BAR_FLAG_TRADABLE],  # MA10 close exit trigger
                [3, 50.50, 51.00, 50.00, 50.50, 54.00, 54.50, BAR_FLAG_TRADABLE],  # -6.5% open (> -10% limit)
            ]
        },
        "dividends": {},
    }


def verify_four_cell_synthetic_golden_tables(
    *,
    sim_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run exact 2x2 golden-table acceptance + real-fee/limit re-test; returns ok=False if any cell/trade/decomposition mismatches."""
    zero_fee_cfg_base = {
        "max_positions": 1,
        "lot_size": 100,
        "fees": {
            "commission_rate": 0.0,
            "commission_min": 0.0,
            "transfer_fee_rate": 0.0,
            "sell_stamp_duty_rate": 0.0,
            "max_roundtrip_fee_pct": 0.05,
            "slippage_one_way_pct": 0.0,
        },
        "rules": {"t_plus_one": True, "st_limit_change_date": "2026-07-06", "enforce_price_limits": False},
        "risk": {
            "sizing_mode": "small_cap_monotonic",
            "elastic_single_lot_max_equity_pct": 0.58,
            "normal_single_position_max_pct": 0.58,
            "defensive_max_total_exposure_pct": 1.0,
            "defensive_max_single_position_pct": 1.0,
            "caution_drawdown_pct": 0.90,
            "max_drawdown_pause_pct": 0.95,
        },
    }
    pack_iso = build_four_cell_synthetic_pack(realistic_limits=False)

    # Case 1: Cash sufficient (1500 RMB -> exact 1 lot = 100 shares at both 10 & 11)
    c1 = run_four_cell_attribution(
        pack_iso,
        initial_capital=1500.0,
        account_cfg=zero_fee_cfg_base,
        drawdown_mode="off",
        sim_fn=sim_fn,
    )
    exp_c1_pnl = {"A": 200.0, "B": 100.0, "C": -100.0, "D": -200.0}
    exp_c1_dates = {
        "A": ("2026-01-05", 10.0, "2026-01-07", 12.0),
        "B": ("2026-01-06", 11.0, "2026-01-07", 12.0),
        "C": ("2026-01-05", 10.0, "2026-01-08", 9.0),
        "D": ("2026-01-06", 11.0, "2026-01-08", 9.0),
    }
    errors: list[str] = []
    for k, exp_p in exp_c1_pnl.items():
        cell = c1["cells"][k]
        if abs(cell["pnl"] - exp_p) > 1e-6:
            errors.append(f"Case1 cell {k} pnl={cell['pnl']} != {exp_p}")
        trs = cell["trades"]
        eb_d, eb_px, es_d, es_px = exp_c1_dates[k]
        if len(trs) != 2 or trs[0]["trade_date"] != eb_d or abs(trs[0]["exec_price"] - eb_px) > 1e-6 or trs[0]["shares"] != 100:
            errors.append(f"Case1 cell {k} buy mismatch: {trs[:1]}")
        if len(trs) != 2 or trs[1]["trade_date"] != es_d or abs(trs[1]["exec_price"] - es_px) > 1e-6 or trs[1]["shares"] != 100:
            errors.append(f"Case1 cell {k} sell mismatch: {trs[1:2]}")
    d1 = c1["decomposition"]
    if (d1["entry_effect"], d1["exit_effect"], d1["interaction"], d1["total_gap"]) != (-100.0, -300.0, 0.0, -400.0):
        errors.append(f"Case1 decomp mismatch: {d1}")

    # Case 2: Cash = 1,000 RMB (pre-market 11 RMB limit_ceiling cannot lock 1 lot -> B=0, D=0, interaction=+300!)
    cfg_1000 = copy.deepcopy(zero_fee_cfg_base)
    cfg_1000["risk"]["elastic_single_lot_max_equity_pct"] = 1.0
    cfg_1000["risk"]["normal_single_position_max_pct"] = 1.0
    c2 = run_four_cell_attribution(
        pack_iso,
        initial_capital=1000.0,
        account_cfg=cfg_1000,
        drawdown_mode="off",
        sim_fn=sim_fn,
    )
    exp_c2_pnl = {"A": 200.0, "B": 0.0, "C": -100.0, "D": 0.0}
    for k, exp_p in exp_c2_pnl.items():
        if abs(c2["cells"][k]["pnl"] - exp_p) > 1e-6:
            errors.append(f"Case2 cell {k} pnl={c2['cells'][k]['pnl']} != {exp_p}")
    if c2["cells"]["B"]["total_buys"] != 0 or c2["cells"]["D"]["total_buys"] != 0:
        errors.append(f"Case2 B/D must have 0 buys: B={c2['cells']['B']['total_buys']}, D={c2['cells']['D']['total_buys']}")
    d2 = c2["decomposition"]
    if (d2["entry_effect"], d2["exit_effect"], d2["interaction"], d2["total_gap"]) != (-200.0, -300.0, 300.0, -200.0):
        errors.append(f"Case2 decomp mismatch: {d2}")

    # Case 3: Real project fees + slippage + whole-lot sizing + Main Board ±10% limits
    real_cfg = load_account_config()
    real_cfg = copy.deepcopy(real_cfg)
    real_cfg["max_positions"] = 1
    real_cfg["risk"]["normal_single_position_max_pct"] = 1.0
    real_cfg["risk"]["elastic_single_lot_max_equity_pct"] = 1.0
    pack_real = build_four_cell_synthetic_pack(realistic_limits=True)
    c3 = run_four_cell_attribution(
        pack_real,
        initial_capital=8000.0,
        account_cfg=real_cfg,
        drawdown_mode="off",
        sim_fn=sim_fn,
    )
    c3_ok = True
    for k in ("A", "B", "C", "D"):
        if c3["cells"][k]["total_buys"] != 1 or c3["cells"][k]["total_sells"] != 1 or c3["cells"][k]["total_fees_paid"] <= 0:
            c3_ok = False
            errors.append(f"Case3 cell {k} failed real-fee check: {c3['cells'][k]}")
    d3 = c3["decomposition"]
    if abs((d3["entry_effect"] + d3["exit_effect"] + d3["interaction"]) - d3["total_gap"]) > 0.02:
        c3_ok = False
        errors.append(f"Case3 decomp identity error: {d3}")
    if c3["cells"]["A"]["trades"][0]["trade_date"] == c3["cells"]["B"]["trades"][0]["trade_date"]:
        c3_ok = False
        errors.append("Case3 B failed to shift buy date to T+1")
    if c3["cells"]["A"]["trades"][1]["trade_date"] == c3["cells"]["C"]["trades"][1]["trade_date"]:
        c3_ok = False
        errors.append("Case3 C failed to shift sell date to T+1")
    c3["ok"] = c3_ok

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "case_sufficient_cash": c1,
        "case_cash_1000": c2,
        "case_project_fees_and_limits": c3,
    }


# =====================================================================
# 2. Same-day timestamp label purge & future tamper invariance
# =====================================================================


def filter_purged_training_samples(
    samples: list[dict[str, Any]],
    *,
    fit_at: str,
    decision_at: str,
    intraday_date_only: bool = False,
    trading_days: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Enforce strict `label_known_at <= fit_at < decision_at` (date-only intraday uses `label_known_date <= prev_trading_day(T)`)."""
    fit_s = str(fit_at).strip()
    dec_s = str(decision_at).strip()
    if not fit_s or not dec_s:
        raise ValueError("fit_at and decision_at must be non-empty ISO timestamps/dates")

    if intraday_date_only or (len(fit_s) == 10 and len(dec_s) == 10):
        # Intraday date-only mode: fit for Day T may ONLY use labels confirmed strictly BEFORE Day T!
        if fit_s > dec_s:
            raise ValueError(f"LOOKAHEAD_FIT_TIME: fit_at ({fit_s}) > decision_at ({dec_s})")
        cutoff_date = ""
        if trading_days:
            prev_days = [d for d in sorted(trading_days) if d < fit_s]
            cutoff_date = prev_days[-1] if prev_days else ""
        kept: list[dict[str, Any]] = []
        for s in samples:
            lk = str(s.get("label_known_at") or "")[:10]
            if not lk:
                continue
            if cutoff_date:
                if lk <= cutoff_date:
                    kept.append(s)
            else:
                if lk < fit_s:
                    kept.append(s)
        return kept

    if fit_s >= dec_s:
        raise ValueError(f"LOOKAHEAD_FIT_TIME: fit_at ({fit_s}) must be strictly earlier than decision_at ({dec_s})")

    kept_ts: list[dict[str, Any]] = []
    for s in samples:
        lk = str(s.get("label_known_at") or "").strip()
        if not lk:
            continue
        # Reject date-only label_known_at on same day as intraday fit_at (assume EOD 20:30:00 if time omitted!)
        if len(lk) == 10:
            lk = f"{lk} 20:30:00"
        if lk <= fit_s:
            kept_ts.append(s)
    return kept_ts


# =====================================================================
# 3. Four-arm one-factor scoring ablation (online weights FROZEN!)
# =====================================================================


def score_four_arms_row(row: Mapping[str, Any]) -> dict[str, float]:
    """Compute all 4 one-factor ablation scores on a single pre-filter Main-Board row (pure offline research)."""
    hfq_c = float(row.get("hfq_close") or 0.0)
    hfq_ma5 = float(row.get("hfq_ma5") or 0.0)
    hfq_ma10 = float(row.get("hfq_ma10") or 0.0)
    hfq_ma20 = float(row.get("hfq_ma20") or 0.0)
    hfq_high10 = float(row.get("hfq_high10") or 0.0)
    vol_ratio_5d = float(row.get("vol_ratio_5d") or 0.0)
    tr = float(row.get("turn") or 0.0)
    excess_5d = float(row.get("excess_5d_pct") or 0.0)

    if "orig_score" in row and row["orig_score"] is not None:
        arm0 = round_half_up(float(row["orig_score"]), 1)
    else:
        arm0 = compute_proxy_stock_score(
            hfq_close=hfq_c,
            hfq_ma5=hfq_ma5,
            hfq_ma10=hfq_ma10,
            hfq_ma20=hfq_ma20,
            hfq_high10_close=hfq_high10,
            vol_ratio_5d=vol_ratio_5d,
            turnover_rate_pct=tr,
            excess_5d_pct=excess_5d,
        )

    # Shared turnover_30 & excess_25 components (exact match to compute_proxy_stock_score)
    if 4.0 <= tr <= 15.0:
        tr_score = 20.0
    elif 1.5 <= tr < 4.0:
        tr_score = 5.0 + 15.0 * (tr - 1.5) / 2.5
    elif 15.0 < tr <= 28.0:
        tr_score = 20.0 - 15.0 * (tr - 15.0) / 13.0
    else:
        tr_score = 0.0
    turn_30 = 30.0 * (tr_score / 20.0)
    excess_25 = 25.0 * clamp((excess_5d + 2.0) / 12.0, 0.0, 1.0)

    # Arm 1: Continuous trend & pattern (replaces 0/6/12 & 0/9/18 step cliffs smoothly, same 45-pt budget)
    r20 = ((hfq_c - hfq_ma20) / hfq_ma20) if hfq_ma20 > 0 else -1.0
    r5 = ((hfq_c - hfq_ma5) / hfq_ma5) if hfq_ma5 > 0 else -1.0
    r510 = ((hfq_ma5 - hfq_ma10) / hfq_ma10) if hfq_ma10 > 0 else -1.0
    ma_cont = (
        6.0 * clamp((r20 + 0.02) / 0.06, 0.0, 1.0)
        + 3.0 * clamp((r5 + 0.01) / 0.03, 0.0, 1.0)
        + 3.0 * clamp((r510 + 0.01) / 0.03, 0.0, 1.0)
    )
    b_price = clamp(((hfq_c / hfq_high10) - 0.96) / 0.04, 0.0, 1.0) if hfq_high10 > 0 else 0.0
    b_vol = clamp((vol_ratio_5d - 0.8) / 0.6, 0.0, 1.0)
    b_score = 18.0 * b_price * b_vol
    p_dist = clamp(1.0 - abs(r5 - 0.005) / 0.045, 0.0, 1.0) if hfq_ma5 > 0 else 0.0
    p_vol = clamp((1.25 - vol_ratio_5d) / 0.45, 0.0, 1.0)
    p_score = 18.0 * p_dist * p_vol
    trend_cont_45 = 45.0 * ((ma_cont + max(b_score, p_score)) / 30.0)
    arm1 = round_half_up(clamp(trend_cont_45 + turn_30 + excess_25, 0.0, 100.0), 1)

    # Smooth overextension / chase-high penalty (up to -15 pts)
    pen_ma5 = 8.0 * clamp((r5 - 0.05) / 0.07, 0.0, 1.0)
    pen_ex5 = 7.0 * clamp((excess_5d - 10.0) / 10.0, 0.0, 1.0)
    penalty = pen_ma5 + pen_ex5

    arm2 = round_half_up(clamp(arm0 - penalty, 0.0, 100.0), 1)
    arm3 = round_half_up(clamp(arm1 - penalty, 0.0, 100.0), 1)

    return {
        "arm_0_original": arm0,
        "arm_1_continuous_only": arm1,
        "arm_2_overextension_penalty_only": arm2,
        "arm_3_both": arm3,
    }


# =====================================================================
# 4. Fixed-horizon total return (div-adjusted HFQ) vs actual tradable return
# =====================================================================


def _eval_single_signal_dual(
    *,
    day_idx: int,
    code: str,
    max_buy_price: float,
    days: list[str],
    forward_bars: Mapping[str, Mapping[str, list[Any]]],
    forward_divs: Mapping[str, list[dict[str, Any]]],
    horizon: int,
    fees_cfg: Mapping[str, Any],
    st_change_date: str,
    last_bar_idx_by_code: Mapping[str, int],
    div_by_code_date: Mapping[str, Mapping[str, tuple[float, float]]],
) -> dict[str, Any]:
    """Compute BOTH fixed-horizon div-adjusted total return AND causal T+1->T+1+H tradable return with full status accounting."""
    n_days = len(days)
    c_bars = forward_bars.get(code) or {}
    td = days[day_idx]
    b_t = c_bars.get(td)
    last_seen = last_bar_idx_by_code.get(code, -1)

    # A. Fixed-horizon total return (HFQ close at t -> t+H)
    fixed_ret: float | None = None
    fixed_status = "ok"
    target_fixed_idx = day_idx + horizon
    if target_fixed_idx >= n_days:
        fixed_status = "immature"
    elif last_seen < target_fixed_idx:
        fixed_status = "delisted"
    else:
        b_th = c_bars.get(days[target_fixed_idx])
        if b_t is None or b_th is None or float(b_t[5]) <= 0 or float(b_th[5]) <= 0:
            fixed_status = "missing"
        else:
            fixed_ret = (float(b_th[5]) / float(b_t[5]) - 1.0) * 100.0

    # B. Actual tradable return (T+1 open buy -> T+1+H open sell with limits/suspension/rollover/divs/fees)
    tradable_ret: float | None = None
    tradable_gross_ret: float | None = None
    tradable_status = "ok"
    delayed_sell = False
    unbought_reason = ""

    entry_idx = day_idx + 1
    if entry_idx >= n_days:
        tradable_status = "immature"
    elif last_seen < entry_idx:
        tradable_status = "delisted"
    else:
        entry_td = days[entry_idx]
        b_e = c_bars.get(entry_td)
        if b_e is None:
            tradable_status = "unbought"
            unbought_reason = "missing"
        else:
            flags_e = int(b_e[6])
            open_e = float(b_e[0])
            pc_e = float(b_e[4]) or open_e
            if not (flags_e & BAR_FLAG_TRADABLE):
                tradable_status = "unbought"
                unbought_reason = "suspended"
            elif bool(flags_e & (BAR_FLAG_LIMIT_ST_5PCT | BAR_FLAG_BUY_RISK_WARNING | BAR_FLAG_BUY_RISK_UNKNOWN)):
                tradable_status = "unbought"
                unbought_reason = "risk_blocked"
            else:
                _, lu_e = calc_limit_prices(pc_e, code, is_st=False, trade_date=entry_td, st_change_date=st_change_date)
                slip = float(fees_cfg.get("slippage_one_way_pct", 0.0010))
                if lu_e > 0 and open_e >= lu_e - 1e-6:
                    tradable_status = "unbought"
                    unbought_reason = "limit_up"
                else:
                    sig_close = float(b_t[3]) if b_t is not None else pc_e
                    adj_max = max_buy_price
                    if sig_close > 0 and pc_e > 0 and (sig_close - pc_e) > 0.005 and (0.05 <= pc_e / sig_close < 1.0):
                        adj_max = round_half_up(max_buy_price * (pc_e / sig_close), 2)
                    buy_px = min(round_half_up(open_e * (1.0 + slip), 2), lu_e) if lu_e > 0 else round_half_up(open_e * (1.0 + slip), 2)
                    if adj_max > 0 and buy_px > adj_max + 1e-6:
                        tradable_status = "unbought"
                        unbought_reason = "chase_cap"
                    else:
                        # Bought at buy_px on entry_idx; accumulate dividends across (entry_idx, exit_idx]
                        target_exit_idx = entry_idx + horizon
                        if target_exit_idx >= n_days:
                            tradable_status = "immature"
                        elif last_seen < target_exit_idx:
                            tradable_status = "delisted"
                        else:
                            shares_mult = 1.0
                            cash_div_per_orig = 0.0
                            c_divs = div_by_code_date.get(code) or {}
                            exit_px: float | None = None
                            for k_idx in range(entry_idx + 1, n_days):
                                k_td = days[k_idx]
                                if k_td in c_divs:
                                    cd, sd = c_divs[k_td]
                                    if cd > 0:
                                        cash_div_per_orig += shares_mult * cd
                                    if sd > 0:
                                        shares_mult *= 1.0 + sd
                                if k_idx < target_exit_idx:
                                    continue
                                bk = c_bars.get(k_td)
                                if bk is None:
                                    if k_idx > last_seen:
                                        tradable_status = "delisted"
                                        break
                                    delayed_sell = True
                                    continue
                                fk = int(bk[6])
                                if not (fk & BAR_FLAG_TRADABLE) or bool(fk & BAR_FLAG_LIMIT_UNKNOWN):
                                    delayed_sell = True
                                    continue
                                op_k = float(bk[0])
                                pc_k = float(bk[4]) or op_k
                                is_st_k = bool(fk & BAR_FLAG_LIMIT_ST_5PCT)
                                ld_k, lu_k = calc_limit_prices(pc_k, code, is_st=is_st_k, trade_date=k_td, st_change_date=st_change_date)
                                if ld_k > 0 and op_k <= ld_k + 1e-6:
                                    delayed_sell = True
                                    continue
                                px = max(round_half_up(op_k * (1.0 - slip), 2), ld_k) if ld_k > 0 else round_half_up(op_k * (1.0 - slip), 2)
                                if lu_k > 0:
                                    px = min(px, lu_k)
                                exit_px = px
                                break

                            if exit_px is not None:
                                # Fee-adjusted return on a reference 10,000 RMB notional (proportional rates + stamp duty)
                                gross_ratio = ((shares_mult * exit_px + cash_div_per_orig) / buy_px) - 1.0
                                tradable_gross_ret = gross_ratio * 100.0
                                r_buy = float(fees_cfg.get("commission_rate", 0.00025)) + float(fees_cfg.get("transfer_fee_rate", 0.00001))
                                r_sell = (
                                    float(fees_cfg.get("commission_rate", 0.00025))
                                    + float(fees_cfg.get("transfer_fee_rate", 0.00001))
                                    + float(fees_cfg.get("sell_stamp_duty_rate", 0.0005))
                                )
                                net_in = buy_px * (1.0 + r_buy)
                                net_out = shares_mult * exit_px * (1.0 - r_sell) + cash_div_per_orig
                                tradable_ret = ((net_out / net_in) - 1.0) * 100.0
                                tradable_status = "ok"
                            elif tradable_status == "ok":
                                tradable_status = "immature" if last_seen >= n_days - 1 else "delisted"

    return {
        "fixed_ret": fixed_ret,
        "fixed_status": fixed_status,
        "tradable_ret": tradable_ret,
        "tradable_gross_ret": tradable_gross_ret,
        "tradable_status": tradable_status,
        "delayed_sell": delayed_sell,
        "unbought_reason": unbought_reason,
    }


def _build_research_lookup_helpers(
    days: list[str],
    forward_bars: Mapping[str, Mapping[str, list[Any]]],
    forward_divs: Mapping[str, list[dict[str, Any]]],
) -> tuple[dict[str, int], dict[str, int], dict[str, dict[str, tuple[float, float]]]]:
    day_to_idx = {d: i for i, d in enumerate(days)}
    last_bar_idx_by_code: dict[str, int] = {}
    for code, bmap in forward_bars.items():
        if bmap:
            idxs = [day_to_idx[d] for d in bmap.keys() if d in day_to_idx]
            last_bar_idx_by_code[code] = max(idxs) if idxs else -1
        else:
            last_bar_idx_by_code[code] = -1
    div_by_code_date: dict[str, dict[str, tuple[float, float]]] = {}
    for code, dlist in forward_divs.items():
        m: dict[str, tuple[float, float]] = {}
        for ev in dlist or []:
            ex_d = str(ev.get("ex_dividend_date") or "")[:10]
            if ex_d:
                m[ex_d] = (float(ev.get("cash_div_per_share") or 0.0), float(ev.get("stock_div_per_share") or 0.0))
        if m:
            div_by_code_date[code] = m
    return day_to_idx, last_bar_idx_by_code, div_by_code_date


def evaluate_forward_returns_dual(
    signals: list[Mapping[str, Any]],
    *,
    days: list[str],
    forward_bars: Mapping[str, Mapping[str, list[Any]]],
    forward_divs: Mapping[str, list[dict[str, Any]]],
    horizon: int = 5,
    account_cfg: Mapping[str, Any] | None = None,
    _helpers: tuple[dict[str, int], dict[str, int], dict[str, dict[str, tuple[float, float]]]] | None = None,
    _cache: dict[tuple[int, str, float], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Aggregate fixed-horizon div-adjusted total return vs actual tradable return with full explicit status counts."""
    cfg = account_cfg if account_cfg is not None else load_account_config()
    fees_cfg = cfg["fees"]
    st_change_date = str((cfg.get("rules") or {}).get("st_limit_change_date") or "2026-07-06")
    day_to_idx, last_bar_idx_by_code, div_by_code_date = (
        _helpers if _helpers is not None else _build_research_lookup_helpers(days, forward_bars, forward_divs)
    )

    fixed_vals: list[float] = []
    trad_vals: list[float] = []
    trad_gross_vals: list[float] = []
    unbought_count = 0
    unbought_by_reason: dict[str, int] = {}
    delayed_sell_count = 0
    immature_count = 0
    delisted_count = 0
    missing_data_count = 0

    for sig in signals:
        td = str(sig["date"])
        code = str(sig["code"])
        max_buy = round_half_up(float(sig.get("max_buy_price") or 0.0), 2)
        d_idx = day_to_idx.get(td)
        if d_idx is None:
            missing_data_count += 1
            continue
        ck = (d_idx, code, max_buy)
        if _cache is not None and ck in _cache:
            ev = _cache[ck]
        else:
            ev = _eval_single_signal_dual(
                day_idx=d_idx,
                code=code,
                max_buy_price=max_buy,
                days=days,
                forward_bars=forward_bars,
                forward_divs=forward_divs,
                horizon=horizon,
                fees_cfg=fees_cfg,
                st_change_date=st_change_date,
                last_bar_idx_by_code=last_bar_idx_by_code,
                div_by_code_date=div_by_code_date,
            )
            if _cache is not None:
                _cache[ck] = ev

        if ev["fixed_ret"] is not None:
            fixed_vals.append(ev["fixed_ret"])
        elif ev["fixed_status"] == "immature":
            immature_count += 1
        elif ev["fixed_status"] == "delisted":
            delisted_count += 1
        else:
            missing_data_count += 1

        if ev["tradable_ret"] is not None:
            trad_vals.append(ev["tradable_ret"])
            trad_gross_vals.append(ev["tradable_gross_ret"])
            if ev["delayed_sell"]:
                delayed_sell_count += 1
        elif ev["tradable_status"] == "unbought":
            unbought_count += 1
            r = ev["unbought_reason"] or "other"
            unbought_by_reason[r] = unbought_by_reason.get(r, 0) + 1
        elif ev["tradable_status"] == "immature" and ev["fixed_status"] != "immature":
            immature_count += 1
        elif ev["tradable_status"] == "delisted" and ev["fixed_status"] != "delisted":
            delisted_count += 1

    def _agg(vals: list[float]) -> dict[str, Any]:
        if not vals:
            return {"evaluable_count": 0, "mean_pct": None, "median_pct": None, "win_rate_pct": None}
        s = sorted(vals)
        wins = sum(1 for v in s if v > 0)
        return {
            "evaluable_count": len(s),
            "mean_pct": round(sum(s) / len(s), 4),
            "median_pct": _quantile(s, 0.50),
            "win_rate_pct": round(wins / len(s) * 100.0, 2),
        }

    return {
        "total_signals": len(signals),
        "horizon_days": horizon,
        "fixed_horizon": _agg(fixed_vals),
        "actual_tradable": _agg(trad_vals),
        "actual_tradable_gross": _agg(trad_gross_vals),
        "unbought_count": unbought_count,
        "unbought_by_reason": unbought_by_reason,
        "delayed_sell_count": delayed_sell_count,
        "immature_count": immature_count,
        "delisted_count": delisted_count,
        "missing_data_count": missing_data_count,
    }


# =====================================================================
# 5. Four-arm ablation, Rank IC, turnover isolation & 100-seed baselines
# =====================================================================


def _compute_daily_rank_ic_series(
    days_subset: list[str],
    scored_by_day: Mapping[str, list[dict[str, Any]]],
    *,
    score_key: str,
    days_all: list[str],
    forward_bars: Mapping[str, Mapping[str, list[Any]]],
    horizon: int,
    min_orig_score: float | None = None,
) -> dict[str, Any]:
    day_to_idx = {d: i for i, d in enumerate(days_all)}
    ics: list[float] = []
    skipped_zero_var = 0
    for td in days_subset:
        idx = day_to_idx.get(td)
        if idx is None or idx + horizon >= len(days_all):
            continue
        td_h = days_all[idx + horizon]
        xs: list[float] = []
        ys: list[float] = []
        for row in scored_by_day.get(td) or []:
            if min_orig_score is not None and float(row["arm_0_original"]) < min_orig_score:
                continue
            c = str(row["code"])
            cb = forward_bars.get(c)
            if not cb:
                continue
            bt = cb.get(td)
            bh = cb.get(td_h)
            if bt is None or bh is None or float(bt[5]) <= 0 or float(bh[5]) <= 0:
                continue
            xs.append(float(row[score_key]))
            ys.append((float(bh[5]) / float(bt[5]) - 1.0) * 100.0)
        if len(xs) < 2:
            continue
        ic = spearman_rank_ic(xs, ys)
        if ic is None:
            skipped_zero_var += 1
        else:
            ics.append(ic)
    if not ics:
        return {"valid_days": 0, "skipped_zero_var": skipped_zero_var, "mean_ic": None, "std_ic": None, "icir": None, "pos_rate_pct": None}
    mean_ic = sum(ics) / len(ics)
    var = sum((v - mean_ic) ** 2 for v in ics) / len(ics)
    std_ic = math.sqrt(var)
    icir = (mean_ic / std_ic) if std_ic > 1e-12 else None
    pos_rate = sum(1 for v in ics if v > 0) / len(ics) * 100.0
    return {
        "valid_days": len(ics),
        "skipped_zero_var": skipped_zero_var,
        "mean_ic": round(mean_ic, 4),
        "std_ic": round(std_ic, 4),
        "icir": round(icir, 4) if icir is not None else None,
        "pos_rate_pct": round(pos_rate, 2),
    }


def _build_scored_cache(research: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    pre_filter = research.get("pre_filter_by_day") or {}
    out: dict[str, list[dict[str, Any]]] = {}
    for td, rows in pre_filter.items():
        day_out: list[dict[str, Any]] = []
        for r in rows:
            sc = score_four_arms_row(r)
            day_out.append(
                {
                    "code": str(r["code"]),
                    "amount": float(r.get("amount") or 0.0),
                    "max_buy_price": float(r.get("max_buy_price") or 0.0),
                    "turn": float(r.get("turn") or 0.0),
                    "vol_ratio_5d": float(r.get("vol_ratio_5d") or 0.0),
                    "excess_5d_pct": float(r.get("excess_5d_pct") or 0.0),
                    **sc,
                }
            )
        out[str(td)] = day_out
    return out


def run_four_arm_ablation_and_baselines(
    research: Mapping[str, Any],
    *,
    horizon: int = 5,
    min_score_threshold: float = 72.0,
    top_k: int = 5,
    seeds: int = 100,
    account_cfg: Mapping[str, Any] | None = None,
    days_subset: list[str] | None = None,
    _scored_cache: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Run 4-arm one-factor ablation + top-71/72 turnover isolation + in-pool shuffle & pre-filter random/pure-turnover baselines."""
    days_all = list(research.get("days") or [])
    eval_days = list(days_subset) if days_subset is not None else list(days_all)
    fwd_bars = research.get("forward_bars") or {}
    fwd_divs = research.get("forward_divs") or {}
    scored = _scored_cache if _scored_cache is not None else _build_scored_cache(research)
    helpers = _build_research_lookup_helpers(days_all, fwd_bars, fwd_divs)
    eval_cache: dict[tuple[int, str, float], dict[str, Any]] = {}

    arms_out: dict[str, Any] = {}
    for arm in ARM_NAMES:
        sigs: list[dict[str, Any]] = []
        for td in eval_days:
            rows = [r for r in (scored.get(td) or []) if r[arm] >= min_score_threshold]
            rows.sort(key=lambda r: (-r[arm], -r["amount"], r["code"]))
            for r in rows[:top_k]:
                sigs.append({"date": td, "code": r["code"], "max_buy_price": r["max_buy_price"]})
        dual = evaluate_forward_returns_dual(
            sigs,
            days=days_all,
            forward_bars=fwd_bars,
            forward_divs=fwd_divs,
            horizon=horizon,
            account_cfg=account_cfg,
            _helpers=helpers,
            _cache=eval_cache,
        )
        ic_full = _compute_daily_rank_ic_series(
            eval_days, scored, score_key=arm, days_all=days_all, forward_bars=fwd_bars, horizon=horizon
        )
        ic_pool = _compute_daily_rank_ic_series(
            eval_days,
            scored,
            score_key=arm,
            days_all=days_all,
            forward_bars=fwd_bars,
            horizon=horizon,
            min_orig_score=min_score_threshold,
        )
        arms_out[arm] = {
            "arm": arm,
            "label": ARM_LABELS[arm],
            "returns": dual,
            "rank_ic_prefilter": ic_full,
            "rank_ic_in_pool": ic_pool,
        }

    # Top-71/72 turnover isolation: inside orig_score >= 71.0 pool, compare score-sorted vs pure-amount-sorted vs reverse-score
    iso_modes = {
        "score_desc_then_amount": lambda rows: sorted(rows, key=lambda r: (-r["arm_0_original"], -r["amount"], r["code"])),
        "pure_amount_desc_inside_ge71": lambda rows: sorted(rows, key=lambda r: (-r["amount"], r["code"])),
        "score_asc_inside_ge71": lambda rows: sorted(rows, key=lambda r: (r["arm_0_original"], -r["amount"], r["code"])),
    }
    top71_iso: dict[str, Any] = {}
    for m_name, sorter in iso_modes.items():
        sigs = []
        for td in eval_days:
            pool71 = [r for r in (scored.get(td) or []) if r["arm_0_original"] >= 71.0]
            for r in sorter(pool71)[:top_k]:
                sigs.append({"date": td, "code": r["code"], "max_buy_price": r["max_buy_price"]})
        top71_iso[m_name] = evaluate_forward_returns_dual(
            sigs,
            days=days_all,
            forward_bars=fwd_bars,
            forward_divs=fwd_divs,
            horizon=horizon,
            account_cfg=account_cfg,
            _helpers=helpers,
            _cache=eval_cache,
        )

    # Pre-filter pure-turnover baseline (NO score filter at all, pure amount top-K on full compliant Main Board pool)
    pure_turn_sigs: list[dict[str, Any]] = []
    for td in eval_days:
        rows = sorted(scored.get(td) or [], key=lambda r: (-r["amount"], r["code"]))
        for r in rows[:top_k]:
            pure_turn_sigs.append({"date": td, "code": r["code"], "max_buy_price": r["max_buy_price"]})
    prefilter_pure_turnover = evaluate_forward_returns_dual(
        pure_turn_sigs,
        days=days_all,
        forward_bars=fwd_bars,
        forward_divs=fwd_divs,
        horizon=horizon,
        account_cfg=account_cfg,
        _helpers=helpers,
        _cache=eval_cache,
    )

    # 100-seed in-pool shuffle vs pre-filter full-universe random baselines
    in_pool_fixed_means: list[float] = []
    in_pool_trad_means: list[float] = []
    prefilter_rand_fixed_means: list[float] = []
    prefilter_rand_trad_means: list[float] = []

    day_pools_72 = {td: [r for r in (scored.get(td) or []) if r["arm_0_original"] >= min_score_threshold] for td in eval_days}
    day_pools_all = {td: list(scored.get(td) or []) for td in eval_days}

    for seed in range(max(1, int(seeds))):
        rng_in = random.Random(10000 + seed)
        sigs_in: list[dict[str, Any]] = []
        for td in eval_days:
            p72 = day_pools_72[td]
            if not p72:
                continue
            chosen = p72 if len(p72) <= top_k else rng_in.sample(p72, top_k)
            for r in chosen:
                sigs_in.append({"date": td, "code": r["code"], "max_buy_price": r["max_buy_price"]})
        ev_in = evaluate_forward_returns_dual(
            sigs_in,
            days=days_all,
            forward_bars=fwd_bars,
            forward_divs=fwd_divs,
            horizon=horizon,
            account_cfg=account_cfg,
            _helpers=helpers,
            _cache=eval_cache,
        )
        if ev_in["fixed_horizon"]["mean_pct"] is not None:
            in_pool_fixed_means.append(ev_in["fixed_horizon"]["mean_pct"])
        if ev_in["actual_tradable"]["mean_pct"] is not None:
            in_pool_trad_means.append(ev_in["actual_tradable"]["mean_pct"])

        rng_all = random.Random(20000 + seed)
        sigs_all: list[dict[str, Any]] = []
        for td in eval_days:
            pall = day_pools_all[td]
            if not pall:
                continue
            chosen = pall if len(pall) <= top_k else rng_all.sample(pall, top_k)
            for r in chosen:
                sigs_all.append({"date": td, "code": r["code"], "max_buy_price": r["max_buy_price"]})
        ev_all = evaluate_forward_returns_dual(
            sigs_all,
            days=days_all,
            forward_bars=fwd_bars,
            forward_divs=fwd_divs,
            horizon=horizon,
            account_cfg=account_cfg,
            _helpers=helpers,
            _cache=eval_cache,
        )
        if ev_all["fixed_horizon"]["mean_pct"] is not None:
            prefilter_rand_fixed_means.append(ev_all["fixed_horizon"]["mean_pct"])
        if ev_all["actual_tradable"]["mean_pct"] is not None:
            prefilter_rand_trad_means.append(ev_all["actual_tradable"]["mean_pct"])

    # Raw factor Rank IC on full pre-filter universe
    factor_ics = {
        "turnover_rate": _compute_daily_rank_ic_series(eval_days, scored, score_key="turn", days_all=days_all, forward_bars=fwd_bars, horizon=horizon),
        "vol_ratio_5d": _compute_daily_rank_ic_series(eval_days, scored, score_key="vol_ratio_5d", days_all=days_all, forward_bars=fwd_bars, horizon=horizon),
        "excess_5d_pct": _compute_daily_rank_ic_series(eval_days, scored, score_key="excess_5d_pct", days_all=days_all, forward_bars=fwd_bars, horizon=horizon),
        "amount_yuan": _compute_daily_rank_ic_series(eval_days, scored, score_key="amount", days_all=days_all, forward_bars=fwd_bars, horizon=horizon),
    }

    return {
        "horizon_days": horizon,
        "min_score_threshold": min_score_threshold,
        "top_k": top_k,
        "eval_days_count": len(eval_days),
        "arms": arms_out,
        "raw_factor_rank_ic": factor_ics,
        "top_71_turnover_isolation": top71_iso,
        "baselines": {
            "single_market_path_note": "注：随机对照的所有种子均运行在同一个历史市场单一市场路径上，分位区间仅反映横截面选股离散度，不代表多周期独立市场实现。",
            "in_pool_shuffle": {
                "seeds": max(1, int(seeds)),
                "fixed_horizon_mean_pct": _summarize_distribution(in_pool_fixed_means),
                "actual_tradable_mean_pct": _summarize_distribution(in_pool_trad_means),
            },
            "prefilter_random": {
                "seeds": max(1, int(seeds)),
                "fixed_horizon_mean_pct": _summarize_distribution(prefilter_rand_fixed_means),
                "actual_tradable_mean_pct": _summarize_distribution(prefilter_rand_trad_means),
            },
            "prefilter_pure_turnover": prefilter_pure_turnover,
        },
    }


# =====================================================================
# 6. Timestamp-purged rolling walk-forward + frozen unseen holdout tail
# =====================================================================


def _fit_arm_on_purged_window(
    *,
    train_days: list[str],
    fit_day: str,
    days_all: list[str],
    scored: Mapping[str, list[dict[str, Any]]],
    forward_bars: Mapping[str, Mapping[str, list[Any]]],
    horizon: int,
) -> tuple[str, dict[str, float | None]]:
    """Select best arm strictly using labels whose label_known_at <= prev_trading_day(fit_day) (zero lookahead!)."""
    day_to_idx = {d: i for i, d in enumerate(days_all)}
    # Build sample records with explicit decision_at & label_known_at (T+horizon 20:30:00)
    raw_day_samples = []
    for td in train_days:
        i = day_to_idx.get(td)
        if i is None or i + horizon >= len(days_all):
            continue
        label_day = days_all[i + horizon]
        raw_day_samples.append(
            {
                "trade_date": td,
                "decision_at": f"{td} 14:30:00",
                "label_known_at": f"{label_day} 20:30:00",
            }
        )
    purged = filter_purged_training_samples(
        raw_day_samples,
        fit_at=f"{fit_day} 14:25:00",
        decision_at=f"{fit_day} 14:30:00",
    )
    purged_days = [s["trade_date"] for s in purged]

    arm_scores: dict[str, float | None] = {}
    best_arm = ARM_NAMES[0]
    best_ic = -999.0
    for arm in ARM_NAMES:
        ic_rep = _compute_daily_rank_ic_series(
            purged_days, scored, score_key=arm, days_all=days_all, forward_bars=forward_bars, horizon=horizon
        )
        val = ic_rep["mean_ic"]
        arm_scores[arm] = val
        if val is not None and val > best_ic:
            best_ic = val
            best_arm = arm
    return best_arm, arm_scores


def verify_future_label_tamper_invariance(
    research: Mapping[str, Any],
    *,
    fit_idx: int,
    horizon: int = 5,
    top_k: int = 5,
) -> dict[str, Any]:
    """Mutate ALL forward bars after fit_idx and verify pre-fit selection, rankings & orders are 100% identical."""
    days = list(research.get("days") or [])
    if fit_idx <= horizon + 2 or fit_idx >= len(days) - 1:
        raise ValueError(f"fit_idx={fit_idx} out of safe range for len(days)={len(days)}, horizon={horizon}")
    fit_day = days[fit_idx]
    train_days = days[:fit_idx]
    scored = _build_scored_cache(research)

    arm_a, ic_a = _fit_arm_on_purged_window(
        train_days=train_days,
        fit_day=fit_day,
        days_all=days,
        scored=scored,
        forward_bars=research.get("forward_bars") or {},
        horizon=horizon,
    )
    rank_a = [
        r["code"]
        for r in sorted(scored.get(fit_day) or [], key=lambda x: (-x[arm_a], -x["amount"], x["code"]))[:top_k]
    ]

    # Aggressively corrupt EVERY bar on date >= fit_day (so any same-day 20:30 or future leak blows up!)
    tampered_fwd = copy.deepcopy(research.get("forward_bars") or {})
    for code, bmap in tampered_fwd.items():
        for td, row in bmap.items():
            if td >= fit_day:
                # Invert/explode HFQ close & OHLC
                row[0] = round(float(row[0]) * 3.7 + 19.0, 2)
                row[3] = round(float(row[3]) * 0.15 + 0.01, 2)
                row[5] = round(float(row[5]) * 0.01 + (99.0 if int(code[-1]) % 2 == 0 else 0.001), 6)

    arm_b, ic_b = _fit_arm_on_purged_window(
        train_days=train_days,
        fit_day=fit_day,
        days_all=days,
        scored=scored,
        forward_bars=tampered_fwd,
        horizon=horizon,
    )
    rank_b = [
        r["code"]
        for r in sorted(scored.get(fit_day) or [], key=lambda x: (-x[arm_b], -x["amount"], x["code"]))[:top_k]
    ]

    return {
        "fit_day": fit_day,
        "horizon_days": horizon,
        "selected_arm_orig": arm_a,
        "selected_arm_tampered": arm_b,
        "ic_orig": ic_a,
        "ic_tampered": ic_b,
        "pre_fit_rankings_identical": rank_a == rank_b,
        "invariant": (arm_a == arm_b and ic_a == ic_b and rank_a == rank_b),
    }


def run_purged_walkforward_audit(
    research: Mapping[str, Any],
    *,
    horizon: int = 5,
    holdout_ratio: float = 0.25,
    min_score_threshold: float = 72.0,
    top_k: int = 5,
    account_cfg: Mapping[str, Any] | None = None,
    _scored_cache: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Rolling purged walk-forward on development segment + single-shot frozen evaluation on untouched final holdout tail."""
    days = list(research.get("days") or [])
    n = len(days)
    if n < 15:
        raise ValueError("研究区间交易日过少，无法切分开发段与独立末段样本外")
    holdout_len = max(horizon + 3, int(round(n * holdout_ratio)))
    split_idx = max(horizon + 5, n - holdout_len)
    dev_days = days[:split_idx]
    holdout_days = days[split_idx:]
    scored = _scored_cache if _scored_cache is not None else _build_scored_cache(research)
    fwd_bars = research.get("forward_bars") or {}
    fwd_divs = research.get("forward_divs") or {}
    helpers = _build_research_lookup_helpers(days, fwd_bars, fwd_divs)
    eval_cache: dict[tuple[int, str, float], dict[str, Any]] = {}

    # 3 rolling folds strictly inside dev_days (each fold purges label_known_at > val_start 14:25)
    folds: list[dict[str, Any]] = []
    fold_count = 3 if len(dev_days) >= 36 else 1
    if fold_count == 1:
        val_starts = [max(horizon + 2, len(dev_days) // 2)]
    else:
        step = max(horizon + 2, (len(dev_days) - (horizon + 6)) // (fold_count + 1))
        val_starts = [horizon + 6 + step * k for k in range(fold_count)]
        val_starts = [s for s in val_starts if s < len(dev_days) - 2]

    for fi, vs in enumerate(val_starts):
        ve = val_starts[fi + 1] if fi + 1 < len(val_starts) else len(dev_days)
        val_days = dev_days[vs:ve]
        if not val_days:
            continue
        fit_day = val_days[0]
        sel_arm, train_ics = _fit_arm_on_purged_window(
            train_days=dev_days[:vs],
            fit_day=fit_day,
            days_all=days,
            scored=scored,
            forward_bars=fwd_bars,
            horizon=horizon,
        )
        val_ic = _compute_daily_rank_ic_series(
            val_days, scored, score_key=sel_arm, days_all=days, forward_bars=fwd_bars, horizon=horizon
        )
        folds.append(
            {
                "fold": fi + 1,
                "fit_at": f"{fit_day} 14:25:00",
                "val_start": val_days[0],
                "val_end": val_days[-1],
                "val_days": len(val_days),
                "selected_arm": sel_arm,
                "train_purged_ics": train_ics,
                "val_rank_ic": val_ic,
            }
        )

    # Freeze winner strictly from development window BEFORE ever touching holdout_days!
    selected_arm_on_dev, dev_final_ics = _fit_arm_on_purged_window(
        train_days=dev_days,
        fit_day=holdout_days[0],
        days_all=days,
        scored=scored,
        forward_bars=fwd_bars,
        horizon=horizon,
    )

    # Evaluate frozen selected arm + original arm ONCE on untouched final holdout tail
    holdout_results: dict[str, Any] = {}
    for arm in sorted({selected_arm_on_dev, "arm_0_original"}):
        sigs = []
        for td in holdout_days:
            rows = [r for r in (scored.get(td) or []) if r[arm] >= min_score_threshold]
            rows.sort(key=lambda r: (-r[arm], -r["amount"], r["code"]))
            for r in rows[:top_k]:
                sigs.append({"date": td, "code": r["code"], "max_buy_price": r["max_buy_price"]})
        holdout_results[arm] = {
            "arm": arm,
            "label": ARM_LABELS[arm],
            "rank_ic_prefilter": _compute_daily_rank_ic_series(
                holdout_days, scored, score_key=arm, days_all=days, forward_bars=fwd_bars, horizon=horizon
            ),
            "returns": evaluate_forward_returns_dual(
                sigs,
                days=days,
                forward_bars=fwd_bars,
                forward_divs=fwd_divs,
                horizon=horizon,
                account_cfg=account_cfg,
                _helpers=helpers,
                _cache=eval_cache,
            ),
        }

    return {
        "horizon_days": horizon,
        "dev_days": dev_days,
        "holdout_days": holdout_days,
        "folds": folds,
        "dev_purged_ics_at_freeze": dev_final_ics,
        "selected_arm_on_dev": selected_arm_on_dev,
        "holdout_frozen_eval": holdout_results[selected_arm_on_dev],
        "holdout_original_eval": holdout_results["arm_0_original"],
    }


# =====================================================================
# 7. Markdown Report Renderer (Zero AI clichés, plain quant language)
# =====================================================================


def _fmt_opt(val: float | None, suffix: str = "", digits: int = 2) -> str:
    if val is None:
        return "--"
    return f"{val:+.{digits}f}{suffix}" if suffix == "%" else f"{val:.{digits}f}{suffix}"


def format_factor_audit_markdown(
    *,
    build_id: str,
    strategy_rule_version: str,
    four_cell_synthetic: Mapping[str, Any],
    four_cell_real: Mapping[str, Any] | None,
    walkforward: Mapping[str, Any],
    ablation: Mapping[str, Any],
    tamper_check: Mapping[str, Any],
    extra_params: Mapping[str, Any] | None = None,
) -> str:
    """Render concise, evidence-grounded `data/reports/factor_audit_latest.md` keeping online weights frozen."""
    lines: list[str] = [
        "# 因子审计、四格时点归因与样本外消融报告",
        "",
        "> [!IMPORTANT]",
        "> **线上选股权重保持冻结**：本报告仅基于本地离线研究库运行，未改动 `config/settings.json` 中的任何线上打分权重；请在审阅下方真实数据结果后再决定是否调参。",
        "> 含收盘决策按同收盘成交的格子（A/B/C）仅作研究对照，不作为实盘可执行收益依据；所有策略演示均不构成任何证券投资建议。",
        "",
        "## 1. 实验参数日志",
        "",
        f"- 回测包与研究库版本 (`build_id`): `{build_id}`",
        f"- 策略规则版本 (`strategy_rule_version`): `{strategy_rule_version}`",
        f"- 前向持有窗口 (`horizon`): `{ablation['horizon_days']}` 交易日",
        f"- 候选门槛 / 每日取前 K: `{ablation['min_score_threshold']}` 分 / 前 `{ablation['top_k']}` 只",
        f"- 随机种子数: `{ablation['baselines']['prefilter_random']['seeds']}`",
        f"- 开发段 / 独立末段样本外切分: `{walkforward['dev_days'][0]} ~ {walkforward['dev_days'][-1]}` ({len(walkforward['dev_days'])}日) / `{walkforward['holdout_days'][0]} ~ {walkforward['holdout_days'][-1]}` ({len(walkforward['holdout_days'])}日)",
        f"- 未来标签篡改不变性校验 (`fit_day={tamper_check['fit_day']}`): `{'PASS' if tamper_check['invariant'] else 'FAIL'}`",
    ]
    if extra_params:
        for k, v in extra_params.items():
            lines.append(f"- {k}: `{v}`")

    lines.extend(
        [
            "",
            "## 2. 四格买卖时点归因与合成真值验收",
            "",
            f"- 两组合成真值 + 含费限价复测总状态: `{'PASS' if four_cell_synthetic['ok'] else 'FAIL'}`",
            "",
            "| 合成用例 | A(收盘/收盘) | B(开盘/收盘) | C(收盘/开盘) | D(开盘/开盘·可执行) | 买入贡献(B-A) | 卖出贡献(C-A) | 交互项 | 总差(D-A) |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for label, case in (
        ("现金充足(1500元/1手)", four_cell_synthetic["case_sufficient_cash"]),
        ("现金1000元(11元锁不住1手)", four_cell_synthetic["case_cash_1000"]),
        ("含项目费率与主板±10%限价(8000元)", four_cell_synthetic["case_project_fees_and_limits"]),
    ):
        cc = case["cells"]
        dc = case["decomposition"]
        lines.append(
            f"| {label} | {cc['A']['pnl']:+.2f} | {cc['B']['pnl']:+.2f} | {cc['C']['pnl']:+.2f} | {cc['D']['pnl']:+.2f} "
            f"| {dc['entry_effect']:+.2f} | {dc['exit_effect']:+.2f} | {dc['interaction']:+.2f} | {dc['total_gap']:+.2f} |"
        )

    if four_cell_real:
        cc = four_cell_real["cells"]
        dc = four_cell_real["decomposition"]
        lines.extend(
            [
                "",
                f"### 真实 13 个月历史包四格归因（初始本金 `{four_cell_real['initial_capital']:.0f}` 元，含真实费率与滑点）",
                "",
                "| 格子 | 口径说明 | 累计收益 | 最大回撤 | 买/卖笔数 | 手续费(元) | 期末权益(元) |",
                "| :--- | :--- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for k in ("A", "B", "C", "D"):
            c = cc[k]
            lines.append(
                f"| {k} | {c['label']} | {c['total_return_pct']:+.2f}% | {c['max_drawdown_pct']:.2f}% | {c['total_buys']}/{c['total_sells']} | {c['total_fees_paid']:.2f} | {c['final_equity']:.2f} |"
            )
        lines.append(
            f"\n- 收益差分解：买入时点贡献 `{dc['entry_effect_pct']:+.2f}%`（`{dc['entry_effect']:+.2f}` 元），卖出时点贡献 `{dc['exit_effect_pct']:+.2f}%`（`{dc['exit_effect']:+.2f}` 元），交互项 `{dc['interaction_pct']:+.2f}%`（`{dc['interaction']:+.2f}` 元），总差 D-A `{dc['total_gap_pct']:+.2f}%`（`{dc['total_gap']:+.2f}` 元）。"
        )

    lines.extend(
        [
            "",
            "## 3. 四组单变量消融对照与平均秩 Rank IC（全期评分前合规主板池）",
            "",
            "| 方案 | 全池平均秩 IC (ICIR) | 池内(≥72) IC | 固定期含权均收益 | 实际可交易均收益 | 信号数 | 未买 | 延卖 | 未成熟/退市/缺数 |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for arm in ARM_NAMES:
        a = ablation["arms"][arm]
        ic_f = a["rank_ic_prefilter"]
        ic_p = a["rank_ic_in_pool"]
        r = a["returns"]
        ic_f_txt = f"{_fmt_opt(ic_f['mean_ic'], digits=4)} ({_fmt_opt(ic_f['icir'], digits=2)})"
        ic_p_txt = _fmt_opt(ic_p["mean_ic"], digits=4)
        lines.append(
            f"| {a['label']} | {ic_f_txt} | {ic_p_txt} | {_fmt_opt(r['fixed_horizon']['mean_pct'], '%')} | {_fmt_opt(r['actual_tradable']['mean_pct'], '%')} "
            f"| {r['total_signals']} | {r['unbought_count']} | {r['delayed_sell_count']} | {r['immature_count']}/{r['delisted_count']}/{r['missing_data_count']} |"
        )

    lines.extend(
        [
            "",
            "### 单因子原始平均秩 Rank IC（评分前全主板合规池）",
            "",
            "| 原始因子 | 有效交易日 | 平均秩 IC | IC 标准差 | ICIR | 正 IC 占比 |",
            "| :--- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for fk, fv in ablation["raw_factor_rank_ic"].items():
        lines.append(
            f"| `{fk}` | {fv['valid_days']} | {_fmt_opt(fv['mean_ic'], digits=4)} | {_fmt_opt(fv['std_ic'], digits=4)} | {_fmt_opt(fv['icir'], digits=2)} | {_fmt_opt(fv['pos_rate_pct'], '%')} |"
        )

    lines.extend(
        [
            "",
            "## 4. 71分以上成交额剥离 & 池内重排 vs 评分前全池对照",
            "",
            f"> {ablation['baselines']['single_market_path_note']}",
            "",
            "| 对照基线 | 固定期含权均收益 (中位 / P10~P90) | 实际可交易均收益 (中位 / P10~P90) | 样本/未买/延卖 |",
            "| :--- | :--- | :--- | :--- |",
        ]
    )
    for b_label, b_obj in (
        (f"池内重排(≥72分内随机, {ablation['baselines']['in_pool_shuffle']['seeds']}种子)", ablation["baselines"]["in_pool_shuffle"]),
        (f"评分前全主板池随机({ablation['baselines']['prefilter_random']['seeds']}种子)", ablation["baselines"]["prefilter_random"]),
    ):
        fm = b_obj["fixed_horizon_mean_pct"]
        tm = b_obj["actual_tradable_mean_pct"]
        lines.append(
            f"| {b_label} | {_fmt_opt(fm['median'], '%')} ({_fmt_opt(fm['p10'], '%')} ~ {_fmt_opt(fm['p90'], '%')}) "
            f"| {_fmt_opt(tm['median'], '%')} ({_fmt_opt(tm['p10'], '%')} ~ {_fmt_opt(tm['p90'], '%')}) | {b_obj['seeds']} 种子 |"
        )
    pt = ablation["baselines"]["prefilter_pure_turnover"]
    lines.append(
        f"| 评分前全主板纯成交额前K | {_fmt_opt(pt['fixed_horizon']['mean_pct'], '%')} | {_fmt_opt(pt['actual_tradable']['mean_pct'], '%')} "
        f"| {pt['total_signals']}/{pt['unbought_count']}/{pt['delayed_sell_count']} |"
    )
    for iso_k, iso_label in (
        ("score_desc_then_amount", "≥71分池内：按原分降序(同分按成交额)"),
        ("pure_amount_desc_inside_ge71", "≥71分池内：剥离打分纯按成交额降序"),
        ("score_asc_inside_ge71", "≥71分池内：按原分升序(反向对照)"),
    ):
        ir = ablation["top_71_turnover_isolation"][iso_k]
        lines.append(
            f"| {iso_label} | {_fmt_opt(ir['fixed_horizon']['mean_pct'], '%')} | {_fmt_opt(ir['actual_tradable']['mean_pct'], '%')} "
            f"| {ir['total_signals']}/{ir['unbought_count']}/{ir['delayed_sell_count']} |"
        )

    wf_sel = walkforward["holdout_frozen_eval"]
    wf_orig = walkforward["holdout_original_eval"]
    lines.extend(
        [
            "",
            "## 5. 同日时间戳净化滚动前推与独立末段样本外检验",
            "",
            f"- 净化规则：强制 `label_known_at <= fit_at < decision_at`（禁止当日 `20:30` 标签渗入当日 `14:30` 拟合）。",
            f"- 开发段冻结胜出方案：`{walkforward['selected_arm_on_dev']}`（{ARM_LABELS[walkforward['selected_arm_on_dev']]}）",
            "",
            "| 独立末段样本外评估 | 全池平均秩 IC (ICIR) | 固定期含权均收益 | 实际可交易均收益 | 信号数/未买/延卖 |",
            "| :--- | ---: | ---: | ---: | ---: |",
            f"| 开发段冻结胜出（{wf_sel['label']}） | {_fmt_opt(wf_sel['rank_ic_prefilter']['mean_ic'], digits=4)} ({_fmt_opt(wf_sel['rank_ic_prefilter']['icir'], digits=2)}) "
            f"| {_fmt_opt(wf_sel['returns']['fixed_horizon']['mean_pct'], '%')} | {_fmt_opt(wf_sel['returns']['actual_tradable']['mean_pct'], '%')} "
            f"| {wf_sel['returns']['total_signals']}/{wf_sel['returns']['unbought_count']}/{wf_sel['returns']['delayed_sell_count']} |",
            f"| 线上原版对照（{wf_orig['label']}） | {_fmt_opt(wf_orig['rank_ic_prefilter']['mean_ic'], digits=4)} ({_fmt_opt(wf_orig['rank_ic_prefilter']['icir'], digits=2)}) "
            f"| {_fmt_opt(wf_orig['returns']['fixed_horizon']['mean_pct'], '%')} | {_fmt_opt(wf_orig['returns']['actual_tradable']['mean_pct'], '%')} "
            f"| {wf_orig['returns']['total_signals']}/{wf_orig['returns']['unbought_count']}/{wf_orig['returns']['delayed_sell_count']} |",
            "",
        ]
    )
    return "\n".join(lines)
