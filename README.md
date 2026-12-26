# US Personal Portfolio Tracker (Merrill Edge · Charles Schwab · IBKR · Robinhood)

A privacy-first, zero-dependency US investment portfolio dashboard inspired by the [Prompt to Prod](https://www.youtube.com/watch?v=uKDLMBc0F9M) methodology — built with pure Python 3.9+ standard library and zero external frontend CDNs, fonts, or scripts.

Built specifically for US investors with accounts across:
- **Merrill Lynch / Merrill Edge (`ml.com`)**
- **Charles Schwab**
- **Interactive Brokers (IBKR)**
- **Robinhood** (Stocks, ETFs & Crypto)

---

## Features (All 14 Tabs)

- **📊 Dashboard**: Hero stats (Today's move, Worth today, Made since start, Profit, Positions), You vs US Benchmarks (`SPY`, `QQQ`, `VTI`, `VT`), Net-worth history chart, Made/Lost range chips (`1W`–`Max`), **Today's Movers by %**, **Dollar-Impact Drivers** (shares × today's per-share change), **Price-Level Ladder tile**, 3 allocation donuts, and full-width honest-limits panel.
- **☰ List & ▦ Cards**: Search, Broker / Owner / Asset-Type instant filter chips, sortable columns, clickable sparklines, analyst consensus badges (24h cached), and expandable rows revealing per-broker/per-account lots.
- **🏦 Accounts**: Grouped by broker & account (`Traditional IRA`, `Roth IRA`, `Individual`, `Joint CMA`, `Margin`, `Crypto`), showing uninvested cash per account, tax-advantaged vs taxable labels, joint accounts counted once (50/50 owner split), and 1-click account-vs-SPY charting.
- **★ Watchlist & 🔔 Alerts**: Named watchlist groups, live price alerts (fires while open), and a **Price-Level Ladder** tracking nearest custom levels below & above current price with hit dates.
- **📅 Catalysts**: Upcoming earnings estimates (Yahoo Finance) + user-editable US macro calendar (`FOMC`, `CPI`, `NFP`, `PCE`).
- **🎯 Health**: Concentration risk (Top 1/3/5), Tax-Advantaged vs Taxable split, Broker exposure breakdown, biggest contributors, underwater holdings, and pure-arithmetic savings target progress.
- **🔬 Analytics**: Attention cards for unusual daily moves (>1.8× 30-day typical move), upcoming earnings, weak consensus, or drawdowns, paired with Yahoo Finance RSS headlines.
- **🧮 Formulas**: Classic valuation table (**Graham Number**, **PEG**, **Magic Formula**, **Piotroski**, **Altman Z**, **Live Adjustable DCF**, **Rule of 40**, **CAN SLIM**) with live in-page DCF inputs and a full legend explaining who wrote each formula, how to read it, and where it misleads. Missing inputs always show `—` and are never estimated.
- **🎮 Strategy Lab**: Transparent paper-trading sandbox driven by `strategy_rules.json` (real prices, fake cash, trade log with explicit reasons).
- **⚠️ Laggards**: Underwater positions sorted by **dollars still held** (countering percent-loss anchoring) plus distance below 52-week high.
- **🏁 Goals**: Bear / Base / Bull milestone projections, required monthly contribution, long-term trajectory chart, and **This Year's Close-Up** chart.
- **🔒 Limits**: Complete honest-limits summary and live network-call audit.
- **Plain-English Post-Export Corrections**: Type `"Bought 5 NVDA at 135 in Schwab"` or `"Added $2000 cash to IBKR"` instead of re-exporting CSVs after every trade.

---

## Quick Start

### Option A: Run Locally (Maximum Privacy — `127.0.0.1` Only)

Requires only Python 3.9+ (zero `pip install` needed):

```bash
python3 tracker.py
```

Opens `http://127.0.0.1:8787` automatically.

Useful flags:
```bash
python3 tracker.py --offline          # Zero outbound network calls; uses CSV prices only
python3 tracker.py --no-extras        # Skips fc.yahoo.com handshake (disables sector/ratings/earnings/headlines/formulas)
python3 tracker.py --port 8788        # Use a different local port
python3 tracker.py --no-autoshutdown  # Keep server running when browser tabs close
```

> **Note:** `--offline` (and `TRACKER_OFFLINE=1`) governs **this tracker only**, not other software running on your computer.

Drop your real broker CSV exports into the `holdings/` folder (which is ignored by `.gitignore`) and refresh the page — the tracker auto-detects Merrill Edge, Charles Schwab, IBKR, and Robinhood formats.

### Option B: Cloud / Railway Mode (Browser-Private Storage)

When deployed on Railway (`python3 tracker.py --cloud`), the server ships **ONLY fictional 4-broker demo data** (`demo_data/demo_*.csv`).
- When you import your real broker CSVs via **`+ Import CSV / Corrections`**, the files are parsed **100% client-side in your browser** and saved strictly to your browser's `localStorage`.
- **Your real holdings, share counts, costs, and account numbers NEVER touch the Railway server or disk.**
- Optional extra lock: set the `TRACKER_PASSWORD` environment variable in Railway to protect your Railway URL behind a passcode login screen.

---

## How to Export CSVs from Your 4 US Brokers (导出指南)

1. **Merrill Lynch / Merrill Edge (`ml.com`)**
   - Log in → **Accounts** → **Holdings** → click **Export** (CSV) at top-right of the holdings table.
2. **Charles Schwab (`schwab.com`)**
   - Log in → **Accounts** → **Positions** → click **Export** at top-right (includes all accounts and `Cash & Cash Investments`).
3. **Interactive Brokers (`IBKR`)**
   - Log in → **Performance & Reports** → **Statements** → run **Activity Statement** (format: **CSV**) or a Flex Query including `Open Positions` and `Cash Report`.
4. **Robinhood (`robinhood.com`)**
   - Export via **Account → Reports and Statements** or use the clean CSV columns: `Account,Symbol,Name,Asset Type,Quantity,Average Cost,Price,Market Value,Total Return,As Of`.

---

## Network Calls — Exactly What Leaves Your Computer

All outbound network code in this project is confined to **exactly two functions** in `tracker.py` (`fetch_yahoo_chart_quotes` and `fetch_yahoo_extras`), using Python's built-in `urllib.request`:

| Host Contacted | Function | What Goes Out |
|---|---|---|
| `query1.finance.yahoo.com` (fallback `query2.finance.yahoo.com`) | `fetch_yahoo_chart_quotes` | Ticker symbol, chart range (`1d`–`max`), interval, and `includePrePost` flag **only** |
| `fc.yahoo.com` | `fetch_yahoo_extras` | **No parameters at all** (one-time in-memory session cookie handshake; skipped with `--no-extras` or `--offline`) |
| `query2.finance.yahoo.com` | `fetch_yahoo_extras` | Ticker symbol + session crumb for `quoteSummary` (sector, earnings date, analyst rating, 52W high, fundamentals — cached 24h; skipped with `--no-extras`) |
| `feeds.finance.yahoo.com` | `fetch_yahoo_extras` | Ticker symbol only for RSS headlines (skipped with `--no-extras`) |

### What is NEVER Sent
- Share quantities, dollar balances, book cost, unrealized profit/loss
- Account names, account numbers, broker names, owner names, uninvested cash balances
- Any contents of your broker CSV files or post-export corrections
- Zero third-party scripts, fonts, images, analytics, or telemetry in the HTML (`Content-Security-Policy` enforces `default-src 'self'; font-src 'none'; frame-src 'none'`).

### What Yahoo Finance Can Still Infer
- Your IP address (or the Railway container IP in cloud mode) and **which ticker symbols you look up** (including watchlist tickers) — which roughly reveals what assets you hold or follow, even though quantities and dollar values never leave.

### How to Verify Yourself
1. Inspect the two network functions in `tracker.py` (`fetch_yahoo_chart_quotes` and `fetch_yahoo_extras`).
2. Confirm local binding while running locally:
   ```bash
   lsof -i :8787
   ```
   You should see `127.0.0.1:8787` and never `0.0.0.0`.
3. Run `python3 tracker.py --offline` and verify zero outbound packets.

---

## Privacy Warning for GitHub

> **NEVER commit your real broker CSV exports or `data/` files to GitHub.**
> `.gitignore` is pre-configured to exclude `holdings/`, all `*.csv` (except `demo_data/demo_*.csv`), `data/`, `*.bak`, `*.tmp`, and `.env`. Always run `git status` before committing or pushing.

---

## Honest Limits & Disclaimer

- **Not investment advice.** Reports numbers and your own reference levels only.
- **Not tax software.** No wash-sale or IRS Form 8949 calculations.
- **Does not auto-sync.** CSV exports are point-in-time snapshots; update via CSV re-export or plain-English corrections after trades.
- **Free unofficial price source.** Quotes come from Yahoo Finance (unofficial, no SLA) and can be delayed, inaccurate, or temporarily unavailable. Review Yahoo Finance's terms for your own personal use.
- **Your broker is the system of record.** If this dashboard disagrees with ml.com, Charles Schwab, IBKR, or Robinhood, your broker always wins.
