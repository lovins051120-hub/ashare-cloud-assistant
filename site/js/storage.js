/**
 * Versioned localStorage persistence and safe JSON backup import/export for the mobile PWA.
 * All personal capital & holdings remain strictly in the user's own browser.
 */

export const STORAGE_KEYS = Object.freeze({
  SETTINGS: "ashare_oss_user_settings_v1",
  ACCOUNT: "ashare_oss_local_account_v1",
  LAST_SEEN: "ashare_oss_last_seen_updated_v1",
});

export const DEFAULT_USER_SETTINGS = Object.freeze({
  schemaVersion: 1,
  theme: "light",
  benchmark: "000001",
  commissionRate: 0.0005,
  commissionMin: 5.0,
  maxPositions: 2,
});

function getStore(storage) {
  if (storage) return storage;
  if (typeof globalThis !== "undefined" && globalThis.localStorage) {
    return globalThis.localStorage;
  }
  return null;
}

export function loadUserSettings(storage) {
  const store = getStore(storage);
  if (!store) return { ...DEFAULT_USER_SETTINGS };
  try {
    const raw = store.getItem(STORAGE_KEYS.SETTINGS);
    if (!raw) return { ...DEFAULT_USER_SETTINGS };
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return { ...DEFAULT_USER_SETTINGS };
    return {
      schemaVersion: 1,
      theme: parsed.theme === "dark" ? "dark" : "light",
      benchmark: ["000001", "000300", "399001", "399006", "000688"].includes(parsed.benchmark)
        ? parsed.benchmark
        : "000001",
      commissionRate:
        Number.isFinite(Number(parsed.commissionRate)) && Number(parsed.commissionRate) >= 0
          ? Number(parsed.commissionRate)
          : 0.0005,
      commissionMin:
        Number.isFinite(Number(parsed.commissionMin)) && Number(parsed.commissionMin) >= 0
          ? Number(parsed.commissionMin)
          : 5.0,
      maxPositions: Number(parsed.maxPositions) === 1 ? 1 : 2,
    };
  } catch {
    return { ...DEFAULT_USER_SETTINGS };
  }
}

export function saveUserSettings(storage, settings) {
  const store = getStore(storage);
  if (!store) return;
  store.setItem(STORAGE_KEYS.SETTINGS, JSON.stringify({ ...DEFAULT_USER_SETTINGS, ...settings, schemaVersion: 1 }));
}

export function isValidLocalAccount(obj) {
  if (!obj || typeof obj !== "object") return false;
  if (!Number.isFinite(Number(obj.initialCapital)) || Number(obj.initialCapital) <= 0) return false;
  if (!Number.isFinite(Number(obj.cash)) || Number(obj.cash) < 0) return false;
  if (!Number.isFinite(Number(obj.totalSharesUnits)) || Number(obj.totalSharesUnits) <= 0) return false;
  if (!Array.isArray(obj.positions)) return false;
  for (const p of obj.positions) {
    if (!p || typeof p !== "object" || !/^\d{6}$/.test(String(p.code || ""))) return false;
    if (!Number.isFinite(Number(p.shares)) || Number(p.shares) <= 0) return false;
  }
  return true;
}

export function loadLocalAccount(storage) {
  const store = getStore(storage);
  if (!store) return null;
  try {
    const raw = store.getItem(STORAGE_KEYS.ACCOUNT);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!isValidLocalAccount(parsed)) return null;
    return {
      schemaVersion: 1,
      createdDate: String(parsed.createdDate || parsed.asOfDate || ""),
      asOfDate: String(parsed.asOfDate || ""),
      lastSettledDate: String(parsed.lastSettledDate || parsed.asOfDate || ""),
      initialCapital: Number(parsed.initialCapital),
      cash: Number(parsed.cash),
      totalSharesUnits: Number(parsed.totalSharesUnits),
      unitNav: Number(parsed.unitNav || 1.0),
      peakUnitNav: Number(parsed.peakUnitNav || 1.0),
      currentDrawdownPct: Number(parsed.currentDrawdownPct || 0.0),
      buyPaused: Boolean(parsed.buyPaused),
      pauseReason: String(parsed.pauseReason || ""),
      unlockedAt: parsed.unlockedAt || null,
      benchmarkBaseCloses: parsed.benchmarkBaseCloses && typeof parsed.benchmarkBaseCloses === "object" ? parsed.benchmarkBaseCloses : {},
      positions: parsed.positions,
      pendingOrders: Array.isArray(parsed.pendingOrders) ? parsed.pendingOrders : [],
      trades: Array.isArray(parsed.trades) ? parsed.trades : [],
      navHistory: Array.isArray(parsed.navHistory) ? parsed.navHistory : [],
    };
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
      settings: parsed.settings && typeof parsed.settings === "object" ? { ...DEFAULT_USER_SETTINGS, ...parsed.settings } : { ...DEFAULT_USER_SETTINGS },
      account: parsed.account || null,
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
