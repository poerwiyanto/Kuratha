/* Kuratha Local-First PWA / APK Controller (On-Device SQLite + Market Server Sync) */

const SLEEVE_COLORS = {
  cash_idr: '#0ea5e9', fx_reserve: '#0d9488', gold_bars: '#ca8a04', rdpu: '#3b82f6',
  corp_rdpt: '#6366f1', gov_bonds: '#ec4899', idx_equity: '#10b981', us_equity: '#8b5cf6'
};

let DB = null;
let MARKET_BUNDLE = null;
let MARKET_PRICES = null;
let CURR = 'IDR';
let ACTIVE_NAV = 'ledger';
let ACTIVE_CAT = 'all';
let SELECTED_ASSET = 'gold_antam_idr';
let DAILY_RANGE = '1Y';
let ACTIVE_SESSION_ID = null;
let IS_SENDING = false;
let CHAT_ABORT = null;
let PIN_UNLOCKED = false;

function esc(s) {
  return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function showToast(msg, type = 'ok') {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'show ' + (type === 'err' ? 'err' : type === 'info' ? '' : 'ok');
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.remove('show'), 3000);
}

function getMarketUrl() {
  const qp = new URLSearchParams(window.location.search).get('market');
  if (qp) return qp.replace(/\/+$/, '');
  return String(DB?.getSettings().market_server_url || 'http://127.0.0.1:8020').replace(/\/+$/, '');
}

function fmtInCurr(valIdr, curr = CURR) {
  const rates = MARKET_BUNDLE?.fx_rates || { IDR: 1 };
  const c = rates[curr] ? curr : 'IDR';
  const r = Number(rates[c] || 1);
  return fmtMoney(Number(valIdr || 0) / r, c);
}

function renderMdSimple(text) {
  return esc(text || '')
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\n/g, '<br/>');
}

/* ---------- Market Server Sync (Read-Only Public Data) ---------- */
async function syncFromMarketServer(forceRefresh = false) {
  const base = getMarketUrl();
  const meta = document.getElementById('headerSyncMeta');
  try {
    if (forceRefresh) {
      await fetch(`${base}/api/v1/market/refresh`, { method: 'POST' }).catch(() => {});
    }
    const [bundleRes, pricesRes] = await Promise.all([
      fetch(`${base}/api/v1/market/sync-bundle`),
      fetch(`${base}/api/v1/market/prices`)
    ]);
    if (!bundleRes.ok || !pricesRes.ok) throw new Error('Market server unreachable');
    MARKET_BUNDLE = await bundleRes.json();
    MARKET_PRICES = await pricesRes.json();
    await DB.saveMarketBundle(MARKET_BUNDLE);
    meta.textContent = `Prices ${MARKET_BUNDLE.as_of_date} · Market Server synced`;
    return true;
  } catch (err) {
    const cached = await DB.loadMarketBundle();
    if (cached) {
      MARKET_BUNDLE = cached;
      meta.textContent = `Offline cache (${cached.as_of_date})`;
      showToast('Using offline cached market prices', 'info');
      return true;
    }
    meta.textContent = 'Market Server offline — configure URL in Settings';
    showToast(`Market sync failed: ${err.message}`, 'err');
    return false;
  }
}

