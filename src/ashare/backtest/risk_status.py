"""Three-flag independent risk-warning state machine & full-date multi-universe dataset quality gate.

Decouples:
  - `buy_risk_flag`: 0=NORMAL_CONFIRMED, 1=WARNING_CONFIRMED, 2=RISK_UNKNOWN (governs new buys/add-ons ONLY)
  - `price_limit_flag`: 0=STANDARD_10PCT, 1=ST_5PCT_CONFIRMED, 2=LIMIT_UNKNOWN (governs existing-holding limits ONLY)

Never silently applies ±5% ST price limits to existing holdings in `RISK_UNKNOWN`!
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from ashare.calendar import TradingCalendar
from ashare.sources.http_client import fetch_json
from ashare.sources.market import is_main_board_stock, round_half_up

FLAG_OFF = 0
FLAG_ON = 1
FLAG_UNKNOWN = 2

BUY_RISK_NORMAL = 0
BUY_RISK_WARNING = 1
BUY_RISK_UNKNOWN = 2

PRICE_LIMIT_STANDARD_10PCT = 0
PRICE_LIMIT_ST_5PCT = 1
PRICE_LIMIT_UNKNOWN = 2

# Canonical bar flags bitmask shared across Python & JS (backward compatible with bits 0 & 1!)
BAR_FLAG_TRADABLE = 1
BAR_FLAG_LIMIT_ST_5PCT = 2
BAR_FLAG_BUY_RISK_WARNING = 4
BAR_FLAG_BUY_RISK_UNKNOWN = 8
BAR_FLAG_LIMIT_UNKNOWN = 16

ALL_RISK_FLAGS: tuple[str, ...] = ("delist_risk_warning", "other_risk_warning", "delisting_period")

_CNINFO_KEYWORDS: tuple[str, ...] = (
    "被实施退市风险警示",
    "被实施其他风险警示",
    "撤销退市风险警示",
    "撤销其他风险警示",
    "撤销风险警示",
    "进入退市整理期",
)

_HINT_NOISE_RE = re.compile(
    r"(可能被实施|风险提示|提示性公告|进展公告|问询函|回复公告|核查公告|申请撤销(?!.*(?:同意|核准|复牌|实施|撤销.*警示.*公告)))"
)
_REVOKE_DELIST_RE = re.compile(r"撤销退市风险警示")
_REVOKE_OTHER_RE = re.compile(r"撤销其他风险警示")
_REVOKE_BOTH_RE = re.compile(r"撤销(?:公司股票)?(?:交易)?风险警示")
_IMPL_DELIST_RE = re.compile(r"(?:被实施|继续实施|叠加实施|实施)退市风险警示")
_IMPL_OTHER_RE = re.compile(r"(?:被实施|继续实施|叠加实施|实施)其他风险警示")
_DELIST_PERIOD_RE = re.compile(r"(?:进入退市整理期|退市整理期开始|退市整理期交易|终止上市)")
_BENCHMARK_CODES_REQUIRED: tuple[str, ...] = ("000001", "000300", "399001", "399006", "000688")


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "" or val == "-":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _next_trading_day(cal: TradingCalendar | None, ymd: str) -> str:
    if not ymd:
        return ""
    if cal is None:
        return ymd
    for d in getattr(cal, "_days", ()):
        if d > ymd:
            return d
    return ymd


def parse_cninfo_announcement_to_events(
    *,
    code: str,
    title: str,
    ann_date: str,
    next_trading_day: str = "",
    source: str = "cninfo",
    announcement_id: str = "",
) -> list[dict[str, Any]]:
    """Parse one CNINFO risk-warning announcement title into structured 3-flag state transition events.

    Correctly parses compound announcements (e.g. 000793: '关于撤销退市风险警示并继续实施其他风险警示暨复牌的公告')
    into BOTH a delist_risk_warning REVOKE event AND an other_risk_warning IMPLEMENT event.
    """
    c6 = str(code or "").strip()[-6:]
    t = str(title or "").strip()
    ad = str(ann_date or "").strip()[:10]
    if not c6 or not t or not ad:
        return []
    if _HINT_NOISE_RE.search(t) and "继续实施" not in t and "暨复牌" not in t and "撤销" not in t:
        return []
    # Skip pure pre-warning / application-without-approval hints
    if ("可能被实施" in t or "风险提示" in t) and ("暨复牌" not in t) and ("继续实施" not in t) and ("撤销" not in t):
        return []
    if "申请撤销" in t and ("同意" not in t and "核准" not in t and "暨复牌" not in t):
        return []

    eff_d = str(next_trading_day or ad).strip()[:10]
    events: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def _add(flag: str, action: str) -> None:
        key = (flag, action)
        if key in seen:
            return
        seen.add(key)
        ev_id = f"{source}:{announcement_id or ad}:{c6}:{flag}:{action}"
        events.append(
            {
                "event_id": ev_id,
                "code": c6,
                "flag": flag,
                "action": action,
                "effective_date": eff_d,
                "end_date": "",
                "announcement_date": ad,
                "first_seen_at": ad,
                "source": source,
                "revision_type": "as_reported",
                "supersedes_event_id": "",
                "title": t[:160],
            }
        )

    has_specific = False
    if _REVOKE_DELIST_RE.search(t):
        _add("delist_risk_warning", "REVOKE")
        has_specific = True
    if _REVOKE_OTHER_RE.search(t):
        _add("other_risk_warning", "REVOKE")
        has_specific = True
    if _IMPL_DELIST_RE.search(t):
        _add("delist_risk_warning", "IMPLEMENT")
        has_specific = True
    if _IMPL_OTHER_RE.search(t):
        _add("other_risk_warning", "IMPLEMENT")
        has_specific = True
    if _DELIST_PERIOD_RE.search(t):
        _add("delisting_period", "IMPLEMENT")
        has_specific = True

    if (not has_specific) and _REVOKE_BOTH_RE.search(t) and ("继续实施" not in t) and ("部分撤销" not in t):
        _add("delist_risk_warning", "REVOKE")
        _add("other_risk_warning", "REVOKE")

    return events


def fetch_cninfo_risk_warning_events(
    sess,
    *,
    start_date: str,
    end_date: str,
    cal: TradingCalendar | None = None,
    cache_path: Path | None = None,
    max_pages_per_keyword: int = 25,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch market-wide SH+SZ Main Board ST/*ST/delisting announcements from CNINFO with disk caching."""
    if cache_path is not None and cache_path.exists():
        try:
            doc = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("events_by_code"), dict):
                return doc["events_by_code"]
        except Exception:  # noqa: BLE001
            pass

    # Look back 400 calendar days before start_date to capture pre-window active ST/*ST states!
    lb_start = (date.fromisoformat(start_date) - timedelta(days=400)).isoformat()
    se_date = f"{lb_start}~{end_date}"
    events_by_code: dict[str, list[dict[str, Any]]] = {}
    seen_ids: set[str] = set()
    bj_tz = timezone(timedelta(hours=8))

    for kw in _CNINFO_KEYWORDS:
        for page in range(1, max_pages_per_keyword + 1):
            payload, _ = fetch_json(
                "https://www.cninfo.com.cn/new/hisAnnouncement/query",
                method="POST",
                data={
                    "pageNum": str(page),
                    "pageSize": "30",
                    "column": "szse",
                    "tabName": "fulltext",
                    "plate": "",
                    "stock": "",
                    "searchkey": kw,
                    "secid": "",
                    "category": "",
                    "trade": "",
                    "seDate": se_date,
                    "sortName": "",
                    "sortType": "",
                    "isHLtitle": "false",
                },
                headers={
                    "Referer": "https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search",
                    "X-Requested-With": "XMLHttpRequest",
                },
                session=sess,
                timeout=12.0,
                retries=2,
                min_interval_sec=0.05,
                jitter_max_sec=0.05,
            )
            anns = (payload or {}).get("announcements") or []
            if not anns:
                break
            for item in anns:
                c6 = str(item.get("secCode") or "").strip()[-6:]
                if not is_main_board_stock(c6):
                    continue
                title = str(item.get("announcementTitle") or "").replace("<em>", "").replace("</em>", "").strip()
                ts_ms = item.get("announcementTime")
                if not ts_ms:
                    continue
                try:
                    ad = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=bj_tz).strftime("%Y-%m-%d")
                except Exception:  # noqa: BLE001
                    continue
                ann_id = str(item.get("announcementId") or "")
                eff_d = _next_trading_day(cal, ad)
                for ev in parse_cninfo_announcement_to_events(
                    code=c6,
                    title=title,
                    ann_date=ad,
                    next_trading_day=eff_d,
                    announcement_id=ann_id,
                ):
                    if ev["event_id"] not in seen_ids:
                        seen_ids.add(ev["event_id"])
                        events_by_code.setdefault(c6, []).append(ev)
            if not (payload or {}).get("hasMore") or len(anns) < 30:
                break

    for c6 in events_by_code:
        events_by_code[c6].sort(key=lambda e: (e["effective_date"], e["first_seen_at"], e["action"]))

    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_name(f"{cache_path.name}.tmp")
        tmp.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "lookback_start": lb_start,
                    "end_date": end_date,
                    "events_by_code": events_by_code,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, cache_path)
    return events_by_code


