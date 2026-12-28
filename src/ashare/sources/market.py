"""Market data adapters: index quotes, SH/SZ breadth & 20d turnover, limit pools, and daily K-lines."""

from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Iterable

from ashare.calendar import TradingCalendar, assert_fresh_trade_date
from ashare.config import BEIJING_TZ, load_settings
from ashare.sources.http_client import DEFAULT_MOBILE_UA, HttpFetchError, fetch_json, fetch_text

EASTMONEY_PUSH2_HOSTS = (
    "https://push2.eastmoney.com",
    "https://push2delay.eastmoney.com",
)
EASTMONEY_POOL_UT = "7eea3edcaed734bea9cbfc24409ed989"
_PUSH2HIS_SKIP_UNTIL = 0.0


def round_half_up(value: float | Decimal | str, ndigits: int = 2) -> float:
    """Banker-free half-up rounding matching China A-share price & fee tick rules (15-sigfig float parity with JS)."""
    quant = Decimal("1") if ndigits <= 0 else Decimal("0." + "0" * (ndigits - 1) + "1")
    text = f"{value:.15g}" if isinstance(value, float) else str(value)
    return float(Decimal(text).quantize(quant, rounding=ROUND_HALF_UP))


def is_main_board_stock(code: str) -> bool:
    """Allow ONLY Shanghai/Shenzhen Main Board stocks (60xxxx, 00xxxx)."""
    c = str(code).strip()
    return len(c) == 6 and c.isdigit() and c.startswith(("60", "00"))


def is_st_name(name: str) -> bool:
    s = str(name or "").upper()
    return "ST" in s or "退" in s


def stock_to_tx_code(code: str) -> str:
    c = str(code).strip()
    if c.startswith(("sh", "sz", "bj")):
        return c
    if c.startswith(("6", "5", "9")):
        return f"sh{c}" if not c.startswith("92") else f"bj{c}"
    if c.startswith(("4", "8")):
        return f"bj{c}"
    return f"sz{c}"


def stock_to_em_secid(code: str) -> str:
    c = str(code).strip()
    if "." in c:
        return c
    if c.startswith(("6", "5")):
        return f"1.{c}"
    return f"0.{c}"


_VALID_ETF_CODE_RE = re.compile(r"^(?:15[89]|51[0-35-8]|52\d|53\d|55\d|56\d|58[189])\d{3}$")
_CASH_BOND_ETF_NAME_RE = re.compile(
    r"(?:货币|保证金|快线|添益|日利|国债|政金债|可转债|城投债|信用债|短融|地方债|基准做市债|科创债|公司债|国开债|农发债|债ETF|存单)"
)
_ETF_20PCT_NAME_RE = re.compile(
    r"(?:科创|创业板|创业综指|创业大盘|双创|创50|创100|创成长|创大盘|创科技|创医药|创精选)"
)
_ETF_10PCT_EXCLUDE_RE = re.compile(r"(?:央企科创)")


def _clean_market_code(code: Any) -> str:
    return re.sub(r"^(?:SH|SZ|BJ|\.)+", "", str(code or "").strip().upper())


def is_etf_code(code: Any) -> bool:
    """Return True for Shanghai/Shenzhen listed on-exchange ETF 6-digit codes."""
    return bool(_VALID_ETF_CODE_RE.fullmatch(_clean_market_code(code)))


def is_cash_or_bond_etf(code: Any, name: str = "") -> bool:
    """Return True for money-market / bond ETFs that should not use short-term equity trend scoring."""
    c = _clean_market_code(code)
    if not is_etf_code(c):
        return False
    if c.startswith("511") or c in ("159001", "159003", "159005"):
        return True
    return bool(_CASH_BOND_ETF_NAME_RE.search(str(name or "").strip()))


def is_etf_20pct(code: Any, name: str = "") -> bool:
    """Return True for STAR / ChiNext equity on-exchange ETFs with +/-20% daily price limits."""
    c = _clean_market_code(code)
    n = str(name or "").strip()
    if not is_etf_code(c) or is_cash_or_bond_etf(c, n):
        return False
    if _ETF_10PCT_EXCLUDE_RE.search(n):
        return False
    if c.startswith(("588", "589")):
        return True
    return bool(_ETF_20PCT_NAME_RE.search(n))


def calc_limit_prices(
    prev_close: float,
    code: str,
    *,
    is_st: bool = False,
    trade_date: str | None = None,
    st_change_date: str = "2026-07-06",
    name: str = "",
) -> tuple[float, float]:
    """Return (limit_down, limit_up) using Decimal ROUND_HALF_UP (3 decimals for ETFs, 2 for stocks)."""
    if prev_close <= 0:
        return 0.0, 0.0
    c = str(code).strip()[-6:]
    if is_etf_code(c):
        pct = Decimal("0.20") if is_etf_20pct(c, name) else Decimal("0.10")
        quant = Decimal("0.001")
    elif c.startswith(("30", "68")):
        pct = Decimal("0.20")
        quant = Decimal("0.01")
    elif c.startswith(("4", "8", "92")):
        pct = Decimal("0.30")
        quant = Decimal("0.01")
    elif is_st:
        if trade_date and trade_date >= st_change_date:
            pct = Decimal("0.10")
        else:
            pct = Decimal("0.05")
        quant = Decimal("0.01")
    else:
        pct = Decimal("0.10")
        quant = Decimal("0.01")

    base = Decimal(str(prev_close))
    up = float((base * (Decimal("1") + pct)).quantize(quant, rounding=ROUND_HALF_UP))
    down = float((base * (Decimal("1") - pct)).quantize(quant, rounding=ROUND_HALF_UP))
    return down, up


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "" or val == "-":
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or val == "" or val == "-":
        return default
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _unix_ts_to_bj(ts: Any) -> tuple[str, str]:
    val = _safe_int(ts, 0)
    if val <= 0:
        return "", ""
    if val > 10_000_000_000:
        val //= 1000
    dt = datetime.fromtimestamp(val, tz=BEIJING_TZ)
    return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d %H:%M:%S")


