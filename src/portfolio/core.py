"""Portfolio v2 core: SQLite WAL ledger, Investor Profile, chat persistence, valuation & rebalancing."""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = ROOT_DIR / "data" / "portfolio.db"

SLEEVE_NAMES = ["cash_idr", "fx_reserve", "gold_bars", "rdpu", "corp_rdpt", "gov_bonds", "idx_equity", "us_equity"]

EXTRA_FX_UNITS = ("eur", "aud", "jpy", "gbp", "chf", "myr", "cny", "hkd")

SLEEVE_LABELS = {
    "cash_idr": "IDR Cash / Deposito",
    "fx_reserve": "FX Reserve (Multi-Currency)",
    "gold_bars": "Gold (Antam / Physical / Digital)",
    "rdpu": "RDPU (Money Market)",
    "corp_rdpt": "RDPT (Fixed Income)",
    "gov_bonds": "Gov Bonds (SBN / ORI / FR)",
    "idx_equity": "IDX Stocks",
    "us_equity": "US / Global ETFs",
}

DEFAULT_INVESTOR_PROFILE: dict[str, Any] = {
    "fx_sgd_rate_pct": 0.25,
    "fx_usd_rate_pct": 2.50,
    "idr_cash_rate_pct": 3.00,
    "deposit_tax_pct": 20.0,
    "physical_gold_only": True,
    "banks_rule": "OJK-regulated / LPS-insured banks",
    "monthly_top_up_idr": 0.0,
    "horizon_years": 10,
    "notes": "Customize deposit rates, bank/custody rules, and rebalancing preferences to fit your own portfolio.",
}

ALL_FX_UNITS = ("sgd", "usd") + EXTRA_FX_UNITS

TX_TYPES = ("DEPOSIT", "WITHDRAW", "BUY", "SELL", "DIVIDEND")

DEFAULT_LLM_CONFIG: dict[str, Any] = {
    "provider": "openrouter",
    "model": "",
    "base_url": "",
    "api_key": "",
    "brave_api_key": "",
}

DEFAULT_NAV_STATE: dict[str, Any] = {
    "locked": False,
    "base_date": None,
    "base_nav": 100.0,
    "total_units": 0.0,
    "base_sgdidr": 0.0,
}

