/**
 * Pure HTML template renderers for the Verify tab's segmented switcher & local historical backtest view.
 * Keeps UI labels clean (zero parenthetical clutter) and low-frequency parameters compact on 375px screens.
 */

import { BENCHMARK_CODES } from "./engine.js";
import { renderNavComparisonSvg, renderTradePnlBarsSvg } from "./charts.js";

const DEFAULT_BENCH_NAMES = Object.freeze({
  "000001": "上证指数",
  "000300": "沪深300",
  "399001": "深证成指",
  "399006": "创业板指",
  "000688": "科创50",
});

const DRAWDOWN_MODE_LABELS = Object.freeze({
  cooldown: "冷静期重启",
  lock: "严格锁死",
  off: "关闭熔断",
});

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

function priceMoveClass(sellPrice, refPrice) {
  const sp = toFiniteNum(sellPrice);
  const rp = toFiniteNum(refPrice);
  if (sp === null || rp === null || rp <= 0) return "";
  if (sp > rp + 1e-6) return "up";
  if (sp < rp - 1e-6) return "down";
  return "";
}

function fmtShortDate(iso, isCrossYear) {
  const s = String(iso || "");
  if (s.length < 10) return s;
  return isCrossYear ? s.slice(2, 10) : s.slice(5, 10);
}

function classifySellBadge(t) {
  const src = String(t?.trigger_source || "");
  const reason = String(t?.reason || "");
  if (src === "trailing_profit") return { label: "移动止盈", cls: "badge-red" };
  if (src === "breakeven_exit") return { label: "保本", cls: "badge-blue" };
  if (src === "take_profit") return { label: "止盈", cls: "badge-red" };
  if (src === "stop_loss" || reason.includes("止损")) return { label: "止损", cls: "badge-green" };
  if (src === "close_exit" && reason.includes("10日线")) {
    const p = toFiniteNum(t?.realized_pnl);
    return { label: "趋势离场", cls: p !== null && p > 0 ? "badge-red" : "badge-green" };
  }
  if (src === "rollover_sell") return { label: "顺延卖出", cls: "badge-green" };
  return { label: "卖出", cls: "badge-green" };
}

function deriveSellReturnPct(t) {
  const explicit = toFiniteNum(t?.return_pct);
  if (explicit !== null) return explicit;
  const pnl = toFiniteNum(t?.realized_pnl);
  const net = toFiniteNum(t?.net_amount);
  if (pnl !== null && net !== null) {
    const basis = net - pnl;
    if (basis > 0) return (pnl / basis) * 100;
  }
  return null;
}

function getTradeRefPrice(t) {
  const cost = toFiniteNum(t?.cost_price);
  const buy = toFiniteNum(t?.buy_price);
  if (t?.had_corporate_action && cost !== null && cost > 0) return cost;
  if (buy !== null && buy > 0) return buy;
  if (cost !== null && cost > 0) return cost;
  const pnl = toFiniteNum(t?.realized_pnl);
  const net = toFiniteNum(t?.net_amount);
  const sh = toFiniteNum(t?.shares);
  if (pnl !== null && net !== null && sh !== null && sh > 0) {
    const basis = net - pnl;
    if (basis > 0) return basis / sh;
  }
  return 0;
}

function renderPnlStack(retPct, pnlYuan) {
  const pnlNum = toFiniteNum(pnlYuan);
  const retNum = toFiniteNum(retPct);
  const cls = pnlNum !== null && pnlNum !== 0 ? pctClass(pnlNum) : pctClass(retNum);
  const pctStr = retNum !== null ? fmtPct(retNum) : "--";
  return `<div class="bt-pnl-stack num">
    <div class="bt-pnl-pct ${cls}">${pctStr}</div>
    <div class="bt-pnl-amt ${cls}">${fmtSignedYuan(pnlNum)}</div>
  </div>`;
}

function fmtCapChipAmount(v) {
  const n = Number(v);
  if (!Number.isFinite(n) || n <= 0) return "";
  if (n >= 10000 && Number.isInteger(n / 1000)) {
    const wan = n / 10000;
    return `${Number.isInteger(wan) ? wan : wan.toFixed(1)}万`;
  }
  return Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/\.?0+$/, "");
}

