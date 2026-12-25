#!/usr/bin/env python3
"""Phase 0 step 2: probe primary & backup A-share data sources for reachability and schema."""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ashare.config import BEIJING_TZ, DATA_DIR, now_beijing  # noqa: E402
from ashare.sources.http_client import (  # noqa: E402
    DEFAULT_MOBILE_UA,
    HttpFetchError,
    fetch_text,
)


@dataclass
class ProbeResult:
    category: str
    name: str
    role: str  # primary | backup
    ok: bool
    elapsed_ms: int
    count: int = 0
    data_date: str = ""
    sample: str = ""
    error: str = ""


def _recent_ymd_candidates(days: int = 6) -> list[str]:
    base = now_beijing().date()
    return [(base - timedelta(days=i)).strftime("%Y%m%d") for i in range(days)]


def _probe_ths_hot_stock() -> tuple[int, str, str]:
    url = (
        "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock"
        "?stock_type=a&type=hour&list_type=normal"
    )
    res = fetch_text(
        url,
        headers={"User-Agent": DEFAULT_MOBILE_UA, "Referer": "https://eq.10jqka.com.cn/"},
    )
    payload = json.loads(res.text)
    items = (payload.get("data") or {}).get("stock_list") or []
    if not items:
        raise ValueError(f"empty stock_list, status_code={payload.get('status_code')}")
    first = items[0]
    sample = f"{first.get('code')} {first.get('name')} 热度:{first.get('rate', first.get('hot_value', ''))}"
    return len(items), now_beijing().strftime("%Y-%m-%d %H:%M"), sample


def _probe_em_hot_stock() -> tuple[int, str, str]:
    url = "https://emappdata.eastmoney.com/stockrank/getAllCurrentList"
    res = fetch_text(
        url,
        method="POST",
        json_body={
            "appId": "appId01",
            "globalId": "786e4c21-70dc-435a-93bb-38",
            "marketType": "",
            "pageNo": 1,
            "pageSize": 30,
        },
        headers={"Content-Type": "application/json"},
    )
    payload = json.loads(res.text)
    items = payload.get("data") or []
    if not items:
        raise ValueError("empty eastmoney hot rank")
    first = items[0]
    sample = f"{first.get('sc')} rank={first.get('rk')}"
    return len(items), now_beijing().strftime("%Y-%m-%d %H:%M"), sample


def _probe_ths_hot_plate() -> tuple[int, str, str]:
    url = "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/plate?type=concept"
    res = fetch_text(
        url,
        headers={"User-Agent": DEFAULT_MOBILE_UA, "Referer": "https://eq.10jqka.com.cn/"},
    )
    payload = json.loads(res.text)
    items = (payload.get("data") or {}).get("plate_list") or []
    if not items:
        raise ValueError(f"empty plate_list, status_code={payload.get('status_code')}")
    first = items[0]
    sample = f"{first.get('code')} {first.get('name')} 涨幅:{first.get('rise_and_fall', '')}%"
    return len(items), now_beijing().strftime("%Y-%m-%d %H:%M"), sample


def _probe_em_concept_boards() -> tuple[int, str, str]:
    url = "https://push2.eastmoney.com/api/qt/clist/get"
    res = fetch_text(
        url,
        params={
            "pn": 1,
            "pz": 20,
            "po": 1,
            "np": 1,
            "fltt": 2,
            "invt": 2,
            "fid": "f3",
            "fs": "m:90+t:3+f:!50",
            "fields": "f12,f14,f2,f3,f6,f8,f104,f105",
        },
        headers={"Referer": "https://quote.eastmoney.com/"},
    )
    payload = json.loads(res.text)
    items = (payload.get("data") or {}).get("diff") or []
    if not items:
        raise ValueError("empty concept board list")
    first = items[0]
    sample = f"{first.get('f12')} {first.get('f14')} {first.get('f3')}%"
    return len(items), now_beijing().strftime("%Y-%m-%d %H:%M"), sample


