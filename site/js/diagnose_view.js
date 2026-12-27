/**
 * Pure HTML renderer for the redesigned "诊股" tab (100% aligned with live trading model).
 * Features: name/pinyin/code autocomplete dropdown, segmented mode control, SVG score ring,
 * two-row semantic dimension bars, default-collapsed passed checklist, and 2x2 trade-level matrix.
 */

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
  const n = toFiniteNum(v);
  if (n === null) return "--";
  const z = Math.abs(n) < 0.005 ? 0 : n;
  return `${z > 0 ? "+" : ""}${z.toFixed(2)}%`;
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

function fmtPrice(v, decimals = 2) {
  const n = toFiniteNum(v);
  const dec = Number.isInteger(decimals) && decimals >= 2 && decimals <= 4 ? decimals : 2;
  return n !== null && n > 0 ? n.toFixed(dec) : "--";
}

function checkIconHtml(status) {
  if (status === "pass") return `<span class="diag-icon pass" aria-label="通过">✓</span>`;
  if (status === "warn") return `<span class="diag-icon warn" aria-label="提示">!</span>`;
  if (status === "missing") return `<span class="diag-icon missing" aria-label="缺失">?</span>`;
  return `<span class="diag-icon fail" aria-label="未通过">✕</span>`;
}

function stageToneClass(stage) {
  if (stage === "刚启动" || stage === "走强") return "up";
  if (stage === "退潮") return "down";
  if (stage === "过热") return "warn-text";
  return "";
}

function scoreToneClass(score, threshold) {
  if (score >= threshold) return "tone-up";
  if (score >= threshold * 0.65) return "tone-warn";
  return "tone-cool";
}

function dimRatioTone(value, max) {
  const ratio = max > 0 ? value / max : 0;
  if (ratio >= 0.72) return "tone-up";
  if (ratio >= 0.42) return "tone-warn";
  return "tone-cool";
}

function renderScoreRingSvg(scoreVal, threshold) {
  const safeScore = Math.max(0, Math.min(100, Number.isFinite(scoreVal) ? scoreVal : 0));
  const safeThresh = Math.max(1, Math.min(99, Number.isFinite(threshold) ? threshold : 72));
  const cx = 46;
  const cy = 46;
  const r = 36;
  const circ = 2 * Math.PI * r;
  const dashOffset = circ * (1 - safeScore / 100);
  const tone = scoreToneClass(safeScore, safeThresh);

  // Threshold tick mark along circumference (0% starts at 12 o'clock / -90 deg)
  const rad = ((-90 + (safeThresh / 100) * 360) * Math.PI) / 180;
  const x1 = (cx + (r - 5) * Math.cos(rad)).toFixed(2);
  const y1 = (cy + (r - 5) * Math.sin(rad)).toFixed(2);
  const x2 = (cx + (r + 5) * Math.cos(rad)).toFixed(2);
  const y2 = (cy + (r + 5) * Math.sin(rad)).toFixed(2);

  const delta = safeScore - safeThresh;
  const deltaText = delta >= 0 ? `超门槛 +${delta.toFixed(1)}` : `差 ${Math.abs(delta).toFixed(1)} 分`;
  const deltaCls = delta >= 0 ? "up" : "muted";

  return `<div class="diag-ring-wrap" role="img" aria-label="量化得分 ${safeScore.toFixed(1)} 分，满分 100，门槛 ${safeThresh} 分">
    <svg class="diag-ring-svg ${tone}" viewBox="0 0 92 92" width="88" height="88" aria-hidden="true">
      <circle class="diag-ring-track" cx="${cx}" cy="${cy}" r="${r}" />
      <circle class="diag-ring-arc" cx="${cx}" cy="${cy}" r="${r}"
        stroke-dasharray="${circ.toFixed(2)}"
        stroke-dashoffset="${dashOffset.toFixed(2)}"
        stroke-opacity="${safeScore > 0 ? "1" : "0"}"
        transform="rotate(-90 ${cx} ${cy})" />
      <line class="diag-ring-tick" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" />
      <text class="diag-ring-val num" x="${cx}" y="${cy + 2}" text-anchor="middle">${safeScore.toFixed(1)}</text>
      <text class="diag-ring-max num" x="${cx}" y="${cy + 17}" text-anchor="middle">/ 100</text>
    </svg>
    <div class="diag-ring-delta num ${deltaCls}">${esc(deltaText)}</div>
  </div>`;
}

