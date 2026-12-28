"""Milestone 3 Task 3.1 RED->GREEN tests: 4-cell synthetic golden tables + mutation test + timestamp purge + future tamper invariance + 4-arm ablation + Rank IC."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from ashare.backtest.engine import BAR_FLAG_TRADABLE, run_pack_backtest_simulation
from ashare.backtest.factor_audit import (
    evaluate_forward_returns_dual,
    filter_purged_training_samples,
    format_factor_audit_markdown,
    run_four_arm_ablation_and_baselines,
    run_four_cell_attribution,
    run_purged_walkforward_audit,
    score_four_arms_row,
    spearman_rank_ic,
    verify_four_cell_synthetic_golden_tables,
    verify_future_label_tamper_invariance,
)
from ashare.config import load_account_config


def test_four_cell_synthetic_golden_tables_mutation_and_fees() -> None:
    """Exact 2x2 golden tables (sufficient cash & 1000 RMB ceiling) + mutation failure + real fees/±10% limits re-test."""
    # 1. Exact golden tables on real run_pack_backtest_simulation
    rep = verify_four_cell_synthetic_golden_tables()
    assert rep["ok"] is True

    # Case 1: cash sufficient (2000 RMB, max 1 lot = 100 shares), 10 vs 11 buy, 12 vs 9 sell
    c1 = rep["case_sufficient_cash"]
    assert c1["cells"]["A"]["pnl"] == 200.0
    assert c1["cells"]["B"]["pnl"] == 100.0
    assert c1["cells"]["C"]["pnl"] == -100.0
    assert c1["cells"]["D"]["pnl"] == -200.0
    assert c1["decomposition"]["entry_effect"] == -100.0
    assert c1["decomposition"]["exit_effect"] == -300.0
    assert c1["decomposition"]["interaction"] == 0.0
    assert c1["decomposition"]["total_gap"] == -400.0
    # Verify per-cell trade date, price, shares, fee, final_equity independently!
    assert c1["cells"]["A"]["trades"][0]["trade_date"] == "2026-01-05"
    assert c1["cells"]["A"]["trades"][0]["exec_price"] == 10.0
    assert c1["cells"]["A"]["trades"][1]["trade_date"] == "2026-01-07"
    assert c1["cells"]["A"]["trades"][1]["exec_price"] == 12.0
    assert c1["cells"]["B"]["trades"][0]["trade_date"] == "2026-01-06"
    assert c1["cells"]["B"]["trades"][0]["exec_price"] == 11.0
    assert c1["cells"]["B"]["trades"][1]["trade_date"] == "2026-01-07"
    assert c1["cells"]["B"]["trades"][1]["exec_price"] == 12.0
    assert c1["cells"]["C"]["trades"][0]["trade_date"] == "2026-01-05"
    assert c1["cells"]["C"]["trades"][0]["exec_price"] == 10.0
    assert c1["cells"]["C"]["trades"][1]["trade_date"] == "2026-01-08"
    assert c1["cells"]["C"]["trades"][1]["exec_price"] == 9.0
    assert c1["cells"]["D"]["trades"][0]["trade_date"] == "2026-01-06"
    assert c1["cells"]["D"]["trades"][0]["exec_price"] == 11.0
    assert c1["cells"]["D"]["trades"][1]["trade_date"] == "2026-01-08"
    assert c1["cells"]["D"]["trades"][1]["exec_price"] == 9.0
    # Close-decision-at-close cells explicitly flagged as research reference only!
    assert c1["cells"]["A"]["is_executable_reference"] is False
    assert c1["cells"]["B"]["is_executable_reference"] is False
    assert c1["cells"]["C"]["is_executable_reference"] is False
    assert c1["cells"]["D"]["is_executable_reference"] is True

    # Case 2: cash = 1,000 RMB (pre-market 11 RMB ceiling cannot lock 1 lot -> B=0, D=0, interaction=+300!)
    c2 = rep["case_cash_1000"]
    assert c2["cells"]["A"]["pnl"] == 200.0
    assert c2["cells"]["B"]["pnl"] == 0.0
    assert c2["cells"]["C"]["pnl"] == -100.0
    assert c2["cells"]["D"]["pnl"] == 0.0
    assert c2["cells"]["B"]["total_buys"] == 0 and c2["cells"]["D"]["total_buys"] == 0
    assert c2["decomposition"]["entry_effect"] == -200.0
    assert c2["decomposition"]["exit_effect"] == -300.0
    assert c2["decomposition"]["interaction"] == 300.0
    assert c2["decomposition"]["total_gap"] == -200.0

    # 2. Mutation interception tests: ignoring entry_mode OR exit_mode MUST FAIL!
    def _ignore_entry_sim(pack: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        kw = dict(kwargs)
        kw["entry_mode"] = "close_t"
        return run_pack_backtest_simulation(pack, **kw)

    def _ignore_exit_sim(pack: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        kw = dict(kwargs)
        kw["exit_mode"] = "close_t"
        return run_pack_backtest_simulation(pack, **kw)

    mut_entry = verify_four_cell_synthetic_golden_tables(sim_fn=_ignore_entry_sim)
    mut_exit = verify_four_cell_synthetic_golden_tables(sim_fn=_ignore_exit_sim)
    assert mut_entry["ok"] is False
    assert mut_exit["ok"] is False

    # 3. Re-test with real project fees, slippage, whole-lot sizing & Main Board ±10% limits!
    fee_res = rep["case_project_fees_and_limits"]
    assert fee_res["ok"] is True
    assert fee_res["cells"]["A"]["total_fees_paid"] > 0
    assert fee_res["cells"]["D"]["total_fees_paid"] > 0
    d = fee_res["decomposition"]
    assert abs((d["entry_effect"] + d["exit_effect"] + d["interaction"]) - d["total_gap"]) < 0.02
    assert fee_res["cells"]["A"]["final_equity"] != fee_res["cells"]["D"]["final_equity"]


def test_same_day_timestamp_label_purge_future_tamper_invariance_and_unseen_holdout() -> None:
    """Enforces label_known_at <= fit_at < decision_at, blocks same-day 20:30 leak into 14:30 fit, passes tamper test, reserves unseen holdout."""
    samples = [
        {"id": "prev_ok", "decision_at": "2026-03-04 14:30:00", "label_known_at": "2026-03-09 20:30:00", "y": 0.05},
        {"id": "same_day_leak", "decision_at": "2026-03-05 14:30:00", "label_known_at": "2026-03-10 20:30:00", "y": 0.99},
        {"id": "future_leak", "decision_at": "2026-03-06 14:30:00", "label_known_at": "2026-03-11 20:30:00", "y": -0.50},
    ]
    kept = filter_purged_training_samples(
        samples,
        fit_at="2026-03-10 14:25:00",
        decision_at="2026-03-10 14:30:00",
    )
    assert [s["id"] for s in kept] == ["prev_ok"]

    # Date-only granularity intraday fit on 2026-03-10 MUST exclude label_known_at == "2026-03-10"
    date_samples = [
        {"id": "d_prev", "decision_at": "2026-03-04", "label_known_at": "2026-03-09", "y": 0.03},
        {"id": "d_same", "decision_at": "2026-03-05", "label_known_at": "2026-03-10", "y": 0.88},
    ]
    kept_d = filter_purged_training_samples(
        date_samples,
        fit_at="2026-03-10",
        decision_at="2026-03-10",
        intraday_date_only=True,
        trading_days=["2026-03-04", "2026-03-05", "2026-03-06", "2026-03-09", "2026-03-10"],
    )
    assert [s["id"] for s in kept_d] == ["d_prev"]

    # Lookahead fit_at >= decision_at MUST raise ValueError
    with pytest.raises(ValueError, match="LOOKAHEAD_FIT_TIME"):
        filter_purged_training_samples(
            samples,
            fit_at="2026-03-10 14:30:00",
            decision_at="2026-03-10 14:30:00",
        )

    # Synthetic multi-day research pool for walk-forward + future tamper invariance + unseen holdout
    days = [f"2026-01-{d:02d}" for d in range(1, 31)] + [f"2026-02-{d:02d}" for d in range(1, 21)]
    pre_filter: dict[str, list[dict[str, Any]]] = {}
    fwd_bars: dict[str, dict[str, list[Any]]] = {"600001": {}, "600002": {}, "600003": {}}
    for i, td in enumerate(days):
        pre_filter[td] = [
            {
                "code": "600001", "raw_close": 10.0 + i * 0.1, "raw_pc": 10.0 + max(i - 1, 0) * 0.1,
                "amount": 5e8, "turn": 6.0, "vol_ratio_5d": 1.4, "excess_5d_pct": 4.0,
                "hfq_close": 10.0 + i * 0.1, "hfq_ma5": 9.9 + i * 0.1, "hfq_ma10": 9.8 + i * 0.1,
                "hfq_ma20": 9.6 + i * 0.1, "hfq_high10": 9.95 + i * 0.1, "orig_score": 82.0,
                "raw_ma5_equiv": 9.9 + i * 0.1, "max_buy_price": 10.4 + i * 0.1, "stop_loss": 9.5 + i * 0.1, "take_profit": 0.0,
            },
            {
                "code": "600002", "raw_close": 20.0 - i * 0.05, "raw_pc": 20.0 - max(i - 1, 0) * 0.05,
                "amount": 9e8, "turn": 12.0, "vol_ratio_5d": 1.1, "excess_5d_pct": 18.0,
                "hfq_close": 20.0 - i * 0.05, "hfq_ma5": 18.5 - i * 0.05, "hfq_ma10": 18.0 - i * 0.05,
                "hfq_ma20": 17.5 - i * 0.05, "hfq_high10": 19.5 - i * 0.05, "orig_score": 78.0,
                "raw_ma5_equiv": 18.5 - i * 0.05, "max_buy_price": 20.8 - i * 0.05, "stop_loss": 19.0 - i * 0.05, "take_profit": 0.0,
            },
            {
                "code": "600003", "raw_close": 15.0 + i * 0.02, "raw_pc": 15.0 + max(i - 1, 0) * 0.02,
                "amount": 2e8, "turn": 3.0, "vol_ratio_5d": 0.85, "excess_5d_pct": 1.0,
                "hfq_close": 15.0 + i * 0.02, "hfq_ma5": 14.95 + i * 0.02, "hfq_ma10": 14.9 + i * 0.02,
                "hfq_ma20": 14.8 + i * 0.02, "hfq_high10": 15.2 + i * 0.02, "orig_score": 65.0,
                "raw_ma5_equiv": 14.95 + i * 0.02, "max_buy_price": 15.5 + i * 0.02, "stop_loss": 14.2 + i * 0.02, "take_profit": 0.0,
            },
        ]
        for row in pre_filter[td]:
            c = row["raw_close"]
            pc = row["raw_pc"]
            fwd_bars[row["code"]][td] = [c, c * 1.01, c * 0.99, c, pc, row["hfq_close"], BAR_FLAG_TRADABLE]

    research = {"days": days, "pre_filter_by_day": pre_filter, "forward_bars": fwd_bars, "forward_divs": {}}
    tamper = verify_future_label_tamper_invariance(research, fit_idx=25, horizon=5)
    assert tamper["invariant"] is True
    assert tamper["pre_fit_rankings_identical"] is True

    wf = run_purged_walkforward_audit(research, horizon=5, holdout_ratio=0.25)
    assert wf["holdout_days"][0] > wf["dev_days"][-1]
    assert set(wf["holdout_days"]).isdisjoint(set(wf["dev_days"]))
    assert wf["selected_arm_on_dev"] in ("arm_0_original", "arm_1_continuous_only", "arm_2_overextension_penalty_only", "arm_3_both")
    assert wf["holdout_frozen_eval"]["arm"] == wf["selected_arm_on_dev"]


def test_spearman_rank_ic_zero_variance_and_dual_returns_accounting() -> None:
    """Average-rank Spearman IC handles ties & zero-variance -> None; dual returns separate fixed-horizon vs tradable with explicit status counts."""
    assert spearman_rank_ic([1.0, 1.0, 1.0], [1.0, 2.0, 3.0]) is None
    assert spearman_rank_ic([1.0, 2.0, 3.0], [5.0, 5.0, 5.0]) is None
    assert spearman_rank_ic([1.0], [2.0]) is None
    ic_perf = spearman_rank_ic([10.0, 20.0, 30.0, 40.0], [1.0, 2.0, 3.0, 4.0])
    assert ic_perf is not None and abs(ic_perf - 1.0) < 1e-9
    # Ties use average rank: [10, 20, 20, 30] -> [1.0, 2.5, 2.5, 4.0], y=[1, 2, 3, 4] -> corr = 2.5 / sqrt(4.5 * 5) = 0.948683298...
    ic_tie = spearman_rank_ic([10.0, 20.0, 20.0, 30.0], [1.0, 2.0, 3.0, 4.0])
    assert ic_tie is not None and abs(ic_tie - 0.9486832980505138) < 1e-6

    days = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"]
    # 600001: normal buy + dividend + limit-down delay on exit (delayed_sell_count >= 1)
    # 600002: opens limit-up on T+1 (unbought_count >= 1)
    # 600003: delisted/disappears before T+2 (delisted_count >= 1)
    fwd_bars = {
        "600001": {
            "2026-01-05": [10.0, 10.1, 9.9, 10.0, 10.0, 10.0, BAR_FLAG_TRADABLE],
            "2026-01-06": [10.1, 10.2, 10.0, 10.2, 10.0, 10.2, BAR_FLAG_TRADABLE],
            "2026-01-07": [10.2, 10.3, 10.1, 10.2, 10.2, 10.4, BAR_FLAG_TRADABLE],
            # Target exit T+1+2 = 2026-01-08 opens at limit-down 9.18 -> delayed sell to 2026-01-09!
            "2026-01-08": [9.18, 9.18, 9.18, 9.18, 10.2, 9.36, BAR_FLAG_TRADABLE],
            "2026-01-09": [9.00, 9.10, 8.95, 9.05, 9.18, 9.23, BAR_FLAG_TRADABLE],
        },
        "600002": {
            "2026-01-05": [10.0, 10.1, 9.9, 10.0, 10.0, 10.0, BAR_FLAG_TRADABLE],
            "2026-01-06": [11.0, 11.0, 11.0, 11.0, 10.0, 11.0, BAR_FLAG_TRADABLE],  # Limit-up open -> unbought!
            "2026-01-07": [11.1, 11.2, 11.0, 11.1, 11.0, 11.1, BAR_FLAG_TRADABLE],
            "2026-01-08": [11.2, 11.3, 11.1, 11.2, 11.1, 11.2, BAR_FLAG_TRADABLE],
            "2026-01-09": [11.3, 11.4, 11.2, 11.3, 11.2, 11.3, BAR_FLAG_TRADABLE],
        },
        "600003": {
            "2026-01-05": [10.0, 10.1, 9.9, 10.0, 10.0, 10.0, BAR_FLAG_TRADABLE],
            "2026-01-06": [10.0, 10.1, 9.9, 10.0, 10.0, 10.0, BAR_FLAG_TRADABLE],
            # Permanently gone after 2026-01-06 -> delisted!
        },
    }
    signals = [
        {"date": "2026-01-05", "code": "600001", "max_buy_price": 10.50},
        {"date": "2026-01-05", "code": "600002", "max_buy_price": 10.50},
        {"date": "2026-01-05", "code": "600003", "max_buy_price": 10.50},
        {"date": "2026-01-08", "code": "600001", "max_buy_price": 10.50},  # Immature at horizon=2!
    ]
    res = evaluate_forward_returns_dual(
        signals,
        days=days,
        forward_bars=fwd_bars,
        forward_divs={},
        horizon=2,
        account_cfg=load_account_config(),
    )
    assert res["unbought_count"] >= 1
    assert res["delayed_sell_count"] >= 1
    assert res["immature_count"] >= 1
    assert res["delisted_count"] >= 1
    assert res["fixed_horizon"]["evaluable_count"] >= 2
    assert res["actual_tradable"]["evaluable_count"] >= 1


def test_four_arm_one_factor_ablation_and_baselines_report() -> None:
    """4 arms isolate continuous vs overextension penalty cleanly; pre-filter vs in-pool baselines report 100-seed quantiles & single-path disclosure."""
    row = {
        "code": "600001",
        "raw_close": 11.0,
        "raw_pc": 10.5,
        "amount": 5e8,
        "turn": 8.0,
        "vol_ratio_5d": 1.25,
        "excess_5d_pct": 16.0,  # Overextended!
        "hfq_close": 11.0,
        "hfq_ma5": 10.1,        # +8.9% above MA5!
        "hfq_ma10": 9.8,
        "hfq_ma20": 9.5,
        "hfq_high10": 10.9,
        "orig_score": 81.5,
        "raw_ma5_equiv": 10.1,
        "max_buy_price": 11.2,
        "stop_loss": 10.3,
        "take_profit": 0.0,
    }
    arms = score_four_arms_row(row)
    assert set(arms.keys()) == {"arm_0_original", "arm_1_continuous_only", "arm_2_overextension_penalty_only", "arm_3_both"}
    # Overextension penalty strictly reduces score vs arm_0_original!
    assert arms["arm_2_overextension_penalty_only"] < arms["arm_0_original"]
    # Arm 3 (both) strictly below arm 1 (continuous only) on overextended row!
    assert arms["arm_3_both"] < arms["arm_1_continuous_only"]

    # Small synthetic research pool for end-to-end ablation + baselines + Markdown rendering
    days = [f"2026-01-{d:02d}" for d in range(1, 21)]
    pf: dict[str, list[dict[str, Any]]] = {}
    fb: dict[str, dict[str, list[Any]]] = {}
    for k in range(1, 9):
        c = f"60000{k}"
        fb[c] = {}
        for i, td in enumerate(days):
            px = 10.0 + k + i * (0.08 if k <= 4 else -0.04)
            pc = 10.0 + k + max(i - 1, 0) * (0.08 if k <= 4 else -0.04)
            fb[c][td] = [px, px * 1.01, px * 0.99, px, pc, px, BAR_FLAG_TRADABLE]
    for i, td in enumerate(days):
        rows = []
        for k in range(1, 9):
            c = f"60000{k}"
            px = fb[c][td][3]
            pc = fb[c][td][4]
            rows.append(
                {
                    "code": c, "raw_close": px, "raw_pc": pc,
                    "amount": float(k) * 2e8, "turn": 6.0 if k <= 5 else 2.0,
                    "vol_ratio_5d": 1.35 if k <= 4 else 0.9, "excess_5d_pct": 5.0 if k <= 3 else (18.0 if k == 4 else -1.0),
                    "hfq_close": px, "hfq_ma5": px * 0.97, "hfq_ma10": px * 0.95,
                    "hfq_ma20": px * 0.93, "hfq_high10": px * 0.99,
                    "orig_score": 82.0 if k <= 4 else 60.0,
                    "raw_ma5_equiv": px * 0.97, "max_buy_price": px * 1.03, "stop_loss": px * 0.95, "take_profit": 0.0,
                }
            )
        pf[td] = rows

    research = {"days": days, "pre_filter_by_day": pf, "forward_bars": fb, "forward_divs": {}, "build_id": "TEST-BUILD"}
    ab = run_four_arm_ablation_and_baselines(research, horizon=5, seeds=20, top_k=3)
    assert len(ab["arms"]) == 4
    assert "in_pool_shuffle" in ab["baselines"]
    assert "prefilter_random" in ab["baselines"]
    assert "prefilter_pure_turnover" in ab["baselines"]
    assert "top_71_turnover_isolation" in ab
    assert ab["baselines"]["prefilter_random"]["seeds"] == 20
    assert "median" in ab["baselines"]["prefilter_random"]["fixed_horizon_mean_pct"]
    assert "单一市场路径" in ab["baselines"]["single_market_path_note"]

    md = format_factor_audit_markdown(
        build_id="TEST-BUILD",
        strategy_rule_version="test-v1",
        four_cell_synthetic=verify_four_cell_synthetic_golden_tables(),
        four_cell_real=None,
        walkforward=run_purged_walkforward_audit(research, horizon=5, holdout_ratio=0.25),
        ablation=ab,
        tamper_check=verify_future_label_tamper_invariance(research, fit_idx=10, horizon=5),
    )
    assert "线上选股权重保持冻结" in md
    assert "单一市场路径" in md
    assert "研究对照" in md
