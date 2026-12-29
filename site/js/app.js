import * as eng from "./engine.js";
import * as bt from "./backtest.js";
import * as st from "./storage.js";
import { renderNavComparisonSvg } from "./charts.js";
import { renderVerifySegmentedTabs, renderBacktestSubTab } from "./backtest_view.js";
import {
  renderSentimentDashboardHtml,
  renderCompactBoardsCardHtml,
  renderNewsCardHtml,
  renderAfterhoursSummaryHtml,
} from "./today_view.js";
import {
  fetchStockDiagnosisData,
  normalizeStockCodeInput,
  resolveStockQuery,
  searchStockIndex,
} from "./diagnose.js";
import { renderDiagnoseSuggestHtml, renderDiagnoseTabHtml } from "./diagnose_view.js";

const SLOT_SHORT_LABELS = {
  premarket: "08:30 盘前",
  auction: "09:26 竞价",
  midday: "11:35 午间",
  close_decision: "14:30 尾盘",
  afterhours: "20:30 总结",
  weekend: "周日要闻",
};

const state = {
  tab: "today",
  selectedSlot: "",
  editingCapital: false,
  settings: st.loadUserSettings(),
  account: st.loadLocalAccount(),
  manifest: null,
  latest: null,
  todayFeed: null,
  newsFeed: null,
  newsFilter: "all",
  expandedNewsIds: {},
  pendingRefreshKind: "slot",
  publicTrack: null,
  trackedQuotes: null,
  selectedHistoryDate: "",
  selectedHistoryDoc: null,
  hasUnreadUpdate: false,
  pendingRefreshBanner: false,
  refreshNotice: "",
  catchupNotice: "",
  guideDismissed: st.isGuideDismissed(),
  lastSeenUpdatedAt: st.getLastSeenUpdatedAt(),
  verifySubTab: "live",
  backtestIndex: null,
  backtestShards: {},
  backtestLoading: false,
  backtestError: "",
  backtestSyncNotice: "",
  backtestForm: null,
  backtestResult: null,
  backtestShowAllTrades: false,
  todayShowAllBoards: false,
  backtestTradeViewMode: "rounds",
  backtestAdvancedOpen: false,
  backtestInFlight: null,
  backtestRunSeq: 0,
  backtestLastElapsedMs: null,
  backtestJustCompleted: false,
  backtestDoneTimer: null,
  backtestCapitalCustomized: false,
  diagnoseCodeInput: "",
  diagnoseMode: getDefaultDiagnoseMode(),
  diagnoseLoading: false,
  diagnoseError: "",
  diagnoseRawData: null,
  diagnoseResult: null,
  diagnoseHistory: st.loadDiagnoseHistory(),
  diagnoseReqSeq: 0,
  diagnoseAbortCtrl: null,
  stocksIndex: null,
  stocksIndexMeta: { stockCount: 0, etfCount: 0 },
  stocksIndexPromise: null,
  stocksIndexFailedAt: 0,
  diagnoseSuggestMatches: [],
  diagnoseSuggestIdx: -1,
};

function waitNextPaint() {
  return new Promise(resolve => {
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => requestAnimationFrame(resolve));
    } else {
      setTimeout(resolve, 16);
    }
  });
}

function getBeijingNowParts(now = new Date()) {
  const bj = new Date(now.getTime() + 8 * 3600 * 1000);
  return {
    dayOfWeek: bj.getUTCDay(), // 0=Sun, 6=Sat
    hhmm: bj.getUTCHours() * 100 + bj.getUTCMinutes(),
  };
}

function getDefaultDiagnoseMode(now = new Date()) {
  const { dayOfWeek, hhmm } = getBeijingNowParts(now);
  if (dayOfWeek >= 1 && dayOfWeek <= 5 && hhmm >= 930 && hhmm <= 1330) {
    return "midday";
  }
  return "close";
}

function getNextScheduledSlotText(now = new Date()) {
  const { dayOfWeek, hhmm } = getBeijingNowParts(now);
  if (dayOfWeek === 6) {
    if (hhmm < 900) return "09:00 快讯";
    if (hhmm < 1300) return "13:00 快讯";
    if (hhmm < 1700) return "17:00 快讯";
    if (hhmm < 2100) return "21:00 快讯";
    return "周日 09:00 快讯";
  }
  if (dayOfWeek === 0) {
    if (hhmm < 900) return "09:00 快讯";
    if (hhmm < 1300) return "13:00 快讯";
    if (hhmm < 1700) return "17:00 快讯";
    if (hhmm < 2000) return "今晚 20:00";
    if (hhmm < 2100) return "21:00 快讯";
    return "周一 08:30";
  }
  if (hhmm < 830) return "08:30 盘前";
  if (hhmm < 926) return "09:26 竞价";
  if (hhmm < 1015) return "10:15 快讯";
  if (hhmm < 1135) return "11:35 午间";
  if (hhmm < 1330) return "13:30 快讯";
  if (hhmm < 1430) return "14:30 尾盘";
  if (hhmm < 2030) return "20:30 收盘";
  return dayOfWeek === 5 ? "周六 09:00 快讯" : "次日 08:30";
}

