#!/usr/bin/env python3
"""9-category A-share production adapter reachability & schema probe."""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from ashare.calendar import TradingCalendar  # noqa: E402
from ashare.config import DATA_DIR, now_beijing  # noqa: E402
from ashare.sources.etf import _parse_sina_etf_lines, fetch_star_etf_panel  # noqa: E402
from ashare.sources.hot_boards import (  # noqa: E402
    fetch_em_board_constituents,
    fetch_em_board_kline,
    fetch_em_board_rankings,
    fetch_ths_hot_boards,
    fetch_ths_hot_stocks,
)
from ashare.sources.http_client import HttpFetchError, fetch_json, fetch_text  # noqa: E402
from ashare.sources.market import (  # noqa: E402
    _parse_sina_quotes,
    fetch_benchmark_indices,
    fetch_broken_limit_pool,
    fetch_daily_kline,
    fetch_limit_down_pool,
    fetch_limit_up_pool,
    fetch_sh_sz_20d_avg_turnover,
    fetch_sh_sz_breadth,
    fetch_yesterday_zt_performance,
)
from ashare.sources.risk_news import (  # noqa: E402
    fetch_fast_news,
    fetch_lhb_recent,
    fetch_margin_balance,
    fetch_preloss_risk_batch,
    fetch_share_bonus_events,
    fetch_stock_announcements_cninfo,
    fetch_stock_announcements_em,
    fetch_unlock_risk_batch,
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


def _latest_trade_date() -> str:
    cal = TradingCalendar.load()
    return cal.latest_trading_day_on_or_before(now_beijing().date())


def _probe_ths_hot_stock() -> tuple[int, str, str]:
    res = fetch_ths_hot_stocks()
    if not res["ok"] or res["source"] != "ths":
        raise ValueError(res.get("error") or "THS hot stock failed")
    first = res["items"][0]
    sample = f"{first['code']} {first['name']} hash={res['hot_list_hash'][:8]}"
    return len(res["items"]), now_beijing().strftime("%Y-%m-%d %H:%M"), sample


def _probe_em_hot_stock() -> tuple[int, str, str]:
    payload, _ = fetch_json(
        "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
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
    items = payload.get("data") or []
    if not items:
        raise ValueError("empty eastmoney hot rank")
    first = items[0]
    return len(items), now_beijing().strftime("%Y-%m-%d %H:%M"), f"{first.get('sc')} rank={first.get('rk')}"


def _probe_em_boards_drilldown() -> tuple[int, str, str]:
    ranks = fetch_em_board_rankings(concept_top_n=20, industry_top_n=20)
    top_ind = ranks["industry"][0]
    bk = top_ind["board_code"]
    members = fetch_em_board_constituents(bk, max_pages=2)
    kl = fetch_em_board_kline(bk, limit=10)
    if not members or not kl:
        raise ValueError(f"drilldown empty for {bk}: members={len(members)} kl={len(kl)}")
    sample = (
        f"概念{len(ranks['concept'])}/行业{len(ranks['industry'])} | "
        f"{bk}({top_ind['board_name']})成分{len(members)} K线{len(kl)}天"
    )
    return len(ranks["concept"]) + len(ranks["industry"]), kl[-1]["date"], sample


def _probe_ths_hot_plate() -> tuple[int, str, str]:
    res = fetch_ths_hot_boards()
    if not res["ok"]:
        raise ValueError(res.get("error") or "empty ths boards")
    first = res["items"][0]
    sample = f"{first['code']} {first['name']} {first['pct_chg']}%"
    return len(res["items"]), now_beijing().strftime("%Y-%m-%d %H:%M"), sample


def _probe_tx_realtime_quote() -> tuple[int, str, str]:
    indices = fetch_benchmark_indices()
    if len(indices) < 5:
        raise ValueError(f"expected 5 benchmark indices, got {len(indices)}")
    sh = indices["000001"]
    sample = f"{sh['name']} {sh['price']} ({sh['pct_chg']}%)"
    return len(indices), sh["data_time"], sample


def _probe_sina_realtime_quote() -> tuple[int, str, str]:
    res = fetch_text(
        "https://hq.sinajs.cn/list=sh000001,sh600519",
        headers={"Referer": "https://finance.sina.com.cn/"},
        encoding="gbk",
    )
    rows = _parse_sina_quotes(res.text)
    if len(rows) < 2:
        raise ValueError("empty sina quotes")
    r0 = rows[0]
    return len(rows), r0["data_time"], f"{r0['name']} 现价:{r0['price']} 今开:{r0['open']}"


def _probe_sh_sz_breadth_and_20d() -> tuple[int, str, str]:
    td = _latest_trade_date()
    breadth = fetch_sh_sz_breadth()
    avg20 = fetch_sh_sz_20d_avg_turnover(td)
    total_cnt = breadth["up_count"] + breadth["down_count"] + breadth["flat_count"]
    sample = (
        f"涨{breadth['up_count']}/跌{breadth['down_count']} "
        f"成交:{breadth['sh_sz_turnover_yuan']/1e8:.0f}亿 20日均:{avg20/1e8:.0f}亿 ({breadth['source']})"
    )
    return total_cnt, breadth["trade_date"], sample


def _probe_sina_market_backup() -> tuple[int, str, str]:
    payload, _ = fetch_json(
        "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
        params={"page": 1, "num": 40, "sort": "amount", "asc": 0, "node": "hs_a"},
        headers={"Referer": "https://vip.stock.finance.sina.com.cn/"},
    )
    if not isinstance(payload, list) or not payload:
        raise ValueError("empty sina hs_a list")
    first = payload[0]
    return len(payload), now_beijing().strftime("%Y-%m-%d %H:%M"), f"{first.get('code')} {first.get('name')} {first.get('changepercent')}%"


def _probe_em_limit_pools() -> tuple[int, str, str]:
    cal = TradingCalendar.load()
    td = _latest_trade_date()
    candidates = [td, cal.prev_trading_day(td)]
    last_err = "no limit pool data"
    for dt_str in candidates:
        try:
            zt = fetch_limit_up_pool(dt_str)
            dt_p = fetch_limit_down_pool(dt_str, cal=cal)
            zb = fetch_broken_limit_pool(dt_str)
            yz = fetch_yesterday_zt_performance(dt_str)
            sample = (
                f"涨停{zt['count']} 跌停{dt_p['count']} "
                f"炸板{zb['count'] if zb['ok'] else '缺'} 昨涨{yz['prev_zt_cnt']}(均{yz['prev_zt_avg_pct']}%)"
            )
            return zt["count"], zt["trade_date"], sample
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
    raise ValueError(last_err)


def _probe_ths_limit_pool() -> tuple[int, str, str]:
    payload, _ = fetch_json(
        "https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool",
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
    data = payload.get("data") or {}
    items = data.get("info") or []
    if not items:
        raise ValueError(f"empty ths limit pool, msg={payload.get('status_msg')}")
    first = items[0]
    return len(items), str(data.get("date") or ""), f"首例:{first.get('code')} {first.get('name')}"


def _probe_em_kline_fqt1() -> tuple[int, str, str]:
    bars = fetch_daily_kline("600519", limit=30, fqt=1)
    if len(bars) < 20 or bars[-1]["source"] != "eastmoney":
        raise ValueError(f"eastmoney fqt=1 kline failed: len={len(bars)}")
    last = bars[-1]
    sample = f"600519 {last['date']} 收:{last['close']} 额:{last['amount_yuan']/1e8:.1f}亿 换手:{last['turnover_rate_pct']}%"
    return len(bars), last["date"], sample


def _probe_tx_kline_qfq() -> tuple[int, str, str]:
    payload, _ = fetch_json(
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
        params={"param": "sh600519,day,,,30,qfq"},
    )
    node = (payload.get("data") or {}).get("sh600519") or {}
    bars = node.get("qfqday") or node.get("day") or []
    if len(bars) < 20:
        raise ValueError(f"expected >=20 kline bars, got {len(bars)}")
    last = bars[-1]
    return len(bars), str(last[0]), f"600519 {last[0]} 收:{last[2]} 量:{last[5]}"


def _probe_em_lhb_margin_div() -> tuple[int, str, str]:
    td = _latest_trade_date()
    lhb = fetch_lhb_recent(as_of_date=td)
    margin = fetch_margin_balance()
    divs = fetch_share_bonus_events("600519", limit=3)
    if not lhb or not margin["ok"] or not divs:
        raise ValueError(f"incomplete lhb={len(lhb)} margin={margin['ok']} div={len(divs)}")
    sample = f"龙虎榜{len(lhb)}股 | 融资:{margin['rzye_yi']:.0f}亿({margin['trade_date']}) | 分红记录:{len(divs)}条"
    return len(lhb), margin["trade_date"], sample


def _probe_szse_margin_backup() -> tuple[int, str, str]:
    base = now_beijing().date()
    last_err = "no szse margin data in recent 6 days"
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
            return len(rows), dt_str, f"深交所两融({dt_str}) 融资余额:{row.get('jrrzye')}亿"
        last_err = f"date={dt_str} empty"
    raise ValueError(last_err)


def _probe_em_targeted_risk() -> tuple[int, str, str]:
    td = _latest_trade_date()
    anns = fetch_stock_announcements_em("600519", as_of_date=td, lookback_days=60)
    unlocks = fetch_unlock_risk_batch(["600519", "000001", "600036"], as_of_date=td)
    preloss = fetch_preloss_risk_batch(["600519", "000001", "600036"], as_of_date=td)
    if not anns:
        raise ValueError("empty eastmoney stock_list announcements for 600519")
    sample = f"600519定向公告{len(anns)}条 | 解禁命中{len(unlocks)} | 预亏命中{len(preloss)}"
    return len(anns), anns[0]["notice_date"], sample


def _probe_cninfo_targeted_backup() -> tuple[int, str, str]:
    td = _latest_trade_date()
    anns = fetch_stock_announcements_cninfo("600519", as_of_date=td, lookback_days=60)
    if not anns:
        raise ValueError("empty cninfo targeted announcements for 600519")
    return len(anns), anns[0]["notice_date"], f"巨潮定向公告{len(anns)}条: {anns[0]['title'][:24]}"


def _probe_em_news_and_tx_etf() -> tuple[int, str, str]:
    news = fetch_fast_news(limit=15)
    etf = fetch_star_etf_panel()
    if not news["ok"] or not etf["ok"] or len(etf["items"]) < 4:
        raise ValueError(f"news_ok={news['ok']} etf_ok={etf['ok']}")
    e1 = etf["items"][1]
    sample = f"快讯({news['source']}):{news['items'][0]['title'][:22]} | ETF:{e1['name']}({e1['code']}) {e1['pct_chg']}%"
    return len(news["items"]), etf["data_time"], sample


def _probe_wscn_news_and_sina_etf() -> tuple[int, str, str]:
    payload, _ = fetch_json(
        "https://api-one-wscn.awtmt.com/apiv1/content/lives",
        params={"channel": "a-stock-channel", "limit": 15},
    )
    items = (payload.get("data") or {}).get("items") or []
    if not items:
        raise ValueError("empty wscn lives")
    r_etf = fetch_text(
        "https://hq.sinajs.cn/list=sh588000,sh588170,sh588200,sh588800",
        headers={"Referer": "https://finance.sina.com.cn/"},
        encoding="gbk",
    )
    etfs = _parse_sina_etf_lines(r_etf.text, {})
    if len(etfs) < 4:
        raise ValueError(f"only {len(etfs)} sina ETF quotes parsed")
    sample = f"见闻:{str(items[0].get('content_text') or '')[:22]} | 新浪ETF:{len(etfs)}只正常"
    return len(items), etfs[0]["data_time"], sample


PROBE_SPECS: list[tuple[str, str, str, Callable[[], tuple[int, str, str]]]] = [
    ("1_同花顺个股热榜", "同花顺个股热榜", "primary", _probe_ths_hot_stock),
    ("1_同花顺个股热榜", "东财人气榜(备)", "backup", _probe_em_hot_stock),
    ("2_东财板块主干与同花顺热榜", "东财板块排行+成分+K线", "primary", _probe_em_boards_drilldown),
    ("2_东财板块主干与同花顺热榜", "同花顺概念/行业热榜(加分)", "backup", _probe_ths_hot_plate),
    ("3_实时行情与竞价", "腾讯5基准实时行情", "primary", _probe_tx_realtime_quote),
    ("3_实时行情与竞价", "新浪实时行情(备)", "backup", _probe_sina_realtime_quote),
    ("4_沪深广度与20日均额", "东财指数广度+20日均额", "primary", _probe_sh_sz_breadth_and_20d),
    ("4_沪深广度与20日均额", "新浪A股快照(备)", "backup", _probe_sina_market_backup),
    ("5_涨跌停炸板与昨涨池", "东财涨停+跌停+炸板+昨涨池", "primary", _probe_em_limit_pools),
    ("5_涨跌停炸板与昨涨池", "同花顺涨停池(备)", "backup", _probe_ths_limit_pool),
    ("6_个股前复权K线", "东财前复权日线(fqt=1)", "primary", _probe_em_kline_fqt1),
    ("6_个股前复权K线", "腾讯前复权日线(qfq备)", "backup", _probe_tx_kline_qfq),
    ("7_龙虎榜两融与分红送转", "东财龙虎榜+两融+分红送转", "primary", _probe_em_lhb_margin_div),
    ("7_龙虎榜两融与分红送转", "深交所两融(备)", "backup", _probe_szse_margin_backup),
    ("8_定向公告解禁与预亏排雷", "东财定向公告+解禁+业绩预告", "primary", _probe_em_targeted_risk),
    ("8_定向公告解禁与预亏排雷", "巨潮定向公告(备)", "backup", _probe_cninfo_targeted_backup),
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


def run_all_probes(max_workers: int = 2) -> dict[str, Any]:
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
    parser = argparse.ArgumentParser(description="实测 9 类 A 股生产适配器连通性与数据结构")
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
