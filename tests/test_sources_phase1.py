"""Offline unit tests for Phase 1 production source adapters (market, hot_boards, risk_news)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from ashare.calendar import TradingCalendar
from ashare.sources.hot_boards import (
    board_names_match,
    compute_hot_list_hash,
    fetch_em_board_constituents,
    fetch_em_board_rankings,
    is_meta_board,
    normalize_board_name,
)
from ashare.sources.http_client import HttpFetchError, HttpResult
from ashare.sources.market import (
    calc_limit_prices,
    fetch_daily_kline,
    fetch_limit_down_pool,
    fetch_limit_up_pool,
    fetch_sh_sz_20d_avg_turnover,
    fetch_sh_sz_breadth,
    fetch_yesterday_zt_performance,
    is_main_board_stock,
)
from ashare.sources.risk_news import (
    fetch_lhb_recent,
    fetch_preloss_risk_batch,
    fetch_share_bonus_events,
    fetch_unlock_risk_batch,
    match_announcement_risk,
    screen_stocks_risk,
)


def test_market_code_filters_and_limit_prices() -> None:
    assert is_main_board_stock("600519") is True
    assert is_main_board_stock("000001") is True
    assert is_main_board_stock("300750") is False
    assert is_main_board_stock("688981") is False
    assert is_main_board_stock("830799") is False
    assert is_main_board_stock("920593") is False

    # Decimal ROUND_HALF_UP for Main Board 10%, ChiNext/STAR 20%, BSE 30%, ST before/after 2026-07-06
    assert calc_limit_prices(10.05, "600519") == (9.05, 11.06)
    assert calc_limit_prices(10.00, "300750") == (8.00, 12.00)
    assert calc_limit_prices(10.00, "688981") == (8.00, 12.00)
    assert calc_limit_prices(10.00, "920593") == (7.00, 13.00)
    assert calc_limit_prices(10.00, "600001", is_st=True, trade_date="2026-07-05") == (9.50, 10.50)
    assert calc_limit_prices(10.00, "600001", is_st=True, trade_date="2026-07-06") == (9.00, 11.00)


def test_sh_sz_breadth_primary_and_stock_get_fallback() -> None:
    # 2026-12-25 15:00:00 +08:00 -> unix ts 1798182000
    ulist_payload = {
        "data": {
            "diff": [
                {"f12": "000001", "f6": 500e9, "f104": 1200, "f105": 900, "f106": 50, "f124": 1798182000},
                {"f12": "399001", "f6": 700e9, "f104": 1500, "f105": 1100, "f106": 40, "f124": 1798182000},
            ]
        }
    }
    with patch("ashare.sources.market._em_push2_json", return_value=ulist_payload):
        res = fetch_sh_sz_breadth(expected_trade_date="2026-12-25")
    assert res["source"] == "eastmoney_ulist"
    assert res["up_count"] == 2700
    assert res["down_count"] == 2000
    assert res["flat_count"] == 90
    assert res["sh_sz_turnover_yuan"] == 1200e9

    # Primary ulist fails -> stock/get backup using f113/f114/f115 + f48
    stock_get_sh = {"data": {"f48": 500e9, "f113": 1000, "f114": 800, "f115": 20}}
    stock_get_sz = {"data": {"f48": 600e9, "f113": 1100, "f114": 900, "f115": 30}}
    with (
        patch(
            "ashare.sources.market._em_push2_json",
            side_effect=[HttpFetchError("reset"), stock_get_sh, stock_get_sz],
        ),
        patch(
            "ashare.sources.market.fetch_realtime_quotes",
            return_value=[{"trade_date": "2026-12-25", "data_time": "2026-12-25 15:00:00"}],
        ),
    ):
        fb = fetch_sh_sz_breadth(expected_trade_date="2026-12-25")
    assert fb["source"] == "eastmoney_stock_get"
    assert fb["up_count"] == 2100
    assert fb["sh_sz_turnover_yuan"] == 1100e9

    # Both push2 endpoints fail -> THS realtime distribution + Tencent index turnover fallback
    ths_dist = {
        "status_code": 0,
        "data": {"up": 735, "down": 4787, "flat": 55, "last_update_time": "2026-12-25 15:00:00"},
    }
    with (
        patch("ashare.sources.market._em_push2_json", side_effect=HttpFetchError("push2 down")),
        patch("ashare.sources.market.fetch_json", return_value=(ths_dist, HttpResult("u", 200, "{}", 15))),
        patch(
            "ashare.sources.market.fetch_realtime_quotes",
            return_value=[
                {"amount_yuan": 5563e8, "trade_date": "2026-12-25", "data_time": "2026-12-25 15:00:00"},
                {"amount_yuan": 6701e8, "trade_date": "2026-12-25", "data_time": "2026-12-25 15:00:00"},
            ],
        ),
    ):
        fb_ths = fetch_sh_sz_breadth(expected_trade_date="2026-12-25")
    assert fb_ths["source"] == "ths_distribution"
    assert fb_ths["up_count"] == 735
    assert fb_ths["down_count"] == 4787
    assert fb_ths["sh_sz_turnover_yuan"] == 12264e8


def test_limit_pools_and_yesterday_zt_derivation() -> None:
    zt_payload = {
        "data": {
            "tc": 2,
            "qdate": 20261225,
            "pool": [
                {"c": "600100", "n": "同方股份", "p": 11000, "zdp": 10.0, "amount": 5e8, "hs": 6.5, "lbc": 2, "zbc": 0},
                {"c": "000100", "n": "TCL科技", "p": 5500, "zdp": 10.0, "amount": 8e8, "hs": 5.0, "lbc": 1, "zbc": 1},
            ],
        }
    }
    with patch("ashare.sources.market.fetch_json", return_value=(zt_payload, HttpResult("u", 200, "{}", 10))):
        zt = fetch_limit_up_pool("2026-12-25")
    assert zt["count"] == 2
    assert zt["zt_codes"] == ["600100", "000100"]

    # Limit down backup filters out ST and newly listed <=5 days
    cal = TradingCalendar.load()
    clist_p1 = {
        "data": {
            "diff": [
                {"f12": "600200", "f14": "正常跌停", "f2": 9.00, "f3": -10.0, "f18": 10.00, "f26": "20100101", "f124": 1798182000},
                {"f12": "600201", "f14": "*ST跌停", "f2": 9.50, "f3": -5.0, "f18": 10.00, "f26": "20100101", "f124": 1798182000},
                {"f12": "600202", "f14": "次新跌", "f2": 9.00, "f3": -10.0, "f18": 10.00, "f26": "20261223", "f124": 1798182000},
            ]
        }
    }
    with (
        patch("ashare.sources.market.fetch_json", side_effect=HttpFetchError("dt pool down")),
        patch("ashare.sources.market._em_push2_json", side_effect=[clist_p1, {"data": {"diff": []}}]),
    ):
        dt_p = fetch_limit_down_pool("2026-12-25", cal=cal)
    assert dt_p["source"] == "eastmoney_clist_backup"
    assert dt_p["dt_codes"] == ["600200"]

    # Yesterday ZT normal path (derived from yesterday's snapshot zt_codes)
    with patch(
        "ashare.sources.market.fetch_realtime_quotes",
        return_value=[
            {"code": "600100", "pct_chg": 5.0, "prev_close": 10.0, "suspended": False},
            {"code": "000100", "pct_chg": -1.0, "prev_close": 5.0, "suspended": False},
        ],
    ):
        yz = fetch_yesterday_zt_performance("2026-12-25", prev_zt_codes=["600100", "000100"])
    assert yz["source"] == "snapshot_derived"
    assert yz["prev_zt_cnt"] == 2
    assert yz["prev_zt_avg_pct"] == 2.0

    # Cold-start path hits getYesterdayZTPool
    yz_payload = {
        "data": {
            "tc": 2,
            "qdate": 20261225,
            "pool": [{"c": "600100", "zdp": 6.0}, {"c": "000100", "zdp": 2.0}],
        }
    }
    with patch("ashare.sources.market.fetch_json", return_value=(yz_payload, HttpResult("u", 200, "{}", 10))) as m_fj:
        yz_cs = fetch_yesterday_zt_performance("2026-12-25", prev_zt_codes=None)
    assert "getYesterdayZTPool" in m_fj.call_args.args[0]
    assert yz_cs["prev_zt_avg_pct"] == 4.0


def test_hot_boards_meta_filter_normalization_and_static_pagination() -> None:
    assert is_meta_board("昨日涨停_含一字") is True
    assert is_meta_board("ST股") is True
    assert is_meta_board("融资融券") is True
    assert is_meta_board("半导体") is False

    assert normalize_board_name("半导体概念") == "半导体"
    assert board_names_match("人工智能", "人工智能板块") is True
    assert board_names_match("稀土永磁", "稀土") is True

    concept_raw = {
        "data": {
            "diff": [
                {"f12": "BK0001", "f14": "昨日涨停_含一字", "f2": 1000, "f3": 8.0, "f6": 1e9, "f8": 3.0},
                {"f12": "BK0917", "f14": "半导体概念", "f2": 2000, "f3": 4.5, "f6": 2e10, "f8": 4.2},
            ]
        }
    }
    industry_raw = {
        "data": {
            "diff": [
                {"f12": "BK1626", "f14": "稀土", "f2": 7000, "f3": 5.1, "f6": 9e9, "f8": 4.1},
            ]
        }
    }
    with patch("ashare.sources.hot_boards._em_push2_json", side_effect=[concept_raw, industry_raw]):
        ranks = fetch_em_board_rankings(concept_top_n=5, industry_top_n=5)
    assert len(ranks["concept"]) == 1
    assert ranks["concept"][0]["board_code"] == "BK0917"
    assert ranks["concept"][0]["rank"] == 1
    assert len(compute_hot_list_hash(ranks["concept"])) == 16

    # Constituents use static fid=f12 and deduplicate across pages
    p1 = {
        "data": {
            "total": 2,
            "diff": [
                {"f12": "000831", "f14": "中国稀土", "f2": 42.7, "f3": 4.3, "f6": 2e9, "f8": 5.1, "f26": 19980911, "f62": 2e8, "f124": 1798182000},
                {"f12": "600111", "f14": "北方稀土", "f2": 25.0, "f3": 3.2, "f6": 3e9, "f8": 3.5, "f26": 19970924, "f62": 1e8, "f124": 1798182000},
            ],
        }
    }
    with patch("ashare.sources.hot_boards._em_push2_json", return_value=p1) as m_push2:
        members = fetch_em_board_constituents("BK1626", page_size=100)
    assert m_push2.call_args.args[1]["fid"] == "f12"
    assert len(members) == 2
    assert members[0]["list_date"] == "1998-09-11"
    assert members[0]["main_net_inflow_yuan"] == 2e8

    # Fallback to Tencent proxy.finance.qq.com when Eastmoney push2/clist fails (e.g. 502/RemoteDisconnected)
    tx_con = {
        "data": {
            "rank_list": [
                {"code": "pt02GN2458", "name": "后量子密码", "zxj": "1247.98", "zdf": "3.89", "turnover": "1001068", "hsl": "20.10", "zljlr": "51027.12", "zgb": "3/5", "lb": "1.65", "lzg": {"name": "格尔软件", "zdf": "10.01"}}
            ]
        }
    }
    tx_ind = {
        "data": {
            "rank_list": [
                {"code": "pt01801790", "name": "非银金融", "zxj": "1607.49", "zdf": "0.82", "turnover": "2631291", "hsl": "0.62", "zljlr": "54595.90", "zgb": "46/78", "lb": "1.39", "lzg": {"name": "浙江东方", "zdf": "9.91"}}
            ]
        }
    }
    tx_members = {
        "data": {
            "total": 1,
            "rank_list": [
                {"code": "sh603232", "name": "格尔软件", "zxj": "24.62", "zd": "2.24", "zdf": "10.01", "turnover": "165856", "hsl": "30.74", "state": ""}
            ],
        }
    }
    with (
        patch("ashare.sources.hot_boards._em_push2_json", side_effect=HttpFetchError("502")),
        patch("ashare.sources.hot_boards.fetch_json", side_effect=[(tx_con, HttpResult("u", 200, "{}", 10)), (tx_ind, HttpResult("u", 200, "{}", 10))]),
    ):
        tx_ranks = fetch_em_board_rankings(concept_top_n=5, industry_top_n=5)
    assert tx_ranks["concept"][0]["source"] == "tencent"
    assert tx_ranks["concept"][0]["board_code"] == "pt02GN2458"
    assert tx_ranks["concept"][0]["volume_ratio"] == 1.65
    assert tx_ranks["industry"][0]["up_count"] == 46 and tx_ranks["industry"][0]["down_count"] == 32

    with patch("ashare.sources.hot_boards.fetch_json", return_value=(tx_members, HttpResult("u", 200, "{}", 10))):
        tx_m = fetch_em_board_constituents("pt02GN2458")
    assert len(tx_m) == 1 and tx_m[0]["code"] == "603232" and tx_m[0]["prev_close"] == 22.38 and tx_m[0]["amount_yuan"] == 1658560000.0


def test_risk_screening_whitelist_decimal_unlock_latest_preloss_and_dividends() -> None:
    # Whitelist exemptions vs hard risk keywords
    assert match_announcement_risk("关于持股5%以上股东减持计划期限届满未减持的公告") is None
    assert match_announcement_risk("关于控股股东提前终止减持计划的公告") is None
    assert match_announcement_risk("关于控股股东承诺不减持公司股份的公告") is None
    assert match_announcement_risk("关于股东减持股份预披露公告") == "减持"
    assert match_announcement_risk("关于收到中国证监会立案告知书的公告") == "立案"

    # Unlock FREE_RATIO decimal (0.02 = 2%): 0.015 passes, 0.025 fails
    lift_payload = {
        "result": {
            "data": [
                {"SECURITY_CODE": "600001", "FREE_DATE": "2027-01-10 00:00:00", "FREE_RATIO": 0.015},
                {"SECURITY_CODE": "600002", "FREE_DATE": "2027-01-10 00:00:00", "FREE_RATIO": 0.025},
            ]
        }
    }
    with patch("ashare.sources.risk_news.fetch_json", return_value=(lift_payload, HttpResult("u", 200, "{}", 10))):
        unlocks = fetch_unlock_risk_batch(["600001", "600002"], as_of_date="2026-12-25", min_free_ratio=0.02)
    assert "600001" not in unlocks
    assert "600002" in unlocks
    assert unlocks["600002"][0]["free_ratio_pct"] == 2.5

    # Pre-loss evaluates ONLY latest REPORT_DATE: newer 2026-09-30 预增 overrides older 2026-06-30 首亏
    pred_payload = {
        "result": {
            "data": [
                {"SECURITY_CODE": "600001", "REPORT_DATE": "2026-06-30 00:00:00", "NOTICE_DATE": "2026-07-15 00:00:00", "PREDICT_TYPE": "首亏"},
                {"SECURITY_CODE": "600001", "REPORT_DATE": "2026-09-30 00:00:00", "NOTICE_DATE": "2026-10-15 00:00:00", "PREDICT_TYPE": "预增"},
                {"SECURITY_CODE": "600002", "REPORT_DATE": "2026-09-30 00:00:00", "NOTICE_DATE": "2026-10-15 00:00:00", "PREDICT_TYPE": "续亏"},
            ]
        }
    }
    with patch("ashare.sources.risk_news.fetch_json", return_value=(pred_payload, HttpResult("u", 200, "{}", 10))):
        preloss = fetch_preloss_risk_batch(["600001", "600002"], as_of_date="2026-12-25")
    assert "600001" not in preloss
    assert "600002" in preloss

    # >20% announcement failure rate escalates to Fatal HttpFetchError
    with (
        patch("ashare.sources.risk_news.fetch_unlock_risk_batch", return_value={}),
        patch("ashare.sources.risk_news.fetch_preloss_risk_batch", return_value={}),
        patch("ashare.sources.risk_news.fetch_stock_announcements_em", side_effect=HttpFetchError("down")),
        patch("ashare.sources.risk_news.fetch_stock_announcements_cninfo", side_effect=HttpFetchError("down")),
    ):
        with pytest.raises(HttpFetchError, match="失败率过高"):
            screen_stocks_risk(["600001", "600002"], as_of_date="2026-12-25")

    # LHB deduplication by (TRADE_DATE, SECURITY_CODE)
    lhb_payload = {
        "result": {
            "data": [
                {"TRADE_DATE": "2026-12-25 00:00:00", "SECURITY_CODE": "600100", "SECURITY_NAME_ABBR": "测试", "BILLBOARD_NET_AMT": 5e7, "EXPLANATION": "涨幅偏离7%"},
                {"TRADE_DATE": "2026-12-25 00:00:00", "SECURITY_CODE": "600100", "SECURITY_NAME_ABBR": "测试", "BILLBOARD_NET_AMT": 5e7, "EXPLANATION": "换手率20%"},
                {"TRADE_DATE": "2026-12-24 00:00:00", "SECURITY_CODE": "600100", "SECURITY_NAME_ABBR": "测试", "BILLBOARD_NET_AMT": 3e7, "EXPLANATION": "连板"},
            ]
        }
    }
    with patch("ashare.sources.risk_news.fetch_json", return_value=(lhb_payload, HttpResult("u", 200, "{}", 10))):
        lhb = fetch_lhb_recent(as_of_date="2026-12-25")
    assert lhb["600100"]["days_on_list"] == 2
    assert lhb["600100"]["net_buy_yi"] == 0.8  # (5e7 + 3e7) / 1e8, NOT 1.3!

    # Share bonus per-10-shares conversion (256 RMB / 10 -> 25.6 RMB/share; 10转4.2 -> 0.42 share/share)
    div_payload = {
        "result": {
            "data": [
                {"SECURITY_CODE": "600519", "EX_DIVIDEND_DATE": "2026-12-18 00:00:00", "BONUS_IT_RATIO": 4.2, "PRETAX_BONUS_RMB": 256.0, "IMPL_PLAN_PROFILE": "10转4.2派256"},
            ]
        }
    }
    with patch("ashare.sources.risk_news.fetch_json", return_value=(div_payload, HttpResult("u", 200, "{}", 10))):
        divs = fetch_share_bonus_events("600519")
    assert divs[0]["ex_dividend_date"] == "2026-12-18"
    assert divs[0]["cash_div_per_share"] == 25.6
    assert divs[0]["stock_div_per_share"] == 0.42


def test_sh_sz_20d_avg_turnover_sohu_fallback_and_no_index_estimation() -> None:
    # Tencent index fallback must NOT fabricate close * vol * 100 as amount_yuan
    tx_idx = {
        "data": {
            "sh000001": {
                "day": [["2026-12-24", "3578.0", "3583.0", "3586.0", "3568.0", "380000000.0"]]
            }
        }
    }
    with patch(
        "ashare.sources.market.fetch_json",
        side_effect=[HttpFetchError("push2his down"), (tx_idx, HttpResult("u", 200, "{}", 10))],
    ):
        bars = fetch_daily_kline("1.000001", limit=5, fqt=0, is_index=True)
    assert bars[0]["source"] == "tencent"
    assert bars[0]["amount_yuan"] == 0.0

    # Sohu hisHq backup returns exact yuan turnover (amount_wan * 10000), strictly before target_trade_date
    sohu_rows_sh = [[f"2026-12-{d:02d}", "0", "0", "0", "0", "0", "0", "0", "50000000.00", "-"] for d in range(1, 16)]
    sohu_rows_sz = [[f"2026-12-{d:02d}", "0", "0", "0", "0", "0", "0", "0", "70000000.00", "-"] for d in range(1, 16)]
    # Include target_trade_date row with huge value to prove strict < target_trade_date exclusion
    sohu_rows_sh.append(["2026-12-25", "0", "0", "0", "0", "0", "0", "0", "999999999.00", "-"])
    sohu_rows_sz.append(["2026-12-25", "0", "0", "0", "0", "0", "0", "0", "999999999.00", "-"])
    sohu_payload = [
        {"code": "zs_000001", "status": 0, "hq": sohu_rows_sh},
        {"code": "zs_399001", "status": 0, "hq": sohu_rows_sz},
    ]
    with (
        patch("ashare.sources.market.fetch_daily_kline", side_effect=HttpFetchError("push2his down")),
        patch("ashare.sources.market.fetch_json", return_value=(sohu_payload, HttpResult("u", 200, "{}", 10))),
    ):
        avg20 = fetch_sh_sz_20d_avg_turnover("2026-12-25")
    assert avg20 == 1_200_000_000_000.0  # (5000亿 + 7000亿) = 1.2万亿

