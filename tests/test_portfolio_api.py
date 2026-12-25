"""Unit & E2E FastAPI tests for v2 Daily Prices, Category Watchlist, SQLite Ledger & Mobile UI."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from unittest.mock import patch

import pandas as pd
import yaml
from fastapi.testclient import TestClient

from app.main import create_app
from src.ingestion.pipeline import normalize_watchlist_symbol
from src.portfolio.core import PortfolioDB, compute_portfolio_snapshot, compute_rebalance_plan

ROOT_DIR = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT_DIR / "data" / "cache"
CONFIG_DIR = ROOT_DIR / "config"


class TestPortfolioAndPricesAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.daily_idr = pd.read_csv(CACHE_DIR / "daily_prices_idr.csv", index_col="date", parse_dates=True)
        with open(CONFIG_DIR / "policy.yaml", encoding="utf-8") as f:
            cls.policy = yaml.safe_load(f)

    def test_01_sqlite_ledger_profile_and_rebalance(self):
        with tempfile.TemporaryDirectory() as td:
            db = PortfolioDB(Path(td) / "v2.db")
            latest = self.daily_idr.iloc[-1].to_dict()
            rows = db.load_sample_portfolio({**latest, "sgdidr": float("nan")})
            self.assertEqual(len(rows), 7)
            self.assertTrue(all(r["avg_cost_idr"] > 0 for r in rows))

            # Overweight gold heavily and verify rebalance plan recommends trimming it cleanly
            db.upsert_holding({"sleeve": "gold_bars", "symbol": "GOLD_ANTAM", "name": "Extra Gold", "platform": "Safe", "quantity": 100.0, "unit_type": "gram"})
            snap = compute_portfolio_snapshot(db, self.policy, self.daily_idr)
            self.assertGreater(snap["total_market_idr"], snap["total_walk_away_idr"])
            rebal = compute_rebalance_plan(snap, monthly_top_up_idr=0.0, drift_band_pct=5.0)
            self.assertTrue(rebal["needed"])
            gold_acts = [a["action"] for a in rebal["actions"] if a["sleeve"] == "gold_bars"]
            self.assertEqual(gold_acts, ["TRIM / SELL"])

            # Investor profile update & persistence
            prof = db.update_investor_profile({"fx_sgd_rate_pct": 0.25, "fx_usd_rate_pct": 2.50})
            self.assertAlmostEqual(prof["fx_sgd_rate_pct"], 0.25)
            self.assertAlmostEqual(prof["fx_usd_rate_pct"], 2.50)

    def test_02_symbol_normalization_all_categories(self):
        self.assertEqual(normalize_watchlist_symbol("tlkm", "idx_stocks"), "TLKM.JK")
        self.assertEqual(normalize_watchlist_symbol("eur/idr", "forex"), "EUR")
        self.assertEqual(normalize_watchlist_symbol("fund_rd205", "rdpu"), "RD205")
        self.assertEqual(normalize_watchlist_symbol("voo", "us_etfs"), "VOO")

    def test_03_fastapi_auth_prices_portfolio_and_mobile_ui(self):
        with tempfile.TemporaryDirectory() as td:
            old_u, old_p = os.environ.get("APP_USERNAME"), os.environ.get("APP_PASSWORD")
            os.environ["APP_USERNAME"] = "testadmin"
            os.environ["APP_PASSWORD"] = "TestPass123!"
            try:
                app = create_app(db_path=Path(td) / "e2e.db", start_scheduler=False)
                with TestClient(app) as client:
                    self.assertEqual(client.get("/health").status_code, 200)
                    self.assertEqual(client.get("/api/v1/portfolio").status_code, 401)
                    # Unauthenticated PWA assets & login screen
                    login_r = client.get("/login")
                    self.assertEqual(login_r.status_code, 200)
                    self.assertIn("manifest.webmanifest", login_r.text)
                    self.assertIn("apple-touch-icon", login_r.text)
                    self.assertIn("Sign In", login_r.text)
                    # Whitespace-padded username logs in cleanly with valid cookie
                    self.assertEqual(client.post("/api/v1/auth/login", json={"username": " testadmin ", "password": "TestPass123!"}).status_code, 200)
                    self.assertEqual(client.get("/api/v1/portfolio").status_code, 200)

                    # Mobile-first HTML + static assets
                    idx_r = client.get("/")
                    self.assertEqual(idx_r.status_code, 200)
                    self.assertIn("/static/app.css", idx_r.text)
                    self.assertIn("/static/charts.js", idx_r.text)
                    self.assertIn("/static/app.js", idx_r.text)
                    self.assertIn("tab-portfolio", idx_r.text)
                    self.assertIn("tab-prices", idx_r.text)
                    self.assertIn('id="view-ledger" style="display:block;"', idx_r.text)
                    self.assertIn('value="cash_idr"', idx_r.text)
                    self.assertIn('value="eur"', idx_r.text)
                    self.assertIn('id="profIdrRate"', idx_r.text)
                    css_r = client.get("/static/app.css")
                    self.assertEqual(css_r.status_code, 200)
                    self.assertIn("overflow-x: clip", css_r.text)

                    # Category-grouped Daily Prices
                    pr = client.get("/api/v1/prices")
                    self.assertEqual(pr.status_code, 200)
                    cat_keys = {c["key"] for c in pr.json()["categories"]}
                    for req_cat in ("forex", "gold", "idx_stocks", "rdpu", "corp_rdpt"):
                        self.assertIn(req_cat, cat_keys)

                    # Daily chart + core delete protection
                    dg = client.get("/api/v1/prices/daily/gold_antam_idr?range=1Y&currency=IDR")
                    self.assertEqual(dg.status_code, 200)
                    self.assertIsNotNone(dg.json()["spot_values"])
                    self.assertEqual(client.delete("/api/v1/watchlist/gold_antam_idr").status_code, 400)

                    # PWA manifest, service worker, offline page, and icons work without auth
                    mf = client.get("/manifest.webmanifest")
                    self.assertEqual(mf.status_code, 200)
                    mf_json = mf.json()
                    self.assertEqual(mf_json["display"], "standalone")
                    for ic in mf_json["icons"]:
                        self.assertEqual(client.get(ic["src"]).status_code, 200)
                    sw = client.get("/sw.js")
                    self.assertEqual(sw.status_code, 200)
                    self.assertEqual(sw.headers.get("service-worker-allowed"), "/")
                    self.assertEqual(client.get("/offline.html").status_code, 200)

                    # Portfolio + Profile + Agent status + bug regression checks
                    self.assertEqual(client.post("/api/v1/holdings/load-sample").status_code, 200)
                    self.assertEqual(client.get("/api/v1/portfolio").status_code, 200)
                    self.assertEqual(client.post("/api/v1/holdings", json={
                        "id": 999999, "sleeve": "rdpu", "symbol": "RD205", "name": "Ghost", "quantity": 1, "unit_type": "idr"
                    }).status_code, 400)
                    # Empty target weights rejected; valid target weights saved
                    self.assertEqual(client.put("/api/v1/settings", json={
                        "target_weights": {"fx_reserve": 0, "gold_bars": 0, "rdpu": 0, "corp_rdpt": 0, "idx_equity": 0, "us_equity": 0}
                    }).status_code, 400)
                    self.assertEqual(client.put("/api/v1/settings", json={
                        "target_weights": {"cash_idr": 10, "fx_reserve": 20, "gold_bars": 20, "rdpu": 10, "corp_rdpt": 20, "idx_equity": 10, "us_equity": 10}
                    }).status_code, 200)

                    # Government Bonds (SBN / ORI / SR / FR) sleeve supported in holdings, targets & risk
                    self.assertEqual(client.put("/api/v1/settings", json={
                        "target_weights": {"cash_idr": 10, "fx_reserve": 20, "gold_bars": 20, "rdpu": 5, "corp_rdpt": 15, "gov_bonds": 10, "idx_equity": 10, "us_equity": 10}
                    }).status_code, 200)
                    gb_r = client.post("/api/v1/holdings", json={
                        "sleeve": "gov_bonds", "symbol": "ORI025", "name": "ORI025 Retail Bond",
                        "quantity": 10_000_000, "unit_type": "idr"
                    })
                    self.assertEqual(gb_r.status_code, 200)
                    rk_gb = client.get("/api/v1/portfolio/risk").json()
                    self.assertTrue(any(a["sleeve"] == "gov_bonds" for a in rk_gb["risk_attribution"]))
                    # RD13 resolves live daily price even when categorized under corp_rdpt
                    rd13_h = client.post("/api/v1/holdings", json={
                        "sleeve": "corp_rdpt", "symbol": "RD13", "name": "ABF Bond Index",
                        "quantity": 10, "unit_type": "unit"
                    }).json()
                    snap_rd13 = client.get("/api/v1/portfolio").json()["snapshot"]
                    rd13_row = next(h for h in snap_rd13["holdings"] if h["id"] == rd13_h["id"])
                    self.assertGreater(rd13_row["unit_price_idr"], 40_000.0)

                    # Manual price override + FX breakdown in portfolio snapshot & risk
                    mp_res = client.post("/api/v1/holdings", json={
                        "sleeve": "cash_idr", "symbol": "PRIVATE_BOND", "name": "Private Bond",
                        "quantity": 10, "unit_type": "unit", "manual_price_idr": 2_000_000
                    })
                    self.assertEqual(mp_res.status_code, 200)
                    snap = client.get("/api/v1/portfolio").json()["snapshot"]
                    pb = next(h for h in snap["holdings"] if h["symbol"] == "PRIVATE_BOND")
                    self.assertEqual(pb["market_value_idr"], 20_000_000.0)
                    # Stocks/ETFs enforce per-share unit_type (reject 'idr', normalize legacy 'lot' -> 'share')
                    bad_stk = client.post("/api/v1/holdings", json={
                        "sleeve": "us_equity", "symbol": "VOO", "name": "VOO Amount",
                        "quantity": 10_000_000, "unit_type": "idr"
                    })
                    self.assertEqual(bad_stk.status_code, 400)
                    lot_stk = client.post("/api/v1/holdings", json={
                        "sleeve": "idx_equity", "symbol": "BMRI.JK", "name": "Bank Mandiri",
                        "quantity": 2, "unit_type": "lot"
                    })
                    self.assertEqual(lot_stk.status_code, 200)
                    self.assertEqual(lot_stk.json()["unit_type"], "share")
                    self.assertEqual(lot_stk.json()["quantity"], 200.0)
                    # Decimal precision preserved for fractional shares & mutual fund units
                    dec_stk = client.post("/api/v1/holdings", json={
                        "sleeve": "us_equity", "symbol": "VOO", "name": "VOO Fractional",
                        "quantity": 1.234567, "unit_type": "share", "avg_cost_idr": 10_000_000.25
                    })
                    self.assertEqual(dec_stk.status_code, 200)
                    self.assertAlmostEqual(dec_stk.json()["quantity"], 1.234567, places=6)
                    dec_unit = client.post("/api/v1/holdings", json={
                        "sleeve": "rdpu", "symbol": "RD205", "name": "Batavia RDPU",
                        "quantity": 1234.5678, "unit_type": "unit", "avg_cost_idr": 1941.25
                    })
                    self.assertEqual(dec_unit.status_code, 200)
                    self.assertAlmostEqual(dec_unit.json()["quantity"], 1234.5678, places=4)
                    self.assertIn("sgd", snap["fx_breakdown"])
                    self.assertIn("usd", snap["fx_breakdown"])
                    rk = client.get("/api/v1/portfolio/risk").json()
                    self.assertIn("fx_breakdown_used", rk)

                    # Lock initial NAV = 100 & verify holding-linked DEPOSIT, WITHDRAW, BUY, SELL, DIVIDEND & DELETE revert
                    cash_h = client.post("/api/v1/holdings", json={
                        "sleeve": "cash_idr", "symbol": "IDR", "name": "IDR Cash",
                        "quantity": 20_000_000, "unit_type": "idr"
                    }).json()
                    lk = client.post("/api/v1/portfolio/nav/lock", json={"base_date": "2026-12-10", "base_nav": 100.0})
                    self.assertEqual(lk.status_code, 200)
                    self.assertEqual(lk.json()["snapshots"][0]["nav_idr"], 100.0)
                    init_units = lk.json()["nav_state"]["total_units"]
                    self.assertEqual(client.post("/api/v1/transactions", json={
                        "tx_date": "9999-99-99", "tx_type": "DEPOSIT", "sleeve": "cash_idr", "amount_idr": 10_000
                    }).status_code, 400)
                    # 1) Linked DEPOSIT: increases IDR Cash by +50M AND adds units so NAV stays 100.00
                    tx_r = client.post("/api/v1/transactions", json={
                        "tx_date": lk.json()["nav_state"]["base_date"],
                        "tx_type": "DEPOSIT", "holding_id": cash_h["id"], "amount_idr": 50_000_000, "fee_idr": 0
                    })
                    self.assertEqual(tx_r.status_code, 200)
                    cash_after_dep = next(h for h in client.get("/api/v1/portfolio").json()["snapshot"]["holdings"] if h["id"] == cash_h["id"])
                    self.assertAlmostEqual(cash_after_dep["quantity"], 70_000_000.0, places=2)
                    nav_after = client.get("/api/v1/portfolio/nav").json()
                    self.assertIn("max_dd_sgd_pct", nav_after["stats"])
                    self.assertAlmostEqual(nav_after["nav_state"]["total_units"], init_units + 500_000.0, places=1)
                    self.assertAlmostEqual(nav_after["stats"]["latest_nav_idr"], 100.0, places=2)
                    # 2) Linked WITHDRAW: deducts IDR Cash by -10M AND reduces units so NAV stays 100.00
                    tx_w = client.post("/api/v1/transactions", json={
                        "tx_date": lk.json()["nav_state"]["base_date"],
                        "tx_type": "WITHDRAW", "holding_id": cash_h["id"], "amount_idr": 10_000_000, "fee_idr": 0
                    })
                    self.assertEqual(tx_w.status_code, 200)
                    cash_after_w = next(h for h in client.get("/api/v1/portfolio").json()["snapshot"]["holdings"] if h["id"] == cash_h["id"])
                    self.assertAlmostEqual(cash_after_w["quantity"], 60_000_000.0, places=2)
                    nav_w = client.get("/api/v1/portfolio/nav").json()
                    self.assertAlmostEqual(nav_w["nav_state"]["total_units"], init_units + 400_000.0, places=1)
                    self.assertAlmostEqual(nav_w["stats"]["latest_nav_idr"], 100.0, places=2)
                    # Over-withdraw must be rejected cleanly
                    self.assertEqual(client.post("/api/v1/transactions", json={
                        "tx_date": lk.json()["nav_state"]["base_date"],
                        "tx_type": "WITHDRAW", "holding_id": cash_h["id"], "amount_idr": 999_000_000
                    }).status_code, 400)
                    # 3) Linked BUY with paired cash holding: adds shares & deducts cash, units unchanged
                    u_pre_buy = nav_w["nav_state"]["total_units"]
                    tx_b = client.post("/api/v1/transactions", json={
                        "tx_date": lk.json()["nav_state"]["base_date"],
                        "tx_type": "BUY", "holding_id": lot_stk.json()["id"], "cash_holding_id": cash_h["id"],
                        "quantity": 100, "amount_idr": 500_000, "fee_idr": 0
                    })
                    self.assertEqual(tx_b.status_code, 200)
                    snap_b = client.get("/api/v1/portfolio").json()["snapshot"]
                    self.assertAlmostEqual(next(h for h in snap_b["holdings"] if h["id"] == lot_stk.json()["id"])["quantity"], 300.0, places=2)
                    self.assertAlmostEqual(next(h for h in snap_b["holdings"] if h["id"] == cash_h["id"])["quantity"], 59_500_000.0, places=2)
                    self.assertAlmostEqual(client.get("/api/v1/portfolio/nav").json()["nav_state"]["total_units"], u_pre_buy, places=1)
                    # 4) Linked DIVIDEND: adds cash without adding units -> NAV increases > 100.00
                    tx_d = client.post("/api/v1/transactions", json={
                        "tx_date": lk.json()["nav_state"]["base_date"],
                        "tx_type": "DIVIDEND", "holding_id": cash_h["id"], "amount_idr": 5_000_000, "fee_idr": 0
                    })
                    self.assertEqual(tx_d.status_code, 200)
                    self.assertGreater(client.get("/api/v1/portfolio/nav").json()["stats"]["latest_nav_idr"], 100.0)
                    # 5) Deleting all 4 transactions cleanly reverts both holdings and NAV units
                    for del_id in (tx_d.json()["transaction"]["id"], tx_b.json()["transaction"]["id"], tx_w.json()["transaction"]["id"], tx_r.json()["transaction"]["id"]):
                        self.assertEqual(client.delete(f"/api/v1/transactions/{del_id}").status_code, 200)
                    snap_rev = client.get("/api/v1/portfolio").json()["snapshot"]
                    self.assertAlmostEqual(next(h for h in snap_rev["holdings"] if h["id"] == cash_h["id"])["quantity"], 20_000_000.0, places=2)
                    self.assertAlmostEqual(next(h for h in snap_rev["holdings"] if h["id"] == lot_stk.json()["id"])["quantity"], 200.0, places=2)
                    nav_reverted = client.get("/api/v1/portfolio/nav").json()
                    self.assertAlmostEqual(nav_reverted["nav_state"]["total_units"], init_units, places=1)

                    # Extra FX auto-fetch: adding EUR triggers add_watchlist_symbol("EUR", "forex", "EUR / IDR")
                    fetch_calls = []
                    def fake_add_fx(symbol, category, name):
                        fetch_calls.append((symbol, category, name))
                        return {"column": "euridr"}
                    orig_reload = app.state.ctx.state.reload
                    def fake_reload():
                        orig_reload()
                        app.state.ctx.state.daily_idr = app.state.ctx.state.daily_idr.copy()
                        app.state.ctx.state.daily_idr["euridr"] = 19717.36
                    with patch("app.routers.portfolio.add_watchlist_symbol", side_effect=fake_add_fx), \
                         patch.object(app.state.ctx.state, "reload", side_effect=fake_reload):
                        eur_r = client.post("/api/v1/holdings", json={
                            "sleeve": "fx_reserve", "symbol": "EUR", "name": "EUR Cash",
                            "quantity": 1000, "unit_type": "eur",
                        })
                    self.assertEqual(eur_r.status_code, 200)
                    self.assertEqual(fetch_calls, [("EUR", "forex", "EUR / IDR")])
                    snap_eur = client.get("/api/v1/portfolio").json()["snapshot"]
                    eur_h = next(h for h in snap_eur["holdings"] if h["symbol"] == "EUR")
                    self.assertAlmostEqual(eur_h["market_value_idr"], 19_717_360.0, places=1)
                    self.assertIn("eur", snap_eur["fx_breakdown"])

                    # Copilot LLM settings: rejects legacy 'auto', validates base_url, masks key, clears key
                    self.assertEqual(client.put("/api/v1/agent/settings", json={"provider": "auto"}).status_code, 400)
                    bad_url = client.put("/api/v1/agent/settings", json={
                        "provider": "openai", "base_url": "ftp://invalid.example.com"
                    })
                    self.assertEqual(bad_url.status_code, 400)
                    oai = client.put("/api/v1/agent/settings", json={
                        "provider": "openai", "model": "gpt-4o",
                        "base_url": "https://proxy.example.com/v1/", "api_key": "sk-oai-secret-999999"
                    })
                    self.assertEqual(oai.status_code, 200)
                    oai_j = oai.json()
                    self.assertEqual(oai_j["provider"], "openai")
                    self.assertEqual(oai_j["model"], "gpt-4o")
                    self.assertEqual(oai_j["base_url"], "https://proxy.example.com/v1")
                    self.assertEqual(oai_j["base_url_setting"], "https://proxy.example.com/v1")
                    self.assertTrue(oai_j["has_saved_key"])
                    self.assertNotIn("sk-oai-secret-999999", str(oai_j))
                    self.assertEqual(client.get("/api/v1/export").json()["settings"]["llm_config"]["api_key"], "")

                    ls = client.put("/api/v1/agent/settings", json={
                        "provider": "gemini", "model": "gemini-2.5-pro", "base_url": "", "api_key": "sk-test-secret-999999"
                    })
                    self.assertEqual(ls.status_code, 200)
                    ls_j = ls.json()
                    self.assertEqual(ls_j["provider"], "gemini")
                    self.assertEqual(ls_j["model"], "gemini-2.5-pro")
                    self.assertEqual(ls_j["base_url_setting"], "")
                    self.assertTrue(ls_j["has_saved_key"])
                    self.assertNotIn("sk-test-secret-999999", str(ls_j))
                    cl = client.put("/api/v1/agent/settings", json={"clear_api_key": True})
                    self.assertFalse(cl.json()["has_saved_key"])
                    # Brave Search API key is masked, stripped from exports, toggles tools_count, and clears cleanly
                    bs_set = client.put("/api/v1/agent/settings", json={"brave_api_key": "BSA-secret-test-999999"})
                    self.assertEqual(bs_set.status_code, 200)
                    self.assertTrue(bs_set.json()["has_brave_key"])
                    self.assertNotIn("BSA-secret-test-999999", str(bs_set.json()))
                    self.assertEqual(client.get("/api/v1/export").json()["settings"]["llm_config"]["brave_api_key"], "")
                    self.assertEqual(client.get("/api/v1/agent/status").json()["tools_count"], 11)
                    bs_clr = client.put("/api/v1/agent/settings", json={"clear_brave_api_key": True})
                    self.assertFalse(bs_clr.json()["has_brave_key"])
                    self.assertEqual(client.get("/api/v1/agent/status").json()["tools_count"], 10)
                    self.assertEqual(client.get("/api/v1/prices/daily/usd_yield_idr?range=1Y&currency=SGD").json()["currency"], "SGD")
                    # Dynamic multi-currency display tied to Markets FX (USD + graceful IDR fallback for unlisted FX)
                    snap_mc = client.get("/api/v1/portfolio").json()["snapshot"]
                    self.assertIn("IDR", snap_mc["display_currencies"])
                    self.assertIn("SGD", snap_mc["display_currencies"])
                    self.assertIn("USD", snap_mc["display_currencies"])
                    self.assertGreater(snap_mc["fx_rates"]["USD"], 10000.0)
                    dg_usd = client.get("/api/v1/prices/daily/gold_antam_idr?range=1Y&currency=USD").json()
                    self.assertEqual(dg_usd["currency"], "USD")
                    self.assertEqual(dg_usd["unit_label"], "USD")
                    self.assertLess(dg_usd["stats"]["latest"], 500.0)
                    rk_usd = client.get("/api/v1/portfolio/risk?currency=USD").json()
                    self.assertEqual(rk_usd["currency"], "USD")
                    self.assertIsNotNone(rk_usd["active"])
                    nv_usd = client.get("/api/v1/portfolio/nav?currency=USD").json()
                    self.assertEqual(nv_usd["currency"], "USD")
                    self.assertIn("max_dd_selected_pct", nv_usd["stats"])
                    # Stale base_sgdidr must NOT distort day-1 SGD NAV (must match IDR/USD on base_date)
                    nv_id = client.get("/api/v1/portfolio/nav?currency=IDR").json()
                    nv_sg = client.get("/api/v1/portfolio/nav?currency=SGD").json()
                    self.assertEqual(nv_sg["snapshots"][0]["nav_selected"], nv_id["snapshots"][0]["nav_selected"])
                    self.assertEqual(nv_usd["snapshots"][0]["nav_selected"], nv_id["snapshots"][0]["nav_selected"])
                    self.assertEqual(client.get("/api/v1/prices/daily/gold_antam_idr?range=1Y&currency=ZZZ").json()["currency"], "IDR")
                    self.assertEqual(client.get("/api/v1/agent/sessions/99999").status_code, 404)
                    up = client.put("/api/v1/profile", json={"fx_sgd_rate_pct": 0.25, "fx_usd_rate_pct": 2.5})
                    self.assertEqual(up.status_code, 200)
                    self.assertNotIn("fx_sgd_weight", up.json())
                    st = client.get("/api/v1/agent/status")
                    self.assertEqual(st.status_code, 200)
                    self.assertTrue(st.json()["crisis_cache_ready"])

                    # 2-Layer Auth (Password + Security PIN)
                    self.assertFalse(client.get("/api/v1/auth/pin/status").json()["enabled"])
                    # Wrong current password rejected
                    self.assertEqual(client.put("/api/v1/auth/pin", json={"current_password": "wrong", "new_pin": "123456"}).status_code, 401)
                    # Non-numeric / short PIN rejected
                    self.assertEqual(client.put("/api/v1/auth/pin", json={"current_password": "TestPass123!", "new_pin": "12ab"}).status_code, 400)
                    self.assertEqual(client.put("/api/v1/auth/pin", json={"current_password": "TestPass123!", "new_pin": "123"}).status_code, 400)
                    # Valid 6-digit PIN saved as salted scrypt hash and stripped from JSON export
                    pin_set = client.put("/api/v1/auth/pin", json={"current_password": "TestPass123!", "new_pin": "482910"})
                    self.assertEqual(pin_set.status_code, 200)
                    self.assertTrue(pin_set.json()["enabled"])
                    pin_tok0 = pin_set.json()["pin_token"]
                    self.assertTrue(pin_tok0.startswith("pinok:"))
                    self.assertEqual(client.get("/api/v1/export", headers={"X-Pin-Token": pin_tok0}).json()["settings"]["security_config"]["pin_hash"], "")
                    # Logout -> Password step alone must NOT grant access to /api/v1/portfolio
                    self.assertEqual(client.post("/api/v1/auth/logout").status_code, 200)
                    step1 = client.post("/api/v1/auth/login", json={"username": "testadmin", "password": "TestPass123!"})
                    self.assertEqual(step1.status_code, 200)
                    self.assertTrue(step1.json()["pin_required"])
                    self.assertEqual(client.get("/api/v1/portfolio").status_code, 401)
                    # Wrong PIN rejected, right PIN grants session + one-time fresh handoff
                    self.assertEqual(client.post("/api/v1/auth/verify-pin", json={"pin": "000000"}).status_code, 401)
                    self.assertEqual(client.get("/api/v1/portfolio").status_code, 401)
                    step2 = client.post("/api/v1/auth/verify-pin", json={"pin": "482910"})
                    self.assertEqual(step2.status_code, 200)
                    # First /api/v1/auth/session right after login consumes one-time fresh handoff
                    sess1 = client.get("/api/v1/auth/session").json()
                    self.assertTrue(sess1["pin_unlocked"])
                    self.assertTrue(sess1["pin_token"].startswith("pinok:"))
                    # Next page/PWA open (/api/v1/auth/session) requires PIN again, and API without X-Pin-Token returns 401!
                    sess2 = client.get("/api/v1/auth/session").json()
                    self.assertTrue(sess2["pin_enabled"])
                    self.assertFalse(sess2["pin_unlocked"])
                    self.assertEqual(client.get("/api/v1/portfolio").status_code, 401)
                    # Unlock via /api/v1/auth/unlock-pin grants X-Pin-Token -> 200 OK
                    self.assertEqual(client.post("/api/v1/auth/unlock-pin", json={"pin": "999999"}).status_code, 401)
                    unl = client.post("/api/v1/auth/unlock-pin", json={"pin": "482910"})
                    self.assertEqual(unl.status_code, 200)
                    pin_tok = unl.json()["pin_token"]
                    self.assertEqual(client.get("/api/v1/portfolio", headers={"X-Pin-Token": pin_tok}).status_code, 200)
                    # Clear PIN reverts to password-only login
                    pin_clr = client.put("/api/v1/auth/pin", headers={"X-Pin-Token": pin_tok}, json={"current_password": "TestPass123!", "clear_pin": True})
                    self.assertEqual(pin_clr.status_code, 200)
                    self.assertFalse(pin_clr.json()["enabled"])
            finally:
                if old_u is None:
                    os.environ.pop("APP_USERNAME", None)
                else:
                    os.environ["APP_USERNAME"] = old_u
                if old_p is None:
                    os.environ.pop("APP_PASSWORD", None)
                else:
                    os.environ["APP_PASSWORD"] = old_p


if __name__ == "__main__":
    unittest.main()
