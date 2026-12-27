/**
 * Browser-direct public A-share data fetcher for the "诊股" tab (zero server, zero VPN, fail-closed).
 * Uses Eastmoney CORS HTTPS endpoints with Tencent quote/K-line fallbacks, matching src/ashare/sources/*.py.
 */

import {
  PRELOSS_PREDICT_TYPES,
  isCashOrBondEtf,
  isEtfCode,
  isMainBoardStock,
  isStName,
  matchAnnouncementRisk,
  roundHalfUp,
} from "./engine.js";

const REQUEST_TIMEOUT_MS = 7500;
const DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get";

const META_BOARD_KEYWORDS = Object.freeze([
  "昨日涨停", "昨日连板", "昨日触板", "昨日首板", "昨日成交", "ST股", "融资融券", "连板",
  "百元股", "高价股", "低价股", "破净股", "机构重仓", "QFII重仓", "社保重仓", "基金重仓",
  "证金持股", "HS300", "中证500", "中证1000", "上证50", "上证180", "上证380", "深成500",
  "深证100", "沪股通", "深股通", "转债标的", "富时罗素", "标准普尔", "MSCI中国", "AB股",
  "AH股", "次新股", "退市整理", "风险警示", "含可转债", "预盈预增", "预亏预减", "微盘股",
  "茅指数", "宁组合", "百亿市值", "千亿市值", "风格", "历史新高", "板块",
]);

function isMetaBoardName(name) {
  const s = String(name || "").trim();
  if (!s) return true;
  const up = s.toUpperCase();
  return META_BOARD_KEYWORDS.some(kw => up.includes(kw.toUpperCase()));
}

export function normalizeStockCodeInput(raw) {
  const s = String(raw || "").trim().toUpperCase().replace(/^(SH|SZ|BJ|\.)+/, "");
  const m = s.match(/(\d{6})/);
  return m ? m[1] : "";
}

export function normalizeSearchQuery(raw) {
  const s = String(raw || "");
  const nfkc = typeof s.normalize === "function" ? s.normalize("NFKC") : s;
  return nfkc.replace(/\s+/g, "").trim();
}

export function getStockBoardTag(code) {
  const c = String(code || "").trim().slice(-6);
  if (isEtfCode(c)) {
    return { label: c.startsWith("15") ? "深ETF" : "沪ETF", allowed: true, assetType: "etf" };
  }
  if (c.startsWith("60")) return { label: "沪主板", allowed: true, assetType: "stock" };
  if (c.startsWith("00")) return { label: "深主板", allowed: true, assetType: "stock" };
  if (c.startsWith("30")) return { label: "创业板", allowed: false, assetType: "stock" };
  if (c.startsWith("68")) return { label: "科创板", allowed: false, assetType: "stock" };
  if (c.startsWith("4") || c.startsWith("8") || c.startsWith("92")) return { label: "北交所", allowed: false, assetType: "stock" };
  return { label: "其他", allowed: false, assetType: "stock" };
}

const FLAGSHIP_ETF_LIST = [
  "510300", "510310", "510330", "159919", "510050", "510500", "512100", "563300",
  "588000", "588080", "159915", "159949", "512480", "512760", "159995", "588170",
  "512880", "512000", "512010", "512170", "512690", "512660", "512800", "512980",
  "515030", "515790", "515880", "516160", "510880", "515180", "518880", "513100",
  "513050", "513180", "513330", "513310", "520500", "511880", "511990", "511010",
];
const FLAGSHIP_ETF_RANK = new Map(FLAGSHIP_ETF_LIST.map((code, idx) => [code, idx]));

function getEtfCategoryLabel(code, name) {
  const c = String(code || "").trim();
  const n = String(name || "").trim();
  if (isCashOrBondEtf(c, n)) return "现金/固收ETF";
  if (c.startsWith("518") || /(?:黄金|商品|豆粕|能源化工|有色金属期货)/.test(n)) return "商品ETF";
  if (c.startsWith("513") || c.startsWith("520") || /(?:纳指|标普|恒生|港股|日经|德国|法国|沙特|中概|海外|东南亚|中韩)/.test(n)) {
    return "跨境/港股ETF";
  }
  return c.startsWith("15") ? "深市场内ETF" : "沪市场内ETF";
}

function getMatchCoreLength(nameUpper, assetType) {
  if (assetType === "etf") {
    const idx = nameUpper.indexOf("ETF");
    if (idx >= 0) return idx + 3;
  }
  return nameUpper.length;
}

