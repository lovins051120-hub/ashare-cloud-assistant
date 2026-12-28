"""Milestone 3 Task 3.2 RED->GREEN tests: pre-truncation versioned metrics, strict ledger gap halt, snapshot integrity, UI open_t1/前向模拟验证 & news lexicon fixes."""

from __future__ import annotations

import json
import re
import subprocess
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from ashare.config import BEIJING_TZ, load_account_config, load_settings
from ashare.engine.metrics import compute_full_ledger_metrics
from ashare.engine.news_analyzer import analyze_news_item
from ashare.engine.reporting import check_verification_status
from ashare.engine.versioning import compute_strategy_rule_version
from ashare.site_builder import publish_public_track_only

REPO_ROOT = Path(__file__).resolve().parents[1]


def _gen_weekdays(start: date, count: int) -> list[str]:
    out: list[str] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def test_pre_truncation_full_ledger_metrics_edge_cases_and_py_js_parity(tmp_path: Path) -> None:
    """Computes full-ledger metrics BEFORE [-180:]/[-50:] truncation, handles edge cases, and matches JS engine.js 100%."""
    # Build 220 trading days where the BIG drawdown happened in days 10..20 (BEFORE the last 180 days!)
    dates = _gen_weekdays(date(2025, 1, 2), 220)
    nav_rows: list[dict[str, Any]] = []
    cur_nav = 1.0
    all_peak = 1.0
    for i, d in enumerate(dates):
        if i == 5:
            cur_nav = 1.25
        elif i == 15:
            cur_nav = 1.00  # Exact 20.00% global drawdown BEFORE the last-180 slice!
        elif i > 15:
            cur_nav = round(1.00 + (i - 15) * 0.0015, 6)
        all_peak = max(all_peak, cur_nav)
        gdd = round((all_peak - cur_nav) / all_peak * 100.0, 2) if all_peak > 0 else 0.0
        nav_rows.append(
            {
                "trade_date": d,
                "unit_nav": cur_nav,
                "peak_unit_nav": all_peak,
                "drawdown_pct": gdd,
                "cycle_drawdown_pct": gdd,
                "global_drawdown_pct": gdd,
                "exposure_pct": 50.0 if i % 2 == 0 else 0.0,
                "market_regime": "attack" if i % 3 != 0 else "bear",
                "positions_count": 1 if i % 2 == 0 else 0,
                "buy_paused": "false",
                "strategy_rule_version": "m2-r2-s1:abc",
                "nav_000001": 1.0,
                "excess_000001": 0.0,
            }
        )

    # 60 closed rounds (some split across 2 partial sells sharing 1 round_id!) -> >50 truncation!
    trades: list[dict[str, Any]] = []
    for r in range(60):
        td_buy = dates[r * 3]
        td_sell = dates[r * 3 + 1]
        rid = f"R-{r:03d}"
        ret = 5.0 if r % 3 != 0 else -2.0
        amb = "true" if r < 6 else "false"
        trades.append(
            {
                "trade_id": f"{td_buy}:BUY:600001:{r}",
                "order_id": f"O-B-{r}",
                "round_id": rid,
                "trade_date": td_buy,
                "side": "BUY",
                "code": "600001",
                "name": "测试股",
                "slot_weight": 0.5,
                "exec_price": 10.0,
                "fee_total": 5.0,
                "realized_return_pct": 0.0,
                "pricing_basis": "minute_sim",
                "path_ambiguous": "false",
                "strategy_rule_version": "m2-r2-s1:abc",
            }
        )
        # Round 0 split into two partial SELL rows sharing same round_id -> MUST aggregate as 1 closed round!
        if r == 0:
            trades.append(
                {
                    "trade_id": f"{td_sell}:SELL:600001:0a",
                    "order_id": "O-S-0a",
                    "round_id": rid,
                    "trade_date": td_sell,
                    "side": "SELL",
                    "code": "600001",
                    "name": "测试股",
                    "slot_weight": 0.25,
                    "exec_price": 10.5,
                    "fee_total": 3.0,
                    "realized_return_pct": 5.0,
                    "pricing_basis": "minute_sim",
                    "path_ambiguous": amb,
                    "strategy_rule_version": "m2-r2-s1:abc",
                }
            )
            trades.append(
                {
                    "trade_id": f"{td_sell}:SELL:600001:0b",
                    "order_id": "O-S-0b",
                    "round_id": rid,
                    "trade_date": td_sell,
                    "side": "SELL",
                    "code": "600001",
                    "name": "测试股",
                    "slot_weight": 0.25,
                    "exec_price": 10.5,
                    "fee_total": 3.0,
                    "realized_return_pct": 5.0,
                    "pricing_basis": "minute_sim",
                    "path_ambiguous": "false",
                    "strategy_rule_version": "m2-r2-s1:abc",
                }
            )
        else:
            trades.append(
                {
                    "trade_id": f"{td_sell}:SELL:600001:{r}",
                    "order_id": f"O-S-{r}",
                    "round_id": rid,
                    "trade_date": td_sell,
                    "side": "SELL",
                    "code": "600001",
                    "name": "测试股",
                    "slot_weight": 0.5,
                    "exec_price": 10.5 if ret > 0 else 9.8,
                    "fee_total": 6.0,
                    "realized_return_pct": ret,
                    "pricing_basis": "minute_sim",
                    "path_ambiguous": amb,
                    "strategy_rule_version": "m2-r2-s1:abc",
                }
            )

    m = compute_full_ledger_metrics(
        nav_rows,
        trades,
        positions=[],
        current_strategy_rule_version="m2-r2-s1:abc",
    )
    # Must see FULL 220 rows (including early 20% drawdown) & exact 60 aggregated rounds (NOT truncated 180/50!)
    assert m["nav_days_count"] == 220
    assert abs(m["global_max_drawdown_pct"] - 20.0) < 0.05
    assert m["closed_rounds_count"] == 60
    assert m["annualized_return_pct"] is not None
    assert m["sharpe_ratio"] is not None
    assert m["calmar_ratio"] is not None
    assert abs(m["avg_exposure_pct"] - 25.0) < 0.01
    assert m["path_ambiguous_count"] == 6
    assert m["path_ambiguous_share_pct"] > 0
    assert "attack" in m["regime_split_returns"] and "bear" in m["regime_split_returns"]

    # Edge cases: <60 calendar days -> annualized None; flat NAV -> sharpe None & calmar None
    short_flat = [
        {"trade_date": "2026-01-05", "unit_nav": 1.0, "exposure_pct": 0.0, "drawdown_pct": 0.0},
        {"trade_date": "2026-01-06", "unit_nav": 1.0, "exposure_pct": 0.0, "drawdown_pct": 0.0},
        {"trade_date": "2026-01-07", "unit_nav": 1.0, "exposure_pct": 0.0, "drawdown_pct": 0.0},
    ]
    m_edge = compute_full_ledger_metrics(short_flat, [], current_strategy_rule_version="m2-r2-s1:abc")
    assert m_edge["annualized_return_pct"] is None
    assert m_edge["sharpe_ratio"] is None
    assert m_edge["calmar_ratio"] is None

    # Verify site_builder computes full_metrics BEFORE [-180:]/[-50:] truncation!
    pt_path = publish_public_track_only(
        site_data_dir=tmp_path,
        public_track_state={"as_of_date": dates[-1], "unit_nav": nav_rows[-1]["unit_nav"], "strategy_rule_version": "m2-r2-s1:abc", "positions": []},
        public_track_nav_rows=nav_rows,
        public_track_trades=trades,
        settings_cfg=load_settings(),
    )
    pt_json = json.loads(pt_path.read_text(encoding="utf-8"))
    assert len(pt_json["nav_history"]) == 180
    assert len(pt_json["recent_trades"]) == 50
    assert pt_json["full_metrics"]["nav_days_count"] == 220
    assert abs(pt_json["full_metrics"]["global_max_drawdown_pct"] - 20.0) < 0.05
    assert pt_json["full_metrics"]["closed_rounds_count"] == 60

    # Verify 100% Python <-> Node.js parity on computeFullLedgerMetrics!
    fix_path = tmp_path / "m3_parity_fixture.json"
    fix_path.write_text(json.dumps({"nav_rows": nav_rows, "trades": trades, "short_flat": short_flat}), encoding="utf-8")
    js = f"""
    import fs from "node:fs";
    import {{ computeFullLedgerMetrics }} from "./site/js/engine.js";
    const fx = JSON.parse(fs.readFileSync({json.dumps(str(fix_path))}, "utf-8"));
    const m = computeFullLedgerMetrics(fx.nav_rows, fx.trades, {{ currentStrategyRuleVersion: "m2-r2-s1:abc" }});
    const e = computeFullLedgerMetrics(fx.short_flat, [], {{ currentStrategyRuleVersion: "m2-r2-s1:abc" }});
    console.log(JSON.stringify({{ m, e }}));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", js], cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    js_out = json.loads(proc.stdout.strip().splitlines()[-1])
    jm = js_out["m"]
    assert jm["nav_days_count"] == m["nav_days_count"]
    assert jm["closed_rounds_count"] == m["closed_rounds_count"]
    assert abs(jm["global_max_drawdown_pct"] - m["global_max_drawdown_pct"]) < 0.02
    assert abs(jm["cumulative_return_pct"] - m["cumulative_return_pct"]) < 0.02
    assert abs(jm["sharpe_ratio"] - m["sharpe_ratio"]) < 0.02
    assert abs(jm["calmar_ratio"] - m["calmar_ratio"]) < 0.02
    assert abs(jm["avg_exposure_pct"] - m["avg_exposure_pct"]) < 0.02
    assert js_out["e"]["annualized_return_pct"] is None
    assert js_out["e"]["sharpe_ratio"] is None
    assert js_out["e"]["calmar_ratio"] is None


def test_versioned_progress_29_plus_1_cross_version_positions_and_rule_version_invariance() -> None:
    """29 old-version rounds + 1 current-version round -> current version shows 1/30; cross-version open positions listed separately."""
    dates = _gen_weekdays(date(2025, 1, 2), 140)
    nav_rows = [
        {
            "trade_date": d,
            "unit_nav": 1.0 + i * 0.001,
            "exposure_pct": 40.0,
            "drawdown_pct": 0.0,
            "strategy_rule_version": "v_old:111" if i < 130 else "v_new:222",
        }
        for i, d in enumerate(dates)
    ]
    trades: list[dict[str, Any]] = []
    for r in range(30):
        ver = "v_old:111" if r < 29 else "v_new:222"
        trades.append(
            {
                "trade_id": f"S-{r}",
                "round_id": f"R-{r}",
                "trade_date": dates[min(r * 4 + 2, len(dates) - 1)],
                "side": "SELL",
                "code": "600001",
                "slot_weight": 0.5,
                "exec_price": 10.5,
                "realized_return_pct": 3.0,
                "pricing_basis": "minute_sim",
                "strategy_rule_version": ver,
            }
        )
    open_pos = [
        {"code": "600888", "name": "跨版本老仓", "buy_date": "2025-06-01", "strategy_rule_version": "v_old:111"},
        {"code": "600999", "name": "当前版本新仓", "buy_date": "2025-07-10", "strategy_rule_version": "v_new:222"},
    ]
    m = compute_full_ledger_metrics(
        nav_rows,
        trades,
        positions=open_pos,
        current_strategy_rule_version="v_new:222",
        snapshot_verification={"span_days": 200, "snapshot_days": 140, "current_version_span_days": 15, "current_version_snapshot_days": 10},
    )
    assert m["all_account_progress"]["closed_rounds"] == 30
    assert m["current_version_progress"]["closed_rounds"] == 1
    assert m["current_version_progress"]["min_rounds"] == 30
    assert m["current_version_progress"]["reached_min_sample_threshold"] is False
    assert m["current_version_progress"]["threshold_label"] == "未达到最低统计样本门槛"
    assert [p["code"] for p in m["cross_version_open_positions"]] == ["600888"]

    # When current version hits >=180d, >=120 snapshots, >=30 rounds, and no strict gap -> 达到最低统计样本门槛!
    m_pass = compute_full_ledger_metrics(
        [{**r, "strategy_rule_version": "v_new:222"} for r in nav_rows],
        [{**t, "strategy_rule_version": "v_new:222"} for t in trades],
        positions=[],
        current_strategy_rule_version="v_new:222",
        snapshot_verification={"span_days": 200, "snapshot_days": 140, "current_version_span_days": 200, "current_version_snapshot_days": 140},
    )
    assert m_pass["current_version_progress"]["reached_min_sample_threshold"] is True
    assert m_pass["current_version_progress"]["threshold_label"] == "达到最低统计样本门槛"

    # Rule version sensitivity: code rule change alters version even with same config; unchanged config+code stays identical
    settings = load_settings()
    acct = load_account_config()
    v1 = compute_strategy_rule_version(settings, acct, code_rule_semver="m2-r2-s1")
    v2 = compute_strategy_rule_version(settings, acct, code_rule_semver="m2-r3-s1")
    assert v1["strategy_rule_version"] != v2["strategy_rule_version"]
    assert v1["config_rule_hash"] == v2["config_rule_hash"]


def test_strict_ledger_gap_halt_and_recovery_after_backfill() -> None:
    """Missing minute bars triggering daily_approx HALTS strict ledger BEFORE the gap (never drops single trade & counts later days); backfill restores."""
    dates = _gen_weekdays(date(2026, 1, 5), 15)
    nav_rows = [
        {"trade_date": d, "unit_nav": 1.0 + i * 0.005, "exposure_pct": 50.0, "drawdown_pct": 0.0, "strategy_rule_version": "v1"}
        for i, d in enumerate(dates)
    ]
    trades_with_gap = [
        {"trade_id": "S1", "round_id": "R1", "trade_date": dates[4], "side": "SELL", "code": "600001", "realized_return_pct": 4.0, "pricing_basis": "minute_sim", "strategy_rule_version": "v1"},
        # Day index 10 hits missing minute bars -> daily_approx fallback!
        {"trade_id": "S2", "round_id": "R2", "trade_date": dates[10], "side": "SELL", "code": "600002", "realized_return_pct": -1.5, "pricing_basis": "daily_approx", "strategy_rule_version": "v1"},
        # Day index 13 is AFTER the gap -> MUST NOT count into strict sample until gap is backfilled & recomputed!
        {"trade_id": "S3", "round_id": "R3", "trade_date": dates[13], "side": "SELL", "code": "600003", "realized_return_pct": 6.0, "pricing_basis": "minute_sim", "strategy_rule_version": "v1"},
    ]
    m_gap = compute_full_ledger_metrics(nav_rows, trades_with_gap, current_strategy_rule_version="v1")
    assert m_gap["strict_ledger"]["halted"] is True
    assert m_gap["strict_ledger"]["halt_date"] == dates[10]
    assert m_gap["strict_ledger"]["strict_sample_days"] == 10  # Strictly days 0..9 before dates[10]!
    assert m_gap["strict_ledger"]["strict_closed_rounds"] == 1  # Strictly R1 only; R2 & post-gap R3 excluded!

    # After backfilling Day 10 with minute_sim & recomputing from before the gap -> strict resumes cleanly!
    trades_fixed = [dict(t, pricing_basis="minute_sim") for t in trades_with_gap]
    m_fixed = compute_full_ledger_metrics(nav_rows, trades_fixed, current_strategy_rule_version="v1")
    assert m_fixed["strict_ledger"]["halted"] is False
    assert m_fixed["strict_ledger"]["strict_sample_days"] == 15
    assert m_fixed["strict_ledger"]["strict_closed_rounds"] == 3


def test_snapshot_integrity_excludes_errors_and_counts_deliberate_flat_days(tmp_path: Path) -> None:
    """check_verification_status validates date/status/data_time/version, excludes error/corrupt snapshots, and counts valid flat days."""
    # Day 1: valid deliberate flat day (empty candidates / buy_signals -> MUST count!)
    d1 = tmp_path / "2026-01-05"
    d1.mkdir()
    (d1 / "close_decision.json").write_text(
        json.dumps({"status": "ok", "target_trade_date": "2026-01-05", "data_time": "2026-01-05 14:30:00", "candidates": [], "strategy_rule_version": "v_cur"}),
        encoding="utf-8",
    )
    # Day 2: error snapshot -> MUST NOT count!
    d2 = tmp_path / "2026-01-06"
    d2.mkdir()
    (d2 / "close_decision.json").write_text(
        json.dumps({"status": "error", "target_trade_date": "2026-01-06", "data_time": "2026-01-06 14:30:00", "strategy_rule_version": "v_cur"}),
        encoding="utf-8",
    )
    # Day 3: mismatched target_trade_date -> MUST NOT count!
    d3 = tmp_path / "2026-01-07"
    d3.mkdir()
    (d3 / "close_decision.json").write_text(
        json.dumps({"status": "ok", "target_trade_date": "2026-01-06", "data_time": "2026-01-07 14:30:00", "strategy_rule_version": "v_cur"}),
        encoding="utf-8",
    )
    # Day 4: valid old-version snapshot -> counts in total snapshot_days, NOT in current_version_snapshot_days!
    d4 = tmp_path / "2026-01-08"
    d4.mkdir()
    (d4 / "afterhours.json").write_text(
        json.dumps({"status": "ok", "target_trade_date": "2026-01-08", "data_time": "2026-01-08 20:30:00", "strategy_rule_version": "v_old"}),
        encoding="utf-8",
    )

    st = check_verification_status(tmp_path, "2026-01-08", current_strategy_rule_version="v_cur")
    assert st["snapshot_days"] == 2  # d1 + d4 only (d2 error & d3 date mismatch excluded!)
    assert st["current_version_snapshot_days"] == 1  # d1 only!
    assert st["invalid_or_error_days"] == 2
    assert st["threshold_label"] == "未达到最低统计样本门槛"


def test_news_lexicon_fixes_and_strategy_rule_version_invariance() -> None:
    """逆回购/正回购 no longer trigger 股份回购; 中国人民银行/证券时报 no longer false-tag 大金融; strategy_rule_version unchanged."""
    from datetime import datetime

    now = datetime(2026, 12, 28, 10, 0, 0, tzinfo=BEIJING_TZ)
    rev_repo = analyze_news_item(
        {
            "title": "央行今日开展1000亿元7天期逆回购操作，中标利率维持不变",
            "summary": "中国人民银行今日以固定利率、数量招标方式开展了1000亿元逆回购操作。",
            "time_bj": "2026-12-28 09:20:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert "股份回购" not in rev_repo["matched_signals"]
    assert rev_repo["direction"] == "neutral"
    assert "大金融" not in rev_repo["affected_sectors"]

    repo = analyze_news_item(
        {
            "title": "央行今日开展正回购操作回笼短期资金",
            "summary": "据证券时报、中国证券报、上海证券报、证券日报联合报道，公开市场开展常规正回购操作。",
            "time_bj": "2026-12-28 09:25:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert "股份回购" not in repo["matched_signals"]
    assert "大金融" not in repo["affected_sectors"]

    # Genuine stock buyback & genuine brokerage/bank sector still match accurately!
    buyback = analyze_news_item(
        {
            "title": "某半导体公司拟回购2亿元股份用于注销",
            "summary": "公司公告拟实施股份回购计划。",
            "time_bj": "2026-12-28 09:30:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert "股份回购" in buyback["matched_signals"]
    assert buyback["direction"] == "bullish"

    fin = analyze_news_item(
        {
            "title": "头部券商并购重组获批，商业银行板块走强",
            "summary": "资本市场深化改革推动券商板块上行。",
            "time_bj": "2026-12-28 09:35:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert "大金融" in fin["affected_sectors"]

    # Rule version remains exact current frozen hash!
    ver = compute_strategy_rule_version(load_settings(), load_account_config())
    assert ver["strategy_rule_version"] == "m2-r2-s1:43902c6aef6c"


def test_ui_forward_sim_copy_default_open_t1_zero_parens_and_readme_sync() -> None:
    """UI uses 前向模拟验证, defaults historical backtest to open_t1/open_t1 with zero parens in #backtest-form, and README is synced."""
    js = """
    import { renderVerifySegmentedTabs, renderBacktestSubTab } from "./site/js/backtest_view.js";
    const tabs = renderVerifySegmentedTabs("live");
    const html = renderBacktestSubTab({
      index: { start_date: "2025-12-29", end_date: "2026-12-28", months: [] },
      form: { capital: "20000", startDate: "2026-09-29", endDate: "2026-12-28", preset: "3m", benchmark: "000001", commissionRate: "0.0005", free5: false, maxPositions: 2, entryMode: "open_t1", exitMode: "open_t1", drawdownMode: "cooldown" },
      advancedOpen: true,
    });
    console.log(JSON.stringify({ tabs, html }));
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", js], cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert ">前向模拟验证<" in out["tabs"]
    assert ">实盘验证<" not in out["tabs"]

    form_match = re.search(r'<form id="backtest-form"[\s\S]*?</form>', out["html"])
    assert form_match is not None
    form_text = re.sub(r"<[^>]+>", "", form_match.group(0))
    assert not any(ch in form_text for ch in "()（）"), f"Found parentheses in #backtest-form: {form_text}"
    assert "次日开盘" in form_text and "收盘对照" in form_text

    app_js = (REPO_ROOT / "site" / "js" / "app.js").read_text(encoding="utf-8")
    assert "前向模拟验证" in app_js
    assert "实盘验证" not in app_js
    assert 'prev.entryMode === "close_t" ? "close_t" : "open_t1"' in app_js
    assert 'prev.exitMode === "close_t" ? "close_t" : "open_t1"' in app_js

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "不构成任何证券投资建议" in readme
    assert "诊股" in readme
    assert "前向模拟验证" in readme
    assert "科创 ETF 参考小栏" not in readme
    assert "requirements-backtest.txt" not in readme