function formatRelativeAge(updatedAtBj, now = new Date()) {
  const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?/.exec(String(updatedAtBj || ""));
  if (!m) return "";
  const tsMs = Date.UTC(
    Number(m[1]),
    Number(m[2]) - 1,
    Number(m[3]),
    Number(m[4]) - 8,
    Number(m[5]),
    Number(m[6] || 0)
  );
  const diffMin = Math.floor((now.getTime() - tsMs) / 60000);
  if (diffMin < 1) return "刚刚";
  if (diffMin < 60) return `${diffMin}分钟前`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}小时前`;
  return `${Math.floor(diffHr / 24)}天前`;
}

function getLatestManifestTs(manifest) {
  const slotTs = String(manifest?.updated_at_bj || "");
  const newsTs = String(manifest?.news_updated_at_bj || "");
  return newsTs > slotTs ? newsTs : slotTs;
}

function updateTopbarMetaText() {
  const metaEl = document.getElementById("topbar-meta");
  if (!metaEl || !state.manifest) return;
  const slotTs = String(state.manifest.updated_at_bj || "");
  const newsTs = String(state.manifest.news_updated_at_bj || "");
  const newsNewer = Boolean(newsTs && newsTs > slotTs);
  const rawTs = newsNewer ? newsTs : slotTs;
  const shortTs = rawTs ? rawTs.slice(5, 16) : "--";
  const age = formatRelativeAge(rawTs);
  if (state.manifest.latest_status === "error") {
    const slotAge = formatRelativeAge(slotTs);
    metaEl.textContent = `数据异常 · ${slotTs.slice(5, 16) || "--"}${slotAge ? `(${slotAge})` : ""}`;
    return;
  }
  const label = newsNewer
    ? (state.manifest.news_status === "error" ? "快讯异常" : "快讯更新")
    : "节点更新";
  metaEl.textContent = `${label} ${shortTs}${age ? `(${age})` : ""} · 下次 ${getNextScheduledSlotText()}`;
}

function esc(raw) {
  return String(raw ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function toFiniteNum(v) {
  if (v === null || v === undefined || String(v).trim() === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function fmtPct(v) {
  const raw = toFiniteNum(v);
  if (raw === null) return "--";
  const n = Math.abs(raw) < 0.005 ? 0 : raw;
  return `${n > 0 ? "+" : ""}${n.toFixed(2)}%`;
}

function pctClass(v) {
  const n = toFiniteNum(v);
  if (n === null || n === 0) return "";
  return n > 0 ? "up" : "down";
}

function fmtYuan(v) {
  const n = toFiniteNum(v);
  if (n === null) return "--";
  return `¥${n.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function fmtSignedYuan(v) {
  const raw = toFiniteNum(v);
  if (raw === null) return "--";
  const n = Math.abs(raw) < 0.005 ? 0 : raw;
  const sign = n > 0 ? "+" : n < 0 ? "-" : "";
  return `${sign}${Math.abs(n).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}元`;
}

function applyTheme() {
  document.documentElement.dataset.theme = state.settings.theme === "dark" ? "dark" : "light";
  const btn = document.getElementById("btn-theme");
  if (btn) btn.textContent = state.settings.theme === "dark" ? "亮色" : "暗色";
}

async function fetchJson(relPath) {
  const sep = relPath.includes("?") ? "&" : "?";
  const res = await fetch(`${relPath}${sep}_t=${Date.now()}`, { cache: "no-store" });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function fetchBacktestIndex() {
  const res = await fetch("./data/backtest/index.json");
  if (!res.ok) throw new Error(`历史索引加载失败 (HTTP ${res.status})`);
  return res.json();
}

async function sha256HexUtf8(text) {
  if (typeof crypto === "undefined" || !crypto.subtle) return "";
  const buf = new TextEncoder().encode(text);
  const digest = await crypto.subtle.digest("SHA-256", buf);
  return Array.from(new Uint8Array(digest))
    .map(b => b.toString(16).padStart(2, "0"))
    .join("");
}

async function fetchBacktestShard(file, version, { expectedBuildId = "", expectedSha256 = "" } = {}) {
  const isImmutablePath = String(file || "").startsWith("v/");
  const qs = !isImmutablePath && version ? `?v=${encodeURIComponent(version)}` : "";
  const res = await fetch(`./data/backtest/${file}${qs}`);
  if (!res.ok) throw new Error(`月度分片 ${file} 加载失败 (HTTP ${res.status})`);
  const rawText = await res.text();
  if (expectedSha256) {
    const actualSha = await sha256HexUtf8(rawText);
    if (actualSha && actualSha !== expectedSha256) {
      throw new Error(`SHARD_CHECKSUM_MISMATCH: 分片 ${file} 校验摘要不匹配，已拦截混读`);
    }
  }
  const sh = JSON.parse(rawText);
  if (expectedBuildId && String(sh.build_id || "") !== String(expectedBuildId)) {
    throw new Error(`SHARD_VERSION_MISMATCH: 分片 ${file} build_id 不一致，请刷新页面重试`);
  }
  return sh;
}

function pruneEvictedBacktestCache(index) {
  if (typeof caches === "undefined" || !index || !Array.isArray(index.months)) return;
  const activeFiles = new Set(index.months.map(m => String(m.file || "")));
  caches
    .open("ashare-backtest-pack-v3")
    .then(cache =>
      cache.keys().then(keys =>
        Promise.all(
          keys
            .filter(req => {
              const pathname = new URL(req.url).pathname;
              const m = /\/data\/backtest\/((?:v\/[^/]+\/)?\d{4}-\d{2}\.json)$/.exec(pathname);
              return m && !activeFiles.has(m[1]);
            })
            .map(req => cache.delete(req))
        )
      )
    )
    .catch(() => {});
}

function syncBacktestFormFromAccountSettings({ overwriteCapital = true } = {}) {
  const s = state.settings || {};
  const rawRate = Number(s.commissionRate ?? 0.0005);
  let rate = Number.isFinite(rawRate) && rawRate >= 0 ? rawRate : 0.0005;
  let notice = "";
  if (rate > 0.003) {
    rate = 0.003;
    notice = "当前账户佣金率超过万30上限，已自动按万30测算。";
  }
  const prev = state.backtestForm || {};
  const capVal =
    overwriteCapital && state.account && Number(state.account.initialCapital) > 0
      ? String(state.account.initialCapital)
      : String(prev.capital ?? "");
  state.backtestSyncNotice = notice;
  if (overwriteCapital) {
    state.backtestCapitalCustomized = false;
  }
  state.backtestForm = {
    capital: capVal,
    startDate: prev.startDate || "",
    endDate: prev.endDate || "",
    preset: prev.preset || "3m",
    benchmark: s.benchmark || "000001",
    commissionRate: String(rate),
    free5: Number(s.commissionMin ?? 5.0) <= 0,
    maxPositions: Number(s.maxPositions) === 1 ? 1 : 2,
    entryMode: prev.entryMode === "close_t" ? "close_t" : "open_t1",
    exitMode: prev.exitMode === "close_t" ? "close_t" : "open_t1",
    drawdownMode: prev.drawdownMode === "lock" ? "lock" : prev.drawdownMode === "off" ? "off" : "cooldown",
  };
}

function syncBacktestCapitalWithUserAccount({ force = false, autoRerunIfVisible = false } = {}) {
  const userCap =
    state.account && Number(state.account.initialCapital) > 0 ? String(state.account.initialCapital) : "";
  if (!state.backtestForm) return false;
  const curCap = String(state.backtestForm.capital || "").trim();
  const shouldSync = force || !state.backtestCapitalCustomized || !curCap;
  if (!shouldSync) return false;
  if (force) {
    state.backtestCapitalCustomized = false;
  }
  const changed = curCap !== userCap;
  state.backtestForm.capital = userCap;
  if (changed && autoRerunIfVisible && state.tab === "verify" && state.verifySubTab === "backtest" && state.backtestIndex) {
    if (userCap) {
      queueMicrotask(() => {
        runLocalBacktest({ resetShowAll: true, userTriggered: true });
      });
    } else {
      state.backtestResult = null;
    }
  }
  return changed;
}

function initBacktestFormIfNeeded(index) {
  if (!state.backtestForm) {
    syncBacktestFormFromAccountSettings({ overwriteCapital: true });
  } else if (!state.backtestCapitalCustomized) {
    syncBacktestCapitalWithUserAccount({ force: false, autoRerunIfVisible: false });
  }
  const f = state.backtestForm;
  if (index && (!f.startDate || !f.endDate)) {
    const resolved = bt.resolveBacktestDateRange(index, { preset: f.preset || "3m" });
    if (resolved.ok) {
      f.startDate = resolved.startDate;
      f.endDate = resolved.endDate;
    } else {
      const b = bt.getIndexDateBounds(index);
      f.startDate = b.minDate;
      f.endDate = b.maxDate;
    }
  }
}

async function ensureBacktestIndexLoaded({ autoRun = true, forceReloadIndex = false } = {}) {
  if (state.backtestInFlight) return state.backtestInFlight;
  const run = (async () => {
    state.backtestLoading = true;
    state.backtestError = "";
    if (state.tab === "verify" && state.verifySubTab === "backtest") renderAll();
    try {
      if (!state.backtestIndex || forceReloadIndex) {
        const idx = await fetchBacktestIndex();
        state.backtestIndex = idx;
        pruneEvictedBacktestCache(idx);
      }
      initBacktestFormIfNeeded(state.backtestIndex);
      if (autoRun && String(state.backtestForm?.capital || "").trim()) {
        await runLocalBacktest({ resetShowAll: true, skipLoadingToggle: true });
      }
    } catch (err) {
      state.backtestError = err?.message || "历史数据包加载失败";
    } finally {
      state.backtestLoading = false;
      state.backtestInFlight = null;
      if (state.tab === "verify" && state.verifySubTab === "backtest") renderAll();
    }
  })();
  state.backtestInFlight = run;
  return run;
}

async function runLocalBacktest({ resetShowAll = true, skipLoadingToggle = false, userTriggered = false } = {}) {
  if (!state.backtestIndex) {
    await ensureBacktestIndexLoaded({ autoRun: true });
    return;
  }
  if (state.backtestLoading && !skipLoadingToggle) {
    return;
  }
  const f = state.backtestForm || {};
  const capCheck = eng.validateCapitalInput(f.capital);
  if (!capCheck.ok) {
    state.backtestError = capCheck.error;
    state.backtestResult = null;
    if (state.tab === "verify" && state.verifySubTab === "backtest") renderAll();
    return;
  }
  const rangeRes = bt.resolveBacktestDateRange(state.backtestIndex, {
    startDate: f.startDate,
    endDate: f.endDate,
    preset: f.preset || "custom",
  });
  if (!rangeRes.ok) {
    state.backtestError = rangeRes.error;
    state.backtestResult = null;
    if (state.tab === "verify" && state.verifySubTab === "backtest") renderAll();
    return;
  }
  f.startDate = rangeRes.startDate;
  f.endDate = rangeRes.endDate;

  if (state.backtestDoneTimer) {
    clearTimeout(state.backtestDoneTimer);
    state.backtestDoneTimer = null;
  }
  state.backtestJustCompleted = false;

  if (!skipLoadingToggle) {
    state.backtestLoading = true;
    state.backtestError = "";
    if (state.tab === "verify" && state.verifySubTab === "backtest") {
      renderAll();
      await waitNextPaint();
    }
  }
  const startedAt = typeof performance !== "undefined" ? performance.now() : Date.now();
  let runSucceeded = false;
  try {
    const monthMetaByYm = new Map((state.backtestIndex.months || []).map(m => [String(m.ym), m]));
    const missingYms = rangeRes.requiredMonths.filter(ym => {
      const meta = monthMetaByYm.get(ym);
      const cached = state.backtestShards[ym];
      if (!cached) return true;
      if (meta && meta.build_id && String(cached.build_id || "") !== String(meta.build_id)) return true;
      return Boolean(meta && String(cached.version || "") !== String(meta.version || ""));
    });
    if (missingYms.length > 0) {
      const fetched = await Promise.all(
        missingYms.map(async ym => {
          const meta = monthMetaByYm.get(ym);
          const sh = await fetchBacktestShard(meta ? meta.file : `${ym}.json`, meta ? meta.version : "", {
            expectedBuildId: meta?.build_id || "",
            expectedSha256: meta?.sha256 || "",
          });
          return [ym, sh];
        })
      );
      for (const [ym, sh] of fetched) {
        state.backtestShards[ym] = sh;
      }
    }

    const neededShards = rangeRes.requiredMonths.map(ym => state.backtestShards[ym]);
    const mergedPack = bt.mergeBacktestShards(state.backtestIndex, neededShards);
    const benchNames = {};
    for (const [k, v] of Object.entries(state.manifest?.benchmarks_meta || {})) {
      benchNames[k] = v?.name || k;
    }
    const simRes = bt.runBacktestFromPack(mergedPack, {
      startDate: rangeRes.startDate,
      endDate: rangeRes.endDate,
      initialCapital: capCheck.value,
      benchmarkCode: f.benchmark || "000001",
      benchmarkNames: benchNames,
      entryMode: f.entryMode === "close_t" ? "close_t" : "open_t1",
      exitMode: f.exitMode === "close_t" ? "close_t" : "open_t1",
      drawdownMode: f.drawdownMode === "lock" ? "lock" : f.drawdownMode === "off" ? "off" : "cooldown",
      userSettings: {
        benchmark: f.benchmark || "000001",
        commissionRate: Number(f.commissionRate ?? 0.0005),
        commissionMin: f.free5 ? 0 : 5.0,
        maxPositions: Number(f.maxPositions) === 1 ? 1 : 2,
      },
    });
    const elapsedMs = Math.max(1, Math.round((typeof performance !== "undefined" ? performance.now() : Date.now()) - startedAt));
    if (userTriggered && !skipLoadingToggle && elapsedMs < 260) {
      await new Promise(resolve => setTimeout(resolve, 260 - elapsedMs));
    }
    if (!simRes.ok) {
      state.backtestError = simRes.error;
      state.backtestResult = null;
    } else {
      state.backtestError = "";
      state.backtestResult = simRes;
      state.backtestRunSeq += 1;
      state.backtestLastElapsedMs = elapsedMs;
      state.backtestJustCompleted = true;
      runSucceeded = true;
      if (resetShowAll) state.backtestShowAllTrades = false;
    }
  } catch (err) {
    state.backtestError = err?.message || "历史回测运行失败";
    state.backtestResult = null;
  } finally {
    if (!skipLoadingToggle) {
      state.backtestLoading = false;
      if (state.tab === "verify" && state.verifySubTab === "backtest") {
        renderAll();
        if (runSucceeded && userTriggered) {
          const cardEl = document.getElementById("bt-result-card");
          if (cardEl && typeof cardEl.getBoundingClientRect === "function") {
            const rect = cardEl.getBoundingClientRect();
            const vh = window.innerHeight || document.documentElement?.clientHeight || 800;
            if (rect.top > vh - 120) {
              cardEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
            }
          }
        }
      }
    }
    if (runSucceeded) {
      state.backtestDoneTimer = setTimeout(() => {
        state.backtestJustCompleted = false;
        state.backtestDoneTimer = null;
        const runBtn = document.getElementById("btn-bt-run");
        if (runBtn && !state.backtestLoading) {
          runBtn.classList.remove("is-done");
          runBtn.innerHTML = "<span>立即跑一次历史行情</span>";
        }
        document.getElementById("bt-result-card")?.classList.remove("is-fresh");
      }, 1800);
    }
  }
}

function getEffectiveFees() {
  return eng.buildEffectiveAccountCfg(state.settings).fees;
}

function getActiveCard() {
  const items = state.todayFeed?.items || [];
  if (state.selectedSlot) {
    const hit = items.find(it => it.slot === state.selectedSlot);
    if (hit) return hit;
  }
  return items[0] || state.latest || null;
}

async function runMultiDayCatchup() {
  state.catchupNotice = "";
  if (!state.account || !state.manifest) return;
  const lastSettled = String(state.account.lastSettledDate || "");
  let tradingCalendar = null;
  try {
    const calDoc = await fetchJson("./data/trading_calendar.json");
    if (Array.isArray(calDoc?.trading_days)) tradingCalendar = calDoc.trading_days;
    else if (Array.isArray(calDoc?.days)) tradingCalendar = calDoc.days;
    else if (Array.isArray(calDoc)) tradingCalendar = calDoc;
  } catch {
    tradingCalendar = null;
  }

  const expectedEnd = eng.resolveExpectedSettledEndDate(state.manifest, tradingCalendar);
  if (!expectedEnd) return;

  const availDates = [...(state.manifest.available_dates || [])].sort();
  const startFloor = lastSettled ? "" : String(state.account.createdDate || state.account.asOfDate || availDates[0] || "");
  const settledSet = new Set(state.manifest.settled_dates || []);
  const targetDates = tradingCalendar
    ? tradingCalendar
        .filter(d => (lastSettled ? d > lastSettled : !startFloor || d >= startFloor) && d <= expectedEnd)
        .sort()
    : (state.manifest.settled_dates || [])
        .filter(d => (lastSettled ? d > lastSettled : !startFloor || d >= startFloor) && d <= expectedEnd)
        .sort();
  if (targetDates.length === 0) return;

  const docs = [];
  for (const d of targetDates) {
    if (!settledSet.has(d)) break; // Stop immediately on missing intermediate trading day
    try {
      const doc = await fetchJson(`./data/history/${d}.json`);
      // Lazy-load per-code full-day 1-min OHLCV bars ONLY for held/pending stocks & check batch_id
      const eod = doc?.eod_settlement;
      if (eod && eod.quotes_by_code) {
        const neededCodes = new Set([
          ...(state.account.positions || []).map(p => p.code),
          ...(state.account.pendingOrders || []).filter(o => o.tradeDate <= d).map(o => o.code),
        ]);
        const minuteSet = new Set(Array.isArray(eod.minute_codes) ? eod.minute_codes.map(String) : []);
        for (const code of neededCodes) {
          const q = eod.quotes_by_code[code];
          if (!q || q.m1_bars || (!q.has_m1 && !minuteSet.has(code))) continue;
          try {
            const bq = eod.batch_id ? `?b=${encodeURIComponent(eod.batch_id)}` : "";
            const mDoc = await fetchJson(`./data/minute/${d}/${code}.json${bq}`);
            const mBatch = String(mDoc?.batch_id || "");
            if (eod.batch_id && mBatch !== String(eod.batch_id)) {
              doc.minute_batch_id = mBatch || "__MISSING_BATCH__";
              break;
            }
            if (Array.isArray(mDoc?.bars)) q.m1_bars = mDoc.bars;
          } catch {
            if (eod.batch_id) {
              doc.minute_batch_id = "__FETCH_FAILED__";
              break;
            }
          }
        }
      }
      docs.push(doc);
    } catch {
      break;
    }
  }

  const cfg = eng.buildEffectiveAccountCfg(state.settings);
  const res = eng.replayMissedEodDays(state.account, docs, {
    feesCfg: cfg.fees,
    maxPositions: cfg.max_positions,
    maxDrawdownPausePct: cfg.risk.max_drawdown_pause_pct,
    riskCfg: cfg.risk,
    tradingCalendar,
    latestTradeDate: expectedEnd,
    oldestArchiveDate: availDates[0] || "",
  });
  if (res.settledDates.length > 0) {
    state.account = res.account;
    st.saveLocalAccount(null, state.account);
    const lastD = res.settledDates[res.settledDates.length - 1];
    state.catchupNotice = `已自动完成 ${res.settledDates.length} 个交易日收盘模拟结算（最新至 ${lastD}）`;
  }
  if (res.blockedDate) {
    const whyMap = {
      MISSING_HISTORY_DAY: `交易日 ${res.blockedDate} 缺少收盘结算归档，已暂停推进（保持停在 ${state.account.lastSettledDate || "初始"}）待补齐后重试`,
      BATCH_MISMATCH: `交易日 ${res.blockedDate} 分钟行情与日终批次不一致，已暂停结算请刷新页面重试`,
      OUT_OF_ARCHIVE_WINDOW: `交易日 ${res.blockedDate} 已超出 60 日滚动归档窗口，请手动核对或重置模拟账本`,
    };
    state.catchupNotice = whyMap[res.blockedReason] || `结算暂停于 ${res.blockedDate}（${res.blockedReason}）`;
  }
}

async function loadAllData({ markSeen = false } = {}) {
  const [manifest, latest, todayFeed, publicTrack, trackedQuotes, newsFeed] = await Promise.all([
    fetchJson("./data/manifest.json"),
    fetchJson("./data/latest.json"),
    fetchJson("./data/today_feed.json"),
    fetchJson("./data/public_track.json"),
    fetchJson("./data/tracked_quotes.json"),
    fetchJson("./data/news_feed.json").catch(() => null),
  ]);

  const prevSeen = state.lastSeenUpdatedAt;
  state.manifest = manifest;
  state.latest = latest;
  state.todayFeed = todayFeed;
  state.newsFeed = newsFeed;
  state.publicTrack = publicTrack;
  state.trackedQuotes = trackedQuotes;
  state.backtestIndex = null;

  const latestTs = getLatestManifestTs(manifest);
  if (markSeen || !prevSeen) {
    state.hasUnreadUpdate = false;
    state.pendingRefreshBanner = false;
    state.lastSeenUpdatedAt = latestTs;
    st.setLastSeenUpdatedAt(null, latestTs);
  } else if (latestTs && latestTs !== prevSeen) {
    state.hasUnreadUpdate = true;
  }

  const items = todayFeed?.items || [];
  if (!state.selectedSlot || !items.some(it => it.slot === state.selectedSlot)) {
    state.selectedSlot = items[0]?.slot || latest?.slot || "";
  }

  await runMultiDayCatchup();

  if (!state.selectedHistoryDate && (manifest.available_dates || []).length > 0) {
    state.selectedHistoryDate = manifest.available_dates[0];
  }

  renderAll();
  if (state.tab === "verify" && state.verifySubTab === "backtest") {
    ensureBacktestIndexLoaded({ autoRun: true, forceReloadIndex: true });
  }
}

async function pollForUpdates() {
  if (document.visibilityState !== "visible" || !state.manifest) return;
  try {
    const fresh = await fetchJson("./data/manifest.json");
    const changedSlot = fresh.updated_at_bj && fresh.updated_at_bj !== state.manifest.updated_at_bj;
    const changedNews = fresh.news_updated_at_bj && fresh.news_updated_at_bj !== state.manifest.news_updated_at_bj;
    if (changedSlot || changedNews) {
      state.pendingRefreshKind = changedSlot ? "slot" : "news";
      state.pendingRefreshBanner = true;
      state.hasUnreadUpdate = true;
      renderTopBars();
    }
  } catch {
    // Ignore transient offline poll failures
  }
}

function openModal(html) {
  const backdrop = document.getElementById("modal-backdrop");
  const sheet = document.getElementById("modal-sheet");
  sheet.innerHTML = html;
  backdrop.classList.remove("hidden");
}

function closeModal() {
  document.getElementById("modal-backdrop").classList.add("hidden");
}

function renderTopBars() {
  updateTopbarMetaText();

  // Pinned Alert Banner ([异常] error card / personal >15% drawdown pause / calendar renewal)
  const alerts = [];
  if (state.manifest?.latest_status === "error" && state.manifest.active_alert) {
    const a = state.manifest.active_alert;
    alerts.push(
      `<div class="alert-banner">【异常】${esc(a.slot_label || a.slot)}（${esc(a.time_bj)}）数据获取失败：${esc(a.reason)}。本时段已中止正常推荐，绝不使用旧数据顶替。</div>`
    );
  }
  if (state.account?.buyPaused) {
    const coolDays = Number(state.account.pauseTradingDays || 0);
    alerts.push(
      `<div class="alert-banner">【个人账本15%熔断】${esc(state.account.pauseReason || "回撤超15%已暂停新买")}，已冷静 ${coolDays}/10 交易日（满10天且大盘回归进攻期自动重启，也可到“账本”页提前复盘解锁）。</div>`
    );
  }
  if (state.manifest?.calendar_renewal_warning) {
    alerts.push(`<div class="alert-banner warn">日历提醒：${esc(state.manifest.calendar_renewal_warning)}</div>`);
  }
  if (state.catchupNotice) {
    alerts.push(`<div class="alert-banner warn">${esc(state.catchupNotice)}</div>`);
  }
  document.getElementById("alert-area").innerHTML = alerts.join("");

  let toastHtml = "";
  if (state.pendingRefreshBanner) {
    const refreshMsg = state.pendingRefreshKind === "news" ? "发现最新量化快讯更新" : "发现新交易节点推送";
    toastHtml = `<div class="update-toast">
         <span>${refreshMsg}</span>
         <button class="btn btn-accent btn-sm" id="btn-apply-refresh" type="button">立即刷新</button>
       </div>`;
  } else if (state.refreshNotice) {
    toastHtml = `<div class="update-toast"><span>${esc(state.refreshNotice)}</span></div>`;
  }
  document.getElementById("update-toast-area").innerHTML = toastHtml;

  // Sticky Capital Bar
  const capBar = document.getElementById("capital-bar");
  if (!state.account || state.editingCapital) {
    const preVal = state.account ? state.account.initialCapital : "";
    capBar.innerHTML = `
      <form class="capital-form" id="capital-form" novalidate>
        <span style="font-weight:700;white-space:nowrap;">我的本金</span>
        <input id="capital-input" type="number" inputmode="decimal" step="any" placeholder="输入自定义本金(元)" value="${esc(preVal)}" />
        <button class="btn btn-primary btn-sm" type="submit">确认重算</button>
        ${state.account ? `<button class="btn btn-ghost btn-sm" id="btn-cancel-cap" type="button">取消</button>` : ""}
      </form>`;
  } else {
    const activeCard = getActiveCard();
    const evalRes = eng.evaluateUserSignals({
      slot: activeCard?.slot || "premarket",
      latestData: activeCard || {},
      trackedQuotes: state.trackedQuotes,
      localAccount: state.account,
      userSettings: state.settings,
    });
    const navCls = evalRes.liveUnitNav >= 1 ? "up" : "down";
    capBar.innerHTML = `
      <div class="capital-summary">
        <div class="num">
          权益 <strong>${fmtYuan(evalRes.liveEquity)}</strong>
          <span class="muted">｜</span>可用 ${fmtYuan(state.account.cash)}
          <span class="muted">｜</span>净值 <strong class="${navCls}">${evalRes.liveUnitNav.toFixed(3)}</strong>
        </div>
        <button class="btn btn-ghost btn-sm" id="btn-edit-cap" type="button">改本金</button>
      </div>`;
  }

  // Slot switcher pills (only visible on Today tab when >=2 slots exist)
  const pillsEl = document.getElementById("slot-pills");
  const items = state.todayFeed?.items || [];
  if (state.tab !== "today" || items.length <= 1) {
    pillsEl.innerHTML = "";
    pillsEl.classList.add("hidden");
  } else {
    pillsEl.classList.remove("hidden");
    pillsEl.innerHTML = items
      .map((it, idx) => {
        const isActive = it.slot === state.selectedSlot;
        const isErr = it.status === "error";
        const showDot = idx === 0 && state.hasUnreadUpdate;
        return `<button class="pill ${isActive ? "active" : ""} ${isErr ? "error-pill" : ""}" data-slot="${esc(it.slot)}" type="button">
          ${showDot ? '<span class="unread-dot"></span>' : ""}${esc(SLOT_SHORT_LABELS[it.slot] || it.slot)}${isErr ? " 异常" : ""}
        </button>`;
      })
      .join("");
  }
}

function formatRegimeBadge(marketRegime) {
  if (!marketRegime || !marketRegime.regime) return "";
  const above = Number(marketRegime.above_count ?? marketRegime.above_ma20_count ?? 0);
  const total = Number(marketRegime.total_count ?? marketRegime.valid_index_count ?? 4);
  const deepBear = Boolean(marketRegime.deep_bear_active);
  if (marketRegime.regime === "attack") {
    return `<span class="badge badge-red">进攻期 · ${above}/${total}站上20日线</span>`;
  }
  if (marketRegime.regime === "caution") {
    return `<span class="badge badge-warn">${deepBear ? "深熊观望" : "偏弱观望"} · ${above}/${total}站上20日线</span>`;
  }
  return `<span class="badge badge-green">退潮空头 · ${above}/${total}站上20日线</span>`;
}

function formatTrailingStageBadge(stage) {
  if (stage === "trailing_2") return `<span class="badge badge-red">高位锁利</span>`;
  if (stage === "trailing_1") return `<span class="badge badge-red">移动止盈</span>`;
  if (stage === "breakeven") return `<span class="badge badge-blue">已保本</span>`;
  return `<span class="badge">初始止损</span>`;
}

function formatProfitRuleCell(item, prefix = "") {
  const tp = Number(item?.take_profit || 0);
  if (tp > 0) {
    return `${prefix}止盈价：<span class="up">${tp.toFixed(2)}</span>`;
  }
  const be = Number(item?.breakeven_trigger_price || 0);
  return `${prefix}移动止盈：<span class="up">${be > 0 ? `${be.toFixed(2)}保本` : "涨6%保本·10日线"}</span>`;
}

function renderTodayTab() {
  const card = getActiveCard();
  if (!card) {
    return `<div class="card"><div class="card-title">暂无行情数据</div></div>`;
  }

  const verTag = state.manifest?.verification?.tag || "";
  const evalRes = eng.evaluateUserSignals({
    slot: card.slot,
    latestData: card,
    trackedQuotes: state.trackedQuotes,
    localAccount: state.account,
    userSettings: state.settings,
  });

  const guideHtml = !state.guideDismissed
    ? `<div class="card guide-card">
        <div class="card-header">
          <span class="card-title">新手 3 步怎么用？</span>
          <button class="btn btn-ghost btn-sm" id="btn-dismiss-guide" type="button">知道了，收起</button>
        </div>
        <div class="guide-step"><strong>1. 先在顶部填本金</strong>：只保存在你自己手机，填完自动去掉买不起一手的高价股并算好买几百股。</div>
        <div class="guide-step"><strong>2. 按节点看盘，不用盯盘</strong>：交易日 <strong>08:30 / 09:26 / 11:35 / 14:30 / 20:30</strong> 更新行情与选股；盘中 <strong>10:15 / 13:30</strong> 与周末每天 4 次（09/13/17/21 点）自动刷新量化快讯。</div>
        <div class="guide-step"><strong>3. 11:35 午盘 + 14:30 尾盘双引擎出击</strong>：11:35 午盘用更严防骗炮标准抓主线启动（13:00 午后挂单），14:30 尾盘补齐剩余仓位；不想午盘操作可在右上角“设置”一键关闭，晚上 20:30 自动结算模拟账。</div>
        <div class="signal-actions">
          <button class="btn btn-accent btn-sm" id="btn-open-full-guide" type="button">查看完整使用说明</button>
        </div>
      </div>`
    : "";

  if (card.status === "error") {
    return `
      ${guideHtml}
      <div class="card">
        <div class="card-header">
          <span class="badge badge-red">数据异常中止</span>
          <span class="muted num">${esc(card.data_time)}</span>
        </div>
        <div class="hero-headline up">${esc(card.summary?.title || "[异常] 数据获取失败")}</div>
        <div>${esc(card.summary?.headline || "")}</div>
        <div class="signal-foot">${esc(card.summary?.subline || "")}</div>
      </div>`;
  }

  if (card.slot === "afterhours") {
    return renderAfterhoursSummaryHtml({
      card,
      evalRes,
      publicTrack: state.publicTrack,
      manifest: state.manifest,
      verTag,
      account: state.account,
      settings: state.settings,
      newsFeed: state.newsFeed,
      newsFilter: state.newsFilter,
      expandedNewsIds: state.expandedNewsIds,
      showAllBoards: state.todayShowAllBoards,
      guideHtml,
    });
  }

  const sent = card.sentiment || {};
  const hasSent = sent.applicable && sent.score !== null && sent.score !== undefined;

  const isMiddayCard = card.slot === "midday";
  const isTradingCard = card.slot === "close_decision" || (isMiddayCard && state.settings.enableMiddayTrading !== false);
  const slotPrefix = isMiddayCard ? "11:35 午盘" : "14:30";

  // Dynamic personalized headline for midday (when enabled) & close_decision when user has entered capital
  let heroTitle = card.summary?.title || "";
  let heroLine = card.summary?.headline || "";
  if (isTradingCard && evalRes.hasAccount) {
    const nBuy = evalRes.buySignals.length;
    const nSell = evalRes.sellAlerts.length;
    if (nSell > 0 && nBuy > 0) heroTitle = `${slotPrefix} 卖${nSell}买${nBuy}｜大盘情绪${hasSent ? Math.round(sent.score) : "--"}`;
    else if (nBuy === 1) heroTitle = `${slotPrefix} 买1只(${evalRes.buySignals[0].code})｜大盘情绪${hasSent ? Math.round(sent.score) : "--"}`;
    else if (nBuy > 1) heroTitle = `${slotPrefix} 买${nBuy}只｜大盘情绪${hasSent ? Math.round(sent.score) : "--"}`;
    else if (nSell > 0) heroTitle = `${slotPrefix} 持仓卖出提示(${nSell}只)｜大盘情绪${hasSent ? Math.round(sent.score) : "--"}`;
    else heroTitle = `${slotPrefix} ${isMiddayCard ? "午盘不买" : "今天不买"}｜大盘情绪${hasSent ? Math.round(sent.score) : "--"}`;

    heroLine = nBuy > 0
      ? `按你的本金算好下面 ${nBuy} 只条件单参数，${isMiddayCard ? "13:00午后开盘挂单，" : ""}不达条件别硬追。`
      : `${isMiddayCard ? "午盘不买" : "今天不买"}（${evalRes.blockedReasons[0] || "当前可买主板池暂无同时达标股票"}），管住手先观望。`;
  } else if (isMiddayCard && state.settings.enableMiddayTrading === false) {
    heroTitle = `11:35 午间观察（已关闭午盘操作）｜大盘情绪${hasSent ? Math.round(sent.score) : "--"}`;
    heroLine = "你在设置里关闭了午盘操作，本时段只看主板前排观察池，14:30 尾盘再确认出手。";
  }

  const metricsHtml = hasSent ? renderSentimentDashboardHtml(card) : "";

  // Sell alerts for user's local holdings at 14:30
  let sellHtml = "";
  if (evalRes.sellAlerts.length > 0) {
    sellHtml = `<div class="card">
      <div class="card-header"><span class="card-title up">你的持仓卖出提示（需手动确认）</span></div>
      ${evalRes.sellAlerts
        .map(
          s => `<div class="signal-item">
            <div class="signal-top"><strong>${esc(s.name)} (${esc(s.code)})</strong><span class="badge badge-red">${esc(s.action_label)}</span></div>
            <div class="signal-foot num">${s.shares}股 · 参考价 ${s.ref_price.toFixed(2)} · 原因：${esc(s.reason)}</div>
            <div class="signal-actions">
              <button class="btn btn-primary btn-sm" data-action="confirm-sell" data-code="${esc(s.code)}" data-price="${s.ref_price}" data-reason="${esc(s.reason)}" type="button">确认按参考价卖出</button>
            </div>
          </div>`
        )
        .join("")}
    </div>`;
  }

  const fmtMicroLine = c => {
    const ms = c?.microstructure || {};
    const parts = [];
    if (c?.micro_tag) parts.push(esc(c.micro_tag));
    if (ms.vwap_dev !== null && ms.vwap_dev !== undefined) {
      parts.push(`均价偏离 ${ms.vwap_dev >= 0 ? "+" : ""}${(Number(ms.vwap_dev) * 100).toFixed(2)}%`);
    }
    if (ms.pullback_from_high !== null && ms.pullback_from_high !== undefined) {
      parts.push(`高点回落 ${(Number(ms.pullback_from_high) * 100).toFixed(1)}%`);
    }
    if (ms.close_loc !== null && ms.close_loc !== undefined) {
      parts.push(`收口位置 ${(Number(ms.close_loc) * 100).toFixed(0)}%`);
    }
    return parts.length > 0 ? `<div class="signal-foot num">早盘防骗炮：${parts.join(" · ")}</div>` : "";
  };

  // Buy signals card (6 elements) OR capital-prompted public candidates (midday & close_decision)
  let buyHtml = "";
  if (isTradingCard) {
    if (!evalRes.hasAccount) {
      const qual = (card.candidates || []).filter(c => c.qualifies_public_rules).slice(0, 5);
      buyHtml = `<div class="card">
        <div class="card-header"><span class="card-title">${isMiddayCard ? "11:35 午盘严选主板候选" : "14:30 合规主板前排候选"}</span><span class="badge badge-blue">填本金后算股数</span></div>
        ${
          qual.length === 0
            ? `<div class="muted">本时段暂无同时达标的主板买入候选，先观望。</div>`
            : qual
                .map(
                  (c, idx) => `<div class="signal-item">
                    <div class="signal-top"><strong>${idx + 1}. ${esc(c.name)} (${esc(c.code)})</strong><span class="badge badge-red">得分 ${Number(c.score).toFixed(0)}</span></div>
                    <div class="signal-grid num">
                      <div>参考价：<strong>${Number(c.ref_price).toFixed(2)}</strong></div>
                      <div>追高上限：${Number(c.max_buy_price).toFixed(2)}</div>
                      <div>止损价：<span class="down">${Number(c.stop_loss).toFixed(2)}</span></div>
                      <div>${formatProfitRuleCell(c)}</div>
                    </div>
                    ${isMiddayCard ? fmtMicroLine(c) : ""}
                    <div class="signal-foot">放弃：${esc(c.abandon_rule)}</div>
                    <div class="signal-foot">理由：${esc(c.reason)}</div>
                  </div>`
                )
                .join("")
        }
        <div class="signal-foot">在顶部输入你的本金，自动过滤买不起一手并按整手/最低5元佣金算出股数。</div>
      </div>`;
    } else if (evalRes.buySignals.length > 0) {
      const btnLabel = evalRes.postCutoffMode ? "补录实盘买入" : "+ 记入我的模拟账";
      buyHtml = `<div class="card">
        <div class="card-header">
          <span class="card-title">${isMiddayCard ? "午盘买入建议（6要素条件单·13:00挂单）" : "尾盘买入建议（6要素条件单）"}</span>
          <span class="badge badge-warn">最低经济单笔 ¥${evalRes.aMin}</span>
        </div>
        ${evalRes.buySignals
          .map(
            (sig, idx) => `<div class="signal-item">
              <div class="signal-top">
                <strong>${idx + 1}. ${esc(sig.name)} (${esc(sig.code)}) · ${esc(sig.board_name)}</strong>
                <span class="badge badge-red">得分 ${Number(sig.score).toFixed(0)}</span>
              </div>
              <div class="signal-grid num">
                <div>建议股数：<strong>${sig.shares}股</strong></div>
                <div>预计占用：${fmtYuan(sig.cash_needed)}</div>
                <div>参考价：<strong>${Number(sig.ref_price).toFixed(2)}</strong></div>
                <div>追高上限：${Number(sig.max_buy_price).toFixed(2)}</div>
                <div>止损价：<span class="down">${Number(sig.stop_loss).toFixed(2)}</span></div>
                <div>${formatProfitRuleCell(sig)}</div>
              </div>
              <div class="signal-foot">保护规则：涨6%自动上移保本，涨10%/20%阶梯移动止盈，收盘跌破10日线离场。</div>
              ${isMiddayCard ? fmtMicroLine(sig) : ""}
              <div class="signal-foot">放弃条件：${esc(sig.abandon_rule)}</div>
              <div class="signal-foot">理由：${esc(sig.reason)}</div>
              <div class="signal-actions">
                <button class="btn btn-primary btn-sm" data-action="confirm-buy" data-code="${esc(sig.code)}" type="button">${btnLabel}</button>
                ${
                  !evalRes.postCutoffMode
                    ? `<button class="btn btn-ghost btn-sm" data-action="manual-buy-prefill" data-code="${esc(sig.code)}" type="button">改记实盘价</button>`
                    : ""
                }
              </div>
            </div>`
          )
          .join("")}
      </div>`;
    }
  }

  // Auction leaders (09:26)
  let auctionHtml = "";
  if (card.slot === "auction" && (card.auction_leaders || []).length > 0) {
    auctionHtml = `<div class="card">
      <div class="card-header"><span class="card-title">前排竞价与封单</span></div>
      ${card.auction_leaders
        .slice(0, 6)
        .map(q => {
          const sealYi = (Number(q.bid1_amount_yuan || 0) / 1e8).toFixed(2);
          return `<div class="list-row num">
            <div><strong>${esc(q.name)}</strong> <span class="muted">${esc(q.code)}</span></div>
            <div><span class="${pctClass(q.pct_chg)}">${fmtPct(q.pct_chg)}</span> · 封单${sealYi}亿</div>
          </div>`;
        })
        .join("")}
    </div>`;
  }

  // Watchlist preview on midday AND close_decision right on Today tab
  let watchPreviewHtml = "";
  const showCloseWatch = card.slot === "close_decision" && evalRes.watchlist.length > 0;
  const showMiddayWatch = isMiddayCard && (!isTradingCard || (evalRes.hasAccount && evalRes.buySignals.length === 0));
  if (showMiddayWatch || showCloseWatch) {
    const list = evalRes.watchlist.length > 0 ? evalRes.watchlist.slice(0, 5) : (evalRes.affordableTop5 || []);
    const titleLabel =
      card.slot === "close_decision"
        ? "主板观察股（还差什么条件）"
        : isTradingCard
        ? "午盘主板观察股（差什么条件）"
        : "午间主板前排观察池（已关闭午盘操作）";
    const tipLabel =
      card.slot === "close_decision"
        ? "以上主板标的暂未满足全部开仓条件，点击“诊股”可查看完整量化体检。"
        : isTradingCard
        ? "以上标的暂未同时满足午盘严门槛（或今日仓位已占满），留到 14:30 尾盘再看。"
        : "你在右上角“设置”关闭了午盘操作，本节点仅做观察，14:30 尾盘再确认出手。";
    watchPreviewHtml = `<div class="card">
      <div class="card-header">
        <span class="card-title">${titleLabel}</span>
        <span class="badge badge-blue">${evalRes.hasAccount ? "已按本金滤除买不起一手" : "仅60/00主板"}</span>
      </div>
      ${
        list.length === 0
          ? `<div class="muted">${evalRes.hasAccount ? "当前暂无你本金买得起一手且达标的沪深主板前排股，先观望。" : "今日暂无同时达标的沪深主板候选股，先观望。"}</div>`
          : list
              .map(
                (c, idx) => `<div class="signal-item">
                  <div class="signal-top">
                    <strong>${idx + 1}. ${esc(c.name)} (${esc(c.code)}) · ${esc(c.board_name)}</strong>
                    <div style="display:flex;align-items:center;gap:5px;">
                      <button type="button" class="inline-diag-btn" data-diagnose-code="${esc(c.code)}">诊股</button>
                      <span class="badge ${c.qualifies_public_rules ? "badge-red" : "badge-warn"}">${evalRes.pendingBuyCodes.includes(c.code) ? "已挂单 · " : ""}得分 ${Number(c.score || 0).toFixed(0)}</span>
                    </div>
                  </div>
                  <div class="signal-grid num">
                    <div>参考价：<strong>${Number(c.ref_price || c.price || 0).toFixed(2)}</strong></div>
                    <div>追高上限：${Number(c.max_buy_price || 0).toFixed(2)}</div>
                    <div>参考止损：<span class="down">${Number(c.stop_loss || 0).toFixed(2)}</span></div>
                    <div>${formatProfitRuleCell(c, "参考")}</div>
                  </div>
                  ${isMiddayCard ? fmtMicroLine(c) : ""}
                  ${c.missing_conditions && c.missing_conditions.length > 0 ? `<div class="signal-foot down">未买原因：${esc(c.missing_conditions.join("；"))}</div>` : ""}
                  <div class="signal-foot">${esc(c.reason || "")}</div>
                </div>`
              )
              .join("")
      }
      <div class="signal-foot">${tipLabel}${!evalRes.hasAccount ? " 在顶部填好你的本金后，会自动帮你筛掉买不起一手的高价股。" : ""}</div>
    </div>`;
  }

  // Compact boards card directly inside Today tab for intraday screening slots
  const boardsTodayHtml =
    card.slot === "midday" || card.slot === "close_decision"
      ? renderCompactBoardsCardHtml(card, {
          title: "当前热门板块强度与阶段",
          includeLhb: false,
          showAllBoards: state.todayShowAllBoards,
        })
      : "";

  const nonScreeningHint =
    card.slot === "weekend" || card.slot === "premarket" || card.slot === "auction"
      ? `<div class="signal-foot">提示：本节点只梳理消息/竞价，沪深主板选股池会在交易日 11:35 午间、14:30 尾盘和 20:30 收盘自动更新。</div>`
      : "";

  // Quantified news card (prefers freshest news_feed.json)
  const newsHtml = renderNewsCardHtml({
    card,
    newsFeed: state.newsFeed,
    filter: state.newsFilter,
    expandedIds: state.expandedNewsIds,
  });

  const regimeBadgeHtml = formatRegimeBadge(card.market_regime);
  const defensiveBadgeHtml = evalRes.defensiveSingleSlot
    ? `<span class="badge badge-warn">8%回撤预警 · 缩至1只</span>`
    : "";

  return `
    ${guideHtml}
    <div class="card">
      <div class="card-header">
        <div>
          <span class="badge badge-blue">${esc(SLOT_SHORT_LABELS[card.slot] || card.slot)}</span>
          ${regimeBadgeHtml}
          ${defensiveBadgeHtml}
          ${verTag ? `<span class="badge badge-warn">${esc(verTag)}</span>` : ""}
        </div>
        <span class="muted num">${esc(card.data_time || "")}</span>
      </div>
      <div class="hero-headline">${esc(heroTitle)}</div>
      <div>${esc(heroLine)}</div>
      ${metricsHtml}
      ${nonScreeningHint}
    </div>
    ${sellHtml}
    ${buyHtml}
    ${watchPreviewHtml}
    ${boardsTodayHtml}
    ${auctionHtml}
    ${newsHtml}
  `;
}

function getBestMarketCard() {
  const active = getActiveCard();
  const feedItems = Array.isArray(state.todayFeed?.items) ? state.todayFeed.items : [];
  const candidates = [active, state.latest, ...feedItems].filter(Boolean);
  const withRegimeAndBoards = candidates.find(
    c => c?.market_regime?.regime && (Array.isArray(c.drilled_boards) && c.drilled_boards.length > 0)
  );
  if (withRegimeAndBoards) return withRegimeAndBoards;
  const withRegime = candidates.find(c => c?.market_regime?.regime);
  return withRegime || active || state.latest || {};
}

function getDiagnoseMarketContext() {
  const active = getActiveCard();
  const best = getBestMarketCard();
  const marketRegime = active?.market_regime?.regime ? active.market_regime : best?.market_regime?.regime ? best.market_regime : null;
  const sentiment = active?.sentiment?.applicable ? active.sentiment : best?.sentiment?.applicable ? best.sentiment : null;
  return {
    targetTradeDate: best.target_trade_date || active?.target_trade_date || state.manifest?.latest_trade_date || "",
    marketRegime,
    sentiment,
    boardsByCode: state.trackedQuotes?.boards_by_code || {},
  };
}

function recomputeDiagnoseResultIfLoaded() {
  if (!state.diagnoseRawData) return;
  state.diagnoseResult = eng.diagnoseSingleStock({
    stockData: state.diagnoseRawData,
    mode: state.diagnoseMode,
    marketContext: getDiagnoseMarketContext(),
    localAccount: state.account,
    userSettings: state.settings,
  });
}

function getDiagnoseExtraItems() {
  const out = [];
  for (const pos of state.account?.positions || []) {
    if (pos?.code) out.push({ code: pos.code, name: pos.name || pos.code });
  }
  const card = getBestMarketCard();
  for (const c of card?.candidates || []) {
    if (c?.code) out.push({ code: c.code, name: c.name || c.code });
  }
  for (const l of card?.lhb_highlights || []) {
    if (l?.code) out.push({ code: l.code, name: l.name || l.code });
  }
  for (const h of state.diagnoseHistory || []) {
    if (h?.code) out.push({ code: h.code, name: h.name || h.code });
  }
  return out;
}

function ensureStocksIndexLoaded({ force = false } = {}) {
  if (Array.isArray(state.stocksIndex) && state.stocksIndex.length > 0) {
    return Promise.resolve(state.stocksIndex);
  }
  if (state.stocksIndexPromise) return state.stocksIndexPromise;
  if (!force && state.stocksIndexFailedAt && Date.now() - state.stocksIndexFailedAt < 5000) {
    return Promise.resolve([]);
  }
  state.stocksIndexPromise = fetch("./data/stocks_index.json")
    .then(res => {
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return res.json();
    })
    .then(doc => {
      const items = Array.isArray(doc?.items) ? doc.items : [];
      if (items.length === 0) throw new Error("empty stock index");
      state.stocksIndex = items;
      const etfCnt =
        Number.isFinite(Number(doc?.etf_count)) && Number(doc?.etf_count) > 0
          ? Number(doc.etf_count)
          : items.filter(row => Array.isArray(row) && eng.isEtfCode(row[0])).length;
      const stockCnt =
        Number.isFinite(Number(doc?.stock_count)) && Number(doc?.stock_count) > 0
          ? Number(doc.stock_count)
          : Math.max(0, items.length - etfCnt);
      state.stocksIndexMeta = { stockCount: stockCnt, etfCount: etfCnt };
      state.stocksIndexFailedAt = 0;
      if (state.tab === "diagnose") {
        const metaEl = document.querySelector(".diag-search-card .diag-sub-meta");
        if (metaEl) {
          metaEl.textContent =
            stockCnt > 0 && etfCnt > 0 ? `已载入 ${stockCnt} 股 · ${etfCnt} ETF` : `已载入 ${items.length} 只标的`;
        }
        const inp = document.getElementById("diagnose-code-input");
        if (inp && document.activeElement === inp && inp.value.trim()) {
          updateDiagnoseSuggestDropdown(inp.value);
        }
      }
      return items;
    })
    .catch(() => {
      // Keep state.stocksIndex = null so transient failures recover cleanly on retry
      state.stocksIndex = null;
      state.stocksIndexFailedAt = Date.now();
      const inp = document.getElementById("diagnose-code-input");
      if (state.tab === "diagnose" && inp && document.activeElement === inp && inp.value.trim()) {
        updateDiagnoseSuggestDropdown(inp.value);
      }
      return [];
    })
    .finally(() => {
      state.stocksIndexPromise = null;
    });
  return state.stocksIndexPromise;
}

function closeDiagnoseSuggestDropdown() {
  state.diagnoseSuggestMatches = [];
  state.diagnoseSuggestIdx = -1;
  const box = document.getElementById("diag-suggest-box");
  if (box) {
    box.hidden = true;
    box.innerHTML = "";
  }
  const inp = document.getElementById("diagnose-code-input");
  if (inp) {
    inp.setAttribute("aria-expanded", "false");
    inp.removeAttribute("aria-activedescendant");
  }
}

function updateDiagnoseSuggestDropdown(rawValue, { keepIndex = false, scrollActive = false } = {}) {
  const q = String(rawValue || "").trim();
  const clearBtn = document.getElementById("btn-diag-clear");
  if (clearBtn) clearBtn.hidden = !q;

  const box = document.getElementById("diag-suggest-box");
  const inp = document.getElementById("diagnose-code-input");
  if (!box) return;
  if (!q) {
    closeDiagnoseSuggestDropdown();
    return;
  }
  if (!Array.isArray(state.stocksIndex)) {
    ensureStocksIndexLoaded();
  }
  const loadingIndex = !Array.isArray(state.stocksIndex) && Boolean(state.stocksIndexPromise);
  const matches = searchStockIndex(q, state.stocksIndex || [], {
    extraItems: getDiagnoseExtraItems(),
    limit: 8,
  });
  state.diagnoseSuggestMatches = matches;
  if (!keepIndex || state.diagnoseSuggestIdx >= matches.length) {
    state.diagnoseSuggestIdx = matches.length > 0 ? 0 : -1;
  }
  box.innerHTML = renderDiagnoseSuggestHtml(matches, state.diagnoseSuggestIdx, q, { loadingIndex });
  box.hidden = false;
  if (inp) {
    inp.setAttribute("aria-expanded", "true");
    if (state.diagnoseSuggestIdx >= 0 && matches[state.diagnoseSuggestIdx]) {
      inp.setAttribute("aria-activedescendant", `diag-opt-${state.diagnoseSuggestIdx}`);
    } else {
      inp.removeAttribute("aria-activedescendant");
    }
  }
  if (scrollActive && state.diagnoseSuggestIdx >= 0) {
    const activeEl = document.getElementById(`diag-opt-${state.diagnoseSuggestIdx}`);
    if (activeEl && typeof activeEl.scrollIntoView === "function") {
      activeEl.scrollIntoView({ block: "nearest" });
    }
  }
}

async function runStockDiagnosis(rawQuery, { mode = null, displayLabel = "" } = {}) {
  closeDiagnoseSuggestDropdown();
  const trimmed = String(rawQuery || "").trim();
  if (!trimmed) {
    state.diagnoseError = "请输入股票/ETF 名称、拼音首字母或 6 位代码（如 长电科技 / 沪深300ETF / 510300）";
    state.diagnoseResult = null;
    renderAll();
    return;
  }
  if (mode === "midday" || mode === "close") {
    state.diagnoseMode = mode;
  }
  if (state.diagnoseAbortCtrl) {
    try {
      state.diagnoseAbortCtrl.abort();
    } catch {}
  }
  const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
  state.diagnoseAbortCtrl = ctrl;
  state.diagnoseReqSeq += 1;
  const reqSeq = state.diagnoseReqSeq;

  state.diagnoseCodeInput = displayLabel || trimmed;
  state.diagnoseLoading = true;
  state.diagnoseError = "";

  // Fast path if input already contains a 6-digit code; otherwise ensure static index is loaded before resolving name/pinyin
  let cleanCode = normalizeStockCodeInput(trimmed);
  if (!cleanCode && !Array.isArray(state.stocksIndex)) {
    renderAll();
    await ensureStocksIndexLoaded({ force: true });
    if (reqSeq !== state.diagnoseReqSeq) return;
  }

  let resolved = null;
  if (cleanCode) {
    resolved = { code: cleanCode, name: displayLabel || "" };
  } else {
    resolved = await resolveStockQuery(trimmed, {
      indexItems: state.stocksIndex || [],
      extraItems: getDiagnoseExtraItems(),
      signal: ctrl?.signal || null,
      allowRemote: true,
    });
    if (reqSeq !== state.diagnoseReqSeq) return;
  }

  if (!resolved || !resolved.code) {
    state.diagnoseLoading = false;
    state.diagnoseRawData = null;
    state.diagnoseResult = null;
    const indexMissing = !Array.isArray(state.stocksIndex) || state.stocksIndex.length === 0;
    state.diagnoseError = indexMissing
      ? `本地全市场股票/ETF 索引暂未载入，暂无法按名称匹配「${trimmed}」，请稍后重试或直接输入 6 位代码（如 510300）`
      : `未找到「${trimmed}」对应的股票或 ETF，可试试输入简称、拼音首字母或 6 位代码`;
    renderAll();
    return;
  }

  cleanCode = resolved.code;
  if (state.diagnoseResult && state.diagnoseResult.code !== cleanCode) {
    state.diagnoseResult = null;
    state.diagnoseRawData = null;
  }
  state.diagnoseCodeInput = resolved.name || displayLabel || cleanCode;
  renderAll();
  await waitNextPaint();

  try {
    const latestCard = getBestMarketCard();
    const rawData = await fetchStockDiagnosisData(cleanCode, {
      latestCard,
      targetDate: latestCard.target_trade_date || state.manifest?.latest_trade_date || "",
      signal: ctrl?.signal || null,
    });
    if (reqSeq !== state.diagnoseReqSeq) return;
    state.diagnoseRawData = rawData;
    state.diagnoseCodeInput = rawData.name || cleanCode;
    recomputeDiagnoseResultIfLoaded();
    const nextHist = [
      { code: rawData.code, name: rawData.name },
      ...(state.diagnoseHistory || []).filter(h => h.code !== rawData.code),
    ].slice(0, 10);
    state.diagnoseHistory = nextHist;
    st.saveDiagnoseHistory(null, nextHist);
  } catch (err) {
    if (reqSeq !== state.diagnoseReqSeq) return;
    if (err?.name === "AbortError") return;
    state.diagnoseError = err?.message || "诊股数据拉取失败，请稍后重试";
    state.diagnoseRawData = null;
    state.diagnoseResult = null;
  } finally {
    if (reqSeq === state.diagnoseReqSeq) {
      state.diagnoseLoading = false;
      renderAll();
    }
  }
}

function renderDiagnoseTab() {
  if (state.diagnoseRawData) {
    recomputeDiagnoseResultIfLoaded();
  }
  return renderDiagnoseTabHtml({
    codeInput: state.diagnoseCodeInput,
    mode: state.diagnoseMode,
    loading: state.diagnoseLoading,
    error: state.diagnoseError,
    result: state.diagnoseResult,
    history: state.diagnoseHistory,
    indexCount: Array.isArray(state.stocksIndex) ? state.stocksIndex.length : 0,
    stockCount: state.stocksIndexMeta?.stockCount || 0,
    etfCount: state.stocksIndexMeta?.etfCount || 0,
  });
}

function renderAccountTab() {
  if (!state.account) {
    return `<div class="card">
      <div class="card-title">尚未开启个人本地模拟账本</div>
      <div class="signal-foot" style="margin:8px 0 12px;">在页面顶部输入你的自定义本金即可启用。所有本金、持仓与流水仅保存在你当前手机浏览器本地，绝不上传任何服务器。</div>
      <button class="btn btn-primary" id="btn-focus-capital" type="button">去顶部填写本金</button>
    </div>`;
  }

  const acct = state.account;
  const benchCode = state.settings.benchmark || "000001";
  const benchName = state.manifest?.benchmarks_meta?.[benchCode]?.name || "上证指数";
  const lastNavRow = (acct.navHistory || [])[acct.navHistory.length - 1];
  const benchInfo = lastNavRow?.benchmarks?.[benchCode];
  const excessPct = benchInfo ? benchInfo.excess_pct : 0;
  const ddPct = Number(acct.currentDrawdownPct || 0) * 100;
  const globalDdPct = Number(acct.globalDrawdownPct ?? acct.currentDrawdownPct ?? 0) * 100;
  const coolDays = Number(acct.pauseTradingDays || 0);

  const evalRes = eng.evaluateUserSignals({
    slot: getActiveCard()?.slot || "premarket",
    latestData: getActiveCard() || {},
    trackedQuotes: state.trackedQuotes,
    localAccount: acct,
    userSettings: state.settings,
  });

  const positionsHtml = (acct.positions || []).length === 0
    ? `<div class="muted">当前空仓</div>`
    : acct.positions
        .map(p => {
          const statusTag =
            p.trackingStatus === "suspended"
              ? `<span class="badge badge-warn">停牌按昨收估</span>`
              : p.trackingStatus === "manual_required"
              ? `<span class="badge badge-warn">超跟踪范围·需手更价</span>`
              : `<span class="badge badge-blue">自动跟踪</span>`;
          const pnlPct = ((p.lastClose - p.avgCost) / Math.max(p.avgCost, 0.01)) * 100;
          const peakPrice = Number(p.peakPrice || p.lastClose || p.avgCost || 0);
          const stageTag = formatTrailingStageBadge(p.trailingStage);
          const profitCell =
            Number(p.takeProfit || 0) > 0
              ? `<div>止盈：<span class="up">${Number(p.takeProfit).toFixed(2)}</span></div>`
              : `<div>最高价：<span class="up">${peakPrice.toFixed(2)}</span></div>`;
          return `<div class="signal-item">
            <div class="signal-top">
              <strong>${esc(p.name)} (${esc(p.code)}) ${stageTag} ${statusTag}</strong>
              <span class="num ${pctClass(pnlPct)}"><strong>${fmtPct(pnlPct)}</strong></span>
            </div>
            <div class="signal-grid num">
              <div>持仓：${p.shares}股（可卖${p.sellableShares}）</div>
              <div>成本/现价：${Number(p.avgCost).toFixed(2)} / ${Number(p.lastClose).toFixed(2)}</div>
              <div>保护止损：<span class="down">${Number(p.stopLoss).toFixed(2)}</span></div>
              ${profitCell}
            </div>
            ${Number(p.takeProfit || 0) <= 0 ? `<div class="signal-foot">移动保护：涨6%保本 · 涨10%/20%移动止盈 · 破10日线离场</div>` : ""}
            <div class="signal-actions">
              <button class="btn btn-ghost btn-sm" data-action="manual-update-price" data-code="${esc(p.code)}" type="button">更新现价</button>
              <button class="btn btn-primary btn-sm" data-action="manual-sell-modal" data-code="${esc(p.code)}" type="button">卖出平仓</button>
            </div>
          </div>`;
        })
        .join("");

  const pendingHtml = (acct.pendingOrders || []).length > 0
    ? `<div class="card">
        <div class="card-header"><span class="card-title">今日待20:30结算挂单</span></div>
        ${acct.pendingOrders
          .map(
            o => `<div class="list-row num">
              <div><span class="badge ${o.side === "SELL" ? "badge-green" : "badge-red"}">${esc(o.side === "SELL" ? "卖出" : "买入")}</span> <span class="badge badge-blue">${o.sourceSlot === "midday" ? "午盘" : "尾盘"}</span> <strong>${esc(o.name)}</strong> ${esc(o.code)} · ${o.side === "SELL" ? "卖" : "买"} ${Number(o.refPrice).toFixed(2)}元 · ${o.shares}股</div>
              <button class="btn btn-ghost btn-sm" data-action="cancel-pending" data-code="${esc(o.code)}" type="button">撤销</button>
            </div>`
          )
          .join("")}
      </div>`
    : "";

  const slotTag = src => {
    if (src === "midday") return '<span class="badge badge-blue">午盘</span> ';
    if (src === "close_decision") return '<span class="badge">尾盘</span> ';
    if (src === "breakeven_exit") return '<span class="badge badge-blue">保本</span> ';
    if (src === "trailing_profit") return '<span class="badge badge-red">移动止盈</span> ';
    if (src === "risk_pause") return '<span class="badge badge-warn">熔断</span> ';
    if (src === "risk_resume") return '<span class="badge badge-blue">重启</span> ';
    return "";
  };

  const ACCT_SIDE_LABELS = {
    BUY: "买入",
    SELL: "卖出",
    DEPOSIT: "入金",
    WITHDRAW: "出金",
    DIVIDEND: "除权",
    SYNC_AUDIT: "复盘",
    RISK_PAUSE: "熔断",
    RISK_RESUME: "重启",
  };

  const tradesHtml = (acct.trades || []).slice(0, 15).map(
    t => {
      const isRisk = t.side === "RISK_PAUSE" || t.side === "RISK_RESUME";
      const isSell = t.side === "SELL";
      const isBuy = t.side === "BUY";
      const isDiv = t.side === "DIVIDEND";
      const isCashAdj = t.side === "DEPOSIT" || t.side === "WITHDRAW";
      const sharesNum = toFiniteNum(t.shares);
      const execNum = toFiniteNum(t.execPrice);
      const netNum = toFiniteNum(t.netAmount);
      const pnlNum = toFiniteNum(t.realizedPnl);

      let costPrice = toFiniteNum(t.costPrice);
      if ((costPrice === null || costPrice <= 0) && isSell && sharesNum > 0 && netNum !== null && pnlNum !== null) {
        const derivedBasis = netNum - pnlNum;
        if (derivedBasis > 0) {
          costPrice = derivedBasis / sharesNum;
        }
      }
      let retPct = toFiniteNum(t.returnPct);
      if (retPct === null && isSell && netNum !== null && pnlNum !== null) {
        const derivedBasis = netNum - pnlNum;
        if (derivedBasis > 0) {
          retPct = (pnlNum / derivedBasis) * 100;
        }
      }
      const sellPxCls =
        isSell && execNum !== null && costPrice !== null && costPrice > 0
          ? execNum > costPrice + 1e-6
            ? "up"
            : execNum < costPrice - 1e-6
            ? "down"
            : ""
          : "";
      const sideText = ACCT_SIDE_LABELS[t.side] || t.side;
      const titleText = isRisk || t.side === "SYNC_AUDIT" ? t.name : `${sideText} ${t.name}`;
      const priceDetail = isRisk
        ? `净值 ${Number(execNum || 0).toFixed(4)}`
        : isDiv
        ? sharesNum > 0
          ? `送转${sharesNum}股`
          : "现金分红"
        : isSell && sharesNum > 0 && execNum !== null
        ? `卖 <span class="bt-px ${sellPxCls}">${execNum.toFixed(2)}元</span> · ${sharesNum}股`
        : isBuy && sharesNum > 0 && execNum !== null
        ? `买 ${execNum.toFixed(2)}元 · ${sharesNum}股`
        : isCashAdj
        ? fmtSignedYuan(netNum)
        : sharesNum > 0 && execNum !== null
        ? `${execNum.toFixed(2)}元 · ${sharesNum}股`
        : fmtSignedYuan(netNum);
      const pnlCls = pnlNum !== null && pnlNum !== 0 ? pctClass(pnlNum) : pctClass(retPct);
      const rightCol = isSell
        ? `<div class="bt-pnl-stack num">
            ${retPct !== null ? `<div class="bt-pnl-pct ${pnlCls}">${fmtPct(retPct)}</div><div class="bt-pnl-amt ${pnlCls}">${fmtSignedYuan(pnlNum)}</div>` : `<div class="bt-pnl-pct ${pnlCls}">${fmtSignedYuan(pnlNum)}</div>`}
          </div>`
        : isDiv
        ? `<div class="up num">${fmtSignedYuan(netNum)}</div>`
        : isCashAdj
        ? `<div class="${pctClass(netNum)} num">${fmtSignedYuan(netNum)}</div>`
        : `<div class="num">${priceDetail}</div>`;
      const subPrefix = isSell || (isDiv && sharesNum > 0) ? `${priceDetail} · ` : "";
      return `<div class="list-row num">
      <div style="min-width:0;">${slotTag(t.triggerSource)}<strong>${esc(titleText)}</strong> <span class="muted">${esc(t.tradeDate)}</span><div class="muted" style="font-size:11px;">${subPrefix}${esc(t.reason)}</div></div>
      <div style="text-align:right;flex-shrink:0;">${rightCol}</div>
    </div>`;
    }
  ).join("") || `<div class="muted">暂无交易流水</div>`;

  return `
    <div class="card">
      <div class="card-header">
        <span class="card-title">我的本地模拟账本</span>
        <span class="badge">数据仅存本机</span>
      </div>
      <div class="metrics-grid num">
        <div class="metric-box"><div class="metric-label">总权益</div><div class="metric-val">${fmtYuan(evalRes.liveEquity)}</div></div>
        <div class="metric-box"><div class="metric-label">单位净值</div><div class="metric-val ${acct.unitNav >= 1 ? "up" : "down"}">${Number(acct.unitNav).toFixed(4)}</div></div>
        <div class="metric-box"><div class="metric-label">相对${esc(benchName)}</div><div class="metric-val ${pctClass(excessPct)}">${fmtPct(excessPct)}</div></div>
      </div>
      ${excessPct < 0 ? `<div class="signal-foot down">提示：当前累计收益跑输${esc(benchName)}（${fmtPct(excessPct)}），注意控制出手频率。</div>` : ""}
      <div class="signal-foot num" style="margin-top:8px;">本轮回撤 ${ddPct.toFixed(2)}% / 15% 熔断线 · 全程回撤 ${globalDdPct.toFixed(2)}%</div>
      <div class="progress-track"><div class="progress-fill ${ddPct > 15 ? "danger" : ""}" style="width:${Math.min(100, (ddPct / 15) * 100).toFixed(1)}%"></div></div>
      ${evalRes.defensiveSingleSlot && !acct.buyPaused ? `<div class="signal-foot up">8%回撤预警：本轮回撤达8%，新买缩至最多1只且总仓与单股双封顶50%。</div>` : ""}
      ${acct.buyPaused ? `<div class="signal-foot up">已冷静 ${coolDays}/10 交易日：满10交易日且大盘回归进攻期、情绪≥50自动重启，也可点击下方提前复盘解锁。</div>` : ""}
      <div class="signal-actions" style="flex-wrap:wrap;">
        <button class="btn btn-ghost btn-sm" id="btn-deposit" type="button">追加本金</button>
        <button class="btn btn-ghost btn-sm" id="btn-withdraw" type="button">转出资金</button>
        <button class="btn btn-ghost btn-sm" id="btn-manual-add" type="button">录入实盘持仓</button>
        ${acct.buyPaused ? `<button class="btn btn-primary btn-sm" id="btn-unlock-dd" type="button">复盘解除熔断</button>` : ""}
        <button class="btn btn-ghost btn-sm" id="btn-export-backup" type="button">导出备份</button>
        <button class="btn btn-ghost btn-sm" id="btn-import-backup" type="button">导入备份</button>
        <button class="btn btn-ghost btn-sm" id="btn-reset-account" data-action="reset-account" type="button">重置账本</button>
      </div>
    </div>
    ${pendingHtml}
    <div class="card">
      <div class="card-header"><span class="card-title">当前持仓 (${acct.positions.length}/${state.settings.maxPositions})</span></div>
      ${positionsHtml}
    </div>
    <div class="card">
      <div class="card-header"><span class="card-title">近期流水</span></div>
      ${tradesHtml}
    </div>
  `;
}

function renderVerifyTab() {
  const segTabs = renderVerifySegmentedTabs(state.verifySubTab);
  if (state.verifySubTab === "backtest") {
    return `${segTabs}${renderBacktestSubTab({
      index: state.backtestIndex,
      form: state.backtestForm,
      loading: state.backtestLoading,
      error: state.backtestError,
      syncNotice: state.backtestSyncNotice,
      result: state.backtestResult,
      showAllTrades: state.backtestShowAllTrades,
      advancedOpen: state.backtestAdvancedOpen,
      manifest: state.manifest,
      settings: state.settings,
      accountCapital: state.account?.initialCapital ?? null,
      runSeq: state.backtestRunSeq,
      lastRunElapsedMs: state.backtestLastElapsedMs,
      justCompleted: state.backtestJustCompleted,
      tradeViewMode: state.backtestTradeViewMode,
    })}`;
  }

  const pt = state.publicTrack || { unit_nav: 1.0, drawdown_pct: 0, global_drawdown_pct: 0, nav_history: [], positions: [], recent_trades: [] };
  const ptGlobalDd = Number(pt.global_drawdown_pct ?? pt.drawdown_pct ?? 0);
  const ptPositionsHtml = (pt.positions || []).length
    ? `<div style="margin-top:8px;">${pt.positions
        .map(
          p => `<div class="list-row num">
            <div><strong>${esc(p.name)}</strong> <span class="muted">${esc(p.code)}</span> ${formatTrailingStageBadge(p.trailing_stage)}</div>
            <div>止损 ${Number(p.stop_loss || 0).toFixed(2)} · 最高 ${Number(p.peak_price || p.last_close || 0).toFixed(2)}</div>
          </div>`
        )
        .join("")}</div>`
    : "";
  const ptPauseHtml = pt.buy_paused
    ? `<div class="alert-banner" style="margin:8px 0 0;">公开验证账处于15%回撤冷静期：已冷静 ${Number(pt.pause_trading_days || 0)}/10 交易日，满10天且大盘回归进攻期自动重启。</div>`
    : "";
  const ver = state.manifest?.verification || { verified: false, tag: "【未验证】", span_days: 0, snapshot_days: 0, min_days: 180, min_snapshots: 120 };
  const benchCode = state.settings.benchmark || "000001";
  const benchMeta = state.manifest?.benchmarks_meta || {};
  const benchName = benchMeta[benchCode]?.name || "上证指数";
  const lastRow = (pt.nav_history || [])[pt.nav_history.length - 1];
  const excess = lastRow?.benchmarks?.[benchCode]?.excess_pct ?? 0;

  const benchOptions = eng.BENCHMARK_CODES.map(
    c => `<option value="${c}" ${c === benchCode ? "selected" : ""}>${esc(benchMeta[c]?.name || c)}</option>`
  ).join("");

  const svg = renderNavComparisonSvg(pt.nav_history || [], benchCode, benchName, {
    darkMode: state.settings.theme === "dark",
  });

  const histOptions = (state.manifest?.available_dates || [])
    .map(d => `<option value="${esc(d)}" ${d === state.selectedHistoryDate ? "selected" : ""}>${esc(d)}</option>`)
    .join("");

  const histPreview = state.selectedHistoryDoc
    ? (state.selectedHistoryDoc.slots || [])
        .map(s => `<div class="list-row"><div><strong>${esc(SLOT_SHORT_LABELS[s.slot] || s.slot)}</strong> ${esc(s.summary?.title || "")}</div><span class="muted num">${esc(String(s.data_time || "").slice(11, 16))}</span></div>`)
        .join("") || `<div class="muted">当日无节点记录</div>`
    : `<div class="muted">选择上方日期即可回看近60日记录</div>`;

  const verifyRegimeBadge = formatRegimeBadge(getActiveCard()?.market_regime || state.latest?.market_regime);

  const ptMetrics = pt.full_metrics || null;
  const ptStrict = ptMetrics?.strict_ledger || null;
  const ptStrictHaltHtml = ptStrict?.halted
    ? `<div class="alert-banner warn" style="margin:8px 0 0;">严格前向模拟账暂停累计：${esc(ptStrict.halt_reason || "")}</div>`
    : "";
  const ptVerProg = ptMetrics?.current_version_progress || null;
  const ptAllProg = ptMetrics?.all_account_progress || null;
  const thresholdLabel = esc(ptVerProg?.threshold_label || ver.threshold_label || (ver.verified ? "达到最低统计样本门槛" : "未达到最低统计样本门槛"));
  const ptMetricsSummaryHtml = ptMetrics
    ? `<div class="signal-foot num" style="margin-top:6px;">
        全期指标：累计 ${fmtPct(ptMetrics.cumulative_return_pct)} · 全程最大回撤 ${Number(ptMetrics.global_max_drawdown_pct || 0).toFixed(2)}% · 均值仓位 ${Number(ptMetrics.avg_exposure_pct || 0).toFixed(1)}% · 已平仓 ${ptMetrics.closed_rounds_count} 回合${ptMetrics.sharpe_ratio !== null ? ` · 夏普 ${Number(ptMetrics.sharpe_ratio).toFixed(2)}` : ""}
      </div>`
    : "";
  const versionProgHtml = ptVerProg
    ? `<div class="signal-foot num" style="margin-top:4px;">
        当前规则版本(${esc(ptVerProg.strategy_rule_version || "--")})：${ptVerProg.span_days}/${ptVerProg.min_days}自然日 · ${ptVerProg.snapshot_days}/${ptVerProg.min_snapshots}快照 · ${ptVerProg.closed_rounds}/${ptVerProg.min_rounds}回合（${thresholdLabel}）${ptAllProg ? ` ｜ 全账累计 ${ptAllProg.closed_rounds} 回合` : ""}
      </div>`
    : "";

  return `
    ${segTabs}
    <div class="card">
      <div class="card-header">
        <span class="card-title">前向模拟验证档案 ${ver.tag ? `<span class="badge badge-warn">${esc(ver.tag)}</span>` : `<span class="badge badge-green">${thresholdLabel}</span>`}</span>
        <select id="verify-bench-select" style="width:auto;padding:4px 8px;border-radius:8px;border:1px solid var(--border);background:var(--surface-alt);color:var(--text);font-size:12px;">${benchOptions}</select>
      </div>
      ${verifyRegimeBadge ? `<div style="margin-bottom:8px;">${verifyRegimeBadge}</div>` : ""}
      <div class="metrics-grid num">
        <div class="metric-box"><div class="metric-label">策略单位净值</div><div class="metric-val ${pt.unit_nav >= 1 ? "up" : "down"}">${Number(pt.unit_nav).toFixed(4)}</div></div>
        <div class="metric-box"><div class="metric-label">本轮 / 全程回撤</div><div class="metric-val">${Number(pt.drawdown_pct || 0).toFixed(2)}% / ${ptGlobalDd.toFixed(2)}%</div></div>
        <div class="metric-box"><div class="metric-label">相对${esc(benchName)}</div><div class="metric-val ${pctClass(excess)}">${fmtPct(excess)}</div></div>
      </div>
      ${ptStrictHaltHtml}
      ${ptPauseHtml}
      ${ptPositionsHtml}
      <div style="margin-top:10px;">${svg}</div>
      ${ptMetricsSummaryHtml}
      <div class="signal-foot">${esc(pt.fee_note || "")}</div>
      <div style="margin-top:10px;">
        <div class="signal-foot num">验证跨度进度：${ver.span_days} / ${ver.min_days} 自然日 · ${ver.snapshot_days} / ${ver.min_snapshots} 有效交易快照 · ${thresholdLabel}</div>
        ${versionProgHtml}
        <div class="progress-track"><div class="progress-fill" style="width:${Math.min(100, (ver.snapshot_days / Math.max(ver.min_snapshots, 1)) * 100).toFixed(1)}%"></div></div>
      </div>
    </div>

    <div class="card">
      <div class="card-header">
        <span class="card-title">近60日历史回看</span>
        ${histOptions ? `<select id="history-date-select" style="width:auto;padding:4px 8px;border-radius:8px;border:1px solid var(--border);background:var(--surface-alt);color:var(--text);font-size:12px;">${histOptions}</select>` : ""}
      </div>
      ${histPreview}
    </div>

    <div class="card">
      <div class="card-header"><span class="card-title">公开规则说明书（只读透明）</span><span class="badge">MIT 开源</span></div>
      <div class="signal-foot">1. <strong>标的池</strong>：仅沪深主板（60/00开头），剔除 ST、上市不足60交易日、停牌、近5日均额不足1亿、换手不足1.5%、近30天减持/立案/退市、未来30天解禁≥2%与最新预亏。</div>
      <div class="signal-foot">2. <strong>四指数趋势与情绪板块</strong>：上证、沪深300、创业板指、科创50 至少 2/4 站上 20 日线为进攻期，低于 2/4 暂停新开仓；大盘情绪 0–100，东财板块四阶段互斥判定（退潮 &gt; 过热 &gt; 走强 &gt; 刚启动）。</div>
      <div class="signal-foot">3. <strong>11:35 午盘 + 14:30 尾盘协同 &amp; 阶梯移动止盈</strong>：初始止损收窄至 -6%~-3%，取消固定 +8% 封顶与 10 天硬退；盘后按最高价自动阶梯抬高保护线（+6% 保本，+10% 移动止盈，+20% 高位锁利），收盘跌破 10 日线离场。</div>
      <div class="signal-foot">4. <strong>单调防守分仓与冷静期重启</strong>：正常进攻期单槽允许全仓、双槽单股封顶 65%；本轮回撤达 8% 预警缩至最多 1 只且总仓与单股双封顶 50%，超 15% 暂停新买并进入 10 交易日冷静期，满期且大盘回归进攻期、情绪≥50 自动重启，全程最高净值永不重置。</div>
    </div>
  `;
}

function renderAll() {
  applyTheme();
  renderTopBars();
  const mainEl = document.getElementById("main-content");
  if (state.tab === "today") mainEl.innerHTML = renderTodayTab();
  else if (state.tab === "diagnose") mainEl.innerHTML = renderDiagnoseTab();
  else if (state.tab === "account") mainEl.innerHTML = renderAccountTab();
  else mainEl.innerHTML = renderVerifyTab();

  document.querySelectorAll("#bottom-nav .nav-btn").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.tab === state.tab);
  });
}

