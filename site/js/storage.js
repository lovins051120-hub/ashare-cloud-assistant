/**
 * Versioned localStorage persistence and safe JSON backup import/export for the mobile PWA.
 * All personal capital & holdings remain strictly in the user's own browser.
 */

export const STORAGE_KEYS = Object.freeze({
  SETTINGS: "ashare_oss_user_settings_v1",
  ACCOUNT: "ashare_oss_local_account_v1",
  LAST_SEEN: "ashare_oss_last_seen_updated_v1",
  GUIDE_DISMISSED: "ashare_oss_guide_dismissed_v1",
  DIAGNOSE_HISTORY: "ashare_oss_diagnose_history_v1",
});

export const DEFAULT_USER_SETTINGS = Object.freeze({
  schemaVersion: 1,
  theme: "light",
  benchmark: "000001",
  commissionRate: 0.0005,
  commissionMin: 5.0,
  maxPositions: 2,
  enableMiddayTrading: true,
});

function getStore(storage) {
  if (storage) return storage;
  if (typeof globalThis !== "undefined" && globalThis.localStorage) {
    return globalThis.localStorage;
  }
  return null;
}

function isFiniteNum(v) {
  return typeof v === "number" && Number.isFinite(v);
}

export function sanitizeSettings(parsed) {
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { ...DEFAULT_USER_SETTINGS };
  }
  const rate =
    isFiniteNum(parsed.commissionRate) && parsed.commissionRate >= 0 && parsed.commissionRate <= 0.01
      ? parsed.commissionRate
      : 0.0005;
  const minFee =
    isFiniteNum(parsed.commissionMin) && parsed.commissionMin >= 0 && parsed.commissionMin <= 100
      ? parsed.commissionMin
      : 5.0;
  return {
    schemaVersion: 1,
    theme: parsed.theme === "dark" ? "dark" : "light",
    benchmark: ["000001", "000300", "399001", "399006", "000688"].includes(parsed.benchmark)
      ? parsed.benchmark
      : "000001",
    commissionRate: rate,
    commissionMin: minFee,
    maxPositions: parsed.maxPositions === 1 ? 1 : 2,
    enableMiddayTrading: parsed.enableMiddayTrading !== false,
  };
}

export function loadUserSettings(storage) {
  const store = getStore(storage);
  if (!store) return { ...DEFAULT_USER_SETTINGS };
  try {
    const raw = store.getItem(STORAGE_KEYS.SETTINGS);
    if (!raw) return { ...DEFAULT_USER_SETTINGS };
    const parsed = JSON.parse(raw);
    return sanitizeSettings(parsed);
  } catch {
    return { ...DEFAULT_USER_SETTINGS };
  }
}

export function saveUserSettings(storage, settings) {
  const store = getStore(storage);
  if (!store) return;
  store.setItem(STORAGE_KEYS.SETTINGS, JSON.stringify(sanitizeSettings(settings)));
}

export function isValidLocalAccount(obj) {
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) return false;
  if (!isFiniteNum(obj.initialCapital) || obj.initialCapital <= 0) return false;
  if (!isFiniteNum(obj.cash) || obj.cash < 0) return false;
  if (!isFiniteNum(obj.totalSharesUnits) || obj.totalSharesUnits <= 0) return false;
  if (!Array.isArray(obj.positions)) return false;
  for (const p of obj.positions) {
    if (!p || typeof p !== "object" || !/^\d{6}$/.test(String(p.code || ""))) return false;
    if (!isFiniteNum(p.shares) || p.shares <= 0) return false;
    if (!isFiniteNum(p.avgCost) || p.avgCost <= 0) return false;
    if (!isFiniteNum(p.lastClose) || p.lastClose <= 0) return false;
  }
  return true;
}

const VALID_TRAILING_STAGES = new Set(["initial", "breakeven", "trailing_1", "trailing_2"]);

