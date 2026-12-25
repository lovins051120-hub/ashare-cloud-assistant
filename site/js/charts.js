/**
 * Zero-dependency responsive native SVG NAV vs 5-benchmark chart.
 * Handles 0, 1, or N data points safely with zero NaN or external CDN dependencies.
 */

export function renderNavComparisonSvg(navHistory, benchmarkCode = "000001", benchmarkName = "上证指数", options = {}) {
  const dark = Boolean(options.darkMode);
  const bg = dark ? "#181F29" : "#FFFFFF";
  const grid = dark ? "#283241" : "#E5E7EB";
  const text = dark ? "#9CA3AF" : "#6B7280";
  const lineMain = "#E53935";
  const lineBench = dark ? "#60A5FA" : "#2563EB";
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
    return `<svg viewBox="0 0 ${width} ${height}" width="100%" height="auto" role="img" aria-label="净值对比图">
      <rect x="0" y="0" width="${width}" height="${height}" rx="12" fill="${bg}"/>
      <line x1="${padL}" y1="${padT + plotH / 2}" x2="${width - padR}" y2="${padT + plotH / 2}" stroke="${grid}" stroke-dasharray="4 4"/>
      <text x="${width / 2}" y="${height / 2 + 4}" text-anchor="middle" fill="${text}" font-size="12">暂无收盘净值记录，首个交易日20:30结算后自动绘制曲线</text>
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
  const firstDate = String(points[0].trade_date || "").slice(5);
  const lastDate = String(points[points.length - 1].trade_date || "").slice(5);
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

  return `<svg viewBox="0 0 ${width} ${height}" width="100%" height="auto" role="img" aria-label="策略净值与${benchmarkName}对比图">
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
      <rect x="${padL}" y="4" width="10" height="3" rx="1.5" fill="${lineMain}"/>
      <text x="${padL + 14}" y="9" fill="${text}">策略 ${lastStrat.toFixed(3)}</text>
      <rect x="${padL + 92}" y="4" width="10" height="3" rx="1.5" fill="${lineBench}"/>
      <text x="${padL + 106}" y="9" fill="${text}">${benchmarkName} ${lastBench.toFixed(3)}</text>
    </g>
  </svg>`;
}
