/* Kuratha On-Device Copilot Engine (Direct Client -> OpenRouter / OpenAI / Gemini + 11 Local Quant Tools) */

const LOCAL_TOOL_SCHEMAS = [
  { type: 'function', function: { name: 'get_portfolio_state', description: 'Return current live portfolio snapshot, holdings, sleeve weights, drift, and saved investor profile from local on-device SQLite.', parameters: { type: 'object', properties: {}, required: [] } } },
  { type: 'function', function: { name: 'get_market_snapshot', description: 'Return latest synced market prices, FX rates, and macro indicators (BI rate, inflation, US yields).', parameters: { type: 'object', properties: {}, required: [] } } },
  { type: 'function', function: { name: 'run_wind_tunnel_forecast', description: 'Run dual-engine Monte Carlo forecast (Moving Block Bootstrap vs GARCH(1,1) Student-t t-Copula) on-device. Defaults to live holdings weights & value.', parameters: { type: 'object', properties: { currency: { type: 'string', enum: ['IDR', 'SGD'] }, horizons: { type: 'array', items: { type: 'integer' } }, initial_lump_sum: { type: 'number' }, monthly_top_up: { type: 'number' }, apply_realistic_haircuts: { type: 'boolean' }, weight_source: { type: 'string', enum: ['current', 'target'] }, weights: { type: 'object' } }, required: [] } } },
  { type: 'function', function: { name: 'run_historical_backtest', description: 'Backtest portfolio from 2010-2026 on-device in IDR and SGD.', parameters: { type: 'object', properties: { start_amount_idr: { type: 'number' }, monthly_top_up_idr: { type: 'number' }, weight_source: { type: 'string', enum: ['current', 'target'] }, weights: { type: 'object' } }, required: [] } } },
  { type: 'function', function: { name: 'run_severe_crisis_stress', description: 'Stress-test portfolio through 1998 Asian Financial Crisis (IDR, Real CPI-adjusted, SGD) and 2008 Global Financial Crisis on-device.', parameters: { type: 'object', properties: { weight_source: { type: 'string', enum: ['current', 'target'] }, weights: { type: 'object' } }, required: [] } } },
  { type: 'function', function: { name: 'analyze_correlations_and_tail_risk', description: 'Compute monthly correlation matrix across all 8 sleeves in IDR and SGD on-device.', parameters: { type: 'object', properties: {}, required: [] } } },
  { type: 'function', function: { name: 'compute_rebalance_plan', description: 'Compute drift vs target and recommended buy/trim actions on-device.', parameters: { type: 'object', properties: { monthly_top_up_idr: { type: 'number' }, drift_band_pct: { type: 'number' } }, required: [] } } },
  { type: 'function', function: { name: 'get_daily_risk_metrics', description: 'Compute daily GARCH(1,1) Student-t risk regime, Sortino, Ann. Vol, Max/Current DD, 95% CVaR, and Euler sleeve crash-risk attribution on-device.', parameters: { type: 'object', properties: { currency: { type: 'string' } }, required: [] } } },
  { type: 'function', function: { name: 'manage_nav_and_transactions', description: 'Read or log transactions (DEPOSIT, WITHDRAW, BUY, SELL, DIVIDEND) linked to holdings and unitized Base-100 NAV in local SQLite.', parameters: { type: 'object', properties: { action: { type: 'string', enum: ['get_nav', 'lock_nav', 'list_transactions', 'add_transaction', 'delete_transaction'] }, transaction: { type: 'object' }, transaction_id: { type: 'integer' } }, required: ['action'] } } },
  { type: 'function', function: { name: 'update_portfolio', description: 'Add, update, or delete holdings in local on-device SQLite, or update target weights / investor profile.', parameters: { type: 'object', properties: { action: { type: 'string', enum: ['add_holding', 'update_holding', 'delete_holding', 'set_target_weights', 'update_investor_profile'] }, holding: { type: 'object' }, holding_id: { type: 'integer' }, target_weights: { type: 'object' }, profile_patch: { type: 'object' } }, required: ['action'] } } },
  { type: 'function', function: { name: 'analyze_stock_fundamentals', description: 'Analyze any IDX (.JK) or US stock ticker earnings trend, quality (Warren Buffett lens), and valuation/cycle (Howard Marks lens) via Market Server public fundamentals endpoint.', parameters: { type: 'object', properties: { ticker: { type: 'string' }, market: { type: 'string', enum: ['auto', 'IDX', 'US'] } }, required: ['ticker'] } } }
];

