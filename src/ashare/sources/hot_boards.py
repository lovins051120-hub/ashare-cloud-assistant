"""Unified Eastmoney BKxxxx board backbone + on-demand drill-down + THS hot-rank bonus."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Iterable

from ashare.sources.http_client import DEFAULT_MOBILE_UA, HttpFetchError, fetch_json
from ashare.sources.market import (
    _em_push2_json,
    _safe_float,
    _safe_int,
    _unix_ts_to_bj,
    fetch_daily_kline,
)

# Non-thematic Eastmoney meta/index/style boards excluded from Top 20 theme rankings.
META_BOARD_KEYWORDS: tuple[str, ...] = (
    "昨日涨停",
    "昨日连板",
    "昨日触板",
    "昨日首板",
    "ST股",
    "融资融券",
    "连板",
    "百元股",
    "高价股",
    "低价股",
    "破净股",
    "机构重仓",
    "QFII重仓",
    "社保重仓",
    "基金重仓",
    "证金持股",
    "HS300",
    "中证500",
    "中证1000",
    "上证50",
    "上证180",
    "上证380",
    "深成500",
    "深证100",
    "沪股通",
    "深股通",
    "转债标的",
    "富时罗素",
    "标准普尔",
    "MSCI中国",
    "AB股",
    "AH股",
    "次新股",
    "退市整理",
    "风险警示",
    "含可转债",
    "预盈预增",
    "预亏预减",
    "微盘股",
    "茅指数",
    "宁组合",
    "百亿市值",
    "千亿市值",
)

_BOARD_SUFFIX_RE = re.compile(r"(概念|板块|主题|指数|行业)$")
_BOARD_PUNCT_RE = re.compile(r"[\s_\-/·()（）【】\[\],，.。+]+")


def is_meta_board(board_name: str) -> bool:
    """Return True if an Eastmoney board is a style/index/technical meta-bucket rather than a theme."""
    name = str(board_name or "").strip()
    if not name:
        return True
    upper = name.upper()
    for kw in META_BOARD_KEYWORDS:
        if kw.upper() in upper:
            return True
    return False


def normalize_board_name(name: str) -> str:
    """Normalize Eastmoney/THS board name for fuzzy cross-platform hot-bonus matching."""
    cleaned = _BOARD_PUNCT_RE.sub("", str(name or "").strip())
    cleaned = _BOARD_SUFFIX_RE.sub("", cleaned)
    return cleaned.lower()


def board_names_match(em_name: str, ths_name: str) -> bool:
    a = normalize_board_name(em_name)
    b = normalize_board_name(ths_name)
    if not a or not b:
        return False
    if a == b:
        return True
    return len(a) >= 2 and len(b) >= 2 and (a in b or b in a)


def compute_hot_list_hash(items: Iterable[dict[str, Any]], *, top_n: int = 20) -> str:
    """Compute a deterministic hash over top hot items to detect frozen static-cache responses."""
    sig = []
    for idx, it in enumerate(items):
        if idx >= top_n:
            break
        code = str(it.get("board_code") or it.get("code") or "")
        name = str(it.get("board_name") or it.get("name") or "")
        sig.append(f"{code}:{name}")
    raw = json.dumps(sig, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def fetch_em_board_rankings(
    *,
    concept_top_n: int = 20,
    industry_top_n: int = 20,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch Eastmoney concept (t:3) and industry (t:2) rankings in 2 requests, excluding meta-boards."""
    result: dict[str, list[dict[str, Any]]] = {"concept": [], "industry": []}
    specs = (
        ("concept", "m:90+t:3+f:!50", max(concept_top_n * 3, 60), concept_top_n),
        ("industry", "m:90+t:2+f:!50", max(industry_top_n + 15, 35), industry_top_n),
    )
    for board_type, fs_expr, fetch_pz, keep_n in specs:
        payload = _em_push2_json(
            "/api/qt/clist/get",
            {
                "pn": 1,
                "pz": fetch_pz,
                "po": 1,
                "np": 1,
                "fltt": 2,
                "invt": 2,
                "fid": "f3",
                "fs": fs_expr,
                "fields": "f2,f3,f6,f8,f12,f14,f62,f104,f105,f128,f136",
            },
        )
        diff = (payload.get("data") or {}).get("diff") or []
        cleaned: list[dict[str, Any]] = []
        for row in diff:
            b_name = str(row.get("f14", "")).strip()
            b_code = str(row.get("f12", "")).strip()
            if not b_code or is_meta_board(b_name):
                continue
            cleaned.append(
                {
                    "board_type": board_type,
                    "board_code": b_code,
                    "board_name": b_name,
                    "rank": len(cleaned) + 1,
                    "price": _safe_float(row.get("f2")),
                    "pct_chg": round(_safe_float(row.get("f3")), 2),
                    "turnover_yuan": _safe_float(row.get("f6")),
                    "turnover_rate_pct": round(_safe_float(row.get("f8")), 2),
                    "main_net_inflow_yuan": _safe_float(row.get("f62")),
                    "up_count": _safe_int(row.get("f104")),
                    "down_count": _safe_int(row.get("f105")),
                    "leader_name": str(row.get("f128", "")).strip(),
                    "leader_pct": round(_safe_float(row.get("f136")), 2),
                    "source": "eastmoney",
                }
            )
            if len(cleaned) >= keep_n:
                break
        if not cleaned:
            raise HttpFetchError(f"东财{board_type}板块排行为空")
        result[board_type] = cleaned
    return result


