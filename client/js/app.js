/* Kuratha — Mobile-First PWA Controller */

let CURR = (() => {
  try {
    const saved = (localStorage.getItem('wc_curr') || 'IDR').toUpperCase();
    return /^[A-Z]{3}$/.test(saved) ? saved : 'IDR';
  } catch { return 'IDR'; }
})();
let FX_RATES = { IDR: 1 };

function getFxRate(curr = CURR) {
  const r = Number(FX_RATES[String(curr || 'IDR').toUpperCase()]);
  return Number.isFinite(r) && r > 0 ? r : 1;
}

function fmtIdrInCurr(amountIdr, curr = CURR) {
  const c = String(curr || 'IDR').toUpperCase();
  const rate = c === 'IDR' ? 1 : getFxRate(c);
  return fmtMoney(Number(amountIdr || 0) / rate, c);
}

function syncCurrencySelect() {
  const rates = PORTFOLIO_DATA?.snapshot?.fx_rates;
  if (rates && typeof rates === 'object') {
    FX_RATES = { IDR: 1, ...rates };
  }
  const list = Object.keys(FX_RATES);
  if (!list.includes(CURR)) {
    CURR = 'IDR';
    try { localStorage.setItem('wc_curr', 'IDR'); } catch {}
  }
  const sel = document.getElementById('currSelect');
  if (!sel) return;
  const sig = list.join(',');
  if (sel.dataset.opts !== sig) {
    sel.innerHTML = list.map(c => `<option value="${escHtml(c)}">${escHtml(c)}</option>`).join('');
    sel.dataset.opts = sig;
  }
  sel.value = CURR;
}
let ACTIVE_NAV = 'ledger';
let PRICES_DATA = null;
let PORTFOLIO_DATA = null;
let PORTFOLIO_RISK_DATA = null;
let NAV_DATA = null;
let TX_DATA = null;
let AGENT_STATUS = null;
let SESSIONS = [];
let ACTIVE_SESSION_ID = null;
let ACTIVE_CATEGORY = 'all';
let WATCHLIST_QUERY = '';
let SELECTED_ASSET_KEY = 'gold_antam_idr';
let DAILY_RANGE = '1Y';
let DAILY_CHART_DATA = null;
let IS_SENDING = false;
let ACTIVE_CHAT_ABORT = null;
let USER_STOPPED = false;
let DEFERRED_INSTALL_PROMPT = null;
let PIN_TOKEN = '';
let PIN_ENABLED = false;
let _HIDDEN_AT = 0;

const PLACEHOLDERS = {
  forex: 'e.g. EUR, AUD, JPY (ECB free)',
  gold: 'e.g. GLD, IAU (Yahoo free)',
  idx_stocks: 'e.g. TLKM, ASII, UNVR (.JK auto)',
  rdpu: 'e.g. RD1766 or Bareksa ID',
  corp_rdpt: 'e.g. RD556 or Bareksa ID',
  us_etfs: 'e.g. VOO, SPY, VWRA.L (Yahoo free)'
};

const SLEEVE_COLORS = {
  cash_idr: '#0ea5e9',
  fx_reserve: '#0d9488',
  gold_bars: '#ca8a04',
  rdpu: '#3b82f6',
  corp_rdpt: '#6366f1',
  gov_bonds: '#ec4899',
  idx_equity: '#10b981',
  us_equity: '#8b5cf6'
};

const ICON_MOON = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>';
const ICON_SUN = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>';
const ICON_EDIT = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg>';
const ICON_TRASH = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/></svg>';

const QUICK_PROMPTS = [
  {
    title: 'Forecast 1Y–10Y',
    desc: 'Realistic haircut projection with your bank FX rates',
    prompt: 'Forecast my actual current portfolio for 1Y, 3Y, 5Y, and 10Y with realistic haircuts using my saved bank FX rates and live holdings value.'
  },
  {
    title: '1998 & 2008 Stress Test',
    desc: 'Asian & Global crisis impact in IDR, Real CPI & SGD',
    prompt: 'Stress-test my actual current portfolio through the 1998 Asian Financial Crisis and 2008 Global Financial Crisis in IDR, Real CPI-adjusted IDR, and SGD.'
  },
  {
    title: 'Backtest 2010–2026',
    desc: 'Year-by-year returns, Max DD & underwater duration',
    prompt: 'Backtest my actual current portfolio from 2010 to 2026 year-by-year in IDR and SGD, including Max Monthly DD and Average DD.'
  },
  {
    title: 'Rebalance Plan',
    desc: 'Check live drift against your target mix',
    prompt: 'Check my current holdings drift vs target and give me a rebalancing plan following my Investor Profile rules.'
  }
];

function numVal(id, fallback) {
  const el = document.getElementById(id);
  if (!el) return fallback;
  const raw = el.value.trim();
  if (raw === '') return fallback;
  const n = Number(raw);
  return Number.isFinite(n) ? n : fallback;
}

function escHtml(s) {
  return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function showPinLockOverlay() {
  const ov = document.getElementById('pinLockOverlay');
  const inp = document.getElementById('pinLockInput');
  const err = document.getElementById('pinLockErr');
  if (!ov) return;
  err.style.display = 'none';
  inp.value = '';
  ov.style.display = 'flex';
  setTimeout(() => inp.focus(), 40);
}

function hidePinLockOverlay() {
  const ov = document.getElementById('pinLockOverlay');
  if (ov) ov.style.display = 'none';
}

async function api(url, opts = {}) {
  const headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) };
  if (PIN_TOKEN) headers['X-Pin-Token'] = PIN_TOKEN;
  const res = await fetch(url, { ...opts, headers });
  if (res.status === 401) {
    const err = await res.json().catch(() => ({ detail: 'Unauthorized' }));
    if (String(err.detail || '').toLowerCase().includes('pin')) {
      PIN_TOKEN = '';
      PIN_ENABLED = true;
      showPinLockOverlay();
      throw new Error(err.detail || 'PIN verification required.');
    }
    if (PIN_ENABLED) showPinLockOverlay();
    throw new Error('Unauthorized');
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText || 'Request failed' }));
    throw new Error(err.detail || 'Request failed');
  }
  return res.json();
}

let toastTimer = null;
function showToast(msg, type = 'ok') {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'show ' + (type === true || type === 'err' ? 'err' : type === 'info' ? '' : 'ok');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.classList.remove('show'); }, 3200);
}

/* ---------- Reusable Confirm Dialog ---------- */
let _confirmResolve = null;
function confirmAction({ title = 'Confirm Action', message = 'Are you sure?', okLabel = 'Confirm', danger = true } = {}) {
  document.getElementById('confirmTitle').textContent = title;
  document.getElementById('confirmMessage').textContent = message;
  const okBtn = document.getElementById('confirmOkBtn');
  okBtn.textContent = okLabel;
  okBtn.className = danger ? 'btn btn-danger-solid' : 'btn btn-primary';
  document.getElementById('confirmModal').classList.add('open');
  return new Promise(resolve => { _confirmResolve = resolve; });
}
function closeConfirm(result) {
  document.getElementById('confirmModal').classList.remove('open');
  if (_confirmResolve) {
    const fn = _confirmResolve;
    _confirmResolve = null;
    fn(result);
  }
}

/* ---------- Safe Rich Markdown Renderer ---------- */
function inlineMd(s) {
  const placeholders = [];
  const stash = html => {
    const idx = placeholders.length;
    placeholders.push(html);
    return `\u0000MD${idx}\u0000`;
  };

  let out = escHtml(s)
    // Stash inline code spans first so link/emphasis regexes never touch them
    .replace(/`([^`]+)`/g, (_, code) => stash(`<code>${code}</code>`))
    // Convert Markdown links [label](https://...) strictly allowing http/https
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, url) => {
      const safeLabel = label
        .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
        .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
      return stash(`<a href="${url}" target="_blank" rel="noopener noreferrer">${safeLabel}</a>`);
    })
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');

  return out.replace(/\u0000MD(\d+)\u0000/g, (_, i) => placeholders[Number(i)] || '');
}

function renderMarkdown(md) {
  const lines = String(md || '').split('\n');
  let html = '';
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (trimmed.startsWith('```')) {
      i++;
      const buf = [];
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        buf.push(escHtml(lines[i]));
        i++;
      }
      if (i < lines.length) i++;
      html += `<pre><code>${buf.join('\n')}</code></pre>`;
      continue;
    }
    if (trimmed.startsWith('|') && i + 1 < lines.length && lines[i + 1].trim().startsWith('|') && lines[i + 1].includes('-')) {
      const headers = trimmed.slice(1, -1).split('|').map(c => c.trim());
      i += 2;
      let tbl = '<div class="table-wrap"><table><thead><tr>' + headers.map(h => `<th>${inlineMd(h)}</th>`).join('') + '</tr></thead><tbody>';
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        const rowRaw = lines[i].trim();
        const cells = (rowRaw.endsWith('|') ? rowRaw.slice(1, -1) : rowRaw.slice(1)).split('|').map(c => c.trim());
        tbl += '<tr>' + cells.map(c => `<td>${inlineMd(c)}</td>`).join('') + '</tr>';
        i++;
      }
      tbl += '</tbody></table></div>';
      html += tbl;
      continue;
    }
    if (/^---+$/.test(trimmed)) { html += '<hr/>'; i++; continue; }
    if (trimmed.startsWith('### ')) { html += `<h4>${inlineMd(trimmed.slice(4))}</h4>`; i++; continue; }
    if (trimmed.startsWith('## ')) { html += `<h3>${inlineMd(trimmed.slice(3))}</h3>`; i++; continue; }
    if (trimmed.startsWith('# ')) { html += `<h3>${inlineMd(trimmed.slice(2))}</h3>`; i++; continue; }
    if (trimmed.startsWith('> ')) {
      const qLines = [];
      while (i < lines.length && lines[i].trim().startsWith('> ')) {
        qLines.push(inlineMd(lines[i].trim().slice(2)));
        i++;
      }
      html += `<blockquote>${qLines.join('<br/>')}</blockquote>`;
      continue;
    }
    if (/^[-*]\s+/.test(trimmed)) {
      html += '<ul>';
      while (i < lines.length && /^[-*]\s+/.test(lines[i].trim())) {
        html += `<li>${inlineMd(lines[i].trim().replace(/^[-*]\s+/, ''))}</li>`;
        i++;
      }
      html += '</ul>';
      continue;
    }
    if (/^\d+\.\s+/.test(trimmed)) {
      html += '<ol>';
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        html += `<li>${inlineMd(lines[i].trim().replace(/^\d+\.\s+/, ''))}</li>`;
        i++;
      }
      html += '</ol>';
      continue;
    }
    if (!trimmed) { i++; continue; }
    html += `<p>${inlineMd(line)}</p>`;
    i++;
  }
  return html;
}

/* ---------- Navigation ---------- */
function switchNav(nav) {
  ACTIVE_NAV = ['chat', 'ledger', 'prices'].includes(nav) ? nav : 'chat';
  document.querySelectorAll('[data-nav]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.nav === ACTIVE_NAV);
  });
  const portTab = document.getElementById('tab-portfolio');
  const priceTab = document.getElementById('tab-prices');
  const viewChat = document.getElementById('view-chat');
  const viewLedger = document.getElementById('view-ledger');

  if (ACTIVE_NAV === 'prices') {
    portTab.classList.remove('active');
    priceTab.classList.add('active');
    renderPricesTab();
    loadDailyChart();
  } else {
    priceTab.classList.remove('active');
    portTab.classList.add('active');
    viewChat.style.display = ACTIVE_NAV === 'chat' ? 'flex' : 'none';
    viewLedger.style.display = ACTIVE_NAV === 'ledger' ? 'block' : 'none';
    if (ACTIVE_NAV === 'ledger') renderPortfolioLedger();
    else if (ACTIVE_NAV === 'chat') requestAnimationFrame(() => redrawInlineCharts(document.getElementById('chat-feed')));
  }
}

/* ---------- Theme ---------- */
function applyTheme(theme) {
  const t = theme === 'dark' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', t);
  const meta = document.getElementById('themeColorMeta');
  if (meta) meta.setAttribute('content', t === 'dark' ? '#090e1a' : '#f5f7fb');
  const btn = document.getElementById('themeBtn');
  if (btn) btn.innerHTML = t === 'dark' ? ICON_SUN : ICON_MOON;
  try { localStorage.setItem('wc_theme', t); } catch {}
}

function _regimeBadgeClass(regime) {
  if (regime === 'storm') return 'badge-red';
  if (regime === 'elevated') return 'badge-amber';
  if (regime === 'normal') return 'badge-blue';
  return 'badge-green';
}

function _fmtRiskNum(v, suffix = '', showPlus = false) {
  if (v === null || v === undefined || !isFinite(Number(v))) return '—';
  const n = Number(v);
  return `${showPlus && n > 0 ? '+' : ''}${n.toFixed(2)}${suffix}`;
}

function _buildRiskNote(risk) {
  const g = risk.garch || {};
  if (g.model === 'low_vol_cash') {
    return 'Smooth low-volatility cash asset — GARCH forecasting is skipped because daily swings are tiny.';
  }
  if (g.model === 'insufficient_data') {
    return 'Short window selected — pick a longer timeframe (3M+) for a GARCH volatility regime estimate.';
  }
  const modelLbl = g.model === 'garch_1_1_t' ? 'GARCH(1,1) Student-t' : 'EWMA fallback';
  const tailNote = g.nu ? ` · tail heaviness ν=${g.nu}` : '';
  const persNote = g.persistence ? ` · persistence ${g.persistence}` : '';
  return `${modelLbl}: current annualized volatility is <strong>${_fmtRiskNum(g.vol_now_ann_pct, '%')}</strong> vs. <strong>${_fmtRiskNum(g.vol_lr_ann_pct, '%')}</strong> long-run average (ratio ${g.vol_ratio ?? '—'}×)${persNote}${tailNote}.`;
}

function renderAssetRisk(risk, rangeLabel) {
  const badge = document.getElementById('assetRiskRegime');
  const kpis = document.getElementById('assetRiskKpis');
  const note = document.getElementById('assetRiskNote');
  const sub = document.getElementById('assetRiskSub');
  if (!risk || !badge || !kpis) return;

  const g = risk.garch || {};
  badge.textContent = g.regime_label || '—';
  badge.className = 'badge ' + _regimeBadgeClass(g.regime);
  sub.textContent = `${rangeLabel} window · ${risk.obs_days} daily returns`;

  const sortinoCls = risk.sortino_ratio === null ? '' : (risk.sortino_ratio >= 1 ? 'pnl-pos' : (risk.sortino_ratio < 0 ? 'pnl-neg' : ''));
  kpis.innerHTML = `
    <div class="risk-kpi"><div class="risk-kpi-label">Sortino</div><div class="risk-kpi-val ${sortinoCls}">${_fmtRiskNum(risk.sortino_ratio)}</div><div class="risk-kpi-sub">Downside-adjusted</div></div>
    <div class="risk-kpi"><div class="risk-kpi-label">Ann. Vol</div><div class="risk-kpi-val">${_fmtRiskNum(risk.ann_vol_pct, '%')}</div><div class="risk-kpi-sub">Historical swing</div></div>
    <div class="risk-kpi"><div class="risk-kpi-label">GARCH Vol</div><div class="risk-kpi-val">${_fmtRiskNum(g.vol_now_ann_pct, '%')}</div><div class="risk-kpi-sub">Next-day forecast</div></div>
    <div class="risk-kpi"><div class="risk-kpi-label">Current DD</div><div class="risk-kpi-val ${risk.current_drawdown_pct < -5 ? 'pnl-neg' : ''}">${_fmtRiskNum(risk.current_drawdown_pct, '%')}</div><div class="risk-kpi-sub">Below period peak</div></div>
    <div class="risk-kpi"><div class="risk-kpi-label">Worst 1D</div><div class="risk-kpi-val pnl-neg">${_fmtRiskNum(risk.worst_1d_pct, '%')}</div><div class="risk-kpi-sub">Single worst day</div></div>
    <div class="risk-kpi"><div class="risk-kpi-label">95% CVaR</div><div class="risk-kpi-val pnl-neg">${_fmtRiskNum(risk.cvar_95_daily_pct, '%')}</div><div class="risk-kpi-sub">Avg worst 5% days</div></div>`;
  note.innerHTML = _buildRiskNote(risk);
}

