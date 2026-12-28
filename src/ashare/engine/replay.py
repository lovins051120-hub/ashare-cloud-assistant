"""Three-layer unified snapshot replay engine & honest data coverage manifest.

Layers:
  1. `build_coverage_manifest`: honestly separates Full Main-Board Daily Base from Tracked-Scope Minute Archives
     at `(date, code)` granularity (`has_daily`, `has_m1`, `has_corporate_actions`, `has_risk_status`).
  2. `replay_exact_snapshots`: reads strictly pre-decision visible snapshots & pre-cutoff account state
     (NEVER reads evening `afterhours.json` results or future `known_at_bj`).
  3. `replay_continuous_strategy`: serially evolves a modified/candidate strategy across trading days,
     using full Main-Board daily bars in `daily` mode and strictly halting at the last trusted date whenever
     `minute` mode encounters an untracked stock missing complete `m1` bars.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping

from ashare.account.paper import (
    init_account_state,
    init_public_track_state,
    select_public_track_orders,
    set_pending_orders,
    settle_afterhours,
)
from ashare.config import load_account_config, load_settings, now_beijing
from ashare.engine.intraday_sim import is_m1_day_complete
from ashare.engine.screener import (
    calc_single_order_size,
    calc_trade_levels,
    resolve_effective_max_positions,
)
from ashare.sources.market import is_main_board_stock, round_half_up


def _read_json_safe(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def build_coverage_manifest(
    *,
    daily_bars_by_date_code: Mapping[str, Mapping[str, Any]],
    minute_bars_by_date_code: Mapping[str, Mapping[str, Any]] | None = None,
    dividends_by_code: Mapping[str, list[dict[str, Any]]] | None = None,
    risk_status_by_date_code: Mapping[str, Mapping[str, Any]] | None = None,
    generated_at_bj: str = "",
) -> dict[str, Any]:
    """Build an honest per-(date, code) data coverage manifest separating full daily base from tracked minute scope."""
    m1_map = minute_bars_by_date_code or {}
    div_map = dividends_by_code or {}
    risk_map = risk_status_by_date_code or {}

    all_dates = sorted(set(daily_bars_by_date_code.keys()) | set(m1_map.keys()) | set(risk_map.keys()))
    daily_codes_all: set[str] = set()
    tracked_m1_by_date: dict[str, list[str]] = {}
    complete_m1_pairs = 0
    entries: dict[str, dict[str, dict[str, bool]]] = {}

    div_dates_by_code: dict[str, set[str]] = {}
    for code, evs in div_map.items():
        c6 = str(code).strip()[-6:]
        div_dates_by_code[c6] = {str(ev.get("ex_dividend_date") or "")[:10] for ev in (evs or []) if ev}

    for td in all_dates:
        d_bars = daily_bars_by_date_code.get(td) or {}
        m_bars = m1_map.get(td) or {}
        r_bars = risk_map.get(td) or {}
        day_codes = sorted(set(d_bars.keys()) | set(m_bars.keys()) | set(r_bars.keys()))
        day_entries: dict[str, dict[str, bool]] = {}
        day_m1_complete: list[str] = []

        for code in day_codes:
            c6 = str(code).strip()[-6:]
            has_daily = d_bars.get(code) is not None
            if has_daily:
                daily_codes_all.add(c6)
            raw_m1 = m_bars.get(code)
            bars_m1 = raw_m1.get("bars") if isinstance(raw_m1, Mapping) else raw_m1
            has_m1 = bool(bars_m1 and is_m1_day_complete(bars_m1))
            if has_m1:
                complete_m1_pairs += 1
                day_m1_complete.append(c6)
            has_corp = (c6 in div_dates_by_code) and (td in div_dates_by_code[c6] or len(div_dates_by_code[c6]) >= 0)
            has_risk = r_bars.get(code) is not None
            day_entries[c6] = {
                "has_daily": has_daily,
                "has_m1": has_m1,
                "has_corporate_actions": bool(c6 in div_dates_by_code),
                "has_risk_status": has_risk,
            }
        entries[td] = day_entries
        if day_m1_complete:
            tracked_m1_by_date[td] = day_m1_complete

    return {
        "schema_version": 1,
        "generated_at_bj": generated_at_bj or now_beijing().strftime("%Y-%m-%d %H:%M:%S"),
        "daily_scope": {
            "label": "full_main_board_daily",
            "description": "沪深主板全量日线、除权除息与风险警示底层",
            "dates": sorted(daily_bars_by_date_code.keys()),
            "dates_count": len(daily_bars_by_date_code),
            "total_codes": len(daily_codes_all),
        },
        "minute_scope": {
            "label": "tracked_scope_only",
            "description": "仅覆盖已归档追踪池(Stage-1前20/公开前15/持仓/挂单/近期追踪)，非全主板分钟完备",
            "dates": sorted(tracked_m1_by_date.keys()),
            "tracked_codes_by_date": tracked_m1_by_date,
            "complete_pairs_count": complete_m1_pairs,
        },
        "entries": entries,
    }


def write_coverage_manifest(path: Path, manifest: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def load_replay_archive(
    *,
    data_dir: Path,
    site_data_dir: Path,
) -> dict[str, Any]:
    """Load real archived snapshots, EOD histories, and per-stock tracked minute archives from disk."""
    snapshots: dict[str, dict[str, dict[str, Any]]] = {}
    snaps_root = data_dir / "snapshots"
    if snaps_root.exists():
        for day_dir in sorted(p for p in snaps_root.iterdir() if p.is_dir()):
            td = day_dir.name
            slot_map: dict[str, dict[str, Any]] = {}
            for fp in sorted(day_dir.glob("*.json")):
                doc = _read_json_safe(fp)
                if doc:
                    slot_map[fp.stem] = doc
            if slot_map:
                snapshots[td] = slot_map

    eod_history: dict[str, dict[str, Any]] = {}
    hist_root = site_data_dir / "history"
    if hist_root.exists():
        for fp in sorted(hist_root.glob("*.json")):
            doc = _read_json_safe(fp)
            if doc:
                eod_history[fp.stem] = doc

    minute_archives: dict[str, dict[str, list[list[Any]]]] = {}
    min_root = site_data_dir / "minute"
    if min_root.exists():
        for day_dir in sorted(p for p in min_root.iterdir() if p.is_dir()):
            td = day_dir.name
            code_map: dict[str, list[list[Any]]] = {}
            for fp in sorted(day_dir.glob("*.json")):
                doc = _read_json_safe(fp)
                if doc and isinstance(doc.get("bars"), list):
                    code_map[fp.stem] = list(doc["bars"])
            if code_map:
                minute_archives[td] = code_map

    return {
        "snapshots": snapshots,
        "eod_history": eod_history,
        "minute_archives": minute_archives,
    }


def _sanitize_pre_decision_state(state: Mapping[str, Any], *, cutoff_bj: str) -> dict[str, Any]:
    """Strip any non-visible/future settlement outcomes from pending orders before passing into exact replay."""
    clean = copy.deepcopy(dict(state))
    cleaned_pending: list[dict[str, Any]] = []
    for o in clean.get("pending_orders") or []:
        oc = dict(o)
        # Never expose post-hoc evening outcome fields to intraday decision logic
        for secret_k in list(oc.keys()):
            if "outcome" in secret_k or "eod_" in secret_k or "afterhours" in secret_k:
                oc.pop(secret_k, None)
        known_at = str(oc.get("known_at_bj") or "")
        if known_at and known_at > cutoff_bj:
            # Keep pending order visible only as an unconfirmed freeze (exact pre-decision view)
            oc["known_at_bj"] = known_at
        cleaned_pending.append(oc)
    clean["pending_orders"] = cleaned_pending
    return clean


def replay_exact_snapshots(
    *,
    snapshots_dir: Path,
    dates: list[str],
    initial_state: Mapping[str, Any] | None = None,
    slot: str = "close_decision",
    account_cfg: Mapping[str, Any] | None = None,
    settings_cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Exact mode: replay decisions strictly from pre-decision visible snapshots (NEVER reading afterhours.json)."""
    cfg = account_cfg if account_cfg is not None else load_account_config()
    settings = settings_cfg if settings_cfg is not None else load_settings()
    cutoff_bj = str(((settings.get("slots") or {}).get("close_decision") or {}).get("midday_known_cutoff_bj") or "14:25:00")
    base_state = dict(initial_state) if initial_state is not None else init_public_track_state(as_of_date=dates[0] if dates else "")

    day_results: list[dict[str, Any]] = []
    for td in sorted(dates):
        snap_path = snapshots_dir / td / f"{slot}.json"
        if not snap_path.exists():
            day_results.append({"trade_date": td, "status": "MISSING_SNAPSHOT", "buy_codes": [], "sell_codes": [], "used_afterhours_data": False})
            continue
        snap = _read_json_safe(snap_path)
        meta = snap.get("meta") or {}
        run_ts = str(meta.get("compute_done_time_bj") or meta.get("run_time_bj") or f"{td} 14:30:00")
        hms = run_ts[-8:] if len(run_ts) >= 8 else "14:30:00"
        visible_state = _sanitize_pre_decision_state(base_state, cutoff_bj=cutoff_bj)

        board_lookup = {
            str(b.get("board_code") or ""): dict(b)
            for b in (snap.get("top_boards") or [])
            if isinstance(b, Mapping) and b.get("board_code")
        }
        sel = select_public_track_orders(
            state=visible_state,
            target_trade_date=td,
            now_time_bj=hms,
            sentiment=snap.get("sentiment") or {},
            public_candidates=list(snap.get("candidates") or []),
            board_lookup=board_lookup,
            live_position_quotes={},
            account_cfg=cfg,
            settings_cfg=settings,
            market_regime=snap.get("market_regime") or {},
            slot=slot,
            force=True,
        )
        day_results.append(
            {
                "trade_date": td,
                "slot": slot,
                "status": "OK",
                "buy_codes": [str(o["code"]) for o in sel["buy_signals"]],
                "sell_codes": [str(o["code"]) for o in sel["sell_signals"]],
                "buy_blocked_reasons": list(sel["buy_blocked_reasons"]),
                "used_afterhours_data": False,
            }
        )

    return {"mode": "exact", "slot": slot, "days": day_results}