def _format_tx_ts(ts_raw: str) -> tuple[str, str]:
    digits = "".join(ch for ch in str(ts_raw) if ch.isdigit())
    if len(digits) >= 14:
        d = f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
        return d, f"{d} {digits[8:10]}:{digits[10:12]}:{digits[12:14]}"
    if len(digits) >= 8:
        d = f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
        return d, d
    return "", ""


def _em_push2_json(path: str, params: dict[str, Any], *, timeout: float = 6.0) -> Any:
    """Call Eastmoney push2 JSON endpoint with automatic mirror host fallback."""
    last_err: Exception | None = None
    for host in EASTMONEY_PUSH2_HOSTS:
        try:
            payload, _ = fetch_json(
                f"{host}{path}",
                params=params,
                headers={"Connection": "close", "Referer": "https://quote.eastmoney.com/"},
                timeout=timeout,
                retries=1,
            )
            if isinstance(payload, dict) and payload.get("data") is not None:
                return payload
            last_err = ValueError(f"empty data from {host}{path}")
        except (HttpFetchError, ValueError) as exc:
            last_err = exc
            continue
    raise HttpFetchError(f"Eastmoney push2 failed for {path}: {last_err}")


def _parse_tx_quotes(raw_text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in raw_text.strip().splitlines():
        if "~" not in line or '"' not in line:
            continue
        prefix = line.split("=", 1)[0].strip()
        tx_code = prefix.split("v_")[-1].strip() if "v_" in prefix else ""
        body = line.split('"')[1]
        parts = body.split("~")
        if len(parts) < 38:
            continue
        code = parts[2].strip()
        price = _safe_float(parts[3])
        prev_close = _safe_float(parts[4])
        open_p = _safe_float(parts[5])
        vol_lots = _safe_float(parts[6])
        bid1_price = _safe_float(parts[9])
        bid1_vol_lots = _safe_float(parts[10])
        ask1_price = _safe_float(parts[19])
        ask1_vol_lots = _safe_float(parts[20])
        pct_chg = _safe_float(parts[32])
        high = _safe_float(parts[33])
        low = _safe_float(parts[34])
        amount_wan = _safe_float(parts[37])
        turnover_rate = _safe_float(parts[38]) if len(parts) > 38 else 0.0
        trade_date, data_time = _format_tx_ts(parts[30] if len(parts) > 30 else "")
        rows.append(
            {
                "code": code,
                "tx_code": tx_code or stock_to_tx_code(code),
                "name": parts[1].strip(),
                "price": price,
                "prev_close": prev_close,
                "open": open_p,
                "high": high,
                "low": low,
                "pct_chg": round(pct_chg, 2),
                "volume_lots": vol_lots,
                "amount_yuan": round(amount_wan * 10000.0, 2),
                "turnover_rate_pct": round(turnover_rate, 2),
                "bid1_price": bid1_price,
                "bid1_vol_lots": bid1_vol_lots,
                "bid1_amount_yuan": round(bid1_price * bid1_vol_lots * 100.0, 2),
                "ask1_price": ask1_price,
                "ask1_vol_lots": ask1_vol_lots,
                "trade_date": trade_date,
                "data_time": data_time,
                "suspended": price <= 0 or (vol_lots <= 0 and open_p <= 0),
                "source": "tencent",
            }
        )
    return rows


def _parse_sina_quotes(raw_text: str) -> list[dict[str, Any]]:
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
        if len(fields) < 32:
            continue
        open_p = _safe_float(fields[1])
        prev_close = _safe_float(fields[2])
        price = _safe_float(fields[3])
        high = _safe_float(fields[4])
        low = _safe_float(fields[5])
        vol_shares = _safe_float(fields[8])
        amount_yuan = _safe_float(fields[9])
        bid1_vol_shares = _safe_float(fields[10])
        bid1_price = _safe_float(fields[11])
        ask1_vol_shares = _safe_float(fields[20])
        ask1_price = _safe_float(fields[21])
        pct_chg = ((price - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
        trade_date = fields[30].strip()[:10]
        time_part = fields[31].strip()[:8]
        rows.append(
            {
                "code": tx_code[-6:],
                "tx_code": tx_code,
                "name": fields[0].strip(),
                "price": price,
                "prev_close": prev_close,
                "open": open_p,
                "high": high,
                "low": low,
                "pct_chg": round(pct_chg, 2),
                "volume_lots": round(vol_shares / 100.0, 2),
                "amount_yuan": round(amount_yuan, 2),
                "turnover_rate_pct": 0.0,
                "bid1_price": bid1_price,
                "bid1_vol_lots": round(bid1_vol_shares / 100.0, 2),
                "bid1_amount_yuan": round(bid1_price * bid1_vol_shares, 2),
                "ask1_price": ask1_price,
                "ask1_vol_lots": round(ask1_vol_shares / 100.0, 2),
                "trade_date": trade_date,
                "data_time": f"{trade_date} {time_part}".strip(),
                "suspended": price <= 0 or (vol_shares <= 0 and open_p <= 0),
                "source": "sina",
            }
        )
    return rows


def fetch_realtime_quotes(
    symbols: Iterable[str],
    *,
    expected_trade_date: str | None = None,
    allow_previous_trading_day: bool = False,
    cal: TradingCalendar | None = None,
    chunk_size: int = 60,
) -> list[dict[str, Any]]:
    """Fetch realtime quotes (Tencent primary, Sina backup) for tx_codes or 6-digit stock codes."""
    tx_list = [stock_to_tx_code(s) for s in symbols if str(s).strip()]
    if not tx_list:
        return []

    rows: list[dict[str, Any]] = []
    for idx in range(0, len(tx_list), chunk_size):
        chunk = tx_list[idx : idx + chunk_size]
        joined = ",".join(chunk)
        chunk_rows: list[dict[str, Any]] = []
        errors: list[str] = []

        try:
            res = fetch_text(f"https://qt.gtimg.cn/q={joined}", encoding="gbk")
            chunk_rows = _parse_tx_quotes(res.text)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"tencent:{exc}")

        if not chunk_rows:
            try:
                res = fetch_text(
                    f"https://hq.sinajs.cn/list={joined}",
                    headers={"Referer": "https://finance.sina.com.cn/"},
                    encoding="gbk",
                )
                chunk_rows = _parse_sina_quotes(res.text)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"sina:{exc}")

        if not chunk_rows:
            raise HttpFetchError(f"实时行情主备均失败: {'; '.join(errors)}")
        rows.extend(chunk_rows)

    if expected_trade_date:
        dates = [r["trade_date"] for r in rows if r.get("trade_date")]
        latest = max(dates) if dates else ""
        assert_fresh_trade_date(
            latest,
            expected_trade_date,
            "realtime_quotes",
            allow_previous_trading_day=allow_previous_trading_day,
            cal=cal,
        )
    return rows


def fetch_benchmark_indices(
    *,
    expected_trade_date: str | None = None,
    allow_previous_trading_day: bool = False,
    cal: TradingCalendar | None = None,
) -> dict[str, dict[str, Any]]:
    """Fetch all 5 supported benchmark indices keyed by 6-digit code."""
    supported = (load_settings().get("benchmark") or {}).get("supported") or {}
    tx_to_code = {meta["tx_code"]: code for code, meta in supported.items()}
    quotes = fetch_realtime_quotes(
        tx_to_code.keys(),
        expected_trade_date=expected_trade_date,
        allow_previous_trading_day=allow_previous_trading_day,
        cal=cal,
    )
    out: dict[str, dict[str, Any]] = {}
    for q in quotes:
        code = tx_to_code.get(q["tx_code"], q["code"])
        meta = supported.get(code, {})
        q["code"] = code
        if meta.get("name"):
            q["name"] = meta["name"]
        out[code] = q
    return out


def fetch_sh_sz_breadth(
    *,
    expected_trade_date: str | None = None,
    allow_previous_trading_day: bool = False,
    cal: TradingCalendar | None = None,
) -> dict[str, Any]:
    """Fetch SH+SZ advance/decline/flat counts & combined yuan turnover in 1-2 requests."""
    errors: list[str] = []

    # Primary: 1-request ulist.np/get for 1.000001 (SSE) + 0.399001 (SZSE)
    try:
        payload = _em_push2_json(
            "/api/qt/ulist.np/get",
            {
                "fltt": 2,
                "invt": 2,
                "secids": "1.000001,0.399001",
                "fields": "f2,f3,f6,f12,f14,f104,f105,f106,f124",
            },
        )
        diff = (payload.get("data") or {}).get("diff") or []
        if len(diff) >= 2:
            up = sum(_safe_int(it.get("f104")) for it in diff)
            down = sum(_safe_int(it.get("f105")) for it in diff)
            flat = sum(_safe_int(it.get("f106")) for it in diff)
            turnover_yuan = sum(_safe_float(it.get("f6")) for it in diff)
            ts_pairs = [_unix_ts_to_bj(it.get("f124")) for it in diff if it.get("f124")]
            dates = [p[0] for p in ts_pairs if p[0]]
            times = [p[1] for p in ts_pairs if p[1]]
            trade_date = max(dates) if dates else ""
            data_time = max(times) if times else ""
            if up + down + flat > 0:
                if expected_trade_date:
                    assert_fresh_trade_date(
                        trade_date,
                        expected_trade_date,
                        "em_sh_sz_breadth",
                        allow_previous_trading_day=allow_previous_trading_day,
                        cal=cal,
                    )
                return {
                    "up_count": up,
                    "down_count": down,
                    "flat_count": flat,
                    "sh_sz_turnover_yuan": round(turnover_yuan, 2),
                    "trade_date": trade_date,
                    "data_time": data_time,
                    "source": "eastmoney_ulist",
                }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"ulist:{exc}")

    # Backup: 2-request stock/get (note f113=up, f114=down, f115=flat, f48=amount_yuan)
    try:
        up = down = flat = 0
        turnover_yuan = 0.0
        for secid in ("1.000001", "0.399001"):
            payload = _em_push2_json(
                "/api/qt/stock/get",
                {"secid": secid, "fields": "f48,f57,f58,f113,f114,f115"},
            )
            data = payload.get("data") or {}
            up += _safe_int(data.get("f113"))
            down += _safe_int(data.get("f114"))
            flat += _safe_int(data.get("f115"))
            turnover_yuan += _safe_float(data.get("f48"))

        # Cross-verify trade_date from Tencent index quotes
        idx_quotes = fetch_realtime_quotes(["sh000001", "sz399001"])
        trade_date = max((q["trade_date"] for q in idx_quotes if q.get("trade_date")), default="")
        data_time = max((q["data_time"] for q in idx_quotes if q.get("data_time")), default="")
        if up + down + flat <= 0:
            raise ValueError("zero breadth counts from stock/get")
        if expected_trade_date:
            assert_fresh_trade_date(
                trade_date,
                expected_trade_date,
                "em_stock_get_breadth",
                allow_previous_trading_day=allow_previous_trading_day,
                cal=cal,
            )
        return {
            "up_count": up,
            "down_count": down,
            "flat_count": flat,
            "sh_sz_turnover_yuan": round(turnover_yuan, 2),
            "trade_date": trade_date,
            "data_time": data_time,
            "source": "eastmoney_stock_get",
        }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"stock_get:{exc}")

    # Third backup (non-push2): THS realtime up/down distribution + Tencent SH/SZ index turnover
    try:
        ths_payload, _ = fetch_json(
            "https://dq.10jqka.com.cn/fuyao/up_down_distribution/distribution/v2/realtime",
            headers={"User-Agent": DEFAULT_MOBILE_UA, "Referer": "https://eq.10jqka.com.cn/"},
        )
        data = ths_payload.get("data") or {}
        up = _safe_int(data.get("up"))
        down = _safe_int(data.get("down"))
        flat = _safe_int(data.get("flat"))
        data_time = str(data.get("last_update_time") or "").strip()
        trade_date = data_time[:10]
        if up + down + flat <= 0:
            raise ValueError("zero breadth counts from ths distribution")
        idx_quotes = fetch_realtime_quotes(["sh000001", "sz399001"])
        turnover_yuan = sum(_safe_float(q.get("amount_yuan")) for q in idx_quotes)
        if not trade_date:
            trade_date = max((q["trade_date"] for q in idx_quotes if q.get("trade_date")), default="")
            data_time = max((q["data_time"] for q in idx_quotes if q.get("data_time")), default="")
        if expected_trade_date:
            assert_fresh_trade_date(
                trade_date,
                expected_trade_date,
                "ths_up_down_breadth",
                allow_previous_trading_day=allow_previous_trading_day,
                cal=cal,
            )
        return {
            "up_count": up,
            "down_count": down,
            "flat_count": flat,
            "sh_sz_turnover_yuan": round(turnover_yuan, 2),
            "trade_date": trade_date,
            "data_time": data_time,
            "source": "ths_distribution",
        }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"ths_distribution:{exc}")

    raise HttpFetchError(f"沪深涨跌广度获取失败: {'; '.join(errors)}")