function renderPortfolioRisk() {
  const data = PORTFOLIO_RISK_DATA;
  const kpis = document.getElementById('portRiskKpis');
  const note = document.getElementById('portRiskNote');
  const badge = document.getElementById('portRiskRegime');
  const basisBadge = document.getElementById('portRiskBasis');
  const sub = document.getElementById('portRiskSub');
  const attribWrap = document.getElementById('portRiskAttribWrap');
  const attribList = document.getElementById('portRiskAttribList');
  if (!data || !kpis) return;

  const m = (CURR === 'IDR')
    ? data.idr
    : (data.currency === CURR && data.active ? data.active : (CURR === 'SGD' && data.sgd ? data.sgd : data.idr));
  if (!m) {
    kpis.innerHTML = `<div class="muted" style="font-size:12.5px;">No historical proxy data available for current sleeve weights.</div>`;
    attribWrap.style.display = 'none';
    return;
  }

  const g = m.garch || {};
  basisBadge.textContent = data.basis === 'holdings' ? 'Your Holdings' : 'Target Mix';
  badge.textContent = g.regime_label || '—';
  badge.className = 'badge ' + _regimeBadgeClass(g.regime);
  sub.textContent = `${CURR} basis · ${data.start_date} → ${data.end_date}`;

  const sortinoCls = m.sortino_ratio === null ? '' : (m.sortino_ratio >= 1 ? 'pnl-pos' : (m.sortino_ratio < 0 ? 'pnl-neg' : ''));
  kpis.innerHTML = `
    <div class="risk-kpi"><div class="risk-kpi-label">Sortino</div><div class="risk-kpi-val ${sortinoCls}">${_fmtRiskNum(m.sortino_ratio)}</div><div class="risk-kpi-sub">CAGR ${_fmtRiskNum(m.cagr_pct, '%')}</div></div>
    <div class="risk-kpi"><div class="risk-kpi-label">Ann. Vol</div><div class="risk-kpi-val">${_fmtRiskNum(m.ann_vol_pct, '%')}</div><div class="risk-kpi-sub">Long-run swing</div></div>
    <div class="risk-kpi"><div class="risk-kpi-label">GARCH Vol</div><div class="risk-kpi-val">${_fmtRiskNum(g.vol_now_ann_pct, '%')}</div><div class="risk-kpi-sub">Current regime</div></div>
    <div class="risk-kpi"><div class="risk-kpi-label">Max DD</div><div class="risk-kpi-val pnl-neg">${_fmtRiskNum(m.max_drawdown_pct, '%')}</div><div class="risk-kpi-sub">Worst peak-to-trough</div></div>
    <div class="risk-kpi"><div class="risk-kpi-label">Current DD</div><div class="risk-kpi-val ${m.current_drawdown_pct < -5 ? 'pnl-neg' : ''}">${_fmtRiskNum(m.current_drawdown_pct, '%')}</div><div class="risk-kpi-sub">Below ATH proxy</div></div>
    <div class="risk-kpi"><div class="risk-kpi-label">95% CVaR</div><div class="risk-kpi-val pnl-neg">${_fmtRiskNum(m.cvar_95_daily_pct, '%')}</div><div class="risk-kpi-sub">Worst 5% day avg</div></div>`;

  let extra = '';
  if (data.basis === 'target') {
    extra += `<br/><span class="muted">Previewing your saved Target Mix because your ledger is empty (Rp 0). Add holdings to switch to your real portfolio.</span>`;
  }
  const fxUsed = data.fx_breakdown_used || {};
  const fxKeys = Object.keys(fxUsed);
  if (fxKeys.length) {
    const fxStr = fxKeys.map(k => `${Math.round(fxUsed[k] * 100)}% ${k.toUpperCase()}`).join(' · ');
    extra += `<br/><span class="muted">Actual FX mix modeled: <strong>${escHtml(fxStr)}</strong></span>`;
  }
  if (data.excluded_sleeves && data.excluded_sleeves.length) {
    extra += `<br/><span class="muted">Covered ${data.covered_weight_pct}% of weights using cached daily proxies (excluded offline: ${escHtml(data.excluded_sleeves.join(', '))}).</span>`;
  }
  note.innerHTML = _buildRiskNote(m) + extra;

  const attrib = data.risk_attribution || [];
  if (attrib.length) {
    attribWrap.style.display = 'block';
    attribList.innerHTML = attrib.map(a => {
      const col = SLEEVE_COLORS[a.sleeve] || '#2563eb';
      const roleCls = a.role === 'Tail Hedge' ? 'badge-green' : a.role === 'Main Risk Driver' ? 'badge-red' : a.role === 'Low Impact' ? 'badge-neutral' : 'badge-blue';
      const barW = Math.min(100, Math.max(2, Math.abs(a.risk_share_pct)));
      return `<div class="attrib-row">
        <div class="attrib-top">
          <span><strong>${escHtml(a.label)}</strong></span>
          <div class="attrib-nums">
            <span>${a.weight_pct.toFixed(1)}% wt → <strong>${a.risk_share_pct > 0 ? '+' : ''}${a.risk_share_pct.toFixed(1)}%</strong> risk</span>
            <span class="badge ${roleCls}">${escHtml(a.role)}</span>
          </div>
        </div>
        <div class="attrib-bar-track">
          <div class="attrib-bar-fill" style="width:${barW}%;background:${a.risk_share_pct < 0 ? 'var(--green)' : col};"></div>
        </div>
      </div>`;
    }).join('');
  } else {
    attribWrap.style.display = 'none';
  }
}

async function refreshPortfolioRisk() {
  try {
    PORTFOLIO_RISK_DATA = await api(`/api/v1/portfolio/risk?currency=${encodeURIComponent(CURR)}`);
    renderPortfolioRisk();
  } catch (err) {
    console.warn('Portfolio risk load failed:', err);
  }
}

/* ==================== PORTFOLIO & COPILOT ==================== */
function renderPortfolioSummaryStrip() {
  if (!PORTFOLIO_DATA) return;
  const s = PORTFOLIO_DATA.snapshot;
  const val = fmtIdrInCurr(s.total_market_idr, CURR);
  document.getElementById('chat-port-summary').innerHTML =
    `<strong>${val}</strong><span class="muted">·</span><span>Shield <strong style="color:var(--green);">${s.non_idr_shield_pct}%</strong></span>`;
  document.getElementById('headerSyncMeta').textContent = `Data as of ${s.as_of_date}`;
  if (AGENT_STATUS) {
    const b = document.getElementById('chat-model-badge');
    b.textContent = AGENT_STATUS.configured ? AGENT_STATUS.model : 'API Key Needed';
    b.className = 'status-pill' + (AGENT_STATUS.configured ? '' : ' amber');
    document.getElementById('llm-setup-banner').style.display = AGENT_STATUS.configured ? 'none' : 'flex';
  }
}

function renderPortfolioLedger() {
  if (!PORTFOLIO_DATA) return;
  const s = PORTFOLIO_DATA.snapshot;
  const prof = PORTFOLIO_DATA.profile || {};
  const rebal = PORTFOLIO_DATA.rebalance_preview || {};
  const sgdRate = Number(s.sgdidr_rate) || 14250;
  syncCurrencySelect();
  renderPortfolioSummaryStrip();

  const activeRate = getFxRate(CURR);
  const mv = fmtIdrInCurr(s.total_market_idr, CURR);
  const alt = CURR === 'IDR'
    ? `≈ ${fmtMoney(s.total_market_sgd, 'SGD')}`
    : `= ${fmtMoney(s.total_market_idr, 'IDR')}`;
  const fxSub = CURR === 'IDR'
    ? `FX 1 SGD = Rp ${Math.round(sgdRate).toLocaleString()}`
    : `FX 1 ${CURR} = Rp ${Math.round(activeRate).toLocaleString()}`;
  const wa = fmtIdrInCurr(s.total_walk_away_idr, CURR);
  const pnlSign = s.total_pnl_pct >= 0 ? '+' : '';
  const pnlVal = fmtIdrInCurr(s.total_pnl_idr, CURR);

  document.getElementById('port-kpis').innerHTML = `
    <div class="hero-label">Total Net Worth (${CURR}) <button type="button" class="info-btn" data-tip-title="Portfolio Summary" data-tip="Total Net Worth values all positions at the latest daily price. The P/L badge tracks gain/loss against your Average Buy Price (or since the date each holding was set if left blank). Walk-Away Cash is what you'd actually keep after selling (minus Antam ~9.5% buyback spread and broker/FX fees). Non-IDR Shield is the share in FX, gold, and US/global ETFs." aria-label="About Portfolio Summary">i</button></div>
    <div class="hero-main-row">
      <div class="hero-value">${mv}</div>
      <span class="hero-pnl-pill ${s.total_pnl_pct < 0 ? 'neg' : ''}">${pnlSign}${s.total_pnl_pct}% (${pnlSign}${pnlVal})</span>
    </div>
    <div class="hero-sub">${alt} · ${fxSub}</div>
    <div class="hero-stats">
      <div><div class="hero-stat-label">Walk-Away Cash</div><div class="hero-stat-val">${wa}</div></div>
      <div><div class="hero-stat-label">Non-IDR Shield</div><div class="hero-stat-val" style="color:#6ee7b7;">${s.non_idr_shield_pct}%</div></div>
      <div><div class="hero-stat-label">Positions</div><div class="hero-stat-val">${s.holdings.length}</div></div>
    </div>`;

  document.getElementById('port-alerts').innerHTML = (s.alerts || []).map(a =>
    `<div class="callout ${a.level === 'warning' ? 'callout-amber' : 'callout-blue'}">
      <div><strong>${escHtml(a.title)}:</strong> ${escHtml(a.message)}</div>
    </div>`
  ).join('');

  // Donut Chart & Legend
  document.getElementById('allocAsOf').textContent = s.as_of_date;
  const activeSlices = s.sleeves.filter(sl => sl.value_idr > 0).map(sl => ({
    label: sl.label,
    value: sl.value_idr,
    pct: sl.current_pct,
    color: SLEEVE_COLORS[sl.sleeve] || '#2563eb'
  }));
  requestAnimationFrame(() => {
    drawDonutChart(document.getElementById('allocDonutCanvas'), activeSlices, { size: 164, thickness: 22 });
  });
  document.getElementById('donutCenter').innerHTML =
    `<strong>${s.non_idr_shield_pct}%</strong><span>Shield</span>`;
  document.getElementById('donutLegend').innerHTML = s.sleeves.map(sl => `
    <div class="legend-row">
      <div class="legend-left">
        <span class="legend-dot" style="background:${SLEEVE_COLORS[sl.sleeve] || '#2563eb'};"></span>
        <span class="legend-name">${escHtml(sl.label)}</span>
      </div>
      <span class="legend-val">${sl.current_pct.toFixed(1)}%</span>
    </div>`).join('');

  // Drift bars (currency-aware!)
  const maxDrift = Number(rebal.max_drift_pct || 0);
  const driftBadge = document.getElementById('maxDriftBadge');
  driftBadge.textContent = `Max ${maxDrift.toFixed(1)}%`;
  driftBadge.className = 'badge ' + (maxDrift > 5 ? 'badge-amber' : 'badge-green');

  document.getElementById('drift-bars').innerHTML = s.sleeves.map(sl => {
    const col = SLEEVE_COLORS[sl.sleeve] || '#2563eb';
    const dAmt = fmtIdrInCurr(Math.abs(sl.drift_idr), CURR);
    const b = Math.abs(sl.drift_pct) < 2
      ? `<span class="badge badge-green">On Target</span>`
      : sl.drift_pct < 0
        ? `<span class="badge badge-blue">Short ${dAmt}</span>`
        : `<span class="badge badge-amber">Over +${dAmt}</span>`;
    return `<div class="drift-item">
      <div class="drift-head">
        <span class="drift-name">${escHtml(sl.label)}</span>
        <div class="drift-meta"><span><strong>${sl.current_pct.toFixed(1)}%</strong> / ${sl.target_pct.toFixed(1)}%</span>${b}</div>
      </div>
      <div class="bar-track">
        <div class="bar-fill" style="width:${Math.min(100, sl.current_pct)}%;background:${col};"></div>
        <div class="bar-pin" style="left:${Math.min(99, sl.target_pct)}%;"></div>
      </div>
    </div>`;
  }).join('');

  // Rebalance Guidance Card
  const rebalCard = document.getElementById('rebalanceCard');
  if (s.holdings.length > 0 && rebal.summary) {
    rebalCard.style.display = 'block';
    document.getElementById('rebalanceSummary').textContent = rebal.summary;
    const st = document.getElementById('rebalanceStatusBadge');
    st.textContent = rebal.needed ? 'Action Suggested' : 'Balanced';
    st.className = 'badge ' + (rebal.needed ? 'badge-amber' : 'badge-green');
    const acts = rebal.actions || [];
    document.getElementById('rebalanceList').innerHTML = acts.length
      ? acts.map(a => {
        const amt = fmtIdrInCurr(a.amount_idr, CURR);
        const cls = a.action.includes('HOLD') ? 'badge-amber' : a.action.includes('BUY') ? 'badge-green' : 'badge-red';
        return `<div class="rebal-row">
          <div><strong>${escHtml(a.label)}</strong><span class="reason">${escHtml(a.reason)}</span></div>
          <div class="rebal-right"><span class="badge ${cls}">${escHtml(a.action)}</span><div class="rebal-amt">${amt}</div></div>
        </div>`;
      }).join('')
      : `<div class="muted" style="font-size:12.5px;">All sleeves sit within target tolerance.</div>`;
  } else {
    rebalCard.style.display = 'none';
  }

  // Holdings Table (with Edit + Delete)
  document.getElementById('holdingsCountSub').textContent = `${s.holdings.length} tracked position${s.holdings.length === 1 ? '' : 's'} · valued as of ${s.as_of_date}`;
  const tbody = document.getElementById('holdings-body');
  if (!s.holdings.length) {
    tbody.innerHTML = `<tr><td colspan="4" style="text-align:center;color:var(--text-soft);padding:24px 12px;">No holdings yet. Add a position, load the sample Rp 10M portfolio, or ask Copilot to add holdings.</td></tr>`;
  } else {
    tbody.innerHTML = s.holdings.map(h => {
      const val = fmtIdrInCurr(h.market_value_idr, CURR);
      const qtyNum = Number(h.quantity);
      const qtyStr = qtyNum.toLocaleString(undefined, { maximumFractionDigits: 8 });
      const unitLbl = h.unit_type === 'share' ? (qtyNum === 1 ? 'share' : 'shares') : (h.unit_type === 'unit' ? (qtyNum === 1 ? 'unit' : 'units') : h.unit_type);
      const pnlPct = Number(h.unrealized_pnl_pct || 0);
      const pnlHtml = Math.abs(pnlPct) >= 0.05
        ? `<div class="pnl-tag ${pnlPct >= 0 ? 'pnl-pos' : 'pnl-neg'}">${pnlPct >= 0 ? '+' : ''}${pnlPct.toFixed(1)}%</div>`
        : '';
      return `<tr>
        <td>
          <div class="holding-name-cell">
            <span class="legend-dot" style="background:${SLEEVE_COLORS[h.sleeve] || '#2563eb'};"></span>
            <div style="min-width:0;">
              <strong>${escHtml(h.name)}</strong>
              <div class="holding-meta">${escHtml(h.platform)} · ${escHtml(h.symbol)}<span class="qty-inline"> · ${qtyStr} ${escHtml(unitLbl)}</span></div>
            </div>
          </div>
        </td>
        <td class="num col-qty">${qtyStr} <span class="muted" style="font-size:11px;">${escHtml(unitLbl)}</span></td>
        <td class="num"><strong>${val}</strong>${pnlHtml}</td>
        <td class="num">
          <div class="row-actions">
            <button class="icon-btn icon-btn-sm" data-edit-holding="${h.id}" title="Edit holding" aria-label="Edit ${escHtml(h.name)}">${ICON_EDIT}</button>
            <button class="icon-btn icon-btn-sm icon-btn-danger" data-del-holding="${h.id}" data-del-name="${escHtml(h.name)}" title="Delete holding" aria-label="Delete ${escHtml(h.name)}">${ICON_TRASH}</button>
          </div>
        </td>
      </tr>`;
    }).join('');
  }

  // Populate Investor Profile form
  document.getElementById('profIdrRate').value = prof.idr_cash_rate_pct ?? 3.00;
  document.getElementById('profSgdRate').value = prof.fx_sgd_rate_pct ?? 0.25;
  document.getElementById('profUsdRate').value = prof.fx_usd_rate_pct ?? 2.50;
  document.getElementById('profTax').value = prof.deposit_tax_pct ?? 20.0;
  document.getElementById('profTopUp').value = prof.monthly_top_up_idr ?? 0;
  document.getElementById('profHorizon').value = prof.horizon_years ?? 10;
  document.getElementById('profPhysicalGoldOnly').checked = prof.physical_gold_only !== false;
  document.getElementById('profBanks').value = prof.banks_rule || 'OJK-regulated / LPS-insured banks';
  document.getElementById('profNotes').value = prof.notes || '';
  const fxHintEl = document.getElementById('profFxMixHint');
  if (fxHintEl) {
    const fxBk = s.fx_breakdown || {};
    const fxEntries = Object.entries(fxBk);
    fxHintEl.textContent = fxEntries.length
      ? `FX simulation mix (auto-synced from holdings): ${fxEntries.map(([c, w]) => `${c.toUpperCase()} ${(Number(w) * 100).toFixed(1)}%`).join(' · ')}`
      : 'FX simulation mix: no FX Reserve holdings yet (defaults to 50% SGD / 50% USD).';
  }
  renderPortfolioRisk();
  renderNavCard();
  renderTxCard();
}