def _has_reliable_10pct_move(bar: Mapping[str, Any] | None) -> bool:
    if not bar:
        return False
    pc = _safe_float(bar.get("preclose"))
    if pc <= 0:
        return False
    hi = _safe_float(bar.get("high") or bar.get("close"))
    lo = _safe_float(bar.get("low") or bar.get("close"))
    cl = _safe_float(bar.get("close"))
    for px in (hi, lo, cl):
        if px > 0 and abs(px / pc - 1.0) > 0.056:
            return True
    return False


def _detect_confirmed_5pct_st_dates(
    code: str,
    daily_bars: Mapping[str, Mapping[str, Any]],
    *,
    st_change_date: str = "2026-07-06",
) -> set[str]:
    if not is_main_board_stock(code):
        return set()
    five_pct_dates: list[str] = []
    for d in sorted(daily_bars.keys()):
        if d >= st_change_date:
            continue
        b = daily_bars[d]
        if int(b.get("tradestatus", 1)) != 1:
            continue
        pc = _safe_float(b.get("preclose"))
        cl = _safe_float(b.get("close"))
        hi = _safe_float(b.get("high"))
        lo = _safe_float(b.get("low"))
        if pc <= 0 or cl <= 0:
            continue
        up5 = round_half_up(pc * 1.05, 2)
        dn5 = round_half_up(pc * 0.95, 2)
        if (abs(cl - up5) <= 0.01 and abs(hi - up5) <= 0.01) or (abs(cl - dn5) <= 0.01 and abs(lo - dn5) <= 0.01):
            five_pct_dates.append(d)
    if len(five_pct_dates) < 3:
        return set()
    lo_d, hi_d = five_pct_dates[0], five_pct_dates[-1]
    return {d for d in daily_bars if lo_d <= d <= hi_d and d < st_change_date}