/* ---------- Render Portfolio Tab (100% On-Device) ---------- */
function renderAllPortfolio() {
  if (!DB) return;
  const snap = computePortfolioSnapshot(DB, MARKET_BUNDLE);
  const prof = DB.getInvestorProfile();
  const rebal = computeRebalancePlan(snap, prof.monthly_top_up_idr, 5.0);

  // Sync currency selector
  const cSel = document.getElementById('currSelect');
  const currs = snap.display_currencies || ['IDR'];
  if (!currs.includes(CURR)) CURR = 'IDR';
  if (cSel.dataset.opts !== currs.join(',')) {
    cSel.innerHTML = currs.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join('');
    cSel.dataset.opts = currs.join(',');
  }
  cSel.value = CURR;

  document.getElementById('heroTotal').textContent = fmtInCurr(snap.total_market_idr, CURR);
  document.getElementById('heroSub').textContent = `${snap.holdings.length} holdings · valued ${snap.as_of_date} · stored locally`;
  document.getElementById('heroKpis').innerHTML = `
    <div class="stat-chip"><div class="stat-chip-label">Walk-Away Cash</div><div class="stat-chip-val">${fmtInCurr(snap.total_walk_away_idr, CURR)}</div></div>
    <div class="stat-chip"><div class="stat-chip-label">Unrealized P/L</div><div class="stat-chip-val ${snap.total_unrealized_pnl_idr >= 0 ? 'pnl-pos' : 'pnl-neg'}">${snap.total_unrealized_pnl_pct >= 0 ? '+' : ''}${snap.total_unrealized_pnl_pct}%</div></div>
    <div class="stat-chip"><div class="stat-chip-label">Non-IDR Shield</div><div class="stat-chip-val">${snap.non_idr_shield_pct}%</div></div>`;

  // Donut + Drift
  document.getElementById('donutCenterVal').textContent = `${snap.non_idr_shield_pct}%`;
  const slices = snap.sleeves.filter(s => s.market_value_idr > 0).map(s => ({ value: s.market_value_idr, color: SLEEVE_COLORS[s.sleeve] || '#2563eb' }));
  drawDonutChart(document.getElementById('donutCanvas'), slices);
  document.getElementById('donutLegend').innerHTML = snap.sleeves.filter(s => s.current_pct > 0).map(s => `
    <div class="legend-row"><div class="legend-left"><span class="legend-dot" style="background:${SLEEVE_COLORS[s.sleeve]};"></span><span class="legend-name">${esc(s.label)}</span></div><span class="legend-val">${s.current_pct.toFixed(1)}%</span></div>`).join('') || '<div class="muted">No holdings yet</div>';

  document.getElementById('maxDriftBadge').textContent = `Max ${rebal.max_drift_pct.toFixed(1)}%`;
  document.getElementById('drift-bars').innerHTML = snap.sleeves.map(s => `
    <div class="drift-item">
      <div class="drift-head"><span class="drift-name">${esc(s.label)}</span><div class="drift-meta"><strong>${s.current_pct.toFixed(1)}%</strong> / ${s.target_pct.toFixed(1)}%</div></div>
      <div class="bar-track"><div class="bar-fill" style="width:${Math.min(100, s.current_pct)}%;background:${SLEEVE_COLORS[s.sleeve]};"></div><div class="bar-pin" style="left:${Math.min(99, s.target_pct)}%;"></div></div>
    </div>`).join('');

  // Rebalance
  const rc = document.getElementById('rebalanceCard');
  if (snap.holdings.length) {
    rc.style.display = 'block';
    document.getElementById('rebalanceSummary').textContent = rebal.summary;
    document.getElementById('rebalanceStatusBadge').textContent = rebal.needed ? 'Action Suggested' : 'Balanced';
    document.getElementById('rebalanceList').innerHTML = rebal.actions.map(a => `
      <div class="rebal-row"><div><strong>${esc(a.label)}</strong><span class="reason">${esc(a.reason)}</span></div><div class="rebal-right"><span class="badge badge-blue">${esc(a.action)}</span><div class="rebal-amt">${fmtInCurr(a.amount_idr, CURR)}</div></div></div>`).join('') || '<div class="muted" style="font-size:12.5px;">All sleeves within tolerance.</div>';
  } else {
    rc.style.display = 'none';
  }

  // Holdings Table
  document.getElementById('holdingsCountSub').textContent = `${snap.holdings.length} local SQLite position${snap.holdings.length === 1 ? '' : 's'}`;
  document.getElementById('holdings-body').innerHTML = snap.holdings.length
    ? snap.holdings.map(h => `<tr>
        <td><div class="holding-name-cell"><span class="legend-dot" style="background:${SLEEVE_COLORS[h.sleeve]};"></span><div><strong>${esc(h.name)}</strong><div class="holding-meta">${esc(h.platform)} · ${esc(h.symbol)}</div></div></div></td>
        <td class="num col-qty">${Number(h.quantity).toLocaleString(undefined, { maximumFractionDigits: 6 })} <span class="muted">${esc(h.unit_type)}</span></td>
        <td class="num"><strong>${fmtInCurr(h.market_value_idr, CURR)}</strong></td>
        <td class="num"><button class="icon-btn icon-btn-sm" data-edit-h="${h.id}">✎</button> <button class="icon-btn icon-btn-sm icon-btn-danger" data-del-h="${h.id}">✕</button></td>
      </tr>`).join('')
    : '<tr><td colspan="4" style="text-align:center;color:var(--text-soft);padding:18px;">No holdings yet. Click <strong>+ Holding</strong> or <strong>Load Sample</strong>.</td></tr>';

  // NAV Card
  const nav = computeNavResponse(DB, MARKET_BUNDLE, CURR);
  const st = nav.nav_state;
  const snaps = nav.snapshots || [];
  if (st.locked && snaps.length) {
    document.getElementById('navLatestBadge').textContent = `NAV ${Number(nav.stats.latest_nav_selected).toFixed(2)}`;
    document.getElementById('lockNavBtn').textContent = 'Reset NAV = 100';
    document.getElementById('navEmptyHint').style.display = 'none';
    document.getElementById('navStatsRow').style.display = 'grid';
    document.getElementById('navChartWrap').style.display = 'block';
    document.getElementById('navHover').style.display = 'block';
    document.getElementById('navStatsRow').innerHTML = `
      <div class="stat-chip"><div class="stat-chip-label">NAV (${nav.currency})</div><div class="stat-chip-val">${Number(nav.stats.latest_nav_selected).toFixed(2)}</div></div>
      <div class="stat-chip"><div class="stat-chip-label">Return</div><div class="stat-chip-val ${nav.stats.total_return_selected_pct >= 0 ? 'pnl-pos' : 'pnl-neg'}">${nav.stats.total_return_selected_pct >= 0 ? '+' : ''}${nav.stats.total_return_selected_pct}%</div></div>
      <div class="stat-chip"><div class="stat-chip-label">Max DD</div><div class="stat-chip-val pnl-neg">${nav.stats.max_dd_selected_pct}%</div></div>
      <div class="stat-chip"><div class="stat-chip-label">Total Units</div><div class="stat-chip-val">${Math.round(st.total_units).toLocaleString()}</div></div>`;
    drawLineChart(document.getElementById('navCanvas'), {
      dates: snaps.map(x => x.date),
      height: 175,
      fillFirst: true,
      yFmt: v => v.toFixed(1),
      hoverEl: document.getElementById('navHover'),
      series: [{ name: 'NAV', values: snaps.map(x => Number(x.nav_selected)), color: '#2563eb', width: 2.2 }]
    });
  } else {
    document.getElementById('navLatestBadge').textContent = 'Not locked';
    document.getElementById('lockNavBtn').textContent = 'Lock NAV = 100';
    document.getElementById('navEmptyHint').style.display = 'block';
    document.getElementById('navStatsRow').style.display = 'none';
    document.getElementById('navChartWrap').style.display = 'none';
    document.getElementById('navHover').style.display = 'none';
  }

  // Transactions
  const txs = DB.listTransactions(100);
  const tSum = DB.getTransactionSummary();
  document.getElementById('txSummarySub').textContent = `${tSum.tx_count} local transaction${tSum.tx_count === 1 ? '' : 's'}`;
  document.getElementById('txBody').innerHTML = txs.length
    ? txs.map(t => `<tr>
        <td><strong>${esc(t.tx_date)}</strong><br/><span class="badge ${t.tx_type === 'WITHDRAW' ? 'badge-red' : 'badge-green'}">${esc(t.tx_type)}</span></td>
        <td>${esc(t.symbol || t.sleeve)}<div class="holding-meta">${esc(t.notes || t.sleeve)}${Math.abs(t.unit_delta || 0) >= 0.01 ? ` · NAV ${t.unit_delta > 0 ? '+' : ''}${Math.round(t.unit_delta).toLocaleString()} units` : ''}</div></td>
        <td class="num"><strong>${fmtInCurr(t.amount_idr, CURR)}</strong></td>
        <td class="num"><button class="icon-btn icon-btn-sm icon-btn-danger" data-del-tx="${t.id}">✕</button></td>
      </tr>`).join('')
    : '<tr><td colspan="4" style="text-align:center;color:var(--text-soft);padding:14px;">No transactions logged yet.</td></tr>';

  // Daily Risk (On-Device GARCH + Euler CVaR)
  const wMap = {};
  snap.sleeves.forEach(s => { if (s.current_pct > 0) wMap[s.sleeve] = s.current_pct / 100; });
  const risk = computePortfolioRiskMetrics(MARKET_BUNDLE, Object.keys(wMap).length ? wMap : DB.getSettings().target_weights, CURR, prof);
  if (risk.active) {
    const a = risk.active;
    document.getElementById('portRiskRegime').textContent = a.garch.regime_label;
    document.getElementById('portRiskKpis').innerHTML = `
      <div class="stat-chip"><div class="stat-chip-label">Sortino</div><div class="stat-chip-val">${a.sortino_ratio}</div></div>
      <div class="stat-chip"><div class="stat-chip-label">Ann. Vol</div><div class="stat-chip-val">${a.ann_vol_pct}%</div></div>
      <div class="stat-chip"><div class="stat-chip-label">GARCH Vol</div><div class="stat-chip-val">${a.garch.vol_now_ann_pct}%</div></div>
      <div class="stat-chip"><div class="stat-chip-label">Max DD</div><div class="stat-chip-val pnl-neg">${a.max_drawdown_pct}%</div></div>
      <div class="stat-chip"><div class="stat-chip-label">95% CVaR</div><div class="stat-chip-val pnl-neg">${a.cvar_95_daily_pct}%</div></div>`;
    document.getElementById('portRiskAttrib').innerHTML = risk.risk_attribution.map(x => `
      <div class="attrib-row"><div class="attrib-top"><span>${esc(x.label)}</span><span class="attrib-nums">Wt ${x.weight_pct}% · Risk <strong>${x.risk_share_pct}%</strong></span></div><div class="attrib-bar-track"><div class="attrib-bar-fill" style="width:${Math.min(100, x.risk_share_pct)}%;background:${SLEEVE_COLORS[x.sleeve] || '#2563eb'};"></div></div></div>`).join('');
  }
}

