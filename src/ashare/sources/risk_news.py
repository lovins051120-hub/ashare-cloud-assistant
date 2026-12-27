"""Targeted Stage 2 risk screening (announcements, unlock, pre-loss), LHB, margin, dividends, and fast news."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import re
from typing import Any, Iterable

from ashare.config import BEIJING_TZ, now_beijing
from ashare.sources.http_client import HttpFetchError, fetch_json
from ashare.sources.market import _safe_float, _safe_int

DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"

ANNOUNCEMENT_RISK_KEYWORDS: tuple[str, ...] = (
    "减持",
    "立案",
    "立案调查",
    "行政处罚",
    "终止上市",
    "退市风险",
    "实施退市",
)
ANNOUNCEMENT_WHITELIST_PHRASES: tuple[str, ...] = (
    "期限届满未减持",
    "未减持",
    "终止减持",
    "提前终止减持",
    "承诺不减持",
    "不减持承诺",
    "取消减持",
)
PRELOSS_PREDICT_TYPES: frozenset[str] = frozenset({"首亏", "续亏", "略减", "预亏"})

MAJOR_NEWS_KEYWORDS: tuple[str, ...] = (
    "央行",
    "证监会",
    "国务院",
    "国常会",
    "政治局",
    "降准",
    "降息",
    "印花税",
    "关税",
    "美联储",
    "GDP",
    "CPI",
    "PMI",
    "半导体",
    "芯片",
    "算力",
    "人工智能",
    "AI",
    "华为",
    "光刻机",
    "并购重组",
    "退市",
    "量化",
)

_CNINFO_ORG_CACHE: dict[str, str] | None = None


def match_announcement_risk(title: str) -> str | None:
    """Return matched risk keyword if an announcement title signals a hard risk (with whitelist exemption)."""
    t = str(title or "").strip()
    if not t:
        return None
    for kw in ANNOUNCEMENT_RISK_KEYWORDS:
        if kw in t:
            if kw == "减持" and any(w in t for w in ANNOUNCEMENT_WHITELIST_PHRASES):
                continue
            return kw
    return None


def _get_cninfo_org_map() -> dict[str, str]:
    """Lazily fetch CNINFO public code -> orgId mapping (covers SH+SZ A-shares)."""
    global _CNINFO_ORG_CACHE
    if _CNINFO_ORG_CACHE is not None:
        return _CNINFO_ORG_CACHE
    payload, _ = fetch_json(
        "https://www.cninfo.com.cn/new/data/szse_stock.json",
        headers={"Referer": "https://www.cninfo.com.cn/"},
        timeout=15.0,
    )
    mapping: dict[str, str] = {}
    for row in payload.get("stockList") or []:
        code = str(row.get("code", "")).strip()
        org_id = str(row.get("orgId", "")).strip()
        if code and org_id:
            mapping[code] = org_id
    _CNINFO_ORG_CACHE = mapping
    return mapping


def fetch_stock_announcements_em(
    code: str,
    *,
    as_of_date: str,
    lookback_days: int = 30,
) -> list[dict[str, Any]]:
    """Fetch complete recent announcements for one stock via Eastmoney stock_list (no orgId required)."""
    c = str(code).strip()[-6:]
    cutoff = (date.fromisoformat(as_of_date) - timedelta(days=lookback_days)).isoformat()
    payload, _ = fetch_json(
        "https://np-anotice-stock.eastmoney.com/api/security/ann",
        params={
            "sr": -1,
            "page_size": 50,
            "page_index": 1,
            "ann_type": "A",
            "client_source": "web",
            "stock_list": c,
            "f_node": 0,
            "s_node": 0,
        },
        headers={"Referer": "https://data.eastmoney.com/"},
    )
    raw_list = (payload.get("data") or {}).get("list") or []
    out: list[dict[str, Any]] = []
    for item in raw_list:
        nd = str(item.get("notice_date") or "")[:10]
        if nd and nd < cutoff:
            continue
        title = str(item.get("title") or "").strip()
        risk_kw = match_announcement_risk(title)
        out.append(
            {
                "code": c,
                "notice_date": nd,
                "title": title,
                "risk_hit": risk_kw is not None,
                "risk_keyword": risk_kw or "",
                "source": "eastmoney",
            }
        )
    return out


def fetch_stock_announcements_cninfo(
    code: str,
    *,
    as_of_date: str,
    lookback_days: int = 30,
) -> list[dict[str, Any]]:
    """Backup per-stock announcement query via CNINFO with code->orgId lookup."""
    c = str(code).strip()[-6:]
    cutoff = (date.fromisoformat(as_of_date) - timedelta(days=lookback_days)).isoformat()
    org_map = _get_cninfo_org_map()
    org_id = org_map.get(c, "")
    stock_param = f"{c},{org_id}" if org_id else ""
    column = "sse" if c.startswith("6") else "szse"
    payload, _ = fetch_json(
        "https://www.cninfo.com.cn/new/hisAnnouncement/query",
        method="POST",
        data={
            "pageNum": 1,
            "pageSize": 30,
            "column": column,
            "tabName": "fulltext",
            "plate": "",
            "stock": stock_param,
            "searchkey": "" if stock_param else c,
            "secid": "",
            "category": "",
            "trade": "",
            "seDate": f"{cutoff}~{as_of_date}",
            "sortName": "",
            "sortType": "",
            "isHLtitle": "false",
        },
        headers={
            "Referer": "https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search",
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    out: list[dict[str, Any]] = []
    for item in payload.get("announcements") or []:
        sec_code = str(item.get("secCode") or "").strip()
        if sec_code and sec_code != c:
            continue
        raw_ts = item.get("announcementTime")
        if isinstance(raw_ts, (int, float)) and raw_ts > 1e11:
            nd = datetime.fromtimestamp(raw_ts / 1000.0, tz=BEIJING_TZ).strftime("%Y-%m-%d")
        else:
            nd = str(raw_ts or "")[:10]
        if nd and nd < cutoff:
            continue
        title = str(item.get("announcementTitle") or "").strip()
        risk_kw = match_announcement_risk(title)
        out.append(
            {
                "code": c,
                "notice_date": nd,
                "title": title,
                "risk_hit": risk_kw is not None,
                "risk_keyword": risk_kw or "",
                "source": "cninfo",
            }
        )
    return out


def _in_filter(codes: Iterable[str]) -> str:
    quoted = ",".join(f'"{str(c).strip()[-6:]}"' for c in sorted(set(codes)) if str(c).strip())
    return f"(SECURITY_CODE in ({quoted}))"


def fetch_unlock_risk_batch(
    codes: Iterable[str],
    *,
    as_of_date: str,
    lookahead_days: int = 30,
    min_free_ratio: float = 0.02,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch upcoming restricted-share unlocks for exact candidate codes in 1 request.

    Note: Eastmoney RPT_LIFT_STAGE.FREE_RATIO is a decimal ratio (0.02 == 2%).
    """
    code_list = sorted({str(c).strip()[-6:] for c in codes if str(c).strip()})
    if not code_list:
        return {}
    end_date = (date.fromisoformat(as_of_date) + timedelta(days=lookahead_days)).isoformat()
    filt = f"{_in_filter(code_list)}(FREE_DATE>='{as_of_date}')(FREE_DATE<='{end_date}')"
    payload, _ = fetch_json(
        DATACENTER_URL,
        params={
            "reportName": "RPT_LIFT_STAGE",
            "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,FREE_DATE,FREE_SHARES,FREE_RATIO,TOTAL_RATIO",
            "pageNumber": 1,
            "pageSize": 200,
            "sortColumns": "FREE_DATE",
            "sortTypes": 1,
            "filter": filt,
        },
    )
    rows = ((payload.get("result") or {}).get("data")) or []
    hits: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        code = str(row.get("SECURITY_CODE") or "").strip()
        free_ratio = _safe_float(row.get("FREE_RATIO"))
        if free_ratio >= min_free_ratio:
            hits.setdefault(code, []).append(
                {
                    "code": code,
                    "free_date": str(row.get("FREE_DATE") or "")[:10],
                    "free_ratio": free_ratio,
                    "free_ratio_pct": round(free_ratio * 100.0, 2),
                }
            )
    return hits