def _probe_tx_realtime_quote() -> tuple[int, str, str]:
    codes = "sh000001,sh000300,sz399001,sz399006,sh000688,sh600519"
    res = fetch_text(f"https://qt.gtimg.cn/q={codes}", encoding="gbk")
    lines = [ln for ln in res.text.strip().splitlines() if "~" in ln]
    if len(lines) < 5:
        raise ValueError(f"only {len(lines)} quotes parsed")
    parts = lines[0].split('"')[1].split("~")
    quote_ts = parts[30] if len(parts) > 30 else ""
    sample = f"{parts[1]}({parts[2]}) 现价:{parts[3]} 涨跌:{parts[32]}% 买一:{parts[9]}x{parts[10]}"
    return len(lines), quote_ts, sample


def _probe_sina_realtime_quote() -> tuple[int, str, str]:
    res = fetch_text(
        "https://hq.sinajs.cn/list=sh000001,sh600519",
        headers={"Referer": "https://finance.sina.com.cn/"},
        encoding="gbk",
    )
    lines = [ln for ln in res.text.strip().splitlines() if '="' in ln]
    valid = [ln for ln in lines if ln.split('="', 1)[1].strip('";')]
    if not valid:
        raise ValueError("empty sina quote body")
    fields = valid[0].split('="', 1)[1].split(",")
    data_dt = f"{fields[30]} {fields[31]}" if len(fields) > 31 else ""
    sample = f"{fields[0]} 现价:{fields[3]} 今开:{fields[1]}"
    return len(valid), data_dt, sample


def _probe_em_market_breadth() -> tuple[int, str, str]:
    url = "https://push2.eastmoney.com/api/qt/clist/get"
    res = fetch_text(
        url,
        params={
            "pn": 1,
            "pz": 30,
            "po": 1,
            "np": 1,
            "fltt": 2,
            "invt": 2,
            "fid": "f6",
            "fs": "m:1+t:2,m:0+t:6",
            "fields": "f12,f14,f2,f3,f5,f6,f8,f17,f18,f62",
        },
        headers={"Referer": "https://quote.eastmoney.com/"},
    )
    payload = json.loads(res.text)
    data = payload.get("data") or {}
    items = data.get("diff") or []
    total = int(data.get("total") or 0)
    if not items or total < 1000:
        raise ValueError(f"unexpected main-board snapshot total={total}")
    first = items[0]
    sample = f"主板总数:{total} 成交额榜首:{first.get('f12')} {first.get('f14')} {first.get('f3')}%"
    return total, now_beijing().strftime("%Y-%m-%d %H:%M"), sample


def _probe_sina_market_breadth() -> tuple[int, str, str]:
    url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
    res = fetch_text(
        url,
        params={"page": 1, "num": 40, "sort": "amount", "asc": 0, "node": "hs_a"},
        headers={"Referer": "https://vip.stock.finance.sina.com.cn/"},
    )
    items = json.loads(res.text)
    if not isinstance(items, list) or not items:
        raise ValueError("empty sina hs_a list")
    first = items[0]
    sample = f"{first.get('code')} {first.get('name')} 现价:{first.get('trade')} 涨幅:{first.get('changepercent')}%"
    return len(items), now_beijing().strftime("%Y-%m-%d %H:%M"), sample


def _probe_em_limit_pool() -> tuple[int, str, str]:
    url = "https://push2ex.eastmoney.com/getTopicZTPool"
    last_err = "no data in recent 6 days"
    for ymd in _recent_ymd_candidates(6):
        res = fetch_text(
            url,
            params={
                "ut": "7eea3edcaed734bea9cbfc24409ed989",
                "dpt": "wz.ztzt",
                "Pageindex": 0,
                "pagesize": 100,
                "sort": "fbt:asc",
                "date": ymd,
            },
            headers={"Referer": "https://quote.eastmoney.com/"},
        )
        payload = json.loads(res.text)
        data = payload.get("data")
        if data and data.get("pool"):
            pool = data["pool"]
            first = pool[0]
            qdate = str(data.get("qdate") or ymd)
            sample = f"涨停{data.get('tc', len(pool))}家 首例:{first.get('c')} {first.get('n')} {first.get('lbc')}连板"
            return int(data.get("tc", len(pool))), qdate, sample
        last_err = f"date={ymd} empty pool"
    raise ValueError(last_err)