/* ---------- Markets Tab ---------- */
function renderMarketsTab() {
  if (!MARKET_PRICES) return;
  const cats = MARKET_PRICES.categories || [];
  document.getElementById('cat-pills').innerHTML = `<button class="cat-pill ${ACTIVE_CAT === 'all' ? 'active' : ''}" data-cat="all">All</button>` +
    cats.map(c => `<button class="cat-pill ${ACTIVE_CAT === c.key ? 'active' : ''}" data-cat="${esc(c.key)}">${esc(c.label)}</button>`).join('');
  const q = (document.getElementById('watchlistSearch').value || '').trim().toLowerCase();
  const rows = [];
  for (const c of cats) {
    if (ACTIVE_CAT !== 'all' && ACTIVE_CAT !== c.key) continue;
    for (const it of c.items) {
      if (q && !`${it.name} ${it.symbol} ${it.key}`.toLowerCase().includes(q)) continue;
      rows.push(`<div class="asset-row ${it.key === SELECTED_ASSET ? 'active' : ''}" data-asset="${esc(it.key)}">
        <div class="asset-row-left"><div class="asset-row-name"><span class="legend-dot" style="background:${it.color};"></span><span class="nm">${esc(it.name)}</span></div><div class="asset-row-sub">${esc(it.symbol)} · ${esc(it.sub || c.label)}</div></div>
        <div class="asset-row-right"><div class="asset-price">${fmtMoney(it.latest_price, 'IDR')}</div><div class="asset-chg ${it.chg_1d_pct >= 0 ? 'pnl-pos' : 'pnl-neg'}">${it.chg_1d_pct >= 0 ? '+' : ''}${it.chg_1d_pct}%</div></div>
      </div>`);
    }
  }
  document.getElementById('prices-watchlist').innerHTML = rows.join('') || '<div class="muted">No matching assets</div>';
}