def fetch_em_single_board_quote(board_code: str) -> dict[str, Any]:
    """Fetch a single Eastmoney BKxxxx board quote (used when a held position's board falls out of Top 20)."""
    bk = str(board_code).strip()
    payload = _em_push2_json(
        "/api/qt/ulist.np/get",
        {
            "fltt": 2,
            "invt": 2,
            "secids": f"90.{bk}",
            "fields": "f2,f3,f6,f8,f12,f14,f62,f104,f105,f124",
        },
    )
    diff = (payload.get("data") or {}).get("diff") or []
    if not diff:
        raise HttpFetchError(f"未能获取板块行情: 90.{bk}")
    row = diff[0]
    trade_date, data_time = _unix_ts_to_bj(row.get("f124"))
    return {
        "board_code": str(row.get("f12") or bk).strip(),
        "board_name": str(row.get("f14") or "").strip(),
        "price": _safe_float(row.get("f2")),
        "pct_chg": round(_safe_float(row.get("f3")), 2),
        "turnover_yuan": _safe_float(row.get("f6")),
        "turnover_rate_pct": round(_safe_float(row.get("f8")), 2),
        "main_net_inflow_yuan": _safe_float(row.get("f62")),
        "up_count": _safe_int(row.get("f104")),
        "down_count": _safe_int(row.get("f105")),
        "trade_date": trade_date,
        "data_time": data_time,
        "source": "eastmoney",
    }


def _norm_f26_date(raw: Any) -> str:
    s = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(s) == 8 and not s.startswith("0000"):
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return ""


def fetch_em_board_constituents(
    board_code: str,
    *,
    page_size: int = 100,
    max_pages: int = 6,
) -> list[dict[str, Any]]:
    """Fetch Eastmoney BKxxxx board constituents with static sort fid=f12 (no intraday drift)."""
    bk = str(board_code).strip()
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    for pn in range(1, max_pages + 1):
        payload = _em_push2_json(
            "/api/qt/clist/get",
            {
                "pn": pn,
                "pz": page_size,
                "po": 0,
                "np": 1,
                "fltt": 2,
                "invt": 2,
                "fid": "f12",
                "fs": f"b:{bk}+f:!50",
                "fields": "f2,f3,f6,f8,f12,f14,f15,f16,f17,f18,f26,f62,f124",
            },
        )
        data = payload.get("data") or {}
        diff = data.get("diff") or []
        total = _safe_int(data.get("total"), len(diff))
        for item in diff:
            code = str(item.get("f12", "")).strip()
            if not code or code in seen:
                continue
            seen.add(code)
            price = _safe_float(item.get("f2"))
            amount_yuan = _safe_float(item.get("f6"))
            trade_date, data_time = _unix_ts_to_bj(item.get("f124"))
            rows.append(
                {
                    "code": code,
                    "name": str(item.get("f14", "")).strip(),
                    "board_code": bk,
                    "price": price,
                    "pct_chg": round(_safe_float(item.get("f3")), 2),
                    "amount_yuan": round(amount_yuan, 2),
                    "turnover_rate_pct": round(_safe_float(item.get("f8")), 2),
                    "high": _safe_float(item.get("f15")),
                    "low": _safe_float(item.get("f16")),
                    "open": _safe_float(item.get("f17")),
                    "prev_close": _safe_float(item.get("f18")),
                    "list_date": _norm_f26_date(item.get("f26")),
                    "main_net_inflow_yuan": round(_safe_float(item.get("f62")), 2),
                    "trade_date": trade_date,
                    "data_time": data_time,
                    "suspended": price <= 0 or amount_yuan <= 0,
                }
            )
        if not diff or len(seen) >= total or len(diff) < page_size:
            break

    return rows


