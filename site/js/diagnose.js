/**
 * Browser-direct public A-share data fetcher for the "诊股" tab (zero server, zero VPN, fail-closed).
 * Uses Eastmoney CORS HTTPS endpoints with Tencent quote/K-line fallbacks, matching src/ashare/sources/*.py.
 */

import {
  PRELOSS_PREDICT_TYPES,
  isMainBoardStock,
  isStName,
  matchAnnouncementRisk,
  roundHalfUp,
} from "./engine.js";

const REQUEST_TIMEOUT_MS = 7500;
const DATACENTER_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get";

export function normalizeStockCodeInput(raw) {
  const s = String(raw || "").trim().toUpperCase().replace(/^(SH|SZ|BJ|\.)+/, "");
  const m = s.match(/(\d{6})/);
  return m ? m[1] : "";
}

export function stockToEmSecid(code) {
  const c = String(code || "").trim().slice(-6);
  const market = c.startsWith("6") || c.startsWith("5") || c.startsWith("9") ? 1 : 0;
  return `${market}.${c}`;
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

async function fetchWithTimeout(url, { asJson = true, encoding = "utf-8", timeoutMs = REQUEST_TIMEOUT_MS } = {}) {
  const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
  const timer = ctrl ? setTimeout(() => ctrl.abort(), timeoutMs) : null;
  try {
    const res = await fetch(url, { signal: ctrl?.signal, cache: "no-store" });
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
  }
}

function scaleEmPrice(val, decimals = 2) {
  const n = Number(val);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return roundHalfUp(n / Math.pow(10, decimals), decimals);
}

function formatListDateInt(raw) {
  const s = String(raw || "").trim();
  if (/^\d{8}$/.test(s)) return `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}`;
  return "";
}

async function fetchEmStockQuote(code) {
  const secid = stockToEmSecid(code);
  const url = `https://push2.eastmoney.com/api/qt/stock/get?secid=${encodeURIComponent(secid)}&fields=f43,f44,f45,f46,f47,f48,f57,f58,f59,f60,f86,f127,f128,f137,f168,f170,f189,f292`;
  const payload = await fetchWithTimeout(url, { asJson: true });
  const d = payload?.data;
  if (!d || typeof d !== "object" || !d.f57) {
    throw new Error("未查询到该股票行情，请核对 6 位代码");
  }
  const dec = Number.isInteger(Number(d.f59)) && Number(d.f59) >= 0 && Number(d.f59) <= 4 ? Number(d.f59) : 2;
  const price = scaleEmPrice(d.f43, dec);
  const high = scaleEmPrice(d.f44, dec);
  const low = scaleEmPrice(d.f45, dec);
  const open = scaleEmPrice(d.f46, dec);
  const prevClose = scaleEmPrice(d.f60, dec);
  const volLots = Number(d.f47) > 0 ? Number(d.f47) : 0;
  const amountYuan = Number(d.f48) > 0 ? Number(d.f48) : 0;
  const trRaw = Number(d.f168);
  const turnoverRatePct = Number.isFinite(trRaw) && trRaw >= 0 ? roundHalfUp(trRaw / 100, 2) : 0;
  const pctRaw = Number(d.f170);
  const pctChg =
    Number.isFinite(pctRaw) && Math.abs(pctRaw) < 10000
      ? roundHalfUp(pctRaw / 100, 2)
      : prevClose > 0 && price > 0
      ? roundHalfUp(((price - prevClose) / prevClose) * 100, 2)
      : 0;
  const flowRaw = Number(d.f137);
  const mainNetInflowYuan = Number.isFinite(flowRaw) && String(d.f137) !== "-" ? flowRaw : null;

  let quoteTimeBj = "";
  const unixTs = Number(d.f86);
  if (Number.isFinite(unixTs) && unixTs > 1e9) {
    quoteTimeBj = getBeijingNowInfo(new Date(unixTs * 1000)).dateTimeStr;
  } else {
    quoteTimeBj = getBeijingNowInfo().dateTimeStr;
  }

  const tradeStatus = Number(d.f292);
  const suspended = price <= 0 || volLots <= 0 || tradeStatus === 11;
  const hhmm = quoteTimeBj.slice(11, 16);
  const isClosed = hhmm >= "15:00" || hhmm < "09:25";

  return {
    code: String(d.f57).slice(-6),
    name: String(d.f58 || code).trim(),
    price,
    prev_close: prevClose,
    open,
    high,
    low,
    pct_chg: pctChg,
    volume_lots: volLots,
    amount_yuan: amountYuan,
    turnover_rate_pct: turnoverRatePct,
    main_net_inflow_yuan: mainNetInflowYuan,
    industry_name: String(d.f127 || "").trim(),
    list_date: formatListDateInt(d.f189),
    suspended,
    quote_time_bj: quoteTimeBj,
    is_closed: isClosed,
    source: "eastmoney",
  };
}

async function fetchTxStockQuote(code) {
  const txCode = stockToTxCode(code);
  const raw = await fetchWithTimeout(`https://qt.gtimg.cn/q=${encodeURIComponent(txCode)}`, {
    asJson: false,
    encoding: "gbk",
  });
  const m = String(raw || "").match(/"([^"]+)"/);
  if (!m) throw new Error("腾讯行情返回为空");
  const parts = m[1].split("~");
  if (parts.length < 40 || !parts[1]) throw new Error("未查询到该股票代码");
  const price = roundHalfUp(Number(parts[3] || 0), 2);
  const prevClose = roundHalfUp(Number(parts[4] || 0), 2);
  const open = roundHalfUp(Number(parts[5] || 0), 2);
  const volLots = Number(parts[6] || 0);
  const tsRaw = String(parts[30] || "").trim();
  let quoteTimeBj = getBeijingNowInfo().dateTimeStr;
  if (/^\d{14}$/.test(tsRaw)) {
    quoteTimeBj = `${tsRaw.slice(0, 4)}-${tsRaw.slice(4, 6)}-${tsRaw.slice(6, 8)} ${tsRaw.slice(8, 10)}:${tsRaw.slice(10, 12)}:${tsRaw.slice(12, 14)}`;
  }
  const pctChg = roundHalfUp(Number(parts[32] || 0), 2);
  const high = roundHalfUp(Number(parts[33] || price), 2);
  const low = roundHalfUp(Number(parts[34] || price), 2);
  const amountYuan = Number(parts[37] || 0) * 10000;
  const turnoverRatePct = roundHalfUp(Number(parts[38] || 0), 2);
  const hhmm = quoteTimeBj.slice(11, 16);
  const isClosed = hhmm >= "15:00" || hhmm < "09:25";

  return {
    code: String(parts[2] || code).slice(-6),
    name: String(parts[1] || code).trim(),
    price,
    prev_close: prevClose,
    open,
    high,
    low,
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

async function fetchEmDailyKline(code, limit = 90) {
  const secid = stockToEmSecid(code);
  const url = `https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=${encodeURIComponent(secid)}&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57,f61&klt=101&fqt=1&end=20500101&lmt=${limit}`;
  const payload = await fetchWithTimeout(url, { asJson: true });
  const klines = payload?.data?.klines;
  if (!Array.isArray(klines) || klines.length === 0) throw new Error("东财K线为空");
  return klines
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
}

async function fetchTxDailyKline(code, limit = 90) {
  const txCode = stockToTxCode(code);
  const url = `https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=${encodeURIComponent(`${txCode},day,,,${limit},qfq`)}`;
  const payload = await fetchWithTimeout(url, { asJson: true });
  const node = payload?.data?.[txCode];
  const rawList = node?.qfqday || node?.day || [];
  if (!Array.isArray(rawList) || rawList.length === 0) throw new Error("腾讯K线为空");
  return rawList
    .map(row => {
      if (!Array.isArray(row) || row.length < 6) return null;
      const open = Number(row[1]);
      const close = Number(row[2]);
      const high = Number(row[3]);
      const low = Number(row[4]);
      const volLots = Number(row[5]);
      // Tencent day kline omits exact turnover; estimate as avgPrice * shares when EM fails
      const avgPx = (open + close + high + low) / 4;
      return {
        date: String(row[0]).slice(0, 10),
        open,
        close,
        high,
        low,
        volume_lots: volLots,
        amount_yuan: roundHalfUp(avgPx * volLots * 100, 2),
      };
    })
    .filter(b => b && b.close > 0);
}

async function fetchStockAnnouncements(code, asOfDate) {
  const cutoff = shiftDateDays(asOfDate, -30);
  const url = `https://np-anotice-stock.eastmoney.com/api/security/ann?sr=-1&page_size=50&page_index=1&ann_type=A&client_source=web&stock_list=${encodeURIComponent(code)}&f_node=0&s_node=0`;
  const payload = await fetchWithTimeout(url, { asJson: true });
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

async function fetchStockUnlockRisk(code, asOfDate) {
  const endDate = shiftDateDays(asOfDate, 30);
  const filter = `(SECURITY_CODE="${code}")(FREE_DATE>='${asOfDate}')(FREE_DATE<='${endDate}')`;
  const url = `${DATACENTER_URL}?reportName=RPT_LIFT_STAGE&columns=SECURITY_CODE,FREE_DATE,FREE_RATIO&pageNumber=1&pageSize=20&sortColumns=FREE_DATE&sortTypes=1&filter=${encodeURIComponent(filter)}`;
  const payload = await fetchWithTimeout(url, { asJson: true });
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

async function fetchStockPrelossRisk(code, asOfDate) {
  const cutoff = shiftDateDays(asOfDate, -180);
  const filter = `(SECURITY_CODE="${code}")(NOTICE_DATE>='${cutoff}')`;
  const url = `${DATACENTER_URL}?reportName=RPT_PUBLIC_OP_NEWPREDICT&columns=SECURITY_CODE,REPORT_DATE,NOTICE_DATE,PREDICT_TYPE&pageNumber=1&pageSize=20&sortColumns=NOTICE_DATE&sortTypes=-1&filter=${encodeURIComponent(filter)}`;
  const payload = await fetchWithTimeout(url, { asJson: true });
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

async function fetchStockLhbRecent(code, asOfDate) {
  const cutoff = shiftDateDays(asOfDate, -10);
  const filter = `(SECURITY_CODE="${code}")(TRADE_DATE>='${cutoff}')(TRADE_DATE<='${asOfDate}')`;
  const url = `${DATACENTER_URL}?reportName=RPT_DAILYBILLBOARD_DETAILSNEW&columns=TRADE_DATE,SECURITY_CODE,BILLBOARD_NET_AMT,EXPLANATION&pageNumber=1&pageSize=20&sortColumns=TRADE_DATE&sortTypes=-1&filter=${encodeURIComponent(filter)}`;
  const payload = await fetchWithTimeout(url, { asJson: true });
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
  let latestDate = dates[dates.length - 1];
  for (const d of dates) sumYuan += byDate.get(d).net_amt;
  return {
    days_on_list: dates.length,
    net_buy_yi: roundHalfUp(sumYuan / 1e8, 4),
    latest_date: latestDate,
    latest_reason: byDate.get(latestDate)?.reason || "",
  };
}

async function fetchStockBoardsF10(code) {
  const filter = `(SECURITY_CODE="${code}")`;
  const url = `${DATACENTER_URL}?reportName=RPT_F10_CORETHEME_BOARDTYPE&columns=SECURITY_CODE,BOARD_CODE,BOARD_NAME,BOARD_RANK,IS_PRECISE&pageNumber=1&pageSize=50&filter=${encodeURIComponent(filter)}`;
  const payload = await fetchWithTimeout(url, { asJson: true });
  const rows = payload?.result?.data || [];
  return rows
    .filter(r => r?.BOARD_CODE && r?.BOARD_NAME)
    .map(r => {
      const rawCode = String(r.BOARD_CODE).trim();
      const bk = rawCode.startsWith("BK") ? rawCode : /^\d{4}$/.test(rawCode) ? `BK${rawCode}` : rawCode;
      return {
        board_code: bk,
        board_name: String(r.BOARD_NAME).trim(),
        rank: Number(r.BOARD_RANK || 99),
      };
    });
}

async function fetchMainBoardRankInBoard(boardCode, targetCode) {
  if (!boardCode || !String(boardCode).startsWith("BK")) return 99;
  const url = `https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=100&po=1&np=1&fltt=2&invt=2&fid=f3&fs=${encodeURIComponent(`b:${boardCode}`)}&fields=f12,f14,f2,f3,f6`;
  const payload = await fetchWithTimeout(url, { asJson: true });
  const diff = payload?.data?.diff;
  if (!Array.isArray(diff)) return 99;
  const mb = diff
    .filter(it => isMainBoardStock(String(it?.f12 || "")) && !isStName(String(it?.f14 || "")) && Number(it?.f2 || 0) > 0)
    .sort((a, b) => Number(b.f3 || 0) - Number(a.f3 || 0) || Number(b.f6 || 0) - Number(a.f6 || 0));
  const idx = mb.findIndex(it => String(it.f12) === targetCode);
  return idx >= 0 ? idx + 1 : 99;
}

/**
 * Fetch all live data for one stock in parallel, strictly matching live model inputs and fail-closed semantics.
 */
export async function fetchStockDiagnosisData(rawCode, { latestCard = null, targetDate = "" } = {}) {
  const code = normalizeStockCodeInput(rawCode);
  if (!code) throw new Error("请输入 6 位 A 股股票代码（如 600584、000001）");

  const asOfDate = targetDate || latestCard?.target_trade_date || getBeijingNowInfo().dateStr;
  const dataStatus = {
    quote: { ok: false, source: "", error: "" },
    kline: { ok: false, source: "", error: "" },
    riskAnn: { ok: false, source: "eastmoney", error: "" },
    riskUnlock: { ok: false, source: "eastmoney", error: "" },
    riskPreloss: { ok: false, source: "eastmoney", error: "" },
    lhb: { ok: false, source: "eastmoney", error: "" },
    board: { ok: false, source: "", error: "" },
  };

  // 1. Parallel fetch core quote, kline, 3-in-1 risk, LHB, and F10 boards
  const quoteTask = fetchEmStockQuote(code).catch(() => fetchTxStockQuote(code));
  const klineTask = fetchEmDailyKline(code, 90).catch(() => fetchTxDailyKline(code, 90));
  const [qRes, kRes, annRes, unlockRes, prelossRes, lhbRes, f10Res] = await Promise.allSettled([
    quoteTask,
    klineTask,
    fetchStockAnnouncements(code, asOfDate),
    fetchStockUnlockRisk(code, asOfDate),
    fetchStockPrelossRisk(code, asOfDate),
    fetchStockLhbRecent(code, asOfDate),
    fetchStockBoardsF10(code),
  ]);

  if (qRes.status !== "fulfilled") {
    throw new Error(qRes.reason?.message || "实时行情拉取失败，请检查网络或股票代码");
  }
  const quote = qRes.value;
  dataStatus.quote = { ok: true, source: quote.source, error: "" };

  let bars = [];
  if (kRes.status === "fulfilled") {
    bars = kRes.value;
    dataStatus.kline = { ok: true, source: "eastmoney/tencent", error: "" };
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
      const rank = await fetchMainBoardRankInBoard(matchedLive.board_code, code).catch(() => 99);
      board = {
        board_code: String(matchedLive.board_code || ""),
        board_name: String(matchedLive.board_name || ""),
        stage: String(matchedLive.stage || "震荡/观察"),
        in_live_pool: true,
        main_rank: rank,
      };
      dataStatus.board = { ok: true, source: "live_drilled_board", error: "" };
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
      // Non-leading sector stock: compute real intra-industry Main-Board rank, transparently mark non-leading
      const indBoard =
        f10Boards.find(fb => quote.industry_name && fb.board_name === quote.industry_name && fb.board_code.startsWith("BK")) ||
        f10Boards.find(fb => fb.board_code.startsWith("BK")) ||
        null;
      if (indBoard) {
        const rank = await fetchMainBoardRankInBoard(indBoard.board_code, code).catch(() => 99);
        board = {
          board_code: indBoard.board_code,
          board_name: quote.industry_name || indBoard.board_name,
          stage: "非当前主线前排",
          in_live_pool: false,
          main_rank: rank,
        };
      }
      dataStatus.board = { ok: true, source: "industry_fallback", error: "" };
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