export function renderDiagnoseSuggestHtml(matches = [], activeIdx = -1, query = "", { loadingIndex = false } = {}) {
  const q = String(query || "").trim();
  if (!Array.isArray(matches) || matches.length === 0) {
    if (!q) return "";
    if (loadingIndex) {
      return `<div class="diag-suggest-empty">正在载入全市场股票与 ETF 索引…</div>`;
    }
    if (/[\u4e00-\u9fff]/.test(q)) {
      return `<div class="diag-suggest-empty">未在本地索引匹配到「${esc(q)}」，按回车将尝试实时查询</div>`;
    }
    return `<div class="diag-suggest-empty">未匹配到「${esc(q)}」，请检查股票/ETF 简称、拼音首字母或 6 位代码</div>`;
  }
  return matches
    .map((item, idx) => {
      const active = idx === activeIdx ? " is-active" : "";
      const isEtf = item.assetType === "etf";
      const boardText = item.allowed ? item.boardLabel : `${item.boardLabel} · 禁买`;
      const boardCls = isEtf ? "is-etf" : item.allowed ? "is-main" : "is-blocked";
      return `<button type="button" id="diag-opt-${idx}" role="option" aria-selected="${idx === activeIdx}" class="diag-suggest-item${active}" data-suggest-code="${esc(item.code)}" data-suggest-name="${esc(item.name)}">
        <span class="diag-suggest-main">
          <strong class="diag-suggest-name">${esc(item.name)}</strong>
          <span class="diag-suggest-code num">${esc(item.code)}</span>
        </span>
        <span class="diag-suggest-board ${boardCls}">${esc(boardText)}</span>
      </button>`;
    })
    .join("");
}

function renderCheckRowHtml(item, groupTag = "") {
  return `<div class="diag-check-row status-${esc(item.status || "fail")}">
    ${checkIconHtml(item.status)}
    <div class="diag-check-body">
      <div class="diag-check-top">
        <span class="diag-check-label">${esc(item.label)}</span>
        ${groupTag ? `<span class="diag-check-source">${esc(groupTag)}</span>` : ""}
      </div>
      <div class="diag-check-detail">${esc(item.detail)}</div>
    </div>
  </div>`;
}

