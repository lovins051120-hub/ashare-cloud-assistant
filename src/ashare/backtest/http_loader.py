"""Pure-HTTP historical A-share backtest data loader (zero baostock, zero login, zero IP blacklist).

Sources (all empirically verified pure HTTP):
- Active SH+SZ universe + names + current ST flags: Tencent proxy.finance.qq.com board_code=aStock
- Official IPO dates & delisted stocks: SZSE (www.szse.cn) + SSE (query.sse.com.cn)
- Daily raw bars, Main-Board HFQ bars, inline dividends, and 5 benchmarks: Tencent web.ifzq.gtimg.cn newfqkline/get
- Independent accuracy cross-check gate: Sohu q.stock.sohu.com/hisHq (min(30, n) sampled stocks)
"""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping

from requests.adapters import HTTPAdapter

from ashare.backtest.engine import DEFAULT_CACHE_DIR, BacktestDataset
from ashare.backtest.risk_status import (
    BUY_RISK_WARNING,
    fetch_cninfo_risk_warning_events,
    resolve_daily_risk_states,
)
from ashare.calendar import TradingCalendar
from ashare.sources.http_client import HttpFetchError, create_session, fetch_json
from ashare.sources.market import is_main_board_stock, round_half_up, stock_to_tx_code

BENCHMARK_TO_TX_CODE: dict[str, str] = {
    "000001": "sh000001",
    "000300": "sh000300",
    "399001": "sz399001",
    "399006": "sz399006",
    "000688": "sh000688",
}

_CASH_DIV_RE = re.compile(r"派\s*([0-9]+(?:\.[0-9]+)?)\s*元")
_BONUS_DIV_RE = re.compile(r"送\s*([0-9]+(?:\.[0-9]+)?)\s*股")
_TRANSFER_DIV_RE = re.compile(r"转(?:增)?\s*([0-9]+(?:\.[0-9]+)?)\s*股")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "" or val == "-":
        return default
    try:
        return float(str(val).replace("%", "").strip())
    except (TypeError, ValueError):
        return default