def resolve_daily_risk_states(
    code: str,
    trading_days: list[str],
    *,
    events: list[Mapping[str, Any]] | None = None,
    initial_flags: Mapping[str, int] | None = None,
    current_name: str = "",
    delist_date: str = "",
    daily_bars: Mapping[str, Mapping[str, Any]] | None = None,
    st_change_date: str = "2026-07-06",
    view_mode: str = "revised",
) -> dict[str, dict[str, int]]:
    """Resolve daily 3-flag risk warnings & decoupled (buy_risk_flag, price_limit_flag, bar_flags_mask).

    - `view_mode="as_reported"`: point-in-time view using only events with `first_seen_at <= td` and original reports.
    - `view_mode="revised"`: applies `CORRECTION` events superseding prior `supersedes_event_id`.
    """
    if view_mode not in ("revised", "as_reported"):
        raise ValueError(f"Unsupported view_mode: {view_mode}")

    c6 = str(code or "").strip()[-6:]
    sorted_days = sorted(trading_days)
    if not sorted_days:
        return {}
    first_day = sorted_days[0]
    bars_map = daily_bars or {}

    raw_events = [dict(e) for e in (events or []) if e]
    # Build effective event list under revised vs as_reported view
    if view_mode == "revised":
        superseded_ids = {
            str(e.get("supersedes_event_id") or "")
            for e in raw_events
            if str(e.get("action") or "").upper() == "CORRECTION" and e.get("supersedes_event_id")
        }
        active_events: list[dict[str, Any]] = []
        for e in raw_events:
            eid = str(e.get("event_id") or "")
            if eid and eid in superseded_ids:
                continue
            act = str(e.get("action") or "").upper()
            if act == "CORRECTION":
                e_norm = dict(e)
                e_norm["action"] = str(e.get("corrected_action") or "IMPLEMENT").upper()
                active_events.append(e_norm)
            else:
                active_events.append(e)
    else:
        active_events = [
            dict(e)
            for e in raw_events
            if str(e.get("action") or "").upper() != "CORRECTION" and str(e.get("revision_type") or "as_reported") != "revised"
        ]

    active_events.sort(key=lambda e: (str(e.get("effective_date") or ""), str(e.get("first_seen_at") or ""), str(e.get("action") or "")))

    # Infer initial flags before first_day cleanly
    if initial_flags is not None:
        cur_flags = {f: int(initial_flags.get(f, FLAG_OFF)) for f in ALL_RISK_FLAGS}
    else:
        cur_flags = {f: FLAG_OFF for f in ALL_RISK_FLAGS}
        # If a flag's first known event is REVOKE on or after first_day, it MUST have been ON before first_day!
        first_ev_by_flag: dict[str, dict[str, Any]] = {}
        for ev in active_events:
            fl = str(ev.get("flag") or "")
            if fl in cur_flags and fl not in first_ev_by_flag:
                first_ev_by_flag[fl] = ev
        for fl, ev in first_ev_by_flag.items():
            if str(ev.get("action") or "").upper() == "REVOKE":
                cur_flags[fl] = FLAG_ON

        # If stock is currently ST/delisted with ZERO events explaining its start, mark UNKNOWN honestly (NOT blind 13-month ON!)
        upper_name = str(current_name or "").upper()
        cur_has_star_st = "*ST" in upper_name
        cur_has_st = ("ST" in upper_name) and (not cur_has_star_st)
        cur_has_delist = ("退" in str(current_name or "")) or bool(delist_date)
        if not active_events:
            if cur_has_star_st:
                cur_flags["delist_risk_warning"] = FLAG_UNKNOWN
            if cur_has_st:
                cur_flags["other_risk_warning"] = FLAG_UNKNOWN
            if cur_has_delist:
                cur_flags["delisting_period"] = FLAG_UNKNOWN

    # Apply pre-window events (effective_date < first_day)
    in_window_events: list[dict[str, Any]] = []
    for ev in active_events:
        fl = str(ev.get("flag") or "")
        eff_d = str(ev.get("effective_date") or "")
        act = str(ev.get("action") or "").upper()
        if fl not in cur_flags or not eff_d:
            continue
        if eff_d < first_day:
            if act == "IMPLEMENT":
                cur_flags[fl] = FLAG_ON
            elif act == "REVOKE":
                cur_flags[fl] = FLAG_OFF
        else:
            in_window_events.append(ev)

    confirmed_5pct_dates = _detect_confirmed_5pct_st_dates(c6, bars_map, st_change_date=st_change_date)

    # Pre-index in-window events by effective_date
    evs_by_date: dict[str, list[dict[str, Any]]] = {}
    for ev in in_window_events:
        evs_by_date.setdefault(str(ev["effective_date"]), []).append(ev)

    # Also handle post-hoc as_reported cutoff: only apply events with first_seen_at <= td!
    out: dict[str, dict[str, int]] = {}
    # Track pending delayed-visibility events in as_reported mode
    state_flags = dict(cur_flags)
    for td in sorted_days:
        for ev in evs_by_date.get(td, ()):
            if view_mode == "as_reported":
                fseen = str(ev.get("first_seen_at") or "")
                if fseen and fseen > td:
                    continue
            fl = str(ev.get("flag") or "")
            act = str(ev.get("action") or "").upper()
            if act == "IMPLEMENT":
                state_flags[fl] = FLAG_ON
            elif act == "REVOKE":
                state_flags[fl] = FLAG_OFF

        # Local day view (may confirm 5%-limit ST before 2026-07-06 from market price evidence)
        d_delist = state_flags["delist_risk_warning"]
        d_other = state_flags["other_risk_warning"]
        d_delist_p = state_flags["delisting_period"]
        if td in confirmed_5pct_dates and d_delist != FLAG_ON and d_other != FLAG_ON:
            d_other = FLAG_ON

        any_on = (d_delist == FLAG_ON) or (d_other == FLAG_ON) or (d_delist_p == FLAG_ON)
        any_unk = (d_delist == FLAG_UNKNOWN) or (d_other == FLAG_UNKNOWN) or (d_delist_p == FLAG_UNKNOWN)

        if any_on:
            buy_risk = BUY_RISK_WARNING
        elif any_unk:
            buy_risk = BUY_RISK_UNKNOWN
        else:
            buy_risk = BUY_RISK_NORMAL

        # Strictly decoupled price_limit_flag (for existing holdings!)
        bar_td = bars_map.get(td)
        if td >= st_change_date:
            # Post-2026-07-06 Main Board ST & normal stocks BOTH use ±10% (unless delisting_period special case)
            price_limit = PRICE_LIMIT_STANDARD_10PCT
        else:
            if d_delist == FLAG_ON or d_other == FLAG_ON or td in confirmed_5pct_dates:
                price_limit = PRICE_LIMIT_ST_5PCT
            elif buy_risk == BUY_RISK_NORMAL:
                price_limit = PRICE_LIMIT_STANDARD_10PCT
            else:
                # RISK_UNKNOWN before 2026-07-06: NEVER silently apply 5% ST!
                # Use 10% ONLY if bar proves >5.6% move; otherwise LIMIT_UNKNOWN (pending_review)
                price_limit = PRICE_LIMIT_STANDARD_10PCT if _has_reliable_10pct_move(bar_td) else PRICE_LIMIT_UNKNOWN

        mask = 0
        if price_limit == PRICE_LIMIT_ST_5PCT:
            mask |= BAR_FLAG_LIMIT_ST_5PCT
        elif price_limit == PRICE_LIMIT_UNKNOWN:
            mask |= BAR_FLAG_LIMIT_UNKNOWN
        if buy_risk == BUY_RISK_WARNING:
            mask |= BAR_FLAG_BUY_RISK_WARNING
        elif buy_risk == BUY_RISK_UNKNOWN:
            mask |= BAR_FLAG_BUY_RISK_UNKNOWN

        out[td] = {
            "delist_risk_warning": d_delist,
            "other_risk_warning": d_other,
            "delisting_period": d_delist_p,
            "buy_risk_flag": buy_risk,
            "price_limit_flag": price_limit,
            "bar_flags_mask": mask,
        }
    return out


