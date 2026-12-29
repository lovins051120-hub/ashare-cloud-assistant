"""Regression tests verifying ALL 12 Critical & Important findings from the whole-branch senior code review."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from ashare.account.paper import select_public_track_orders, settle_afterhours
from ashare.backtest.risk_status import (
    BUY_RISK_NORMAL,
    BUY_RISK_UNKNOWN,
    BUY_RISK_WARNING,
    FLAG_OFF,
    FLAG_ON,
    parse_cninfo_announcement_to_events,
    resolve_daily_risk_states,
    validate_dataset_coverage_and_integrity,
)
from ashare.config import load_account_config, load_settings
from ashare.engine.intraday_sim import EXPECTED_M1_HHMMS, simulate_position_day_m1
from ashare.engine.metrics import compute_full_ledger_metrics
from ashare.engine.reporting import check_verification_status
from ashare.site_builder import publish_slot_success

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_full_day_m1(base_px: float = 10.0, *, overrides: dict[str, tuple[float, float, float, float, int]] | None = None) -> list[list[Any]]:
    ov = overrides or {}
    bars: list[list[Any]] = []
    for h in EXPECTED_M1_HHMMS:
        if h in ov:
            op, hi, lo, cl, vol = ov[h]
        else:
            op = hi = lo = cl = base_px
            vol = 500
        bars.append([h, op, hi, lo, cl, vol])
    return bars


def test_review_1_and_2_trading_calendar_schema_and_eod_has_m1_wiring(tmp_path: Path) -> None:
    """Finding #1 & #2: site_builder writes both trading_days/days and stamps has_m1 on quotes_by_code; app.js handles both."""
    out = publish_slot_success(
        site_data_dir=tmp_path,
        snapshots_dir=tmp_path / "snaps",
        slot="afterhours",
        target_trade_date="2026-12-28",
        run_time_bj="2026-12-28 20:30:00",
        slot_payload={"data_time": "2026-12-28 20:30:00", "indices": {}, "sentiment": {"score": 55}, "market_regime": {"regime": "attack"}},
        public_track_state={"as_of_date": "2026-12-28", "unit_nav": 1.0, "positions": [], "pending_orders": []},
        public_track_nav_rows=[],
        public_track_trades=[],
        tracked_quotes={},
        eod_settlement={"trade_date": "2026-12-28", "quotes_by_code": {"600001": {"close": 10.0}}},
        verification_status={"verified": False, "tag": "【未验证】", "span_days": 0, "snapshot_days": 0},
        calendar_renewal_warning="",
        settings_cfg=load_settings(),
        trading_calendar_days=["2026-12-25", "2026-12-28"],
        minute_bars_by_code={"600001": {"bars": _make_full_day_m1(10.0), "complete": True}},
    )
    cal_doc = json.loads(out["trading_calendar"].read_text(encoding="utf-8"))
    assert cal_doc["trading_days"] == ["2026-12-25", "2026-12-28"]
    assert cal_doc["days"] == ["2026-12-25", "2026-12-28"]

    hist_doc = json.loads(out["history"].read_text(encoding="utf-8"))
    assert hist_doc["eod_settlement"]["minute_codes"] == ["600001"]
    assert hist_doc["eod_settlement"]["quotes_by_code"]["600001"]["has_m1"] is True

    app_js = (REPO_ROOT / "site" / "js" / "app.js").read_text(encoding="utf-8")
    assert "calDoc?.days" in app_js
    assert "eod.minute_codes" in app_js