function openGuideModal() {
  openModal(`
    <div class="card-header"><span class="card-title">A股开源看盘助手 · 使用说明</span><button class="icon-btn" id="modal-close" type="button">关闭</button></div>
    <div class="guide-step"><strong>一、这工具是怎么更新的？（为什么时间不是每秒跳）</strong><br/>这不是每秒闪动的行情软件，而是云端机器人按固定节点自动拉数据、算规则并推到页面：交易日 <strong>08:30 盘前、09:26 竞价、11:35 午间、14:30 尾盘、20:30 收盘总结</strong> 负责全量行情与选股；盘中 <strong>10:15 / 13:30</strong> 及 <strong>周末每天 4 次（09/13/17/21 点）</strong> 单独刷新核心快讯与多空量化分析，不会冲掉周五收盘复盘。</div>
    <div class="guide-step"><strong>二、实操 4 步走</strong><br/>
      1. <strong>顶部填本金</strong>：填你准备拿来炒股的金额（只存在你手机本地浏览器，绝不上传），点“确认重算”。<br/>
      2. <strong>右上角调参数</strong>：点“设置”可改券商佣金、是否“免5”、最多持仓 1 只还是 2 只、对标哪个大盘指数，以及是否开启午盘操作。<br/>
      3. <strong>11:35 午盘 + 14:30 尾盘双引擎操作</strong>：11:35 午盘按更严防骗炮门槛（情绪 58–82、低炸板率、站稳分时均价、无长上影、得分 ≥ 76）找主线启动，给出 13:00 午后挂单条件单并同步检查老持仓卖出；若午盘没买满，14:30 尾盘再补齐剩余仓位。不方便午休看盘可在“设置”一键关闭午盘操作。<br/>
      4. <strong>一键模拟记账</strong>：点建议下的“+ 记入我的模拟账”，晚上 20:30 收盘后系统会自动按真实成交规则结算你的模拟盈亏和净值（回撤超 15% 自动熔断停买；四指数全破 60 日线深熊自动升级需 3/4 站上 20 日线才开新仓）。</div>
    <div class="guide-step"><strong>三、底部 4 个页面分别看什么</strong><br/>
      · <strong>今日</strong>：当前时段结论、大盘情绪分、热门主线与龙虎榜、买卖建议 / 观察股与量化快讯。<br/>
      · <strong>诊股</strong>：输入任意 6 位股票代码，手机直连行情/K线/排雷/龙虎榜，按实盘 100% 同源模型做打分体检并算好条件单与可买股数。<br/>
      · <strong>账本</strong>：你自己的本地模拟持仓、止损止盈线、交易流水、追加/转出本金与 JSON 导出备份。<br/>
      · <strong>验证</strong>：包含「前向模拟验证」（公开策略长期单位净值曲线、分版本全期指标与近 60 天回看，达到最低统计样本门槛前始终标注【未验证】）与「历史回测」（填任意本金与起止日期，默认次日开盘买卖，手机本地按月分片秒跑离线日线代理压测）。</div>
    <div class="guide-step"><strong>四、选股硬边界</strong><br/>只选沪深主板（60、00 开头），绝不推创业板(30)、科创板(68)、北交所；自动剔除 ST、次新(&lt;60交易日)、停牌、低成交、近期减持/解禁/立案/预亏股。</div>
  `);
}