async function loadSelectedMarketChart() {
  const base = getMarketUrl();
  try {
    const res = await fetch(`${base}/api/v1/market/daily/${encodeURIComponent(SELECTED_ASSET)}?range=${DAILY_RANGE}&currency=${CURR}`);
    if (!res.ok) return;
    const d = await res.json();
    document.getElementById('selectedAssetName').textContent = SELECTED_ASSET;
    document.getElementById('selectedAssetPrice').textContent = fmtMoney(d.stats.latest, d.currency);
    document.getElementById('selectedAssetUnit').textContent = d.currency;
    document.getElementById('selectedAssetChg').textContent = `${d.stats.period_return_pct >= 0 ? '+' : ''}${d.stats.period_return_pct}% (${DAILY_RANGE})`;
    drawLineChart(document.getElementById('dailyCanvas'), {
      dates: d.dates, height: 220, fillFirst: true,
      yFmt: v => fmtMoney(v, d.currency),
      hoverEl: document.getElementById('daily-hover'),
      onHover: i => `<strong>${esc(d.dates[i])}</strong> · ${fmtMoney(d.values[i], d.currency)}`,
      series: [{ name: SELECTED_ASSET, values: d.values, color: '#2563eb', width: 2.2 }]
    });
    const r = d.risk || {};
    document.getElementById('assetRiskKpis').innerHTML = `
      <div class="stat-chip"><div class="stat-chip-label">GARCH Regime</div><div class="stat-chip-val">${esc(r.garch?.regime_label || '—')}</div></div>
      <div class="stat-chip"><div class="stat-chip-label">Sortino</div><div class="stat-chip-val">${r.sortino_ratio ?? '—'}</div></div>
      <div class="stat-chip"><div class="stat-chip-label">Max DD</div><div class="stat-chip-val pnl-neg">${r.max_drawdown_pct ?? '—'}%</div></div>
      <div class="stat-chip"><div class="stat-chip-label">95% CVaR</div><div class="stat-chip-val pnl-neg">${r.cvar_95_daily_pct ?? '—'}%</div></div>`;
  } catch {}
}

/* ---------- Copilot Tab (100% On-Device Direct LLM + Local Tools) ---------- */
function renderSessions() {
  const sessions = DB.listChatSessions();
  if (!ACTIVE_SESSION_ID && sessions.length) ACTIVE_SESSION_ID = sessions[0].id;
  const sel = document.getElementById('sessionSelect');
  sel.innerHTML = sessions.length
    ? sessions.map(s => `<option value="${s.id}" ${s.id === ACTIVE_SESSION_ID ? 'selected' : ''}>${esc(s.title)}</option>`).join('')
    : '<option value="">New Chat</option>';
  const cfg = DB.getLlmSettings();
  document.getElementById('chatSummaryStrip').textContent = `On-Device Copilot · ${cfg.provider} (${cfg.model || 'unset'}) · 11 local tools`;
}

function appendBubble(role, content, tools = [], charts = [], reasoning = '', rTok = 0) {
  const feed = document.getElementById('chat-feed');
  const div = document.createElement('div');
  div.className = `msg msg-${role}`;
  if (role === 'user') {
    div.textContent = content;
  } else {
    if (reasoning) {
      const det = document.createElement('details');
      det.className = 'thinking-box';
      det.innerHTML = `<summary><span>Thought process</span><span class="thinking-tokens">${rTok > 0 ? rTok + ' tokens' : ''}</span></summary><div class="thinking-content">${esc(reasoning)}</div>`;
      div.appendChild(det);
    }
    if (tools.length) {
      const tp = document.createElement('div');
      tp.className = 'tool-pills';
      tp.innerHTML = tools.map(t => `<span class="tool-pill">${esc(t.name)}</span>`).join('');
      div.appendChild(tp);
    }
    const body = document.createElement('div');
    body.innerHTML = renderMdSimple(content);
    div.appendChild(body);
    (charts || []).forEach(ch => renderInlineChart(div, ch));
  }
  feed.appendChild(div);
  feed.scrollTop = feed.scrollHeight;
  return div;
}

function renderActiveChat() {
  const feed = document.getElementById('chat-feed');
  feed.innerHTML = '';
  if (!ACTIVE_SESSION_ID) {
    feed.innerHTML = '<div class="welcome-card"><h2>On-Device Copilot</h2><p>All portfolio data, SQLite ledger, and 11 quant tools run directly on your device.</p></div>';
    return;
  }
  const msgs = DB.getChatMessages(ACTIVE_SESSION_ID);
  if (!msgs.length) {
    feed.innerHTML = '<div class="welcome-card"><h2>On-Device Copilot</h2><p>Ask a question below or tap any quick prompt.</p></div>';
    return;
  }
  msgs.forEach(m => appendBubble(m.role, m.content, m.tool_calls, m.charts, m.reasoning, m.reasoning_tokens));
}

