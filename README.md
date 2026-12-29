<p align="center">
  <img src="app/static/icons/icon-192.png" alt="Kuratha logo" width="88" height="88" style="border-radius: 20px;" />
</p>

<h1 align="center">Kuratha</h1>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/FastAPI-Backend-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/PWA-Installable-2563EB?style=flat-square" alt="Installable PWA" />
  <img src="https://img.shields.io/github/last-commit/poerwiyanto/Kuratha?style=flat-square" alt="Last commit" />
  <img src="https://img.shields.io/github/repo-size/poerwiyanto/Kuratha?style=flat-square" alt="Repo size" />
  <img src="https://img.shields.io/badge/Built%20with-Antigravity%20%26%20Gemini-0f766e?style=flat-square" alt="Built with Antigravity and Gemini" />
</p>

<p align="center">
  <strong>Calm, multi-asset wealth tracking built for Indonesian &amp; global investors.</strong><br/>
  Track holdings across 8 asset sleeves, monitor daily prices &amp; quantitative risk, and chat with an AI portfolio copilot — all in an installable mobile-first PWA.
</p>

<p align="center">
  <em>Kura</em> (tortoise: steady compounding) + <em>Artha</em> (wealth).<br/>
  Fully built using <strong>Antigravity</strong> and <strong>Gemini</strong> models.
</p>

---

## Product Tour

Below is a **sample Rp 10M portfolio** showing Kuratha across its three core views.

### Portfolio — Net Worth, Base-100 NAV & Drift
Monitor total wealth in `IDR` or any FX currency tracked in **Markets → Forex**, track unitized daily performance locked at `NAV = 100`, and inspect allocation mix & drift against your target weights at a glance.

![Kuratha Portfolio view showing sample Rp 10M portfolio, Base-100 NAV chart, Allocation Mix, and Drift vs Target](docs/screenshots/portfolio.png)

### Markets — Daily Prices & Quantitative Risk
Explore daily historical series for Indonesian & global assets (Forex vs IDR, Antam Gold vs global spot, IDX stocks, RDPU, RDPT/SBN bond funds, and US ETFs) paired with period extremes and GARCH(1,1) Student-t risk analytics.

![Kuratha Markets view showing Antam Gold vs global spot, period metrics, GARCH risk panel, and watchlist](docs/screenshots/markets.png)

### Copilot — AI Portfolio Analyst with Real Tools
Ask questions in plain language and get structured comparisons, interactive hoverable charts, and collapsible reasoning traces grounded in 10 deterministic quant & portfolio tools (plus optional Brave Web Search) — including historical backtests, crisis stress tests, Monte Carlo forecasts, risk attribution, and monthly top-up planning.

![Kuratha Copilot view showing tool-backed portfolio review table and Rp 1M top-up plan](docs/screenshots/copilot.png)

---

## Features
- **8 Universal Asset Sleeves:** IDR Cash / Deposito, FX Reserve (Multi-Currency), Gold (Antam / Physical / Digital), RDPU (Money Market), RDPT (Fixed Income), Gov Bonds (SBN / ORI / FR), IDX Stocks, and US / Global ETFs.
- **Per-Share & Fractional Holdings:** Stocks entered per share, decimal units supported for RDPU/RDPT funds and fractional ETFs, with a sleeve-synced Asset/Symbol picker tied to live daily prices.
- **Dynamic Multi-Currency Display:** Switch between `IDR` and every FX pair tracked in **Markets → Forex** (e.g. `SGD`, `USD`, `EUR`, `JPY`, `AUD`, `GBP`, etc.), with multi-FX weights auto-derived from your actual holdings.
- **Unitized Portfolio NAV (Base 100):** Tracks daily indexed return per currency and live value per unit, with exact unit adjustments for deposits and withdrawals.
- **Transactions & Cash-Flow Ledger:** Log `DEPOSIT`, `WITHDRAW`, `BUY`, `SELL`, and `DIVIDEND` entries.
- **Daily Risk & Volatility:** GARCH(1,1) Student-t volatility regime, Sortino ratio, Ann. Vol, Max/Current Drawdown, 95% Daily CVaR, and Euler sleeve crash-risk attribution.
- **AI Portfolio Copilot:** 10 deterministic quant and portfolio tools (defaulting to your live holdings, with target-weight gap clarification), optional **Brave Web Search** for external general knowledge, collapsible **Thought Process** reasoning traces, interactive hover/touch charts (fan charts, histograms, backtests, correlation heatmaps), and support for **OpenRouter**, **OpenAI** (with optional compatible Base URL override), and **Google Gemini**.

## Quick Start

1. **Configure environment**
   ```bash
   cp .env.example .env
   # Edit .env and set a strong APP_PASSWORD (and optional SESSION_SECRET)
   ```
   > Model provider, model ID, Base URL, and API keys are **not** read from `.env` — configure them inside the app under **Copilot → Settings (gear icon)**.

2. **Initialize / migrate the SQLite database**
   ```bash
   python3 scripts/migrate_db.py
   ```
   The database (`data/portfolio.db`) is never committed to git. Running `scripts/migrate_db.py` creates or upgrades all required tables idempotently (and the FastAPI app also runs schema initialization on startup).

3. **Run with Docker Compose**
   ```bash
   docker compose up -d --build
   ```

4. **Run tests**
   ```bash
   python3 -m unittest discover -s tests -v
   ```