function calendarDayDiff(dateA, dateB) {
  if (!dateA || !dateB) return 0;
  const a = Date.parse(`${String(dateA).slice(0, 10)}T00:00:00Z`);
  const b = Date.parse(`${String(dateB).slice(0, 10)}T00:00:00Z`);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return 0;
  return Math.floor((a - b) / (24 * 3600 * 1000));
}

export function renderVerifySegmentedTabs(activeSubTab = "live") {
  const isLive = activeSubTab !== "backtest";
  return `
    <div class="segmented-tabs" role="tablist" aria-label="验证视角切换">
      <button type="button" role="tab" aria-selected="${isLive}" class="seg-btn ${isLive ? "active" : ""}" data-verify-subtab="live">前向模拟验证</button>
      <button type="button" role="tab" aria-selected="${!isLive}" class="seg-btn ${!isLive ? "active" : ""}" data-verify-subtab="backtest">历史回测</button>
    </div>
  `;
}

export function renderBacktestSubTab({
  index,
  form,
  loading = false,
  error = "",
  syncNotice = "",
  result = null,
  showAllTrades = false,
  advancedOpen = false,
  manifest = null,
  settings = {},
  accountCapital = null,
  runSeq = 0,
  lastRunElapsedMs = null,
  justCompleted = false,
  tradeViewMode = "rounds",
}) {
  const benchMeta = manifest?.benchmarks_meta || {};
  const getBenchName = code => benchMeta[code]?.name || DEFAULT_BENCH_NAMES[code] || code;

  const disclaimerCard = `
    <div class="alert-banner warn" style="margin:0;">
      离线日线量价代理压测：不含东财板块四阶段筛选、不含 11:35 午盘引擎、不含同花顺热榜、盘中炸板率、主力资金流与公告排雷；默认采用次日开盘买卖作为可执行基准，收盘对照仅作研究参考，不替代 180 天前向模拟验证，也不摘除【未验证】标签。
    </div>
  `;

  if (loading && !index) {
    return `
      ${disclaimerCard}
      <div class="card">
        <div class="card-title">正在加载历史回测索引…</div>
        <div class="signal-foot">按月分片按需下载，仅拉取所选区间月份并本地缓存。</div>
      </div>
    `;
  }

  if (error && !index) {
    return `
      ${disclaimerCard}
      <div class="card">
        <div class="card-title up">历史数据包加载失败</div>
        <div class="signal-foot">${esc(error)}</div>
        <div class="signal-actions">
          <button type="button" class="btn btn-primary btn-sm" id="btn-bt-retry">重新加载</button>
        </div>
      </div>
    `;
  }

  const minDate = String(index?.start_date || "");
  const maxDate = String(index?.end_date || "");
  const latestLiveDate = String(manifest?.latest_trade_date || "");
  const lagCalDays = calendarDayDiff(latestLiveDate, maxDate);
  const staleHtml =
    lagCalDays > 12
      ? `<div class="alert-banner warn" style="margin:0;">历史样本截至 ${esc(maxDate)}，落后最新交易日 ${esc(latestLiveDate)} 已达 ${lagCalDays} 个自然日，请留意时效。</div>`
      : "";

  const f = form || {};
  const benchCode = f.benchmark || "000001";
  const benchName = getBenchName(benchCode);
  const entryMode = f.entryMode === "close_t" ? "close_t" : "open_t1";
  const exitMode = f.exitMode === "close_t" ? "close_t" : "open_t1";
  const entryLabel = entryMode === "open_t1" ? "次日开盘" : "收盘对照";
  const exitLabel = exitMode === "open_t1" ? "次日开盘" : "收盘对照";
  const rateNum = Number(f.commissionRate ?? 0.0005);
  const wanStr = Number.isFinite(rateNum) ? `万${(rateNum * 10000).toFixed(1).replace(/\.0$/, "")}` : "万5";
  const minFeeStr = f.free5 ? "免5" : "5元起";
  const maxPos = Number(f.maxPositions) === 1 ? 1 : 2;
  const drawdownMode = f.drawdownMode === "lock" ? "lock" : f.drawdownMode === "off" ? "off" : "cooldown";
  const ddLabel = DRAWDOWN_MODE_LABELS[drawdownMode] || "冷静期重启";
  const timingSummary = entryMode === exitMode ? `${entryLabel}买卖` : `买${entryLabel}·卖${exitLabel}`;
  const advSummary = `${benchName} · ${timingSummary} · ${wanStr} · ${minFeeStr} · 最多${maxPos}只 · ${ddLabel}`;

  const presetItems = [
    { key: "1m", label: "近1月" },
    { key: "3m", label: "近3月" },
    { key: "6m", label: "近半年" },
    { key: "1y", label: "近1年" },
  ];
  const presetHtml = presetItems
    .map(
      p => `<button type="button" class="bt-chip ${f.preset === p.key ? "active" : ""}" data-bt-preset="${p.key}">${p.label}</button>`
    )
    .join("");

  const userCapNum = Number(accountCapital);
  const hasUserCap = Number.isFinite(userCapNum) && userCapNum > 0;
  const userCapStr = hasUserCap ? String(userCapNum) : "";
  const curCapNum = Number(f.capital);
  const isUsingUserCap = hasUserCap && Number.isFinite(curCapNum) && Math.abs(curCapNum - userCapNum) < 0.005;

  const presetCapItems = [
    { val: "5000", label: "5000" },
    { val: "10000", label: "1万" },
    { val: "20000", label: "2万" },
    { val: "30000", label: "3万" },
  ];
  const capChipsList = [];
  if (hasUserCap) {
    capChipsList.push(
      `<button type="button" class="bt-chip ${isUsingUserCap ? "active" : ""}" data-bt-cap="${esc(userCapStr)}" data-bt-cap-user="1">我的本金 ${esc(fmtCapChipAmount(userCapNum))}</button>`
    );
  }
  for (const c of presetCapItems) {
    const isPresetActive = !isUsingUserCap && Number.isFinite(curCapNum) && Math.abs(curCapNum - Number(c.val)) < 0.005;
    capChipsList.push(
      `<button type="button" class="bt-chip ${isPresetActive ? "active" : ""}" data-bt-cap="${c.val}">${c.label}</button>`
    );
  }
  const capChips = capChipsList.join("");
  const capLabelHint = hasUserCap ? " · 默认跟随账户本金" : "";
  const capPlaceholder = hasUserCap ? `默认使用你的本金 ${fmtCapChipAmount(userCapNum)}` : "请先在顶部填我的本金，或直接输入金额";
  const runBtnClasses = ["btn", "btn-primary", "btn-bt-run", loading ? "is-loading" : justCompleted ? "is-done" : ""]
    .filter(Boolean)
    .join(" ");

  const benchOptions = BENCHMARK_CODES.map(
    c => `<option value="${c}" ${c === benchCode ? "selected" : ""}>${esc(getBenchName(c))}</option>`
  ).join("");

  const formCard = `
    <div class="card">
      <div class="card-header">
        <span class="card-title">自定义历史行情压测</span>
        <button type="button" class="btn btn-ghost btn-sm" id="btn-bt-sync-settings">同步当前账户设置</button>
      </div>
      <div class="signal-foot num" style="margin-top:0;margin-bottom:8px;">
        样本区间 ${esc(minDate)} ~ ${esc(maxDate)} · 每周日 21:00 自动更新
      </div>
      ${syncNotice ? `<div class="signal-foot up" style="margin-bottom:6px;">${esc(syncNotice)}</div>` : ""}
      <form id="backtest-form" novalidate>
        <div class="field">
          <label for="backtest-capital-input">回测本金 · 元${esc(capLabelHint)}</label>
          <input id="backtest-capital-input" name="capital" type="number" inputmode="decimal" step="any" placeholder="${esc(capPlaceholder)}" value="${esc(f.capital ?? "")}" />
          <div class="bt-chips" style="margin-top:6px;">${capChips}</div>
        </div>

        <div class="field">
          <label>回测时间段</label>
          <div class="bt-chips" style="margin-bottom:6px;">${presetHtml}</div>
          <div class="bt-date-row">
            <input id="backtest-start-date" name="startDate" type="date" min="${esc(minDate)}" max="${esc(maxDate)}" value="${esc(f.startDate || minDate)}" aria-label="开始日期" />
            <span class="muted">至</span>
            <input id="backtest-end-date" name="endDate" type="date" min="${esc(minDate)}" max="${esc(maxDate)}" value="${esc(f.endDate || maxDate)}" aria-label="结束日期" />
          </div>
        </div>

        <details class="bt-advanced" id="backtest-advanced" ${advancedOpen ? "open" : ""}>
          <summary class="bt-adv-summary">
            <span class="bt-adv-left">
              <span class="bt-adv-title">参数设置</span>
              <span class="bt-adv-meta">${esc(advSummary)}</span>
            </span>
            <span class="bt-adv-pill bt-adv-pill-open">调参数 ▾</span>
            <span class="bt-adv-pill bt-adv-pill-close">收起 ▴</span>
          </summary>
          <div class="bt-advanced-body">
            <div class="bt-two-col">
              <div class="field">
                <label for="backtest-entry-select">入场方式</label>
                <select id="backtest-entry-select" name="entryMode">
                  <option value="open_t1" ${entryMode === "open_t1" ? "selected" : ""}>次日开盘</option>
                  <option value="close_t" ${entryMode === "close_t" ? "selected" : ""}>收盘对照</option>
                </select>
              </div>
              <div class="field">
                <label for="backtest-exit-select">出场方式</label>
                <select id="backtest-exit-select" name="exitMode">
                  <option value="open_t1" ${exitMode === "open_t1" ? "selected" : ""}>次日开盘</option>
                  <option value="close_t" ${exitMode === "close_t" ? "selected" : ""}>收盘对照</option>
                </select>
              </div>
            </div>
            <div class="bt-two-col">
              <div class="field">
                <label for="backtest-bench-select">对比基准</label>
                <select id="backtest-bench-select" name="benchmark">${benchOptions}</select>
              </div>
              <div class="field">
                <label for="backtest-maxpos-select">最多持仓</label>
                <select id="backtest-maxpos-select" name="maxPositions">
                  <option value="1" ${maxPos === 1 ? "selected" : ""}>1只</option>
                  <option value="2" ${maxPos === 2 ? "selected" : ""}>2只</option>
                </select>
              </div>
            </div>
            <div class="bt-two-col">
              <div class="field">
                <label for="backtest-rate-input">佣金率</label>
                <input id="backtest-rate-input" name="commissionRate" type="number" inputmode="decimal" step="0.0001" min="0" max="0.003" value="${esc(f.commissionRate ?? "0.0005")}" />
              </div>
              <div class="field">
                <label for="backtest-drawdown-select">风控熔断</label>
                <select id="backtest-drawdown-select" name="drawdownMode">
                  <option value="cooldown" ${drawdownMode === "cooldown" ? "selected" : ""}>冷静期重启</option>
                  <option value="lock" ${drawdownMode === "lock" ? "selected" : ""}>严格锁死</option>
                  <option value="off" ${drawdownMode === "off" ? "selected" : ""}>关闭熔断</option>
                </select>
              </div>
            </div>
            <div class="field" style="display:flex;align-items:flex-end;">
              <div class="row-inline" style="padding:4px 0;">
                <input id="backtest-free5" name="free5" type="checkbox" ${f.free5 ? "checked" : ""} style="width:auto;" />
                <label for="backtest-free5" style="margin:0;">免5佣金</label>
              </div>
            </div>
            <div class="signal-foot">四指数20日线与深熊60日线趋势门控、阶梯移动止盈与10日线趋势离场均按实盘规则同步锁定，防止过度调参。</div>
          </div>
        </details>

        <button type="submit" id="btn-bt-run" class="${runBtnClasses}" style="width:100%;margin-top:10px;" ${loading ? "disabled" : ""} aria-busy="${loading ? "true" : "false"}">
          ${
            loading
              ? '<span class="btn-spinner" aria-hidden="true"></span><span>正在测算历史行情…</span>'
              : justCompleted
              ? "<span>✓ 测算已刷新 · 再跑一次</span>"
              : "<span>立即跑一次历史行情</span>"
          }
        </button>
        ${
          !loading && runSeq > 0 && lastRunElapsedMs !== null
            ? `<div id="bt-run-status" class="bt-run-status num">已完成第 ${Number(runSeq)} 次测算 · 耗时 ${Number(lastRunElapsedMs)}ms</div>`
            : ""
        }
      </form>
    </div>
  `;

  let resultCard = "";
  if (error) {
    resultCard = `
      <div class="card">
        <div class="card-title up">无法运行回测</div>
        <div class="signal-foot">${esc(error)}</div>
        <div class="signal-actions">
          <button type="button" class="btn btn-ghost btn-sm" id="btn-bt-retry">重试</button>
        </div>
      </div>
    `;
  } else if (!result) {
    const emptySvg = renderNavComparisonSvg([], benchCode, benchName, {
      darkMode: settings.theme === "dark",
      emptyTitle: "填写本金后立即查看历史压测曲线",
      emptySubtitle: `可点上方快捷金额或输入任意正数，本地秒出与${benchName}对比`,
    });
    resultCard = `
      <div class="card">
        <div class="card-header"><span class="card-title">回测净值曲线</span></div>
        ${emptySvg}
      </div>
    `;
  } else {
    const s = result.summary;
    const alerts = [];
    if (s.entry_mode === "close_t" || s.exit_mode === "close_t") {
      alerts.push(
        `<div class="alert-banner warn" style="margin:0 0 8px;">研究对照提示：当前包含收盘决策按同收盘价成交，仅作研究对照，不代表实盘可执行收益；可执行口径请选用次日开盘买卖。</div>`
      );
    }
    const pauseCnt = Number(s.pause_events_count ?? (s.triggered_drawdown_pause ? 1 : 0));
    const resumeCnt = Number(s.resume_events_count ?? 0);
    if (pauseCnt > 0) {
      if (s.drawdown_mode === "lock") {
        alerts.push(`<div class="alert-banner" style="margin:0 0 8px;">触发 15% 回撤熔断：已按严格锁死模式暂停后续新开仓，守住本金底线。</div>`);
      } else {
        const tail = s.currently_buy_paused ? "，期末仍处于冷静期" : "";
        alerts.push(
          `<div class="alert-banner" style="margin:0 0 8px;">触发 15% 回撤熔断 ${pauseCnt} 次，冷静期自动重启 ${resumeCnt} 次${tail}。</div>`
        );
      }
    } else if (s.drawdown_mode === "off") {
      alerts.push(
        `<div class="alert-banner warn" style="margin:0 0 8px;">当前为关闭熔断对比模式：不启用 8% 缩仓与 15% 停买，仅保留四指数趋势门控与个股止损。</div>`
      );
    }
    if (s.underperformed_benchmark) {
      alerts.push(
        `<div class="alert-banner warn" style="margin:0 0 8px;">跑输提醒：本区间策略累计收益 ${fmtPct(s.total_return_pct)} 跑输 ${esc(s.benchmark_name)} ${fmtPct(s.benchmark_return_pct)}，超额 ${fmtPct(s.excess_return_pct)}。</div>`
      );
    }
    if (s.total_buys === 0) {
      alerts.push(
        `<div class="signal-foot" style="margin-bottom:8px;">本区间内 0 笔成交：可能是当前本金买不起合规主板股一手，或区间内大盘情绪均未进入开仓窗口。</div>`
      );
    }

    const svg = renderNavComparisonSvg(result.navHistory || [], s.benchmark_code, s.benchmark_name, {
      darkMode: settings.theme === "dark",
      emptyTitle: "所选区间暂无有效净值点",
      emptySubtitle: "请调整起止日期后重新测算",
    });

    const allTrades = result.trades || [];
    const openPositions = Array.isArray(result.openPositions)
      ? result.openPositions
      : Array.isArray(result.open_positions)
      ? result.open_positions
      : [];
    const sellTrades = allTrades.filter(t => t.side === "SELL");
    const isCrossYear =
      String(s.start_date || "").length >= 4 &&
      String(s.end_date || "").length >= 4 &&
      String(s.start_date).slice(0, 4) !== String(s.end_date).slice(0, 4);
    const isRounds = tradeViewMode !== "raw";

    const pnlBarsSvg = renderTradePnlBarsSvg(
      sellTrades
        .map(t => ({ ...t, return_pct: deriveSellReturnPct(t) }))
        .filter(t => t.return_pct !== null),
      { darkMode: settings.theme === "dark" }
    );

    let tradesHtml = "";
    let totalDisplayCount = 0;

    if (isRounds) {
      // Pin active open positions ("持仓中") at top so >20 closed rounds never hide them
      const openItems = openPositions.map(op => ({ kind: "OPEN", pos: op, retPct: toFiniteNum(op.return_pct) ?? 0 }));
      const closedItems = [];
      for (const t of allTrades) {
        if (t.side === "SELL") {
          closedItems.push({ kind: "SELL", trade: t, retPct: deriveSellReturnPct(t) });
        } else if (t.side === "RISK_PAUSE" || t.side === "RISK_RESUME") {
          closedItems.push({ kind: t.side, trade: t });
        }
      }
      const roundItems = [...openItems, ...closedItems];
      totalDisplayCount = closedItems.length;
      const maxAbsPct = Math.max(
        5,
        ...roundItems
          .filter(it => (it.kind === "SELL" || it.kind === "OPEN") && toFiniteNum(it.retPct) !== null)
          .map(it => Math.abs(Number(it.retPct)))
      );
      const visibleItems = showAllTrades ? roundItems : [...openItems, ...closedItems.slice(0, 20)];
      tradesHtml =
        visibleItems.length > 0
          ? visibleItems
              .map(it => {
                if (it.kind === "RISK_PAUSE" || it.kind === "RISK_RESUME") {
                  const t = it.trade;
                  const isPause = it.kind === "RISK_PAUSE";
                  return `
                    <div class="bt-risk-row">
                      <div style="min-width:0;">
                        <div><span class="badge ${isPause ? "badge-warn" : "badge-blue"}">${isPause ? "熔断" : "重启"}</span> <strong>${esc(t.name)}</strong> <span class="muted num">${esc(fmtShortDate(t.trade_date, isCrossYear))}</span></div>
                        <div class="signal-foot num">净值 ${Number(t.exec_price).toFixed(4)} · ${esc(t.reason)}</div>
                      </div>
                      <span class="${isPause ? "down" : "up"}" style="flex-shrink:0;font-weight:700;">${isPause ? "暂停新买" : "恢复开仓"}</span>
                    </div>
                  `;
                }
                if (it.kind === "OPEN") {
                  const op = it.pos;
                  const refPx = getTradeRefPrice(op);
                  const pxCls = priceMoveClass(op.last_close, refPx);
                  const holdStr = Number(op.hold_trading_days || 0) <= 0 ? "当日开仓" : `持${Number(op.hold_trading_days)}天`;
                  const opPnlNum = toFiniteNum(op.unrealized_pnl);
                  const barCls = opPnlNum !== null && opPnlNum !== 0 ? pctClass(opPnlNum) : pctClass(op.return_pct);
                  const barW = Math.min(100, Math.max(8, Math.round((Math.abs(Number(op.return_pct || 0)) / maxAbsPct) * 100)));
                  const exBadge = op.had_corporate_action ? `<span class="badge badge-blue">含除权</span>` : "";
                  const exCostNote =
                    op.had_corporate_action && toFiniteNum(op.cost_price) > 0
                      ? ` · 除权成本 ${Number(op.cost_price).toFixed(2)}`
                      : "";
                  const stopNote = Number(op.stop_loss || 0) > 0 ? ` · 保护止损 ${Number(op.stop_loss).toFixed(2)}` : "";
                  return `
                    <div class="bt-round-card">
                      <div class="bt-round-top">
                        <div class="bt-round-title">
                          <span class="badge badge-blue">持仓中</span>
                          <strong>${esc(op.name)}</strong>
                          <span class="muted num">${esc(op.code)}</span>
                          ${exBadge}
                        </div>
                        ${renderPnlStack(op.return_pct, op.unrealized_pnl)}
                      </div>
                      <div class="bt-round-price num">
                        ${esc(fmtShortDate(op.buy_date, isCrossYear))} 买 ${Number(op.buy_price).toFixed(2)} → 现 <span class="bt-px ${pxCls}">${Number(op.last_close).toFixed(2)}</span> · ${op.shares}股 · ${holdStr}${exCostNote}
                      </div>
                      <div class="bt-round-foot">
                        <div class="bt-pnl-bar-track"><div class="bt-pnl-bar ${barCls}" style="width:${barW}%"></div></div>
                        <span class="bt-round-reason">期末按收盘价估${stopNote}</span>
                      </div>
                    </div>
                  `;
                }
                const t = it.trade;
                const badge = classifySellBadge(t);
                const refPx = getTradeRefPrice(t);
                const pxCls = priceMoveClass(t.exec_price, refPx);
                const hasBuyMeta = Boolean(t.buy_date) && Number(t.buy_price) > 0;
                const holdDays = toFiniteNum(t.hold_trading_days);
                const holdStr = holdDays !== null && holdDays >= 0 ? (holdDays === 0 ? " · 当日" : ` · 持${holdDays}天`) : "";
                const exCostNote =
                  t.had_corporate_action && toFiniteNum(t.cost_price) > 0
                    ? ` · 除权成本 ${Number(t.cost_price).toFixed(2)}`
                    : "";
                const priceLine = hasBuyMeta
                  ? `${esc(fmtShortDate(t.buy_date, isCrossYear))} 买 ${Number(t.buy_price).toFixed(2)} → ${esc(fmtShortDate(t.trade_date, isCrossYear))} 卖 <span class="bt-px ${pxCls}">${Number(t.exec_price).toFixed(2)}</span> · ${t.shares}股${holdStr}${exCostNote}`
                  : `${esc(fmtShortDate(t.trade_date, isCrossYear))} 卖 <span class="bt-px ${pxCls}">${Number(t.exec_price).toFixed(2)}</span> · ${t.shares}股${exCostNote}`;
                const tPnlNum = toFiniteNum(t.realized_pnl);
                const barCls = tPnlNum !== null && tPnlNum !== 0 ? pctClass(tPnlNum) : pctClass(it.retPct);
                const barW = Math.min(100, Math.max(8, Math.round((Math.abs(Number(it.retPct || 0)) / maxAbsPct) * 100)));
                const exBadge = t.had_corporate_action ? `<span class="badge badge-blue">含除权</span>` : "";
                return `
                  <div class="bt-round-card">
                    <div class="bt-round-top">
                      <div class="bt-round-title">
                        <span class="badge ${badge.cls}">${badge.label}</span>
                        <strong>${esc(t.name)}</strong>
                        <span class="muted num">${esc(t.code)}</span>
                        ${exBadge}
                      </div>
                      ${renderPnlStack(it.retPct, t.realized_pnl)}
                    </div>
                    <div class="bt-round-price num">${priceLine}</div>
                    <div class="bt-round-foot">
                      <div class="bt-pnl-bar-track"><div class="bt-pnl-bar ${barCls}" style="width:${barW}%"></div></div>
                      <span class="bt-round-reason">${esc(t.reason)}</span>
                    </div>
                  </div>
                `;
              })
              .join("")
          : `<div class="muted">本区间暂无模拟成交流水</div>`;
    } else {
      totalDisplayCount = allTrades.length;
      const displayTrades = showAllTrades ? allTrades : allTrades.slice(0, 20);
      tradesHtml =
        displayTrades.length > 0
          ? displayTrades
              .map(t => {
                let sideLabel = "卖出";
                let badgeCls = "badge-green";
                if (t.side === "BUY") {
                  sideLabel = "买入";
                  badgeCls = "badge-red";
                } else if (t.side === "SELL") {
                  const b = classifySellBadge(t);
                  sideLabel = b.label;
                  badgeCls = b.cls;
                } else if (t.side === "DIVIDEND") {
                  sideLabel = "除权";
                  badgeCls = "badge-blue";
                } else if (t.side === "RISK_PAUSE") {
                  sideLabel = "熔断";
                  badgeCls = "badge-warn";
                } else if (t.side === "RISK_RESUME") {
                  sideLabel = "重启";
                  badgeCls = "badge-blue";
                }

                let detailHtml = "";
                if (t.side === "DIVIDEND") {
                  detailHtml = `送转${t.shares}股`;
                } else if (t.side === "RISK_PAUSE" || t.side === "RISK_RESUME") {
                  detailHtml = `净值 ${Number(t.exec_price).toFixed(4)}`;
                } else if (t.side === "BUY") {
                  detailHtml = `买 ${Number(t.exec_price).toFixed(2)}元 · ${t.shares}股`;
                } else if (t.side === "SELL") {
                  const pxCls = priceMoveClass(t.exec_price, getTradeRefPrice(t));
                  detailHtml = `卖 <span class="bt-px ${pxCls}">${Number(t.exec_price).toFixed(2)}元</span> · ${t.shares}股`;
                } else {
                  detailHtml = `${Number(t.exec_price || 0).toFixed(2)}元 · ${t.shares || 0}股`;
                }

                const rightHtml =
                  t.side === "SELL"
                    ? renderPnlStack(deriveSellReturnPct(t), t.realized_pnl)
                    : t.side === "DIVIDEND"
                    ? `<span class="up num">${fmtSignedYuan(t.net_amount)}</span>`
                    : t.side === "RISK_PAUSE"
                    ? `<span class="down">暂停新买</span>`
                    : t.side === "RISK_RESUME"
                    ? `<span class="up">恢复开仓</span>`
                    : `<div class="bt-pnl-stack num"><div class="muted" style="font-size:12px;font-weight:700;">开仓</div><div class="muted" style="font-size:11px;">费${Number(t.fee_total).toFixed(2)}元</div></div>`;

                return `
                  <div class="list-row">
                    <div style="min-width:0;">
                      <div><span class="badge ${badgeCls}">${sideLabel}</span> <strong>${esc(t.name)}</strong> ${t.side === "RISK_PAUSE" || t.side === "RISK_RESUME" ? "" : `<span class="muted num">${esc(t.code)}</span>`}</div>
                      <div class="signal-foot num">${esc(t.trade_date)} · ${detailHtml} · ${esc(t.reason)}</div>
                    </div>
                    <div style="text-align:right;flex-shrink:0;">${rightHtml}</div>
                  </div>
                `;
              })
              .join("")
          : `<div class="muted">本区间暂无模拟成交流水</div>`;
    }

    const toggleTradesBtn =
      totalDisplayCount > 20
        ? `<button type="button" class="btn btn-ghost btn-sm" id="btn-bt-toggle-trades" style="width:100%;margin-top:8px;">${showAllTrades ? "收起明细" : `展开全部 ${totalDisplayCount} 条明细`}</button>`
        : "";

    const openPosNote =
      s.open_positions_count > 0
        ? `<div class="signal-foot">截至 ${esc(s.end_date)} 仍有 ${s.open_positions_count} 只未平仓持仓，已按期末收盘价计入总资产，不强制平仓。</div>`
        : "";

    const resultCardClasses = ["card", "bt-result-card", loading ? "is-loading" : "", !loading && justCompleted ? "is-fresh" : ""]
      .filter(Boolean)
      .join(" ");
    resultCard = `
      <div id="bt-result-card" class="${resultCardClasses}" data-run-seq="${Number(runSeq || 0)}">
        <div class="card-header">
          <span class="card-title">压测结果 · ${esc(s.start_date)} 至 ${esc(s.end_date)}</span>
          <span class="badge num">${s.trading_days_count} 交易日</span>
        </div>
        ${alerts.join("")}
        <div class="metrics-grid num">
          <div class="metric-box"><div class="metric-label">策略累计收益</div><div class="metric-val ${pctClass(s.total_return_pct)}">${fmtPct(s.total_return_pct)}</div></div>
          <div class="metric-box"><div class="metric-label">相对${esc(s.benchmark_name)}</div><div class="metric-val ${pctClass(s.excess_return_pct)}">${fmtPct(s.excess_return_pct)}</div></div>
          <div class="metric-box"><div class="metric-label">最大回撤</div><div class="metric-val">${Number(s.max_drawdown_pct).toFixed(2)}%</div></div>
          <div class="metric-box"><div class="metric-label">期末总资产</div><div class="metric-val">${fmtYuan(s.final_equity)}</div></div>
          <div class="metric-box"><div class="metric-label">胜率 · 盈亏比</div><div class="metric-val">${Number(s.win_rate_pct).toFixed(1)}% · ${Number(s.profit_loss_ratio).toFixed(2)}</div></div>
          <div class="metric-box"><div class="metric-label">累计手续费</div><div class="metric-val">${Number(s.total_fees_paid).toFixed(1)}元 · ${Number(s.fee_drag_pct).toFixed(2)}%</div></div>
        </div>
        <div style="margin-top:10px;">${svg}</div>
        ${openPosNote}
      </div>

      <div class="card">
        <div class="card-header">
          <div>
            <span class="card-title">模拟成交明细</span>
            <span class="muted num" style="font-size:11.5px;margin-left:6px;">买${s.total_buys} · 卖${s.total_sells}</span>
          </div>
          <div class="bt-trade-toggle" role="tablist" aria-label="明细视图切换">
            <button type="button" role="tab" aria-selected="${isRounds}" class="bt-trade-toggle-btn ${isRounds ? "active" : ""}" data-bt-trade-view="rounds">回合复盘</button>
            <button type="button" role="tab" aria-selected="${!isRounds}" class="bt-trade-toggle-btn ${!isRounds ? "active" : ""}" data-bt-trade-view="raw">逐笔流水</button>
          </div>
        </div>
        ${pnlBarsSvg ? `<div class="bt-pnl-chart-wrap">${pnlBarsSvg}</div>` : ""}
        ${tradesHtml}
        ${toggleTradesBtn}
      </div>
    `;
  }

  return `${disclaimerCard}${staleHtml}${formCard}${resultCard}`;
}
