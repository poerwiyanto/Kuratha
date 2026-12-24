/* Reusable HiDPI Canvas Charts (Line/Area, Donut, Histogram, Correlation Heatmap) */

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function _escChartHtml(s) {
  return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function fmtMoney(val, curr = 'IDR') {
  const v = Number(val) || 0;
  const abs = Math.abs(v);
  const sign = v < 0 ? '-' : '';
  const c = String(curr || 'IDR').toUpperCase();
  if (c === 'IDR') {
    if (abs >= 1e9) return `${sign}Rp ${(abs / 1e9).toFixed(2)}B`;
    if (abs >= 1e6) return `${sign}Rp ${(abs / 1e6).toFixed(1)}M`;
    if (abs >= 1e3) return `${sign}Rp ${Math.round(abs / 1e3)}K`;
    return `${sign}Rp ${Math.round(abs).toLocaleString()}`;
  }
  const syms = {
    SGD: 'S$',
    USD: '$',
    EUR: '€',
    GBP: '£',
    JPY: '¥',
    CNY: '¥',
    AUD: 'A$',
    HKD: 'HK$',
    CHF: 'CHF ',
    MYR: 'RM ',
  };
  const sym = syms[c] || `${c} `;
  if (abs >= 1e9) return `${sign}${sym}${(abs / 1e9).toFixed(2)}B`;
  if (abs >= 1e6) return `${sign}${sym}${(abs / 1e6).toFixed(2)}M`;
  if (abs >= 1e3) return `${sign}${sym}${(abs / 1e3).toFixed(1)}k`;
  return `${sign}${sym}${c === 'JPY' ? Math.round(abs).toLocaleString() : abs.toFixed(abs < 10 ? 2 : 0)}`;
}

function setupCanvas(canvas, heightPx = 220, widthOverride = null) {
  if (!canvas || !canvas.parentElement) return null;
  const w = widthOverride || Math.max(200, Math.floor(canvas.parentElement.clientWidth));
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.floor(w * dpr);
  canvas.height = Math.floor(heightPx * dpr);
  canvas.style.width = widthOverride ? widthOverride + 'px' : '100%';
  canvas.style.height = heightPx + 'px';
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, w, h: heightPx };
}

function downloadCanvasPng(canvas, filename) {
  if (!canvas) return;
  const a = document.createElement('a');
  a.download = filename || 'chart.png';
  a.href = canvas.toDataURL('image/png');
  a.click();
}

function drawDonutChart(canvas, slices, { size = 164, thickness = 22 } = {}) {
  const setup = setupCanvas(canvas, size, size);
  if (!setup) return;
  const { ctx, w, h } = setup;
  ctx.clearRect(0, 0, w, h);

  const cx = w / 2;
  const cy = h / 2;
  const r = Math.min(cx, cy) - thickness / 2 - 4;
  const total = slices.reduce((acc, s) => acc + Math.max(0, Number(s.value) || 0), 0);

  if (total <= 0) {
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.strokeStyle = cssVar('--surface-3') || '#e2e8f0';
    ctx.lineWidth = thickness;
    ctx.stroke();
    return;
  }

  let angle = -Math.PI / 2;
  const gap = slices.filter(s => s.value > 0).length > 1 ? 0.03 : 0;
  slices.forEach(s => {
    const v = Math.max(0, Number(s.value) || 0);
    if (v <= 0) return;
    const sweep = (v / total) * Math.PI * 2;
    ctx.beginPath();
    ctx.arc(cx, cy, r, angle + gap / 2, angle + Math.max(gap / 2 + 0.005, sweep - gap / 2));
    ctx.strokeStyle = s.color || '#2563eb';
    ctx.lineWidth = thickness;
    ctx.lineCap = 'butt';
    ctx.stroke();
    angle += sweep;
  });
}

function _ensureChartTooltip(canvas) {
  if (!canvas || !canvas.parentElement) return null;
  let tip = canvas.parentElement.querySelector('.chart-tooltip');
  if (!tip) {
    tip = document.createElement('div');
    tip.className = 'chart-tooltip';
    canvas.parentElement.appendChild(tip);
  }
  return tip;
}

