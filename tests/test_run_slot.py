"""Fully offline orchestration tests for capital-agnostic run_slot.py and GitHub Pages workflow."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import run_slot as rs  # noqa: E402
from ashare.account.paper import (  # noqa: E402
    init_public_track_state,
    load_public_track_nav,
    load_public_track_state,
    load_public_track_trades,
    save_public_track_state,
)
from ashare.calendar import SKIP_NON_TRADING_DAY, STALE_DATA, TradingCalendar  # noqa: E402
from ashare.config import BEIJING_TZ  # noqa: E402
from ashare.engine.reporting import assert_no_ai_cliches  # noqa: E402


def _make_kline_bars(
    end_date: str = "2026-12-25",
    count: int = 65,
    *,
    base_price: float = 10.0,
    today_close: float = 10.60,
    today_open: float = 10.45,
    today_high: float = 10.70,
    today_low: float = 10.40,
    amount_yuan: float = 2.0e8,
) -> list[dict[str, Any]]:
    cal = TradingCalendar.load()
    days = [d for d in cal._days if d <= end_date][-count:]
    bars: list[dict[str, Any]] = []
    for idx, d in enumerate(days):
        if d == end_date:
            cl, op, hi, lo, amt = today_close, today_open, today_high, today_low, amount_yuan * 1.6
        else:
            cl = round(base_price + (idx / max(len(days), 1)) * 0.40, 2)
            op = round(cl - 0.05, 2)
            hi = round(cl + 0.08, 2)
            lo = round(cl - 0.10, 2)
            amt = amount_yuan
        bars.append(
            {
                "date": d,
                "open": op,
                "close": cl,
                "high": hi,
                "low": lo,
                "volume_lots": round(amt / max(cl * 100.0, 1.0), 1),
                "amount_yuan": amt,
                "amplitude_pct": 2.0,
                "pct_chg": 1.2,
                "chg": 0.12,
                "turnover_rate_pct": 5.0,
                "source": "mock",
            }
        )
    return bars


def _install_mock_sources(
    monkeypatch: pytest.MonkeyPatch,
    *,
    target_date: str = "2026-12-25",
    quote_time: str = "2026-12-25 14:30:00",
    ths_hash: str = "hash_today_001",
    stock_today_close: float = 10.60,
    fail_degradable: bool = False,
) -> None:
    indices_data = {
        "000001": {"code": "000001", "name": "上证指数", "price": 3400.0, "prev_close": 3380.0, "pct_chg": 0.59, "amount_yuan": 6.0e11, "trade_date": target_date, "data_time": quote_time},
        "000300": {"code": "000300", "name": "沪深300", "price": 4000.0, "prev_close": 3980.0, "pct_chg": 0.50, "amount_yuan": 3.0e11, "trade_date": target_date, "data_time": quote_time},
        "399001": {"code": "399001", "name": "深证成指", "price": 11000.0, "prev_close": 10920.0, "pct_chg": 0.73, "amount_yuan": 7.5e11, "trade_date": target_date, "data_time": quote_time},
        "399006": {"code": "399006", "name": "创业板指", "price": 2250.0, "prev_close": 2230.0, "pct_chg": 0.90, "amount_yuan": 2.5e11, "trade_date": target_date, "data_time": quote_time},
        "000688": {"code": "000688", "name": "科创50", "price": 1020.0, "prev_close": 1005.0, "pct_chg": 1.49, "amount_yuan": 1.2e11, "trade_date": target_date, "data_time": quote_time},
    }
    monkeypatch.setattr(rs.market_src, "fetch_benchmark_indices", lambda **kw: indices_data)
    monkeypatch.setattr(
        rs.market_src,
        "fetch_sh_sz_breadth",
        lambda **kw: {
            "up_count": 3200,
            "down_count": 1500,
            "flat_count": 200,
            "sh_sz_turnover_yuan": 1.25e12,
            "trade_date": target_date,
            "data_time": quote_time,
            "source": "mock",
        },
    )
    monkeypatch.setattr(rs.market_src, "fetch_sh_sz_20d_avg_turnover", lambda td: 1.20e12)
    monkeypatch.setattr(
        rs.market_src,
        "fetch_limit_up_pool",
        lambda td: {
            "ok": True,
            "source": "mock",
            "trade_date": td,
            "count": 55,
            "zt_codes": ["600111", "000222", "600888"],
            "items": [
                {"code": "600111", "name": "测试涨停一", "lbc": 3},
                {"code": "000222", "name": "测试涨停二", "lbc": 2},
                {"code": "600888", "name": "测试涨停三", "lbc": 1},
            ],
        },
    )
    monkeypatch.setattr(
        rs.market_src,
        "fetch_limit_down_pool",
        lambda td, **kw: {"ok": True, "source": "mock", "trade_date": td, "count": 4, "dt_codes": ["600999"], "items": []},
    )
    monkeypatch.setattr(
        rs.market_src,
        "fetch_realtime_quotes",
        lambda syms, **kw: [
            {
                "code": str(s)[-6:],
                "name": f"测试股{str(s)[-3:]}",
                "price": stock_today_close,
                "open": 10.45,
                "high": 10.70,
                "low": 10.40,
                "prev_close": 10.20,
                "pct_chg": 3.92,
                "amount_yuan": 3.5e8,
                "volume_lots": 330000.0,
                "bid1_amount_yuan": 1.2e8,
                "trade_date": target_date,
                "data_time": quote_time,
                "suspended": False,
            }
            for s in syms
        ],
    )
    monkeypatch.setattr(
        rs.market_src,
        "fetch_daily_kline",
        lambda code, limit=65, fqt=1, **kw: _make_kline_bars(
            target_date,
            count=limit,
            today_close=stock_today_close,
            today_open=10.45,
            today_high=10.70,
            today_low=10.40,
        ),
    )
    monkeypatch.setattr(
        rs.market_src,
        "fetch_full_day_m1_ohlcv",
        lambda code, expected_trade_date="", **kw: {
            "ok": True,
            "code": str(code)[-6:],
            "trade_date": expected_trade_date or target_date,
            "fetched_at_bj": f"{expected_trade_date or target_date} 20:30:00",
            "complete": False,
            "missing_hhmms": [],
            "bars": [],
        },
    )
    monkeypatch.setattr(
        rs.boards_src,
        "fetch_em_board_rankings",
        lambda **kw: {
            "concept": [
                {"board_type": "concept", "board_code": "BK0888", "board_name": "半导体设备", "rank": 1, "pct_chg": 3.80, "turnover_yuan": 4.2e10},
            ],
            "industry": [
                {"board_type": "industry", "board_code": "BK0475", "board_name": "电子元件", "rank": 1, "pct_chg": 2.40, "turnover_yuan": 3.1e10},
            ],
        },
    )
    monkeypatch.setattr(
        rs.boards_src,
        "fetch_em_board_constituents",
        lambda bk: [
            {
                "code": "600111",
                "name": "测试涨停一",
                "board_code": bk,
                "price": 11.22,
                "prev_close": 10.20,
                "pct_chg": 10.0,
                "amount_yuan": 4.5e8,
                "turnover_rate_pct": 8.0,
                "list_date": "2020-01-02",
                "main_net_inflow_yuan": 5.0e7,
                "suspended": False,
            },
            {
                "code": "600519",
                "name": "高价白马",
                "board_code": bk,
                "price": 1500.0,
                "prev_close": 1460.0,
                "pct_chg": 2.74,
                "amount_yuan": 2.5e9,
                "turnover_rate_pct": 2.5,
                "list_date": "2001-08-27",
                "main_net_inflow_yuan": 1.2e8,
                "suspended": False,
            },
            {
                "code": "600501",
                "name": "强势主板A",
                "board_code": bk,
                "price": 10.55,
                "prev_close": 10.20,
                "pct_chg": 3.43,
                "amount_yuan": 3.8e8,
                "turnover_rate_pct": 6.5,
                "list_date": "2018-05-10",
                "main_net_inflow_yuan": 3.5e7,
                "suspended": False,
            },
        ],
    )
    monkeypatch.setattr(
        rs.boards_src,
        "fetch_em_board_kline",
        lambda bk, limit=10: _make_kline_bars(target_date, count=limit, amount_yuan=2.5e10),
    )
    monkeypatch.setattr(
        rs.boards_src,
        "fetch_em_single_board_quote",
        lambda bk: {"board_code": bk, "board_name": f"持仓板块{bk}", "pct_chg": -1.5, "turnover_yuan": 1.0e10},
    )
    monkeypatch.setattr(
        rs.risk_src,
        "screen_stocks_risk",
        lambda codes, **kw: {
            "ok": True,
            "total": len(list(codes)),
            "failed_count": 0,
            "results": {c: {"passed": True, "ann_checked": True, "reasons": []} for c in codes},
        },
    )
    monkeypatch.setattr(rs.risk_src, "fetch_share_bonus_events", lambda code, **kw: [])
    monkeypatch.setattr(
        rs.risk_src,
        "fetch_fast_news",
        lambda limit=20: {
            "ok": True,
            "source": "mock",
            "items": [
                {"title": "央行开展逆回购操作，维持市场流动性充裕", "summary": "", "time_bj": quote_time, "is_major": True, "source": "mock"},
            ],
        },
    )

    if fail_degradable:
        monkeypatch.setattr(rs.market_src, "fetch_broken_limit_pool", lambda td: (_ for _ in ()).throw(RuntimeError("zb down")))
        monkeypatch.setattr(rs.market_src, "fetch_yesterday_zt_performance", lambda td, **kw: (_ for _ in ()).throw(RuntimeError("yzt down")))
        monkeypatch.setattr(rs.boards_src, "fetch_ths_hot_boards", lambda: (_ for _ in ()).throw(RuntimeError("ths boards down")))
        monkeypatch.setattr(rs.boards_src, "fetch_ths_hot_stocks", lambda: (_ for _ in ()).throw(RuntimeError("ths stocks down")))
        monkeypatch.setattr(rs.risk_src, "fetch_margin_balance", lambda: (_ for _ in ()).throw(RuntimeError("margin down")))
        monkeypatch.setattr(rs.risk_src, "fetch_lhb_recent", lambda **kw: (_ for _ in ()).throw(RuntimeError("lhb down")))
        monkeypatch.setattr(rs.etf_src, "fetch_star_etf_panel", lambda **kw: (_ for _ in ()).throw(RuntimeError("etf down")))
    else:
        monkeypatch.setattr(rs.market_src, "fetch_broken_limit_pool", lambda td: {"ok": True, "count": 12, "zb_codes": ["600333"], "items": []})
        monkeypatch.setattr(rs.market_src, "fetch_yesterday_zt_performance", lambda td, **kw: {"ok": True, "prev_zt_cnt": 40, "prev_zt_avg_pct": 1.8})
        monkeypatch.setattr(
            rs.boards_src,
            "fetch_ths_hot_boards",
            lambda: {"ok": True, "items": [{"name": "半导体设备", "rank": 1}], "hot_list_hash": ths_hash},
        )
        monkeypatch.setattr(
            rs.boards_src,
            "fetch_ths_hot_stocks",
            lambda: {"ok": True, "items": [{"code": "600501", "name": "强势主板A", "rank": 1}], "hot_list_hash": ths_hash},
        )
        monkeypatch.setattr(rs.risk_src, "fetch_margin_balance", lambda: {"ok": True, "rz_5d_pct": 0.008})
        monkeypatch.setattr(rs.risk_src, "fetch_lhb_recent", lambda **kw: {"600501": {"net_buy_yi": 0.35}})
        monkeypatch.setattr(
            rs.etf_src,
            "fetch_star_etf_panel",
            lambda **kw: {
                "ok": True,
                "source": "mock",
                "items": [{"code": "588170", "name": "科创半导体ETF", "price": 1.234, "pct_chg": 2.15, "amount_yi": 8.5}],
                "data_time": quote_time,
            },
        )


def _make_git_runner(
    events: list[str],
    *,
    fail_pull_attempts: int = 0,
    fail_push_attempts: int = 0,
    no_changes: bool = False,
):
    state = {"pull_n": 0, "push_n": 0}

    def _runner(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        sub = cmd[1] if len(cmd) > 1 else ""
        events.append(f"git:{' '.join(cmd[1:])}")
        if sub == "diff":
            return subprocess.CompletedProcess(cmd, 0 if no_changes else 1, "", "")
        if sub == "pull":
            state["pull_n"] += 1
            if state["pull_n"] <= fail_pull_attempts:
                return subprocess.CompletedProcess(cmd, 1, "", "CONFLICT")
            return subprocess.CompletedProcess(cmd, 0, "Rebased", "")
        if sub == "push":
            state["push_n"] += 1
            if state["push_n"] <= fail_push_attempts:
                return subprocess.CompletedProcess(cmd, 1, "", "rejected")
            return subprocess.CompletedProcess(cmd, 0, "main -> main", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    return _runner


def test_all_six_slots_run_capital_agnostic_and_publish_site_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("INITIAL_CAPITAL", "MAIL_FROM", "MAIL_CODE", "MAIL_TO"):
        monkeypatch.delenv(k, raising=False)

    data_dir = tmp_path / "data"
    site_data = tmp_path / "site" / "data"
    _install_mock_sources(monkeypatch, target_date="2026-12-25")

    r_pre = rs.run_slot(
        "premarket",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 8, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_pre["exit_code"] == 0 and r_pre["ok"]
    assert (site_data / "manifest.json").exists()

    r_auc = rs.run_slot(
        "auction",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 9, 26, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_auc["exit_code"] == 0

    r_mid = rs.run_slot(
        "midday",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 11, 35, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_mid["exit_code"] == 0
    assert not (data_dir / "hot_history.csv").exists()

    r_cls = rs.run_slot(
        "close_decision",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 14, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_cls["exit_code"] == 0
    assert (data_dir / "hot_history.csv").exists()
    latest_cls = json.loads((site_data / "latest.json").read_text(encoding="utf-8"))
    cand_codes = {c["code"] for c in latest_cls["candidates"]}
    assert "600519" in cand_codes and "600501" in cand_codes
    assert (site_data / "tracked_quotes.json").exists()
    assert_no_ai_cliches(json.dumps(latest_cls["summary"], ensure_ascii=False))

    r_aft = rs.run_slot(
        "afterhours",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 20, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_aft["exit_code"] == 0
    pt_state = load_public_track_state(data_dir / "public_track")
    assert pt_state is not None and pt_state["pending_orders"] == []
    assert len(load_public_track_nav(data_dir / "public_track")) == 1
    assert len(load_public_track_trades(data_dir / "public_track")) >= 1
    hist = json.loads((site_data / "history" / "2026-12-25.json").read_text(encoding="utf-8"))
    assert hist["eod_settlement"] is not None
    assert "600501" in hist["eod_settlement"]["quotes_by_code"]

    # Fix #6: extra_tracked_codes with ex-dividend prev_close gap vs prior day's history close MUST fetch corporate_actions!
    prev_hist = site_data / "history" / "2026-12-24.json"
    prev_hist.write_text(
        json.dumps({"trade_date": "2026-12-24", "eod_settlement": {"quotes_by_code": {"600888": {"close": 20.00}}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        rs.risk_src,
        "fetch_share_bonus_events",
        lambda code, **kw: [{"code": code, "ex_dividend_date": "2026-12-25", "cash_div_per_share": 0.50, "stock_div_per_share": 1.0, "plan_profile": "10送10派5"}]
        if code == "600888"
        else [],
    )
    monkeypatch.setattr(
        rs.market_src,
        "fetch_realtime_quotes",
        lambda syms, **kw: [
            {
                "code": "600888",
                "name": "除权跟踪股",
                "price": 9.80,
                "open": 9.75,
                "high": 9.90,
                "low": 9.70,
                "prev_close": 9.75,
                "pct_chg": 0.51,
                "amount_yuan": 2.0e8,
                "volume_lots": 200000.0,
                "trade_date": "2026-12-25",
                "suspended": False,
            }
        ],
    )
    _, extra_quotes = rs._fetch_afterhours_settlement_bars(
        [],
        ["600888"],
        target_date="2026-12-25",
        prior_close_by_code={"600888": 20.00},
    )
    assert len(extra_quotes["600888"]["corporate_actions"]) == 1
    assert extra_quotes["600888"]["corporate_actions"][0]["stock_div_per_share"] == 1.0

    # Board K-line outage (e.g. Eastmoney push2his RemoteDisconnected) must degrade cleanly without failing the slot
    monkeypatch.setattr(rs.boards_src, "fetch_em_board_kline", lambda bk, **kw: (_ for _ in ()).throw(RuntimeError("push2his disconnected")))
    d_notes: list[str] = []
    dc, dk, _ = rs._drill_boards_bundle(
        {"concept": [{"board_code": "BK0888", "board_name": "半导体", "rank": 1}], "industry": []},
        held_board_codes=[],
        degraded_notes=d_notes,
    )
    assert "BK0888" in dc and dk["BK0888"] == []
    assert any("量比K线" in n for n in d_notes)

    r_wk = rs.run_slot(
        "weekend",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 27, 20, 0, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_wk["exit_code"] == 0 and r_wk["target_trade_date"] == "2026-12-28"


def test_gates_idempotency_time_cutoffs_and_error_card_publish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    site_data = tmp_path / "site" / "data"
    _install_mock_sources(monkeypatch)

    r_sat = rs.run_slot(
        "midday",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 26, 11, 35, 0, tzinfo=BEIJING_TZ),
    )
    assert r_sat["exit_code"] == 0 and r_sat["code_tag"] == SKIP_NON_TRADING_DAY
    assert not site_data.exists()

    times = iter([datetime(2026, 12, 25, 14, 44, 0, tzinfo=BEIJING_TZ), datetime(2026, 12, 25, 14, 46, 5, tzinfo=BEIJING_TZ)])
    r_cut = rs.run_slot(
        "close_decision",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: next(times),
        sleep_fn=lambda _: None,
    )
    assert r_cut["exit_code"] == 0
    latest_cut = json.loads((site_data / "latest.json").read_text(encoding="utf-8"))
    assert latest_cut["decision_gates"]["buy_cutoff_hit"] is True

    r_dup = rs.run_slot(
        "close_decision",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 14, 30, 0, tzinfo=BEIJING_TZ),
    )
    assert r_dup["exit_code"] == 0 and r_dup["skipped"] is True

    events: list[str] = []
    monkeypatch.setattr(
        rs.market_src,
        "fetch_benchmark_indices",
        lambda **kw: (_ for _ in ()).throw(ValueError(f"{STALE_DATA}: 昨日旧数据")),
    )
    r_err = rs.run_slot(
        "midday",
        git_push=True,
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 11, 35, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
        git_runner=_make_git_runner(events),
    )
    assert r_err["exit_code"] == 2 and not r_err["ok"]
    manifest = json.loads((site_data / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["latest_status"] == "error"
    assert "STALE_DATA" in manifest["active_alert"]["reason"]
    assert any(e.startswith("git:push") for e in events)


def test_git_push_retries_and_maintainer_unlock_public_track(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    site_data = tmp_path / "site" / "data"
    _install_mock_sources(monkeypatch)

    events1: list[str] = []
    r_ok = rs.run_slot(
        "premarket",
        git_push=True,
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 8, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
        git_runner=_make_git_runner(events1, fail_pull_attempts=1),
    )
    assert r_ok["exit_code"] == 0 and r_ok["git"]["attempts"] == 2
    assert any("rebase --abort" in e for e in events1)

    events2: list[str] = []
    r_fail = rs.run_slot(
        "premarket",
        force=True,
        git_push=True,
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 8, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
        git_runner=_make_git_runner(events2, fail_push_attempts=3),
    )
    assert r_fail["exit_code"] == 3

    st = init_public_track_state(as_of_date="2026-12-25")
    st["unit_nav"] = 0.80
    st["peak_unit_nav"] = 1.00
    st["current_drawdown_pct"] = 0.20
    st["buy_paused"] = True
    save_public_track_state(st, data_dir / "public_track")

    events3: list[str] = []
    r_unl = rs.unlock_public_track_cli(
        reason="维护者复盘恢复",
        git_push=True,
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 28, 8, 0, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
        git_runner=_make_git_runner(events3),
    )
    assert r_unl["exit_code"] == 0 and r_unl["ok"]
    pt_after = load_public_track_state(data_dir / "public_track")
    assert pt_after["buy_paused"] is False and pt_after["peak_unit_nav"] == 0.80
    pt_json = json.loads((site_data / "public_track.json").read_text(encoding="utf-8"))
    assert pt_json["buy_paused"] is False


def test_github_pages_workflow_contract() -> None:
    wf_path = REPO_ROOT / ".github" / "workflows" / "ashare_schedule.yml"
    text = wf_path.read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    assert isinstance(doc, dict)

    expected_crons = [
        "25 0 * * 1-5",
        "25 1 * * 1-5",
        "15 2 * * 1-5",
        "35 3 * * 1-5",
        "30 5 * * 1-5",
        "25 6 * * 1-5",
        "30 12 * * 1-5",
        "0 12 * * 0",
        "0 1,5,9,13 * * 6,0",
    ]
    for expr in expected_crons:
        assert f'cron: "{expr}"' in text
        assert f'"{expr}")' in text
    assert "--refresh-news" in text
    assert "--trading-day-only" in text
    assert "--refresh-news-on-holiday" in text
    assert "--auto-slot" in text
    assert "news_refresh" in text
    assert "news_refresh_intraday" in text
    on_cfg = doc.get("on") or doc.get(True)
    slot_input = on_cfg["workflow_dispatch"]["inputs"]["slot"]
    assert slot_input["default"] == "auto"
    assert "auto" in slot_input["options"]
    assert "news_refresh_intraday" in slot_input["options"]

    assert "pages: write" in text
    assert "id-token: write" in text
    assert "contents: write" in text
    assert "actions/upload-pages-artifact@v3" in text
    assert "actions/deploy-pages@v4" in text
    assert "unlock_public_track" in text
    assert "SLOT_EXIT" in text
    for forbidden in ("MAIL_FROM", "MAIL_CODE", "MAIL_TO", "INITIAL_CAPITAL", "6400", "CRON_TZ", "@qq.com"):
        assert forbidden not in text


def test_midday_quant_slot_produces_tracked_quotes_pending_orders_and_coexists_with_close_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    site_data = tmp_path / "site" / "data"
    _install_mock_sources(monkeypatch, target_date="2026-12-25", quote_time="2026-12-25 11:30:00", stock_today_close=10.65)

    # 1. Run midday at 11:35 -> must produce tracked_quotes.json (with vwap), midday micro fields, and midday pending order
    r_mid = rs.run_slot(
        "midday",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 11, 35, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_mid["exit_code"] == 0 and r_mid["ok"]
    assert not (data_dir / "hot_history.csv").exists()
    assert (site_data / "tracked_quotes.json").exists()
    tq_mid = json.loads((site_data / "tracked_quotes.json").read_text(encoding="utf-8"))
    assert tq_mid["is_closed"] is False
    assert "600501" in tq_mid["quotes_by_code"]
    assert tq_mid["quotes_by_code"]["600501"].get("vwap") is not None

    latest_mid = json.loads((site_data / "latest.json").read_text(encoding="utf-8"))
    assert latest_mid["decision_gates"].get("market_ok") is True
    assert latest_mid["decision_gates"].get("zb_rate_ok") is True
    assert latest_mid["decision_gates"].get("vol_ratio_ok") is True
    assert "只看不下单" not in latest_mid["summary"]["headline"]
    assert_no_ai_cliches(json.dumps(latest_mid["summary"], ensure_ascii=False))
    c501 = next(c for c in latest_mid["candidates"] if c["code"] == "600501")
    assert c501.get("microstructure", {}).get("vwap") is not None
    assert "13:00" in c501["abandon_rule"]

    pt_after_mid = load_public_track_state(data_dir / "public_track")
    assert pt_after_mid is not None
    assert any(o["code"] == "600501" and o.get("source_slot") == "midday" for o in pt_after_mid["pending_orders"])

    # 2. Run close_decision at 14:30 -> MUST preserve midday pending order
    r_cls = rs.run_slot(
        "close_decision",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 14, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_cls["exit_code"] == 0
    pt_after_cls = load_public_track_state(data_dir / "public_track")
    assert any(o["code"] == "600501" and o.get("source_slot") == "midday" for o in pt_after_cls["pending_orders"])

    # 3. Run afterhours at 20:30 -> settles midday buy with trigger_source="midday"
    r_aft = rs.run_slot(
        "afterhours",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 20, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_aft["exit_code"] == 0
    trades = load_public_track_trades(data_dir / "public_track")
    assert any(t["code"] == "600501" and t["trigger_source"] == "midday" for t in trades)

    # 4. Midday after 12:55 buy cutoff -> buy_cutoff_hit=True, no buy orders queued
    data_dir2 = tmp_path / "data2"
    site_data2 = tmp_path / "site2" / "data"
    r_late = rs.run_slot(
        "midday",
        data_dir=data_dir2,
        site_data_dir=site_data2,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 12, 56, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_late["exit_code"] == 0
    latest_late = json.loads((site_data2 / "latest.json").read_text(encoding="utf-8"))
    assert latest_late["decision_gates"]["buy_cutoff_hit"] is True
    assert "超时禁买" in latest_late["summary"]["title"]
    pt_late = load_public_track_state(data_dir2 / "public_track")
    assert pt_late is not None and pt_late["pending_orders"] == []


def test_weekly_backtest_pack_workflow_contract() -> None:
    wf_path = REPO_ROOT / ".github" / "workflows" / "backtest_pack_weekly.yml"
    text = wf_path.read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    assert isinstance(doc, dict)

    on_cfg = doc.get("on") or doc.get(True)
    assert any(item.get("cron") == "0 13 * * 0" for item in on_cfg["schedule"])
    assert doc["permissions"]["contents"] == "write"
    assert doc["permissions"]["pages"] == "write"
    assert doc["permissions"]["id-token"] == "write"

    jobs = doc["jobs"]
    build_job = jobs["build"]
    publish_job = jobs["publish"]

    # Job 1 (build) must NOT hold ashare-state-write lock and must install only requirements.txt
    assert "concurrency" not in build_job
    assert build_job["timeout-minutes"] <= 30
    build_text = json.dumps(build_job, ensure_ascii=False)
    assert "requirements.txt" in build_text
    assert "requirements-backtest.txt" not in build_text
    assert "pip install" in build_text and "baostock" not in next(
        s["run"] for s in build_job["steps"] if "pip install" in str(s.get("run", ""))
    )
    assert "actions/cache@v4" in build_text
    assert "--loader http" in build_text
    assert "--keep-months 13" in build_text
    assert "--incremental" in build_text
    assert "--dry-run" in build_text

    # Job 2 (publish) must hold ashare-state-write lock, clear evicted shards, git push before Pages deploy
    assert publish_job["needs"] == "build"
    assert publish_job["concurrency"]["group"] == "ashare-state-write"
    assert publish_job["environment"]["name"] == "github-pages"
    pub_steps = publish_job["steps"]
    checkout_step = next(s for s in pub_steps if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout_step["with"]["fetch-depth"] == 0

    # Must NOT blindly rm -rf site/data/backtest; instead download staged -> parent-version CAS swap -> git push -> Pages deploy!
    assert "rm -rf site/data/backtest" not in text
    assert "concurrency" in doc
    dl_idx = next(i for i, s in enumerate(pub_steps) if str(s.get("uses", "")).startswith("actions/download-artifact@"))
    cas_idx = next(i for i, s in enumerate(pub_steps) if "EXPECTED_PARENT" in json.dumps(s, ensure_ascii=False))
    push_idx = next(i for i, s in enumerate(pub_steps) if "git_commit_and_push" in str(s.get("run", "")))
    up_idx = next(i for i, s in enumerate(pub_steps) if str(s.get("uses", "")).startswith("actions/upload-pages-artifact@"))
    dep_idx = next(i for i, s in enumerate(pub_steps) if str(s.get("uses", "")).startswith("actions/deploy-pages@"))
    assert dl_idx < cas_idx < push_idx < up_idx < dep_idx

    for forbidden in ("MAIL_FROM", "MAIL_CODE", "MAIL_TO", "INITIAL_CAPITAL", "6400", "CRON_TZ", "@qq.com"):
        assert forbidden not in text


def test_live_market_regime_3of4_degrade_2of4_fatal_and_zero_timeout_ma10(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    site_data = tmp_path / "site" / "data"
    _install_mock_sources(monkeypatch, target_date="2026-12-25")

    # 1. Local MA10 calculation with 10-for-10 split adjustment (0 extra HTTP calls!)
    prior_series = [
        {"date": f"2026-12-{10 + i:02d}", "close": 20.0, "prev_close": 20.0, "corporate_actions": []}
        for i in range(9)
    ]
    ma10_local = rs._compute_local_ma10(prior_series, 10.50, current_prev_close=10.00)
    assert ma10_local == 10.05

    # 2. Normal close_decision & afterhours MUST emit market_regime, sentiment_score, and ma10
    r_cls = rs.run_slot(
        "close_decision",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 14, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_cls["exit_code"] == 0
    latest_cls = json.loads((site_data / "latest.json").read_text(encoding="utf-8"))
    assert latest_cls["market_regime"]["regime"] == "attack"
    assert latest_cls["market_regime"]["above_count"] == 4
    tq_cls = json.loads((site_data / "tracked_quotes.json").read_text(encoding="utf-8"))
    assert tq_cls["quotes_by_code"]["600501"]["ma10"] > 0

    r_aft = rs.run_slot(
        "afterhours",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 20, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_aft["exit_code"] == 0
    hist = json.loads((site_data / "history" / "2026-12-25.json").read_text(encoding="utf-8"))
    assert hist["eod_settlement"]["market_regime"]["regime"] == "attack"
    assert hist["eod_settlement"]["sentiment_score"] is not None
    assert hist["eod_settlement"]["quotes_by_code"]["600501"]["ma10"] > 0

    # 3. 3/4 index kline success -> degrades with warning and still succeeds
    orig_kline = rs.market_src.fetch_daily_kline

    def _kline_one_index_fail(code: str, limit: int = 65, fqt: int = 1, **kw: Any):
        if kw.get("is_index") and "000688" in str(code):
            raise RuntimeError("000688 kline timeout")
        return orig_kline(code, limit=limit, fqt=fqt, **kw)

    monkeypatch.setattr(rs.market_src, "fetch_daily_kline", _kline_one_index_fail)
    data_dir3 = tmp_path / "data3"
    site_data3 = tmp_path / "site3" / "data"
    r_deg = rs.run_slot(
        "close_decision",
        data_dir=data_dir3,
        site_data_dir=site_data3,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 14, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_deg["exit_code"] == 0
    latest_deg = json.loads((site_data3 / "latest.json").read_text(encoding="utf-8"))
    assert latest_deg["market_regime"]["total_count"] == 3
    assert any("20日线" in n for n in latest_deg["degraded_notes"])

    # 4. 2/4 index kline failures (<3/4 valid) -> MUST raise Fatal [异常] (exit code 2), never silently default to attack!
    def _kline_two_indices_fail(code: str, limit: int = 65, fqt: int = 1, **kw: Any):
        if kw.get("is_index") and ("000688" in str(code) or "399006" in str(code)):
            raise RuntimeError("index kline down")
        return orig_kline(code, limit=limit, fqt=fqt, **kw)

    monkeypatch.setattr(rs.market_src, "fetch_daily_kline", _kline_two_indices_fail)
    data_dir4 = tmp_path / "data4"
    site_data4 = tmp_path / "site4" / "data"
    r_fatal = rs.run_slot(
        "close_decision",
        data_dir=data_dir4,
        site_data_dir=site_data4,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 14, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_fatal["exit_code"] == 2 and not r_fatal["ok"]
    manifest4 = json.loads((site_data4 / "manifest.json").read_text(encoding="utf-8"))
    assert manifest4["latest_status"] == "error"

    # 5. Important #4: _compute_local_ma10 MUST return 0.0 when an [异常] missing trading day gap breaks adjacency
    from ashare.calendar import TradingCalendar

    cal = TradingCalendar.load()
    # Build 9 prior days with an intentional 1-trading-day gap (missing 2026-12-23) where price dropped 10%
    gap_series = [
        {"date": d, "close": 20.0, "prev_close": 20.0, "corporate_actions": []}
        for d in ["2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"]
    ] + [{"date": "2026-12-24", "close": 18.0, "prev_close": 19.0, "corporate_actions": []}]
    # Must NOT misclassify the missing 2026-12-23 gap drop as an ex-dividend split; must return 0.0 for safe fqt=1 backfill!
    assert rs._compute_local_ma10(gap_series[-9:], 18.0, current_prev_close=18.0, target_date="2026-12-25", cal=cal) == 0.0

    # 6. Important #5: public_track holding with truncated fqt=1 kline (<9 bars -> ma10==0) MUST fail-fast Fatal (exit code 2)
    def _kline_short_holding(code: str, limit: int = 65, fqt: int = 1, **kw: Any):
        if not kw.get("is_index") and str(code) == "600501" and fqt == 1:
            return [{"date": "2026-12-25", "open": 20.0, "high": 20.5, "low": 19.8, "close": 20.2, "volume": 100000, "amount": 2e8, "pct_chg": 1.0, "turnover_rate": 3.0}]
        return orig_kline(code, limit=limit, fqt=fqt, **kw)

    monkeypatch.setattr(rs.market_src, "fetch_daily_kline", _kline_short_holding)
    data_dir5 = tmp_path / "data5"
    site_data5 = tmp_path / "site5" / "data"
    # Seed a public_track holding for 600501
    (data_dir5).mkdir(parents=True, exist_ok=True)
    pt_dir5 = data_dir5 / "public_track"
    pt_seed, _ = rs.load_or_init_public_track(pt_dir5, as_of_date="2026-12-24")
    pt_seed["positions"] = [{
        "code": "600501", "name": "强势主板A", "board_code": "BK1", "board_name": "半导体设备",
        "weight_shares": 0.025, "sellable": True, "avg_cost": 20.0, "buy_date": "2026-12-20",
        "last_close": 20.0, "peak_price": 20.0, "trailing_stage": "initial",
        "stop_loss": 19.0, "take_profit": 0.0, "pending_sell_rollover": False, "rollover_reason": "",
    }]
    rs.save_public_track_state(pt_seed, pt_dir5)
    r_short = rs.run_slot(
        "close_decision",
        data_dir=data_dir5,
        site_data_dir=site_data5,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 14, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_short["exit_code"] == 2 and not r_short["ok"]


def test_refresh_news_mode_holiday_guard_error_handling_and_afterhours_enrichment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "data"
    site_data = tmp_path / "site" / "data"
    _install_mock_sources(monkeypatch, target_date="2026-12-25", quote_time="2026-12-25 15:00:00")
    monkeypatch.setattr(
        rs.risk_src,
        "fetch_lhb_recent",
        lambda **kw: {
            "600501": {"code": "600501", "name": "强势主板A", "days_on_list": 1, "net_buy_yuan": 1.8e8, "net_buy_yi": 1.8, "latest_date": "2026-12-25", "latest_reason": "涨幅偏离值达7%"},
            "300750": {"code": "300750", "name": "创业板排除", "days_on_list": 1, "net_buy_yuan": 2.5e8, "net_buy_yi": 2.5, "latest_date": "2026-12-25", "latest_reason": "创业板应过滤"},
            "000888": {"code": "000888", "name": "主板流出B", "days_on_list": 2, "net_buy_yuan": -0.95e8, "net_buy_yi": -0.95, "latest_date": "2026-12-25", "latest_reason": "换手率达20%"},
        },
    )
    monkeypatch.setattr(
        rs.risk_src,
        "fetch_fast_news",
        lambda limit=50: {
            "ok": True,
            "source": "eastmoney",
            "items": [
                {"title": "央行宣布降准0.5个百分点释放流动性", "summary": "支持实体经济。", "time_bj": "2026-12-25 19:30:00", "is_major": True, "source": "eastmoney"},
                {"title": "麦当劳中国回应河南餐厅暂停营业", "summary": "餐饮门店调整。", "time_bj": "2026-12-25 19:40:00", "is_major": False, "source": "eastmoney"},
            ],
        },
    )

    # 1. Afterhours populates lhb_highlights (Main Board only), margin_info, news_summary, next_day_plan, and avoids nested parentheses
    r_ah = rs.run_slot(
        "afterhours",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 20, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_ah["exit_code"] == 0
    latest_ah = json.loads((site_data / "latest.json").read_text(encoding="utf-8"))
    assert "（" not in latest_ah["summary"]["headline"] or "））" not in latest_ah["summary"]["headline"]
    lhb_codes = [x["code"] for x in latest_ah["lhb_highlights"]]
    assert "600501" in lhb_codes and "000888" in lhb_codes and "300750" not in lhb_codes
    assert latest_ah["margin_info"]["ok"] is True
    assert latest_ah["news_summary"]["overall_direction"] == "bullish"
    assert latest_ah["next_day_plan"]["checks"]
    assert all("麦当劳" not in it["title"] for it in latest_ah["top_news"])

    latest_raw_before = (site_data / "latest.json").read_text(encoding="utf-8")

    # 2. Weekend news refresh updates news_feed.json WITHOUT modifying Friday's latest.json
    monkeypatch.setattr(
        rs.risk_src,
        "fetch_fast_news",
        lambda limit=50: {
            "ok": True,
            "source": "eastmoney",
            "items": [
                {"title": "半导体国产光刻机迎来重大突破", "summary": "国产替代加速落地。", "time_bj": "2026-12-27 12:40:00", "is_major": True, "source": "eastmoney"},
            ],
        },
    )
    r_wk = rs.run_news_refresh(
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 27, 13, 0, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_wk["exit_code"] == 0 and r_wk["ok"] is True
    assert (site_data / "latest.json").read_text(encoding="utf-8") == latest_raw_before
    nf = json.loads((site_data / "news_feed.json").read_text(encoding="utf-8"))
    assert nf["updated_at_bj"] == "2026-12-27 13:00:00"
    assert nf["items"][0]["affected_sectors"] == ["半导体"]

    # 3. Intraday --trading-day-only silently skips on Sunday
    r_skip = rs.run_news_refresh(
        site_data_dir=site_data,
        repo_root=tmp_path,
        trading_day_only=True,
        now_fn=lambda: datetime(2026, 12, 27, 10, 15, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_skip["exit_code"] == 0 and r_skip["skipped"] is True

    # 4. Holiday fallback via run_slot(..., refresh_news_on_holiday=True) refreshes news_feed without touching latest.json
    r_hol = rs.run_slot(
        "premarket",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        refresh_news_on_holiday=True,
        now_fn=lambda: datetime(2026, 12, 27, 8, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_hol["exit_code"] == 0 and r_hol["news_refreshed"] is True
    assert (site_data / "latest.json").read_text(encoding="utf-8") == latest_raw_before

    # 5. All news sources failing writes status="error" to news_feed.json and exits 2 (never fabricates news)
    def _boom_news(limit=50):
        raise RuntimeError("all news sources unreachable")

    monkeypatch.setattr(rs.risk_src, "fetch_fast_news", _boom_news)
    r_err = rs.run_news_refresh(
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 27, 17, 0, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_err["exit_code"] == 2 and r_err["ok"] is False
    nf_err = json.loads((site_data / "news_feed.json").read_text(encoding="utf-8"))
    assert nf_err["status"] == "error"
    assert nf_err["items"] == []


def test_auto_slot_routing_and_forbid_before_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    site_data = tmp_path / "site" / "data"
    _install_mock_sources(monkeypatch, target_date="2026-12-28", quote_time="2026-12-28 09:55:00")

    # 1. Calling close_decision live at 09:55 without force MUST fail forbid_before_bj, NOT create close_decision.json,
    #    and NOT overwrite site/data with a fake public [异常] data-outage banner!
    r_early_cls = rs.run_slot(
        "close_decision",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 28, 9, 55, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_early_cls["exit_code"] == 2 and r_early_cls["ok"] is False
    assert "14:15:00" in r_early_cls["error"]
    assert not (data_dir / "snapshots" / "2026-12-28" / "close_decision.json").exists()
    assert not (site_data / "manifest.json").exists()

    # 2. Calling afterhours live at 11:35 without force MUST fail forbid_before_bj and NOT create afterhours.json
    r_early_ah = rs.run_slot(
        "afterhours",
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 28, 11, 35, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_early_ah["exit_code"] == 2 and r_early_ah["ok"] is False
    assert "15:05:00" in r_early_ah["error"]
    assert not (data_dir / "snapshots" / "2026-12-28" / "afterhours.json").exists()
    assert not (site_data / "manifest.json").exists()

    # 3. run_auto_slot at 09:55 on a trading day routes safely to news_refresh_intraday (does not touch snapshots)
    r_auto_news = rs.run_auto_slot(
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 28, 9, 55, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_auto_news["exit_code"] == 0 and r_auto_news["ok"] is True
    assert r_auto_news["resolved_slot"] == "news_refresh_intraday"
    assert not (data_dir / "snapshots" / "2026-12-28" / "close_decision.json").exists()

    # 4. run_auto_slot at 14:30 on a trading day routes to close_decision
    _install_mock_sources(monkeypatch, target_date="2026-12-28", quote_time="2026-12-28 14:30:00")
    r_auto_cls = rs.run_auto_slot(
        data_dir=data_dir,
        site_data_dir=site_data,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 28, 14, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_auto_cls["exit_code"] == 0 and r_auto_cls["ok"] is True
    assert r_auto_cls["resolved_slot"] == "close_decision"
    assert (data_dir / "snapshots" / "2026-12-28" / "close_decision.json").exists()

    # 5. CLI parser accepts --auto-slot cleanly
    parsed = rs.parse_args(["--auto-slot", "--dry-run"])
    assert parsed.auto_slot is True and parsed.dry_run is True



