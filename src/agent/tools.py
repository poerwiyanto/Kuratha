"""Deterministic quantitative & portfolio management tools for the Portfolio Copilot agent."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pandas as pd

from src.ingestion.pipeline import add_watchlist_symbol
from src.portfolio.core import (
    EXTRA_FX_UNITS,
    SLEEVE_LABELS,
    SLEEVE_NAMES,
    PortfolioDB,
    apply_transaction_to_portfolio,
    compute_nav_stats,
    compute_portfolio_snapshot,
    compute_rebalance_plan,
    convert_daily_frame_to_currency,
    extract_sleeve_asset_breakdown,
    revert_transaction_from_portfolio,
)
from src.quant.backtest import (
    analyze_correlations_and_crash_behavior,
    run_historical_backtest,
    run_severe_crisis_stress,
)
from src.quant.fundamentals import analyze_stock_fundamentals
from src.quant.risk import compute_portfolio_risk_metrics, compute_series_risk_metrics
from src.quant.wind_tunnel import (
    build_custom_returns_frame,
    run_multi_horizon_forecast,
    run_wind_tunnel,
)

DEFAULT_REALISTIC_HAIRCUTS: dict[str, float] = {
    "idx_equity": -5.0,
    "us_equity": -6.0,
    "gold_bars": -3.0,
    "fx_reserve": -1.0,
}

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_portfolio_state",
            "description": "Read the user's live persisted SQLite portfolio holdings, IDR/SGD valuation, walk-away cash, sleeve weights vs target drift, custody split, alerts, and saved Investor Profile.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_market_snapshot",
            "description": "Get latest daily prices, YTD & 1Y changes for ALL tracked assets in the user's Markets watchlist (Forex, Gold, any tracked IDX stocks, RDPU Money Market, RDPT Fixed Income & SBN, US/Global ETFs), Antam retail-vs-spot markup, and latest macro rates (BI rate, ID inflation, US 3M T-bill, USD/IDR, SGD/IDR).",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbols": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of specific asset keys/symbols to inspect. Omit to return ALL tracked assets across every category.",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_wind_tunnel_forecast",
            "description": "Run dual-engine Monte Carlo Wind Tunnel (Moving Block Bootstrap + GARCH(1,1) Student-t + t-Copula) for any custom asset weights, lump sum, monthly top-up, bank FX TD rates, multi-horizon (1Y/3Y/5Y/10Y), realistic return haircuts, optional Year-N correlation-breakdown crash shock, and optional Antam exit spread.",
            "parameters": {
                "type": "object",
                "properties": {
                    "weight_source": {
                        "type": "string",
                        "enum": ["current", "target"],
                        "description": "Which weights to use when `weights` is omitted: 'current' (default — actual live holdings) or 'target' (saved target_weights; requires specifying assets for any gap sleeves not currently held via gap_assets / idx_tickers / us_ticker / fx_sgd_weight).",
                    },
                    "weights": {
                        "type": "object",
                        "description": "Optional custom sleeve weights summing to 1.0 (or 100%). Keys: cash_idr, fx_reserve, gold_bars, rdpu, corp_rdpt, gov_bonds, idx_equity, us_equity.",
                    },
                    "gap_assets": {
                        "type": "object",
                        "description": "When weight_source='target' has sleeves with 0 current holdings, map each gap sleeve -> chosen asset symbol/code (or list of symbols), e.g. {'us_equity': 'VOO', 'gov_bonds': 'rdpt_sbn_rd13', 'rdpu': '1742', 'idx_equity': ['BBCA.JK', 'TLKM.JK']}.",
                    },
                    "initial_lump_sum": {"type": "number", "description": "Optional starting amount override in selected currency. Omit to use the user's actual live total portfolio value."},
                    "monthly_top_up": {"type": "number", "description": "Monthly DCA top-up (0 for pure lump sum)."},
                    "horizons": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "List of investment horizons in years, e.g. [1, 3, 5, 10] or [10].",
                    },
                    "currency": {"type": "string", "enum": ["IDR", "SGD"], "description": "Display currency (default IDR)."},
                    "fx_sgd_weight": {"type": "number", "description": "Optional what-if override for SGD share of FX sleeve (0.0-1.0). Leave omitted to auto-match all currencies in actual FX Reserve holdings."},
                    "fx_sgd_rate_pct": {"type": "number", "description": "Gross annual SGD deposit interest rate % (e.g. 0.25 or 0.0). Defaults to Investor Profile."},
                    "fx_usd_rate_pct": {"type": "number", "description": "Gross annual USD deposit interest rate % (e.g. 2.50 or 0.0). Defaults to Investor Profile."},
                    "deposit_tax_pct": {"type": "number", "description": "Tax on bank deposit interest % (default 20.0)."},
                    "idx_mode": {"type": "string", "enum": ["auto", "jkse", "jkse_div"], "description": "IDX equity proxy: auto (uses your actual held IDX tickers across any sector, or all tracked IDX stocks / IHSG if none held), jkse (broad IHSG index), or jkse_div (IHSG + 3%/yr dividend proxy)."},
                    "idx_tickers": {"type": "array", "items": {"type": "string"}, "description": "Optional custom list of ANY IDX stock tickers (e.g. ['TLKM.JK', 'ASII.JK', 'BREN.JK']). Overrides idx_mode."},
                    "us_ticker": {"type": "string", "description": "Optional US/Global ETF or stock ticker if us_equity > 0 (auto-uses your held US ticker if present, else 'SPY')."},
                    "apply_realistic_haircuts": {"type": "boolean", "description": "If true, applies conservative forward haircuts (IDX -5%, US -6%, Gold -3%, FX -1%/yr) to remove survivorship/bull-run bias."},
                    "inject_shock": {"type": "boolean", "description": "Inject simultaneous correlation-breakdown shock across risky assets."},
                    "shock_year": {"type": "integer", "description": "Year to inject shock (e.g. 8 or 4)."},
                    "shock_drop_pct": {"type": "number", "description": "Simultaneous shock drop % (e.g. -20)."},
                    "antam_exit_spread_pct": {"type": "number", "description": "Optional Antam sell buyback spread % (e.g. 9.5) if user plans to liquidate physical gold at end of horizon."},
                    "n_paths": {"type": "integer", "description": "Number of Monte Carlo paths per engine (default 3000)."},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_historical_backtest",
            "description": "Backtest any custom portfolio across 2010-2026 in both IDR and SGD: full CAGR, volatility, Max Monthly DD, Worst 1M, Avg DD, Avg Intra-Year Dip, Longest Underwater Streak, calendar year-by-year returns, rolling 1Y/3Y/5Y/10Y windows, and historical crisis/bull market regimes (2013, 2015, 2018, 2020 COVID, 2022, 2024-25, 2026).",
            "parameters": {
                "type": "object",
                "properties": {
                    "weight_source": {
                        "type": "string",
                        "enum": ["current", "target"],
                        "description": "Which weights to use when `weights` is omitted: 'current' (default — actual live holdings) or 'target' (saved target_weights; prompts for missing gap-sleeve assets if omitted).",
                    },
                    "weights": {"type": "object", "description": "Optional custom sleeve weights."},
                    "gap_assets": {
                        "type": "object",
                        "description": "Map of gap sleeve -> chosen asset symbol/code (or list of symbols) when weight_source='target'.",
                    },
                    "start_amount_idr": {"type": "number", "description": "Optional starting lump sum override in IDR. Omit to use the user's actual live total portfolio value."},
                    "monthly_top_up_idr": {"type": "number", "description": "Monthly DCA in IDR (default 0)."},
                    "fx_sgd_weight": {"type": "number"},
                    "fx_sgd_rate_pct": {"type": "number"},
                    "fx_usd_rate_pct": {"type": "number"},
                    "idx_mode": {"type": "string", "enum": ["auto", "jkse", "jkse_div"]},
                    "idx_tickers": {"type": "array", "items": {"type": "string"}, "description": "Optional custom list of ANY IDX stock tickers."},
                    "us_ticker": {"type": "string"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_severe_crisis_stress",
            "description": "Stress-test any portfolio through Indonesia's two most severe historical crises using real FRED + Yahoo data: 1998 Asian Financial Crisis (Jul 1997-Jun 1999, +95% CPI inflation, Buy-and-Hold & Annual Rebalanced, -50% Corp RDPT credit shock) and 2008 Global Financial Crisis (Jan 2008-Dec 2009, -12% Corp RDPT shock) in IDR, Real CPI-Adjusted IDR, and SGD.",
            "parameters": {
                "type": "object",
                "properties": {
                    "weight_source": {
                        "type": "string",
                        "enum": ["current", "target"],
                        "description": "Which weights to use when `weights` is omitted: 'current' (default — actual live holdings) or 'target' (saved target_weights).",
                    },
                    "weights": {"type": "object", "description": "Optional custom sleeve weights."},
                    "fx_sgd_weight": {"type": "number"},
                    "rdpt_shock_2008": {"type": "number", "description": "Corp RDPT shock in 2008 (default -0.12 = -12%)."},
                    "rdpt_shock_1998": {"type": "number", "description": "Corp RDPT shock in 1998 (default -0.50 = -50%)."},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_correlations_and_tail_risk",
            "description": "Compute full N×N monthly correlation matrices in both IDR and SGD plus conditional average monthly returns of every asset during IDX worst 20% months and US worst 20% months.",
            "parameters": {
                "type": "object",
                "properties": {
                    "fx_sgd_weight": {"type": "number"},
                    "fx_sgd_rate_pct": {"type": "number"},
                    "fx_usd_rate_pct": {"type": "number"},
                    "idx_mode": {"type": "string", "enum": ["auto", "jkse", "jkse_div"]},
                    "idx_tickers": {"type": "array", "items": {"type": "string"}, "description": "Optional custom list of ANY IDX stock tickers."},
                    "include_us_equity": {"type": "boolean", "description": "Include US/global equity proxy in correlation matrix (default true)."},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compute_rebalance_plan",
            "description": "Check live portfolio drift against target weights and compute actionable Rupiah buy/trim trades across drifted sleeves.",
            "parameters": {
                "type": "object",
                "properties": {
                    "monthly_top_up_idr": {"type": "number", "description": "New monthly cash to deploy (0 for lump-sum band rebalance)."},
                    "drift_band_pct": {"type": "number", "description": "Drift trigger threshold % (default 5.0)."},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_portfolio",
            "description": "Directly modify the user's persisted SQLite portfolio or Investor Profile when requested: add_holding, update_holding, delete_holding, set_target_weights, or update_investor_profile.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["add_holding", "update_holding", "delete_holding", "set_target_weights", "update_investor_profile"],
                    },
                    "holding": {
                        "type": "object",
                        "description": "For add_holding/update_holding: {id?, sleeve, symbol, name, platform, quantity, unit_type (share/unit/gram/idr/sgd/usd/eur/aud/jpy/gbp/chf/myr/cny/hkd), avg_cost_idr?, manual_price_idr?, notes?}. Stocks/ETFs (idx_equity, us_equity) MUST use unit_type='share' (convert IDX lots via lots * 100). Prefer unit_type='unit' for RDPU/RDPT funds.",
                    },
                    "holding_id": {"type": "integer", "description": "For delete_holding."},
                    "target_weights": {"type": "object", "description": "For set_target_weights: map of sleeve -> decimal weight (e.g. {'fx_reserve':0.25, 'gold_bars':0.25, ...})."},
                    "profile_patch": {"type": "object", "description": "For update_investor_profile: partial fields like fx_sgd_rate_pct, fx_usd_rate_pct, idr_cash_rate_pct, deposit_tax_pct, physical_gold_only, monthly_top_up_idr, horizon_years, banks_rule, notes. (FX currency weights are auto-derived from live FX Reserve holdings.)"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_daily_risk_metrics",
            "description": "Compute daily quantitative risk analytics using GARCH(1,1) Student-t volatility regime (Calm/Normal/Elevated/Storm), Sortino ratio, Ann. Volatility, Max/Current Drawdown, Worst 1D drop, 95% Daily CVaR, and (when asset_key is omitted) Euler crash-risk share across portfolio sleeves.",
            "parameters": {
                "type": "object",
                "properties": {
                    "asset_key": {
                        "type": "string",
                        "description": "Optional daily cache column for any tracked asset (Forex, Gold, IDX stock, RDPU/RDPT fund, SBN benchmark, US ETF). Omit for full portfolio risk attribution.",
                    },
                    "range": {
                        "type": "string",
                        "enum": ["1M", "3M", "6M", "1Y", "3Y", "5Y", "ALL"],
                        "description": "Lookback window when asset_key is provided (default '1Y').",
                    },
                    "currency": {
                        "type": "string",
                        "enum": ["IDR", "SGD"],
                        "description": "Currency for per-asset risk lookup (default 'IDR').",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_nav_and_transactions",
            "description": "Read or update unitized daily Portfolio NAV (Base 100) and the Transactions & Cash-Flow Ledger (DEPOSIT, WITHDRAW, BUY, SELL, DIVIDEND). Adding or deleting DEPOSIT/WITHDRAW automatically updates and reverts NAV units accurately.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["get_nav", "lock_nav", "list_transactions", "add_transaction", "delete_transaction"],
                    },
                    "base_date": {"type": "string", "description": "Optional YYYY-MM-DD date for lock_nav."},
                    "base_nav": {"type": "number", "description": "Starting NAV index for lock_nav (default 100.0)."},
                    "transaction": {
                        "type": "object",
                        "description": "For add_transaction: {tx_date?, tx_type (DEPOSIT/WITHDRAW/BUY/SELL/DIVIDEND), holding_id? (links & updates holding balance), cash_holding_id? (optional paired cash holding for BUY/SELL), sleeve?, symbol?, quantity?, amount_idr?, fee_idr?, notes?}.",
                    },
                    "transaction_id": {"type": "integer", "description": "For delete_transaction."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_stock_fundamentals",
            "description": "Analyze any IDX (.JK) or US/global stock ticker's multi-year earnings & cash-flow trend, earnings quality (Warren Buffett lens: ROE, ROIC, margins, owner-earnings FCF/Net Income conversion, balance-sheet safety, buybacks/dilution), and valuation & cycle positioning (Howard Marks lens: P/E, Fwd P/E, P/B, EV/EBITDA, Earnings/FCF Yield, 52W cycle range, margin of safety).",
            "parameters": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Stock ticker symbol, e.g. 'BBCA.JK', 'ULTJ', 'JRPT.JK', 'AAPL', 'MSFT', 'BRK-B'.",
                    },
                    "market": {
                        "type": "string",
                        "enum": ["auto", "IDX", "US"],
                        "description": "Optional market hint ('IDX' appends .JK automatically, 'US' queries US ticker directly, default 'auto').",
                    },
                },
                "required": ["ticker"],
            },
        },
    },
]


BRAVE_SEARCH_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "brave_web_search",
        "description": "ONLY use this tool when the user's question is about general knowledge, current events/news, or external facts that CANNOT be answered by any of the 11 provided portfolio, market, stock-fundamentals, risk, forecast, backtest, stress-test, correlation, rebalance, or ledger tools. NEVER call this tool for portfolio holdings, tracked daily prices, stock fundamentals/valuation, FX, gold, risk metrics, forecasts, backtests, crisis stress tests, correlations, or rebalancing.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Concise web search query."},
                "count": {"type": "integer", "description": "Number of results to return (1-10, default 5)."},
            },
            "required": ["query"],
        },
    },
}


def get_active_tool_schemas(has_brave_key: bool = False) -> list[dict[str, Any]]:
    """Return the 10 core deterministic tools, plus brave_web_search when a Brave API key is configured."""
    return [*TOOL_SCHEMAS, BRAVE_SEARCH_TOOL_SCHEMA] if has_brave_key else list(TOOL_SCHEMAS)


class AgentToolExecutor:
    """Executes deterministic quant and portfolio tools on behalf of the Copilot LLM."""

    def __init__(self, db: PortfolioDB, state: Any, cache_dir: Path) -> None:
        self.db = db
        self.state = state
        self.cache_dir = Path(cache_dir)

    def _resolve_weights(
        self,
        raw_w: dict[str, Any] | None,
        snap: dict[str, Any] | None = None,
        weight_source: str | None = None,
    ) -> tuple[dict[str, float], str]:
        """Resolve (weights_dict, basis).

        Supports weight_source='current' (actual live holdings, default) or 'target' (saved target_weights),
        plus explicit custom `weights` dict.
        """
        if raw_w:
            cleaned = {k: max(0.0, float(v)) for k, v in raw_w.items() if k in SLEEVE_NAMES and float(v) > 0}
            if cleaned:
                s = sum(cleaned.values())
                return {k: v / s for k, v in cleaned.items()}, "custom"
        src = str(weight_source or "current").strip().lower()
        if src == "target":
            tw = self.db.get_settings()["target_weights"]
            cleaned_tw = {k: max(0.0, float(v)) for k, v in tw.items() if k in SLEEVE_NAMES and float(v) > 0}
            s = sum(cleaned_tw.values()) or 1.0
            return {k: v / s for k, v in cleaned_tw.items()}, "target"
        if snap is not None and float(snap.get("total_market_idr") or 0.0) > 0:
            live = {
                s["sleeve"]: float(s["current_pct"]) / 100.0
                for s in (snap.get("sleeves") or [])
                if float(s.get("current_pct") or 0.0) > 0
            }
            if live:
                s = sum(live.values())
                return {k: v / s for k, v in live.items()}, "holdings"
        tw = self.db.get_settings()["target_weights"]
        cleaned_tw = {k: max(0.0, float(v)) for k, v in tw.items() if k in SLEEVE_NAMES and float(v) > 0}
        s = sum(cleaned_tw.values()) or 1.0
        return {k: v / s for k, v in cleaned_tw.items()}, "target"

    def _check_target_gaps(
        self,
        w: dict[str, float],
        w_basis: str,
        snap: dict[str, Any],
        args: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Identify target-weight sleeves with zero current holdings that lack explicit gap-fill assets."""
        if w_basis != "target":
            return []
        held_pct = {s["sleeve"]: float(s.get("current_pct") or 0.0) for s in (snap.get("sleeves") or [])}
        gap_map = args.get("gap_assets") if isinstance(args.get("gap_assets"), dict) else {}
        examples = {
            "fx_reserve": "Which FX currency split should fill FX Reserve (e.g. 50% SGD / 50% USD, or 100% USD)?",
            "rdpu": "Which RDPU fund code should fill this sleeve (e.g. 2106, 1086, 1742, 3397)?",
            "corp_rdpt": "Which RDPT fund code should fill this sleeve (e.g. 2240, 2105)?",
            "gov_bonds": "Which government bond / SBN proxy should fill this sleeve (e.g. rdpt_sbn_rd13)?",
            "idx_equity": "Which IDX stock ticker(s) (or IHSG index 'jkse') should fill this sleeve?",
            "us_equity": "Which US / global ETF or stock ticker should fill this sleeve (e.g. VOO, SPY, QQQ, VT)?",
        }
        missing: list[dict[str, Any]] = []
        for sl, weight in w.items():
            if weight <= 0 or held_pct.get(sl, 0.0) > 0 or sl in ("cash_idr", "gold_bars"):
                continue
            if gap_map.get(sl):
                continue
            if sl == "us_equity" and str(args.get("us_ticker") or "").strip():
                continue
            if sl == "idx_equity" and (args.get("idx_tickers") or str(args.get("idx_mode") or "").strip().lower() in ("jkse", "jkse_div", "bank_consumer")):
                continue
            if sl == "fx_reserve" and args.get("fx_sgd_weight") is not None:
                continue
            missing.append({
                "sleeve": sl,
                "label": SLEEVE_LABELS.get(sl, sl),
                "target_pct": round(weight * 100.0, 1),
                "question": examples.get(sl, f"Which asset should fill {SLEEVE_LABELS.get(sl, sl)}?"),
            })
        return missing

    def _merge_gap_assets(
        self,
        sl_bk: dict[str, dict[str, float]],
        args: dict[str, Any],
    ) -> tuple[dict[str, dict[str, float]], list[str] | None, str | None, str | None, dict[str, float] | None]:
        """Merge user-specified gap_assets into sleeve breakdown + optional idx/us/fx overrides."""
        gap_map = args.get("gap_assets") if isinstance(args.get("gap_assets"), dict) else {}
        if not gap_map:
            return sl_bk, None, None, None, None
        merged = {k: dict(v) for k, v in sl_bk.items()}
        idx_override: list[str] | None = None
        idx_mode_override: str | None = None
        us_override: str | None = None
        fx_override: dict[str, float] | None = None
        avail = set(self.state.daily_idr.columns) | set(self.state.ret_idr.columns)

        for sl, val in gap_map.items():
            if sl == "fx_reserve":
                if isinstance(val, dict):
                    raw_fx = {}
                    for k, v in val.items():
                        ck = str(k).strip().lower()
                        if ck.endswith("idr") and len(ck) == 6:
                            ck = ck[:3]
                        try:
                            fv = max(0.0, float(v))
                        except (TypeError, ValueError):
                            fv = 0.0
                        if ck and fv > 0:
                            raw_fx[ck] = fv
                    if raw_fx:
                        tot = sum(raw_fx.values()) or 1.0
                        fx_override = {k: round(v / tot, 4) for k, v in raw_fx.items()}
                else:
                    fx_items = [str(x).strip().lower() for x in (val if isinstance(val, list) else [val]) if str(x).strip()]
                    norm_fx = [c[:3] if (c.endswith("idr") and len(c) == 6) else c for c in fx_items]
                    if norm_fx:
                        w_each = round(1.0 / len(norm_fx), 4)
                        fx_override = {c: w_each for c in norm_fx}
                continue
            items = [str(x).strip() for x in (val if isinstance(val, list) else [val]) if str(x).strip()]
            if not items:
                continue
            if sl == "idx_equity":
                first_l = items[0].lower()
                if len(items) == 1 and first_l in ("jkse", "^jkse", "ihsg", "idx_jkse", "jkse_div", "bank_consumer"):
                    idx_mode_override = first_l if first_l in ("jkse_div", "bank_consumer") else "jkse"
                else:
                    idx_override = items
                continue
            if sl == "us_equity":
                us_override = items[0].upper()
                continue
            resolved: list[str] = []
            for raw in items:
                for cand in (raw, raw.upper(), f"fund_{raw}", f"rdpu_{raw.lower()}", f"rdpt_corp_{raw.lower()}", f"rdpt_sbn_{raw.lower()}"):
                    if cand in avail:
                        resolved.append(cand)
                        break
            if resolved:
                w_each = round(1.0 / len(resolved), 4)
                merged[sl] = {c: w_each for c in resolved}
        return merged, idx_override, idx_mode_override, us_override, fx_override

    def _profile_defaults(self, args: dict[str, Any]) -> dict[str, Any]:
        prof = self.db.get_investor_profile()
        snap = compute_portfolio_snapshot(self.db, self.state.policy, self.state.daily_idr, watchlist=self.state.watchlist)
        live_fx = snap.get("fx_breakdown") or {}
        if args.get("fx_sgd_weight") is not None:
            sw = min(1.0, max(0.0, float(args["fx_sgd_weight"])))
            fx_weights = {k: v for k, v in (("sgd", sw), ("usd", 1.0 - sw)) if v > 0}
            fx_source = "what_if_override"
        elif live_fx:
            fx_weights = dict(live_fx)
            fx_source = "live_holdings"
        else:
            sw = 0.50
            fx_weights = {"sgd": 0.50, "usd": 0.50}
            fx_source = "default_50_50"
        sgd_share = float(fx_weights.get("sgd", 0.0))
        return {
            "fx_weights": fx_weights,
            "fx_source": fx_source,
            "fx_sgd_weight": sgd_share,
            "fx_sgd_rate_pct": float(args.get("fx_sgd_rate_pct", prof.get("fx_sgd_rate_pct", 0.25))),
            "fx_usd_rate_pct": float(args.get("fx_usd_rate_pct", prof.get("fx_usd_rate_pct", 2.50))),
            "idr_cash_rate_pct": float(args.get("idr_cash_rate_pct", prof.get("idr_cash_rate_pct", 3.00))),
            "deposit_tax_pct": float(args.get("deposit_tax_pct", prof.get("deposit_tax_pct", 20.0))),
            "monthly_top_up_idr": float(args.get("monthly_top_up", args.get("monthly_top_up_idr", prof.get("monthly_top_up_idr", 0.0)))),
        }

    def _resolve_equity_proxies(self, args: dict[str, Any], snap: dict[str, Any]) -> tuple[str, list[str] | None, str]:
        """Resolve (idx_mode, idx_tickers, us_ticker) dynamically from args, actual holdings, or broad watchlist/IHSG."""
        raw_mode = str(args.get("idx_mode") or "auto").strip().lower()
        explicit_idx = args.get("idx_tickers")
        idx_tickers: list[str] | None = None
        if isinstance(explicit_idx, list) and explicit_idx:
            idx_tickers = [str(t).strip() for t in explicit_idx if str(t).strip()]
            idx_mode = "custom"
        elif raw_mode in ("jkse", "jkse_div", "bank_consumer"):
            idx_mode = raw_mode
        else:
            # Prefer user's actual held IDX stock tickers (any sector — monthly OR daily cache)
            avail_idx_cols = set(self.state.ret_idr.columns) | set(self.state.daily_idr.columns)
            held_idx = []
            for h in snap.get("holdings") or []:
                if h.get("sleeve") != "idx_equity":
                    continue
                sym = str(h.get("symbol") or "").strip().upper()
                cand = sym if ("." in sym or sym.startswith("^")) else f"{sym}.JK"
                if cand in avail_idx_cols and cand not in held_idx:
                    held_idx.append(cand)
            if held_idx:
                idx_tickers = held_idx
                idx_mode = "holdings"
            else:
                # Fall back to all tracked IDX stocks in watchlist (excluding index), else broad IHSG (^JKSE)
                wl_idx = [
                    str(it.get("key") or it.get("symbol"))
                    for it in ((self.state.watchlist.get("categories") or {}).get("idx_stocks", {}).get("items") or [])
                    if it.get("key") != "idx_jkse" and it.get("symbol") != "^JKSE"
                ]
                wl_valid = [k for k in wl_idx if k in avail_idx_cols]
                idx_tickers = wl_valid if wl_valid else None
                idx_mode = "watchlist" if wl_valid else "jkse"

        explicit_us = str(args.get("us_ticker") or "").strip().upper()
        if explicit_us:
            us_ticker = explicit_us
        else:
            held_us = [
                str(h.get("symbol") or "").strip().upper()
                for h in (snap.get("holdings") or [])
                if h.get("sleeve") == "us_equity" and str(h.get("symbol") or "").strip()
            ]
            us_ticker = held_us[0] if held_us else "SPY"
        return idx_mode, idx_tickers, us_ticker

    def execute(self, name: str, args: dict[str, Any] | None) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
        """Run named tool. Returns (result_dict, charts_list, portfolio_updated_bool)."""
        args = args or {}
        self.state.ensure_fresh()
        charts: list[dict[str, Any]] = []
        portfolio_updated = False

        if name == "get_portfolio_state":
            snap = compute_portfolio_snapshot(self.db, self.state.policy, self.state.daily_idr, watchlist=self.state.watchlist)
            settings = self.db.get_settings()
            return {"snapshot": snap, "settings": settings}, charts, False

        if name == "get_market_snapshot":
            daily = self.state.daily_idr
            latest = daily.iloc[-1]
            dt_now = str(daily.index[-1].date())
            yr_start = daily.loc[f"{daily.index[-1].year}-01-01":]
            p_ytd0 = yr_start.iloc[0] if len(yr_start) else daily.iloc[0]
            p_1y = daily.iloc[max(0, len(daily) - 252)]

            if args.get("symbols"):
                req_syms = list(args["symbols"])
            else:
                req_syms = []
                for cat in (self.state.watchlist.get("categories") or {}).values():
                    for it in cat.get("items") or []:
                        k = it.get("key")
                        if k and k not in req_syms:
                            req_syms.append(k)
                for bench in ("rdpt_sbn_rd13", "idx_jkse"):
                    if bench in daily.columns and bench not in req_syms:
                        req_syms.append(bench)
            assets_info = {}
            for s in req_syms:
                if s in daily.columns and pd.notna(latest[s]):
                    v_now = float(latest[s])
                    v_ytd = float(p_ytd0[s]) if pd.notna(p_ytd0[s]) and float(p_ytd0[s]) > 0 else v_now
                    v_1y = float(p_1y[s]) if pd.notna(p_1y[s]) and float(p_1y[s]) > 0 else v_now
                    assets_info[s] = {
                        "latest_idr": round(v_now, 2),
                        "ytd_pct": round((v_now / v_ytd - 1.0) * 100.0, 2),
                        "change_1y_pct": round((v_now / v_1y - 1.0) * 100.0, 2),
                    }
            m_last = self.state.macro_m.iloc[-1]
            macro = {
                "as_of": str(self.state.macro_m.index[-1].date()),
                "bi_rate_pct": round(float(m_last.get("bi_rate", m_last.get("id_short_rate_proxy", 0.0))), 2),
                "id_inflation_yoy_pct": round(float(m_last.get("id_inflation_yoy", 0.0)), 2),
                "us_3m_tbill_pct": round(float(m_last.get("DTB3", 0.0)), 2),
                "us_10y_real_yield_pct": round(float(m_last.get("DFII10", 0.0)), 2),
                "antam_premium_over_spot_pct": round(float(m_last.get("antam_premium_pct", 0.0)), 2),
            }
            return {"as_of_date": dt_now, "assets": assets_info, "macro": macro}, charts, False

        if name == "run_wind_tunnel_forecast":
            snap = compute_portfolio_snapshot(self.db, self.state.policy, self.state.daily_idr, watchlist=self.state.watchlist)
            w, w_basis = self._resolve_weights(args.get("weights"), snap, args.get("weight_source"))
            missing = self._check_target_gaps(w, w_basis, snap, args)
            if missing:
                return {
                    "status": "needs_clarification",
                    "weights_basis": w_basis,
                    "missing_sleeve_assets": missing,
                    "message": "Target weights include sleeves you do not currently hold. Ask the user which specific asset/ticker/fund should fill each gap sleeve, then re-run with gap_assets (or us_ticker / idx_tickers / idx_mode / fx_sgd_weight).",
                }, charts, False
            pdef = self._profile_defaults(args)
            curr = "SGD" if str(args.get("currency", "IDR")).upper() == "SGD" else "IDR"
            sgdidr_rate = float(snap["sgdidr_rate"]) or 14250.0
            default_init = float(snap["total_market_idr"]) if float(snap["total_market_idr"]) > 0 else 550_000_000.0
            default_mo = pdef["monthly_top_up_idr"]
            if curr == "SGD":
                if "initial_lump_sum" not in args:
                    default_init = round(default_init / sgdidr_rate, 2)
                if "monthly_top_up" not in args:
                    default_mo = round(default_mo / sgdidr_rate, 2)
            init_amt = float(args.get("initial_lump_sum", default_init))
            mo_top = float(args.get("monthly_top_up", default_mo))
            horizons = [int(h) for h in (args.get("horizons") or [10]) if 1 <= int(h) <= 30]
            if not horizons:
                horizons = [10]
            n_paths = min(5000, max(500, int(args.get("n_paths", 3000))))
            need_us = w.get("us_equity", 0.0) > 0
            sl_bk_raw = extract_sleeve_asset_breakdown(snap["holdings"], set(self.state.daily_idr.columns))
            sl_bk, gap_idx, gap_idx_mode, gap_us, gap_fx = self._merge_gap_assets(sl_bk_raw, args)
            if gap_fx and args.get("fx_sgd_weight") is None:
                pdef["fx_weights"] = gap_fx
                pdef["fx_sgd_weight"] = float(gap_fx.get("sgd", 0.0))
                pdef["fx_source"] = "gap_assets"
            eff_args = {**args}
            if gap_idx and not eff_args.get("idx_tickers"):
                eff_args["idx_tickers"] = gap_idx
            if gap_idx_mode and not eff_args.get("idx_mode"):
                eff_args["idx_mode"] = gap_idx_mode
            if gap_us and not eff_args.get("us_ticker"):
                eff_args["us_ticker"] = gap_us
            idx_mode, idx_tickers, auto_us = self._resolve_equity_proxies(eff_args, snap)
            us_ticker = auto_us if need_us else None

            ret_df = build_custom_returns_frame(
                self.state.ret_idr,
                self.state.ret_sgd,
                currency=curr,
                fx_sgd_weight=pdef["fx_sgd_weight"],
                fx_sgd_rate_pct=pdef["fx_sgd_rate_pct"],
                fx_usd_rate_pct=pdef["fx_usd_rate_pct"],
                idr_cash_rate_pct=pdef["idr_cash_rate_pct"],
                deposit_tax_pct=pdef["deposit_tax_pct"],
                idx_mode=idx_mode,
                idx_tickers=idx_tickers,
                us_ticker=us_ticker,
                cache_dir=self.cache_dir,
                fx_weights=pdef["fx_weights"],
                daily_idr=self.state.daily_idr,
                sleeve_asset_weights=sl_bk or None,
            )
            active_cols = [c for c in w.keys() if c in ret_df.columns]
            ret_df = ret_df[active_cols]
            haircuts = DEFAULT_REALISTIC_HAIRCUTS if args.get("apply_realistic_haircuts") else None
            antam_spread = float(args.get("antam_exit_spread_pct", 0.0))
            inject_shock = bool(args.get("inject_shock", False))
            shock_yr = int(args.get("shock_year", max(1, max(horizons) - 2)))
            shock_drop = float(args.get("shock_drop_pct", -20.0))

            if len(horizons) > 1 and not inject_shock:
                res = run_multi_horizon_forecast(
                    returns_df=ret_df,
                    weights_map=w,
                    labels_map=SLEEVE_LABELS,
                    currency=curr,
                    initial_lump_sum=init_amt,
                    monthly_top_up=mo_top,
                    horizons=tuple(horizons),
                    n_paths=n_paths,
                    return_haircuts_annual_pct=haircuts,
                    antam_exit_spread_pct=antam_spread,
                )
            else:
                res = run_wind_tunnel(
                    returns_df=ret_df,
                    weights_map=w,
                    labels_map=SLEEVE_LABELS,
                    currency=curr,
                    initial_lump_sum=init_amt,
                    monthly_top_up=mo_top,
                    horizon_years=horizons[0],
                    n_paths=n_paths,
                    inject_shock=inject_shock,
                    shock_year=shock_yr,
                    shock_drop_pct=shock_drop,
                    return_haircuts_annual_pct=haircuts,
                    antam_exit_spread_pct=antam_spread,
                )

            if res.get("fan_chart"):
                charts.append(
                    {
                        "type": "fan",
                        "title": f"Wind Tunnel Fan Chart ({res.get('longest_horizon') or str(horizons[0]) + 'Y'}, {'Realistic Haircut' if haircuts else 'Raw'})",
                        "currency": curr,
                        "data": res["fan_chart"],
                    }
                )
            if res.get("histogram"):
                charts.append(
                    {
                        "type": "histogram",
                        "title": f"Terminal Wealth Distribution ({res.get('longest_horizon') or str(horizons[0]) + 'Y'})",
                        "currency": curr,
                        "n_paths": n_paths,
                        "data": res["histogram"],
                    }
                )
            # Strip large raw bin arrays from LLM text context to keep token usage lean
            llm_res = {k: v for k, v in res.items() if k not in ("histogram", "fan_chart")}
            llm_res["assumptions_used"] = {
                "weights_basis": w_basis,
                "weights_pct": {k: round(v * 100.0, 1) for k, v in w.items()},
                "initial_lump_sum": init_amt,
                "monthly_top_up": mo_top,
                "idx_mode_used": idx_mode,
                "idx_tickers_used": idx_tickers,
                "us_ticker_used": us_ticker,
                "fx_weights_used": pdef["fx_weights"],
                "fx_source": pdef["fx_source"],
                "fx_sgd_rate_pct": pdef["fx_sgd_rate_pct"],
                "fx_usd_rate_pct": pdef["fx_usd_rate_pct"],
                "deposit_tax_pct": pdef["deposit_tax_pct"],
                "realistic_haircuts_applied": bool(haircuts),
            }
            return llm_res, charts, False

        if name == "run_historical_backtest":
            snap_bt = compute_portfolio_snapshot(self.db, self.state.policy, self.state.daily_idr, watchlist=self.state.watchlist)
            w, w_basis = self._resolve_weights(args.get("weights"), snap_bt, args.get("weight_source"))
            missing_bt = self._check_target_gaps(w, w_basis, snap_bt, args)
            if missing_bt:
                return {
                    "status": "needs_clarification",
                    "weights_basis": w_basis,
                    "missing_sleeve_assets": missing_bt,
                    "message": "Target weights include sleeves you do not currently hold. Ask the user which specific asset/ticker/fund should fill each gap sleeve, then re-run with gap_assets (or us_ticker / idx_tickers / idx_mode / fx_sgd_weight).",
                }, charts, False
            pdef = self._profile_defaults(args)
            sl_bk_raw = extract_sleeve_asset_breakdown(snap_bt["holdings"], set(self.state.daily_idr.columns))
            sl_bk_bt, gap_idx_bt, gap_idx_mode_bt, gap_us_bt, gap_fx_bt = self._merge_gap_assets(sl_bk_raw, args)
            if gap_fx_bt and args.get("fx_sgd_weight") is None:
                pdef["fx_weights"] = gap_fx_bt
                pdef["fx_sgd_weight"] = float(gap_fx_bt.get("sgd", 0.0))
                pdef["fx_source"] = "gap_assets"
            eff_args_bt = {**args}
            if gap_idx_bt and not eff_args_bt.get("idx_tickers"):
                eff_args_bt["idx_tickers"] = gap_idx_bt
            if gap_idx_mode_bt and not eff_args_bt.get("idx_mode"):
                eff_args_bt["idx_mode"] = gap_idx_mode_bt
            if gap_us_bt and not eff_args_bt.get("us_ticker"):
                eff_args_bt["us_ticker"] = gap_us_bt
            default_start_idr = float(snap_bt["total_market_idr"]) if float(snap_bt["total_market_idr"]) > 0 else 550_000_000.0
            need_us = w.get("us_equity", 0.0) > 0
            idx_mode, idx_tickers, auto_us = self._resolve_equity_proxies(eff_args_bt, snap_bt)
            us_ticker = auto_us if need_us else None
            df_id = build_custom_returns_frame(
                self.state.ret_idr, self.state.ret_sgd, "IDR",
                fx_sgd_weight=pdef["fx_sgd_weight"], fx_sgd_rate_pct=pdef["fx_sgd_rate_pct"],
                fx_usd_rate_pct=pdef["fx_usd_rate_pct"], idr_cash_rate_pct=pdef["idr_cash_rate_pct"],
                deposit_tax_pct=pdef["deposit_tax_pct"],
                idx_mode=idx_mode, idx_tickers=idx_tickers, us_ticker=us_ticker, cache_dir=self.cache_dir,
                fx_weights=pdef["fx_weights"], daily_idr=self.state.daily_idr, sleeve_asset_weights=sl_bk_bt or None,
            )
            df_sg = build_custom_returns_frame(
                self.state.ret_idr, self.state.ret_sgd, "SGD",
                fx_sgd_weight=pdef["fx_sgd_weight"], fx_sgd_rate_pct=pdef["fx_sgd_rate_pct"],
                fx_usd_rate_pct=pdef["fx_usd_rate_pct"], idr_cash_rate_pct=pdef["idr_cash_rate_pct"],
                deposit_tax_pct=pdef["deposit_tax_pct"],
                idx_mode=idx_mode, idx_tickers=idx_tickers, us_ticker=us_ticker, cache_dir=self.cache_dir,
                fx_weights=pdef["fx_weights"], daily_idr=self.state.daily_idr, sleeve_asset_weights=sl_bk_bt or None,
            )
            res = run_historical_backtest(
                df_id, df_sg, w,
                start_amount_idr=float(args.get("start_amount_idr", default_start_idr)),
                monthly_top_up_idr=float(args.get("monthly_top_up_idr", pdef["monthly_top_up_idr"])),
            )
            res["weights_basis"] = w_basis
            if res.get("chart"):
                charts.append({"type": "backtest", "title": "Historical Growth & Drawdown (2010–2026, IDR)", "currency": "IDR", "data": res["chart"]})
            llm_res = {k: v for k, v in res.items() if k != "chart"}
            return llm_res, charts, False

        if name == "run_severe_crisis_stress":
            snap_sc = compute_portfolio_snapshot(self.db, self.state.policy, self.state.daily_idr, watchlist=self.state.watchlist)
            w, w_basis = self._resolve_weights(args.get("weights"), snap_sc, args.get("weight_source"))
            pdef = self._profile_defaults(args)
            if self.state.crisis_df is None or self.state.crisis_df.empty:
                return {"error": "crisis_1997_2009.csv is not available in cache."}, charts, False
            res = run_severe_crisis_stress(
                self.state.crisis_df,
                w,
                fx_sgd_weight=pdef["fx_sgd_weight"],
                rdpt_shock_2008=float(args.get("rdpt_shock_2008", -0.12)),
                rdpt_shock_1998=float(args.get("rdpt_shock_1998", -0.50)),
            )
            res["assumptions"]["weights_basis"] = w_basis
            return res, charts, False

        if name == "analyze_correlations_and_tail_risk":
            pdef = self._profile_defaults(args)
            snap_cr = compute_portfolio_snapshot(self.db, self.state.policy, self.state.daily_idr, watchlist=self.state.watchlist)
            sl_bk_cr = extract_sleeve_asset_breakdown(snap_cr["holdings"], set(self.state.daily_idr.columns))
            inc_us = bool(args.get("include_us_equity", True))
            idx_mode, idx_tickers, auto_us = self._resolve_equity_proxies(args, snap_cr)
            df_id = build_custom_returns_frame(
                self.state.ret_idr, self.state.ret_sgd, "IDR",
                fx_sgd_weight=pdef["fx_sgd_weight"], fx_sgd_rate_pct=pdef["fx_sgd_rate_pct"],
                fx_usd_rate_pct=pdef["fx_usd_rate_pct"], idr_cash_rate_pct=pdef["idr_cash_rate_pct"],
                deposit_tax_pct=pdef["deposit_tax_pct"],
                idx_mode=idx_mode, idx_tickers=idx_tickers, us_ticker=auto_us if inc_us else None, cache_dir=self.cache_dir,
                fx_weights=pdef["fx_weights"], daily_idr=self.state.daily_idr, sleeve_asset_weights=sl_bk_cr or None,
            )
            df_sg = build_custom_returns_frame(
                self.state.ret_idr, self.state.ret_sgd, "SGD",
                fx_sgd_weight=pdef["fx_sgd_weight"], fx_sgd_rate_pct=pdef["fx_sgd_rate_pct"],
                fx_usd_rate_pct=pdef["fx_usd_rate_pct"], idr_cash_rate_pct=pdef["idr_cash_rate_pct"],
                deposit_tax_pct=pdef["deposit_tax_pct"],
                idx_mode=idx_mode, idx_tickers=idx_tickers, us_ticker=auto_us if inc_us else None, cache_dir=self.cache_dir,
                fx_weights=pdef["fx_weights"], daily_idr=self.state.daily_idr, sleeve_asset_weights=sl_bk_cr or None,
            )
            res = analyze_correlations_and_crash_behavior(df_id, df_sg, labels_map=SLEEVE_LABELS)
            charts.append({"type": "correlation", "title": "Monthly Correlation Matrix (IDR, 2010–2026)", "data": res})
            return res, charts, False

        if name == "compute_rebalance_plan":
            snap = compute_portfolio_snapshot(self.db, self.state.policy, self.state.daily_idr, watchlist=self.state.watchlist)
            prof = self.db.get_investor_profile()
            plan = compute_rebalance_plan(
                snap,
                monthly_top_up_idr=float(args.get("monthly_top_up_idr", prof.get("monthly_top_up_idr", 0.0))),
                drift_band_pct=float(args.get("drift_band_pct", 5.0)),
            )
            return plan, charts, False

        if name == "get_daily_risk_metrics":
            asset_key = str(args.get("asset_key") or "").strip()
            snap_rk = compute_portfolio_snapshot(self.db, self.state.policy, self.state.daily_idr, watchlist=self.state.watchlist)
            fx_rates = snap_rk.get("fx_rates") or {"IDR": 1.0}
            req_curr = str(args.get("currency") or "IDR").strip().upper()
            if asset_key:
                # Never divide FX pair quotes (e.g. sgdidr) into a flat 1.0 series
                is_fx_pair = asset_key.lower().endswith("idr") and not asset_key.startswith("gold_") and asset_key not in ("fx_cash_blend_idr", "fx_yield_blend_idr")
                if is_fx_pair or req_curr == "IDR":
                    df, eff_curr = self.state.daily_idr, "IDR"
                elif req_curr == "SGD":
                    df, eff_curr = self.state.daily_sgd, "SGD"
                else:
                    df, eff_curr, _ = convert_daily_frame_to_currency(self.state.daily_idr, req_curr, fx_rates)
                if asset_key not in df.columns:
                    return {"error": f"Asset '{asset_key}' not found in daily price cache."}, charts, False
                s = df[asset_key].dropna()
                range_u = str(args.get("range", "1Y")).upper()
                offsets = {
                    "1M": pd.DateOffset(months=1),
                    "3M": pd.DateOffset(months=3),
                    "6M": pd.DateOffset(months=6),
                    "1Y": pd.DateOffset(years=1),
                    "3Y": pd.DateOffset(years=3),
                    "5Y": pd.DateOffset(years=5),
                }
                if range_u in offsets and not s.empty:
                    s = s.loc[s.index[-1] - offsets[range_u] :]
                return {
                    "asset_key": asset_key,
                    "currency": eff_curr,
                    "range": range_u,
                    "risk": compute_series_risk_metrics(s),
                }, charts, False

            if float(snap_rk["total_market_idr"]) > 0:
                weights = {s["sleeve"]: float(s["current_pct"]) / 100.0 for s in snap_rk["sleeves"]}
                basis = "holdings"
            else:
                raw_tw = self.db.get_settings()["target_weights"]
                weights = {k: float(raw_tw.get(k, 0.0)) for k in SLEEVE_NAMES}
                basis = "target"
            prof = self.db.get_investor_profile()
            sl_bk_rk = extract_sleeve_asset_breakdown(snap_rk["holdings"], set(self.state.daily_idr.columns))
            alt_df = self.state.daily_sgd
            alt_fx_ser = None
            eff_curr = req_curr if req_curr in fx_rates else "IDR"
            if eff_curr not in ("IDR", "SGD"):
                alt_df, _, alt_fx_ser = convert_daily_frame_to_currency(self.state.daily_idr, eff_curr, fx_rates)
            res = compute_portfolio_risk_metrics(
                self.state.daily_idr,
                alt_df,
                weights,
                labels_map=SLEEVE_LABELS,
                basis=basis,
                idr_cash_rate_pct=float(prof.get("idr_cash_rate_pct", 3.0)),
                deposit_tax_pct=float(prof.get("deposit_tax_pct", 20.0)),
                fx_breakdown=(snap_rk.get("fx_breakdown") or None),
                alt_fx_series=alt_fx_ser,
                sleeve_breakdown=sl_bk_rk or None,
            )
            res["currency"] = eff_curr
            return res, charts, False

        if name == "manage_nav_and_transactions":
            action = str(args.get("action") or "").strip()
            if action == "get_nav":
                snap = compute_portfolio_snapshot(self.db, self.state.policy, self.state.daily_idr, watchlist=self.state.watchlist)
                nav_state = self.db.get_nav_state()
                if nav_state.get("locked"):
                    self.db.record_nav_snapshot(snap["as_of_date"], float(snap["total_market_idr"]), float(snap["sgdidr_rate"]))
                snaps = self.db.list_nav_snapshots()
                return {
                    "nav_state": nav_state,
                    "stats": compute_nav_stats(nav_state, snaps),
                    "recent_snapshots": snaps[-30:],
                }, charts, False
            if action == "lock_nav":
                snap = compute_portfolio_snapshot(self.db, self.state.policy, self.state.daily_idr, watchlist=self.state.watchlist)
                dt = str(args.get("base_date") or snap["as_of_date"]).strip()
                base_nav = float(args.get("base_nav") or 100.0)
                st = self.db.lock_initial_nav(dt, float(snap["total_market_idr"]), float(snap["sgdidr_rate"]), base_nav=base_nav)
                snaps = self.db.list_nav_snapshots()
                return {"status": "locked", "nav_state": st, "stats": compute_nav_stats(st, snaps)}, charts, True
            if action == "list_transactions":
                return {"transactions": self.db.list_transactions(limit=50), "summary": self.db.get_transaction_summary()}, charts, False
            if action == "add_transaction":
                tx_payload = args.get("transaction")
                if not isinstance(tx_payload, dict):
                    return {"error": "Missing or invalid 'transaction' object."}, charts, False
                try:
                    tx = apply_transaction_to_portfolio(
                        self.db,
                        tx_payload,
                        self.state.policy,
                        self.state.daily_idr,
                        watchlist=self.state.watchlist,
                    )
                except ValueError as exc:
                    return {"error": str(exc)}, charts, False
                return {"status": "saved", "transaction": tx, "summary": self.db.get_transaction_summary()}, charts, True
            if action == "delete_transaction":
                tid = args.get("transaction_id")
                if tid is None:
                    return {"error": "Missing 'transaction_id'."}, charts, False
                tx = revert_transaction_from_portfolio(
                    self.db,
                    int(tid),
                    self.state.policy,
                    self.state.daily_idr,
                    watchlist=self.state.watchlist,
                )
                if not tx:
                    return {"status": "not_found", "transaction_id": int(tid)}, charts, False
                return {"status": "deleted", "transaction_id": int(tid), "summary": self.db.get_transaction_summary()}, charts, True
            return {"error": f"Unknown manage_nav_and_transactions action: {action}"}, charts, False

        if name == "update_portfolio":
            action = str(args.get("action", ""))
            if action in ("add_holding", "update_holding"):
                holding_payload = args.get("holding")
                if not isinstance(holding_payload, dict):
                    return {"error": "Missing or invalid 'holding' object."}, charts, False
                unit = str(holding_payload.get("unit_type", "idr")).strip().lower()
                fx_warning: str | None = None
                if unit in EXTRA_FX_UNITS and f"{unit}idr" not in self.state.daily_idr.columns:
                    try:
                        add_watchlist_symbol(unit.upper(), "forex", f"{unit.upper()} / IDR")
                        self.state.reload()
                    except Exception as exc:
                        fx_warning = f"Auto-fetch for {unit.upper()}/IDR failed ({exc}); holding saved using avg_cost_idr fallback."
                h = self.db.upsert_holding(holding_payload)
                portfolio_updated = True
                out_p: dict[str, Any] = {"status": "saved", "action": action, "holding": h}
                if fx_warning:
                    out_p["warning"] = fx_warning
                return out_p, charts, portfolio_updated
            if action == "delete_holding":
                hid = args.get("holding_id")
                if hid is None:
                    return {"error": "Missing 'holding_id'."}, charts, False
                ok = self.db.delete_holding(int(hid))
                portfolio_updated = ok
                return {"status": "deleted" if ok else "not_found", "holding_id": int(hid)}, charts, portfolio_updated
            if action == "set_target_weights":
                tw_raw = args.get("target_weights") or {}
                clean = {s: max(0.0, float(tw_raw.get(s, 0.0))) for s in SLEEVE_NAMES}
                tot = sum(clean.values())
                if tot <= 0:
                    return {"error": "Target weights must sum to a positive number."}, charts, False
                norm = {s: round(v / tot, 4) for s, v in clean.items()}
                settings = self.db.update_settings({"target_weights": norm, "strategy": "custom"})
                portfolio_updated = True
                return {"status": "saved", "target_weights": settings["target_weights"]}, charts, portfolio_updated
            if action == "update_investor_profile":
                prof = self.db.update_investor_profile(args.get("profile_patch") or {})
                portfolio_updated = True
                return {"status": "saved", "investor_profile": prof}, charts, portfolio_updated
            return {"error": f"Unknown update_portfolio action: {action}"}, charts, False

        if name == "analyze_stock_fundamentals":
            ticker = str(args.get("ticker") or "").strip()
            market = str(args.get("market") or "auto").strip()
            res = analyze_stock_fundamentals(ticker, market=market)
            return res, charts, False

        if name == "brave_web_search":
            query = str(args.get("query") or "").strip()
            if not query:
                return {"error": "Missing required 'query' parameter."}, charts, False
            brave_key = str((self.db.get_llm_settings() or {}).get("brave_api_key") or "").strip()
            if not brave_key:
                return {
                    "error": "Brave Search API key is not configured. Open Copilot Settings (gear icon) and add your Brave Search API key."
                }, charts, False
            count = min(10, max(1, int(args.get("count") or 5)))
            try:
                resp = httpx.get(
                    "https://api.search.brave.com/res/v1/web/search",
                    headers={"Accept": "application/json", "X-Subscription-Token": brave_key},
                    params={"q": query, "count": count},
                    timeout=15.0,
                )
                if resp.status_code >= 400:
                    return {"error": f"Brave Search HTTP {resp.status_code}: {resp.text[:240]}"}, charts, False
                data = resp.json()
                raw_items = (data.get("web") or {}).get("results") or []
                results = [
                    {
                        "title": str(it.get("title") or ""),
                        "url": str(it.get("url") or ""),
                        "description": str(it.get("description") or ""),
                        "age": str(it.get("age") or ""),
                    }
                    for it in raw_items[:count]
                ]
                return {"query": query, "count": len(results), "results": results}, charts, False
            except Exception as exc:
                return {"error": f"Brave Search failed: {exc}"}, charts, False

        return {"error": f"Unknown tool: {name}"}, charts, False