function _positionChartTooltip(tip, canvas, anchorX, anchorY = 14) {
  if (!tip || !canvas) return;
  const cw = canvas.clientWidth || 300;
  tip.style.display = 'block';
  const tw = tip.offsetWidth || 180;
  let left = anchorX + 12;
  if (left + tw > cw - 6) left = Math.max(6, anchorX - tw - 12);
  tip.style.left = `${Math.round(left)}px`;
  tip.style.top = `${Math.max(6, Math.round(anchorY))}px`;
}

function drawLineChart(canvas, { dates, series, height = 230, yFmt, hoverEl, onHover, tooltipFn, defaultHoverHtml, fillFirst = false }) {
  const setup = setupCanvas(canvas, height);
  if (!setup || !dates || !dates.length) return;
  const { ctx, w, h } = setup;
  const allVals = [];
  series.forEach(s => s.values.forEach(v => { if (v !== null && isFinite(v)) allVals.push(v); }));
  if (!allVals.length) return;

  let minV = Math.min(...allVals), maxV = Math.max(...allVals);
  if (maxV === minV) { maxV += 1; minV -= 1; }
  const padV = (maxV - minV) * 0.09;
  minV -= padV; maxV += padV;

  const padL = 58, padR = 16, padT = 14, padB = 26;
  const pw = w - padL - padR, ph = h - padT - padB;
  const xOf = i => dates.length <= 1 ? (padL + pw / 2) : (padL + (i / (dates.length - 1)) * pw);
  const yOf = v => padT + (1 - (v - minV) / (maxV - minV)) * ph;
  const tip = tooltipFn ? _ensureChartTooltip(canvas) : null;
  if (tip) tip.style.display = 'none';
  canvas.style.cursor = 'crosshair';

  function render(hi) {
    ctx.clearRect(0, 0, w, h);
    const gridCol = cssVar('--border') || '#e2e8f0';
    const txtCol = cssVar('--text-soft') || '#64748b';

    ctx.strokeStyle = gridCol;
    ctx.lineWidth = 1;
    ctx.fillStyle = txtCol;
    ctx.font = '10.5px -apple-system, BlinkMacSystemFont, sans-serif';
    ctx.textAlign = 'right';
    for (let g = 0; g <= 4; g++) {
      const val = minV + (g / 4) * (maxV - minV);
      const y = yOf(val);
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
      ctx.fillText(yFmt ? yFmt(val) : val.toFixed(1), padL - 7, y + 3.5);
    }

    const xTicks = dates.length <= 1 ? 1 : Math.min(dates.length, w < 380 ? 3 : 5);
    for (let k = 0; k < xTicks; k++) {
      const idx = xTicks === 1 ? 0 : Math.round((k / (xTicks - 1)) * (dates.length - 1));
      ctx.textAlign = xTicks === 1 ? 'center' : (k === 0 ? 'left' : (k === xTicks - 1 ? 'right' : 'center'));
      ctx.fillText(String(dates[idx]).slice(0, 10), xOf(idx), h - 7);
    }

    series.forEach((s, si) => {
      ctx.save();
      ctx.strokeStyle = s.color;
      ctx.lineWidth = s.width || 2;
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      if (s.dashed) ctx.setLineDash([4, 3]);
      ctx.beginPath();
      let firstIdx = -1, lastIdx = -1;
      s.values.forEach((v, i) => {
        if (v === null || !isFinite(v)) return;
        const x = xOf(i), y = yOf(v);
        if (firstIdx === -1) { ctx.moveTo(x, y); firstIdx = i; } else { ctx.lineTo(x, y); }
        lastIdx = i;
      });
      ctx.stroke();

      if (firstIdx !== -1 && firstIdx === lastIdx) {
        ctx.fillStyle = s.color;
        ctx.beginPath();
        ctx.arc(xOf(firstIdx), yOf(s.values[firstIdx]), 5, 0, Math.PI * 2);
        ctx.fill();
      } else if (fillFirst && si === 0 && firstIdx !== -1 && lastIdx > firstIdx) {
        ctx.setLineDash([]);
        ctx.lineTo(xOf(lastIdx), padT + ph);
        ctx.lineTo(xOf(firstIdx), padT + ph);
        ctx.closePath();
        const grad = ctx.createLinearGradient(0, padT, 0, padT + ph);
        const colHex = s.color && s.color.startsWith('#') && s.color.length === 7 ? s.color : '#2563eb';
        grad.addColorStop(0, colHex + '38');
        grad.addColorStop(1, colHex + '02');
        ctx.fillStyle = grad;
        ctx.fill();
      }
      ctx.restore();
    });

    if (hi !== null && hi >= 0 && hi < dates.length) {
      const x = xOf(hi);
      ctx.strokeStyle = txtCol;
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath(); ctx.moveTo(x, padT); ctx.lineTo(x, padT + ph); ctx.stroke();
      ctx.setLineDash([]);
      series.forEach(s => {
        const v = s.values[hi];
        if (v === null || !isFinite(v)) return;
        ctx.fillStyle = cssVar('--surface') || '#fff';
        ctx.beginPath(); ctx.arc(x, yOf(v), 5, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = s.color;
        ctx.beginPath(); ctx.arc(x, yOf(v), 3.3, 0, Math.PI * 2); ctx.fill();
      });
    }
  }

  function scrub(clientX) {
    const r = canvas.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(1, (clientX - r.left - padL) / Math.max(1, r.width - padL - padR)));
    const idx = Math.round(ratio * (dates.length - 1));
    render(idx);
    if (hoverEl && onHover) hoverEl.innerHTML = onHover(idx);
    if (tip && tooltipFn) {
      tip.innerHTML = tooltipFn(idx);
      const scaleX = r.width / Math.max(1, w);
      _positionChartTooltip(tip, canvas, xOf(idx) * scaleX, 10);
    }
  }

  render(null);
  canvas.onpointermove = e => scrub(e.clientX);
  canvas.onpointerdown = e => scrub(e.clientX);
  canvas.onpointerleave = () => {
    render(null);
    if (tip) tip.style.display = 'none';
    if (hoverEl && defaultHoverHtml !== undefined) hoverEl.innerHTML = defaultHoverHtml;
  };
}