function openSettingsModal() {
  const s = state.settings;
  const benchMeta = state.manifest?.benchmarks_meta || {};
  openModal(`
    <div class="card-header"><span class="card-title">个人交易参数设置</span><button class="icon-btn" id="modal-close" type="button">关闭</button></div>
    <form id="settings-form">
      <div class="field">
        <label>对比基准指数</label>
        <select name="benchmark">
          ${eng.BENCHMARK_CODES.map(c => `<option value="${c}" ${c === s.benchmark ? "selected" : ""}>${esc(benchMeta[c]?.name || c)}</option>`).join("")}
        </select>
      </div>
      <div class="field">
        <label>券商佣金费率（如 0.0005=万5，0.00025=万2.5）</label>
        <input name="commissionRate" type="number" step="0.00005" min="0" max="0.003" value="${s.commissionRate}" />
      </div>
      <div class="field">
        <label class="row-inline"><input name="free5" type="checkbox" style="width:auto;" ${s.commissionMin <= 0 ? "checked" : ""} /> <span>我的券商已开通“免5”（取消单笔最低5元佣金）</span></label>
      </div>
      <div class="field">
        <label>最多同时持仓只数</label>
        <select name="maxPositions">
          <option value="2" ${s.maxPositions === 2 ? "selected" : ""}>最多 2 只（默认）</option>
          <option value="1" ${s.maxPositions === 1 ? "selected" : ""}>最多 1 只（单仓集中）</option>
        </select>
      </div>
      <div class="field">
        <label class="row-inline"><input name="enableMiddayTrading" type="checkbox" style="width:auto;" ${s.enableMiddayTrading !== false ? "checked" : ""} /> <span>开启 11:35 午盘操作建议（严门槛防骗炮，关闭后仅 14:30 尾盘出手）</span></label>
      </div>
      <button class="btn btn-primary" style="width:100%;" type="submit">保存并立刻重算</button>
    </form>
  `);
}

