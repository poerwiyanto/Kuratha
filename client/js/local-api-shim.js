/* Kuratha On-Device API Shim — Intercepts /api/v1/* for 100% Identical Original PWA UI on Local SQLite */

(function () {
  const _origFetch = window.fetch.bind(window);
  const PIN_IDLE_MS = 5 * 60 * 1000; // 5 minutes
  const PIN_TS_KEY = 'kt_pin_last_active';
  const PENDING_CHAT_KEY = 'kt_pending_copilot';
  let _dbReady = null;
  let _marketBundle = null;
  let _marketPrices = null;
  let _pinUnlocked = false;
  const _activeJobs = new Map();

  function _touchPinActivity() {
    try { localStorage.setItem(PIN_TS_KEY, String(Date.now())); } catch {}
  }
  function _clearPinActivity() {
    try { localStorage.removeItem(PIN_TS_KEY); } catch {}
  }
  function _isPinGraceValid() {
    try {
      const ts = Number(localStorage.getItem(PIN_TS_KEY) || 0);
      return ts > 0 && (Date.now() - ts) < PIN_IDLE_MS;
    } catch { return false; }
  }
  function _savePendingChat(sid, message) {
    try { localStorage.setItem(PENDING_CHAT_KEY, JSON.stringify({ sessionId: sid, message, startedAt: Date.now() })); } catch {}
  }
  function _getPendingChat() {
    try {
      const raw = localStorage.getItem(PENDING_CHAT_KEY);
      if (!raw) return null;
      const obj = JSON.parse(raw);
      if (!obj || (Date.now() - Number(obj.startedAt || 0)) > 10 * 60 * 1000) {
        localStorage.removeItem(PENDING_CHAT_KEY);
        return null;
      }
      return obj;
    } catch { return null; }
  }
  function _clearPendingChat(sid) {
    try {
      const cur = _getPendingChat();
      if (!cur || !sid || Number(cur.sessionId) === Number(sid)) localStorage.removeItem(PENDING_CHAT_KEY);
    } catch {}
  }

  function _startDetachedCopilotJob(db, sid, msg, skipAppendUser = false) {
    const prev = _activeJobs.get(sid);
    if (prev && prev.status === 'running') return prev;
    const job = {
      sessionId: sid,
      status: 'running',
      events: [],
      listeners: new Set(),
      abort: new AbortController()
    };
    const push = ev => {
      const idx = job.events.length;
      const item = { id: idx, ev };
      job.events.push(item);
      job.listeners.forEach(fn => { try { fn(item); } catch {} });
    };
    _activeJobs.set(sid, job);
    _savePendingChat(sid, msg);
    push({ type: 'session', session_id: sid });

    runLocalCopilotTurn({
      sessionId: sid,
      userMessage: msg,
      db,
      marketBundle: _marketBundle,
      marketServerUrl: _getMarketUrl(db),
      signal: job.abort.signal,
      skipAppendUser,
      onEvent: push
    }).catch(err => {
      push({ type: 'error', message: err?.message || String(err) });
    }).finally(() => {
      job.status = 'done';
      _clearPendingChat(sid);
      job.listeners.forEach(fn => { try { fn(null); } catch {} });
      job.listeners.clear();
    });
    return job;
  }

  function _streamJobResponse(job, after = 0, reqSignal = null) {
    const enc = new TextEncoder();
    const stream = new ReadableStream({
      start(controller) {
        let closed = false;
        const close = () => {
          if (closed) return;
          closed = true;
          job.listeners.delete(onItem);
          try { controller.close(); } catch {}
        };
        const emit = item => {
          if (closed) return;
          try { controller.enqueue(enc.encode(`id: ${item.id}\ndata: ${JSON.stringify(item.ev)}\n\n`)); } catch { close(); }
        };
        const onItem = item => {
          if (!item) { close(); return; }
          emit(item);
          if (item.ev && (item.ev.type === 'done' || item.ev.type === 'error' || item.ev.type === 'stopped')) close();
        };
        for (let i = Math.max(0, Number(after) || 0); i < job.events.length; i++) {
          emit(job.events[i]);
        }
        if (job.status !== 'running') {
          close();
          return;
        }
        job.listeners.add(onItem);
        if (reqSignal) reqSignal.addEventListener('abort', close);
      }
    });
    return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
  }

  function _jsonRes(data, status = 200) {
    return new Response(JSON.stringify(data), {
      status,
      headers: { 'Content-Type': 'application/json' }
    });
  }

  function _getMarketUrl(db) {
    const qp = new URLSearchParams(window.location.search).get('market');
    if (qp) return qp.replace(/\/+$/, '');
    const saved = db?.getSettings()?.market_server_url || 'http://127.0.0.1:8020';
    return String(saved).replace(/\/+$/, '');
  }

  async function _ensureReady() {
    if (!_dbReady) {
      _dbReady = (async () => {
        const db = await new LocalPortfolioDB().init();
        window.__LOCAL_DB__ = db;
        await _syncMarket(db, false);
        return db;
      })();
    }
    return _dbReady;
  }

  function _normalizeMarketPrices(raw) {
    if (!raw) return { latest_daily_date: '', fx_rates: { IDR: 1 }, categories: [], watchlist: [] };
    const flat = [];
    const cats = (raw.categories || []).map(c => {
      const items = (c.items || []).map(it => {
        const norm = {
          ...it,
          change_1d_pct: it.change_1d_pct ?? it.chg_1d_pct ?? 0,
          change_ytd_pct: it.change_ytd_pct ?? it.chg_ytd_pct ?? 0,
          unit: it.unit || 'Rp',
          sub: it.sub || it.symbol || '',
          color: it.color || '#0d9488',
          removable: it.removable !== undefined ? Boolean(it.removable) : !it.core
        };
        flat.push(norm);
        return norm;
      });
      return {
        ...c,
        source: c.source || (c.key === 'forex' ? 'ECB Daily' : (c.key === 'rdpu' || c.key === 'corp_rdpt' ? 'Bareksa / Mutual Fund' : 'Yahoo / Market')),
        items
      };
    });
    return {
      ...raw,
      latest_daily_date: raw.latest_daily_date || raw.as_of_date || '',
      fx_rates: raw.fx_rates || { IDR: 1 },
      categories: cats,
      watchlist: flat
    };
  }

  function _normalizeDailyChart(raw, assetKey) {
    const meta = (_marketPrices?.watchlist || []).find(w => w.key === assetKey) || { unit: 'Rp' };
    const s = raw.stats || {};
    const r = raw.risk || {};
    const dates = raw.dates || [];
    const curr = raw.currency || 'IDR';
    let unitLbl = raw.unit_label || meta.unit || 'Rp';
    if (curr !== 'IDR' && unitLbl.startsWith('Rp')) unitLbl = unitLbl.replace(/^Rp/, curr);
    return {
      ...raw,
      points: raw.points ?? dates.length,
      unit_label: unitLbl,
      stats: {
        ...s,
        period_high: s.period_high ?? s.high ?? 0,
        period_low: s.period_low ?? s.low ?? 0,
        max_drop_pct: s.max_drop_pct ?? r.max_drawdown_pct ?? 0
      }
    };
  }

  async function _syncMarket(db, forceRefresh = false) {
    const base = _getMarketUrl(db);
    try {
      if (forceRefresh) {
        await _origFetch(`${base}/api/v1/market/refresh`, { method: 'POST' }).catch(() => {});
      }
      const [bRes, pRes] = await Promise.all([
        _origFetch(`${base}/api/v1/market/sync-bundle`),
        _origFetch(`${base}/api/v1/market/prices`)
      ]);
      if (!bRes.ok || !pRes.ok) throw new Error('Market server unreachable');
      _marketBundle = await bRes.json();
      _marketPrices = _normalizeMarketPrices(await pRes.json());
      window.__MARKET_BUNDLE__ = _marketBundle;
      await db.saveMarketBundle(_marketBundle);
      return true;
    } catch {
      const cached = await db.loadMarketBundle();
      if (cached) {
        _marketBundle = cached;
        window.__MARKET_BUNDLE__ = cached;
        if (!_marketPrices && cached.watchlist) {
          // Build minimal prices structure from cached bundle for offline Markets tab
          const cats = [];
          for (const [ck, co] of Object.entries(cached.watchlist.categories || {})) {
            const items = (co.items || []).filter(it => cached.latest_prices?.[it.key] != null).map(it => ({
              ...it,
              latest_price: cached.latest_prices[it.key],
              change_1d_pct: 0, change_ytd_pct: 0
            }));
            cats.push({ key: ck, label: co.label || ck, source: co.source || 'Cached', items });
          }
          _marketPrices = _normalizeMarketPrices({ latest_daily_date: cached.as_of_date, fx_rates: cached.fx_rates, categories: cats });
        }
        return true;
      }
      return false;
    }
  }

  function _publicLlmCfg(db) {
    const cfg = db.getLlmSettings() || {};
    const prov = cfg.provider || 'openrouter';
    const hasKey = Boolean(cfg.api_key && cfg.api_key.trim());
    const hasBrave = Boolean(cfg.brave_api_key && cfg.brave_api_key.trim());
    const mask = k => k && k.length > 8 ? `${k.slice(0, 4)}…${k.slice(-4)}` : (k ? '••••' : '');
    return {
      provider: prov,
      provider_setting: prov,
      model: cfg.model || 'google/gemini-2.5-flash',
      base_url: prov === 'openai' ? (cfg.base_url || 'https://api.openai.com/v1') : (prov === 'openrouter' ? 'https://openrouter.ai/api/v1' : ''),
      base_url_setting: cfg.base_url || '',
      configured: hasKey,
      key_source: hasKey ? 'local_sqlite' : 'none',
      has_saved_key: hasKey,
      key_preview: mask(cfg.api_key),
      has_brave_key: hasBrave,
      brave_key_preview: mask(cfg.brave_api_key),
      market_server_url: _getMarketUrl(db)
    };
  }

  async function _handleLocalApi(urlStr, opts = {}) {
    const u = new URL(urlStr, window.location.origin);
    const path = u.pathname;
    const method = String(opts.method || 'GET').toUpperCase();
    const body = opts.body && typeof opts.body === 'string' ? (() => { try { return JSON.parse(opts.body); } catch { return {}; } })() : {};
    const db = await _ensureReady();

    /* ---------- Auth & Local PIN (100% On-Device WebCrypto PBKDF2, 5-min idle grace) ---------- */
    if (path === '/api/v1/auth/session' && method === 'GET') {
      const hasPin = Boolean(db.getSecurityConfig().pin_hash);
      if (hasPin && (_pinUnlocked || _isPinGraceValid())) {
        _pinUnlocked = true;
        _touchPinActivity();
      }
      return _jsonRes({
        authenticated: true,
        pin_enabled: hasPin,
        pin_unlocked: !hasPin || _pinUnlocked,
        pin_token: (!hasPin || _pinUnlocked) ? 'local-ok' : ''
      });
    }
    if (path === '/api/v1/auth/unlock-pin' && method === 'POST') {
      const ok = await verifyPinLocal(body.pin, db.getSecurityConfig().pin_hash);
      if (!ok) return _jsonRes({ detail: 'Invalid security PIN.' }, 401);
      _pinUnlocked = true;
      _touchPinActivity();
      return _jsonRes({ ok: true, pin_token: 'local-ok' });
    }
    if (path === '/api/v1/auth/pin/status' && method === 'GET') {
      const cfg = db.getSecurityConfig();
      return _jsonRes({ enabled: Boolean(cfg.pin_hash), source: cfg.pin_hash ? 'app_settings' : 'none', updated_at: cfg.pin_updated_at });
    }
    if (path === '/api/v1/auth/pin' && method === 'PUT') {
      if (body.clear_pin) {
        db.updateSettings({ security_config: { pin_hash: '', pin_updated_at: null } });
        await db.persistNow();
        _clearPinActivity();
        return _jsonRes({ ok: true, enabled: false, source: 'none', pin_token: '' });
      }
      const p = String(body.new_pin || '').trim();
      if (!/^\d{4,8}$/.test(p)) return _jsonRes({ detail: 'PIN must be 4 to 8 numeric digits.' }, 400);
      const h = await hashPinLocal(p);
      db.updateSettings({ security_config: { pin_hash: h, pin_updated_at: new Date().toISOString() } });
      await db.persistNow();
      _pinUnlocked = true;
      _touchPinActivity();
      return _jsonRes({ ok: true, enabled: true, source: 'app_settings', pin_token: 'local-ok' });
    }
    if (path === '/api/v1/auth/logout' && method === 'POST') {
      _pinUnlocked = false;
      _clearPinActivity();
      return _jsonRes({ ok: true });
    }

    /* ---------- Portfolio, Holdings, Settings, Profile, NAV, Transactions ---------- */
    if (path === '/api/v1/portfolio' && method === 'GET') {
      const snap = computePortfolioSnapshot(db, _marketBundle);
      const settings = db.getSettings();
      const prof = settings.investor_profile || {};
      const rebal = computeRebalancePlan(snap, prof.monthly_top_up_idr || 0, 5.0);
      return _jsonRes({ snapshot: snap, settings, profile: prof, rebalance: rebal, rebalance_preview: rebal });
    }
    if (path === '/api/v1/holdings' && method === 'POST') {
      try {
        const payload = { ...body };
        // Auto-anchor entry price on new holdings when Average Buy Price is left blank/0
        const unit = String(payload.unit_type || 'idr').toLowerCase();
        if (!payload.id && unit !== 'idr' && !(Number(payload.avg_cost_idr) > 0)) {
          const latestPrices = _marketBundle?.latest_prices || {};
          const fxRates = _marketBundle?.fx_rates || {};
          const col = resolveHoldingPriceCol(payload, new Set(Object.keys(latestPrices)));
          const livePx = (payload.manual_price_idr && Number(payload.manual_price_idr) > 0)
            ? Number(payload.manual_price_idr)
            : (col && latestPrices[col] > 0 ? Number(latestPrices[col]) : (payload.sleeve === 'fx_reserve' && fxRates[unit.toUpperCase()] > 0 ? Number(fxRates[unit.toUpperCase()]) : 0));
          if (livePx > 0) payload.avg_cost_idr = Number(livePx.toFixed(4));
        }
        const h = db.upsertHolding(payload);
        return _jsonRes(h);
      } catch (e) { return _jsonRes({ detail: e.message }, 400); }
    }
    const delHoldM = path.match(/^\/api\/v1\/holdings\/(\d+)$/);
    if (delHoldM && method === 'DELETE') {
      db.deleteHolding(Number(delHoldM[1]));
      return _jsonRes({ deleted: true, id: Number(delHoldM[1]) });
    }
    if (path === '/api/v1/holdings/load-sample' && method === 'POST') {
      for (const h of db.listHoldings()) db.deleteHolding(h.id);
      db.upsertHolding({ sleeve: 'cash_idr', symbol: 'IDR', name: 'IDR Cash / Deposito', platform: 'Bank', quantity: 2000000, unit_type: 'idr' });
      db.upsertHolding({ sleeve: 'fx_reserve', symbol: 'SGD', name: 'SGD Reserve', platform: 'Bank', quantity: 200, unit_type: 'sgd', avg_cost_idr: 13500 });
      db.upsertHolding({ sleeve: 'gold_bars', symbol: 'GOLD_ANTAM', name: 'Antam Gold Bars', platform: 'Vault', quantity: 1.5, unit_type: 'gram', avg_cost_idr: 1500000 });
      db.upsertHolding({ sleeve: 'idx_equity', symbol: 'BBCA.JK', name: 'Bank Central Asia', platform: 'Broker', quantity: 300, unit_type: 'share', avg_cost_idr: 8000 });
      return _jsonRes({ ok: true, count: db.listHoldings().length });
    }
    if (path === '/api/v1/settings' && method === 'PUT') {
      const patch = {};
      if (body.target_weights) {
        const raw = body.target_weights;
        const sum = Object.values(raw).reduce((a, b) => a + Math.max(0, Number(b) || 0), 0);
        if (sum <= 0) return _jsonRes({ detail: 'Target weights must sum > 0' }, 400);
        const norm = {};
        for (const s of SLEEVE_NAMES) norm[s] = Number((Math.max(0, Number(raw[s]) || 0) / sum).toFixed(4));
        patch.target_weights = norm;
      }
      if (body.strategy) patch.strategy = body.strategy;
      if (body.display_currency) patch.display_currency = body.display_currency;
      if (body.market_server_url) patch.market_server_url = String(body.market_server_url).trim();
      const s = db.updateSettings(patch);
      if (body.market_server_url) {
        const synced = await _syncMarket(db, false);
        return _jsonRes({ ...s, market_synced: synced, as_of_date: _marketBundle?.as_of_date || '' });
      }
      return _jsonRes(s);
    }
    if (path === '/api/v1/profile' && method === 'PUT') {
      db.updateSettings({ investor_profile: body });
      return _jsonRes(db.getInvestorProfile());
    }
    if (path === '/api/v1/portfolio/risk' && method === 'GET') {
      const curr = (u.searchParams.get('currency') || 'IDR').toUpperCase();
      const snap = computePortfolioSnapshot(db, _marketBundle);
      const prof = db.getInvestorProfile();
      const wMap = {};
      if (snap.total_market_idr > 0) {
        snap.sleeves.forEach(s => { if (s.current_pct > 0) wMap[s.sleeve] = s.current_pct / 100; });
      } else {
        Object.assign(wMap, db.getSettings().target_weights || {});
      }
      const rk = computePortfolioRiskMetrics(_marketBundle, wMap, curr, prof);
      const idrRk = curr === 'IDR' ? rk : computePortfolioRiskMetrics(_marketBundle, wMap, 'IDR', prof);
      const dDates = _marketBundle?.daily_dates || [];
      const startDt = dDates.length > 260 ? dDates[dDates.length - 261] : (dDates[0] || '');
      const endDt = dDates.length ? dDates[dDates.length - 1] : (_marketBundle?.as_of_date || '');
      return _jsonRes({
        ...rk,
        idr: idrRk.active,
        start_date: startDt,
        end_date: endDt,
        basis: snap.total_market_idr > 0 ? 'holdings' : 'target',
        fx_breakdown_used: snap.fx_breakdown
      });
    }
    if (path === '/api/v1/portfolio/nav' && method === 'GET') {
      const curr = (u.searchParams.get('currency') || 'IDR').toUpperCase();
      return _jsonRes(computeNavResponse(db, _marketBundle, curr));
    }
    if (path === '/api/v1/portfolio/nav/lock' && method === 'POST') {
      try {
        const snap = computePortfolioSnapshot(db, _marketBundle);
        const dt = String(body.base_date || snap.as_of_date).trim();
        const st = db.lockInitialNav(dt, snap.total_market_idr, snap.sgdidr_rate, Number(body.base_nav || 100));
        return _jsonRes({ ok: true, nav_state: st, snapshots: db.listNavSnapshots() });
      } catch (e) { return _jsonRes({ detail: e.message }, 400); }
    }
    if (path === '/api/v1/transactions' && method === 'GET') {
      return _jsonRes({ transactions: db.listTransactions(200), summary: db.getTransactionSummary() });
    }
    if (path === '/api/v1/transactions' && method === 'POST') {
      try {
        const tx = applyTransactionToPortfolio(db, body, _marketBundle);
        return _jsonRes({ transaction: tx, summary: db.getTransactionSummary() });
      } catch (e) { return _jsonRes({ detail: e.message }, 400); }
    }
    const delTxM = path.match(/^\/api\/v1\/transactions\/(\d+)$/);
    if (delTxM && method === 'DELETE') {
      const tx = revertTransactionFromPortfolio(db, Number(delTxM[1]), _marketBundle);
      if (!tx) return _jsonRes({ detail: 'Transaction not found.' }, 404);
      return _jsonRes({ deleted: true, id: Number(delTxM[1]) });
    }
    if (path === '/api/v1/export' && method === 'GET') {
      return _jsonRes(db.exportAllJson());
    }
    if (path === '/api/v1/import' && method === 'POST') {
      try {
        await db.importAllJson(body);
        return _jsonRes({ ok: true, holdings_count: db.listHoldings().length });
      } catch (e) { return _jsonRes({ detail: e.message }, 400); }
    }

    /* ---------- Market Data (Read-Only from Market Server + Offline Fallback) ---------- */
    if (path === '/api/v1/prices' && method === 'GET') {
      if (!_marketPrices) await _syncMarket(db, false);
      return _jsonRes(_marketPrices || { as_of_date: '', fx_rates: { IDR: 1 }, categories: [] });
    }
    const dailyM = path.match(/^\/api\/v1\/prices\/daily\/(.+)$/);
    if (dailyM && method === 'GET') {
      const base = _getMarketUrl(db);
      const assetKey = decodeURIComponent(dailyM[1]);
      const qs = u.search || '';
      try {
        const res = await _origFetch(`${base}/api/v1/market/daily/${encodeURIComponent(assetKey)}${qs}`);
        if (res.ok) return _jsonRes(_normalizeDailyChart(await res.json(), assetKey));
      } catch {}
      // Offline fallback from cached daily_idr
      const ser = _marketBundle?.daily_idr?.[assetKey] || [];
      const dates = _marketBundle?.daily_dates || [];
      const cleanVals = [], cleanDates = [];
      for (let i = 0; i < ser.length; i++) {
        if (ser[i] !== null && isFinite(ser[i])) { cleanVals.push(ser[i]); cleanDates.push(dates[i]); }
      }
      const v0 = cleanVals[0] || 0, v1 = cleanVals[cleanVals.length - 1] || 0;
      return _jsonRes(_normalizeDailyChart({
        asset_key: assetKey, currency: 'IDR', range: u.searchParams.get('range') || '1Y',
        dates: cleanDates, values: cleanVals, spot_values: null,
        stats: { latest: v1, high: Math.max(...cleanVals, 0), low: Math.min(...cleanVals, 0), period_return_pct: v0 > 0 ? Number(((v1 / v0 - 1) * 100).toFixed(2)) : 0 },
        risk: computeSeriesRiskMetrics(cleanVals)
      }, assetKey));
    }
    if (path === '/api/v1/watchlist' && method === 'POST') {
      const base = _getMarketUrl(db);
      const res = await _origFetch(`${base}/api/v1/market/watchlist`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      if (res.ok) {
        await _syncMarket(db, false);
        const d = await res.json().catch(() => ({}));
        return _jsonRes({ ...d, ...(d.added || {}) });
      }
      return res;
    }
    const delWlM = path.match(/^\/api\/v1\/watchlist\/(.+)$/);
    if (delWlM && method === 'DELETE') {
      const base = _getMarketUrl(db);
      const res = await _origFetch(`${base}/api/v1/market/watchlist/${delWlM[1]}`, { method: 'DELETE' });
      if (res.ok) await _syncMarket(db, false);
      return res;
    }
    if (path === '/api/v1/data/refresh' && method === 'POST') {
      await _syncMarket(db, true);
      if (db.getNavState().locked) {
        const snap = computePortfolioSnapshot(db, _marketBundle);
        db.recordNavSnapshot(snap.as_of_date, snap.total_market_idr, snap.sgdidr_rate);
      }
      return _jsonRes({ ok: true, daily_end: _marketBundle?.as_of_date || '' });
    }

    /* ---------- Copilot Sessions, Settings & Local SSE Streaming ---------- */
    if (path === '/api/v1/agent/status' && method === 'GET') {
      const pub = _publicLlmCfg(db);
      return _jsonRes({
        ...pub,
        tools_count: LOCAL_TOOL_SCHEMAS.length,
        data_as_of: _marketBundle?.as_of_date || '',
        crisis_cache_ready: Boolean(_marketBundle?.crisis_dates?.length)
      });
    }
    if (path === '/api/v1/agent/settings' && method === 'GET') {
      return _jsonRes(_publicLlmCfg(db));
    }
    if (path === '/api/v1/agent/settings' && method === 'PUT') {
      const cur = db.getLlmSettings();
      const next = { ...cur };
      if (body.provider) next.provider = String(body.provider).toLowerCase();
      if (body.model !== undefined) next.model = String(body.model || '').trim();
      if (body.base_url !== undefined) next.base_url = String(body.base_url || '').trim();
      if (body.clear_api_key) next.api_key = '';
      else if (body.api_key) next.api_key = String(body.api_key).trim();
      if (body.clear_brave_api_key) next.brave_api_key = '';
      else if (body.brave_api_key) next.brave_api_key = String(body.brave_api_key).trim();
      const patch = { llm_config: next };
      if (body.market_server_url) patch.market_server_url = String(body.market_server_url).trim();
      db.updateSettings(patch);
      if (body.market_server_url) await _syncMarket(db, false);
      return _jsonRes(_publicLlmCfg(db));
    }
    if (path === '/api/v1/agent/sessions' && method === 'GET') {
      return _jsonRes({ sessions: db.listChatSessions() });
    }
    if (path === '/api/v1/agent/sessions' && method === 'POST') {
      return _jsonRes(db.createChatSession(body.title || 'New Portfolio Chat'));
    }
    const sessM = path.match(/^\/api\/v1\/agent\/sessions\/(\d+)$/);
    if (sessM && method === 'GET') {
      const sid = Number(sessM[1]);
      const msgs = db.getChatMessages(sid);
      let job = _activeJobs.get(sid);
      // Auto-recover if OS killed the WebView mid-turn while last message is still unanswered
      if (!job || job.status !== 'running') {
        const pend = _getPendingChat();
        if (pend && Number(pend.sessionId) === sid && msgs.length && msgs[msgs.length - 1].role === 'user') {
          job = _startDetachedCopilotJob(db, sid, pend.message, true);
        } else if (pend && Number(pend.sessionId) === sid) {
          _clearPendingChat(sid);
        }
      }
      const activeJob = (job && job.status === 'running')
        ? { session_id: sid, status: 'running', event_count: job.events.length }
        : null;
      return _jsonRes({ session_id: sid, messages: msgs, active_job: activeJob });
    }
    if (sessM && method === 'DELETE') {
      const sid = Number(sessM[1]);
      const job = _activeJobs.get(sid);
      if (job && job.status === 'running') job.abort.abort();
      _activeJobs.delete(sid);
      _clearPendingChat(sid);
      db.deleteChatSession(sid);
      return _jsonRes({ deleted: true, id: sid });
    }
    const streamM = path.match(/^\/api\/v1\/agent\/sessions\/(\d+)\/stream$/);
    if (streamM && method === 'GET') {
      const sid = Number(streamM[1]);
      const after = Number(u.searchParams.get('after') || 0);
      const job = _activeJobs.get(sid);
      if (!job) {
        const enc = new TextEncoder();
        const doneStream = new ReadableStream({
          start(c) { c.enqueue(enc.encode(`id: ${after}\ndata: ${JSON.stringify({ type: 'done' })}\n\n`)); c.close(); }
        });
        return new Response(doneStream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
      }
      return _streamJobResponse(job, after, opts.signal || null);
    }
    const stopM = path.match(/^\/api\/v1\/agent\/sessions\/(\d+)\/stop$/);
    if ((stopM || path === '/api/v1/agent/stop-all') && method === 'POST') {
      const targetSid = stopM ? Number(stopM[1]) : null;
      for (const [jid, job] of _activeJobs.entries()) {
        if (targetSid !== null && jid !== targetSid) continue;
        if (job && job.status === 'running') {
          job.status = 'done';
          job.abort.abort();
          job.listeners.forEach(fn => { try { fn({ id: job.events.length, ev: { type: 'stopped' } }); fn(null); } catch {} });
          job.listeners.clear();
        }
        _clearPendingChat(jid);
      }
      return _jsonRes({ ok: true, stopped: true });
    }
    if (path === '/api/v1/agent/chat' && method === 'POST') {
      const msg = String(body.message || '').trim();
      if (!msg) return _jsonRes({ detail: 'Message cannot be empty.' }, 400);
      let sid = body.session_id ? Number(body.session_id) : null;
      if (!sid) sid = db.createChatSession(msg.slice(0, 56)).id;
      const job = _startDetachedCopilotJob(db, sid, msg, false);
      return _streamJobResponse(job, 0, opts.signal || null);
    }

    return _jsonRes({ detail: `Unhandled local API route: ${method} ${path}` }, 404);
  }

  window.fetch = function (input, init) {
    const urlStr = typeof input === 'string' ? input : (input && input.url ? input.url : '');
    if (urlStr.startsWith('/api/v1/')) {
      return _handleLocalApi(urlStr, init || {});
    }
    return _origFetch(input, init);
  };
})();
