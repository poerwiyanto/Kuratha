"""Unit & API tests for daily quantitative risk analytics and Market Data Server endpoints."""

from __future__ import annotations

import importlib.util
import math
import unittest
from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from src.quant.risk import compute_portfolio_risk_metrics, compute_series_risk_metrics

ROOT_DIR = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT_DIR / "data" / "cache"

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


def _load_market_app():
    spec = importlib.util.spec_from_file_location("market_server_app", ROOT_DIR / "market-server" / "app.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod.create_market_app(start_scheduler=False)


class TestRiskAndMarketServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.daily_idr = pd.read_csv(CACHE_DIR / "daily_prices_idr.csv", index_col="date", parse_dates=True)
        cls.daily_sgd = pd.read_csv(CACHE_DIR / "daily_prices_sgd.csv", index_col="date", parse_dates=True)

    def test_01_volatile_asset_and_low_vol_cash_garch(self):
        gold_r = compute_series_risk_metrics(self.daily_idr["gold_antam_idr"].iloc[-260:])
        self.assertIsNotNone(gold_r["sortino_ratio"])
        self.assertGreater(gold_r["ann_vol_pct"], 5.0)
        self.assertLessEqual(gold_r["max_drawdown_pct"], 0.0)
        self.assertLessEqual(gold_r["current_drawdown_pct"], 0.0)
        self.assertLessEqual(gold_r["worst_1d_pct"], gold_r["cvar_95_daily_pct"])
        self.assertIn(gold_r["garch"]["model"], ("garch_1_1_t", "ewma"))
        self.assertIn(gold_r["garch"]["regime"], ("calm", "normal", "elevated", "storm"))
        for k in ("cagr_pct", "ann_vol_pct", "sortino_ratio", "max_drawdown_pct", "cvar_95_daily_pct"):
            self.assertTrue(math.isfinite(gold_r[k]))

        rdpu_r = compute_series_risk_metrics(self.daily_idr["rdpu_rd205"].iloc[-260:])
        self.assertEqual(rdpu_r["garch"]["model"], "low_vol_cash")
        self.assertEqual(rdpu_r["garch"]["regime_label"], "Low-vol cash")

        short_r = compute_series_risk_metrics(self.daily_idr["BBCA.JK"].iloc[-22:])
        self.assertIsNone(short_r["cagr_pct"])

    def test_02_portfolio_risk_and_euler_attribution(self):
        weights = {
            "cash_idr": 0.10,
            "fx_reserve": 0.20,
            "gold_bars": 0.20,
            "rdpu": 0.05,
            "corp_rdpt": 0.25,
            "idx_equity": 0.10,
            "us_equity": 0.10,
        }
        us_cols = [c for c in ("SPY", "VOO", "QQQ", "VT", "VWRA.L") if c in self.daily_idr.columns]
        d_id = self.daily_idr.drop(columns=us_cols) if us_cols else self.daily_idr
        d_sg = self.daily_sgd.drop(columns=[c for c in us_cols if c in self.daily_sgd.columns]) if us_cols else self.daily_sgd
        res = compute_portfolio_risk_metrics(
            d_id, d_sg, weights, labels_map=SLEEVE_LABELS, basis="target",
            idr_cash_rate_pct=4.0, deposit_tax_pct=20.0,
        )
        self.assertEqual(res["basis"], "target")
        self.assertEqual(res["covered_weight_pct"], 90.0)
        self.assertIn("us_equity", res["excluded_sleeves"])
        self.assertIsNotNone(res["idr"]["sortino_ratio"])
        self.assertIsNotNone(res["sgd"]["sortino_ratio"])
        self.assertLess(res["idr"]["max_drawdown_pct"], 0.0)
        self.assertEqual(len(res["risk_attribution"]), 6)
        share_sum = sum(x["risk_share_pct"] for x in res["risk_attribution"])
        self.assertAlmostEqual(share_sum, 100.0, delta=0.5)

    def test_03_market_server_endpoints(self):
        app = _load_market_app()
        with TestClient(app) as client:
            h = client.get("/health")
            self.assertEqual(h.status_code, 200)
            self.assertFalse(h.json()["user_db"])

            p = client.get("/api/v1/market/prices")
            self.assertEqual(p.status_code, 200)
            self.assertIn("SGD", p.json()["fx_rates"])
            self.assertGreaterEqual(len(p.json()["categories"]), 4)

            dg = client.get("/api/v1/market/daily/gold_antam_idr?range=1Y&currency=IDR")
            self.assertEqual(dg.status_code, 200)
            self.assertIn("garch", dg.json()["risk"])
            self.assertGreater(len(dg.json()["dates"]), 200)

            sb = client.get("/api/v1/market/sync-bundle")
            self.assertEqual(sb.status_code, 200)
            self.assertGreater(len(sb.json()["daily_dates"]), 200)
            self.assertGreater(len(sb.json()["crisis_dates"]), 50)

            pv = client.get("/privacy")
            self.assertEqual(pv.status_code, 200)
            self.assertIn("Kuratha Privacy Policy", pv.text)

            br = client.get("/api/v1/market/brave-search?q=test")
            self.assertEqual(br.status_code, 400)

            import os
            old_admin = os.environ.get("ADMIN_API_KEY")
            os.environ["ADMIN_API_KEY"] = "secret-admin-test"
            try:
                r_denied = client.post("/api/v1/market/refresh")
                self.assertEqual(r_denied.status_code, 403)
            finally:
                if old_admin is None:
                    os.environ.pop("ADMIN_API_KEY", None)
                else:
                    os.environ["ADMIN_API_KEY"] = old_admin


if __name__ == "__main__":
    unittest.main()