export function normalizeLocalAccount(parsed) {
  const unitNav = isFiniteNum(parsed.unitNav) && parsed.unitNav > 0 ? parsed.unitNav : 1.0;
  const peakUnitNav = isFiniteNum(parsed.peakUnitNav) && parsed.peakUnitNav > 0 ? parsed.peakUnitNav : unitNav;
  const rawAllTime = isFiniteNum(parsed.allTimePeakUnitNav) && parsed.allTimePeakUnitNav > 0 ? parsed.allTimePeakUnitNav : 0;
  const allTimePeakUnitNav = Number(Math.max(rawAllTime, peakUnitNav, unitNav).toFixed(6));
  const currentDrawdownPct =
    isFiniteNum(parsed.currentDrawdownPct) && parsed.currentDrawdownPct >= 0 ? parsed.currentDrawdownPct : 0.0;
  const globalDrawdownPct =
    isFiniteNum(parsed.globalDrawdownPct) && parsed.globalDrawdownPct >= 0
      ? parsed.globalDrawdownPct
      : allTimePeakUnitNav > 0
      ? Number(Math.max(0, (allTimePeakUnitNav - unitNav) / allTimePeakUnitNav).toFixed(6))
      : 0.0;
  const pauseTradingDays =
    isFiniteNum(parsed.pauseTradingDays) && parsed.pauseTradingDays >= 0 ? Math.floor(parsed.pauseTradingDays) : 0;
  const pauseEventsCount =
    isFiniteNum(parsed.pauseEventsCount) && parsed.pauseEventsCount >= 0 ? Math.floor(parsed.pauseEventsCount) : 0;
  const resumeEventsCount =
    isFiniteNum(parsed.resumeEventsCount) && parsed.resumeEventsCount >= 0 ? Math.floor(parsed.resumeEventsCount) : 0;

  return {
    schemaVersion: 1,
    createdDate: String(parsed.createdDate || parsed.asOfDate || ""),
    asOfDate: String(parsed.asOfDate || ""),
    lastSettledDate: typeof parsed.lastSettledDate === "string" ? parsed.lastSettledDate : "",
    initialCapital: Number(parsed.initialCapital),
    cash: Number(parsed.cash),
    totalSharesUnits: Number(parsed.totalSharesUnits),
    unitNav,
    peakUnitNav,
    allTimePeakUnitNav,
    currentDrawdownPct,
    globalDrawdownPct,
    buyPaused: Boolean(parsed.buyPaused),
    pauseReason: String(parsed.pauseReason || ""),
    pauseTradingDays,
    pauseEventsCount,
    resumeEventsCount,
    unlockedAt: parsed.unlockedAt || null,
    benchmarkBaseCloses:
      parsed.benchmarkBaseCloses && typeof parsed.benchmarkBaseCloses === "object" && !Array.isArray(parsed.benchmarkBaseCloses)
        ? parsed.benchmarkBaseCloses
        : {},
    positions: parsed.positions.map(p => {
      const avgCost = Number(p.avgCost);
      const lastClose = Number(p.lastClose);
      const peakPrice =
        isFiniteNum(p.peakPrice) && p.peakPrice > 0 ? Number(p.peakPrice) : Math.max(avgCost, lastClose);
      const trailingStage = VALID_TRAILING_STAGES.has(String(p.trailingStage || "")) ? String(p.trailingStage) : "initial";
      return {
        code: String(p.code),
        name: String(p.name || p.code),
        boardCode: String(p.boardCode || ""),
        boardName: String(p.boardName || ""),
        shares: Number(p.shares),
        sellableShares: isFiniteNum(p.sellableShares) && p.sellableShares >= 0 ? p.sellableShares : 0,
        avgCost,
        entryCostTotal:
          isFiniteNum(p.entryCostTotal) && p.entryCostTotal > 0
            ? Number(p.entryCostTotal)
            : Number((avgCost * Number(p.shares)).toFixed(2)),
        hadCorporateAction: Boolean(p.hadCorporateAction || p.lastExDivDate),
        buyDate: String(p.buyDate || parsed.asOfDate || ""),
        lastClose,
        peakPrice,
        trailingStage,
        stopLoss: isFiniteNum(p.stopLoss) && p.stopLoss >= 0 ? p.stopLoss : 0,
        takeProfit: isFiniteNum(p.takeProfit) && p.takeProfit >= 0 ? p.takeProfit : 0,
        lastExDivDate: String(p.lastExDivDate || ""),
        pendingSellRollover: Boolean(p.pendingSellRollover),
        rolloverReason: String(p.rolloverReason || ""),
        trackingStatus: String(p.trackingStatus || "tracked"),
      };
    }),
    pendingOrders: Array.isArray(parsed.pendingOrders)
      ? parsed.pendingOrders.map(o => ({
          ...o,
          sourceSlot: String(o?.sourceSlot || "close_decision"),
        }))
      : [],
    trades: Array.isArray(parsed.trades) ? parsed.trades : [],
    navHistory: Array.isArray(parsed.navHistory) ? parsed.navHistory : [],
  };
}

