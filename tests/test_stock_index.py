"""Unit tests for pure-Python A-share stock name/pinyin index builder."""

from __future__ import annotations

from ashare.sources.stock_index import (
    build_stocks_index_payload,
    normalize_stock_name,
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


def test_validate_stocks_index_payload_rejects_missing_bse_and_shrinkage(tmp_path) -> None:
    import json

    shsz = [[f"{600000 + i:06d}", f"沪股{i}", f"hg{i}"] for i in range(4600)]
    bse = [[f"{920000 + i:06d}", f"北股{i}", f"bg{i}"] for i in range(280)]
    good = {"schema_version": 1, "updated_at_bj": "2026-12-27 15:00:00", "count": len(shsz) + len(bse), "items": shsz + bse}

    ok, _ = validate_stocks_index_payload(good)
    assert ok is True

    # Missing BSE must be rejected even if total >= 3000
    no_bse = {"schema_version": 1, "updated_at_bj": "2026-12-27 15:00:00", "count": len(shsz), "items": shsz}
    ok2, reason2 = validate_stocks_index_payload(no_bse)
    assert ok2 is False and "北交所" in reason2

    # >10% shrinkage vs existing on-disk file must be rejected
    prev_path = tmp_path / "stocks_index.json"
    prev_path.write_text(json.dumps({"count": 5600}), encoding="utf-8")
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
        {"SECURITY_CODE": "200002", "SECURITY_NAME_ABBR": "万科B"},
        {"SECURITY_CODE": "900901", "SECURITY_NAME_ABBR": "云赛B股"},
        {"SECURITY_CODE": "bad", "SECURITY_NAME_ABBR": "无效"},
        {"SECURITY_CODE": "600519", "SECURITY_NAME_ABBR": ""},
    ]
    payload = build_stocks_index_payload(rows, updated_at_bj="2026-12-27 15:10:00")
    assert payload["schema_version"] == 1
    assert payload["updated_at_bj"] == "2026-12-27 15:10:00"
    assert payload["count"] == 5
    assert payload["items"] == [
        ["000002", "万科A", "wka"],
        ["300750", "宁德时代", "ndsd"],
        ["600584", "长电科技", "cdkj"],
        ["688981", "中芯国际", "zxgj"],
        ["920992", "中科美菱", "zkml"],
    ]