function _fmtUnitVal(navIdr, curr) {
  const c = String(curr || 'IDR').toUpperCase();
  const rate = c === 'IDR' ? 1 : getFxRate(c);
  const val = Number(navIdr || 0) / rate;
  const syms = { IDR: 'Rp ', SGD: 'S$', USD: '$', EUR: '€', GBP: '£', JPY: '¥', CNY: '¥', AUD: 'A$', HKD: 'HK$', CHF: 'CHF ', MYR: 'RM ' };
  const sym = syms[c] || `${c} `;
  const dec = c === 'IDR' ? 2 : (val < 0.1 ? 4 : 2);
  return `${sym}${val.toFixed(dec)}/unit`;
}

function renderNavCard() {
  const data = NAV_DATA;
  if (!data) return;
  const st = data.nav_state || {};
  const snaps = data.snapshots || [];
  const stats = data.stats || {};
  const badge = document.getElementById('navLatestBadge');
  const sub = document.getElementById('navSub');
  const lockBtn = document.getElementById('lockNavBtn');
  const statsRow = document.getElementById('navStatsRow');
  const wrap = document.getElementById('navChartWrap');
  const hover = document.getElementById('navHover');
  const empty = document.getElementById('navEmptyHint');

  if (!st.locked || !snaps.length) {
    badge.textContent = 'Not locked';
    badge.className = 'badge badge-neutral';
    lockBtn.textContent = 'Lock NAV = 100';
    statsRow.style.display = 'none';
    wrap.style.display = 'none';
    hover.style.display = 'none';
    empty.style.display = 'block';
    return;
  }

  const dispCurr = data.currency || CURR;
  const latestNav = stats.latest_nav_selected ?? (dispCurr === 'SGD' ? stats.latest_nav_sgd : stats.latest_nav_idr);
  const totalRet = stats.total_return_selected_pct ?? (dispCurr === 'SGD' ? stats.total_return_sgd_pct : stats.total_return_idr_pct);
  const maxDd = stats.max_dd_selected_pct ?? (dispCurr === 'SGD' ? (stats.max_dd_sgd_pct ?? stats.max_dd_idr_pct) : stats.max_dd_idr_pct);
  const retCls = (totalRet || 0) >= 0 ? 'pnl-pos' : 'pnl-neg';
  badge.textContent = `NAV ${Number(latestNav).toFixed(2)}`;
  badge.className = 'badge ' + ((totalRet || 0) >= 0 ? 'badge-green' : 'badge-red');
  lockBtn.textContent = 'Reset NAV = 100';
  sub.textContent = `Unitized base ${st.base_nav || 100} locked ${st.base_date} · ${snaps.length} daily snapshot${snaps.length === 1 ? '' : 's'}`;
  empty.style.display = 'none';
  statsRow.style.display = 'grid';
  wrap.style.display = 'block';
  hover.style.display = 'block';

  const latestNavIdr = Number(snaps[snaps.length - 1]?.nav_idr ?? st.base_nav ?? 100);
  const unitPriceStr = _fmtUnitVal(latestNavIdr, dispCurr);
  statsRow.innerHTML = `
    <div class="stat-chip"><div class="stat-chip-label">NAV Index (${dispCurr})</div><div class="stat-chip-val">${Number(latestNav).toFixed(2)}</div><div class="muted" style="font-size:10.5px;margin-top:2px;">${unitPriceStr}</div></div>
    <div class="stat-chip"><div class="stat-chip-label">Total Return</div><div class="stat-chip-val ${retCls}">${(totalRet || 0) >= 0 ? '+' : ''}${Number(totalRet || 0).toFixed(2)}%</div></div>
    <div class="stat-chip"><div class="stat-chip-label">Max DD</div><div class="stat-chip-val pnl-neg">${Number(maxDd || 0).toFixed(2)}%</div></div>
    <div class="stat-chip"><div class="stat-chip-label">Total Units</div><div class="stat-chip-val">${Math.round(Number(st.total_units || 0)).toLocaleString()}</div><div class="muted" style="font-size:10.5px;margin-top:2px;">Base Rp ${Number(st.base_nav || 100).toFixed(0)}</div></div>`;

  const dates = snaps.map(x => x.date);
  const vals = snaps.map(x => Number(x.nav_selected ?? (dispCurr === 'SGD' ? x.nav_sgd : x.nav_idr)));
  const idrVals = snaps.map(x => Number(x.nav_idr ?? st.base_nav ?? 100));
  hover.textContent = `${dates[dates.length - 1]} · Index ${vals[vals.length - 1].toFixed(2)} (${dispCurr}) · ${unitPriceStr}`;
  requestAnimationFrame(() => {
    drawLineChart(document.getElementById('navCanvas'), {
      dates,
      height: 195,
      fillFirst: true,
      yFmt: v => v.toFixed(1),
      hoverEl: hover,
      onHover: i => {
        const ret = ((vals[i] / (st.base_nav || 100)) - 1) * 100;
        return `<strong>${escHtml(dates[i])}</strong> · Index <strong>${vals[i].toFixed(2)}</strong> (<span class="${ret >= 0 ? 'pnl-pos' : 'pnl-neg'}">${ret >= 0 ? '+' : ''}${ret.toFixed(2)}%</span>) · ${_fmtUnitVal(idrVals[i], dispCurr)}`;
      },
      series: [{ name: 'Portfolio NAV', values: vals, color: '#2563eb', width: 2.3 }]
    });
  });
}

function renderTxCard() {
  const data = TX_DATA;
  const body = document.getElementById('txBody');
  const sub = document.getElementById('txSummarySub');
  const strip = document.getElementById('txStatsStrip');
  if (!data || !body) return;
  const txs = data.transactions || [];
  const sum = data.summary || {};
  const fAmt = v => fmtIdrInCurr(v, CURR);

  if (!txs.length) {
    sub.textContent = 'No transactions logged yet';
    strip.style.display = 'none';
    body.innerHTML = `<tr><td colspan="4" style="text-align:center;color:var(--text-soft);padding:16px 8px;">Tap <strong>+ Log Tx</strong> to record deposits, withdrawals, buys, sells, or dividends.</td></tr>`;
    return;
  }

  sub.textContent = `${sum.tx_count} recorded transaction${sum.tx_count === 1 ? '' : 's'}`;
  strip.style.display = 'grid';
  strip.innerHTML = `
    <div class="stat-chip"><div class="stat-chip-label">Net Invested</div><div class="stat-chip-val">${fAmt(sum.net_invested_idr)}</div></div>
    <div class="stat-chip"><div class="stat-chip-label">Deposits</div><div class="stat-chip-val pnl-pos">${fAmt(sum.total_deposits_idr)}</div></div>
    <div class="stat-chip"><div class="stat-chip-label">Dividends</div><div class="stat-chip-val pnl-pos">${fAmt(sum.total_dividends_idr)}</div></div>
    <div class="stat-chip"><div class="stat-chip-label">Fees</div><div class="stat-chip-val">${fAmt(sum.total_fees_idr)}</div></div>`;

  body.innerHTML = txs.map(t => {
    const cls = (t.tx_type === 'DEPOSIT' || t.tx_type === 'DIVIDEND') ? 'badge-green' : t.tx_type === 'WITHDRAW' ? 'badge-red' : 'badge-blue';
    const ud = Number(t.unit_delta || 0);
    const navMeta = Math.abs(ud) >= 0.01 ? ` · NAV ${ud > 0 ? '+' : ''}${Math.round(ud).toLocaleString()} units` : '';
    const qd = Number(t.qty_delta || 0);
    const qtyMeta = (t.holding_id && Math.abs(qd) > 0 && t.sleeve !== 'cash_idr') ? ` (${qd > 0 ? '+' : ''}${qd.toLocaleString(undefined, { maximumFractionDigits: 4 })})` : '';
    return `<tr>
      <td><strong>${escHtml(t.tx_date)}</strong><br/><span class="badge ${cls}" style="margin-top:2px;">${escHtml(t.tx_type)}</span></td>
      <td>${escHtml(t.symbol || t.sleeve)}${escHtml(qtyMeta)}<div class="holding-meta">${escHtml(t.notes || t.sleeve)}${escHtml(navMeta)}</div></td>
      <td class="num"><strong>${fAmt(t.amount_idr)}</strong>${t.fee_idr > 0 ? `<div class="holding-meta">fee ${fAmt(t.fee_idr)}</div>` : ''}</td>
      <td class="num"><button class="icon-btn icon-btn-sm icon-btn-danger" data-del-tx="${t.id}" aria-label="Delete transaction">${ICON_TRASH}</button></td>
    </tr>`;
  }).join('');
}

async function refreshNavAndTx() {
  const [nav, tx] = await Promise.all([
    api(`/api/v1/portfolio/nav?currency=${encodeURIComponent(CURR)}`),
    api('/api/v1/transactions')
  ]);
  NAV_DATA = nav;
  TX_DATA = tx;
  renderNavCard();
  renderTxCard();
}

const SLEEVE_LABELS_UI = {
  cash_idr: 'IDR Cash / Deposito',
  fx_reserve: 'FX Reserve (Multi-Currency)',
  gold_bars: 'Gold (Antam / Physical / Digital)',
  rdpu: 'RDPU (Money Market)',
  corp_rdpt: 'RDPT (Fixed Income)',
  gov_bonds: 'Gov Bonds (SBN / ORI / FR)',
  idx_equity: 'IDX Stocks',
  us_equity: 'US / Global ETFs'
};

function updateTargetTotal() {
  let tot = 0;
  document.querySelectorAll('[data-target-sleeve]').forEach(inp => { tot += Math.max(0, Number(inp.value) || 0); });
  const el = document.getElementById('targetTotalPct');
  el.textContent = `${tot.toFixed(1)}%`;
  el.style.color = Math.abs(tot - 100) < 0.2 ? 'var(--green)' : 'var(--amber)';
}

function openTargetModal() {
  const tw = PORTFOLIO_DATA?.settings?.target_weights || {};
  const wrap = document.getElementById('targetInputsWrap');
  wrap.innerHTML = Object.keys(SLEEVE_LABELS_UI).map(s => `
    <div class="fld-group" style="margin-bottom:0;">
      <label class="fld" for="tw_${s}">${escHtml(SLEEVE_LABELS_UI[s])} (%)</label>
      <input type="number" id="tw_${s}" data-target-sleeve="${s}" min="0" max="100" step="0.5" value="${((Number(tw[s] || 0)) * 100).toFixed(1)}" />
    </div>`).join('');
  wrap.querySelectorAll('[data-target-sleeve]').forEach(inp => inp.addEventListener('input', updateTargetTotal));
  updateTargetTotal();
  document.getElementById('targetModal').classList.add('open');
}

function syncLlmProviderUI() {
  const prov = document.getElementById('llmProvider').value;
  document.getElementById('llmBaseUrlGroup').style.display = prov === 'openai' ? 'block' : 'none';
  const modelEl = document.getElementById('llmModel');
  if (prov === 'openai') modelEl.placeholder = 'e.g. gpt-4o-mini or gpt-4o';
  else if (prov === 'gemini') modelEl.placeholder = 'e.g. gemini-2.5-flash or gemini-2.5-pro';
  else modelEl.placeholder = 'e.g. deepseek/deepseek-v4-flash';
}

async function openCopilotSettingsModal() {
  try {
    const st = await api('/api/v1/agent/settings');
    document.getElementById('llmProvider').value = st.provider_setting || 'openrouter';
    document.getElementById('llmModel').value = st.model || '';
    document.getElementById('llmBaseUrl').value = st.base_url_setting || '';
    document.getElementById('llmApiKey').value = '';
    document.getElementById('llmClearKey').checked = false;
    const hint = st.key_preview
      ? `(current: ${st.key_preview})`
      : '(no key configured)';
    document.getElementById('llmKeyHint').textContent = hint;
    document.getElementById('llmBraveApiKey').value = '';
    document.getElementById('llmClearBraveKey').checked = false;
    document.getElementById('llmBraveKeyHint').textContent = st.brave_key_preview
      ? `(current: ${st.brave_key_preview})`
      : '(disabled — no key)';
    syncLlmProviderUI();
    document.getElementById('copilotSettingsModal').classList.add('open');
  } catch (err) {
    showToast(err.message, 'err');
  }
}

const SLEEVE_DEFAULT_UNIT = {
  cash_idr: 'idr',
  fx_reserve: 'sgd',
  gold_bars: 'gram',
  rdpu: 'unit',
  corp_rdpt: 'unit',
  gov_bonds: 'unit',
  idx_equity: 'share',
  us_equity: 'share'
};

const EXTRA_FX_PRESETS = ['EUR', 'AUD', 'JPY', 'GBP', 'CHF', 'MYR', 'CNY', 'HKD'];
let LAST_AUTO_HOLDING_NAME = '';
let HOLDING_PRICE_MAP = {};

function getHoldingSymbolOptions(sleeve) {
  const cats = (PRICES_DATA && PRICES_DATA.categories) || [];
  const byKey = {};
  cats.forEach(c => { byKey[c.key] = c.items || []; });

  if (sleeve === 'rdpu') {
    return (byKey.rdpu || []).map(it => ({
      symbol: String(it.symbol),
      name: String(it.name || it.symbol).replace(/\s*\([^)]*\)\s*$/, '').trim() || String(it.symbol),
      label: `${it.name} · ${it.symbol}`,
      price: it.latest_price,
      priceUnit: 'unit'
    }));
  }
  if (sleeve === 'corp_rdpt') {
    return (byKey.corp_rdpt || []).map(it => ({
      symbol: String(it.symbol),
      name: String(it.name || it.symbol).replace(/\s*\([^)]*\)\s*$/, '').trim() || String(it.symbol),
      label: `${it.name} · ${it.symbol}`,
      price: it.latest_price,
      priceUnit: 'unit'
    }));
  }
  if (sleeve === 'idx_equity') {
    return (byKey.idx_stocks || [])
      .filter(it => it.key !== 'idx_jkse' && it.symbol !== '^JKSE')
      .map(it => ({
        symbol: String(it.symbol),
        name: it.sub && !/yahoo/i.test(it.sub) ? `${it.sub} (${it.symbol.replace(/\.JK$/i, '')})` : String(it.name || it.symbol),
        label: `${it.sub && !/yahoo/i.test(it.sub) ? it.sub + ' · ' : ''}${it.symbol}`,
        price: it.latest_price,
        priceUnit: 'share'
      }));
  }
  if (sleeve === 'us_equity') {
    return (byKey.us_etfs || []).map(it => ({
      symbol: String(it.symbol),
      name: String(it.name || it.symbol),
      label: `${it.name} · ${it.symbol}`,
      price: it.latest_price,
      priceUnit: 'share'
    }));
  }
  if (sleeve === 'fx_reserve') {
    const out = [];
    const seen = new Set();
    (byKey.forex || []).forEach(it => {
      const code = String(it.symbol || '').toUpperCase().replace('/IDR', '').trim();
      if (!code || seen.has(code)) return;
      seen.add(code);
      out.push({
        symbol: code,
        name: `${code} Cash / Deposit`,
        label: `${it.name} · ${code}`,
        price: it.latest_price,
        priceUnit: code.toLowerCase(),
        unit: code.toLowerCase()
      });
    });
    EXTRA_FX_PRESETS.forEach(code => {
      if (seen.has(code)) return;
      out.push({
        symbol: code,
        name: `${code} Cash / Deposit`,
        label: `${code} / IDR (auto ECB FX) · ${code}`,
        price: null,
        unit: code.toLowerCase()
      });
    });
    return out;
  }
  if (sleeve === 'gold_bars') {
    const antam = (byKey.gold || []).find(it => it.key === 'gold_antam_idr');
    return [{
      symbol: 'GOLD_ANTAM',
      name: 'Antam Gold Bars',
      label: 'Antam Gold Bars · GOLD_ANTAM',
      price: antam ? antam.latest_price : null,
      priceUnit: 'gram'
    }];
  }
  if (sleeve === 'gov_bonds') {
    return [
      { symbol: 'RD13', name: 'ABF Indonesia Bond Index Fund (SBN)', label: 'ABF Indonesia Bond Index (SBN proxy) · RD13', price: null, priceUnit: 'unit' }
    ];
  }
  if (sleeve === 'cash_idr') {
    return [
      { symbol: 'IDR', name: 'IDR Cash / Deposito', label: 'IDR Cash / Deposito · IDR', price: 1, priceUnit: 'idr' }
    ];
  }
  return [];
}