def fetch_daily_kline(
    code_or_secid: str,
    *,
    limit: int = 60,
    fqt: int = 1,
    is_index: bool = False,
    expected_latest_date: str | None = None,
    allow_previous_trading_day: bool = False,
    cal: TradingCalendar | None = None,
) -> list[dict[str, Any]]:
    """Fetch daily OHLCV bars.

    - Primary: Eastmoney push2his /api/qt/stock/kline/get (fqt=1 forward-adjusted, fqt=0 unadjusted).
    - Backup: Tencent fqkline/get (qfq when fqt=1, raw day when fqt=0; estimates amount_yuan).
    """
    global _PUSH2HIS_SKIP_UNTIL
    secid = code_or_secid if "." in code_or_secid else stock_to_em_secid(code_or_secid)
    code = secid.split(".")[-1]
    errors: list[str] = []

    skip_push2his = (not is_index) and (not secid.startswith("90.")) and (time.monotonic() < _PUSH2HIS_SKIP_UNTIL)
    if not skip_push2his:
        try:
            payload, _ = fetch_json(
                "https://push2his.eastmoney.com/api/qt/stock/kline/get",
                params={
                    "secid": secid,
                    "fields1": "f1,f2,f3,f4,f5,f6",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
                    "klt": 101,
                    "fqt": fqt,
                    "lmt": limit,
                    "end": "20500101",
                },
                headers={"Referer": "https://quote.eastmoney.com/"},
                timeout=6.0,
                retries=1,
            )
            klines = (payload.get("data") or {}).get("klines") or []
            bars: list[dict[str, Any]] = []
            for raw in klines:
                p = str(raw).split(",")
                if len(p) < 11:
                    continue
                bars.append(
                    {
                        "date": p[0][:10],
                        "open": _safe_float(p[1]),
                        "close": _safe_float(p[2]),
                        "high": _safe_float(p[3]),
                        "low": _safe_float(p[4]),
                        "volume_lots": _safe_float(p[5]),
                        "amount_yuan": _safe_float(p[6]),
                        "amplitude_pct": _safe_float(p[7]),
                        "pct_chg": _safe_float(p[8]),
                        "chg": _safe_float(p[9]),
                        "turnover_rate_pct": _safe_float(p[10]),
                        "source": "eastmoney",
                    }
                )
            if bars:
                if expected_latest_date:
                    assert_fresh_trade_date(
                        bars[-1]["date"],
                        expected_latest_date,
                        f"em_kline:{secid}",
                        allow_previous_trading_day=allow_previous_trading_day,
                        cal=cal,
                    )
                return bars
        except Exception as exc:  # noqa: BLE001
            errors.append(f"eastmoney:{exc}")
            if isinstance(exc, HttpFetchError) and not is_index and not secid.startswith("90."):
                _PUSH2HIS_SKIP_UNTIL = time.monotonic() + 180.0

    # Backup: Tencent fqkline (not applicable to Eastmoney 90.BKxxxx boards)
    if not secid.startswith("90."):
        try:
            if is_index:
                tx_sym = f"sh{code}" if secid.startswith("1.") else f"sz{code}"
            else:
                tx_sym = stock_to_tx_code(code)
            adj = "qfq" if fqt == 1 else ""
            payload, _ = fetch_json(
                "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
                params={"param": f"{tx_sym},day,,,{limit},{adj}"},
            )
            node = (payload.get("data") or {}).get(tx_sym) or {}
            raw_bars = node.get("qfqday") if fqt == 1 else node.get("day")
            if not raw_bars:
                raw_bars = node.get("day") or []
            bars = []
            prev_c = 0.0
            for item in raw_bars:
                if len(item) < 6:
                    continue
                op = _safe_float(item[1])
                cl = _safe_float(item[2])
                hi = _safe_float(item[3])
                lo = _safe_float(item[4])
                vol_lots = _safe_float(item[5])
                pct = ((cl - prev_c) / prev_c * 100.0) if prev_c > 0 else 0.0
                bars.append(
                    {
                        "date": str(item[0])[:10],
                        "open": op,
                        "close": cl,
                        "high": hi,
                        "low": lo,
                        "volume_lots": vol_lots,
                        # Index close is index points, never estimate yuan turnover via close*vol*100.
                        "amount_yuan": 0.0 if is_index else round(cl * vol_lots * 100.0, 2),
                        "amplitude_pct": round(((hi - lo) / prev_c * 100.0) if prev_c > 0 else 0.0, 2),
                        "pct_chg": round(pct, 2),
                        "chg": round(cl - prev_c, 2) if prev_c > 0 else 0.0,
                        "turnover_rate_pct": 0.0,
                        "source": "tencent",
                    }
                )
                prev_c = cl
            if bars:
                if expected_latest_date:
                    assert_fresh_trade_date(
                        bars[-1]["date"],
                        expected_latest_date,
                        f"tx_kline:{tx_sym}",
                        allow_previous_trading_day=allow_previous_trading_day,
                        cal=cal,
                    )
                return bars
        except Exception as exc:  # noqa: BLE001
            errors.append(f"tencent:{exc}")

    raise HttpFetchError(f"日线K线获取失败({secid}): {'; '.join(errors)}")


