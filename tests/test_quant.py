"""Unit tests for v2 quantitative engines: Wind Tunnel, 2010-2026 backtest, 1998/2008 crises & correlations."""

from __future__ import annotations

import unittest
from pathlib import Path

import pandas as pd

from src.quant.backtest import (
    analyze_correlations_and_crash_behavior,
    run_historical_backtest,
    run_severe_crisis_stress,
)
from src.quant.wind_tunnel import (
    build_custom_returns_frame,
    run_multi_horizon_forecast,
    run_wind_tunnel,
)

ROOT_DIR = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT_DIR / "data" / "cache"


class TestQuantV2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ret_idr = pd.read_csv(CACHE_DIR / "monthly_returns_idr.csv", index_col="date", parse_dates=True)
        cls.ret_sgd = pd.read_csv(CACHE_DIR / "monthly_returns_sgd.csv", index_col="date", parse_dates=True)
        cls.crisis_df = pd.read_csv(CACHE_DIR / "crisis_1997_2009.csv", index_col="date", parse_dates=True)
        cls.weights = {
            "fx_reserve": 0.25,
            "gold_bars": 0.25,
            "rdpu": 0.05,
            "corp_rdpt": 0.25,
            "idx_equity": 0.10,
            "us_equity": 0.10,
        }

    def test_01_custom_returns_bank_rates_and_multi_horizon_wind_tunnel(self):
        df_id = build_custom_returns_frame(
            self.ret_idr, self.ret_sgd, currency="IDR",
            fx_sgd_weight=0.50, fx_sgd_rate_pct=0.25, fx_usd_rate_pct=2.50, deposit_tax_pct=20.0,
            idx_mode="bank_consumer", us_ticker="SPY", cache_dir=CACHE_DIR,
        )
        for col in ("cash_idr", "fx_reserve", "gold_bars", "rdpu", "corp_rdpt", "idx_equity", "us_equity"):
            self.assertIn(col, df_id.columns)
        self.assertGreaterEqual(len(df_id), 180)

        mh = run_multi_horizon_forecast(
            df_id, self.weights, currency="IDR",
            initial_lump_sum=550_000_000.0, monthly_top_up=0.0,
            horizons=(1, 3, 5, 10), n_paths=500,
            return_haircuts_annual_pct={"idx_equity": -5.0, "us_equity": -6.0, "gold_bars": -3.0, "fx_reserve": -1.0},
            antam_exit_spread_pct=9.5,
        )
        for hk in ("1Y", "3Y", "5Y", "10Y"):
            self.assertIn(hk, mh["horizons"])
            ga = mh["horizons"][hk]["garch_student_t"]
            self.assertLessEqual(ga["cvar_95_terminal_wealth"], ga["median_final_wealth"])
            self.assertIn("net_walk_away_median", ga)
            self.assertLess(ga["net_walk_away_median"], ga["median_final_wealth"])

        # Shock reduces median wealth vs baseline
        base = run_wind_tunnel(df_id, self.weights, currency="IDR", initial_lump_sum=550_000_000.0, monthly_top_up=0.0, horizon_years=10, n_paths=500, inject_shock=False, seed=42)
        shocked = run_wind_tunnel(df_id, self.weights, currency="IDR", initial_lump_sum=550_000_000.0, monthly_top_up=0.0, horizon_years=10, n_paths=500, inject_shock=True, shock_year=8, shock_drop_pct=-20.0, seed=42)
        self.assertLess(shocked["garch_student_t"]["median_final_wealth"], base["garch_student_t"]["median_final_wealth"])

    def test_02_historical_backtest_2010_2026_and_correlations(self):
        df_id = build_custom_returns_frame(self.ret_idr, self.ret_sgd, "IDR", cache_dir=CACHE_DIR)
        df_sg = build_custom_returns_frame(self.ret_idr, self.ret_sgd, "SGD", cache_dir=CACHE_DIR)
        bt = run_historical_backtest(df_id, df_sg, self.weights, start_amount_idr=550_000_000.0, monthly_top_up_idr=0.0)
        self.assertGreater(bt["idr"]["cagr_pct"], 5.0)
        self.assertLess(bt["idr"]["max_monthly_dd_pct"], 0.0)
        self.assertIn("2026", bt["idr"]["yearly_returns_pct"])
        self.assertIn("5Y", bt["idr"]["rolling_windows"])
        self.assertGreaterEqual(len(bt["regimes"]), 8)
        self.assertEqual(len(bt["chart"]["wealth_sgd"]), len(bt["chart"]["wealth_idr"]))
        self.assertEqual(len(bt["chart"]["drawdown_sgd_pct"]), len(bt["chart"]["dates"]))

        corr = analyze_correlations_and_crash_behavior(df_id, df_sg)
        self.assertEqual(len(corr["assets"]), 8)
        self.assertIn("during_idx_equity_worst_20pct", corr["crash_month_behavior_idr"])
        self.assertIn("during_us_equity_worst_20pct", corr["crash_month_behavior_idr"])

    def test_03_severe_crisis_1998_and_2008(self):
        res = run_severe_crisis_stress(self.crisis_df, self.weights, fx_sgd_weight=0.50)
        for key in ("gfc_2008_crash_only", "gfc_2008_full_2y", "afc_1998_buy_and_hold", "afc_1998_annual_rebal"):
            self.assertIn(key, res)
            self.assertIn("real_cpi_idr_return_pct", res[key])
            self.assertIn("sgd_return_pct", res[key])
        self.assertGreater(res["assumptions"]["cpi_inflation_1997_1999_pct"], 80.0)


if __name__ == "__main__":
    unittest.main()
