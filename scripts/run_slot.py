#!/usr/bin/env python3
"""Capital-agnostic 6-slot public market publisher for the open-source GitHub Pages mobile PWA.

Exit codes:
  0 = Normal completion or silent skip (non-trading day / disabled slot / idempotent snapshot exists)
  2 = Fatal data / freshness / calendar error ([异常] card published to site/data/ with zero buy/sell advice)
  3 = Git commit/rebase/push failed after retries
"""

from __future__ import annotations

import argparse
import copy
import json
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

from ashare.account.paper import (  # noqa: E402
    _apply_public_corporate_actions,
    apply_public_t_plus_one_unlock,
    commit_settlement_atomically,
    load_or_init_public_track,
    load_public_track_nav,
    load_public_track_trades,
    recover_interrupted_settlement,
    save_public_track_state,
    select_public_track_orders,
    set_public_pending_orders,
    settle_public_verification_track,
    unlock_public_track_drawdown,
    upsert_public_track_nav,
    upsert_public_track_trades,
)
from ashare.calendar import (  # noqa: E402
    SKIP_NON_TRADING_DAY,
    STALE_DATA,
    VALID_SLOTS,
    CalendarExpiredError,
    TradingCalendar,
    check_slot_schedule_gate,
    resolve_auto_slot,
)
from ashare.config import (  # noqa: E402
    DATA_DIR,
    SITE_DATA_DIR,
    load_account_config,
    load_settings,
    now_beijing,
)
from ashare.engine.boards import evaluate_boards, load_hot_history, select_drilldown_boards, upsert_hot_history  # noqa: E402
from ashare.engine.news_analyzer import analyze_news_batch  # noqa: E402
from ashare.engine.reporting import build_afterhours_next_day_plan, check_verification_status  # noqa: E402
from ashare.engine.screener import (  # noqa: E402
    compute_intraday_microstructure,
    compute_market_regime,
    evaluate_midday_market_gates,
    prepare_public_candidates,
    stage1_filter_candidates,
    stage2_screen_and_rank,
)
from ashare.engine.sentiment import compute_market_sentiment  # noqa: E402
from ashare.engine.versioning import compute_strategy_rule_version  # noqa: E402
from ashare.git_ops import GitPushError, git_commit_and_push  # noqa: E402
from ashare.site_builder import (  # noqa: E402
    collect_tracked_codes,
    publish_news_feed,
    publish_public_track_only,
    publish_slot_error,
    publish_slot_success,
)
from ashare.sources import etf as etf_src  # noqa: E402
from ashare.sources import hot_boards as boards_src  # noqa: E402
from ashare.sources import market as market_src  # noqa: E402
from ashare.sources import risk_news as risk_src  # noqa: E402

EXIT_OK = 0
EXIT_DATA_ERROR = 2
EXIT_INFRA_ERROR = 3


class SlotWindowViolationError(RuntimeError):
    """Raised when a live slot is triggered earlier than its forbid_before_bj window."""

SLOT_LABELS: dict[str, str] = {
    "premarket": "08:30 盘前",
    "auction": "09:26 竞价",
    "midday": "11:35 午间",
    "close_decision": "14:30 尾盘决策",
    "afterhours": "20:30 收盘总结",
    "weekend": "周日要闻",
}

FALLBACK_AUCTION_BELLWETHERS: tuple[str, ...] = ("600519", "601318", "000858")


def _parse_bj_hms(base_dt: datetime, hms: str) -> datetime:
    parts = [int(x) for x in str(hms).strip().split(":")]
    return base_dt.replace(
        hour=parts[0],
        minute=parts[1] if len(parts) > 1 else 0,
        second=parts[2] if len(parts) > 2 else 0,
        microsecond=0,
    )


def _safe_degradable(
    fn: Callable[[], Any],
    fallback: Any,
    label: str,
    degraded_notes: list[str],
) -> Any:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001
        degraded_notes.append(f"{label}暂缺({str(exc)[:48]})")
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
    return {
        code: {
            "code": code,
            "name": q.get("name", code),
            "price": q.get("price", 0.0),
            "prev_close": q.get("prev_close", 0.0),
            "pct_chg": q.get("pct_chg", 0.0),
            "amount_yuan": q.get("amount_yuan", 0.0),
            "trade_date": q.get("trade_date", ""),
            "data_time": q.get("data_time", ""),
        }
        for code, q in indices.items()
    }


