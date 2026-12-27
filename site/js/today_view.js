/**
 * Pure HTML template renderers for the redesigned Today ("今日") tab:
 *   1. Market sentiment 0-100 visual gauge + collapsible 8-component breakdown
 *   2. Full-market breadth red/gray/green tug-of-war bar
 *   3. Limit-up / limit-down / blown-board ("炸板") 3-color cards + relay & volume strip
 *   4. STAR ETF 4-column headered table (footnote removed)
 *   5. Quantified financial news card with bull/bear scoring, sector tags & filter pills
 *   6. Redesigned 20:30 afterhours ("收盘复盘") 6-module layout
 */

const INDEX_ORDER = ["000001", "399001", "399006", "000688", "000300"];

const SENTIMENT_COMPONENTS_META = [
  { key: "breadth_25", label: "涨跌家数比", max: 25 },
  { key: "volume_20", label: "两市成交量能", max: 20 },
  { key: "zt_net_12", label: "涨跌停净差", max: 12 },
  { key: "zb_rate_10", label: "炸板率", max: 10 },
  { key: "margin_10", label: "两融5日变动", max: 10 },
  { key: "prev_zt_8", label: "昨涨停溢价", max: 8 },
  { key: "max_lbc_8", label: "最高连板", max: 8 },
  { key: "promo_7", label: "连板晋级率", max: 7 },
];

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
  if (n === null || Math.abs(n) < 1e-9) return "";
  return n > 0 ? "up" : "down";
}

