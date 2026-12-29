/* Kuratha Local-First On-Device SQLite Database (sql.js WASM persisted to IndexedDB) */

const SLEEVE_NAMES = [
  'cash_idr', 'fx_reserve', 'gold_bars', 'rdpu',
  'corp_rdpt', 'gov_bonds', 'idx_equity', 'us_equity'
];

const SLEEVE_LABELS = {
  cash_idr: 'IDR Cash / Deposito',
  fx_reserve: 'FX Reserve (Multi-Currency)',
  gold_bars: 'Gold (Antam / Physical / Digital)',
  rdpu: 'RDPU (Money Market)',
  corp_rdpt: 'RDPT (Fixed Income)',
  gov_bonds: 'Gov Bonds (SBN / ORI / FR)',
  idx_equity: 'IDX Stocks',
  us_equity: 'US / Global ETFs'
};

const TX_TYPES = ['DEPOSIT', 'WITHDRAW', 'BUY', 'SELL', 'DIVIDEND'];

const DEFAULT_SETTINGS = {
  strategy: 'fallback_balanced',
  target_weights: {
    cash_idr: 0.0,
    fx_reserve: 0.25,
    gold_bars: 0.25,
    rdpu: 0.05,
    corp_rdpt: 0.25,
    gov_bonds: 0.0,
    idx_equity: 0.10,
    us_equity: 0.10
  },
  monthly_budget_idr: 0.0,
  display_currency: 'IDR',
  market_server_url: 'http://127.0.0.1:8020',
  investor_profile: {
    fx_sgd_rate_pct: 0.25,
    fx_usd_rate_pct: 2.50,
    idr_cash_rate_pct: 3.00,
    deposit_tax_pct: 20.0,
    physical_gold_only: true,
    banks_rule: 'OJK-regulated / LPS-insured banks',
    monthly_top_up_idr: 0.0,
    horizon_years: 10,
    notes: ''
  },
  nav_state: {
    locked: false,
    base_date: null,
    base_nav: 100.0,
    total_units: 0.0,
    base_sgdidr: 0.0
  },
  llm_config: {
    provider: 'openrouter',
    model: 'google/gemini-2.5-flash',
    base_url: '',
    api_key: '',
    brave_api_key: ''
  },
  security_config: {
    pin_hash: '',
    pin_updated_at: null
  }
};

function _utcNowIso() {
  return new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
}

function _inferCustody(sleeve) {
  if (sleeve === 'gold_bars') return 'physical_self_custody';
  if (sleeve === 'fx_reserve') return 'foreign_hard_currency';
  if (sleeve === 'us_equity') return 'us_global_etf';
  return 'domestic_idr';
}

/* ---------- WebCrypto PBKDF2-SHA256 Local PIN Hashing ---------- */
async function hashPinLocal(pin) {
  const clean = String(pin || '').trim();
  const salt = new Uint8Array(16);
  crypto.getRandomValues(salt);
  const enc = new TextEncoder();
  const keyMat = await crypto.subtle.importKey('raw', enc.encode(clean), 'PBKDF2', false, ['deriveBits']);
  const bits = await crypto.subtle.deriveBits({ name: 'PBKDF2', salt, iterations: 120000, hash: 'SHA-256' }, keyMat, 256);
  const hex = buf => Array.from(new Uint8Array(buf)).map(b => b.toString(16).padStart(2, '0')).join('');
  return `pbkdf2$${hex(salt)}$${hex(bits)}`;
}

async function verifyPinLocal(pin, storedHash) {
  if (!storedHash || !storedHash.startsWith('pbkdf2$')) return false;
  const parts = storedHash.split('$');
  if (parts.length !== 3) return false;
  const fromHex = h => new Uint8Array(h.match(/.{1,2}/g).map(b => parseInt(b, 16)));
  const salt = fromHex(parts[1]);
  const expected = parts[2];
  const enc = new TextEncoder();
  const keyMat = await crypto.subtle.importKey('raw', enc.encode(String(pin || '').trim()), 'PBKDF2', false, ['deriveBits']);
  const bits = await crypto.subtle.deriveBits({ name: 'PBKDF2', salt, iterations: 120000, hash: 'SHA-256' }, keyMat, 256);
  const derived = Array.from(new Uint8Array(bits)).map(b => b.toString(16).padStart(2, '0')).join('');
  if (derived.length !== expected.length) return false;
  let diff = 0;
  for (let i = 0; i < derived.length; i++) diff |= derived.charCodeAt(i) ^ expected.charCodeAt(i);
  return diff === 0;
}