export function searchStockIndex(rawQuery, indexItems = [], { extraItems = [], limit = 8 } = {}) {
  const q = normalizeSearchQuery(rawQuery);
  if (!q) return [];
  const qUpper = q.toUpperCase();
  const qLower = q.toLowerCase();
  const strippedCode = qUpper.replace(/^(SH|SZ|BJ|\.)+(?=\d)/, "");
  const isDigitLike = /^\d+$/.test(strippedCode);

  const merged = [];
  const seen = new Set();
  const pushEntry = (codeRaw, nameRaw, pyRaw) => {
    const code = String(codeRaw || "").trim();
    if (!/^\d{6}$/.test(code) || seen.has(code)) return;
    seen.add(code);
    const name = normalizeSearchQuery(nameRaw || code);
    const py = String(pyRaw || "").trim().toLowerCase();
    merged.push({ code, name, nameUpper: name.toUpperCase(), py });
  };

  for (const row of indexItems || []) {
    if (Array.isArray(row)) pushEntry(row[0], row[1], row[2]);
    else if (row && typeof row === "object") pushEntry(row.code, row.name, row.py);
  }
  for (const row of extraItems || []) {
    if (Array.isArray(row)) pushEntry(row[0], row[1], row[2]);
    else if (row && typeof row === "object") pushEntry(row.code, row.name, row.py);
  }

  const hits = [];
  for (const item of merged) {
    let score = 0;
    if (isDigitLike && item.code === strippedCode) score = 100;
    else if (item.nameUpper === qUpper) score = 98;
    else if (isDigitLike && item.code.startsWith(strippedCode)) score = 90;
    else if (item.nameUpper.startsWith(qUpper)) score = 85;
    else if (item.py && item.py === qLower) score = 84;
    else if (item.py && item.py.startsWith(qLower)) score = 78;
    else if (item.nameUpper.includes(qUpper)) score = 72;
    else if (qLower.length >= 2 && item.py && item.py.includes(qLower)) score = 60;
    else if (isDigitLike && strippedCode.length >= 3 && item.code.includes(strippedCode)) score = 55;
    if (score <= 0) continue;

    const tag = getStockBoardTag(item.code);
    const flagRank = tag.assetType === "etf" && FLAGSHIP_ETF_RANK.has(item.code) ? FLAGSHIP_ETF_RANK.get(item.code) : 9999;
    hits.push({
      code: item.code,
      name: item.name,
      py: item.py,
      boardLabel: tag.label,
      allowed: tag.allowed,
      assetType: tag.assetType,
      _score: score,
      _coreLen: getMatchCoreLength(item.nameUpper, tag.assetType),
      _flagRank: flagRank,
    });
  }

  hits.sort(
    (a, b) =>
      b._score - a._score ||
      Number(b.allowed) - Number(a.allowed) ||
      a._coreLen - b._coreLen ||
      a._flagRank - b._flagRank ||
      a.name.length - b.name.length ||
      a.code.localeCompare(b.code)
  );
  return hits.slice(0, Math.max(1, limit)).map(({ _score, _coreLen, _flagRank, ...rest }) => rest);
}