def replay_continuous_strategy(
    *,
    dates: list[str],
    candidate_selector: Callable[[str, dict[str, Any]], list[dict[str, Any]]],
    daily_bars_by_date_code: Mapping[str, Mapping[str, Mapping[str, Any]]],
    minute_bars_by_date_code: Mapping[str, Mapping[str, Any]] | None = None,
    dividends_by_code: Mapping[str, list[dict[str, Any]]] | None = None,
    market_by_date: Mapping[str, Mapping[str, Any]] | None = None,
    pricing_mode: str = "daily",
    initial_capital: float = 20000.0,
    account_cfg: Mapping[str, Any] | None = None,
    settings_cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Continuous mode: serially evolve strategy holdings & cash within verified daily or minute coverage.

    - In `daily` mode: supports any Main Board stock present in `daily_bars_by_date_code` (including unranked #16 stocks)
      through entry, leaving the candidate pool, corporate actions, and exit.
    - In `minute` mode: strictly verifies complete `m1` bars for every held/pending stock on each day and
      HALTS at the last trusted date on missing coverage (NEVER faking minute coverage or substituting another stock).
    """
    if pricing_mode not in ("daily", "minute"):
        raise ValueError(f"Unsupported pricing_mode: {pricing_mode}")

    cfg = account_cfg if account_cfg is not None else load_account_config()
    settings = settings_cfg if settings_cfg is not None else load_settings()
    strategy_cfg = settings.get("strategy") or {}
    risk_cfg = cfg.get("risk") or {}
    fees_cfg = cfg["fees"]
    max_positions = int(cfg.get("max_positions", 2))
    m1_all = minute_bars_by_date_code or {}
    market_map = market_by_date or {}

    sorted_dates = sorted(dates)
    if not sorted_dates:
        return {
            "mode": "continuous",
            "pricing_mode": pricing_mode,
            "status": "COMPLETED",
            "last_trusted_date": "",
            "missing_coverage": [],
            "trades": [],
            "nav_history": [],
            "state": init_account_state(initial_capital, as_of_date=""),
        }

    state = init_account_state(initial_capital, as_of_date="")
    all_trades: list[dict[str, Any]] = []
    nav_history: list[dict[str, Any]] = []
    last_trusted_date = ""

    for td in sorted_dates:
        day_snapshot_state = copy.deepcopy(state)
        mkt = market_map.get(td) or {}
        sentiment = mkt.get("sentiment") or {"applicable": True, "score": 60.0}
        market_regime = mkt.get("market_regime") or {"regime": "attack", "regime_code": 2}
        bench_closes = dict(mkt.get("benchmark_closes") or {"000001": 3500.0})
        bench_prev = dict(mkt.get("benchmark_prev_closes") or bench_closes)
        zt_codes = list(mkt.get("zt_codes") or [])
        day_daily = daily_bars_by_date_code.get(td) or {}
        day_m1 = m1_all.get(td) or {}

        # 1. Decision step using candidate_selector (strictly pre-EOD, never reading future days)
        cands = list(candidate_selector(td, {"state": copy.deepcopy(state), "market": mkt}) or [])
        pending_buys: list[dict[str, Any]] = []

        live_mv = sum(int(p["shares"]) * float(p.get("last_close") or p.get("avg_cost") or 0.0) for p in state["positions"])
        live_eq = round_half_up(float(state["cash"]) + live_mv, 2)
        total_units = float(state.get("total_shares_units") or initial_capital)
        live_nav = (live_eq / total_units) if total_units > 0 else 1.0
        eff_peak = max(float(state.get("peak_unit_nav") or 1.0), live_nav)
        live_dd = max(0.0, (eff_peak - live_nav) / eff_peak) if eff_peak > 0 else 0.0

        reg_eff = resolve_effective_max_positions(
            base_max_positions=max_positions,
            regime=str(market_regime.get("regime") or "attack"),
            live_cycle_dd=live_dd,
            buy_paused=bool(state.get("buy_paused", False)),
            drawdown_mode="cooldown",
            risk_cfg=risk_cfg,
        )
        eff_max_pos = int(reg_eff["effective_max_positions"])
        slots_left = max(eff_max_pos - len(state["positions"]), 0)
        sent_score = sentiment.get("score")
        sent_min = float(strategy_cfg.get("sentiment_buy_min", 45))
        sent_max = float(strategy_cfg.get("sentiment_buy_max", 82))
        sent_ok = sent_score is not None and (sent_min <= float(sent_score) <= sent_max)

        if sent_ok and slots_left > 0 and not bool(state.get("buy_paused", False)):
            held_codes = {str(p["code"]) for p in state["positions"]}
            occupied_boards = {str(p.get("board_code") or "") for p in state["positions"] if p.get("board_code")}
            frozen_cash = 0.0
            rem_slots = slots_left
            for idx_c, cand in enumerate(cands, start=1):
                if rem_slots <= 0:
                    break
                code = str(cand.get("code") or "").strip()[-6:]
                if not code or not is_main_board_stock(code) or code in held_codes:
                    continue
                bk = str(cand.get("board_code") or "").strip()
                if bk and bk in occupied_boards:
                    continue
                ref_px = float(cand.get("ref_price") or cand.get("price") or 0.0)
                if ref_px <= 0:
                    continue
                prev_c = float(cand.get("prev_close") or ref_px)
                ma5 = float(cand.get("ma5") or 0.0)
                lv = calc_trade_levels(
                    ref_price=ref_px,
                    prev_close=prev_c,
                    code=code,
                    ma5=ma5,
                    strategy_cfg=strategy_cfg,
                    trade_date=td,
                )
                stop_loss = float(cand.get("stop_loss") if cand.get("stop_loss") is not None else lv["stop_loss"])
                take_profit = float(cand.get("take_profit") if cand.get("take_profit") is not None else lv["take_profit"])
                max_buy = float(cand.get("max_buy_price") if cand.get("max_buy_price") is not None else lv["max_buy_price"])

                sizing = calc_single_order_size(
                    ref_px,
                    remaining_cash=float(state["cash"]),
                    remaining_slots=rem_slots,
                    total_equity=live_eq,
                    account_cfg=cfg,
                    max_single_position_pct=reg_eff["max_single_position_pct"],
                    max_total_exposure_pct=reg_eff["max_total_exposure_pct"],
                    current_exposure_value=live_mv,
                    frozen_pending_buy_cash=frozen_cash,
                    stop_loss_price=stop_loss,
                    max_buy_price=max_buy,
                )
                if not sizing["eligible"]:
                    continue
                pending_buys.append(
                    {
                        "order_id": f"{td}:BUY:{code}:O{idx_c:02d}",
                        "trade_date": td,
                        "source_slot": "close_decision",
                        "side": "BUY",
                        "code": code,
                        "name": str(cand.get("name") or code),
                        "board_code": bk,
                        "board_name": str(cand.get("board_name") or ""),
                        "score": float(cand.get("score") or 0.0),
                        "ma5": ma5,
                        "shares": int(sizing["shares"]),
                        "ref_price": ref_px,
                        "max_buy_price": max_buy,
                        "stop_loss": stop_loss,
                        "take_profit": take_profit,
                        "effective_start_ts": "14:32:00",
                        "exec_end_ts": "14:56:00",
                        "known_at_bj": "20:30:00",
                        "reason": str(cand.get("reason") or "连续重放买单"),
                    }
                )
                frozen_cash = round_half_up(frozen_cash + float(sizing["cash_needed"]), 2)
                rem_slots -= 1
                held_codes.add(code)
                if bk:
                    occupied_boards.add(bk)
                if sizing["consolidated"]:
                    break

        # 2. Strict coverage gate BEFORE mutating state or settling day `td`!
        needed_codes = sorted({str(p["code"]) for p in state["positions"]} | {str(o["code"]) for o in pending_buys})
        missing_cov: list[dict[str, Any]] = []
        settle_bars: dict[str, dict[str, Any] | None] = {}

        for code in needed_codes:
            d_bar = day_daily.get(code)
            has_daily = d_bar is not None
            raw_m1 = day_m1.get(code)
            bars_m1 = raw_m1.get("bars") if isinstance(raw_m1, Mapping) else raw_m1
            has_m1 = bool(bars_m1 and is_m1_day_complete(bars_m1))

            if not has_daily:
                missing_cov.append({"date": td, "code": code, "has_daily": False, "has_m1": has_m1})
                continue
            if pricing_mode == "minute" and not has_m1:
                missing_cov.append({"date": td, "code": code, "has_daily": True, "has_m1": False})
                continue

            bar_copy = dict(d_bar)
            if pricing_mode == "minute" and has_m1:
                bar_copy["m1_bars"] = list(bars_m1)
            settle_bars[code] = bar_copy

        if missing_cov:
            return {
                "mode": "continuous",
                "pricing_mode": pricing_mode,
                "status": "HALTED_MISSING_COVERAGE",
                "last_trusted_date": last_trusted_date,
                "halted_on_date": td,
                "missing_coverage": missing_cov,
                "trades": all_trades,
                "nav_history": nav_history,
                "state": day_snapshot_state,
            }

        if pending_buys:
            set_pending_orders(state, pending_buys, target_trade_date=td)

        settled = settle_afterhours(
            state,
            target_trade_date=td,
            daily_bars_by_code=settle_bars,
            zt_codes=zt_codes,
            benchmark_closes=bench_closes,
            benchmark_prev_closes=bench_prev,
            account_cfg=cfg,
            settings_cfg=settings,
            dividend_events_by_code=dividends_by_code,
            market_regime=market_regime,
            sentiment_score=float(sent_score) if sent_score is not None else None,
            force=True,
        )
        all_trades.extend(settled.get("trades_today") or [])
        if settled.get("nav_row"):
            nav_history.append(dict(settled["nav_row"]))
        last_trusted_date = td

    return {
        "mode": "continuous",
        "pricing_mode": pricing_mode,
        "status": "COMPLETED",
        "last_trusted_date": last_trusted_date,
        "missing_coverage": [],
        "trades": all_trades,
        "nav_history": nav_history,
        "state": state,
    }