def fetch_preloss_risk_batch(
    codes: Iterable[str],
    *,
    as_of_date: str,
    lookback_days: int = 180,
) -> dict[str, dict[str, Any]]:
    """Fetch recent earnings forecasts in 1 request and evaluate ONLY each stock's latest REPORT_DATE."""
    code_list = sorted({str(c).strip()[-6:] for c in codes if str(c).strip()})
    if not code_list:
        return {}
    cutoff = (date.fromisoformat(as_of_date) - timedelta(days=lookback_days)).isoformat()
    filt = f"{_in_filter(code_list)}(NOTICE_DATE>='{cutoff}')"
    payload, _ = fetch_json(
        DATACENTER_URL,
        params={
            "reportName": "RPT_PUBLIC_OP_NEWPREDICT",
            "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,REPORT_DATE,NOTICE_DATE,PREDICT_TYPE",
            "pageNumber": 1,
            "pageSize": 200,
            "sortColumns": "NOTICE_DATE",
            "sortTypes": -1,
            "filter": filt,
        },
    )
    rows = ((payload.get("result") or {}).get("data")) or []
    latest_by_code: dict[str, dict[str, Any]] = {}
    for row in rows:
        code = str(row.get("SECURITY_CODE") or "").strip()
        if not code:
            continue
        rep_dt = str(row.get("REPORT_DATE") or "")[:10]
        not_dt = str(row.get("NOTICE_DATE") or "")[:10]
        prev = latest_by_code.get(code)
        if prev is None or (rep_dt, not_dt) > (prev["report_date"], prev["notice_date"]):
            latest_by_code[code] = {
                "code": code,
                "report_date": rep_dt,
                "notice_date": not_dt,
                "predict_type": str(row.get("PREDICT_TYPE") or "").strip(),
            }

    hits: dict[str, dict[str, Any]] = {}
    for code, info in latest_by_code.items():
        if info["predict_type"] in PRELOSS_PREDICT_TYPES:
            hits[code] = info
    return hits