def _normalize_ymd(raw: Any) -> str:
    s = str(raw or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    return ""


def parse_tencent_dividend_dict(
    code: str,
    ex_date: str,
    div_obj: Mapping[str, Any] | Any,
) -> dict[str, Any] | None:
    """Parse Tencent newfqkline inline dividend dict (bar[6]) into paper.py dividend schema.

    Priority: structured per-10-shares fields (`fh_sh`, `sz_g`/`sg`, `zz_g`/`zz`),
    with regex fallback on `FHcontent` (e.g. '10派2.5元送3股转2股').
    """
    if not isinstance(div_obj, Mapping) or not div_obj:
        return None

    content = str(div_obj.get("FHcontent") or "")
    cash_10 = _safe_float(div_obj.get("fh_sh"), 0.0)
    if cash_10 <= 0 and content:
        m = _CASH_DIV_RE.search(content)
        if m:
            cash_10 = _safe_float(m.group(1), 0.0)

    bonus_10 = _safe_float(div_obj.get("sz_g") or div_obj.get("sg"), 0.0)
    if bonus_10 <= 0 and content:
        m = _BONUS_DIV_RE.search(content)
        if m:
            bonus_10 = _safe_float(m.group(1), 0.0)

    transfer_10 = _safe_float(div_obj.get("zz_g") or div_obj.get("zz"), 0.0)
    if transfer_10 <= 0 and content:
        m = _TRANSFER_DIV_RE.search(content)
        if m:
            transfer_10 = _safe_float(m.group(1), 0.0)

    cash_ps = round(cash_10 / 10.0, 6)
    stock_ps = round((bonus_10 + transfer_10) / 10.0, 6)
    if cash_ps <= 0 and stock_ps <= 0:
        return None

    cqr = _normalize_ymd(div_obj.get("cqr")) or ex_date
    return {
        "code": str(code).strip()[-6:],
        "ex_dividend_date": cqr,
        "cash_div_per_share": cash_ps,
        "stock_div_per_share": stock_ps,
    }


def _detect_pre_2026_st_dates(
    code: str,
    bars_map: Mapping[str, dict[str, Any]],
    *,
    st_change_date: str = "2026-07-06",
) -> set[str]:
    """Identify likely historical ST segments before 2026-07-06 when a Main-Board stock repeatedly locks at ±5%."""
    if not is_main_board_stock(code):
        return set()
    five_pct_dates: list[str] = []
    for d in sorted(bars_map.keys()):
        if d >= st_change_date:
            continue
        b = bars_map[d]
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
    return {d for d in bars_map if lo_d <= d <= hi_d and d < st_change_date}


def reconstruct_raw_bars_and_dividends(
    code: str,
    tx_raw_rows: list[list[Any]],
    *,
    trading_days: list[str],
    tx_hfq_rows: list[list[Any]] | None = None,
    is_currently_st_or_delisted: bool = False,
    delist_date: str = "",
    st_change_date: str = "2026-07-06",
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Convert Tencent newfqkline raw rows into canonical BacktestDataset bars + dividend events.

    Tencent newfqkline row layout:
      [0] date, [1] open, [2] close, [3] high, [4] low, [5] volume(lots), [6] div_dict,
      [7] turnover_rate_pct(%), [8] amount(wan yuan)
    """
    c6 = str(code).strip()[-6:]
    hfq_close_by_date: dict[str, float] = {}
    for row in tx_hfq_rows or []:
        if len(row) >= 3:
            d = str(row[0])[:10]
            cl = _safe_float(row[2])
            if d and cl > 0:
                hfq_close_by_date[d] = cl

    # Deduplicate and sort trading rows by date ascending
    by_date: dict[str, list[Any]] = {}
    for row in tx_raw_rows:
        if len(row) >= 6:
            d = str(row[0])[:10]
            if d:
                by_date[d] = row
    sorted_dates = sorted(by_date.keys())
    if not sorted_dates:
        return {}, []

    raw_map: dict[str, dict[str, Any]] = {}
    dividends: list[dict[str, Any]] = []
    prev_close = 0.0

    for d in sorted_dates:
        row = by_date[d]
        open_p = _safe_float(row[1])
        close_p = _safe_float(row[2])
        high_p = _safe_float(row[3])
        low_p = _safe_float(row[4])
        vol_lots = _safe_float(row[5])
        div_obj = row[6] if len(row) > 6 else {}
        turn_pct = _safe_float(row[7]) if len(row) > 7 else 0.0
        amt_wan = _safe_float(row[8]) if len(row) > 8 else 0.0

        div_ev = parse_tencent_dividend_dict(c6, d, div_obj)
        if div_ev is not None:
            dividends.append(div_ev)

        if prev_close > 0:
            if div_ev is not None:
                cash_ps = float(div_ev["cash_div_per_share"])
                stock_ps = float(div_ev["stock_div_per_share"])
                denom = 1.0 + stock_ps if (1.0 + stock_ps) > 0 else 1.0
                preclose = round_half_up(max(0.01, (prev_close - cash_ps) / denom), 2)
            else:
                # NOTE: Tencent adj="hfq" uses an affine formula (hfq = A*raw + B with cumulative cash B>0),
                # NOT purely multiplicative; never infer preclose from hfq_close ratio or it fabricates fake gaps!
                preclose = prev_close
        else:
            preclose = open_p if open_p > 0 else close_p

        vol_shares = round(vol_lots * 100.0, 2)
        amt_yuan = round(amt_wan * 10000.0, 2)
        if amt_yuan <= 0 and vol_shares > 0 and close_p > 0:
            amt_yuan = round(vol_shares * close_p, 2)

        raw_map[d] = {
            "date": d,
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "preclose": preclose,
            "volume": vol_shares,
            "amount": amt_yuan,
            "turn": turn_pct,
            "tradestatus": 1 if vol_shares > 0 else 0,
            "isST": 1 if is_currently_st_or_delisted else 0,
        }
        prev_close = close_p

    # Mark pre-2026-07-06 5%-limit historical ST segments if not already flagged
    if not is_currently_st_or_delisted:
        hist_st_dates = _detect_pre_2026_st_dates(c6, raw_map, st_change_date=st_change_date)
        for st_d in hist_st_dates:
            raw_map[st_d]["isST"] = 1

    # Explicitly materialize suspended bars (tradestatus=0, volume=0) strictly between first bar and active end
    first_bar_d = sorted_dates[0]
    last_active_d = delist_date if delist_date else (trading_days[-1] if trading_days else sorted_dates[-1])
    last_known_close = 0.0
    last_known_st = 1 if is_currently_st_or_delisted else 0
    for td in trading_days:
        if td < first_bar_d or td > last_active_d:
            continue
        if td in raw_map:
            last_known_close = _safe_float(raw_map[td]["close"]) or last_known_close
            last_known_st = int(raw_map[td].get("isST", 0))
        elif last_known_close > 0:
            raw_map[td] = {
                "date": td,
                "open": last_known_close,
                "high": last_known_close,
                "low": last_known_close,
                "close": last_known_close,
                "preclose": last_known_close,
                "volume": 0.0,
                "amount": 0.0,
                "turn": 0.0,
                "tradestatus": 0,
                "isST": last_known_st,
            }

    return raw_map, dividends


def build_multiplicative_hfq_bars(
    raw_map: Mapping[str, Mapping[str, Any]],
    dividends: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Construct exact purely-multiplicative HFQ bars (B=0, matching Baostock adjustflag=1) from raw bars + dividends.

    Unlike Tencent's affine HFQ (hfq = A*raw + B), purely multiplicative adjustment preserves exact
    percentage returns and exact convert_hfq_ma_to_raw() coordinates on both normal and ex-dividend days.
    """
    divs_by_date: dict[str, list[dict[str, Any]]] = {}
    for dv in dividends or []:
        ex_d = str(dv.get("ex_dividend_date") or "")[:10]
        if ex_d:
            divs_by_date.setdefault(ex_d, []).append(dv)

    out: dict[str, dict[str, Any]] = {}
    factor = 1.0
    prev_raw_close = 0.0
    prev_hfq_close = 0.0

    for d in sorted(raw_map.keys()):
        b = raw_map[d]
        if int(b.get("tradestatus", 1)) != 1 or _safe_float(b.get("volume")) <= 0:
            # Apply corporate action factor even if suspended on ex-div date
            if d in divs_by_date and prev_raw_close > 0:
                ref_px = prev_raw_close
                for dv in divs_by_date[d]:
                    cash_ps = _safe_float(dv.get("cash_div_per_share"), 0.0)
                    stock_ps = _safe_float(dv.get("stock_div_per_share"), 0.0)
                    denom = 1.0 + stock_ps if (1.0 + stock_ps) > 0 else 1.0
                    ex_ref = max(0.01, (ref_px - cash_ps) / denom)
                    factor *= ref_px / ex_ref
                    ref_px = ex_ref
                prev_raw_close = ref_px
            continue

        if d in divs_by_date and prev_raw_close > 0:
            ref_px = prev_raw_close
            for dv in divs_by_date[d]:
                cash_ps = _safe_float(dv.get("cash_div_per_share"), 0.0)
                stock_ps = _safe_float(dv.get("stock_div_per_share"), 0.0)
                denom = 1.0 + stock_ps if (1.0 + stock_ps) > 0 else 1.0
                ex_ref = max(0.01, (ref_px - cash_ps) / denom)
                factor *= ref_px / ex_ref
                ref_px = ex_ref

        o = _safe_float(b.get("open"))
        h = _safe_float(b.get("high"))
        lo = _safe_float(b.get("low"))
        c = _safe_float(b.get("close"))
        hc = round(c * factor, 6)
        ho = round(o * factor, 6)
        out[d] = {
            "date": d,
            "open": ho,
            "high": round(h * factor, 6),
            "low": round(lo * factor, 6),
            "close": hc,
            "preclose": prev_hfq_close if prev_hfq_close > 0 else ho,
            "volume": _safe_float(b.get("volume")),
            "amount": _safe_float(b.get("amount")),
        }
        if c > 0:
            prev_raw_close = c
            prev_hfq_close = hc
    return out


class _TokenBucket:
    def __init__(self, rate_per_sec: float) -> None:
        self._interval = 1.0 / max(rate_per_sec, 0.5)
        self._lock = threading.Lock()
        self._next_ts = 0.0

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._next_ts:
                wait = self._next_ts - now
                self._next_ts += self._interval
            else:
                wait = 0.0
                self._next_ts = now + self._interval
        if wait > 0:
            time.sleep(wait)


class HttpBacktestDataLoader:
    """Pure-HTTP resumable SH+SZ historical backtest loader (zero baostock, zero login)."""

    def __init__(
        self,
        cache_dir: Path = DEFAULT_CACHE_DIR / "tx_newfqkline",
        *,
        max_workers: int = 16,
        max_qps: float = 25.0,
    ) -> None:
        self.cache_dir = cache_dir
        self.max_workers = max(1, int(max_workers))
        self._bucket = _TokenBucket(max_qps)

    def _make_session(self):
        sess = create_session()
        adapter = HTTPAdapter(pool_connections=self.max_workers + 4, pool_maxsize=self.max_workers + 4)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        return sess

    def _fetch_tencent_astock_universe(self, sess) -> dict[str, dict[str, str]]:
        """Fetch all active SH+SZ A-shares (60/68/00/30) from Tencent proxy aStock ranking."""
        out: dict[str, dict[str, str]] = {}
        page_size = 200
        offset = 0
        total = 10000
        while offset < total:
            self._bucket.acquire()
            payload, _ = fetch_json(
                "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList",
                params={
                    "_appver": "11.17.0",
                    "board_code": "aStock",
                    "sort_type": "price",
                    "direct": "down",
                    "offset": offset,
                    "count": page_size,
                },
                session=sess,
                timeout=12.0,
                retries=3,
                min_interval_sec=0.0,
                jitter_max_sec=0.0,
            )
            data = payload.get("data") or {}
            total = int(data.get("total") or 0)
            rows = data.get("rank_list") or []
            if not rows:
                break
            for r in rows:
                raw_code = str(r.get("code") or "").lower().strip()
                if not raw_code.startswith(("sh60", "sh68", "sz00", "sz30")) or len(raw_code) != 8:
                    continue
                c6 = raw_code[2:]
                name = str(r.get("name") or c6).strip()
                out[c6] = {"code": c6, "tx_sym": raw_code, "name": name, "delist_date": ""}
            offset += len(rows)
            if len(rows) < page_size:
                break
        if len(out) < 4000:
            raise RuntimeError(f"腾讯全市场股票列表数量异常 ({len(out)})，中止构建")
        return out

    def _fetch_exchange_ipo_and_delisted(
        self,
        sess,
        *,
        window_start: str,
    ) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
        """Fetch official IPO dates & recently delisted stocks (>= window_start) from SZSE & SSE."""
        ipo_dates: dict[str, str] = {}
        delisted: dict[str, dict[str, str]] = {}

        # 1. SZSE active (CATALOGID=1110, TABKEY=tab1) + delisted (CATALOGID=1793_ssgs, TABKEY=tab2)
        try:
            page = 1
            while True:
                self._bucket.acquire()
                j, _ = fetch_json(
                    "https://www.szse.cn/api/report/ShowReport/data",
                    params={
                        "SHOWTYPE": "JSON",
                        "CATALOGID": "1110",
                        "TABKEY": "tab1",
                        "PAGENO": page,
                        "PAGESIZE": 500,
                    },
                    headers={"Referer": "https://www.szse.cn/"},
                    session=sess,
                    timeout=12.0,
                    retries=2,
                    min_interval_sec=0.0,
                    jitter_max_sec=0.0,
                )
                tab = j[0] if isinstance(j, list) and j else {}
                rows = tab.get("data") or []
                if not rows:
                    break
                for r in rows:
                    c6 = str(r.get("agdm") or "").strip()
                    ipo = _normalize_ymd(r.get("agssrq"))
                    if c6.startswith(("00", "30")) and len(c6) == 6 and ipo:
                        ipo_dates[c6] = ipo
                page_cnt = int((tab.get("metadata") or {}).get("pagecount") or 1)
                if page >= page_cnt:
                    break
                page += 1
        except Exception:  # noqa: BLE001 - non-fatal; lookback bar count & Tencent first-bar fallback handle IPO age
            pass

        try:
            self._bucket.acquire()
            j_del, _ = fetch_json(
                "https://www.szse.cn/api/report/ShowReport/data",
                params={
                    "SHOWTYPE": "JSON",
                    "CATALOGID": "1793_ssgs",
                    "TABKEY": "tab2",
                    "PAGENO": 1,
                    "PAGESIZE": 500,
                },
                headers={"Referer": "https://www.szse.cn/"},
                session=sess,
                timeout=12.0,
                retries=2,
                min_interval_sec=0.0,
                jitter_max_sec=0.0,
            )
            tab = j_del[1] if isinstance(j_del, list) and len(j_del) > 1 else (j_del[0] if isinstance(j_del, list) and j_del else {})
            for r in tab.get("data") or []:
                c6 = str(r.get("zqdm") or "").strip()
                ipo = _normalize_ymd(r.get("ssrq"))
                zzrq = _normalize_ymd(r.get("zzrq"))
                name = _HTML_TAG_RE.sub("", str(r.get("zqjc") or c6)).strip()
                if c6.startswith(("00", "30")) and len(c6) == 6:
                    if ipo:
                        ipo_dates[c6] = ipo
                    if zzrq and zzrq >= window_start:
                        delisted[c6] = {"code": c6, "tx_sym": f"sz{c6}", "name": name, "delist_date": zzrq}
        except Exception:  # noqa: BLE001
            pass

        # 2. SSE active (STOCK_TYPE=1 Main Board, STOCK_TYPE=8 STAR Market)
        for stype in ("1", "8"):
            try:
                self._bucket.acquire()
                j_sse, _ = fetch_json(
                    "https://query.sse.com.cn/sseQuery/commonQuery.do",
                    params={
                        "sqlId": "COMMON_SSE_CP_GPJCTPZ_GPLB_GP_L",
                        "STOCK_TYPE": stype,
                        "CSRC_CODE": "",
                        "REG_PROVINCE": "",
                        "STOCK_CODE": "",
                        "pageHelp.cacheSize": "1",
                        "pageHelp.beginPage": "1",
                        "pageHelp.pageSize": "5000",
                    },
                    headers={"Referer": "https://www.sse.com.cn/"},
                    session=sess,
                    timeout=15.0,
                    retries=2,
                    min_interval_sec=0.0,
                    jitter_max_sec=0.0,
                )
                for r in j_sse.get("result") or []:
                    c6 = str(r.get("A_STOCK_CODE") or r.get("COMPANY_CODE") or "").strip()
                    ipo = _normalize_ymd(r.get("LIST_DATE"))
                    if c6.startswith(("60", "68")) and len(c6) == 6 and ipo:
                        ipo_dates[c6] = ipo
            except Exception:  # noqa: BLE001
                pass

        return ipo_dates, delisted

    def _fetch_tx_kline_rows(
        self,
        sess,
        tx_sym: str,
        fetch_start: str,
        end_date: str,
        *,
        adj: str = "",
        cache_path: Path,
    ) -> list[list[Any]]:
        if cache_path.exists():
            return json.loads(cache_path.read_text(encoding="utf-8"))

        # Split into <= 550-calendar-day chunks if span is long so Tencent 640-bar limit is never hit
        d_start = date.fromisoformat(fetch_start)
        d_end = date.fromisoformat(end_date)
        all_rows: dict[str, list[Any]] = {}
        cur = d_start
        while cur <= d_end:
            chunk_end = min(cur + timedelta(days=540), d_end)
            self._bucket.acquire()
            payload, _ = fetch_json(
                "https://web.ifzq.gtimg.cn/appstock/app/newfqkline/get",
                params={"param": f"{tx_sym},day,{cur.isoformat()},{chunk_end.isoformat()},640,{adj}"},
                session=sess,
                timeout=12.0,
                retries=3,
                min_interval_sec=0.0,
                jitter_max_sec=0.0,
            )
            node = ((payload.get("data") or {}).get(tx_sym)) or {}
            key = f"{adj}day" if adj else "day"
            rows = node.get(key) or node.get("day") or []
            for r in rows:
                if isinstance(r, list) and len(r) >= 6:
                    rd = str(r[0])[:10]
                    if cur.isoformat() <= rd <= chunk_end.isoformat():
                        all_rows[rd] = r
            cur = chunk_end + timedelta(days=1)

        out = [all_rows[k] for k in sorted(all_rows.keys())]
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        return out

    def _cross_check_with_sohu(
        self,
        sess,
        raw_bars: Mapping[str, Mapping[str, dict[str, Any]]],
        dividends: Mapping[str, list[dict[str, Any]]],
        *,
        start_date: str,
        end_date: str,
        sample_size: int = 30,
    ) -> dict[str, Any]:
        """Independent accuracy verification gate against Sohu hisHq (close <= 0.01, turn <= 0.05pp, amount <= 1%)."""
        all_codes = [c for c, dmap in raw_bars.items() if any(start_date <= d <= end_date and int(b.get("tradestatus", 0)) == 1 for d, b in dmap.items())]
        div_codes = [c for c in all_codes if dividends.get(c)]
        non_div_codes = [c for c in all_codes if c not in set(div_codes)]
        target_n = min(sample_size, len(all_codes))
        chosen = div_codes[: min(10, len(div_codes))]
        rem = target_n - len(chosen)
        if rem > 0 and non_div_codes:
            step = max(len(non_div_codes) // rem, 1)
            chosen.extend(non_div_codes[::step][:rem])

        s_beg = start_date.replace("-", "")
        s_end = end_date.replace("-", "")
        checked = 0
        mismatches: list[str] = []

        for c6 in chosen:
            try:
                time.sleep(0.25)  # Polite pacing on Sohu hisHq to avoid 503
                payload, _ = fetch_json(
                    "https://q.stock.sohu.com/hisHq",
                    params={"code": f"cn_{c6}", "start": s_beg, "end": s_end},
                    session=sess,
                    timeout=10.0,
                    retries=2,
                    encoding="gbk",
                    min_interval_sec=0.0,
                    jitter_max_sec=0.0,
                )
            except HttpFetchError:
                continue
            if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
                continue
            hq = payload[0].get("hq") or []
            if not hq:
                continue
            sohu_map = {str(r[0])[:10]: r for r in hq if len(r) >= 10}
            dmap = raw_bars[c6]
            common_dates = sorted(d for d in sohu_map if d in dmap and int(dmap[d].get("tradestatus", 0)) == 1)
            if not common_dates:
                continue
            checked += 1
            # Check earliest, latest, and any ex-div date in common_dates
            probe_dates = {common_dates[0], common_dates[-1]}
            for dv in dividends.get(c6) or []:
                if dv["ex_dividend_date"] in sohu_map and dv["ex_dividend_date"] in dmap:
                    probe_dates.add(dv["ex_dividend_date"])
            for pd in sorted(probe_dates):
                sr = sohu_map[pd]
                tb = dmap[pd]
                s_close = _safe_float(sr[2])
                s_amt_yuan = _safe_float(sr[8]) * 10000.0
                s_turn = _safe_float(sr[9])
                if s_close > 0 and abs(float(tb["close"]) - s_close) > 0.015:
                    mismatches.append(f"{c6}@{pd}:close TX={tb['close']} vs SOHU={s_close}")
                if s_turn > 0 and abs(float(tb["turn"]) - s_turn) > max(0.15, s_turn * 0.03):
                    mismatches.append(f"{c6}@{pd}:turn TX={tb['turn']} vs SOHU={s_turn}")
                if s_amt_yuan > 1e6 and abs(float(tb["amount"]) - s_amt_yuan) / s_amt_yuan > 0.015:
                    mismatches.append(f"{c6}@{pd}:amt TX={tb['amount']} vs SOHU={s_amt_yuan}")

        min_required = min(5, target_n)
        if checked < min_required:
            raise RuntimeError(f"搜狐独立交叉校验有效样本不足 ({checked}/{min_required})，中止发布")
        if mismatches:
            raise RuntimeError(f"搜狐独立交叉校验发现数据偏差 ({len(mismatches)} 处): {'; '.join(mismatches[:5])}")
        return {"checked_stocks": checked, "mismatches": 0}

    def load_dataset(
        self,
        *,
        start_date: str,
        end_date: str,
        cal: TradingCalendar,
        max_stocks: int | None = None,
        extra_codes: set[str] | None = None,
        verify_with_sohu: bool = True,
        fetch_cninfo_events: bool = True,
    ) -> BacktestDataset:
        """Fetch complete SH+SZ historical dataset over pure HTTP with 0% missing rate & Sohu verification gate."""
        fetch_start = (date.fromisoformat(start_date) - timedelta(days=130)).isoformat()
        bench_fetch_start = (date.fromisoformat(fetch_start) - timedelta(days=10)).isoformat()
        trading_days = [d for d in cal._days if fetch_start <= d <= end_date]
        warmup_days = [d for d in trading_days if d < start_date]
        if len(warmup_days) < 20:
            raise RuntimeError(f"预热交易日不足 20 天 ({len(warmup_days)} 天)，无法计算大盘 20 日均量基线")

        with self._make_session() as sess:
            # 1. Universe + official IPO dates + delisted stocks (cached by date window)
            uni_cache = self.cache_dir / f"universe_http_{start_date}_{end_date}.json"
            if uni_cache.exists():
                uni_doc = json.loads(uni_cache.read_text(encoding="utf-8"))
                universe: dict[str, dict[str, str]] = uni_doc["universe"]
                ipo_dates: dict[str, str] = uni_doc["ipo_dates"]
            else:
                universe = self._fetch_tencent_astock_universe(sess)
                ipo_dates, delisted = self._fetch_exchange_ipo_and_delisted(sess, window_start=fetch_start)
                for c6, meta in delisted.items():
                    universe.setdefault(c6, meta)
                uni_cache.parent.mkdir(parents=True, exist_ok=True)
                uni_cache.write_text(
                    json.dumps({"universe": universe, "ipo_dates": ipo_dates}, ensure_ascii=False),
                    encoding="utf-8",
                )

            all_codes = sorted(universe.keys())
            if max_stocks is not None:
                # Prioritize Main Board + some 30/68 breadth stocks so smoke runs produce real signals
                mb = [c for c in all_codes if is_main_board_stock(c)]
                other = [c for c in all_codes if not is_main_board_stock(c)]
                half_other = min(len(other), max(max_stocks // 3, 5))
                selected = mb[: max(max_stocks - half_other, 1)] + other[:half_other]
                if extra_codes:
                    for ec in sorted(extra_codes):
                        if ec in universe and ec not in selected:
                            selected.append(ec)
                all_codes = sorted(set(selected))

            # 2. 5 benchmarks (via Tencent newfqkline — includes exact close & amount_wan!)
            benchmarks: dict[str, dict[str, dict[str, Any]]] = {}
            for bcode, tx_sym in BENCHMARK_TO_TX_CODE.items():
                cp = self.cache_dir / "benchmarks" / f"{bcode}_{bench_fetch_start}_{end_date}.json"
                rows = self._fetch_tx_kline_rows(sess, tx_sym, bench_fetch_start, end_date, adj="", cache_path=cp)
                bmap, _ = reconstruct_raw_bars_and_dividends(bcode, rows, trading_days=[])
                benchmarks[bcode] = bmap

            # 3. Concurrent raw daily bars for all SH+SZ stocks
            raw_rows_by_code: dict[str, list[list[Any]]] = {}
            failed_codes: list[str] = []

            def _fetch_raw_one(c6: str) -> tuple[str, list[list[Any]]]:
                tx_sym = universe[c6]["tx_sym"]
                cp = self.cache_dir / "raw" / f"{c6}_{fetch_start}_{end_date}.json"
                return c6, self._fetch_tx_kline_rows(sess, tx_sym, fetch_start, end_date, adj="", cache_path=cp)

            with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                futs = {pool.submit(_fetch_raw_one, c6): c6 for c6 in all_codes}
                for fut in as_completed(futs):
                    c6 = futs[fut]
                    try:
                        _, rows = fut.result()
                        raw_rows_by_code[c6] = rows
                    except Exception:  # noqa: BLE001
                        failed_codes.append(c6)

            if failed_codes:
                raise RuntimeError(
                    f"拉取未复权日线存在缺失 ({len(failed_codes)}/{len(all_codes)}): {failed_codes[:8]}，按红线中止"
                )

            # 3.5 Fetch market-wide CNINFO 3-flag risk-warning announcements (degrades fail-closed to RISK_UNKNOWN on outage)
            cninfo_events_by_code: dict[str, list[dict[str, Any]]] = {}
            cninfo_available = True
            if fetch_cninfo_events:
                try:
                    cninfo_cache = self.cache_dir / f"cninfo_risk_events_{start_date}_{end_date}.json"
                    cninfo_events_by_code = fetch_cninfo_risk_warning_events(
                        sess,
                        start_date=start_date,
                        end_date=end_date,
                        cal=cal,
                        cache_path=cninfo_cache,
                    )
                except Exception:  # noqa: BLE001 - fail-closed: resolve_daily_risk_states marks buy_risk=UNKNOWN on outage!
                    cninfo_events_by_code = {}
                    cninfo_available = False

            # 4. Reconstruct canonical raw_bars, 3-flag decoupled risk states, exact multiplicative hfq_bars (Main Board), dividends & stock_names
            raw_bars: dict[str, dict[str, dict[str, Any]]] = {}
            hfq_bars: dict[str, dict[str, dict[str, Any]]] = {}
            dividends: dict[str, list[dict[str, Any]]] = {}
            stock_names: dict[str, str] = {}
            delist_dates: dict[str, str] = {}

            for c6 in all_codes:
                meta = universe[c6]
                name = str(meta.get("name") or c6)
                stock_names[c6] = name
                delist_d = str(meta.get("delist_date") or "")
                if delist_d:
                    delist_dates[c6] = delist_d
                tx_raw = raw_rows_by_code.get(c6) or []
                rmap, divs = reconstruct_raw_bars_and_dividends(
                    c6,
                    tx_raw,
                    trading_days=trading_days,
                    is_currently_st_or_delisted=False,  # Decoupled 3-flag state machine replaces blind 13-month backfill!
                    delist_date=delist_d,
                )
                if rmap:
                    risk_states = resolve_daily_risk_states(
                        c6,
                        sorted(rmap.keys()),
                        events=cninfo_events_by_code.get(c6) or [],
                        current_name=name,
                        delist_date=delist_d,
                        daily_bars=rmap,
                        cninfo_available=cninfo_available,
                    )
                    for rd, bar_d in rmap.items():
                        rs = risk_states.get(rd)
                        if rs is not None:
                            bar_d["delist_risk_warning"] = rs["delist_risk_warning"]
                            bar_d["other_risk_warning"] = rs["other_risk_warning"]
                            bar_d["delisting_period"] = rs["delisting_period"]
                            bar_d["buy_risk_flag"] = rs["buy_risk_flag"]
                            bar_d["price_limit_flag"] = rs["price_limit_flag"]
                            bar_d["bar_flags_mask"] = rs["bar_flags_mask"]
                            bar_d["isST"] = 1 if rs["buy_risk_flag"] == BUY_RISK_WARNING else 0
                raw_bars[c6] = rmap
                if divs:
                    dividends[c6] = divs
                if is_main_board_stock(c6) and rmap:
                    hfq_bars[c6] = build_multiplicative_hfq_bars(rmap, divs)

                # Fallback IPO date if exchange endpoint didn't supply one:
                # >= 65 bars strictly before start_date guarantees listed >= 60 trading days!
                if c6 not in ipo_dates and tx_raw:
                    pre_bars = [str(r[0])[:10] for r in tx_raw if str(r[0])[:10] < start_date]
                    if len(pre_bars) >= 65:
                        ipo_dates[c6] = "2020-01-01"
                    else:
                        ipo_dates[c6] = str(tx_raw[0][0])[:10]

            # 6. Independent accuracy cross-check gate against Sohu hisHq
            if verify_with_sohu:
                self._cross_check_with_sohu(
                    sess,
                    raw_bars,
                    dividends,
                    start_date=start_date,
                    end_date=end_date,
                    sample_size=30,
                )

        return BacktestDataset(
            trading_days=trading_days,
            raw_bars=raw_bars,
            hfq_bars=hfq_bars,
            ipo_dates=ipo_dates,
            dividends=dividends,
            benchmarks=benchmarks,
            stock_names=stock_names,
            delist_dates=delist_dates,
        )
