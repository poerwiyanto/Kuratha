"""Unit & API tests for daily quantitative risk analytics (GARCH, Sortino, Drawdown, CVaR & sleeve attribution)."""

from __future__ import annotations

import math
import os
import tempfile
import unittest
from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from app.main import create_app
from src.portfolio.core import SLEEVE_LABELS
from src.quant.risk import compute_portfolio_risk_metrics, compute_series_risk_metrics

ROOT_DIR = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT_DIR / "data" / "cache"


class TestRiskAnalytics(unittest.TestCase):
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

        # Flat RDPU money market fund must classify cleanly as low_vol_cash
        rdpu_r = compute_series_risk_metrics(self.daily_idr["rdpu_rd205"].iloc[-260:])
        self.assertEqual(rdpu_r["garch"]["model"], "low_vol_cash")
        self.assertEqual(rdpu_r["garch"]["regime_label"], "Low-vol cash")

        # Short window (< 60 days) avoids absurd extrapolated CAGR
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
        # Drop any tracked US ETF columns from test slice so excluded-sleeve logic is tested deterministically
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
        self.assertTrue(any(x["sleeve"] == "cash_idr" for x in res["risk_attribution"]))
        self.assertEqual(res["sleeve_proxies_used"]["idx_equity"], {"idx_jkse": 1.0})
        share_sum = sum(x["risk_share_pct"] for x in res["risk_attribution"])
        self.assertAlmostEqual(share_sum, 100.0, delta=0.5)

        # Verify actual held assets override default sleeve benchmarks across RDPU, RDPT & IDX
        res_custom = compute_portfolio_risk_metrics(
            self.daily_idr, self.daily_sgd,
            {"rdpu": 0.3, "corp_rdpt": 0.4, "idx_equity": 0.3},
            labels_map=SLEEVE_LABELS, basis="holdings",
            sleeve_breakdown={
                "rdpu": {"fund_1742": 1.0},
                "corp_rdpt": {"fund_2105": 1.0},
                "idx_equity": {"SIDO.JK": 1.0},
            },
        )
        self.assertEqual(res_custom["sleeve_proxies_used"]["rdpu"], {"fund_1742": 1.0})
        self.assertEqual(res_custom["sleeve_proxies_used"]["corp_rdpt"], {"fund_2105": 1.0})
        self.assertEqual(res_custom["sleeve_proxies_used"]["idx_equity"], {"SIDO.JK": 1.0})

    def test_03_risk_api_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            old_u, old_p = os.environ.get("APP_USERNAME"), os.environ.get("APP_PASSWORD")
            os.environ["APP_USERNAME"] = "testadmin"
            os.environ["APP_PASSWORD"] = "TestPass123!"
            try:
                app = create_app(db_path=Path(td) / "risk.db", start_scheduler=False)
                with TestClient(app) as client:
                    client.post("/api/v1/auth/login", json={"username": "testadmin", "password": "TestPass123!"})
                    dg = client.get("/api/v1/prices/daily/gold_antam_idr?range=1Y&currency=IDR")
                    self.assertEqual(dg.status_code, 200)
                    self.assertIn("risk", dg.json())
                    self.assertIn("garch", dg.json()["risk"])

                    # Empty portfolio -> target basis
                    pr_empty = client.get("/api/v1/portfolio/risk")
                    self.assertEqual(pr_empty.status_code, 200)
                    self.assertEqual(pr_empty.json()["basis"], "target")

                    # After loading sample -> holdings basis
                    client.post("/api/v1/holdings/load-sample")
                    pr_full = client.get("/api/v1/portfolio/risk")
                    self.assertEqual(pr_full.status_code, 200)
                    self.assertEqual(pr_full.json()["basis"], "holdings")
                    self.assertGreaterEqual(len(pr_full.json()["risk_attribution"]), 4)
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