function populateHoldingSymbolSelect(sleeve, preferredSymbol = '', isExisting = false) {
  const sel = document.getElementById('hSymbolSelect');
  const inp = document.getElementById('hSymbol');
  const nameEl = document.getElementById('hName');
  const opts = getHoldingSymbolOptions(sleeve);
  HOLDING_PRICE_MAP = {};
  opts.forEach(o => { HOLDING_PRICE_MAP[o.symbol.toUpperCase()] = o; });

  sel.innerHTML = opts.map(o => `<option value="${escHtml(o.symbol)}">${escHtml(o.label)}</option>`).join('')
    + '<option value="__custom__">Custom / unlisted symbol…</option>';

  const prefU = (preferredSymbol || '').trim().toUpperCase();
  const matched = opts.find(o => o.symbol.toUpperCase() === prefU || (sleeve === 'idx_equity' && o.symbol.toUpperCase() === `${prefU}.JK`));

  if (matched) {
    sel.value = matched.symbol;
    inp.value = matched.symbol;
    inp.style.display = 'none';
    if (!isExisting && (!nameEl.value.trim() || nameEl.value.trim() === LAST_AUTO_HOLDING_NAME)) {
      nameEl.value = matched.name;
      LAST_AUTO_HOLDING_NAME = matched.name;
    }
    if (sleeve === 'fx_reserve' && matched.unit) {
      document.getElementById('hUnit').value = matched.unit;
    }
  } else if (preferredSymbol) {
    sel.value = '__custom__';
    inp.value = preferredSymbol;
    inp.style.display = 'block';
  } else if (opts.length) {
    sel.value = opts[0].symbol;
    inp.value = opts[0].symbol;
    inp.style.display = 'none';
    if (!nameEl.value.trim() || nameEl.value.trim() === LAST_AUTO_HOLDING_NAME) {
      nameEl.value = opts[0].name;
      LAST_AUTO_HOLDING_NAME = opts[0].name;
    }
    if (sleeve === 'fx_reserve' && opts[0].unit) {
      document.getElementById('hUnit').value = opts[0].unit;
    }
  } else {
    sel.value = '__custom__';
    inp.value = '';
    inp.style.display = 'block';
  }
}

function handleHoldingSymbolSelectChange() {
  const sel = document.getElementById('hSymbolSelect');
  const inp = document.getElementById('hSymbol');
  const nameEl = document.getElementById('hName');
  const sleeve = document.getElementById('hSleeve').value;
  if (sel.value === '__custom__') {
    inp.style.display = 'block';
    inp.value = '';
    inp.focus();
  } else {
    inp.style.display = 'none';
    inp.value = sel.value;
    const meta = HOLDING_PRICE_MAP[sel.value.toUpperCase()];
    if (meta) {
      if (!nameEl.value.trim() || nameEl.value.trim() === LAST_AUTO_HOLDING_NAME) {
        nameEl.value = meta.name;
        LAST_AUTO_HOLDING_NAME = meta.name;
      }
      if (sleeve === 'fx_reserve' && meta.unit) {
        document.getElementById('hUnit').value = meta.unit;
      }
    }
  }
  updateCostHint();
}

function syncHoldingUnitForSleeve(forceDefault = false) {
  const sleeve = document.getElementById('hSleeve').value;
  const unitSel = document.getElementById('hUnit');
  const isStock = sleeve === 'idx_equity' || sleeve === 'us_equity';
  if (isStock) {
    unitSel.value = 'share';
    unitSel.disabled = true;
  } else {
    unitSel.disabled = false;
    if (forceDefault && SLEEVE_DEFAULT_UNIT[sleeve]) {
      unitSel.value = SLEEVE_DEFAULT_UNIT[sleeve];
    }
  }
  if (forceDefault) {
    LAST_AUTO_HOLDING_NAME = '';
    document.getElementById('hName').value = '';
    populateHoldingSymbolSelect(sleeve, '', false);
  }
  updateCostHint();
}

async function openHoldingModal(existing = null) {
  if (!PRICES_DATA) {
    try { PRICES_DATA = await api('/api/v1/prices'); } catch (_) {}
  }
  LAST_AUTO_HOLDING_NAME = '';
  document.getElementById('holdingModalTitle').textContent = existing ? 'Edit Holding' : 'Add Holding';
  document.getElementById('hId').value = existing ? String(existing.id) : '';
  const sleeve = existing ? existing.sleeve : 'idx_equity';
  document.getElementById('hSleeve').value = sleeve;
  document.getElementById('hName').value = existing ? existing.name : '';
  document.getElementById('hPlatform').value = existing ? existing.platform : (sleeve === 'idx_equity' ? 'Brokerage' : 'Bareksa');
  const isLegacyLot = existing && existing.unit_type === 'lot';
  document.getElementById('hQty').value = existing ? (isLegacyLot ? existing.quantity * 100 : existing.quantity) : (sleeve === 'idx_equity' ? 100 : 1);
  document.getElementById('hUnit').value = existing ? (isLegacyLot ? 'share' : existing.unit_type) : (SLEEVE_DEFAULT_UNIT[sleeve] || 'share');
  document.getElementById('hCost').value = existing ? existing.avg_cost_idr : 0;
  document.getElementById('hManualPrice').value = (existing && existing.manual_price_idr != null) ? existing.manual_price_idr : '';
  populateHoldingSymbolSelect(sleeve, existing ? existing.symbol : '', !!existing);
  syncHoldingUnitForSleeve(false);
  document.getElementById('holdingModal').classList.add('open');
}

function updateCostHint() {
  const sleeve = document.getElementById('hSleeve').value;
  const unit = document.getElementById('hUnit').value;
  const sym = (document.getElementById('hSymbol').value || '').trim().toUpperCase();
  const meta = HOLDING_PRICE_MAP[sym];
  const qtyLbl = document.getElementById('hQtyLabel');
  const costLbl = document.getElementById('hCostLabel');
  const hint = document.getElementById('hUnitHint');
  const fxUnits = ['sgd', 'usd', 'eur', 'aud', 'jpy', 'gbp', 'chf', 'myr', 'cny', 'hkd'];

  let baseHint = '';
  if (unit === 'share') {
    qtyLbl.textContent = 'Shares';
    costLbl.textContent = 'Average Buy Price per Share (IDR, optional)';
    baseHint = sleeve === 'idx_equity'
      ? 'Entered per share — 1 IDX lot = 100 shares (e.g. 5 lots = 500 shares).'
      : 'Entered per share — fractional shares supported (e.g. 1.5). Add ticker in Markets → Track for live price.';
  } else if (unit === 'unit') {
    qtyLbl.textContent = 'Units (UP)';
    costLbl.textContent = 'Average Buy NAV per Unit (IDR, optional)';
    baseHint = 'Recommended for RDPU/RDPT funds — decimals supported (e.g. 1234.5678). Live daily NAV updates your value automatically.';
  } else if (unit === 'gram') {
    qtyLbl.textContent = 'Grams';
    costLbl.textContent = 'Average Buy Price per Gram (IDR, optional)';
    baseHint = 'Physical or digital gold tracked in grams against Antam IDR/gram price.';
  } else if (unit === 'idr') {
    qtyLbl.textContent = 'Amount (IDR)';
    costLbl.textContent = 'Cost Multiplier (leave 0 for direct IDR face value)';
    baseHint = 'Direct IDR amount — best for cash, deposits, or fixed-value retail bonds held to maturity.';
  } else if (fxUnits.includes(unit)) {
    qtyLbl.textContent = `Amount (${unit.toUpperCase()})`;
    costLbl.textContent = `Average Buy FX Rate (IDR per 1 ${unit.toUpperCase()}, optional)`;
    baseHint = `Valued daily using live ${unit.toUpperCase()}/IDR rate from Markets → Forex.`;
  } else {
    qtyLbl.textContent = 'Quantity';
    costLbl.textContent = 'Average Buy Price per Unit (IDR, optional)';
  }
  const pxNote = (meta && meta.price != null && unit !== 'idr')
    ? ` Live price: Rp ${Number(meta.price).toLocaleString(undefined, { maximumFractionDigits: 2 })}/${meta.priceUnit || unit}.`
    : '';
  hint.textContent = baseHint + pxNote;
}

/* ---------- Copilot Chat Sessions & SSE Streaming ---------- */
function renderSessionsSelect() {
  const sel = document.getElementById('sessionSelect');
  sel.innerHTML = SESSIONS.length
    ? SESSIONS.map(s => `<option value="${s.id}" ${s.id === ACTIVE_SESSION_ID ? 'selected' : ''}>${escHtml(s.title)}</option>`).join('')
    : '<option value="">New Portfolio Chat</option>';
}

function renderWelcomeState(feed) {
  const wrap = document.createElement('div');
  wrap.className = 'welcome-card';
  wrap.innerHTML = `
    <img src="./icons/icon-192.png?v=3" alt="Kuratha" class="welcome-icon" />
    <h2>Portfolio Copilot</h2>
    <p>Run real historical backtests (1998, 2008, 2010–2026), dual-engine Monte Carlo forecasts, correlation checks, and update holdings using your exact bank rates.</p>
    <div class="prompt-grid">
      ${QUICK_PROMPTS.map((q, idx) => `
        <button class="prompt-tile" data-welcome-prompt="${idx}">
          <strong>${escHtml(q.title)}</strong>
          <span>${escHtml(q.desc)}</span>
        </button>`).join('')}
    </div>
    <p class="muted" style="font-size:11px;margin-top:12px;">Analytics &amp; portfolio tracking only — not licensed financial advice. AI replies come from your configured BYOK provider.</p>`;
  wrap.querySelectorAll('[data-welcome-prompt]').forEach(btn => {
    btn.addEventListener('click', () => {
      const q = QUICK_PROMPTS[Number(btn.dataset.welcomePrompt)];
      if (q) sendChatMessage(q.prompt);
    });
  });
  feed.appendChild(wrap);
}

function buildThinkingBox(reasoning, tokens = 0, startOpen = false) {
  const details = document.createElement('details');
  details.className = 'thinking-box';
  if (startOpen) details.open = true;
  const summary = document.createElement('summary');
  const label = document.createElement('span');
  label.textContent = 'Thought process';
  summary.appendChild(label);
  const tokSpan = document.createElement('span');
  tokSpan.className = 'thinking-tokens';
  tokSpan.textContent = tokens > 0 ? `${Number(tokens).toLocaleString()} tokens` : '';
  summary.appendChild(tokSpan);
  const body = document.createElement('div');
  body.className = 'thinking-content';
  body.textContent = reasoning || '';
  details.appendChild(summary);
  details.appendChild(body);
  return { details, tokSpan, body };
}

const ICON_COPY = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/></svg>';
const ICON_CHECK = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>';
const ICON_RETRY = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/></svg>';

async function _copyTextToClipboard(text) {
  const str = String(text || '');
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(str);
      return true;
    }
  } catch {}
  try {
    const ta = document.createElement('textarea');
    ta.value = str;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;left:-9999px;top:-9999px;opacity:0;';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

function _buildMsgActions(role, rawText) {
  const bar = document.createElement('div');
  bar.className = `msg-actions msg-actions-${role}`;

  const copyBtn = document.createElement('button');
  copyBtn.type = 'button';
  copyBtn.className = 'msg-act-btn';
  copyBtn.title = 'Copy message';
  copyBtn.innerHTML = `${ICON_COPY}<span>Copy</span>`;
  copyBtn.addEventListener('click', async () => {
    const ok = await _copyTextToClipboard(rawText);
    if (ok) {
      copyBtn.innerHTML = `${ICON_CHECK}<span>Copied</span>`;
      showToast('Copied to clipboard');
      setTimeout(() => { copyBtn.innerHTML = `${ICON_COPY}<span>Copy</span>`; }, 1600);
    } else {
      showToast('Could not copy text', 'err');
    }
  });
  bar.appendChild(copyBtn);

  if (role === 'user') {
    const retryBtn = document.createElement('button');
    retryBtn.type = 'button';
    retryBtn.className = 'msg-act-btn';
    retryBtn.title = 'Retry this prompt';
    retryBtn.innerHTML = `${ICON_RETRY}<span>Retry</span>`;
    retryBtn.addEventListener('click', () => {
      if (IS_SENDING) { showToast('Wait for current response or tap Stop', 'info'); return; }
      sendChatMessage(rawText);
    });
    bar.appendChild(retryBtn);
  }
  return bar;
}

function appendChatBubble(role, content, toolCalls = [], charts = [], reasoning = '', reasoningTokens = 0) {
  const feed = document.getElementById('chat-feed');
  const welcome = feed.querySelector('.welcome-card');
  if (welcome) welcome.remove();

  const div = document.createElement('div');
  div.className = `msg msg-${role}`;
  if (role === 'user') {
    div.textContent = content;
  } else {
    if (reasoning && reasoning.trim()) {
      const tb = buildThinkingBox(reasoning, reasoningTokens, false);
      div.appendChild(tb.details);
    }
    if (toolCalls && toolCalls.length) {
      const tp = document.createElement('div');
      tp.className = 'tool-pills';
      tp.innerHTML = toolCalls.map(t => `<span class="tool-pill">${escHtml(t.name)}</span>`).join('');
      div.appendChild(tp);
    }
    const body = document.createElement('div');
    body.innerHTML = renderMarkdown(content);
    div.appendChild(body);
    (charts || []).forEach(ch => renderInlineChart(div, ch));
  }
  feed.appendChild(div);
  if (content && String(content).trim()) {
    feed.appendChild(_buildMsgActions(role, content));
  }
  feed.scrollTop = feed.scrollHeight;
  return div;
}

async function loadSessionMessages(sid) {
  const feed = document.getElementById('chat-feed');
  feed.innerHTML = '';
  if (!sid) {
    renderWelcomeState(feed);
    return;
  }
  try {
    const data = await api(`/api/v1/agent/sessions/${sid}`);
    if (!data.messages.length) {
      renderWelcomeState(feed);
    } else {
      data.messages.forEach(m => appendChatBubble(m.role, m.content, m.tool_calls, m.charts, m.reasoning, m.reasoning_tokens));
    }
    if (data.active_job && data.active_job.status === 'running' && !IS_SENDING) {
      attachToBackgroundJob(sid, 0);
    }
  } catch (err) {
    renderWelcomeState(feed);
    showToast(err.message, 'err');
  }
}

function processSseChunk(rawChunk, ctx) {
  const lines = rawChunk.split('\n');
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (line.startsWith('id:')) {
      const parsedId = Number(line.slice(3).trim());
      if (Number.isFinite(parsedId)) ctx.lastEventId = parsedId;
      continue;
    }
    if (!line.startsWith('data:')) continue;
    let ev;
    try {
      ev = JSON.parse(line.slice(5).trim());
    } catch {
      continue;
    }
    if (ev.type === 'session') {
      ACTIVE_SESSION_ID = ev.session_id;
    } else if (ev.type === 'status') {
      ctx.statusText.textContent = ev.message;
    } else if (ev.type === 'thinking') {
      if (!ctx.thinkingBox) {
        ctx.thinkingBox = buildThinkingBox('', 0, true);
        ctx.liveDiv.insertBefore(ctx.thinkingBox.details, ctx.liveTools);
      }
      ctx.thinkingChunks.push(ev.text || '');
      ctx.thinkingBox.body.textContent = ctx.thinkingChunks.join('\n\n---\n\n');
      const totTok = Number(ev.total_tokens || 0);
      ctx.thinkingBox.tokSpan.textContent = totTok > 0 ? `${totTok.toLocaleString()} tokens` : '';
      const feed = document.getElementById('chat-feed');
      feed.scrollTop = feed.scrollHeight;
    } else if (ev.type === 'tool_start') {
      ctx.statusText.textContent = `Running ${ev.name}...`;
      const sp = document.createElement('span');
      sp.className = 'tool-pill';
      sp.textContent = ev.name;
      ctx.liveTools.appendChild(sp);
    } else if (ev.type === 'chart') {
      ctx.streamedCharts.push(ev.chart);
    } else if (ev.type === 'portfolio_updated') {
      Promise.all([
        api('/api/v1/portfolio'),
        api(`/api/v1/portfolio/risk?currency=${encodeURIComponent(CURR)}`),
        api('/api/v1/prices')
      ]).then(([p, r, pr]) => {
        PORTFOLIO_DATA = p;
        PORTFOLIO_RISK_DATA = r;
        PRICES_DATA = pr;
        syncCurrencySelect();
        renderPortfolioLedger();
        refreshNavAndTx();
        if (ACTIVE_NAV === 'prices') renderPricesTab();
        showToast('Portfolio updated by Copilot');
      }).catch(() => {});
    } else if (ev.type === 'message') {
      ctx.finished = true;
      ctx.liveStatus.remove();
      if (ctx.thinkingBox) {
        ctx.thinkingBox.details.open = false;
      } else if (ev.message.reasoning && ev.message.reasoning.trim()) {
        const tb = buildThinkingBox(ev.message.reasoning, ev.message.reasoning_tokens, false);
        ctx.liveDiv.insertBefore(tb.details, ctx.liveTools);
      }
      ctx.liveBody.innerHTML = renderMarkdown(ev.message.content);
      (ev.message.charts || ctx.streamedCharts).forEach(ch => renderInlineChart(ctx.liveDiv, ch));
      if (ev.message.content && String(ev.message.content).trim() && !ctx.actionsAdded) {
        ctx.actionsAdded = true;
        ctx.liveDiv.insertAdjacentElement('afterend', _buildMsgActions('assistant', ev.message.content));
      }
    } else if (ev.type === 'done' || ev.type === 'stopped') {
      ctx.finished = true;
      if (ev.type === 'stopped') {
        ctx.liveStatus.remove();
        if (!ctx.liveBody.textContent.trim()) {
          ctx.liveBody.innerHTML = '<div class="muted" style="font-size:12px;margin-top:6px;"><em>Stopped by user.</em></div>';
        }
      }
    } else if (ev.type === 'error') {
      ctx.finished = true;
      ctx.liveStatus.remove();
      ctx.liveBody.innerHTML = `<div class="callout callout-amber"><div><strong>Copilot Notice:</strong> ${escHtml(ev.message)}</div></div>`;
    }
  }
}