def _probe_ths_limit_pool() -> tuple[int, str, str]:
    url = "https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool"
    res = fetch_text(
        url,
        params={
            "page": 1,
            "limit": 30,
            "field": "199112,10,9001,330323,330324,330325,9002,330329,133971,133970,1968584,3475914,9003,9004",
            "filter": "HS,GEM2STAR",
            "order_field": "330324",
            "order_type": 0,
            "date": "",
        },
        headers={"Referer": "https://data.10jqka.com.cn/datacenterph/limitup/limtupInfo.html"},
    )
    payload = json.loads(res.text)
    data = payload.get("data") or {}
    items = data.get("info") or []
    if not items:
        raise ValueError(f"empty ths limit pool, msg={payload.get('status_msg')}")
    first = items[0]
    sample = f"共{data.get('page', {}).get('total', len(items))}家 首例:{first.get('code')} {first.get('name')}"
    return len(items), str(data.get("date") or ""), sample


def _probe_tx_kline() -> tuple[int, str, str]:
    url = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
    res = fetch_text(url, params={"param": "sh600519,day,,,30,qfq"})
    payload = json.loads(res.text)
    node = (payload.get("data") or {}).get("sh600519") or {}
    bars = node.get("qfqday") or node.get("day") or []
    if len(bars) < 20:
        raise ValueError(f"expected >=20 kline bars, got {len(bars)}")
    last = bars[-1]
    sample = f"600519 {last[0]} 收:{last[2]} 量:{last[5]}"
    return len(bars), str(last[0]), sample


def _probe_em_kline_and_flow() -> tuple[int, str, str]:
    url = "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
    res = fetch_text(
        url,
        params={
            "lmt": 10,
            "klt": 101,
            "secid": "1.600519",
            "fields1": "f1,f2,f3",
            "fields2": "f51,f52,f53,f54,f55,f56",
        },
        headers={"Referer": "https://data.eastmoney.com/"},
    )
    payload = json.loads(res.text)
    klines = (payload.get("data") or {}).get("klines") or []
    if not klines:
        raise ValueError("empty eastmoney fund flow klines")
    last_parts = klines[-1].split(",")
    sample = f"600519 {last_parts[0]} 主力净流入:{last_parts[1]}"
    return len(klines), last_parts[0], sample


def _probe_em_lhb_and_margin() -> tuple[int, str, str]:
    base = "https://datacenter-web.eastmoney.com/api/data/v1/get"
    r_lhb = fetch_text(
        base,
        params={
            "reportName": "RPT_DAILYBILLBOARD_DETAILSNEW",
            "columns": "TRADE_DATE,SECURITY_CODE,SECURITY_NAME_ABBR,BILLBOARD_NET_AMT,EXPLANATION",
            "pageNumber": 1,
            "pageSize": 10,
            "sortColumns": "TRADE_DATE,SECURITY_CODE",
            "sortTypes": "-1,1",
        },
    )
    lhb_rows = ((json.loads(r_lhb.text).get("result") or {}).get("data")) or []
    if not lhb_rows:
        raise ValueError("empty eastmoney lhb")

    r_rz = fetch_text(
        base,
        params={
            "reportName": "RPTA_RZRQ_LSHJ",
            "columns": "DIM_DATE,RZYE,RQYE,RZRQYE",
            "pageNumber": 1,
            "pageSize": 5,
            "sortColumns": "DIM_DATE",
            "sortTypes": "-1",
        },
    )
    rz_rows = ((json.loads(r_rz.text).get("result") or {}).get("data")) or []
    if not rz_rows:
        raise ValueError("empty eastmoney margin")

    lhb0 = lhb_rows[0]
    rz0 = rz_rows[0]
    lhb_dt = str(lhb0.get("TRADE_DATE", ""))[:10]
    rz_dt = str(rz0.get("DIM_DATE", ""))[:10]
    rzye_yi = float(rz0.get("RZYE") or 0) / 1e8
    sample = f"龙虎榜({lhb_dt}):{lhb0.get('SECURITY_CODE')}{lhb0.get('SECURITY_NAME_ABBR')} | 两融({rz_dt})融资:{rzye_yi:.0f}亿"
    return len(lhb_rows), f"LHB:{lhb_dt}/RZ:{rz_dt}", sample


