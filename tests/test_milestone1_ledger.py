"""Milestone 1 Task 1.1 RED->GREEN tests: versioning, stable fill IDs, 72-row/35-round ledger, crash recovery."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ashare.account.paper import (
    PUBLIC_NAV_CSV_COLUMNS,
    PUBLIC_TRADES_CSV_COLUMNS,
    commit_settlement_atomically,
    count_closed_rounds_from_trades,
    init_public_track_state,
    load_public_track_nav,
    load_public_track_state,
    load_public_track_trades,
    make_corporate_action_id,
    make_fill_trade_id,
    recover_interrupted_settlement,
    save_public_track_state,
    upsert_public_track_trades,
)
from ashare.config import load_account_config, load_settings
from ashare.engine.versioning import compute_strategy_rule_version


def test_strategy_rule_version_changes_on_code_or_decision_config_not_ui_or_news() -> None:
    settings = load_settings()
    account = load_account_config()

    v0 = compute_strategy_rule_version(settings, account)
    assert v0["strategy_rule_version"]
    assert ":" in v0["strategy_rule_version"]

    # Non-decision edits (display/history/validation/news copy) MUST NOT change version
    s_ui = json.loads(json.dumps(settings))
    s_ui["site"]["history_keep_days"] = 90
    s_ui["validation"]["unverified_tag"] = "【样本积累中】"
    s_ui["benchmark"]["default"] = "000300"
    v_ui = compute_strategy_rule_version(s_ui, account)
    assert v_ui["strategy_rule_version"] == v0["strategy_rule_version"]

    # Pure code rule version bump with IDENTICAL config MUST change strategy_rule_version
    v_code = compute_strategy_rule_version(settings, account, code_rule_semver="m9-r9-s1")
    assert v_code["config_rule_hash"] == v0["config_rule_hash"]
    assert v_code["strategy_rule_version"] != v0["strategy_rule_version"]

    # Decision-affecting config edit MUST change strategy_rule_version
    s_strat = json.loads(json.dumps(settings))
    s_strat["strategy"]["min_stock_score"] = 75
    v_strat = compute_strategy_rule_version(s_strat, account)
    assert v_strat["strategy_rule_version"] != v0["strategy_rule_version"]


def test_stable_fill_id_unaffected_by_backfilling_earlier_fill(tmp_path: Path) -> None:
    track_dir = tmp_path / "public_track"
    ord_b = "2026-12-28:SELL:600519:ORD02"
    ord_c = "2026-12-28:SELL:600519:ORD03"
    tid_b = make_fill_trade_id(ord_b, 1)
    tid_c = make_fill_trade_id(ord_c, 1)

    upsert_public_track_trades(
        [
            {
                "trade_id": tid_b,
                "order_id": ord_b,
                "round_id": "2026-12-25:600519:R01",
                "trade_date": "2026-12-28",
                "exec_time_bj": "13:02:00",
                "known_at_bj": "20:30:00",
                "side": "SELL",
                "code": "600519",
                "name": "贵州茅台",
                "weight_shares": 0.01,
                "slot_weight": 0.25,
                "exec_price": 1520.0,
                "fee_rate_pct": 0.101,
                "fee_total": 0.00025,
                "realized_return_pct": 1.2,
                "order_status": "FILLED",
                "pricing_basis": "minute_sim",
                "path_ambiguous": False,
                "strategy_rule_version": "m2-r2-s1:abc123",
                "trigger_source": "midday",
                "reason": "午盘分批卖出1",
                "legacy_status": "",
            },
            {
                "trade_id": tid_c,
                "order_id": ord_c,
                "round_id": "2026-12-25:600519:R01",
                "trade_date": "2026-12-28",
                "exec_time_bj": "14:35:00",
                "known_at_bj": "20:30:00",
                "side": "SELL",
                "code": "600519",
                "name": "贵州茅台",
                "weight_shares": 0.01,
                "slot_weight": 0.25,
                "exec_price": 1530.0,
                "fee_rate_pct": 0.101,
                "fee_total": 0.00025,
                "realized_return_pct": 1.8,
                "order_status": "FILLED",
                "pricing_basis": "minute_sim",
                "path_ambiguous": False,
                "strategy_rule_version": "m2-r2-s1:abc123",
                "trigger_source": "close_decision",
                "reason": "尾盘分批卖出2",
                "legacy_status": "",
            },
        ],
        track_dir,
    )

    # Backfill an earlier fill (10:20) BEFORE the two existing fills: existing IDs MUST stay identical!
    ord_a = "2026-12-28:SELL:600519:ORD01"
    tid_a = make_fill_trade_id(ord_a, 1)
    upsert_public_track_trades(
        [
            {
                "trade_id": tid_a,
                "order_id": ord_a,
                "round_id": "2026-12-25:600519:R01",
                "trade_date": "2026-12-28",
                "exec_time_bj": "10:20:00",
                "known_at_bj": "20:30:00",
                "side": "SELL",
                "code": "600519",
                "name": "贵州茅台",
                "weight_shares": 0.005,
                "slot_weight": 0.12,
                "exec_price": 1510.0,
                "fee_rate_pct": 0.101,
                "fee_total": 0.00012,
                "realized_return_pct": 0.5,
                "order_status": "FILLED",
                "pricing_basis": "minute_sim",
                "path_ambiguous": False,
                "strategy_rule_version": "m2-r2-s1:abc123",
                "trigger_source": "stop_loss",
                "reason": "早盘补入卖出",
                "legacy_status": "",
            }
        ],
        track_dir,
    )

    loaded = load_public_track_trades(track_dir)
    ids = {r["trade_id"] for r in loaded}
    assert ids == {tid_a, tid_b, tid_c}
    assert len(loaded) == 3


def test_72_rows_35_rounds_persist_reload_and_truncate_integrity(tmp_path: Path) -> None:
    """35 BUY + 36 SELL (round #1 split into 2 sells) + 1 DIV = 72 rows, 71 fills, 35 closed rounds."""
    track_dir = tmp_path / "public_track"
    rows = []
    ver_old = "m1-r1-s1:oldhash"
    ver_new = "m2-r2-s1:newhash"

    for i in range(1, 36):
        code = f"60{i:04d}"
        buy_date = f"2026-01-{(i % 20) + 1:02d}"
        sell_date = f"2026-02-{(i % 20) + 1:02d}"
        rid = f"{buy_date}:{code}:R{i:02d}"
        ver = ver_old if i <= 29 else ver_new
        buy_ord = f"{buy_date}:BUY:{code}:O01"
        rows.append(
            {
                "trade_id": make_fill_trade_id(buy_ord, 1),
                "order_id": buy_ord,
                "round_id": rid,
                "trade_date": buy_date,
                "exec_time_bj": "14:35:00",
                "known_at_bj": "20:30:00",
                "side": "BUY",
                "code": code,
                "name": f"标的{i}",
                "weight_shares": 0.05,
                "slot_weight": 0.50,
                "exec_price": 10.0,
                "fee_rate_pct": 0.051,
                "fee_total": 0.000255,
                "realized_return_pct": 0.0,
                "order_status": "FILLED",
                "pricing_basis": "minute_sim",
                "path_ambiguous": False,
                "strategy_rule_version": ver,
                "trigger_source": "close_decision",
                "reason": "买入",
                "legacy_status": "",
            }
        )
        if i == 1:
            # Split into 2 partial sells on SAME DAY & SAME CODE -> MUST NOT overwrite each other!
            for s_idx, (wsh, tm) in enumerate(((0.02, "13:02:00"), (0.03, "14:35:00")), start=1):
                s_ord = f"{sell_date}:SELL:{code}:O{s_idx:02d}"
                rows.append(
                    {
                        "trade_id": make_fill_trade_id(s_ord, 1),
                        "order_id": s_ord,
                        "round_id": rid,
                        "trade_date": sell_date,
                        "exec_time_bj": tm,
                        "known_at_bj": "20:30:00",
                        "side": "SELL",
                        "code": code,
                        "name": f"标的{i}",
                        "weight_shares": wsh,
                        "slot_weight": 0.25,
                        "exec_price": 10.5,
                        "fee_rate_pct": 0.101,
                        "fee_total": 0.0002,
                        "realized_return_pct": 4.8,
                        "order_status": "FILLED",
                        "pricing_basis": "minute_sim",
                        "path_ambiguous": False,
                        "strategy_rule_version": ver,
                        "trigger_source": "midday" if s_idx == 1 else "close_decision",
                        "reason": f"分批卖出{s_idx}",
                        "legacy_status": "",
                    }
                )
            # Independent dividend event deduplicated by corporate_action_id
            div_id = make_corporate_action_id(sell_date, code, "DIV")
            rows.append(
                {
                    "trade_id": div_id,
                    "order_id": div_id,
                    "round_id": rid,
                    "trade_date": sell_date,
                    "exec_time_bj": "09:15:00",
                    "known_at_bj": "09:15:00",
                    "side": "DIVIDEND",
                    "code": code,
                    "name": f"标的{i}",
                    "weight_shares": 0.0,
                    "slot_weight": 0.01,
                    "exec_price": 10.0,
                    "fee_rate_pct": 0.0,
                    "fee_total": 0.0,
                    "realized_return_pct": 0.0,
                    "order_status": "APPLIED",
                    "pricing_basis": "corporate_action",
                    "path_ambiguous": False,
                    "strategy_rule_version": ver,
                    "trigger_source": "dividend",
                    "reason": "现金分红",
                    "legacy_status": "",
                }
            )
        else:
            s_ord = f"{sell_date}:SELL:{code}:O01"
            rows.append(
                {
                    "trade_id": make_fill_trade_id(s_ord, 1),
                    "order_id": s_ord,
                    "round_id": rid,
                    "trade_date": sell_date,
                    "exec_time_bj": "14:35:00",
                    "known_at_bj": "20:30:00",
                    "side": "SELL",
                    "code": code,
                    "name": f"标的{i}",
                    "weight_shares": 0.05,
                    "slot_weight": 0.52,
                    "exec_price": 10.4,
                    "fee_rate_pct": 0.101,
                    "fee_total": 0.0005,
                    "realized_return_pct": 3.8,
                    "order_status": "FILLED",
                    "pricing_basis": "minute_sim",
                    "path_ambiguous": False,
                    "strategy_rule_version": ver,
                    "trigger_source": "close_decision",
                    "reason": "卖出",
                    "legacy_status": "",
                }
            )

    assert len(rows) == 72
    # Persist twice (idempotent replay) and reload from disk
    upsert_public_track_trades(rows, track_dir)
    upsert_public_track_trades(rows, track_dir)
    reloaded = load_public_track_trades(track_dir)
    assert len(reloaded) == 72

    stats = count_closed_rounds_from_trades(reloaded)
    assert stats["total_rows"] == 72
    assert stats["execution_trades_count"] == 71
    assert stats["dividend_rows_count"] == 1
    assert stats["closed_rounds_count"] == 35
    assert stats["by_strategy_version"][ver_old]["closed_rounds"] == 29
    assert stats["by_strategy_version"][ver_new]["closed_rounds"] == 6
    assert stats["cross_version_rounds"] == 0
    # Verify display slice [-50:] would NOT distort full stats
    assert len(reloaded[-50:]) == 50


def test_atomic_settlement_crash_recovery_after_trades_before_state_update(tmp_path: Path) -> None:
    """Crash after writing trades.csv and BEFORE updating state.json cash -> recovery yields exact single settlement."""
    track_dir = tmp_path / "public_track"
    init_state = init_public_track_state(as_of_date="2026-12-25")
    save_public_track_state(init_state, track_dir)

    target_state = json.loads(json.dumps(init_state))
    target_state["as_of_date"] = "2026-12-28"
    target_state["last_slot"] = "afterhours"
    target_state["last_run_id"] = "2026-12-28:afterhours"
    target_state["cash_weight"] = 0.50
    target_state["unit_nav"] = 1.01

    ord_id = "2026-12-28:BUY:600519:O01"
    trade_rows = [
        {
            "trade_id": make_fill_trade_id(ord_id, 1),
            "order_id": ord_id,
            "round_id": "2026-12-28:600519:R01",
            "trade_date": "2026-12-28",
            "exec_time_bj": "14:32:00",
            "known_at_bj": "20:30:00",
            "side": "BUY",
            "code": "600519",
            "name": "贵州茅台",
            "weight_shares": 0.05,
            "slot_weight": 0.50,
            "exec_price": 10.0,
            "fee_rate_pct": 0.051,
            "fee_total": 0.000255,
            "realized_return_pct": 0.0,
            "order_status": "FILLED",
            "pricing_basis": "minute_sim",
            "path_ambiguous": False,
            "strategy_rule_version": "m2-r2-s1:abc",
            "trigger_source": "close_decision",
            "reason": "买入",
            "legacy_status": "",
        }
    ]
    nav_row = {
        "trade_date": "2026-12-28",
        "cash_weight": 0.50,
        "ledger_cash_weight": 0.50,
        "frozen_cash_weight": 0.0,
        "available_cash_weight": 0.50,
        "market_weight": 0.51,
        "exposure_pct": 50.5,
        "unit_nav": 1.01,
        "peak_unit_nav": 1.01,
        "drawdown_pct": 0.0,
        "cycle_drawdown_pct": 0.0,
        "global_drawdown_pct": 0.0,
        "positions_count": 1,
        "buy_paused": False,
        "strategy_rule_version": "m2-r2-s1:abc",
    }

    # Inject crash right after trades.csv write, BEFORE state.json update!
    with pytest.raises(RuntimeError, match="SIMULATED_CRASH"):
        commit_settlement_atomically(
            track_dir,
            batch_id="2026-12-28:afterhours",
            state=target_state,
            new_trades=trade_rows,
            nav_row=nav_row,
            is_public_track=True,
            _fail_after_trades=True,
        )

    # Confirm state.json was NOT yet updated when crash happened
    mid_state = load_public_track_state(track_dir)
    assert mid_state is not None
    assert mid_state["cash_weight"] == 1.0

    # Recovery completes the unfinished journal idempotently
    rec = recover_interrupted_settlement(track_dir)
    assert rec["recovered"] is True
    assert rec["batch_id"] == "2026-12-28:afterhours"

    final_state = load_public_track_state(track_dir)
    final_trades = load_public_track_trades(track_dir)
    final_nav = load_public_track_nav(track_dir)
    assert final_state is not None
    assert final_state["cash_weight"] == 0.50
    assert len(final_trades) == 1
    assert len(final_nav) == 1
    assert float(final_nav[0]["exposure_pct"]) == 50.5

    # Second recovery call is a clean no-op
    rec2 = recover_interrupted_settlement(track_dir)
    assert rec2["recovered"] is False
    assert len(load_public_track_trades(track_dir)) == 1
    assert "order_id" in PUBLIC_TRADES_CSV_COLUMNS
    assert "exposure_pct" in PUBLIC_NAV_CSV_COLUMNS


def test_legacy_csv_missing_fields_tagged_unknown_and_site_builder_6_timestamps_batch_id(tmp_path: Path) -> None:
    """Legacy CSV rows without order_id/round_id are tagged UNKNOWN (never fabricated into closed rounds),
    and publish_slot_success emits unified batch_id, 4 publisher timestamps (published_at_bj=''), trading_calendar.json, and minute/<date>/<code6>.json."""
    from ashare.config import load_settings
    from ashare.site_builder import publish_slot_success

    # 1. Legacy CSV row without order_id/round_id
    legacy_dir = tmp_path / "legacy_pt"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "trades.csv").write_text(
        "trade_id,trade_date,side,code,name,slot_weight,exec_price,fee_rate_pct,realized_return_pct,trigger_source,reason\n"
        "2026-12-01:SELL:600519,2026-12-01,SELL,600519,贵州茅台,0.5,1500.0,0.101,3.5,stop_loss,旧流水\n",
        encoding="utf-8",
    )
    loaded = load_public_track_trades(legacy_dir)
    assert len(loaded) == 1
    assert loaded[0]["legacy_status"] == "UNKNOWN"
    cr_legacy = count_closed_rounds_from_trades(loaded)
    assert cr_legacy["closed_rounds_count"] == 0  # Does not fabricate round_id from UNKNOWN legacy row
    assert cr_legacy["legacy_unknown_rows_count"] == 1

    # 2. publish_slot_success writes unified batch_id + 4 publisher timestamps + trading_calendar.json + minute/<date>/<code6>.json
    site_dir = tmp_path / "site_data"
    pt_state = init_public_track_state(as_of_date="2026-12-28")
    written = publish_slot_success(
        site_data_dir=site_dir,
        snapshots_dir=tmp_path / "snapshots",
        slot="afterhours",
        target_trade_date="2026-12-28",
        run_time_bj="2026-12-28 20:30:12",
        run_start_time_bj="2026-12-28 20:30:01",
        compute_done_time_bj="2026-12-28 20:30:12",
        artifact_generated_time_bj="2026-12-28 20:30:15",
        published_at_bj="",
        batch_id="2026-12-28_afterhours_B01",
        trading_calendar_days=["2026-12-25", "2026-12-28", "2026-12-29"],
        minute_bars_by_code={
            "600000": {
                "fetched_at_bj": "2026-12-28 20:30:05",
                "complete": True,
                "missing_hhmms": [],
                "bars": [["0930", 10.95, 10.95, 10.95, 10.95, 100]],
            }
        },
        slot_payload={"slot": "afterhours", "target_trade_date": "2026-12-28", "data_time": "2026-12-28 15:00:00"},
        public_track_state=pt_state,
        public_track_nav_rows=[],
        public_track_trades=[],
        tracked_quotes={"as_of_date": "2026-12-28", "quotes_by_code": {}},
        eod_settlement={"trade_date": "2026-12-28", "quotes_by_code": {}},
        verification_status={"verified": False, "tag": "【未验证】", "span_days": 1, "snapshot_days": 1},
        calendar_renewal_warning="",
        settings_cfg=load_settings(),
    )
    manifest = json.loads(written["manifest"].read_text(encoding="utf-8"))
    latest = json.loads(written["latest"].read_text(encoding="utf-8"))
    hist = json.loads(written["history"].read_text(encoding="utf-8"))
    cal_doc = json.loads((site_dir / "trading_calendar.json").read_text(encoding="utf-8"))
    m1_doc = json.loads((site_dir / "minute" / "2026-12-28" / "600000.json").read_text(encoding="utf-8"))

    assert manifest["batch_id"] == "2026-12-28_afterhours_B01"
    assert hist["eod_settlement"]["batch_id"] == "2026-12-28_afterhours_B01"
    assert cal_doc["batch_id"] == "2026-12-28_afterhours_B01"
    assert m1_doc["batch_id"] == "2026-12-28_afterhours_B01"
    assert latest["run_start_time_bj"] == "2026-12-28 20:30:01"
    assert latest["compute_done_time_bj"] == "2026-12-28 20:30:12"
    assert latest["artifact_generated_time_bj"] == "2026-12-28 20:30:15"
    assert latest["published_at_bj"] == ""
    assert latest["published_status"] == "pending_deploy"
    assert manifest["batch_manifest"]["minute_codes"] == ["600000"]