async function handleSendChat(text) {
  const msg = String(text || '').trim();
  if (!msg || IS_SENDING) return;
  if (!ACTIVE_SESSION_ID) {
    ACTIVE_SESSION_ID = DB.createChatSession(msg.slice(0, 56)).id;
    renderSessions();
  }
  IS_SENDING = true;
  CHAT_ABORT = new AbortController();
  document.getElementById('chatSendBtn').style.display = 'none';
  document.getElementById('chatStopBtn').style.display = 'inline-flex';
  appendBubble('user', msg);

  const feed = document.getElementById('chat-feed');
  const liveDiv = document.createElement('div');
  liveDiv.className = 'msg msg-assistant';
  const liveTools = document.createElement('div');
  liveTools.className = 'tool-pills';
  const liveStatus = document.createElement('div');
  liveStatus.className = 'thinking-row';
  liveStatus.innerHTML = '<span class="pulse-dot"></span><span>Starting on-device Copilot…</span>';
  const liveBody = document.createElement('div');
  liveDiv.append(liveTools, liveStatus, liveBody);
  feed.appendChild(liveDiv);
  const streamedCharts = [];

  try {
    await runLocalCopilotTurn({
      sessionId: ACTIVE_SESSION_ID,
      userMessage: msg,
      db: DB,
      marketBundle: MARKET_BUNDLE,
      marketServerUrl: getMarketUrl(),
      signal: CHAT_ABORT.signal,
      onEvent: ev => {
        if (ev.type === 'status') liveStatus.querySelector('span:last-child').textContent = ev.message;
        else if (ev.type === 'tool_start') {
          const sp = document.createElement('span');
          sp.className = 'tool-pill';
          sp.textContent = ev.name;
          liveTools.appendChild(sp);
        } else if (ev.type === 'chart') streamedCharts.push(ev.chart);
        else if (ev.type === 'portfolio_updated') renderAllPortfolio();
        else if (ev.type === 'message') {
          liveStatus.remove();
          if (ev.message.reasoning) {
            const det = document.createElement('details');
            det.className = 'thinking-box';
            det.innerHTML = `<summary><span>Thought process</span><span class="thinking-tokens">${ev.message.reasoning_tokens || ''}</span></summary><div class="thinking-content">${esc(ev.message.reasoning)}</div>`;
            liveDiv.insertBefore(det, liveTools);
          }
          liveBody.innerHTML = renderMdSimple(ev.message.content);
          (ev.message.charts || streamedCharts).forEach(ch => renderInlineChart(liveDiv, ch));
        } else if (ev.type === 'stopped') {
          liveStatus.remove();
          liveBody.innerHTML = '<div class="muted" style="font-size:12px;"><em>Stopped by user.</em></div>';
        } else if (ev.type === 'error') {
          liveStatus.remove();
          liveBody.innerHTML = `<div class="callout callout-amber"><div><strong>Error:</strong> ${esc(ev.message)}</div></div>`;
        }
        feed.scrollTop = feed.scrollHeight;
      }
    });
    renderSessions();
  } finally {
    IS_SENDING = false;
    CHAT_ABORT = null;
    document.getElementById('chatSendBtn').style.display = 'inline-flex';
    document.getElementById('chatStopBtn').style.display = 'none';
  }
}

/* ---------- Navigation & Events ---------- */
function switchNav(nav) {
  ACTIVE_NAV = nav;
  ['ledger', 'prices', 'chat'].forEach(k => {
    document.getElementById(`view-${k}`).style.display = k === nav ? 'block' : 'none';
  });
  document.querySelectorAll('[data-nav]').forEach(b => b.classList.toggle('active', b.dataset.nav === nav));
  if (nav === 'prices') { renderMarketsTab(); loadSelectedMarketChart(); }
  if (nav === 'chat') { renderSessions(); redrawInlineCharts(document.getElementById('chat-feed')); }
}