function drawHistogramChart(canvas, { hist, nPaths, curr, height = 195, hoverEl, defaultHoverHtml }) {
  const setup = setupCanvas(canvas, height);
  if (!setup || !hist || !hist.bb_counts) return;
  const { ctx, w, h } = setup;
  const edges = hist.bin_edges, bb = hist.bb_counts, ga = hist.garch_counts;
  const nBins = bb.length;
  const totBb = bb.reduce((a, b) => a + b, 0) || Math.max(1, nPaths);
  const totGa = ga.reduce((a, b) => a + b, 0) || Math.max(1, nPaths);
  const maxC = Math.max(1, ...bb, ...ga) * 1.15;
  const padL = 38, padR = 10, padT = 16, padB = 26;
  const pw = w - padL - padR, ph = h - padT - padB;
  const minX = edges[0], maxX = edges[edges.length - 1];
  const xOf = v => padL + ((v - minX) / Math.max(1e-9, maxX - minX)) * pw;
  const yOf = c => padT + (1 - c / maxC) * ph;
  const tip = _ensureChartTooltip(canvas);
  if (tip) tip.style.display = 'none';
  canvas.style.cursor = 'crosshair';

  const cumBb = [], cumGa = [];
  let accB = 0, accG = 0;
  for (let i = 0; i < nBins; i++) {
    accB += bb[i];
    accG += ga[i];
    cumBb.push((accB / totBb) * 100);
    cumGa.push((accG / totGa) * 100);
  }

  function render(hi) {
    ctx.clearRect(0, 0, w, h);
    const txtCol = cssVar('--text-soft') || '#64748b';
    const gridCol = cssVar('--border') || '#e2e8f0';
    ctx.strokeStyle = gridCol;
    ctx.lineWidth = 1;
    ctx.fillStyle = txtCol;
    ctx.font = '10px -apple-system, BlinkMacSystemFont, sans-serif';
    ctx.textAlign = 'right';
    for (let g = 0; g <= 3; g++) {
      const c = (g / 3) * maxC;
      const y = yOf(c);
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
      ctx.fillText(((c / Math.max(1, nPaths)) * 100).toFixed(0) + '%', padL - 5, y + 3);
    }
    ctx.textAlign = 'center';
    const xTicks = w < 380 ? 3 : 4;
    for (let k = 0; k < xTicks; k++) {
      const v = minX + (k / Math.max(1, xTicks - 1)) * (maxX - minX);
      ctx.fillText(fmtMoney(v, curr), xOf(v), h - 6);
    }
    for (let i = 0; i < nBins; i++) {
      const x0 = xOf(edges[i]), x1 = xOf(edges[i + 1]);
      const bw = Math.max(2, x1 - x0 - 1);
      const half = Math.max(1, bw * 0.48);
      const isHi = hi === i;
      if (isHi) {
        ctx.fillStyle = 'rgba(148, 163, 184, 0.16)';
        ctx.fillRect(x0 - 1, padT, Math.max(4, x1 - x0 + 1), ph);
      }
      ctx.fillStyle = isHi ? 'rgba(37, 99, 235, 1.0)' : 'rgba(37, 99, 235, 0.72)';
      ctx.fillRect(x0, yOf(bb[i]), half, Math.max(1, padT + ph - yOf(bb[i])));
      ctx.fillStyle = isHi ? 'rgba(217, 119, 6, 1.0)' : 'rgba(217, 119, 6, 0.72)';
      ctx.fillRect(x0 + half + 0.5, yOf(ga[i]), half, Math.max(1, padT + ph - yOf(ga[i])));
    }
  }

  function scrub(clientX) {
    const r = canvas.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(0.9999, (clientX - r.left - padL) / Math.max(1, r.width - padL - padR)));
    const idx = Math.min(nBins - 1, Math.max(0, Math.floor(ratio * nBins)));
    render(idx);
    const lo = fmtMoney(edges[idx], curr);
    const hiLbl = fmtMoney(edges[idx + 1], curr);
    const pctBb = ((bb[idx] / totBb) * 100).toFixed(1);
    const pctGa = ((ga[idx] / totGa) * 100).toFixed(1);
    if (hoverEl) {
      hoverEl.innerHTML = `<strong>${lo} – ${hiLbl}</strong> · Bootstrap: <strong style="color:#2563eb;">${pctBb}%</strong> (${bb[idx].toLocaleString()}) · GARCH: <strong style="color:#d97706;">${pctGa}%</strong> (${ga[idx].toLocaleString()})`;
    }
    if (tip) {
      tip.innerHTML = `
        <div class="ct-title">${lo} – ${hiLbl}</div>
        <div class="ct-row"><span class="ct-dot" style="background:#2563eb;"></span><span>Bootstrap</span><strong>${pctBb}% (${bb[idx].toLocaleString()})</strong></div>
        <div class="ct-row"><span class="ct-dot" style="background:#d97706;"></span><span>GARCH-t</span><strong>${pctGa}% (${ga[idx].toLocaleString()})</strong></div>
        <div class="ct-sub">Cumulative ≤ bin: BB ${cumBb[idx].toFixed(0)}% · GARCH ${cumGa[idx].toFixed(0)}%</div>`;
      const cx = (xOf(edges[idx]) + xOf(edges[idx + 1])) / 2;
      const scaleX = r.width / Math.max(1, w);
      _positionChartTooltip(tip, canvas, cx * scaleX, 10);
    }
  }

  render(null);
  canvas.onpointermove = e => scrub(e.clientX);
  canvas.onpointerdown = e => scrub(e.clientX);
  canvas.onpointerleave = () => {
    render(null);
    if (tip) tip.style.display = 'none';
    if (hoverEl && defaultHoverHtml !== undefined) hoverEl.innerHTML = defaultHoverHtml;
  };
}