def validate_dataset_coverage_and_integrity(
    *,
    trading_days: list[str],
    raw_bars: Mapping[str, Mapping[str, Mapping[str, Any]]],
    benchmarks: Mapping[str, Mapping[str, Mapping[str, Any]]],
    ipo_dates: Mapping[str, str],
    delist_dates: Mapping[str, str] | None = None,
    required_holding_codes: set[str] | None = None,
    min_trading_ratio: float = 0.70,
    max_missing_ratio: float = 0.005,
) -> dict[str, Any]:
    """Full-date multi-universe quality gate catching flat/unclosed days, repeated benchmark closes, and missing holding bars."""
    errors: list[str] = []
    delist_map = delist_dates or {}
    req_holdings = {str(c).strip()[-6:] for c in (required_holding_codes or set()) if c}
    all_codes = sorted(raw_bars.keys())
    mb_codes = [c for c in all_codes if is_main_board_stock(c)]
    first_bar_by_code = {c: min(dmap.keys()) for c, dmap in raw_bars.items() if dmap}

    prev_bench_closes: dict[str, float] = {}
    daily_stats: list[dict[str, Any]] = []

    for td in sorted(trading_days):
        # 1. Validate all 5 benchmarks on td (present, close > 0, no all-5 flat zero-amount future/unclosed bar!)
        bench_missing: list[str] = []
        same_as_prev_cnt = 0
        zero_amt_cnt = 0
        for bc in _BENCHMARK_CODES_REQUIRED:
            bbar = (benchmarks.get(bc) or {}).get(td)
            bcl = _safe_float((bbar or {}).get("close"))
            bamt = _safe_float((bbar or {}).get("amount"))
            if bbar is None or bcl <= 0:
                bench_missing.append(bc)
            else:
                if bc in prev_bench_closes and abs(bcl - prev_bench_closes[bc]) <= 1e-6:
                    same_as_prev_cnt += 1
                if bamt <= 0:
                    zero_amt_cnt += 1
                prev_bench_closes[bc] = bcl
        if bench_missing:
            errors.append(f"{td}: 基准指数缺失有效收盘价 ({','.join(bench_missing)})")
        elif same_as_prev_cnt == len(_BENCHMARK_CODES_REQUIRED) and zero_amt_cnt >= 2:
            errors.append(f"{td}: 五大基准指数全线零波动且成交额归零，疑似未收盘或重复前日收盘污染")

        # 2. Classify Main Board & Full Breadth universes against expected active denominators
        def _classify_universe(codes: list[str]) -> dict[str, int]:
            c_trading = c_susp = c_not_listed = c_delisted = c_missing = 0
            for c in codes:
                ipo = str(ipo_dates.get(c) or first_bar_by_code.get(c) or "")
                dl = str(delist_map.get(c) or "")
                if ipo and td < ipo:
                    c_not_listed += 1
                    continue
                if dl and td > dl:
                    c_delisted += 1
                    continue
                bar = (raw_bars.get(c) or {}).get(td)
                if bar is None:
                    c_missing += 1
                elif int(bar.get("tradestatus", 1)) == 1 and _safe_float(bar.get("volume")) > 0:
                    c_trading += 1
                else:
                    c_susp += 1
            expected_active = len(codes) - c_not_listed - c_delisted
            return {
                "total": len(codes),
                "expected_active": expected_active,
                "trading": c_trading,
                "suspended": c_susp,
                "not_listed": c_not_listed,
                "delisted": c_delisted,
                "missing": c_missing,
            }

        mb_stat = _classify_universe(mb_codes)
        br_stat = _classify_universe(all_codes)

        for label, st in (("沪深主板", mb_stat), ("全市场广度", br_stat)):
            exp_n = st["expected_active"]
            if exp_n <= 0:
                continue
            miss_ratio = st["missing"] / exp_n
            trade_ratio = st["trading"] / exp_n
            if st["missing"] > max(1, int(exp_n * max_missing_ratio)):
                errors.append(f"{td}: {label}缺失行情过多 ({st['missing']}/{exp_n}, {miss_ratio*100:.2f}%)")
            if trade_ratio < min_trading_ratio:
                errors.append(
                    f"{td}: {label}有效交易覆盖率过低 ({st['trading']}/{exp_n}={trade_ratio*100:.1f}% < {min_trading_ratio*100:.0f}%)，疑似盘中未收盘或全量停牌污染"
                )

        # 3. Verify every required holding / carry_over stock has an explicit bar on td
        for hc in sorted(req_holdings):
            f_bar = first_bar_by_code.get(hc, "")
            dl = str(delist_map.get(hc) or "")
            if f_bar and td >= f_bar and (not dl or td <= dl):
                if (raw_bars.get(hc) or {}).get(td) is None:
                    errors.append(f"{td}: 持仓/跨月接续股 {hc} 缺失当日行情")

        daily_stats.append({"trade_date": td, "main_board": mb_stat, "breadth": br_stat})

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "days_checked": len(daily_stats),
        "daily_stats": daily_stats,
    }