export function loadLocalAccount(storage) {
  const store = getStore(storage);
  if (!store) return null;
  try {
    const raw = store.getItem(STORAGE_KEYS.ACCOUNT);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!isValidLocalAccount(parsed)) return null;
    return normalizeLocalAccount(parsed);
  } catch {
    return null;
  }
}

export function saveLocalAccount(storage, account) {
  const store = getStore(storage);
  if (!store) return;
  if (account === null) {
    store.removeItem(STORAGE_KEYS.ACCOUNT);
    return;
  }
  if (!isValidLocalAccount(account)) {
    throw new Error("模拟账本数据结构异常，拒绝写入本地存储");
  }
  store.setItem(STORAGE_KEYS.ACCOUNT, JSON.stringify(account));
}

export function exportBackupJson({ settings, account }) {
  return JSON.stringify(
    {
      app: "ashare-open-source-pwa",
      schemaVersion: 1,
      exportedAt: new Date().toISOString(),
      settings: settings || DEFAULT_USER_SETTINGS,
      account: account || null,
    },
    null,
    2
  );
}

export function parseAndValidateBackupJson(rawText) {
  try {
    const parsed = JSON.parse(String(rawText || ""));
    if (!parsed || typeof parsed !== "object" || parsed.app !== "ashare-open-source-pwa") {
      return { ok: false, error: "备份文件格式不匹配，未修改当前账本" };
    }
    if (parsed.account !== null && !isValidLocalAccount(parsed.account)) {
      return { ok: false, error: "备份文件中的模拟账本字段残缺，已拒绝导入" };
    }
    return {
      ok: true,
      settings: sanitizeSettings(parsed.settings),
      account: parsed.account ? normalizeLocalAccount(parsed.account) : null,
      error: "",
    };
  } catch {
    return { ok: false, error: "不是合法的 JSON 备份文件，未修改当前账本" };
  }
}

export function getLastSeenUpdatedAt(storage) {
  const store = getStore(storage);
  if (!store) return "";
  try {
    return String(store.getItem(STORAGE_KEYS.LAST_SEEN) || "");
  } catch {
    return "";
  }
}

export function setLastSeenUpdatedAt(storage, ts) {
  const store = getStore(storage);
  if (!store) return;
  store.setItem(STORAGE_KEYS.LAST_SEEN, String(ts || ""));
}

export function isGuideDismissed(storage) {
  const store = getStore(storage);
  if (!store) return false;
  try {
    return store.getItem(STORAGE_KEYS.GUIDE_DISMISSED) === "1";
  } catch {
    return false;
  }
}

export function setGuideDismissed(storage, dismissed) {
  const store = getStore(storage);
  if (!store) return;
  store.setItem(STORAGE_KEYS.GUIDE_DISMISSED, dismissed ? "1" : "0");
}

export function loadDiagnoseHistory(storage) {
  const store = getStore(storage);
  if (!store) return [];
  try {
    const raw = store.getItem(STORAGE_KEYS.DIAGNOSE_HISTORY);
    const parsed = raw ? JSON.parse(raw) : [];
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter(it => it && /^\d{6}$/.test(String(it.code || "")))
      .slice(0, 10)
      .map(it => ({ code: String(it.code), name: String(it.name || it.code) }));
  } catch {
    return [];
  }
}

export function saveDiagnoseHistory(storage, items) {
  const store = getStore(storage);
  if (!store) return;
  const clean = (Array.isArray(items) ? items : [])
    .filter(it => it && /^\d{6}$/.test(String(it.code || "")))
    .slice(0, 10)
    .map(it => ({ code: String(it.code), name: String(it.name || it.code) }));
  store.setItem(STORAGE_KEYS.DIAGNOSE_HISTORY, JSON.stringify(clean));
}