export function renderDiagnoseTabHtml({
  codeInput = "",
  mode = "close",
  loading = false,
  error = "",
  result = null,
  history = [],
  indexCount = 0,
  stockCount = 0,
  etfCount = 0,
} = {}) {
  const isMidday = mode === "midday";

  // 1. Search, Plain-Language Mode Toggle & Pure History Bar
  const historyItems = [];
  const seen = new Set();
  for (const h of history || []) {
    if (!h?.code || seen.has(h.code)) continue;
    seen.add(h.code);
    const active = result && String(result.code) === String(h.code);
    historyItems.push(
      `<button type="button" class="diag-quick-item${active ? " is-active" : ""}" data-diag-code="${esc(h.code)}">
        <span class="diag-quick-name">${esc(h.name || h.code)}</span>
        <span class="diag-quick-meta num">${esc(h.code)}</span>
      </button>`
    );
  }

  const indexHint =
    stockCount > 0 && etfCount > 0
      ? `已载入 ${stockCount} 股 · ${etfCount} ETF`
      : indexCount > 0
      ? `已载入 ${indexCount} 只标的`
      : "支持股票/ETF 名称 · 拼音 · 代码";
  const modeHint = isMidday
    ? "11:35 午间看盘 · 额外严查早盘均价线与冲高回落防骗炮"
    : "14:30 尾盘与盘后复盘 · 个股查5维打分，ETF自动切换专属口径";

  const searchCard = `<section class="card diag-search-card">
    <div class="diag-card-head">
      <h2 class="diag-heading">量化诊股</h2>
      <span class="diag-sub-meta">${esc(indexHint)}</span>
    </div>
    <form id="diagnose-form" class="diag-search-form" novalidate>
      <div class="diag-search-wrap">
        <span class="diag-search-ico" aria-hidden="true">
          <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <circle cx="9" cy="9" r="6" />
            <line x1="13.5" y1="13.5" x2="17.5" y2="17.5" />
          </svg>
        </span>
        <input
          id="diagnose-code-input"
          name="code"
          type="text"
          autocomplete="off"
          autocapitalize="off"
          spellcheck="false"
          maxlength="24"
          placeholder="搜股票/ETF名称、拼音或代码"
          value="${esc(codeInput)}"
          role="combobox"
          aria-expanded="false"
          aria-autocomplete="list"
          aria-controls="diag-suggest-box"
        />
        <button type="button" id="btn-diag-clear" class="diag-clear-btn" aria-label="清空输入" ${String(codeInput || "").trim() ? "" : "hidden"}>×</button>
        <div id="diag-suggest-box" class="diag-suggest-box" role="listbox" aria-label="股票搜索联想" hidden></div>
      </div>
      <button type="submit" id="btn-diag-run" class="btn btn-primary diag-submit-btn ${loading ? "is-loading" : ""}" ${loading ? "disabled" : ""}>
        ${loading ? '<span class="btn-spinner" aria-hidden="true"></span><span>体检中</span>' : "<span>诊股</span>"}
      </button>
    </form>
    <div class="diag-segmented" role="tablist" aria-label="诊股模型口径">
      <button type="button" role="tab" aria-selected="${!isMidday}" class="diag-seg-btn${!isMidday ? " is-active" : ""}" data-diag-mode="close">尾盘标准 · 72分</button>
      <button type="button" role="tab" aria-selected="${isMidday}" class="diag-seg-btn${isMidday ? " is-active" : ""}" data-diag-mode="midday">午盘防骗炮 · 76分</button>
    </div>
    <div class="diag-mode-hint">${esc(modeHint)}</div>
    ${
      historyItems.length > 0
        ? `<div class="diag-history-wrap">
            <div class="diag-history-head">
              <span class="diag-history-title">历史记录</span>
              <button type="button" id="btn-diag-clear-history" class="diag-history-clear">清空</button>
            </div>
            <div class="diag-quick-strip">${historyItems.slice(0, 10).join("")}</div>
          </div>`
        : ""
    }
  </section>`;

  if (loading && !result) {
    return `${searchCard}
      <section class="card diag-loading-card">
        <div class="diag-loading-title">正在直连实时行情与量化体检数据…</div>
        <div class="diag-loading-sub">按实盘同一套量化公式在浏览器本地实时体检，不经过中转服务器。</div>
      </section>`;
  }

  if (error) {
    return `${searchCard}
      <section class="card diag-error-card">
        <div class="diag-error-title">诊股未完成</div>
        <div class="diag-error-msg">${esc(error)}</div>
      </section>`;
  }

  if (!result) {
    return `${searchCard}
      <section class="card diag-empty-card">
        <h3 class="diag-empty-title">输入股票或 ETF 名称、拼音首字母或代码即可体检</h3>
        <div class="diag-empty-list">
          <div class="diag-empty-item"><strong>沪深主板个股与实盘同源</strong>：主板红线、近30天公告/解禁/预亏三合一排雷、四指数 20/60 日线深熊门控与尾盘/午盘打分。</div>
          <div class="diag-empty-item"><strong>全市场场内 ETF 专属口径</strong>：搜「沪深300」「半导体」「kc50」即达，自动按 3 位小数、近 5 日均额流动性与免印花税测算点位与股数。</div>
          <div class="diag-empty-item"><strong>缺失数据宁可拦截</strong>：关键排雷或 K 线接口失败时直接拦截，绝不凑合给出可买信号。</div>
        </div>
        <div class="diag-disclaimer">诊股模型与实盘策略同源，仅供量化学习与复盘研究，不构成任何证券投资建议。</div>
      </section>`;
  }

  // 2. Unified Verdict + Score Ring Hero Card
  const r = result;
  const isEtf = r.assetType === "etf";
  const isNonEquityEtf = r.verdictCode === "ETF_NON_EQUITY";
  const pxDec = Number.isInteger(r.priceDecimals) && r.priceDecimals >= 2 && r.priceDecimals <= 4 ? r.priceDecimals : isEtf ? 3 : 2;
  const px = toFiniteNum(r.price);
  const pct = toFiniteNum(r.pctChg);
  const scoreVal = toFiniteNum(r.score) ?? 0;
  const thresh = Number(r.scoreThreshold || 72);
  const verdictTone = r.verdictTone === "up" ? "up" : r.verdictTone === "down" ? "down" : "warn";
  const boardName = r.board?.board_name || (isEtf ? "场内ETF" : "未识别板块");
  const stageName = r.board?.stage || (isEtf ? "ETF专属口径" : "非当前主线前排");
  const stageCls = stageToneClass(stageName);
  const quoteShort = String(r.quoteTime || "").slice(5, 16);
  const missingBanner =
    Array.isArray(r.missingDataLabels) && r.missingDataLabels.length > 0
      ? `<div class="diag-missing-banner">数据缺失拦截：${esc(r.missingDataLabels.join("、"))}拉取失败，禁止按完整买点下单。</div>`
      : "";

  const heroCard = `<section class="card diag-hero-card tone-${verdictTone}${loading ? " is-loading" : ""}">
    <div class="diag-hero-top">
      <div class="diag-hero-left">
        <div class="diag-hero-title-row">
          <h2 class="diag-stock-name">${esc(r.name)}</h2>
          <span class="diag-stock-code num">${esc(r.code)}</span>
        </div>
        <div class="diag-hero-meta">
          <span>${esc(boardName)}</span>
          <span class="diag-dot">·</span>
          <span class="${stageCls}">${esc(stageName)}</span>
          ${quoteShort ? `<span class="diag-dot">·</span><span class="num">${esc(quoteShort)}</span>` : ""}
        </div>
        <div class="diag-hero-price-row num">
          <strong class="diag-price-big ${pctClass(pct)}">${px !== null ? px.toFixed(pxDec) : "--"}</strong>
          <span class="diag-price-pct ${pctClass(pct)}">${fmtPct(pct)}</span>
        </div>
      </div>
      ${isNonEquityEtf ? "" : renderScoreRingSvg(scoreVal, thresh)}
    </div>
    <div class="diag-verdict-box tone-${verdictTone}">
      <div class="diag-verdict-label">${esc(r.verdictLabel)}</div>
      <div class="diag-verdict-summary">${esc(r.verdictSummary)}</div>
    </div>
    ${missingBanner}
  </section>`;

  // 3. Holding Exit Checkup Card (if user currently holds this stock/ETF)
  let holdingCard = "";
  if (r.holdingCheck) {
    const hc = r.holdingCheck;
    const hasSell = Array.isArray(hc.sellTriggers) && hc.sellTriggers.length > 0;
    const stageLabel =
      hc.trailingStage === "trailing_2"
        ? "高位锁利"
        : hc.trailingStage === "trailing_1"
        ? "移动止盈"
        : hc.trailingStage === "breakeven"
        ? "已保本"
        : "初始止损";
    holdingCard = `<section class="card diag-holding-card${hasSell ? " has-sell" : ""}">
      <div class="diag-card-head">
        <h3 class="diag-section-title ${hasSell ? "up" : ""}">持仓卖出体检</h3>
        <span class="diag-status-text ${hasSell ? "up" : "muted"}">${hasSell ? "触发卖出提醒" : stageLabel}</span>
      </div>
      <div class="diag-price-grid num">
        <div class="diag-price-cell">
          <span class="diag-cell-k">持仓 / 成本</span>
          <strong class="diag-cell-v">${hc.shares}股 · ${Number(hc.avgCost).toFixed(pxDec)}</strong>
        </div>
        <div class="diag-price-cell">
          <span class="diag-cell-k">当前浮盈亏</span>
          <strong class="diag-cell-v ${pctClass(hc.unrealizedPnl)}">${fmtPct(hc.returnPct)}</strong>
          <span class="diag-cell-sub ${pctClass(hc.unrealizedPnl)}">${fmtSignedYuan(hc.unrealizedPnl)}</span>
        </div>
        <div class="diag-price-cell">
          <span class="diag-cell-k">保护止损线</span>
          <strong class="diag-cell-v down">${hc.stopLoss > 0 ? hc.stopLoss.toFixed(pxDec) : "--"}</strong>
        </div>
        <div class="diag-price-cell">
          <span class="diag-cell-k">移动保护阶段</span>
          <strong class="diag-cell-v">${esc(stageLabel)}</strong>
        </div>
      </div>
      ${
        hasSell
          ? `<div class="diag-missing-banner">${esc(hc.sellTriggers.join("；"))}</div>`
          : `<div class="diag-foot-note">${esc(hc.actionAdvice)}</div>`
      }
    </section>`;
  }

  // 4. Redesigned Two-Row Dimension Score Breakdown Card
  const totalPct = Math.max(0, Math.min(100, scoreVal));
  const totalTone = scoreToneClass(scoreVal, thresh);
  const dimsHtml = (r.scoreBreakdown || [])
    .map(item => {
      const v = toFiniteNum(item.value) ?? 0;
      const mx = Math.max(1, Number(item.max || 10));
      const w = Math.max(0, Math.min(100, (v / mx) * 100));
      const tone = dimRatioTone(v, mx);
      const cleanNote = String(item.note || "").replace(/\s*\/\s*/g, " · ");
      return `<div class="diag-dim-item">
        <div class="diag-dim-head">
          <div class="diag-dim-title-wrap">
            <span class="diag-dim-name">${esc(item.label)}</span>
            ${cleanNote ? `<span class="diag-dim-note">${esc(cleanNote)}</span>` : ""}
          </div>
          <span class="diag-dim-score num"><strong class="${tone}">${v.toFixed(1)}</strong><span class="muted">/${mx}</span></span>
        </div>
        <div class="diag-dim-track" role="progressbar" aria-valuenow="${v.toFixed(1)}" aria-valuemin="0" aria-valuemax="${mx}">
          <div class="diag-dim-fill ${tone}" style="width:${w.toFixed(1)}%;"></div>
        </div>
      </div>`;
    })
    .join("");

  const scoreTitle = isEtf
    ? isMidday
      ? "ETF 午盘防骗炮明细"
      : "ETF 尾盘打分明细"
    : isMidday
    ? "午盘防骗炮得分明细"
    : "尾盘标准得分明细";

  const scoreCard =
    isNonEquityEtf || !Array.isArray(r.scoreBreakdown) || r.scoreBreakdown.length === 0
      ? ""
      : `<section class="card diag-score-card">
    <div class="diag-card-head">
      <h3 class="diag-section-title">${esc(scoreTitle)}</h3>
      <span class="diag-sub-meta num">总分 <strong>${scoreVal.toFixed(1)}</strong> · 门槛 ${thresh}</span>
    </div>
    <div class="diag-total-wrap">
      <div class="diag-total-track">
        <div class="diag-total-fill ${totalTone}" style="width:${totalPct.toFixed(1)}%;"></div>
        <span class="diag-thresh-line" style="left:${thresh}%;" title="开仓门槛 ${thresh} 分"></span>
      </div>
      <div class="diag-total-scale num">
        <span>0</span>
        <span class="diag-thresh-label" style="left:${thresh}%;">门槛 ${thresh}</span>
        <span>100</span>
      </div>
    </div>
    <div class="diag-dim-list">${dimsHtml}</div>
  </section>`;

  // 5. Tiered Checklist Card (Issues Expanded at Top, Passed Collapsed by Default)
  const taggedAll = [
    ...(r.hardChecks || []).map(it => ({ ...it, _group: "硬红线" })),
    ...(r.gateChecks || []).map(it => ({ ...it, _group: "开仓大门" })),
    ...(r.warningHints || []).map(it => ({ ...it, _group: "节奏提示" })),
  ];
  const statusOrder = { fail: 0, missing: 1, warn: 2 };
  const issues = taggedAll
    .filter(it => it.status !== "pass")
    .sort((a, b) => (statusOrder[a.status] ?? 9) - (statusOrder[b.status] ?? 9));
  const passed = taggedAll.filter(it => it.status === "pass");
  const failCount = issues.filter(it => it.status === "fail" || it.status === "missing").length;
  const warnCount = issues.filter(it => it.status === "warn").length;

  const summaryParts = [];
  if (failCount > 0) summaryParts.push(`${failCount} 项未通过`);
  if (warnCount > 0) summaryParts.push(`${warnCount} 项提示`);
  if (passed.length > 0) summaryParts.push(`${passed.length} 项通过`);

  const passedHardCnt = passed.filter(it => it._group === "硬红线").length;
  const passedGateCnt = passed.filter(it => it._group === "开仓大门").length;
  const passedDescParts = [];
  if (passedHardCnt > 0) passedDescParts.push(`硬红线 ${passedHardCnt}`);
  if (passedGateCnt > 0) passedDescParts.push(`大门 ${passedGateCnt}`);
  const passedDesc = passedDescParts.length > 0 ? `（${passedDescParts.join(" · ")}）` : "";

  const issuesHtml =
    issues.length > 0
      ? `<div class="diag-check-list">${issues.map(it => renderCheckRowHtml(it, it._group)).join("")}</div>`
      : passed.length > 0
      ? `<div class="diag-all-pass-banner">✓ 硬红线、三合一排雷与开仓大门已全部通过</div>`
      : "";

  const passedDetailsHtml =
    passed.length > 0
      ? `<details class="diag-passed-details">
          <summary class="diag-passed-summary">
            <span class="diag-passed-title">✓ ${passed.length} 项已通过${esc(passedDesc)}</span>
            <span class="diag-passed-open">展开 ▾</span>
            <span class="diag-passed-close">收起 ▴</span>
          </summary>
          <div class="diag-check-list diag-passed-list">
            ${passed.map(it => renderCheckRowHtml(it, it._group)).join("")}
          </div>
        </details>`
      : "";

  const checklistCard = `<section class="card diag-check-card">
    <div class="diag-card-head">
      <h3 class="diag-section-title">${isEtf ? "ETF 专属体检" : "实盘同源体检"}</h3>
      <span class="diag-sub-meta num">${esc(summaryParts.join(" · ") || "暂无项目")}</span>
    </div>
    ${issuesHtml}
    ${passedDetailsHtml}
  </section>`;

  // 6. 2x2 Price Matrix & Personal Sizing Card
  const lv = r.levels || {};
  const sz = r.sizing || {};
  const sizingHtml = !sz.hasAccount
    ? `<div class="diag-sizing-strip is-neutral">在顶部填写本金后，自动按整手、滑点与${isEtf ? "免印花税 / " : ""}免5/最低5元佣金算出建议买几百股。</div>`
    : sz.eligible && r.canBuy
    ? `<div class="diag-sizing-strip is-ready num">
        <div class="diag-sizing-main">建议买入 <strong>${sz.shares}股</strong> · 预计占用 <strong>${fmtYuan(sz.cash_needed)}</strong></div>
        <div class="diag-sizing-sub">${isEtf ? "免印花税 · " : ""}往返预估费率 ${((Number(sz.rt_fee_pct) || 0) * 100).toFixed(2)}%${sz.consolidated ? " · 弹性单只集中" : ""}</div>
      </div>`
    : `<div class="diag-sizing-strip is-neutral">仓位测算：${esc(sz.reason || (r.canBuy ? "可按本金开仓" : "当前未触发买入，不建议下单"))}</div>`;

  const levelsCard = isNonEquityEtf
    ? ""
    : `<section class="card diag-levels-card">
    <div class="diag-card-head">
      <h3 class="diag-section-title">条件单参考点位</h3>
      <span class="diag-status-text ${r.canBuy ? "up" : "muted"}">${r.canBuy ? "可设条件单" : "仅参考点位"}</span>
    </div>
    <div class="diag-price-grid num">
      <div class="diag-price-cell">
        <span class="diag-cell-k">参考现价</span>
        <strong class="diag-cell-v">${fmtPrice(lv.ref_price, pxDec)}</strong>
      </div>
      <div class="diag-price-cell">
        <span class="diag-cell-k">追高上限</span>
        <strong class="diag-cell-v">${fmtPrice(lv.max_buy_price, pxDec)}</strong>
      </div>
      <div class="diag-price-cell">
        <span class="diag-cell-k">初始止损</span>
        <strong class="diag-cell-v down">${fmtPrice(lv.stop_loss, pxDec)}</strong>
      </div>
      <div class="diag-price-cell">
        <span class="diag-cell-k">涨 6% 保本</span>
        <strong class="diag-cell-v up">${fmtPrice(lv.breakeven_trigger_price, pxDec)}</strong>
      </div>
    </div>
    <div class="diag-rules-box">
      <div><strong>移动止盈</strong>：涨 6% 保本，涨 10% 回撤 7% 止盈，涨 20% 回撤 6% 止盈，收盘破 10 日线离场。</div>
      <div><strong>放弃条件</strong>：${esc(lv.abandon_rule || "--")}</div>
    </div>
    ${sizingHtml}
  </section>`;

  // 7. Key Technicals & Capital Data Card
  const t = r.technicals || {};
  const ma5 = toFiniteNum(t.ma5);
  const ma10 = toFiniteNum(t.ma10);
  const ma20 = toFiniteNum(t.ma20);
  const high10 = toFiniteNum(t.high10);
  const volRatio5d = toFiniteNum(t.volRatio5d);
  const estTr = toFiniteNum(t.estTurnoverRate);
  const estYi = toFiniteNum(t.estTurnoverYi);
  const prev5Yi = toFiniteNum(t.prev5AvgTurnoverYi);
  const mainFlow = toFiniteNum(t.mainNetInflowYi);
  const bias5 = toFiniteNum(t.bias5Pct);
  const atr14 = toFiniteNum(t.atr14Pct);
  const lhbYi = toFiniteNum(t.lhbNetBuyYi);

  const lastTechCell = isEtf
    ? `<div class="diag-tech-cell">
        <span class="diag-cell-k">近5日均额 / 涨跌停</span>
        <strong class="diag-tech-v">${prev5Yi !== null ? `${prev5Yi.toFixed(2)}亿` : "--"} / ±${Number(r.limitPct || 10)}%</strong>
      </div>`
    : `<div class="diag-tech-cell">
        <span class="diag-cell-k">近5日龙虎榜</span>
        <strong class="diag-tech-v ${pctClass(lhbYi)}">${lhbYi !== null ? `${lhbYi >= 0 ? "+" : ""}${lhbYi.toFixed(2)}亿` : "未上榜"}</strong>
      </div>`;

  const techCard = `<section class="card diag-tech-card">
    <div class="diag-card-head">
      <h3 class="diag-section-title">均线与资金数据</h3>
    </div>
    <div class="diag-tech-grid num">
      <div class="diag-tech-cell">
        <span class="diag-cell-k">5日 / 10日线</span>
        <strong class="diag-tech-v">${ma5 !== null ? ma5.toFixed(pxDec) : "--"} / ${ma10 !== null ? ma10.toFixed(pxDec) : "--"}</strong>
      </div>
      <div class="diag-tech-cell">
        <span class="diag-cell-k">20日线 / 10日高</span>
        <strong class="diag-tech-v">${ma20 !== null ? ma20.toFixed(pxDec) : "--"} / ${high10 !== null ? high10.toFixed(pxDec) : "--"}</strong>
      </div>
      <div class="diag-tech-cell">
        <span class="diag-cell-k">5日量比 / 换手</span>
        <strong class="diag-tech-v">${volRatio5d !== null ? `${volRatio5d.toFixed(2)}倍` : "--"} / ${estTr !== null ? `${estTr.toFixed(1)}%` : "--"}</strong>
      </div>
      <div class="diag-tech-cell">
        <span class="diag-cell-k">折算成交 / 主力</span>
        <strong class="diag-tech-v">${estYi !== null ? `${estYi.toFixed(1)}亿` : "--"} / <span class="${pctClass(mainFlow)}">${mainFlow !== null ? `${mainFlow >= 0 ? "+" : ""}${mainFlow.toFixed(2)}亿` : "--"}</span></strong>
      </div>
      <div class="diag-tech-cell">
        <span class="diag-cell-k">5日乖离 / ATR14</span>
        <strong class="diag-tech-v">${bias5 !== null ? `${bias5 >= 0 ? "+" : ""}${bias5.toFixed(1)}%` : "--"} / ${atr14 !== null ? `${atr14.toFixed(1)}%` : "--"}</strong>
      </div>
      ${lastTechCell}
    </div>
    <div class="diag-disclaimer">诊股模型与实盘策略同源，仅供量化学习与复盘研究，不构成任何证券投资建议。</div>
  </section>`;

  return `${searchCard}${heroCard}${holdingCard}${scoreCard}${checklistCard}${levelsCard}${techCard}`;
}