def screen_stocks_risk(
    codes: Iterable[str],
    *,
    as_of_date: str,
    ann_lookback_days: int = 30,
    unlock_lookahead_days: int = 30,
    unlock_min_free_ratio: float = 0.02,
    preloss_lookback_days: int = 180,
) -> dict[str, Any]:
    """Run targeted Stage 2 risk screening for <=22 stocks (announcements + unlock + pre-loss)."""
    code_list = sorted({str(c).strip()[-6:] for c in codes if str(c).strip()})
    if not code_list:
        return {"ok": True, "failed_count": 0, "total": 0, "results": {}}

    unlock_hits = fetch_unlock_risk_batch(
        code_list,
        as_of_date=as_of_date,
        lookahead_days=unlock_lookahead_days,
        min_free_ratio=unlock_min_free_ratio,
    )
    preloss_hits = fetch_preloss_risk_batch(
        code_list,
        as_of_date=as_of_date,
        lookback_days=preloss_lookback_days,
    )

    results: dict[str, dict[str, Any]] = {}
    failed_codes: list[str] = []
    for code in code_list:
        reasons: list[str] = []
        ann_ok = False
        anns: list[dict[str, Any]] = []
        try:
            anns = fetch_stock_announcements_em(code, as_of_date=as_of_date, lookback_days=ann_lookback_days)
            ann_ok = True
        except Exception:  # noqa: BLE001
            try:
                anns = fetch_stock_announcements_cninfo(code, as_of_date=as_of_date, lookback_days=ann_lookback_days)
                ann_ok = True
            except Exception:  # noqa: BLE001
                failed_codes.append(code)

        for a in anns:
            if a["risk_hit"]:
                reasons.append(f"公告[{a['risk_keyword']}]({a['notice_date']}): {a['title'][:24]}")
                break

        if code in unlock_hits:
            u0 = unlock_hits[code][0]
            reasons.append(f"未来30天解禁({u0['free_date']} 占流通{u0['free_ratio_pct']}%)")

        if code in preloss_hits:
            p0 = preloss_hits[code]
            reasons.append(f"最新业绩预告{p0['predict_type']}(报告期{p0['report_date']})")

        results[code] = {
            "passed": ann_ok and len(reasons) == 0,
            "ann_checked": ann_ok,
            "reasons": reasons,
        }

    fail_rate = len(failed_codes) / len(code_list)
    if fail_rate > 0.20:
        raise HttpFetchError(
            f"Stage 2 公告排雷失败率过高 ({len(failed_codes)}/{len(code_list)}): {','.join(failed_codes[:5])}"
        )
    return {
        "ok": True,
        "total": len(code_list),
        "failed_count": len(failed_codes),
        "results": results,
    }


