"""Deterministic A-share quantitative news analysis engine (zero external LLM calls).

Scores 7x24 financial flashes on [-100, +100], classifies bullish/neutral/bearish direction,
maps affected A-share sectors, filters non-market noise, applies recency decay, and produces
plain-trader impact notes suitable for mobile display.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Mapping, Sequence

from ashare.config import BEIJING_TZ, now_beijing
from ashare.engine.reporting import assert_no_ai_cliches

# 1. Authority & Scope Tier Keywords
TOP_MACRO_KEYWORDS: tuple[str, ...] = (
    "政治局",
    "国务院",
    "国常会",
    "央行",
    "中国人民银行",
    "证监会",
    "财政部",
    "金融监管总局",
    "中央汇金",
    "社保基金",
    "美联储",
    "鲍威尔",
    "中美关税",
    "中美贸易",
    "关税",
    "印花税",
    "平准基金",
)

MID_MACRO_KEYWORDS: tuple[str, ...] = (
    "发改委",
    "工信部",
    "商务部",
    "科技部",
    "国资委",
    "国家统计局",
    "统计局",
    "外汇局",
    "住建部",
    "交通运输部",
    "国家能源局",
    "GDP",
    "CPI",
    "PPI",
    "PMI",
    "社融",
    "M2",
    "LPR",
    "MLF",
    "逆回购",
    "专项债",
    "特别国债",
    "工业企业利润",
    "规模以上工业",
    "非农",
    "进出口",
    "两融",
    "北向资金",
    "A股",
    "沪深",
    "上证",
    "深证",
    "科创板",
    "主板",
    "港股",
    "人民币汇率",
)

# 2. Explicit Non-Market / Trivia Noise Patterns (only triggers when no macro/sector cue hits)
NOISE_HINTS: tuple[str, ...] = (
    "餐厅",
    "门店",
    "特许经营",
    "麦当劳",
    "肯德基",
    "星巴克",
    "家政",
    "家政员",
    "保姆",
    "月薪过万",
    "演唱会",
    "明星",
    "票房",
    "综艺",
    "球赛",
    "足球",
    "篮球",
    "旅游景区",
    "网红",
    "直播带货",
    "天气预报",
    "交通事故",
)

# Overseas minor trivia hints when no China/US/global macro or A-share market cue exists
OVERSEAS_MINOR_COUNTRIES: tuple[str, ...] = (
    "印尼",
    "印度尼西亚",
    "巴西",
    "秘鲁",
    "智利",
    "阿根廷",
    "埃及",
    "尼日利亚",
    "波兰",
    "捷克",
    "菲律宾",
    "泰国",
    "越南",
    "马来西亚",
)

# 3. 22 A-Share Core Sector Keyword Map
SECTOR_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("半导体", ("半导体", "芯片", "光刻机", "光刻胶", "晶圆", "存储芯片", "封测", "EDA", "碳化硅", "第三代半导体", "集成电路")),
    ("算力AI", ("算力", "光模块", "CPO", "人工智能", "大模型", "AI", "液冷", "服务器", "数据中心", "智算", "东数西算", "GPU", "英伟达")),
    ("机器人", ("机器人", "人形机器人", "具身智能", "减速器", "丝杠", "伺服电机", "灵巧手", "传感器")),
    ("稀土有色", ("稀土", "永磁", "黄金", "铜价", "铝价", "锂矿", "钨", "锑", "钼", "白银", "有色金属", "小金属")),
    ("大金融", ("券商", "证券", "保险", "银行", "并购重组", "公募", "私募", "险资", "汇金", "资本市场", "融资融券", "降准", "降息")),
    ("新能源", ("新能源", "光伏", "风电", "储能", "锂电池", "固态电池", "碳酸锂", "逆变器", "充电桩", "特高压")),
    ("汽车智驾", ("汽车制造", "新能源汽车", "新能源车", "智能驾驶", "自动驾驶", "智驾", "无人驾驶", "车路云", "乘用车", "车企", "比亚迪", "特斯拉", "汽车")),
    ("消费电子", ("消费电子", "华为", "苹果链", "折叠屏", "AI手机", "AI眼镜", "面板", "OLED", "PCB", "鸿蒙", "智能手机")),
    ("军工航天", ("军工", "商业航天", "低空经济", "无人机", "eVTOL", "卫星互联网", "大飞机", "航空发动机", "导弹", "国防")),
    ("医药生物", ("创新药", "医药", "医疗器械", "CXO", "集采", "医保", "中药", "生物制药", "减肥药", "脑机接口")),
    ("航运港口", ("航运", "集装箱", "运价", "港口", "海运", "油运", "波罗的海", "红海", "海上丝路", "造船")),
    ("电力能源", ("电力", "核电", "火电", "水电", "原油", "油价", "天然气", "煤炭", "绿电", "虚拟电厂", "电网")),
    ("地产基建", ("房地产", "楼市", "房贷", "首付", "城中村", "基建", "水利", "水泥", "工程机械", "化债")),
    ("通信6G", ("5G", "6G", "光纤", "光通信", "电信", "运营商", "卫星通信", "工业互联网")),
    ("软件信创", ("信创", "国产软件", "操作系统", "数据库", "网络安全", "跨境支付", "数字货币", "数字经济", "数据要素")),
    ("大消费", ("白酒", "家电", "以旧换新", "免税", "旅游", "食品饮料", "零售", "促消费", "扩大内需", "社会消费品")),
    ("化工材料", ("化工", "MDI", "钛白粉", "磷化工", "氟化工", "化纤", "新材料", "合成生物")),
    ("农林牧渔", ("猪肉", "生猪", "种业", "转基因", "农业", "粮食", "化肥", "饲料")),
    ("量子核聚变", ("量子计算", "量子通信", "可控核聚变", "核聚变", "超导")),
)

# 4. Quantitative Polarity Lexicon: (phrase, base_weight, display_tag)
# Positive > 0 = bullish, Negative < 0 = bearish. Longer phrases are matched first.
POLARITY_LEXICON: tuple[tuple[str, float, str], ...] = (
    # Strong compound overrides (must precede sub-phrases)
    ("全面降准", 48.0, "全面降准"),
    ("定向降准", 38.0, "定向降准"),
    ("下调LPR", 40.0, "下调LPR"),
    ("降印花税", 55.0, "降印花税"),
    ("下调印花税", 55.0, "降印花税"),
    ("平准基金", 50.0, "平准基金"),
    ("取消加征关税", 42.0, "取消关税"),
    ("取消关税", 40.0, "取消关税"),
    ("豁免关税", 36.0, "关税豁免"),
    ("关税豁免", 36.0, "关税豁免"),
    ("停止加征关税", 40.0, "停止加征关税"),
    ("提前终止减持", 28.0, "终止减持"),
    ("终止减持", 26.0, "终止减持"),
    ("承诺不减持", 28.0, "承诺不减持"),
    ("不再减持", 26.0, "不再减持"),
    ("不减持", 22.0, "不减持"),
    ("不低于预期", 18.0, "符合预期"),
    ("未低于预期", 18.0, "符合预期"),
    ("不加息", 24.0, "暂不加息"),
    ("扩产整体放缓", 0.0, ""),
    ("扩产放缓", 0.0, ""),
    ("逆回购", 0.0, ""),
    ("正回购", 0.0, ""),
    ("中标利率", 0.0, ""),
    ("暂停IPO", 35.0, "放缓IPO"),
    ("阶段性收紧IPO", 32.0, "放缓IPO"),
    ("出口管制", -44.0, "出口管制"),
    ("实体清单", -44.0, "实体清单"),
    ("加征关税", -44.0, "加征关税"),
    ("上调关税", -40.0, "上调关税"),
    ("立案调查", -42.0, "立案调查"),
    ("实施退市", -46.0, "退市风险"),
    ("退市风险", -40.0, "退市风险"),
    ("业绩暴雷", -44.0, "业绩暴雷"),
    ("不及预期", -30.0, "不及预期"),
    ("低于预期", -30.0, "低于预期"),
    ("需求下滑", -28.0, "需求下滑"),
    ("盈利承压", -26.0, "盈利承压"),
    ("业绩下滑", -28.0, "业绩下滑"),
    ("同比下降", -22.0, "同比下降"),
    ("同比减少", -20.0, "同比减少"),
    ("大幅下降", -32.0, "大幅下降"),
    ("大幅回落", -28.0, "大幅回落"),
    ("超预期", 32.0, "超预期"),
    ("高于预期", 28.0, "高于预期"),
    ("同比大增", 34.0, "同比大增"),
    ("利润增长", 24.0, "利润增长"),
    ("利润同比增长", 26.0, "利润增长"),
    ("同比增长", 22.0, "同比增长"),
    ("业绩预增", 32.0, "业绩预增"),
    ("业绩大增", 36.0, "业绩大增"),
    ("净利预增", 32.0, "业绩预增"),
    ("扭亏为盈", 30.0, "扭亏为盈"),
    ("国产替代", 26.0, "国产替代"),
    ("重大突破", 30.0, "技术突破"),
    ("获大单", 30.0, "中标大单"),
    ("中标大单", 30.0, "中标大单"),
    ("订单饱满", 26.0, "订单饱满"),
    ("需求爆发", 32.0, "需求爆发"),
    ("涨价潮", 28.0, "行业涨价"),
    ("价格上调", 24.0, "产品涨价"),
    ("持续走高", 20.0, "价格走高"),
    ("维持涨势", 20.0, "延续涨势"),
    ("释放流动性", 34.0, "释放流动性"),
    ("货币政策宽松", 34.0, "货币宽松"),
    ("扩大内需", 26.0, "扩大内需"),
    ("以旧换新", 24.0, "政策刺激"),
    ("并购重组", 24.0, "并购重组"),
    ("紧张局势缓解", 28.0, "局势缓和"),
    ("达成共识", 24.0, "达成共识"),
    ("加快推进", 18.0, "政策提速"),
    ("专项债", 20.0, "专项债支持"),
    ("拟投资", 18.0, "资本投入"),
    ("扩产", 18.0, "产业扩产"),
    # Single / concise high-signal terms
    ("降准", 42.0, "降准"),
    ("降息", 42.0, "降息"),
    ("宽松", 24.0, "政策宽松"),
    ("增持", 26.0, "资金增持"),
    ("回购", 24.0, "股份回购"),
    ("分红", 16.0, "现金分红"),
    ("利好", 28.0, "明确利好"),
    ("大涨", 28.0, "强势大涨"),
    ("暴涨", 32.0, "强势暴涨"),
    ("创新高", 26.0, "创出新高"),
    ("翻倍", 28.0, "业绩翻倍"),
    ("突破", 20.0, "关键突破"),
    ("中标", 20.0, "中标订单"),
    ("获批", 22.0, "重磅获批"),
    ("上线", 14.0, "产品落地"),
    ("采购", 14.0, "采购落地"),
    ("支持", 12.0, "政策支持"),
    ("升级", 12.0, "产业升级"),
    ("缓和", 22.0, "风险缓和"),
    ("停火", 28.0, "地缘缓和"),
    ("涨价", 22.0, "行业涨价"),
    ("加息", -40.0, "加息紧缩"),
    ("缩表", -30.0, "流动性收紧"),
    ("收紧", -28.0, "监管/资金收紧"),
    ("制裁", -40.0, "外部制裁"),
    ("封锁", -36.0, "技术封锁"),
    ("打压", -30.0, "外部打压"),
    ("减持", -28.0, "股东减持"),
    ("处罚", -32.0, "监管处罚"),
    ("警示函", -24.0, "监管警示"),
    ("预亏", -34.0, "业绩预亏"),
    ("首亏", -36.0, "业绩首亏"),
    ("续亏", -32.0, "业绩续亏"),
    ("暴跌", -36.0, "大幅下挫"),
    ("大跌", -30.0, "明显大跌"),
    ("下挫", -26.0, "价格下挫"),
    ("跳水", -28.0, "盘面跳水"),
    ("停产", -32.0, "停产冲击"),
    ("断供", -38.0, "供应链断供"),
    ("违约", -34.0, "信用违约"),
    ("利空", -30.0, "明确利空"),
    ("冲突升级", -34.0, "地缘升级"),
    ("战争", -32.0, "地缘冲突"),
    ("通胀粘性", -24.0, "通胀粘性"),
    ("仍具粘性", -22.0, "通胀粘性"),
    ("预警", -22.0, "风险预警"),
    ("跌价", -22.0, "产品跌价"),
    ("产能过剩", -24.0, "产能过剩"),
)

# Pre-sort longest-first so compound terms take priority over sub-phrases
_SORTED_LEXICON: tuple[tuple[str, float, str], ...] = tuple(
    sorted(POLARITY_LEXICON, key=lambda x: len(x[0]), reverse=True)
)

# Negation / reversal cues searched within 10 chars before a matched lexicon phrase (same clause).
# Avoid bare single-char "不" so idioms like "不排除减持" or "不断上涨" are not falsely inverted.
NEGATION_PREFIXES: tuple[str, ...] = (
    "否认",
    "否定",
    "取消",
    "未能",
    "没有",
    "不会",
    "并未",
    "推迟",
    "暂缓",
    "放弃",
    "解除",
    "豁免",
    "停止",
    "终止",
    "避免",
    "并非",
    "无意",
    "不再",
    "不予",
    "不实施",
    "不进行",
    "不考虑",
    "不计划",
)

AMPLIFIER_PREFIXES: tuple[str, ...] = ("大幅", "全面", "重磅", "强烈", "显著", "加速", "紧急", "超预期", "历史性")

CLAUSE_BREAK_RE = re.compile(r"[，。；：、！？,.;:!?\n]")
PCT_CHANGE_RE = re.compile(r"(同比增长|同比大增|大增|上涨|涨幅|同比下降|同比减少|大跌|下滑)\s*([0-9]+(?:\.[0-9]+)?)\s*%")
NORM_TITLE_RE = re.compile(r"[\s【】\[\]（）()《》“”\"'：:，,。.;；!！?？\-—·]+")
LEADING_BRACKET_TITLE_RE = re.compile(r"^\s*【([^】]{4,140})】\s*")


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _parse_time_bj(raw: Any) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s[: len(fmt) + 2].strip(), fmt)
            return dt.replace(tzinfo=BEIJING_TZ)
        except ValueError:
            continue
    return None


def _compute_freshness_weight(time_bj: str, now_bj: datetime) -> tuple[float, float | None]:
    dt = _parse_time_bj(time_bj)
    if dt is None:
        return 0.75, None
    age_hours = max(0.0, (now_bj - dt).total_seconds() / 3600.0)
    if age_hours <= 6.0:
        return 1.0, round(age_hours, 1)
    if age_hours <= 18.0:
        return 0.85, round(age_hours, 1)
    if age_hours <= 36.0:
        return 0.70, round(age_hours, 1)
    return 0.50, round(age_hours, 1)


def _normalize_title_key(title: str) -> str:
    return NORM_TITLE_RE.sub("", str(title or "").strip()).lower()[:40]


_SECTOR_NOISE_ENTITIES: tuple[str, ...] = (
    "中国人民银行",
    "证券时报",
    "中国证券报",
    "上海证券报",
    "证券日报",
)


def _strip_sector_noise_entities(text: str) -> str:
    cleaned = str(text or "")
    for ent in _SECTOR_NOISE_ENTITIES:
        cleaned = cleaned.replace(ent, "")
    return cleaned


def _extract_sectors(title: str, summary: str, *, pure_macro_title: bool = False) -> list[str]:
    clean_title = _strip_sector_noise_entities(title)
    clean_summary = _strip_sector_noise_entities(summary)
    title_hits: list[tuple[int, str]] = []
    body_hits: list[tuple[int, str]] = []
    for sector, kws in SECTOR_KEYWORDS:
        t_cnt = sum(1 for kw in kws if kw in clean_title)
        b_cnt = sum(1 for kw in kws if kw in clean_summary)
        if t_cnt > 0:
            title_hits.append((t_cnt * 3 + b_cnt, sector))
        elif b_cnt > 0:
            body_hits.append((b_cnt, sector))
    if title_hits:
        title_hits.sort(key=lambda x: (-x[0], x[1]))
        return [sec for _, sec in title_hits[:2]]
    # For pure national macro headlines (e.g. NBS industrial profit), avoid mis-tagging a random sub-industry from summary
    if pure_macro_title:
        return []
    body_hits.sort(key=lambda x: (-x[0], x[1]))
    return [sec for _, sec in body_hits[:2]]


def _detect_authority_and_scope(title: str, text: str, sectors: list[str]) -> tuple[float, str, bool]:
    top_hit = any(kw in text for kw in TOP_MACRO_KEYWORDS)
    mid_title_hit = any(kw in title for kw in MID_MACRO_KEYWORDS)
    mid_hit = mid_title_hit or any(kw in text for kw in MID_MACRO_KEYWORDS)
    if top_hit:
        return 1.50, "大盘宏观", True
    if mid_title_hit and not any(kw in title for _, kws in SECTOR_KEYWORDS for kw in kws):
        return 1.30, "大盘宏观", True
    if mid_hit:
        return 1.25, "大盘宏观" if not sectors else "行业板块", True
    if sectors:
        return 1.00, "行业板块", False
    return 0.65, "市场快讯", False


def _has_clause_negation(text: str, match_start: int) -> bool:
    window = text[max(0, match_start - 10) : match_start]
    # Restrict to the same clause
    parts = CLAUSE_BREAK_RE.split(window)
    local_prefix = parts[-1] if parts else ""
    if not local_prefix:
        return False
    return any(neg in local_prefix for neg in NEGATION_PREFIXES)


def _has_clause_amplifier(text: str, match_start: int) -> bool:
    window = text[max(0, match_start - 8) : match_start]
    parts = CLAUSE_BREAK_RE.split(window)
    local_prefix = parts[-1] if parts else ""
    return any(amp in local_prefix for amp in AMPLIFIER_PREFIXES)


def _strip_duplicate_title_prefix(title: str, summary: str) -> str:
    """Strip repeated Eastmoney 【title】 prefix from summary so title phrases are not double-scored."""
    s = str(summary or "").strip()
    if not s:
        return ""
    m = LEADING_BRACKET_TITLE_RE.match(s)
    if m:
        t_key = _normalize_title_key(title)
        b_key = _normalize_title_key(m.group(1))
        if t_key and b_key and (b_key in t_key or t_key in b_key):
            return s[m.end() :].strip()
    if title and s.startswith(title):
        return s[len(title) :].lstrip("：:，,。 \t")
    return s


def _score_polarity_text(
    text: str,
    *,
    exclude_phrases: set[str] | None = None,
) -> tuple[float, list[tuple[str, float]], set[str]]:
    occupied: list[tuple[int, int]] = []
    raw_score = 0.0
    signals: list[tuple[str, float]] = []
    seen_tags: set[str] = set()
    matched_phrases: set[str] = set()
    excluded = exclude_phrases or set()

    def _overlaps(s: int, e: int) -> bool:
        return any(not (e <= os or s >= oe) for os, oe in occupied)

    for phrase, base_w, tag in _SORTED_LEXICON:
        start = 0
        while True:
            idx = text.find(phrase, start)
            if idx < 0:
                break
            end = idx + len(phrase)
            start = end
            if _overlaps(idx, end):
                continue
            occupied.append((idx, end))
            matched_phrases.add(phrase)
            if phrase in excluded or base_w == 0.0:
                break

            weight = base_w
            negated = False
            # Compound phrases that already include negation (e.g. "取消关税", "终止减持", "不减持") should not double-negate
            already_negated_phrase = any(
                phrase.startswith(p)
                for p in ("取消", "停止", "终止", "提前终止", "承诺不", "不再", "不减持", "不低于", "未低于", "不加息", "豁免", "不及", "低于")
            )
            if not already_negated_phrase and _has_clause_negation(text, idx):
                weight = -base_w * 0.85
                negated = True

            if _has_clause_amplifier(text, idx):
                weight *= 1.20

            raw_score += weight
            display = f"反转:{tag}" if negated else tag
            if tag and display not in seen_tags:
                seen_tags.add(display)
                signals.append((display, weight))
            break  # count each distinct phrase once per article

    # Numeric percent magnitude adjustment (e.g., 同比大增120% or 同比下降50%), guarded by clause negation
    for match in PCT_CHANGE_RE.finditer(text):
        verb, num_str = match.group(1), match.group(2)
        try:
            pct_val = float(num_str)
        except ValueError:
            continue
        is_up = verb in ("同比增长", "同比大增", "大增", "上涨", "涨幅")
        neg = _has_clause_negation(text, match.start())
        delta = 14.0 if pct_val >= 80 else (8.0 if pct_val >= 30 else 0.0)
        if delta > 0:
            signed = delta if is_up else -delta
            raw_score += (-signed * 0.85) if neg else signed

    return raw_score, signals[:6], matched_phrases


def _is_noise_news(text: str, sectors: list[str], is_macro: bool) -> bool:
    if is_macro:
        return False
    if any(hint in text for hint in NOISE_HINTS):
        return True
    # Minor overseas local project without domestic A-share / US / major commodity link
    if any(c in text for c in OVERSEAS_MINOR_COUNTRIES) and not any(
        kw in text for kw in ("中国", "国内", "A股", "中企", "出口", "稀土", "铜", "锂", "油价", "黄金")
    ):
        return True
    if not sectors:
        return True
    return False


def _build_item_note(
    *,
    direction: str,
    impact_level: str,
    scope: str,
    sectors: list[str],
    signals: list[str],
    is_noise: bool,
) -> str:
    sec_txt = "、".join(sectors)
    sig_txt = "、".join(signals[:2])
    if is_noise:
        note = "与A股盘面直接关联较弱，仅作常规信息参考。"
    elif direction == "bullish":
        if scope == "大盘宏观":
            tail = f"，顺带催化{sec_txt}" if sec_txt else ""
            lead = f"命中{sig_txt}信号，" if sig_txt else ""
            note = f"{lead}偏暖提振大盘风险偏好{tail}，盯紧开盘承接力度。"
        elif sec_txt:
            lead = f"触发{sig_txt}催化，" if sig_txt else ""
            note = f"{lead}利多{sec_txt}方向，留意板块前排竞价强度，不盲目追高。"
        else:
            note = "消息偏暖但主线聚焦度一般，结合盘中量价再确认。"
    elif direction == "bearish":
        if scope == "大盘宏观":
            tail = f"，重点施压{sec_txt}" if sec_txt else ""
            lead = f"命中{sig_txt}风险，" if sig_txt else ""
            note = f"{lead}压制市场风险偏好{tail}，早盘防低开分歧，先管住手。"
        elif sec_txt:
            lead = f"出现{sig_txt}扰动，" if sig_txt else ""
            note = f"{lead}利空{sec_txt}方向，短期回避该板块弱势补跌股。"
        else:
            note = "消息偏空，注意盘中情绪回落风险，别急着抄底。"
    else:
        if sec_txt:
            note = f"涉及{sec_txt}方向，多空信号偏中性，看下个交易日资金是否买账。"
        elif scope == "大盘宏观":
            note = "属常规宏观动态，多空方向偏中性，继续观察盘面量能变化。"
        else:
            note = "暂未触发明显利多或利空量化信号，保持观望即可。"

    assert_no_ai_cliches(note)
    return note


def analyze_news_item(
    item: Mapping[str, Any],
    *,
    now_bj: datetime | None = None,
) -> dict[str, Any]:
    """Quantitatively score a single financial news flash on [-100, +100]."""
    ref_now = now_bj or now_beijing()
    title = str(item.get("title") or "").strip()
    summary = str(item.get("summary") or "").strip()
    time_bj = str(item.get("time_bj") or "").strip()
    source = str(item.get("source") or "eastmoney").strip()
    text = f"{title} {summary}".strip()

    pure_macro_title = any(kw in title for kw in ("国家统计局", "统计局", "规模以上工业", "工业企业利润", "GDP", "CPI", "PPI", "PMI", "社融", "M2"))
    sectors = _extract_sectors(title, summary, pure_macro_title=pure_macro_title)
    authority_weight, scope, is_macro = _detect_authority_and_scope(title, text, sectors)
    is_noise = _is_noise_news(text, sectors, is_macro)
    freshness_weight, age_hours = _compute_freshness_weight(time_bj, ref_now)

    if is_noise:
        score = 0
        signals: list[str] = []
        note_signals: list[str] = []
    else:
        # Title gets primary emphasis; strip repeated 【title】 prefix and exclude title-matched phrases in summary
        clean_summary = _strip_duplicate_title_prefix(title, summary)
        title_raw, title_sigs, title_phrases = _score_polarity_text(title)
        body_raw, body_sigs, _ = _score_polarity_text(clean_summary, exclude_phrases=title_phrases)
        adj_body = 0.45 * body_raw
        # Prevent unrelated multi-industry comparison text in summary from erasing a clear directional headline
        if abs(title_raw) >= 18.0 and title_raw * body_raw < 0:
            max_opp = abs(title_raw) * 0.20
            adj_body = _clamp(adj_body, -max_opp, max_opp)
        combined_raw = title_raw + adj_body
        if title_raw == 0.0 and body_raw != 0.0:
            combined_raw = body_raw * 0.85
        score = int(round(_clamp(combined_raw * authority_weight, -100.0, 100.0)))
        all_sig_pairs = title_sigs + [p for p in body_sigs if p[0] not in {t[0] for t in title_sigs}]
        signals = [t for t, _ in all_sig_pairs][:4]
        if score >= 20:
            note_signals = [t for t, w in all_sig_pairs if w > 0][:2]
        elif score <= -20:
            note_signals = [t for t, w in all_sig_pairs if w < 0][:2]
        else:
            note_signals = signals[:2]

    if score >= 20:
        direction = "bullish"
        direction_label = "利多"
    elif score <= -20:
        direction = "bearish"
        direction_label = "利空"
    else:
        direction = "neutral"
        direction_label = "中性"

    abs_score = abs(score)
    if abs_score >= 50 or (authority_weight >= 1.5 and abs_score >= 25):
        impact_level = "强"
    elif abs_score >= 20:
        impact_level = "中"
    else:
        impact_level = "弱"

    # Rank priority blends impact magnitude, authority, sector relevance, and recency
    relevance_bonus = 18.0 if is_macro else (10.0 if sectors else 0.0)
    rank_score = round((abs_score * 1.15 + relevance_bonus) * freshness_weight, 2)
    is_major = bool(item.get("is_major")) or impact_level == "强" or (is_macro and abs_score >= 20)

    analysis_note = _build_item_note(
        direction=direction,
        impact_level=impact_level,
        scope=scope,
        sectors=sectors,
        signals=note_signals,
        is_noise=is_noise,
    )

    return {
        "title": title,
        "summary": summary[:260],
        "time_bj": time_bj,
        "source": source,
        "is_major": is_major,
        "score": score,
        "direction": direction,
        "direction_label": direction_label,
        "impact_level": impact_level,
        "scope": scope,
        "affected_sectors": sectors,
        "matched_signals": signals,
        "analysis_note": analysis_note,
        "is_noise": is_noise,
        "freshness_weight": freshness_weight,
        "age_hours": age_hours,
        "rank_score": rank_score,
    }


def _overall_label_for_score(score: int) -> tuple[str, str]:
    if score >= 35:
        return "bullish", "明显利多"
    if score >= 12:
        return "bullish", "偏多催化"
    if score <= -35:
        return "bearish", "明显利空"
    if score <= -12:
        return "bearish", "偏空承压"
    return "neutral", "多空均衡"


def analyze_news_batch(
    items: Sequence[Mapping[str, Any]],
    *,
    now_bj: datetime | None = None,
    max_items: int = 10,
) -> dict[str, Any]:
    """Deduplicate, filter noise, rank, and quantitatively summarize a batch of news flashes."""
    ref_now = now_bj or now_beijing()
    if not items:
        return {
            "items": [],
            "summary": {
                "overall_score": 0,
                "overall_direction": "neutral",
                "overall_label": "暂无催化",
                "bullish_count": 0,
                "neutral_count": 0,
                "bearish_count": 0,
                "bullish_sectors": [],
                "bearish_sectors": [],
                "market_impact_note": "本时段暂无有效增量快讯，盘面以原有主线与量价承接为主。",
            },
        }

    # 1. Deduplicate by normalized title keeping newest timestamp
    dedup_map: dict[str, Mapping[str, Any]] = {}
    for raw in items:
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        key = _normalize_title_key(title)
        if not key:
            continue
        prev = dedup_map.get(key)
        if prev is None or str(raw.get("time_bj") or "") > str(prev.get("time_bj") or ""):
            dedup_map[key] = raw

    analyzed_all = [analyze_news_item(raw, now_bj=ref_now) for raw in dedup_map.values()]

    # 2. Drop noise when relevant A-share items exist; otherwise transparently keep freshest regular flashes
    relevant = [it for it in analyzed_all if not it["is_noise"]]
    pool = relevant if relevant else analyzed_all

    # 3. Sort by composite rank_score descending, then newest timestamp
    pool.sort(key=lambda it: (float(it["rank_score"]), str(it["time_bj"] or "")), reverse=True)
    selected = pool[: max(1, int(max_items))]

    # 4. Aggregate overall market impact score (freshness-weighted mean of directional & macro items)
    bull_cnt = sum(1 for it in selected if it["direction"] == "bullish")
    bear_cnt = sum(1 for it in selected if it["direction"] == "bearish")
    neut_cnt = len(selected) - bull_cnt - bear_cnt

    weighted_num = 0.0
    weighted_den = 0.0
    net_sec_scores: dict[str, float] = {}

    for it in selected:
        sc = float(it["score"])
        fw = float(it["freshness_weight"])
        w = fw * (1.4 if it["impact_level"] == "强" else (1.0 if it["impact_level"] == "中" else 0.45))
        weighted_num += sc * w
        weighted_den += w
        for sec in it["affected_sectors"]:
            if sc >= 20 or sc <= -20:
                net_sec_scores[sec] = net_sec_scores.get(sec, 0.0) + sc * fw

    overall_score = int(round(_clamp(weighted_num / weighted_den, -100.0, 100.0))) if weighted_den > 0 else 0
    overall_dir, overall_label = _overall_label_for_score(overall_score)

    bullish_sectors = [sec for sec, v in sorted(net_sec_scores.items(), key=lambda kv: (-kv[1], kv[0])) if v >= 15][:3]
    bearish_sectors = [sec for sec, v in sorted(net_sec_scores.items(), key=lambda kv: (kv[1], kv[0])) if v <= -15][:3]

    if overall_dir == "bullish":
        sec_part = f"，资金催化集中在{'、'.join(bullish_sectors)}" if bullish_sectors else ""
        bear_part = f"；但{'、'.join(bearish_sectors)}有偏空扰动需回避" if bearish_sectors else ""
        impact_note = f"最新消息面整体偏暖{sec_part}{bear_part}，下个交易日开盘盯紧相关板块竞价承接，不盲目追高。"
    elif overall_dir == "bearish":
        sec_part = f"，重点承压方向在{'、'.join(bearish_sectors)}" if bearish_sectors else ""
        bull_part = f"；{'、'.join(bullish_sectors)}有局部利多对冲" if bullish_sectors else ""
        impact_note = f"最新消息面整体偏冷{sec_part}{bull_part}，防早盘低开分歧，先控制仓位看承接。"
    else:
        if bullish_sectors and bearish_sectors:
            impact_note = f"消息面多空交织：{'、'.join(bullish_sectors)}偏暖，{'、'.join(bearish_sectors)}承压，操作上只做强主线不杂乱出击。"
        elif bullish_sectors:
            impact_note = f"消息面整体平稳，局部偏暖集中在{'、'.join(bullish_sectors)}，结合盘面情绪与成交量确认再动手。"
        else:
            impact_note = "近期消息面整体偏平淡，缺少强宏观催化，盘面继续按技术趋势与资金主线应对。"

    assert_no_ai_cliches(impact_note)

    return {
        "items": selected,
        "summary": {
            "overall_score": overall_score,
            "overall_direction": overall_dir,
            "overall_label": overall_label,
            "bullish_count": bull_cnt,
            "neutral_count": neut_cnt,
            "bearish_count": bear_cnt,
            "bullish_sectors": bullish_sectors,
            "bearish_sectors": bearish_sectors,
            "market_impact_note": impact_note,
        },
    }