DEFAULT_SECURITY_CONFIG: dict[str, Any] = {
    "pin_hash": "",
    "pin_updated_at": None,
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "strategy": "fallback_balanced",
    "target_weights": {
        "cash_idr": 0.0,
        "fx_reserve": 0.25,
        "gold_bars": 0.25,
        "rdpu": 0.05,
        "corp_rdpt": 0.25,
        "gov_bonds": 0.0,
        "idx_equity": 0.10,
        "us_equity": 0.10,
    },
    "monthly_budget_idr": 0.0,
    "display_currency": "IDR",
    "investor_profile": DEFAULT_INVESTOR_PROFILE,
    "nav_state": DEFAULT_NAV_STATE,
    "llm_config": DEFAULT_LLM_CONFIG,
    "security_config": DEFAULT_SECURITY_CONFIG,
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_pos_float(val: Any, default: float) -> float:
    try:
        f = float(val)
        return f if math.isfinite(f) and f > 0 else default
    except (TypeError, ValueError):
        return default


def _infer_custody(sleeve: str) -> str:
    if sleeve == "gold_bars":
        return "physical_self_custody"
    if sleeve == "fx_reserve":
        return "foreign_hard_currency"
    if sleeve == "us_equity":
        return "us_global_etf"
    return "domestic_idr"


class PortfolioDB:
    """Thread-safe local SQLite persistence in WAL mode (holdings, settings, profile, chats)."""

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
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
                """
            )
            for k, v in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO app_settings (key, value_json) VALUES (?, ?)",
                    (k, json.dumps(v)),
                )
            tx_cols = {r["name"] for r in conn.execute("PRAGMA table_info(transactions)").fetchall()}
            if "unit_delta" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN unit_delta REAL NOT NULL DEFAULT 0.0")
            if "holding_id" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN holding_id INTEGER")
            if "qty_delta" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN qty_delta REAL NOT NULL DEFAULT 0.0")
            if "cash_holding_id" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN cash_holding_id INTEGER")
            if "cash_qty_delta" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN cash_qty_delta REAL NOT NULL DEFAULT 0.0")
            msg_cols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_messages)").fetchall()}
            if "reasoning" not in msg_cols:
                conn.execute("ALTER TABLE chat_messages ADD COLUMN reasoning TEXT DEFAULT ''")
            if "reasoning_tokens" not in msg_cols:
                conn.execute("ALTER TABLE chat_messages ADD COLUMN reasoning_tokens INTEGER NOT NULL DEFAULT 0")
            conn.commit()

    # ---------- Holdings ----------
    def list_holdings(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM holdings ORDER BY sleeve, id").fetchall()
            return [dict(r) for r in rows]

    def get_holding(self, holding_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM holdings WHERE id=?", (int(holding_id),)).fetchone()
            return dict(row) if row else None

    def adjust_holding_quantity(
        self,
        holding_id: int,
        qty_delta: float,
        new_avg_cost_idr: float | None = None,
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM holdings WHERE id=?", (int(holding_id),)).fetchone()
            if not row:
                return None
            new_qty = max(0.0, float(row["quantity"]) + float(qty_delta))
            avg_c = float(row["avg_cost_idr"]) if new_avg_cost_idr is None else max(0.0, float(new_avg_cost_idr))
            conn.execute(
                "UPDATE holdings SET quantity=?, avg_cost_idr=?, updated_at=? WHERE id=?",
                (new_qty, avg_c, _utc_now(), int(holding_id)),
            )
            conn.commit()
            return dict(conn.execute("SELECT * FROM holdings WHERE id=?", (int(holding_id),)).fetchone())

    def upsert_holding(self, payload: dict[str, Any]) -> dict[str, Any]:
        sleeve = str(payload["sleeve"])
        if sleeve not in SLEEVE_NAMES:
            raise ValueError(f"Invalid sleeve '{sleeve}'. Expected one of {SLEEVE_NAMES}")
        qty = float(payload["quantity"])
        if qty < 0:
            raise ValueError("Quantity cannot be negative.")
        now = _utc_now()
        hid = payload.get("id")
        custody = payload.get("custody_type") or _infer_custody(sleeve)
        symbol = str(payload.get("symbol", "")).strip() or sleeve.upper()
        name = str(payload.get("name", "")).strip() or symbol
        platform = str(payload.get("platform", "")).strip() or "Manual"
        unit_type = str(payload.get("unit_type", "idr")).strip().lower()
        if unit_type == "lot":
            unit_type = "share"
            qty = qty * 100.0
        if sleeve in ("idx_equity", "us_equity") and unit_type != "share":
            raise ValueError(
                "Stocks and ETFs must be entered per share (unit_type='share'). "
                "For IDX lots, enter shares = lots × 100."
            )
        avg_cost = float(payload.get("avg_cost_idr") or 0.0)
        manual_px = float(payload["manual_price_idr"]) if payload.get("manual_price_idr") is not None else None
        notes = str(payload.get("notes") or "")

        with self._connect() as conn:
            if hid:
                cur = conn.execute(
                    """
                    UPDATE holdings
                    SET sleeve=?, symbol=?, name=?, platform=?, custody_type=?,
                        quantity=?, unit_type=?, avg_cost_idr=?, manual_price_idr=?, notes=?, updated_at=?
                    WHERE id=?
                    """,
                    (sleeve, symbol, name, platform, custody, qty, unit_type, avg_cost, manual_px, notes, now, int(hid)),
                )
                if cur.rowcount == 0:
                    raise ValueError(f"Holding id={hid} not found.")
                row_id = int(hid)
            else:
                cur = conn.execute(
                    """
                    INSERT INTO holdings
                        (sleeve, symbol, name, platform, custody_type, quantity, unit_type, avg_cost_idr, manual_price_idr, notes, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (sleeve, symbol, name, platform, custody, qty, unit_type, avg_cost, manual_px, notes, now),
                )
                row_id = int(cur.lastrowid)
            conn.commit()
            row = conn.execute("SELECT * FROM holdings WHERE id=?", (row_id,)).fetchone()
            return dict(row)

    def delete_holding(self, holding_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM holdings WHERE id=?", (int(holding_id),))
            conn.commit()
            return cur.rowcount > 0

    def load_sample_portfolio(self, latest_prices: dict[str, float]) -> list[dict[str, Any]]:
        """Populate a sample Rp 550M portfolio matching the Fallback All-Weather split."""
        sgdidr = _safe_pos_float(latest_prices.get("sgdidr"), 14250.0)
        usdidr = _safe_pos_float(latest_prices.get("usdidr"), 18380.0)
        gold_g = _safe_pos_float(latest_prices.get("gold_antam_idr"), 2_386_500.0)
        rd205 = _safe_pos_float(latest_prices.get("rdpu_rd205"), 1941.0)
        rd1763 = _safe_pos_float(latest_prices.get("rdpt_corp_rd1763"), 3520.0)
        bbca = _safe_pos_float(latest_prices.get("BBCA.JK"), 7500.0)
        voo_px = _safe_pos_float(latest_prices.get("VOO"), round(550.0 * usdidr, 0))
        bbca_shares = max(100, round(55_000_000 / bbca / 100.0) * 100)

        samples = [
            {"sleeve": "fx_reserve", "symbol": "SGD", "name": "SGD Time Deposit", "platform": "Bank Deposito", "quantity": round(68_750_000 / sgdidr, 2), "unit_type": "sgd", "avg_cost_idr": sgdidr},
            {"sleeve": "fx_reserve", "symbol": "USD", "name": "USD Time Deposit", "platform": "Bank Deposito", "quantity": round(68_750_000 / usdidr, 2), "unit_type": "usd", "avg_cost_idr": usdidr},
            {"sleeve": "gold_bars", "symbol": "GOLD_ANTAM", "name": "Antam Gold Bars", "platform": "Self-Custody", "quantity": round(137_500_000 / gold_g, 1), "unit_type": "gram", "avg_cost_idr": gold_g},
            {"sleeve": "rdpu", "symbol": "RD205", "name": "Batavia Dana Kas Maxima", "platform": "Bareksa", "quantity": round(27_500_000 / rd205, 2), "unit_type": "unit", "avg_cost_idr": rd205},
            {"sleeve": "corp_rdpt", "symbol": "RD1763", "name": "TRIM Dana Tetap 2", "platform": "Bareksa", "quantity": round(137_500_000 / rd1763, 2), "unit_type": "unit", "avg_cost_idr": rd1763},
            {"sleeve": "idx_equity", "symbol": "BBCA.JK", "name": "Bank Central Asia (BBCA)", "platform": "Brokerage", "quantity": float(bbca_shares), "unit_type": "share", "avg_cost_idr": bbca},
            {"sleeve": "us_equity", "symbol": "VOO", "name": "Vanguard S&P 500 ETF (VOO)", "platform": "Pluang", "quantity": round(55_000_000 / voo_px, 4), "unit_type": "share", "avg_cost_idr": voo_px},
        ]
        with self._connect() as conn:
            conn.execute("DELETE FROM holdings")
            conn.commit()
        return [self.upsert_holding(item) for item in samples]

    # ---------- Settings & Investor Profile ----------
    def get_settings(self) -> dict[str, Any]:
        out = json.loads(json.dumps(DEFAULT_SETTINGS))
        with self._connect() as conn:
            for r in conn.execute("SELECT key, value_json FROM app_settings").fetchall():
                try:
                    out[r["key"]] = json.loads(r["value_json"])
                except Exception:
                    continue
        # Ensure all sleeves exist in target_weights
        tw = out.get("target_weights") or {}
        for s in SLEEVE_NAMES:
            tw.setdefault(s, 0.0)
        out["target_weights"] = tw
        out["investor_profile"] = {**DEFAULT_INVESTOR_PROFILE, **(out.get("investor_profile") or {})}
        out["nav_state"] = {**DEFAULT_NAV_STATE, **(out.get("nav_state") or {})}
        out["llm_config"] = {**DEFAULT_LLM_CONFIG, **(out.get("llm_config") or {})}
        return out

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_settings()
        with self._connect() as conn:
            for k, v in patch.items():
                if v is None:
                    continue
                if k == "investor_profile" and isinstance(v, dict):
                    merged = {**cur["investor_profile"], **v, "updated_at": _utc_now()}
                    conn.execute(
                        "INSERT INTO app_settings (key, value_json) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                        (k, json.dumps(merged)),
                    )
                else:
                    conn.execute(
                        "INSERT INTO app_settings (key, value_json) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                        (k, json.dumps(v)),
                    )
            conn.commit()
        return self.get_settings()

    def get_investor_profile(self) -> dict[str, Any]:
        return self.get_settings()["investor_profile"]

    def update_investor_profile(self, patch: dict[str, Any]) -> dict[str, Any]:
        return self.update_settings({"investor_profile": patch})["investor_profile"]

    # ---------- Chat Sessions & Messages ----------
    def list_chat_sessions(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM chat_sessions ORDER BY updated_at DESC, id DESC LIMIT ?", (int(limit),)
            ).fetchall()
            return [dict(r) for r in rows]

    def create_chat_session(self, title: str = "New Portfolio Chat") -> dict[str, Any]:
        now = _utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO chat_sessions (title, created_at, updated_at) VALUES (?, ?, ?)",
                (title[:80], now, now),
            )
            sid = int(cur.lastrowid)
            conn.commit()
            return dict(conn.execute("SELECT * FROM chat_sessions WHERE id=?", (sid,)).fetchone())

    def delete_chat_session(self, session_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM chat_sessions WHERE id=?", (int(session_id),))
            conn.commit()
            return cur.rowcount > 0

    def rename_chat_session(self, session_id: int, title: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE chat_sessions SET title=?, updated_at=? WHERE id=?",
                (title[:80], _utc_now(), int(session_id)),
            )
            conn.commit()

    def get_chat_session(self, session_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM chat_sessions WHERE id=?", (int(session_id),)).fetchone()
            return dict(row) if row else None

    def get_chat_messages(self, session_id: int, limit: int = 100, from_latest: bool = False) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if from_latest:
                rows = conn.execute(
                    "SELECT * FROM (SELECT * FROM chat_messages WHERE session_id=? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
                    (int(session_id), int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM chat_messages WHERE session_id=? ORDER BY id ASC LIMIT ?",
                    (int(session_id), int(limit)),
                ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["tool_calls"] = json.loads(d.pop("tool_calls_json") or "[]")
                d["charts"] = json.loads(d.pop("charts_json") or "[]")
                d["reasoning"] = str(d.get("reasoning") or "")
                d["reasoning_tokens"] = int(d.get("reasoning_tokens") or 0)
                out.append(d)
            return out

    def append_chat_message(
        self,
        session_id: int,
        role: str,
        content: str,
        tool_calls: list[dict[str, Any]] | None = None,
        charts: list[dict[str, Any]] | None = None,
        reasoning: str = "",
        reasoning_tokens: int = 0,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO chat_messages (session_id, role, content, reasoning, reasoning_tokens, tool_calls_json, charts_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(session_id),
                    role,
                    content,
                    str(reasoning or ""),
                    int(reasoning_tokens or 0),
                    json.dumps(tool_calls or []),
                    json.dumps(charts or []),
                    now,
                ),
            )
            mid = int(cur.lastrowid)
            conn.execute("UPDATE chat_sessions SET updated_at=? WHERE id=?", (now, int(session_id)))
            conn.commit()
            r = dict(conn.execute("SELECT * FROM chat_messages WHERE id=?", (mid,)).fetchone())
            r["tool_calls"] = json.loads(r.pop("tool_calls_json") or "[]")
            r["charts"] = json.loads(r.pop("charts_json") or "[]")
            r["reasoning"] = str(r.get("reasoning") or "")
            r["reasoning_tokens"] = int(r.get("reasoning_tokens") or 0)
            return r

    def export_all_json(self) -> dict[str, Any]:
        settings = self.get_settings()
        # Never leak raw LLM/Brave API keys or PIN hashes in downloadable JSON backups
        if isinstance(settings.get("llm_config"), dict):
            settings["llm_config"] = {**settings["llm_config"], "api_key": "", "brave_api_key": ""}
        if isinstance(settings.get("security_config"), dict):
            settings["security_config"] = {**settings["security_config"], "pin_hash": ""}
        return {
            "exported_at": _utc_now(),
            "holdings": self.list_holdings(),
            "transactions": self.list_transactions(limit=5000),
            "nav_snapshots": self.list_nav_snapshots(),
            "settings": settings,
        }

    # ---------- Security / 2-Layer PIN Config ----------
    def get_security_config(self) -> dict[str, Any]:
        return dict(self.get_settings().get("security_config") or DEFAULT_SECURITY_CONFIG)

    def set_pin_hash(self, pin_hash: str) -> dict[str, Any]:
        cfg = {
            "pin_hash": str(pin_hash or "").strip(),
            "pin_updated_at": _utc_now() if pin_hash else None,
        }
        self.update_settings({"security_config": cfg})
        return cfg

    # ---------- LLM Config ----------
    def get_llm_settings(self) -> dict[str, Any]:
        return dict(self.get_settings().get("llm_config") or DEFAULT_LLM_CONFIG)

    def update_llm_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_llm_settings()
        merged = dict(cur)
        if "provider" in patch and patch["provider"] is not None:
            prov = str(patch["provider"]).strip().lower()
            if prov not in ("openrouter", "openai", "gemini"):
                raise ValueError("Provider must be 'openrouter', 'openai', or 'gemini'.")
            merged["provider"] = prov
        if "model" in patch and patch["model"] is not None:
            merged["model"] = str(patch["model"]).strip()
        if "base_url" in patch and patch["base_url"] is not None:
            burl = str(patch["base_url"]).strip().rstrip("/")
            if burl and not (burl.startswith("http://") or burl.startswith("https://")):
                raise ValueError("Base URL must start with http:// or https://")
            merged["base_url"] = burl
        if patch.get("clear_api_key"):
            merged["api_key"] = ""
        elif "api_key" in patch and patch["api_key"] is not None:
            k = str(patch["api_key"]).strip()
            if k:
                merged["api_key"] = k
        if patch.get("clear_brave_api_key"):
            merged["brave_api_key"] = ""
        elif "brave_api_key" in patch and patch["brave_api_key"] is not None:
            bk = str(patch["brave_api_key"]).strip()
            if bk:
                merged["brave_api_key"] = bk
        self.update_settings({"llm_config": merged})
        return merged

    # ---------- Transactions & Cash-Flow Ledger ----------
    def list_transactions(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM transactions ORDER BY tx_date DESC, id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def add_transaction(self, payload: dict[str, Any]) -> dict[str, Any]:
        tx_type = str(payload.get("tx_type", "")).strip().upper()
        if tx_type not in TX_TYPES:
            raise ValueError(f"Invalid tx_type '{tx_type}'. Expected one of {TX_TYPES}.")
        tx_date = str(payload.get("tx_date", "")).strip() or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        try:
            datetime.strptime(tx_date, "%Y-%m-%d")
        except ValueError:
            raise ValueError("tx_date must be a valid YYYY-MM-DD date.")
        sleeve = str(payload.get("sleeve") or "cash_idr").strip()
        if sleeve not in SLEEVE_NAMES:
            raise ValueError(f"Invalid sleeve '{sleeve}'. Expected one of {SLEEVE_NAMES}.")
        amount_idr = max(0.0, float(payload.get("amount_idr") or 0.0))
        fee_idr = max(0.0, float(payload.get("fee_idr") or 0.0))
        qty = float(payload.get("quantity") or 0.0)
        symbol = str(payload.get("symbol") or "").strip().upper()
        notes = str(payload.get("notes") or "").strip()
        holding_id = int(payload["holding_id"]) if payload.get("holding_id") is not None else None
        qty_delta = float(payload.get("qty_delta") or 0.0)
        cash_holding_id = int(payload["cash_holding_id"]) if payload.get("cash_holding_id") is not None else None
        cash_qty_delta = float(payload.get("cash_qty_delta") or 0.0)
        now = _utc_now()

        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO transactions (
                    tx_date, tx_type, sleeve, symbol, quantity, amount_idr, fee_idr,
                    holding_id, qty_delta, cash_holding_id, cash_qty_delta, notes, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tx_date, tx_type, sleeve, symbol, qty, amount_idr, fee_idr,
                    holding_id, qty_delta, cash_holding_id, cash_qty_delta, notes, now,
                ),
            )
            tid = int(cur.lastrowid)
            conn.commit()
            return dict(conn.execute("SELECT * FROM transactions WHERE id=?", (tid,)).fetchone())

    def get_transaction(self, tx_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM transactions WHERE id=?", (int(tx_id),)).fetchone()
            return dict(row) if row else None

    def set_transaction_unit_delta(self, tx_id: int, unit_delta: float) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE transactions SET unit_delta=? WHERE id=?", (float(unit_delta), int(tx_id)))
            conn.commit()

    def delete_transaction(self, tx_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM transactions WHERE id=?", (int(tx_id),))
            conn.commit()
            return cur.rowcount > 0

    def get_transaction_summary(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT tx_type, COALESCE(SUM(amount_idr), 0) AS amt, COALESCE(SUM(fee_idr), 0) AS fee, COUNT(*) AS n FROM transactions GROUP BY tx_type"
            ).fetchall()
        by_type = {r["tx_type"]: {"amount": float(r["amt"]), "fee": float(r["fee"]), "count": int(r["n"])} for r in rows}
        dep = by_type.get("DEPOSIT", {}).get("amount", 0.0)
        wdr = by_type.get("WITHDRAW", {}).get("amount", 0.0)
        div = by_type.get("DIVIDEND", {}).get("amount", 0.0)
        fees = sum(v.get("fee", 0.0) for v in by_type.values())
        count = sum(v.get("count", 0) for v in by_type.values())
        return {
            "tx_count": int(count),
            "total_deposits_idr": round(dep, 0),
            "total_withdrawals_idr": round(wdr, 0),
            "total_dividends_idr": round(div, 0),
            "total_fees_idr": round(fees, 0),
            "net_invested_idr": round(dep - wdr, 0),
        }

    # ---------- Unitized Daily Portfolio NAV (Base = 100) ----------
    def get_nav_state(self) -> dict[str, Any]:
        return dict(self.get_settings().get("nav_state") or DEFAULT_NAV_STATE)

    def list_nav_snapshots(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM nav_snapshots ORDER BY date ASC").fetchall()
            return [dict(r) for r in rows]

    def lock_initial_nav(
        self,
        date_str: str,
        total_value_idr: float,
        sgdidr_rate: float,
        base_nav: float = 100.0,
    ) -> dict[str, Any]:
        if total_value_idr <= 0:
            raise ValueError("Add at least one holding with value > 0 before locking initial NAV.")
        rate = sgdidr_rate if sgdidr_rate > 0 else 14250.0
        units = float(total_value_idr) / float(base_nav)
        now = _utc_now()
        nav_state = {
            "locked": True,
            "base_date": date_str,
            "base_nav": float(base_nav),
            "total_units": units,
            "base_sgdidr": float(rate),
        }
        with self._connect() as conn:
            conn.execute("DELETE FROM nav_snapshots")
            conn.execute(
                """
                INSERT INTO nav_snapshots (date, nav_idr, nav_sgd, total_value_idr, total_units, net_cash_flow_idr, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (date_str, float(base_nav), float(base_nav), float(total_value_idr), units, float(total_value_idr), now),
            )
            conn.commit()
        self.update_settings({"nav_state": nav_state})
        return nav_state

    def record_nav_snapshot(
        self,
        date_str: str,
        total_value_idr: float,
        sgdidr_rate: float,
        cash_flow_delta_idr: float = 0.0,
        explicit_unit_delta: float | None = None,
    ) -> dict[str, Any] | None:
        st = self.get_nav_state()
        if not st.get("locked"):
            return None
        units_before = float(st.get("total_units") or 0.0)
        units = units_before
        base_sgd = float(st.get("base_sgdidr") or sgdidr_rate or 14250.0)
        rate = sgdidr_rate if sgdidr_rate > 0 else base_sgd
        snaps = self.list_nav_snapshots()
        prev_on_or_before = [x for x in snaps if str(x["date"]) <= date_str]
        if prev_on_or_before:
            prev_nav = float(prev_on_or_before[-1]["nav_idr"])
        elif snaps:
            prev_nav = float(snaps[0]["nav_idr"])
        else:
            prev_nav = float(st.get("base_nav") or 100.0)

        existing_cf = 0.0
        with self._connect() as conn:
            ex = conn.execute("SELECT net_cash_flow_idr FROM nav_snapshots WHERE date=?", (date_str,)).fetchone()
            if ex:
                existing_cf = float(ex["net_cash_flow_idr"])

        if explicit_unit_delta is not None and abs(explicit_unit_delta) > 0:
            units = max(0.0, units + float(explicit_unit_delta))
            st["total_units"] = units
            self.update_settings({"nav_state": st})
        elif abs(cash_flow_delta_idr) > 0 and prev_nav > 1e-6:
            units = max(0.0, units + float(cash_flow_delta_idr) / prev_nav)
            st["total_units"] = units
            self.update_settings({"nav_state": st})

        nav_idr = (float(total_value_idr) / units) if units > 1e-9 else prev_nav
        nav_sgd = nav_idr * (base_sgd / rate)
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO nav_snapshots (date, nav_idr, nav_sgd, total_value_idr, total_units, net_cash_flow_idr, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    nav_idr=excluded.nav_idr,
                    nav_sgd=excluded.nav_sgd,
                    total_value_idr=excluded.total_value_idr,
                    total_units=excluded.total_units,
                    net_cash_flow_idr=excluded.net_cash_flow_idr,
                    updated_at=excluded.updated_at
                """,
                (date_str, round(nav_idr, 4), round(nav_sgd, 4), round(float(total_value_idr), 0), units, round(existing_cf + cash_flow_delta_idr, 0), now),
            )
            conn.commit()
            row = dict(conn.execute("SELECT * FROM nav_snapshots WHERE date=?", (date_str,)).fetchone())
            row["unit_delta_applied"] = units - units_before
            return row


def apply_transaction_to_portfolio(
    db: PortfolioDB,
    payload: dict[str, Any],
    policy: dict[str, Any],
    daily_idr: pd.DataFrame,
    watchlist: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record a transaction, update linked holding(s) atomically, and adjust unitized NAV if locked."""
    tx_type = str(payload.get("tx_type", "")).strip().upper()
    if tx_type not in TX_TYPES:
        raise ValueError(f"Invalid tx_type '{tx_type}'. Expected one of {TX_TYPES}.")

    snap_before = compute_portfolio_snapshot(db, policy, daily_idr, watchlist=watchlist)
    by_id = {int(h["id"]): h for h in snap_before["holdings"]}

    raw_hid = payload.get("holding_id")
    holding_id = int(raw_hid) if raw_hid not in (None, "", 0, "0") else None
    raw_cid = payload.get("cash_holding_id")
    cash_holding_id = int(raw_cid) if raw_cid not in (None, "", 0, "0") else None
    if cash_holding_id == holding_id:
        cash_holding_id = None

    amount_idr = max(0.0, float(payload.get("amount_idr") or 0.0))
    fee_idr = max(0.0, float(payload.get("fee_idr") or 0.0))
    qty_in = max(0.0, float(payload.get("quantity") or 0.0))

    eff_payload = dict(payload)
    eff_payload["tx_type"] = tx_type
    qty_delta = 0.0
    cash_qty_delta = 0.0
    new_avg_cost: float | None = None

    if holding_id is not None:
        h = by_id.get(holding_id)
        if not h:
            raise ValueError(f"Selected holding (id={holding_id}) not found.")
        eff_payload["sleeve"] = h["sleeve"]
        eff_payload["symbol"] = h["symbol"]
        unit_type = str(h.get("unit_type") or "idr").lower()
        unit_px = 1.0 if unit_type == "idr" else float(h.get("unit_price_idr") or 0.0)

        if qty_in > 0:
            qty_abs = qty_in
            if amount_idr <= 0 and unit_px > 0:
                amount_idr = qty_abs * unit_px
        elif amount_idr > 0:
            if unit_type == "idr":
                qty_abs = amount_idr
            elif unit_px > 0:
                qty_abs = amount_idr / unit_px
            else:
                raise ValueError(f"Enter quantity for '{h['name']}' (no live unit price available).")
        else:
            raise ValueError("Enter a positive amount or quantity.")

        old_qty = float(h["quantity"])
        if tx_type in ("DEPOSIT", "BUY"):
            qty_delta = qty_abs
            old_avg = float(h.get("avg_cost_idr") or 0.0)
            if unit_type != "idr" and old_avg > 0 and (old_qty + qty_abs) > 0 and amount_idr > 0:
                new_avg_cost = (old_qty * old_avg + amount_idr) / (old_qty + qty_abs)
        elif tx_type == "DIVIDEND":
            net_div = max(0.0, amount_idr - fee_idr)
            if unit_type == "idr":
                qty_delta = net_div
            elif qty_in <= 0 and unit_px > 0:
                qty_delta = net_div / unit_px
            else:
                qty_delta = qty_abs
        elif tx_type in ("WITHDRAW", "SELL"):
            if qty_abs > old_qty + 1e-6:
                raise ValueError(
                    f"Insufficient balance in {h['name']}: held {old_qty:g} {unit_type}, cannot deduct {qty_abs:g}."
                )
            qty_delta = -min(old_qty, qty_abs)

        eff_payload["quantity"] = qty_abs
        eff_payload["amount_idr"] = round(amount_idr, 2)
        eff_payload["holding_id"] = holding_id
        eff_payload["qty_delta"] = qty_delta
    else:
        if amount_idr <= 0:
            raise ValueError("Enter an amount > 0.")

    if cash_holding_id is not None and tx_type in ("BUY", "SELL"):
        ch = by_id.get(cash_holding_id)
        if not ch:
            raise ValueError(f"Selected cash holding (id={cash_holding_id}) not found.")
        c_unit = str(ch.get("unit_type") or "idr").lower()
        c_px = 1.0 if c_unit == "idr" else float(ch.get("unit_price_idr") or 0.0)
        if c_px <= 0:
            raise ValueError(f"Cash holding '{ch['name']}' has no valid unit price.")
        if tx_type == "BUY":
            needed_qty = (amount_idr + fee_idr) / c_px
            if needed_qty > float(ch["quantity"]) + 1e-6:
                raise ValueError(
                    f"Insufficient cash in {ch['name']}: held {float(ch['quantity']):g} {c_unit}, need {needed_qty:g}."
                )
            cash_qty_delta = -min(float(ch["quantity"]), needed_qty)
        else:
            cash_qty_delta = max(0.0, amount_idr - fee_idr) / c_px
        eff_payload["cash_holding_id"] = cash_holding_id
        eff_payload["cash_qty_delta"] = cash_qty_delta
    else:
        eff_payload["cash_holding_id"] = None
        eff_payload["cash_qty_delta"] = 0.0

    # Apply holding mutations
    if holding_id is not None and abs(qty_delta) > 0:
        db.adjust_holding_quantity(holding_id, qty_delta, new_avg_cost_idr=new_avg_cost)
    if cash_holding_id is not None and abs(cash_qty_delta) > 0:
        db.adjust_holding_quantity(cash_holding_id, cash_qty_delta)

    tx = db.add_transaction(eff_payload)

    # Update unitized NAV if locked (DEPOSIT adds units, WITHDRAW removes units; BUY/SELL/DIVIDEND keep units fixed)
    if db.get_nav_state().get("locked"):
        cf_delta = 0.0
        if tx["tx_type"] == "DEPOSIT":
            cf_delta = float(tx["amount_idr"])
        elif tx["tx_type"] == "WITHDRAW":
            cf_delta = -float(tx["amount_idr"])
        snap_after = compute_portfolio_snapshot(db, policy, daily_idr, watchlist=watchlist)
        row = db.record_nav_snapshot(
            tx["tx_date"],
            float(snap_after["total_market_idr"]),
            float(snap_after["sgdidr_rate"]),
            cash_flow_delta_idr=cf_delta,
        )
        if row:
            ud = float(row.get("unit_delta_applied") or 0.0)
            if abs(ud) > 0:
                db.set_transaction_unit_delta(int(tx["id"]), ud)
                tx["unit_delta"] = ud
    return tx


def revert_transaction_from_portfolio(
    db: PortfolioDB,
    tx_id: int,
    policy: dict[str, Any],
    daily_idr: pd.DataFrame,
    watchlist: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Delete a transaction and cleanly revert any linked holding quantity changes and NAV unit delta."""
    tx = db.get_transaction(int(tx_id))
    if not tx:
        return None

    hid = tx.get("holding_id")
    qd = float(tx.get("qty_delta") or 0.0)
    if hid is not None and abs(qd) > 0:
        db.adjust_holding_quantity(int(hid), -qd)

    cid = tx.get("cash_holding_id")
    cqd = float(tx.get("cash_qty_delta") or 0.0)
    if cid is not None and abs(cqd) > 0:
        db.adjust_holding_quantity(int(cid), -cqd)

    db.delete_transaction(int(tx_id))

    if db.get_nav_state().get("locked"):
        cf_delta = 0.0
        if tx["tx_type"] == "DEPOSIT":
            cf_delta = -float(tx["amount_idr"])
        elif tx["tx_type"] == "WITHDRAW":
            cf_delta = float(tx["amount_idr"])
        stored_ud = float(tx.get("unit_delta") or 0.0)
        snap_after = compute_portfolio_snapshot(db, policy, daily_idr, watchlist=watchlist)
        db.record_nav_snapshot(
            tx["tx_date"],
            float(snap_after["total_market_idr"]),
            float(snap_after["sgdidr_rate"]),
            cash_flow_delta_idr=cf_delta,
            explicit_unit_delta=(-stored_ud if abs(stored_ud) > 0 else None),
        )
    return tx


def compute_nav_stats(nav_state: dict[str, Any], snaps: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute summary NAV statistics (IDR & SGD return and Max Drawdown) from persisted snapshots."""
    base_nav = float(nav_state.get("base_nav") or 100.0)
    if not snaps:
        return {
            "latest_nav_idr": None,
            "latest_nav_sgd": None,
            "total_return_idr_pct": None,
            "total_return_sgd_pct": None,
            "max_dd_idr_pct": None,
            "max_dd_sgd_pct": None,
            "points": 0,
        }
    navs_id = [float(x["nav_idr"]) for x in snaps]
    navs_sg = [float(x["nav_sgd"]) for x in snaps]

    def _mdd(vals: list[float]) -> float:
        peak = 0.0
        mdd = 0.0
        for v in vals:
            peak = max(peak, v)
            if peak > 0:
                mdd = min(mdd, (v / peak - 1.0) * 100.0)
        return round(mdd, 2)

    ret_id = round((navs_id[-1] / base_nav - 1.0) * 100.0, 2)
    ret_sg = round((navs_sg[-1] / base_nav - 1.0) * 100.0, 2)
    return {
        "latest_nav_idr": round(navs_id[-1], 2),
        "latest_nav_sgd": round(navs_sg[-1], 2),
        "total_return_idr_pct": 0.0 if ret_id == 0 else ret_id,
        "total_return_sgd_pct": 0.0 if ret_sg == 0 else ret_sg,
        "max_dd_idr_pct": _mdd(navs_id),
        "max_dd_sgd_pct": _mdd(navs_sg),
        "points": len(snaps),
    }


def resolve_holding_price_column(h: dict[str, Any], available_cols: set[str] | Any) -> str | None:
    """Return the matching daily/monthly price cache column name for a holding, or None if unlisted."""
    sym = str(h.get("symbol", "")).strip()
    sym_u = sym.upper()
    sleeve = h.get("sleeve", "")
    unit = str(h.get("unit_type", "idr")).lower()
    if unit == "idr":
        return None
    if unit == "sgd":
        return "sgdidr" if "sgdidr" in available_cols else None
    if unit == "usd":
        return "usdidr" if "usdidr" in available_cols else None
    if unit in EXTRA_FX_UNITS:
        fx_col = f"{unit}idr"
        return fx_col if fx_col in available_cols else None
    if unit == "gram" or sleeve == "gold_bars":
        return "gold_antam_idr" if "gold_antam_idr" in available_cols else None
    for cand in (
        sym,
        sym_u,
        f"{sym_u}.JK",
        f"{sym.lower()}idr",
        f"fund_{sym_u}",
        f"rdpu_{sym.lower()}",
        f"rdpt_corp_{sym.lower()}",
        f"rdpt_stabil_{sym.lower()}",
        f"rdpt_sbn_{sym.lower()}",
    ):
        if cand in available_cols:
            return cand
    return None


def extract_sleeve_asset_breakdown(
    holdings: list[dict[str, Any]],
    available_cols: set[str],
) -> dict[str, dict[str, float]]:
    """Compute normalized per-column weights within each sleeve from actual held assets."""
    raw: dict[str, dict[str, float]] = {}
    for h in holdings:
        sleeve = str(h.get("sleeve") or "")
        if sleeve in ("cash_idr", "fx_reserve", ""):
            continue
        col = resolve_holding_price_column(h, available_cols)
        if not col:
            continue
        val = float(h.get("market_value_idr") or 0.0)
        if val <= 0:
            continue
        bucket = raw.setdefault(sleeve, {})
        bucket[col] = bucket.get(col, 0.0) + val
    out: dict[str, dict[str, float]] = {}
    for sl, bucket in raw.items():
        tot = sum(bucket.values())
        if tot > 0:
            out[sl] = {c: round(v / tot, 4) for c, v in sorted(bucket.items(), key=lambda kv: -kv[1])}
    return out


def _resolve_unit_price_idr(h: dict[str, Any], latest: dict[str, float]) -> float:
    if h.get("manual_price_idr") is not None and float(h["manual_price_idr"]) > 0:
        return float(h["manual_price_idr"])
    unit = str(h.get("unit_type", "idr")).lower()
    sleeve = h.get("sleeve", "")

    if unit == "idr":
        return 1.0
    if unit == "sgd":
        return float(latest.get("sgdidr", 14250.0))
    if unit == "usd":
        return float(latest.get("usdidr", 18380.0))
    if unit in EXTRA_FX_UNITS:
        fx_col = f"{unit}idr"
        if fx_col in latest and pd.notna(latest[fx_col]) and float(latest[fx_col]) > 0:
            return float(latest[fx_col])
        return float(h.get("avg_cost_idr") or 0.0)
    if unit == "gram" or sleeve == "gold_bars":
        return float(latest.get("gold_antam_idr", 2_386_500.0))

    # Direct column match in daily_prices_idr (including auto .JK, Bareksa fund_*, and FX pair suffixes)
    matched_col = resolve_holding_price_column(h, {k for k, v in latest.items() if pd.notna(v) and float(v) > 0})
    if matched_col:
        return float(latest[matched_col])

    # Respect user's saved avg_cost_idr for unlisted funds/bonds before falling back to sleeve benchmark
    avg_cost = float(h.get("avg_cost_idr") or 0.0)
    if avg_cost > 0:
        return avg_cost

    if sleeve == "rdpu":
        return float(latest.get("rdpu_rd205", 1941.0))
    if sleeve == "corp_rdpt":
        return float(latest.get("rdpt_corp_rd1763", 3520.0))
    if sleeve == "gov_bonds":
        return _safe_pos_float(latest.get("rdpt_sbn_rd13"), 56000.0)
    return 0.0


def extract_fx_breakdown(holdings: list[dict[str, Any]]) -> dict[str, float]:
    """Compute normalized per-currency weights across actual fx_reserve holdings (e.g. {'sgd': 0.5, 'eur': 0.3, 'usd': 0.2})."""
    by_cur: dict[str, float] = {}
    for h in holdings:
        if h.get("sleeve") != "fx_reserve":
            continue
        unit = str(h.get("unit_type", "")).lower()
        sym = str(h.get("symbol", "")).lower().replace("/idr", "").replace("idr", "")
        cur = unit if unit in ALL_FX_UNITS else (sym if sym in ALL_FX_UNITS else "")
        if not cur:
            continue
        val = float(h.get("market_value_idr") or 0.0)
        if val > 0:
            by_cur[cur] = by_cur.get(cur, 0.0) + val
    tot = sum(by_cur.values())
    if tot <= 0:
        return {}
    return {k: round(v / tot, 4) for k, v in sorted(by_cur.items(), key=lambda kv: -kv[1])}


def get_fx_rates_map(
    daily_idr: pd.DataFrame,
    watchlist: dict[str, Any] | None = None,
) -> dict[str, float]:
    """Return latest IDR-per-1-unit FX rates for IDR + every forex pair listed in Markets watchlist."""
    rates: dict[str, float] = {"IDR": 1.0}
    if daily_idr is None or daily_idr.empty:
        return rates
    latest = daily_idr.iloc[-1].to_dict()

    fx_keys: list[tuple[str, str]] = []
    if watchlist:
        for it in (watchlist.get("categories") or {}).get("forex", {}).get("items", []):
            k = str(it.get("key") or "").strip()
            sym = str(it.get("symbol") or "").strip().upper().replace("/IDR", "")
            code = sym if (len(sym) == 3 and sym.isalpha()) else k.replace("idr", "").upper()
            if k and code and code != "IDR":
                fx_keys.append((code, k))
    if not fx_keys:
        for code in ("SGD", "USD"):
            fx_keys.append((code, f"{code.lower()}idr"))

    for code, col in fx_keys:
        if col in latest and pd.notna(latest[col]):
            v = _safe_pos_float(latest[col], 0.0)
            if v > 0:
                rates[code] = round(v, 4)
    return rates


def convert_daily_frame_to_currency(
    daily_idr: pd.DataFrame,
    currency: str,
    fx_rates: dict[str, float] | None = None,
) -> tuple[pd.DataFrame, str, pd.Series | None]:
    """Convert daily IDR price columns into any listed FX currency. Returns (df, effective_curr, fx_series)."""
    cur = (currency or "IDR").strip().upper()
    if cur == "IDR" or (fx_rates is not None and cur not in fx_rates):
        return daily_idr, "IDR", None
    fx_col = f"{cur.lower()}idr"
    if fx_col not in daily_idr.columns:
        return daily_idr, "IDR", None
    fx_ser = pd.to_numeric(daily_idr[fx_col], errors="coerce").ffill()
    valid = fx_ser.replace(0.0, float("nan"))
    if valid.dropna().empty:
        return daily_idr, "IDR", None
    converted = daily_idr.div(valid, axis=0)
    return converted, cur, fx_ser


def compute_portfolio_snapshot(
    db: PortfolioDB,
    policy: dict[str, Any],
    daily_idr: pd.DataFrame,
    target_weights: dict[str, float] | None = None,
    watchlist: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute live portfolio IDR/SGD valuation, walk-away cash, sleeve drift, custody split & alerts."""
    latest = daily_idr.iloc[-1].to_dict()
    latest_date = str(daily_idr.index[-1].date())
    sgdidr = _safe_pos_float(latest.get("sgdidr"), 14250.0)
    usdidr = _safe_pos_float(latest.get("usdidr"), 18380.0)

    gold_sell_spread = float(policy.get("platforms", {}).get("antam_gold", {}).get("sell_buyback_spread", 0.095))
    ipot_sell_fee = float(policy.get("platforms", {}).get("indopremier", {}).get("sell_fee", 0.0029))
    fx_spread = float(policy.get("platforms", {}).get("forex", {}).get("conversion_spread", 0.003))

    settings = db.get_settings()
    raw_tgt = target_weights or settings["target_weights"]
    t_sum = sum(max(0.0, float(raw_tgt.get(s, 0.0))) for s in SLEEVE_NAMES) or 1.0
    tgt = {s: max(0.0, float(raw_tgt.get(s, 0.0))) / t_sum for s in SLEEVE_NAMES}

    holdings_out: list[dict[str, Any]] = []
    sleeve_val: dict[str, float] = {s: 0.0 for s in SLEEVE_NAMES}
    custody_val: dict[str, float] = {
        "domestic_idr": 0.0,
        "foreign_hard_currency": 0.0,
        "physical_self_custody": 0.0,
        "us_global_etf": 0.0,
    }
    total_mkt = 0.0
    total_cost = 0.0
    total_walk = 0.0

    for h in db.list_holdings():
        unit = str(h["unit_type"]).lower()
        qty = float(h["quantity"])
        px_idr = _resolve_unit_price_idr(h, latest)
        mult = 100.0 if unit == "lot" else 1.0
        mkt_idr = qty * mult * px_idr
        cost_idr = qty * mult * float(h.get("avg_cost_idr") or 0.0)
        if cost_idr <= 0:
            cost_idr = mkt_idr

        sleeve = h["sleeve"]
        if sleeve == "gold_bars":
            walk_idr = mkt_idr * (1.0 - gold_sell_spread)
        elif sleeve == "idx_equity":
            walk_idr = mkt_idr * (1.0 - ipot_sell_fee)
        elif sleeve in ("fx_reserve", "us_equity"):
            walk_idr = mkt_idr * (1.0 - fx_spread)
        else:
            walk_idr = mkt_idr

        pnl_idr = mkt_idr - cost_idr
        pnl_pct = (pnl_idr / cost_idr * 100.0) if cost_idr > 0 else 0.0
        cust = h.get("custody_type") or _infer_custody(sleeve)

        sleeve_val[sleeve] = sleeve_val.get(sleeve, 0.0) + mkt_idr
        custody_val[cust] = custody_val.get(cust, 0.0) + mkt_idr
        total_mkt += mkt_idr
        total_cost += cost_idr
        total_walk += walk_idr

        holdings_out.append(
            {
                **h,
                "unit_price_idr": round(px_idr, 2),
                "market_value_idr": round(mkt_idr, 0),
                "market_value_sgd": round(mkt_idr / sgdidr, 2),
                "walk_away_idr": round(walk_idr, 0),
                "unrealized_pnl_idr": round(pnl_idr, 0),
                "unrealized_pnl_pct": round(pnl_pct, 2),
            }
        )

    sleeves_out = []
    for s in SLEEVE_NAMES:
        val = sleeve_val.get(s, 0.0)
        cur_pct = (val / total_mkt * 100.0) if total_mkt > 0 else 0.0
        tgt_pct = tgt[s] * 100.0
        drift_pct = cur_pct - tgt_pct
        drift_idr = val - (total_mkt * tgt[s])
        sleeves_out.append(
            {
                "sleeve": s,
                "label": SLEEVE_LABELS[s],
                "value_idr": round(val, 0),
                "value_sgd": round(val / sgdidr, 2),
                "current_pct": round(cur_pct, 2),
                "target_pct": round(tgt_pct, 2),
                "drift_pct": round(drift_pct, 2),
                "drift_idr": round(drift_idr, 0),
            }
        )

    custody_pct = {
        k: round((v / total_mkt * 100.0), 1) if total_mkt > 0 else 0.0
        for k, v in custody_val.items()
    }
    non_idr_val = (
        custody_val["foreign_hard_currency"]
        + custody_val["physical_self_custody"]
        + custody_val["us_global_etf"]
    )
    non_idr_shield_pct = round((non_idr_val / total_mkt * 100.0), 1) if total_mkt > 0 else 0.0

    alerts = []
    if total_mkt > 0:
        for sl_k in ("corp_rdpt", "idx_equity", "us_equity", "gold_bars", "fx_reserve"):
            sl_pct = (sleeve_val.get(sl_k, 0.0) / total_mkt) * 100.0
            if sl_pct > 45.0:
                alerts.append(
                    {
                        "level": "warning",
                        "title": f"High Concentration: {SLEEVE_LABELS[sl_k]}",
                        "message": f"{SLEEVE_LABELS[sl_k]} is {sl_pct:.1f}% of your portfolio (>45%). Consider diversifying across uncorrelated sleeves.",
                    }
                )
        if non_idr_shield_pct < 30.0:
            alerts.append(
                {
                    "level": "info",
                    "title": "Non-IDR Exposure Below 30%",
                    "message": f"FX + Gold + US ETFs sit at {non_idr_shield_pct:.1f}%. Adding hard-currency or gold exposure can help cushion Rupiah depreciation.",
                }
            )

    total_pnl = total_mkt - total_cost
    fx_rates = get_fx_rates_map(daily_idr, watchlist)
    return {
        "as_of_date": latest_date,
        "sgdidr_rate": round(sgdidr, 2),
        "usdidr_rate": round(usdidr, 2),
        "fx_rates": fx_rates,
        "display_currencies": list(fx_rates.keys()),
        "total_market_idr": round(total_mkt, 0),
        "total_market_sgd": round(total_mkt / sgdidr, 2),
        "total_walk_away_idr": round(total_walk, 0),
        "total_walk_away_sgd": round(total_walk / sgdidr, 2),
        "total_pnl_idr": round(total_pnl, 0),
        "total_pnl_pct": round((total_pnl / total_cost * 100.0) if total_cost > 0 else 0.0, 2),
        "non_idr_shield_pct": non_idr_shield_pct,
        "custody_pct": custody_pct,
        "fx_breakdown": extract_fx_breakdown(holdings_out),
        "holdings": holdings_out,
        "sleeves": sleeves_out,
        "alerts": alerts,
    }


def compute_rebalance_plan(
    snapshot: dict[str, Any],
    monthly_top_up_idr: float = 0.0,
    drift_band_pct: float = 5.0,
) -> dict[str, Any]:
    """Compute actionable rebalancing trades across all drifted sleeves."""
    total_now = float(snapshot["total_market_idr"])
    new_total = total_now + max(0.0, float(monthly_top_up_idr))
    if new_total <= 0:
        return {"needed": False, "actions": [], "summary": "Portfolio is empty; add holdings first."}

    sleeves = snapshot["sleeves"]
    actions = []
    max_drift = max(abs(float(s["drift_pct"])) for s in sleeves) if sleeves else 0.0

    if monthly_top_up_idr > 0:
        # Cash-flow rebalancing: route all new cash to underweight sleeves first
        deficits = []
        for s in sleeves:
            target_val = new_total * (float(s["target_pct"]) / 100.0)
            gap = max(0.0, target_val - float(s["value_idr"]))
            deficits.append((s, gap))
        gap_sum = sum(g for _, g in deficits) or 1.0
        for s, g in deficits:
            buy_amt = monthly_top_up_idr * (g / gap_sum) if g > 0 else 0.0
            if buy_amt >= 100_000:
                actions.append(
                    {
                        "sleeve": s["sleeve"],
                        "label": s["label"],
                        "action": "BUY",
                        "amount_idr": round(buy_amt, 0),
                        "reason": f"Underweight ({s['current_pct']:.1f}% vs {s['target_pct']:.1f}% target)",
                    }
                )
        return {
            "mode": "cash_flow_top_up",
            "needed": len(actions) > 0,
            "max_drift_pct": round(max_drift, 2),
            "monthly_top_up_idr": round(monthly_top_up_idr, 0),
            "actions": actions,
            "summary": f"Direct Rp {monthly_top_up_idr:,.0f} into underweight sleeves (zero selling).",
        }

    # Lump-sum mode (Rp 0/mo): rebalance only if any sleeve drifted > drift_band_pct
    needed = max_drift > float(drift_band_pct)
    for s in sleeves:
        drift_pct = float(s["drift_pct"])
        drift_idr = float(s["drift_idr"])
        if abs(drift_pct) < 1.0:
            continue
        if drift_idr > 0:
            actions.append(
                {
                    "sleeve": s["sleeve"],
                    "label": s["label"],
                    "action": "TRIM / SELL",
                    "amount_idr": round(drift_idr, 0),
                    "reason": f"Overweight ({s['current_pct']:.1f}% vs {s['target_pct']:.1f}% target)",
                }
            )
        elif drift_idr < 0:
            actions.append(
                {
                    "sleeve": s["sleeve"],
                    "label": s["label"],
                    "action": "BUY",
                    "amount_idr": round(abs(drift_idr), 0),
                    "reason": f"Underweight ({s['current_pct']:.1f}% vs {s['target_pct']:.1f}% target)",
                }
            )

    return {
        "mode": "band_rebalance",
        "needed": needed,
        "drift_band_pct": float(drift_band_pct),
        "max_drift_pct": round(max_drift, 2),
        "actions": actions,
        "summary": (
            f"Max drift is {max_drift:.1f}% (exceeds ±{drift_band_pct:.0f}% band) — rebalance drifted sleeves."
            if needed
            else f"Max drift is {max_drift:.1f}% (inside ±{drift_band_pct:.0f}% band) — no urgent rebalance needed."
        ),
    }