def test_review_3_settle_afterhours_minute_sim_multi_sell_and_v4_columns() -> None:
    """Finding #3: personal settle_afterhours executes m1_bars, preserves 2 same-stock sells, and writes full v4 trade/NAV schema."""
    state: dict[str, Any] = {
        "initial_capital": 50000.0,
        "cash": 30000.0,
        "total_shares_units": 50000.0,
        "unit_nav": 1.0,
        "peak_unit_nav": 1.0,
        "all_time_peak_unit_nav": 1.0,
        "current_drawdown_pct": 0.0,
        "global_drawdown_pct": 0.0,
        "buy_paused": False,
        "positions": [
            {
                "code": "600001",
                "name": "测试股",
                "shares": 300,
                "sellable_shares": 300,
                "avg_cost": 10.0,
                "buy_date": "2026-12-25",
                "last_close": 10.0,
                "peak_price": 10.0,
                "trailing_stage": "initial",
                "stop_loss": 9.20,
                "take_profit": 0.0,
                "round_id": "R:2026-12-25:600001",
            }
        ],
        "pending_orders": [
            {"order_id": "S1", "side": "SELL", "code": "600001", "shares": 100, "ref_price": 10.1, "source_slot": "midday", "effective_start_ts": "13:00:00", "exec_end_ts": "13:15:00", "reason": "午盘先卖100"},
            {"order_id": "S2", "side": "SELL", "code": "600001", "shares": 200, "ref_price": 10.3, "source_slot": "close_decision", "effective_start_ts": "14:32:00", "exec_end_ts": "14:56:00", "reason": "尾盘再卖200"},
        ],
    }
    m1 = _make_full_day_m1(10.0, overrides={"1301": (10.20, 10.25, 10.15, 10.20, 300), "1433": (10.40, 10.45, 10.35, 10.40, 500)})
    res = settle_afterhours(
        state,
        target_trade_date="2026-12-28",
        daily_bars_by_code={"600001": {"open": 10.0, "high": 10.5, "low": 9.9, "close": 10.4, "prev_close": 10.0, "volume_lots": 5000, "amount_yuan": 5e6, "m1_bars": m1}},
        benchmark_closes={"000001": 3500.0},
    )
    sells = [t for t in res["trades_today"] if t["side"] == "SELL"]
    assert len(sells) == 2  # BOTH same-stock sells executed (not overwritten!)
    assert {t["order_id"] for t in sells} == {"S1", "S2"}
    assert all(t["pricing_basis"] == "minute_sim" for t in sells)
    assert all(t["round_id"] == "R:2026-12-25:600001" for t in sells)
    assert all(t["strategy_rule_version"] for t in sells)
    assert res["nav_row"]["strategy_rule_version"]
    assert "exposure_pct" in res["nav_row"] and "global_drawdown_pct" in res["nav_row"]