def _write_snapshot(snap_path: Path, snapshot_obj: Mapping[str, Any]) -> Path:
    snap_path.parent.mkdir(parents=True, exist_ok=True)
    snap_path.write_text(json.dumps(snapshot_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return snap_path


def _rel_path(path: Path, repo_root: Path) -> str:
    try:
        return str(path.relative_to(repo_root)).replace("\\", "/")
    except ValueError:
        return str(path)


def _drill_boards_bundle(
    rankings: Mapping[str, list[dict[str, Any]]],
    *,
    held_board_codes: list[str],
    degraded_notes: list[str] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    selected, missing_held_bks = select_drilldown_boards(
        rankings,
        held_board_codes=held_board_codes,
        concept_top_n=5,
        industry_top_n=3,
    )
    drilled_constituents: dict[str, list[dict[str, Any]]] = {}
    drilled_klines: dict[str, list[dict[str, Any]]] = {}
    extra_held_quotes: dict[str, dict[str, Any]] = {}
    kline_degraded = False
    const_failed_bks: list[str] = []

    def _safe_board_kline(bk: str) -> list[dict[str, Any]]:
        nonlocal kline_degraded
        if kline_degraded:
            return []
        try:
            return boards_src.fetch_em_board_kline(bk, limit=10)
        except Exception:  # noqa: BLE001
            kline_degraded = True
            return []

    for b in selected:
        bk = str(b["board_code"])
        try:
            drilled_constituents[bk] = boards_src.fetch_em_board_constituents(bk)
        except Exception:  # noqa: BLE001
            const_failed_bks.append(bk)
            continue
        drilled_klines[bk] = _safe_board_kline(bk)

    if selected and not drilled_constituents:
        raise ValueError(f"热门板块成分股全部获取失败: {','.join(const_failed_bks)}")
    if const_failed_bks and degraded_notes is not None:
        degraded_notes.append(f"部分板块成分股拉取跳过: {','.join(const_failed_bks)}")

    for bk in missing_held_bks:
        extra_held_quotes[bk] = boards_src.fetch_em_single_board_quote(bk)
        drilled_constituents[bk] = boards_src.fetch_em_board_constituents(bk)
        drilled_klines[bk] = _safe_board_kline(bk)

    if kline_degraded and degraded_notes is not None:
        degraded_notes.append("板块5日量比K线源暂不可用，量比按实时值或默认1.0倍计")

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


def _compute_live_market_regime(
    indices: Mapping[str, Mapping[str, Any]],
    *,
    target_date: str,
    settings_cfg: Mapping[str, Any],
    degraded_notes: list[str],
) -> dict[str, Any]:
    """Compute causal 4-index MA20 trend regime using live index price + >=19 prior closes."""
    strat = settings_cfg.get("strategy") or {}
    bench_supported = (settings_cfg.get("benchmark") or {}).get("supported") or {}
    regime_indices = list(strat.get("market_regime_indices") or ["000001", "000300", "399006", "000688"])
    attack_min = int(strat.get("market_regime_attack_min_above", 2))
    deep_bear_win = int(strat.get("market_regime_deep_bear_ma_window", 60))
    deep_bear_min = int(strat.get("market_regime_deep_bear_attack_min_above", 3))

    ma_inputs: dict[str, dict[str, Any]] = {}
    failed: list[str] = []
    for idx_code in regime_indices:
        cur_close = float((indices.get(idx_code) or {}).get("price") or 0.0)
        secid = str((bench_supported.get(idx_code) or {}).get("secid") or idx_code)
        if cur_close <= 0:
            failed.append(idx_code)
            continue
        try:
            bars = market_src.fetch_daily_kline(secid, limit=max(75, deep_bear_win + 15), fqt=0, is_index=True)
            prior = [
                float(b["close"])
                for b in bars
                if str(b.get("date", "")) < target_date and float(b.get("close") or 0.0) > 0
            ]
            if len(prior) >= 19:
                ma_inputs[idx_code] = {"prior_closes": prior[-(deep_bear_win - 1) :], "current_close": cur_close}
            else:
                failed.append(idx_code)
        except Exception:  # noqa: BLE001
            failed.append(idx_code)

    if len(ma_inputs) < 3:
        raise ValueError(
            f"{STALE_DATA}: 核心指数20日线历史K线不足({len(ma_inputs)}/{len(regime_indices)}，失败:{','.join(failed)})"
        )
    if failed:
        degraded_notes.append(
            f"核心指数20日线降级({len(ma_inputs)}/{len(regime_indices)}成功，跳过:{','.join(failed)})"
        )
    return compute_market_regime(
        ma_inputs,
        attack_min_above=attack_min,
        deep_bear_ma_window=deep_bear_win,
        deep_bear_attack_min_above=deep_bear_min,
    )


def _load_prior_eod_close_series(
    site_data_dir: Path,
    target_date: str,
    *,
    max_days: int = 20,
) -> dict[str, list[dict[str, Any]]]:
    """Load ascending recent settled close series per code from site/data/history/*.json (0 network calls)."""
    history_dir = site_data_dir / "history"
    if not history_dir.exists():
        return {}
    prior_files = sorted(
        (p for p in history_dir.glob("*.json") if p.stem < target_date and len(p.stem) == 10),
        key=lambda p: p.stem,
    )
    settled_docs: list[tuple[str, dict[str, Any]]] = []
    for fp in prior_files:
        try:
            doc = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        eod = doc.get("eod_settlement")
        if isinstance(eod, dict) and isinstance(eod.get("quotes_by_code"), dict) and eod["quotes_by_code"]:
            settled_docs.append((fp.stem, eod["quotes_by_code"]))

    series: dict[str, list[dict[str, Any]]] = {}
    for td, qmap in settled_docs[-max(max_days, 10) :]:
        for code, q in qmap.items():
            if not isinstance(q, Mapping) or bool(q.get("suspended")):
                continue
            c_val = float(q.get("close") or 0.0)
            if c_val <= 0:
                continue
            series.setdefault(str(code), []).append(
                {
                    "date": td,
                    "close": c_val,
                    "prev_close": float(q.get("prev_close") or 0.0),
                    "corporate_actions": list(q.get("corporate_actions") or []),
                }
            )
    return series


def _compute_local_ma10(
    prior_series: list[Mapping[str, Any]],
    current_close: float,
    *,
    current_prev_close: float = 0.0,
    target_date: str = "",
    cal: TradingCalendar | None = None,
) -> float:
    """Compute forward-adjusted MA10 locally from 9 prior history closes + current close (0 HTTP calls)."""
    if current_close <= 0 or len(prior_series) < 9:
        return 0.0
    prior = prior_series[-9:]
    if cal is not None and target_date:
        try:
            for k in range(1, len(prior)):
                d_prev = str(prior[k - 1].get("date") or "")
                d_cur = str(prior[k].get("date") or "")
                if not d_prev or not d_cur or cal.next_trading_day(d_prev) != d_cur:
                    return 0.0
            last_d = str(prior[-1].get("date") or "")
            if not last_d or cal.next_trading_day(last_d) != target_date:
                return 0.0
        except Exception:  # noqa: BLE001
            return 0.0

    cum_factor = 1.0
    last_c = float(prior[-1].get("close") or 0.0)
    if last_c > 0 and current_prev_close > 0 and abs(last_c - current_prev_close) > 0.005:
        ratio = current_prev_close / last_c
        if 0.05 <= ratio < 1.0:
            cum_factor *= ratio

    adj_closes: list[float] = []
    for k in range(len(prior) - 1, -1, -1):
        c_k = float(prior[k].get("close") or 0.0)
        if c_k <= 0:
            return 0.0
        adj_closes.append(c_k * cum_factor)
        if k > 0:
            prev_c_k = float(prior[k].get("prev_close") or 0.0)
            c_prev = float(prior[k - 1].get("close") or 0.0)
            if c_prev > 0 and prev_c_k > 0 and abs(c_prev - prev_c_k) > 0.005:
                r_k = prev_c_k / c_prev
                if 0.05 <= r_k < 1.0:
                    cum_factor *= r_k

    return market_src.round_half_up((sum(adj_closes) + float(current_close)) / 10.0, 2)


def _compute_kline_ma10_from_fqt1(
    bars: list[Mapping[str, Any]],
    *,
    target_date: str,
    current_close: float,
) -> float:
    """Compute exact forward-adjusted MA10 from fqt=1 daily K-line bars."""
    prior = [float(b["close"]) for b in bars if str(b.get("date", "")) < target_date and float(b.get("close") or 0.0) > 0]
    if len(prior) >= 9 and current_close > 0:
        return market_src.round_half_up((sum(prior[-9:]) + float(current_close)) / 10.0, 2)
    all_c = [float(b["close"]) for b in bars if str(b.get("date", "")) <= target_date and float(b.get("close") or 0.0) > 0]
    if len(all_c) >= 10:
        return market_src.round_half_up(sum(all_c[-10:]) / 10.0, 2)
    return 0.0


def _load_prior_eod_closes(site_data_dir: Path, target_date: str) -> dict[str, float]:
    """Load previous settled trading day's close prices from site/data/history/*.json for ex-div gap detection."""
    history_dir = site_data_dir / "history"
    if not history_dir.exists():
        return {}
    prior_files = sorted(
        (p for p in history_dir.glob("*.json") if p.stem < target_date and len(p.stem) == 10),
        key=lambda p: p.stem,
        reverse=True,
    )
    for fp in prior_files:
        try:
            doc = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        eod = doc.get("eod_settlement")
        if isinstance(eod, dict) and isinstance(eod.get("quotes_by_code"), dict) and eod["quotes_by_code"]:
            out: dict[str, float] = {}
            for code, q in eod["quotes_by_code"].items():
                if isinstance(q, Mapping):
                    c_val = float(q.get("close") or 0.0)
                    if c_val > 0:
                        out[str(code)] = c_val
            if out:
                return out
    return {}


def _fetch_afterhours_settlement_bars(
    required_codes: list[str],
    extra_tracked_codes: list[str],
    *,
    target_date: str,
    st_change_date: str = "2026-07-06",
    prior_close_by_code: Mapping[str, float] | None = None,
    prior_series_by_code: Mapping[str, list[dict[str, Any]]] | None = None,
    cal: TradingCalendar | None = None,
    degraded_notes: list[str] | None = None,
    max_cold_backfill: int = 20,
) -> tuple[dict[str, dict[str, Any] | None], dict[str, dict[str, Any]]]:
    """Fetch unadjusted fqt=0 OHLC + fqt=1 MA10 for required codes (Fatal) and 60-day tracked codes (zero-timeout)."""
    all_codes = sorted(set(required_codes) | set(extra_tracked_codes))
    if not all_codes:
        return {}, {}

    rt_list = market_src.fetch_realtime_quotes(all_codes)
    rt_by_code = {str(q["code"]): q for q in rt_list}
    required_set = set(required_codes)
    backfill_used = 0
    backfill_failed = 0

    bars_by_code: dict[str, dict[str, Any] | None] = {}
    public_quotes_by_code: dict[str, dict[str, Any]] = {}

    for code in all_codes:
        q = rt_by_code.get(code)
        quote_suspended = (q is not None) and (
            bool(q.get("suspended"))
            or (bool(q.get("trade_date")) and str(q["trade_date"]) < target_date)
            or (float(q.get("amount_yuan") or 0.0) <= 0 and float(q.get("volume_lots") or 0.0) <= 0)
        )

        # Required codes (public_track holdings/pending): strict fqt=0 K-line fetch (Fatal on stale/error)
        if code in required_set:
            bars = market_src.fetch_daily_kline(code, limit=5, fqt=0)
            today_bar = next((b for b in bars if str(b.get("date", "")) == target_date), None)
            if today_bar is not None:
                if float(today_bar.get("volume_lots") or 0.0) <= 0 and float(today_bar.get("amount_yuan") or 0.0) <= 0:
                    bars_by_code[code] = None
                    prev_c = float((q or {}).get("prev_close") or today_bar.get("close") or 0.0)
                    public_quotes_by_code[code] = {
                        "open": 0.0,
                        "high": 0.0,
                        "low": 0.0,
                        "close": prev_c,
                        "prev_close": prev_c,
                        "limit_down": 0.0,
                        "limit_up": 0.0,
                        "suspended": True,
                        "corporate_actions": [],
                    }
                    continue
                bar_copy = dict(today_bar)
                if q is not None and str(q.get("trade_date", "")) == target_date and float(q.get("prev_close") or 0.0) > 0:
                    bar_copy["prev_close"] = float(q["prev_close"])
                else:
                    prior = [b for b in bars if str(b.get("date", "")) < target_date]
                    if prior:
                        bar_copy["prev_close"] = float(prior[-1]["close"])
                fqt1_bars = market_src.fetch_daily_kline(code, limit=15, fqt=1)
                ma10_val = _compute_kline_ma10_from_fqt1(
                    fqt1_bars, target_date=target_date, current_close=float(bar_copy["close"])
                )
                if ma10_val <= 0:
                    raise ValueError(f"{STALE_DATA}: 公开持仓 {code} 前复权MA10样本不足或过期")
                bar_copy["ma10"] = ma10_val
                bars_by_code[code] = bar_copy
                prev_c = float(bar_copy.get("prev_close") or bar_copy["open"])
                ld, lu = market_src.calc_limit_prices(prev_c, code, is_st=False, trade_date=target_date, st_change_date=st_change_date)
                corps: list[dict[str, Any]] = []
                prior = [b for b in bars if str(b.get("date", "")) < target_date]
                if prior and abs(prev_c - float(prior[-1]["close"])) > 0.005:
                    try:
                        corps = [
                            ev
                            for ev in risk_src.fetch_share_bonus_events(code, limit=3)
                            if str(ev.get("ex_dividend_date", "")) == target_date
                        ]
                    except Exception:  # noqa: BLE001
                        corps = []
                public_quotes_by_code[code] = {
                    "open": float(bar_copy["open"]),
                    "high": float(bar_copy["high"]),
                    "low": float(bar_copy["low"]),
                    "close": float(bar_copy["close"]),
                    "prev_close": prev_c,
                    "ma10": ma10_val,
                    "limit_down": ld,
                    "limit_up": lu,
                    "suspended": False,
                    "corporate_actions": corps,
                }
            else:
                if q is not None and quote_suspended:
                    bars_by_code[code] = None
                    prev_c = float(q.get("prev_close") or q.get("price") or 0.0)
                    public_quotes_by_code[code] = {
                        "open": 0.0,
                        "high": 0.0,
                        "low": 0.0,
                        "close": prev_c,
                        "prev_close": prev_c,
                        "limit_down": 0.0,
                        "limit_up": 0.0,
                        "suspended": True,
                        "corporate_actions": [],
                    }
                elif q is not None and str(q.get("trade_date", "")) == target_date and not quote_suspended:
                    raise ValueError(f"{STALE_DATA}: 公开持仓/挂单 {code} 日线未更新至 {target_date}")
                else:
                    raise ValueError(f"{STALE_DATA}: 公开持仓/挂单 {code} 缺少 {target_date} 行情与日线")
        else:
            # Extra 15-day tracked symbols for browser local ledger auto-settlement (uses batch realtime OHLC)
            if q is None:
                continue
            prev_c = float(q.get("prev_close") or q.get("price") or 0.0)
            if quote_suspended:
                public_quotes_by_code[code] = {
                    "open": 0.0,
                    "high": 0.0,
                    "low": 0.0,
                    "close": prev_c,
                    "prev_close": prev_c,
                    "limit_down": 0.0,
                    "limit_up": 0.0,
                    "suspended": True,
                    "corporate_actions": [],
                }
            elif str(q.get("trade_date", "")) == target_date and float(q.get("price") or 0.0) > 0:
                ld, lu = market_src.calc_limit_prices(prev_c, code, is_st=False, trade_date=target_date, st_change_date=st_change_date)
                corps: list[dict[str, Any]] = []
                prior_c = float((prior_close_by_code or {}).get(code) or 0.0)
                if prior_c > 0 and prev_c > 0 and abs(prev_c - prior_c) > 0.005:
                    try:
                        corps = [
                            ev
                            for ev in risk_src.fetch_share_bonus_events(code, limit=3)
                            if str(ev.get("ex_dividend_date", "")) == target_date
                        ]
                    except Exception:  # noqa: BLE001
                        corps = []
                close_px = float(q["price"])
                ma10_ex = _compute_local_ma10(
                    (prior_series_by_code or {}).get(code, []),
                    close_px,
                    current_prev_close=prev_c,
                    target_date=target_date,
                    cal=cal,
                )
                if ma10_ex <= 0 and backfill_used < max_cold_backfill:
                    backfill_used += 1
                    try:
                        bf_bars = market_src.fetch_daily_kline(code, limit=15, fqt=1)
                        ma10_ex = _compute_kline_ma10_from_fqt1(bf_bars, target_date=target_date, current_close=close_px)
                    except Exception:  # noqa: BLE001
                        backfill_failed += 1
                        ma10_ex = 0.0
                public_quotes_by_code[code] = {
                    "open": float(q.get("open") or close_px),
                    "high": float(q.get("high") or close_px),
                    "low": float(q.get("low") or close_px),
                    "close": close_px,
                    "prev_close": prev_c,
                    "ma10": ma10_ex,
                    "limit_down": ld,
                    "limit_up": lu,
                    "suspended": False,
                    "corporate_actions": corps,
                }

    if backfill_failed > 0 and degraded_notes is not None:
        degraded_notes.append(f"盘后冷启动MA10补拉部分降级({backfill_failed}只)")
    return bars_by_code, public_quotes_by_code


def _compact_boards_map(board_lookup: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        bk: {
            "board_name": str(b.get("board_name") or bk),
            "stage": str(b.get("stage") or ""),
            "in_top20": bool(b.get("in_top20", True)),
            "excess_pct": float(b.get("excess_pct") or 0.0),
        }
        for bk, b in board_lookup.items()
    }


def unlock_public_track_cli(
    *,
    reason: str,
    dry_run: bool = False,
    git_push: bool = False,
    data_dir: Path = DATA_DIR,
    site_data_dir: Path = SITE_DATA_DIR,
    repo_root: Path = REPO_ROOT,
    now_fn: Callable[[], datetime] = now_beijing,
    sleep_fn: Callable[[float], None] = time.sleep,
    git_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Maintainer-only unlock for public_track 15% drawdown pause + republish public_track.json."""
    settings = load_settings()
    track_dir = data_dir / "public_track"
    as_of_date = now_fn().strftime("%Y-%m-%d")

    try:
        state, _ = load_or_init_public_track(track_dir, as_of_date=as_of_date)
        audit = unlock_public_track_drawdown(
            state,
            reason=reason,
            as_of_date=as_of_date,
            track_dir=None if dry_run else track_dir,
        )
        if not dry_run:
            publish_public_track_only(
                site_data_dir=site_data_dir,
                public_track_state=state,
                public_track_nav_rows=load_public_track_nav(track_dir),
                public_track_trades=load_public_track_trades(track_dir),
                settings_cfg=settings,
            )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "exit_code": EXIT_DATA_ERROR, "error": str(exc)}

    git_res = None
    if git_push and not dry_run:
        try:
            git_res = git_commit_and_push(
                repo_root=repo_root,
                paths_to_add=[_rel_path(data_dir, repo_root), _rel_path(site_data_dir, repo_root)],
                commit_msg=f"chore(public-track): unlock drawdown {as_of_date}",
                runner=git_runner,
                sleep_fn=sleep_fn,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "exit_code": EXIT_INFRA_ERROR, "error": str(exc)}

    return {
        "ok": True,
        "exit_code": EXIT_OK,
        "action": "unlock_public_track",
        "as_of_date": as_of_date,
        "audit_trade_id": audit["trade_id"],
        "peak_unit_nav": state["peak_unit_nav"],
        "git": git_res,
    }


def _extract_lhb_highlights(lhb_by_code: Mapping[str, Mapping[str, Any]], *, max_buy: int = 3, max_sell: int = 2) -> list[dict[str, Any]]:
    """Select Main Board (60/00) Dragon-Tiger List top net-buy and net-sell highlights."""
    mb_rows: list[dict[str, Any]] = []
    for code, rec in (lhb_by_code or {}).items():
        c = str(rec.get("code") or code).strip()[-6:]
        if not market_src.is_main_board_stock(c):
            continue
        net_yi = round(float(rec.get("net_buy_yi") or 0.0), 2)
        mb_rows.append(
            {
                "code": c,
                "name": str(rec.get("name") or c).strip(),
                "net_buy_yi": net_yi,
                "days_on_list": int(rec.get("days_on_list") or 1),
                "latest_date": str(rec.get("latest_date") or ""),
                "latest_reason": str(rec.get("latest_reason") or "").strip()[:36],
            }
        )
    buys = sorted([r for r in mb_rows if r["net_buy_yi"] > 0], key=lambda x: -x["net_buy_yi"])[:max_buy]
    sells = sorted([r for r in mb_rows if r["net_buy_yi"] < 0], key=lambda x: x["net_buy_yi"])[:max_sell]
    return buys + sells


def _compact_margin_info(margin: Mapping[str, Any] | None) -> dict[str, Any]:
    if not margin or not margin.get("ok"):
        return {"ok": False}
    rz_5d = margin.get("rz_5d_pct")
    return {
        "ok": True,
        "trade_date": str(margin.get("trade_date") or ""),
        "rzye_yi": round(float(margin.get("rzye_yi") or 0.0), 2),
        "rz_5d_pct": round(float(rz_5d) * 100.0, 2) if rz_5d is not None else None,
    }


def run_news_refresh(
    *,
    dry_run: bool = False,
    git_push: bool = False,
    trading_day_only: bool = False,
    site_data_dir: Path = SITE_DATA_DIR,
    repo_root: Path = REPO_ROOT,
    calendar_path: Path | None = None,
    now_fn: Callable[[], datetime] = now_beijing,
    sleep_fn: Callable[[float], None] = time.sleep,
    git_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Refresh only site/data/news_feed.json & manifest.news_updated_at_bj (preserves latest market card)."""
    now_dt = now_fn()
    run_time_bj = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    if trading_day_only:
        try:
            cal = TradingCalendar.load(calendar_path) if calendar_path is not None else TradingCalendar.load()
            today_str = now_dt.strftime("%Y-%m-%d")
            if not cal.is_trading_day(today_str):
                return {
                    "ok": True,
                    "exit_code": EXIT_OK,
                    "skipped": True,
                    "action": "news_refresh",
                    "reason": f"{SKIP_NON_TRADING_DAY}: {today_str} 非交易日，跳过盘中快讯刷新",
                }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "exit_code": EXIT_DATA_ERROR,
                "action": "news_refresh",
                "error": f"{type(exc).__name__}: {exc}",
            }

    try:
        news_res = risk_src.fetch_fast_news(limit=50)
        raw_items = list(news_res.get("items") or [])
        if not raw_items:
            raise ValueError("快讯接口返回空列表")
        bundle = analyze_news_batch(raw_items, now_bj=now_dt, max_items=10)
        source_name = str(news_res.get("source") or "eastmoney")
    except Exception as exc:  # noqa: BLE001
        err_text = f"{type(exc).__name__}: {exc}"
        if not dry_run:
            publish_news_feed(
                site_data_dir=site_data_dir,
                news_bundle={"items": [], "summary": {}},
                updated_at_bj=run_time_bj,
                source="none",
                status="error",
                error=err_text,
            )
            if git_push:
                try:
                    git_commit_and_push(
                        repo_root=repo_root,
                        paths_to_add=[_rel_path(site_data_dir, repo_root)],
                        commit_msg=f"chore(news): {now_dt.strftime('%Y-%m-%d %H:%M')} news fetch error",
                        runner=git_runner,
                        sleep_fn=sleep_fn,
                    )
                except Exception as git_exc:  # noqa: BLE001
                    return {
                        "ok": False,
                        "exit_code": EXIT_INFRA_ERROR,
                        "action": "news_refresh",
                        "error": f"{err_text} | git_push_failed: {git_exc}",
                    }
        return {
            "ok": False,
            "exit_code": EXIT_DATA_ERROR,
            "action": "news_refresh",
            "error": err_text,
        }

    if not dry_run:
        publish_news_feed(
            site_data_dir=site_data_dir,
            news_bundle=bundle,
            updated_at_bj=run_time_bj,
            source=source_name,
            status="ok",
        )

    git_result: dict[str, Any] | None = None
    if git_push and not dry_run:
        try:
            git_result = git_commit_and_push(
                repo_root=repo_root,
                paths_to_add=[_rel_path(site_data_dir, repo_root)],
                commit_msg=f"chore(news): {now_dt.strftime('%Y-%m-%d %H:%M')} quant news refresh",
                runner=git_runner,
                sleep_fn=sleep_fn,
            )
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "exit_code": EXIT_INFRA_ERROR,
                "action": "news_refresh",
                "error": str(exc),
            }

    return {
        "ok": True,
        "exit_code": EXIT_OK,
        "skipped": False,
        "action": "news_refresh",
        "updated_at_bj": run_time_bj,
        "source": source_name,
        "items_count": len(bundle["items"]),
        "overall_score": bundle["summary"].get("overall_score", 0),
        "overall_label": bundle["summary"].get("overall_label", ""),
        "git": git_result,
    }


def run_slot(
    slot: str,
    *,
    explicit_date: str = "",
    dry_run: bool = False,
    git_push: bool = False,
    force: bool = False,
    refresh_news_on_holiday: bool = False,
    data_dir: Path = DATA_DIR,
    site_data_dir: Path = SITE_DATA_DIR,
    repo_root: Path = REPO_ROOT,
    calendar_path: Path | None = None,
    now_fn: Callable[[], datetime] = now_beijing,
    sleep_fn: Callable[[float], None] = time.sleep,
    git_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Execute one capital-agnostic scheduled slot and publish public site/data JSON feeds."""
    if slot not in VALID_SLOTS:
        return {"ok": False, "exit_code": EXIT_DATA_ERROR, "slot": slot, "error": f"非法槽位: {slot}"}

    slot_label = SLOT_LABELS[slot]
    settings = load_settings()
    slot_cfg = (settings.get("slots") or {}).get(slot) or {}
    val_cfg = settings.get("validation") or {}
    site_cfg = settings.get("site") or {}

    if not slot_cfg.get("enabled", True) and not force:
        return {"ok": True, "exit_code": EXIT_OK, "skipped": True, "reason": f"SLOT_DISABLED: {slot}", "slot": slot}

    snapshots_dir = data_dir / "snapshots"
    hot_history_path = data_dir / "hot_history.csv"
    track_dir = data_dir / "public_track"
    degraded_notes: list[str] = []

    now_dt = now_fn()
    last_now_dt = now_dt

    def _read_clock() -> datetime:
        nonlocal last_now_dt
        try:
            last_now_dt = now_fn()
        except StopIteration:
            pass
        return last_now_dt

    target_date = explicit_date.strip()[:10] if explicit_date else now_dt.strftime("%Y-%m-%d")
    ver_info = compute_strategy_rule_version(settings, load_account_config())
    cur_rule_ver = str(ver_info["strategy_rule_version"])
    ver_status = check_verification_status(
        snapshots_dir,
        target_date,
        min_verified_days=int(val_cfg.get("min_verified_days", 180)),
        min_verified_trading_snapshots=int(val_cfg.get("min_verified_trading_snapshots", 120)),
        unverified_tag=str(val_cfg.get("unverified_tag", "【未验证】")),
        current_strategy_rule_version=cur_rule_ver,
    )
    renewal_warn = ""

    try:
        account_cfg = load_account_config()
        cal = TradingCalendar.load(calendar_path) if calendar_path is not None else TradingCalendar.load()

        if explicit_date:
            d_obj = datetime.strptime(target_date, "%Y-%m-%d")
            gate_dt = now_dt.replace(year=d_obj.year, month=d_obj.month, day=d_obj.day)
        else:
            gate_dt = now_dt

        should_run, target_date, gate_reason = check_slot_schedule_gate(slot, cal, gate_dt)
        if not should_run:
            if refresh_news_on_holiday:
                nr = run_news_refresh(
                    dry_run=dry_run,
                    git_push=git_push,
                    trading_day_only=False,
                    site_data_dir=site_data_dir,
                    repo_root=repo_root,
                    calendar_path=calendar_path,
                    now_fn=now_fn,
                    sleep_fn=sleep_fn,
                    git_runner=git_runner,
                )
                return {
                    "ok": bool(nr.get("ok")),
                    "exit_code": int(nr.get("exit_code", EXIT_OK)),
                    "skipped": True,
                    "news_refreshed": bool(nr.get("ok")),
                    "reason": gate_reason,
                    "slot": slot,
                    "code_tag": SKIP_NON_TRADING_DAY,
                    "news_result": nr,
                }
            return {
                "ok": True,
                "exit_code": EXIT_OK,
                "skipped": True,
                "reason": gate_reason,
                "slot": slot,
                "code_tag": SKIP_NON_TRADING_DAY,
            }

        snap_path = snapshots_dir / target_date / f"{slot}.json"
        if snap_path.exists() and not force:
            return {
                "ok": True,
                "exit_code": EXIT_OK,
                "skipped": True,
                "reason": f"IDEMPOTENT_SKIP: 当日快照 {snap_path.name} 已存在",
                "slot": slot,
                "target_trade_date": target_date,
            }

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
                raise SlotWindowViolationError(
                    f"{slot} 禁止在 {forbid_before} 之前拉取数据（当前 {now_dt.strftime('%H:%M:%S')}），如需强制运行请传 --force"
                )

        delay_after = slot_cfg.get("delay_after_bj")
        delayed = bool(delay_after and (not explicit_date) and now_dt.strftime("%H:%M:%S") > str(delay_after))
        run_start_time_bj = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        pre_fetch_time_bj = now_dt.strftime("%H:%M:%S")

        ver_status = check_verification_status(
            snapshots_dir,
            target_date,
            min_verified_days=int(val_cfg.get("min_verified_days", 180)),
            min_verified_trading_snapshots=int(val_cfg.get("min_verified_trading_snapshots", 120)),
            unverified_tag=str(val_cfg.get("unverified_tag", "【未验证】")),
            current_strategy_rule_version=cur_rule_ver,
        )
        if cal.needs_renewal_warning(target_date, threshold_days=30):
            renewal_warn = f"交易日历仅剩{cal.days_until_expiry(target_date)}天到期（截至{cal.max_day}），请及时更新data/calendar.json"

        if not dry_run:
            recover_interrupted_settlement(track_dir)
        pt_state, pt_created = load_or_init_public_track(track_dir, as_of_date=target_date)
        working_pt = copy.deepcopy(pt_state)
        if slot != "weekend":
            apply_public_t_plus_one_unlock(working_pt, target_date)

        bench_cfg = settings.get("benchmark") or {}
        default_bench = str(bench_cfg.get("default") or "000001")
        st_change_date = str((account_cfg.get("rules") or {}).get("st_limit_change_date") or "2026-07-06")
        tracked_lookback = int(site_cfg.get("tracked_quotes_lookback_days", 60))

        prev_snap = _load_previous_snapshot(snapshots_dir, cal, target_date)
        prev_zt_codes = list((prev_snap.get("market_summary") or {}).get("zt_codes") or [])
        prev_hot_list_hash = str(prev_snap.get("hot_list_hash") or "")

        indices: dict[str, dict[str, Any]] = {}
        market_regime: dict[str, Any] = {}
        breadth: dict[str, Any] = {}
        avg_20d = 0.0
        zt_pool: dict[str, Any] = {}
        dt_pool: dict[str, Any] = {}
        zb_pool: dict[str, Any] = {}
        sentiment: dict[str, Any] = {}
        board_eval: dict[str, Any] = {"history_rows": [], "drilled_boards": [], "attack_boards": [], "retreat_boards": [], "board_lookup": {}}
        public_candidates: list[dict[str, Any]] = []
        decision_gates: dict[str, Any] = {}
        etf_panel: dict[str, Any] = {"ok": False, "items": []}
        top_news: list[dict[str, Any]] = []
        news_feed_items: list[dict[str, Any]] = []
        news_summary: dict[str, Any] = {}
        news_source = "eastmoney"
        news_ok: bool | None = None
        news_error = ""
        lhb_highlights: list[dict[str, Any]] = []
        margin_info: dict[str, Any] = {}
        next_day_plan: dict[str, Any] = {}
        auction_leaders: list[dict[str, Any]] = []
        hot_list_hash = ""
        pt_trades_today: list[dict[str, Any]] = []
        pt_div_rows_1430: list[dict[str, Any]] = []
        pt_settlement: dict[str, Any] | None = None
        pt_new_pending: list[dict[str, Any]] = []
        tracked_quotes_payload: dict[str, Any] | None = None
        eod_settlement_payload: dict[str, Any] | None = None
        minute_bars_by_code: dict[str, dict[str, Any]] = {}
        write_hot_history = False
        save_pt = pt_created
        data_time = now_dt.strftime("%Y-%m-%d %H:%M:%S")

        # ==================== SLOT DISPATCH ====================
        if slot == "premarket":
            news_res = risk_src.fetch_fast_news(limit=50)
            raw_news = list(news_res.get("items") or [])
            if not raw_news:
                raise ValueError("快讯接口返回空列表")
            news_source = str(news_res.get("source") or "eastmoney")
            news_bundle = analyze_news_batch(raw_news, now_bj=now_dt, max_items=10)
            news_feed_items = list(news_bundle["items"])
            top_news = news_feed_items[:6]
            news_summary = dict(news_bundle["summary"])
            news_ok = True
            indices = market_src.fetch_benchmark_indices(expected_trade_date=target_date, allow_previous_trading_day=True, cal=cal)
            data_time = max((q.get("data_time", "") for q in indices.values()), default=data_time) or data_time
            margin_res = _safe_degradable(risk_src.fetch_margin_balance, {"ok": False}, "两融数据", degraded_notes)
            margin_info = _compact_margin_info(margin_res)
            lhb_prev = _safe_degradable(lambda: risk_src.fetch_lhb_recent(as_of_date=cal.prev_trading_day(target_date)), {}, "前日龙虎榜", degraded_notes)
            lhb_highlights = _extract_lhb_highlights(lhb_prev)

        elif slot == "auction":
            indices = market_src.fetch_benchmark_indices(expected_trade_date=target_date, cal=cal)
            ths_stocks = _safe_degradable(boards_src.fetch_ths_hot_stocks, {"ok": False, "items": [], "hot_list_hash": ""}, "同花顺热股", degraded_notes)
            hot_list_hash = str(ths_stocks.get("hot_list_hash") or "")
            held_codes = [str(p["code"]) for p in working_pt.get("positions") or []]
            hot_mb_codes = [str(it["code"]) for it in (ths_stocks.get("items") or [])[:20] if market_src.is_main_board_stock(str(it.get("code", "")))]
            prev_zt_mb = [c for c in prev_zt_codes[:15] if market_src.is_main_board_stock(c)]
            query_codes = list(dict.fromkeys(held_codes + hot_mb_codes[:12] + prev_zt_mb[:8])) or list(FALLBACK_AUCTION_BELLWETHERS)
            auction_quotes = market_src.fetch_realtime_quotes(query_codes, expected_trade_date=target_date, cal=cal)
            auction_leaders = sorted(
                [q for q in auction_quotes if not q.get("suspended") and market_src.is_main_board_stock(str(q.get("code", "")))],
                key=lambda q: (-float(q.get("bid1_amount_yuan") or 0.0), -float(q.get("pct_chg") or 0.0)),
            )[:8]
            data_time = max([q.get("data_time", "") for q in indices.values()] + [q.get("data_time", "") for q in auction_quotes], default=data_time) or data_time
            news_res = _safe_degradable(lambda: risk_src.fetch_fast_news(limit=30), {"ok": False, "items": []}, "快讯", degraded_notes)
            raw_news = list((news_res or {}).get("items") or [])
            if (news_res or {}).get("ok") is not False and raw_news:
                news_source = str((news_res or {}).get("source") or "eastmoney")
                news_bundle = analyze_news_batch(raw_news, now_bj=now_dt, max_items=10)
                news_feed_items = list(news_bundle["items"])
                top_news = news_feed_items[:6]
                news_summary = dict(news_bundle["summary"])
                news_ok = True
            else:
                news_ok = False
                news_error = "本时段快讯拉取降级或返回为空"

        elif slot in ("midday", "close_decision"):
            indices = market_src.fetch_benchmark_indices(expected_trade_date=target_date, cal=cal)
            market_regime = _compute_live_market_regime(
                indices,
                target_date=target_date,
                settings_cfg=settings,
                degraded_notes=degraded_notes,
            )
            breadth = market_src.fetch_sh_sz_breadth(expected_trade_date=target_date, cal=cal)
            avg_20d = market_src.fetch_sh_sz_20d_avg_turnover(target_date)
            zt_pool = market_src.fetch_limit_up_pool(target_date)
            dt_pool = market_src.fetch_limit_down_pool(target_date, cal=cal)
            rankings = boards_src.fetch_em_board_rankings(concept_top_n=20, industry_top_n=20)

            held_board_codes = [str(p.get("board_code") or "").strip() for p in working_pt.get("positions") or [] if str(p.get("board_code") or "").strip()]
            drilled_constituents, drilled_klines, extra_held_quotes = _drill_boards_bundle(
                rankings, held_board_codes=held_board_codes, degraded_notes=degraded_notes
            )

            live_position_quotes: dict[str, dict[str, Any]] = {}
            pt_pos_ma10: dict[str, float] = {}
            pt_pos_codes = [str(p["code"]) for p in working_pt.get("positions") or []]
            if pt_pos_codes:
                for q in market_src.fetch_realtime_quotes(pt_pos_codes):
                    qc = str(q["code"])
                    q_copy = dict(q)
                    if q_copy.get("trade_date") and str(q_copy["trade_date"]) < target_date:
                        q_copy["suspended"] = True
                    if not q_copy.get("suspended"):
                        # Fatal check for public_track holdings MA10 (0~2 stocks)
                        pt_fqt1 = market_src.fetch_daily_kline(qc, limit=15, fqt=1)
                        ma10_v = _compute_kline_ma10_from_fqt1(
                            pt_fqt1, target_date=target_date, current_close=float(q_copy.get("price") or 0.0)
                        )
                        if ma10_v <= 0:
                            raise ValueError(f"{STALE_DATA}: 公开持仓 {qc} 前复权MA10样本不足或过期")
                        q_copy["ma10"] = ma10_v
                        pt_pos_ma10[qc] = ma10_v
                    live_position_quotes[qc] = q_copy

            zb_pool = _safe_degradable(lambda: market_src.fetch_broken_limit_pool(target_date), {"ok": False, "count": None, "zb_codes": []}, "炸板池", degraded_notes)
            yzt_perf = _safe_degradable(lambda: market_src.fetch_yesterday_zt_performance(target_date, prev_zt_codes=prev_zt_codes or None), {"ok": False, "prev_zt_cnt": None, "prev_zt_avg_pct": None}, "昨涨溢价", degraded_notes)
            ths_board_items, hot_list_hash = _fetch_ths_boards_with_cache_guard(prev_hot_list_hash, degraded_notes)
            margin = _safe_degradable(risk_src.fetch_margin_balance, {"ok": False, "rz_5d_pct": None}, "两融", degraded_notes)
            margin_info = _compact_margin_info(margin)
            lhb_by_code = _safe_degradable(lambda: risk_src.fetch_lhb_recent(as_of_date=target_date), {}, "龙虎榜", degraded_notes)
            lhb_highlights = _extract_lhb_highlights(lhb_by_code)
            news_res = _safe_degradable(lambda: risk_src.fetch_fast_news(limit=50), {"ok": False, "items": []}, "快讯", degraded_notes)
            raw_news = list((news_res or {}).get("items") or [])
            if (news_res or {}).get("ok") is not False and raw_news:
                news_source = str((news_res or {}).get("source") or "eastmoney")
                news_bundle = analyze_news_batch(raw_news, now_bj=now_dt, max_items=10)
                news_feed_items = list(news_bundle["items"])
                top_news = news_feed_items[:6]
                news_summary = dict(news_bundle["summary"])
                news_ok = True
            else:
                news_ok = False
                news_error = "本时段快讯拉取降级或返回为空"

            data_time = breadth.get("data_time") or (indices.get(default_bench) or {}).get("data_time") or now_dt.strftime("%Y-%m-%d %H:%M:%S")
            zt_items = list(zt_pool.get("items") or [])
            sentiment = compute_market_sentiment(
                slot=slot,
                up_count=int(breadth["up_count"]),
                down_count=int(breadth["down_count"]),
                flat_count=int(breadth["flat_count"]),
                zt_count=int(zt_pool["count"]),
                dt_count=int(dt_pool["count"]),
                zb_count=int(zb_pool["count"]) if zb_pool.get("ok") else None,
                zb_available=bool(zb_pool.get("ok")),
                max_lbc=max((int(it.get("lbc", 1)) for it in zt_items), default=0),
                lb2_plus_count=sum(1 for it in zt_items if int(it.get("lbc", 1)) >= 2),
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

            # Capital-agnostic Stage 1 & Stage 2 screening -> Top 15 public candidates
            filters_cfg = settings.get("filters") or {}
            strategy_cfg = settings.get("strategy") or {}
            s1_cands = stage1_filter_candidates(
                attack_boards=board_eval["attack_boards"],
                constituents_by_board=drilled_constituents,
                total_equity=None,
                account_cfg=account_cfg,
                filters_cfg=filters_cfg,
                quote_time_bj=data_time,
                is_closed=False,
                top_n=20,
            )
            klines_by_code: dict[str, list[dict[str, Any]]] = {}
            kline_failed: list[str] = []
            for cand in s1_cands:
                c_code = str(cand["code"])
                try:
                    klines_by_code[c_code] = market_src.fetch_daily_kline(c_code, limit=65, fqt=1)
                except Exception:  # noqa: BLE001
                    kline_failed.append(c_code)

            risk_targets = sorted({str(c["code"]) for c in s1_cands} | set(pt_pos_codes))
            risk_out = risk_src.screen_stocks_risk(
                risk_targets,
                as_of_date=target_date,
                ann_lookback_days=int(filters_cfg.get("risk_lookback_days", 30)),
                unlock_lookahead_days=int(filters_cfg.get("unlock_lookahead_days", 30)),
                unlock_min_free_ratio=float(filters_cfg.get("unlock_min_free_ratio", 0.02)),
                preloss_lookback_days=int(filters_cfg.get("preloss_lookback_days", 180)),
            )
            rt_quotes_by_code: dict[str, dict[str, Any]] = {}
            if slot == "midday" and s1_cands:
                s1_codes = [str(c["code"]) for c in s1_cands]
                rt_list = _safe_degradable(
                    lambda: market_src.fetch_realtime_quotes(s1_codes),
                    [],
                    "午盘候选实时微结构",
                    degraded_notes,
                )
                for rq in rt_list or []:
                    rt_quotes_by_code[str(rq["code"])] = dict(rq)

            s2_out = stage2_screen_and_rank(
                stage1_candidates=s1_cands,
                klines_by_code=klines_by_code,
                kline_failed_codes=kline_failed,
                risk_results=risk_out["results"],
                lhb_by_code=lhb_by_code,
                target_trade_date=target_date,
                filters_cfg=filters_cfg,
                cal=cal,
                max_picks=15,
                slot=slot,
                realtime_quotes_by_code=rt_quotes_by_code if slot == "midday" else None,
            )
            public_candidates = prepare_public_candidates(
                scored_candidates=s2_out["all_scored"],
                strategy_cfg=strategy_cfg,
                target_trade_date=target_date,
                limit=15,
                slot=slot,
            )

            # Corporate actions on public_track + post-fetch SECOND deadline check (both midday and close_decision)
            if pt_pos_codes:
                pos_prev_closes = {
                    c: float(q["prev_close"])
                    for c, q in live_position_quotes.items()
                    if not q.get("suspended") and str(q.get("trade_date", "")) == target_date and float(q.get("prev_close") or 0.0) > 0
                }
                pt_div_rows_1430 = _apply_public_corporate_actions(
                    working_pt,
                    target_trade_date=target_date,
                    position_prev_closes=pos_prev_closes,
                    dividend_fetcher=risk_src.fetch_share_bonus_events,
                    existing_trades=load_public_track_trades(track_dir),
                )
                if pt_div_rows_1430:
                    save_pt = True

            post_fetch_time_bj = _read_clock().strftime("%H:%M:%S")
            effective_time_bj = max(pre_fetch_time_bj, post_fetch_time_bj)
            pt_sel = select_public_track_orders(
                state=working_pt,
                target_trade_date=target_date,
                now_time_bj=effective_time_bj,
                sentiment=sentiment,
                public_candidates=public_candidates,
                board_lookup=board_eval["board_lookup"],
                live_position_quotes=live_position_quotes,
                account_cfg=account_cfg,
                settings_cfg=settings,
                market_regime=market_regime,
                force=force,
                slot=slot,
            )
            pt_new_pending = list(pt_sel["sell_signals"]) + list(pt_sel["buy_signals"])
            regime_ok = market_regime.get("regime") == "attack"
            regime_block_msg = (
                "四大指数全线跌破20日线，退潮空头期空仓观望"
                if market_regime.get("regime") == "bear"
                else "仅1/4核心指数站上20日线，偏弱观望不开新仓"
            )

            if slot == "midday":
                mg = evaluate_midday_market_gates(sentiment, strategy_cfg)
                blocked_public: list[str] = []
                if pt_sel["buy_cutoff_hit"]:
                    m_cut = str(((settings.get("slots") or {}).get("midday") or {}).get("buy_cutoff_bj") or "12:55:00")
                    blocked_public.append(f"已超过午盘买入截止线({m_cut})")
                if not regime_ok:
                    blocked_public.append(regime_block_msg)
                blocked_public.extend(mg["blocked_reasons"])
                decision_gates = {
                    "market_ok": bool(mg["market_ok"] and regime_ok),
                    "regime_ok": regime_ok,
                    "market_regime": market_regime,
                    "sentiment_ok": bool(mg["sentiment_ok"]),
                    "zb_rate_ok": bool(mg["zb_rate_ok"]),
                    "vol_ratio_ok": bool(mg["vol_ratio_ok"]),
                    "buy_cutoff_hit": bool(pt_sel["buy_cutoff_hit"]),
                    "sell_cutoff_hit": bool(pt_sel["sell_cutoff_hit"]),
                    "blocked_reasons": blocked_public,
                }
            else:
                sent_min = float(strategy_cfg.get("sentiment_buy_min", 45))
                sent_max = float(strategy_cfg.get("sentiment_buy_max", 82))
                sent_score = sentiment.get("score")
                sentiment_ok = sent_score is not None and (sent_min <= float(sent_score) <= sent_max)
                blocked_public = []
                if pt_sel["buy_cutoff_hit"]:
                    blocked_public.append("已超过尾盘买入截止线(14:45:00)")
                if not regime_ok:
                    blocked_public.append(regime_block_msg)
                if not sentiment_ok:
                    blocked_public.append(f"大盘情绪{sent_score}不在开仓区间[{sent_min:.0f}, {sent_max:.0f}]")
                decision_gates = {
                    "market_ok": bool(sentiment_ok and regime_ok),
                    "regime_ok": regime_ok,
                    "market_regime": market_regime,
                    "sentiment_ok": sentiment_ok,
                    "buy_cutoff_hit": bool(pt_sel["buy_cutoff_hit"]),
                    "sell_cutoff_hit": bool(pt_sel["sell_cutoff_hit"]),
                    "blocked_reasons": blocked_public,
                }
                write_hot_history = True

            # Build live intraday tracked_quotes.json (both midday & close_decision) with zero-timeout local MA10
            tracked_codes_live = sorted(
                set(collect_tracked_codes(snapshots_dir, working_pt, target_date=target_date, cal=cal, lookback_trading_days=tracked_lookback))
                | {str(c["code"]) for c in public_candidates}
            )
            cand_ma10_map = {str(c["code"]): float(c.get("ma10") or 0.0) for c in public_candidates if float(c.get("ma10") or 0.0) > 0}
            prior_series_live = _load_prior_eod_close_series(site_data_dir, target_date, max_days=20)
            live_tracked_map: dict[str, dict[str, Any]] = {}
            if tracked_codes_live:
                rt_tracked = _safe_degradable(lambda: market_src.fetch_realtime_quotes(tracked_codes_live), [], "跟踪股盘中行情", degraded_notes)
                for q in rt_tracked or []:
                    qc = str(q["code"])
                    susp = bool(q.get("suspended")) or (bool(q.get("trade_date")) and str(q["trade_date"]) < target_date)
                    ms_q = compute_intraday_microstructure(q)
                    px_q = float(q.get("price") or 0.0)
                    pc_q = float(q.get("prev_close") or 0.0)
                    ma10_live = (
                        pt_pos_ma10.get(qc)
                        or cand_ma10_map.get(qc)
                        or (
                            0.0
                            if susp
                            else _compute_local_ma10(
                                prior_series_live.get(qc, []),
                                px_q,
                                current_prev_close=pc_q,
                                target_date=target_date,
                                cal=cal,
                            )
                        )
                    )
                    live_tracked_map[qc] = {
                        "price": px_q,
                        "open": float(q.get("open") or 0.0),
                        "high": float(q.get("high") or 0.0),
                        "low": float(q.get("low") or 0.0),
                        "prev_close": pc_q,
                        "pct_chg": float(q.get("pct_chg") or 0.0),
                        "vwap": ms_q.get("vwap"),
                        "ma10": float(ma10_live or 0.0),
                        "suspended": susp,
                    }
            tracked_quotes_payload = {
                "as_of_date": target_date,
                "latest_eod_date": str(working_pt.get("as_of_date") or ""),
                "is_closed": False,
                "quotes_by_code": live_tracked_map,
                "boards_by_code": _compact_boards_map(board_eval["board_lookup"]),
            }

        elif slot == "afterhours":
            indices = market_src.fetch_benchmark_indices(expected_trade_date=target_date, cal=cal)
            market_regime = _compute_live_market_regime(
                indices,
                target_date=target_date,
                settings_cfg=settings,
                degraded_notes=degraded_notes,
            )
            breadth = market_src.fetch_sh_sz_breadth(expected_trade_date=target_date, cal=cal)
            avg_20d = market_src.fetch_sh_sz_20d_avg_turnover(target_date)
            zt_pool = market_src.fetch_limit_up_pool(target_date)
            dt_pool = market_src.fetch_limit_down_pool(target_date, cal=cal)
            rankings = boards_src.fetch_em_board_rankings(concept_top_n=20, industry_top_n=20)

            held_board_codes = [str(p.get("board_code") or "").strip() for p in working_pt.get("positions") or [] if str(p.get("board_code") or "").strip()]
            drilled_constituents, drilled_klines, extra_held_quotes = _drill_boards_bundle(
                rankings, held_board_codes=held_board_codes, degraded_notes=degraded_notes
            )

            required_codes = sorted(
                {str(p["code"]) for p in working_pt.get("positions") or []}
                | {str(o["code"]) for o in working_pt.get("pending_orders") or []}
            )
            extra_tracked = collect_tracked_codes(snapshots_dir, working_pt, target_date=target_date, cal=cal, lookback_trading_days=tracked_lookback)
            prior_close_by_code = _load_prior_eod_closes(site_data_dir, target_date)
            prior_series_by_code = _load_prior_eod_close_series(site_data_dir, target_date, max_days=20)
            daily_bars_by_code, public_eod_quotes = _fetch_afterhours_settlement_bars(
                required_codes,
                extra_tracked,
                target_date=target_date,
                st_change_date=st_change_date,
                prior_close_by_code=prior_close_by_code,
                prior_series_by_code=prior_series_by_code,
                cal=cal,
                degraded_notes=degraded_notes,
            )

            # Best-effort full-day 1-min OHLCV fetch for tracked scope (attached to daily_bars & archived lazily to site/data/minute/<date>/<code6>.json)
            m1_target_codes = sorted(set(required_codes) | set(extra_tracked))
            m1_failed = 0
            for m_code in m1_target_codes:
                q_info = public_eod_quotes.get(m_code) or {}
                if q_info.get("suspended"):
                    continue
                try:
                    m1_res = market_src.fetch_full_day_m1_ohlcv(m_code, expected_trade_date=target_date)
                    if isinstance(m1_res, dict) and m1_res.get("bars"):
                        minute_bars_by_code[m_code] = m1_res
                        if m_code in daily_bars_by_code and daily_bars_by_code[m_code] is not None and m1_res.get("complete"):
                            daily_bars_by_code[m_code]["m1_bars"] = list(m1_res["bars"])
                except Exception:  # noqa: BLE001
                    m1_failed += 1
            if m1_failed > 0:
                degraded_notes.append(f"盘后1分钟明细部分拉取降级({m1_failed}只)")

            zb_pool = _safe_degradable(lambda: market_src.fetch_broken_limit_pool(target_date), {"ok": False, "count": None, "zb_codes": []}, "炸板池", degraded_notes)
            yzt_perf = _safe_degradable(lambda: market_src.fetch_yesterday_zt_performance(target_date, prev_zt_codes=prev_zt_codes or None), {"ok": False, "prev_zt_cnt": None, "prev_zt_avg_pct": None}, "昨涨溢价", degraded_notes)
            ths_board_items, hot_list_hash = _fetch_ths_boards_with_cache_guard(prev_hot_list_hash, degraded_notes)
            margin = _safe_degradable(risk_src.fetch_margin_balance, {"ok": False, "rz_5d_pct": None}, "两融", degraded_notes)
            margin_info = _compact_margin_info(margin)
            lhb_by_code = _safe_degradable(lambda: risk_src.fetch_lhb_recent(as_of_date=target_date), {}, "龙虎榜", degraded_notes)
            lhb_highlights = _extract_lhb_highlights(lhb_by_code)
            news_res = _safe_degradable(lambda: risk_src.fetch_fast_news(limit=50), {"ok": False, "items": []}, "快讯", degraded_notes)
            raw_news = list((news_res or {}).get("items") or [])
            if (news_res or {}).get("ok") is not False and raw_news:
                news_source = str((news_res or {}).get("source") or "eastmoney")
                news_bundle = analyze_news_batch(raw_news, now_bj=now_dt, max_items=10)
                news_feed_items = list(news_bundle["items"])
                top_news = news_feed_items[:6]
                news_summary = dict(news_bundle["summary"])
                news_ok = True
            else:
                news_ok = False
                news_error = "本时段快讯拉取降级或返回为空"

            data_time = breadth.get("data_time") or (indices.get(default_bench) or {}).get("data_time") or f"{target_date} 15:00:00"
            zt_items = list(zt_pool.get("items") or [])
            sentiment = compute_market_sentiment(
                slot="afterhours",
                up_count=int(breadth["up_count"]),
                down_count=int(breadth["down_count"]),
                flat_count=int(breadth["flat_count"]),
                zt_count=int(zt_pool["count"]),
                dt_count=int(dt_pool["count"]),
                zb_count=int(zb_pool["count"]) if zb_pool.get("ok") else None,
                zb_available=bool(zb_pool.get("ok")),
                max_lbc=max((int(it.get("lbc", 1)) for it in zt_items), default=0),
                lb2_plus_count=sum(1 for it in zt_items if int(it.get("lbc", 1)) >= 2),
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
            benchmark_prev_closes = {c: float(q["prev_close"]) for c, q in indices.items() if float(q.get("prev_close") or 0.0) > 0}
            pt_settlement = settle_public_verification_track(
                working_pt,
                target_trade_date=target_date,
                daily_bars_by_code=daily_bars_by_code,
                zt_codes=zt_pool.get("zt_codes") or [],
                benchmark_closes=benchmark_closes,
                benchmark_prev_closes=benchmark_prev_closes,
                account_cfg=account_cfg,
                settings_cfg=settings,
                dividend_fetcher=risk_src.fetch_share_bonus_events,
                track_dir=None,
                market_regime=market_regime,
                sentiment_score=sentiment.get("score"),
                force=force,
            )
            pt_trades_today = list(pt_settlement.get("trades_today") or [])
            if pt_settlement.get("suspended_codes"):
                degraded_notes.append(f"公开持仓停牌按昨收估值: {','.join(pt_settlement['suspended_codes'])}")
            write_hot_history = True
            save_pt = True

            # Build next-day Main Board watch pool from closing data (degradable so EOD settlement never fails)
            try:
                filters_cfg = settings.get("filters") or {}
                strategy_cfg = settings.get("strategy") or {}
                s1_after = stage1_filter_candidates(
                    attack_boards=board_eval["attack_boards"],
                    constituents_by_board=drilled_constituents,
                    total_equity=None,
                    account_cfg=account_cfg,
                    filters_cfg=filters_cfg,
                    quote_time_bj=data_time,
                    is_closed=True,
                    top_n=20,
                )
                if s1_after:
                    klines_after: dict[str, list[dict[str, Any]]] = {}
                    kline_failed_after: list[str] = []
                    for cand in s1_after:
                        c_code = str(cand["code"])
                        try:
                            klines_after[c_code] = market_src.fetch_daily_kline(c_code, limit=65, fqt=1)
                        except Exception:  # noqa: BLE001
                            kline_failed_after.append(c_code)
                    risk_after = risk_src.screen_stocks_risk(
                        sorted({str(c["code"]) for c in s1_after}),
                        as_of_date=target_date,
                        ann_lookback_days=int(filters_cfg.get("risk_lookback_days", 30)),
                        unlock_lookahead_days=int(filters_cfg.get("unlock_lookahead_days", 30)),
                        unlock_min_free_ratio=float(filters_cfg.get("unlock_min_free_ratio", 0.02)),
                        preloss_lookback_days=int(filters_cfg.get("preloss_lookback_days", 180)),
                    )
                    s2_after = stage2_screen_and_rank(
                        stage1_candidates=s1_after,
                        klines_by_code=klines_after,
                        kline_failed_codes=kline_failed_after,
                        risk_results=risk_after["results"],
                        lhb_by_code=lhb_by_code or {},
                        target_trade_date=target_date,
                        filters_cfg=filters_cfg,
                        cal=cal,
                        max_picks=15,
                    )
                    public_candidates = prepare_public_candidates(
                        scored_candidates=s2_after["all_scored"],
                        strategy_cfg=strategy_cfg,
                        target_trade_date=target_date,
                        limit=15,
                    )
            except Exception as exc:  # noqa: BLE001
                degraded_notes.append(f"盘后次日观察池筛选降级: {type(exc).__name__}")

            boards_map = _compact_boards_map(board_eval["board_lookup"])
            eod_settlement_payload = {
                "trade_date": target_date,
                "market_regime": market_regime,
                "sentiment_score": sentiment.get("score"),
                "quotes_by_code": public_eod_quotes,
                "zt_codes": list(zt_pool.get("zt_codes") or []),
                "boards_by_code": boards_map,
                "benchmark_closes": benchmark_closes,
                "benchmark_prev_closes": benchmark_prev_closes,
            }
            tracked_quotes_payload = {
                "as_of_date": target_date,
                "latest_eod_date": target_date,
                "is_closed": True,
                "quotes_by_code": public_eod_quotes,
                "boards_by_code": boards_map,
            }

            next_day_plan = build_afterhours_next_day_plan(
                {
                    "market_regime": market_regime,
                    "sentiment": sentiment,
                    "drilled_boards": board_eval["drilled_boards"][:10],
                    "retreat_boards": board_eval["retreat_boards"][:6],
                    "candidates": public_candidates,
                    "news_summary": news_summary,
                },
                settings,
            )

        elif slot == "weekend":
            news_res = risk_src.fetch_fast_news(limit=50)
            raw_news = list(news_res.get("items") or [])
            if not raw_news:
                raise ValueError("快讯接口返回空列表")
            news_source = str(news_res.get("source") or "eastmoney")
            news_bundle = analyze_news_batch(raw_news, now_bj=now_dt, max_items=10)
            news_feed_items = list(news_bundle["items"])
            top_news = news_feed_items[:6]
            news_summary = dict(news_bundle["summary"])
            news_ok = True
            data_time = now_dt.strftime("%Y-%m-%d %H:%M:%S")

    except SlotWindowViolationError as exc:
        # Premature manual invocation before forbid_before_bj: fail loudly (exit 2) without polluting live site/data
        return {
            "ok": False,
            "exit_code": EXIT_DATA_ERROR,
            "slot": slot,
            "target_trade_date": target_date,
            "error": f"{type(exc).__name__}: {exc}",
        }
    except (CalendarExpiredError, Exception) as exc:  # noqa: BLE001
        err_text = f"{type(exc).__name__}: {exc}"
        run_ts = now_fn().strftime("%Y-%m-%d %H:%M:%S")
        if not dry_run:
            publish_slot_error(
                site_data_dir=site_data_dir,
                snapshots_dir=snapshots_dir,
                slot=slot,
                slot_label=slot_label,
                target_trade_date=target_date,
                run_time_bj=run_ts,
                reason=str(exc),
                details=err_text,
                verification_status=ver_status,
                calendar_renewal_warning=renewal_warn,
                settings_cfg=settings,
            )
            if git_push:
                try:
                    git_commit_and_push(
                        repo_root=repo_root,
                        paths_to_add=[_rel_path(site_data_dir, repo_root)],
                        commit_msg=f"chore(alert): {target_date} {slot} data error",
                        runner=git_runner,
                        sleep_fn=sleep_fn,
                    )
                except Exception as git_exc:  # noqa: BLE001
                    return {
                        "ok": False,
                        "exit_code": EXIT_INFRA_ERROR,
                        "slot": slot,
                        "error": f"{err_text} | git_push_failed: {git_exc}",
                    }
        return {
            "ok": False,
            "exit_code": EXIT_DATA_ERROR,
            "slot": slot,
            "target_trade_date": target_date,
            "error": err_text,
        }

    # ==================== PERSIST SNAPSHOTS, PUBLIC_TRACK & SITE DATA ====================
    compute_done_time_bj = _read_clock().strftime("%Y-%m-%d %H:%M:%S")
    run_time_bj = compute_done_time_bj
    batch_id = f"{target_date}_{slot}_{compute_done_time_bj.replace('-', '').replace(':', '').replace(' ', 'T')}"
    if eod_settlement_payload is not None:
        eod_settlement_payload["batch_id"] = batch_id
    slot_payload: dict[str, Any] = {
        "slot": slot,
        "target_trade_date": target_date,
        "batch_id": batch_id,
        "run_time_bj": run_time_bj,
        "run_start_time_bj": run_start_time_bj,
        "compute_done_time_bj": compute_done_time_bj,
        "data_time": data_time,
        "delayed": delayed,
        "degraded_notes": degraded_notes,
        "indices": _compact_indices(indices),
        "market_regime": market_regime,
        "sentiment": sentiment,
        "drilled_boards": board_eval["drilled_boards"][:10],
        "retreat_boards": board_eval["retreat_boards"][:6],
        "candidates": public_candidates,
        "decision_gates": decision_gates,
        "auction_leaders": auction_leaders,
        "etf_panel": etf_panel,
        "top_news": top_news[:6],
        "news_feed_items": news_feed_items[:10],
        "news_summary": news_summary,
        "news_source": news_source,
        "news_ok": news_ok,
        "news_error": news_error,
        "lhb_highlights": lhb_highlights,
        "margin_info": margin_info,
        "next_day_plan": next_day_plan,
        "trades_today": pt_trades_today,
    }

    snapshot_obj: dict[str, Any] = {
        "status": "ok",
        "target_trade_date": target_date,
        "data_time": data_time,
        "strategy_rule_version": cur_rule_ver,
        "meta": {
            "status": "ok",
            "slot": slot,
            "target_trade_date": target_date,
            "strategy_rule_version": cur_rule_ver,
            "batch_id": batch_id,
            "run_time_bj": run_time_bj,
            "run_start_time_bj": run_start_time_bj,
            "compute_done_time_bj": compute_done_time_bj,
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
        "market_regime": market_regime,
        "top_boards": board_eval["drilled_boards"][:10],
        "candidates": public_candidates,
        "decision_gates": decision_gates,
        "etf_panel": etf_panel,
        "top_news": top_news[:6],
        "hot_list_hash": hot_list_hash,
    }

    if not dry_run:
        if slot in ("midday", "close_decision"):
            if pt_new_pending or force:
                set_public_pending_orders(working_pt, pt_new_pending, target_trade_date=target_date, source_slot=slot)
                save_public_track_state(working_pt, track_dir)
            elif save_pt:
                save_public_track_state(working_pt, track_dir)
            if pt_div_rows_1430:
                upsert_public_track_trades(pt_div_rows_1430, track_dir)
        elif slot == "afterhours":
            nav_row = (pt_settlement or {}).get("nav_row")
            commit_settlement_atomically(
                track_dir,
                batch_id=batch_id,
                state=working_pt,
                new_trades=pt_trades_today,
                nav_row=nav_row,
                is_public_track=True,
            )
        elif save_pt:
            save_public_track_state(working_pt, track_dir)

        if write_hot_history and board_eval["history_rows"]:
            upsert_hot_history(hot_history_path, board_eval["history_rows"])

        _write_snapshot(snap_path, snapshot_obj)

        # Recompute verification status after writing today's snapshot
        ver_status = check_verification_status(
            snapshots_dir,
            target_date,
            min_verified_days=int(val_cfg.get("min_verified_days", 180)),
            min_verified_trading_snapshots=int(val_cfg.get("min_verified_trading_snapshots", 120)),
            unverified_tag=str(val_cfg.get("unverified_tag", "【未验证】")),
            current_strategy_rule_version=cur_rule_ver,
        )

        # Best-effort daily refresh of compact A-share name/pinyin index before publishing afterhours payload
        if slot == "afterhours":
            try:
                from ashare.sources.stock_index import (
                    fetch_all_a_stock_index,
                    validate_stocks_index_payload,
                    write_stocks_index_file,
                )

                idx_path = site_data_dir / "stocks_index.json"
                idx_payload = fetch_all_a_stock_index(updated_at_bj=run_time_bj)
                ok_idx, reason_idx = validate_stocks_index_payload(idx_payload, existing_path=idx_path)
                if ok_idx:
                    write_stocks_index_file(idx_path, idx_payload)
                else:
                    degraded_notes.append(f"全A股检索索引未覆盖：{reason_idx}")
                    slot_payload["degraded_notes"] = list(degraded_notes)
            except Exception as exc:  # noqa: BLE001
                degraded_notes.append(f"全A股检索索引刷新跳过：{exc}")
                slot_payload["degraded_notes"] = list(degraded_notes)

        publish_slot_success(
            site_data_dir=site_data_dir,
            snapshots_dir=snapshots_dir,
            slot=slot,
            target_trade_date=target_date,
            run_time_bj=run_time_bj,
            run_start_time_bj=run_start_time_bj,
            compute_done_time_bj=compute_done_time_bj,
            batch_id=batch_id,
            trading_calendar_days=list(cal._days),
            minute_bars_by_code=minute_bars_by_code if slot == "afterhours" else None,
            slot_payload=slot_payload,
            public_track_state=working_pt,
            public_track_nav_rows=load_public_track_nav(track_dir),
            public_track_trades=load_public_track_trades(track_dir),
            tracked_quotes=tracked_quotes_payload,
            eod_settlement=eod_settlement_payload,
            verification_status=ver_status,
            calendar_renewal_warning=renewal_warn,
            settings_cfg=settings,
        )

    git_result: dict[str, Any] | None = None
    if git_push and not dry_run:
        try:
            git_result = git_commit_and_push(
                repo_root=repo_root,
                paths_to_add=[_rel_path(data_dir, repo_root), _rel_path(site_data_dir, repo_root)],
                commit_msg=f"chore(data): {target_date} {slot}",
                runner=git_runner,
                sleep_fn=sleep_fn,
            )
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "exit_code": EXIT_INFRA_ERROR,
                "slot": slot,
                "target_trade_date": target_date,
                "error": str(exc),
            }

    return {
        "ok": True,
        "exit_code": EXIT_OK,
        "skipped": False,
        "slot": slot,
        "target_trade_date": target_date,
        "dry_run": dry_run,
        "candidates_count": len(public_candidates),
        "degraded_notes": degraded_notes,
        "git": git_result,
    }


def run_auto_slot(
    *,
    explicit_date: str = "",
    dry_run: bool = False,
    git_push: bool = False,
    force: bool = False,
    refresh_news_on_holiday: bool = True,
    data_dir: Path = DATA_DIR,
    site_data_dir: Path = SITE_DATA_DIR,
    repo_root: Path = REPO_ROOT,
    calendar_path: Path | None = None,
    now_fn: Callable[[], datetime] = now_beijing,
    sleep_fn: Callable[[float], None] = time.sleep,
    git_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Resolve current Beijing time to the matching slot and execute it safely."""
    now_dt = now_fn()
    try:
        cal = TradingCalendar.load(calendar_path) if calendar_path is not None else TradingCalendar.load()
        if explicit_date:
            d_obj = datetime.strptime(explicit_date.strip()[:10], "%Y-%m-%d")
            gate_dt = now_dt.replace(year=d_obj.year, month=d_obj.month, day=d_obj.day)
        else:
            gate_dt = now_dt
        resolved = resolve_auto_slot(gate_dt, cal)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "exit_code": EXIT_DATA_ERROR,
            "action": "auto_slot",
            "error": f"{type(exc).__name__}: {exc}",
        }

    if resolved == "news_refresh":
        res = run_news_refresh(
            dry_run=dry_run,
            git_push=git_push,
            trading_day_only=False,
            site_data_dir=site_data_dir,
            repo_root=repo_root,
            calendar_path=calendar_path,
            now_fn=now_fn,
            sleep_fn=sleep_fn,
            git_runner=git_runner,
        )
    elif resolved == "news_refresh_intraday":
        res = run_news_refresh(
            dry_run=dry_run,
            git_push=git_push,
            trading_day_only=True,
            site_data_dir=site_data_dir,
            repo_root=repo_root,
            calendar_path=calendar_path,
            now_fn=now_fn,
            sleep_fn=sleep_fn,
            git_runner=git_runner,
        )
    else:
        res = run_slot(
            resolved,
            explicit_date=explicit_date,
            dry_run=dry_run,
            git_push=git_push,
            force=force,
            refresh_news_on_holiday=refresh_news_on_holiday,
            data_dir=data_dir,
            site_data_dir=site_data_dir,
            repo_root=repo_root,
            calendar_path=calendar_path,
            now_fn=now_fn,
            sleep_fn=sleep_fn,
            git_runner=git_runner,
        )

    out = dict(res)
    out["resolved_slot"] = resolved
    return out


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="A 股开源看盘选股助手云端调度与公开数据发布")
    parser.add_argument("--slot", choices=sorted(VALID_SLOTS), default="", help="运行时段槽位")
    parser.add_argument("--auto-slot", action="store_true", help="按当前北京时间与交易日历自动匹配最合适时段")
    parser.add_argument("--date", default="", help="可选：指定日期 YYYY-MM-DD（默认北京时间今日）")
    parser.add_argument("--dry-run", action="store_true", help="演练模式（不写盘、不推送）")
    parser.add_argument("--git-push", action="store_true", help="落盘后自动 commit、pull --rebase 并 push")
    parser.add_argument("--force", action="store_true", help="绕过同日快照幂等跳过、槽位开关与截止时间守卫")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR, help="原始数据目录（默认 data/）")
    parser.add_argument("--site-data-dir", type=Path, default=SITE_DATA_DIR, help="公开网页数据目录（默认 site/data/）")
    parser.add_argument("--unlock-public-track", action="store_true", help="维护者专用：解除公开验证账15%回撤熔断")
    parser.add_argument("--unlock-reason", default="", help="解除公开验证账熔断的复盘说明")
    parser.add_argument("--refresh-news", action="store_true", help="仅刷新 site/data/news_feed.json（不动最新行情与收盘复盘）")
    parser.add_argument("--trading-day-only", action="store_true", help="与 --refresh-news 联用：仅交易日执行，节假日静默跳过")
    parser.add_argument("--refresh-news-on-holiday", action="store_true", help="交易日槽位遇法定节假日时转为仅刷新核心快讯")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.unlock_public_track:
        result = unlock_public_track_cli(
            reason=args.unlock_reason,
            dry_run=args.dry_run,
            git_push=args.git_push,
            data_dir=args.data_dir,
            site_data_dir=args.site_data_dir,
        )
    elif args.refresh_news:
        result = run_news_refresh(
            dry_run=args.dry_run,
            git_push=args.git_push,
            trading_day_only=args.trading_day_only,
            site_data_dir=args.site_data_dir,
        )
    elif args.auto_slot:
        result = run_auto_slot(
            explicit_date=args.date,
            dry_run=args.dry_run,
            git_push=args.git_push,
            force=args.force,
            refresh_news_on_holiday=args.refresh_news_on_holiday,
            data_dir=args.data_dir,
            site_data_dir=args.site_data_dir,
        )
    else:
        if not args.slot:
            print("必须指定 --slot、--auto-slot、--refresh-news 或 --unlock-public-track", file=sys.stderr)
            return EXIT_DATA_ERROR
        result = run_slot(
            args.slot,
            explicit_date=args.date,
            dry_run=args.dry_run,
            git_push=args.git_push,
            force=args.force,
            refresh_news_on_holiday=args.refresh_news_on_holiday,
            data_dir=args.data_dir,
            site_data_dir=args.site_data_dir,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result.get("exit_code", EXIT_DATA_ERROR))


if __name__ == "__main__":
    raise SystemExit(main())