const BRAVE_SEARCH_TOOL_SCHEMA = {
  type: 'function',
  function: {
    name: 'brave_web_search',
    description: 'Search the live web using Brave Search. ONLY use this tool when the user asks about external general knowledge, recent news, regulations, or macro events that cannot be answered by the portfolio, market, or quant tools.',
    parameters: {
      type: 'object',
      properties: {
        query: { type: 'string', description: 'Concise web search query' },
        count: { type: 'integer', description: 'Number of results (1-10, default 5)' }
      },
      required: ['query']
    }
  }
};

function _resolveLocalWeights(db, snap, rawW, weightSource) {
  if (rawW && typeof rawW === 'object') {
    const clean = {};
    let s = 0;
    for (const [k, v] of Object.entries(rawW)) {
      if (SLEEVE_NAMES.includes(k) && Number(v) > 0) { clean[k] = Number(v); s += Number(v); }
    }
    if (s > 0) {
      Object.keys(clean).forEach(k => { clean[k] /= s; });
      return { weights: clean, basis: 'custom' };
    }
  }
  const src = String(weightSource || 'current').toLowerCase();
  if (src !== 'target' && snap.total_market_idr > 0) {
    const live = {};
    let s = 0;
    for (const sl of snap.sleeves) if (sl.current_pct > 0) { live[sl.sleeve] = sl.current_pct / 100; s += sl.current_pct / 100; }
    if (s > 0) { Object.keys(live).forEach(k => { live[k] /= s; }); return { weights: live, basis: 'holdings' }; }
  }
  const tw = db.getSettings().target_weights || {};
  const cleanTw = {};
  let s = 0;
  for (const [k, v] of Object.entries(tw)) if (SLEEVE_NAMES.includes(k) && Number(v) > 0) { cleanTw[k] = Number(v); s += Number(v); }
  if (s > 0) Object.keys(cleanTw).forEach(k => { cleanTw[k] /= s; });
  return { weights: cleanTw, basis: 'target' };
}