def test_review_4_5_11_risk_status_hints_delayed_as_reported_causal_5pct_and_cninfo_outage() -> None:
    """Findings #4, #5, #11: speculative hints NEVER emit REVOKE; delayed as_reported events activate on first_seen_at; causal 5% no lookahead; CNINFO outage fails closed; absent holding flagged."""
    # #4: Speculative / progress / inquiry / hint titles containing '撤销' MUST return []!
    for bad_title in (
        "关于公司股票可能被撤销退市风险警示的提示性公告",
        "关于撤销其他风险警示的进展公告",
        "关于撤销退市风险警示的问询函回复公告",
        "关于公司股票可能被撤销风险警示暨风险提示公告",
    ):
        assert parse_cninfo_announcement_to_events(code="600100", title=bad_title, ann_date="2026-06-01", next_trading_day="2026-06-02") == []

    # #5a: Delayed event in as_reported mode (first_seen_at > effective_date) activates on first_seen_at instead of being dropped!
    days = ["2026-07-20", "2026-07-21", "2026-07-22", "2026-07-23"]
    evs = [{"event_id": "d1", "code": "600100", "flag": "other_risk_warning", "action": "IMPLEMENT", "effective_date": "2026-07-21", "first_seen_at": "2026-07-23", "revision_type": "as_reported"}]
    pit = resolve_daily_risk_states("600100", days, events=evs, initial_flags={"delist_risk_warning": FLAG_OFF, "other_risk_warning": FLAG_OFF, "delisting_period": FLAG_OFF}, view_mode="as_reported")
    assert pit["2026-07-21"]["buy_risk_flag"] == BUY_RISK_NORMAL  # Not leaked before first_seen_at!
    assert pit["2026-07-22"]["buy_risk_flag"] == BUY_RISK_NORMAL
    assert pit["2026-07-23"]["buy_risk_flag"] == BUY_RISK_WARNING  # Activated on first_seen_at (NOT dropped!)

    # #5b: Causal 5% detection in as_reported mode does NOT leak future 5% hits backward!
    pre_days = ["2026-05-06", "2026-05-07", "2026-05-08", "2026-05-11", "2026-05-12"]
    bars_5pct = {
        "2026-05-06": {"preclose": 10.0, "open": 10.0, "high": 10.50, "low": 10.0, "close": 10.50, "tradestatus": 1},  # hit #1
        "2026-05-07": {"preclose": 10.50, "open": 10.50, "high": 11.03, "low": 10.50, "close": 11.03, "tradestatus": 1},  # hit #2
        "2026-05-08": {"preclose": 11.03, "open": 11.03, "high": 11.58, "low": 11.03, "close": 11.58, "tradestatus": 1},  # hit #3!
        "2026-05-11": {"preclose": 11.58, "open": 11.58, "high": 12.60, "low": 11.58, "close": 12.60, "tradestatus": 1},  # +8.8% proves ±10%!
        "2026-05-12": {"preclose": 12.60, "open": 12.60, "high": 12.70, "low": 12.50, "close": 12.65, "tradestatus": 1},
    }
    pit5 = resolve_daily_risk_states("600100", pre_days, events=[], initial_flags={"delist_risk_warning": FLAG_OFF, "other_risk_warning": FLAG_OFF, "delisting_period": FLAG_OFF}, daily_bars=bars_5pct, view_mode="as_reported")
    assert pit5["2026-05-06"]["other_risk_warning"] == FLAG_OFF  # Zero backward lookahead before 3rd hit!
    assert pit5["2026-05-08"]["other_risk_warning"] == FLAG_ON   # Confirmed at 3rd hit!
    assert pit5["2026-05-11"]["other_risk_warning"] == FLAG_OFF  # Broken by +8.8% move!

    # #11a: CNINFO outage fails closed to BUY_RISK_UNKNOWN (NEVER fail-open BUY_RISK_NORMAL!)
    outage = resolve_daily_risk_states("600100", ["2026-08-03"], events=[], current_name="正常名称", cninfo_available=False)
    assert outage["2026-08-03"]["buy_risk_flag"] == BUY_RISK_UNKNOWN

    # #11b: Holding completely absent from raw_bars MUST trigger quality gate error!
    rep = validate_dataset_coverage_and_integrity(
        trading_days=["2026-12-28"],
        raw_bars={"600001": {"2026-12-28": {"open": 10, "high": 10.2, "low": 9.9, "close": 10.1, "preclose": 10, "volume": 1000, "amount": 1e6, "tradestatus": 1}}},
        benchmarks={bc: {"2026-12-28": {"close": 3500.0, "amount": 5e11}} for bc in ("000001", "000300", "399001", "399006", "000688")},
        ipo_dates={"600001": "2020-01-01"},
        required_holding_codes={"600999"},  # Completely absent!
    )
    assert rep["ok"] is False
    assert any("600999" in e for e in rep["errors"])


