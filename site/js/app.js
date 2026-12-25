import * as eng from "./engine.js";
import * as st from "./storage.js";
import { renderNavComparisonSvg } from "./charts.js";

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
  publicTrack: null,
  trackedQuotes: null,
  selectedHistoryDate: "",
  selectedHistoryDoc: null,
  hasUnreadUpdate: false,
  pendingRefreshBanner: false,
  catchupNotice: "",
  lastSeenUpdatedAt: st.getLastSeenUpdatedAt(),
};

function esc(raw) {
  return String(raw ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function fmtPct(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return "--";
  const n = Number(v);
  return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
}

function pctClass(v) {
  const n = Number(v);
  if (!Number.isFinite(n) || n === 0) return "";
  return n > 0 ? "up" : "down";
}

function fmtYuan(v) {
  const n = Number(v || 0);
  return `¥${n.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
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
  if (!state.account || !state.manifest) return;
  const settledDates = (state.manifest.settled_dates || [])
    .filter(d => d > String(state.account.lastSettledDate || ""))
    .sort();
  if (settledDates.length === 0) return;

  const docs = [];
  for (const d of settledDates) {
    try {
      const doc = await fetchJson(`./data/history/${d}.json`);
      docs.push(doc);
    } catch {
      // Skip unreachable day cleanly without breaking remaining replay
    }
  }
  if (docs.length === 0) return;

  const cfg = eng.buildEffectiveAccountCfg(state.settings);
  const res = eng.replayMissedEodDays(state.account, docs, {
    feesCfg: cfg.fees,
    maxPositions: cfg.max_positions,
    maxDrawdownPausePct: cfg.risk.max_drawdown_pause_pct,
  });
  if (res.settledDates.length > 0) {
    state.account = res.account;
    st.saveLocalAccount(null, state.account);
    const lastD = res.settledDates[res.settledDates.length - 1];
    state.catchupNotice = `已自动完成 ${res.settledDates.length} 个交易日收盘模拟结算（最新至 ${lastD}）`;
  }
}

async function loadAllData({ markSeen = false } = {}) {
  const [manifest, latest, todayFeed, publicTrack, trackedQuotes] = await Promise.all([
    fetchJson("./data/manifest.json"),
    fetchJson("./data/latest.json"),
    fetchJson("./data/today_feed.json"),
    fetchJson("./data/public_track.json"),
    fetchJson("./data/tracked_quotes.json"),
  ]);

  const prevSeen = state.lastSeenUpdatedAt;
  state.manifest = manifest;
  state.latest = latest;
  state.todayFeed = todayFeed;
  state.publicTrack = publicTrack;
  state.trackedQuotes = trackedQuotes;

  const latestTs = String(manifest.updated_at_bj || "");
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
}

async function pollForUpdates() {
  if (document.visibilityState !== "visible" || !state.manifest) return;
  try {
    const fresh = await fetchJson("./data/manifest.json");
    if (fresh.updated_at_bj && fresh.updated_at_bj !== state.manifest.updated_at_bj) {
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
  const metaEl = document.getElementById("topbar-meta");
  if (state.manifest) {
    const statusTxt = state.manifest.latest_status === "error" ? "数据异常" : "已同步";
    metaEl.textContent = `${state.manifest.updated_at_bj || "--"} · ${statusTxt}`;
  }

  // Pinned Alert Banner ([异常] error card / personal >15% drawdown pause / calendar renewal)
  const alerts = [];
  if (state.manifest?.latest_status === "error" && state.manifest.active_alert) {
    const a = state.manifest.active_alert;
    alerts.push(
      `<div class="alert-banner">【异常】${esc(a.slot_label || a.slot)}（${esc(a.time_bj)}）数据获取失败：${esc(a.reason)}。本时段已中止正常推荐，绝不使用旧数据顶替。</div>`
    );
  }
  if (state.account?.buyPaused) {
    alerts.push(
      `<div class="alert-banner">【个人账本15%熔断】${esc(state.account.pauseReason || "回撤超15%已暂停新买")}，请到“账本”页复盘后手动解锁。</div>`
    );
  }
  if (state.manifest?.calendar_renewal_warning) {
    alerts.push(`<div class="alert-banner warn">日历提醒：${esc(state.manifest.calendar_renewal_warning)}</div>`);
  }
  if (state.catchupNotice) {
    alerts.push(`<div class="alert-banner warn">${esc(state.catchupNotice)}</div>`);
  }
  document.getElementById("alert-area").innerHTML = alerts.join("");

  document.getElementById("update-toast-area").innerHTML = state.pendingRefreshBanner
    ? `<div class="update-toast">
         <span>发现新交易节点推送</span>
         <button class="btn btn-accent btn-sm" id="btn-apply-refresh" type="button">立即刷新</button>
       </div>`
    : "";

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

  // Slot switcher pills (only visible on Today tab)
  const pillsEl = document.getElementById("slot-pills");
  if (state.tab !== "today") {
    pillsEl.innerHTML = "";
    pillsEl.classList.add("hidden");
  } else {
    pillsEl.classList.remove("hidden");
    const items = state.todayFeed?.items || [];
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

  if (card.status === "error") {
    return `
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

  const sent = card.sentiment || {};
  const m = sent.metrics || {};
  const hasSent = sent.applicable && sent.score !== null && sent.score !== undefined;

  // Dynamic personalized headline for close_decision when user has entered capital
  let heroTitle = card.summary?.title || "";
  let heroLine = card.summary?.headline || "";
  if (card.slot === "close_decision" && evalRes.hasAccount) {
    const nBuy = evalRes.buySignals.length;
    const nSell = evalRes.sellAlerts.length;
    if (nSell > 0 && nBuy > 0) heroTitle = `14:30 卖${nSell}买${nBuy}｜大盘情绪${hasSent ? Math.round(sent.score) : "--"}`;
    else if (nBuy === 1) heroTitle = `14:30 买1只(${evalRes.buySignals[0].code})｜大盘情绪${hasSent ? Math.round(sent.score) : "--"}`;
    else if (nBuy > 1) heroTitle = `14:30 买${nBuy}只｜大盘情绪${hasSent ? Math.round(sent.score) : "--"}`;
    else if (nSell > 0) heroTitle = `14:30 持仓卖出提示(${nSell}只)｜大盘情绪${hasSent ? Math.round(sent.score) : "--"}`;
    else heroTitle = `14:30 今天不买｜大盘情绪${hasSent ? Math.round(sent.score) : "--"}`;

    heroLine = nBuy > 0
      ? `按你的本金算好下面 ${nBuy} 只条件单参数，不达条件别硬追。`
      : `今天不买（${evalRes.blockedReasons[0] || "当前可买主板池暂无同时达标股票"}），管住手先观望。`;
  }

  const metricsHtml = hasSent
    ? `<div class="metrics-grid num">
         <div class="metric-box"><div class="metric-label">大盘情绪</div><div class="metric-val ${sent.score >= 50 ? "up" : "down"}">${Number(sent.score).toFixed(0)}分</div></div>
         <div class="metric-box"><div class="metric-label">涨 / 跌家数</div><div class="metric-val"><span class="up">${m.up_count ?? 0}</span>/<span class="down">${m.down_count ?? 0}</span></div></div>
         <div class="metric-box"><div class="metric-label">涨停 / 跌停 / 炸</div><div class="metric-val">${m.zt_count ?? 0}/${m.dt_count ?? 0}/${m.zb_count ?? "--"}</div></div>
       </div>
       <div class="signal-foot num">预估全天成交 ${m.est_full_day_turnover_yi ?? m.sh_sz_turnover_yi ?? "--"}亿（较20日均 ${m.vol_ratio_20d ?? "--"} 倍）· ${esc(sent.label || "")}</div>`
    : "";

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

  // Buy signals card (6 elements) OR capital-prompted public candidates
  let buyHtml = "";
  if (card.slot === "close_decision") {
    if (!evalRes.hasAccount) {
      const qual = (card.candidates || []).filter(c => c.qualifies_public_rules).slice(0, 5);
      buyHtml = `<div class="card">
        <div class="card-header"><span class="card-title">14:30 合规主板前排候选</span><span class="badge badge-blue">填本金后算股数</span></div>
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
                      <div>止盈价：<span class="up">${Number(c.take_profit).toFixed(2)}</span></div>
                    </div>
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
          <span class="card-title">尾盘买入建议（6要素条件单）</span>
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
                <div>止盈价：<span class="up">${Number(sig.take_profit).toFixed(2)}</span></div>
              </div>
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

  // Independent STAR ETF reference panel
  const etfs = card.etf_panel?.ok ? card.etf_panel.items || [] : [];
  const etfHtml = `<div class="card">
    <div class="card-header">
      <span class="card-title">科创ETF参考</span>
      <span class="badge">独立小栏，不顶替个股</span>
    </div>
    ${
      etfs.length === 0
        ? `<div class="muted">本时段科创ETF行情暂缺</div>`
        : etfs
            .map(
              it => `<div class="list-row num">
                <div><strong>${esc(it.name)}</strong> <span class="muted">${esc(it.code)}</span></div>
                <div>${Number(it.price).toFixed(3)} <strong class="${pctClass(it.pct_chg)}">${fmtPct(it.pct_chg)}</strong> <span class="muted">${Number(it.amount_yi).toFixed(1)}亿</span></div>
              </div>`
            )
            .join("")
    }
  </div>`;

  // Top 6 news
  const news = card.top_news || [];
  const newsHtml = `<div class="card">
    <div class="card-header"><span class="card-title">核心快讯</span><span class="muted">原文标题</span></div>
    ${
      news.length === 0
        ? `<div class="muted">暂无重点新增快讯</div>`
        : news
            .map(n => `<div class="list-row"><div>${n.is_major ? '<span class="badge badge-red">重点</span> ' : ""}${esc(n.title)}</div><span class="muted num" style="white-space:nowrap;">${esc(String(n.time_bj || "").slice(11, 16))}</span></div>`)
            .join("")
    }
  </div>`;

  return `
    <div class="card">
      <div class="card-header">
        <div>
          <span class="badge badge-blue">${esc(SLOT_SHORT_LABELS[card.slot] || card.slot)}</span>
          ${verTag ? `<span class="badge badge-warn">${esc(verTag)}</span>` : ""}
        </div>
        <span class="muted num">${esc(card.data_time || "")}</span>
      </div>
      <div class="hero-headline">${esc(heroTitle)}</div>
      <div>${esc(heroLine)}</div>
      ${metricsHtml}
    </div>
    ${sellHtml}
    ${buyHtml}
    ${auctionHtml}
    ${etfHtml}
    ${newsHtml}
  `;
}

function stageBadge(stage) {
  if (stage === "刚启动") return `<span class="badge badge-red">刚启动</span>`;
  if (stage === "走强") return `<span class="badge badge-red">走强</span>`;
  if (stage === "过热") return `<span class="badge badge-warn">过热</span>`;
  if (stage === "退潮") return `<span class="badge badge-green">退潮</span>`;
  return `<span class="badge">${esc(stage || "观察")}</span>`;
}

function renderBoardsTab() {
  const card = getActiveCard() || state.latest || {};
  const boards = card.drilled_boards || [];
  const retreats = card.retreat_boards || [];
  const evalRes = eng.evaluateUserSignals({
    slot: card.slot || "midday",
    latestData: card,
    trackedQuotes: state.trackedQuotes,
    localAccount: state.account,
    userSettings: state.settings,
  });

  const boardsHtml = `<div class="card">
    <div class="card-header"><span class="card-title">热门板块强度与四阶段</span><span class="muted">东财主干+热榜加分</span></div>
    ${
      boards.length === 0
        ? `<div class="muted">当前时段暂无下钻板块数据（盘中11:35 / 尾盘14:30 / 收盘20:30更新）</div>`
        : boards
            .map(
              b => `<div class="list-row">
                <div>
                  <div><strong>${esc(b.board_name)}</strong> ${stageBadge(b.stage)}</div>
                  <div class="muted num" style="font-size:12px;">涨停${b.limit_up_count}家 · 量比${Number(b.turnover_ratio_5d || 0).toFixed(2)} · 连榜${b.consecutive_days}天 · 强度${Number(b.strength_score || 0).toFixed(0)}</div>
                </div>
                <div class="num" style="text-align:right;">
                  <div class="${pctClass(b.pct_chg)}"><strong>${fmtPct(b.pct_chg)}</strong></div>
                  <div class="muted" style="font-size:11px;">超额${fmtPct(b.excess_pct)}</div>
                </div>
              </div>`
            )
            .join("")
    }
    ${retreats.length ? `<div class="signal-foot">退潮避坑：${retreats.map(b => esc(b.board_name)).join("、")}</div>` : ""}
  </div>`;

  const watchHtml = `<div class="card">
    <div class="card-header"><span class="card-title">主板观察股（还差什么条件）</span><span class="muted">仅60/00主板</span></div>
    ${
      evalRes.watchlist.length === 0
        ? `<div class="muted">当前暂无主板观察股</div>`
        : evalRes.watchlist
            .map(
              w => `<div class="list-row">
                <div>
                  <div><strong>${esc(w.name)}</strong> <span class="muted">${esc(w.code)} · ${esc(w.board_name)}</span></div>
                  <div class="muted" style="font-size:12px;">差：${esc((w.missing_conditions || []).join("；"))}</div>
                </div>
                <div class="num" style="text-align:right;">
                  <div><strong>${Number(w.price || w.ref_price).toFixed(2)}</strong></div>
                  <div class="muted" style="font-size:11px;">得分${Number(w.score || 0).toFixed(0)}</div>
                </div>
              </div>`
            )
            .join("")
    }
  </div>`;

  return boardsHtml + watchHtml;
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
          return `<div class="signal-item">
            <div class="signal-top">
              <strong>${esc(p.name)} (${esc(p.code)}) ${statusTag}</strong>
              <span class="num ${pctClass(pnlPct)}"><strong>${fmtPct(pnlPct)}</strong></span>
            </div>
            <div class="signal-grid num">
              <div>持仓：${p.shares}股（可卖${p.sellableShares}）</div>
              <div>成本/现价：${Number(p.avgCost).toFixed(2)} / ${Number(p.lastClose).toFixed(2)}</div>
              <div>止损：<span class="down">${Number(p.stopLoss).toFixed(2)}</span></div>
              <div>止盈：<span class="up">${Number(p.takeProfit).toFixed(2)}</span></div>
            </div>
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
              <div><span class="badge badge-red">${esc(o.side)}</span> <strong>${esc(o.name)}</strong>(${esc(o.code)}) ${o.shares}股 @ ${Number(o.refPrice).toFixed(2)}</div>
              <button class="btn btn-ghost btn-sm" data-action="cancel-pending" data-code="${esc(o.code)}" type="button">撤销</button>
            </div>`
          )
          .join("")}
      </div>`
    : "";

  const tradesHtml = (acct.trades || []).slice(0, 15).map(
    t => `<div class="list-row num">
      <div><strong>${esc(t.side)} ${esc(t.name)}</strong> <span class="muted">${esc(t.tradeDate)}</span><div class="muted" style="font-size:11px;">${esc(t.reason)}</div></div>
      <div style="text-align:right;">
        <div>${t.shares ? `${t.shares}股 @ ${Number(t.execPrice).toFixed(2)}` : fmtYuan(t.netAmount)}</div>
        ${t.side === "SELL" ? `<div class="${pctClass(t.realizedPnl)}" style="font-size:11px;">盈亏 ${fmtYuan(t.realizedPnl)}</div>` : ""}
      </div>
    </div>`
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
      <div class="signal-foot num" style="margin-top:8px;">当前回撤 ${ddPct.toFixed(2)}% / 15% 熔断线</div>
      <div class="progress-track"><div class="progress-fill ${ddPct > 15 ? "danger" : ""}" style="width:${Math.min(100, (ddPct / 15) * 100).toFixed(1)}%"></div></div>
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
  const pt = state.publicTrack || { unit_nav: 1.0, drawdown_pct: 0, nav_history: [], positions: [], recent_trades: [] };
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

  return `
    <div class="card">
      <div class="card-header">
        <span class="card-title">公开策略验证档案 ${ver.tag ? `<span class="badge badge-warn">${esc(ver.tag)}</span>` : `<span class="badge badge-green">已验证</span>`}</span>
        <select id="verify-bench-select" style="width:auto;padding:4px 8px;border-radius:8px;border:1px solid var(--border);background:var(--surface-alt);color:var(--text);font-size:12px;">${benchOptions}</select>
      </div>
      <div class="metrics-grid num">
        <div class="metric-box"><div class="metric-label">策略单位净值</div><div class="metric-val ${pt.unit_nav >= 1 ? "up" : "down"}">${Number(pt.unit_nav).toFixed(4)}</div></div>
        <div class="metric-box"><div class="metric-label">当前回撤</div><div class="metric-val">${Number(pt.drawdown_pct || 0).toFixed(2)}%</div></div>
        <div class="metric-box"><div class="metric-label">相对${esc(benchName)}</div><div class="metric-val ${pctClass(excess)}">${fmtPct(excess)}</div></div>
      </div>
      <div style="margin-top:10px;">${svg}</div>
      <div class="signal-foot">${esc(pt.fee_note || "")}</div>
      <div style="margin-top:10px;">
        <div class="signal-foot num">验证跨度进度：${ver.span_days} / ${ver.min_days} 自然日 · ${ver.snapshot_days} / ${ver.min_snapshots} 有效交易快照</div>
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
      <div class="signal-foot">2. <strong>情绪与板块</strong>：大盘情绪 0–100（涨跌广度25 + 涨跌停炸板昨涨30 + 连板晋级15 + U型量比20 + 两融10）；东财板块四阶段互斥判定（退潮 &gt; 过热 &gt; 走强 &gt; 刚启动）。</div>
      <div class="signal-foot">3. <strong>动态算仓</strong>：云端导出前15只合规主板股，手机端先按你的本金剔除买不起一手，再取前5只做整手感知顺序贪心分配，严守 T+1、真实手续费与 15% 回撤熔断。</div>
    </div>
  `;
}

function renderAll() {
  applyTheme();
  renderTopBars();
  const mainEl = document.getElementById("main-content");
  if (state.tab === "today") mainEl.innerHTML = renderTodayTab();
  else if (state.tab === "boards") mainEl.innerHTML = renderBoardsTab();
  else if (state.tab === "account") mainEl.innerHTML = renderAccountTab();
  else mainEl.innerHTML = renderVerifyTab();

  document.querySelectorAll("#bottom-nav .nav-btn").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.tab === state.tab);
  });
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
      <div class="field"><label>止损价（留空默认-5%）</label><input name="stopLoss" type="number" step="0.01" value="${esc(prefill.stopLoss || "")}" /></div>
      <div class="field"><label>止盈价（留空默认+8%）</label><input name="takeProfit" type="number" step="0.01" value="${esc(prefill.takeProfit || "")}" /></div>
      <input type="hidden" name="boardCode" value="${esc(prefill.boardCode || "")}" />
      <input type="hidden" name="boardName" value="${esc(prefill.boardName || "")}" />
      <input type="hidden" name="buyDate" value="${esc(prefill.buyDate || today)}" />
      <button class="btn btn-primary" style="width:100%;" type="submit">确认记入我的模拟账</button>
    </form>
  `);
}

function wireEvents() {
  document.getElementById("btn-refresh").addEventListener("click", () => loadAllData({ markSeen: true }));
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
    if (state.tab === "verify" && state.selectedHistoryDate && !state.selectedHistoryDoc) {
      try {
        state.selectedHistoryDoc = await fetchJson(`./data/history/${state.selectedHistoryDate}.json`);
      } catch {
        state.selectedHistoryDoc = null;
      }
    }
    renderAll();
  });

  document.body.addEventListener("click", async e => {
    const target = e.target;
    if (target.id === "modal-close" || target.id === "modal-backdrop") {
      closeModal();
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
      state.hasUnreadUpdate = false;
      if (state.manifest?.updated_at_bj) {
        state.lastSeenUpdatedAt = state.manifest.updated_at_bj;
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
          takeProfit: sig.take_profit,
          boardCode: sig.board_code,
          boardName: sig.board_name,
          buyDate: card.target_trade_date,
        });
      } else {
        state.account = eng.queuePendingOrder(state.account, {
          tradeDate: card.target_trade_date,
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
          reason: sig.reason,
        });
        st.saveLocalAccount(null, state.account);
        alert(`已将 ${sig.name}(${sig.code}) ${sig.shares}股 加入今日挂单，20:30 收盘自动结算。`);
        renderAll();
      }
      return;
    }

    if (action === "confirm-sell") {
      try {
        state.account = eng.applyManualSell(
          state.account,
          {
            code: target.dataset.code,
            price: Number(target.dataset.price),
            sellDate: state.manifest?.latest_trade_date,
            reason: target.dataset.reason || "确认14:30卖出提示",
          },
          getEffectiveFees()
        );
        st.saveLocalAccount(null, state.account);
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
    if (e.target.id === "verify-bench-select") {
      state.settings.benchmark = e.target.value;
      st.saveUserSettings(null, state.settings);
      renderAll();
    } else if (e.target.id === "history-date-select") {
      state.selectedHistoryDate = e.target.value;
      try {
        state.selectedHistoryDoc = await fetchJson(`./data/history/${state.selectedHistoryDate}.json`);
      } catch {
        state.selectedHistoryDoc = null;
      }
      renderAll();
    }
  });

  document.body.addEventListener("submit", async e => {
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
