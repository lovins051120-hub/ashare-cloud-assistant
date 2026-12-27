"""Unit tests for pure-Python A-share stock name/pinyin index builder."""

from __future__ import annotations

from ashare.sources.stock_index import (
    build_stocks_index_payload,
    is_etf_code,
    normalize_stock_name,
    parse_em_fundcode_search_js,
    to_pinyin_initials,
    validate_stocks_index_payload,
)


def test_normalize_stock_name_handles_fullwidth_and_spaces() -> None:
    assert normalize_stock_name("万  科Ａ") == "万科A"
    assert normalize_stock_name(" *ＳＴ 华微 ") == "*ST华微"
    assert normalize_stock_name("寒武纪－Ｕ") == "寒武纪-U"
    assert normalize_stock_name("长电科技") == "长电科技"


def test_to_pinyin_initials_common_a_shares_and_level2_chars() -> None:
    assert to_pinyin_initials("长电科技") == "cdkj"
    assert to_pinyin_initials("贵州茅台") == "gzmt"
    assert to_pinyin_initials("宁德时代") == "ndsd"
    assert to_pinyin_initials("中芯国际") == "zxgj"
    assert to_pinyin_initials("平安银行") == "payh"
    assert to_pinyin_initials("招商银行") == "zsyh"
    assert to_pinyin_initials("万  科Ａ") == "wka"
    assert to_pinyin_initials("*ST华微") == "sthw"
    assert to_pinyin_initials("寒武纪-U") == "hwju"
    assert to_pinyin_initials("TCL科技") == "tclkj"
    assert to_pinyin_initials("赣锋锂业") == "gfly"
    assert to_pinyin_initials("厦门钨业") == "xmwy"
    assert to_pinyin_initials("泸州老窖") == "lzlj"
    assert to_pinyin_initials("重庆啤酒") == "cqpj"
    assert to_pinyin_initials("片仔癀") == "pzh"
    assert to_pinyin_initials("兖矿能源") == "ykny"
    # Review Important #2: 行 (háng vs xíng) & 重 (zhòng vs chóng) polyphones
    assert to_pinyin_initials("世联行") == "slh"
    assert to_pinyin_initials("张家港行") == "zjgh"
    assert to_pinyin_initials("青农商行") == "qnsh"
    assert to_pinyin_initials("渝农商行") == "ynsh"
    assert to_pinyin_initials("沪农商行") == "hnsh"
    assert to_pinyin_initials("华致酒行") == "hzjh"
    assert to_pinyin_initials("任子行") == "rzx"
    assert to_pinyin_initials("中国重汽") == "zgzq"
    assert to_pinyin_initials("天桥起重") == "tqqz"
    assert to_pinyin_initials("ST太重") == "sttz"
    assert to_pinyin_initials("中国一重") == "zgyz"
    assert to_pinyin_initials("国机重装") == "gjzz"
    assert to_pinyin_initials("兰石重装") == "lszz"
    assert to_pinyin_initials("三一重能") == "syzn"
    assert to_pinyin_initials("重百集团") == "cbjt"


def test_is_etf_code_accepts_on_exchange_and_rejects_otc_and_stocks() -> None:
    for ok_code in (
        "510300",
        "511880",
        "512480",
        "513310",
        "515000",
        "516160",
        "517000",
        "518880",
        "520500",
        "526000",
        "530000",
        "551000",
        "563300",
        "581000",
        "588000",
        "589000",
        "158000",
        "159915",
    ):
        assert is_etf_code(ok_code) is True, ok_code

    for bad_code in ("519001", "501018", "580001", "161005", "600519", "000001", "300750", "688981", "920001", "1510300", ""):
        assert is_etf_code(bad_code) is False, bad_code


def test_parse_em_fundcode_search_js_handles_trailing_brackets() -> None:
    raw = 'var r = [["510300","HS300","沪深300ETF华泰柏瑞","指数型-股票","HUSHEN300"]]; var extra = [1, 2, 3];'
    rows = parse_em_fundcode_search_js(raw)
    assert len(rows) == 1 and rows[0]["SECURITY_CODE"] == "510300"


def test_parse_em_fundcode_search_js_filters_only_listed_etfs() -> None:
    raw = (
        'var r = ['
        '["510300","HS300ETFHTBR","沪深300ETF华泰柏瑞","指数型-股票","HUSHEN300"],'
        '["159915","CYBETFYFD","创业板ETF易方达","指数型-股票","CHUANGYEBAN"],'
        '["520500","HSCXYETFHTBR","恒生创新药ETF华泰柏瑞","指数型-海外股票","HENGSHENG"],'
        '["519001","YHJZ","银河银泰混合","混合型-偏股","YINHE"],'
        '["510081","CSDTJXHH","长盛动态精选混合","混合型-灵活","CHANGSHENG"],'
        '["000311","HS300ETFLJA","景顺长城沪深300ETF联接A","联接基金","JINGSHUN"],'
        '["512480","BDTETFGLA","半导体ETF国联安联接A","联接基金","BANDAOTI"]'
        '];'
    )
    rows = parse_em_fundcode_search_js(raw)
    assert [(r["SECURITY_CODE"], r["SECURITY_NAME_ABBR"]) for r in rows] == [
        ("510300", "沪深300ETF华泰柏瑞"),
        ("159915", "创业板ETF易方达"),
        ("520500", "恒生创新药ETF华泰柏瑞"),
    ]


