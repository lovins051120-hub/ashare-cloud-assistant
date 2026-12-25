#!/usr/bin/env python3
"""Main unattended 6-slot orchestrator for the A-share cloud assistant (GitHub Actions / local CLI).

Exit codes:
  0 = Normal completion or silent skip (non-trading day / disabled slot / idempotent snapshot exists)
  2 = Fatal data / freshness / calendar / config error (error alert email sent unless --no-mail/--dry-run)
  3 = Infrastructure failure (SMTP email failure or Git commit/rebase/push failure; triggers Actions failure notice)
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ashare import mailer  # noqa: E402
from ashare.account.paper import (  # noqa: E402
    apply_corporate_actions,
    apply_t_plus_one_unlock,
    load_or_init_account,
    load_trades_csv,
    save_account_state,
    set_pending_orders,
    settle_afterhours,
    upsert_trades_csv,
)
from ashare.calendar import (  # noqa: E402
    SKIP_NON_TRADING_DAY,
    STALE_DATA,
    VALID_SLOTS,
    CalendarExpiredError,
    TradingCalendar,
    check_slot_schedule_gate,
)
from ashare.config import (  # noqa: E402
    BEIJING_TZ,
    DATA_DIR,
    AccountConfigError,
    load_account_config,
    load_settings,
    now_beijing,
)
from ashare.engine.boards import evaluate_boards, load_hot_history, select_drilldown_boards, upsert_hot_history  # noqa: E402
from ashare.engine.reporting import check_verification_status, render_slot_report  # noqa: E402
from ashare.engine.screener import (  # noqa: E402
    generate_close_decision_signals,
    stage1_filter_candidates,
    stage2_screen_and_rank,
)
from ashare.engine.sentiment import compute_market_sentiment  # noqa: E402
from ashare.sources import etf as etf_src  # noqa: E402
from ashare.sources import hot_boards as boards_src  # noqa: E402
from ashare.sources import market as market_src  # noqa: E402
from ashare.sources import risk_news as risk_src  # noqa: E402

EXIT_OK = 0
EXIT_DATA_ERROR = 2
EXIT_INFRA_ERROR = 3

SLOT_LABELS: dict[str, str] = {
    "premarket": "08:30 盘前",
    "auction": "09:26 竞价",
    "midday": "11:35 午间",
    "close_decision": "14:30 尾盘决策",
    "afterhours": "20:30 收盘总结",
    "weekend": "周日要闻",
}

FALLBACK_AUCTION_BELLWETHERS: tuple[str, ...] = ("600519", "601318", "000858")


class GitPushError(RuntimeError):
    """Raised when git add/commit/pull --rebase/push fails after retries."""


def _env_secrets() -> list[str]:
    vals: list[str] = []
    for k in ("MAIL_FROM", "MAIL_CODE", "MAIL_TO", "GH_TOKEN"):
        raw = os.environ.get(k, "").strip()
        if not raw:
            continue
        if k == "MAIL_TO":
            vals.extend(p.strip() for p in raw.split(",") if p.strip())
        else:
            vals.append(raw)
    return vals


def _redact(text: str) -> str:
    return mailer.redact_secrets(str(text), _env_secrets())


def _parse_bj_hms(base_dt: datetime, hms: str) -> datetime:
    parts = [int(x) for x in str(hms).strip().split(":")]
    hh = parts[0]
    mm = parts[1] if len(parts) > 1 else 0
    ss = parts[2] if len(parts) > 2 else 0
    return base_dt.replace(hour=hh, minute=mm, second=ss, microsecond=0)


def _safe_degradable(
    fn: Callable[[], Any],
    fallback: Any,
    label: str,
    degraded_notes: list[str],
) -> Any:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - degradable auxiliary data never aborts slot
        degraded_notes.append(f"{label}暂缺({_redact(str(exc))[:48]})")
        return fallback


def _load_previous_snapshot(
    snapshots_dir: Path,
    cal: TradingCalendar,
    target_date: str,
) -> dict[str, Any]:
    try:
        prev_date = cal.prev_trading_day(target_date)
    except Exception:  # noqa: BLE001
        return {}
    for fname in ("afterhours.json", "close_decision.json"):
        fp = snapshots_dir / prev_date / fname
        if not fp.exists():
            continue
        try:
            payload = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and payload:
                return payload
        except Exception:  # noqa: BLE001
            continue
    return {}


def _compact_indices(indices: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for code, q in indices.items():
        out[code] = {
            "code": code,
            "name": q.get("name", code),
            "price": q.get("price", 0.0),
            "prev_close": q.get("prev_close", 0.0),
            "pct_chg": q.get("pct_chg", 0.0),
            "amount_yuan": q.get("amount_yuan", 0.0),
            "trade_date": q.get("trade_date", ""),
            "data_time": q.get("data_time", ""),
        }
    return out


def _compact_candidates(cands: list[dict[str, Any]], limit: int = 15) -> list[dict[str, Any]]:
    keys = (
        "code",
        "name",
        "board_code",
        "board_name",
        "board_stage",
        "board_main_rank",
        "price",
        "prev_close",
        "pct_chg",
        "est_turnover_yuan",
        "est_turnover_rate_pct",
        "ma5",
        "ma10",
        "ma20",
        "vol_ratio_5d",
        "score",
        "ma_tag",
        "pattern_tag",
        "lhb_net_buy_yi",
    )
    return [{k: c.get(k) for k in keys if k in c} for c in cands[:limit]]


def _compact_account(acct: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "as_of_date": acct.get("as_of_date", ""),
        "initial_capital": acct.get("initial_capital"),
        "cash": acct.get("cash", 0.0),
        "total_shares_units": acct.get("total_shares_units", 0.0),
        "unit_nav": acct.get("unit_nav", 1.0),
        "peak_unit_nav": acct.get("peak_unit_nav", 1.0),
        "current_drawdown_pct": acct.get("current_drawdown_pct", 0.0),
        "buy_paused": bool(acct.get("buy_paused", False)),
        "pause_reason": acct.get("pause_reason", ""),
        "positions": list(acct.get("positions") or []),
        "pending_orders": list(acct.get("pending_orders") or []),
    }


def _write_snapshot(snap_path: Path, snapshot_obj: Mapping[str, Any]) -> Path:
    snap_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(snapshot_obj, ensure_ascii=False, indent=2) + "\n"
    snap_path.write_text(text, encoding="utf-8")
    return snap_path


def git_commit_and_push(
    *,
    repo_root: Path = REPO_ROOT,
    data_rel_path: str = "data/",
    commit_msg: str,
    max_retries: int = 3,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Commit data/ changes, then pull --rebase origin main & push with retries and rebase --abort."""
    exec_fn = runner or subprocess.run

    def _run_git(git_args: list[str]) -> subprocess.CompletedProcess[str]:
        return exec_fn(
            ["git", *git_args],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )

    add_res = _run_git(["add", data_rel_path])
    if add_res.returncode != 0:
        raise GitPushError(f"git add 失败: {_redact(add_res.stderr or add_res.stdout)}")

    diff_res = _run_git(["diff", "--cached", "--quiet"])
    if diff_res.returncode == 0:
        return {"committed": False, "pushed": False, "attempts": 0, "reason": "no_changes"}

    commit_res = _run_git(["commit", "-m", commit_msg])
    if commit_res.returncode != 0:
        raise GitPushError(f"git commit 失败: {_redact(commit_res.stderr or commit_res.stdout)}")

    last_err = ""
    for attempt in range(1, max_retries + 1):
        pull_res = _run_git(["pull", "--rebase", "origin", "main"])
        if pull_res.returncode != 0:
            last_err = f"git pull --rebase 失败(第{attempt}次): {_redact(pull_res.stderr or pull_res.stdout)}"
            # Always clean up conflicted/half-applied rebase state
            _run_git(["rebase", "--abort"])
            if attempt < max_retries:
                sleep_fn(1.5 * attempt)
            continue

        push_res = _run_git(["push", "origin", "main"])
        if push_res.returncode == 0:
            return {"committed": True, "pushed": True, "attempts": attempt}

        last_err = f"git push 失败(第{attempt}次): {_redact(push_res.stderr or push_res.stdout)}"
        if attempt < max_retries:
            sleep_fn(1.5 * attempt)

    raise GitPushError(f"Git 推送重试 {max_retries} 次后仍失败: {last_err}")