def fetch_full_day_m1_ohlcv(
    code: str,
    *,
    expected_trade_date: str,
) -> dict[str, Any]:
    """Fetch complete 09:30-15:00 1-minute OHLCV bars from Tencent mkline and convert [0,1,3,4,2,5]."""
    from ashare.config import now_beijing
    from ashare.engine.intraday_sim import parse_tx_m1_rows

    tx_sym = stock_to_tx_code(code)
    fetched_at = now_beijing().strftime("%Y-%m-%d %H:%M:%S")
    payload, _ = fetch_json(
        "https://ifzq.gtimg.cn/appstock/app/kline/mkline",
        params={"param": f"{tx_sym},m1,,260"},
        timeout=8.0,
        retries=2,
    )
    node = (payload.get("data") or {}).get(tx_sym) or {}
    raw_rows = node.get("m1") or []
    res = parse_tx_m1_rows(raw_rows, expected_trade_date=expected_trade_date, fetched_at_bj=fetched_at)
    res["code"] = _clean_market_code(code)
    res["source"] = "tencent_m1"
    return res


def _fetch_sohu_sh_sz_turnover_maps(target_trade_date: str) -> tuple[dict[str, float], dict[str, float]]:
    """Backup exact SH+SZ daily yuan turnover via Sohu hisHq (1 request, amount in 万元)."""
    end_dt = date.fromisoformat(target_trade_date)
    start_dt = end_dt - timedelta(days=50)
    payload, _ = fetch_json(
        "https://q.stock.sohu.com/hisHq",
        params={
            "code": "zs_000001,zs_399001",
            "start": start_dt.strftime("%Y%m%d"),
            "end": end_dt.strftime("%Y%m%d"),
        },
    )
    sh_map: dict[str, float] = {}
    sz_map: dict[str, float] = {}
    if not isinstance(payload, list):
        return sh_map, sz_map
    for entry in payload:
        code = str(entry.get("code") or "")
        target_map = sh_map if code == "zs_000001" else sz_map if code == "zs_399001" else None
        if target_map is None:
            continue
        for row in entry.get("hq") or []:
            if len(row) < 9:
                continue
            d_str = str(row[0])[:10]
            amt_wan = _safe_float(row[8])
            if d_str < target_trade_date and amt_wan > 0:
                target_map[d_str] = round(amt_wan * 10000.0, 2)
    return sh_map, sz_map