def test_validate_stocks_index_payload_rejects_missing_bse_etf_and_shrinkage(tmp_path) -> None:
    import json

    shsz = [[f"{600000 + i:06d}", f"沪股{i}", f"hg{i}"] for i in range(4600)]
    bse = [[f"{920000 + i:06d}", f"北股{i}", f"bg{i}"] for i in range(280)]
    etfs = [[f"{510000 + i:06d}", f"测试ETF{i}", f"csetf{i}"] for i in range(900)]
    good = {
        "schema_version": 1,
        "updated_at_bj": "2026-12-27 15:00:00",
        "count": len(shsz) + len(bse) + len(etfs),
        "stock_count": len(shsz) + len(bse),
        "etf_count": len(etfs),
        "items": shsz + bse + etfs,
    }

    ok, _ = validate_stocks_index_payload(good)
    assert ok is True

    # Missing BSE must be rejected
    no_bse = {"schema_version": 1, "updated_at_bj": "2026-12-27 15:00:00", "count": len(shsz) + len(etfs), "items": shsz + etfs}
    ok2, reason2 = validate_stocks_index_payload(no_bse)
    assert ok2 is False and "北交所" in reason2

    # Missing ETFs must be rejected
    no_etf = {"schema_version": 1, "updated_at_bj": "2026-12-27 15:00:00", "count": len(shsz) + len(bse), "items": shsz + bse}
    ok_etf, reason_etf = validate_stocks_index_payload(no_etf)
    assert ok_etf is False and "ETF" in reason_etf

    # >10% shrinkage vs existing on-disk file must be rejected
    prev_path = tmp_path / "stocks_index.json"
    prev_path.write_text(json.dumps({"count": 7200}), encoding="utf-8")
    ok3, reason3 = validate_stocks_index_payload(good, existing_path=prev_path)
    assert ok3 is False and "缩水" in reason3


def test_build_stocks_index_payload_filters_dedups_and_sorts() -> None:
    rows = [
        {"SECURITY_CODE": "600584", "SECURITY_NAME_ABBR": "长电科技"},
        {"SECURITY_CODE": "000002", "SECURITY_NAME_ABBR": "万  科Ａ"},
        {"SECURITY_CODE": "600584", "SECURITY_NAME_ABBR": "长电科技"},
        {"SECURITY_CODE": "300750", "SECURITY_NAME_ABBR": "宁德时代"},
        {"SECURITY_CODE": "688981", "SECURITY_NAME_ABBR": "中芯国际"},
        {"SECURITY_CODE": "920992", "SECURITY_NAME_ABBR": "中科美菱"},
        {"SECURITY_CODE": "510300", "SECURITY_NAME_ABBR": "沪深300ETF华泰柏瑞"},
        {"SECURITY_CODE": "159915", "SECURITY_NAME_ABBR": "创业板ETF易方达"},
        {"SECURITY_CODE": "519001", "SECURITY_NAME_ABBR": "银河银泰混合"},
        {"SECURITY_CODE": "200002", "SECURITY_NAME_ABBR": "万科B"},
        {"SECURITY_CODE": "900901", "SECURITY_NAME_ABBR": "云赛B股"},
        {"SECURITY_CODE": "bad", "SECURITY_NAME_ABBR": "无效"},
        {"SECURITY_CODE": "600519", "SECURITY_NAME_ABBR": ""},
    ]
    payload = build_stocks_index_payload(rows, updated_at_bj="2026-12-27 15:10:00")
    assert payload["schema_version"] == 1
    assert payload["updated_at_bj"] == "2026-12-27 15:10:00"
    assert payload["count"] == 7
    assert payload["stock_count"] == 5
    assert payload["etf_count"] == 2
    assert payload["items"] == [
        ["000002", "万科A", "wka"],
        ["159915", "创业板ETF易方达", "cybetfyfd"],
        ["300750", "宁德时代", "ndsd"],
        ["510300", "沪深300ETF华泰柏瑞", "hs300etfhtbr"],
        ["600584", "长电科技", "cdkj"],
        ["688981", "中芯国际", "zxgj"],
        ["920992", "中科美菱", "zkml"],
    ]