function fmtYuan(v) {
  const n = toFiniteNum(v);
  if (n === null) return "--";
  return `¥${n.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function fmtYiSigned(v) {
  const n = toFiniteNum(v);
  if (n === null) return "--";
  const clean = Math.abs(n) < 0.005 ? 0 : n;
  const sign = clean > 0 ? "+" : clean < 0 ? "-" : "";
  return `${sign}${Math.abs(clean).toFixed(2)}亿`;
}

function cleanSentimentTag(label, score) {
  const raw = String(label || "").trim();
  if (raw) {
    const first = raw.split(/[（(]/)[0].trim();
    if (first) return first;
  }
  const s = toFiniteNum(score);
  if (s === null) return "盘面观察";
  if (s >= 80) return "情绪过热";
  if (s >= 65) return "赚钱效应强";
  if (s >= 45) return "震荡偏暖";
  if (s >= 30) return "偏冷分歧";
  return "冰点退潮";
}

function sentimentToneClass(score) {
  const s = toFiniteNum(score);
  if (s === null) return "";
  if (s >= 82) return "warn";
  if (s >= 45) return "up";
  if (s >= 30) return "warn";
  return "down";
}

function sentimentBadgeClass(score) {
  const s = toFiniteNum(score);
  if (s === null) return "badge";
  if (s >= 82) return "badge badge-warn";
  if (s >= 45) return "badge badge-red";
  if (s >= 30) return "badge badge-warn";
  return "badge badge-green";
}

function flattenNestedParens(text) {
  const s = String(text || "").trim();
  if (!s) return "";
  return s
    .replace(/[（(]/g, " · ")
    .replace(/[）)]/g, "")
    .replace(/\s*·\s*·\s*/g, " · ")
    .replace(/^\s*·\s*|\s*·\s*$/g, "")
    .trim();
}

function stageBadgeHtml(stage) {
  if (stage === "刚启动") return `<span class="badge badge-red">刚启动</span>`;
  if (stage === "走强") return `<span class="badge badge-red">走强</span>`;
  if (stage === "过热") return `<span class="badge badge-warn">过热</span>`;
  if (stage === "退潮") return `<span class="badge badge-green">退潮</span>`;
  return `<span class="badge">${esc(stage || "观察")}</span>`;
}

function formatRegimeBadgeHtml(marketRegime) {
  if (!marketRegime || !marketRegime.regime) return "";
  const above = Number(marketRegime.above_count ?? marketRegime.above_ma20_count ?? 0);
  const total = Number(marketRegime.total_count ?? marketRegime.valid_index_count ?? 4);
  if (marketRegime.regime === "attack") {
    return `<span class="badge badge-red">进攻期 · ${above}/${total}站20日线</span>`;
  }
  if (marketRegime.regime === "caution") {
    return `<span class="badge badge-warn">偏弱观望 · ${above}/${total}站20日线</span>`;
  }
  return `<span class="badge badge-green">退潮空头 · ${above}/${total}站20日线</span>`;
}

function getBeijingDateStr(now = new Date()) {
  const bj = new Date(now.getTime() + 8 * 3600 * 1000);
  const y = bj.getUTCFullYear();
  const m = String(bj.getUTCMonth() + 1).padStart(2, "0");
  const d = String(bj.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function formatNewsTimeLabel(timeBj, now = new Date()) {
  const s = String(timeBj || "").trim();
  if (s.length < 16) return s || "--";
  const datePart = s.slice(0, 10);
  const hhmm = s.slice(11, 16);
  const todayBj = getBeijingDateStr(now);
  if (datePart === todayBj) return `今日 ${hhmm}`;
  return `${s.slice(5, 10)} ${hhmm}`;
}

export function renderSentimentDashboardHtml(card, options = {}) {
  const sent = card?.sentiment || {};
  const score = toFiniteNum(sent.score);
  if (!sent.applicable || score === null) return "";

  const m = sent.metrics || {};
  const comps = sent.components || {};
  const scoreInt = Math.round(score);
  const scorePos = Math.max(2, Math.min(98, score));
  const toneCls = sentimentToneClass(score);
  const tagText = cleanSentimentTag(sent.label, score);

  // 1. 0-100 Sentiment Gauge + collapsible 8-component breakdown
  const hasComps = SENTIMENT_COMPONENTS_META.some(c => toFiniteNum(comps[c.key]) !== null);
  const compRowsHtml = hasComps
    ? SENTIMENT_COMPONENTS_META.map(c => {
        const val = toFiniteNum(comps[c.key]);
        const vSafe = val !== null ? Math.max(0, Math.min(c.max, val)) : 0;
        const pct = c.max > 0 ? (vSafe / c.max) * 100 : 0;
        const fillCls = pct >= 60 ? "up" : pct <= 30 ? "down" : "warn";
        return `<div class="sent-comp-row num">
          <span class="sent-comp-name">${esc(c.label)}</span>
          <div class="sent-comp-track"><div class="sent-comp-fill ${fillCls}" style="width:${pct.toFixed(1)}%"></div></div>
          <span class="sent-comp-val">${val !== null ? vSafe.toFixed(1) : "--"}<span class="muted">/${c.max}</span></span>
        </div>`;
      }).join("")
    : "";

  const gaugeHtml = `
    <div class="sent-block">
      <div class="sent-top-row">
        <div class="sent-score-wrap num">
          <span class="sent-title">大盘情绪</span>
          <strong class="sent-score-big ${toneCls}">${scoreInt}</strong>
          <span class="sent-score-max">/ 100</span>
        </div>
        <span class="${sentimentBadgeClass(score)}">${esc(tagText)}</span>
      </div>
      <div class="sent-gauge" role="img" aria-label="大盘情绪 ${scoreInt} / 100">
        <div class="sent-gauge-track">
          <span class="sent-seg seg-cold" style="width:30%"></span>
          <span class="sent-seg seg-cool" style="width:15%"></span>
          <span class="sent-seg seg-buy" style="width:37%"></span>
          <span class="sent-seg seg-hot" style="width:18%"></span>
        </div>
        <span class="sent-gauge-dot ${toneCls}" style="left:${scorePos.toFixed(1)}%"></span>
      </div>
      <div class="sent-scale-labels num">
        <span>0 冰点</span>
        <span class="sent-scale-buy">45–82 可开仓区</span>
        <span>100 过热</span>
      </div>
      ${
        hasComps
          ? `<details class="sent-details">
              <summary class="sent-details-summary">
                <span>8项打分拆解 · 满分100</span>
                <span class="sent-toggle-open">展开 ▾</span>
                <span class="sent-toggle-close">收起 ▴</span>
              </summary>
              <div class="sent-comp-list">${compRowsHtml}</div>
            </details>`
          : ""
      }
    </div>`;

  // 2. Full-market breadth red-gray-green tug-of-war bar
  const upCnt = Math.max(0, Math.round(toFiniteNum(m.up_count) ?? 0));
  const downCnt = Math.max(0, Math.round(toFiniteNum(m.down_count) ?? 0));
  const flatCnt = Math.max(0, Math.round(toFiniteNum(m.flat_count) ?? 0));
  const totalCnt = Math.max(upCnt + downCnt + flatCnt, 1);
  const upPct = (upCnt / totalCnt) * 100;
  const flatPct = (flatCnt / totalCnt) * 100;
  const downPct = Math.max(0, 100 - upPct - flatPct);

  const breadthHtml = `
    <div class="breadth-block">
      <div class="breadth-head num">
        <div class="breadth-side up"><strong>涨 ${upCnt}家</strong> <span class="breadth-pct">${upPct.toFixed(1)}%</span></div>
        <div class="breadth-mid muted">平 ${flatCnt}</div>
        <div class="breadth-side down"><span class="breadth-pct">${downPct.toFixed(1)}%</span> <strong>跌 ${downCnt}家</strong></div>
      </div>
      <div class="breadth-bar" role="img" aria-label="涨 ${upCnt} 家，平 ${flatCnt} 家，跌 ${downCnt} 家">
        <span class="breadth-seg-up" style="width:${upPct.toFixed(2)}%"></span>
        <span class="breadth-seg-flat" style="width:${flatPct.toFixed(2)}%"></span>
        <span class="breadth-seg-down" style="width:${downPct.toFixed(2)}%"></span>
        <span class="breadth-midline" aria-hidden="true"></span>
      </div>
    </div>`;

  // 3. Limit-up / Limit-down / Blown-board ("炸板") 3-color semantic cards + relay & volume strip
  const ztCnt = Math.max(0, Math.round(toFiniteNum(m.zt_count) ?? 0));
  const dtCnt = Math.max(0, Math.round(toFiniteNum(m.dt_count) ?? 0));
  const zbCnt = toFiniteNum(m.zb_count);
  const zbRate = toFiniteNum(m.zb_rate_pct);
  const maxLbc = Math.max(0, Math.round(toFiniteNum(m.max_lbc) ?? 0));
  const lb2Plus = Math.max(0, Math.round(toFiniteNum(m.lb2_plus_count) ?? 0));
  const prevZtAvg = toFiniteNum(m.prev_zt_avg_pct);
  const promoRate = toFiniteNum(m.promo_rate_pct);
  const isClosed = card?.slot === "afterhours";
  const turnoverYi = toFiniteNum(isClosed ? m.sh_sz_turnover_yi : (m.est_full_day_turnover_yi ?? m.sh_sz_turnover_yi));
  const volRatio = toFiniteNum(m.vol_ratio_20d);
  const rz5d = toFiniteNum(m.rz_5d_pct);
  const rzyeYi = toFiniteNum(card?.margin_info?.ok ? card.margin_info.rzye_yi : null);

  const ztSub = maxLbc > 0 ? `最高 ${maxLbc} 连板${lb2Plus > 0 ? ` · ${lb2Plus}只连板` : ""}` : "暂无连板高度";
  const dtSub = dtCnt > 0 ? `涨跌停比 ${(ztCnt / dtCnt).toFixed(2)}` : "全市场无跌停";
  const zbSub = zbRate !== null ? `炸板率 ${zbRate.toFixed(1)}%` : "炸板数据暂缺";
  const zbWarnHot = zbRate !== null && zbRate >= 35;

  const limitTotal = Math.max(ztCnt + dtCnt, 1);
  const ztShare = (ztCnt / limitTotal) * 100;
  const volTag = volRatio !== null ? (volRatio >= 1.05 ? "放量" : volRatio <= 0.85 ? "缩量" : "平量") : "";

  const limitsHtml = `
    <div class="limit-grid num">
      <div class="limit-card limit-card-up">
        <div class="limit-label">涨停</div>
        <div class="limit-val up">${ztCnt}</div>
        <div class="limit-sub">${esc(ztSub)}</div>
      </div>
      <div class="limit-card limit-card-down">
        <div class="limit-label">跌停</div>
        <div class="limit-val down">${dtCnt}</div>
        <div class="limit-sub">${esc(dtSub)}</div>
      </div>
      <div class="limit-card limit-card-warn">
        <div class="limit-label">炸板</div>
        <div class="limit-val ${zbWarnHot ? "up" : "warn"}">${zbCnt !== null ? Math.round(zbCnt) : "--"}</div>
        <div class="limit-sub ${zbWarnHot ? "up" : ""}">${esc(zbSub)}</div>
      </div>
    </div>
    ${
      ztCnt + dtCnt > 0
        ? `<div class="limit-ratio-track" aria-hidden="true">
             <span class="limit-ratio-up" style="width:${ztShare.toFixed(1)}%"></span>
           </div>`
        : ""
    }
    <div class="eco-strip num">
      <div class="eco-cell">
        <span class="eco-k">昨涨停溢价</span>
        <strong class="${pctClass(prevZtAvg)}">${fmtPct(prevZtAvg)}</strong>
      </div>
      <div class="eco-cell">
        <span class="eco-k">连板晋级率</span>
        <strong>${promoRate !== null ? `${promoRate.toFixed(1)}%` : "--"}</strong>
      </div>
      <div class="eco-cell">
        <span class="eco-k">${isClosed ? "全天成交" : "预估全天"}</span>
        <strong>${turnoverYi !== null ? `${Math.round(turnoverYi).toLocaleString("zh-CN")}亿` : "--"}${volRatio !== null ? ` · ${volRatio.toFixed(2)}倍${volTag}` : ""}</strong>
      </div>
      <div class="eco-cell">
        <span class="eco-k">${rzyeYi !== null ? `两融 ${(rzyeYi / 10000).toFixed(2)}万亿 · 5日` : "两融5日变动"}</span>
        <strong class="${pctClass(rz5d)}">${fmtPct(rz5d)}</strong>
      </div>
    </div>`;

  const inner = `${gaugeHtml}${breadthHtml}${limitsHtml}`;
  if (options.wrapInCard) {
    return `<div class="card">
      <div class="card-header">
        <span class="card-title">盘面情绪与短线生态</span>
        <span class="muted num">${esc(card?.data_time || "")}</span>
      </div>
      ${inner}
    </div>`;
  }
  return `<div class="today-dash">${inner}</div>`;
}

export function renderStarEtfCardHtml(card, settings = {}) {
  const etfs = card?.etf_panel?.ok ? card.etf_panel.items || [] : [];
  const shouldShow =
    settings?.showEtfPanel !== false &&
    (etfs.length > 0 || (card?.slot !== "weekend" && card?.slot !== "premarket"));
  if (!shouldShow) return "";

  return `<div class="card">
    <div class="card-header">
      <span class="card-title">科创ETF风向参考</span>
      <span class="badge">独立参考</span>
    </div>
    ${
      etfs.length === 0
        ? `<div class="muted">本时段科创ETF行情暂缺</div>`
        : `<div class="etf-table num">
            <div class="etf-head">
              <span>名称</span>
              <span class="etf-col-r">现价</span>
              <span class="etf-col-r">涨跌幅</span>
              <span class="etf-col-r">成交额</span>
            </div>
            ${etfs
              .map(it => {
                const px = toFiniteNum(it.price);
                const pct = toFiniteNum(it.pct_chg);
                const amt = toFiniteNum(it.amount_yi);
                return `<div class="etf-row">
                  <div class="etf-name-cell">
                    <strong>${esc(it.name)}</strong>
                    <span class="etf-code muted">${esc(it.code)}</span>
                  </div>
                  <div class="etf-col-r">${px !== null ? px.toFixed(3) : "--"}</div>
                  <div class="etf-col-r"><strong class="${pctClass(pct)}">${fmtPct(pct)}</strong></div>
                  <div class="etf-col-r muted">${amt !== null ? `${amt.toFixed(1)}亿` : "--"}</div>
                </div>`;
              })
              .join("")}
          </div>`
    }
  </div>`;
}

function selectFreshestNewsSource(card, newsFeed) {
  const cardTs = String(card?.run_time_bj || "");
  const feedTs = String(newsFeed?.updated_at_bj || "");
  const cardItems = Array.isArray(card?.top_news) ? card.top_news : [];
  const feedItems = Array.isArray(newsFeed?.items) ? newsFeed.items : [];

  if (newsFeed && newsFeed.status === "error" && (!cardTs || feedTs >= cardTs)) {
    return {
      status: "error",
      error: String(newsFeed.error || "快讯接口暂不可用"),
      updatedAtBj: feedTs,
      summary: null,
      items: [],
    };
  }

  if (newsFeed && feedItems.length > 0 && (!cardTs || feedTs >= cardTs || cardItems.length === 0)) {
    return {
      status: "ok",
      error: "",
      updatedAtBj: feedTs,
      summary: newsFeed.summary && Object.keys(newsFeed.summary).length > 0 ? newsFeed.summary : null,
      items: feedItems,
    };
  }

  return {
    status: "ok",
    error: "",
    updatedAtBj: cardTs,
    summary: card?.news_summary && Object.keys(card.news_summary).length > 0 ? card.news_summary : null,
    items: cardItems,
  };
}

export function renderNewsCardHtml({ card, newsFeed = null, filter = "all", expandedIds = {}, now = new Date() }) {
  const src = selectFreshestNewsSource(card, newsFeed);
  const shortUpd = src.updatedAtBj ? src.updatedAtBj.slice(5, 16) : "";

  if (src.status === "error") {
    return `<div class="card">
      <div class="card-header">
        <span class="card-title">核心快讯 · 消息面量化</span>
        <span class="badge badge-red">快讯源异常</span>
      </div>
      <div class="news-error-box">
        快讯源暂不可用${shortUpd ? ` · ${esc(shortUpd)}` : ""}：${esc(src.error)}。为防误导，本栏不用旧闻顶替。
      </div>
    </div>`;
  }

  const allItems = src.items || [];
  const sum = src.summary;
  const bullCnt = sum ? Number(sum.bullish_count ?? 0) : allItems.filter(it => it.direction === "bullish").length;
  const bearCnt = sum ? Number(sum.bearish_count ?? 0) : allItems.filter(it => it.direction === "bearish").length;
  const neutCnt = sum ? Number(sum.neutral_count ?? 0) : Math.max(0, allItems.length - bullCnt - bearCnt);
  const totalCnt = Math.max(bullCnt + neutCnt + bearCnt, 1);

  let summaryBoxHtml = "";
  if (sum && allItems.length > 0) {
    const ovScore = toFiniteNum(sum.overall_score) ?? 0;
    const ovDir = String(sum.overall_direction || "neutral");
    const ovLabel = String(sum.overall_label || "多空均衡");
    const ovBadgeCls = ovDir === "bullish" ? "badge badge-red" : ovDir === "bearish" ? "badge badge-green" : "badge";
    const ovScoreTxt = `${ovScore > 0 ? "+" : ""}${Math.round(ovScore)}`;
    const bullSecs = Array.isArray(sum.bullish_sectors) ? sum.bullish_sectors : [];
    const bearSecs = Array.isArray(sum.bearish_sectors) ? sum.bearish_sectors : [];

    summaryBoxHtml = `
      <div class="news-summary-box">
        <div class="news-summary-top">
          <div class="news-overall-left">
            <span class="${ovBadgeCls}">${esc(ovLabel)} ${esc(ovScoreTxt)}</span>
            <span class="muted num" style="font-size:11.5px;">利多 ${bullCnt} · 中性 ${neutCnt} · 利空 ${bearCnt}</span>
          </div>
        </div>
        <div class="news-ratio-bar" aria-hidden="true">
          <span class="news-ratio-bull" style="width:${((bullCnt / totalCnt) * 100).toFixed(1)}%"></span>
          <span class="news-ratio-neut" style="width:${((neutCnt / totalCnt) * 100).toFixed(1)}%"></span>
          <span class="news-ratio-bear" style="width:${((bearCnt / totalCnt) * 100).toFixed(1)}%"></span>
        </div>
        ${
          bullSecs.length > 0 || bearSecs.length > 0
            ? `<div class="news-sector-row">
                ${bullSecs.length > 0 ? `<span class="news-sec-group"><span class="muted">利多方向</span>${bullSecs.map(s => `<span class="badge badge-red">${esc(s)}</span>`).join("")}</span>` : ""}
                ${bearSecs.length > 0 ? `<span class="news-sec-group"><span class="muted">注意避坑</span>${bearSecs.map(s => `<span class="badge badge-green">${esc(s)}</span>`).join("")}</span>` : ""}
              </div>`
            : ""
        }
        ${sum.market_impact_note ? `<div class="news-impact-note">${esc(sum.market_impact_note)}</div>` : ""}
      </div>`;
  }

  const activeFilter = filter === "bullish" || filter === "bearish" ? filter : "all";
  const filteredItems =
    activeFilter === "all"
      ? allItems
      : allItems.filter(it => it.direction === activeFilter);

  const filterBarHtml =
    allItems.length > 0
      ? `<div class="news-filter-bar" role="tablist" aria-label="快讯多空筛选">
          <button type="button" class="news-filter-btn ${activeFilter === "all" ? "active" : ""}" data-news-filter="all">全部 ${allItems.length}</button>
          <button type="button" class="news-filter-btn ${activeFilter === "bullish" ? "active" : ""}" data-news-filter="bullish">利多 ${bullCnt}</button>
          <button type="button" class="news-filter-btn ${activeFilter === "bearish" ? "active" : ""}" data-news-filter="bearish">利空 ${bearCnt}</button>
        </div>`
      : "";

  const itemsHtml =
    filteredItems.length === 0
      ? `<div class="muted" style="padding:6px 0;">${
          allItems.length === 0 ? "暂无重点新增快讯" : `当前暂无${activeFilter === "bullish" ? "利多" : "利空"}方向快讯`
        }</div>`
      : filteredItems
          .map(n => {
            const dir = String(n.direction || "neutral");
            const sc = toFiniteNum(n.score);
            const scSigned = sc !== null && sc !== 0 ? ` ${sc > 0 ? "+" : ""}${Math.round(sc)}` : "";
            const dirBadge =
              dir === "bullish"
                ? `<span class="badge badge-red">利多${esc(scSigned)}</span>`
                : dir === "bearish"
                  ? `<span class="badge badge-green">利空${esc(scSigned)}</span>`
                  : `<span class="badge">中性</span>`;
            const scopeTag = n.scope ? `<span class="badge badge-blue">${esc(n.scope)}</span>` : "";
            const secs = Array.isArray(n.affected_sectors) ? n.affected_sectors : [];
            const secTags = secs.map(s => `<span class="badge">${esc(s)}</span>`).join("");
            const timeTxt = formatNewsTimeLabel(n.time_bj, now);
            const sigs = Array.isArray(n.matched_signals) ? n.matched_signals : [];
            const hasMore = Boolean(n.summary && String(n.summary).trim() !== String(n.title).trim()) || sigs.length > 0;
            const newsKey = `${String(n.time_bj || "")}|${String(n.title || "").slice(0, 24)}`;
            const isOpen = Boolean(expandedIds && expandedIds[newsKey]);

            return `<div class="news-item news-item-${esc(dir)}">
              <div class="news-item-meta">
                <div class="news-tags">${dirBadge}${scopeTag}${secTags}</div>
                <span class="muted num news-time">${esc(timeTxt)}</span>
              </div>
              <div class="news-item-title">${esc(n.title)}</div>
              ${n.analysis_note ? `<div class="news-item-note">${esc(n.analysis_note)}</div>` : ""}
              ${
                hasMore
                  ? `<details class="news-raw-details" data-news-key="${esc(newsKey)}" ${isOpen ? "open" : ""}>
                      <summary class="news-raw-summary">查看原文摘要与量化依据 ▾</summary>
                      <div class="news-raw-body">
                        ${sigs.length > 0 ? `<div class="news-sigs">量化命中：${esc(sigs.join(" · "))}</div>` : ""}
                        ${n.summary ? `<div>${esc(n.summary)}</div>` : ""}
                      </div>
                    </details>`
                  : ""
              }
            </div>`;
          })
          .join("");

  return `<div class="card">
    <div class="card-header">
      <span class="card-title">核心快讯 · 消息面量化</span>
      <span class="muted num" style="font-size:11.5px;">${shortUpd ? `更新 ${esc(shortUpd)}` : "实时分析"}</span>
    </div>
    ${summaryBoxHtml}
    ${filterBarHtml}
    <div class="news-list">${itemsHtml}</div>
  </div>`;
}

function deriveFallbackNextDayPlan(card) {
  const sent = card?.sentiment || {};
  const score = toFiniteNum(sent.score);
  const m = sent.metrics || {};
  const zt = Math.round(toFiniteNum(m.zt_count) ?? 0);
  const dt = Math.round(toFiniteNum(m.dt_count) ?? 0);
  const zbRate = toFiniteNum(m.zb_rate_pct);
  const volRatio = toFiniteNum(m.vol_ratio_20d);
  const regime = card?.market_regime || {};
  const hasRegime = Boolean(regime.regime);
  const above = Number(regime.above_count ?? 0);
  const total = Number(regime.total_count ?? 4);

  const checks = [
    {
      key: "regime",
      label: "趋势大门",
      passed: hasRegime && regime.regime === "attack",
      detail: hasRegime
        ? (regime.regime === "attack" ? `${above}/${total}核心指数站上20日线` : `${above}/${total}站上20日线，还差${Math.max(0, 2 - above)}个回归进攻期`)
        : "需至少2/4核心指数站上20日线",
    },
    {
      key: "sentiment",
      label: "情绪大门",
      passed: score !== null && score >= 45 && score <= 82,
      detail:
        score === null
          ? "需情绪进入 45–82 可开仓区间"
          : score < 45
            ? `当前 ${Math.round(score)} 分，距尾盘线 45 分差 ${Math.round(45 - score)} 分`
            : score > 82
              ? `当前 ${Math.round(score)} 分已过热，防高位分歧`
              : `当前 ${Math.round(score)} 分位于 45–82 可开仓区间`,
    },
    {
      key: "ecology",
      label: "封板与量能",
      passed: (zbRate === null || zbRate <= 35) && dt <= Math.max(zt, 15),
      detail: `涨停${zt}/跌停${dt}${zbRate !== null ? ` · 炸板率${zbRate.toFixed(1)}%` : ""}${volRatio !== null ? ` · 量能${volRatio.toFixed(2)}倍` : ""}`,
    },
  ];

  const stance =
    score !== null && score < 30
      ? "守住空仓防线，等放量企稳信号"
      : score !== null && score >= 45 && score <= 82
        ? "顺势择强，盯紧前排承接"
        : "控制出手节奏，盘中看承接再定";

  const watch_points = [
    dt > zt
      ? `09:26 竞价先看跌停家数能否从今日 ${dt} 家明显收敛，跌停不减不抄底。`
      : "09:26 竞价盯紧今日领涨主线的前排封单与高开承接，不盲目追高。",
    "11:35 午盘严门槛防骗炮，14:30 尾盘再结合全天量能与情绪确认出手。",
    "老持仓严格按券商条件单止损、涨6%保本与收盘破10日线纪律执行。",
  ];

  return { stance, checks, watch_points };
}

function renderAfterhoursIndicesHtml(card) {
  const indices = card?.indices || {};
  const regimeDetails = card?.market_regime?.details || {};
  const list = INDEX_ORDER.map(code => indices[code]).filter(Boolean);
  if (list.length === 0) return "";

  return `<div class="index-strip num">
    ${list
      .map(idx => {
        const code = String(idx.code || "");
        const px = toFiniteNum(idx.price);
        const pct = toFiniteNum(idx.pct_chg);
        const rd = regimeDetails[code];
        const maBadge =
          rd && typeof rd.above_ma20 === "boolean"
            ? `<div class="idx-ma ${rd.above_ma20 ? "up" : "down"}">${rd.above_ma20 ? "● 站20日线" : "● 破20日线"}</div>`
            : "";
        return `<div class="index-cell">
          <div class="idx-name">${esc(idx.name || code)}</div>
          <div class="idx-pct ${pctClass(pct)}">${fmtPct(pct)}</div>
          <div class="idx-px muted">${px !== null ? px.toFixed(2) : "--"}</div>
          ${maBadge}
        </div>`;
      })
      .join("")}
  </div>`;
}

function renderAfterhoursBoardsAndLhbHtml(card) {
  const boards = Array.isArray(card?.drilled_boards) ? card.drilled_boards.slice(0, 4) : [];
  const retreats = Array.isArray(card?.retreat_boards) ? card.retreat_boards : [];
  const lhb = Array.isArray(card?.lhb_highlights) ? card.lhb_highlights : [];

  if (boards.length === 0 && retreats.length === 0 && lhb.length === 0) return "";

  const boardsRows = boards
    .map(b => {
      const pct = toFiniteNum(b.pct_chg);
      const excess = toFiniteNum(b.excess_pct);
      const zt = Math.round(toFiniteNum(b.limit_up_count) ?? 0);
      return `<div class="list-row">
        <div>
          <div class="ah-board-title">
            <strong>${esc(b.board_name)}</strong>
            ${stageBadgeHtml(b.stage)}
            ${b.ths_hot_hit ? `<span class="badge badge-warn">热榜</span>` : ""}
          </div>
          <div class="muted num" style="font-size:11.5px;">涨停 ${zt}家 · 超额 ${fmtPct(excess)}</div>
        </div>
        <div class="num ${pctClass(pct)}" style="font-weight:800;font-size:14px;">${fmtPct(pct)}</div>
      </div>`;
    })
    .join("");

  const retreatStrip =
    retreats.length > 0
      ? `<div class="retreat-strip">退潮避坑：${retreats.map(b => esc(b.board_name)).join("、")}</div>`
      : "";

  const lhbSection =
    lhb.length > 0
      ? `<div class="ah-subblock">
          <div class="ah-subhead">
            <span>龙虎榜主板近5日主力净额</span>
            <span class="muted">仅60/00主板</span>
          </div>
          ${lhb
            .map(row => {
              const netYi = toFiniteNum(row.net_buy_yi);
              const daysCnt = Math.max(1, Math.round(toFiniteNum(row.days_on_list) ?? 1));
              const dtShort = String(row.latest_date || "").slice(5, 10);
              const metaParts = [`${daysCnt}日上榜`, dtShort, row.latest_reason].filter(Boolean);
              return `<div class="lhb-row num">
                <div class="lhb-left">
                  <div><strong>${esc(row.name)}</strong> <span class="muted">${esc(row.code)}</span></div>
                  <div class="muted lhb-reason">${esc(metaParts.join(" · "))}</div>
                </div>
                <strong class="${pctClass(netYi)}">${fmtYiSigned(netYi)}</strong>
              </div>`;
            })
            .join("")}
        </div>`
      : "";

  return `<div class="card">
    <div class="card-header">
      <span class="card-title">今日主线与资金复盘</span>
      <button type="button" class="btn btn-ghost btn-sm" data-goto-tab="boards">全部板块 ›</button>
    </div>
    ${boardsRows || `<div class="muted">今日暂无下钻强势板块数据</div>`}
    ${retreatStrip}
    ${lhbSection}
  </div>`;
}

function renderAfterhoursSettlementHtml({ card, evalRes, publicTrack, manifest, account, settings }) {
  const benchCode = settings?.benchmark || "000001";
  const benchName = manifest?.benchmarks_meta?.[benchCode]?.name || "上证指数";
  const ptNav = toFiniteNum(publicTrack?.unit_nav);
  const ptDd = toFiniteNum(publicTrack?.drawdown_pct);
  const ptHist = Array.isArray(publicTrack?.nav_history) ? publicTrack.nav_history : [];
  const lastHist = ptHist.length > 0 ? ptHist[ptHist.length - 1] : null;
  const ptExcess = toFiniteNum(lastHist?.benchmarks?.[benchCode]?.excess_pct);
  const tradesToday = Array.isArray(card?.trades_today) ? card.trades_today : [];

  let userBoxHtml = "";
  if (evalRes?.hasAccount && account) {
    const eq = toFiniteNum(evalRes.liveEquity);
    const nav = toFiniteNum(evalRes.liveUnitNav);
    const peak = toFiniteNum(account.peakUnitNav) || 1;
    const ddPct = nav !== null && peak > 0 ? Math.max(0, (1 - nav / peak) * 100) : 0;
    const posCnt = (account.positions || []).length;
    userBoxHtml = `<div class="settle-box">
      <div class="settle-k">我的模拟账</div>
      <div class="settle-v num ${nav !== null && nav >= 1 ? "up" : "down"}">${nav !== null ? nav.toFixed(3) : "--"}</div>
      <div class="settle-sub num">资产 ${fmtYuan(eq)}</div>
      <div class="settle-sub num">持仓 ${posCnt}只 · 回撤 ${ddPct.toFixed(1)}%</div>
      ${account.buyPaused ? `<div class="settle-sub up">熔断冷静 ${Number(account.pauseTradingDays || 0)}/10天</div>` : ""}
    </div>`;
  } else {
    userBoxHtml = `<div class="settle-box">
      <div class="settle-k">我的模拟账</div>
      <div class="settle-sub" style="margin:6px 0 8px;">填本金后自动算仓与每日结算</div>
      <button type="button" class="btn btn-primary btn-sm" id="btn-focus-capital">去填本金</button>
    </div>`;
  }

  const ptBoxHtml = `<div class="settle-box">
    <div class="settle-k">公开策略验证</div>
    <div class="settle-v num ${ptNav !== null && ptNav >= 1 ? "up" : "down"}">${ptNav !== null ? ptNav.toFixed(3) : "--"}</div>
    <div class="settle-sub num">相对${esc(benchName)} <strong class="${pctClass(ptExcess)}">${fmtPct(ptExcess)}</strong></div>
    <div class="settle-sub num">今日成交 ${tradesToday.length}笔 · 回撤 ${ptDd !== null ? ptDd.toFixed(1) : "0.0"}%</div>
  </div>`;

  const targetDate = String(card?.target_trade_date || "");
  const userTradesToday =
    evalRes?.hasAccount && account && Array.isArray(account.trades) && targetDate
      ? account.trades.filter(t => String(t.trade_date || "") === targetDate && (t.side === "BUY" || t.side === "SELL"))
      : [];

  const userTradesHtml =
    userTradesToday.length > 0
      ? `<div class="ah-subblock">
          <div class="ah-subhead"><span>我的模拟账今日成交</span></div>
          ${userTradesToday
            .map(tr => {
              const isBuy = tr.side === "BUY";
              const px = toFiniteNum(tr.exec_price);
              return `<div class="list-row num">
                <div><span class="badge ${isBuy ? "badge-red" : "badge-green"}">${isBuy ? "买入" : "卖出"}</span> <strong>${esc(tr.name)}</strong> <span class="muted">${esc(tr.code)}</span></div>
                <div>${px !== null ? `${px.toFixed(2)}元` : "--"} · ${Number(tr.shares || 0)}股</div>
              </div>`;
            })
            .join("")}
        </div>`
      : "";

  const tradesListHtml =
    tradesToday.length > 0
      ? `<div class="ah-subblock">
          <div class="ah-subhead"><span>公开策略今日结算成交</span></div>
          ${tradesToday
            .map(tr => {
              const isBuy = tr.side === "BUY";
              const px = toFiniteNum(tr.exec_price);
              return `<div class="list-row num">
                <div><span class="badge ${isBuy ? "badge-red" : "badge-green"}">${isBuy ? "买入" : "卖出"}</span> <strong>${esc(tr.name)}</strong> <span class="muted">${esc(tr.code)}</span></div>
                <div>${px !== null ? `${px.toFixed(2)}元` : "--"} · ${esc(tr.reason || "")}</div>
              </div>`;
            })
            .join("")}
        </div>`
      : "";

  return `<div class="card">
    <div class="card-header">
      <span class="card-title">今日账户结算战报</span>
      <div style="display:flex;gap:6px;">
        <button type="button" class="btn btn-ghost btn-sm" data-goto-tab="account">账本 ›</button>
        <button type="button" class="btn btn-ghost btn-sm" data-goto-tab="verify">验证 ›</button>
      </div>
    </div>
    <div class="settle-grid">${userBoxHtml}${ptBoxHtml}</div>
    ${userTradesHtml}
    ${tradesListHtml}
  </div>`;
}

function renderAfterhoursNextDayPlanHtml({ card, evalRes, account }) {
  const plan =
    card?.next_day_plan && Array.isArray(card.next_day_plan.checks) && card.next_day_plan.checks.length > 0
      ? card.next_day_plan
      : deriveFallbackNextDayPlan(card);

  const checks = [...plan.checks];
  if (evalRes?.hasAccount && account) {
    checks.push({
      key: "risk",
      label: "个人风控",
      passed: !account.buyPaused,
      detail: account.buyPaused
        ? `15%熔断冷静期 ${Number(account.pauseTradingDays || 0)}/10 交易日`
        : "未触及15%回撤熔断，风控正常",
    });
  }

  const watchList = Array.isArray(evalRes?.affordableTop5) ? evalRes.affordableTop5.slice(0, 5) : [];

  return `<div class="card">
    <div class="card-header">
      <span class="card-title">明日作战计划</span>
      <span class="badge badge-blue">${esc(plan.stance || "盘中择机")}</span>
    </div>
    <div class="plan-check-list">
      ${checks
        .map(
          ck => `<div class="plan-check-item">
            <span class="plan-dot ${ck.passed ? "pass" : "wait"}">${ck.passed ? "✓" : "○"}</span>
            <div class="plan-check-body">
              <strong>${esc(ck.label)}</strong>
              <span class="muted">${esc(ck.detail)}</span>
            </div>
          </div>`
        )
        .join("")}
    </div>
    ${
      Array.isArray(plan.watch_points) && plan.watch_points.length > 0
        ? `<div class="plan-watch-list">
            ${plan.watch_points
              .map((pt, i) => `<div class="plan-watch-row"><span class="plan-step-num num">${i + 1}</span><span>${esc(pt)}</span></div>`)
              .join("")}
          </div>`
        : ""
    }
    <div class="ah-subblock">
      <div class="ah-subhead">
        <span>次日重点观察主板股</span>
        <span class="badge badge-blue">${evalRes?.hasAccount ? "已按本金过滤" : "仅60/00主板"}</span>
      </div>
      ${
        watchList.length === 0
          ? `<div class="muted" style="font-size:12.5px;">${
              evalRes?.hasAccount
                ? "按今日收盘暂未筛出你本金买得起且同时达标的沪深主板股，明早先看竞价与放量企稳。"
                : "按今日收盘暂未筛出同时达标的沪深主板股，明早看竞价强弱，14:30 尾盘再确认。"
            }</div>`
          : watchList
              .map(
                (c, idx) => {
                  const tp = toFiniteNum(c.take_profit);
                  const be = toFiniteNum(c.breakeven_trigger_price);
                  const profitRule =
                    tp !== null && tp > 0
                      ? `参考止盈：<span class="up">${tp.toFixed(2)}</span>`
                      : `参考移动止盈：<span class="up">${be !== null && be > 0 ? `${be.toFixed(2)}保本` : "涨6%保本·10日线"}</span>`;
                  const isPending = Array.isArray(evalRes?.pendingBuyCodes) && evalRes.pendingBuyCodes.includes(c.code);
                  return `<div class="signal-item">
                    <div class="signal-top">
                      <strong>${idx + 1}. ${esc(c.name)} ${esc(c.code)} · ${esc(c.board_name)}</strong>
                      <span class="badge ${c.qualifies_public_rules ? "badge-red" : "badge-warn"}">${isPending ? "已挂单 · " : ""}得分 ${Number(c.score || 0).toFixed(0)}</span>
                    </div>
                    <div class="signal-grid num">
                      <div>参考价：<strong>${Number(c.ref_price || c.price || 0).toFixed(2)}</strong></div>
                      <div>追高上限：${Number(c.max_buy_price || 0).toFixed(2)}</div>
                      <div>参考止损：<span class="down">${Number(c.stop_loss || 0).toFixed(2)}</span></div>
                      <div>${profitRule}</div>
                    </div>
                    ${Array.isArray(c.missing_conditions) && c.missing_conditions.length > 0 ? `<div class="signal-foot down">未买原因：${esc(c.missing_conditions.join("；"))}</div>` : ""}
                    ${c.reason ? `<div class="signal-foot">${esc(c.reason)}</div>` : ""}
                  </div>`;
                }
              )
              .join("")
      }
    </div>
  </div>`;
}

export function renderAfterhoursSummaryHtml({
  card,
  evalRes,
  publicTrack,
  manifest,
  verTag = "",
  account = null,
  settings = {},
  newsFeed = null,
  newsFilter = "all",
  expandedNewsIds = {},
  guideHtml = "",
  now = new Date(),
}) {
  const tradeDate = String(card?.target_trade_date || "").slice(5) || "收盘";
  const regimeBadgeHtml = formatRegimeBadgeHtml(card?.market_regime);
  const defensiveBadgeHtml = evalRes?.defensiveSingleSlot
    ? `<span class="badge badge-warn">8%回撤预警 · 缩至1只</span>`
    : "";

  const sent = card?.sentiment || {};
  const score = toFiniteNum(sent.score);
  const cleanTitle =
    card?.summary?.title && !String(card.summary.title).startsWith("20:30 总结｜")
      ? String(card.summary.title)
      : score !== null && score < 30
        ? "普跌缩量冰点，明日先守空仓等企稳"
        : score !== null && score >= 65
          ? "盘面放量走强，明日盯紧主线前排承接"
          : "收盘复盘完成，按明日条件清单应对";

  const cleanHeadline = flattenNestedParens(
    card?.summary?.headline ||
      (score !== null ? `收盘情绪 ${Math.round(score)}/100 · ${cleanSentimentTag(sent.label, score)}，今日行情与净值已结算。` : "今日收盘行情与公开验证净值已结算。")
  );

  const heroCardHtml = `<div class="card ah-hero-card">
    <div class="card-header">
      <div class="ah-hero-badges">
        <span class="badge badge-blue">${esc(tradeDate)} 收盘复盘</span>
        ${regimeBadgeHtml}
        ${defensiveBadgeHtml}
        ${verTag ? `<span class="badge badge-warn">${esc(verTag)}</span>` : ""}
      </div>
      <span class="muted num" style="font-size:11.5px;white-space:nowrap;">${esc(String(card?.data_time || "").slice(5, 16))}</span>
    </div>
    <div class="hero-headline">${esc(cleanTitle)}</div>
    <div class="ah-hero-sub">${esc(cleanHeadline)}</div>
    ${renderAfterhoursIndicesHtml(card)}
  </div>`;

  const dashCardHtml = renderSentimentDashboardHtml(card, { wrapInCard: true });
  const boardsLhbHtml = renderAfterhoursBoardsAndLhbHtml(card);
  const settleHtml = renderAfterhoursSettlementHtml({ card, evalRes, publicTrack, manifest, account, settings });
  const planHtml = renderAfterhoursNextDayPlanHtml({ card, evalRes, account });
  const etfHtml = renderStarEtfCardHtml(card, settings);
  const newsHtml = renderNewsCardHtml({ card, newsFeed, filter: newsFilter, expandedIds: expandedNewsIds, now });

  return `
    ${guideHtml}
    ${heroCardHtml}
    ${dashCardHtml}
    ${boardsLhbHtml}
    ${settleHtml}
    ${planHtml}
    ${etfHtml}
    ${newsHtml}
  `;
}