function stopChatGeneration() {
  USER_STOPPED = true;
  const hdrs = { 'Content-Type': 'application/json' };
  if (PIN_TOKEN) hdrs['X-Pin-Token'] = PIN_TOKEN;
  const stopUrl = ACTIVE_SESSION_ID
    ? `/api/v1/agent/sessions/${ACTIVE_SESSION_ID}/stop`
    : '/api/v1/agent/stop-all';
  fetch(stopUrl, { method: 'POST', headers: hdrs }).catch(() => {});
  if (ACTIVE_CHAT_ABORT) {
    ACTIVE_CHAT_ABORT.abort();
    ACTIVE_CHAT_ABORT = null;
  }
}

function _createLiveAssistantBubble(initialStatus = 'Starting Copilot...') {
  const feed = document.getElementById('chat-feed');
  const liveDiv = document.createElement('div');
  liveDiv.className = 'msg msg-assistant';
  const liveTools = document.createElement('div');
  liveTools.className = 'tool-pills';
  const liveStatus = document.createElement('div');
  liveStatus.className = 'thinking-row';
  const dot = document.createElement('span');
  dot.className = 'pulse-dot';
  const statusText = document.createElement('span');
  statusText.textContent = initialStatus;
  liveStatus.appendChild(dot);
  liveStatus.appendChild(statusText);
  const liveBody = document.createElement('div');
  liveDiv.appendChild(liveTools);
  liveDiv.appendChild(liveStatus);
  liveDiv.appendChild(liveBody);
  feed.appendChild(liveDiv);
  feed.scrollTop = feed.scrollHeight;
  return { liveDiv, liveTools, liveStatus, statusText, liveBody, streamedCharts: [], thinkingBox: null, thinkingChunks: [], lastEventId: -1, finished: false };
}

async function _readSseResponse(res, streamCtx) {
  const feed = document.getElementById('chat-feed');
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    const parts = buf.split('\n\n');
    buf = parts.pop() || '';
    for (const chunk of parts) {
      processSseChunk(chunk, streamCtx);
      feed.scrollTop = feed.scrollHeight;
    }
  }
  if (buf.trim()) processSseChunk(buf, streamCtx);
}

async function _waitForVisibleAndDelay(ms) {
  if (document.hidden) {
    await new Promise(resolve => {
      const onVis = () => {
        if (!document.hidden) {
          document.removeEventListener('visibilitychange', onVis);
          resolve();
        }
      };
      document.addEventListener('visibilitychange', onVis);
    });
  }
  await new Promise(r => setTimeout(r, ms));
}

async function _runStreamWithAutoReconnect(initialFetcher, streamCtx) {
  const feed = document.getElementById('chat-feed');
  const sendBtn = document.getElementById('chatSendBtn');
  const stopBtn = document.getElementById('chatStopBtn');
  IS_SENDING = true;
  USER_STOPPED = false;
  sendBtn.disabled = true;
  sendBtn.style.display = 'none';
  if (stopBtn) stopBtn.style.display = 'inline-flex';

  let attempt = 0;
  let useInitial = true;
  try {
    while (!streamCtx.finished && !USER_STOPPED) {
      ACTIVE_CHAT_ABORT = new AbortController();
      try {
        const res = useInitial
          ? await initialFetcher(ACTIVE_CHAT_ABORT.signal)
          : await (async () => {
              const hdrs = {};
              if (PIN_TOKEN) hdrs['X-Pin-Token'] = PIN_TOKEN;
              const nextAfter = streamCtx.lastEventId >= 0 ? streamCtx.lastEventId + 1 : 0;
              return fetch(`/api/v1/agent/sessions/${ACTIVE_SESSION_ID}/stream?after=${nextAfter}`, {
                method: 'GET',
                headers: hdrs,
                signal: ACTIVE_CHAT_ABORT.signal
              });
            })();
        useInitial = false;

        if (res.status === 401) {
          const err = await res.json().catch(() => ({ detail: '' }));
          if (String(err.detail || '').toLowerCase().includes('pin')) {
            PIN_TOKEN = '';
            PIN_ENABLED = true;
            showPinLockOverlay();
            return;
          }
          if (PIN_ENABLED) showPinLockOverlay();
          return;
        }
        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: res.statusText }));
          throw new Error(err.detail || 'Chat request failed');
        }
        await _readSseResponse(res, streamCtx);
        if (USER_STOPPED) {
          streamCtx.finished = true;
          streamCtx.liveStatus.remove();
          if (!streamCtx.liveBody.textContent.trim()) {
            streamCtx.liveBody.innerHTML = '<div class="muted" style="font-size:12px;margin-top:6px;"><em>Stopped by user.</em></div>';
          }
          showToast('Copilot stopped', 'info');
          break;
        }
        if (streamCtx.finished) break;
        if (ACTIVE_SESSION_ID) {
          const sessData = await api(`/api/v1/agent/sessions/${ACTIVE_SESSION_ID}`);
          if (!sessData.active_job) {
            streamCtx.finished = true;
            await loadSessionMessages(ACTIVE_SESSION_ID);
            break;
          }
        }
      } catch (err) {
        if (USER_STOPPED || (err && err.name === 'AbortError')) {
          streamCtx.liveStatus.remove();
          const note = document.createElement('div');
          note.className = 'muted';
          note.style.cssText = 'font-size:12px;margin-top:6px;';
          note.innerHTML = '<em>Stopped by user.</em>';
          streamCtx.liveBody.appendChild(note);
          showToast('Copilot stopped', 'info');
          break;
        }
        attempt += 1;
        if (!ACTIVE_SESSION_ID || attempt > 20) {
          streamCtx.liveStatus.remove();
          streamCtx.liveBody.innerHTML = `<div class="callout callout-amber"><div><strong>Connection paused:</strong> Copilot may still finish in the background — refresh this chat in a moment.</div></div>`;
          break;
        }
        streamCtx.statusText.textContent = 'Running in background · reconnecting...';
        await _waitForVisibleAndDelay(Math.min(4000, 700 * attempt));
        if (USER_STOPPED) break;
        try {
          const sessData = await api(`/api/v1/agent/sessions/${ACTIVE_SESSION_ID}`);
          if (!sessData.active_job) {
            streamCtx.finished = true;
            await loadSessionMessages(ACTIVE_SESSION_ID);
            break;
          }
        } catch {}
      }
    }
    SESSIONS = (await api('/api/v1/agent/sessions')).sessions;
    renderSessionsSelect();
  } finally {
    IS_SENDING = false;
    USER_STOPPED = false;
    ACTIVE_CHAT_ABORT = null;
    sendBtn.disabled = false;
    sendBtn.style.display = 'inline-flex';
    if (stopBtn) stopBtn.style.display = 'none';
    feed.scrollTop = feed.scrollHeight;
  }
}

async function attachToBackgroundJob(sid, after = 0) {
  if (IS_SENDING || !sid) return;
  ACTIVE_SESSION_ID = sid;
  const streamCtx = _createLiveAssistantBubble('Resuming background Copilot run...');
  streamCtx.lastEventId = after - 1;
  await _runStreamWithAutoReconnect(
    signal => {
      const hdrs = {};
      if (PIN_TOKEN) hdrs['X-Pin-Token'] = PIN_TOKEN;
      return fetch(`/api/v1/agent/sessions/${sid}/stream?after=${after}`, { method: 'GET', headers: hdrs, signal });
    },
    streamCtx
  );
}

async function sendChatMessage(text) {
  const msg = (text || '').trim();
  if (!msg || IS_SENDING) return;
  appendChatBubble('user', msg);
  const streamCtx = _createLiveAssistantBubble('Starting Copilot...');
  await _runStreamWithAutoReconnect(
    signal => {
      const chatHeaders = { 'Content-Type': 'application/json' };
      if (PIN_TOKEN) chatHeaders['X-Pin-Token'] = PIN_TOKEN;
      return fetch('/api/v1/agent/chat', {
        method: 'POST',
        headers: chatHeaders,
        signal,
        body: JSON.stringify({ session_id: ACTIVE_SESSION_ID, message: msg })
      });
    },
    streamCtx
  );
}

/* ==================== MARKETS (DAILY ASSET PRICES) ==================== */
function fmtPriceVal(val, unit = 'Rp') {
  const v = Number(val) || 0;
  if (unit === 'NAV' || unit === 'Pts') return v.toLocaleString(undefined, { maximumFractionDigits: 2 });
  if (v >= 1e5) return Math.round(v).toLocaleString();
  return v.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

function renderPricesTab() {
  if (!PRICES_DATA) return;
  document.getElementById('prices-as-of').textContent = `● ${PRICES_DATA.latest_daily_date}`;

  const pills = [{ key: 'all', label: 'All' }, ...PRICES_DATA.categories.map(c => ({ key: c.key, label: c.label }))];
  document.getElementById('cat-pills').innerHTML = pills.map(p =>
    `<button class="cat-pill ${ACTIVE_CATEGORY === p.key ? 'active' : ''}" data-cat="${escHtml(p.key)}">${escHtml(p.label)}</button>`
  ).join('');

  const q = WATCHLIST_QUERY.trim().toLowerCase();
  const listEl = document.getElementById('prices-watchlist');
  const groups = ACTIVE_CATEGORY === 'all' ? PRICES_DATA.categories : PRICES_DATA.categories.filter(c => c.key === ACTIVE_CATEGORY);

  const html = groups.map(g => {
    const filtered = q
      ? g.items.filter(it =>
        it.name.toLowerCase().includes(q) ||
        it.symbol.toLowerCase().includes(q) ||
        (it.sub || '').toLowerCase().includes(q))
      : g.items;
    if (q && !filtered.length) return '';
    const itemsHtml = filtered.length
      ? filtered.map(it => {
        const d1Cls = it.change_1d_pct >= 0 ? 'pnl-pos' : 'pnl-neg';
        const ytdCls = it.change_ytd_pct >= 0 ? 'pnl-pos' : 'pnl-neg';
        return `<div class="asset-row ${it.key === SELECTED_ASSET_KEY ? 'active' : ''}" data-asset-key="${escHtml(it.key)}">
          <div class="asset-row-left">
            <div class="asset-row-name">
              <span class="legend-dot" style="background:${escHtml(it.color)};"></span>
              <span class="nm">${escHtml(it.name)}</span>
            </div>
            <div class="asset-row-sub">${escHtml(it.sub)}</div>
          </div>
          <div class="asset-row-right">
            <div class="num">
              <div class="asset-price">${fmtPriceVal(it.latest_price, it.unit)}</div>
              <div class="asset-chg">
                <span class="${d1Cls}" style="font-weight:700;">${it.change_1d_pct >= 0 ? '+' : ''}${it.change_1d_pct}% 1D</span>
                <span class="muted"> · </span>
                <span class="${ytdCls}">${it.change_ytd_pct >= 0 ? '+' : ''}${it.change_ytd_pct}% YTD</span>
              </div>
            </div>
            ${it.removable ? `<button class="icon-btn icon-btn-sm icon-btn-danger" data-del-asset="${escHtml(it.key)}" data-del-asset-name="${escHtml(it.name)}" title="Remove asset" aria-label="Remove ${escHtml(it.name)}">${ICON_TRASH}</button>` : ''}
          </div>
        </div>`;
      }).join('')
      : `<div class="muted" style="font-size:12px;padding:6px 4px;">No assets yet — tap <strong>+ Track</strong> above to add one.</div>`;
    return `<div class="cat-group-head"><span>${escHtml(g.label)}</span><span style="font-weight:500;text-transform:none;letter-spacing:0;">${escHtml(g.source)}</span></div>${itemsHtml}`;
  }).join('');

  listEl.innerHTML = html || `<div class="card" style="text-align:center;color:var(--text-soft);font-size:13px;">No matching assets for "${escHtml(WATCHLIST_QUERY)}".</div>`;
}

async function loadDailyChart() {
  if (!PRICES_DATA) return;
  try {
    const data = await api(`/api/v1/prices/daily/${encodeURIComponent(SELECTED_ASSET_KEY)}?range=${DAILY_RANGE}&currency=${CURR}`);
    DAILY_CHART_DATA = data;
    const meta = (PRICES_DATA.watchlist || []).find(w => w.key === SELECTED_ASSET_KEY) || { name: SELECTED_ASSET_KEY, color: '#2563eb', unit: 'Rp' };
    const s = data.stats;

    document.getElementById('dailyDot').style.background = meta.color || '#2563eb';
    document.getElementById('daily-title').textContent = `${meta.name} (${data.currency})`;
    document.getElementById('daily-sub').textContent = `${data.points} trading days · ${data.dates[0]} → ${data.dates[data.dates.length - 1]}`;

    const retBadgeCls = s.period_return_pct >= 0 ? 'badge-green' : 'badge-red';
    let markupBadge = '';
    if (data.spot_values && data.spot_values.length) {
      const lastSpot = data.spot_values[data.spot_values.length - 1];
      if (lastSpot > 0) {
        const mk = ((s.latest / lastSpot) - 1) * 100;
        markupBadge = `<span class="badge badge-amber">Antam +${mk.toFixed(1)}% vs spot</span>`;
      }
    }
    document.getElementById('daily-price-hero').innerHTML = `
      <span class="hero-price-val">${fmtPriceVal(s.latest, meta.unit)}</span>
      <span class="hero-price-unit">${escHtml(data.unit_label)}</span>
      <span class="badge ${retBadgeCls}">${s.period_return_pct >= 0 ? '+' : ''}${s.period_return_pct}% (${data.range})</span>
      ${markupBadge}`;

    document.getElementById('daily-kpis').innerHTML = `
      <div class="mini-kpi"><div class="mini-kpi-label">Period High</div><div class="mini-kpi-val">${fmtPriceVal(s.period_high, meta.unit)}</div></div>
      <div class="mini-kpi"><div class="mini-kpi-label">Period Low</div><div class="mini-kpi-val">${fmtPriceVal(s.period_low, meta.unit)}</div></div>
      <div class="mini-kpi"><div class="mini-kpi-label">Max Dip</div><div class="mini-kpi-val" style="color:var(--red);">${s.max_drop_pct}%</div></div>`;

    const series = [{ name: meta.name, values: data.values, color: meta.color || '#2563eb', width: 2.3 }];
    if (data.spot_values) {
      series.push({ name: 'Global Spot', values: data.spot_values, color: '#94a3b8', width: 1.6, dashed: true });
    }
    const hoverBar = document.getElementById('daily-hover');
    hoverBar.textContent = `${data.dates[data.dates.length - 1]} · Latest ${fmtPriceVal(s.latest, meta.unit)} · Touch or hover chart to inspect`;

    drawLineChart(document.getElementById('dailyCanvas'), {
      dates: data.dates,
      series,
      height: 255,
      fillFirst: true,
      yFmt: v => v >= 1e6 ? (v / 1e6).toFixed(2) + 'M' : v >= 1e3 ? Math.round(v).toLocaleString() : v.toFixed(1),
      hoverEl: hoverBar,
      onHover: i => {
        const base = data.values[0];
        const chg = base > 0 ? ((data.values[i] / base) - 1) * 100 : 0;
        let ex = '';
        if (data.spot_values && data.spot_values[i] > 0) {
          const mk = ((data.values[i] / data.spot_values[i]) - 1) * 100;
          ex = ` · Spot: ${fmtPriceVal(data.spot_values[i], meta.unit)} (${mk >= 0 ? '+' : ''}${mk.toFixed(1)}% markup)`;
        }
        return `<strong>${escHtml(data.dates[i])}</strong> · <strong>${fmtPriceVal(data.values[i], meta.unit)}</strong> (<span class="${chg >= 0 ? 'pnl-pos' : 'pnl-neg'}">${chg >= 0 ? '+' : ''}${chg.toFixed(1)}%</span>)${ex}`;
      }
    });
    renderAssetRisk(data.risk, data.range);
  } catch (err) {
    showToast(err.message, 'err');
  }
}

/* ==================== PWA SETUP ==================== */
function initPwa() {
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('./sw.js', { scope: './' }).catch(() => {});
  }

  window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault();
    DEFERRED_INSTALL_PROMPT = e;
    document.getElementById('installAppBtn').style.display = 'inline-flex';
  });

  window.addEventListener('appinstalled', () => {
    DEFERRED_INSTALL_PROMPT = null;
    document.getElementById('installAppBtn').style.display = 'none';
    document.getElementById('iosInstallBanner').style.display = 'none';
    showToast('Kuratha installed!');
  });

  document.getElementById('installAppBtn').addEventListener('click', async () => {
    if (!DEFERRED_INSTALL_PROMPT) return;
    DEFERRED_INSTALL_PROMPT.prompt();
    await DEFERRED_INSTALL_PROMPT.userChoice;
    DEFERRED_INSTALL_PROMPT = null;
    document.getElementById('installAppBtn').style.display = 'none';
  });

  // iOS Safari Add-to-Home-Screen tip (when not already standalone and not dismissed)
  const isIos = /iPad|iPhone|iPod/.test(navigator.userAgent) && !window.MSStream;
  const isStandalone = window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;
  let dismissed = false;
  try { dismissed = localStorage.getItem('wc_ios_tip_dismissed') === '1'; } catch {}
  if (isIos && !isStandalone && !dismissed) {
    document.getElementById('iosInstallBanner').style.display = 'flex';
  }
  document.getElementById('dismissIosBannerBtn').addEventListener('click', () => {
    document.getElementById('iosInstallBanner').style.display = 'none';
    try { localStorage.setItem('wc_ios_tip_dismissed', '1'); } catch {}
  });

  // Online / Offline indicator
  const updateOnline = () => {
    document.getElementById('offlineBanner').style.display = navigator.onLine ? 'none' : 'flex';
  };
  window.addEventListener('online', updateOnline);
  window.addEventListener('offline', updateOnline);
  updateOnline();
}