def fetch_sh_sz_20d_avg_turnover(target_trade_date: str) -> float:
    """Compute prior 20-trading-day average SH+SZ combined turnover (strictly before target_trade_date).

    Primary: Eastmoney push2his index K-line exact yuan turnover.
    Backup: Sohu hisHq zs_000001,zs_399001 exact yuan turnover (1 request).
    """
    errors: list[str] = []
    try:
        sh_bars = fetch_daily_kline("1.000001", limit=30, fqt=0, is_index=True)
        sz_bars = fetch_daily_kline("0.399001", limit=30, fqt=0, is_index=True)
        sh_map = {
            b["date"]: b["amount_yuan"]
            for b in sh_bars
            if b["source"] == "eastmoney" and b["date"] < target_trade_date and b["amount_yuan"] > 0
        }
        sz_map = {
            b["date"]: b["amount_yuan"]
            for b in sz_bars
            if b["source"] == "eastmoney" and b["date"] < target_trade_date and b["amount_yuan"] > 0
        }
        common_dates = sorted(set(sh_map) & set(sz_map))[-20:]
        if len(common_dates) >= 10:
            totals = [sh_map[d] + sz_map[d] for d in common_dates]
            return round(sum(totals) / len(totals), 2)
        errors.append(f"eastmoney_insufficient:{len(common_dates)}")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"eastmoney:{exc}")

    try:
        sh_map, sz_map = _fetch_sohu_sh_sz_turnover_maps(target_trade_date)
        common_dates = sorted(set(sh_map) & set(sz_map))[-20:]
        if len(common_dates) >= 10:
            totals = [sh_map[d] + sz_map[d] for d in common_dates]
            return round(sum(totals) / len(totals), 2)
        errors.append(f"sohu_insufficient:{len(common_dates)}")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"sohu:{exc}")

    raise HttpFetchError(f"近20日沪深成交额获取失败: {'; '.join(errors)}")