async function executeLocalTool(name, args, db, marketBundle, marketServerUrl) {
  const a = args || {};
  const charts = [];
  let updated = false;
  const snap = computePortfolioSnapshot(db, marketBundle);
  const prof = db.getInvestorProfile();

  if (name === 'get_portfolio_state') {
    return { result: { snapshot: snap, settings: db.getSettings() }, charts, updated };
  }
  if (name === 'get_market_snapshot') {
    return { result: { as_of_date: marketBundle?.as_of_date, fx_rates: marketBundle?.fx_rates, latest_prices: marketBundle?.latest_prices, macro: marketBundle?.macro }, charts, updated };
  }
  if (name === 'run_wind_tunnel_forecast') {
    const { weights, basis } = _resolveLocalWeights(db, snap, a.weights, a.weight_source);
    const curr = String(a.currency || 'IDR').toUpperCase() === 'SGD' ? 'SGD' : 'IDR';
    const defInit = snap.total_market_idr > 0 ? snap.total_market_idr : 100_000_000;
    const initAmt = Number(a.initial_lump_sum ?? (curr === 'SGD' ? defInit / snap.sgdidr_rate : defInit));
    const moTop = Number(a.monthly_top_up ?? (curr === 'SGD' ? (prof.monthly_top_up_idr || 0) / snap.sgdidr_rate : (prof.monthly_top_up_idr || 0)));
    const horizons = Array.isArray(a.horizons) && a.horizons.length ? a.horizons.map(Number) : [10];
    const frame = buildCustomReturnsFrame(marketBundle, { ...prof, currency: curr, fx_weights: snap.fx_breakdown });
    const longestH = Math.max(...horizons);
    const res = runWindTunnelLocal(frame, weights, { currency: curr, initial_lump_sum: initAmt, monthly_top_up: moTop, horizon_years: longestH, apply_realistic_haircuts: !!a.apply_realistic_haircuts });
    if (res.fan_chart) charts.push({ type: 'fan', title: `Wind Tunnel Fan (${longestH}Y, ${curr})`, currency: curr, data: res.fan_chart });
    if (res.histogram) charts.push({ type: 'histogram', title: `Terminal Wealth (${longestH}Y, ${curr})`, currency: curr, n_paths: res.n_paths, data: res.histogram });
    const { fan_chart, histogram, ...llmRes } = res;
    llmRes.weights_basis = basis;
    return { result: llmRes, charts, updated };
  }
  if (name === 'run_historical_backtest') {
    const { weights, basis } = _resolveLocalWeights(db, snap, a.weights, a.weight_source);
    const dfId = buildCustomReturnsFrame(marketBundle, { ...prof, currency: 'IDR', fx_weights: snap.fx_breakdown });
    const dfSg = buildCustomReturnsFrame(marketBundle, { ...prof, currency: 'SGD', fx_weights: snap.fx_breakdown });
    const startAmt = Number(a.start_amount_idr ?? (snap.total_market_idr > 0 ? snap.total_market_idr : 100_000_000));
    const res = runHistoricalBacktestLocal(dfId, dfSg, weights, startAmt, Number(a.monthly_top_up_idr ?? prof.monthly_top_up_idr ?? 0));
    res.weights_basis = basis;
    if (res.chart) charts.push({ type: 'backtest', title: 'Historical Backtest (2010–2026, IDR)', currency: 'IDR', data: res.chart });
    const { chart, ...llmRes } = res;
    return { result: llmRes, charts, updated };
  }
  if (name === 'run_severe_crisis_stress') {
    const { weights, basis } = _resolveLocalWeights(db, snap, a.weights, a.weight_source);
    const res = runSevereCrisisStressLocal(marketBundle, weights);
    res.weights_basis = basis;
    return { result: res, charts, updated };
  }
  if (name === 'analyze_correlations_and_tail_risk') {
    const dfId = buildCustomReturnsFrame(marketBundle, { ...prof, currency: 'IDR', fx_weights: snap.fx_breakdown });
    const dfSg = buildCustomReturnsFrame(marketBundle, { ...prof, currency: 'SGD', fx_weights: snap.fx_breakdown });
    const res = analyzeCorrelationsLocal(dfId, dfSg);
    charts.push({ type: 'correlation', title: 'Monthly Correlation Matrix (IDR)', data: res });
    return { result: res, charts, updated };
  }
  if (name === 'compute_rebalance_plan') {
    return { result: computeRebalancePlan(snap, Number(a.monthly_top_up_idr ?? prof.monthly_top_up_idr ?? 0), Number(a.drift_band_pct ?? 5)), charts, updated };
  }
  if (name === 'get_daily_risk_metrics') {
    const { weights } = _resolveLocalWeights(db, snap, null, 'current');
    return { result: computePortfolioRiskMetrics(marketBundle, weights, String(a.currency || 'IDR').toUpperCase(), prof), charts, updated };
  }
  if (name === 'manage_nav_and_transactions') {
    if (a.action === 'get_nav') return { result: computeNavResponse(db, marketBundle, 'IDR'), charts, updated };
    if (a.action === 'lock_nav') {
      const st = db.lockInitialNav(snap.as_of_date, snap.total_market_idr, snap.sgdidr_rate, 100.0);
      return { result: { status: 'locked', nav_state: st }, charts, updated: true };
    }
    if (a.action === 'list_transactions') return { result: { transactions: db.listTransactions(50), summary: db.getTransactionSummary() }, charts, updated };
    if (a.action === 'add_transaction') {
      const tx = applyTransactionToPortfolio(db, a.transaction || {}, marketBundle);
      return { result: { status: 'saved', transaction: tx }, charts, updated: true };
    }
    if (a.action === 'delete_transaction') {
      const tx = revertTransactionFromPortfolio(db, a.transaction_id, marketBundle);
      return { result: { status: tx ? 'deleted' : 'not_found' }, charts, updated: !!tx };
    }
  }
  if (name === 'update_portfolio') {
    if (a.action === 'add_holding' || a.action === 'update_holding') {
      const h = db.upsertHolding(a.holding || {});
      return { result: { status: 'saved', holding: h }, charts, updated: true };
    }
    if (a.action === 'delete_holding') {
      db.deleteHolding(a.holding_id);
      return { result: { status: 'deleted' }, charts, updated: true };
    }
    if (a.action === 'set_target_weights') {
      db.updateSettings({ target_weights: a.target_weights, strategy: 'custom' });
      return { result: { status: 'saved' }, charts, updated: true };
    }
    if (a.action === 'update_investor_profile') {
      db.updateSettings({ investor_profile: a.profile_patch });
      return { result: { status: 'saved', investor_profile: db.getInvestorProfile() }, charts, updated: true };
    }
  }
  if (name === 'analyze_stock_fundamentals') {
    const tk = encodeURIComponent(String(a.ticker || '').trim());
    const mk = encodeURIComponent(String(a.market || 'auto'));
    const base = String(marketServerUrl || '').replace(/\/+$/, '');
    const resp = await fetch(`${base}/api/v1/market/fundamentals/${tk}?market=${mk}`);
    const data = await resp.json();
    return { result: data, charts, updated };
  }
  if (name === 'brave_web_search') {
    const q = String(a.query || '').trim();
    if (!q) return { result: { error: 'Search query is required.' }, charts, updated };
    const braveKey = String(db.getLlmSettings()?.brave_api_key || '').trim();
    if (!braveKey) return { result: { error: 'Brave Search API key is not configured in Copilot Settings.' }, charts, updated };
    const count = Math.min(10, Math.max(1, Number(a.count || 5)));
    const base = String(marketServerUrl || '').replace(/\/+$/, '');
    const resp = await fetch(`${base}/api/v1/market/brave-search?q=${encodeURIComponent(q)}&count=${count}`, {
      headers: { 'X-Brave-Api-Key': braveKey }
    });
    const data = await resp.json().catch(() => ({ error: `Brave Search HTTP ${resp.status}` }));
    return { result: resp.ok ? data : { error: data.detail || data.error || `Brave Search HTTP ${resp.status}` }, charts, updated };
  }
  return { result: { error: `Unknown tool: ${name}` }, charts, updated };
}