function redrawInlineCharts(container) {
  const root = container || document.getElementById('chat-feed');
  if (!root) return;
  root.querySelectorAll('canvas').forEach(cv => {
    if (typeof cv._redrawInlineChart === 'function' && cv.parentElement && cv.parentElement.clientWidth > 0) {
      cv._redrawInlineChart();
    }
  });
}

function renderInlineChart(container, chartSpec) {
  const card = document.createElement('div');
  card.className = 'chart-card';
  const head = document.createElement('div');
  head.className = 'chart-head';
  const titleSpan = document.createElement('span');
  titleSpan.textContent = chartSpec.title || 'Chart';
  head.appendChild(titleSpan);
  const dlBtn = document.createElement('button');
  dlBtn.className = 'btn btn-secondary btn-sm';
  dlBtn.textContent = 'Save PNG';
  head.appendChild(dlBtn);
  card.appendChild(head);

  if (chartSpec.type === 'correlation') {
    dlBtn.style.display = 'none';
    const d = chartSpec.data || {};
    const cols = d.assets || [];
    const wrap = document.createElement('div');
    wrap.className = 'table-wrap';
    const CORR_SHORT = {
      cash_idr: 'IDR Cash',
      fx_reserve: 'FX',
      gold_bars: 'Gold',
      rdpu: 'RDPU',
      corp_rdpt: 'RDPT',
      gov_bonds: 'SBN/Gov',
      idx_equity: 'IDX',
      us_equity: 'US ETF'
    };
    const shortLbl = c => _escChartHtml(CORR_SHORT[c] || String(c).replace(/_/g, ' '));
    const corrLabel = v => v >= 0.6 ? 'Strong positive (move together)' : v >= 0.25 ? 'Moderate positive' : v <= -0.35 ? 'Strong hedge (inverse move)' : v <= -0.15 ? 'Mild hedge / diversifier' : 'Low / uncorrelated';
    let html = '<table><thead><tr><th style="white-space:nowrap;">Asset</th>' + cols.map(c => `<th class="num" style="white-space:nowrap;">${shortLbl(c)}</th>`).join('') + '</tr></thead><tbody>';
    cols.forEach(r => {
      html += `<tr><td style="white-space:nowrap;"><strong>${shortLbl(r)}</strong></td>`;
      cols.forEach(c => {
        const v = Number((d.corr_idr && d.corr_idr[r] && d.corr_idr[r][c]) ?? 0);
        const vSgd = (d.corr_sgd && d.corr_sgd[r] && d.corr_sgd[r][c] != null) ? Number(d.corr_sgd[r][c]) : null;
        const bg = v > 0.25 ? 'rgba(239,68,68,0.16)' : (v < -0.15 ? 'rgba(16,185,129,0.20)' : 'transparent');
        const tipText = `${CORR_SHORT[r] || r} vs ${CORR_SHORT[c] || c}: ${v >= 0 ? '+' : ''}${v.toFixed(2)} (IDR)${vSgd !== null ? ` / ${vSgd >= 0 ? '+' : ''}${vSgd.toFixed(2)} (SGD)` : ''} — ${r === c ? 'Self' : corrLabel(v)}`;
        html += `<td class="num corr-cell" data-r="${_escChartHtml(r)}" data-c="${_escChartHtml(c)}" title="${_escChartHtml(tipText)}" style="background:${bg};font-weight:${Math.abs(v) >= 0.25 ? '700' : '500'};cursor:pointer;">${v >= 0 ? '+' : ''}${v.toFixed(2)}</td>`;
      });
      html += '</tr>';
    });
    html += '</tbody></table>';
    wrap.innerHTML = html;
    card.appendChild(wrap);
    const hoverBar = document.createElement('div');
    hoverBar.className = 'chart-hover-readout';
    const defaultCorrText = 'Hover or tap any cell to inspect IDR & SGD correlation details';
    hoverBar.textContent = defaultCorrText;
    card.appendChild(hoverBar);
    const showCell = td => {
      const r = td.dataset.r, c = td.dataset.c;
      const v = Number((d.corr_idr && d.corr_idr[r] && d.corr_idr[r][c]) ?? 0);
      const vSgd = (d.corr_sgd && d.corr_sgd[r] && d.corr_sgd[r][c] != null) ? Number(d.corr_sgd[r][c]) : null;
      const lbl = r === c ? 'Same asset (1.00)' : corrLabel(v);
      hoverBar.innerHTML = `<strong>${shortLbl(r)} vs ${shortLbl(c)}</strong> · IDR: <strong>${v >= 0 ? '+' : ''}${v.toFixed(2)}</strong>${vSgd !== null ? ` · SGD: <strong>${vSgd >= 0 ? '+' : ''}${vSgd.toFixed(2)}</strong>` : ''} · ${lbl}`;
    };
    wrap.querySelectorAll('.corr-cell').forEach(td => {
      td.addEventListener('mouseenter', () => showCell(td));
      td.addEventListener('click', () => showCell(td));
    });
    wrap.addEventListener('mouseleave', () => { hoverBar.textContent = defaultCorrText; });
    container.appendChild(card);
    return;
  }

  const wrap = document.createElement('div');
  wrap.className = 'chart-canvas-wrap';
  const canvas = document.createElement('canvas');
  wrap.appendChild(canvas);
  card.appendChild(wrap);
  const hoverBar = document.createElement('div');
  hoverBar.className = 'chart-hover-readout';
  card.appendChild(hoverBar);
  container.appendChild(card);

  dlBtn.onclick = () => downloadCanvasPng(canvas, `${chartSpec.type || 'chart'}.png`);

  const drawNow = () => {
    // Skip painting into a hidden (0px-wide) container; switchNav('chat') / resize will redraw at real width
    if (!canvas.parentElement || canvas.parentElement.clientWidth <= 0) return;
    const curr = chartSpec.currency || 'IDR';
    if (chartSpec.type === 'fan') {
      const fc = chartSpec.data, fb = fc.block_bootstrap, fg = fc.garch_student_t;
      const defHtml = 'Hover or touch chart to inspect P10 / P50 / P90 · Blue = Bootstrap · Amber = GARCH-t';
      drawLineChart(canvas, {
        dates: fc.years,
        height: 225,
        yFmt: v => fmtMoney(v, curr),
        hoverEl: hoverBar,
        defaultHoverHtml: defHtml,
        onHover: i => `<strong>${_escChartHtml(fc.years[i])}</strong> · Bootstrap: <strong style="color:#2563eb;">${fmtMoney(fb.p50[i], curr)}</strong> (${fmtMoney(fb.p10[i], curr)}–${fmtMoney(fb.p90[i], curr)}) · GARCH: <strong style="color:#d97706;">${fmtMoney(fg.p50[i], curr)}</strong> (${fmtMoney(fg.p10[i], curr)}–${fmtMoney(fg.p90[i], curr)})`,
        tooltipFn: i => `
          <div class="ct-title">${_escChartHtml(fc.years[i])}</div>
          <div class="ct-row"><span class="ct-dot" style="background:#2563eb;"></span><span>Bootstrap P50</span><strong>${fmtMoney(fb.p50[i], curr)}</strong></div>
          <div class="ct-sub">P10–P90: ${fmtMoney(fb.p10[i], curr)} – ${fmtMoney(fb.p90[i], curr)}</div>
          <div class="ct-row"><span class="ct-dot" style="background:#d97706;"></span><span>GARCH-t P50</span><strong>${fmtMoney(fg.p50[i], curr)}</strong></div>
          <div class="ct-sub">P10–P90: ${fmtMoney(fg.p10[i], curr)} – ${fmtMoney(fg.p90[i], curr)}</div>
          <div class="ct-row"><span class="ct-dot" style="background:#64748b;"></span><span>Cash In</span><strong>${fmtMoney(fc.cash_in[i], curr)}</strong></div>`,
        series: [
          { name: 'BB 90%', values: fb.p90, color: '#60a5fa', width: 1.3, dashed: true },
          { name: 'BB 50%', values: fb.p50, color: '#2563eb', width: 2.5 },
          { name: 'BB 10%', values: fb.p10, color: '#60a5fa', width: 1.3, dashed: true },
          { name: 'GA 90%', values: fg.p90, color: '#fbbf24', width: 1.3, dashed: true },
          { name: 'GA 50%', values: fg.p50, color: '#d97706', width: 2.5 },
          { name: 'GA 10%', values: fg.p10, color: '#fbbf24', width: 1.3, dashed: true },
          { name: 'Cash',   values: fc.cash_in, color: '#64748b', width: 1.5, dashed: true }
        ]
      });
      hoverBar.innerHTML = defHtml;
    } else if (chartSpec.type === 'histogram') {
      const defHtml = 'Hover or touch bars to inspect wealth bucket probabilities · Blue = Bootstrap · Amber = GARCH-t';
      drawHistogramChart(canvas, { hist: chartSpec.data, nPaths: chartSpec.n_paths || 3000, curr, height: 205, hoverEl: hoverBar, defaultHoverHtml: defHtml });
      hoverBar.innerHTML = defHtml;
    } else if (chartSpec.type === 'backtest') {
      const bt = chartSpec.data;
      const useSgd = curr === 'SGD' && Array.isArray(bt.wealth_sgd);
      const wealthArr = useSgd ? bt.wealth_sgd : bt.wealth_idr;
      const ddArr = useSgd ? bt.drawdown_sgd_pct : bt.drawdown_idr_pct;
      const dispCurr = useSgd ? 'SGD' : 'IDR';
      const w0 = Number(wealthArr && wealthArr[0]) || 0;
      const defHtml = 'Hover or touch chart to inspect historical wealth, return &amp; drawdown';
      drawLineChart(canvas, {
        dates: bt.dates,
        height: 220,
        fillFirst: true,
        yFmt: v => fmtMoney(v, dispCurr),
        hoverEl: hoverBar,
        defaultHoverHtml: defHtml,
        onHover: i => {
          const retPct = w0 > 0 ? (((wealthArr[i] / w0) - 1) * 100) : 0;
          return `<strong>${_escChartHtml(bt.dates[i])}</strong> · Wealth: <strong>${fmtMoney(wealthArr[i], dispCurr)}</strong> (${retPct >= 0 ? '+' : ''}${retPct.toFixed(1)}%) · Drawdown: <strong style="color:var(--red);">${ddArr[i]}%</strong>`;
        },
        tooltipFn: i => {
          const retPct = w0 > 0 ? (((wealthArr[i] / w0) - 1) * 100) : 0;
          const retCol = retPct >= 0 ? 'var(--green)' : 'var(--red)';
          return `
            <div class="ct-title">${_escChartHtml(bt.dates[i])}</div>
            <div class="ct-row"><span class="ct-dot" style="background:#2563eb;"></span><span>Wealth</span><strong>${fmtMoney(wealthArr[i], dispCurr)}</strong></div>
            <div class="ct-row"><span class="ct-dot" style="background:${retCol};"></span><span>vs Start</span><strong style="color:${retCol};">${retPct >= 0 ? '+' : ''}${retPct.toFixed(1)}%</strong></div>
            <div class="ct-row"><span class="ct-dot" style="background:var(--red);"></span><span>Drawdown</span><strong style="color:var(--red);">${ddArr[i]}%</strong></div>`;
        },
        series: [{ name: 'Portfolio', values: wealthArr, color: '#2563eb', width: 2.2 }]
      });
      hoverBar.innerHTML = defHtml;
    }
  };
  canvas._redrawInlineChart = drawNow;
  requestAnimationFrame(drawNow);
}
