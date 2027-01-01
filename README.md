<p align="center">
  <img src="client/icons/icon-192.png" alt="Kuratha logo" width="88" height="88" style="border-radius: 20px;" />
</p>

<h1 align="center">Kuratha</h1>

<p align="center">
  <img src="https://img.shields.io/badge/Client-Local--First%20PWA%20%2F%20Android%20APK-2563EB?style=flat-square" alt="Local-First PWA and Android APK" />
  <img src="https://img.shields.io/badge/Storage-On--Device%20SQLite%20WASM-0d9488?style=flat-square" alt="On-Device SQLite WASM" />
  <img src="https://img.shields.io/badge/Market%20Server-FastAPI%20%28Zero%20User%20DB%29-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI Market Server" />
  <img src="https://img.shields.io/github/last-commit/poerwiyanto/Kuratha?style=flat-square" alt="Last commit" />
  <img src="https://img.shields.io/github/repo-size/poerwiyanto/Kuratha?style=flat-square" alt="Repo size" />
  <img src="https://img.shields.io/badge/Built%20with-Antigravity%20%26%20Gemini-0f766e?style=flat-square" alt="Built with Antigravity and Gemini" />
</p>

<p align="center">
  <strong>Calm, local-first multi-asset wealth tracking for Indonesian &amp; global investors.</strong><br/>
  Track holdings across 8 asset sleeves, monitor daily prices &amp; quantitative risk, and chat with an AI portfolio copilot — with 100% of your personal data stored on-device in SQLite.
</p>

<p align="center">
  <em>Kura</em> (tortoise: steady compounding) + <em>Artha</em> (wealth).<br/>
  Fully built using <strong>Antigravity</strong> and <strong>Gemini</strong> models.
</p>

---

## Architecture

Kuratha splits into two clean, decoupled components:

- **`client/` — Local-First PWA & Android APK (Capacitor):** Runs the entire portfolio engine, unitized Base-100 NAV, linked transactions, GARCH/Monte Carlo/backtest quant tools, and direct-to-LLM Copilot **100% on your device** backed by SQLite WASM (`sql.js`) persisted in IndexedDB. Supports offline viewing, on-device PIN lock, and one-tap JSON Export/Import backup.
- **`market-server/` — Shared Read-Only Market Data Server (FastAPI):** Runs the weekday 18:30 WIB ingestion cron and serves public daily prices, FX rates, macro/crisis series, and Yahoo Finance stock fundamentals. Stores **zero** user portfolios, transactions, chats, or API keys.

> Looking for the earlier all-in-one server-hosted PWA? It is preserved on the [`pwa-archive`](../../tree/pwa-archive) branch.

---

## Product Tour

Below is a **sample Rp 10M portfolio** showing Kuratha across its three core views.

### Portfolio — Net Worth, Base-100 NAV & Drift
Monitor total wealth in `IDR` or any FX currency tracked in **Markets → Forex**, track unitized daily performance locked at `NAV = 100`, and inspect allocation mix & drift against your target weights at a glance.

![Kuratha Portfolio view showing sample Rp 10M portfolio, Base-100 NAV chart, Allocation Mix, and Drift vs Target](docs/screenshots/portfolio.png)

### Markets — Daily Prices & Quantitative Risk
Explore daily historical series for Indonesian & global assets (Forex vs IDR, Antam Gold vs global spot, IDX stocks, RDPU, RDPT/SBN bond funds, and US ETFs) paired with period extremes, GARCH(1,1) Student-t risk analytics, and a Market Data Server settings modal (gear icon).

![Kuratha Markets view showing Antam Gold vs global spot, period metrics, GARCH risk panel, and watchlist](docs/screenshots/markets.png)

### Copilot — On-Device AI Portfolio Analyst
Ask questions in plain language and get structured comparisons, interactive hoverable charts, and collapsible reasoning traces grounded in 11 on-device deterministic quant & portfolio tools (including Warren Buffett & Howard Marks stock fundamental summaries and optional Brave Web Search).