/* ---------- IndexedDB Persistence Helper for SQLite Binary ---------- */
const IDB_NAME = 'kuratha_local_sqlite_v1';
const IDB_STORE = 'sqlite_files';

function _openIdb() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(IDB_NAME, 1);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(IDB_STORE)) db.createObjectStore(IDB_STORE);
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function _idbGet(key) {
  const idb = await _openIdb();
  return new Promise((resolve, reject) => {
    const tx = idb.transaction(IDB_STORE, 'readonly');
    const req = tx.objectStore(IDB_STORE).get(key);
    req.onsuccess = () => resolve(req.result || null);
    req.onerror = () => reject(req.error);
  });
}

async function _idbPut(key, val) {
  const idb = await _openIdb();
  return new Promise((resolve, reject) => {
    const tx = idb.transaction(IDB_STORE, 'readwrite');
    tx.objectStore(IDB_STORE).put(val, key);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

class LocalPortfolioDB {
  constructor() {
    this.SQL = null;
    this.db = null;
    this._saveTimer = null;
  }

  async init() {
    this.SQL = await initSqlJs({ locateFile: f => `./vendor/${f}` });
    const savedBytes = await _idbGet('portfolio.db');
    this.db = savedBytes ? new this.SQL.Database(new Uint8Array(savedBytes)) : new this.SQL.Database();
    this._initSchema();
    await this.persistNow();
    return this;
  }

  _initSchema() {
    this.db.run(`
      CREATE TABLE IF NOT EXISTS holdings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sleeve TEXT NOT NULL,
        symbol TEXT NOT NULL,
        name TEXT NOT NULL,
        platform TEXT NOT NULL,
        custody_type TEXT NOT NULL,
        quantity REAL NOT NULL,
        unit_type TEXT NOT NULL,
        avg_cost_idr REAL NOT NULL DEFAULT 0.0,
        manual_price_idr REAL,
        notes TEXT DEFAULT '',
        updated_at TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS app_settings (
        key TEXT PRIMARY KEY,
        value_json TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS chat_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS chat_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id INTEGER NOT NULL,
        role TEXT NOT NULL,
        content TEXT NOT NULL,
        reasoning TEXT DEFAULT '',
        reasoning_tokens INTEGER NOT NULL DEFAULT 0,
        tool_calls_json TEXT DEFAULT '[]',
        charts_json TEXT DEFAULT '[]',
        created_at TEXT NOT NULL,
        FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
      );
      CREATE TABLE IF NOT EXISTS transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tx_date TEXT NOT NULL,
        tx_type TEXT NOT NULL,
        sleeve TEXT NOT NULL DEFAULT 'cash_idr',
        symbol TEXT NOT NULL DEFAULT '',
        quantity REAL NOT NULL DEFAULT 0.0,
        amount_idr REAL NOT NULL DEFAULT 0.0,
        fee_idr REAL NOT NULL DEFAULT 0.0,
        unit_delta REAL NOT NULL DEFAULT 0.0,
        holding_id INTEGER,
        qty_delta REAL NOT NULL DEFAULT 0.0,
        cash_holding_id INTEGER,
        cash_qty_delta REAL NOT NULL DEFAULT 0.0,
        notes TEXT DEFAULT '',
        created_at TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS nav_snapshots (
        date TEXT PRIMARY KEY,
        nav_idr REAL NOT NULL,
        nav_sgd REAL NOT NULL,
        total_value_idr REAL NOT NULL,
        total_units REAL NOT NULL,
        net_cash_flow_idr REAL NOT NULL DEFAULT 0.0,
        updated_at TEXT NOT NULL
      );
    `);
    this.db.run('PRAGMA foreign_keys = ON;');
    for (const [k, v] of Object.entries(DEFAULT_SETTINGS)) {
      this.db.run('INSERT OR IGNORE INTO app_settings (key, value_json) VALUES (?, ?)', [k, JSON.stringify(v)]);
    }
  }

  async persistNow() {
    if (!this.db) return;
    const bytes = this.db.export();
    await _idbPut('portfolio.db', bytes);
  }

  _schedulePersist() {
    clearTimeout(this._saveTimer);
    this._saveTimer = setTimeout(() => { this.persistNow().catch(() => {}); }, 80);
  }

  _queryAll(sql, params = []) {
    const stmt = this.db.prepare(sql);
    stmt.bind(params);
    const rows = [];
    while (stmt.step()) rows.push(stmt.getAsObject());
    stmt.free();
    return rows;
  }

  _queryOne(sql, params = []) {
    const rows = this._queryAll(sql, params);
    return rows.length ? rows[0] : null;
  }

  _lastInsertId() {
    const r = this._queryOne('SELECT last_insert_rowid() AS id');
    return r ? Number(r.id) : 0;
  }

  /* ---------- Market Bundle Offline Cache (IndexedDB) ---------- */
  async saveMarketBundle(bundle) {
    await _idbPut('market_bundle', bundle);
  }

  async loadMarketBundle() {
    return await _idbGet('market_bundle');
  }

  /* ---------- Holdings ---------- */
  listHoldings() {
    return this._queryAll('SELECT * FROM holdings ORDER BY sleeve, id');
  }

  getHolding(id) {
    return this._queryOne('SELECT * FROM holdings WHERE id = ?', [Number(id)]);
  }

  upsertHolding(payload) {
    const sleeve = String(payload.sleeve || '');
    if (!SLEEVE_NAMES.includes(sleeve)) throw new Error(`Invalid sleeve '${sleeve}'.`);
    let qty = Number(payload.quantity);
    if (!Number.isFinite(qty) || qty < 0) throw new Error('Quantity cannot be negative.');
    let unitType = String(payload.unit_type || 'idr').trim().toLowerCase();
    if (unitType === 'lot') {
      unitType = 'share';
      qty *= 100.0;
    }
    if ((sleeve === 'idx_equity' || sleeve === 'us_equity') && unitType !== 'share') {
      throw new Error("Stocks and ETFs must be entered per share (unit_type='share').");
    }
    const now = _utcNowIso();
    const symbol = String(payload.symbol || '').trim() || sleeve.toUpperCase();
    const name = String(payload.name || '').trim() || symbol;
    const platform = String(payload.platform || '').trim() || 'Manual';
    const custody = payload.custody_type || _inferCustody(sleeve);
    const avgCost = Number(payload.avg_cost_idr || 0) || 0;
    const manualPx = (payload.manual_price_idr !== undefined && payload.manual_price_idr !== null && payload.manual_price_idr !== '')
      ? Number(payload.manual_price_idr) : null;
    const notes = String(payload.notes || '');

    let id = payload.id ? Number(payload.id) : 0;
    if (id) {
      this.db.run(
        `UPDATE holdings SET sleeve=?, symbol=?, name=?, platform=?, custody_type=?, quantity=?, unit_type=?, avg_cost_idr=?, manual_price_idr=?, notes=?, updated_at=? WHERE id=?`,
        [sleeve, symbol, name, platform, custody, qty, unitType, avgCost, manualPx, notes, now, id]
      );
    } else {
      this.db.run(
        `INSERT INTO holdings (sleeve, symbol, name, platform, custody_type, quantity, unit_type, avg_cost_idr, manual_price_idr, notes, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
        [sleeve, symbol, name, platform, custody, qty, unitType, avgCost, manualPx, notes, now]
      );
      id = this._lastInsertId();
    }
    this._schedulePersist();
    return this.getHolding(id);
  }

  adjustHoldingQuantity(id, qtyDelta, newAvgCostIdr = null) {
    const h = this.getHolding(id);
    if (!h) return null;
    const newQty = Math.max(0.0, Number(h.quantity) + Number(qtyDelta));
    const avgC = newAvgCostIdr === null ? Number(h.avg_cost_idr) : Math.max(0.0, Number(newAvgCostIdr));
    this.db.run('UPDATE holdings SET quantity=?, avg_cost_idr=?, updated_at=? WHERE id=?', [newQty, avgC, _utcNowIso(), Number(id)]);
    this._schedulePersist();
    return this.getHolding(id);
  }

  deleteHolding(id) {
    this.db.run('DELETE FROM holdings WHERE id=?', [Number(id)]);
    this._schedulePersist();
    return true;
  }

  /* ---------- Settings & Profile ---------- */
  getSettings() {
    const out = JSON.parse(JSON.stringify(DEFAULT_SETTINGS));
    for (const r of this._queryAll('SELECT key, value_json FROM app_settings')) {
      try {
        const val = JSON.parse(r.value_json);
        if (val && typeof val === 'object' && !Array.isArray(val) && out[r.key] && typeof out[r.key] === 'object') {
          out[r.key] = { ...out[r.key], ...val };
        } else {
          out[r.key] = val;
        }
      } catch {}
    }
    return out;
  }

  updateSettings(patch) {
    const cur = this.getSettings();
    for (const [k, v] of Object.entries(patch || {})) {
      const merged = (v && typeof v === 'object' && !Array.isArray(v) && cur[k] && typeof cur[k] === 'object' && k !== 'target_weights')
        ? { ...cur[k], ...v }
        : v;
      this.db.run(
        'INSERT INTO app_settings (key, value_json) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json',
        [k, JSON.stringify(merged)]
      );
    }
    this._schedulePersist();
    return this.getSettings();
  }

  getInvestorProfile() { return this.getSettings().investor_profile; }
  getLlmSettings() { return this.getSettings().llm_config; }
  getNavState() { return this.getSettings().nav_state; }
  getSecurityConfig() { return this.getSettings().security_config; }

  /* ---------- Transactions ---------- */
  listTransactions(limit = 200) {
    return this._queryAll('SELECT * FROM transactions ORDER BY tx_date DESC, id DESC LIMIT ?', [Number(limit)]);
  }

  getTransaction(id) {
    return this._queryOne('SELECT * FROM transactions WHERE id=?', [Number(id)]);
  }

  addTransactionRow(payload) {
    const now = _utcNowIso();
    this.db.run(
      `INSERT INTO transactions (tx_date, tx_type, sleeve, symbol, quantity, amount_idr, fee_idr, unit_delta, holding_id, qty_delta, cash_holding_id, cash_qty_delta, notes, created_at)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      [
        payload.tx_date,
        payload.tx_type,
        payload.sleeve || 'cash_idr',
        payload.symbol || '',
        Number(payload.quantity || 0),
        Number(payload.amount_idr || 0),
        Number(payload.fee_idr || 0),
        Number(payload.unit_delta || 0),
        payload.holding_id ? Number(payload.holding_id) : null,
        Number(payload.qty_delta || 0),
        payload.cash_holding_id ? Number(payload.cash_holding_id) : null,
        Number(payload.cash_qty_delta || 0),
        payload.notes || '',
        now
      ]
    );
    const id = this._lastInsertId();
    this._schedulePersist();
    return this.getTransaction(id);
  }

  setTransactionUnitDelta(id, ud) {
    this.db.run('UPDATE transactions SET unit_delta=? WHERE id=?', [Number(ud), Number(id)]);
    this._schedulePersist();
  }

  deleteTransactionRow(id) {
    this.db.run('DELETE FROM transactions WHERE id=?', [Number(id)]);
    this._schedulePersist();
  }

  getTransactionSummary() {
    const rows = this._queryAll('SELECT tx_type, COALESCE(SUM(amount_idr),0) AS amt, COALESCE(SUM(fee_idr),0) AS fee, COUNT(*) AS n FROM transactions GROUP BY tx_type');
    const byT = {};
    rows.forEach(r => { byT[r.tx_type] = { amount: Number(r.amt), fee: Number(r.fee), count: Number(r.n) }; });
    const dep = byT.DEPOSIT?.amount || 0;
    const wdr = byT.WITHDRAW?.amount || 0;
    const div = byT.DIVIDEND?.amount || 0;
    const fees = Object.values(byT).reduce((a, b) => a + b.fee, 0);
    const cnt = Object.values(byT).reduce((a, b) => a + b.count, 0);
    return {
      tx_count: cnt,
      total_deposits_idr: Math.round(dep),
      total_withdrawals_idr: Math.round(wdr),
      total_dividends_idr: Math.round(div),
      total_fees_idr: Math.round(fees),
      net_invested_idr: Math.round(dep - wdr)
    };
  }

  /* ---------- NAV Snapshots ---------- */
  listNavSnapshots() {
    return this._queryAll('SELECT * FROM nav_snapshots ORDER BY date ASC');
  }

  lockInitialNav(dateStr, totalValueIdr, sgdidrRate, baseNav = 100.0) {
    if (totalValueIdr <= 0) throw new Error('Add at least one holding with value > 0 before locking initial NAV.');
    const rate = sgdidrRate > 0 ? sgdidrRate : 14250.0;
    const units = totalValueIdr / baseNav;
    const now = _utcNowIso();
    const navState = { locked: true, base_date: dateStr, base_nav: baseNav, total_units: units, base_sgdidr: rate };
    this.db.run('DELETE FROM nav_snapshots');
    this.db.run(
      'INSERT INTO nav_snapshots (date, nav_idr, nav_sgd, total_value_idr, total_units, net_cash_flow_idr, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)',
      [dateStr, baseNav, baseNav, totalValueIdr, units, totalValueIdr, now]
    );
    this.updateSettings({ nav_state: navState });
    return navState;
  }

  recordNavSnapshot(dateStr, totalValueIdr, sgdidrRate, cashFlowDeltaIdr = 0.0, explicitUnitDelta = null) {
    const st = this.getNavState();
    if (!st.locked) return null;
    const unitsBefore = Number(st.total_units || 0);
    let units = unitsBefore;
    const baseSgd = Number(st.base_sgdidr || sgdidrRate || 14250);
    const rate = sgdidrRate > 0 ? sgdidrRate : baseSgd;
    const snaps = this.listNavSnapshots();
    const prevList = snaps.filter(x => String(x.date) <= dateStr);
    const prevNav = prevList.length ? Number(prevList[prevList.length - 1].nav_idr) : (snaps.length ? Number(snaps[0].nav_idr) : Number(st.base_nav || 100));
    const ex = this._queryOne('SELECT net_cash_flow_idr FROM nav_snapshots WHERE date=?', [dateStr]);
    const existingCf = ex ? Number(ex.net_cash_flow_idr) : 0;

    if (explicitUnitDelta !== null && Math.abs(explicitUnitDelta) > 0) {
      units = Math.max(0.0, units + Number(explicitUnitDelta));
      st.total_units = units;
      this.updateSettings({ nav_state: st });
    } else if (Math.abs(cashFlowDeltaIdr) > 0 && prevNav > 1e-6) {
      units = Math.max(0.0, units + cashFlowDeltaIdr / prevNav);
      st.total_units = units;
      this.updateSettings({ nav_state: st });
    }

    const navIdr = units > 1e-9 ? (totalValueIdr / units) : prevNav;
    const navSgd = navIdr * (baseSgd / rate);
    const now = _utcNowIso();
    this.db.run(
      `INSERT INTO nav_snapshots (date, nav_idr, nav_sgd, total_value_idr, total_units, net_cash_flow_idr, updated_at)
       VALUES (?, ?, ?, ?, ?, ?, ?)
       ON CONFLICT(date) DO UPDATE SET
         nav_idr=excluded.nav_idr, nav_sgd=excluded.nav_sgd, total_value_idr=excluded.total_value_idr,
         total_units=excluded.total_units, net_cash_flow_idr=excluded.net_cash_flow_idr, updated_at=excluded.updated_at`,
      [dateStr, Number(navIdr.toFixed(4)), Number(navSgd.toFixed(4)), Math.round(totalValueIdr), units, Math.round(existingCf + cashFlowDeltaIdr), now]
    );
    this._schedulePersist();
    const row = this._queryOne('SELECT * FROM nav_snapshots WHERE date=?', [dateStr]);
    if (row) row.unit_delta_applied = units - unitsBefore;
    return row;
  }

  /* ---------- Chat Sessions & Messages ---------- */
  listChatSessions() {
    return this._queryAll('SELECT * FROM chat_sessions ORDER BY updated_at DESC, id DESC');
  }

  createChatSession(title = 'New Portfolio Chat') {
    const now = _utcNowIso();
    this.db.run('INSERT INTO chat_sessions (title, created_at, updated_at) VALUES (?, ?, ?)', [String(title).slice(0, 80), now, now]);
    const id = this._lastInsertId();
    this._schedulePersist();
    return this._queryOne('SELECT * FROM chat_sessions WHERE id=?', [id]);
  }

  renameChatSession(id, title) {
    this.db.run('UPDATE chat_sessions SET title=?, updated_at=? WHERE id=?', [String(title).slice(0, 80), _utcNowIso(), Number(id)]);
    this._schedulePersist();
  }

  deleteChatSession(id) {
    this.db.run('DELETE FROM chat_sessions WHERE id=?', [Number(id)]);
    this._schedulePersist();
  }

  getChatMessages(sessionId, limit = 100) {
    const rows = this._queryAll('SELECT * FROM chat_messages WHERE session_id=? ORDER BY id ASC LIMIT ?', [Number(sessionId), Number(limit)]);
    return rows.map(r => ({
      ...r,
      tool_calls: JSON.parse(r.tool_calls_json || '[]'),
      charts: JSON.parse(r.charts_json || '[]'),
      reasoning: String(r.reasoning || ''),
      reasoning_tokens: Number(r.reasoning_tokens || 0)
    }));
  }

  appendChatMessage(sessionId, role, content, toolCalls = [], charts = [], reasoning = '', reasoningTokens = 0) {
    const now = _utcNowIso();
    this.db.run(
      `INSERT INTO chat_messages (session_id, role, content, reasoning, reasoning_tokens, tool_calls_json, charts_json, created_at)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
      [Number(sessionId), role, content, String(reasoning || ''), Number(reasoningTokens || 0), JSON.stringify(toolCalls || []), JSON.stringify(charts || []), now]
    );
    const id = this._lastInsertId();
    this.db.run('UPDATE chat_sessions SET updated_at=? WHERE id=?', [now, Number(sessionId)]);
    this._schedulePersist();
    const r = this._queryOne('SELECT * FROM chat_messages WHERE id=?', [id]);
    return {
      ...r,
      tool_calls: JSON.parse(r.tool_calls_json || '[]'),
      charts: JSON.parse(r.charts_json || '[]'),
      reasoning: String(r.reasoning || ''),
      reasoning_tokens: Number(r.reasoning_tokens || 0)
    };
  }

  /* ---------- Backup Export & Import (Critical for On-Device SQLite!) ---------- */
  exportAllJson() {
    const settings = this.getSettings();
    if (settings.llm_config) settings.llm_config = { ...settings.llm_config, api_key: '', brave_api_key: '' };
    if (settings.security_config) settings.security_config = { ...settings.security_config, pin_hash: '' };
    return {
      exported_at: _utcNowIso(),
      format: 'kuratha_local_backup_v1',
      holdings: this.listHoldings(),
      transactions: this.listTransactions(5000),
      nav_snapshots: this.listNavSnapshots(),
      settings
    };
  }

  async importAllJson(data) {
    if (!data || typeof data !== 'object') throw new Error('Invalid backup JSON.');
    const curLlm = this.getLlmSettings();
    const curSec = this.getSecurityConfig();
    this.db.run('DELETE FROM holdings');
    this.db.run('DELETE FROM transactions');
    this.db.run('DELETE FROM nav_snapshots');
    for (const h of (data.holdings || [])) {
      this.db.run(
        `INSERT INTO holdings (id, sleeve, symbol, name, platform, custody_type, quantity, unit_type, avg_cost_idr, manual_price_idr, notes, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
        [h.id, h.sleeve, h.symbol, h.name, h.platform || 'Manual', h.custody_type || _inferCustody(h.sleeve), Number(h.quantity), h.unit_type || 'idr', Number(h.avg_cost_idr || 0), h.manual_price_idr ?? null, h.notes || '', h.updated_at || _utcNowIso()]
      );
    }
    for (const t of (data.transactions || [])) {
      this.db.run(
        `INSERT INTO transactions (id, tx_date, tx_type, sleeve, symbol, quantity, amount_idr, fee_idr, unit_delta, holding_id, qty_delta, cash_holding_id, cash_qty_delta, notes, created_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
        [t.id, t.tx_date, t.tx_type, t.sleeve || 'cash_idr', t.symbol || '', Number(t.quantity || 0), Number(t.amount_idr || 0), Number(t.fee_idr || 0), Number(t.unit_delta || 0), t.holding_id ?? null, Number(t.qty_delta || 0), t.cash_holding_id ?? null, Number(t.cash_qty_delta || 0), t.notes || '', t.created_at || _utcNowIso()]
      );
    }
    for (const n of (data.nav_snapshots || [])) {
      this.db.run(
        `INSERT INTO nav_snapshots (date, nav_idr, nav_sgd, total_value_idr, total_units, net_cash_flow_idr, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, ?)`,
        [n.date, Number(n.nav_idr), Number(n.nav_sgd), Number(n.total_value_idr), Number(n.total_units), Number(n.net_cash_flow_idr || 0), n.updated_at || _utcNowIso()]
      );
    }
    if (data.settings && typeof data.settings === 'object') {
      const s = { ...data.settings };
      // Preserve local API keys and PIN hash if backup stripped them
      if (s.llm_config && !s.llm_config.api_key) s.llm_config = { ...s.llm_config, api_key: curLlm.api_key, brave_api_key: curLlm.brave_api_key };
      if (s.security_config && !s.security_config.pin_hash) s.security_config = curSec;
      this.updateSettings(s);
    }
    await this.persistNow();
  }
}