/* ---------- Tap/Hover Card Info Tooltips ---------- */
let _activeInfoBtn = null;
let _infoOpenScrollY = 0;
function hideInfoPopover() {
  const pop = document.getElementById('infoPopover');
  if (pop) {
    pop.classList.remove('open');
    pop.setAttribute('aria-hidden', 'true');
  }
  if (_activeInfoBtn) {
    _activeInfoBtn.setAttribute('aria-expanded', 'false');
    _activeInfoBtn = null;
  }
}
function showInfoPopover(btn) {
  const pop = document.getElementById('infoPopover');
  if (!pop || !btn) return;
  if (_activeInfoBtn === btn && pop.classList.contains('open')) {
    hideInfoPopover();
    return;
  }
  if (_activeInfoBtn) _activeInfoBtn.setAttribute('aria-expanded', 'false');
  _activeInfoBtn = btn;
  btn.setAttribute('aria-expanded', 'true');
  document.getElementById('infoPopTitle').textContent = btn.dataset.tipTitle || 'About this card';
  document.getElementById('infoPopBody').textContent = btn.dataset.tip || '';
  pop.classList.add('open');
  pop.setAttribute('aria-hidden', 'false');

  // Position cleanly inside viewport bounds
  const r = btn.getBoundingClientRect();
  const pw = pop.offsetWidth || 300;
  const ph = pop.offsetHeight || 120;
  const margin = 12;
  let left = r.left + r.width / 2 - pw / 2;
  left = Math.max(margin, Math.min(window.innerWidth - pw - margin, left));
  let top = r.bottom + 8;
  if (top + ph > window.innerHeight - margin) {
    top = Math.max(margin, r.top - ph - 8);
  }
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
  _infoOpenScrollY = window.scrollY;
}