function _buildLocalSystemPrompt(prof, snap, hasBraveSearch = false) {
  const braveLine = hasBraveSearch
    ? '\nYou also have access to brave_web_search — ONLY use it for external general knowledge, recent news, or macro/regulatory questions that cannot be answered by your portfolio, market, or quant tools. Cite sources as markdown links.'
    : '';
  return `You are Kuratha's local-first AI Portfolio Copilot running directly on the user's device.
All portfolio data stays strictly in on-device SQLite. NEVER guess numbers — always call your deterministic tools.
Live Portfolio Value: Rp ${Number(snap.total_market_idr || 0).toLocaleString()} (Non-IDR Shield: ${snap.non_idr_shield_pct}%).
Investor Profile: ${JSON.stringify(prof)}.
For stock tickers (IDX .JK or US), call analyze_stock_fundamentals and present a structured Warren Buffett (Moat, ROE/ROIC, Owner Earnings FCF Quality, Balance Sheet) + Howard Marks (Valuation, Cycle Positioning, Margin of Safety) verdict.${braveLine}`;
}

function _waitForVisibleOnline() {
  return new Promise(resolve => {
    const ready = () => (typeof document === 'undefined' || document.visibilityState === 'visible') && (typeof navigator === 'undefined' || navigator.onLine !== false);
    if (ready()) { resolve(); return; }
    const done = () => {
      if (!ready()) return;
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', done);
      if (typeof window !== 'undefined') window.removeEventListener('online', done);
      setTimeout(resolve, 400);
    };
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', done);
    if (typeof window !== 'undefined') window.addEventListener('online', done);
  });
}

