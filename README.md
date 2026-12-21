# KoiFlow

Personal multi-asset portfolio tracker, daily Indonesian & global market dashboard, quantitative risk analyzer, and AI portfolio copilot — built as a mobile-first installable PWA.

## Features
- **8 Universal Asset Sleeves:** IDR Cash / Deposito, FX Reserve (Multi-Currency), Gold (Antam / Physical / Digital), RDPU (Money Market), RDPT (Fixed Income), Gov Bonds (SBN / ORI / FR), IDX Stocks, and US / Global ETFs.
- **Dynamic Multi-Currency Display:** Switch between `IDR` and every FX pair tracked in **Markets → Forex** (e.g. `SGD`, `USD`, `EUR`, `JPY`, `AUD`, `GBP`, etc.).
- **Unitized Portfolio NAV (Base 100):** Tracks daily indexed return per currency and live value per unit, with exact unit adjustments for deposits and withdrawals.
- **Transactions & Cash-Flow Ledger:** Log `DEPOSIT`, `WITHDRAW`, `BUY`, `SELL`, and `DIVIDEND` entries.
- **Daily Risk & Volatility:** GARCH(1,1) Student-t volatility regime, Sortino ratio, Ann. Vol, Max/Current Drawdown, 95% Daily CVaR, and Euler sleeve crash-risk attribution.
- **AI Portfolio Copilot:** 10 deterministic quant and portfolio tools supporting **OpenRouter**, **OpenAI** (with optional compatible Base URL override), and **Google Gemini**.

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

## Security Notes
- Never commit `.env`, `data/portfolio.db*`, or `data/.session_secret` (all excluded by `.gitignore`).
- JSON portfolio exports (`/api/v1/export`) automatically strip any saved LLM API key.