def _norm_qdate(qdate: Any) -> str:
    s = "".join(ch for ch in str(qdate or "") if ch.isdigit())
    if len(s) >= 8:
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return ""


def fetch_limit_up_pool(target_trade_date: str) -> dict[str, Any]:
    """Fetch limit-up pool (Eastmoney getTopicZTPool primary, THS backup)."""
    ymd = target_trade_date.replace("-", "")
    errors: list[str] = []

    try:
        payload, _ = fetch_json(
            "https://push2ex.eastmoney.com/getTopicZTPool",
            params={
                "ut": EASTMONEY_POOL_UT,
                "dpt": "wz.ztzt",
                "Pageindex": 0,
                "pagesize": 250,
                "sort": "fbt:asc",
                "date": ymd,
            },
            headers={"Referer": "https://quote.eastmoney.com/"},
        )
        data = payload.get("data")
        if data is not None:
            qdate = _norm_qdate(data.get("qdate"))
            assert_fresh_trade_date(qdate, target_trade_date, "em_zt_pool")
            pool = data.get("pool") or []
            items = [
                {
                    "code": str(it.get("c", "")).strip(),
                    "name": str(it.get("n", "")).strip(),
                    "price": round(_safe_float(it.get("p")) / 1000.0, 2),
                    "pct_chg": round(_safe_float(it.get("zdp")), 2),
                    "amount_yuan": _safe_float(it.get("amount")),
                    "turnover_rate_pct": round(_safe_float(it.get("hs")), 2),
                    "lbc": _safe_int(it.get("lbc"), 1),
                    "first_seal_time": str(it.get("fbt", "")),
                    "last_seal_time": str(it.get("lbt", "")),
                    "seal_fund_yuan": _safe_float(it.get("fund")),
                    "broken_count": _safe_int(it.get("zbc"), 0),
                    "industry": str(it.get("hybk", "")),
                }
                for it in pool
            ]
            return {
                "ok": True,
                "source": "eastmoney",
                "trade_date": qdate,
                "count": _safe_int(data.get("tc"), len(items)),
                "zt_codes": [it["code"] for it in items if it["code"]],
                "items": items,
            }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"eastmoney:{exc}")

    # Backup: THS limit_up_pool
    try:
        payload, _ = fetch_json(
            "https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool",
            params={
                "page": 1,
                "limit": 200,
                "field": "199112,10,9001,330323,330324,330325,9002,330329,133971,133970,1968584,3475914,9003,9004",
                "filter": "HS,GEM2STAR",
                "order_field": "330324",
                "order_type": 0,
                "date": ymd,
            },
            headers={"Referer": "https://data.10jqka.com.cn/datacenterph/limitup/limtupInfo.html"},
        )
        data = payload.get("data") or {}
        d_str = _norm_qdate(data.get("date"))
        assert_fresh_trade_date(d_str, target_trade_date, "ths_zt_pool")
        raw_items = data.get("info") or []
        items = [
            {
                "code": str(it.get("code", "")).strip(),
                "name": str(it.get("name", "")).strip(),
                "price": _safe_float(it.get("latest")),
                "pct_chg": round(_safe_float(it.get("change_rate")), 2),
                "amount_yuan": _safe_float(it.get("currency_value")),
                "turnover_rate_pct": round(_safe_float(it.get("turnover_rate")), 2),
                "lbc": _safe_int(it.get("high_days"), 1),
                "first_seal_time": str(it.get("first_limit_up_time", "")),
                "last_seal_time": str(it.get("last_limit_up_time", "")),
                "seal_fund_yuan": _safe_float(it.get("order_amount")),
                "broken_count": _safe_int(it.get("open_num"), 0),
                "industry": str(it.get("reason_type", "")),
            }
            for it in raw_items
        ]
        total = _safe_int((data.get("page") or {}).get("total"), len(items))
        return {
            "ok": True,
            "source": "ths",
            "trade_date": d_str,
            "count": total,
            "zt_codes": [it["code"] for it in items if it["code"]],
            "items": items,
        }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"ths:{exc}")

    raise HttpFetchError(f"涨停池获取失败({target_trade_date}): {'; '.join(errors)}")


