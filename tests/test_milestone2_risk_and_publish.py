"""Milestone 2 Task 2.2 RED->GREEN tests: 3-flag decoupled risk status (000793), immutable CAS publish, anti-mix SW/JS, quality gates, research dataset."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ashare.backtest.engine import (
    BAR_FLAG_BUY_RISK_UNKNOWN,
    BAR_FLAG_BUY_RISK_WARNING,
    BAR_FLAG_LIMIT_ST_5PCT,
    BAR_FLAG_LIMIT_UNKNOWN,
    BAR_FLAG_TRADABLE,
    run_pack_backtest_simulation,
)
from ashare.backtest.pack import (
    CASConflictError,
    ShardIntegrityError,
    load_monthly_shards,
    merge_monthly_shards,
    split_pack_into_monthly_shards,
    write_monthly_shards,
)
from ashare.backtest.risk_status import (
    BUY_RISK_NORMAL,
    BUY_RISK_UNKNOWN,
    BUY_RISK_WARNING,
    FLAG_OFF,
    FLAG_ON,
    FLAG_UNKNOWN,
    PRICE_LIMIT_ST_5PCT,
    PRICE_LIMIT_STANDARD_10PCT,
    PRICE_LIMIT_UNKNOWN,
    parse_cninfo_announcement_to_events,
    resolve_daily_risk_states,
    validate_dataset_coverage_and_integrity,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_three_flag_risk_state_machine_000793_dual_revoke_reimpose_prewindow_and_correction() -> None:
    """Covers all 5 compound risk-warning scenarios + CNINFO compound title parser."""
    # 0. CNINFO compound announcement title (000793 style: revoke *ST while continuing ST!)
    parsed = parse_cninfo_announcement_to_events(
        code="000793",
        title="华闻传媒：关于撤销退市风险警示并继续实施其他风险警示暨复牌的公告",
        ann_date="2026-07-30",
        next_trading_day="2026-07-31",
    )
    flags_actions = {(e["flag"], e["action"], e["effective_date"]) for e in parsed}
    assert ("delist_risk_warning", "REVOKE", "2026-07-31") in flags_actions
    assert ("other_risk_warning", "IMPLEMENT", "2026-07-31") in flags_actions

    days = ["2026-07-28", "2026-07-29", "2026-07-30", "2026-07-31", "2026-08-03", "2026-08-04", "2026-08-05"]

    # 1. 000793: pre-window *ST & ST active -> 2026-07-31 revokes *ST, ST stays ON -> STILL blocked on 07-31!
    #    Then 2026-08-03 revokes ST -> ALL 3 OFF -> buy allowed! Then 2026-08-05 re-imposes ST -> blocked again!
    ev_793 = [
        {"event_id": "e1", "code": "000793", "flag": "delist_risk_warning", "action": "IMPLEMENT", "effective_date": "2026-04-30", "first_seen_at": "2026-04-29", "source": "cninfo", "revision_type": "as_reported"},
        {"event_id": "e2", "code": "000793", "flag": "other_risk_warning", "action": "IMPLEMENT", "effective_date": "2026-04-30", "first_seen_at": "2026-04-29", "source": "cninfo", "revision_type": "as_reported"},
        {"event_id": "e3", "code": "000793", "flag": "delist_risk_warning", "action": "REVOKE", "effective_date": "2026-07-31", "first_seen_at": "2026-07-30", "source": "cninfo", "revision_type": "as_reported"},
        {"event_id": "e4", "code": "000793", "flag": "other_risk_warning", "action": "REVOKE", "effective_date": "2026-08-03", "first_seen_at": "2026-08-02", "source": "cninfo", "revision_type": "as_reported"},
        {"event_id": "e5", "code": "000793", "flag": "other_risk_warning", "action": "IMPLEMENT", "effective_date": "2026-08-05", "first_seen_at": "2026-08-04", "source": "cninfo", "revision_type": "as_reported"},
    ]
    st_793 = resolve_daily_risk_states(
        "000793",
        days,
        events=ev_793,
        initial_flags={"delist_risk_warning": FLAG_OFF, "other_risk_warning": FLAG_OFF, "delisting_period": FLAG_OFF},
        st_change_date="2026-07-06",
    )
    # Pre-window events active on 2026-07-28
    assert st_793["2026-07-28"]["delist_risk_warning"] == FLAG_ON
    assert st_793["2026-07-28"]["other_risk_warning"] == FLAG_ON
    assert st_793["2026-07-28"]["buy_risk_flag"] == BUY_RISK_WARNING
    # 2026-07-31: *ST OFF, ST still ON -> MUST STILL BLOCK NEW BUY!
    assert st_793["2026-07-31"]["delist_risk_warning"] == FLAG_OFF
    assert st_793["2026-07-31"]["other_risk_warning"] == FLAG_ON
    assert st_793["2026-07-31"]["buy_risk_flag"] == BUY_RISK_WARNING
    # Post-2026-07-06 -> ST also has 10% limit
    assert st_793["2026-07-31"]["price_limit_flag"] == PRICE_LIMIT_STANDARD_10PCT
    # 2026-08-03 & 08-04: sequential dual revocation -> ALL 3 OFF -> NORMAL_CONFIRMED!
    assert st_793["2026-08-03"]["buy_risk_flag"] == BUY_RISK_NORMAL
    assert st_793["2026-08-04"]["buy_risk_flag"] == BUY_RISK_NORMAL
    # 2026-08-05: re-imposed ST -> blocked again!
    assert st_793["2026-08-05"]["other_risk_warning"] == FLAG_ON
    assert st_793["2026-08-05"]["buy_risk_flag"] == BUY_RISK_WARNING

    # 2. Post-hoc correction announcement: as_reported vs revised views differ properly
    ev_corr = [
        {"event_id": "c1", "code": "600111", "flag": "other_risk_warning", "action": "IMPLEMENT", "effective_date": "2026-07-29", "first_seen_at": "2026-07-28", "source": "cninfo", "revision_type": "as_reported"},
        {"event_id": "c2", "code": "600111", "flag": "other_risk_warning", "action": "CORRECTION", "supersedes_event_id": "c1", "corrected_action": "IMPLEMENT", "effective_date": "2026-07-31", "first_seen_at": "2026-08-03", "source": "cninfo", "revision_type": "revised"},
    ]
    pit_view = resolve_daily_risk_states(
        "600111",
        days,
        events=ev_corr,
        initial_flags={"delist_risk_warning": FLAG_OFF, "other_risk_warning": FLAG_OFF, "delisting_period": FLAG_OFF},
        view_mode="as_reported",
    )
    rev_view = resolve_daily_risk_states(
        "600111",
        days,
        events=ev_corr,
        initial_flags={"delist_risk_warning": FLAG_OFF, "other_risk_warning": FLAG_OFF, "delisting_period": FLAG_OFF},
        view_mode="revised",
    )
    assert pit_view["2026-07-29"]["buy_risk_flag"] == BUY_RISK_WARNING
    assert rev_view["2026-07-29"]["buy_risk_flag"] == BUY_RISK_NORMAL
    assert rev_view["2026-07-31"]["buy_risk_flag"] == BUY_RISK_WARNING

    # 3. Pre-2026-07-06 UNKNOWN risk status: decoupled buy_risk_flag vs price_limit_flag!
    pre_days = ["2026-05-06", "2026-05-07"]
    unk_no_evidence = resolve_daily_risk_states(
        "600222",
        pre_days,
        events=[],
        initial_flags={"delist_risk_warning": FLAG_UNKNOWN, "other_risk_warning": FLAG_OFF, "delisting_period": FLAG_OFF},
        daily_bars={"2026-05-06": {"close": 10.0, "preclose": 10.0, "high": 10.2, "low": 9.8}},
        st_change_date="2026-07-06",
    )
    assert unk_no_evidence["2026-05-06"]["buy_risk_flag"] == BUY_RISK_UNKNOWN
    # NEVER silently apply ST 5% when risk is UNKNOWN! Must be LIMIT_UNKNOWN (pending_review)
    assert unk_no_evidence["2026-05-06"]["price_limit_flag"] == PRICE_LIMIT_UNKNOWN

    # With reliable >5.5% intraday move evidence, price_limit_flag proves 10% standard limit while buy_risk stays UNKNOWN
    unk_with_10pct_proof = resolve_daily_risk_states(
        "600222",
        pre_days,
        events=[],
        initial_flags={"delist_risk_warning": FLAG_UNKNOWN, "other_risk_warning": FLAG_OFF, "delisting_period": FLAG_OFF},
        daily_bars={"2026-05-06": {"close": 10.80, "preclose": 10.0, "high": 10.80, "low": 9.90}},
        st_change_date="2026-07-06",
    )
    assert unk_with_10pct_proof["2026-05-06"]["buy_risk_flag"] == BUY_RISK_UNKNOWN
    assert unk_with_10pct_proof["2026-05-06"]["price_limit_flag"] == PRICE_LIMIT_STANDARD_10PCT


def test_decoupled_buy_risk_unknown_does_not_apply_5pct_st_limit_to_existing_holding_py_and_js() -> None:
    """Existing holding on pre-2026-07-06 with RISK_UNKNOWN + standard 10% limit exits at -7% (NOT clamped at -5% ST!);
    with RISK_UNKNOWN + LIMIT_UNKNOWN pauses exit with pending_review=True (NEVER applies 5% ST limit!)."""
    cfg = {
        "max_positions": 1,
        "lot_size": 100,
        "fees": {"commission_rate": 0.0, "commission_min": 0.0, "transfer_fee_rate": 0.0, "sell_stamp_duty_rate": 0.0, "max_roundtrip_fee_pct": 0.05, "slippage_one_way_pct": 0.0},
        "rules": {"t_plus_one": True, "st_limit_change_date": "2026-07-06"},
        "risk": {"sizing_mode": "small_cap_monotonic", "elastic_single_lot_max_equity_pct": 1.0, "normal_single_position_max_pct": 1.0, "defensive_max_total_exposure_pct": 1.0, "defensive_max_single_position_pct": 1.0, "caution_drawdown_pct": 0.50, "max_drawdown_pause_pct": 0.90},
    }

    def _make_pack(day1_flags: int) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "start_date": "2026-05-06",
            "end_date": "2026-05-08",
            "score_benchmark": "000001",
            "max_hold_trading_days": 0,
            "strategy": {"sentiment_buy_min": 45.0, "sentiment_buy_max": 82.0, "min_stock_score": 72.0, "stop_loss_min_pct": 0.07, "stop_loss_max_pct": 0.07, "take_profit_mode": "trailing", "take_profit_pct": 0.0, "ma10_exit_enabled": True, "st_limit_change_date": "2026-07-06"},
            "days": ["2026-05-06", "2026-05-07", "2026-05-08"],
            "sentiment": [65.0, 40.0, 40.0],
            "market_regime": [2, 2, 2],
            "benchmarks": {"000001": [3500.0, 3500.0, 3500.0], "000300": [3900.0, 3900.0, 3900.0], "399001": [10000.0, 10000.0, 10000.0], "399006": [2100.0, 2100.0, 2100.0], "000688": [1200.0, 1200.0, 1200.0]},
            "stocks": {"600301": "既有持仓测试股"},
            "daily_candidates": [[["600301", 90.0, 9.80, 10.50, 9.30, 0.0]], [], []],
            "bars": {
                "600301": [
                    [0, 10.00, 10.00, 10.00, 10.00, 10.00, 9.50, BAR_FLAG_TRADABLE],
                    # Day 1 drops -8% to 9.20 (below stop_loss 9.30, below 5% ST floor 9.50, above 10% floor 9.00)
                    [1, 9.20, 9.40, 9.10, 9.20, 10.00, 9.50, day1_flags],
                    [2, 9.20, 9.20, 9.20, 9.20, 9.20, 9.50, BAR_FLAG_TRADABLE],
                ]
            },
            "dividends": {},
        }

    # Case A: RISK_UNKNOWN only (reliable 10% limit!) -> exits at 9.20 (NOT falsely clamped at 9.50 ST 5% limit!)
    pack_10 = _make_pack(BAR_FLAG_TRADABLE | BAR_FLAG_BUY_RISK_UNKNOWN)
    r_10 = run_pack_backtest_simulation(pack_10, initial_capital=1500.0, entry_mode="close_t", exit_mode="close_t", drawdown_mode="off", account_cfg=cfg)
    sells_10 = [t for t in r_10["trades"] if t["side"] == "SELL"]
    assert len(sells_10) == 1
    assert sells_10[0]["trade_date"] == "2026-05-07"
    assert sells_10[0]["exec_price"] == 9.20  # NOT clamped to 9.50!

    # Case B: RISK_UNKNOWN + LIMIT_UNKNOWN -> pauses Day 1 exit with pending_review instead of assuming 5% ST limit!
    pack_unk = _make_pack(BAR_FLAG_TRADABLE | BAR_FLAG_BUY_RISK_UNKNOWN | BAR_FLAG_LIMIT_UNKNOWN)
    r_unk = run_pack_backtest_simulation(pack_unk, initial_capital=1500.0, entry_mode="close_t", exit_mode="close_t", drawdown_mode="off", account_cfg=cfg)
    assert r_unk["summary"]["pending_review_count"] >= 1
    sells_unk = [t for t in r_unk["trades"] if t["side"] == "SELL"]
    assert all(t["trade_date"] != "2026-05-07" for t in sells_unk)

    # Case C: Verify identical behavior in Node.js site/js/backtest.js!
    js = f"""
    import {{ runBacktestFromPack }} from "./site/js/backtest.js";
    const cfg = {json.dumps(cfg)};
    const r10 = runBacktestFromPack({json.dumps(pack_10)}, {{ initialCapital: 1500, entryMode: "close_t", exitMode: "close_t", drawdownMode: "off", accountCfg: cfg }});
    const rUnk = runBacktestFromPack({json.dumps(pack_unk)}, {{ initialCapital: 1500, entryMode: "close_t", exitMode: "close_t", drawdownMode: "off", accountCfg: cfg }});
    const s10 = r10.trades.filter(t => t.side === "SELL");
    const sUnk = rUnk.trades.filter(t => t.side === "SELL");
    console.log(JSON.stringify({{ px10: s10[0]?.exec_price, date10: s10[0]?.trade_date, unkRev: rUnk.summary.pending_review_count, unkSoldDay1: sUnk.some(t => t.trade_date === "2026-05-07") }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", js], cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    js_out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert js_out["px10"] == 9.20 and js_out["date10"] == "2026-05-07"
    assert js_out["unkRev"] >= 1 and js_out["unkSoldDay1"] is False


def test_immutable_versioned_shards_cas_conflict_interruption_and_cross_version_antimix(tmp_path: Path) -> None:
    """Immutable v/<build_id>/<ym>.json + SHA-256 + parent CAS rejects stale writer + mid-upload interruption keeps old index + Py/JS block cross-version mixing."""
    pack = {
        "schema_version": 1,
        "start_date": "2026-01-05",
        "end_date": "2026-02-05",
        "score_benchmark": "000001",
        "max_hold_trading_days": 0,
        "strategy": {"st_limit_change_date": "2026-07-06"},
        "days": ["2026-01-05", "2026-02-05"],
        "sentiment": [60.0, 62.0],
        "market_regime": [2, 2],
        "benchmarks": {"000001": [3500.0, 3550.0]},
        "stocks": {"600001": "测试股"},
        "daily_candidates": [[["600001", 85.0, 9.9, 10.2, 9.5, 0.0]], []],
        "bars": {"600001": [[0, 10.0, 10.1, 9.9, 10.0, 9.9, 9.8, 1], [1, 10.1, 10.2, 10.0, 10.1, 10.0, 9.9, 1]]},
        "dividends": {},
    }
    out_dir = tmp_path / "backtest"

    # Build 1 -> v/B1/
    idx1, sh1 = split_pack_into_monthly_shards(pack, version="B1", build_id="B1")
    write_monthly_shards(out_dir, idx1, sh1, build_id="B1", expected_parent_build_id="")
    disk_idx1 = json.loads((out_dir / "index.json").read_text(encoding="utf-8"))
    assert disk_idx1["build_id"] == "B1"
    assert disk_idx1["months"][0]["file"] == "v/B1/2026-01.json"
    assert len(disk_idx1["months"][0]["sha256"]) == 64
    assert (out_dir / "v" / "B1" / "2026-01.json").exists()

    # Build 2 starts from parent B1 and succeeds -> index flips to B2, v/B1/ stays preserved (keep_generations=2)
    idx2, sh2 = split_pack_into_monthly_shards(pack, version="B2", build_id="B2")
    write_monthly_shards(out_dir, idx2, sh2, build_id="B2", expected_parent_build_id="B1")
    disk_idx2 = json.loads((out_dir / "index.json").read_text(encoding="utf-8"))
    assert disk_idx2["build_id"] == "B2"
    assert (out_dir / "v" / "B1" / "2026-01.json").exists()  # Previous generation preserved!
    assert (out_dir / "v" / "B2" / "2026-01.json").exists()

    # Slow Build 3 also started from stale parent B1 -> CAS MUST REJECT and preserve B2!
    idx3, sh3 = split_pack_into_monthly_shards(pack, version="B3", build_id="B3")
    with pytest.raises(CASConflictError):
        write_monthly_shards(out_dir, idx3, sh3, build_id="B3", expected_parent_build_id="B1")
    assert json.loads((out_dir / "index.json").read_text(encoding="utf-8"))["build_id"] == "B2"
    assert not (out_dir / "v" / "B3").exists()  # Failed staging cleaned up

    # Mid-publish crash BEFORE index flip MUST preserve valid B2 index!
    idx4, sh4 = split_pack_into_monthly_shards(pack, version="B4", build_id="B4")
    with pytest.raises(RuntimeError, match="SIMULATED_UPLOAD_ABORT"):
        write_monthly_shards(out_dir, idx4, sh4, build_id="B4", expected_parent_build_id="B2", _fail_before_index_flip=True)
    assert json.loads((out_dir / "index.json").read_text(encoding="utf-8"))["build_id"] == "B2"
    _, reloaded_ok = load_monthly_shards(out_dir)
    assert reloaded_ok["days"] == ["2026-01-05", "2026-02-05"]

    # Cross-version shard mixing MUST fail in BOTH Python & JS!
    mixed_shards = [sh1["2026-01"], sh2["2026-02"]]
    with pytest.raises(ShardIntegrityError):
        merge_monthly_shards(disk_idx2, mixed_shards)

    js = f"""
    import {{ mergeBacktestShards }} from "./site/js/backtest.js";
    let blocked = false;
    try {{
      mergeBacktestShards({json.dumps(disk_idx2)}, {json.dumps(mixed_shards)});
    }} catch (e) {{
      blocked = String(e.message || e).includes("SHARD_VERSION_MISMATCH");
    }}
    console.log(JSON.stringify({{ blocked }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", js], cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout.strip().splitlines()[-1])["blocked"] is True


def test_full_date_quality_gate_rejects_flat_unclosed_day_and_missing_holding_bar() -> None:
    """Quality gate catches 2026-12-28 02:28 flat tradable=0 pollution AND missing intermediate holding bars."""
    # 1. Polluted day (all stocks tradestatus=0 on 2026-12-28 + repeated flat benchmark closes)
    bad_raw = {
        "600001": {
            "2026-12-25": {"open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "preclose": 9.9, "volume": 10000, "amount": 1e5, "tradestatus": 1},
            "2026-12-28": {"open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0, "preclose": 10.0, "volume": 0.0, "amount": 0.0, "tradestatus": 0},
        },
        "600002": {
            "2026-12-25": {"open": 20.0, "high": 20.2, "low": 19.8, "close": 20.1, "preclose": 20.0, "volume": 10000, "amount": 2e5, "tradestatus": 1},
            "2026-12-28": {"open": 20.1, "high": 20.1, "low": 20.1, "close": 20.1, "preclose": 20.1, "volume": 0.0, "amount": 0.0, "tradestatus": 0},
        },
    }
    bad_bench = {
        bc: {
            "2026-12-25": {"close": 3500.0, "amount": 5e11},
            "2026-12-28": {"close": 3500.0, "amount": 0.0},
        }
        for bc in ("000001", "000300", "399001", "399006", "000688")
    }
    rep_bad = validate_dataset_coverage_and_integrity(
        trading_days=["2026-12-25", "2026-12-28"],
        raw_bars=bad_raw,
        benchmarks=bad_bench,
        ipo_dates={"600001": "2020-01-01", "600002": "2020-01-01"},
        delist_dates={},
        required_holding_codes={"600001"},
    )
    assert rep_bad["ok"] is False
    assert any("2026-12-28" in err for err in rep_bad["errors"])

    # 2. Missing intermediate day bar for a held stock -> MUST FAIL!
    mid_missing_raw = {
        "600001": {
            "2026-12-24": {"open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0, "preclose": 9.9, "volume": 10000, "amount": 1e5, "tradestatus": 1},
            # 2026-12-25 MISSING completely!
            "2026-12-28": {"open": 10.2, "high": 10.3, "low": 10.1, "close": 10.2, "preclose": 10.0, "volume": 10000, "amount": 1e5, "tradestatus": 1},
        },
        "600002": {
            "2026-12-24": {"open": 20.0, "high": 20.1, "low": 19.9, "close": 20.0, "preclose": 19.9, "volume": 10000, "amount": 2e5, "tradestatus": 1},
            "2026-12-25": {"open": 20.1, "high": 20.2, "low": 20.0, "close": 20.1, "preclose": 20.0, "volume": 10000, "amount": 2e5, "tradestatus": 1},
            "2026-12-28": {"open": 20.2, "high": 20.3, "low": 20.1, "close": 20.2, "preclose": 20.1, "volume": 10000, "amount": 2e5, "tradestatus": 1},
        },
    }
    good_bench = {
        bc: {
            "2026-12-24": {"close": 3490.0, "amount": 5e11},
            "2026-12-25": {"close": 3500.0, "amount": 5.1e11},
            "2026-12-28": {"close": 3515.0, "amount": 5.2e11},
        }
        for bc in ("000001", "000300", "399001", "399006", "000688")
    }
    rep_mid = validate_dataset_coverage_and_integrity(
        trading_days=["2026-12-24", "2026-12-25", "2026-12-28"],
        raw_bars=mid_missing_raw,
        benchmarks=good_bench,
        ipo_dates={"600001": "2020-01-01", "600002": "2020-01-01"},
        delist_dates={},
        required_holding_codes={"600001"},
    )
    assert rep_mid["ok"] is False
    assert any("600001" in err and "2026-12-25" in err for err in rep_mid["errors"])


def test_same_day_revision_stale_minute_vs_new_eod_halts_batch_in_js_and_sw() -> None:
    """Same-day revision with old minute batch_id (or missing batch_id) vs new EOD batch_id MUST halt settlement cleanly, and sw.js keys /data/minute/ with query search."""
    sw_text = (REPO_ROOT / "site" / "sw.js").read_text(encoding="utf-8")
    assert "/data/minute/" in sw_text
    assert 'url.searchParams.get("b")' in sw_text

    js = """
    import { buildEffectiveAccountCfg, replayMissedEodDays } from "./site/js/engine.js";
    import { normalizeLocalAccount } from "./site/js/storage.js";
    const cfg = buildEffectiveAccountCfg({});
    const opts = { feesCfg: cfg.fees, riskCfg: cfg.risk, tradingCalendar: ["2026-12-25", "2026-12-28"], latestTradeDate: "2026-12-28" };
    const acc = normalizeLocalAccount({
      initialCapital: 20000,
      cash: 20000,
      navShares: 20000,
      peakUnitNav: 1,
      allTimePeakUnitNav: 1,
      lastSettledDate: "2026-12-25",
      positions: [],
      pendingOrders: [],
      trades: [],
      navHistory: [],
    });
    const baseEod = {
      trade_date: "2026-12-28",
      batch_id: "2026-12-28_afterhours_v2",
      quotes_by_code: {},
      market_regime: { is_attack: true, regime: "attack" },
      sentiment_score: 60,
    };
    const rStale = replayMissedEodDays(acc, [{
      trade_date: "2026-12-28",
      eod_settlement: baseEod,
      minute_batch_id: "2026-12-28_afterhours_v1",
    }], opts);
    const rMissing = replayMissedEodDays(acc, [{
      trade_date: "2026-12-28",
      eod_settlement: baseEod,
      minute_batch_id: "",
    }], opts);
    const rMatch = replayMissedEodDays(acc, [{
      trade_date: "2026-12-28",
      eod_settlement: baseEod,
      minute_batch_id: "2026-12-28_afterhours_v2",
    }], opts);
    console.log(JSON.stringify({
      staleBlocked: rStale.blockedReason,
      staleLast: rStale.account.lastSettledDate,
      missingBlocked: rMissing.blockedReason,
      missingLast: rMissing.account.lastSettledDate,
      matchSettled: rMatch.settledDates,
      matchBlocked: rMatch.blockedReason,
    }));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", js], cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["staleBlocked"] == "BATCH_MISMATCH"
    assert out["staleLast"] == "2026-12-25"
    assert out["missingBlocked"] == "BATCH_MISMATCH"
    assert out["missingLast"] == "2026-12-25"
    assert out["matchSettled"] == ["2026-12-28"]
    assert out["matchBlocked"] == ""