def _drill_boards_bundle(
    rankings: Mapping[str, list[dict[str, Any]]],
    *,
    held_board_codes: list[str],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Fetch constituents + K-lines for Top 5 concept + Top 3 industry + held boards (all Fatal)."""
    selected, missing_held_bks = select_drilldown_boards(
        rankings,
        held_board_codes=held_board_codes,
        concept_top_n=5,
        industry_top_n=3,
    )
    drilled_constituents: dict[str, list[dict[str, Any]]] = {}
    drilled_klines: dict[str, list[dict[str, Any]]] = {}
    extra_held_quotes: dict[str, dict[str, Any]] = {}

    for b in selected:
        bk = str(b["board_code"])
        drilled_constituents[bk] = boards_src.fetch_em_board_constituents(bk)
        drilled_klines[bk] = boards_src.fetch_em_board_kline(bk, limit=10)

    for bk in missing_held_bks:
        extra_held_quotes[bk] = boards_src.fetch_em_single_board_quote(bk)
        drilled_constituents[bk] = boards_src.fetch_em_board_constituents(bk)
        drilled_klines[bk] = boards_src.fetch_em_board_kline(bk, limit=10)

    return drilled_constituents, drilled_klines, extra_held_quotes


def _fetch_ths_boards_with_cache_guard(
    prev_hot_list_hash: str,
    degraded_notes: list[str],
) -> tuple[list[dict[str, Any]], str]:
    ths_res = _safe_degradable(
        boards_src.fetch_ths_hot_boards,
        {"ok": False, "items": [], "hot_list_hash": ""},
        "同花顺热榜板块",
        degraded_notes,
    )
    if not ths_res or not ths_res.get("ok"):
        return [], ""
    curr_hash = str(ths_res.get("hot_list_hash") or "")
    if curr_hash and prev_hot_list_hash and curr_hash == prev_hot_list_hash:
        degraded_notes.append("同花顺热榜哈希与上个交易日一致(疑似静态缓存)，本轮忽略热度加分")
        return [], curr_hash
    return list(ths_res.get("items") or []), curr_hash


def _fetch_afterhours_settlement_bars(
    settle_codes: list[str],
    *,
    target_date: str,
) -> dict[str, dict[str, Any] | None]:
    """Fetch unadjusted (fqt=0) daily OHLC for held/pending stocks with explicit suspension detection."""
    if not settle_codes:
        return {}

    rt_list = market_src.fetch_realtime_quotes(settle_codes)
    rt_by_code = {str(q["code"]): q for q in rt_list}

    bars_by_code: dict[str, dict[str, Any] | None] = {}
    for code in settle_codes:
        bars = market_src.fetch_daily_kline(code, limit=5, fqt=0)
        today_bar = next((b for b in bars if str(b.get("date", "")) == target_date), None)
        q = rt_by_code.get(code)
        quote_suspended = (q is not None) and (
            bool(q.get("suspended"))
            or (bool(q.get("trade_date")) and str(q["trade_date"]) < target_date)
            or (float(q.get("amount_yuan") or 0.0) <= 0 and float(q.get("volume_lots") or 0.0) <= 0)
        )

        if today_bar is not None:
            if float(today_bar.get("volume_lots") or 0.0) <= 0 and float(today_bar.get("amount_yuan") or 0.0) <= 0:
                bars_by_code[code] = None
                continue
            bar_copy = dict(today_bar)
            # Prefer exchange's ex-dividend adjusted prev_close from today's realtime quote
            if q is not None and str(q.get("trade_date", "")) == target_date and float(q.get("prev_close") or 0.0) > 0:
                bar_copy["prev_close"] = float(q["prev_close"])
            else:
                prior = [b for b in bars if str(b.get("date", "")) < target_date]
                if prior:
                    bar_copy["prev_close"] = float(prior[-1]["close"])
            bars_by_code[code] = bar_copy
        else:
            if q is not None and quote_suspended:
                # Explicitly suspended holding -> valued at last_close, never Fatal
                bars_by_code[code] = None
            elif q is not None and str(q.get("trade_date", "")) == target_date and not quote_suspended:
                raise ValueError(f"{STALE_DATA}: 持仓/挂单 {code} 日线未更新至 {target_date}")
            else:
                raise ValueError(f"{STALE_DATA}: 持仓/挂单 {code} 缺少 {target_date} 行情与日线")

    return bars_by_code


def _send_alert_safe(
    slot_label: str,
    reason: str,
    *,
    details: str = "",
    no_mail: bool = False,
    dry_run: bool = False,
) -> bool:
    """Send [异常] email unless suppressed; return True if sent/suppressed cleanly, False if SMTP failed."""
    if no_mail or dry_run:
        return True
    try:
        mailer.send_error_alert(slot_label, _redact(reason), details=_redact(details))
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] 异常告警邮件发送失败: {_redact(str(exc))}", file=sys.stderr)
        return False


def run_slot(
    slot: str,
    *,
    explicit_date: str = "",
    dry_run: bool = False,
    git_push: bool = False,
    no_mail: bool = False,
    force: bool = False,
    capital: float | None = None,
    data_dir: Path = DATA_DIR,
    repo_root: Path = REPO_ROOT,
    calendar_path: Path | None = None,
    now_fn: Callable[[], datetime] = now_beijing,
    sleep_fn: Callable[[float], None] = time.sleep,
    git_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Execute one scheduled slot end-to-end with strict freshness, consistency, and exit-code contracts."""
    if slot not in VALID_SLOTS:
        msg = f"非法槽位 '{slot}'，允许值为: {sorted(VALID_SLOTS)}"
        return {"ok": False, "exit_code": EXIT_DATA_ERROR, "slot": slot, "error": msg}

    slot_label = SLOT_LABELS[slot]
    settings = load_settings()
    slot_cfg = (settings.get("slots") or {}).get(slot) or {}

    # 1. Per-slot enable switch
    if not slot_cfg.get("enabled", True) and not force:
        return {
            "ok": True,
            "exit_code": EXIT_OK,
            "skipped": True,
            "reason": f"SLOT_DISABLED: 槽位 {slot} 已在 settings.json 中关闭",
            "slot": slot,
        }

    snapshots_dir = data_dir / "snapshots"
    hot_history_path = data_dir / "hot_history.csv"
    account_dir = data_dir / "paper_account"
    degraded_notes: list[str] = []

    try:
        account_cfg = load_account_config()
        cal = TradingCalendar.load(calendar_path) if calendar_path is not None else TradingCalendar.load()

        # 2. Trading calendar gate
        now_dt = now_fn()
        if explicit_date:
            d_obj = datetime.strptime(explicit_date.strip()[:10], "%Y-%m-%d")
            gate_dt = now_dt.replace(year=d_obj.year, month=d_obj.month, day=d_obj.day)
        else:
            gate_dt = now_dt

        should_run, target_date, gate_reason = check_slot_schedule_gate(slot, cal, gate_dt)
        if not should_run:
            return {
                "ok": True,
                "exit_code": EXIT_OK,
                "skipped": True,
                "reason": gate_reason,
                "slot": slot,
                "code_tag": SKIP_NON_TRADING_DAY,
            }

        # 3. Per-slot snapshot idempotency check
        snap_path = snapshots_dir / target_date / f"{slot}.json"
        if snap_path.exists() and not force:
            return {
                "ok": True,
                "exit_code": EXIT_OK,
                "skipped": True,
                "reason": f"IDEMPOTENT_SKIP: 当日快照 {snap_path.name} 已存在，静默跳过",
                "slot": slot,
                "target_trade_date": target_date,
            }

        # 4. Short-wait window & forbid_before_bj (only on live today runs)
        is_live_today = (not dry_run) and (not explicit_date)
        if is_live_today:
            wait_target = slot_cfg.get("wait_target_bj")
            wait_window_min = float(slot_cfg.get("wait_window_min") or 0)
            if wait_target and wait_window_min > 0:
                target_dt = _parse_bj_hms(now_dt, str(wait_target))
                delta_sec = (target_dt - now_dt).total_seconds()
                if 0 < delta_sec <= wait_window_min * 60.0:
                    sleep_fn(delta_sec)
                    now_dt = now_fn()

            forbid_before = slot_cfg.get("forbid_before_bj")
            if forbid_before and not force and now_dt.strftime("%H:%M:%S") < str(forbid_before):
                raise RuntimeError(
                    f"{slot} 禁止在 {forbid_before} 之前拉取数据（当前 {now_dt.strftime('%H:%M:%S')}）"
                )

        delay_after = slot_cfg.get("delay_after_bj")
        delayed = bool(delay_after and (not explicit_date) and now_dt.strftime("%H:%M:%S") > str(delay_after))
        pre_fetch_time_bj = now_dt.strftime("%H:%M:%S")

        # 5. Load or initialize paper account (zero hardcoded 6400 default!)
        state, account_created = load_or_init_account(
            account_dir,
            account_cfg,
            as_of_date=target_date,
            cli_capital=capital,
        )
        # Apply read-time T+1 unlock on an in-memory working copy so read-only slots don't unexpectedly mutate state
        working_state = copy.deepcopy(state)
        if slot != "weekend":
            apply_t_plus_one_unlock(working_state, target_date)

        # Common metadata
        val_cfg = settings.get("validation") or {}
        ver_status = check_verification_status(
            snapshots_dir,
            target_date,
            min_verified_days=int(val_cfg.get("min_verified_days", 180)),
            min_verified_trading_snapshots=int(val_cfg.get("min_verified_trading_snapshots", 120)),
            unverified_tag=str(val_cfg.get("unverified_tag", "【未验证】")),
        )
        renewal_warn = ""
        if cal.needs_renewal_warning(target_date, threshold_days=30):
            days_left = cal.days_until_expiry(target_date)
            renewal_warn = f"交易日历仅剩{days_left}天到期（截至{cal.max_day}），请及时更新data/calendar.json"

        bench_cfg = settings.get("benchmark") or {}
        default_bench = str(bench_cfg.get("default") or "000001")
        bench_name = str(((bench_cfg.get("supported") or {}).get(default_bench) or {}).get("name") or "上证指数")

        prev_snap = _load_previous_snapshot(snapshots_dir, cal, target_date)
        prev_zt_codes = list((prev_snap.get("market_summary") or {}).get("zt_codes") or [])
        prev_hot_list_hash = str(prev_snap.get("hot_list_hash") or "")

        # Slot-specific outputs & persistence flags
        indices: dict[str, dict[str, Any]] = {}
        breadth: dict[str, Any] = {}
        avg_20d = 0.0
        zt_pool: dict[str, Any] = {}
        dt_pool: dict[str, Any] = {}
        zb_pool: dict[str, Any] = {}
        sentiment: dict[str, Any] = {}
        board_eval: dict[str, Any] = {"history_rows": [], "drilled_boards": [], "attack_boards": [], "retreat_boards": [], "board_lookup": {}}
        candidates_scored: list[dict[str, Any]] = []
        signals: dict[str, Any] = {}
        etf_panel: dict[str, Any] | None = None
        top_news: list[dict[str, Any]] = []
        auction_leaders: list[dict[str, Any]] = []
        hot_list_hash = ""
        trades_today: list[dict[str, Any]] = []
        div_rows_1430: list[dict[str, Any]] = []
        settlement_result: dict[str, Any] | None = None
        new_pending_orders: list[dict[str, Any]] = []
        write_hot_history = False
        save_account = account_created
        data_time = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        display_account = _compact_account(working_state)

        # ==================== SLOT DISPATCH ====================
        if slot == "premarket":
            # Fatal: news + prev_trading_day indices
            news_res = risk_src.fetch_fast_news(limit=20)
            top_news = list(news_res.get("items") or [])
            indices = market_src.fetch_benchmark_indices(
                expected_trade_date=target_date,
                allow_previous_trading_day=True,
                cal=cal,
            )
            data_time = max((q.get("data_time", "") for q in indices.values()), default=data_time) or data_time
            # Degradable: margin, prev LHB, ETF
            _safe_degradable(risk_src.fetch_margin_balance, {"ok": False}, "两融数据", degraded_notes)
            prev_day = cal.prev_trading_day(target_date)
            _safe_degradable(lambda: risk_src.fetch_lhb_recent(as_of_date=prev_day), {}, "前日龙虎榜", degraded_notes)
            etf_panel = _safe_degradable(
                lambda: etf_src.fetch_star_etf_panel(
                    expected_trade_date=target_date,
                    allow_previous_trading_day=True,
                    cal=cal,
                ),
                {"ok": False, "items": []},
                "科创ETF",
                degraded_notes,
            )

        elif slot == "auction":
            # Fatal: indices + realtime auction quotes for held positions & hot/prev-ZT leaders
            indices = market_src.fetch_benchmark_indices(expected_trade_date=target_date, cal=cal)
            ths_stocks = _safe_degradable(
                boards_src.fetch_ths_hot_stocks,
                {"ok": False, "items": [], "hot_list_hash": ""},
                "同花顺热股",
                degraded_notes,
            )
            hot_list_hash = str(ths_stocks.get("hot_list_hash") or "")
            held_codes = [str(p["code"]) for p in working_state.get("positions") or []]
            hot_mb_codes = [
                str(it["code"])
                for it in (ths_stocks.get("items") or [])[:20]
                if market_src.is_main_board_stock(str(it.get("code", "")))
            ]
            prev_zt_mb = [c for c in prev_zt_codes[:15] if market_src.is_main_board_stock(c)]
            query_codes = list(dict.fromkeys(held_codes + hot_mb_codes[:12] + prev_zt_mb[:8]))
            if not query_codes:
                query_codes = list(FALLBACK_AUCTION_BELLWETHERS)

            auction_quotes = market_src.fetch_realtime_quotes(
                query_codes,
                expected_trade_date=target_date,
                cal=cal,
            )
            auction_leaders = sorted(
                [q for q in auction_quotes if not q.get("suspended") and market_src.is_main_board_stock(str(q.get("code", "")))],
                key=lambda q: (-float(q.get("bid1_amount_yuan") or 0.0), -float(q.get("pct_chg") or 0.0)),
            )[:8]
            data_time = max(
                [q.get("data_time", "") for q in indices.values()] + [q.get("data_time", "") for q in auction_quotes],
                default=data_time,
            ) or data_time

            # Degradable: news, ETF
            news_res = _safe_degradable(lambda: risk_src.fetch_fast_news(limit=10), {"items": []}, "快讯", degraded_notes)
            top_news = list((news_res or {}).get("items") or [])
            etf_panel = _safe_degradable(
                lambda: etf_src.fetch_star_etf_panel(expected_trade_date=target_date, cal=cal),
                {"ok": False, "items": []},
                "科创ETF",
                degraded_notes,
            )

        elif slot in ("midday", "close_decision"):
            # Fatal core market + board backbone
            indices = market_src.fetch_benchmark_indices(expected_trade_date=target_date, cal=cal)
            breadth = market_src.fetch_sh_sz_breadth(expected_trade_date=target_date, cal=cal)
            avg_20d = market_src.fetch_sh_sz_20d_avg_turnover(target_date)
            zt_pool = market_src.fetch_limit_up_pool(target_date)
            dt_pool = market_src.fetch_limit_down_pool(target_date, cal=cal)
            rankings = boards_src.fetch_em_board_rankings(concept_top_n=20, industry_top_n=20)

            held_board_codes = [
                str(p.get("board_code") or "").strip()
                for p in working_state.get("positions") or []
                if str(p.get("board_code") or "").strip()
            ]
            drilled_constituents, drilled_klines, extra_held_quotes = _drill_boards_bundle(
                rankings,
                held_board_codes=held_board_codes,
            )

            # Live position quotes (Fatal on network error; suspended holdings marked cleanly)
            live_position_quotes: dict[str, dict[str, Any]] = {}
            pos_codes = [str(p["code"]) for p in working_state.get("positions") or []]
            if pos_codes:
                pos_q_list = market_src.fetch_realtime_quotes(pos_codes)
                for q in pos_q_list:
                    qc = str(q["code"])
                    q_copy = dict(q)
                    if q_copy.get("trade_date") and str(q_copy["trade_date"]) < target_date:
                        q_copy["suspended"] = True
                    live_position_quotes[qc] = q_copy

            # Degradable auxiliary signals
            zb_pool = _safe_degradable(
                lambda: market_src.fetch_broken_limit_pool(target_date),
                {"ok": False, "count": None, "zb_codes": []},
                "炸板池",
                degraded_notes,
            )
            yzt_perf = _safe_degradable(
                lambda: market_src.fetch_yesterday_zt_performance(target_date, prev_zt_codes=prev_zt_codes or None),
                {"ok": False, "prev_zt_cnt": None, "prev_zt_avg_pct": None},
                "昨涨溢价",
                degraded_notes,
            )
            ths_board_items, hot_list_hash = _fetch_ths_boards_with_cache_guard(prev_hot_list_hash, degraded_notes)
            margin = _safe_degradable(risk_src.fetch_margin_balance, {"ok": False, "rz_5d_pct": None}, "两融", degraded_notes)
            lhb_by_code = _safe_degradable(
                lambda: risk_src.fetch_lhb_recent(as_of_date=target_date),
                {},
                "龙虎榜",
                degraded_notes,
            )
            news_res = _safe_degradable(lambda: risk_src.fetch_fast_news(limit=15), {"items": []}, "快讯", degraded_notes)
            top_news = list((news_res or {}).get("items") or [])
            etf_panel = _safe_degradable(
                lambda: etf_src.fetch_star_etf_panel(expected_trade_date=target_date, cal=cal),
                {"ok": False, "items": []},
                "科创ETF",
                degraded_notes,
            )

            data_time = (
                breadth.get("data_time")
                or (indices.get(default_bench) or {}).get("data_time")
                or now_dt.strftime("%Y-%m-%d %H:%M:%S")
            )
            zt_items = list(zt_pool.get("items") or [])
            max_lbc = max((int(it.get("lbc", 1)) for it in zt_items), default=0)
            lb2_plus = sum(1 for it in zt_items if int(it.get("lbc", 1)) >= 2)

            sentiment = compute_market_sentiment(
                slot=slot,
                up_count=int(breadth["up_count"]),
                down_count=int(breadth["down_count"]),
                flat_count=int(breadth["flat_count"]),
                zt_count=int(zt_pool["count"]),
                dt_count=int(dt_pool["count"]),
                zb_count=int(zb_pool["count"]) if zb_pool.get("ok") else None,
                zb_available=bool(zb_pool.get("ok")),
                max_lbc=max_lbc,
                lb2_plus_count=lb2_plus,
                prev_zt_cnt=yzt_perf.get("prev_zt_cnt") if yzt_perf.get("ok") else None,
                prev_zt_avg_pct=yzt_perf.get("prev_zt_avg_pct") if yzt_perf.get("ok") else None,
                sh_sz_turnover_yuan=float(breadth["sh_sz_turnover_yuan"]),
                avg_20d_turnover_yuan=avg_20d,
                rz_5d_pct=margin.get("rz_5d_pct") if margin.get("ok") else None,
                quote_time_bj=data_time,
            )

            hist_rows = load_hot_history(hot_history_path)
            bench_pct = float((indices.get(default_bench) or {}).get("pct_chg", 0.0))
            board_eval = evaluate_boards(
                rankings=rankings,
                drilled_constituents=drilled_constituents,
                drilled_klines=drilled_klines,
                extra_held_quotes=extra_held_quotes,
                ths_hot_boards=ths_board_items,
                zt_codes=zt_pool.get("zt_codes") or [],
                dt_codes=dt_pool.get("dt_codes") or [],
                zb_codes=zb_pool.get("zb_codes") or [],
                benchmark_pct_chg=bench_pct,
                history_rows=hist_rows,
                target_trade_date=target_date,
                quote_time_bj=data_time,
                is_closed=False,
                cal=cal,
            )

            # Corporate actions check on close_decision before live NAV & stop-loss evaluation
            if slot == "close_decision" and pos_codes:
                pos_prev_closes = {
                    code: float(q["prev_close"])
                    for code, q in live_position_quotes.items()
                    if not q.get("suspended")
                    and str(q.get("trade_date", "")) == target_date
                    and float(q.get("prev_close") or 0.0) > 0
                }
                existing_trades = load_trades_csv(account_dir)
                div_rows_1430 = apply_corporate_actions(
                    working_state,
                    target_trade_date=target_date,
                    position_prev_closes=pos_prev_closes,
                    dividend_fetcher=risk_src.fetch_share_bonus_events,
                    existing_trades=existing_trades,
                )
                if div_rows_1430:
                    save_account = True

            # Live total equity for Stage 1 watchlist affordability filter
            live_mv = 0.0
            for p in working_state.get("positions") or []:
                pq = live_position_quotes.get(str(p["code"])) or {}
                px = float(p.get("last_close") or p["avg_cost"]) if pq.get("suspended") else float(pq.get("price") or p.get("last_close") or p["avg_cost"])
                live_mv += int(p["shares"]) * px
            live_total_equity = float(working_state["cash"]) + live_mv

            # Stage 1 & Stage 2 screening
            filters_cfg = settings.get("filters") or {}
            s1_cands = stage1_filter_candidates(
                attack_boards=board_eval["attack_boards"],
                constituents_by_board=drilled_constituents,
                total_equity=live_total_equity,
                account_cfg=account_cfg,
                filters_cfg=filters_cfg,
                quote_time_bj=data_time,
                is_closed=False,
                top_n=20,
            )

            klines_by_code: dict[str, list[dict[str, Any]]] = {}
            kline_failed_codes: list[str] = []
            for cand in s1_cands:
                c_code = str(cand["code"])
                try:
                    klines_by_code[c_code] = market_src.fetch_daily_kline(c_code, limit=65, fqt=1)
                except Exception:  # noqa: BLE001 - stage2_screen_and_rank enforces <=20% failure gate
                    kline_failed_codes.append(c_code)

            risk_target_codes = sorted({str(c["code"]) for c in s1_cands} | set(pos_codes))
            risk_out = risk_src.screen_stocks_risk(
                risk_target_codes,
                as_of_date=target_date,
                ann_lookback_days=int(filters_cfg.get("risk_lookback_days", 30)),
                unlock_lookahead_days=int(filters_cfg.get("unlock_lookahead_days", 30)),
                unlock_min_free_ratio=float(filters_cfg.get("unlock_min_free_ratio", 0.02)),
                preloss_lookback_days=int(filters_cfg.get("preloss_lookback_days", 180)),
            )

            s2_out = stage2_screen_and_rank(
                stage1_candidates=s1_cands,
                klines_by_code=klines_by_code,
                kline_failed_codes=kline_failed_codes,
                risk_results=risk_out["results"],
                lhb_by_code=lhb_by_code,
                target_trade_date=target_date,
                filters_cfg=filters_cfg,
                cal=cal,
                max_picks=int(filters_cfg.get("pick_count_max", 5)),
            )
            candidates_scored = list(s2_out["all_scored"])

            if slot == "midday":
                # Midday NEVER generates BUY/SELL orders
                watchlist = [
                    {**c, "missing_conditions": ["午间只看不下单，等14:30尾盘确认"]}
                    for c in s2_out["picks"]
                ]
                signals = {
                    "buy_signals": [],
                    "sell_signals": [],
                    "intraday_triggered": [],
                    "watchlist": watchlist,
                    "buy_blocked_reasons": ["午间时段不发买卖指令"],
                }
            else:
                # close_decision: post-fetch SECOND deadline check (dual cutoff guard)
                post_fetch_time_bj = now_fn().strftime("%H:%M:%S")
                effective_time_bj = max(pre_fetch_time_bj, post_fetch_time_bj)
                signals = generate_close_decision_signals(
                    slot="close_decision",
                    target_trade_date=target_date,
                    now_time_bj=effective_time_bj,
                    sentiment=sentiment,
                    candidates=s2_out["picks"],
                    board_lookup=board_eval["board_lookup"],
                    account_state=working_state,
                    live_position_quotes=live_position_quotes,
                    account_cfg=account_cfg,
                    settings_cfg=settings,
                    force=force,
                )
                new_pending_orders = list(signals["sell_signals"]) + list(signals["buy_signals"])
                write_hot_history = True

                # Reflect live 14:30 NAV/drawdown in display snapshot
                display_account = _compact_account(working_state)
                display_account["unit_nav"] = signals["live_unit_nav"]
                display_account["current_drawdown_pct"] = signals["live_drawdown_pct"]
                display_account["buy_paused"] = signals["live_buy_paused"]

        elif slot == "afterhours":
            # Fatal closing market + board backbone
            indices = market_src.fetch_benchmark_indices(expected_trade_date=target_date, cal=cal)
            breadth = market_src.fetch_sh_sz_breadth(expected_trade_date=target_date, cal=cal)
            avg_20d = market_src.fetch_sh_sz_20d_avg_turnover(target_date)
            zt_pool = market_src.fetch_limit_up_pool(target_date)
            dt_pool = market_src.fetch_limit_down_pool(target_date, cal=cal)
            rankings = boards_src.fetch_em_board_rankings(concept_top_n=20, industry_top_n=20)

            held_board_codes = [
                str(p.get("board_code") or "").strip()
                for p in working_state.get("positions") or []
                if str(p.get("board_code") or "").strip()
            ]
            drilled_constituents, drilled_klines, extra_held_quotes = _drill_boards_bundle(
                rankings,
                held_board_codes=held_board_codes,
            )

            # Fatal: unadjusted fqt=0 OHLC for all non-suspended holdings & pending orders
            settle_codes = sorted(
                {str(p["code"]) for p in working_state.get("positions") or []}
                | {str(o["code"]) for o in working_state.get("pending_orders") or []}
            )
            daily_bars_by_code = _fetch_afterhours_settlement_bars(settle_codes, target_date=target_date)

            # Degradable auxiliary data
            zb_pool = _safe_degradable(
                lambda: market_src.fetch_broken_limit_pool(target_date),
                {"ok": False, "count": None, "zb_codes": []},
                "炸板池",
                degraded_notes,
            )
            yzt_perf = _safe_degradable(
                lambda: market_src.fetch_yesterday_zt_performance(target_date, prev_zt_codes=prev_zt_codes or None),
                {"ok": False, "prev_zt_cnt": None, "prev_zt_avg_pct": None},
                "昨涨溢价",
                degraded_notes,
            )
            ths_board_items, hot_list_hash = _fetch_ths_boards_with_cache_guard(prev_hot_list_hash, degraded_notes)
            margin = _safe_degradable(risk_src.fetch_margin_balance, {"ok": False, "rz_5d_pct": None}, "两融", degraded_notes)
            _safe_degradable(lambda: risk_src.fetch_lhb_recent(as_of_date=target_date), {}, "龙虎榜", degraded_notes)
            news_res = _safe_degradable(lambda: risk_src.fetch_fast_news(limit=15), {"items": []}, "快讯", degraded_notes)
            top_news = list((news_res or {}).get("items") or [])
            etf_panel = _safe_degradable(
                lambda: etf_src.fetch_star_etf_panel(expected_trade_date=target_date, cal=cal),
                {"ok": False, "items": []},
                "科创ETF",
                degraded_notes,
            )

            data_time = (
                breadth.get("data_time")
                or (indices.get(default_bench) or {}).get("data_time")
                or f"{target_date} 15:00:00"
            )
            zt_items = list(zt_pool.get("items") or [])
            max_lbc = max((int(it.get("lbc", 1)) for it in zt_items), default=0)
            lb2_plus = sum(1 for it in zt_items if int(it.get("lbc", 1)) >= 2)

            sentiment = compute_market_sentiment(
                slot="afterhours",
                up_count=int(breadth["up_count"]),
                down_count=int(breadth["down_count"]),
                flat_count=int(breadth["flat_count"]),
                zt_count=int(zt_pool["count"]),
                dt_count=int(dt_pool["count"]),
                zb_count=int(zb_pool["count"]) if zb_pool.get("ok") else None,
                zb_available=bool(zb_pool.get("ok")),
                max_lbc=max_lbc,
                lb2_plus_count=lb2_plus,
                prev_zt_cnt=yzt_perf.get("prev_zt_cnt") if yzt_perf.get("ok") else None,
                prev_zt_avg_pct=yzt_perf.get("prev_zt_avg_pct") if yzt_perf.get("ok") else None,
                sh_sz_turnover_yuan=float(breadth["sh_sz_turnover_yuan"]),
                avg_20d_turnover_yuan=avg_20d,
                rz_5d_pct=margin.get("rz_5d_pct") if margin.get("ok") else None,
                quote_time_bj=data_time,
            )

            hist_rows = load_hot_history(hot_history_path)
            bench_pct = float((indices.get(default_bench) or {}).get("pct_chg", 0.0))
            board_eval = evaluate_boards(
                rankings=rankings,
                drilled_constituents=drilled_constituents,
                drilled_klines=drilled_klines,
                extra_held_quotes=extra_held_quotes,
                ths_hot_boards=ths_board_items,
                zt_codes=zt_pool.get("zt_codes") or [],
                dt_codes=dt_pool.get("dt_codes") or [],
                zb_codes=zb_pool.get("zb_codes") or [],
                benchmark_pct_chg=bench_pct,
                history_rows=hist_rows,
                target_trade_date=target_date,
                quote_time_bj=data_time,
                is_closed=True,
                cal=cal,
            )

            benchmark_closes = {c: float(q["price"]) for c, q in indices.items() if float(q.get("price") or 0.0) > 0}
            benchmark_prev_closes = {
                c: float(q["prev_close"]) for c, q in indices.items() if float(q.get("prev_close") or 0.0) > 0
            }
            # Run settlement in memory first; persist atomically right before git push (skip disk on --dry-run)
            settlement_result = settle_afterhours(
                working_state,
                target_trade_date=target_date,
                daily_bars_by_code=daily_bars_by_code,
                zt_codes=zt_pool.get("zt_codes") or [],
                benchmark_closes=benchmark_closes,
                benchmark_prev_closes=benchmark_prev_closes,
                account_cfg=account_cfg,
                settings_cfg=settings,
                dividend_fetcher=risk_src.fetch_share_bonus_events,
                account_dir=None,
                force=force,
            )
            trades_today = list(settlement_result.get("trades_today") or [])
            if settlement_result.get("suspended_codes"):
                degraded_notes.append(f"持仓停牌按昨收估值: {','.join(settlement_result['suspended_codes'])}")
            write_hot_history = True
            save_account = True
            display_account = _compact_account(working_state)

        elif slot == "weekend":
            news_res = risk_src.fetch_fast_news(limit=20)
            top_news = list(news_res.get("items") or [])
            data_time = now_dt.strftime("%Y-%m-%d %H:%M:%S")

        # ==================== RENDER REPORT ====================
        report_payload: dict[str, Any] = {
            "slot": slot,
            "target_trade_date": target_date,
            "run_time_bj": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "data_time": data_time,
            "delayed": delayed,
            "unverified_tag": ver_status["tag"],
            "calendar_renewal_warning": renewal_warn,
            "indices": indices,
            "sentiment": sentiment,
            "drilled_boards": board_eval["drilled_boards"],
            "retreat_boards": board_eval["retreat_boards"],
            "watchlist": signals.get("watchlist") or [],
            "signals": signals,
            "auction_leaders": auction_leaders,
            "etf_panel": etf_panel,
            "top_news": top_news,
            "account_snapshot": display_account,
            "benchmark_name": bench_name,
            "excess_return_pct": float((settlement_result or {}).get("excess_return_pct", 0.0)),
            "trades_today": trades_today,
        }
        max_body_chars = int((settings.get("mail") or {}).get("max_body_chars", 1200))
        subject, body = render_slot_report(slot, report_payload, max_body_chars=max_body_chars)

    except (CalendarExpiredError, AccountConfigError, Exception) as exc:  # noqa: BLE001
        err_text = _redact(f"{type(exc).__name__}: {exc}")
        alert_ok = _send_alert_safe(slot_label, str(exc), details=err_text, no_mail=no_mail, dry_run=dry_run)
        exit_code = EXIT_DATA_ERROR if alert_ok else EXIT_INFRA_ERROR
        return {
            "ok": False,
            "exit_code": exit_code,
            "slot": slot,
            "error": err_text,
            "alert_sent": alert_ok and not (no_mail or dry_run),
        }

    # Build compact snapshot (<50 KB, includes zt_codes for next trading day)
    snapshot_obj: dict[str, Any] = {
        "meta": {
            "slot": slot,
            "target_trade_date": target_date,
            "run_time_bj": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "data_time": data_time,
            "delayed": delayed,
            "degraded_notes": degraded_notes,
            "verification_status": ver_status,
        },
        "market_summary": {
            "indices": _compact_indices(indices),
            "breadth": breadth,
            "avg_20d_turnover_yuan": avg_20d,
            "zt_count": zt_pool.get("count"),
            "dt_count": dt_pool.get("count"),
            "zb_count": zb_pool.get("count") if zb_pool.get("ok") else None,
            "zt_codes": list(zt_pool.get("zt_codes") or []),
        },
        "sentiment": sentiment,
        "top_boards": board_eval["drilled_boards"][:10],
        "candidates": _compact_candidates(candidates_scored, limit=15),
        "signals": {
            "buy_signals": list(signals.get("buy_signals") or []),
            "sell_signals": list(signals.get("sell_signals") or []),
            "intraday_triggered": list(signals.get("intraday_triggered") or []),
            "watchlist": _compact_candidates(list(signals.get("watchlist") or []), limit=5),
            "buy_blocked_reasons": list(signals.get("buy_blocked_reasons") or []),
        },
        "etf_panel": etf_panel,
        "top_news": top_news[:6],
        "account_snapshot": display_account,
        "hot_list_hash": hot_list_hash,
    }

    def _persist_all() -> None:
        if dry_run:
            return
        if slot == "close_decision":
            if new_pending_orders or force:
                set_pending_orders(working_state, new_pending_orders, target_trade_date=target_date)
                save_account_state(working_state, account_dir)
            elif save_account:
                save_account_state(working_state, account_dir)
            if div_rows_1430:
                upsert_trades_csv(div_rows_1430, account_dir)
        elif slot == "afterhours":
            save_account_state(working_state, account_dir)
            if trades_today:
                upsert_trades_csv(trades_today, account_dir)
            nav_row = (settlement_result or {}).get("nav_row")
            if nav_row:
                from ashare.account.paper import upsert_nav_csv  # noqa: PLC0415

                upsert_nav_csv(nav_row, account_dir)
        elif save_account:
            save_account_state(working_state, account_dir)

        if write_hot_history and board_eval["history_rows"]:
            upsert_hot_history(hot_history_path, board_eval["history_rows"])

        _write_snapshot(snap_path, snapshot_obj)

    try:
        data_rel = str(data_dir.relative_to(repo_root)).replace("\\", "/")
    except ValueError:
        data_rel = str(data_dir)

    # ==================== CONSISTENCY BRANCHING ====================
    mail_result: dict[str, Any] | None = None
    git_result: dict[str, Any] | None = None
    is_close_with_orders = slot == "close_decision" and len(new_pending_orders) > 0

    if is_close_with_orders:
        # Branch A: close_decision WITH pending orders -> MAIL FIRST, then persist & git push!
        if not no_mail and not dry_run:
            try:
                mail_result = mailer.send_email(subject, body)
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False,
                    "exit_code": EXIT_INFRA_ERROR,
                    "slot": slot,
                    "target_trade_date": target_date,
                    "subject": subject,
                    "error": _redact(f"业务邮件发送失败，挂单未入账: {exc}"),
                }

        _persist_all()

        if git_push and not dry_run:
            try:
                git_result = git_commit_and_push(
                    repo_root=repo_root,
                    data_rel_path=data_rel,
                    commit_msg=f"chore(data): {target_date} {slot}",
                    runner=git_runner,
                    sleep_fn=sleep_fn,
                )
            except Exception as exc:  # noqa: BLE001
                err_msg = _redact(str(exc))
                _send_alert_safe(
                    slot_label,
                    "14:30挂单邮件已送达但挂单未能推送入账",
                    details=f"请及时检查仓库或用 sync_account.yml 人工同步挂单/持仓。\n原因: {err_msg}",
                    no_mail=no_mail,
                    dry_run=dry_run,
                )
                return {
                    "ok": False,
                    "exit_code": EXIT_INFRA_ERROR,
                    "slot": slot,
                    "target_trade_date": target_date,
                    "subject": subject,
                    "mail": mail_result,
                    "error": err_msg,
                }
    else:
        # Branch B: all other slots & close_decision with 0 pending orders -> persist & GIT PUSH FIRST, then mail!
        _persist_all()

        if git_push and not dry_run:
            try:
                git_result = git_commit_and_push(
                    repo_root=repo_root,
                    data_rel_path=data_rel,
                    commit_msg=f"chore(data): {target_date} {slot}",
                    runner=git_runner,
                    sleep_fn=sleep_fn,
                )
            except Exception as exc:  # noqa: BLE001
                err_msg = _redact(str(exc))
                _send_alert_safe(
                    slot_label,
                    "数据推送GitHub失败（已回滚rebase）",
                    details=f"本次未发送常规简报，请检查仓库同步状态。\n原因: {err_msg}",
                    no_mail=no_mail,
                    dry_run=dry_run,
                )
                return {
                    "ok": False,
                    "exit_code": EXIT_INFRA_ERROR,
                    "slot": slot,
                    "target_trade_date": target_date,
                    "subject": subject,
                    "error": err_msg,
                }

        if not no_mail and not dry_run:
            try:
                mail_result = mailer.send_email(subject, body)
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False,
                    "exit_code": EXIT_INFRA_ERROR,
                    "slot": slot,
                    "target_trade_date": target_date,
                    "subject": subject,
                    "git": git_result,
                    "error": _redact(f"常规简报邮件发送失败: {exc}"),
                }

    return {
        "ok": True,
        "exit_code": EXIT_OK,
        "skipped": False,
        "slot": slot,
        "target_trade_date": target_date,
        "dry_run": dry_run,
        "subject": subject,
        "body": body,
        "body_chars": len(body),
        "pending_orders_count": len(new_pending_orders),
        "degraded_notes": degraded_notes,
        "mail": mail_result,
        "git": git_result,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="A 股全自动云端看盘选股调度入口")
    parser.add_argument("--slot", required=True, choices=sorted(VALID_SLOTS), help="运行时段槽位")
    parser.add_argument("--date", default="", help="可选：指定日期 YYYY-MM-DD（默认北京时间今日）")
    parser.add_argument("--dry-run", action="store_true", help="演练模式（不发邮件、不落盘、不推送）")
    parser.add_argument("--git-push", action="store_true", help="落盘后自动 commit、pull --rebase 并 push")
    parser.add_argument("--no-mail", action="store_true", help="跳过发送邮件")
    parser.add_argument("--force", action="store_true", help="绕过同日快照幂等跳过、槽位开关与截止时间守卫")
    parser.add_argument("--capital", type=float, default=None, help="首次自动建账自定义本金（可选）")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR, help="数据目录（默认 data/）")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    result = run_slot(
        args.slot,
        explicit_date=args.date,
        dry_run=args.dry_run,
        git_push=args.git_push,
        no_mail=args.no_mail,
        force=args.force,
        capital=args.capital,
        data_dir=args.data_dir,
    )
    # Print concise, fully redacted summary (never leak secrets)
    summary = {k: v for k, v in result.items() if k != "body"}
    print(_redact(json.dumps(summary, ensure_ascii=False, indent=2)))
    if args.dry_run and result.get("ok") and result.get("body"):
        print("\n--- DRY-RUN EMAIL PREVIEW ---")
        print(f"Subject: {result['subject']}")
        print(result["body"])
    return int(result.get("exit_code", EXIT_DATA_ERROR))


if __name__ == "__main__":
    raise SystemExit(main())
