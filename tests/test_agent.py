"""Unit & mocked-LLM E2E tests for the Portfolio Copilot Agent (OpenRouter + Gemini tool-calling)."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from app.deps import CACHE_DIR, MarketState
from app.main import create_app
from src.agent.llm import run_agent_turn
from src.agent.tools import AgentToolExecutor, get_active_tool_schemas
from src.portfolio.core import PortfolioDB


class TestCopilotAgent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = MarketState()

    def test_01_all_deterministic_tools_and_direct_write(self):
        with tempfile.TemporaryDirectory() as td:
            db = PortfolioDB(Path(td) / "agent_tools.db")
            ex = AgentToolExecutor(db=db, state=self.state, cache_dir=CACHE_DIR)

            # Direct write: add holding + update target + update profile
            r_add, _, upd = ex.execute("update_portfolio", {
                "action": "add_holding",
                "holding": {"sleeve": "us_equity", "symbol": "VOO", "name": "Vanguard S&P 500", "platform": "Pluang", "quantity": 5.5, "unit_type": "share", "avg_cost_idr": 10_000_000},
            })
            self.assertTrue(upd)
            self.assertEqual(r_add["status"], "saved")
            self.assertEqual(len(db.list_holdings()), 1)

            r_prof, _, upd_p = ex.execute("update_portfolio", {
                "action": "update_investor_profile",
                "profile_patch": {"fx_sgd_rate_pct": 0.25, "fx_usd_rate_pct": 2.50},
            })
            self.assertTrue(upd_p)
            self.assertAlmostEqual(r_prof["investor_profile"]["fx_usd_rate_pct"], 2.50)

            # Quant tools
            r_st, _, _ = ex.execute("get_portfolio_state", {})
            self.assertEqual(len(r_st["snapshot"]["holdings"]), 1)

            r_mk, _, _ = ex.execute("get_market_snapshot", {})
            self.assertIn("macro", r_mk)

            r_wt, ch_wt, _ = ex.execute("run_wind_tunnel_forecast", {
                "horizons": [1, 5], "initial_lump_sum": 550_000_000, "monthly_top_up": 0,
                "apply_realistic_haircuts": True, "n_paths": 500,
            })
            self.assertIn("5Y", r_wt["horizons"])
            self.assertGreaterEqual(len(ch_wt), 2)

            r_bt, ch_bt, _ = ex.execute("run_historical_backtest", {})
            self.assertIn("idr", r_bt)
            self.assertEqual(r_bt["weights_basis"], "holdings")
            self.assertEqual(r_bt["idr"]["total_cash_contributed"], r_st["snapshot"]["total_market_idr"])
            self.assertEqual(r_bt["weights_used"], {"us_equity": 100.0})
            self.assertEqual(len(ch_bt), 1)

            # Target weights with unheld gap sleeves must ask user which assets fill each gap
            r_bt_gap, _, _ = ex.execute("run_historical_backtest", {"weight_source": "target"})
            self.assertEqual(r_bt_gap["status"], "needs_clarification")
            gap_sleeves = {m["sleeve"] for m in r_bt_gap["missing_sleeve_assets"]}
            self.assertIn("rdpu", gap_sleeves)
            self.assertIn("corp_rdpt", gap_sleeves)
            self.assertIn("idx_equity", gap_sleeves)

            # Providing gap_assets fulfills the target-weight backtest & forecast cleanly
            r_bt_tgt, _, _ = ex.execute("run_historical_backtest", {
                "weight_source": "target",
                "gap_assets": {
                    "fx_reserve": "USD",
                    "rdpu": "1742",
                    "corp_rdpt": "2105",
                    "idx_equity": "jkse_div",
                },
            })
            self.assertEqual(r_bt_tgt["weights_basis"], "target")
            self.assertIn("idr", r_bt_tgt)

            r_wt_tgt, _, _ = ex.execute("run_wind_tunnel_forecast", {
                "weight_source": "target",
                "horizons": [1],
                "n_paths": 500,
                "gap_assets": {
                    "fx_reserve": "USD",
                    "rdpu": "1742",
                    "corp_rdpt": "2105",
                    "idx_equity": "jkse_div",
                },
            })
            self.assertEqual(r_wt_tgt["assumptions_used"]["fx_weights_used"], {"usd": 1.0})
            self.assertEqual(r_wt_tgt["assumptions_used"]["fx_source"], "gap_assets")
            self.assertEqual(r_wt_tgt["assumptions_used"]["idx_mode_used"], "jkse_div")

            # Daily-only IDX stocks (present in daily_idr but not monthly ret_idr) must be picked up
            daily_only_idx = [
                c for c in self.state.daily_idr.columns
                if c.endswith(".JK") and c not in self.state.ret_idr.columns
            ]
            if daily_only_idx:
                tk = daily_only_idx[0]
                ex.execute("update_portfolio", {
                    "action": "add_holding",
                    "holding": {"sleeve": "idx_equity", "symbol": tk, "name": tk, "quantity": 100, "unit_type": "share", "avg_cost_idr": 1000},
                })
                r_wt_d, _, _ = ex.execute("run_wind_tunnel_forecast", {"horizons": [1], "n_paths": 500})
                self.assertEqual(r_wt_d["assumptions_used"]["idx_mode_used"], "holdings")
                self.assertIn(tk, r_wt_d["assumptions_used"]["idx_tickers_used"] or [])

            r_cr, _, _ = ex.execute("run_severe_crisis_stress", {})
            self.assertIn("afc_1998_buy_and_hold", r_cr)
            self.assertIn("gfc_2008_crash_only", r_cr)
            self.assertEqual(r_cr["assumptions"]["weights_basis"], "holdings")
            self.assertEqual(r_cr["weights_used"]["us_equity"], 100.0)

            r_co, ch_co, _ = ex.execute("analyze_correlations_and_tail_risk", {})
            self.assertIn("corr_idr", r_co)
            self.assertEqual(len(ch_co), 1)

            r_rb, _, _ = ex.execute("compute_rebalance_plan", {})
            self.assertIn("actions", r_rb)

            # New daily risk tool (both portfolio attribution & per-asset RD13)
            r_rk_p, _, _ = ex.execute("get_daily_risk_metrics", {})
            self.assertIn("risk_attribution", r_rk_p)
            r_rk_a, _, _ = ex.execute("get_daily_risk_metrics", {"asset_key": "rdpt_sbn_rd13", "range": "1Y"})
            self.assertEqual(r_rk_a["asset_key"], "rdpt_sbn_rd13")
            self.assertIn("garch", r_rk_a["risk"])

            # New NAV & Transactions tool (lock -> deposit -> exact revert on delete)
            r_lk, _, upd_lk = ex.execute("manage_nav_and_transactions", {"action": "lock_nav", "base_nav": 100.0})
            self.assertTrue(upd_lk)
            u0 = r_lk["nav_state"]["total_units"]
            r_tx, _, upd_tx = ex.execute("manage_nav_and_transactions", {
                "action": "add_transaction",
                "transaction": {"tx_type": "DEPOSIT", "sleeve": "cash_idr", "amount_idr": 10_000_000},
            })
            self.assertTrue(upd_tx)
            r_nav1, _, _ = ex.execute("manage_nav_and_transactions", {"action": "get_nav"})
            self.assertGreater(r_nav1["nav_state"]["total_units"], u0)
            r_del, _, upd_dl = ex.execute("manage_nav_and_transactions", {
                "action": "delete_transaction",
                "transaction_id": r_tx["transaction"]["id"],
            })
            self.assertTrue(upd_dl)
            self.assertEqual(r_del["status"], "deleted")
            r_nav2, _, _ = ex.execute("manage_nav_and_transactions", {"action": "get_nav"})
            self.assertAlmostEqual(r_nav2["nav_state"]["total_units"], u0, places=2)

            # get_market_snapshot includes ALL tracked watchlist items plus rdpt_sbn_rd13 benchmark
            self.assertIn("rdpt_sbn_rd13", r_mk["assets"])
            self.assertIn("fund_1742", r_mk["assets"])
            self.assertIn("fund_2105", r_mk["assets"])

            # update_portfolio auto-fetches extra FX via add_watchlist_symbol
            fx_calls = []
            with patch("src.agent.tools.add_watchlist_symbol", side_effect=lambda s, c, n: fx_calls.append((s, c, n))), \
                 patch.object(self.state, "reload", return_value=None):
                r_eur, _, upd_eur = ex.execute("update_portfolio", {
                    "action": "add_holding",
                    "holding": {"sleeve": "fx_reserve", "symbol": "EUR", "name": "EUR Cash", "quantity": 500, "unit_type": "eur"},
                })
            self.assertTrue(upd_eur)
            self.assertEqual(fx_calls, [("EUR", "forex", "EUR / IDR")])

            # Verify SGD forecast converts monthly_top_up_idr from Investor Profile
            ex.execute("update_portfolio", {
                "action": "update_investor_profile",
                "profile_patch": {"monthly_top_up_idr": 14_000_000.0},
            })
            r_wt_sgd, _, _ = ex.execute("run_wind_tunnel_forecast", {
                "currency": "SGD", "horizons": [1], "n_paths": 500,
            })
            self.assertLess(r_wt_sgd["assumptions_used"]["monthly_top_up"], 5000.0)

            # Verify Brave Search tool gating & mocked execution (11 core tools -> 12 with Brave)
            self.assertEqual(len(get_active_tool_schemas(False)), 11)
            self.assertEqual(len(get_active_tool_schemas(True)), 12)
            # Verify analyze_stock_fundamentals tool routing & Buffett/Marks output structure
            fake_fund = {
                "ticker": "BBCA.JK", "market": "IDX", "currency": "IDR",
                "profile": {"name": "Bank Central Asia", "current_price": 9800},
                "earnings_trend": {"years_analyzed": 4, "profitable_years": "4/4"},
                "buffett_quality_metrics": {"roe_ttm_pct": 21.5, "signals": {"moat_profitability": "Strong (ROE >= 15%)"}},
                "marks_valuation_and_cycle": {"trailing_pe": 22.0, "signals": {"valuation_margin_of_safety": "Reasonable"}},
            }
            with patch("src.agent.tools.analyze_stock_fundamentals", return_value=fake_fund) as mock_f:
                r_fund, _, _ = ex.execute("analyze_stock_fundamentals", {"ticker": "BBCA", "market": "IDX"})
            mock_f.assert_called_once_with("BBCA", market="IDX")
            self.assertEqual(r_fund["ticker"], "BBCA.JK")
            self.assertIn("buffett_quality_metrics", r_fund)
            self.assertIn("marks_valuation_and_cycle", r_fund)
            r_bs_nokey, _, _ = ex.execute("brave_web_search", {"query": "BI rate Indonesia"})
            self.assertIn("not configured", r_bs_nokey["error"])
            db.update_llm_settings({"brave_api_key": "BSA-test-brave-123456"})
            mock_resp = httpx.Response(200, json={"web": {"results": [{"title": "BI Rate News", "url": "https://example.com/bi", "description": "Hold", "age": "1d"}]}})
            with patch("src.agent.tools.httpx.get", return_value=mock_resp):
                r_bs, _, _ = ex.execute("brave_web_search", {"query": "BI rate Indonesia", "count": 3})
            self.assertEqual(r_bs["count"], 1)
            self.assertEqual(r_bs["results"][0]["title"], "BI Rate News")

            # Verify get_chat_messages(from_latest=True) returns newest messages
            s_hist = db.create_chat_session("History Test")
            for idx in range(30):
                db.append_chat_message(s_hist["id"], "user", f"msg-{idx}")
            recent = db.get_chat_messages(s_hist["id"], limit=5, from_latest=True)
            self.assertEqual([m["content"] for m in recent], [f"msg-{idx}" for idx in range(25, 30)])

    def test_02_openrouter_and_gemini_mocked_tool_loops(self):
        async def _run_both():
            with tempfile.TemporaryDirectory() as td:
                db = PortfolioDB(Path(td) / "loop.db")
                ex = AgentToolExecutor(db=db, state=self.state, cache_dir=CACHE_DIR)

                # --- OpenRouter mocked 2-step loop (tool call -> final answer) ---
                or_step = {"n": 0}
                def or_handler(request: httpx.Request) -> httpx.Response:
                    or_step["n"] += 1
                    if or_step["n"] == 1:
                        return httpx.Response(200, json={
                            "choices": [{
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [{
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {"name": "run_severe_crisis_stress", "arguments": json.dumps({})},
                                    }],
                                }
                            }]
                        })
                    return httpx.Response(200, json={
                        "choices": [{"message": {
                            "role": "assistant",
                            "reasoning": "Compare 1998 and 2008 crisis drawdowns carefully.",
                            "content": "1998 & 2008 stress test complete.",
                        }}],
                        "usage": {"completion_tokens_details": {"reasoning_tokens": 42}},
                    })

                # Ensure .env model selection vars are ignored in favor of SQLite settings
                old_p, old_m, old_k = os.environ.get("LLM_PROVIDER"), os.environ.get("LLM_MODEL"), os.environ.get("OPENROUTER_API_KEY")
                os.environ["LLM_PROVIDER"] = "gemini"
                os.environ["LLM_MODEL"] = "ignored-env-model"
                os.environ["OPENROUTER_API_KEY"] = "ignored-env-key"
                try:
                    db.update_llm_settings({
                        "provider": "openrouter",
                        "model": "google/gemini-2.5-flash",
                        "base_url": "",
                        "api_key": "test-or-key",
                    })
                    s1 = db.create_chat_session("OR Test")
                    evs = []
                    async with httpx.AsyncClient(transport=httpx.MockTransport(or_handler)) as hc:
                        async for ev in run_agent_turn(s1["id"], "Stress test 1998", db, ex, http_client=hc):
                            evs.append(ev)
                    types = [e["type"] for e in evs]
                    self.assertIn("thinking", types)
                    self.assertIn("tool_start", types)
                    self.assertIn("message", types)
                    self.assertIn("done", types)
                    msgs = db.get_chat_messages(s1["id"])
                    self.assertEqual(len(msgs), 2)
                    self.assertEqual(msgs[1]["tool_calls"][0]["name"], "run_severe_crisis_stress")
                    self.assertIn("1998 and 2008", msgs[1]["reasoning"])
                    self.assertEqual(msgs[1]["reasoning_tokens"], 42)
                finally:
                    if old_p is None: os.environ.pop("LLM_PROVIDER", None)
                    else: os.environ["LLM_PROVIDER"] = old_p
                    if old_m is None: os.environ.pop("LLM_MODEL", None)
                    else: os.environ["LLM_MODEL"] = old_m
                    if old_k is None: os.environ.pop("OPENROUTER_API_KEY", None)
                    else: os.environ["OPENROUTER_API_KEY"] = old_k

                # --- Gemini mocked 2-step loop (functionCall -> final answer) ---
                gem_step = {"n": 0}
                def gem_handler(request: httpx.Request) -> httpx.Response:
                    gem_step["n"] += 1
                    if gem_step["n"] == 1:
                        return httpx.Response(200, json={
                            "candidates": [{
                                "content": {
                                    "role": "model",
                                    "parts": [{"functionCall": {"name": "get_portfolio_state", "args": {}}}],
                                }
                            }]
                        })
                    return httpx.Response(200, json={
                        "candidates": [{"content": {"role": "model", "parts": [
                            {"text": "Summarize live holdings cleanly.", "thought": True},
                            {"text": "Portfolio state checked via Gemini."},
                        ]}}],
                        "usageMetadata": {"thoughtsTokenCount": 19},
                    })

                db.update_llm_settings({
                    "provider": "gemini",
                    "model": "gemini-2.5-flash",
                    "base_url": "",
                    "api_key": "test-gem-key",
                })
                s2 = db.create_chat_session("Gem Test")
                evs2 = []
                async with httpx.AsyncClient(transport=httpx.MockTransport(gem_handler)) as hc:
                    async for ev in run_agent_turn(s2["id"], "Check my portfolio", db, ex, http_client=hc):
                        evs2.append(ev)
                self.assertIn("done", [e["type"] for e in evs2])
                self.assertIn("thinking", [e["type"] for e in evs2])
                gem_msg = db.get_chat_messages(s2["id"])[1]
                self.assertEqual(gem_msg["content"], "Portfolio state checked via Gemini.")
                self.assertEqual(gem_msg["reasoning"], "Summarize live holdings cleanly.")
                self.assertEqual(gem_msg["reasoning_tokens"], 19)

                # --- OpenAI-compatible mocked 2-step loop with custom base_url override ---
                oai_reqs: list[httpx.Request] = []
                def oai_handler(request: httpx.Request) -> httpx.Response:
                    oai_reqs.append(request)
                    if len(oai_reqs) == 1:
                        return httpx.Response(200, json={
                            "choices": [{
                                "message": {
                                    "role": "assistant",
                                    "content": "",
                                    "tool_calls": [{
                                        "id": "oai_call_1",
                                        "type": "function",
                                        "function": {"name": "get_portfolio_state", "arguments": json.dumps({})},
                                    }],
                                }
                            }]
                        })
                    return httpx.Response(200, json={
                        "choices": [{"message": {"role": "assistant", "content": "<think>Verify tool output first.</think>Checked via custom OpenAI endpoint."}}]
                    })

                db.update_llm_settings({
                    "provider": "openai",
                    "model": "gpt-4o-mini",
                    "base_url": "https://custom.example.com/v1/",
                    "api_key": "sk-oai-test-123456",
                })
                s3 = db.create_chat_session("OpenAI BaseURL Test")
                evs3 = []
                async with httpx.AsyncClient(transport=httpx.MockTransport(oai_handler)) as hc:
                    async for ev in run_agent_turn(s3["id"], "Check portfolio", db, ex, http_client=hc):
                        evs3.append(ev)
                self.assertIn("done", [e["type"] for e in evs3])
                self.assertEqual(len(oai_reqs), 2)
                self.assertEqual(str(oai_reqs[0].url), "https://custom.example.com/v1/chat/completions")
                self.assertEqual(oai_reqs[0].headers.get("authorization"), "Bearer sk-oai-test-123456")
                self.assertIsNone(oai_reqs[0].headers.get("http-referer"))
                self.assertEqual(db.get_chat_messages(s3["id"])[1]["content"], "Checked via custom OpenAI endpoint.")

                # --- Early stopping / cancel_event test ---
                cancel_ev = asyncio.Event()
                cancel_ev.set()
                s4 = db.create_chat_session("Cancel Test")
                evs4 = []
                async with httpx.AsyncClient(transport=httpx.MockTransport(oai_handler)) as hc:
                    async for ev in run_agent_turn(s4["id"], "Cancel immediately", db, ex, http_client=hc, cancel_event=cancel_ev):
                        evs4.append(ev)
                self.assertEqual(evs4, [])

                # --- Background AgentJobManager: survives client disconnect & supports explicit stop ---
                from src.agent.jobs import AgentJobManager
                jm = AgentJobManager()
                s5 = db.create_chat_session("BG Job Test")
                async def _fake_turn(*_a, **_kw):
                    yield {"type": "status", "message": "Thinking..."}
                    await asyncio.sleep(0.05)
                    saved = db.append_chat_message(s5["id"], "assistant", "Background answer ready!")
                    yield {"type": "message", "message": saved}
                    yield {"type": "done"}
                with patch("src.agent.jobs.run_agent_turn", side_effect=_fake_turn):
                    job = jm.start_job(s5["id"], "Hello bg", db, ex)
                    # Do NOT subscribe (simulates screen off immediately!) -> job must still finish & save to DB
                    await job.task
                    self.assertEqual(job.status, "done")
                    self.assertEqual(db.get_chat_messages(s5["id"])[-1]["content"], "Background answer ready!")
                    # Replaying events from index 0 returns full sequence
                    replayed = [ev["type"] async for _, ev in job.subscribe(after=0)]
                    self.assertIn("message", replayed)
                    self.assertIn("done", replayed)

        asyncio.run(_run_both())

    def test_03_sse_chat_endpoint_graceful_without_api_key(self):
        with tempfile.TemporaryDirectory() as td:
            old_vars = {k: os.environ.get(k) for k in ("APP_USERNAME", "APP_PASSWORD", "OPENROUTER_API_KEY", "GEMINI_API_KEY", "LLM_API_KEY")}
            os.environ["APP_USERNAME"] = "testadmin"
            os.environ["APP_PASSWORD"] = "TestPass123!"
            for k in ("OPENROUTER_API_KEY", "GEMINI_API_KEY", "LLM_API_KEY"):
                os.environ.pop(k, None)
            try:
                app = create_app(db_path=Path(td) / "sse.db", start_scheduler=False)
                with TestClient(app) as client:
                    client.post("/api/v1/auth/login", json={"username": "testadmin", "password": "TestPass123!"})
                    resp = client.post("/api/v1/agent/chat", json={"message": "Hello"})
                    self.assertEqual(resp.status_code, 200)
                    self.assertIn("API key not configured", resp.text)
            finally:
                for k, v in old_vars.items():
                    if v is None: os.environ.pop(k, None)
                    else: os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
