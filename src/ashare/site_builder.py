"""Public static JSON feed builder for the zero-build GitHub Pages mobile PWA."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Mapping

from ashare.account.paper import PUBLIC_BENCHMARK_CODES
from ashare.calendar import TradingCalendar
from ashare.config import SITE_DATA_DIR, now_beijing
from ashare.engine.metrics import compute_full_ledger_metrics
from ashare.engine.reporting import assert_no_ai_cliches, build_slot_summary_card
from ashare.sources.market import is_main_board_stock

SCHEMA_VERSION = 1
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SLOT_ORDER_WEIGHT: dict[str, int] = {
    "premarket": 1,
    "auction": 2,
    "midday": 3,
    "close_decision": 4,
    "afterhours": 5,
    "weekend": 6,
}


def _read_json_safe(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write_json(path: Path, obj: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
    tmp_path = path.with_name(f"{path.name}.tmp")
    tmp_path.write_text(text, encoding="utf-8")
    os.replace(tmp_path, path)
    return path


def collect_tracked_codes(
    snapshots_dir: Path,
    public_track_state: Mapping[str, Any],
    *,
    target_date: str,
    cal: TradingCalendar,
    lookback_trading_days: int = 15,
) -> list[str]:
    """Collect active public_track holdings/orders + Main Board candidates over last N trading days."""
    codes: set[str] = set()
    for p in public_track_state.get("positions") or []:
        c = str(p.get("code") or "").strip()[-6:]
        if c:
            codes.add(c)
    for o in public_track_state.get("pending_orders") or []:
        c = str(o.get("code") or "").strip()[-6:]
        if c:
            codes.add(c)

    # Determine rolling window of last `lookback_trading_days` trading dates <= target_date
    try:
        recent_days = [d for d in cal._days if d <= target_date][-max(lookback_trading_days, 1) :]
    except Exception:  # noqa: BLE001
        recent_days = [target_date]

    if snapshots_dir.exists():
        for d in recent_days:
            day_dir = snapshots_dir / d
            if not day_dir.is_dir():
                continue
            for fname in ("close_decision.json", "afterhours.json", "midday.json"):
                fp = day_dir / fname
                if not fp.exists():
                    continue
                snap = _read_json_safe(fp)
                for cand in snap.get("candidates") or []:
                    c = str(cand.get("code") or "").strip()[-6:]
                    if c and is_main_board_stock(c):
                        codes.add(c)
    return sorted(codes)


def _compact_public_track_payload(
    public_track_state: Mapping[str, Any],
    public_track_nav_rows: list[dict[str, Any]],
    public_track_trades: list[dict[str, Any]],
    settings_cfg: Mapping[str, Any],
    verification_status: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    val_cfg = settings_cfg.get("validation") or {}
    cur_rule_ver = str(
        public_track_state.get("strategy_rule_version")
        or (verification_status or {}).get("current_strategy_rule_version")
        or ""
    )
    # Strictly compute full-ledger versioned metrics BEFORE [-180:] / [-50:] display truncation!
    full_metrics = compute_full_ledger_metrics(
        public_track_nav_rows,
        public_track_trades,
        positions=public_track_state.get("positions") or [],
        current_strategy_rule_version=cur_rule_ver,
        snapshot_verification=verification_status,
        min_verified_days=int(val_cfg.get("min_verified_days", 180)),
        min_verified_snapshots=int(val_cfg.get("min_verified_trading_snapshots", 120)),
        min_verified_rounds=int(val_cfg.get("min_verified_closed_rounds", 30)),
    )
    bench_meta = (settings_cfg.get("benchmark") or {}).get("supported") or {}
    nav_history: list[dict[str, Any]] = []
    for row in public_track_nav_rows[-180:]:
        entry: dict[str, Any] = {
            "trade_date": str(row.get("trade_date", "")),
            "unit_nav": float(row.get("unit_nav") or 1.0),
            "drawdown_pct": float(row.get("drawdown_pct") or 0.0),
            "cycle_drawdown_pct": float(row.get("cycle_drawdown_pct") or row.get("drawdown_pct") or 0.0),
            "global_drawdown_pct": float(row.get("global_drawdown_pct") or row.get("drawdown_pct") or 0.0),
            "exposure_pct": float(row.get("exposure_pct") or 0.0),
            "positions_count": int(float(row.get("positions_count") or 0)),
            "buy_paused": str(row.get("buy_paused", "")).lower() == "true",
            "strategy_rule_version": str(row.get("strategy_rule_version") or ""),
            "benchmarks": {},
        }
        for bcode in PUBLIC_BENCHMARK_CODES:
            entry["benchmarks"][bcode] = {
                "nav": float(row.get(f"nav_{bcode}") or 1.0),
                "excess_pct": float(row.get(f"excess_{bcode}") or 0.0),
            }
        nav_history.append(entry)

    recent_trades = [
        {
            "trade_id": str(t.get("trade_id", "")),
            "order_id": str(t.get("order_id", "")),
            "round_id": str(t.get("round_id", "")),
            "trade_date": str(t.get("trade_date", "")),
            "exec_time_bj": str(t.get("exec_time_bj", "")),
            "side": str(t.get("side", "")),
            "code": str(t.get("code", "")),
            "name": str(t.get("name", "")),
            "slot_weight": float(t.get("slot_weight") or 0.0),
            "exec_price": float(t.get("exec_price") or 0.0),
            "realized_return_pct": float(t.get("realized_return_pct") or 0.0),
            "trigger_source": str(t.get("trigger_source", "")),
            "pricing_basis": str(t.get("pricing_basis", "")),
            "path_ambiguous": str(t.get("path_ambiguous", "")).lower() == "true",
            "strategy_rule_version": str(t.get("strategy_rule_version", "")),
            "reason": str(t.get("reason", "")),
        }
        for t in public_track_trades[-50:]
    ]
    recent_trades.reverse()

    return {
        "schema_version": SCHEMA_VERSION,
        "as_of_date": str(public_track_state.get("as_of_date") or ""),
        "unit_nav": round(float(public_track_state.get("unit_nav") or 1.0), 4),
        "peak_unit_nav": round(float(public_track_state.get("peak_unit_nav") or 1.0), 4),
        "all_time_peak_unit_nav": round(
            float(public_track_state.get("all_time_peak_unit_nav") or public_track_state.get("peak_unit_nav") or 1.0),
            4,
        ),
        "drawdown_pct": round(float(public_track_state.get("current_drawdown_pct") or 0.0) * 100.0, 2),
        "global_drawdown_pct": round(
            float(public_track_state.get("global_drawdown_pct") or public_track_state.get("current_drawdown_pct") or 0.0) * 100.0,
            2,
        ),
        "cash_weight": round(float(public_track_state.get("cash_weight") or 1.0), 4),
        "buy_paused": bool(public_track_state.get("buy_paused", False)),
        "pause_reason": str(public_track_state.get("pause_reason") or ""),
        "pause_trading_days": int(public_track_state.get("pause_trading_days") or 0),
        "pause_events_count": int(public_track_state.get("pause_events_count") or 0),
        "resume_events_count": int(public_track_state.get("resume_events_count") or 0),
        "positions": [
            {
                "code": str(p.get("code", "")),
                "name": str(p.get("name", "")),
                "board_code": str(p.get("board_code", "")),
                "board_name": str(p.get("board_name", "")),
                "buy_date": str(p.get("buy_date", "")),
                "avg_cost": round(float(p.get("avg_cost") or 0.0), 3),
                "last_close": round(float(p.get("last_close") or 0.0), 2),
                "peak_price": round(float(p.get("peak_price") or p.get("last_close") or p.get("avg_cost") or 0.0), 2),
                "trailing_stage": str(p.get("trailing_stage") or "initial"),
                "stop_loss": round(float(p.get("stop_loss") or 0.0), 2),
                "take_profit": round(float(p.get("take_profit") or 0.0), 2),
                "sellable": bool(p.get("sellable", False)),
                "pending_sell_rollover": bool(p.get("pending_sell_rollover", False)),
            }
            for p in (public_track_state.get("positions") or [])
        ],
        "pending_orders": [
            {
                "order_id": str(o.get("order_id", "")),
                "trade_date": str(o.get("trade_date", "")),
                "side": str(o.get("side", "")),
                "source_slot": str(o.get("source_slot") or "close_decision"),
                "code": str(o.get("code", "")),
                "name": str(o.get("name", "")),
                "ref_price": round(float(o.get("ref_price") or 0.0), 2),
                "effective_start_ts": str(o.get("effective_start_ts") or ""),
                "exec_end_ts": str(o.get("exec_end_ts") or ""),
                "public_exec_basis": str(o.get("public_exec_basis") or "assumed_latency_sim"),
                "reason": str(o.get("reason", "")),
            }
            for o in (public_track_state.get("pending_orders") or [])
        ],
        "recent_trades": recent_trades,
        "nav_history": nav_history,
        "full_metrics": full_metrics,
        "strategy_rule_version": cur_rule_ver,
        "benchmarks_meta": {
            bcode: {"name": str((bench_meta.get(bcode) or {}).get("name") or bcode)}
            for bcode in PUBLIC_BENCHMARK_CODES
        },
        "fee_note": "公开验证净值按标准比例费率(买0.051%/卖0.101%+单边0.1%滑点)等权测算，不含小资金5元最低佣金拖累；你的个人账本按实填本金精确扣5元最低佣金。",
    }


def _scan_history_dates(history_dir: Path, *, keep_days: int = 60) -> tuple[list[str], list[str]]:
    """Prune history/*.json beyond keep_days and return (available_dates_desc, settled_dates_desc)."""
    if not history_dir.exists():
        return [], []
    files = sorted(
        (p for p in history_dir.glob("*.json") if _DATE_RE.match(p.stem)),
        key=lambda p: p.stem,
    )
    if len(files) > keep_days:
        for old_p in files[:-keep_days]:
            try:
                old_p.unlink()
            except OSError:
                pass
        files = files[-keep_days:]

    available: list[str] = []
    settled: list[str] = []
    for fp in reversed(files):
        available.append(fp.stem)
        doc = _read_json_safe(fp)
        if isinstance(doc.get("eod_settlement"), dict) and doc["eod_settlement"]:
            settled.append(fp.stem)
    return available, settled


def _upsert_today_feed(
    feed_path: Path,
    *,
    target_trade_date: str,
    new_card: dict[str, Any],
) -> dict[str, Any]:
    existing = _read_json_safe(feed_path)
    items: list[dict[str, Any]] = []
    if existing.get("trade_date") == target_trade_date:
        items = [it for it in (existing.get("items") or []) if isinstance(it, dict)]

    # Replace same-slot card if already present, keep newest slot first
    items = [it for it in items if it.get("slot") != new_card.get("slot")]
    items.append(new_card)
    items.sort(
        key=lambda it: (
            SLOT_ORDER_WEIGHT.get(str(it.get("slot", "")), 0),
            str(it.get("run_time_bj", "")),
        ),
        reverse=True,
    )
    feed_obj = {
        "schema_version": SCHEMA_VERSION,
        "trade_date": target_trade_date,
        "updated_at_bj": str(new_card.get("run_time_bj") or ""),
        "items": items,
    }
    _write_json(feed_path, feed_obj)
    return feed_obj


def _prune_minute_dirs(minute_root: Path, *, keep_days: int = 60) -> None:
    if not minute_root.exists():
        return
    dirs = sorted(
        (p for p in minute_root.iterdir() if p.is_dir() and _DATE_RE.match(p.name)),
        key=lambda p: p.name,
    )
    if len(dirs) > keep_days:
        for old_d in dirs[:-keep_days]:
            shutil.rmtree(old_d, ignore_errors=True)


def _build_manifest(
    *,
    updated_at_bj: str,
    latest_trade_date: str,
    latest_slot: str,
    latest_status: str,
    active_alert: dict[str, Any] | None,
    verification_status: Mapping[str, Any],
    calendar_renewal_warning: str,
    available_dates: list[str],
    settled_dates: list[str],
    settings_cfg: Mapping[str, Any],
    news_updated_at_bj: str = "",
    news_status: str = "ok",
    run_start_time_bj: str = "",
    compute_done_time_bj: str = "",
    artifact_generated_time_bj: str = "",
    published_at_bj: str = "",
    batch_id: str = "",
    batch_manifest: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    val_cfg = settings_cfg.get("validation") or {}
    bench_cfg = settings_cfg.get("benchmark") or {}
    supported = bench_cfg.get("supported") or {}
    eff_compute = compute_done_time_bj or updated_at_bj
    eff_start = run_start_time_bj or eff_compute
    eff_artifact = artifact_generated_time_bj or updated_at_bj
    return {
        "schema_version": SCHEMA_VERSION,
        "batch_id": batch_id,
        "batch_manifest": dict(batch_manifest or {}),
        "updated_at_bj": updated_at_bj,
        "run_start_time_bj": eff_start,
        "compute_done_time_bj": eff_compute,
        "artifact_generated_time_bj": eff_artifact,
        "published_at_bj": published_at_bj,
        "published_status": "published" if published_at_bj else "pending_deploy",
        "news_updated_at_bj": news_updated_at_bj or updated_at_bj,
        "news_status": news_status,
        "latest_trade_date": latest_trade_date,
        "latest_slot": latest_slot,
        "latest_status": latest_status,
        "active_alert": active_alert,
        "verification": {
            "verified": bool(verification_status.get("verified", False)),
            "tag": str(verification_status.get("tag", "【未验证】")),
            "threshold_label": str(verification_status.get("threshold_label") or ("达到最低统计样本门槛" if verification_status.get("verified") else "未达到最低统计样本门槛")),
            "earliest_date": str(verification_status.get("earliest_date", "")),
            "span_days": int(verification_status.get("span_days", 0)),
            "snapshot_days": int(verification_status.get("snapshot_days", 0)),
            "current_strategy_rule_version": str(verification_status.get("current_strategy_rule_version", "")),
            "current_version_span_days": int(verification_status.get("current_version_span_days", 0)),
            "current_version_snapshot_days": int(verification_status.get("current_version_snapshot_days", 0)),
            "invalid_or_error_days": int(verification_status.get("invalid_or_error_days", 0)),
            "min_days": int(val_cfg.get("min_verified_days", 180)),
            "min_snapshots": int(val_cfg.get("min_verified_trading_snapshots", 120)),
            "min_rounds": int(val_cfg.get("min_verified_closed_rounds", 30)),
        },
        "calendar_renewal_warning": calendar_renewal_warning,
        "available_dates": available_dates,
        "settled_dates": settled_dates,
        "default_benchmark": str(bench_cfg.get("default") or "000001"),
        "benchmarks_meta": {
            code: {"name": str((supported.get(code) or {}).get("name") or code)}
            for code in PUBLIC_BENCHMARK_CODES
        },
    }


def publish_news_feed(
    *,
    site_data_dir: Path = SITE_DATA_DIR,
    news_bundle: Mapping[str, Any],
    updated_at_bj: str,
    source: str = "eastmoney",
    status: str = "ok",
    error: str = "",
) -> Path:
    """Write standalone site/data/news_feed.json and patch manifest.json without touching market cards."""
    feed_obj: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "updated_at_bj": updated_at_bj,
        "source": source,
        "error": str(error or "").strip()[:240],
        "summary": dict(news_bundle.get("summary") or {}),
        "items": list(news_bundle.get("items") or [])[:10],
    }
    nf_path = _write_json(site_data_dir / "news_feed.json", feed_obj)

    manifest_path = site_data_dir / "manifest.json"
    if manifest_path.exists():
        manifest = _read_json_safe(manifest_path)
        if manifest:
            manifest["news_updated_at_bj"] = updated_at_bj
            manifest["news_status"] = status
            _write_json(manifest_path, manifest)
    return nf_path


def publish_public_track_only(
    *,
    site_data_dir: Path = SITE_DATA_DIR,
    public_track_state: Mapping[str, Any],
    public_track_nav_rows: list[dict[str, Any]],
    public_track_trades: list[dict[str, Any]],
    settings_cfg: Mapping[str, Any],
    verification_status: Mapping[str, Any] | None = None,
) -> Path:
    """Republish only site/data/public_track.json (e.g. after maintainer drawdown unlock)."""
    payload = _compact_public_track_payload(
        public_track_state,
        public_track_nav_rows,
        public_track_trades,
        settings_cfg,
        verification_status=verification_status,
    )
    return _write_json(site_data_dir / "public_track.json", payload)


def publish_slot_success(
    *,
    site_data_dir: Path = SITE_DATA_DIR,
    snapshots_dir: Path,
    slot: str,
    target_trade_date: str,
    run_time_bj: str,
    slot_payload: Mapping[str, Any],
    public_track_state: Mapping[str, Any],
    public_track_nav_rows: list[dict[str, Any]],
    public_track_trades: list[dict[str, Any]],
    tracked_quotes: Mapping[str, Any] | None,
    eod_settlement: Mapping[str, Any] | None,
    verification_status: Mapping[str, Any],
    calendar_renewal_warning: str,
    settings_cfg: Mapping[str, Any],
    run_start_time_bj: str = "",
    compute_done_time_bj: str = "",
    artifact_generated_time_bj: str = "",
    published_at_bj: str = "",
    batch_id: str = "",
    trading_calendar_days: list[str] | None = None,
    minute_bars_by_code: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Path]:
    """Build and write all public JSON artifacts for a successful slot run."""
    _ = snapshots_dir
    keep_days = int((settings_cfg.get("site") or {}).get("history_keep_days", 60))
    summary = build_slot_summary_card(slot, slot_payload)

    eff_compute_done = compute_done_time_bj or run_time_bj
    eff_run_start = run_start_time_bj or eff_compute_done
    eff_artifact_gen = artifact_generated_time_bj or now_beijing().strftime("%Y-%m-%d %H:%M:%S")
    eff_batch_id = batch_id or f"{target_trade_date}_{slot}_{eff_compute_done.replace('-', '').replace(':', '').replace(' ', 'T')}"

    latest_obj: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "batch_id": eff_batch_id,
        "status": "ok",
        "slot": slot,
        "target_trade_date": target_trade_date,
        "run_time_bj": eff_compute_done,
        "run_start_time_bj": eff_run_start,
        "compute_done_time_bj": eff_compute_done,
        "artifact_generated_time_bj": eff_artifact_gen,
        "published_at_bj": published_at_bj,
        "published_status": "published" if published_at_bj else "pending_deploy",
        "data_time": str(slot_payload.get("data_time") or eff_compute_done),
        "delayed": bool(slot_payload.get("delayed", False)),
        "degraded_notes": list(slot_payload.get("degraded_notes") or []),
        "summary": summary,
        "indices": slot_payload.get("indices") or {},
        "market_regime": slot_payload.get("market_regime") or {},
        "sentiment": slot_payload.get("sentiment") or {},
        "drilled_boards": list(slot_payload.get("drilled_boards") or [])[:10],
        "retreat_boards": list(slot_payload.get("retreat_boards") or [])[:6],
        "candidates": list(slot_payload.get("candidates") or [])[:15],
        "decision_gates": slot_payload.get("decision_gates") or {},
        "auction_leaders": list(slot_payload.get("auction_leaders") or [])[:8],
        "etf_panel": slot_payload.get("etf_panel") or {"ok": False, "items": []},
        "top_news": list(slot_payload.get("top_news") or [])[:6],
        "news_summary": slot_payload.get("news_summary") or {},
        "lhb_highlights": list(slot_payload.get("lhb_highlights") or [])[:5],
        "margin_info": slot_payload.get("margin_info") or {},
        "next_day_plan": slot_payload.get("next_day_plan") or {},
        "trades_today": list(slot_payload.get("trades_today") or [])[:10],
    }

    written: dict[str, Path] = {}
    written["latest"] = _write_json(site_data_dir / "latest.json", latest_obj)
    feed_obj = _upsert_today_feed(
        site_data_dir / "today_feed.json",
        target_trade_date=target_trade_date,
        new_card=latest_obj,
    )
    written["today_feed"] = site_data_dir / "today_feed.json"
    news_items_full = list(slot_payload.get("news_feed_items") or slot_payload.get("top_news") or [])[:10]
    explicit_news_ok = slot_payload.get("news_ok")
    news_status_out: str | None = None
    if explicit_news_ok is False:
        written["news_feed"] = _write_json(
            site_data_dir / "news_feed.json",
            {
                "schema_version": SCHEMA_VERSION,
                "status": "error",
                "updated_at_bj": run_time_bj,
                "source": "none",
                "error": str(slot_payload.get("news_error") or "本时段快讯源暂不可用"),
                "summary": {},
                "items": [],
            },
        )
        news_status_out = "error"
    elif (explicit_news_ok is True and news_items_full) or (explicit_news_ok is None and news_items_full):
        written["news_feed"] = _write_json(
            site_data_dir / "news_feed.json",
            {
                "schema_version": SCHEMA_VERSION,
                "status": "ok",
                "updated_at_bj": run_time_bj,
                "source": str(slot_payload.get("news_source") or "eastmoney"),
                "error": "",
                "summary": dict(slot_payload.get("news_summary") or {}),
                "items": news_items_full,
            },
        )
        news_status_out = "ok"
    written["public_track"] = publish_public_track_only(
        site_data_dir=site_data_dir,
        public_track_state=public_track_state,
        public_track_nav_rows=public_track_nav_rows,
        public_track_trades=public_track_trades,
        settings_cfg=settings_cfg,
        verification_status=verification_status,
    )
    if tracked_quotes is not None:
        tq_out = dict(tracked_quotes)
        tq_out.setdefault("batch_id", eff_batch_id)
        written["tracked_quotes"] = _write_json(site_data_dir / "tracked_quotes.json", tq_out)

    # Write independent trading_calendar.json for browser multi-day catchup gap detection
    if trading_calendar_days:
        cal_list = list(trading_calendar_days)
        written["trading_calendar"] = _write_json(
            site_data_dir / "trading_calendar.json",
            {
                "schema_version": SCHEMA_VERSION,
                "batch_id": eff_batch_id,
                "updated_at_bj": eff_artifact_gen,
                "trading_days": cal_list,
                "days": cal_list,
            },
        )

    # Write lazy per-stock minute/<date>/<code6>.json archives bound to unified batch_id
    minute_written_codes: list[str] = []
    if minute_bars_by_code:
        minute_day_dir = site_data_dir / "minute" / target_trade_date
        for m_code, m_obj in sorted(minute_bars_by_code.items()):
            bars_list = list((m_obj or {}).get("bars") or [])
            if not bars_list:
                continue
            code6 = str(m_code).strip()[-6:]
            _write_json(
                minute_day_dir / f"{code6}.json",
                {
                    "schema_version": SCHEMA_VERSION,
                    "batch_id": eff_batch_id,
                    "trade_date": target_trade_date,
                    "code": code6,
                    "fetched_at_bj": str((m_obj or {}).get("fetched_at_bj") or eff_compute_done),
                    "complete": bool((m_obj or {}).get("complete", False)),
                    "missing_hhmms": list((m_obj or {}).get("missing_hhmms") or []),
                    "bars": bars_list,
                },
            )
            minute_written_codes.append(code6)
        _prune_minute_dirs(site_data_dir / "minute", keep_days=keep_days)

    # Upsert rolling 60-day history archive (embed eod_settlement with unified batch_id on afterhours)
    hist_dir = site_data_dir / "history"
    hist_path = hist_dir / f"{target_trade_date}.json"
    prev_hist = _read_json_safe(hist_path)
    hist_slots = [
        {
            "slot": it.get("slot"),
            "status": it.get("status"),
            "run_time_bj": it.get("run_time_bj"),
            "compute_done_time_bj": it.get("compute_done_time_bj") or it.get("run_time_bj"),
            "data_time": it.get("data_time"),
            "summary": it.get("summary"),
            "sentiment_score": (it.get("sentiment") or {}).get("score"),
        }
        for it in feed_obj["items"]
    ]
    eod_out: dict[str, Any] | None = None
    if eod_settlement is not None:
        eod_out = dict(eod_settlement)
        eod_out["batch_id"] = eff_batch_id
        eod_out["minute_codes"] = minute_written_codes
        if isinstance(eod_out.get("quotes_by_code"), dict) and minute_written_codes:
            qbc = {k: (dict(v) if isinstance(v, dict) else v) for k, v in eod_out["quotes_by_code"].items()}
            for mc in minute_written_codes:
                if mc in qbc and isinstance(qbc[mc], dict):
                    qbc[mc]["has_m1"] = True
            eod_out["quotes_by_code"] = qbc
    hist_doc: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "batch_id": eff_batch_id,
        "trade_date": target_trade_date,
        "updated_at_bj": eff_compute_done,
        "slots": hist_slots,
        "market_regime": latest_obj["market_regime"] if latest_obj["market_regime"] else prev_hist.get("market_regime", {}),
        "sentiment": latest_obj["sentiment"] if slot in ("midday", "close_decision", "afterhours") else prev_hist.get("sentiment", {}),
        "top_boards": latest_obj["drilled_boards"][:8] if latest_obj["drilled_boards"] else prev_hist.get("top_boards", []),
        "candidates": latest_obj["candidates"][:10] if latest_obj["candidates"] else prev_hist.get("candidates", []),
        "eod_settlement": eod_out if eod_out is not None else prev_hist.get("eod_settlement"),
    }
    written["history"] = _write_json(hist_path, hist_doc)

    available_dates, settled_dates = _scan_history_dates(hist_dir, keep_days=keep_days)
    prev_manifest = _read_json_safe(site_data_dir / "manifest.json")
    batch_manifest_obj: dict[str, Any] = {
        "batch_id": eff_batch_id,
        "trade_date": target_trade_date,
        "slot": slot,
        "calendar_file": "trading_calendar.json" if trading_calendar_days else str((prev_manifest.get("batch_manifest") or {}).get("calendar_file") or ""),
        "minute_dir": f"minute/{target_trade_date}" if minute_written_codes else "",
        "minute_codes": minute_written_codes,
    }
    manifest_obj = _build_manifest(
        updated_at_bj=eff_compute_done,
        latest_trade_date=target_trade_date,
        latest_slot=slot,
        latest_status="ok",
        active_alert=None,
        verification_status=verification_status,
        calendar_renewal_warning=calendar_renewal_warning,
        available_dates=available_dates,
        settled_dates=settled_dates,
        settings_cfg=settings_cfg,
        news_updated_at_bj=eff_compute_done if news_status_out is not None else str(prev_manifest.get("news_updated_at_bj") or eff_compute_done),
        news_status=news_status_out if news_status_out is not None else str(prev_manifest.get("news_status") or "ok"),
        run_start_time_bj=eff_run_start,
        compute_done_time_bj=eff_compute_done,
        artifact_generated_time_bj=eff_artifact_gen,
        published_at_bj=published_at_bj,
        batch_id=eff_batch_id,
        batch_manifest=batch_manifest_obj,
    )
    written["manifest"] = _write_json(site_data_dir / "manifest.json", manifest_obj)
    return written


def publish_slot_error(
    *,
    site_data_dir: Path = SITE_DATA_DIR,
    snapshots_dir: Path,
    slot: str,
    slot_label: str,
    target_trade_date: str,
    run_time_bj: str,
    reason: str,
    details: str,
    verification_status: Mapping[str, Any],
    calendar_renewal_warning: str,
    settings_cfg: Mapping[str, Any],
) -> dict[str, Path]:
    """Publish a timestamped [异常] alert card with ZERO recommendations while preserving history."""
    _ = snapshots_dir
    keep_days = int((settings_cfg.get("site") or {}).get("history_keep_days", 60))
    clean_reason = " ".join(str(reason).strip().split())[:120] or "关键数据源异常"
    title = f"[异常] {slot_label} 数据获取失败"
    headline = f"{slot_label}因关键数据缺失或过期已中止正常推荐，绝不使用旧数据或编造数据凑数。"
    subline = f"原因：{clean_reason}"
    assert_no_ai_cliches(f"{title}\n{headline}\n{subline}")

    alert_obj = {
        "slot": slot,
        "slot_label": slot_label,
        "trade_date": target_trade_date,
        "time_bj": run_time_bj,
        "reason": clean_reason,
        "details": str(details).strip()[:400],
    }

    error_card: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "status": "error",
        "slot": slot,
        "target_trade_date": target_trade_date,
        "run_time_bj": run_time_bj,
        "data_time": run_time_bj,
        "delayed": False,
        "degraded_notes": [],
        "error": alert_obj,
        "summary": {"title": title, "headline": headline, "subline": subline},
        "indices": {},
        "market_regime": {},
        "sentiment": {},
        "drilled_boards": [],
        "retreat_boards": [],
        "candidates": [],
        "decision_gates": {"sentiment_ok": False, "buy_cutoff_hit": True, "sell_cutoff_hit": True, "blocked_reasons": [clean_reason]},
        "auction_leaders": [],
        "etf_panel": {"ok": False, "items": []},
        "top_news": [],
        "trades_today": [],
    }

    written: dict[str, Path] = {}
    written["latest"] = _write_json(site_data_dir / "latest.json", error_card)
    _upsert_today_feed(
        site_data_dir / "today_feed.json",
        target_trade_date=target_trade_date,
        new_card=error_card,
    )
    written["today_feed"] = site_data_dir / "today_feed.json"

    available_dates, settled_dates = _scan_history_dates(site_data_dir / "history", keep_days=keep_days)
    prev_manifest = _read_json_safe(site_data_dir / "manifest.json")
    manifest_obj = _build_manifest(
        updated_at_bj=run_time_bj,
        latest_trade_date=target_trade_date,
        latest_slot=slot,
        latest_status="error",
        active_alert=alert_obj,
        verification_status=verification_status,
        calendar_renewal_warning=calendar_renewal_warning,
        available_dates=available_dates,
        settled_dates=settled_dates,
        settings_cfg=settings_cfg,
        news_updated_at_bj=str(prev_manifest.get("news_updated_at_bj") or run_time_bj),
        news_status=str(prev_manifest.get("news_status") or "ok"),
    )
    written["manifest"] = _write_json(site_data_dir / "manifest.json", manifest_obj)
    return written
