"""Fully offline Phase 5 orchestration, consistency, git-push, and workflow YAML tests."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import run_slot as rs  # noqa: E402
from ashare.account.paper import init_account_state, load_account_state, load_nav_csv, load_trades_csv, save_account_state  # noqa: E402
from ashare.calendar import SKIP_NON_TRADING_DAY, STALE_DATA, TradingCalendar  # noqa: E402
from ashare.config import BEIJING_TZ  # noqa: E402
from ashare.engine.reporting import assert_no_ai_cliches  # noqa: E402
from ashare.mailer import MailSendError  # noqa: E402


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
            cl = today_close
            op = today_open
            hi = today_high
            lo = today_low
            amt = amount_yuan * 1.6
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
    events: list[str] | None = None,
    sent_mails: list[dict[str, Any]] | None = None,
    sent_alerts: list[dict[str, Any]] | None = None,
    ths_hash: str = "hash_today_001",
    stock_today_close: float = 10.60,
    fail_degradable: bool = False,
) -> None:
    ev = events if events is not None else []
    mails = sent_mails if sent_mails is not None else []
    alerts = sent_alerts if sent_alerts is not None else []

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
            {
                "code": "000502",
                "name": "强势主板B",
                "board_code": bk,
                "price": 12.10,
                "prev_close": 11.80,
                "pct_chg": 2.54,
                "amount_yuan": 2.9e8,
                "turnover_rate_pct": 5.2,
                "list_date": "2019-03-15",
                "main_net_inflow_yuan": 2.2e7,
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
                {"title": "半导体国产设备订单保持高景气", "summary": "", "time_bj": quote_time, "is_major": False, "source": "mock"},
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

    def _fake_send_email(subject: str, body: str, **kw: Any) -> dict[str, Any]:
        ev.append("send_email")
        rec = {"subject": subject, "body": body}
        mails.append(rec)
        return {"sent": True, "subject": subject, "body_chars": len(body)}

    def _fake_send_alert(slot_label: str, reason: str, details: str = "", **kw: Any) -> dict[str, Any]:
        ev.append("send_error_alert")
        rec = {"slot_label": slot_label, "reason": reason, "details": details}
        alerts.append(rec)
        return {"sent": True, "subject": f"[异常] {slot_label} 运行失败｜{reason[:32]}"}

    monkeypatch.setattr(rs.mailer, "send_email", _fake_send_email)
    monkeypatch.setattr(rs.mailer, "send_error_alert", _fake_send_alert)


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
        events.append(f"git:{' '.join(cmd[1:3])}")
        if sub == "diff":
            return subprocess.CompletedProcess(cmd, 0 if no_changes else 1, "", "")
        if sub == "pull":
            state["pull_n"] += 1
            if state["pull_n"] <= fail_pull_attempts:
                return subprocess.CompletedProcess(cmd, 1, "", "CONFLICT (content): Merge conflict")
            return subprocess.CompletedProcess(cmd, 0, "Successfully rebased", "")
        if sub == "push":
            state["push_n"] += 1
            if state["push_n"] <= fail_push_attempts:
                return subprocess.CompletedProcess(cmd, 1, "", "rejected non-fast-forward")
            return subprocess.CompletedProcess(cmd, 0, "main -> main", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    return _runner


def _seed_account(data_dir: Path, capital: float = 20000.0, as_of: str = "2026-12-24") -> None:
    st = init_account_state(capital, as_of_date=as_of)
    save_account_state(st, data_dir / "paper_account")


# ==================== 1. ALL 6 SLOTS END-TO-END ====================

def test_all_six_slots_end_to_end_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    _seed_account(data_dir, capital=20000.0)
    mails: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []
    _install_mock_sources(monkeypatch, target_date="2026-12-25", sent_mails=mails, sent_alerts=alerts)

    # 1. premarket (08:30)
    r_pre = rs.run_slot(
        "premarket",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 8, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_pre["exit_code"] == 0 and r_pre["ok"]
    assert "08:30 盘前" in r_pre["subject"]
    assert len(r_pre["body"]) <= 1200
    assert_no_ai_cliches(r_pre["body"])

    # 2. auction (09:26)
    r_auc = rs.run_slot(
        "auction",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 9, 26, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_auc["exit_code"] == 0 and r_auc["ok"]
    assert "09:26 竞价" in r_auc["subject"]

    # 3. midday (11:35) — NEVER writes hot_history.csv or pending_orders
    r_mid = rs.run_slot(
        "midday",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 11, 35, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_mid["exit_code"] == 0 and r_mid["pending_orders_count"] == 0
    assert not (data_dir / "hot_history.csv").exists()
    assert load_account_state(data_dir / "paper_account")["pending_orders"] == []

    # 4. close_decision (14:30) — generates BUY order, writes pending_orders & hot_history.csv
    r_cls = rs.run_slot(
        "close_decision",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 14, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_cls["exit_code"] == 0 and r_cls["pending_orders_count"] >= 1
    assert "买" in r_cls["subject"]
    assert "【未验证】" in r_cls["body"]
    assert (data_dir / "hot_history.csv").exists()
    acct_1430 = load_account_state(data_dir / "paper_account")
    assert len(acct_1430["pending_orders"]) >= 1
    snap_cls = data_dir / "snapshots" / "2026-12-25" / "close_decision.json"
    assert snap_cls.exists() and snap_cls.stat().st_size < 50 * 1024
    snap_data = json.loads(snap_cls.read_text(encoding="utf-8"))
    assert "600111" in snap_data["market_summary"]["zt_codes"]

    # 5. afterhours (20:30) — settles pending BUY, clears pending_orders, writes trades & nav CSV
    r_aft = rs.run_slot(
        "afterhours",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 20, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_aft["exit_code"] == 0 and "20:30 总结" in r_aft["subject"]
    acct_2030 = load_account_state(data_dir / "paper_account")
    assert acct_2030["pending_orders"] == []
    assert len(acct_2030["positions"]) >= 1
    assert acct_2030["positions"][0]["sellable_shares"] == 0  # Strictly T+1 locked
    assert len(load_trades_csv(data_dir / "paper_account")) >= 1
    assert len(load_nav_csv(data_dir / "paper_account")) == 1

    # 6. weekend (Sunday 2026-12-27 -> targets next trading day 2026-12-28)
    r_wk = rs.run_slot(
        "weekend",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 27, 20, 0, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_wk["exit_code"] == 0
    assert r_wk["target_trade_date"] == "2026-12-28"
    assert "2026-12-28" in r_wk["subject"]
    assert len(mails) == 6
    assert len(alerts) == 0


# ==================== 2. GATES, IDEMPOTENCY & CUSTOM CAPITAL ====================

def test_non_trading_day_silent_skip_exit_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    _seed_account(data_dir, capital=10000.0)
    mails: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []
    _install_mock_sources(monkeypatch, sent_mails=mails, sent_alerts=alerts)

    # 2026-12-26 is Saturday (non-trading day)
    res = rs.run_slot(
        "midday",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 26, 11, 35, 0, tzinfo=BEIJING_TZ),
    )
    assert res["exit_code"] == 0 and res["skipped"] is True
    assert res["code_tag"] == SKIP_NON_TRADING_DAY
    assert mails == [] and alerts == []


def test_disabled_slot_skips_unless_forced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    _seed_account(data_dir, capital=10000.0)
    _install_mock_sources(monkeypatch)
    orig_load = rs.load_settings

    def _disabled_settings():
        cfg = orig_load()
        cfg["slots"]["weekend"]["enabled"] = False
        return cfg

    monkeypatch.setattr(rs, "load_settings", _disabled_settings)
    r_skip = rs.run_slot(
        "weekend",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 27, 20, 0, 0, tzinfo=BEIJING_TZ),
    )
    assert r_skip["exit_code"] == 0 and r_skip["skipped"] is True

    r_force = rs.run_slot(
        "weekend",
        force=True,
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 27, 20, 0, 0, tzinfo=BEIJING_TZ),
    )
    assert r_force["exit_code"] == 0 and r_force["skipped"] is False


def test_snapshot_idempotency_skip_and_force_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    _seed_account(data_dir, capital=15000.0)
    mails: list[dict[str, Any]] = []
    _install_mock_sources(monkeypatch, sent_mails=mails)
    now_fn = lambda: datetime(2026, 12, 25, 8, 30, 0, tzinfo=BEIJING_TZ)

    r1 = rs.run_slot("premarket", data_dir=data_dir, repo_root=tmp_path, now_fn=now_fn)
    assert r1["exit_code"] == 0 and not r1["skipped"] and len(mails) == 1

    # Second run same day same slot -> silent idempotent skip
    r2 = rs.run_slot("premarket", data_dir=data_dir, repo_root=tmp_path, now_fn=now_fn)
    assert r2["exit_code"] == 0 and r2["skipped"] is True and len(mails) == 1

    # With --force -> executes and sends again
    r3 = rs.run_slot("premarket", force=True, data_dir=data_dir, repo_root=tmp_path, now_fn=now_fn)
    assert r3["exit_code"] == 0 and not r3["skipped"] and len(mails) == 2


def test_missing_custom_capital_aborts_with_alert_exit_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.delenv("INITIAL_CAPITAL", raising=False)
    alerts: list[dict[str, Any]] = []
    _install_mock_sources(monkeypatch, sent_alerts=alerts)

    res = rs.run_slot(
        "premarket",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 8, 30, 0, tzinfo=BEIJING_TZ),
    )
    assert res["exit_code"] == 2 and not res["ok"]
    assert len(alerts) == 1
    assert "自定义本金" in alerts[0]["reason"]


def test_calendar_expired_sends_alert_exit_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    _seed_account(data_dir, capital=10000.0)
    alerts: list[dict[str, Any]] = []
    _install_mock_sources(monkeypatch, sent_alerts=alerts)

    res = rs.run_slot(
        "premarket",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2028, 1, 5, 8, 30, 0, tzinfo=BEIJING_TZ),
    )
    assert res["exit_code"] == 2 and not res["ok"]
    assert len(alerts) == 1
    assert "calendar.json" in alerts[0]["reason"]


# ==================== 3. WAIT WINDOW, FORBID_BEFORE, DELAYED & DUAL CUTOFF ====================

def test_auction_wait_window_forbid_before_and_delay_label(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    _seed_account(data_dir, capital=10000.0)
    alerts: list[dict[str, Any]] = []
    _install_mock_sources(monkeypatch, sent_alerts=alerts)

    # Case A: 09:25:00 within 10-min wait window -> sleeps 40s to 09:25:40 and succeeds
    slept: list[float] = []
    clock = {"t": datetime(2026, 12, 25, 9, 25, 0, tzinfo=BEIJING_TZ)}

    def _sleep(sec: float) -> None:
        slept.append(sec)
        clock["t"] = datetime(2026, 12, 25, 9, 25, 40, tzinfo=BEIJING_TZ)

    r_wait = rs.run_slot(
        "auction",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: clock["t"],
        sleep_fn=_sleep,
    )
    assert r_wait["exit_code"] == 0
    assert slept == [40.0]
    assert "09:26 竞价" in r_wait["subject"]

    # Case B: 09:10:00 outside wait window & < 09:25:15 -> forbid_before_bj aborts with exit 2
    r_early = rs.run_slot(
        "auction",
        force=False,
        data_dir=tmp_path / "data_early",
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 9, 10, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_early["exit_code"] == 2
    assert "09:25:15" in r_early["error"]

    # Case C: 09:31:00 > 09:29:00 -> delayed label
    data_late = tmp_path / "data_late"
    _seed_account(data_late, capital=10000.0)
    r_late = rs.run_slot(
        "auction",
        data_dir=data_late,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 9, 31, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
    )
    assert r_late["exit_code"] == 0
    assert "开盘初段快报(竞价延迟)" in r_late["subject"]


def test_close_decision_post_fetch_second_deadline_blocks_buy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    _seed_account(data_dir, capital=20000.0)
    _install_mock_sources(monkeypatch)

    # First call (pre-fetch): 14:44:00 (before 14:45 cutoff); second call (post-fetch): 14:46:10 (past 14:45!)
    times = iter(
        [
            datetime(2026, 12, 25, 14, 44, 0, tzinfo=BEIJING_TZ),
            datetime(2026, 12, 25, 14, 46, 10, tzinfo=BEIJING_TZ),
        ]
    )
    res = rs.run_slot(
        "close_decision",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: next(times),
        sleep_fn=lambda _: None,
    )
    assert res["exit_code"] == 0
    assert res["pending_orders_count"] == 0
    assert "不买" in res["subject"]
    assert "超时禁买" in res["subject"]


# ==================== 4. FATAL VS DEGRADABLE, ANTI-CACHE & SUSPENSION ====================

def test_fatal_stale_data_alerts_and_alert_failure_escalates_to_3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    _seed_account(data_dir, capital=10000.0)
    alerts: list[dict[str, Any]] = []
    _install_mock_sources(monkeypatch, sent_alerts=alerts)
    monkeypatch.setattr(
        rs.market_src,
        "fetch_benchmark_indices",
        lambda **kw: (_ for _ in ()).throw(ValueError(f"{STALE_DATA}: 返回昨日旧数据")),
    )

    r_fatal = rs.run_slot(
        "midday",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 11, 35, 0, tzinfo=BEIJING_TZ),
    )
    assert r_fatal["exit_code"] == 2
    assert len(alerts) == 1
    assert not (data_dir / "snapshots" / "2026-12-25" / "midday.json").exists()

    # Now make send_error_alert itself fail -> MUST escalate to exit 3 (triggers GitHub Actions red alert!)
    monkeypatch.setattr(
        rs.mailer,
        "send_error_alert",
        lambda *a, **kw: (_ for _ in ()).throw(MailSendError("SMTP 465 timeout")),
    )
    r_esc = rs.run_slot(
        "midday",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 11, 35, 0, tzinfo=BEIJING_TZ),
    )
    assert r_esc["exit_code"] == 3


def test_degradable_failures_and_ths_anticache_do_not_abort(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    _seed_account(data_dir, capital=20000.0)
    _install_mock_sources(monkeypatch, fail_degradable=True)

    r_deg = rs.run_slot(
        "midday",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 11, 35, 0, tzinfo=BEIJING_TZ),
    )
    assert r_deg["exit_code"] == 0
    assert len(r_deg["degraded_notes"]) >= 4

    # Test THS hot_list_hash anti-cache detection against previous trading day snapshot
    prev_snap = data_dir / "snapshots" / "2026-12-24" / "afterhours.json"
    prev_snap.parent.mkdir(parents=True, exist_ok=True)
    prev_snap.write_text(json.dumps({"hot_list_hash": "frozen_hash_999", "market_summary": {"zt_codes": []}}), encoding="utf-8")

    _install_mock_sources(monkeypatch, ths_hash="frozen_hash_999")
    r_cache = rs.run_slot(
        "close_decision",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 14, 30, 0, tzinfo=BEIJING_TZ),
    )
    assert r_cache["exit_code"] == 0
    assert any("静态缓存" in n for n in r_cache["degraded_notes"])


def test_afterhours_suspended_holding_is_not_fatal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    st = init_account_state(20000.0, as_of_date="2026-12-24")
    st["cash"] = 10000.0
    st["positions"].append(
        {
            "code": "600777",
            "name": "停牌测试股",
            "board_code": "BK0888",
            "board_name": "半导体设备",
            "shares": 1000,
            "sellable_shares": 1000,
            "avg_cost": 10.0,
            "buy_date": "2026-12-23",
            "last_close": 10.0,
            "stop_loss": 9.5,
            "take_profit": 10.8,
            "abandon_rule": "",
            "pending_sell_rollover": False,
            "rollover_reason": "",
        }
    )
    save_account_state(st, data_dir / "paper_account")
    _install_mock_sources(monkeypatch)

    # Holding 600777 is suspended today (no 2026-12-25 bar and quote shows suspended)
    monkeypatch.setattr(
        rs.market_src,
        "fetch_realtime_quotes",
        lambda syms, **kw: [
            {
                "code": "600777",
                "name": "停牌测试股",
                "price": 0.0,
                "prev_close": 10.0,
                "amount_yuan": 0.0,
                "volume_lots": 0.0,
                "trade_date": "2026-12-24",
                "suspended": True,
            }
        ],
    )
    monkeypatch.setattr(
        rs.market_src,
        "fetch_daily_kline",
        lambda code, limit=5, fqt=0, **kw: _make_kline_bars("2026-12-24", count=limit),
    )

    res = rs.run_slot(
        "afterhours",
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 20, 30, 0, tzinfo=BEIJING_TZ),
    )
    assert res["exit_code"] == 0
    assert any("停牌" in n for n in res["degraded_notes"])
    acct = load_account_state(data_dir / "paper_account")
    assert len(acct["positions"]) == 1 and acct["positions"][0]["last_close"] == 10.0


# ==================== 5. CONSISTENCY ORDERING & GIT REBASE RETRY/ABORT ====================

def test_close_decision_with_orders_mails_before_push_and_aborts_on_mail_fail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    _seed_account(data_dir, capital=20000.0)
    events: list[str] = []
    alerts: list[dict[str, Any]] = []
    _install_mock_sources(monkeypatch, events=events, sent_alerts=alerts)
    git_runner = _make_git_runner(events)

    res = rs.run_slot(
        "close_decision",
        git_push=True,
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 14, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
        git_runner=git_runner,
    )
    assert res["exit_code"] == 0 and res["pending_orders_count"] >= 1
    assert events.index("send_email") < events.index("git:add data")
    assert events.index("git:commit -m") < events.index("git:pull --rebase") < events.index("git:push origin")

    # If mail fails on Branch A -> exit 3, pending_orders NOT written, git NEVER invoked
    data_fail = tmp_path / "data_mail_fail"
    _seed_account(data_fail, capital=20000.0)
    events2: list[str] = []
    _install_mock_sources(monkeypatch, events=events2)
    monkeypatch.setattr(rs.mailer, "send_email", lambda *a, **kw: (_ for _ in ()).throw(MailSendError("SMTP fail")))

    r_fail = rs.run_slot(
        "close_decision",
        git_push=True,
        data_dir=data_fail,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 14, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
        git_runner=_make_git_runner(events2),
    )
    assert r_fail["exit_code"] == 3
    assert load_account_state(data_fail / "paper_account")["pending_orders"] == []
    assert not any(e.startswith("git:") for e in events2)

    # If mail succeeds on Branch A but git push fails all 3 attempts -> rebase --abort + follow-up alert + exit 3
    data_push_fail = tmp_path / "data_push_fail"
    _seed_account(data_push_fail, capital=20000.0)
    events3: list[str] = []
    alerts3: list[dict[str, Any]] = []
    _install_mock_sources(monkeypatch, events=events3, sent_alerts=alerts3)

    r_pfail = rs.run_slot(
        "close_decision",
        git_push=True,
        data_dir=data_push_fail,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 14, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
        git_runner=_make_git_runner(events3, fail_pull_attempts=3),
    )
    assert r_pfail["exit_code"] == 3
    assert events3.count("git:rebase --abort") == 3
    assert len(alerts3) == 1 and "未能推送入账" in alerts3[0]["reason"]


def test_afterhours_pushes_before_mail_and_retries_rebase_with_abort(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    _seed_account(data_dir, capital=20000.0)
    events: list[str] = []
    mails: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []
    _install_mock_sources(monkeypatch, events=events, sent_mails=mails, sent_alerts=alerts)

    # First pull --rebase fails (runs git rebase --abort), second attempt succeeds -> then sends mail!
    res = rs.run_slot(
        "afterhours",
        git_push=True,
        data_dir=data_dir,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 20, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
        git_runner=_make_git_runner(events, fail_pull_attempts=1),
    )
    assert res["exit_code"] == 0
    assert res["git"]["attempts"] == 2
    assert "git:rebase --abort" in events
    assert events.index("git:push origin") < events.index("send_email")
    assert len(mails) == 1 and len(alerts) == 0

    # When all 3 push retries fail on Branch B -> sends [异常] alert, does NOT send normal mail, exits 3
    data_fail = tmp_path / "data_aft_fail"
    _seed_account(data_fail, capital=20000.0)
    events2: list[str] = []
    mails2: list[dict[str, Any]] = []
    alerts2: list[dict[str, Any]] = []
    _install_mock_sources(monkeypatch, events=events2, sent_mails=mails2, sent_alerts=alerts2)

    r_fail = rs.run_slot(
        "afterhours",
        git_push=True,
        data_dir=data_fail,
        repo_root=tmp_path,
        now_fn=lambda: datetime(2026, 12, 25, 20, 30, 0, tzinfo=BEIJING_TZ),
        sleep_fn=lambda _: None,
        git_runner=_make_git_runner(events2, fail_push_attempts=3),
    )
    assert r_fail["exit_code"] == 3
    assert len(mails2) == 0 and len(alerts2) == 1


# ==================== 6. WORKFLOW YAML & SECURITY CONTRACTS ====================

def test_github_workflows_structural_and_security_contracts() -> None:
    sched_text = (REPO_ROOT / ".github" / "workflows" / "ashare_schedule.yml").read_text(encoding="utf-8")
    sync_text = (REPO_ROOT / ".github" / "workflows" / "sync_account.yml").read_text(encoding="utf-8")

    # 1. Exact 6 standard UTC crons mapped via github.event.schedule (zero CRON_TZ)
    expected_crons = [
        "25 0 * * 1-5",
        "25 1 * * 1-5",
        "35 3 * * 1-5",
        "25 6 * * 1-5",
        "30 12 * * 1-5",
        "0 12 * * 0",
    ]
    assert "CRON_TZ" not in sched_text
    for expr in expected_crons:
        assert f'cron: "{expr}"' in sched_text
        assert f'"{expr}")' in sched_text
    assert "${{ github.event.schedule }}" in sched_text

    # 2. Shared concurrency, permissions, bot identity, INITIAL_CAPITAL variable
    for text in (sched_text, sync_text):
        assert "contents: write" in text
        assert "group: ashare-state-write" in text
        assert "cancel-in-progress: false" in text
        assert "${{ vars.INITIAL_CAPITAL }}" in text
        assert "github-actions[bot]" in text
        assert "41898282+github-actions[bot]@users.noreply.github.com" in text
        assert "6400" not in text
        assert "@qq.com" not in text

    # 3. sync_account.yml has EXACTLY 9 inputs (<= 10 GitHub Actions hard limit)
    inputs_block = sync_text.split("inputs:\n", 1)[1].split("\npermissions:", 1)[0]
    input_names = re.findall(r"^      ([a-z_]+):\s*$", inputs_block, flags=re.MULTILINE)
    assert len(input_names) == 9
    assert input_names == [
        "action",
        "code",
        "shares",
        "price_or_amount",
        "buy_date",
        "stop_loss",
        "take_profit",
        "adjust_cash",
        "note_or_reason",
    ]
    assert "git rebase --abort" in sync_text
