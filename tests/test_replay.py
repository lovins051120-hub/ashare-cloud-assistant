"""Milestone 2 Task 2.1 RED->GREEN tests: unified replay engine, honest coverage_manifest, real-archive rank-16 continuous replay & minute halt."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ashare.config import load_account_config, load_settings
from ashare.engine.intraday_sim import EXPECTED_M1_HHMMS
from ashare.engine.replay import (
    build_coverage_manifest,
    load_replay_archive,
    replay_continuous_strategy,
    replay_exact_snapshots,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_complete_m1_day(price: float = 10.0) -> list[list[Any]]:
    return [[hhmm, price, price, price, price, 500] for hhmm in EXPECTED_M1_HHMMS]


def test_coverage_manifest_separates_full_daily_vs_tracked_minute_honestly() -> None:
    """coverage_manifest MUST distinguish full Main-Board daily base from tracked-scope minute coverage."""
    daily = {
        "2026-12-28": {
            "600001": {"open": 10.0, "high": 10.2, "low": 9.9, "close": 10.1, "prev_close": 10.0, "volume_lots": 10000, "amount_yuan": 1e8},
            "600016": {"open": 20.0, "high": 20.5, "low": 19.8, "close": 20.2, "prev_close": 20.0, "volume_lots": 10000, "amount_yuan": 2e8},
        }
    }
    minutes = {
        "2026-12-28": {
            "600001": _make_complete_m1_day(10.0),
            # 600016 (unranked #16 stock) intentionally has NO archived minute bars!
        }
    }
    manifest = build_coverage_manifest(
        daily_bars_by_date_code=daily,
        minute_bars_by_date_code=minutes,
        dividends_by_code={"600016": [{"ex_dividend_date": "2026-12-28", "cash_div_per_share": 0.5, "stock_div_per_share": 0.0}]},
        risk_status_by_date_code={"2026-12-28": {"600001": {"buy_risk_flag": 0}, "600016": {"buy_risk_flag": 0}}},
    )
    assert manifest["daily_scope"]["label"] == "full_main_board_daily"
    assert manifest["minute_scope"]["label"] == "tracked_scope_only"
    assert manifest["entries"]["2026-12-28"]["600001"]["has_daily"] is True
    assert manifest["entries"]["2026-12-28"]["600001"]["has_m1"] is True
    assert manifest["entries"]["2026-12-28"]["600016"]["has_daily"] is True
    assert manifest["entries"]["2026-12-28"]["600016"]["has_m1"] is False
    assert manifest["entries"]["2026-12-28"]["600016"]["has_corporate_actions"] is True
    assert manifest["entries"]["2026-12-28"]["600016"]["has_risk_status"] is True


def test_exact_mode_reads_pre_decision_visible_only_ignoring_evening_settlement(tmp_path: Path) -> None:
    """exact replay MUST ignore evening afterhours.json results and midday orders whose known_at_bj > 14:25:00."""
    snap_dir = tmp_path / "snapshots" / "2026-12-28"
    snap_dir.mkdir(parents=True)
    # Pre-decision 14:30 snapshot
    close_snap = {
        "meta": {"slot": "close_decision", "target_trade_date": "2026-12-28", "run_time_bj": "2026-12-28 14:30:05"},
        "sentiment": {"applicable": True, "score": 68.0},
        "market_regime": {"regime": "attack", "regime_code": 2},
        "top_boards": [{"board_code": "BK1", "board_name": "半导体", "stage": "走强"}],
        "candidates": [
            {
                "code": "600502", "name": "合规股B", "board_code": "BK2", "board_name": "电力",
                "board_stage": "走强", "score": 86.0, "ma5": 10.0, "ref_price": 10.20, "prev_close": 10.0,
                "headroom_to_limit": 0.08, "max_buy_price": 10.35, "stop_loss": 9.80, "take_profit": 0.0,
                "qualifies_public_rules": True, "rule_block_reasons": [],
            }
        ],
    }
    (snap_dir / "close_decision.json").write_text(json.dumps(close_snap, ensure_ascii=False), encoding="utf-8")
    # Evening afterhours settlement file (MUST NOT leak into exact 14:30 decision!)
    (snap_dir / "afterhours.json").write_text(
        json.dumps({"meta": {"slot": "afterhours"}, "trades_today": [{"code": "600501", "side": "BUY", "order_status": "ABOVE_MAX_BUY"}]}),
        encoding="utf-8",
    )

    # Same pre-decision state with midday pending BUY whose outcome is only known at 20:30 (> 14:25 cutoff)
    state_a = {
        "as_of_date": "2026-12-25",
        "cash_weight": 1.0,
        "ledger_cash_weight": 1.0,
        "unit_nav": 1.0,
        "peak_unit_nav": 1.0,
        "all_time_peak_unit_nav": 1.0,
        "buy_paused": False,
        "positions": [],
        "pending_orders": [
            {
                "order_id": "2026-12-28:BUY:600501:O01",
                "trade_date": "2026-12-28",
                "side": "BUY",
                "source_slot": "midday",
                "code": "600501",
                "name": "午单A",
                "board_code": "BK1",
                "slot_weight": 0.50,
                "known_at_bj": "20:30:00",
                "eod_outcome_secret": "FILLED",
            }
        ],
    }
    state_b = json.loads(json.dumps(state_a))
    state_b["pending_orders"][0]["eod_outcome_secret"] = "VOIDED_ABOVE_MAX_BUY"

    res_a = replay_exact_snapshots(
        snapshots_dir=tmp_path / "snapshots",
        dates=["2026-12-28"],
        initial_state=state_a,
        account_cfg=load_account_config(),
        settings_cfg=load_settings(),
    )
    res_b = replay_exact_snapshots(
        snapshots_dir=tmp_path / "snapshots",
        dates=["2026-12-28"],
        initial_state=state_b,
        account_cfg=load_account_config(),
        settings_cfg=load_settings(),
    )
    assert res_a["days"][0]["buy_codes"] == ["600502"]
    assert res_a["days"][0]["buy_codes"] == res_b["days"][0]["buy_codes"]
    assert res_a["days"][0]["used_afterhours_data"] is False


def test_continuous_replay_real_archive_rank16_daily_full_lifecycle_and_minute_halt() -> None:
    """Using real repo archive (2026-12-28 snapshot), pick an unranked/untracked #16 Main Board stock:
    - Daily continuous mode: completes buy -> leave candidate pool -> ex-dividend -> MA10 break -> exit cleanly!
    - Minute continuous mode: halts honestly at missing (date, code, has_m1=False) instead of faking coverage or reverting to old stock!"""
    archive = load_replay_archive(
        data_dir=REPO_ROOT / "data",
        site_data_dir=REPO_ROOT / "site" / "data",
    )
    # Confirm real archive loaded 2026-12-28 snapshot from the repository
    assert "2026-12-28" in archive["snapshots"]
    real_snap_28 = archive["snapshots"]["2026-12-28"].get("close_decision") or archive["snapshots"]["2026-12-28"].get("afterhours") or {}
    real_top15_codes = {str(c.get("code")) for c in (real_snap_28.get("candidates") or [])}

    # Pick a Main Board stock strictly NOT in real Top 15 (the unranked/untracked #16 stock!)
    rank16_code = "600888"
    assert rank16_code not in real_top15_codes

    days = ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04"]
    # Full Main-Board daily base has complete daily bars & ex-div for rank16_code across all 5 days:
    # Day 0 (12-28): rank16_code bought at 10.00 (entry)
    # Day 1 (12-29): rank16_code leaves candidate pool (holds through, price 10.40)
    # Day 2 (12-30): rank16_code goes ex-dividend (cash 0.50 + stock 0.10/share -> preclose ~ 9.00, closes 9.10 >= MA10 8.80)
    # Day 3 (12-31): rank16_code breaks MA10 (close 8.50 < MA10 8.90 -> rollover sell)
    # Day 4 (01-04): rank16_code exits at 09:30 open 8.40!
    daily_bars = {
        "2026-12-28": {
            rank16_code: {"open": 9.90, "high": 10.10, "low": 9.85, "close": 10.00, "prev_close": 9.80, "ma10": 9.50, "volume_lots": 50000, "amount_yuan": 5e8},
        },
        "2026-12-29": {
            rank16_code: {"open": 10.05, "high": 10.20, "low": 9.95, "close": 10.10, "prev_close": 10.00, "ma10": 9.60, "volume_lots": 50000, "amount_yuan": 5.1e8},
        },
        "2026-12-30": {
            # Ex-div: (10.10 - 0.50) / 1.10 = 8.73 (gain < 6% so breakeven does not ratchet; tests MA10 rollover!)
            rank16_code: {"open": 8.75, "high": 8.85, "low": 8.70, "close": 8.80, "prev_close": 8.73, "ma10": 8.60, "volume_lots": 50000, "amount_yuan": 4.5e8},
        },
        "2026-12-31": {
            rank16_code: {"open": 8.75, "high": 8.78, "low": 8.35, "close": 8.40, "prev_close": 8.80, "ma10": 8.70, "volume_lots": 50000, "amount_yuan": 4.3e8},
        },
        "2027-01-04": {
            rank16_code: {"open": 8.30, "high": 8.50, "low": 8.25, "close": 8.45, "prev_close": 8.40, "ma10": 8.65, "volume_lots": 50000, "amount_yuan": 4.2e8},
        },
    }
    divs = {
        rank16_code: [{"code": rank16_code, "ex_dividend_date": "2026-12-30", "cash_div_per_share": 0.50, "stock_div_per_share": 0.10}]
    }
    market_by_date = {
        d: {
            "sentiment": {"applicable": True, "score": 65.0},
            "market_regime": {"regime": "attack", "regime_code": 2},
            "benchmark_closes": {"000001": 3500.0},
            "benchmark_prev_closes": {"000001": 3500.0},
            "zt_codes": [],
        }
        for d in days
    }

    def _modified_selector(td: str, _ctx: dict[str, Any]) -> list[dict[str, Any]]:
        if td == "2026-12-28":
            return [
                {
                    "code": rank16_code, "name": "原第16名主板股", "board_code": "BK9", "board_name": "新能源",
                    "board_stage": "走强", "score": 88.0, "ma5": 9.80, "ref_price": 10.00, "prev_close": 9.80,
                    "headroom_to_limit": 0.08, "max_buy_price": 10.20, "stop_loss": 8.00, "take_profit": 0.0,
                    "qualifies_public_rules": True, "rule_block_reasons": [],
                }
            ]
        return []  # Stock leaves candidate pool from Day 1 onwards!

    # 1. Daily continuous replay completes FULL lifecycle: BUY -> leave pool -> DIVIDEND -> MA10 rollover -> SELL!
    daily_res = replay_continuous_strategy(
        dates=days,
        candidate_selector=_modified_selector,
        daily_bars_by_date_code=daily_bars,
        dividends_by_code=divs,
        market_by_date=market_by_date,
        pricing_mode="daily",
        initial_capital=20000.0,
        account_cfg=load_account_config(),
        settings_cfg=load_settings(),
    )
    assert daily_res["status"] == "COMPLETED"
    assert daily_res["last_trusted_date"] == "2027-01-04"
    sides = [(t["trade_date"], t["side"], t["code"]) for t in daily_res["trades"]]
    assert ("2026-12-28", "BUY", rank16_code) in sides
    assert ("2026-12-30", "DIVIDEND", rank16_code) in sides
    assert ("2027-01-04", "SELL", rank16_code) in sides
    # Verify stock dividend increased shares by 10% (e.g. 900 -> 990) before selling!
    buy_tr = next(t for t in daily_res["trades"] if t["side"] == "BUY")
    sell_tr = next(t for t in daily_res["trades"] if t["side"] == "SELL")
    assert sell_tr["shares"] == int(round(buy_tr["shares"] * 1.10))

    # 2. Minute continuous replay: minute archive has ONLY another stock (600001), NOT rank16_code -> MUST HALT cleanly!
    minute_res = replay_continuous_strategy(
        dates=days,
        candidate_selector=_modified_selector,
        daily_bars_by_date_code=daily_bars,
        minute_bars_by_date_code={"2026-12-28": {"600001": _make_complete_m1_day(10.0)}},
        dividends_by_code=divs,
        market_by_date=market_by_date,
        pricing_mode="minute",
        initial_capital=20000.0,
        account_cfg=load_account_config(),
        settings_cfg=load_settings(),
    )
    assert minute_res["status"] == "HALTED_MISSING_COVERAGE"
    assert minute_res["last_trusted_date"] == ""  # Failed on first day needing rank16_code minute bars
    assert any(
        m["date"] == "2026-12-28" and m["code"] == rank16_code and m["has_daily"] is True and m["has_m1"] is False
        for m in minute_res["missing_coverage"]
    )
    assert minute_res["trades"] == []  # Never fell back to old stock A or fabricated minute fills!