![Kuratha Copilot view showing quick prompts and on-device portfolio summary](docs/screenshots/copilot.png)

---

## Features
- **100% Local-First Privacy:** Holdings, transactions, NAV history, chat logs, and LLM API keys never leave your device — stored in on-device SQLite (`sql.js` WASM + IndexedDB) with JSON Export/Import backup.
- **8 Universal Asset Sleeves:** IDR Cash / Deposito, FX Reserve (Multi-Currency), Gold (Antam / Physical / Digital), RDPU (Money Market), RDPT (Fixed Income), Gov Bonds (SBN / ORI / FR), IDX Stocks, and US / Global ETFs.
- **Per-Share & Fractional Holdings:** Stocks entered per share, decimal units supported for RDPU/RDPT funds and fractional ETFs, with a sleeve-synced Asset/Symbol picker tied to live daily prices.
- **Dynamic Multi-Currency Display:** Switch between `IDR` and every FX pair tracked in **Markets → Forex** (e.g. `SGD`, `USD`, `EUR`, `JPY`, `AUD`, `GBP`, etc.), with multi-FX weights auto-derived from your actual holdings.
- **Unitized Portfolio NAV (Base 100) & Linked Transactions:** `DEPOSIT`, `WITHDRAW`, `BUY`, `SELL`, and `DIVIDEND` entries atomically update linked holdings and NAV units (with full revert on delete).
- **Daily Risk & Volatility:** On-device GARCH(1,1) Student-t volatility regime, Sortino ratio, Ann. Vol, Max/Current Drawdown, 95% Daily CVaR, and Euler sleeve crash-risk attribution.
- **AI Portfolio Copilot:** 11 deterministic quant & portfolio tools (historical backtests, 1998/2008 stress tests, Monte Carlo forecasts, correlation checks, rebalance planning, and Buffett/Marks stock fundamentals), optional **Brave Web Search**, collapsible **Thought Process** traces, stop/interrupt support, interactive hover/touch charts, and direct support for **OpenRouter**, **OpenAI** (with optional compatible Base URL override), and **Google Gemini**.

---

## Quick Start

### 1. Start the Read-Only Market Data Server
```bash
docker compose -f market-server/docker-compose.yml up -d --build
```
Verify it is live:
```bash
curl http://127.0.0.1:8025/health
```

### 2. Run the Local-First Client (PWA)
Serve `client/` from any static web server (or host on Cloudflare Pages / Netlify / GitHub Pages):
```bash
python3 -m http.server 8090 --directory client
```
Open `http://127.0.0.1:8090`, tap the **gear icon** in **Markets** to set your Market Data Server URL, and configure your LLM key in **Copilot → Settings (gear icon)**.

### 3. Build Android APK & Play Store Release Bundle (`.aab` + `.apk`)
Build a sideloadable debug APK:
```bash
docker build -f client/Dockerfile.apk \
  --secret id=debug_keystore,src=dist/kuratha-debug.keystore \
  --build-arg DEFAULT_MARKET_SERVER_URL=https://market.example.com \
  -t kuratha-apk-builder .

docker run -v "$PWD/dist:/export" kuratha-apk-builder \
  cp /out/kuratha-debug.apk /export/kuratha-debug.apk
```

Build a **Play Store–ready release** (Android SDK 35, HTTPS-only, signed with your upload keystore) outputting **both** `kuratha-release.aab` (for Google Play Console) and `kuratha-release.apk` (for direct sideloading):
```bash
docker build -f client/Dockerfile.release \
  --secret id=upload_keystore,src=dist/kuratha-upload.keystore \
  --secret id=keystore_props,src=dist/keystore.properties \
  --build-arg DEFAULT_MARKET_SERVER_URL=https://market.example.com \
  --build-arg VERSION_CODE=1 \
  --build-arg VERSION_NAME=1.0.0 \
  -t kuratha-release-builder .

docker run -v "$PWD/dist:/export" kuratha-release-builder \
  cp /out/kuratha-release.aab /out/kuratha-release.apk /export/
```
