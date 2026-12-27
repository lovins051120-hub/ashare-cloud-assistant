"""TDD tests for deterministic A-share quantitative news analyzer and multi-column fast news fetch."""

from __future__ import annotations

from datetime import datetime

import pytest

from ashare.config import BEIJING_TZ
from ashare.engine.news_analyzer import analyze_news_batch, analyze_news_item
from ashare.engine.reporting import BANNED_AI_PHRASES
from ashare.sources import risk_news


def test_macro_bullish_and_bearish_scoring_and_authority() -> None:
    now = datetime(2026, 12, 27, 13, 0, 0, tzinfo=BEIJING_TZ)

    bull = analyze_news_item(
        {
            "title": "央行宣布全面降准0.5个百分点并下调LPR，释放长期流动性约1万亿元",
            "summary": "中国人民银行决定下调金融机构存款准备金率0.5个百分点，加大货币政策宽松支持实体经济力度。",
            "time_bj": "2026-12-27 12:15:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert bull["direction"] == "bullish"
    assert bull["direction_label"] == "利多"
    assert bull["score"] >= 50
    assert bull["impact_level"] == "强"
    assert bull["scope"] == "大盘宏观"
    assert bull["matched_signals"]
    assert bull["analysis_note"]
    for phrase in BANNED_AI_PHRASES:
        assert phrase not in bull["analysis_note"]

    bear = analyze_news_item(
        {
            "title": "美方宣布对华半导体设备加征关税并扩大出口管制实体清单",
            "summary": "海外监管部门发布新规，对多类先进芯片制造设备实施出口管制并加征关税。",
            "time_bj": "2026-12-27 11:30:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert bear["direction"] == "bearish"
    assert bear["direction_label"] == "利空"
    assert bear["score"] <= -45
    assert bear["impact_level"] == "强"
    assert "半导体" in bear["affected_sectors"]
    assert bear["matched_signals"]


def test_negation_and_reversal_window_prevents_naive_keyword_misfires() -> None:
    now = datetime(2026, 12, 27, 13, 0, 0, tzinfo=BEIJING_TZ)

    cancel_tariff = analyze_news_item(
        {
            "title": "美方宣布取消对部分中国商品加征关税，双边贸易紧张局势缓解",
            "summary": "双方达成阶段性共识，取消加征关税安排并豁免多项工业品。",
            "time_bj": "2026-12-27 12:00:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert cancel_tariff["direction"] == "bullish"
    assert cancel_tariff["score"] >= 20

    deny_cut = analyze_news_item(
        {
            "title": "美联储官员否认下月降息预期，强调通胀仍具粘性",
            "summary": "官员表态不及市场宽松预期，否认短期降息可能。",
            "time_bj": "2026-12-27 12:00:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert deny_cut["direction"] == "bearish"
    assert deny_cut["score"] <= -20

    stop_reduce = analyze_news_item(
        {
            "title": "某主板芯片公司大股东宣布提前终止减持计划并承诺不减持",
            "summary": "控股股东基于对公司发展信心，提前终止减持并拟增持股份。",
            "time_bj": "2026-12-27 12:00:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert stop_reduce["direction"] == "bullish"
    assert stop_reduce["score"] >= 20


def test_sector_mapping_numeric_boost_and_noise_filtering() -> None:
    now = datetime(2026, 12, 27, 13, 0, 0, tzinfo=BEIJING_TZ)

    cpo = analyze_news_item(
        {
            "title": "算力光模块CPO需求爆发，龙头预告全年净利润同比大增120%",
            "summary": "AI大模型资本开支超预期，高速光模块订单饱满，业绩预增翻倍。",
            "time_bj": "2026-12-27 12:30:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert cpo["direction"] == "bullish"
    assert cpo["score"] >= 35
    assert "算力AI" in cpo["affected_sectors"]

    robot = analyze_news_item(
        {
            "title": "河北邯郸拟投资近1.5亿元建设具身智能数据训练基地，采购人形机器人设备",
            "summary": "资金来源为地方政府专项债券及自筹资金，采购异构机器人与本体设备。",
            "time_bj": "2026-12-27 10:00:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert robot["direction"] == "bullish"
    assert "机器人" in robot["affected_sectors"]

    noise = analyze_news_item(
        {
            "title": "麦当劳中国回应河南餐厅暂停营业",
            "summary": "近日有消费者反映河南市场部分餐厅暂停营业，麦当劳回应特许经营协议调整。",
            "time_bj": "2026-12-27 12:50:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert noise["is_noise"] is True
    assert noise["direction"] == "neutral"


def test_batch_dedup_noise_drop_freshness_decay_and_summary() -> None:
    now = datetime(2026, 12, 27, 13, 0, 0, tzinfo=BEIJING_TZ)
    raw_items = [
        {
            "title": "麦当劳中国回应河南餐厅暂停营业",
            "summary": "特许经营门店调整。",
            "time_bj": "2026-12-27 12:55:00",
            "source": "eastmoney",
        },
        {
            "title": "央行宣布降准0.5个百分点释放流动性",
            "summary": "加大货币宽松力度。",
            "time_bj": "2026-12-27 12:30:00",
            "source": "eastmoney",
        },
        {
            "title": "央行宣布降准0.5个百分点释放流动性",
            "summary": "重复快讯应去重。",
            "time_bj": "2026-12-27 12:29:00",
            "source": "wscn",
        },
        {
            "title": "半导体国产设备获大单突破，订单同比增长80%",
            "summary": "国内晶圆厂扩产加速，半导体设备中标大单。",
            "time_bj": "2026-12-27 11:00:00",
            "source": "eastmoney",
        },
        {
            "title": "半导体国产设备获大单突破，订单同比增长60%",
            "summary": "两天前旧消息，权重应衰减。",
            "time_bj": "2026-12-25 10:00:00",
            "source": "eastmoney",
        },
        {
            "title": "某航运巨头预警运价大跌且需求下滑",
            "summary": "集装箱运价指数明显下挫，盈利承压。",
            "time_bj": "2026-12-27 10:30:00",
            "source": "eastmoney",
        },
    ]

    bundle = analyze_news_batch(raw_items, now_bj=now, max_items=6)
    items = bundle["items"]
    summary = bundle["summary"]

    titles = [it["title"] for it in items]
    # Noise dropped when relevant news exists; exact duplicate removed
    assert "麦当劳中国回应河南餐厅暂停营业" not in titles
    assert titles.count("央行宣布降准0.5个百分点释放流动性") == 1
    assert len(items) == 4

    # Fresher semiconductor news ranks above 48h-old semiconductor news
    idx_fresh = titles.index("半导体国产设备获大单突破，订单同比增长80%")
    idx_stale = titles.index("半导体国产设备获大单突破，订单同比增长60%")
    assert idx_fresh < idx_stale
    assert items[idx_fresh]["freshness_weight"] > items[idx_stale]["freshness_weight"]

    # Aggregate summary reflects bullish tilt and affected sectors
    assert summary["bullish_count"] == 3
    assert summary["bearish_count"] == 1
    assert summary["overall_direction"] == "bullish"
    assert summary["overall_score"] > 0
    assert "半导体" in summary["bullish_sectors"]
    assert "航运港口" in summary["bearish_sectors"]
    assert summary["market_impact_note"]
    for phrase in BANNED_AI_PHRASES:
        assert phrase not in summary["market_impact_note"]


def test_batch_empty_and_all_noise_graceful_fallback() -> None:
    now = datetime(2026, 12, 27, 13, 0, 0, tzinfo=BEIJING_TZ)

    empty_bundle = analyze_news_batch([], now_bj=now)
    assert empty_bundle["items"] == []
    assert empty_bundle["summary"]["overall_direction"] == "neutral"
    assert empty_bundle["summary"]["overall_score"] == 0

    only_noise = analyze_news_batch(
        [
            {
                "title": "某明星演唱会门票今日开售",
                "summary": "文娱消费活动消息。",
                "time_bj": "2026-12-27 12:00:00",
                "source": "eastmoney",
            }
        ],
        now_bj=now,
    )
    # Never fabricate signals; fall back transparently as neutral regular flash
    assert len(only_noise["items"]) == 1
    assert only_noise["items"][0]["direction"] == "neutral"
    assert only_noise["summary"]["overall_direction"] == "neutral"


def test_fetch_fast_news_merges_columns_dedups_and_keeps_long_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_fetch_json(url: str, *, params=None, headers=None, **kwargs):
        col = str((params or {}).get("fastColumn") or "")
        calls.append(col)
        if col == "102":
            return {
                "data": {
                    "fastNewsList": [
                        {
                            "title": "央行开展逆回购操作",
                            "summary": "A" * 240,
                            "showTime": "2026-12-27 12:10:00",
                        },
                        {
                            "title": "重复焦点快讯",
                            "summary": "来自102",
                            "showTime": "2026-12-27 11:00:00",
                        },
                    ]
                }
            }, {}
        if col == "103":
            return {
                "data": {
                    "fastNewsList": [
                        {
                            "title": "重复焦点快讯",
                            "summary": "来自103",
                            "showTime": "2026-12-27 11:05:00",
                        },
                        {
                            "title": "证监会发布并购重组新规",
                            "summary": "支持科创与主板产业整合。",
                            "showTime": "2026-12-27 12:20:00",
                        },
                    ]
                }
            }, {}
        raise AssertionError(f"unexpected call {url} {params}")

    monkeypatch.setattr(risk_news, "fetch_json", fake_fetch_json)
    res = risk_news.fetch_fast_news(limit=40)
    assert res["ok"] is True
    assert res["source"] == "eastmoney"
    assert "102" in calls and "103" in calls
    titles = [it["title"] for it in res["items"]]
    assert titles[0] == "证监会发布并购重组新规"  # newest first
    assert titles.count("重复焦点快讯") == 1
    pbc = next(it for it in res["items"] if it["title"] == "央行开展逆回购操作")
    assert len(pbc["summary"]) == 240


def test_real_world_news_precision_title_sector_priority_nbs_macro_and_noise() -> None:
    now = datetime(2026, 12, 27, 13, 10, 0, tzinfo=BEIJING_TZ)

    # 1. NBS auto profit drop: title subject (汽车制造业) MUST take priority over summary positive industries
    auto_drop = analyze_news_item(
        {
            "title": "国家统计局：1—11月汽车制造业利润同比下降28.5%",
            "summary": "有色金属冶炼增长62.4%，煤炭开采增长61.0%，石油和天然气增长24.3%，汽车制造业下降28.5%。",
            "time_bj": "2026-12-27 10:04:43",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert auto_drop["direction"] == "bearish"
    assert auto_drop["affected_sectors"] == ["汽车智驾"]
    assert "利润增长" not in auto_drop["analysis_note"]

    # 2. NBS industrial profit +14.8%: macro bullish, NOT misclassified as 电力能源 neutral
    ind_profit = analyze_news_item(
        {
            "title": "国家统计局：1—11月份全国规模以上工业企业利润增长14.8%",
            "summary": "规模以上工业企业利润同比增长14.8%，制造业利润增长16.4%，电力供应业利润下降17.6%。",
            "time_bj": "2026-12-27 09:31:47",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert ind_profit["scope"] == "大盘宏观"
    assert ind_profit["direction"] == "bullish"
    assert ind_profit["score"] >= 20
    assert ind_profit["affected_sectors"] == []

    # 2b. Summary bullish_sectors and bearish_sectors must be mutually disjoint (net sector tilt)
    batch_disjoint = analyze_news_batch(
        [
            {"title": "电力板块业绩大增迎利好", "summary": "电力需求爆发。", "time_bj": "2026-12-27 12:00:00", "source": "eastmoney"},
            {"title": "某电力企业业绩预亏预警", "summary": "电力成本承压。", "time_bj": "2026-12-27 11:00:00", "source": "eastmoney"},
        ],
        now_bj=now,
    )
    assert set(batch_disjoint["summary"]["bullish_sectors"]).isdisjoint(batch_disjoint["summary"]["bearish_sectors"])

    # 3. Housekeeping / nanny lifestyle article must be filtered as noise
    nanny = analyze_news_item(
        {
            "title": "涨价、爆单！这一行业月薪过万 急缺人",
            "summary": "随着春节临近，家政市场迎来旺季，家政员月薪过万，95后逐渐成为消费主力。",
            "time_bj": "2026-12-27 09:36:15",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert nanny["is_noise"] is True

    # 4. 消费电子 must NOT spuriously also tag 大消费
    chip_pc = analyze_news_item(
        {
            "title": "高盛：今年存储芯片价格暴涨300% 明年电脑价格再涨10%",
            "summary": "涨价潮向消费电子终端传导，电脑和智能手机价格上涨。",
            "time_bj": "2026-12-27 09:04:23",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert "半导体" in chip_pc["affected_sectors"]
    assert "大消费" not in chip_pc["affected_sectors"]


def test_review_fixes_negation_idioms_double_count_pct_negation_and_wscn_supplement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 27, 13, 20, 0, tzinfo=BEIJING_TZ)

    # Important #3: "不排除减持" MUST stay bearish, "不低于预期" MUST NOT be bearish
    maybe_reduce = analyze_news_item(
        {
            "title": "某半导体公司大股东称不排除减持公司股份",
            "summary": "大股东公告未来六个月不排除减持可能。",
            "time_bj": "2026-12-27 12:00:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert maybe_reduce["direction"] == "bearish"
    assert maybe_reduce["score"] <= -20

    not_below = analyze_news_item(
        {
            "title": "半导体龙头称全年业绩不低于预期",
            "summary": "公司表示整体经营稳健，业绩表现不低于预期。",
            "time_bj": "2026-12-27 12:00:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert not_below["direction"] != "bearish"
    assert not_below["score"] >= 0

    # Important #4: Eastmoney 【title】 prefix in summary MUST NOT inflate score by 1.45x
    with_dup_prefix = analyze_news_item(
        {
            "title": "今年前10个月全国上线微短剧近55万部 同比增幅约1600%",
            "summary": "【今年前10个月全国上线微短剧近55万部 同比增幅约1600%】其中AI剧超过94%。",
            "time_bj": "2026-12-27 09:20:33",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    without_dup_prefix = analyze_news_item(
        {
            "title": "今年前10个月全国上线微短剧近55万部 同比增幅约1600%",
            "summary": "其中AI剧超过94%。",
            "time_bj": "2026-12-27 09:20:33",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert with_dup_prefix["score"] == without_dup_prefix["score"]
    assert with_dup_prefix["score"] < 20  # single weak "上线" must not cross >=20 bullish threshold

    # Minor: negated percentage "未能同比增长50%" must not add bullish pct bonus
    neg_pct = analyze_news_item(
        {
            "title": "某半导体企业未能同比增长50%，增速回落",
            "summary": "业绩未能同比增长50%。",
            "time_bj": "2026-12-27 12:00:00",
            "source": "eastmoney",
        },
        now_bj=now,
    )
    assert neg_pct["score"] <= 0

    # Minor: Eastmoney returning <6 items supplements with WallstreetCN backup
    def fake_fetch(url: str, *, params=None, headers=None, **kwargs):
        if "eastmoney" in url:
            col = str((params or {}).get("fastColumn") or "")
            if col == "102":
                return {"data": {"fastNewsList": [{"title": "东财单条快讯", "summary": "内容", "showTime": "2026-12-27 12:00:00"}]}}, {}
            return {"data": {"fastNewsList": []}}, {}
        return {
            "data": {
                "items": [
                    {"title": "华尔街见闻补充快讯", "content_text": "芯片突破", "display_time": 1798344000},
                ]
            }
        }, {}

    monkeypatch.setattr(risk_news, "fetch_json", fake_fetch)
    merged = risk_news.fetch_fast_news(limit=20)
    titles = [x["title"] for x in merged["items"]]
    assert "东财单条快讯" in titles and "华尔街见闻补充快讯" in titles