def test_review_6_7_8_9_10_known_at_t1_addon_zero_share_locked_sl_and_strict_snapshot(tmp_path: Path) -> None:
    """Findings #6, #7, #8, #9, #10 verified in both Python & JS."""
    # #6: Full datetime known_at_bj ("2026-12-28 14:20:00") unfreezes canceled midday order at 14:30!
    pt_state = {
        "cash_weight": 0.5,
        "unit_nav": 1.0,
        "peak_unit_nav": 1.0,
        "current_drawdown_pct": 0.0,
        "buy_paused": False,
        "positions": [
            {"code": "600001", "name": "旧仓", "weight_shares": 0.05, "slot_weight": 0.5, "avg_cost": 10.0, "last_close": 10.0, "buy_date": "2026-12-25", "stop_loss": 9.2, "take_profit": 0.0}
        ],
        "pending_orders": [
            {
                "order_id": "MID1",
                "trade_date": "2026-12-28",
                "source_slot": "midday",
                "side": "BUY",
                "code": "600111",
                "slot_weight": 0.5,
                "known_at_bj": "2026-12-28 14:20:00",
                "known_status": "CANCELLED",
            }
        ],
    }
    sel = select_public_track_orders(
        state=pt_state,
        target_trade_date="2026-12-28",
        slot="close_decision",
        now_time_bj="14:30:00",
        sentiment={"score": 65.0},
        market_regime={"regime": "attack"},
        public_candidates=[{"code": "600222", "name": "新股", "price": 10.0, "ref_price": 10.0, "score": 85.0, "qualifies_public_rules": True, "max_buy_price": 10.2, "stop_loss": 9.5, "take_profit": 0.0}],
        live_position_quotes={"600001": {"price": 10.0, "close": 10.0}},
        board_lookup={},
        settings_cfg=load_settings(),
        account_cfg=load_account_config(),
    )
    # Because MID1 was known CANCELLED at 14:20 <= 14:25, slot #2 is freed -> 600222 MUST be selected!
    assert any(o["code"] == "600222" for o in sel["buy_signals"])

    # #9a: Explicit 0-share sell order MUST NOT hijack full rem_sellable!
    m1_normal = _make_full_day_m1(10.0)
    sim_zero = simulate_position_day_m1(
        m1_normal,
        sellable_shares=300,
        stop_loss=9.0,
        take_profit=0.0,
        trailing_stage="initial",
        pending_sell_rollover=False,
        sell_orders=[{"order_id": "ZERO", "shares": 0, "effective_start_ts": "13:00:00", "exec_end_ts": "13:15:00"}],
        limit_down=9.0,
        limit_up=11.0,
    )
    assert sim_zero["fills"] == [] and sim_zero["remaining_sellable_shares"] == 300

    # #9b: Locked limit-down stop-loss triggers rollover AND executes immediately on unlock!
    m1_unlock = _make_full_day_m1(
        10.0,
        overrides={
            "0931": (9.00, 9.00, 9.00, 9.00, 100),  # Locked at limit-down 9.00 <= stop_loss 9.50!
            "0932": (9.60, 9.70, 9.55, 9.65, 500),  # Unlocks above stop_loss -> MUST execute rollover stop exit!
        },
    )
    sim_unlock = simulate_position_day_m1(
        m1_unlock,
        sellable_shares=200,
        stop_loss=9.50,
        take_profit=0.0,
        trailing_stage="initial",
        pending_sell_rollover=False,
        limit_down=9.00,
        limit_up=11.00,
    )
    assert len(sim_unlock["fills"]) == 1
    assert sim_unlock["fills"][0]["exec_hhmm"] == "0932"
    assert sim_unlock["remaining_sellable_shares"] == 0
    assert sim_unlock["pending_sell_rollover_next"] is False

    # #8: insufficient_evidence halts strict ledger & caps displayed span/snapshot progress!
    m_ins = compute_full_ledger_metrics(
        [
            {"trade_date": "2026-01-05", "unit_nav": 1.0, "strategy_rule_version": "v1"},
            {"trade_date": "2026-01-06", "unit_nav": 1.01, "strategy_rule_version": "v1"},
            {"trade_date": "2026-01-07", "unit_nav": 1.02, "strategy_rule_version": "v1"},
        ],
        [{"trade_id": "T1", "trade_date": "2026-01-06", "side": "BUY", "code": "600001", "pricing_basis": "insufficient_evidence", "strategy_rule_version": "v1"}],
        current_strategy_rule_version="v1",
        snapshot_verification={"span_days": 200, "snapshot_days": 150, "current_version_span_days": 200, "current_version_snapshot_days": 150},
    )
    assert m_ins["strict_ledger"]["halted"] is True
    assert m_ins["all_account_progress"]["snapshot_days"] == 1  # Capped before 2026-01-06, NOT 150!
    assert m_ins["current_version_progress"]["snapshot_days"] == 1

    # #10: Partial/wrong-date-data_time snapshots MUST be rejected!
    d_part = tmp_path / "2026-01-05"
    d_part.mkdir()
    (d_part / "close_decision.json").write_text(json.dumps({"status": "partial", "target_trade_date": "2026-01-05", "data_time": "2026-01-05 14:30:00"}), encoding="utf-8")
    d_stale_dt = tmp_path / "2026-01-06"
    d_stale_dt.mkdir()
    (d_stale_dt / "close_decision.json").write_text(json.dumps({"status": "ok", "target_trade_date": "2026-01-06", "data_time": "2026-01-05 14:30:00"}), encoding="utf-8")
    st = check_verification_status(tmp_path, "2026-01-06")
    assert st["snapshot_days"] == 0 and st["invalid_or_error_days"] == 2

    # #7 & #9 JS parity: evaluateUserSignals respects same-day add-on T+1 & frozenSellShares; simulatePositionDayM1 matches Python!
    js = f"""
    import {{ evaluateUserSignals, simulatePositionDayM1 }} from "./site/js/engine.js";
    const acc = {{
      initialCapital: 50000,
      cash: 20000,
      totalSharesUnits: 50000,
      peakUnitNav: 1.0,
      buyPaused: false,
      positions: [{{
        code: "600001", name: "测试", shares: 200, sellableShares: 100, lockedTodayShares: 100,
        avgCost: 10.0, buyDate: "2026-12-25", lastBuyDate: "2026-12-28", lastClose: 9.0, stopLoss: 9.5, takeProfit: 0,
      }}],
      pendingOrders: [{{ orderId: "S1", tradeDate: "2026-12-28", side: "SELL", code: "600001", shares: 100 }}],
    }};
    const res = evaluateUserSignals({{
      slotCard: {{ slot: "close_decision", target_trade_date: "2026-12-28", status: "ok", decision_gates: {{}}, candidates: [], drilled_boards: [] }},
      trackedQuotes: {{ quotes: {{ "600001": {{ price: 9.0, close: 9.0 }} }} }},
      localAccount: acc,
      userSettings: {{ capital: 50000, maxPositions: 2 }},
    }});
    const m1u = {json.dumps(m1_unlock)};
    const sZero = simulatePositionDayM1(m1u, {{
      sellableShares: 300, stopLoss: 8.0, takeProfit: 0, trailingStage: "initial",
      sellOrders: [{{ orderId: "Z", shares: 0, effectiveStartTs: "13:00:00", execEndTs: "13:15:00" }}],
      limitDown: 9.0, limitUp: 11.0,
    }});
    const sUnlock = simulatePositionDayM1(m1u, {{
      sellableShares: 200, stopLoss: 9.5, takeProfit: 0, trailingStage: "initial",
      pendingSellRollover: false, limitDown: 9.0, limitUp: 11.0,
    }});
    console.log(JSON.stringify({{
      sellAlertsCount: res.sellAlerts.length,
      zeroFills: sZero.fills.length,
      unlockExec: sUnlock.fills[0]?.execHhmm,
      unlockRem: sUnlock.remainingSellableShares,
      unlockNext: sUnlock.pendingSellRolloverNext,
    }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", js], cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    js_out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert js_out["sellAlertsCount"] == 0  # All 100 sellable already frozen; 100 locked today NOT sellable!
    assert js_out["zeroFills"] == 0
    assert js_out["unlockExec"] == "0932" and js_out["unlockRem"] == 0 and js_out["unlockNext"] is False


def test_intraday_catchup_does_not_false_alert_before_afterhours() -> None:
    """Live intraday slots (premarket/auction/midday/close_decision) must expect EOD only through the prior trading day, while still flagging real prior/afterhours gaps and avoiding 2023-01-03 false window blocks for empty lastSettledDate."""
    js = """
    import * as eng from "./site/js/engine.js";
    const cal = ["2023-01-03", "2026-12-25", "2026-12-28", "2026-12-29"];
    const cfg = eng.buildEffectiveAccountCfg({});
    const middayManifest = {
      latest_trade_date: "2026-12-29",
      latest_slot: "midday",
      settled_dates: ["2026-12-28", "2026-12-25"],
    };
    const middayPriorGapManifest = {
      latest_trade_date: "2026-12-29",
      latest_slot: "midday",
      settled_dates: ["2026-12-25"],
    };
    const failedAfterhoursManifest = {
      latest_trade_date: "2026-12-29",
      latest_slot: "afterhours",
      settled_dates: ["2026-12-28", "2026-12-25"],
    };
    const settledAfterhoursManifest = {
      latest_trade_date: "2026-12-29",
      latest_slot: "afterhours",
      settled_dates: ["2026-12-29", "2026-12-28", "2026-12-25"],
    };

    const endMidday = eng.resolveExpectedSettledEndDate(middayManifest, cal);
    const endPriorGap = eng.resolveExpectedSettledEndDate(middayPriorGapManifest, cal);
    const endFailedAh = eng.resolveExpectedSettledEndDate(failedAfterhoursManifest, cal);
    const endSettledAh = eng.resolveExpectedSettledEndDate(settledAfterhoursManifest, cal);

    const acc28 = eng.initLocalAccount(20000, "2026-12-28", "2026-12-28");
    const acc25 = eng.initLocalAccount(20000, "2026-12-25", "2026-12-25");
    const accFresh = eng.initLocalAccount(20000, "2026-12-29", "");

    const repMiddayOk = eng.replayMissedEodDays(acc28, [], {
      feesCfg: cfg.fees,
      riskCfg: cfg.risk,
      tradingCalendar: cal,
      latestTradeDate: endMidday,
      oldestArchiveDate: "2026-12-25",
    });
    const repPriorGap = eng.replayMissedEodDays(acc25, [], {
      feesCfg: cfg.fees,
      riskCfg: cfg.risk,
      tradingCalendar: cal,
      latestTradeDate: endPriorGap,
      oldestArchiveDate: "2026-12-25",
    });
    const repFailedAh = eng.replayMissedEodDays(acc28, [], {
      feesCfg: cfg.fees,
      riskCfg: cfg.risk,
      tradingCalendar: cal,
      latestTradeDate: endFailedAh,
      oldestArchiveDate: "2026-12-25",
    });
    const repFresh = eng.replayMissedEodDays(accFresh, [], {
      feesCfg: cfg.fees,
      riskCfg: cfg.risk,
      tradingCalendar: cal,
      latestTradeDate: endMidday,
      oldestArchiveDate: "2026-12-25",
    });

    console.log(JSON.stringify({
      endMidday,
      endPriorGap,
      endFailedAh,
      endSettledAh,
      middayBlocked: repMiddayOk.blockedDate,
      middayReason: repMiddayOk.blockedReason,
      priorGapBlocked: repPriorGap.blockedDate,
      priorGapReason: repPriorGap.blockedReason,
      failedAhBlocked: repFailedAh.blockedDate,
      failedAhReason: repFailedAh.blockedReason,
      freshBlocked: repFresh.blockedDate,
      freshReason: repFresh.blockedReason,
    }));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", js], cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["endMidday"] == "2026-12-28"
    assert out["endPriorGap"] == "2026-12-28"
    assert out["endFailedAh"] == "2026-12-29"
    assert out["endSettledAh"] == "2026-12-29"
    assert out["middayBlocked"] == "" and out["middayReason"] == ""
    assert out["priorGapBlocked"] == "2026-12-28" and out["priorGapReason"] == "MISSING_HISTORY_DAY"
    assert out["failedAhBlocked"] == "2026-12-29" and out["failedAhReason"] == "MISSING_HISTORY_DAY"
    assert out["freshBlocked"] == "" and out["freshReason"] == ""

    app_text = (REPO_ROOT / "site" / "js" / "app.js").read_text(encoding="utf-8")
    assert "resolveExpectedSettledEndDate(" in app_text
    assert "(state.manifest.available_dates || []).sort()" not in app_text