/* ==================== EVENT WIRING & INIT ==================== */
function wireEvents() {
  // Delegated click handler for all card info (i) buttons
  document.addEventListener('click', e => {
    const infoBtn = e.target.closest('.info-btn');
    if (infoBtn) {
      e.preventDefault();
      e.stopPropagation();
      showInfoPopover(infoBtn);
      return;
    }
    if (!e.target.closest('#infoPopover')) {
      hideInfoPopover();
    }
  });
  document.getElementById('infoPopClose').addEventListener('click', hideInfoPopover);
  window.addEventListener('scroll', () => {
    if (_activeInfoBtn && Math.abs(window.scrollY - _infoOpenScrollY) > 24) {
      hideInfoPopover();
    }
  }, { passive: true });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') hideInfoPopover(); });

  // Navigation (desktop header + mobile bottom bar)
  document.querySelectorAll('[data-nav]').forEach(btn => {
    btn.addEventListener('click', () => switchNav(btn.dataset.nav));
  });

  // Timeframes
  document.querySelectorAll('.tf-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.tf-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      DAILY_RANGE = btn.dataset.tf;
      loadDailyChart();
    });
  });

  // Top bar actions
  document.getElementById('currSelect').addEventListener('change', async e => {
    CURR = String(e.target.value || 'IDR').toUpperCase();
    try { localStorage.setItem('wc_curr', CURR); } catch {}
    renderPortfolioLedger();
    try {
      const [risk, nav] = await Promise.all([
        api(`/api/v1/portfolio/risk?currency=${encodeURIComponent(CURR)}`),
        api(`/api/v1/portfolio/nav?currency=${encodeURIComponent(CURR)}`),
      ]);
      PORTFOLIO_RISK_DATA = risk;
      NAV_DATA = nav;
      renderPortfolioRisk();
      renderNavCard();
    } catch {}
    if (ACTIVE_NAV === 'prices') loadDailyChart();
  });

  document.getElementById('themeBtn').addEventListener('click', () => {
    const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
    applyTheme(isDark ? 'light' : 'dark');
    if (ACTIVE_NAV === 'ledger') renderPortfolioLedger();
    if (ACTIVE_NAV === 'prices' && DAILY_CHART_DATA) loadDailyChart();
    if (ACTIVE_NAV === 'chat') redrawInlineCharts(document.getElementById('chat-feed'));
  });

  document.getElementById('refreshBtn').addEventListener('click', async () => {
    const icon = document.getElementById('refreshIcon');
    const btn = document.getElementById('refreshBtn');
    btn.disabled = true;
    icon.classList.add('spinning');
    showToast('Syncing daily market sources...', 'info');
    try {
      const r = await api('/api/v1/data/refresh', { method: 'POST' });
      await initAll();
      if (ACTIVE_NAV === 'prices') await loadDailyChart();
      showToast(`Synced through ${r.daily_end}`);
    } catch (err) {
      showToast(`Sync failed: ${err.message}`, 'err');
    } finally {
      btn.disabled = false;
      icon.classList.remove('spinning');
    }
  });

  // Local-first mode has no remote /login route; logout buttons stay hidden

  // Chat events
  const chatInput = document.getElementById('chatInput');
  const autoResize = () => {
    chatInput.style.height = 'auto';
    chatInput.style.height = Math.min(120, chatInput.scrollHeight) + 'px';
  };
  chatInput.addEventListener('input', autoResize);
  chatInput.addEventListener('keydown', e => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      document.getElementById('chatSendBtn').click();
    }
  });
  document.getElementById('chatSendBtn').addEventListener('click', () => {
    const txt = chatInput.value;
    chatInput.value = '';
    autoResize();
    sendChatMessage(txt);
  });
  document.getElementById('chatStopBtn').addEventListener('click', stopChatGeneration);
  document.querySelectorAll('.chip').forEach(ch => {
    ch.addEventListener('click', () => sendChatMessage(ch.dataset.prompt));
  });
  document.getElementById('newSessionBtn').addEventListener('click', async () => {
    try {
      const s = await api('/api/v1/agent/sessions', { method: 'POST', body: JSON.stringify({ title: 'New Portfolio Chat' }) });
      ACTIVE_SESSION_ID = s.id;
      SESSIONS = (await api('/api/v1/agent/sessions')).sessions;
      renderSessionsSelect();
      await loadSessionMessages(ACTIVE_SESSION_ID);
    } catch (err) {
      showToast(err.message, 'err');
    }
  });
  document.getElementById('sessionSelect').addEventListener('change', async e => {
    ACTIVE_SESSION_ID = Number(e.target.value) || null;
    await loadSessionMessages(ACTIVE_SESSION_ID);
  });
  document.getElementById('delSessionBtn').addEventListener('click', async () => {
    if (!ACTIVE_SESSION_ID) return;
    const ok = await confirmAction({
      title: 'Delete Chat Session',
      message: 'This conversation history will be permanently removed.',
      okLabel: 'Delete'
    });
    if (!ok) return;
    try {
      await api(`/api/v1/agent/sessions/${ACTIVE_SESSION_ID}`, { method: 'DELETE' });
      SESSIONS = (await api('/api/v1/agent/sessions')).sessions;
      ACTIVE_SESSION_ID = SESSIONS.length ? SESSIONS[0].id : null;
      renderSessionsSelect();
      await loadSessionMessages(ACTIVE_SESSION_ID);
      showToast('Chat deleted');
    } catch (err) {
      showToast(err.message, 'err');
    }
  });

  // Holdings table event delegation (Edit & Delete)
  document.getElementById('holdings-body').addEventListener('click', async e => {
    const editBtn = e.target.closest('[data-edit-holding]');
    if (editBtn) {
      const hid = Number(editBtn.dataset.editHolding);
      const found = (PORTFOLIO_DATA?.snapshot?.holdings || []).find(h => h.id === hid);
      if (found) openHoldingModal(found);
      return;
    }
    const delBtn = e.target.closest('[data-del-holding]');
    if (delBtn) {
      const hid = Number(delBtn.dataset.delHolding);
      const name = delBtn.dataset.delName || 'this holding';
      const ok = await confirmAction({
        title: 'Delete Holding',
        message: `Remove "${name}" from your portfolio ledger?`,
        okLabel: 'Delete'
      });
      if (!ok) return;
      try {
        await api(`/api/v1/holdings/${hid}`, { method: 'DELETE' });
        PORTFOLIO_DATA = await api('/api/v1/portfolio');
        renderPortfolioLedger();
        refreshPortfolioRisk();
        refreshNavAndTx();
        showToast('Holding deleted');
      } catch (err) {
        showToast(err.message, 'err');
      }
    }
  });

  // Holding Modal
  document.getElementById('openAddHoldingBtn').addEventListener('click', () => openHoldingModal(null));
  document.getElementById('closeHoldingModalBtn').addEventListener('click', () => document.getElementById('holdingModal').classList.remove('open'));
  document.getElementById('cancelHoldingModalBtn').addEventListener('click', () => document.getElementById('holdingModal').classList.remove('open'));
  document.getElementById('hSleeve').addEventListener('change', () => syncHoldingUnitForSleeve(true));
  document.getElementById('hSymbolSelect').addEventListener('change', handleHoldingSymbolSelectChange);
  document.getElementById('hUnit').addEventListener('change', updateCostHint);
  document.getElementById('saveHoldingBtn').addEventListener('click', async () => {
    const btn = document.getElementById('saveHoldingBtn');
    const sym = document.getElementById('hSymbol').value.trim();
    if (!sym) { showToast('Symbol is required', 'err'); return; }
    btn.disabled = true;
    try {
      const hid = document.getElementById('hId').value;
      const mpRaw = document.getElementById('hManualPrice').value.trim();
      const payload = {
        sleeve: document.getElementById('hSleeve').value,
        symbol: sym,
        name: document.getElementById('hName').value.trim() || sym,
        platform: document.getElementById('hPlatform').value.trim() || 'Manual',
        quantity: numVal('hQty', 0),
        unit_type: document.getElementById('hUnit').value,
        avg_cost_idr: numVal('hCost', 0),
        manual_price_idr: mpRaw !== '' ? Number(mpRaw) : null
      };
      if (hid) payload.id = Number(hid);
      await api('/api/v1/holdings', { method: 'POST', body: JSON.stringify(payload) });
      document.getElementById('holdingModal').classList.remove('open');
      PORTFOLIO_DATA = await api('/api/v1/portfolio');
      renderPortfolioLedger();
      refreshPortfolioRisk();
      refreshNavAndTx();
      showToast(hid ? 'Holding updated' : 'Holding added');
    } catch (err) {
      showToast(err.message, 'err');
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById('loadSampleBtn').addEventListener('click', async () => {
    const hasHoldings = (PORTFOLIO_DATA?.snapshot?.holdings || []).length > 0;
    if (hasHoldings) {
      const ok = await confirmAction({
        title: 'Replace Holdings with Sample?',
        message: 'Loading the sample Rp 550M portfolio will replace all your current saved holdings.',
        okLabel: 'Replace Holdings'
      });
      if (!ok) return;
    }
    try {
      await api('/api/v1/holdings/load-sample', { method: 'POST' });
      PORTFOLIO_DATA = await api('/api/v1/portfolio');
      renderPortfolioLedger();
      refreshPortfolioRisk();
      refreshNavAndTx();
      showToast('Loaded sample Rp 550M portfolio');
    } catch (err) {
      showToast(err.message, 'err');
    }
  });

  document.getElementById('saveProfileBtn').addEventListener('click', async () => {
    try {
      await api('/api/v1/profile', {
        method: 'PUT',
        body: JSON.stringify({
          idr_cash_rate_pct: Math.max(0, numVal('profIdrRate', 3.0)),
          fx_sgd_rate_pct: Math.max(0, numVal('profSgdRate', 0.25)),
          fx_usd_rate_pct: Math.max(0, numVal('profUsdRate', 2.50)),
          deposit_tax_pct: Math.min(50, Math.max(0, numVal('profTax', 20))),
          monthly_top_up_idr: Math.max(0, numVal('profTopUp', 0)),
          horizon_years: Math.min(30, Math.max(1, Math.round(numVal('profHorizon', 10)))),
          physical_gold_only: document.getElementById('profPhysicalGoldOnly').checked,
          banks_rule: document.getElementById('profBanks').value.trim(),
          notes: document.getElementById('profNotes').value.trim()
        })
      });
      PORTFOLIO_DATA = await api('/api/v1/portfolio');
      renderPortfolioLedger();
      showToast('Investor Profile saved');
    } catch (err) {
      showToast(err.message, 'err');
    }
  });

  document.getElementById('exportDataBtn').addEventListener('click', async () => {
    try {
      const data = await api('/api/v1/export');
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `kuratha-backup-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(url);
      showToast('Portfolio JSON exported');
    } catch (err) {
      showToast(err.message, 'err');
    }
  });

  const importBtn = document.getElementById('importDataBtn');
  const importInp = document.getElementById('importFileInput');
  if (importBtn && importInp) {
    importBtn.addEventListener('click', () => importInp.click());
    importInp.addEventListener('change', async e => {
      const f = e.target.files?.[0];
      if (!f) return;
      try {
        const data = JSON.parse(await f.text());
        await api('/api/v1/import', { method: 'POST', body: JSON.stringify(data) });
        await initAll();
        showToast('Portfolio JSON imported to this device');
      } catch (err) {
        showToast(`Import failed: ${err.message}`, 'err');
      } finally {
        e.target.value = '';
      }
    });
  }

  // Markets event delegation (category pills, asset select & delete, search)
  document.getElementById('cat-pills').addEventListener('click', e => {
    const btn = e.target.closest('[data-cat]');
    if (!btn) return;
    ACTIVE_CATEGORY = btn.dataset.cat;
    renderPricesTab();
  });
  document.getElementById('watchlistSearch').addEventListener('input', e => {
    WATCHLIST_QUERY = e.target.value;
    renderPricesTab();
  });
  document.getElementById('prices-watchlist').addEventListener('click', async e => {
    const delBtn = e.target.closest('[data-del-asset]');
    if (delBtn) {
      e.stopPropagation();
      const key = delBtn.dataset.delAsset;
      const name = delBtn.dataset.delAssetName || key;
      const ok = await confirmAction({
        title: 'Remove Tracked Asset',
        message: `Remove "${name}" from your watchlist?`,
        okLabel: 'Remove'
      });
      if (!ok) return;
      try {
        await api(`/api/v1/watchlist/${encodeURIComponent(key)}`, { method: 'DELETE' });
        PRICES_DATA = await api('/api/v1/prices');
        PORTFOLIO_DATA = await api('/api/v1/portfolio');
        syncCurrencySelect();
        if (SELECTED_ASSET_KEY === key) SELECTED_ASSET_KEY = 'gold_antam_idr';
        renderPortfolioLedger();
        renderPricesTab();
        await loadDailyChart();
        showToast('Removed from watchlist');
      } catch (err) {
        showToast(err.message, 'err');
      }
      return;
    }
    const row = e.target.closest('[data-asset-key]');
    if (row) {
      SELECTED_ASSET_KEY = row.dataset.assetKey;
      renderPricesTab();
      await loadDailyChart();
      if (window.innerWidth < 900) {
        window.scrollTo({ top: 0, behavior: 'smooth' });
      }
    }
  });

  // Add Asset Modal
  document.getElementById('openAddAssetBtn').addEventListener('click', () => document.getElementById('addAssetModal').classList.add('open'));
  document.getElementById('closeAddAssetModalBtn').addEventListener('click', () => document.getElementById('addAssetModal').classList.remove('open'));
  document.getElementById('cancelAddAssetModalBtn').addEventListener('click', () => document.getElementById('addAssetModal').classList.remove('open'));
  document.getElementById('addAssetCat').addEventListener('change', e => {
    document.getElementById('addAssetSym').placeholder = PLACEHOLDERS[e.target.value] || 'Ticker / code';
  });
  document.getElementById('addAssetBtn').addEventListener('click', async () => {
    const cat = document.getElementById('addAssetCat').value;
    const sym = document.getElementById('addAssetSym').value.trim();
    const nm = document.getElementById('addAssetName').value.trim();
    if (!sym) { showToast('Enter a ticker or fund code', 'err'); return; }
    const btn = document.getElementById('addAssetBtn');
    btn.disabled = true;
    btn.textContent = 'Fetching...';
    try {
      const r = await api('/api/v1/watchlist', {
        method: 'POST',
        body: JSON.stringify({ category: cat, symbol: sym, name: nm || null })
      });
      document.getElementById('addAssetSym').value = '';
      document.getElementById('addAssetName').value = '';
      document.getElementById('addAssetModal').classList.remove('open');
      PRICES_DATA = await api('/api/v1/prices');
      if ((r.category || cat) === 'forex') {
        PORTFOLIO_DATA = await api('/api/v1/portfolio');
        syncCurrencySelect();
        renderPortfolioLedger();
      }
      SELECTED_ASSET_KEY = r.column;
      ACTIVE_CATEGORY = r.category || cat;
      renderPricesTab();
      await loadDailyChart();
      showToast(`Added ${r.name}`);
    } catch (err) {
      showToast(err.message, 'err');
    } finally {
      btn.disabled = false;
      btn.textContent = 'Fetch & Track';
    }
  });

  // Confirm modal & backdrop/Escape dismissal
  document.getElementById('confirmOkBtn').addEventListener('click', () => closeConfirm(true));
  document.getElementById('confirmCancelBtn').addEventListener('click', () => closeConfirm(false));
  document.querySelectorAll('.modal-backdrop').forEach(bd => {
    bd.addEventListener('click', e => {
      if (e.target !== bd) return;
      if (bd.id === 'confirmModal') closeConfirm(false);
      else bd.classList.remove('open');
    });
  });
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    if (document.getElementById('confirmModal').classList.contains('open')) closeConfirm(false);
    document.getElementById('holdingModal').classList.remove('open');
    document.getElementById('addAssetModal').classList.remove('open');
    document.getElementById('targetModal').classList.remove('open');
    document.getElementById('txModal').classList.remove('open');
    document.getElementById('copilotSettingsModal').classList.remove('open');
    document.getElementById('marketServerModal')?.classList.remove('open');
    document.getElementById('pinSecurityModal').classList.remove('open');
  });

  // Lock / Reset Portfolio NAV = 100
  document.getElementById('lockNavBtn').addEventListener('click', async () => {
    const already = NAV_DATA?.nav_state?.locked;
    if (already) {
      const ok = await confirmAction({
        title: 'Reset NAV to 100?',
        message: 'This clears previous NAV snapshots and locks your current holdings as the new base NAV = 100.00.',
        okLabel: 'Reset NAV'
      });
      if (!ok) return;
    }
    try {
      await api('/api/v1/portfolio/nav/lock', { method: 'POST', body: JSON.stringify({ base_nav: 100.0 }) });
      await refreshNavAndTx();
      showToast('Locked initial portfolio at NAV = 100.00');
    } catch (err) {
      showToast(err.message, 'err');
    }
  });

  // Target Mix Editor Modal
  document.getElementById('openTargetModalBtn').addEventListener('click', openTargetModal);
  document.getElementById('closeTargetModalBtn').addEventListener('click', () => document.getElementById('targetModal').classList.remove('open'));
  document.getElementById('cancelTargetModalBtn').addEventListener('click', () => document.getElementById('targetModal').classList.remove('open'));
  document.getElementById('normalizeTargetsBtn').addEventListener('click', () => {
    const inps = [...document.querySelectorAll('[data-target-sleeve]')];
    const sum = inps.reduce((a, el) => a + Math.max(0, Number(el.value) || 0), 0);
    if (sum <= 0) return;
    inps.forEach(el => { el.value = ((Math.max(0, Number(el.value) || 0) / sum) * 100).toFixed(1); });
    updateTargetTotal();
  });
  document.getElementById('saveTargetsBtn').addEventListener('click', async () => {
    const weights = {};
    let sum = 0;
    document.querySelectorAll('[data-target-sleeve]').forEach(inp => {
      const v = Math.max(0, Number(inp.value) || 0);
      weights[inp.dataset.targetSleeve] = v;
      sum += v;
    });
    if (sum <= 0) { showToast('Total target mix must be > 0%', 'err'); return; }
    try {
      await api('/api/v1/settings', { method: 'PUT', body: JSON.stringify({ target_weights: weights, strategy: 'custom' }) });
      document.getElementById('targetModal').classList.remove('open');
      PORTFOLIO_DATA = await api('/api/v1/portfolio');
      renderPortfolioLedger();
      refreshPortfolioRisk();
      showToast('Target Mix saved');
    } catch (err) {
      showToast(err.message, 'err');
    }
  });

  // Transactions Modal (holding-linked + live NAV impact preview) & Delete
  function _getTxHoldingById(idStr) {
    const id = Number(idStr);
    if (!id) return null;
    return (PORTFOLIO_DATA?.snapshot?.holdings || []).find(h => Number(h.id) === id) || null;
  }

  function populateTxModalHoldings() {
    const holdings = PORTFOLIO_DATA?.snapshot?.holdings || [];
    const sel = document.getElementById('txHoldingId');
    const cSel = document.getElementById('txCashHoldingId');
    const txType = document.getElementById('txType').value;

    const opts = holdings.map(h => {
      const qtyStr = Number(h.quantity).toLocaleString(undefined, { maximumFractionDigits: 4 });
      const valStr = fmtIdrInCurr(h.market_value_idr, 'IDR');
      return `<option value="${h.id}">${escHtml(h.name)} (${escHtml(h.symbol)}) · ${h.unit_type === 'idr' ? valStr : `${qtyStr} ${escHtml(h.unit_type)}`}</option>`;
    });
    opts.push('<option value="">Log only (do not modify any holding)</option>');
    sel.innerHTML = opts.join('');

    // Smart default: cash/FX holding for DEPOSIT/WITHDRAW/DIVIDEND, or first holding otherwise
    if (holdings.length) {
      const preferCash = txType === 'DEPOSIT' || txType === 'WITHDRAW' || txType === 'DIVIDEND';
      const best = preferCash
        ? (holdings.find(h => h.sleeve === 'cash_idr') || holdings.find(h => h.sleeve === 'fx_reserve') || holdings[0])
        : (holdings.find(h => h.sleeve !== 'cash_idr') || holdings[0]);
      sel.value = String(best.id);
    } else {
      sel.value = '';
    }

    const cashHoldings = holdings.filter(h => h.sleeve === 'cash_idr' || h.sleeve === 'fx_reserve');
    cSel.innerHTML = '<option value="">None (external / do not touch cash)</option>' + cashHoldings.map(h => {
      const valStr = fmtIdrInCurr(h.market_value_idr, 'IDR');
      return `<option value="${h.id}">${escHtml(h.name)} (${escHtml(h.symbol)}) · ${valStr}</option>`;
    }).join('');
    syncTxModalUI();
  }

  function updateTxImpactPreview() {
    const box = document.getElementById('txImpactPreview');
    const txType = document.getElementById('txType').value;
    const h = _getTxHoldingById(document.getElementById('txHoldingId').value);
    const ch = _getTxHoldingById(document.getElementById('txCashHoldingId').value);
    const amt = Math.max(0, numVal('txAmount', 0));
    const qty = Math.max(0, numVal('txQty', 0));
    const fee = Math.max(0, numVal('txFee', 0));
    const lines = [];

    if (h) {
      const isIdr = h.unit_type === 'idr';
      const px = isIdr ? 1 : (Number(h.unit_price_idr) || 0);
      const effQty = isIdr ? (txType === 'DIVIDEND' ? Math.max(0, amt - fee) : amt) : (qty > 0 ? qty : (px > 0 ? amt / px : 0));
      const sign = (txType === 'WITHDRAW' || txType === 'SELL') ? -1 : 1;
      const newQty = Number(h.quantity) + sign * effQty;
      const fmtQ = v => isIdr ? fmtIdrInCurr(v, 'IDR') : `${Number(v).toLocaleString(undefined, { maximumFractionDigits: 6 })} ${h.unit_type}`;
      lines.push(`<strong>Holding:</strong> ${escHtml(h.name)} ${sign > 0 ? '+' : '−'}${fmtQ(effQty)} → <strong>${fmtQ(Math.max(0, newQty))}</strong>${newQty < -1e-6 ? ' <span class="pnl-neg">(insufficient balance)</span>' : ''}`);
    } else {
      lines.push('<strong>Holding:</strong> Log-only entry (no holding balance changed)');
    }

    if (ch && (txType === 'BUY' || txType === 'SELL') && (!h || ch.id !== h.id)) {
      const cIsIdr = ch.unit_type === 'idr';
      const cPx = cIsIdr ? 1 : (Number(ch.unit_price_idr) || 1);
      const deltaIdr = txType === 'BUY' ? -(amt + fee) : Math.max(0, amt - fee);
      const cQty = Math.abs(deltaIdr) / cPx;
      const fmtC = v => cIsIdr ? fmtIdrInCurr(v, 'IDR') : `${Number(v).toLocaleString(undefined, { maximumFractionDigits: 4 })} ${ch.unit_type}`;
      lines.push(`<strong>Cash:</strong> ${escHtml(ch.name)} ${deltaIdr >= 0 ? '+' : '−'}${fmtC(cQty)}`);
    }

    const navLocked = !!NAV_DATA?.nav_state?.locked;
    if (navLocked) {
      const latestNav = Number(NAV_DATA?.stats?.latest_nav_idr || NAV_DATA?.nav_state?.base_nav || 100);
      if (txType === 'DEPOSIT' && amt > 0) {
        const uAdd = amt / Math.max(1e-6, latestNav);
        lines.push(`<strong>NAV Impact:</strong> <span class="pnl-pos">+${Math.round(uAdd).toLocaleString()} units</span> added at NAV ${latestNav.toFixed(2)} (NAV stays smooth)`);
      } else if (txType === 'WITHDRAW' && amt > 0) {
        const uSub = amt / Math.max(1e-6, latestNav);
        lines.push(`<strong>NAV Impact:</strong> <span class="pnl-neg">−${Math.round(uSub).toLocaleString()} units</span> redeemed at NAV ${latestNav.toFixed(2)} (NAV stays smooth)`);
      } else if (txType === 'DIVIDEND') {
        lines.push('<strong>NAV Impact:</strong> Units unchanged — dividend increases Portfolio NAV');
      } else {
        lines.push('<strong>NAV Impact:</strong> Units unchanged (internal trade / reallocation)');
      }
    } else {
      lines.push('<strong>NAV Impact:</strong> Lock NAV = 100 on the Portfolio NAV card to track unitized performance');
    }
    box.innerHTML = lines.join('<br/>');
  }

  function syncTxModalUI() {
    const txType = document.getElementById('txType').value;
    const h = _getTxHoldingById(document.getElementById('txHoldingId').value);
    const infoEl = document.getElementById('txHoldingInfo');
    const manEl = document.getElementById('txManualFields');
    const qtyWrap = document.getElementById('txQtyWrap');
    const qtyLbl = document.getElementById('txQtyLabel');
    const cashWrap = document.getElementById('txCashWrap');
    const cashLbl = document.getElementById('txCashLabel');

    if (h) {
      manEl.style.display = 'none';
      const isIdr = h.unit_type === 'idr';
      qtyWrap.style.display = isIdr ? 'none' : 'block';
      qtyLbl.textContent = `Quantity (${h.unit_type})`;
      const pxStr = !isIdr && h.unit_price_idr ? ` · live price ${fmtIdrInCurr(h.unit_price_idr, 'IDR')}/${h.unit_type}` : '';
      const balStr = isIdr ? fmtIdrInCurr(h.quantity, 'IDR') : `${Number(h.quantity).toLocaleString(undefined, { maximumFractionDigits: 6 })} ${h.unit_type}`;
      infoEl.textContent = `Current balance: ${balStr}${pxStr}`;
    } else {
      manEl.style.display = 'grid';
      qtyWrap.style.display = 'none';
      infoEl.textContent = 'Records in transaction history only without changing holding quantities.';
    }

    const showCash = (txType === 'BUY' || txType === 'SELL') && document.getElementById('txCashHoldingId').options.length > 1;
    cashWrap.style.display = showCash ? 'block' : 'none';
    cashLbl.textContent = txType === 'BUY' ? 'Deduct from Cash Holding (optional)' : 'Credit Proceeds to Cash Holding (optional)';
    updateTxImpactPreview();
  }

  document.getElementById('openTxModalBtn').addEventListener('click', () => {
    document.getElementById('txDate').value = new Date().toISOString().slice(0, 10);
    document.getElementById('txType').value = 'DEPOSIT';
    document.getElementById('txAmount').value = '';
    document.getElementById('txQty').value = '';
    document.getElementById('txFee').value = '0';
    document.getElementById('txSymbol').value = '';
    document.getElementById('txNotes').value = '';
    populateTxModalHoldings();
    document.getElementById('txModal').classList.add('open');
  });
  document.getElementById('txType').addEventListener('change', () => {
    populateTxModalHoldings();
  });
  document.getElementById('txHoldingId').addEventListener('change', () => {
    document.getElementById('txQty').value = '';
    syncTxModalUI();
  });
  document.getElementById('txCashHoldingId').addEventListener('change', updateTxImpactPreview);
  document.getElementById('txAmount').addEventListener('input', () => {
    const h = _getTxHoldingById(document.getElementById('txHoldingId').value);
    const amt = numVal('txAmount', 0);
    if (h && h.unit_type !== 'idr' && Number(h.unit_price_idr) > 0) {
      document.getElementById('txQty').value = amt > 0 ? Number((amt / Number(h.unit_price_idr)).toFixed(6)) : '';
    }
    updateTxImpactPreview();
  });
  document.getElementById('txQty').addEventListener('input', () => {
    const h = _getTxHoldingById(document.getElementById('txHoldingId').value);
    const qty = numVal('txQty', 0);
    if (h && h.unit_type !== 'idr' && Number(h.unit_price_idr) > 0) {
      document.getElementById('txAmount').value = qty > 0 ? Math.round(qty * Number(h.unit_price_idr)) : '';
    }
    updateTxImpactPreview();
  });
  document.getElementById('txFee').addEventListener('input', updateTxImpactPreview);
  document.getElementById('closeTxModalBtn').addEventListener('click', () => document.getElementById('txModal').classList.remove('open'));
  document.getElementById('cancelTxModalBtn').addEventListener('click', () => document.getElementById('txModal').classList.remove('open'));
  document.getElementById('saveTxBtn').addEventListener('click', async () => {
    const amt = numVal('txAmount', 0);
    const qty = numVal('txQty', 0);
    const hidStr = document.getElementById('txHoldingId').value;
    const cidStr = document.getElementById('txCashHoldingId').value;
    if (amt <= 0 && qty <= 0) { showToast('Enter an amount or quantity > 0', 'err'); return; }
    try {
      await api('/api/v1/transactions', {
        method: 'POST',
        body: JSON.stringify({
          tx_date: document.getElementById('txDate').value,
          tx_type: document.getElementById('txType').value,
          holding_id: hidStr ? Number(hidStr) : null,
          cash_holding_id: cidStr ? Number(cidStr) : null,
          sleeve: document.getElementById('txSleeve').value,
          symbol: document.getElementById('txSymbol').value.trim(),
          quantity: qty > 0 ? qty : 0,
          amount_idr: amt > 0 ? amt : 0,
          fee_idr: Math.max(0, numVal('txFee', 0)),
          notes: document.getElementById('txNotes').value.trim()
        })
      });
      document.getElementById('txModal').classList.remove('open');
      PORTFOLIO_DATA = await api('/api/v1/portfolio');
      renderPortfolioLedger();
      await refreshNavAndTx();
      refreshPortfolioRisk();
      showToast('Transaction saved & holdings updated');
    } catch (err) {
      showToast(err.message, 'err');
    }
  });
  document.getElementById('txBody').addEventListener('click', async e => {
    const btn = e.target.closest('[data-del-tx]');
    if (!btn) return;
    const ok = await confirmAction({ title: 'Delete Transaction', message: 'Remove this transaction and revert its holding & NAV unit changes?', okLabel: 'Delete & Revert' });
    if (!ok) return;
    try {
      await api(`/api/v1/transactions/${btn.dataset.delTx}`, { method: 'DELETE' });
      PORTFOLIO_DATA = await api('/api/v1/portfolio');
      renderPortfolioLedger();
      await refreshNavAndTx();
      refreshPortfolioRisk();
      showToast('Transaction deleted & reverted');
    } catch (err) {
      showToast(err.message, 'err');
    }
  });

  // 2-Layer Security PIN Modal
  async function openPinSecurityModal() {
    document.getElementById('secCurrentPw').value = '';
    document.getElementById('secNewPin').value = '';
    document.getElementById('secConfirmPin').value = '';
    document.getElementById('secClearPin').checked = false;
    const banner = document.getElementById('pinStatusBanner');
    const clearWrap = document.getElementById('secClearPinWrap');
    banner.textContent = 'Checking PIN status…';
    clearWrap.style.display = 'none';
    document.getElementById('pinSecurityModal').classList.add('open');
    try {
      const st = await api('/api/v1/auth/pin/status');
      if (st.enabled) {
        banner.innerHTML = `<span class="badge badge-green" style="margin-right:6px;">Active</span> On-device PIN lock is enabled (salted PBKDF2-SHA256 hash).`;
        clearWrap.style.display = 'block';
      } else {
        banner.innerHTML = `<span class="badge badge-amber" style="margin-right:6px;">Off</span> PIN lock is off. Set a 4–8 digit PIN below to protect your portfolio on this device.`;
      }
    } catch (err) {
      banner.textContent = err.message;
    }
  }
  ['secNewPin', 'secConfirmPin'].forEach(id => {
    document.getElementById(id).addEventListener('input', e => {
      e.target.value = e.target.value.replace(/\D/g, '').slice(0, 8);
    });
  });
  document.getElementById('pinSecurityBtn').addEventListener('click', openPinSecurityModal);
  document.getElementById('closePinModalBtn').addEventListener('click', () => document.getElementById('pinSecurityModal').classList.remove('open'));
  document.getElementById('cancelPinModalBtn').addEventListener('click', () => document.getElementById('pinSecurityModal').classList.remove('open'));
  document.getElementById('savePinBtn').addEventListener('click', async () => {
    const curPw = document.getElementById('secCurrentPw').value;
    const clearPin = document.getElementById('secClearPin').checked;
    const p1 = document.getElementById('secNewPin').value.trim();
    const p2 = document.getElementById('secConfirmPin').value.trim();
    if (!clearPin) {
      if (!/^\d{4,8}$/.test(p1)) { showToast('PIN must be 4 to 8 numeric digits', 'err'); return; }
      if (p1 !== p2) { showToast('PIN confirmation does not match', 'err'); return; }
    }
    try {
      const res = await api('/api/v1/auth/pin', {
        method: 'PUT',
        body: JSON.stringify({ current_password: curPw, new_pin: clearPin ? null : p1, clear_pin: clearPin })
      });
      PIN_ENABLED = !!res.enabled;
      PIN_TOKEN = res.pin_token || (PIN_ENABLED ? PIN_TOKEN : '');
      document.getElementById('pinSecurityModal').classList.remove('open');
      showToast(clearPin ? 'Security PIN disabled' : '2-layer Security PIN saved');
    } catch (err) {
      showToast(err.message, 'err');
    }
  });

  // Full-Screen Per-Open PIN Lock Overlay events
  const pinLockInput = document.getElementById('pinLockInput');
  pinLockInput.addEventListener('input', () => {
    pinLockInput.value = pinLockInput.value.replace(/\D/g, '').slice(0, 8);
  });
  document.getElementById('pinLockForm').addEventListener('submit', async e => {
    e.preventDefault();
    const errEl = document.getElementById('pinLockErr');
    const btn = document.getElementById('pinLockSubmitBtn');
    const pin = pinLockInput.value.trim();
    errEl.style.display = 'none';
    if (pin.length < 4) {
      errEl.textContent = 'Enter your 4–8 digit security PIN.';
      errEl.style.display = 'block';
      return;
    }
    btn.disabled = true;
    btn.textContent = 'Verifying...';
    try {
      const res = await fetch('/api/v1/auth/unlock-pin', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pin })
      });
      if (res.ok) {
        const d = await res.json();
        PIN_TOKEN = d.pin_token || '';
        PIN_ENABLED = true;
        hidePinLockOverlay();
        if (!PORTFOLIO_DATA) {
          await initAll();
        } else if (ACTIVE_NAV === 'chat' && ACTIVE_SESSION_ID && !IS_SENDING) {
          await loadSessionMessages(ACTIVE_SESSION_ID);
        }
        return;
      }
      const d = await res.json().catch(() => ({ detail: 'Invalid security PIN.' }));
      errEl.textContent = d.detail || 'Invalid security PIN.';
      errEl.style.display = 'block';
      pinLockInput.select();
    } catch {
      errEl.textContent = 'Network error. Please try again.';
      errEl.style.display = 'block';
    } finally {
      btn.disabled = false;
      btn.textContent = 'Unlock';
    }
  });
  // pinLockLogoutBtn is hidden in local-first mode

  // Auto-lock only after leaving the app for > 5 minutes (300,000 ms)
  const PIN_LOCK_TIMEOUT_MS = 5 * 60 * 1000;
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      _HIDDEN_AT = Date.now();
      if (PIN_ENABLED && PIN_TOKEN) {
        try { localStorage.setItem('kt_pin_last_active', String(_HIDDEN_AT)); } catch {}
      }
    } else {
      const lastTs = Math.max(_HIDDEN_AT, Number(localStorage.getItem('kt_pin_last_active') || 0));
      if (PIN_ENABLED && lastTs > 0 && (Date.now() - lastTs) >= PIN_LOCK_TIMEOUT_MS) {
        PIN_TOKEN = '';
        try { localStorage.removeItem('kt_pin_last_active'); } catch {}
        showPinLockOverlay();
      } else if (PIN_ENABLED && PIN_TOKEN) {
        try { localStorage.setItem('kt_pin_last_active', String(Date.now())); } catch {}
      }
      _HIDDEN_AT = 0;
    }
  });

  // Market Data Server Modal (Markets tab)
  const openMktBtn = document.getElementById('openMarketServerBtn');
  if (openMktBtn) {
    openMktBtn.addEventListener('click', async () => {
      const curUrl = PORTFOLIO_DATA?.settings?.market_server_url || AGENT_STATUS?.market_server_url || '';
      document.getElementById('marketServerUrl').value = curUrl;
      const stEl = document.getElementById('marketServerStatus');
      const asOf = PRICES_DATA?.latest_daily_date || '';
      stEl.innerHTML = asOf
        ? `<span class="badge badge-green" style="margin-right:6px;">Synced</span> Latest market data as of <strong>${escHtml(asOf)}</strong>.`
        : `<span class="badge badge-amber" style="margin-right:6px;">Not synced</span> Enter your Market Data Server URL below.`;
      document.getElementById('marketServerModal').classList.add('open');
    });
    document.getElementById('closeMarketServerBtn').addEventListener('click', () => document.getElementById('marketServerModal').classList.remove('open'));
    document.getElementById('cancelMarketServerBtn').addEventListener('click', () => document.getElementById('marketServerModal').classList.remove('open'));
    document.getElementById('saveMarketServerBtn').addEventListener('click', async () => {
      const url = document.getElementById('marketServerUrl').value.trim().replace(/\/+$/, '');
      if (!/^https?:\/\//i.test(url)) { showToast('Enter a valid http:// or https:// URL', 'err'); return; }
      const btn = document.getElementById('saveMarketServerBtn');
      btn.disabled = true;
      btn.textContent = 'Syncing...';
      try {
        const res = await api('/api/v1/settings', { method: 'PUT', body: JSON.stringify({ market_server_url: url }) });
        await initAll();
        if (ACTIVE_NAV === 'prices') await loadDailyChart();
        document.getElementById('marketServerModal').classList.remove('open');
        showToast(res.market_synced ? `Synced through ${res.as_of_date}` : 'Saved URL (server unreachable — using cache)', res.market_synced ? 'ok' : 'err');
      } catch (err) {
        showToast(err.message, 'err');
      } finally {
        btn.disabled = false;
        btn.textContent = 'Save & Sync';
      }
    });
  }

  // Copilot Settings Modal
  document.getElementById('openCopilotSettingsBtn').addEventListener('click', openCopilotSettingsModal);
  document.getElementById('closeCopilotSettingsBtn').addEventListener('click', () => document.getElementById('copilotSettingsModal').classList.remove('open'));
  document.getElementById('cancelCopilotSettingsBtn').addEventListener('click', () => document.getElementById('copilotSettingsModal').classList.remove('open'));
  document.getElementById('llmProvider').addEventListener('change', syncLlmProviderUI);
  document.getElementById('saveCopilotSettingsBtn').addEventListener('click', async () => {
    try {
      const prov = document.getElementById('llmProvider').value;
      const payload = {
        provider: prov,
        model: document.getElementById('llmModel').value.trim(),
        base_url: prov === 'openai' ? document.getElementById('llmBaseUrl').value.trim() : '',
        api_key: document.getElementById('llmApiKey').value.trim() || null,
        clear_api_key: document.getElementById('llmClearKey').checked,
        brave_api_key: document.getElementById('llmBraveApiKey').value.trim() || null,
        clear_brave_api_key: document.getElementById('llmClearBraveKey').checked
      };
      await api('/api/v1/agent/settings', { method: 'PUT', body: JSON.stringify(payload) });
      AGENT_STATUS = await api('/api/v1/agent/status');
      renderPortfolioSummaryStrip();
      document.getElementById('copilotSettingsModal').classList.remove('open');
      showToast('Copilot settings saved');
    } catch (err) {
      showToast(err.message, 'err');
    }
  });

  // Resize redraw
  let rTimer = null;
  window.addEventListener('resize', () => {
    clearTimeout(rTimer);
    rTimer = setTimeout(() => {
      if (ACTIVE_NAV === 'prices' && DAILY_CHART_DATA) loadDailyChart();
      else if (ACTIVE_NAV === 'ledger' && PORTFOLIO_DATA) renderPortfolioLedger();
      else if (ACTIVE_NAV === 'chat') redrawInlineCharts(document.getElementById('chat-feed'));
    }, 120);
  });
}

async function initAll() {
  const [prices, portfolio, risk, nav, tx, status, sess] = await Promise.all([
    api('/api/v1/prices'),
    api('/api/v1/portfolio'),
    api(`/api/v1/portfolio/risk?currency=${encodeURIComponent(CURR)}`),
    api(`/api/v1/portfolio/nav?currency=${encodeURIComponent(CURR)}`),
    api('/api/v1/transactions'),
    api('/api/v1/agent/status'),
    api('/api/v1/agent/sessions')
  ]);
  PRICES_DATA = prices;
  PORTFOLIO_DATA = portfolio;
  syncCurrencySelect();
  PORTFOLIO_RISK_DATA = risk;
  NAV_DATA = nav;
  TX_DATA = tx;
  AGENT_STATUS = status;
  SESSIONS = sess.sessions || [];
  ACTIVE_SESSION_ID = SESSIONS.length ? SESSIONS[0].id : null;

  renderPortfolioLedger();
  renderSessionsSelect();
  await loadSessionMessages(ACTIVE_SESSION_ID);
  renderPricesTab();
  if (ACTIVE_NAV === 'prices') await loadDailyChart();
}

// Boot
applyTheme(document.documentElement.getAttribute('data-theme') || 'light');
initPwa();
wireEvents();

const startTab = new URLSearchParams(window.location.search).get('tab');
if (startTab && ['chat', 'ledger', 'prices'].includes(startTab)) {
  switchNav(startTab);
}

const _BOOT_T0 = Date.now();
function hideAppSplash() {
  const el = document.getElementById('appSplash');
  if (!el || el.dataset.hidden === '1') return;
  el.dataset.hidden = '1';
  const wait = Math.max(0, 850 - (Date.now() - _BOOT_T0));
  setTimeout(() => {
    el.classList.add('hide');
    setTimeout(() => { try { el.remove(); } catch {} }, 380);
  }, wait);
}

async function bootApp() {
  try {
    const res = await fetch('/api/v1/auth/session');
    if (res.status === 401) {
      showPinLockOverlay();
      hideAppSplash();
      return;
    }
    const sess = await res.json();
    PIN_ENABLED = !!sess.pin_enabled;
    if (sess.pin_enabled && !sess.pin_unlocked) {
      PIN_TOKEN = '';
      showPinLockOverlay();
      hideAppSplash();
      return;
    }
    PIN_TOKEN = sess.pin_token || '';
    await initAll();
    hideAppSplash();
  } catch (err) {
    console.error(err);
    hideAppSplash();
    showToast('Failed to load workspace data', 'err');
  }
}
bootApp();