def fetch_lhb_recent(*, as_of_date: str, lookback_calendar_days: int = 10) -> dict[str, dict[str, Any]]:
    """Fetch recent Dragon-Tiger List deduplicated by (TRADE_DATE, SECURITY_CODE) and summed per stock."""
    cutoff = (date.fromisoformat(as_of_date) - timedelta(days=lookback_calendar_days)).isoformat()
    payload, _ = fetch_json(
        DATACENTER_URL,
        params={
            "reportName": "RPT_DAILYBILLBOARD_DETAILSNEW",
            "columns": "TRADE_DATE,SECURITY_CODE,SECURITY_NAME_ABBR,BILLBOARD_NET_AMT,EXPLANATION",
            "pageNumber": 1,
            "pageSize": 300,
            "sortColumns": "TRADE_DATE,SECURITY_CODE",
            "sortTypes": "-1,1",
            "filter": f"(TRADE_DATE>='{cutoff}')(TRADE_DATE<='{as_of_date}')",
        },
    )
    rows = ((payload.get("result") or {}).get("data")) or []
    dedup_day: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        td = str(row.get("TRADE_DATE") or "")[:10]
        code = str(row.get("SECURITY_CODE") or "").strip()
        if not td or not code or (td, code) in dedup_day:
            continue
        dedup_day[(td, code)] = {
            "trade_date": td,
            "code": code,
            "name": str(row.get("SECURITY_NAME_ABBR") or "").strip(),
            "net_amt_yuan": _safe_float(row.get("BILLBOARD_NET_AMT")),
            "explanation": str(row.get("EXPLANATION") or "").strip(),
        }

    # Keep only the latest 5 distinct trading dates in window
    recent_dates = sorted({k[0] for k in dedup_day})[-5:]
    recent_set = set(recent_dates)
    agg: dict[str, dict[str, Any]] = {}
    for (td, code), rec in dedup_day.items():
        if td not in recent_set:
            continue
        entry = agg.setdefault(
            code,
            {
                "code": code,
                "name": rec["name"],
                "days_on_list": 0,
                "net_buy_yuan": 0.0,
                "net_buy_yi": 0.0,
                "latest_date": td,
                "latest_reason": rec["explanation"],
            },
        )
        entry["days_on_list"] += 1
        entry["net_buy_yuan"] += rec["net_amt_yuan"]
        if td >= entry["latest_date"]:
            entry["latest_date"] = td
            entry["latest_reason"] = rec["explanation"]

    for entry in agg.values():
        entry["net_buy_yi"] = round(entry["net_buy_yuan"] / 1e8, 4)
    return agg


