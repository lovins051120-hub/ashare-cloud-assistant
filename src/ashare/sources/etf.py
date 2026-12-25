"""Independent STAR / Sci-Tech ETF watchlist fetcher (reference panel only, never replaces stocks)."""

from __future__ import annotations

from typing import Any

from ashare.config import load_etf_watchlist
from ashare.sources.http_client import fetch_text


def _parse_tx_etf_lines(raw_text: str, meta_by_code: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in raw_text.strip().splitlines():
        if "~" not in line or '"' not in line:
            continue
        parts = line.split('"')[1].split("~")
        if len(parts) < 39:
            continue
        code = parts[2].strip()
        meta = meta_by_code.get(code, {})
        try:
            price = float(parts[3] or 0)
            prev_close = float(parts[4] or 0)
            pct = float(parts[32] or 0)
            amount_wan = float(parts[37] or 0)
        except ValueError:
            continue
        ts_raw = parts[30] if len(parts) > 30 else ""
        trade_date = f"{ts_raw[:4]}-{ts_raw[4:6]}-{ts_raw[6:8]}" if len(ts_raw) >= 8 else ""
        rows.append(
            {
                "code": code,
                "name": meta.get("name") or parts[1].strip(),
                "price": round(price, 3),
                "prev_close": round(prev_close, 3),
                "pct_chg": round(pct, 2),
                "amount_yi": round(amount_wan / 10000.0, 2),
                "trade_date": trade_date,
                "source": "tencent",
            }
        )
    return rows


def _parse_sina_etf_lines(raw_text: str, meta_by_tx: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in raw_text.strip().splitlines():
        if '="' not in line:
            continue
        left, right = line.split('="', 1)
        tx_code = left.split("hq_str_")[-1].strip()
        body = right.strip('";')
        if not body:
            continue
        fields = body.split(",")
        if len(fields) < 31:
            continue
        meta = meta_by_tx.get(tx_code, {})
        try:
            prev_close = float(fields[2] or 0)
            price = float(fields[3] or 0)
            amount_yuan = float(fields[9] or 0)
        except ValueError:
            continue
        pct = ((price - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
        rows.append(
            {
                "code": meta.get("code") or tx_code[-6:],
                "name": meta.get("name") or fields[0].strip(),
                "price": round(price, 3),
                "prev_close": round(prev_close, 3),
                "pct_chg": round(pct, 2),
                "amount_yi": round(amount_yuan / 1e8, 2),
                "trade_date": fields[30].strip()[:10],
                "source": "sina",
            }
        )
    return rows


def fetch_star_etf_panel() -> dict[str, Any]:
    """Fetch STAR / semiconductor ETF quotes for the standalone reference panel."""
    cfg = load_etf_watchlist()
    etfs = cfg.get("etfs") or []
    tx_codes = [item["tx_code"] for item in etfs]
    meta_by_code = {item["code"]: item for item in etfs}
    meta_by_tx = {item["tx_code"]: item for item in etfs}

    errors: list[str] = []
    try:
        res = fetch_text(f"https://qt.gtimg.cn/q={','.join(tx_codes)}", encoding="gbk")
        items = _parse_tx_etf_lines(res.text, meta_by_code)
        if items:
            return {"ok": True, "source": "tencent", "items": items, "note": cfg.get("note", "")}
    except Exception as exc:  # noqa: BLE001
        errors.append(f"tencent:{exc}")

    try:
        res = fetch_text(
            f"https://hq.sinajs.cn/list={','.join(tx_codes)}",
            headers={"Referer": "https://finance.sina.com.cn/"},
            encoding="gbk",
        )
        items = _parse_sina_etf_lines(res.text, meta_by_tx)
        if items:
            return {"ok": True, "source": "sina", "items": items, "note": cfg.get("note", "")}
    except Exception as exc:  # noqa: BLE001
        errors.append(f"sina:{exc}")

    return {"ok": False, "source": "none", "items": [], "error": "; ".join(errors)}
