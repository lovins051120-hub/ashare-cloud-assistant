"""Pure-Python full A-share stock directory builder (code, normalized name, pinyin initials).

Zero external dependencies beyond `requests` (via `http_client`). Produces compact
`site/data/stocks_index.json` (`[[code, name, py], ...]`) for instant zero-CORS browser search.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from ashare.sources.http_client import create_session, fetch_json, fetch_text

DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EM_FUND_SEARCH_URL = "https://fund.eastmoney.com/js/fundcode_search.js"
BJ_TZ = timezone(timedelta(hours=8))

# Exact GB2312 Level-1 Chinese character pinyin initial start boundaries (0xB0A1 .. 0xD7F9)
_GB2312_L1_BOUNDARIES: tuple[tuple[int, str], ...] = (
    (0xB0A1, "a"),
    (0xB0C5, "b"),
    (0xB2C1, "c"),
    (0xB4EE, "d"),
    (0xB6EA, "e"),
    (0xB7A2, "f"),
    (0xB8C1, "g"),
    (0xB9FE, "h"),
    (0xBBF7, "j"),
    (0xBFA6, "k"),
    (0xC0AC, "l"),
    (0xC2E8, "m"),
    (0xC4C3, "n"),
    (0xC5B6, "o"),
    (0xC5BE, "p"),
    (0xC6DA, "q"),
    (0xC8BB, "r"),
    (0xC8F6, "s"),
    (0xCBFA, "t"),
    (0xCDDA, "w"),
    (0xCEF4, "x"),
    (0xD1B9, "y"),
    (0xD4D1, "z"),
)

# Common multi-char A-share stock phrases where polyphones follow standard market reading
_PHRASE_OVERRIDES: tuple[tuple[str, str], ...] = (
    ("银行", "yh"),
    ("商行", "sh"),
    ("港行", "gh"),
    ("酒行", "jh"),
    ("世联行", "slh"),
    ("重庆", "cq"),
    ("重百", "cb"),
    ("重药", "zy"),
    ("厦门", "xm"),
    ("厦工", "xg"),
    ("厦钨", "xw"),
    ("长春", "cc"),
    ("长电", "cd"),
    ("长安", "ca"),
    ("长城", "cc"),
    ("长江", "cj"),
    ("长虹", "ch"),
    ("长飞", "cf"),
    ("长盈", "cy"),
    ("长信", "cx"),
    ("长川", "cc"),
    ("藏格", "zg"),
    ("乐普", "lp"),
    ("乐歌", "lg"),
    ("乐鑫", "lx"),
)

# Curated GB2312 Level-2 / polyphone characters frequent in A-share stock short names
_CHAR_OVERRIDES: dict[str, str] = {
    "长": "c",
    "重": "z",
    "厦": "x",
    "芯": "x",
    "锂": "l",
    "钴": "g",
    "钛": "t",
    "钼": "m",
    "钨": "w",
    "锗": "z",
    "镓": "j",
    "铟": "y",
    "矽": "x",
    "铂": "b",
    "铼": "l",
    "铍": "p",
    "锶": "s",
    "钰": "y",
    "铠": "k",
    "锴": "k",
    "钜": "j",
    "铖": "c",
    "铮": "z",
    "铎": "d",
    "铄": "s",
    "鑫": "x",
    "晟": "s",
    "昊": "h",
    "昱": "y",
    "昇": "s",
    "曦": "x",
    "皓": "h",
    "烨": "y",
    "炜": "w",
    "炫": "x",
    "煜": "y",
    "熠": "y",
    "珀": "p",
    "玮": "w",
    "琪": "q",
    "瑜": "y",
    "琦": "q",
    "璇": "x",
    "璟": "j",
    "琛": "c",
    "琰": "y",
    "琬": "w",
    "琮": "c",
    "瑾": "j",
    "璐": "l",
    "璞": "p",
    "璨": "c",
    "璀": "c",
    "璧": "b",
    "玺": "x",
    "珏": "j",
    "珂": "k",
    "珈": "j",
    "珑": "l",
    "珉": "m",
    "玳": "d",
    "泸": "l",
    "莞": "g",
    "赣": "g",
    "鹭": "l",
    "衢": "q",
    "甬": "y",
    "榕": "r",
    "穗": "s",
    "濮": "p",
    "淇": "q",
    "淞": "s",
    "濠": "h",
    "岚": "l",
    "沐": "m",
    "泓": "h",
    "瀚": "h",
    "澜": "l",
    "澄": "c",
    "澎": "p",
    "湃": "p",
    "睿": "r",
    "宸": "c",
    "臻": "z",
    "骅": "h",
    "骁": "x",
    "骥": "j",
    "麒": "q",
    "麟": "l",
    "肽": "t",
    "苷": "g",
    "吡": "b",
    "嘧": "m",
    "啶": "d",
    "噻": "s",
    "唑": "z",
    "呋": "f",
    "喃": "n",
    "羟": "q",
    "羧": "s",
    "磺": "h",
    "肼": "j",
    "脲": "n",
    "胍": "g",
    "肟": "w",
    "腙": "z",
    "砜": "f",
    "酰": "x",
    "茗": "m",
    "茜": "q",
    "萃": "c",
    "芙": "f",
    "芸": "y",
    "芪": "q",
    "苓": "l",
    "参": "s",
    "诃": "h",
    "药": "y",
    "怡": "y",
    "恺": "k",
    "悦": "y",
    "恒": "h",
    "盛": "s",
    "鼎": "d",
    "迈": "m",
    "诺": "n",
    "盈": "y",
    "瑞": "r",
    "凯": "k",
    "迪": "d",
    "汇": "h",
    "锦": "j",
    "锐": "r",
    "铭": "m",
    "腾": "t",
    "鹏": "p",
    "鸿": "h",
    "翔": "x",
    "翼": "y",
    "创": "c",
    "皖": "w",
    "闽": "m",
    "粤": "y",
    "沪": "h",
    "渝": "y",
    "鄂": "e",
    "湘": "x",
    "晋": "j",
    "冀": "j",
    "鲁": "l",
    "豫": "y",
    "陕": "s",
    "琼": "q",
    "滇": "d",
    "黔": "q",
    "桂": "g",
    "辽": "l",
    "蓉": "r",
    "鹤": "h",
    "鹰": "y",
    "骏": "j",
    "驰": "c",
    "骋": "c",
    "骄": "j",
    "艾": "a",
    "芝": "z",
    "芦": "l",
    "芬": "f",
    "芭": "b",
    "芳": "f",
    "芹": "q",
    "芽": "y",
    "苍": "c",
    "苑": "y",
    "苔": "t",
    "苗": "m",
    "茂": "m",
    "茅": "m",
    "茨": "c",
    "荷": "h",
    "莉": "l",
    "莎": "s",
    "莱": "l",
    "莲": "l",
    "菲": "f",
    "萌": "m",
    "萍": "p",
    "萧": "x",
    "萨": "s",
    "葛": "g",
    "葵": "k",
    "蒙": "m",
    "蓝": "l",
    "艺": "y",
    "乐": "l",
    "藏": "z",
    "行": "x",
    "广": "g",
    "宁": "n",
    "单": "s",
    "查": "z",
    "仇": "q",
    "缪": "m",
    "解": "j",
    "种": "z",
    "都": "d",
    "奇": "q",
    "劲": "j",
    "和": "h",
    "华": "h",
    "兴": "x",
    "中": "z",
    "大": "d",
    "天": "t",
    "东": "d",
    "南": "n",
    "西": "x",
    "北": "b",
    "金": "j",
    "银": "y",
    "铜": "t",
    "铁": "t",
    "钢": "g",
    "铝": "l",
    "镍": "n",
    "锡": "x",
    "锌": "x",
    "铅": "q",
    "锑": "t",
    "镁": "m",
    "锰": "m",
    "钒": "f",
    "钡": "b",
    "钠": "n",
    "钾": "j",
    "钙": "g",
    "硼": "p",
    "硅": "g",
    "磷": "l",
    "硫": "l",
    "氯": "l",
    "氟": "f",
    "溴": "x",
    "碘": "d",
    "氢": "q",
    "氧": "y",
    "氮": "d",
    "碳": "t",
    "烯": "x",
    "烷": "w",
    "醇": "c",
    "酚": "f",
    "醚": "m",
    "醛": "q",
    "酮": "t",
    "酯": "z",
    "胺": "a",
    "酶": "m",
    "苯": "b",
    "萘": "n",
    "蒽": "e",
    "芘": "b",
    "喹": "k",
    "啉": "l",
    "哌": "p",
    "嗪": "q",
    "吲": "y",
    "哚": "d",
    "咔": "k",
    "兖": "y",
    "冢": "z",
    "圳": "z",
    "奕": "y",
    "孚": "f",
    "寰": "h",
    "岱": "d",
    "岹": "t",
    "峆": "h",
    "崧": "s",
    "崴": "w",
    "嵘": "r",
    "徕": "l",
    "憬": "j",
    "懋": "m",
    "昀": "y",
    "昕": "x",
    "晖": "h",
    "柘": "z",
    "梓": "z",
    "楠": "n",
    "楹": "y",
    "榈": "l",
    "橦": "t",
    "毓": "y",
    "浔": "x",
    "淼": "m",
    "渥": "w",
    "瀛": "y",
    "灏": "h",
    "炀": "y",
    "熵": "s",
    "燧": "s",
    "獐": "z",
    "玑": "j",
    "琏": "l",
    "琚": "j",
    "癀": "h",
    "祯": "z",
    "祺": "q",
    "禧": "x",
    "罡": "g",
    "翎": "l",
    "聆": "l",
    "胤": "y",
    "荃": "q",
    "荻": "d",
    "萱": "x",
    "葆": "b",
    "薇": "w",
    "蘅": "h",
    "蜓": "t",
    "蜻": "q",
    "螂": "l",
    "螳": "t",
    "蟒": "m",
    "蟠": "p",
    "蠡": "l",
    "迦": "j",
    "钽": "t",
    "锆": "g",
    "锝": "d",
    "韬": "t",
    "颀": "q",
    "馨": "x",
    "骐": "q",
    "魅": "m",
    "鳌": "a",
    "鹄": "h",
    "鹞": "y",
    "麾": "h",
    "黛": "d",
}

_VALID_A_CODE_RE = re.compile(r"^(?:60\d{4}|00\d{4}|30\d{4}|68\d{4}|8\d{5}|4\d{5}|92\d{4})$")
_VALID_ETF_CODE_RE = re.compile(r"^(?:15[89]|51[0-35-8]|52\d|53\d|55\d|56\d|58[189])\d{3}$")
_FUNDCODE_SEARCH_RE = re.compile(r"var\s+r\s*=\s*(\[.*\])\s*;?", re.DOTALL)


def normalize_stock_name(raw: Any) -> str:
    """Normalize full-width characters and strip whitespace in A-share short names."""
    s = unicodedata.normalize("NFKC", str(raw or ""))
    return re.sub(r"\s+", "", s).strip()


def _gb2312_l1_initial(ch: str) -> str:
    try:
        raw = ch.encode("gbk")
    except UnicodeEncodeError:
        return ""
    if len(raw) != 2:
        return ""
    code = (raw[0] << 8) | raw[1]
    if code < 0xB0A1 or code > 0xD7F9:
        return ""
    initial = ""
    for start_code, letter in _GB2312_L1_BOUNDARIES:
        if code >= start_code:
            initial = letter
        else:
            break
    return initial


def to_pinyin_initials(text: Any) -> str:
    """Convert an A-share stock name into lowercase pinyin/alphanumeric initials."""
    s = normalize_stock_name(text)
    if not s:
        return ""
    for phrase, py in _PHRASE_OVERRIDES:
        if phrase in s:
            s = s.replace(phrase, py)

    out: list[str] = []
    for ch in s:
        if ch.isascii():
            if ch.isalnum():
                out.append(ch.lower())
            continue
        mapped = _CHAR_OVERRIDES.get(ch)
        if mapped:
            out.append(mapped)
            continue
        l1 = _gb2312_l1_initial(ch)
        if l1:
            out.append(l1)
    return "".join(out)


def is_valid_a_share_code(code: Any) -> bool:
    """Return True for Shanghai/Shenzhen Main, ChiNext, STAR, and BSE A-share 6-digit codes."""
    return bool(_VALID_A_CODE_RE.match(str(code or "").strip()))


def is_etf_code(code: Any) -> bool:
    """Return True for Shanghai/Shenzhen listed on-exchange ETF 6-digit codes (excludes 519 OTC & 50/16 LOF)."""
    return bool(_VALID_ETF_CODE_RE.match(str(code or "").strip()))


def is_valid_market_code(code: Any) -> bool:
    """Return True for either an A-share stock code or an on-exchange ETF code."""
    return is_valid_a_share_code(code) or is_etf_code(code)


def parse_em_fundcode_search_js(raw_text: str) -> list[dict[str, str]]:
    """Parse Eastmoney fundcode_search.js and keep only listed on-exchange ETFs (excluding OTC/feeder funds)."""
    m = _FUNDCODE_SEARCH_RE.search(str(raw_text or ""))
    if not m:
        raise ValueError("fundcode_search.js format unrecognized")
    parsed = json.loads(m.group(1))
    if not isinstance(parsed, list):
        raise ValueError("fundcode_search.js payload is not a list")
    out: list[dict[str, str]] = []
    for row in parsed:
        if not isinstance(row, list) or len(row) < 3:
            continue
        code = str(row[0] or "").strip()
        if not is_etf_code(code):
            continue
        name = normalize_stock_name(row[2] or "")
        if not name or "ETF" not in name.upper() or "联接" in name:
            continue
        out.append({"SECURITY_CODE": code, "SECURITY_NAME_ABBR": name})
    return out


def fetch_all_etf_index(session: Any | None = None) -> list[dict[str, str]]:
    """Fetch full Shanghai/Shenzhen listed on-exchange ETF directory from Eastmoney."""
    res = fetch_text(
        EM_FUND_SEARCH_URL,
        session=session,
        timeout=15.0,
        retries=2,
        encoding="utf-8",
    )
    return parse_em_fundcode_search_js(res.text)


def build_stocks_index_payload(
    rows: Iterable[Mapping[str, Any]],
    *,
    updated_at_bj: str = "",
) -> dict[str, Any]:
    """Build compact deduplicated & sorted stock + ETF search index payload."""
    ts = updated_at_bj or datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S")
    by_code: dict[str, tuple[str, str]] = {}
    for row in rows:
        code = str(row.get("SECURITY_CODE") or row.get("code") or "").strip()
        if not is_valid_market_code(code):
            continue
        name = normalize_stock_name(row.get("SECURITY_NAME_ABBR") or row.get("name") or "")
        if not name:
            continue
        if code not in by_code:
            by_code[code] = (name, to_pinyin_initials(name))

    items = [[code, name, py] for code, (name, py) in sorted(by_code.items())]
    etf_count = sum(1 for row in items if is_etf_code(row[0]))
    stock_count = len(items) - etf_count
    return {
        "schema_version": 1,
        "updated_at_bj": ts,
        "count": len(items),
        "stock_count": stock_count,
        "etf_count": etf_count,
        "items": items,
    }


def validate_stocks_index_payload(
    payload: Mapping[str, Any],
    *,
    existing_path: Path | None = None,
    min_shsz: int = 4500,
    min_bse: int = 250,
    min_etf: int = 800,
    max_shrink_ratio: float = 0.10,
) -> tuple[bool, str]:
    """Validate per-market stock & ETF coverage and anti-shrinkage guard before overwriting stocks_index.json."""
    items = payload.get("items") or []
    total = len(items)
    shsz = sum(1 for row in items if isinstance(row, list) and row and str(row[0]).startswith(("60", "00", "30", "68")))
    bse = sum(1 for row in items if isinstance(row, list) and row and str(row[0]).startswith(("4", "8", "92")))
    etf = sum(1 for row in items if isinstance(row, list) and row and is_etf_code(row[0]))
    if shsz < min_shsz:
        return False, f"沪深A股数量偏少（{shsz} < {min_shsz}）"
    if bse < min_bse:
        return False, f"北交所A股数量偏少（{bse} < {min_bse}）"
    if etf < min_etf:
        return False, f"场内ETF数量偏少（{etf} < {min_etf}）"
    if existing_path is not None and existing_path.exists():
        try:
            prev = json.loads(existing_path.read_text(encoding="utf-8"))
            prev_cnt = int(prev.get("count") or len(prev.get("items") or []))
            if prev_cnt >= 3000 and total < int(prev_cnt * (1.0 - max_shrink_ratio)):
                return False, f"新索引数量异常缩水（{total} < 旧索引 {prev_cnt} 的 90%）"
        except Exception:  # noqa: BLE001
            pass
    return True, ""


def fetch_all_a_stock_index(updated_at_bj: str = "") -> dict[str, Any]:
    """Fetch active SH/SZ/BJ A-share stocks + listed SH/SZ ETFs from Eastmoney."""
    all_rows: list[dict[str, Any]] = []
    shsz_names: set[str] = set()
    with create_session() as sess:
        # 1. Active SH/SZ A-shares (Main Board + ChiNext + STAR)
        page = 1
        max_pages = 20
        while page <= max_pages:
            payload, _ = fetch_json(
                DATACENTER_URL,
                params={
                    "reportName": "RPT_DMSK_TS_STOCKNEW",
                    "columns": "SECURITY_CODE,SECURITY_NAME_ABBR",
                    "pageNumber": page,
                    "pageSize": 500,
                    "sortColumns": "SECURITY_CODE",
                    "sortTypes": "1",
                },
                session=sess,
                timeout=12.0,
                retries=2,
            )
            res = payload.get("result") or {}
            data = res.get("data") or []
            if not data:
                break
            for row in data:
                norm_n = normalize_stock_name(row.get("SECURITY_NAME_ABBR") or "")
                if norm_n:
                    shsz_names.add(norm_n)
                all_rows.append(row)
            total_pages = int(res.get("pages") or 1)
            if page >= total_pages:
                break
            page += 1

        # 2. Active BSE A-shares (92xxxx / 8xxxxx / 4xxxxx), skipping legacy migrated duplicates already on SH/SZ
        bse_page = 1
        while bse_page <= 5:
            payload, _ = fetch_json(
                DATACENTER_URL,
                params={
                    "reportName": "RPT_F10_BASIC_ORGINFO",
                    "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,SECURITY_TYPE",
                    "filter": '(SECURITY_TYPE="北京证券交易所A股")',
                    "pageNumber": bse_page,
                    "pageSize": 500,
                    "sortColumns": "SECURITY_CODE",
                    "sortTypes": "1",
                },
                session=sess,
                timeout=12.0,
                retries=2,
            )
            res = payload.get("result") or {}
            data = res.get("data") or []
            if not data:
                break
            for row in data:
                norm_n = normalize_stock_name(row.get("SECURITY_NAME_ABBR") or "")
                if norm_n and norm_n in shsz_names:
                    continue
                all_rows.append(row)
            total_pages = int(res.get("pages") or 1)
            if bse_page >= total_pages:
                break
            bse_page += 1

        # 3. Listed SH/SZ on-exchange ETFs (51/52/53/55/56/58/158/159)
        etf_rows = fetch_all_etf_index(session=sess)
        all_rows.extend(etf_rows)

    return build_stocks_index_payload(all_rows, updated_at_bj=updated_at_bj)


def write_stocks_index_file(path: Path, payload: Mapping[str, Any]) -> Path:
    """Atomically write compact JSON stock index file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    tmp.replace(path)
    return path