def fetch_margin_balance() -> dict[str, Any]:
    """Fetch SH+SZ margin financing balance (Eastmoney primary, SZSE backup) — degradable."""
    errors: list[str] = []
    try:
        payload, _ = fetch_json(
            DATACENTER_URL,
            params={
                "reportName": "RPTA_RZRQ_LSHJ",
                "columns": "DIM_DATE,RZYE,RQYE,RZRQYE",
                "pageNumber": 1,
                "pageSize": 10,
                "sortColumns": "DIM_DATE",
                "sortTypes": "-1",
            },
        )
        rows = ((payload.get("result") or {}).get("data")) or []
        if rows:
            latest = rows[0]
            ref = rows[min(5, len(rows) - 1)]
            latest_rzye = _safe_float(latest.get("RZYE"))
            ref_rzye = _safe_float(ref.get("RZYE"))
            change_5d_pct = ((latest_rzye - ref_rzye) / ref_rzye) if ref_rzye > 0 else 0.0
            return {
                "ok": True,
                "source": "eastmoney",
                "trade_date": str(latest.get("DIM_DATE") or "")[:10],
                "rzye_yuan": latest_rzye,
                "rzye_yi": round(latest_rzye / 1e8, 2),
                "rz_5d_pct": round(change_5d_pct, 6),
            }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"eastmoney:{exc}")

    # Backup: SZSE margin summary
    try:
        base = now_beijing().date()
        for offset in range(1, 7):
            dt_str = (base - timedelta(days=offset)).strftime("%Y-%m-%d")
            tables, _ = fetch_json(
                "https://www.szse.cn/api/report/ShowReport/data",
                params={
                    "SHOWTYPE": "JSON",
                    "CATALOGID": "1837_xxpl",
                    "TABKEY": "tab1",
                    "txtDate": dt_str,
                },
                headers={"Referer": "https://www.szse.cn/disclosure/margin/margin/index.html"},
            )
            rows = (tables[0].get("data") or []) if tables else []
            if rows:
                row = rows[-1]
                rzye_yi = _safe_float(str(row.get("jrrzye", "0")).replace(",", ""))
                return {
                    "ok": True,
                    "source": "szse_backup",
                    "trade_date": dt_str,
                    "rzye_yuan": round(rzye_yi * 1e8, 2),
                    "rzye_yi": round(rzye_yi, 2),
                    "rz_5d_pct": None,
                }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"szse:{exc}")

    return {"ok": False, "source": "none", "trade_date": "", "rzye_yi": 0.0, "rz_5d_pct": None, "error": "; ".join(errors)}


def fetch_share_bonus_events(code: str, *, limit: int = 5) -> list[dict[str, Any]]:
    """Fetch dividend/split corporate actions for a held stock (Eastmoney RPT_SHAREBONUS_DET).

    Eastmoney fields are per 10 shares:
      - PRETAX_BONUS_RMB / 10 -> cash dividend per share (RMB)
      - BONUS_IT_RATIO / 10 (or (BONUS_RATIO + IT_RATIO)/10) -> bonus+transfer shares per share
    """
    c = str(code).strip()[-6:]
    payload, _ = fetch_json(
        DATACENTER_URL,
        params={
            "reportName": "RPT_SHAREBONUS_DET",
            "columns": "SECURITY_CODE,EX_DIVIDEND_DATE,BONUS_IT_RATIO,BONUS_RATIO,IT_RATIO,PRETAX_BONUS_RMB,IMPL_PLAN_PROFILE",
            "pageNumber": 1,
            "pageSize": limit,
            "sortColumns": "EX_DIVIDEND_DATE",
            "sortTypes": -1,
            "filter": f'(SECURITY_CODE="{c}")',
        },
    )
    rows = ((payload.get("result") or {}).get("data")) or []
    events: list[dict[str, Any]] = []
    for row in rows:
        ex_date = str(row.get("EX_DIVIDEND_DATE") or "")[:10]
        if not ex_date:
            continue
        cash_per_10 = _safe_float(row.get("PRETAX_BONUS_RMB"))
        bonus_it_per_10 = _safe_float(row.get("BONUS_IT_RATIO"))
        if bonus_it_per_10 <= 0:
            bonus_it_per_10 = _safe_float(row.get("BONUS_RATIO")) + _safe_float(row.get("IT_RATIO"))
        events.append(
            {
                "code": c,
                "ex_dividend_date": ex_date,
                "cash_div_per_share": round(cash_per_10 / 10.0, 6),
                "stock_div_per_share": round(bonus_it_per_10 / 10.0, 6),
                "plan_profile": str(row.get("IMPL_PLAN_PROFILE") or "").strip(),
            }
        )
    return events


