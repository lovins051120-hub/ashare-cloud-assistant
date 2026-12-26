/**
 * Zero-dependency responsive native SVG NAV vs 5-benchmark chart.
 * Handles 0, 1, or N data points safely with cross-year labels & custom empty state.
 */

function escXml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function renderNavComparisonSvg(navHistory, benchmarkCode = "000001", benchmarkName = "上证指数", options = {}) {
  const dark = Boolean(options.darkMode);
  const bg = dark ? "#181F29" : "#FFFFFF";
  const grid = dark ? "#283241" : "#E5E7EB";
  const text = dark ? "#9CA3AF" : "#6B7280";
  const textStrong = dark ? "#E5E7EB" : "#374151";
  const lineMain = "#E53935";
  const lineBench = dark ? "#60A5FA" : "#2563EB";
  const safeBenchName = escXml(benchmarkName);
  const width = 360;
  const height = 168;
  const padL = 42;
  const padR = 14;
  const padT = 18;
  const padB = 26;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const points = Array.isArray(navHistory) ? navHistory : [];
  if (points.length === 0) {
    const emptyTitle = escXml(options.emptyTitle || "暂无收盘净值曲线");
    const emptySub = escXml(
      options.emptySubtitle || `首个交易日 20:30 自动结算后，将绘制策略与${benchmarkName}对比曲线`
    );
    return `<svg viewBox="0 0 ${width} ${height}" style="width:100%;height:auto;display:block;" role="img" aria-label="净值对比图">
      <rect x="1" y="1" width="${width - 2}" height="${height - 2}" rx="12" fill="${bg}" stroke="${grid}" stroke-width="1"/>
      <text x="${width / 2}" y="${height / 2 - 8}" text-anchor="middle" fill="${textStrong}" font-size="13" font-weight="600">${emptyTitle}</text>
      <text x="${width / 2}" y="${height / 2 + 14}" text-anchor="middle" fill="${text}" font-size="11">${emptySub}</text>
    </svg>`;
  }

  const stratVals = points.map(p => (Number.isFinite(Number(p.unit_nav)) ? Number(p.unit_nav) : 1.0));
  const benchVals = points.map(p => {
    const b = p.benchmarks && p.benchmarks[benchmarkCode];
    return b && Number.isFinite(Number(b.nav)) ? Number(b.nav) : 1.0;
  });

  const allVals = [...stratVals, ...benchVals, 1.0];
  let minV = Math.min(...allVals);
  let maxV = Math.max(...allVals);
  const span = maxV - minV;
  if (span < 0.02) {
    minV -= 0.015;
    maxV += 0.015;
  } else {
    minV -= span * 0.12;
    maxV += span * 0.12;
  }
  const denom = Math.max(maxV - minV, 1e-6);

  const xAt = idx => {
    if (points.length === 1) return padL + plotW / 2;
    return padL + (idx / (points.length - 1)) * plotW;
  };
  const yAt = val => padT + ((maxV - val) / denom) * plotH;

  const toPath = vals =>
    vals.map((v, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`).join(" ");

  const y1 = yAt(1.0);
  const firstRaw = String(points[0].trade_date || "");
  const lastRaw = String(points[points.length - 1].trade_date || "");
  const isCrossYear = firstRaw.length >= 10 && lastRaw.length >= 10 && firstRaw.slice(0, 4) !== lastRaw.slice(0, 4);
  const firstDate = escXml(isCrossYear ? firstRaw : firstRaw.slice(5));
  const lastDate = escXml(isCrossYear ? lastRaw : lastRaw.slice(5));
  const lastStrat = stratVals[stratVals.length - 1];
  const lastBench = benchVals[benchVals.length - 1];

  const stratVisual =
    points.length === 1
      ? `<circle cx="${xAt(0).toFixed(1)}" cy="${yAt(lastStrat).toFixed(1)}" r="4.5" fill="${lineMain}"/>`
      : `<path d="${toPath(stratVals)}" fill="none" stroke="${lineMain}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>`;
  const benchVisual =
    points.length === 1
      ? `<circle cx="${xAt(0).toFixed(1)}" cy="${yAt(lastBench).toFixed(1)}" r="3.5" fill="${lineBench}"/>`
      : `<path d="${toPath(benchVals)}" fill="none" stroke="${lineBench}" stroke-width="1.6" stroke-dasharray="4 3" stroke-linecap="round" stroke-linejoin="round"/>`;

  return `<svg viewBox="0 0 ${width} ${height}" style="width:100%;height:auto;display:block;" role="img" aria-label="策略净值与${safeBenchName}对比图">
    <rect x="0" y="0" width="${width}" height="${height}" rx="12" fill="${bg}"/>
    <line x1="${padL}" y1="${padT}" x2="${width - padR}" y2="${padT}" stroke="${grid}" stroke-width="0.7"/>
    <line x1="${padL}" y1="${y1.toFixed(1)}" x2="${width - padR}" y2="${y1.toFixed(1)}" stroke="${grid}" stroke-dasharray="3 3" stroke-width="1"/>
    <line x1="${padL}" y1="${(padT + plotH).toFixed(1)}" x2="${width - padR}" y2="${(padT + plotH).toFixed(1)}" stroke="${grid}" stroke-width="0.7"/>
    <text x="${padL - 5}" y="${padT + 4}" text-anchor="end" fill="${text}" font-size="10">${maxV.toFixed(3)}</text>
    <text x="${padL - 5}" y="${(y1 + 3).toFixed(1)}" text-anchor="end" fill="${text}" font-size="10">1.000</text>
    <text x="${padL - 5}" y="${(padT + plotH + 3).toFixed(1)}" text-anchor="end" fill="${text}" font-size="10">${minV.toFixed(3)}</text>
    ${benchVisual}
    ${stratVisual}
    <text x="${padL}" y="${height - 8}" text-anchor="start" fill="${text}" font-size="10">${firstDate}</text>
    <text x="${width - padR}" y="${height - 8}" text-anchor="end" fill="${text}" font-size="10">${lastDate}</text>
    <g font-size="10">
      <line x1="${padL}" y1="6" x2="${padL + 12}" y2="6" stroke="${lineMain}" stroke-width="2.2"/>
      <text x="${padL + 16}" y="9" fill="${text}">策略 ${lastStrat.toFixed(3)}</text>
      <line x1="${padL + 94}" y1="6" x2="${padL + 106}" y2="6" stroke="${lineBench}" stroke-width="1.8" stroke-dasharray="3 2"/>
      <text x="${padL + 110}" y="9" fill="${text}">${safeBenchName} ${lastBench.toFixed(3)}</text>
      <text x="${width - padR}" y="9" text-anchor="end" fill="${text}" font-size="9">灰虚线=1.000起点</text>
    </g>
  </svg>`;
}

export function renderTradePnlBarsSvg(sellTrades, options = {}) {
  const rows = Array.isArray(sellTrades) ? sellTrades : [];
  if (rows.length === 0) return "";

  const dark = Boolean(options.darkMode);
  const bg = dark ? "#181F29" : "#F8FAFC";
  const grid = dark ? "#283241" : "#E5E7EB";
  const text = dark ? "#9CA3AF" : "#6B7280";
  const upColor = dark ? "#FF5252" : "#E53935";
  const downColor = dark ? "#22C55E" : "#16A34A";
  const flatColor = dark ? "#64748B" : "#94A3B8";

  const normZero = v => (Math.abs(v) < 0.005 ? 0 : v);
  const vals = rows.map(t => {
    const v = Number(t?.return_pct);
    return Number.isFinite(v) ? normZero(v) : 0;
  });
  const dirAt = i => {
    const p = rows[i]?.realized_pnl;
    if (p !== null && p !== undefined && Number.isFinite(Number(p)) && Number(p) !== 0) {
      return Number(p) > 0 ? 1 : -1;
    }
    return vals[i] > 0 ? 1 : vals[i] < 0 ? -1 : 0;
  };
  let winCount = 0;
  let lossCount = 0;
  let flatCount = 0;
  for (let i = 0; i < rows.length; i++) {
    const d = dirAt(i);
    if (d > 0) winCount += 1;
    else if (d < 0) lossCount += 1;
    else flatCount += 1;
  }

  const maxV = Math.max(...vals);
  const minV = Math.min(...vals);
  const fmtSignedPct = v => {
    const n = normZero(v);
    return `${n > 0 ? "+" : ""}${n.toFixed(2)}%`;
  };

  let hi = Math.max(maxV, 0);
  let lo = Math.min(minV, 0);
  if (hi === 0 && lo === 0) {
    hi = 5;
    lo = -5;
  } else {
    const span = Math.max(hi - lo, 2);
    hi = hi > 0 ? Math.max(hi * 1.15, span * 0.12) : span * 0.16;
    lo = lo < 0 ? Math.min(lo * 1.15, -span * 0.12) : -span * 0.16;
  }
  const denom = Math.max(hi - lo, 1e-6);

  const width = 360;
  const height = 116;
  const padL = 36;
  const padR = 12;
  const padT = 28;
  const padB = 12;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;
  const plotBot = padT + plotH;

  const yAt = v => padT + ((hi - v) / denom) * plotH;
  const y0 = Math.max(padT + 4, Math.min(plotBot - 4, yAt(0)));
  const n = vals.length;
  const step = plotW / n;
  const gap = step < 2.5 ? 0 : n > 30 ? 1 : n > 12 ? 2 : 4;
  const barW = Math.max(0.6, Math.floor(Math.min(18, step - gap) * 10) / 10);
  const rx = barW >= 6 ? 2 : barW >= 2.5 ? 1 : 0;

  const barsXml = vals
    .map((v, i) => {
      const cx = padL + (i + 0.5) * step;
      const x = Math.max(padL, cx - barW / 2);
      const d = dirAt(i);
      const name = escXml(rows[i]?.name || rows[i]?.code || "");
      const td = escXml(rows[i]?.trade_date || "");
      const tip = `${name} ${td} ${fmtSignedPct(v)}`.trim();
      if (d > 0) {
        const yTop = Math.max(padT, yAt(Math.max(v, 0)));
        const h = Math.min(y0 - padT, Math.max(2.5, y0 - yTop));
        const yDraw = Math.max(padT, y0 - h);
        return `<rect x="${x.toFixed(1)}" y="${yDraw.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="${rx}" fill="${upColor}"><title>${tip}</title></rect>`;
      }
      if (d < 0) {
        const yBot = Math.min(plotBot, yAt(Math.min(v, 0)));
        const h = Math.min(plotBot - y0, Math.max(2.5, yBot - y0));
        return `<rect x="${x.toFixed(1)}" y="${y0.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="${rx}" fill="${downColor}"><title>${tip}</title></rect>`;
      }
      return `<rect x="${x.toFixed(1)}" y="${(y0 - 1).toFixed(1)}" width="${barW.toFixed(1)}" height="2" rx="${rx}" fill="${flatColor}"><title>${tip}</title></rect>`;
    })
    .join("");

  const maxColor = maxV > 0 ? upColor : maxV < 0 ? downColor : text;
  const minColor = minV < 0 ? downColor : minV > 0 ? upColor : text;
  const countLabel = flatCount > 0 ? `盈 ${winCount} · 平 ${flatCount} · 亏 ${lossCount}` : `盈 ${winCount} · 亏 ${lossCount}`;

  return `<svg viewBox="0 0 ${width} ${height}" style="width:100%;height:auto;display:block;" role="img" aria-label="逐笔盈亏柱状图">
    <rect x="0.5" y="0.5" width="${width - 1}" height="${height - 1}" rx="10" fill="${bg}" stroke="${grid}" stroke-width="1"/>
    <text x="10" y="17" fill="${maxColor}" font-size="10.5" font-weight="700">最高 ${fmtSignedPct(maxV)}</text>
    <text x="106" y="17" fill="${minColor}" font-size="10.5" font-weight="700">最差 ${fmtSignedPct(minV)}</text>
    <text x="${width - 10}" y="17" text-anchor="end" fill="${text}" font-size="10.5" font-weight="600">${countLabel}</text>
    <line x1="${padL}" y1="${padT}" x2="${width - padR}" y2="${padT}" stroke="${grid}" stroke-width="0.6"/>
    <line x1="${padL}" y1="${y0.toFixed(1)}" x2="${width - padR}" y2="${y0.toFixed(1)}" stroke="${grid}" stroke-dasharray="3 2" stroke-width="1"/>
    <line x1="${padL}" y1="${(padT + plotH).toFixed(1)}" x2="${width - padR}" y2="${(padT + plotH).toFixed(1)}" stroke="${grid}" stroke-width="0.6"/>
    <text x="${padL - 5}" y="${(y0 + 3).toFixed(1)}" text-anchor="end" fill="${text}" font-size="9.5">0%</text>
    ${barsXml}
  </svg>`;
}