def fetch_limit_down_pool(
    target_trade_date: str,
    *,
    cal: TradingCalendar | None = None,
) -> dict[str, Any]:
    """Fetch non-ST limit-down pool (Eastmoney getTopicDTPool primary, clist ascending backup)."""
    ymd = target_trade_date.replace("-", "")
    errors: list[str] = []

    try:
        payload, _ = fetch_json(
            "https://push2ex.eastmoney.com/getTopicDTPool",
            params={
                "ut": EASTMONEY_POOL_UT,
                "dpt": "wz.ztzt",
                "Pageindex": 0,
                "pagesize": 250,
                "sort": "fund:asc",
                "date": ymd,
            },
            headers={"Referer": "https://quote.eastmoney.com/"},
        )
        data = payload.get("data")
        if data is not None:
            qdate = _norm_qdate(data.get("qdate"))
            assert_fresh_trade_date(qdate, target_trade_date, "em_dt_pool")
            pool = data.get("pool") or []
            items = [
                {
                    "code": str(it.get("c", "")).strip(),
                    "name": str(it.get("n", "")).strip(),
                    "price": round(_safe_float(it.get("p")) / 1000.0, 2),
                    "pct_chg": round(_safe_float(it.get("zdp")), 2),
                    "amount_yuan": _safe_float(it.get("amount")),
                    "seal_fund_yuan": _safe_float(it.get("fund")),
                    "days": _safe_int(it.get("days"), 1),
                    "open_count": _safe_int(it.get("oc"), 0),
                    "industry": str(it.get("hybk", "")),
                }
                for it in pool
            ]
            return {
                "ok": True,
                "source": "eastmoney_dt_pool",
                "trade_date": qdate,
                "count": _safe_int(data.get("tc"), len(items)),
                "dt_codes": [it["code"] for it in items if it["code"]],
                "items": items,
            }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"dt_pool:{exc}")

    # Backup: Eastmoney clist ascending top 2 pages (non-ST, >=5 listed days, ROUND_HALF_UP limit_down)
    try:
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        latest_date = ""
        for pn in (1, 2):
            payload = _em_push2_json(
                "/api/qt/clist/get",
                {
                    "pn": pn,
                    "pz": 100,
                    "po": 0,
                    "np": 1,
                    "fltt": 2,
                    "invt": 2,
                    "fid": "f3",
                    "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23",
                    "fields": "f2,f3,f6,f12,f14,f18,f26,f124",
                },
            )
            diff = (payload.get("data") or {}).get("diff") or []
            for row in diff:
                code = str(row.get("f12", "")).strip()
                name = str(row.get("f14", "")).strip()
                if not code or code in seen or is_st_name(name):
                    continue
                seen.add(code)
                d_str, _ = _unix_ts_to_bj(row.get("f124"))
                if d_str > latest_date:
                    latest_date = d_str
                if cal is not None:
                    listed = cal.listed_trading_days(str(row.get("f26", "")), target_trade_date)
                    if listed is not None and listed <= 5:
                        continue
                price = _safe_float(row.get("f2"))
                prev_close = _safe_float(row.get("f18"))
                if price <= 0 or prev_close <= 0:
                    continue
                limit_down, _ = calc_limit_prices(prev_close, code, is_st=False, trade_date=target_trade_date)
                if price <= limit_down + 1e-6:
                    items.append(
                        {
                            "code": code,
                            "name": name,
                            "price": price,
                            "pct_chg": round(_safe_float(row.get("f3")), 2),
                            "amount_yuan": _safe_float(row.get("f6")),
                            "seal_fund_yuan": 0.0,
                            "days": 1,
                            "open_count": 0,
                            "industry": "",
                        }
                    )
        if latest_date:
            assert_fresh_trade_date(latest_date, target_trade_date, "em_dt_clist_backup")
        return {
            "ok": True,
            "source": "eastmoney_clist_backup",
            "trade_date": latest_date or target_trade_date,
            "count": len(items),
            "dt_codes": [it["code"] for it in items],
            "items": items,
        }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"clist_backup:{exc}")

    raise HttpFetchError(f"跌停池获取失败({target_trade_date}): {'; '.join(errors)}")