function wireEvents() {
  document.querySelectorAll('[data-nav]').forEach(b => b.addEventListener('click', () => switchNav(b.dataset.nav)));
  document.getElementById('currSelect').addEventListener('change', e => {
    CURR = e.target.value;
    renderAllPortfolio();
    if (ACTIVE_NAV === 'prices') loadSelectedMarketChart();
  });
  document.getElementById('themeBtn').addEventListener('click', () => {
    const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    renderAllPortfolio();
  });
  document.getElementById('syncMarketBtn').addEventListener('click', async () => {
    await syncFromMarketServer(false);
    renderAllPortfolio();
    if (ACTIVE_NAV === 'prices') { renderMarketsTab(); loadSelectedMarketChart(); }
    showToast('Market prices synced');
  });

  // Load Sample Portfolio (Rp 10M)
  document.getElementById('loadSampleBtn').addEventListener('click', () => {
    DB.upsertHolding({ sleeve: 'cash_idr', symbol: 'IDR', name: 'IDR Cash / Deposito', platform: 'Bank', quantity: 2000000, unit_type: 'idr' });
    DB.upsertHolding({ sleeve: 'fx_reserve', symbol: 'SGD', name: 'SGD Reserve', platform: 'Bank', quantity: 200, unit_type: 'sgd', avg_cost_idr: 13500 });
    DB.upsertHolding({ sleeve: 'gold_bars', symbol: 'GOLD_ANTAM', name: 'Antam Gold', platform: 'Vault', quantity: 1.5, unit_type: 'gram', avg_cost_idr: 1500000 });
    DB.upsertHolding({ sleeve: 'idx_equity', symbol: 'BBCA.JK', name: 'Bank Central Asia', platform: 'Broker', quantity: 300, unit_type: 'share', avg_cost_idr: 8000 });
    renderAllPortfolio();
    showToast('Sample holdings added to local SQLite');
  });

  // Holding Modal
  const openHModal = (h = null) => {
    document.getElementById('holdingModalTitle').textContent = h ? 'Edit Holding' : 'Add Holding';
    document.getElementById('hId').value = h ? h.id : '';
    document.getElementById('hSleeve').value = h ? h.sleeve : 'cash_idr';
    document.getElementById('hSymbol').value = h ? h.symbol : 'IDR';
    document.getElementById('hName').value = h ? h.name : '';
    document.getElementById('hPlatform').value = h ? h.platform : 'Manual';
    document.getElementById('hQty').value = h ? h.quantity : '';
    document.getElementById('hUnit').value = h ? h.unit_type : 'idr';
    document.getElementById('hCost').value = h ? h.avg_cost_idr : 0;
    document.getElementById('hManualPrice').value = h?.manual_price_idr ?? '';
    document.getElementById('holdingModal').classList.add('open');
  };
  document.getElementById('openAddHoldingBtn').addEventListener('click', () => openHModal(null));
  document.getElementById('closeHoldingModalBtn').addEventListener('click', () => document.getElementById('holdingModal').classList.remove('open'));
  document.getElementById('cancelHoldingModalBtn').addEventListener('click', () => document.getElementById('holdingModal').classList.remove('open'));
  document.getElementById('saveHoldingBtn').addEventListener('click', () => {
    try {
      DB.upsertHolding({
        id: document.getElementById('hId').value || null,
        sleeve: document.getElementById('hSleeve').value,
        symbol: document.getElementById('hSymbol').value,
        name: document.getElementById('hName').value,
        platform: document.getElementById('hPlatform').value,
        quantity: Number(document.getElementById('hQty').value),
        unit_type: document.getElementById('hUnit').value,
        avg_cost_idr: Number(document.getElementById('hCost').value || 0),
        manual_price_idr: document.getElementById('hManualPrice').value ? Number(document.getElementById('hManualPrice').value) : null
      });
      document.getElementById('holdingModal').classList.remove('open');
      renderAllPortfolio();
      showToast('Holding saved in local SQLite');
    } catch (err) { showToast(err.message, 'err'); }
  });
  document.getElementById('holdings-body').addEventListener('click', e => {
    const eb = e.target.closest('[data-edit-h]');
    if (eb) { openHModal(DB.getHolding(Number(eb.dataset.editH))); return; }
    const dbBtn = e.target.closest('[data-del-h]');
    if (dbBtn) { DB.deleteHolding(Number(dbBtn.dataset.delH)); renderAllPortfolio(); showToast('Holding deleted'); }
  });

  // Lock NAV
  document.getElementById('lockNavBtn').addEventListener('click', () => {
    try {
      const snap = computePortfolioSnapshot(DB, MARKET_BUNDLE);
      DB.lockInitialNav(snap.as_of_date, snap.total_market_idr, snap.sgdidr_rate, 100.0);
      renderAllPortfolio();
      showToast('Locked portfolio NAV = 100.00');
    } catch (err) { showToast(err.message, 'err'); }
  });

  // Transactions Modal
  const syncTxUi = () => {
    const snap = computePortfolioSnapshot(DB, MARKET_BUNDLE);
    const txType = document.getElementById('txType').value;
    const hid = Number(document.getElementById('txHoldingId').value || 0);
    const h = snap.holdings.find(x => x.id === hid);
    document.getElementById('txQtyWrap').style.display = (h && h.unit_type !== 'idr') ? 'block' : 'none';
    document.getElementById('txCashWrap').style.display = (txType === 'BUY' || txType === 'SELL') ? 'block' : 'none';
    const amt = Number(document.getElementById('txAmount').value || 0);
    const navSt = DB.getNavState();
    let txt = h ? `Holding: ${h.name} (${txType})` : 'Log-only transaction';
    if (navSt.locked && (txType === 'DEPOSIT' || txType === 'WITHDRAW') && amt > 0) {
      const nv = computeNavResponse(DB, MARKET_BUNDLE, 'IDR').stats.latest_nav_idr || 100;
      const u = Math.round(amt / nv);
      txt += ` · NAV ${txType === 'DEPOSIT' ? '+' : '−'}${u.toLocaleString()} units`;
    }
    document.getElementById('txImpactPreview').textContent = txt;
  };
  document.getElementById('openTxModalBtn').addEventListener('click', () => {
    const snap = computePortfolioSnapshot(DB, MARKET_BUNDLE);
    document.getElementById('txDate').value = new Date().toISOString().slice(0, 10);
    document.getElementById('txAmount').value = '';
    document.getElementById('txQty').value = '';
    document.getElementById('txFee').value = '0';
    document.getElementById('txNotes').value = '';
    const sel = document.getElementById('txHoldingId');
    sel.innerHTML = snap.holdings.map(h => `<option value="${h.id}">${esc(h.name)} (${esc(h.symbol)})</option>`).join('') + '<option value="">Log only</option>';
    const cSel = document.getElementById('txCashHoldingId');
    cSel.innerHTML = '<option value="">None</option>' + snap.holdings.filter(h => h.sleeve === 'cash_idr' || h.sleeve === 'fx_reserve').map(h => `<option value="${h.id}">${esc(h.name)}</option>`).join('');
    syncTxUi();
    document.getElementById('txModal').classList.add('open');
  });
  ['txType', 'txHoldingId', 'txAmount', 'txQty'].forEach(id => document.getElementById(id).addEventListener('input', syncTxUi));
  document.getElementById('txType').addEventListener('change', syncTxUi);
  document.getElementById('txHoldingId').addEventListener('change', syncTxUi);
  document.getElementById('closeTxModalBtn').addEventListener('click', () => document.getElementById('txModal').classList.remove('open'));
  document.getElementById('cancelTxModalBtn').addEventListener('click', () => document.getElementById('txModal').classList.remove('open'));
  document.getElementById('saveTxBtn').addEventListener('click', () => {
    try {
      applyTransactionToPortfolio(DB, {
        tx_date: document.getElementById('txDate').value,
        tx_type: document.getElementById('txType').value,
        holding_id: document.getElementById('txHoldingId').value ? Number(document.getElementById('txHoldingId').value) : null,
        cash_holding_id: document.getElementById('txCashHoldingId').value ? Number(document.getElementById('txCashHoldingId').value) : null,
        quantity: Number(document.getElementById('txQty').value || 0),
        amount_idr: Number(document.getElementById('txAmount').value || 0),
        fee_idr: Number(document.getElementById('txFee').value || 0),
        notes: document.getElementById('txNotes').value
      }, MARKET_BUNDLE);
      document.getElementById('txModal').classList.remove('open');
      renderAllPortfolio();
      showToast('Transaction saved & holdings updated');
    } catch (err) { showToast(err.message, 'err'); }
  });
  document.getElementById('txBody').addEventListener('click', e => {
    const b = e.target.closest('[data-del-tx]');
    if (!b) return;
    revertTransactionFromPortfolio(DB, Number(b.dataset.delTx), MARKET_BUNDLE);
    renderAllPortfolio();
    showToast('Transaction deleted & reverted');
  });

  // Target Mix Modal
  document.getElementById('openTargetModalBtn').addEventListener('click', () => {
    const tw = DB.getSettings().target_weights || {};
    document.getElementById('targetInputsWrap').innerHTML = SLEEVE_NAMES.map(s => `
      <div class="fld-group"><label class="fld" for="tw_${s}">${esc(SLEEVE_LABELS[s])} (%)</label><input type="number" id="tw_${s}" data-tw="${s}" step="0.5" value="${((tw[s] || 0) * 100).toFixed(1)}" /></div>`).join('');
    document.getElementById('targetModal').classList.add('open');
  });
  document.getElementById('closeTargetModalBtn').addEventListener('click', () => document.getElementById('targetModal').classList.remove('open'));
  document.getElementById('cancelTargetModalBtn').addEventListener('click', () => document.getElementById('targetModal').classList.remove('open'));
  document.getElementById('saveTargetsBtn').addEventListener('click', () => {
    const raw = {}; let sum = 0;
    document.querySelectorAll('[data-tw]').forEach(el => { const v = Math.max(0, Number(el.value || 0)); raw[el.dataset.tw] = v; sum += v; });
    if (sum <= 0) { showToast('Total must be > 0%', 'err'); return; }
    const norm = {}; Object.entries(raw).forEach(([k, v]) => { norm[k] = Number((v / sum).toFixed(4)); });
    DB.updateSettings({ target_weights: norm, strategy: 'custom' });
    document.getElementById('targetModal').classList.remove('open');
    renderAllPortfolio();
    showToast('Target weights saved');
  });

  // Export & Import JSON Backup
  document.getElementById('exportDataBtn').addEventListener('click', () => {
    const blob = new Blob([JSON.stringify(DB.exportAllJson(), null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = `kuratha-local-backup-${new Date().toISOString().slice(0, 10)}.json`;
    a.click(); URL.revokeObjectURL(url);
    showToast('Local SQLite backup exported');
  });
  document.getElementById('importDataBtn').addEventListener('click', () => document.getElementById('importFileInput').click());
  document.getElementById('importFileInput').addEventListener('change', async e => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const json = JSON.parse(await file.text());
      await DB.importAllJson(json);
      renderAllPortfolio();
      showToast('Backup imported into local SQLite');
    } catch (err) { showToast(`Import failed: ${err.message}`, 'err'); }
    e.target.value = '';
  });

  // Markets events
  document.getElementById('cat-pills').addEventListener('click', e => {
    const b = e.target.closest('[data-cat]');
    if (b) { ACTIVE_CAT = b.dataset.cat; renderMarketsTab(); }
  });
  document.getElementById('watchlistSearch').addEventListener('input', renderMarketsTab);
  document.getElementById('prices-watchlist').addEventListener('click', e => {
    const r = e.target.closest('[data-asset]');
    if (r) { SELECTED_ASSET = r.dataset.asset; renderMarketsTab(); loadSelectedMarketChart(); }
  });
  document.getElementById('tfRow').addEventListener('click', e => {
    const b = e.target.closest('[data-tf]');
    if (!b) return;
    DAILY_RANGE = b.dataset.tf;
    document.querySelectorAll('.tf-btn').forEach(x => x.classList.toggle('active', x.dataset.tf === DAILY_RANGE));
    loadSelectedMarketChart();
  });

  // Copilot events
  document.getElementById('chatSendBtn').addEventListener('click', () => {
    const inp = document.getElementById('chatInput');
    const txt = inp.value; inp.value = '';
    handleSendChat(txt);
  });
  document.getElementById('chatStopBtn').addEventListener('click', () => { if (CHAT_ABORT) CHAT_ABORT.abort(); });
  document.querySelectorAll('.chip').forEach(c => c.addEventListener('click', () => handleSendChat(c.dataset.prompt)));
  document.getElementById('newSessionBtn').addEventListener('click', () => {
    ACTIVE_SESSION_ID = DB.createChatSession('New Portfolio Chat').id;
    renderSessions(); renderActiveChat();
  });
  document.getElementById('delSessionBtn').addEventListener('click', () => {
    if (!ACTIVE_SESSION_ID) return;
    DB.deleteChatSession(ACTIVE_SESSION_ID);
    ACTIVE_SESSION_ID = null;
    renderSessions(); renderActiveChat();
  });
  document.getElementById('sessionSelect').addEventListener('change', e => {
    ACTIVE_SESSION_ID = Number(e.target.value) || null;
    renderActiveChat();
  });

  // Settings Modal
  const syncProvUi = () => {
    document.getElementById('llmBaseUrlWrap').style.display = document.getElementById('llmProvider').value === 'openai' ? 'block' : 'none';
  };
  document.getElementById('llmProvider').addEventListener('change', syncProvUi);
  document.getElementById('openCopilotSettingsBtn').addEventListener('click', () => {
    const s = DB.getSettings();
    const cfg = s.llm_config || {};
    document.getElementById('marketServerUrl').value = s.market_server_url || 'http://127.0.0.1:8020';
    document.getElementById('llmProvider').value = cfg.provider || 'openrouter';
    document.getElementById('llmModel').value = cfg.model || 'google/gemini-2.5-flash';
    document.getElementById('llmBaseUrl').value = cfg.base_url || '';
    document.getElementById('llmApiKey').value = cfg.api_key || '';
    syncProvUi();
    document.getElementById('copilotSettingsModal').classList.add('open');
  });
  document.getElementById('closeCopilotSettingsBtn').addEventListener('click', () => document.getElementById('copilotSettingsModal').classList.remove('open'));
  document.getElementById('cancelCopilotSettingsBtn').addEventListener('click', () => document.getElementById('copilotSettingsModal').classList.remove('open'));
  document.getElementById('saveCopilotSettingsBtn').addEventListener('click', async () => {
    DB.updateSettings({
      market_server_url: document.getElementById('marketServerUrl').value.trim(),
      llm_config: {
        provider: document.getElementById('llmProvider').value,
        model: document.getElementById('llmModel').value.trim(),
        base_url: document.getElementById('llmBaseUrl').value.trim(),
        api_key: document.getElementById('llmApiKey').value.trim()
      }
    });
    document.getElementById('copilotSettingsModal').classList.remove('open');
    renderSessions();
    await syncFromMarketServer(false);
    renderAllPortfolio();
    showToast('Local settings saved');
  });

  // Local PIN Modal & Lock Screen
  document.getElementById('pinSecurityBtn').addEventListener('click', () => {
    const hasPin = !!DB.getSecurityConfig().pin_hash;
    document.getElementById('pinStatusBanner').innerHTML = hasPin
      ? '<span class="badge badge-green">Active</span> Local PIN enabled (PBKDF2-SHA256 in on-device SQLite).'
      : '<span class="badge badge-amber">Off</span> Set a 4–8 digit PIN to lock app on every open.';
    document.getElementById('secClearPinWrap').style.display = hasPin ? 'block' : 'none';
    document.getElementById('secNewPin').value = '';
    document.getElementById('secConfirmPin').value = '';
    document.getElementById('secClearPin').checked = false;
    document.getElementById('pinSecurityModal').classList.add('open');
  });
  document.getElementById('closePinModalBtn').addEventListener('click', () => document.getElementById('pinSecurityModal').classList.remove('open'));
  document.getElementById('cancelPinModalBtn').addEventListener('click', () => document.getElementById('pinSecurityModal').classList.remove('open'));
  document.getElementById('savePinBtn').addEventListener('click', async () => {
    const clear = document.getElementById('secClearPin').checked;
    if (clear) {
      DB.updateSettings({ security_config: { pin_hash: '', pin_updated_at: null } });
      await DB.persistNow();
      document.getElementById('pinSecurityModal').classList.remove('open');
      showToast('Local PIN disabled');
      return;
    }
    const p1 = document.getElementById('secNewPin').value.trim();
    const p2 = document.getElementById('secConfirmPin').value.trim();
    if (!/^\d{4,8}$/.test(p1)) { showToast('PIN must be 4–8 digits', 'err'); return; }
    if (p1 !== p2) { showToast('PIN confirmation mismatch', 'err'); return; }
    const hash = await hashPinLocal(p1);
    DB.updateSettings({ security_config: { pin_hash: hash, pin_updated_at: new Date().toISOString() } });
    await DB.persistNow();
    PIN_UNLOCKED = true;
    document.getElementById('pinSecurityModal').classList.remove('open');
    showToast('Local Security PIN saved');
  });

  document.getElementById('pinLockForm').addEventListener('submit', async e => {
    e.preventDefault();
    const err = document.getElementById('pinLockErr');
    const pin = document.getElementById('pinLockInput').value.trim();
    const ok = await verifyPinLocal(pin, DB.getSecurityConfig().pin_hash);
    if (!ok) {
      err.textContent = 'Invalid security PIN.';
      err.style.display = 'block';
      return;
    }
    PIN_UNLOCKED = true;
    err.style.display = 'none';
    document.getElementById('pinLockOverlay').style.display = 'none';
    await syncFromMarketServer(false);
    renderAllPortfolio();
    renderSessions();
    renderActiveChat();
  });
}

/* ---------- Boot ---------- */
async function bootLocalApp() {
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('./sw.js').catch(() => {});
  wireEvents();
  DB = await new LocalPortfolioDB().init();

  const hasPin = !!DB.getSecurityConfig().pin_hash;
  if (hasPin && !PIN_UNLOCKED) {
    document.getElementById('pinLockOverlay').style.display = 'flex';
    document.getElementById('pinLockInput').focus();
    return;
  }
  await syncFromMarketServer(false);
  renderAllPortfolio();
  renderSessions();
  renderActiveChat();
}

bootLocalApp().catch(err => {
  console.error(err);
  showToast(`Boot error: ${err.message}`, 'err');
});