def fetch_em_board_kline(board_code: str, *, limit: int = 10) -> list[dict[str, Any]]:
    """Fetch Eastmoney BKxxxx board daily K-lines via push2his."""
    bk = str(board_code).strip()
    return fetch_daily_kline(f"90.{bk}", limit=limit, fqt=1)


def fetch_ths_hot_stocks() -> dict[str, Any]:
    """Fetch THS hot stock list (primary) with Eastmoney popularity rank backup."""
    errors: list[str] = []
    try:
        payload, _ = fetch_json(
            "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock"
            "?stock_type=a&type=hour&list_type=normal",
            headers={"User-Agent": DEFAULT_MOBILE_UA, "Referer": "https://eq.10jqka.com.cn/"},
        )
        raw_items = (payload.get("data") or {}).get("stock_list") or []
        if raw_items:
            items = [
                {
                    "rank": idx + 1,
                    "code": str(it.get("code", "")).strip()[-6:],
                    "name": str(it.get("name", "")).strip(),
                    "hot_value": _safe_float(it.get("rate", it.get("hot_value"))),
                    "pct_chg": round(_safe_float(it.get("rise_and_fall")), 2),
                }
                for idx, it in enumerate(raw_items)
            ]
            return {
                "ok": True,
                "source": "ths",
                "items": items,
                "hot_list_hash": compute_hot_list_hash(items),
            }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"ths:{exc}")

    try:
        payload, _ = fetch_json(
            "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
            method="POST",
            json_body={
                "appId": "appId01",
                "globalId": "786e4c21-70dc-435a-93bb-38",
                "marketType": "",
                "pageNo": 1,
                "pageSize": 50,
            },
            headers={"Content-Type": "application/json"},
        )
        raw_items = payload.get("data") or []
        if raw_items:
            items = [
                {
                    "rank": _safe_int(it.get("rk"), idx + 1),
                    "code": str(it.get("sc", "")).strip()[-6:],
                    "name": "",
                    "hot_value": 0.0,
                    "pct_chg": 0.0,
                }
                for idx, it in enumerate(raw_items)
            ]
            return {
                "ok": True,
                "source": "eastmoney_rank",
                "items": items,
                "hot_list_hash": compute_hot_list_hash(items),
            }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"em:{exc}")

    return {"ok": False, "source": "none", "items": [], "hot_list_hash": "", "error": "; ".join(errors)}


def fetch_ths_hot_boards() -> dict[str, Any]:
    """Fetch THS hot concept & industry boards (degradable bonus signal; never blocks EM BK backbone)."""
    boards: list[dict[str, Any]] = []
    errors: list[str] = []
    for ptype in ("concept", "industry"):
        try:
            payload, _ = fetch_json(
                f"https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/plate?type={ptype}",
                headers={"User-Agent": DEFAULT_MOBILE_UA, "Referer": "https://eq.10jqka.com.cn/"},
            )
            raw_list = (payload.get("data") or {}).get("plate_list") or []
            for idx, it in enumerate(raw_list[:20]):
                boards.append(
                    {
                        "board_type": ptype,
                        "rank": idx + 1,
                        "code": str(it.get("code", "")).strip(),
                        "name": str(it.get("name", "")).strip(),
                        "pct_chg": round(_safe_float(it.get("rise_and_fall")), 2),
                        "hot_value": _safe_float(it.get("rate", it.get("hot_value"))),
                    }
                )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"ths_{ptype}:{exc}")

    return {
        "ok": len(boards) > 0,
        "source": "ths" if boards else "none",
        "items": boards,
        "hot_list_hash": compute_hot_list_hash(boards),
        "error": "; ".join(errors),
    }