def _probe_szse_margin_backup() -> tuple[int, str, str]:
    url = "https://www.szse.cn/api/report/ShowReport/data"
    last_err = "no szse margin data in recent 6 days"
    base = now_beijing().date()
    for offset in range(1, 7):
        dt_str = (base - timedelta(days=offset)).strftime("%Y-%m-%d")
        res = fetch_text(
            url,
            params={
                "SHOWTYPE": "JSON",
                "CATALOGID": "1837_xxpl",
                "TABKEY": "tab1",
                "txtDate": dt_str,
            },
            headers={"Referer": "https://www.szse.cn/disclosure/margin/margin/index.html"},
        )
        tables = json.loads(res.text)
        rows = (tables[0].get("data") or []) if tables else []
        if rows:
            row = rows[-1]
            sample = f"深交所两融({dt_str}) 融资余额:{row.get('jrrzye')}亿 融资买入:{row.get('jrrzmr')}亿"
            return len(rows), dt_str, sample
        last_err = f"date={dt_str} empty"
    raise ValueError(last_err)


def _probe_cninfo_announcements() -> tuple[int, str, str]:
    url = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
    res = fetch_text(
        url,
        method="POST",
        data={
            "pageNum": 1,
            "pageSize": 15,
            "column": "szse",
            "tabName": "fulltext",
            "plate": "",
            "stock": "",
            "searchkey": "减持",
            "secid": "",
            "category": "",
            "trade": "",
            "seDate": "",
            "sortName": "",
            "sortType": "",
            "isHLtitle": "false",
        },
        headers={
            "Referer": "https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search",
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    payload = json.loads(res.text)
    items = payload.get("announcements") or []
    if not items:
        raise ValueError("empty cninfo announcements")
    first = items[0]
    raw_ts = first.get("announcementTime")
    if isinstance(raw_ts, (int, float)) and raw_ts > 1e11:
        dt_str = datetime.fromtimestamp(raw_ts / 1000, tz=BEIJING_TZ).strftime("%Y-%m-%d")
    else:
        dt_str = str(raw_ts or "")
    sample = f"{first.get('secCode')} {first.get('secName')}: {str(first.get('announcementTitle', ''))[:28]}"
    return len(items), dt_str, sample


def _probe_em_announcements_and_unlock() -> tuple[int, str, str]:
    r_ann = fetch_text(
        "https://np-anotice-stock.eastmoney.com/api/security/ann",
        params={
            "page_size": 15,
            "page_index": 1,
            "ann_type": "A",
            "client_source": "web",
            "f_node": 0,
            "s_node": 0,
        },
    )
    ann_items = ((json.loads(r_ann.text).get("data") or {}).get("list")) or []
    if not ann_items:
        raise ValueError("empty eastmoney announcements")

    r_lift = fetch_text(
        "https://datacenter-web.eastmoney.com/api/data/v1/get",
        params={
            "reportName": "RPT_LIFT_STAGE",
            "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,FREE_DATE,FREE_SHARES_TYPE",
            "pageNumber": 1,
            "pageSize": 10,
            "sortColumns": "FREE_DATE",
            "sortTypes": "-1",
        },
    )
    lift_rows = ((json.loads(r_lift.text).get("result") or {}).get("data")) or []
    first = ann_items[0]
    sample = f"公告:{str(first.get('title', ''))[:26]} | 解禁记录:{len(lift_rows)}条"
    return len(ann_items), str(first.get("notice_date") or "")[:10], sample


def _probe_em_news_and_tx_etf() -> tuple[int, str, str]:
    r_news = fetch_text(
        "https://np-listapi.eastmoney.com/comm/web/getFastNewsList",
        params={
            "client": "web",
            "biz": "web_724",
            "fastColumn": "102",
            "sortEnd": "",
            "pageSize": 15,
            "req_trace": "1",
        },
        headers={"Referer": "https://kuaixun.eastmoney.com/"},
    )
    items = ((json.loads(r_news.text).get("data") or {}).get("fastNewsList")) or []
    if not items:
        raise ValueError("empty eastmoney 7x24 fast news")

    r_etf = fetch_text(
        "https://qt.gtimg.cn/q=sh588000,sh588170,sh588200,sh588800",
        encoding="gbk",
    )
    etf_lines = [ln for ln in r_etf.text.strip().splitlines() if "~" in ln]
    if len(etf_lines) < 4:
        raise ValueError(f"only {len(etf_lines)} STAR ETF quotes parsed")

    etf_parts = etf_lines[1].split('"')[1].split("~")
    news_title = str(items[0].get("title") or items[0].get("summary") or "")[:24]
    news_dt = str(items[0].get("showTime") or now_beijing().strftime("%Y-%m-%d %H:%M"))
    sample = f"东财快讯:{news_title} | ETF:{etf_parts[1]}({etf_parts[2]}) {etf_parts[3]}({etf_parts[32]}%)"
    return len(items), news_dt, sample


def _probe_wscn_news_and_sina_etf() -> tuple[int, str, str]:
    r_news = fetch_text(
        "https://api-one-wscn.awtmt.com/apiv1/content/lives",
        params={"channel": "a-stock-channel", "limit": 15},
    )
    items = ((json.loads(r_news.text).get("data") or {}).get("items")) or []
    if not items:
        raise ValueError("empty wscn lives")

    r_etf = fetch_text(
        "https://hq.sinajs.cn/list=sh588000,sh588170,sh588200,sh588800",
        headers={"Referer": "https://finance.sina.com.cn/"},
        encoding="gbk",
    )
    valid = [ln for ln in r_etf.text.strip().splitlines() if '="' in ln and ln.split('="', 1)[1].strip('";')]
    if len(valid) < 4:
        raise ValueError(f"only {len(valid)} sina ETF quotes parsed")
    text = str(items[0].get("content_text") or "")[:24]
    sample = f"见闻:{text} | 新浪ETF:{len(valid)}只正常"
    return len(items), now_beijing().strftime("%Y-%m-%d %H:%M"), sample


PROBE_SPECS: list[tuple[str, str, str, Callable[[], tuple[int, str, str]]]] = [
    ("1_同花顺个股热榜", "同花顺个股热榜", "primary", _probe_ths_hot_stock),
    ("1_同花顺个股热榜", "东财人气榜(备)", "backup", _probe_em_hot_stock),
    ("2_同花顺板块热榜", "同花顺概念热榜", "primary", _probe_ths_hot_plate),
    ("2_同花顺板块热榜", "东财概念板块(备)", "backup", _probe_em_concept_boards),
    ("3_实时行情与竞价", "腾讯实时行情", "primary", _probe_tx_realtime_quote),
    ("3_实时行情与竞价", "新浪实时行情(备)", "backup", _probe_sina_realtime_quote),
    ("4_全市场涨跌广度", "东财主板快照", "primary", _probe_em_market_breadth),
    ("4_全市场涨跌广度", "新浪A股快照(备)", "backup", _probe_sina_market_breadth),
    ("5_涨跌停与连板池", "东财涨停池", "primary", _probe_em_limit_pool),
    ("5_涨跌停与连板池", "同花顺涨停池(备)", "backup", _probe_ths_limit_pool),
    ("6_个股K线与资金流", "腾讯前复权日线", "primary", _probe_tx_kline),
    ("6_个股K线与资金流", "东财主力资金流(备)", "backup", _probe_em_kline_and_flow),
    ("7_龙虎榜与融资余额", "东财龙虎榜+两融", "primary", _probe_em_lhb_and_margin),
    ("7_龙虎榜与融资余额", "深交所两融(备)", "backup", _probe_szse_margin_backup),
    ("8_公告与排雷", "巨潮资讯减持公告", "primary", _probe_cninfo_announcements),
    ("8_公告与排雷", "东财公告+解禁(备)", "backup", _probe_em_announcements_and_unlock),
    ("9_财经快讯与科创ETF", "东财7x24快讯+腾讯ETF", "primary", _probe_em_news_and_tx_etf),
    ("9_财经快讯与科创ETF", "华尔街见闻+新浪ETF(备)", "backup", _probe_wscn_news_and_sina_etf),
]


def run_single_probe(
    category: str,
    name: str,
    role: str,
    fn: Callable[[], tuple[int, str, str]],
) -> ProbeResult:
    started = time.perf_counter()
    try:
        count, data_date, sample = fn()
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return ProbeResult(
            category=category,
            name=name,
            role=role,
            ok=True,
            elapsed_ms=elapsed_ms,
            count=count,
            data_date=data_date,
            sample=sample,
        )
    except (HttpFetchError, Exception) as exc:  # noqa: BLE001
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return ProbeResult(
            category=category,
            name=name,
            role=role,
            ok=False,
            elapsed_ms=elapsed_ms,
            error=f"{type(exc).__name__}: {exc}"[:220],
        )


def evaluate_probes(results: list[ProbeResult]) -> dict[str, Any]:
    """Summarize category pass/fail gate: every category needs >=1 working source."""
    by_cat: dict[str, list[ProbeResult]] = {}
    for item in results:
        by_cat.setdefault(item.category, []).append(item)

    categories_summary: dict[str, dict[str, Any]] = {}
    failed_categories: list[str] = []
    for cat in sorted(by_cat):
        entries = sorted(by_cat[cat], key=lambda r: (0 if r.role == "primary" else 1, r.name))
        ok_entries = [r for r in entries if r.ok]
        cat_ok = len(ok_entries) > 0
        if not cat_ok:
            failed_categories.append(cat)
        categories_summary[cat] = {
            "ok": cat_ok,
            "working_sources": [r.name for r in ok_entries],
            "probes": [asdict(r) for r in entries],
        }

    return {
        "checked_at_bj": now_beijing().strftime("%Y-%m-%d %H:%M:%S+08:00"),
        "platform": f"{platform.system()} / Python {platform.python_version()}",
        "all_categories_passed": len(failed_categories) == 0,
        "passed_categories": len(by_cat) - len(failed_categories),
        "total_categories": len(by_cat),
        "failed_categories": failed_categories,
        "categories": categories_summary,
    }


def run_all_probes(max_workers: int = 6) -> dict[str, Any]:
    results: list[ProbeResult] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [
            pool.submit(run_single_probe, cat, name, role, fn)
            for cat, name, role, fn in PROBE_SPECS
        ]
        for fut in as_completed(futures):
            results.append(fut.result())
    return evaluate_probes(results)


def print_summary(report: dict[str, Any]) -> None:
    print(
        f"数据源体检完成 | {report['checked_at_bj']} | {report['platform']} | "
        f"通过 {report['passed_categories']}/{report['total_categories']} 类"
    )
    print("-" * 88)
    for cat, info in report["categories"].items():
        badge = "PASS" if info["ok"] else "FAIL"
        print(f"[{badge}] {cat}")
        for p in info["probes"]:
            st = "OK  " if p["ok"] else "ERR "
            detail = (
                f"{p['elapsed_ms']:4d}ms | 条数:{p['count']} | 日期:{p['data_date']} | {p['sample']}"
                if p["ok"]
                else f"{p['elapsed_ms']:4d}ms | {p['error']}"
            )
            print(f"    {st} ({p['role']:7s}) {p['name']}: {detail}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Phase 0: 实测 9 类 A 股核心数据源连通性")
    parser.add_argument(
        "--output",
        type=Path,
        default=DATA_DIR / "probe_last.json",
        help="输出 JSON 体检报告路径",
    )
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="不落盘 JSON 文件",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    report = run_all_probes()
    print_summary(report)
    if not args.no_save:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\n报告已保存至: {args.output}")
    return 0 if report["all_categories_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