def fetch_broken_limit_pool(target_trade_date: str) -> dict[str, Any]:
    """Fetch broken limit-up (炸板) pool — degradable if unavailable."""
    ymd = target_trade_date.replace("-", "")
    try:
        payload, _ = fetch_json(
            "https://push2ex.eastmoney.com/getTopicZBPool",
            params={
                "ut": EASTMONEY_POOL_UT,
                "dpt": "wz.ztzt",
                "Pageindex": 0,
                "pagesize": 250,
                "sort": "fbt:asc",
                "date": ymd,
            },
            headers={"Referer": "https://quote.eastmoney.com/"},
        )
        data = payload.get("data")
        if data is None:
            return {"ok": False, "source": "none", "trade_date": "", "count": 0, "zb_codes": [], "items": [], "error": "empty data"}
        qdate = _norm_qdate(data.get("qdate"))
        assert_fresh_trade_date(qdate, target_trade_date, "em_zb_pool")
        pool = data.get("pool") or []
        items = [
            {
                "code": str(it.get("c", "")).strip(),
                "name": str(it.get("n", "")).strip(),
                "price": round(_safe_float(it.get("p")) / 1000.0, 2),
                "limit_up": round(_safe_float(it.get("ztp")) / 1000.0, 2),
                "pct_chg": round(_safe_float(it.get("zdp")), 2),
                "amount_yuan": _safe_float(it.get("amount")),
                "broken_count": _safe_int(it.get("zbc"), 1),
                "industry": str(it.get("hybk", "")),
            }
            for it in pool
        ]
        return {
            "ok": True,
            "source": "eastmoney",
            "trade_date": qdate,
            "count": _safe_int(data.get("tc"), len(items)),
            "zb_codes": [it["code"] for it in items if it["code"]],
            "items": items,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "source": "none",
            "trade_date": "",
            "count": 0,
            "zb_codes": [],
            "items": [],
            "error": str(exc),
        }


def fetch_yesterday_zt_performance(
    target_trade_date: str,
    *,
    prev_zt_codes: list[str] | None = None,
) -> dict[str, Any]:
    """Compute yesterday limit-up stocks' average return today.

    - Normal path: derive from yesterday snapshot's market_summary.zt_codes + 1 batch quote call.
    - Cold-start path: Eastmoney https://push2ex.eastmoney.com/getYesterdayZTPool.
    """
    if prev_zt_codes:
        try:
            quotes = fetch_realtime_quotes(prev_zt_codes, expected_trade_date=target_trade_date)
            valid = [q for q in quotes if not q.get("suspended") and q.get("prev_close", 0) > 0]
            avg_pct = round(sum(q["pct_chg"] for q in valid) / len(valid), 2) if valid else None
            return {
                "ok": True,
                "source": "snapshot_derived",
                "trade_date": target_trade_date,
                "prev_zt_cnt": len(prev_zt_codes),
                "prev_zt_avg_pct": avg_pct,
            }
        except Exception:  # noqa: BLE001 - fall through to cold-start endpoint
            pass

    ymd = target_trade_date.replace("-", "")
    try:
        payload, _ = fetch_json(
            "https://push2ex.eastmoney.com/getYesterdayZTPool",
            params={
                "ut": EASTMONEY_POOL_UT,
                "dpt": "wz.ztzt",
                "Pageindex": 0,
                "pagesize": 250,
                "sort": "zs:desc",
                "date": ymd,
            },
            headers={"Referer": "https://quote.eastmoney.com/"},
        )
        data = payload.get("data")
        if data is not None:
            qdate = _norm_qdate(data.get("qdate"))
            assert_fresh_trade_date(qdate, target_trade_date, "em_yesterday_zt_pool")
            pool = data.get("pool") or []
            pcts = [_safe_float(it.get("zdp")) for it in pool]
            avg_pct = round(sum(pcts) / len(pcts), 2) if pcts else None
            return {
                "ok": True,
                "source": "eastmoney_yesterday_zt",
                "trade_date": qdate,
                "prev_zt_cnt": _safe_int(data.get("tc"), len(pool)),
                "prev_zt_avg_pct": avg_pct,
            }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "source": "none",
            "trade_date": "",
            "prev_zt_cnt": 0,
            "prev_zt_avg_pct": None,
            "error": str(exc),
        }

    return {
        "ok": False,
        "source": "none",
        "trade_date": "",
        "prev_zt_cnt": 0,
        "prev_zt_avg_pct": None,
        "error": "empty yesterday zt pool",
    }
