#!/usr/bin/env python3
"""Idempotent SQLite schema & migration script for Kuratha.

Creates a fresh database (or safely migrates an existing one) with all required
tables, columns, and non-sensitive default settings — without shipping any user
data or API keys.

Usage:
    python scripts/migrate_db.py
    python scripts/migrate_db.py --db path/to/portfolio.db
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.portfolio.core import DEFAULT_DB_PATH, DEFAULT_SETTINGS, PortfolioDB  # noqa: E402


def migrate(db_path: Path) -> None:
    """Create missing tables/columns and normalize legacy setting keys safely."""
    PortfolioDB(db_path)  # Creates schema, seeds DEFAULT_SETTINGS, runs ALTER TABLE guards

    with sqlite3.connect(db_path, timeout=15.0) as conn:
        conn.row_factory = sqlite3.Row
        # Ensure legacy holdings table has manual_price_idr
        holding_cols = {r["name"] for r in conn.execute("PRAGMA table_info(holdings)").fetchall()}
        if "manual_price_idr" not in holding_cols:
            conn.execute("ALTER TABLE holdings ADD COLUMN manual_price_idr REAL")

        # Ensure legacy transactions table has unit_delta & holding link columns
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

        # Ensure legacy chat_messages table supports reasoning / thinking tokens
        msg_cols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_messages)").fetchall()}
        if "reasoning" not in msg_cols:
            conn.execute("ALTER TABLE chat_messages ADD COLUMN reasoning TEXT DEFAULT ''")
        if "reasoning_tokens" not in msg_cols:
            conn.execute("ALTER TABLE chat_messages ADD COLUMN reasoning_tokens INTEGER NOT NULL DEFAULT 0")

        # Legacy unit_type normalization: convert IDX 'lot' holdings (100 shares/lot) to per-'share'
        conn.execute(
            "UPDATE holdings SET quantity = quantity * 100.0, unit_type = 'share' WHERE LOWER(unit_type) = 'lot'"
        )

        # Ensure all default settings keys exist
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value_json) VALUES (?, ?)",
                (key, json.dumps(value)),
            )

        # Strip removed legacy investor_profile keys if present
        row = conn.execute("SELECT value_json FROM app_settings WHERE key='investor_profile'").fetchone()
        if row:
            prof = json.loads(row["value_json"])
            changed = False
            for legacy_k in ("never_sell_gold", "fx_sgd_weight"):
                if legacy_k in prof:
                    prof.pop(legacy_k, None)
                    changed = True
            if changed:
                conn.execute(
                    "UPDATE app_settings SET value_json=? WHERE key='investor_profile'",
                    (json.dumps(prof),),
                )

        # Normalize legacy 'auto' LLM provider to 'openrouter'
        llm_row = conn.execute("SELECT value_json FROM app_settings WHERE key='llm_config'").fetchone()
        if llm_row:
            llm_cfg = json.loads(llm_row["value_json"])
            if llm_cfg.get("provider") == "auto":
                llm_cfg["provider"] = "openrouter"
                conn.execute(
                    "UPDATE app_settings SET value_json=? WHERE key='llm_config'",
                    (json.dumps(llm_cfg),),
                )

        conn.commit()
        tables = [
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
    print(f"Database migrated successfully: {db_path}")
    print(f"Tables ready: {', '.join(tables)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Initialize or migrate Kuratha SQLite database.")
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"Path to SQLite database file (default: {DEFAULT_DB_PATH})",
    )
    args = parser.parse_args()
    migrate(args.db)


if __name__ == "__main__":
    main()