function openManualBuyModal(prefill = {}) {
  const today = state.manifest?.latest_trade_date || new Date().toISOString().slice(0, 10);
  openModal(`
    <div class="card-header"><span class="card-title">${prefill.title || "补录实盘买入 / 新增持仓"}</span><button class="icon-btn" id="modal-close" type="button">关闭</button></div>
    <form id="manual-buy-form">
      <div class="field"><label>6位股票代码</label><input name="code" required maxlength="6" value="${esc(prefill.code || "")}" /></div>
      <div class="field"><label>股票名称</label><input name="name" value="${esc(prefill.name || "")}" /></div>
      <div class="field"><label>股数（100整数倍）</label><input name="shares" type="number" step="100" min="100" required value="${esc(prefill.shares || 100)}" /></div>
      <div class="field"><label>实际买入价（元）</label><input name="price" type="number" step="0.01" min="0.01" required value="${esc(prefill.price || "")}" /></div>
      <div class="field"><label>止损价 · 留空默认-5%</label><input name="stopLoss" type="number" step="0.01" value="${esc(prefill.stopLoss || "")}" /></div>
      <div class="field"><label>止盈价 · 留空启用移动止盈</label><input name="takeProfit" type="number" step="0.01" value="${esc(prefill.takeProfit || "")}" /></div>
      <input type="hidden" name="boardCode" value="${esc(prefill.boardCode || "")}" />
      <input type="hidden" name="boardName" value="${esc(prefill.boardName || "")}" />
      <input type="hidden" name="buyDate" value="${esc(prefill.buyDate || today)}" />
      <button class="btn btn-primary" style="width:100%;" type="submit">确认记入我的模拟账</button>
    </form>
  `);
}

