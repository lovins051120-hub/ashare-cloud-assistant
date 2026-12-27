/**
 * Pure HTML renderer for the "诊股" tab (quant diagnosis aligned 100% with live trading model).
 * Combines live model rules + daily_stock_analysis ✓/⚠️/❌ checklist + quant-risk fail-closed integrity.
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

function checkIconHtml(status) {
  if (status === "pass") return `<span class="diag-icon pass" aria-label="通过">✓</span>`;
  if (status === "warn") return `<span class="diag-icon warn" aria-label="提示">!</span>`;
  if (status === "missing") return `<span class="diag-icon missing" aria-label="缺失">?</span>`;
  return `<span class="diag-icon fail" aria-label="未通过">✕</span>`;
}

function stageBadgeHtml(stage) {
  if (stage === "刚启动" || stage === "走强") return `<span class="badge badge-red">${esc(stage)}</span>`;
  if (stage === "过热") return `<span class="badge badge-warn">${esc(stage)}</span>`;
  if (stage === "退潮") return `<span class="badge badge-green">${esc(stage)}</span>`;
  return `<span class="badge">${esc(stage || "非主线前排")}</span>`;
}

function verdictBadgeClass(tone) {
  if (tone === "up") return "badge-red";
  if (tone === "down") return "badge-green";
  return "badge-warn";
}

function renderCheckGroupHtml(title, items) {
  if (!Array.isArray(items) || items.length === 0) return "";
  return `<div class="diag-check-group">
    <div class="diag-group-title">${esc(title)}</div>
    <div class="diag-check-list">
      ${items
        .map(
          it => `<div class="diag-check-row">
            ${checkIconHtml(it.status)}
            <div class="diag-check-body">
              <div class="diag-check-label">${esc(it.label)}</div>
              <div class="muted diag-check-detail">${esc(it.detail)}</div>
            </div>
          </div>`
        )
        .join("")}
    </div>
  </div>`;
}

export function renderDiagnoseTabHtml({
  codeInput = "",
  mode = "close",
  loading = false,
  error = "",
  result = null,
  quickChips = [],
  history = [],
} = {}) {
  const isMidday = mode === "midday";

  // 1. Search & Mode Card
  const chipsList = [];
  const seen = new Set();
  for (const ch of quickChips || []) {
    if (!ch?.code || seen.has(ch.code)) continue;
    seen.add(ch.code);
    chipsList.push(
      `<button type="button" class="bt-chip ${String(codeInput) === String(ch.code) ? "active" : ""}" data-diag-code="${esc(ch.code)}">${esc(ch.name || ch.code)} <span class="muted num">${esc(ch.code)}</span>${ch.tag ? ` · ${esc(ch.tag)}` : ""}</button>`
    );
  }
  for (const h of history || []) {
    if (!h?.code || seen.has(h.code)) continue;
    seen.add(h.code);
    chipsList.push(
      `<button type="button" class="bt-chip ${String(codeInput) === String(h.code) ? "active" : ""}" data-diag-code="${esc(h.code)}">${esc(h.name || h.code)} <span class="muted num">${esc(h.code)}</span></button>`
    );
  }

  const searchCard = `<div class="card">
    <div class="card-header">
      <span class="card-title">量化模型诊股</span>
      <span class="badge badge-blue">与实盘同一套规则</span>
    </div>
    <form id="diagnose-form" class="diag-search-form" novalidate>
      <input id="diagnose-code-input" name="code" type="text" inputmode="numeric" maxlength="10" placeholder="输入6位股票代码，如 600584" value="${esc(codeInput)}" />
      <button type="submit" id="btn-diag-run" class="btn btn-primary ${loading ? "is-loading" : ""}" ${loading ? "disabled" : ""}>
        ${loading ? '<span class="btn-spinner" aria-hidden="true"></span><span>诊股中</span>' : "<span>开始诊股</span>"}
      </button>
    </form>
    <div class="diag-mode-row" role="tablist" aria-label="诊股模型口径">
      <button type="button" role="tab" aria-selected="${!isMidday}" class="bt-chip ${!isMidday ? "active" : ""}" data-diag-mode="close">尾盘5维标准 · 门槛72分</button>
      <button type="button" role="tab" aria-selected="${isMidday}" class="bt-chip ${isMidday ? "active" : ""}" data-diag-mode="midday">午盘6维防骗炮 · 门槛76分</button>
    </div>
    ${
      chipsList.length > 0
        ? `<div class="diag-chips-wrap">
            <div class="muted" style="font-size:11.5px;margin-bottom:5px;">快捷诊股</div>
            <div class="bt-chips">${chipsList.slice(0, 8).join("")}</div>
          </div>`
        : ""
    }
  </div>`;

  if (loading && !result) {
    return `${searchCard}
      <div class="card">
        <div class="card-title">正在直连行情、日K线、公告/解禁/预亏与龙虎榜…</div>
        <div class="signal-foot">手机端本地按实盘同源量化公式实时体检，不经中转服务器。</div>
      </div>`;
  }

  if (error) {
    return `${searchCard}
      <div class="card">
        <div class="card-title up">诊股拉取失败</div>
        <div class="signal-foot">${esc(error)}</div>
      </div>`;
  }

  if (!result) {
    return `${searchCard}
      <div class="card">
        <div class="card-header"><span class="card-title">怎么用量化诊股？</span></div>
        <div class="guide-step"><strong>1. 严格复用实盘标准</strong>：同一套沪深主板红线、三合一排雷（近30天公告/解禁/预亏）、四指数 20/60 日线深熊门控与 5 维 / 午盘 6 维打分。</div>
        <div class="guide-step"><strong>2. 结合你的本金算仓</strong>：自动按顶部填好的本金、可用现金、仓位上限与最低 5 元/免 5 佣金算出可买股数和条件单点位；已持有该股还会顺手做卖出体检。</div>
        <div class="guide-step"><strong>3. 关键数据缺失宁可拦截</strong>：任何排雷或 K 线接口失败时都会直接标红提示，绝不凑合给“可买”。</div>
      </div>`;
  }

  // 2. Verdict Hero Card
  const r = result;
  const px = toFiniteNum(r.price);
  const pct = toFiniteNum(r.pctChg);
  const scoreVal = toFiniteNum(r.score) ?? 0;
  const thresh = Number(r.scoreThreshold || 72);
  const missingBanner =
    Array.isArray(r.missingDataLabels) && r.missingDataLabels.length > 0
      ? `<div class="alert-banner" style="margin:8px 0 0;">数据缺失拦截（fail-closed）：${esc(r.missingDataLabels.join("、"))}拉取失败，禁止按完整买点下单。</div>`
      : "";

  const heroCard = `<div class="card diag-hero-card ${loading ? "is-loading" : ""}">
    <div class="card-header">
      <div>
        <span class="badge ${verdictBadgeClass(r.verdictTone)}">${esc(r.verdictLabel)}</span>
        ${stageBadgeHtml(r.board?.stage)}
      </div>
      <span class="muted num" style="font-size:11.5px;">${esc(String(r.quoteTime || "").slice(5, 16))}</span>
    </div>
    <div class="diag-stock-head">
      <div class="diag-stock-title">
        <strong>${esc(r.name)}</strong>
        <span class="muted num">${esc(r.code)}</span>
        ${r.board?.board_name ? `<span class="badge">${esc(r.board.board_name)}</span>` : ""}
      </div>
      <div class="diag-stock-price num">
        <strong class="${pctClass(pct)}">${px !== null ? px.toFixed(2) : "--"}</strong>
        <span class="${pctClass(pct)}" style="font-size:12.5px;font-weight:700;">${fmtPct(pct)}</span>
      </div>
    </div>
    <div class="diag-verdict-summary">${esc(r.verdictSummary)}</div>
    ${missingBanner}
  </div>`;

  // 3. Holding Exit Checkup Card (if user currently holds this stock)
  let holdingCard = "";
  if (r.holdingCheck) {
    const hc = r.holdingCheck;
    const hasSell = Array.isArray(hc.sellTriggers) && hc.sellTriggers.length > 0;
    holdingCard = `<div class="card">
      <div class="card-header">
        <span class="card-title ${hasSell ? "up" : ""}">你当前持有该股 · 卖出体检</span>
        <span class="badge ${hasSell ? "badge-red" : "badge-blue"}">${hasSell ? "触发提醒" : "正常持有"}</span>
      </div>
      <div class="signal-grid num">
        <div>持仓股数：<strong>${hc.shares}股</strong></div>
        <div>持仓成本：<strong>${Number(hc.avgCost).toFixed(3)}</strong></div>
        <div>浮盈亏：<strong class="${pctClass(hc.unrealizedPnl)}">${fmtPct(hc.returnPct)}</strong></div>
        <div>盈亏额：<strong class="${pctClass(hc.unrealizedPnl)}">${fmtSignedYuan(hc.unrealizedPnl)}</strong></div>
        <div>当前止损/保本线：<span class="down">${hc.stopLoss > 0 ? hc.stopLoss.toFixed(2) : "--"}</span></div>
        <div>保护阶段：${esc(hc.trailingStage === "trailing_2" ? "高位锁利" : hc.trailingStage === "trailing_1" ? "移动止盈" : hc.trailingStage === "breakeven" ? "已保本" : "初始止损")}</div>
      </div>
      ${
        hasSell
          ? `<div class="alert-banner" style="margin:8px 0 0;">${esc(hc.sellTriggers.join("；"))}</div>`
          : `<div class="signal-foot">${esc(hc.actionAdvice)}</div>`
      }
    </div>`;
  }

  // 4. Score Breakdown Card
  const scorePct = Math.max(0, Math.min(100, scoreVal));
  const scoreCard = `<div class="card">
    <div class="card-header">
      <span class="card-title">${isMidday ? "午盘 6 维量化打分" : "尾盘 5 维量化打分"}</span>
      <span class="num"><strong class="${scoreVal >= thresh ? "up" : ""}" style="font-size:17px;">${scoreVal.toFixed(1)}</strong> <span class="muted">/ 100 · 门槛 ${thresh}</span></span>
    </div>
    <div class="sent-bar-wrap" style="margin-top:4px;">
      <div class="sent-bar-track">
        <div class="sent-zone" style="left:${thresh}%;width:${100 - thresh}%;"></div>
        <div class="sent-fill ${scoreVal >= thresh ? "tone-warm" : "tone-cool"}" style="width:${scorePct}%;"></div>
        <div class="sent-needle" style="left:${scorePct}%;"></div>
      </div>
    </div>
    <div class="sent-comp-list" style="margin-top:10px;">
      ${(r.scoreBreakdown || [])
        .map(item => {
          const v = toFiniteNum(item.value) ?? 0;
          const mx = Math.max(1, Number(item.max || 10));
          const w = Math.max(0, Math.min(100, Math.round((v / mx) * 100)));
          return `<div class="sent-comp-row">
            <span class="sent-comp-name">${esc(item.label)}</span>
            <span class="sent-comp-bar"><span class="sent-comp-fill" style="width:${w}%"></span></span>
            <span class="sent-comp-val num">${v.toFixed(1)}/${mx}</span>
          </div>
          ${item.note ? `<div class="muted diag-score-note">${esc(item.note)}</div>` : ""}`;
        })
        .join("")}
    </div>
  </div>`;

  // 5. Structured ✓ / ⚠️ / ❌ Checklist Card
  const checklistCard = `<div class="card">
    <div class="card-header">
      <span class="card-title">实盘同源体检清单</span>
      <span class="muted" style="font-size:11.5px;">✓通过 · ✕拦截 · !提示</span>
    </div>
    ${renderCheckGroupHtml("硬红线与三合一排雷", r.hardChecks)}
    ${renderCheckGroupHtml("大盘、板块与买点大门", r.gateChecks)}
    ${
      Array.isArray(r.warningHints) && r.warningHints.length > 0
        ? renderCheckGroupHtml("短线节奏预警灯（仅作风险提示，不改模型规则）", r.warningHints)
        : ""
    }
  </div>`;

  // 6. Trade Levels & Personal Sizing Card
  const lv = r.levels || {};
  const sz = r.sizing || {};
  const bePrice = toFiniteNum(lv.breakeven_trigger_price);
  const sizingHtml = !sz.hasAccount
    ? `<div class="signal-foot">在顶部填写你的本金后，自动按整手、滑点与最低5元/免5佣金算出建议买几百股。</div>`
    : sz.eligible && r.canBuy
    ? `<div class="diag-sizing-box num">
        <div>建议股数：<strong>${sz.shares}股</strong> · 预计占用 <strong>${fmtYuan(sz.cash_needed)}</strong></div>
        <div class="muted" style="font-size:11.5px;">往返预估费率 ${((Number(sz.rt_fee_pct) || 0) * 100).toFixed(2)}%${sz.consolidated ? " · 弹性单只集中" : ""}</div>
      </div>`
    : `<div class="signal-foot ${r.canBuy ? "" : "muted"}">仓位测算：${esc(sz.reason || (r.canBuy ? "可按本金开仓" : "当前未触发买入，不建议下单"))}</div>`;

  const levelsCard = `<div class="card">
    <div class="card-header">
      <span class="card-title">条件单点位与仓位测算</span>
      <span class="badge ${r.canBuy ? "badge-red" : ""}">${r.canBuy ? "可设条件单" : "仅参考点位"}</span>
    </div>
    <div class="signal-grid num">
      <div>参考价：<strong>${toFiniteNum(lv.ref_price) !== null ? Number(lv.ref_price).toFixed(2) : "--"}</strong></div>
      <div>追高上限：<strong>${toFiniteNum(lv.max_buy_price) !== null ? Number(lv.max_buy_price).toFixed(2) : "--"}</strong></div>
      <div>初始止损：<span class="down"><strong>${toFiniteNum(lv.stop_loss) !== null ? Number(lv.stop_loss).toFixed(2) : "--"}</strong></span></div>
      <div>涨6%保本：<span class="up"><strong>${bePrice !== null && bePrice > 0 ? bePrice.toFixed(2) : "--"}</strong></span></div>
    </div>
    <div class="signal-foot">移动止盈规则：涨6%上移保本，涨10%高点回撤7%止盈（至少锁2%），涨20%回撤6%止盈，收盘破10日线离场。</div>
    <div class="signal-foot">放弃条件：${esc(lv.abandon_rule || "--")}</div>
    ${sizingHtml}
  </div>`;

  // 7. Key Technicals Card
  const t = r.technicals || {};
  const techCard = `<div class="card">
    <div class="card-header"><span class="card-title">关键均线与资金数据</span></div>
    <div class="eco-grid num">
      <div class="eco-cell"><span class="eco-k">5日线 / 10日线</span><strong>${t.ma5 !== null ? t.ma5.toFixed(2) : "--"} / ${t.ma10 !== null ? t.ma10.toFixed(2) : "--"}</strong></div>
      <div class="eco-cell"><span class="eco-k">20日线 / 10日新高</span><strong>${t.ma20 !== null ? t.ma20.toFixed(2) : "--"} / ${t.high10 !== null ? t.high10.toFixed(2) : "--"}</strong></div>
      <div class="eco-cell"><span class="eco-k">5日量比 / 折算换手</span><strong>${t.volRatio5d !== null ? `${t.volRatio5d.toFixed(2)}倍` : "--"} / ${t.estTurnoverRate !== null ? `${t.estTurnoverRate.toFixed(1)}%` : "--"}</strong></div>
      <div class="eco-cell"><span class="eco-k">折算成交 / 主力净流</span><strong>${t.estTurnoverYi !== null ? `${t.estTurnoverYi.toFixed(2)}亿` : "--"} / <span class="${pctClass(t.mainNetInflowYi)}">${t.mainNetInflowYi !== null ? `${t.mainNetInflowYi >= 0 ? "+" : ""}${t.mainNetInflowYi.toFixed(2)}亿` : "--"}</span></strong></div>
      <div class="eco-cell"><span class="eco-k">5日乖离 / 14日ATR</span><strong>${t.bias5Pct !== null ? `${t.bias5Pct >= 0 ? "+" : ""}${t.bias5Pct.toFixed(1)}%` : "--"} / ${t.atr14Pct !== null ? `${t.atr14Pct.toFixed(1)}%` : "--"}</strong></div>
      <div class="eco-cell"><span class="eco-k">近5日龙虎榜净买</span><strong class="${pctClass(t.lhbNetBuyYi)}">${t.lhbNetBuyYi !== null ? `${t.lhbNetBuyYi >= 0 ? "+" : ""}${t.lhbNetBuyYi.toFixed(2)}亿` : "近5日未上榜"}</strong></div>
    </div>
  </div>`;

  return `${searchCard}${heroCard}${holdingCard}${scoreCard}${checklistCard}${levelsCard}${techCard}`;
}