async function _fetchWithWakeRetry(url, init, onStatus) {
  const maxAttempts = 4;
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    try {
      return await fetch(url, init);
    } catch (err) {
      if (err && err.name === 'AbortError') throw err;
      if (attempt >= maxAttempts) throw err;
      if (onStatus) onStatus('Connection paused in background · resuming...');
      await _waitForVisibleOnline();
      await new Promise(r => setTimeout(r, 700 * attempt));
    }
  }
}

async function runLocalCopilotTurn({ sessionId, userMessage, db, marketBundle, marketServerUrl, signal, onEvent, skipAppendUser = false }) {
  const cfg = db.getLlmSettings();
  if (!cfg.api_key) {
    onEvent({ type: 'error', message: 'Configure your LLM API key in Copilot Settings (gear icon).' });
    return;
  }
  const allMsgs = db.getChatMessages(sessionId, 25);
  const history = skipAppendUser && allMsgs.length && allMsgs[allMsgs.length - 1].role === 'user'
    ? allMsgs.slice(0, -1)
    : allMsgs;
  if (!skipAppendUser) {
    if (!history.length) db.renameChatSession(sessionId, userMessage.slice(0, 56));
    db.appendChatMessage(sessionId, 'user', userMessage);
    await db.persistNow();
  }

  const snap = computePortfolioSnapshot(db, marketBundle);
  const hasBrave = Boolean(cfg.brave_api_key && cfg.brave_api_key.trim());
  const activeTools = hasBrave ? [...LOCAL_TOOL_SCHEMAS, BRAVE_SEARCH_TOOL_SCHEMA] : LOCAL_TOOL_SCHEMAS;
  const sysPrompt = _buildLocalSystemPrompt(db.getInvestorProfile(), snap, hasBrave);
  const allToolLogs = [];
  const allCharts = [];
  const allReasoning = [];
  let totalReasonTok = 0;
  let anyUpdated = false;
  let finalText = '';

  const prov = (cfg.provider || 'openrouter').toLowerCase();
  const model = cfg.model || (prov === 'gemini' ? 'gemini-2.5-flash' : 'google/gemini-2.5-flash');

  try {
    if (prov === 'gemini') {
      const contents = history.map(h => ({ role: h.role === 'user' ? 'user' : 'model', parts: [{ text: h.content }] }));
      contents.push({ role: 'user', parts: [{ text: userMessage }] });
      const gemTools = [{ functionDeclarations: activeTools.map(t => ({ name: t.function.name, description: t.function.description, parameters: t.function.parameters })) }];

      for (let r = 0; r < 6; r++) {
        onEvent({ type: 'status', message: `Thinking (${model})...` });
        const resp = await _fetchWithWakeRetry(
          `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent?key=${encodeURIComponent(cfg.api_key)}`,
          {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            signal,
            body: JSON.stringify({
              systemInstruction: { parts: [{ text: sysPrompt }] },
              contents,
              tools: gemTools,
              generationConfig: { temperature: 0.2, thinkingConfig: { includeThoughts: true } }
            })
          },
          msg => onEvent({ type: 'status', message: msg })
        );
        if (!resp.ok) throw new Error(`Gemini error (${resp.status}): ${await resp.text()}`);
        const data = await resp.json();
        const parts = data?.candidates?.[0]?.content?.parts || [];
        const thoughts = parts.filter(p => p.thought && p.text).map(p => p.text).join('\n\n');
        const texts = parts.filter(p => !p.thought && p.text).map(p => p.text).join('\n');
        const fcalls = parts.filter(p => p.functionCall);
        const rTok = Number(data?.usageMetadata?.thoughtsTokenCount || 0);
        if (thoughts) {
          allReasoning.push(thoughts);
          totalReasonTok += rTok;
          onEvent({ type: 'thinking', text: thoughts, tokens: rTok, total_tokens: totalReasonTok });
        }
        if (!fcalls.length) { finalText = texts; break; }
        contents.push({ role: 'model', parts });
        const respParts = [];
        for (const fc of fcalls) {
          const fn = fc.functionCall.name;
          const fa = fc.functionCall.args || {};
          onEvent({ type: 'tool_start', name: fn, args: fa });
          const { result, charts, updated } = await executeLocalTool(fn, fa, db, marketBundle, marketServerUrl);
          allToolLogs.push({ name: fn, args: fa });
          charts.forEach(ch => { allCharts.push(ch); onEvent({ type: 'chart', chart: ch }); });
          if (updated) { anyUpdated = true; onEvent({ type: 'portfolio_updated' }); }
          respParts.push({ functionResponse: { name: fn, response: { result } } });
        }
        contents.push({ role: 'user', parts: respParts });
      }
    } else {
      const msgs = [{ role: 'system', content: sysPrompt }, ...history.map(h => ({ role: h.role, content: h.content })), { role: 'user', content: userMessage }];
      const base = (cfg.base_url || (prov === 'openai' ? 'https://api.openai.com/v1' : 'https://openrouter.ai/api/v1')).replace(/\/+$/, '');
      const url = base.endsWith('/chat/completions') ? base : `${base}/chat/completions`;
      const hdrs = { 'Content-Type': 'application/json', Authorization: `Bearer ${cfg.api_key}` };
      if (prov === 'openrouter') { hdrs['HTTP-Referer'] = 'https://github.com/poerwiyanto/Kuratha'; hdrs['X-Title'] = 'Kuratha'; }

      for (let r = 0; r < 6; r++) {
        onEvent({ type: 'status', message: `Thinking (${model})...` });
        const resp = await _fetchWithWakeRetry(
          url,
          {
            method: 'POST',
            headers: hdrs,
            signal,
            body: JSON.stringify({ model, messages: msgs, tools: activeTools, tool_choice: 'auto', temperature: 0.2 })
          },
          msg => onEvent({ type: 'status', message: msg })
        );
        if (!resp.ok) throw new Error(`${prov} error (${resp.status}): ${await resp.text()}`);
        const data = await resp.json();
        const msg = data?.choices?.[0]?.message || {};
        const reason = String(msg.reasoning || msg.reasoning_content || '').trim();
        const rTok = Number(data?.usage?.completion_tokens_details?.reasoning_tokens || 0);
        if (reason) {
          allReasoning.push(reason);
          totalReasonTok += rTok;
          onEvent({ type: 'thinking', text: reason, tokens: rTok, total_tokens: totalReasonTok });
        }
        const tcalls = msg.tool_calls || [];
        if (!tcalls.length) { finalText = String(msg.content || '').trim(); break; }
        msgs.push({ role: 'assistant', content: msg.content || null, tool_calls: tcalls });
        for (const tc of tcalls) {
          const fn = tc.function.name;
          let fa = {};
          try { fa = JSON.parse(tc.function.arguments || '{}'); } catch {}
          onEvent({ type: 'tool_start', name: fn, args: fa });
          const { result, charts, updated } = await executeLocalTool(fn, fa, db, marketBundle, marketServerUrl);
          allToolLogs.push({ name: fn, args: fa });
          charts.forEach(ch => { allCharts.push(ch); onEvent({ type: 'chart', chart: ch }); });
          if (updated) { anyUpdated = true; onEvent({ type: 'portfolio_updated' }); }
          msgs.push({ role: 'tool', tool_call_id: tc.id, content: JSON.stringify(result) });
        }
      }
    }

    if (!finalText) finalText = 'Completed the local tool calculations above.';
    const saved = db.appendChatMessage(sessionId, 'assistant', finalText, allToolLogs, allCharts, allReasoning.join('\n\n---\n\n'), totalReasonTok);
    await db.persistNow();
    onEvent({ type: 'message', message: saved, portfolio_updated: anyUpdated });
    onEvent({ type: 'done' });
  } catch (err) {
    if (err && err.name === 'AbortError') {
      db.appendChatMessage(sessionId, 'assistant', '*Stopped by user.*', allToolLogs, allCharts, allReasoning.join('\n\n---\n\n'), totalReasonTok);
      await db.persistNow();
      onEvent({ type: 'stopped' });
      return;
    }
    onEvent({ type: 'error', message: err.message || String(err) });
  }
}