export async function searchStockByNameRemote(rawQuery, signal = null) {
  const q = normalizeSearchQuery(rawQuery).replace(/["'()\\]/g, "");
  if (!q) return [];
  const filter = `(SECURITY_NAME_ABBR="${q}")`;
  const url = `${DATACENTER_URL}?reportName=RPT_DMSK_TS_STOCKNEW&columns=SECURITY_CODE,SECURITY_NAME_ABBR&pageNumber=1&pageSize=8&filter=${encodeURIComponent(filter)}`;
  const payload = await fetchWithTimeout(url, { asJson: true, timeoutMs: 5000, signal });
  const rows = payload?.result?.data;
  if (!Array.isArray(rows) || rows.length === 0) return [];
  return rows
    .map(r => {
      const code = String(r?.SECURITY_CODE || "").trim();
      const name = normalizeSearchQuery(r?.SECURITY_NAME_ABBR || "");
      if (!/^\d{6}$/.test(code) || !name) return null;
      const tag = getStockBoardTag(code);
      return { code, name, py: "", boardLabel: tag.label, allowed: tag.allowed, assetType: tag.assetType };
    })
    .filter(Boolean);
}

export async function resolveStockQuery(
  rawQuery,
  { indexItems = [], extraItems = [], signal = null, allowRemote = true } = {}
) {
  const q = normalizeSearchQuery(rawQuery);
  if (!q) return null;
  const directCode = normalizeStockCodeInput(q);
  if (directCode) {
    const exact = searchStockIndex(directCode, indexItems, { extraItems, limit: 1 })[0];
    return { code: directCode, name: exact?.name || "" };
  }
  const localHits = searchStockIndex(q, indexItems, { extraItems, limit: 5 });
  if (localHits.length > 0) {
    return { code: localHits[0].code, name: localHits[0].name };
  }
  if (allowRemote) {
    try {
      const remoteHits = await searchStockByNameRemote(q, signal);
      if (remoteHits.length > 0) {
        return { code: remoteHits[0].code, name: remoteHits[0].name };
      }
    } catch {
      // Ignore remote name-lookup errors; caller shows friendly not-found prompt
    }
  }
  return null;
}

export function stockToEmSecid(code) {
  const c = String(code || "").trim().slice(-6);
  const market = c.startsWith("6") || c.startsWith("5") ? 1 : 0;
  return `${market}.${c}`;
}

export function parseEmFinite(raw) {
  if (raw === null || raw === undefined) return null;
  const s = String(raw).trim();
  if (!s || s === "-") return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

export function stockToTxCode(code) {
  const c = String(code || "").trim().slice(-6);
  if (c.startsWith("6") || c.startsWith("5")) return `sh${c}`;
  if (c.startsWith("4") || c.startsWith("8") || c.startsWith("92")) return `bj${c}`;
  return `sz${c}`;
}

function getBeijingNowInfo(now = new Date()) {
  const bj = new Date(now.getTime() + 8 * 3600 * 1000);
  const y = bj.getUTCFullYear();
  const mo = String(bj.getUTCMonth() + 1).padStart(2, "0");
  const d = String(bj.getUTCDate()).padStart(2, "0");
  const hh = String(bj.getUTCHours()).padStart(2, "0");
  const mm = String(bj.getUTCMinutes()).padStart(2, "0");
  const ss = String(bj.getUTCSeconds()).padStart(2, "0");
  return {
    dateStr: `${y}-${mo}-${d}`,
    timeStr: `${hh}:${mm}:${ss}`,
    dateTimeStr: `${y}-${mo}-${d} ${hh}:${mm}:${ss}`,
    minutes: bj.getUTCHours() * 60 + bj.getUTCMinutes(),
    weekday: bj.getUTCDay(),
  };
}

function shiftDateDays(ymd, deltaDays) {
  const ms = Date.parse(`${String(ymd).slice(0, 10)}T00:00:00Z`);
  if (!Number.isFinite(ms)) return ymd;
  const dt = new Date(ms + deltaDays * 24 * 3600 * 1000);
  return dt.toISOString().slice(0, 10);
}

async function fetchWithTimeout(url, { asJson = true, encoding = "utf-8", timeoutMs = REQUEST_TIMEOUT_MS, signal = null } = {}) {
  const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
  const onParentAbort = () => ctrl?.abort();
  if (signal && ctrl) {
    if (signal.aborted) ctrl.abort();
    else signal.addEventListener("abort", onParentAbort, { once: true });
  }
  const timer = ctrl ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
  try {
    const res = await fetch(url, {
      signal: ctrl?.signal,
      cache: "no-store",
      referrerPolicy: "no-referrer",
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    if (asJson) return await res.json();
    if (encoding.toLowerCase() === "gbk" && typeof TextDecoder !== "undefined") {
      const buf = await res.arrayBuffer();
      try {
        return new TextDecoder("gbk").decode(buf);
      } catch {
        return new TextDecoder("utf-8").decode(buf);
      }
    }
    return await res.text();
  } finally {
    if (timer) clearTimeout(timer);
    if (signal && ctrl) signal.removeEventListener("abort", onParentAbort);
  }
}

function scaleEmPrice(val, decimals = 2) {
  const n = parseEmFinite(val);
  if (n === null || n <= 0) return 0;
  return roundHalfUp(n / Math.pow(10, decimals), decimals);
}

function formatListDateInt(raw) {
  const s = String(raw || "").trim();
  if (/^\d{8}$/.test(s)) return `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}`;
  return "";
}

export function parseEmStockQuotePayload(payload, code, now = new Date()) {
  const d = payload?.data;
  if (!d || typeof d !== "object" || !d.f57) {
    throw new Error("未查询到该标的实时行情，请核对 6 位代码");
  }
  const cleanCode = String(d.f57).slice(-6);
  const decRaw = parseEmFinite(d.f59);
  const defaultDec = isEtfCode(cleanCode) ? 3 : 2;
  const dec = decRaw !== null && Number.isInteger(decRaw) && decRaw >= 0 && decRaw <= 4 ? decRaw : defaultDec;
  const price = scaleEmPrice(d.f43, dec);
  const high = scaleEmPrice(d.f44, dec);
  const low = scaleEmPrice(d.f45, dec);
  const open = scaleEmPrice(d.f46, dec);
  const prevClose = scaleEmPrice(d.f60, dec);
  const limitUp = scaleEmPrice(d.f51, dec);
  const limitDown = scaleEmPrice(d.f52, dec);
  const volRaw = parseEmFinite(d.f47);
  const volLots = volRaw !== null && volRaw > 0 ? volRaw : 0;
  const amtRaw = parseEmFinite(d.f48);
  const amountYuan = amtRaw !== null && amtRaw > 0 ? amtRaw : 0;
  const trRaw = parseEmFinite(d.f168);
  const turnoverRatePct = trRaw !== null && trRaw >= 0 ? roundHalfUp(trRaw / 100, 2) : 0;
  const pctRaw = parseEmFinite(d.f170);
  const pctChg =
    pctRaw !== null && Math.abs(pctRaw) < 10000
      ? roundHalfUp(pctRaw / 100, 2)
      : prevClose > 0 && price > 0
      ? roundHalfUp(((price - prevClose) / prevClose) * 100, 2)
      : 0;
  const mainNetInflowYuan = parseEmFinite(d.f137);

  const bjNow = getBeijingNowInfo(now);
  const unixTs = parseEmFinite(d.f86);
  const hasRealTs = unixTs !== null && unixTs > 1e9;
  const quoteBj = hasRealTs ? getBeijingNowInfo(new Date(unixTs * 1000)) : bjNow;
  const quoteTimeBj = quoteBj.dateTimeStr;

  const tradeStatus = parseEmFinite(d.f292);
  const suspended = price <= 0 || volLots <= 0 || tradeStatus === 11;
  const hhmm = quoteTimeBj.slice(11, 16);
  // Fail-safe closed on missing timestamp, weekends, or outside live session so we never inflate stale full-day turnover
  const isClosed =
    !hasRealTs || quoteBj.weekday === 0 || quoteBj.weekday === 6 || hhmm >= "15:00" || hhmm < "09:25";

  return {
    code: cleanCode,
    name: String(d.f58 || code).trim(),
    price,
    prev_close: prevClose,
    open,
    high,
    low,
    limit_up: limitUp,
    limit_down: limitDown,
    price_decimals: dec,
    pct_chg: pctChg,
    volume_lots: volLots,
    amount_yuan: amountYuan,
    turnover_rate_pct: turnoverRatePct,
    main_net_inflow_yuan: mainNetInflowYuan,
    industry_name: String(d.f127 || "").trim() === "-" ? "" : String(d.f127 || "").trim(),
    list_date: formatListDateInt(d.f189),
    suspended,
    quote_time_bj: quoteTimeBj,
    is_closed: isClosed,
    source: "eastmoney",
  };
}

async function fetchEmStockQuote(code, signal = null) {
  const secid = stockToEmSecid(code);
  const url = `https://push2.eastmoney.com/api/qt/stock/get?secid=${encodeURIComponent(secid)}&fields=f43,f44,f45,f46,f47,f48,f51,f52,f57,f58,f59,f60,f86,f127,f128,f137,f168,f170,f189,f292`;
  const payload = await fetchWithTimeout(url, { asJson: true, signal });
  return parseEmStockQuotePayload(payload, code);
}

export function parseTxStockQuoteRaw(raw, code, now = new Date()) {
  const m = String(raw || "").match(/"([^"]+)"/);
  if (!m) throw new Error("腾讯行情返回为空");
  const parts = m[1].split("~");
  if (parts.length < 40 || !parts[1]) throw new Error("未查询到该标的代码");
  const cleanCode = String(parts[2] || code).slice(-6);
  const dec = isEtfCode(cleanCode) ? 3 : 2;
  const price = roundHalfUp(parseEmFinite(parts[3]) ?? 0, dec);
  const prevClose = roundHalfUp(parseEmFinite(parts[4]) ?? 0, dec);
  const open = roundHalfUp(parseEmFinite(parts[5]) ?? 0, dec);
  const volLots = parseEmFinite(parts[6]) ?? 0;
  const tsRaw = String(parts[30] || "").trim();
  const hasRealTs = /^\d{14}$/.test(tsRaw);
  const bjNow = getBeijingNowInfo(now);
  const quoteTimeBj = hasRealTs
    ? `${tsRaw.slice(0, 4)}-${tsRaw.slice(4, 6)}-${tsRaw.slice(6, 8)} ${tsRaw.slice(8, 10)}:${tsRaw.slice(10, 12)}:${tsRaw.slice(12, 14)}`
    : bjNow.dateTimeStr;
  const parsedWeekday = hasRealTs ? new Date(`${quoteTimeBj.slice(0, 10)}T00:00:00Z`).getUTCDay() : bjNow.weekday;
  const pctParsed = parseEmFinite(parts[32]);
  const pctChg =
    pctParsed !== null
      ? roundHalfUp(pctParsed, 2)
      : prevClose > 0 && price > 0
      ? roundHalfUp(((price - prevClose) / prevClose) * 100, 2)
      : 0;
  const high = roundHalfUp(parseEmFinite(parts[33]) ?? price, dec);
  const low = roundHalfUp(parseEmFinite(parts[34]) ?? price, dec);
  const amountYuan = (parseEmFinite(parts[37]) ?? 0) * 10000;
  const turnoverRatePct = roundHalfUp(parseEmFinite(parts[38]) ?? 0, 2);
  const limitUpRaw = parseEmFinite(parts[47]);
  const limitDownRaw = parseEmFinite(parts[48]);
  const limitUp = limitUpRaw !== null && limitUpRaw > 0 ? roundHalfUp(limitUpRaw, dec) : 0;
  const limitDown = limitDownRaw !== null && limitDownRaw > 0 ? roundHalfUp(limitDownRaw, dec) : 0;
  const hhmm = quoteTimeBj.slice(11, 16);
  const isClosed = !hasRealTs || parsedWeekday === 0 || parsedWeekday === 6 || hhmm >= "15:00" || hhmm < "09:25";

  return {
    code: cleanCode,
    name: String(parts[1] || code).trim(),
    price,
    prev_close: prevClose,
    open,
    high,
    low,
    limit_up: limitUp,
    limit_down: limitDown,
    price_decimals: dec,
    pct_chg: pctChg,
    volume_lots: volLots,
    amount_yuan: amountYuan,
    turnover_rate_pct: turnoverRatePct,
    main_net_inflow_yuan: null,
    industry_name: "",
    list_date: "",
    suspended: price <= 0 || volLots <= 0,
    quote_time_bj: quoteTimeBj,
    is_closed: isClosed,
    source: "tencent",
  };
}

async function fetchTxStockQuote(code, signal = null) {
  const txCode = stockToTxCode(code);
  const raw = await fetchWithTimeout(`https://qt.gtimg.cn/q=${encodeURIComponent(txCode)}`, {
    asJson: false,
    encoding: "gbk",
    signal,
  });
  return parseTxStockQuoteRaw(raw, code);
}

async function fetchEmDailyKline(code, limit = 90, signal = null) {
  const secid = stockToEmSecid(code);
  const url = `https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=${encodeURIComponent(secid)}&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57,f61&klt=101&fqt=1&end=20500101&lmt=${limit}`;
  const payload = await fetchWithTimeout(url, { asJson: true, signal });
  const klines = payload?.data?.klines;
  if (!Array.isArray(klines) || klines.length === 0) throw new Error("东财K线为空");
  const bars = klines
    .map(line => {
      const f = String(line).split(",");
      if (f.length < 7) return null;
      return {
        date: f[0],
        open: Number(f[1]),
        close: Number(f[2]),
        high: Number(f[3]),
        low: Number(f[4]),
        volume_lots: Number(f[5]),
        amount_yuan: Number(f[6]),
      };
    })
    .filter(b => b && b.close > 0);
  return { bars, source: "eastmoney" };
}

async function fetchTxDailyKline(code, limit = 90, signal = null) {
  const txCode = stockToTxCode(code);
  const url = `https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=${encodeURIComponent(`${txCode},day,,,${limit},qfq`)}`;
  const payload = await fetchWithTimeout(url, { asJson: true, signal });
  const node = payload?.data?.[txCode];
  const rawList = node?.qfqday || node?.day || [];
  if (!Array.isArray(rawList) || rawList.length === 0) throw new Error("腾讯K线为空");
  const bars = rawList
    .map(row => {
      if (!Array.isArray(row) || row.length < 6) return null;
      const open = Number(row[1]);
      const close = Number(row[2]);
      const high = Number(row[3]);
      const low = Number(row[4]);
      const volLots = Number(row[5]);
      // Match Python market.py fallback: close * volLots * 100
      return {
        date: String(row[0]).slice(0, 10),
        open,
        close,
        high,
        low,
        volume_lots: volLots,
        amount_yuan: roundHalfUp(close * volLots * 100, 2),
      };
    })
    .filter(b => b && b.close > 0);
  return { bars, source: "tencent" };
}

async function fetchStockAnnouncements(code, asOfDate, signal = null) {
  const cutoff = shiftDateDays(asOfDate, -30);
  const url = `https://np-anotice-stock.eastmoney.com/api/security/ann?sr=-1&page_size=50&page_index=1&ann_type=A&client_source=web&stock_list=${encodeURIComponent(code)}&f_node=0&s_node=0`;
  const payload = await fetchWithTimeout(url, { asJson: true, signal });
  const rawList = payload?.data?.list;
  if (!Array.isArray(rawList)) throw new Error("公告接口格式异常");
  const hits = [];
  for (const item of rawList) {
    const nd = String(item?.notice_date || "").slice(0, 10);
    if (nd && nd < cutoff) continue;
    const title = String(item?.title || "").trim();
    const kw = matchAnnouncementRisk(title);
    if (kw) {
      hits.push({ notice_date: nd, title, keyword: kw });
    }
  }
  return hits;
}

async function fetchStockUnlockRisk(code, asOfDate, signal = null) {
  const endDate = shiftDateDays(asOfDate, 30);
  const filter = `(SECURITY_CODE="${code}")(FREE_DATE>='${asOfDate}')(FREE_DATE<='${endDate}')`;
  const url = `${DATACENTER_URL}?reportName=RPT_LIFT_STAGE&columns=SECURITY_CODE,FREE_DATE,FREE_RATIO&pageNumber=1&pageSize=20&sortColumns=FREE_DATE&sortTypes=1&filter=${encodeURIComponent(filter)}`;
  const payload = await fetchWithTimeout(url, { asJson: true, signal });
  if (payload?.code === 9201 || (payload?.success === false && String(payload?.message || "").includes("空"))) {
    return [];
  }
  if (payload?.success === false) throw new Error(payload?.message || "解禁接口错误");
  const rows = payload?.result?.data || [];
  return rows
    .filter(r => Number(r?.FREE_RATIO || 0) >= 0.02)
    .map(r => ({
      free_date: String(r.FREE_DATE || "").slice(0, 10),
      free_ratio_pct: roundHalfUp(Number(r.FREE_RATIO || 0) * 100, 2),
    }));
}

async function fetchStockPrelossRisk(code, asOfDate, signal = null) {
  const cutoff = shiftDateDays(asOfDate, -180);
  const filter = `(SECURITY_CODE="${code}")(NOTICE_DATE>='${cutoff}')`;
  const url = `${DATACENTER_URL}?reportName=RPT_PUBLIC_OP_NEWPREDICT&columns=SECURITY_CODE,REPORT_DATE,NOTICE_DATE,PREDICT_TYPE&pageNumber=1&pageSize=20&sortColumns=NOTICE_DATE&sortTypes=-1&filter=${encodeURIComponent(filter)}`;
  const payload = await fetchWithTimeout(url, { asJson: true, signal });
  if (payload?.code === 9201 || (payload?.success === false && String(payload?.message || "").includes("空"))) {
    return null;
  }
  if (payload?.success === false) throw new Error(payload?.message || "业绩预告接口错误");
  const rows = payload?.result?.data || [];
  if (!rows.length) return null;
  let latest = null;
  for (const r of rows) {
    const rep = String(r.REPORT_DATE || "").slice(0, 10);
    const not = String(r.NOTICE_DATE || "").slice(0, 10);
    const ptype = String(r.PREDICT_TYPE || "").trim();
    if (!latest || rep > latest.report_date || (rep === latest.report_date && not > latest.notice_date)) {
      latest = { report_date: rep, notice_date: not, predict_type: ptype };
    }
  }
  if (latest && PRELOSS_PREDICT_TYPES.includes(latest.predict_type)) {
    return latest;
  }
  return null;
}

async function fetchStockLhbRecent(code, asOfDate, signal = null) {
  const cutoff = shiftDateDays(asOfDate, -10);
  const filter = `(SECURITY_CODE="${code}")(TRADE_DATE>='${cutoff}')(TRADE_DATE<='${asOfDate}')`;
  const url = `${DATACENTER_URL}?reportName=RPT_DAILYBILLBOARD_DETAILSNEW&columns=TRADE_DATE,SECURITY_CODE,BILLBOARD_NET_AMT,EXPLANATION&pageNumber=1&pageSize=20&sortColumns=TRADE_DATE&sortTypes=-1&filter=${encodeURIComponent(filter)}`;
  const payload = await fetchWithTimeout(url, { asJson: true, signal });
  if (payload?.code === 9201 || (payload?.success === false && String(payload?.message || "").includes("空"))) {
    return null;
  }
  if (payload?.success === false) throw new Error(payload?.message || "龙虎榜接口错误");
  const rows = payload?.result?.data || [];
  const byDate = new Map();
  for (const r of rows) {
    const td = String(r.TRADE_DATE || "").slice(0, 10);
    if (!td || byDate.has(td)) continue;
    byDate.set(td, {
      trade_date: td,
      net_amt: Number(r.BILLBOARD_NET_AMT || 0),
      reason: String(r.EXPLANATION || "").trim(),
    });
  }
  if (byDate.size === 0) return null;
  const dates = [...byDate.keys()].sort().slice(-5);
  let sumYuan = 0;
  const latestDate = dates[dates.length - 1];
  for (const d of dates) sumYuan += byDate.get(d).net_amt;
  return {
    days_on_list: dates.length,
    net_buy_yi: roundHalfUp(sumYuan / 1e8, 4),
    latest_date: latestDate,
    latest_reason: byDate.get(latestDate)?.reason || "",
  };
}

async function fetchStockBoardsF10(code, signal = null) {
  const filter = `(SECURITY_CODE="${code}")`;
  const url = `${DATACENTER_URL}?reportName=RPT_F10_CORETHEME_BOARDTYPE&columns=SECURITY_CODE,BOARD_CODE,BOARD_NAME,BOARD_RANK,IS_PRECISE&pageNumber=1&pageSize=50&filter=${encodeURIComponent(filter)}`;
  const payload = await fetchWithTimeout(url, { asJson: true, signal });
  if (payload?.code === 9201 || (payload?.success === false && String(payload?.message || "").includes("空"))) {
    return [];
  }
  if (payload?.success === false) throw new Error(payload?.message || "F10板块接口错误");
  const rows = payload?.result?.data || [];
  return rows
    .filter(r => r?.BOARD_CODE && r?.BOARD_NAME)
    .map(r => {
      const rawCode = String(r.BOARD_CODE).trim();
      const bk = rawCode.startsWith("BK") ? rawCode : /^\d{4}$/.test(rawCode) ? `BK${rawCode}` : rawCode;
      return {
        board_code: bk,
        board_name: String(r.BOARD_NAME).trim(),
        rank: parseEmFinite(r.BOARD_RANK) ?? 99,
        is_precise: String(r.IS_PRECISE || "") === "1",
      };
    });
}

async function fetchMainBoardRankInBoard(boardCode, targetCode, signal = null) {
  if (!boardCode || !String(boardCode).startsWith("BK")) return 99;
  const url = `https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=200&po=1&np=1&fltt=2&invt=2&fid=f3&fs=${encodeURIComponent(`b:${boardCode}`)}&fields=f12,f14,f2,f3,f6`;
  const payload = await fetchWithTimeout(url, { asJson: true, signal });
  const rawDiff = payload?.data?.diff;
  const diff = Array.isArray(rawDiff) ? rawDiff : rawDiff && typeof rawDiff === "object" ? Object.values(rawDiff) : null;
  if (!diff) throw new Error("板块成分股接口返回异常");
  const mb = diff
    .filter(it => {
      const px = parseEmFinite(it?.f2);
      return isMainBoardStock(String(it?.f12 || "")) && !isStName(String(it?.f14 || "")) && px !== null && px > 0;
    })
    .map(it => ({
      code: String(it.f12),
      pct: parseEmFinite(it.f3) ?? -999,
      amt: parseEmFinite(it.f6) ?? 0,
    }))
    .sort((a, b) => b.pct - a.pct || b.amt - a.amt);
  const idx = mb.findIndex(it => it.code === targetCode);
  return idx >= 0 ? idx + 1 : 99;
}

/**
 * Fetch all live data for one stock in parallel, strictly matching live model inputs and fail-closed semantics.
 */
export async function fetchStockDiagnosisData(rawCode, { latestCard = null, targetDate = "", signal = null } = {}) {
  const code = normalizeStockCodeInput(rawCode);
  if (!code) throw new Error("请输入 6 位股票或 ETF 代码（如 600584、510300、159915）");

  const isEtf = isEtfCode(code);
  const bjDateStr = getBeijingNowInfo().dateStr;
  const hintDate = String(targetDate || latestCard?.target_trade_date || "");
  const asOfDate = !hintDate || bjDateStr > hintDate ? bjDateStr : hintDate;
  const dataStatus = {
    quote: { ok: false, source: "", error: "" },
    kline: { ok: false, source: "", error: "" },
    riskAnn: { ok: false, source: "eastmoney", error: "" },
    riskUnlock: { ok: false, source: "eastmoney", error: "" },
    riskPreloss: { ok: false, source: "eastmoney", error: "" },
    lhb: { ok: false, source: "eastmoney", error: "" },
    board: { ok: false, source: "", error: "" },
  };

  // 1. Parallel fetch core quote & kline (plus stock-only risk/LHB/F10 when diagnosing individual stocks)
  const quoteTask = fetchEmStockQuote(code, signal)
    .catch(() => fetchEmStockQuote(code, signal))
    .catch(() => fetchTxStockQuote(code, signal));
  const klineTask = fetchEmDailyKline(code, 90, signal)
    .catch(() => fetchEmDailyKline(code, 90, signal))
    .catch(() => fetchTxDailyKline(code, 90, signal));

  if (isEtf) {
    const [qRes, kRes] = await Promise.allSettled([quoteTask, klineTask]);
    if (qRes.status !== "fulfilled") {
      throw new Error(qRes.reason?.message || "ETF 实时行情拉取失败，请检查网络或代码");
    }
    const quote = qRes.value;
    dataStatus.quote = { ok: true, source: quote.source, error: "" };
    let bars = [];
    if (kRes.status === "fulfilled") {
      bars = kRes.value.bars;
      dataStatus.kline = { ok: true, source: kRes.value.source, error: "" };
    } else {
      dataStatus.kline = { ok: false, source: "", error: kRes.reason?.message || "日K线拉取失败" };
    }
    dataStatus.riskAnn = { ok: true, source: "etf_na", error: "" };
    dataStatus.riskUnlock = { ok: true, source: "etf_na", error: "" };
    dataStatus.riskPreloss = { ok: true, source: "etf_na", error: "" };
    dataStatus.lhb = { ok: true, source: "etf_na", error: "" };
    dataStatus.board = { ok: true, source: "etf_na", error: "" };

    return {
      ...quote,
      bars,
      board: {
        board_code: "",
        board_name: getEtfCategoryLabel(code, quote.name),
        stage: "ETF专属口径",
        in_live_pool: true,
        main_rank: 99,
      },
      lhb: null,
      risk: {
        passed: true,
        reasons: [],
        announcements_hit: [],
        unlock_hits: [],
        preloss_hit: null,
      },
      dataStatus,
    };
  }

  const [qRes, kRes, annRes, unlockRes, prelossRes, lhbRes, f10Res] = await Promise.allSettled([
    quoteTask,
    klineTask,
    fetchStockAnnouncements(code, asOfDate, signal),
    fetchStockUnlockRisk(code, asOfDate, signal),
    fetchStockPrelossRisk(code, asOfDate, signal),
    fetchStockLhbRecent(code, asOfDate, signal),
    fetchStockBoardsF10(code, signal),
  ]);

  if (qRes.status !== "fulfilled") {
    throw new Error(qRes.reason?.message || "实时行情拉取失败，请检查网络或股票代码");
  }
  const quote = qRes.value;
  dataStatus.quote = { ok: true, source: quote.source, error: "" };

  let bars = [];
  if (kRes.status === "fulfilled") {
    bars = kRes.value.bars;
    dataStatus.kline = { ok: true, source: kRes.value.source, error: "" };
  } else {
    dataStatus.kline = { ok: false, source: "", error: kRes.reason?.message || "日K线拉取失败" };
  }

  // 2. Assemble 3-in-1 risk result
  const riskReasons = [];
  let annHits = [];
  if (annRes.status === "fulfilled") {
    annHits = annRes.value;
    dataStatus.riskAnn = { ok: true, source: "eastmoney", error: "" };
    if (annHits.length > 0) {
      riskReasons.push(`近30天公告触及「${annHits[0].keyword}」(${annHits[0].notice_date})`);
    }
  } else {
    dataStatus.riskAnn = { ok: false, source: "eastmoney", error: annRes.reason?.message || "公告拉取失败" };
  }

  let unlockHits = [];
  if (unlockRes.status === "fulfilled") {
    unlockHits = unlockRes.value;
    dataStatus.riskUnlock = { ok: true, source: "eastmoney", error: "" };
    if (unlockHits.length > 0) {
      riskReasons.push(`未来30天有大额解禁(${unlockHits[0].free_date} 占流通${unlockHits[0].free_ratio_pct}%)`);
    }
  } else {
    dataStatus.riskUnlock = { ok: false, source: "eastmoney", error: unlockRes.reason?.message || "解禁拉取失败" };
  }

  let prelossHit = null;
  if (prelossRes.status === "fulfilled") {
    prelossHit = prelossRes.value;
    dataStatus.riskPreloss = { ok: true, source: "eastmoney", error: "" };
    if (prelossHit) {
      riskReasons.push(`最新业绩预告为「${prelossHit.predict_type}」(${prelossHit.report_date})`);
    }
  } else {
    dataStatus.riskPreloss = { ok: false, source: "eastmoney", error: prelossRes.reason?.message || "业绩预告拉取失败" };
  }

  let lhb = null;
  if (lhbRes.status === "fulfilled") {
    lhb = lhbRes.value;
    dataStatus.lhb = { ok: true, source: "eastmoney", error: "" };
  } else {
    dataStatus.lhb = { ok: false, source: "eastmoney", error: lhbRes.reason?.message || "龙虎榜拉取失败" };
  }

  // 3. Resolve board stage & intra-board Main-Board rank against live cloud pool first
  let board = {
    board_code: "",
    board_name: quote.industry_name || "未识别行业",
    stage: "非当前主线前排",
    in_live_pool: false,
    main_rank: 99,
  };

  const liveCand = (latestCard?.candidates || []).find(c => String(c.code) === code);
  if (liveCand) {
    board = {
      board_code: String(liveCand.board_code || ""),
      board_name: String(liveCand.board_name || quote.industry_name || ""),
      stage: String(liveCand.board_stage || "震荡/观察"),
      in_live_pool: true,
      main_rank: Number(liveCand.board_main_rank || 99),
    };
    dataStatus.board = { ok: true, source: "live_pool", error: "" };
  } else {
    const f10Failed = f10Res.status !== "fulfilled";
    const f10Boards = f10Res.status === "fulfilled" ? f10Res.value : [];
    const drilled = Array.isArray(latestCard?.drilled_boards) ? latestCard.drilled_boards : [];
    const retreats = Array.isArray(latestCard?.retreat_boards) ? latestCard.retreat_boards : [];
    const matchedLive = drilled.find(
      db =>
        f10Boards.some(fb => fb.board_code === db.board_code || fb.board_name === db.board_name) ||
        (quote.industry_name && db.board_name === quote.industry_name)
    );
    const matchedRetreat = !matchedLive
      ? retreats.find(
          rb =>
            f10Boards.some(fb => fb.board_code === rb.board_code || fb.board_name === rb.board_name) ||
            (quote.industry_name && rb.board_name === quote.industry_name)
        )
      : null;

    if (matchedLive) {
      let rank = 99;
      let rankErr = "";
      try {
        rank = await fetchMainBoardRankInBoard(matchedLive.board_code, code, signal);
      } catch (err) {
        rankErr = err?.message || "板内排名接口异常";
      }
      board = {
        board_code: String(matchedLive.board_code || ""),
        board_name: String(matchedLive.board_name || ""),
        stage: String(matchedLive.stage || "震荡/观察"),
        in_live_pool: true,
        main_rank: rank,
      };
      dataStatus.board = { ok: !rankErr, source: "live_drilled_board", error: rankErr };
    } else if (matchedRetreat) {
      board = {
        board_code: String(matchedRetreat.board_code || ""),
        board_name: String(matchedRetreat.board_name || ""),
        stage: "退潮",
        in_live_pool: true,
        main_rank: 99,
      };
      dataStatus.board = { ok: true, source: "live_retreat_board", error: "" };
    } else {
      // Non-leading sector stock: skip meta/index boards, prefer industry or IS_PRECISE thematic board
      const validF10 = f10Boards.filter(fb => fb.board_code.startsWith("BK") && !isMetaBoardName(fb.board_name));
      const indBoard =
        validF10.find(fb => quote.industry_name && fb.board_name === quote.industry_name) ||
        validF10.find(fb => fb.is_precise) ||
        validF10[0] ||
        f10Boards.find(fb => fb.board_code.startsWith("BK")) ||
        null;
      let rankErr = f10Failed ? (f10Res.reason?.message || "F10板块映射失败") : "";
      if (indBoard) {
        let rank = 99;
        try {
          rank = await fetchMainBoardRankInBoard(indBoard.board_code, code, signal);
        } catch (err) {
          rankErr = err?.message || "行业成分股排名失败";
        }
        board = {
          board_code: indBoard.board_code,
          board_name: quote.industry_name || indBoard.board_name,
          stage: "非当前主线前排",
          in_live_pool: false,
          main_rank: rank,
        };
      }
      dataStatus.board = { ok: !rankErr, source: "industry_fallback", error: rankErr };
    }
  }

  return {
    ...quote,
    bars,
    board,
    lhb,
    risk: {
      passed: riskReasons.length === 0,
      reasons: riskReasons,
      announcements_hit: annHits,
      unlock_hits: unlockHits,
      preloss_hit: prelossHit,
    },
    dataStatus,
  };
}
