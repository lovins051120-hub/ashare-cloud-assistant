"""Independent STAR / Sci-Tech ETF watchlist fetcher (reference panel only, never replaces stocks)."""

from __future__ import annotations

from typing import Any

from ashare.calendar import TradingCalendar, assert_fresh_trade_date
from ashare.config import load_etf_watchlist
from ashare.sources.http_client import fetch_text


def _format_tx_timestamp(ts_raw: str) -> tuple[str, str]:
    digits = "".join(ch for ch in str(ts_raw) if ch.isdigit())
    if len(digits) >= 14:
        d = f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
        t = f"{d} {digits[8:10]}:{digits[10:12]}:{digits[12:14]}"
        return d, t
    if len(digits) >= 8:
        d = f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
        return d, d
    return "", ""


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
        trade_date, data_time = _format_tx_timestamp(parts[30] if len(parts) > 30 else "")
        rows.append(
            {
                "code": code,
                "name": meta.get("name") or parts[1].strip(),
                "price": round(price, 3),
                "prev_close": round(prev_close, 3),
                "pct_chg": round(pct, 2),
                "amount_yi": round(amount_wan / 10000.0, 2),
                "trade_date": trade_date,
                "data_time": data_time,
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
        trade_date = fields[30].strip()[:10]
        time_part = fields[31].strip()[:8] if len(fields) > 31 else ""
        data_time = f"{trade_date} {time_part}".strip()
        rows.append(
            {
                "code": meta.get("code") or tx_code[-6:],
                "name": meta.get("name") or fields[0].strip(),
                "price": round(price, 3),
                "prev_close": round(prev_close, 3),
                "pct_chg": round(pct, 2),
                "amount_yi": round(amount_yuan / 1e8, 2),
                "trade_date": trade_date,
                "data_time": data_time,
                "source": "sina",
            }
        )
    return rows


def _verify_etf_items_fresh(
    items: list[dict[str, Any]],
    source_name: str,
    expected_trade_date: str | None,
    *,
    allow_previous_trading_day: bool,
    cal: TradingCalendar | None,
) -> None:
    if not expected_trade_date:
        return
    dates = [item.get("trade_date", "") for item in items if item.get("trade_date")]
    latest_date = max(dates) if dates else ""
    assert_fresh_trade_date(
        latest_date,
        expected_trade_date,
        source_name,
        allow_previous_trading_day=allow_previous_trading_day,
        cal=cal,
    )


def fetch_star_etf_panel(
    *,
    expected_trade_date: str | None = None,
    allow_previous_trading_day: bool = False,
    cal: TradingCalendar | None = None,
) -> dict[str, Any]:
    """Fetch STAR / semiconductor ETF quotes (Tencent primary + Sina backup) with optional freshness validation."""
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
            _verify_etf_items_fresh(
                items,
                "tencent_etf",
                expected_trade_date,
                allow_previous_trading_day=allow_previous_trading_day,
                cal=cal,
            )
            data_times = [it.get("data_time", "") for it in items if it.get("data_time")]
            return {
                "ok": True,
                "source": "tencent",
                "items": items,
                "data_time": max(data_times) if data_times else "",
                "note": cfg.get("note", ""),
            }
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
            _verify_etf_items_fresh(
                items,
                "sina_etf",
                expected_trade_date,
                allow_previous_trading_day=allow_previous_trading_day,
                cal=cal,
            )
            data_times = [it.get("data_time", "") for it in items if it.get("data_time")]
            return {
                "ok": True,
                "source": "sina",
                "items": items,
                "data_time": max(data_times) if data_times else "",
                "note": cfg.get("note", ""),
            }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"sina:{exc}")

    return {"ok": False, "source": "none", "items": [], "data_time": "", "error": "; ".join(errors)}