def _is_major_news(text: str) -> bool:
    return any(kw in text for kw in MAJOR_NEWS_KEYWORDS)


def _fetch_em_fast_column(fast_column: str, *, page_size: int) -> list[dict[str, Any]]:
    payload, _ = fetch_json(
        "https://np-listapi.eastmoney.com/comm/web/getFastNewsList",
        params={
            "client": "web",
            "biz": "web_724",
            "fastColumn": fast_column,
            "sortEnd": "",
            "pageSize": page_size,
            "req_trace": "1",
        },
        headers={"Referer": "https://kuaixun.eastmoney.com/"},
    )
    raw_items = (payload.get("data") or {}).get("fastNewsList") or []
    items: list[dict[str, Any]] = []
    for it in raw_items:
        title = str(it.get("title") or "").strip()
        summary = str(it.get("summary") or "").strip()
        headline = title or summary[:80]
        if not headline:
            continue
        items.append(
            {
                "title": headline,
                "summary": summary[:260],
                "time_bj": str(it.get("showTime") or "").strip(),
                "is_major": _is_major_news(headline + summary),
                "source": "eastmoney",
            }
        )
    return items


_NEWS_DEDUP_RE = re.compile(r"[\s【】\[\]（）()《》“”\"'：:，,。.;；!！?？\-—·]+")


def _news_title_key(title: str) -> str:
    return _NEWS_DEDUP_RE.sub("", str(title or "").strip()).lower()[:40]


def _fetch_wscn_fast_news(*, limit: int) -> list[dict[str, Any]]:
    payload, _ = fetch_json(
        "https://api-one-wscn.awtmt.com/apiv1/content/lives",
        params={"channel": "a-stock-channel", "limit": limit},
    )
    raw_items = (payload.get("data") or {}).get("items") or []
    items: list[dict[str, Any]] = []
    for it in raw_items:
        text = str(it.get("content_text") or "").strip()
        title = str(it.get("title") or "").strip() or text[:80]
        if not title:
            continue
        ts = _safe_int(it.get("display_time"), 0)
        time_bj = (
            datetime.fromtimestamp(ts, tz=BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")
            if ts > 0
            else ""
        )
        items.append(
            {
                "title": title,
                "summary": text[:260],
                "time_bj": time_bj,
                "is_major": _is_major_news(title + text),
                "source": "wscn",
            }
        )
    return items


def fetch_fast_news(*, limit: int = 50) -> dict[str, Any]:
    """Fetch 7x24 A-share financial news (Eastmoney 102+103 primary, WallstreetCN backup/supplement)."""
    errors: list[str] = []
    combined: list[dict[str, Any]] = []
    col_size = max(15, int(limit))
    for col in ("102", "103"):
        try:
            combined.extend(_fetch_em_fast_column(col, page_size=col_size))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"eastmoney({col}):{exc}")

    source_name = "eastmoney" if combined else "wscn"
    # Supplement with WallstreetCN when Eastmoney failed or returned too few items
    if len(combined) < 6:
        try:
            wscn_items = _fetch_wscn_fast_news(limit=limit)
            if wscn_items:
                if combined:
                    source_name = "eastmoney+wscn"
                else:
                    source_name = "wscn"
                combined.extend(wscn_items)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"wscn:{exc}")

    if combined:
        dedup: dict[str, dict[str, Any]] = {}
        for it in combined:
            key = _news_title_key(it["title"])
            if not key:
                continue
            prev = dedup.get(key)
            if prev is None or str(it.get("time_bj") or "") > str(prev.get("time_bj") or ""):
                dedup[key] = it
        merged = sorted(dedup.values(), key=lambda x: str(x.get("time_bj") or ""), reverse=True)[: max(1, int(limit))]
        return {"ok": True, "source": source_name, "items": merged}

    raise HttpFetchError(f"财经快讯主备均失败: {'; '.join(errors)}")