function wireEvents() {
  document.getElementById("btn-guide")?.addEventListener("click", openGuideModal);
  document.getElementById("btn-refresh").addEventListener("click", async () => {
    const btn = document.getElementById("btn-refresh");
    if (btn) btn.textContent = "同步中";
    try {
      await loadAllData({ markSeen: true });
      const ts = getLatestManifestTs(state.manifest).slice(5, 16) || "--";
      state.refreshNotice = `已同步最新云端数据（${ts}）`;
      renderTopBars();
      setTimeout(() => {
        state.refreshNotice = "";
        renderTopBars();
      }, 4500);
    } catch (err) {
      alert(`刷新失败：${err.message}`);
    } finally {
      if (btn) btn.textContent = "刷新";
    }
  });
  document.getElementById("btn-theme").addEventListener("click", () => {
    state.settings.theme = state.settings.theme === "dark" ? "light" : "dark";
    st.saveUserSettings(null, state.settings);
    renderAll();
  });
  document.getElementById("btn-settings").addEventListener("click", openSettingsModal);

  document.getElementById("bottom-nav").addEventListener("click", async e => {
    const btn = e.target.closest(".nav-btn");
    if (!btn) return;
    state.tab = btn.dataset.tab;
    if (state.tab === "diagnose") {
      ensureStocksIndexLoaded();
    }
    if (state.tab === "verify" && state.verifySubTab === "backtest") {
      renderAll();
      ensureBacktestIndexLoaded({ autoRun: true });
      return;
    }
    if (state.tab === "verify" && state.selectedHistoryDate && !state.selectedHistoryDoc) {
      try {
        state.selectedHistoryDoc = await fetchJson(`./data/history/${state.selectedHistoryDate}.json`);
      } catch {
        state.selectedHistoryDoc = null;
      }
    }
    renderAll();
  });

  document.body.addEventListener("input", e => {
    const t = e.target;
    if (t.id === "diagnose-code-input") {
      state.diagnoseCodeInput = t.value;
      updateDiagnoseSuggestDropdown(t.value);
      return;
    }
    if (!state.backtestForm) return;
    if (t.id === "backtest-capital-input") {
      state.backtestForm.capital = t.value;
      const userCap = state.account && Number(state.account.initialCapital) > 0 ? Number(state.account.initialCapital) : null;
      const curNum = Number(t.value);
      state.backtestCapitalCustomized = !(userCap !== null && Number.isFinite(curNum) && Math.abs(curNum - userCap) < 0.005);
    } else if (t.id === "backtest-rate-input") {
      state.backtestForm.commissionRate = t.value;
    }
  });

  document.body.addEventListener(
    "toggle",
    e => {
      if (e.target && e.target.id === "backtest-advanced") {
        state.backtestAdvancedOpen = Boolean(e.target.open);
      } else if (e.target && e.target.classList?.contains("news-raw-details")) {
        const key = e.target.dataset?.newsKey;
        if (key) {
          if (e.target.open) state.expandedNewsIds[key] = true;
          else delete state.expandedNewsIds[key];
        }
      }
    },
    true
  );

  document.body.addEventListener("focusin", e => {
    if (e.target && e.target.id === "diagnose-code-input") {
      ensureStocksIndexLoaded({ force: true });
      if (String(e.target.value || "").trim()) {
        updateDiagnoseSuggestDropdown(e.target.value);
      }
      return;
    }
    if (state.tab === "diagnose" && !e.target?.closest?.(".diag-search-wrap")) {
      closeDiagnoseSuggestDropdown();
    }
  });

  document.body.addEventListener("keydown", e => {
    if (!e.target || e.target.id !== "diagnose-code-input") return;
    const matches = state.diagnoseSuggestMatches || [];
    const box = document.getElementById("diag-suggest-box");
    const isOpen = Boolean(box && !box.hidden && matches.length > 0);
    if (e.key === "Escape") {
      closeDiagnoseSuggestDropdown();
      return;
    }
    if (!isOpen) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      state.diagnoseSuggestIdx = (state.diagnoseSuggestIdx + 1) % matches.length;
      updateDiagnoseSuggestDropdown(e.target.value, { keepIndex: true, scrollActive: true });
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      state.diagnoseSuggestIdx = (state.diagnoseSuggestIdx - 1 + matches.length) % matches.length;
      updateDiagnoseSuggestDropdown(e.target.value, { keepIndex: true, scrollActive: true });
    } else if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229 && state.diagnoseSuggestIdx >= 0 && matches[state.diagnoseSuggestIdx]) {
      e.preventDefault();
      const picked = matches[state.diagnoseSuggestIdx];
      runStockDiagnosis(picked.code, { displayLabel: picked.name });
    }
  });

  document.body.addEventListener("click", async e => {
    const target = e.target;
    if (state.tab === "diagnose" && !target.closest?.(".diag-search-wrap")) {
      closeDiagnoseSuggestDropdown();
    }

    const suggestBtn = target.closest?.("[data-suggest-code]");
    if (suggestBtn && suggestBtn.dataset.suggestCode) {
      await runStockDiagnosis(suggestBtn.dataset.suggestCode, {
        displayLabel: suggestBtn.dataset.suggestName || "",
      });
      return;
    }

    if (target.id === "btn-diag-clear" || target.closest?.("#btn-diag-clear")) {
      state.diagnoseCodeInput = "";
      closeDiagnoseSuggestDropdown();
      const inp = document.getElementById("diagnose-code-input");
      if (inp) {
        inp.value = "";
        inp.focus();
      }
      const clearBtn = document.getElementById("btn-diag-clear");
      if (clearBtn) clearBtn.hidden = true;
      return;
    }

    if (target.id === "btn-diag-clear-history" || target.closest?.("#btn-diag-clear-history")) {
      state.diagnoseHistory = [];
      st.saveDiagnoseHistory(null, []);
      renderAll();
      return;
    }
    const subTabBtn = target.closest?.("[data-verify-subtab]");
    if (subTabBtn) {
      const nextSub = subTabBtn.dataset.verifySubtab === "backtest" ? "backtest" : "live";
      if (state.verifySubTab !== nextSub) {
        state.verifySubTab = nextSub;
        renderAll();
        if (nextSub === "backtest") {
          ensureBacktestIndexLoaded({ autoRun: true });
        }
      }
      return;
    }

    const btPresetBtn = target.closest?.("[data-bt-preset]");
    if (btPresetBtn && state.backtestIndex) {
      initBacktestFormIfNeeded(state.backtestIndex);
      const preset = btPresetBtn.dataset.btPreset;
      state.backtestForm.preset = preset;
      const r = bt.resolveBacktestDateRange(state.backtestIndex, { preset });
      if (r.ok) {
        state.backtestForm.startDate = r.startDate;
        state.backtestForm.endDate = r.endDate;
      }
      if (String(state.backtestForm.capital || "").trim()) {
        await runLocalBacktest({ resetShowAll: true, userTriggered: true });
      } else {
        renderAll();
      }
      return;
    }

    const btCapBtn = target.closest?.("[data-bt-cap]");
    if (btCapBtn) {
      initBacktestFormIfNeeded(state.backtestIndex);
      state.backtestForm.capital = String(btCapBtn.dataset.btCap || "");
      state.backtestCapitalCustomized = btCapBtn.dataset.btCapUser !== "1";
      await runLocalBacktest({ resetShowAll: true, userTriggered: true });
      return;
    }

    if (target.id === "btn-bt-sync-settings") {
      syncBacktestFormFromAccountSettings({ overwriteCapital: true });
      initBacktestFormIfNeeded(state.backtestIndex);
      if (!state.backtestSyncNotice && state.account && Number(state.account.initialCapital) > 0) {
        state.backtestSyncNotice = "已同步当前账户本金与参数";
      }
      if (String(state.backtestForm.capital || "").trim()) {
        await runLocalBacktest({ resetShowAll: true, userTriggered: true });
      } else {
        renderAll();
      }
      return;
    }

    if (target.id === "btn-bt-retry") {
      await ensureBacktestIndexLoaded({ autoRun: true, forceReloadIndex: true });
      return;
    }

    if (target.id === "btn-bt-toggle-trades") {
      state.backtestShowAllTrades = !state.backtestShowAllTrades;
      renderAll();
      return;
    }

    if (target.id === "btn-today-toggle-boards") {
      state.todayShowAllBoards = !state.todayShowAllBoards;
      renderAll();
      return;
    }

    const newsFilterBtn = target.closest?.("[data-news-filter]");
    if (newsFilterBtn) {
      const nextF = newsFilterBtn.dataset.newsFilter;
      if (nextF && state.newsFilter !== nextF) {
        state.newsFilter = nextF;
        renderAll();
      }
      return;
    }

    const diagModeBtn = target.closest?.("[data-diag-mode]");
    if (diagModeBtn) {
      const nextMode = diagModeBtn.dataset.diagMode === "midday" ? "midday" : "close";
      if (state.diagnoseMode !== nextMode) {
        state.diagnoseMode = nextMode;
        if (state.diagnoseRawData) {
          recomputeDiagnoseResultIfLoaded();
        }
        renderAll();
      }
      return;
    }

    const diagChipBtn = target.closest?.("[data-diag-code]");
    if (diagChipBtn && diagChipBtn.dataset.diagCode) {
      await runStockDiagnosis(diagChipBtn.dataset.diagCode);
      return;
    }

    const inlineDiagBtn = target.closest?.("[data-diagnose-code]");
    if (inlineDiagBtn && inlineDiagBtn.dataset.diagnoseCode) {
      const srcMode = getActiveCard()?.slot === "midday" ? "midday" : "close";
      state.tab = "diagnose";
      window.scrollTo({ top: 0, behavior: "smooth" });
      await runStockDiagnosis(inlineDiagBtn.dataset.diagnoseCode, { mode: srcMode });
      return;
    }

    const gotoTabBtn = target.closest?.("[data-goto-tab]");
    if (gotoTabBtn && gotoTabBtn.dataset.gotoTab) {
      state.tab = gotoTabBtn.dataset.gotoTab;
      if (state.tab === "verify" && state.selectedHistoryDate && !state.selectedHistoryDoc) {
        try {
          state.selectedHistoryDoc = await fetchJson(`./data/history/${state.selectedHistoryDate}.json`);
        } catch {
          state.selectedHistoryDoc = null;
        }
      }
      renderAll();
      window.scrollTo({ top: 0, behavior: "smooth" });
      return;
    }

    const tradeViewBtn = target.closest?.("[data-bt-trade-view]");
    if (tradeViewBtn) {
      const nextMode = tradeViewBtn.dataset.btTradeView === "raw" ? "raw" : "rounds";
      if (state.backtestTradeViewMode !== nextMode) {
        state.backtestTradeViewMode = nextMode;
        state.backtestShowAllTrades = false;
        renderAll();
      }
      return;
    }

    if (target.id === "modal-close" || target.id === "modal-backdrop") {
      closeModal();
      return;
    }
    if (target.id === "btn-dismiss-guide") {
      state.guideDismissed = true;
      st.setGuideDismissed(null, true);
      renderAll();
      return;
    }
    if (target.id === "btn-open-full-guide") {
      openGuideModal();
      return;
    }
    if (target.id === "btn-apply-refresh") {
      await loadAllData({ markSeen: true });
      return;
    }
    if (target.id === "btn-edit-cap") {
      state.editingCapital = true;
      renderTopBars();
      return;
    }
    if (target.id === "btn-cancel-cap") {
      state.editingCapital = false;
      renderTopBars();
      return;
    }
    if (target.id === "btn-focus-capital") {
      state.editingCapital = true;
      renderTopBars();
      document.getElementById("capital-input")?.focus();
      return;
    }

    const pill = target.closest(".pill");
    if (pill && pill.dataset.slot) {
      state.selectedSlot = pill.dataset.slot;
      state.todayShowAllBoards = false;
      state.hasUnreadUpdate = false;
      const latestTs = getLatestManifestTs(state.manifest);
      if (latestTs) {
        state.lastSeenUpdatedAt = latestTs;
        st.setLastSeenUpdatedAt(null, state.lastSeenUpdatedAt);
      }
      renderAll();
      return;
    }

    const action = target.dataset?.action;
    if (action === "confirm-buy" || action === "manual-buy-prefill") {
      const card = getActiveCard();
      const evalRes = eng.evaluateUserSignals({
        slot: card?.slot || "close_decision",
        latestData: card || {},
        trackedQuotes: state.trackedQuotes,
        localAccount: state.account,
        userSettings: state.settings,
      });
      const sig = evalRes.buySignals.find(s => s.code === target.dataset.code);
      if (!sig || !state.account) return;

      if (action === "manual-buy-prefill" || evalRes.postCutoffMode) {
        openManualBuyModal({
          title: evalRes.postCutoffMode ? "补录实盘买入（已过尾盘截止）" : "按实盘价记入我的模拟账",
          code: sig.code,
          name: sig.name,
          shares: sig.shares,
          price: sig.ref_price,
          stopLoss: sig.stop_loss,
          takeProfit: Number(sig.take_profit) > 0 ? sig.take_profit : "",
          boardCode: sig.board_code,
          boardName: sig.board_name,
          buyDate: card.target_trade_date,
        });
      } else {
        const nowBjStr = new Date().toLocaleTimeString("en-GB", { timeZone: "Asia/Shanghai", hour12: false });
        const slotKey = card.slot || "close_decision";
        const confirmCutoff = slotKey === "midday" ? "12:55:00" : "14:45:00";
        if (nowBjStr > confirmCutoff && !evalRes.postCutoffMode) {
          alert(`当前已过${slotKey === "midday" ? "午盘 12:55" : "尾盘 14:45"}确认截止线，无法挂模拟买单。`);
          return;
        }
        const sigVisible = String(card.published_at_bj || card.run_time_bj || "").slice(-8) || nowBjStr;
        const orderId = `${card.target_trade_date}:BUY:${sig.code}:${slotKey}:${Date.now()}`;
        state.account = eng.queuePendingOrder(state.account, {
          orderId,
          tradeDate: card.target_trade_date,
          sourceSlot: slotKey,
          side: "BUY",
          code: sig.code,
          name: sig.name,
          boardCode: sig.board_code,
          boardName: sig.board_name,
          score: sig.score,
          ma5: sig.ma5,
          shares: sig.shares,
          refPrice: sig.ref_price,
          maxBuyPrice: sig.max_buy_price,
          stopLoss: sig.stop_loss,
          takeProfit: sig.take_profit,
          signalTimeBj: String(card.compute_done_time_bj || card.run_time_bj || "").slice(-8),
          signalVisibleTimeBj: sigVisible,
          confirmedAtBj: nowBjStr,
          reason: sig.reason,
        });
        st.saveLocalAccount(null, state.account);
        alert(`已将 ${sig.name}(${sig.code}) ${sig.shares}股 加入今日${slotKey === "midday" ? "午盘" : "尾盘"}模拟挂单（确认时刻 ${nowBjStr}），20:30 按确认后首个完整分钟模拟结算。`);
        renderAll();
      }
      return;
    }

    if (action === "confirm-sell") {
      const card = getActiveCard();
      try {
        const sellDate = String(card?.target_trade_date || state.manifest?.latest_trade_date || "");
        const code = String(target.dataset.code || "").trim().slice(-6);
        state.account = eng.unlockPositionsForTradingDay(state.account, sellDate);
        const availSell = eng.getAvailableSellableShares(state.account, code);
        if (availSell <= 0) {
          throw new Error("T+1 限制：当前无可用可卖股数（当日买入次日可卖或已有活跃卖单占用）");
        }
        const nowBjStr = new Date().toLocaleTimeString("en-GB", { timeZone: "Asia/Shanghai", hour12: false });
        const slotKey = card?.slot === "midday" ? "midday" : "close_decision";
        const sigVisible = String(card?.published_at_bj || card?.run_time_bj || "").slice(-8) || nowBjStr;
        const orderId = `${sellDate}:SELL:${code}:${slotKey}:${Date.now()}`;
        state.account = eng.queuePendingOrder(state.account, {
          orderId,
          tradeDate: sellDate,
          sourceSlot: slotKey,
          side: "SELL",
          code,
          shares: availSell,
          refPrice: Number(target.dataset.price),
          signalVisibleTimeBj: sigVisible,
          confirmedAtBj: nowBjStr,
          reason: target.dataset.reason || (slotKey === "midday" ? "确认11:35午盘卖出提示" : "确认14:30尾盘卖出提示"),
        });
        st.saveLocalAccount(null, state.account);
        alert(`已挂出 ${code} ${availSell}股 ${slotKey === "midday" ? "午盘" : "尾盘"}模拟卖单（确认时刻 ${nowBjStr}），20:30 盘后按确认后分钟线模拟结算；如需按真实券商成交价记账请用“账户”页手工补录。`);
        renderAll();
      } catch (err) {
        alert(err.message);
      }
      return;
    }

    if (action === "reset-account") {
      if (!state.account) return;
      const warn =
        state.account.positions.length > 0
          ? "当前仍有持仓！重置账本将清空全部持仓、交易流水、历史净值与熔断状态，确定要重新开始吗？"
          : "重置账本将清空交易流水、历史净值与熔断状态，确定要重新填写初始本金吗？";
      if (!confirm(warn)) return;
      const val = prompt("请输入新的初始本金（元）：", String(state.account.initialCapital || ""));
      if (val === null) return;
      const valid = eng.validateCapitalInput(val);
      if (!valid.ok) {
        alert(valid.error);
        return;
      }
      const asOf = state.manifest?.latest_trade_date || new Date().toISOString().slice(0, 10);
      const latestSettled = [...(state.manifest?.settled_dates || [])].sort().pop() || "";
      state.account = eng.initLocalAccount(valid.value, asOf, latestSettled);
      st.saveLocalAccount(null, state.account);
      state.editingCapital = false;
      syncBacktestCapitalWithUserAccount({ force: true, autoRerunIfVisible: true });
      renderAll();
      return;
    }

    if (action === "cancel-pending") {
      state.account.pendingOrders = (state.account.pendingOrders || []).filter(o => o.code !== target.dataset.code);
      st.saveLocalAccount(null, state.account);
      renderAll();
      return;
    }

    if (action === "manual-update-price") {
      const val = prompt("请输入最新收盘价或现价（元）：");
      if (!val) return;
      try {
        state.account = eng.updateManualPositionPrice(state.account, target.dataset.code, val);
        st.saveLocalAccount(null, state.account);
        renderAll();
      } catch (err) {
        alert(err.message);
      }
      return;
    }

    if (action === "manual-sell-modal") {
      const val = prompt("请输入实际卖出价（元）：");
      if (!val) return;
      try {
        state.account = eng.applyManualSell(
          state.account,
          { code: target.dataset.code, price: Number(val), sellDate: state.manifest?.latest_trade_date },
          getEffectiveFees()
        );
        st.saveLocalAccount(null, state.account);
        renderAll();
      } catch (err) {
        alert(err.message);
      }
      return;
    }

    if (target.id === "btn-deposit") {
      const val = prompt("请输入追加本金金额（元，按份额法记账不扭曲净值）：");
      if (!val) return;
      try {
        state.account = eng.applyDeposit(state.account, val, state.manifest?.latest_trade_date || "");
        st.saveLocalAccount(null, state.account);
        syncBacktestCapitalWithUserAccount({ force: true, autoRerunIfVisible: true });
        renderAll();
      } catch (err) {
        alert(err.message);
      }
      return;
    }

    if (target.id === "btn-withdraw") {
      const val = prompt("请输入转出金额（元）：");
      if (!val) return;
      try {
        state.account = eng.applyWithdraw(state.account, val, state.manifest?.latest_trade_date || "");
        st.saveLocalAccount(null, state.account);
        syncBacktestCapitalWithUserAccount({ force: true, autoRerunIfVisible: true });
        renderAll();
      } catch (err) {
        alert(err.message);
      }
      return;
    }

    if (target.id === "btn-manual-add") {
      openManualBuyModal({ title: "手动录入实盘持仓" });
      return;
    }

    if (target.id === "btn-unlock-dd") {
      const reason = prompt("请输入人工复盘说明以解除 15% 回撤熔断：");
      if (!reason) return;
      try {
        state.account = eng.applyUnlockDrawdown(state.account, reason, state.manifest?.latest_trade_date || "");
        st.saveLocalAccount(null, state.account);
        renderAll();
      } catch (err) {
        alert(err.message);
      }
      return;
    }

    if (target.id === "btn-export-backup") {
      const txt = st.exportBackupJson({ settings: state.settings, account: state.account });
      const blob = new Blob([txt], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `ashare-backup-${state.manifest?.latest_trade_date || "local"}.json`;
      a.click();
      URL.revokeObjectURL(url);
      return;
    }

    if (target.id === "btn-import-backup") {
      openModal(`
        <div class="card-header"><span class="card-title">导入本地账本备份 JSON</span><button class="icon-btn" id="modal-close" type="button">关闭</button></div>
        <form id="import-backup-form">
          <div class="field"><label>粘贴导出的 JSON 内容</label><textarea name="raw" rows="8" placeholder='{"app":"ashare-open-source-pwa",...}'></textarea></div>
          <button class="btn btn-primary" style="width:100%;" type="submit">校验并恢复</button>
        </form>
      `);
    }
  });

  document.body.addEventListener("change", async e => {
    const id = e.target.id;
    if (id === "verify-bench-select") {
      state.settings.benchmark = e.target.value;
      st.saveUserSettings(null, state.settings);
      renderAll();
    } else if (id === "history-date-select") {
      state.selectedHistoryDate = e.target.value;
      try {
        state.selectedHistoryDoc = await fetchJson(`./data/history/${state.selectedHistoryDate}.json`);
      } catch {
        state.selectedHistoryDoc = null;
      }
      renderAll();
    } else if (
      id === "backtest-start-date" ||
      id === "backtest-end-date" ||
      id === "backtest-bench-select" ||
      id === "backtest-entry-select" ||
      id === "backtest-exit-select" ||
      id === "backtest-free5" ||
      id === "backtest-maxpos-select" ||
      id === "backtest-drawdown-select"
    ) {
      // Explicitly excludes <input type="number"> so tapping between capital & commission never loses focus!
      initBacktestFormIfNeeded(state.backtestIndex);
      if (id === "backtest-start-date") {
        state.backtestForm.startDate = e.target.value;
        state.backtestForm.preset = "custom";
      } else if (id === "backtest-end-date") {
        state.backtestForm.endDate = e.target.value;
        state.backtestForm.preset = "custom";
      } else if (id === "backtest-bench-select") {
        state.backtestForm.benchmark = e.target.value;
      } else if (id === "backtest-entry-select") {
        state.backtestForm.entryMode = e.target.value === "close_t" ? "close_t" : "open_t1";
      } else if (id === "backtest-exit-select") {
        state.backtestForm.exitMode = e.target.value === "close_t" ? "close_t" : "open_t1";
      } else if (id === "backtest-free5") {
        state.backtestForm.free5 = Boolean(e.target.checked);
      } else if (id === "backtest-maxpos-select") {
        state.backtestForm.maxPositions = Number(e.target.value) === 1 ? 1 : 2;
      } else if (id === "backtest-drawdown-select") {
        state.backtestForm.drawdownMode = e.target.value === "lock" ? "lock" : e.target.value === "off" ? "off" : "cooldown";
      }
      if (String(state.backtestForm.capital || "").trim()) {
        await runLocalBacktest({ resetShowAll: true, userTriggered: true });
      } else {
        renderAll();
      }
    }
  });

  document.body.addEventListener("submit", async e => {
    if (e.target.id === "diagnose-form") {
      e.preventDefault();
      const inputEl = document.getElementById("diagnose-code-input");
      const raw = inputEl ? inputEl.value : state.diagnoseCodeInput;
      await runStockDiagnosis(raw);
      return;
    }

    if (e.target.id === "backtest-form") {
      e.preventDefault();
      initBacktestFormIfNeeded(state.backtestIndex);
      const capEl = document.getElementById("backtest-capital-input");
      const rateEl = document.getElementById("backtest-rate-input");
      const startEl = document.getElementById("backtest-start-date");
      const endEl = document.getElementById("backtest-end-date");
      if (capEl) state.backtestForm.capital = capEl.value;
      if (rateEl) state.backtestForm.commissionRate = rateEl.value;
      if (startEl && startEl.value) state.backtestForm.startDate = startEl.value;
      if (endEl && endEl.value) state.backtestForm.endDate = endEl.value;
      await runLocalBacktest({ resetShowAll: true, userTriggered: true });
      return;
    }

    if (e.target.id === "capital-form") {
      e.preventDefault();
      const raw = document.getElementById("capital-input")?.value;
      const valid = eng.validateCapitalInput(raw);
      if (!valid.ok) {
        alert(valid.error);
        return;
      }
      const asOf = state.manifest?.latest_trade_date || new Date().toISOString().slice(0, 10);
      const latestSettled = [...(state.manifest?.settled_dates || [])].sort().pop() || "";
      if (!state.account) {
        state.account = eng.initLocalAccount(valid.value, asOf, latestSettled);
      } else {
        const diff = eng.roundHalfUp(valid.value - state.account.initialCapital, 2);
        if (diff > 0) state.account = eng.applyDeposit(state.account, diff, asOf, "修改本金追加");
        else if (diff < 0) {
          try {
            state.account = eng.applyWithdraw(state.account, -diff, asOf, "修改本金转出");
          } catch (err) {
            alert(err.message);
            return;
          }
        }
      }
      st.saveLocalAccount(null, state.account);
      state.editingCapital = false;
      syncBacktestCapitalWithUserAccount({ force: true, autoRerunIfVisible: true });
      renderAll();
      return;
    }

    if (e.target.id === "settings-form") {
      e.preventDefault();
      const fd = new FormData(e.target);
      state.settings = {
        ...state.settings,
        benchmark: String(fd.get("benchmark") || "000001"),
        commissionRate: Math.max(0, Number(fd.get("commissionRate") || 0.0005)),
        commissionMin: fd.get("free5") ? 0 : 5.0,
        maxPositions: Number(fd.get("maxPositions")) === 1 ? 1 : 2,
        enableMiddayTrading: Boolean(fd.get("enableMiddayTrading")),
      };
      st.saveUserSettings(null, state.settings);
      closeModal();
      renderAll();
      return;
    }

    if (e.target.id === "manual-buy-form") {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        state.account = eng.applyManualBuy(
          state.account,
          {
            code: fd.get("code"),
            name: fd.get("name"),
            shares: Number(fd.get("shares")),
            price: Number(fd.get("price")),
            stopLoss: Number(fd.get("stopLoss") || 0),
            takeProfit: Number(fd.get("takeProfit") || 0),
            boardCode: fd.get("boardCode"),
            boardName: fd.get("boardName"),
            buyDate: fd.get("buyDate"),
          },
          getEffectiveFees()
        );
        st.saveLocalAccount(null, state.account);
        closeModal();
        renderAll();
      } catch (err) {
        alert(err.message);
      }
      return;
    }

    if (e.target.id === "import-backup-form") {
      e.preventDefault();
      const raw = new FormData(e.target).get("raw");
      const res = st.parseAndValidateBackupJson(raw);
      if (!res.ok) {
        alert(res.error);
        return;
      }
      if (res.account === null && state.account) {
        if (!confirm("该备份文件不含模拟账本，导入后将清空当前本地账本，确定继续吗？")) {
          return;
        }
      }
      state.settings = res.settings;
      state.account = res.account;
      st.saveUserSettings(null, state.settings);
      st.saveLocalAccount(null, state.account);
      closeModal();
      await runMultiDayCatchup();
      syncBacktestCapitalWithUserAccount({ force: true, autoRerunIfVisible: true });
      renderAll();
    }
  });
}

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("./sw.js").catch(() => {});
}

applyTheme();
wireEvents();
loadAllData({ markSeen: true }).catch(err => {
  document.getElementById("main-content").innerHTML = `<div class="card"><div class="card-title up">数据加载失败</div><div class="signal-foot">${esc(err.message)}</div></div>`;
});
setInterval(pollForUpdates, 90000);
setInterval(updateTopbarMetaText, 30000);
