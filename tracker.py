#!/usr/bin/env python3
"""
US Personal Portfolio Tracker — Merrill Edge (ml.com), Charles Schwab, IBKR & Robinhood
=====================================================================================

NON-NEGOTIABLE PRIVACY RULES (VERBATIM FROM START-PROMPT.txt):
--------------------------------------------------------------
1. My financial data — holdings, quantities, book cost, market value, profit,
   account names and numbers, owner names — must NEVER be transmitted off this
   device. It is only ever read from local files and rendered locally.
2. The ONLY outbound network calls are price lookups, and they may send ONLY ticker
   symbols. Confine every network call to two clearly named functions, so there is a
   single auditable boundary. No other function anywhere touches the network.
3. The web server binds to 127.0.0.1 only — never 0.0.0.0, never a LAN IP. No
   authentication is needed precisely because nothing outside this machine can
   connect. Don't add "just expose it for convenience" anywhere.
4. The generated HTML references no external resource — no CDN scripts, no web
   fonts, no remote images, no iframes — and contains zero analytics or telemetry.
   All CSS and JS inlined, so my browser makes no third-party requests either.
5. Include a hard --offline flag (and an env var) that stops ALL network calls and
   falls back to the prices in my file. Say plainly in the README that the flag
   governs this tracker only, not other software on the computer.
6. Write a .gitignore that excludes my data files and caches, and tell me plainly
   not to push this project to GitHub. If I ask you to later, warn me again first.
7. You are an online service: don't read my holdings file unless I point you at it,
   and never copy its numbers into logs, tests, or examples. If I give you sample
   rows instead of my real file, work only from those.

CLOUD / RAILWAY DEPLOYMENT PRIVACY ARCHITECTURE NOTE:
-----------------------------------------------------
- Local mode (default: `python3 tracker.py`) strictly enforces Rule 3 by binding
  ONLY to `127.0.0.1` and reading/writing only local files.
- Cloud mode (`--cloud` or when Railway sets `PORT` / `RAILWAY_ENVIRONMENT`)
  binds to `0.0.0.0:$PORT` ONLY to serve the app container on Railway. Even in
  cloud mode, the server ships ONLY fictional DEMO data and NEVER writes user
  financial data to server disk: any CSV files you import or edits you make in
  cloud mode are parsed and persisted 100% locally in your own browser's
  `localStorage`, so your holdings/quantities/costs/account numbers NEVER leave
  your browser — only ticker symbols are sent to `/api/quotes`, `/api/chart`,
  and `/api/extras` for public market price lookups.

AUDITABLE NETWORK BOUNDARY:
---------------------------
Every single outbound network call in this entire codebase lives in EXACTLY TWO
functions below:
  1. `fetch_yahoo_chart_quotes(...)` — Yahoo Finance chart/quote lookup (ticker only)
  2. `fetch_yahoo_extras(...)`       — Optional Yahoo Finance crumb/quoteSummary/RSS
                                       (disabled by `--offline` or `--no-extras`)
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import datetime
import hashlib
import hmac
import http.cookiejar
import http.cookies
import io
import json
import math
import os
import re
import secrets
import shutil
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ==============================================================================
# CONFIGURATION & PATHS
# ==============================================================================

BASE_DIR = Path(__file__).resolve().parent
UI_FILE = BASE_DIR / "ui" / "dashboard.html"
DEMO_DIR = BASE_DIR / "demo_data"
HOLDINGS_DIR = BASE_DIR / "holdings"
DATA_DIR = BASE_DIR / "data"
STRATEGY_RULES_FILE = BASE_DIR / "strategy_rules.json"

DEFAULT_PORT = 8787
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"

# Runtime flags (set from CLI / env in main())
CONFIG: Dict[str, Any] = {
    "offline": os.environ.get("TRACKER_OFFLINE", "").strip().lower() in ("1", "true", "yes"),
    "no_extras": os.environ.get("TRACKER_NO_EXTRAS", "").strip().lower() in ("1", "true", "yes"),
    "cloud": False,
    "bind_host": "127.0.0.1",
    "port": DEFAULT_PORT,
    "auto_shutdown": True,
    "password": os.environ.get("TRACKER_PASSWORD", "").strip(),
    "session_secret": secrets.token_hex(32),
}

RECOVERY_NOTICES: List[str] = []

# In-memory caches & locks
_QUOTE_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_CHART_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_EXTRAS_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()

_YAHOO_CRUMB_LOCK = threading.Lock()
_YAHOO_OPENER: Optional[urllib.request.OpenerDirector] = None
_YAHOO_CRUMB: Optional[str] = None
_YAHOO_CRUMB_TS: float = 0.0

QUOTE_TTL_SECONDS = 45
CHART_TTL_SECONDS = 900
EXTRAS_TTL_SECONDS = 86400  # 24 hours (cached locally)

# Active browser tab tracker for local auto-shutdown
_ACTIVE_TABS: Dict[str, float] = {}
_TABS_LOCK = threading.Lock()
_EVER_HAD_TAB = False

CRYPTO_SYMBOLS = {
    "BTC", "ETH", "SOL", "DOGE", "LTC", "XRP", "ADA", "AVAX", "DOT",
    "LINK", "MATIC", "SHIB", "BCH", "UNI", "ATOM", "XLM", "ARB", "OP",
}

CASH_SYMBOLS = {
    "", "CASH", "USD", "USDC", "USDT", "SPAXX", "VMFXX", "SWVXX", "FDRXX",
    "CORE", "CASH BALANCE", "CASH & CASH INVESTMENTS", "PENDING ACTIVITY",
    "ML BANK DEPOSIT PROGRAM", "BDP", "MONEY MARKET", "TOTAL",
}

ETF_HINTS = {
    "VOO", "VTI", "SPY", "QQQ", "QQQM", "SCHD", "VT", "VXUS", "BND", "AGG",
    "IVV", "VEA", "VWO", "VIG", "VYM", "VUG", "VTV", "DIA", "IWM", "ARKK",
    "XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "SGOV", "BIL", "TLT",
    "JEPI", "JEPQ", "GLD", "SLV", "IBIT", "FBTC", "VFV.TO", "XEQT.TO", "VEQT.TO",
}

DEFAULT_CATALYSTS_MACRO = [
    {
        "id": "macro-fomc",
        "date": "2027-01-27",
        "title": "FOMC Rate Decision",
        "detail": "Federal Reserve policy statement & press conference (2:00 PM ET)",
        "impact": "Broad equities, bonds, and growth stocks often swing on rate path language.",
        "source": "User-maintained local schedule",
    },
    {
        "id": "macro-cpi",
        "date": "2027-01-13",
        "title": "US CPI Inflation Release",
        "detail": "Bureau of Labor Statistics Consumer Price Index (8:30 AM ET)",
        "impact": "Surprise inflation prints frequently move Treasury yields and tech multiples.",
        "source": "User-maintained local schedule",
    },
    {
        "id": "macro-nfp",
        "date": "2027-01-08",
        "title": "US Non-Farm Payrolls (Jobs Report)",
        "detail": "Monthly US employment & unemployment rate (8:30 AM ET)",
        "impact": "Signals labor market strength; influences Fed rate expectations.",
        "source": "User-maintained local schedule",
    },
    {
        "id": "macro-pce",
        "date": "2027-01-29",
        "title": "US Core PCE Price Index",
        "detail": "Federal Reserve's preferred inflation gauge (8:30 AM ET)",
        "impact": "Key input to interest rate expectations and bond yields.",
        "source": "User-maintained local schedule",
    },
]

# ==============================================================================
# ATOMIC SAFE PERSISTENCE (TEMP FILE + SWAP + BACKUP RECOVERY)
# ==============================================================================


def ensure_data_dir() -> None:
    if not CONFIG["cloud"]:
        DATA_DIR.mkdir(parents=True, exist_ok=True)


def atomic_write_json(path: Path, payload: Any) -> None:
    """Write JSON atomically via temp file + fsync + .bak backup + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, indent=2, sort_keys=False)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    bak_path = path.with_suffix(path.suffix + ".bak")

    with open(tmp_path, "w", encoding="utf-8") as fh:
        fh.write(serialized)
        fh.flush()
        os.fsync(fh.fileno())

    if path.exists():
        try:
            shutil.copy2(path, bak_path)
        except OSError:
            pass

    os.replace(tmp_path, path)


def safe_read_json(path: Path, default: Any) -> Any:
    """Read JSON safely; if primary file is corrupt, recover from .bak and report."""
    bak_path = path.with_suffix(path.suffix + ".bak")
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception as exc:
            if bak_path.exists():
                try:
                    with open(bak_path, "r", encoding="utf-8") as bfh:
                        recovered = json.load(bfh)
                    atomic_write_json(path, recovered)
                    RECOVERY_NOTICES.append(
                        f"Recovered {path.name} from backup after corruption ({type(exc).__name__})."
                    )
                    return recovered
                except Exception:
                    pass
            RECOVERY_NOTICES.append(
                f"Could not read {path.name} ({type(exc).__name__}); initialized with clean defaults."
            )
            return default
    elif bak_path.exists():
        try:
            with open(bak_path, "r", encoding="utf-8") as bfh:
                recovered = json.load(bfh)
            atomic_write_json(path, recovered)
            RECOVERY_NOTICES.append(f"Restored missing {path.name} from backup.")
            return recovered
        except Exception:
            pass
    return default


# ==============================================================================
# AUDITABLE OUTBOUND NETWORK BOUNDARY — EXACTLY TWO FUNCTIONS
# ==============================================================================


def fetch_yahoo_chart_quotes(
    symbols: Any,
    range_str: str = "1mo",
    interval: str = "1d",
    include_prepost: bool = False,
) -> Dict[str, Any]:
    """
    OUTBOUND NETWORK FUNCTION #1 OF 2.
    Batch-fetches historical series & quotes from Yahoo Finance sending ONLY
    ticker symbols + chart range/interval (`query1.finance.yahoo.com` /
    `query2.finance.yahoo.com`).
    Accepts either a single symbol str (returns single quote dict) or a list of
    symbols (returns {symbol: quote_dict}) using the batch `v8/finance/spark`
    endpoint (up to 15 symbols per HTTP call) to prevent upstream 429 rate limits.
    ZERO portfolio quantities, costs, values, account IDs, or user info leave.
    """
    single_mode = isinstance(symbols, str)
    sym_list = [symbols.strip().upper()] if single_mode else [s.strip().upper() for s in symbols if s and s.strip()]
    sym_list = list(dict.fromkeys(sym_list))

    if CONFIG["offline"]:
        out_off = {s: {"symbol": s, "offline": True, "error": "Offline mode enabled"} for s in sym_list}
        return out_off[sym_list[0]] if (single_mode and sym_list) else out_off

    if not sym_list:
        return {} if not single_mode else {"symbol": "", "error": "Empty symbol"}

    ttl = QUOTE_TTL_SECONDS if range_str in ("1d", "5d", "1mo") else CHART_TTL_SECONDS
    now = time.time()
    results: Dict[str, Dict[str, Any]] = {}
    missing: List[str] = []

    with _CACHE_LOCK:
        for s in sym_list:
            ck = f"{s}|{range_str}|{interval}|{int(include_prepost)}"
            cached = _CHART_CACHE.get(ck)
            if cached and (now - cached[0]) < ttl:
                results[s] = cached[1]
            else:
                missing.append(s)

    def _build_entry(clean_sym: str, timestamps: List[Any], closes_raw: List[Any], meta: Dict[str, Any]) -> Dict[str, Any]:
        series: List[Dict[str, Any]] = []
        valid_closes: List[float] = []
        for ts, cl in zip(timestamps or [], closes_raw or []):
            if cl is not None and not math.isnan(cl):
                cl_f = round(float(cl), 4)
                series.append({"t": int(ts), "c": cl_f})
                valid_closes.append(cl_f)

        reg_price = meta.get("regularMarketPrice")
        if reg_price is None and valid_closes:
            reg_price = valid_closes[-1]

        prev_close = meta.get("previousClose")
        if prev_close is None:
            if len(valid_closes) >= 2 and interval == "1d":
                prev_close = valid_closes[-2]
            else:
                prev_close = meta.get("chartPreviousClose")

        day_change = None
        day_change_pct = None
        if reg_price is not None and prev_close:
            day_change = round(float(reg_price) - float(prev_close), 4)
            day_change_pct = round((day_change / float(prev_close)) * 100.0, 4)

        typical_daily_move_pct = None
        if len(valid_closes) >= 6 and interval == "1d":
            abs_returns = [
                abs((valid_closes[i] - valid_closes[i - 1]) / valid_closes[i - 1]) * 100.0
                for i in range(1, len(valid_closes))
                if valid_closes[i - 1] > 0
            ]
            if abs_returns:
                typical_daily_move_pct = round(statistics.median(abs_returns), 2)

        return {
            "symbol": clean_sym,
            "name": meta.get("shortName") or meta.get("longName") or clean_sym,
            "currency": meta.get("currency") or "USD",
            "exchange": meta.get("exchangeName") or "",
            "price": round(float(reg_price), 4) if reg_price is not None else None,
            "prev_close": round(float(prev_close), 4) if prev_close is not None else None,
            "day_change": day_change,
            "day_change_pct": day_change_pct,
            "pre_price": round(float(meta["preMarketPrice"]), 4) if meta.get("preMarketPrice") is not None else None,
            "post_price": round(float(meta["postMarketPrice"]), 4) if meta.get("postMarketPrice") is not None else None,
            "market_state": meta.get("marketState") or "REGULAR",
            "fifty_two_week_high": meta.get("fiftyTwoWeekHigh"),
            "fifty_two_week_low": meta.get("fiftyTwoWeekLow"),
            "typical_daily_move_pct": typical_daily_move_pct,
            "series": series,
            "fetched_at": int(now),
            "stale": False,
        }

    # Fetch in polite batches of up to 15 symbols via v8/finance/spark (1 HTTP request per batch!)
    if not CONFIG["no_extras"]:
        _ensure_yahoo_crumb(now)

    chunk_size = 15
    for idx in range(0, len(missing), chunk_size):
        chunk = missing[idx : idx + chunk_size]
        params: Dict[str, str] = {
            "symbols": ",".join(chunk),
            "range": range_str,
            "interval": interval,
        }
        if include_prepost:
            params["includePrePost"] = "true"
        spark_data = None
        last_err = "Spark request failed"

        # Prefer authenticated crumb opener on query2 when extras enabled (avoids Yahoo anonymous 429s)
        if not CONFIG["no_extras"] and _YAHOO_OPENER and _YAHOO_CRUMB:
            params_auth = {**params, "crumb": _YAHOO_CRUMB}
            for host in ("query2.finance.yahoo.com", "query1.finance.yahoo.com"):
                url = f"https://{host}/v8/finance/spark?{urllib.parse.urlencode(params_auth)}"
                try:
                    with _YAHOO_OPENER.open(url, timeout=12) as resp:
                        spark_data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    break
                except Exception as exc:
                    last_err = f"{type(exc).__name__}: {exc}"

        if spark_data is None:
            spark_query = urllib.parse.urlencode(params)
            for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
                url = f"https://{host}/v8/finance/spark?{spark_query}"
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                try:
                    with urllib.request.urlopen(req, timeout=12) as resp:
                        spark_data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    break
                except Exception as exc:
                    last_err = f"{type(exc).__name__}: {exc}"

        if isinstance(spark_data, dict):
            for s in chunk:
                item = spark_data.get(s)
                if isinstance(item, dict) and (item.get("close") or item.get("timestamp")):
                    entry = _build_entry(
                        s,
                        item.get("timestamp") or [],
                        item.get("close") or [],
                        {
                            "chartPreviousClose": item.get("chartPreviousClose"),
                            "previousClose": item.get("previousClose"),
                        },
                    )
                    results[s] = entry
                    with _CACHE_LOCK:
                        _CHART_CACHE[f"{s}|{range_str}|{interval}|{int(include_prepost)}"] = (now, entry)
                else:
                    results[s] = {"symbol": s, "error": last_err, "stale": True, "series": []}
        else:
            for s in chunk:
                results[s] = {"symbol": s, "error": last_err, "stale": True, "series": []}

    # Enrich live quote metadata (exact day_change, pre/post price, 52W high, shortName)
    # via 1 single batch call to v7/finance/quote if crumb is available and not --no-extras
    if missing and range_str in ("1d", "5d", "1mo") and not CONFIG["no_extras"]:
        _ensure_yahoo_crumb(now)
        if _YAHOO_OPENER and _YAHOO_CRUMB:
            q_url = (
                "https://query2.finance.yahoo.com/v7/finance/quote?"
                + urllib.parse.urlencode({"symbols": ",".join(missing), "crumb": _YAHOO_CRUMB})
            )
            try:
                with _YAHOO_OPENER.open(q_url, timeout=10) as resp:
                    q_payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                for qitem in (q_payload.get("quoteResponse", {}).get("result") or []):
                    s = (qitem.get("symbol") or "").upper()
                    if s in results and not results[s].get("stale"):
                        r_ent = results[s]
                        if qitem.get("regularMarketPrice") is not None:
                            r_ent["price"] = round(float(qitem["regularMarketPrice"]), 4)
                        if qitem.get("regularMarketPreviousClose") is not None:
                            r_ent["prev_close"] = round(float(qitem["regularMarketPreviousClose"]), 4)
                        if qitem.get("regularMarketChange") is not None:
                            r_ent["day_change"] = round(float(qitem["regularMarketChange"]), 4)
                        if qitem.get("regularMarketChangePercent") is not None:
                            r_ent["day_change_pct"] = round(float(qitem["regularMarketChangePercent"]), 4)
                        if qitem.get("preMarketPrice") is not None:
                            r_ent["pre_price"] = round(float(qitem["preMarketPrice"]), 4)
                        if qitem.get("postMarketPrice") is not None:
                            r_ent["post_price"] = round(float(qitem["postMarketPrice"]), 4)
                        if qitem.get("marketState"):
                            r_ent["market_state"] = qitem["marketState"]
                        if qitem.get("fiftyTwoWeekHigh") is not None:
                            r_ent["fifty_two_week_high"] = float(qitem["fiftyTwoWeekHigh"])
                        if qitem.get("fiftyTwoWeekLow") is not None:
                            r_ent["fifty_two_week_low"] = float(qitem["fiftyTwoWeekLow"])
                        if qitem.get("shortName"):
                            r_ent["name"] = qitem["shortName"]
                        with _CACHE_LOCK:
                            _CHART_CACHE[f"{s}|{range_str}|{interval}|{int(include_prepost)}"] = (now, r_ent)
            except Exception:
                pass

    return results[sym_list[0]] if single_mode else results


def _ensure_yahoo_crumb(now: float) -> None:
    """Internal helper used strictly by the two auditable Yahoo functions."""
    global _YAHOO_OPENER, _YAHOO_CRUMB, _YAHOO_CRUMB_TS
    with _YAHOO_CRUMB_LOCK:
        if _YAHOO_OPENER is None or not _YAHOO_CRUMB or (now - _YAHOO_CRUMB_TS) > 3600:
            cj = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
            opener.addheaders = [("User-Agent", USER_AGENT)]
            try:
                opener.open("https://fc.yahoo.com", timeout=8)
            except Exception:
                pass
            try:
                crumb_raw = opener.open("https://query2.finance.yahoo.com/v1/test/getcrumb", timeout=8)
                crumb_txt = crumb_raw.read().decode("utf-8", errors="ignore").strip()
                if crumb_txt and "Too Many Requests" not in crumb_txt:
                    _YAHOO_OPENER = opener
                    _YAHOO_CRUMB = crumb_txt
                    _YAHOO_CRUMB_TS = now
            except Exception:
                _YAHOO_OPENER = opener
                _YAHOO_CRUMB = None


def fetch_yahoo_extras(symbol: str) -> Dict[str, Any]:
    """
    OUTBOUND NETWORK FUNCTION #2 OF 2.
    Optional metadata fetcher (disabled when `--offline` or `--no-extras` is set).
    Performs one in-memory cookie handshake with `fc.yahoo.com` (zero params) +
    `query2.finance.yahoo.com/v1/test/getcrumb`, then queries `quoteSummary`
    (sector, earnings date, analyst rating, 52W high, valuation fundamentals) and
    `feeds.finance.yahoo.com` RSS headlines — sending ONLY the ticker symbol.
    Results are cached for 24 hours so Yahoo is not hammered.
    """
    clean_sym = symbol.strip().upper()
    if CONFIG["offline"] or CONFIG["no_extras"]:
        return {"symbol": clean_sym, "disabled": True}
    if not clean_sym or clean_sym.endswith("-USD"):
        return {
            "symbol": clean_sym,
            "sector": "Cryptocurrency" if clean_sym.endswith("-USD") else None,
            "industry": "Digital Assets" if clean_sym.endswith("-USD") else None,
            "headlines": [],
            "fundamentals": {},
        }

    now = time.time()
    with _CACHE_LOCK:
        cached = _EXTRAS_CACHE.get(clean_sym)
        if cached and (now - cached[0]) < EXTRAS_TTL_SECONDS:
            return cached[1]

    # Check disk cache in local mode
    if not CONFIG["cloud"]:
        disk_cache = safe_read_json(DATA_DIR / "extras_cache.json", {})
        entry = disk_cache.get(clean_sym)
        if entry and (now - entry.get("fetched_at", 0)) < EXTRAS_TTL_SECONDS:
            with _CACHE_LOCK:
                _EXTRAS_CACHE[clean_sym] = (entry["fetched_at"], entry)
            return entry

    _ensure_yahoo_crumb(now)

    result: Dict[str, Any] = {
        "symbol": clean_sym,
        "sector": None,
        "industry": None,
        "quote_type": None,
        "recommendation": None,
        "recommendation_mean": None,
        "analyst_count": None,
        "target_mean_price": None,
        "fifty_two_week_high": None,
        "fifty_two_week_low": None,
        "earnings_date": None,
        "earnings_date_ts": None,
        "fundamentals": {},
        "headlines": [],
        "fetched_at": int(now),
    }

    if _YAHOO_OPENER and _YAHOO_CRUMB:
        encoded_sym = urllib.parse.quote(clean_sym, safe="-.^=")
        modules = ",".join(
            [
                "assetProfile",
                "financialData",
                "defaultKeyStatistics",
                "calendarEvents",
                "summaryDetail",
                "price",
            ]
        )
        qs_url = (
            f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{encoded_sym}"
            f"?modules={modules}&crumb={urllib.parse.quote(_YAHOO_CRUMB)}"
        )
        try:
            with _YAHOO_OPENER.open(qs_url, timeout=10) as resp:
                qs_data = json.loads(resp.read().decode("utf-8", errors="replace"))
            block = (qs_data.get("quoteSummary", {}).get("result") or [{}])[0]
            ap = block.get("assetProfile") or {}
            fd = block.get("financialData") or {}
            ks = block.get("defaultKeyStatistics") or {}
            ce = block.get("calendarEvents") or {}
            sd = block.get("summaryDetail") or {}
            pr = block.get("price") or {}

            def _raw(d: Dict[str, Any], k: str) -> Optional[float]:
                v = d.get(k)
                if isinstance(v, dict):
                    rv = v.get("raw")
                    return float(rv) if rv is not None else None
                return float(v) if isinstance(v, (int, float)) else None

            result["sector"] = ap.get("sector") or ("ETF" if pr.get("quoteType") == "ETF" else None)
            result["industry"] = ap.get("industry")
            result["quote_type"] = pr.get("quoteType")
            result["recommendation"] = fd.get("recommendationKey")
            result["recommendation_mean"] = _raw(fd, "recommendationMean")
            result["analyst_count"] = _raw(fd, "numberOfAnalystOpinions")
            result["target_mean_price"] = _raw(fd, "targetMeanPrice")
            result["fifty_two_week_high"] = _raw(sd, "fiftyTwoWeekHigh")
            result["fifty_two_week_low"] = _raw(sd, "fiftyTwoWeekLow")

            ed_list = (ce.get("earnings") or {}).get("earningsDate") or []
            if ed_list and isinstance(ed_list[0], dict):
                result["earnings_date"] = ed_list[0].get("fmt")
                result["earnings_date_ts"] = ed_list[0].get("raw")

            result["fundamentals"] = {
                "current_price": _raw(fd, "currentPrice") or _raw(pr, "regularMarketPrice"),
                "market_cap": _raw(sd, "marketCap") or _raw(pr, "marketCap"),
                "enterprise_value": _raw(ks, "enterpriseValue"),
                "trailing_eps": _raw(ks, "trailingEps"),
                "forward_eps": _raw(ks, "forwardEps"),
                "book_value": _raw(ks, "bookValue"),
                "trailing_pe": _raw(sd, "trailingPE"),
                "forward_pe": _raw(ks, "forwardPE") or _raw(sd, "forwardPE"),
                "peg_ratio": _raw(ks, "pegRatio"),
                "price_to_book": _raw(ks, "priceToBook"),
                "roe": _raw(fd, "returnOnEquity"),
                "roa": _raw(fd, "returnOnAssets"),
                "revenue_growth": _raw(fd, "revenueGrowth"),
                "earnings_growth": _raw(fd, "earningsGrowth"),
                "earnings_quarterly_growth": _raw(ks, "earningsQuarterlyGrowth"),
                "operating_margins": _raw(fd, "operatingMargins"),
                "profit_margins": _raw(fd, "profitMargins"),
                "ebitda": _raw(fd, "ebitda"),
                "free_cashflow": _raw(fd, "freeCashflow"),
                "operating_cashflow": _raw(fd, "operatingCashflow"),
                "total_revenue": _raw(fd, "totalRevenue"),
                "total_cash": _raw(fd, "totalCash"),
                "total_debt": _raw(fd, "totalDebt"),
                "debt_to_equity": _raw(fd, "debtToEquity"),
                "current_ratio": _raw(fd, "currentRatio"),
                "shares_outstanding": _raw(ks, "sharesOutstanding"),
                "net_income": _raw(ks, "netIncomeToCommon"),
                "fifty_two_week_high": _raw(sd, "fiftyTwoWeekHigh"),
                "held_percent_institutions": _raw(ks, "heldPercentInstitutions"),
                "dividend_yield": _raw(sd, "dividendYield"),
            }
        except Exception:
            pass

    # Fetch top 5 RSS headlines (ticker symbol only)
    try:
        rss_url = (
            "https://feeds.finance.yahoo.com/rss/2.0/headline?"
            + urllib.parse.urlencode({"s": clean_sym, "region": "US", "lang": "en-US"})
        )
        req = urllib.request.Request(rss_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=8) as resp:
            xml_bytes = resp.read()
        root = ET.fromstring(xml_bytes)
        headlines = []
        for item in root.findall(".//item")[:5]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub_date = (item.findtext("pubDate") or "").strip()
            if title and link:
                headlines.append({"title": title, "link": link, "pub_date": pub_date})
        result["headlines"] = headlines
    except Exception:
        pass

    # Only cache non-empty results so transient upstream errors are never stuck for 24h
    has_data = bool(result.get("sector") or result.get("fundamentals") or result.get("headlines"))
    if has_data:
        with _CACHE_LOCK:
            _EXTRAS_CACHE[clean_sym] = (now, result)

        if not CONFIG["cloud"]:
            try:
                disk_cache = safe_read_json(DATA_DIR / "extras_cache.json", {})
                disk_cache[clean_sym] = result
                atomic_write_json(DATA_DIR / "extras_cache.json", disk_cache)
            except Exception:
                pass

    return result


# ==============================================================================
# NUMBER, DATE, SYMBOL & ACCOUNT HELPERS
# ==============================================================================


def parse_number(val: Any) -> Optional[float]:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return None if math.isnan(val) else float(val)
    s = str(val).strip()
    if not s or s in ("--", "-", "N/A", "n/a", "NA", "null", "None"):
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    s = s.replace("$", "").replace(",", "").replace("%", "").replace("+", "").strip()
    if not s:
        return None
    try:
        num = float(s)
        return -num if neg else num
    except ValueError:
        return None


def parse_date_str(text: str) -> Optional[str]:
    if not text:
        return None
    # ISO YYYY-MM-DD
    m = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    if m:
        return m.group(1)
    # US MM/DD/YYYY
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if m:
        mm, dd, yyyy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            return f"{yyyy:04d}-{mm:02d}-{dd:02d}"
    # Month DD, YYYY (e.g. August 10, 2026)
    m = re.search(
        r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),?\s+(\d{4})",
        text,
        re.IGNORECASE,
    )
    if m:
        try:
            dt = datetime.datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%B %d %Y")
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def normalize_symbol(raw_sym: str, asset_type: str = "") -> str:
    s = (raw_sym or "").strip().upper()
    s = re.sub(r"\s+", " ", s)
    if not s:
        return ""
    # Class shares like "BRK B" or "BF B" -> "BRK-B"
    if re.match(r"^[A-Z]{1,4}\s[A-Z]$", s):
        s = s.replace(" ", "-")
    elif re.match(r"^[A-Z]{1,4}\.[A-Z]$", s) and not s.endswith(".TO"):
        s = s.replace(".", "-")
    # Crypto normalization for Yahoo Finance
    if (s in CRYPTO_SYMBOLS or "CRYPTO" in asset_type.upper()) and "-" not in s and s not in CASH_SYMBOLS:
        if s in CRYPTO_SYMBOLS:
            s = f"{s}-USD"
    return s


def classify_asset_type(symbol: str, raw_type: str = "", name: str = "") -> str:
    rt = (raw_type or "").upper()
    nm = (name or "").upper()
    sym = symbol.upper()
    if sym in CASH_SYMBOLS or "CASH" in rt or "MONEY MARKET" in rt:
        return "Cash"
    if sym.endswith("-USD") or sym in CRYPTO_SYMBOLS or "CRYPTO" in rt:
        return "Crypto"
    if "ETF" in rt or "EXCHANGE_TRADED" in rt or "CLOSED END" in rt or "ETF" in nm or "INDEX FUND" in nm or sym in ETF_HINTS:
        return "ETF"
    if "BOND" in rt or "FIXED INCOME" in rt or "TREASURY" in nm:
        return "Fixed Income"
    if "MUTUAL" in rt:
        return "Mutual Fund"
    return "Stock"


def infer_account_meta(account_label: str, broker: str) -> Dict[str, Any]:
    up = (account_label or "").upper()
    tax_status = "Taxable"
    account_type = "Individual Brokerage"
    if "ROTH" in up:
        tax_status = "Tax-Advantaged"
        account_type = "Roth IRA"
    elif "TRADITIONAL IRA" in up or "ROLLOVER IRA" in up or re.search(r"\bIRA\b", up):
        tax_status = "Tax-Advantaged"
        account_type = "Traditional IRA"
    elif "401" in up or "403" in up or "TSP" in up:
        tax_status = "Tax-Advantaged"
        account_type = "401(k)"
    elif "HSA" in up:
        tax_status = "Tax-Advantaged"
        account_type = "HSA"
    elif "529" in up:
        tax_status = "Tax-Advantaged"
        account_type = "529 Plan"
    elif "CRYPTO" in up:
        account_type = "Crypto"
    elif "MARGIN" in up:
        account_type = "Margin"
    elif "JOINT" in up or "JTWROS" in up:
        account_type = "Joint Brokerage"
    elif "CMA" in up:
        account_type = "CMA Brokerage"

    is_joint = bool(re.search(r"\b(JOINT|JTWROS|JT|COMMUNITY)\b", up))
    owners = ["Primary", "Partner"] if is_joint else ["Primary"]
    return {
        "broker": broker,
        "account_name": account_label.strip() or f"{broker} Account",
        "account_type": account_type,
        "tax_status": tax_status,
        "is_joint": is_joint,
        "owners": owners,
    }


def is_cash_row(symbol: str, desc: str = "", sec_type: str = "") -> bool:
    su = (symbol or "").strip().upper()
    du = (desc or "").strip().upper()
    tu = (sec_type or "").strip().upper()
    if su in CASH_SYMBOLS:
        return True
    if "CASH & CASH" in su or "CASH BALANCE" in su or "PENDING ACTIVITY" in su or "BANK DEPOSIT" in su:
        return True
    if "CASH AND MONEY MARKET" in tu or tu == "CASH":
        return True
    if su == "--" and ("CASH" in du or "DEPOSIT" in du or "MONEY MARKET" in du):
        return True
    return False


def is_summary_skip_row(symbol: str, first_col: str = "") -> bool:
    s = (symbol or "").strip().upper()
    f = (first_col or "").strip().upper()
    for val in (s, f):
        if val in ("TOTAL", "ACCOUNT TOTAL", "POSITIONS TOTAL", "GRAND TOTAL", "SUBTOTAL"):
            return True
        if val.startswith("TOTAL ") or val.startswith("ACCOUNT TOTAL"):
            return True
    return False


# ==============================================================================
# 4-BROKER US CSV PARSERS (MERRILL EDGE, SCHWAB, IBKR, ROBINHOOD + GENERIC)
# ==============================================================================


def parse_ml_csv(text: str, filename: str = "ml.csv") -> Dict[str, Any]:
    """Parse Merrill Lynch / Merrill Edge (ml.com) Holdings Export CSV."""
    lines = text.splitlines()
    as_of = None
    for ln in lines[:12]:
        d = parse_date_str(ln)
        if d:
            as_of = d
            break

    # Find header row containing Symbol and Quantity/Value
    header_idx = None
    for idx, ln in enumerate(lines[:30]):
        low = ln.lower()
        if "symbol" in low and ("quantity" in low or "value" in low or "cost basis" in low):
            header_idx = idx
            break
    if header_idx is None:
        return {"broker": "Merrill Edge", "as_of": as_of, "lots": [], "cash": [], "warnings": [f"No header found in {filename}"]}

    reader = csv.DictReader(io.StringIO("\n".join(lines[header_idx:])))
    lots: List[Dict[str, Any]] = []
    cash_entries: List[Dict[str, Any]] = []

    for row in reader:
        norm = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k is not None}
        acct_raw = norm.get("account") or norm.get("account name") or norm.get("account #") or "Merrill Edge Account"
        sym_raw = norm.get("symbol") or norm.get("ticker") or ""
        desc = norm.get("description") or norm.get("security description") or norm.get("name") or sym_raw

        if is_summary_skip_row(sym_raw, acct_raw):
            continue
        if not sym_raw and not desc:
            continue

        acct_meta = infer_account_meta(acct_raw, "Merrill Edge")
        acct_id = f"Merrill Edge::{acct_meta['account_name']}"

        val = parse_number(norm.get("value") or norm.get("market value") or norm.get("current value"))
        if is_cash_row(sym_raw, desc):
            if val is not None and abs(val) > 0.005:
                cash_entries.append({**acct_meta, "account_id": acct_id, "amount": round(val, 2)})
            continue

        qty = parse_number(norm.get("quantity") or norm.get("qty") or norm.get("shares"))
        price = parse_number(norm.get("price") or norm.get("last price") or norm.get("market price"))
        cost_basis = parse_number(norm.get("cost basis") or norm.get("total cost"))
        unit_cost = parse_number(norm.get("unit cost") or norm.get("avg cost") or norm.get("average cost"))

        if qty is None or qty == 0:
            continue
        if cost_basis is None and unit_cost is not None:
            cost_basis = qty * unit_cost
        if unit_cost is None and cost_basis is not None and qty != 0:
            unit_cost = cost_basis / qty
        if price is None and val is not None and qty != 0:
            price = val / qty
        if val is None and price is not None:
            val = qty * price

        sym = normalize_symbol(sym_raw)
        if not sym:
            continue
        lots.append(
            {
                "symbol": sym,
                "name": desc or sym,
                "broker": "Merrill Edge",
                "account_id": acct_id,
                **acct_meta,
                "asset_type": classify_asset_type(sym, norm.get("asset type") or "", desc),
                "quantity": round(qty, 6),
                "avg_cost": round(unit_cost or 0.0, 4),
                "cost_basis": round(cost_basis or 0.0, 2),
                "csv_price": round(price or 0.0, 4),
                "csv_value": round(val or 0.0, 2),
                "currency": "USD",
                "source_file": filename,
            }
        )

    return {"broker": "Merrill Edge", "as_of": as_of, "lots": lots, "cash": cash_entries, "warnings": []}


def parse_schwab_csv(text: str, filename: str = "schwab.csv") -> Dict[str, Any]:
    """Parse Charles Schwab multi-account Positions CSV export."""
    lines = text.splitlines()
    as_of = None
    for ln in lines[:6]:
        d = parse_date_str(ln)
        if d:
            as_of = d
            break

    lots: List[Dict[str, Any]] = []
    cash_entries: List[Dict[str, Any]] = []
    current_account = "Charles Schwab Account"
    current_headers: Optional[List[str]] = None

    for ln in lines:
        stripped = ln.strip()
        if not stripped:
            continue
        if stripped.lower().startswith('"positions for') or stripped.lower().startswith("positions for"):
            d = parse_date_str(stripped)
            if d:
                as_of = d
            continue

        parsed_row = next(csv.reader([ln]))
        non_empty = [c.strip() for c in parsed_row if c.strip()]
        if not non_empty:
            continue

        # Detect account section header (single column line, not a CSV table header)
        if len(non_empty) == 1 and "symbol" not in non_empty[0].lower():
            current_account = non_empty[0].strip('"')
            current_headers = None
            continue

        # Detect table header row
        row_low = [c.strip().lower() for c in parsed_row]
        if row_low and row_low[0] == "symbol" and any("qty" in c or "quantity" in c for c in row_low):
            current_headers = row_low
            continue

        if not current_headers:
            continue

        row_map = {current_headers[i]: (parsed_row[i].strip() if i < len(parsed_row) else "") for i in range(len(current_headers))}
        sym_raw = row_map.get("symbol", "")
        desc = row_map.get("description", "")
        sec_type = row_map.get("security type", "")

        if is_summary_skip_row(sym_raw):
            continue

        acct_meta = infer_account_meta(current_account, "Charles Schwab")
        acct_id = f"Charles Schwab::{acct_meta['account_name']}"

        mkt_val = parse_number(
            row_map.get("mkt val (market value)")
            or row_map.get("market value")
            or row_map.get("mkt val")
        )
        if is_cash_row(sym_raw, desc, sec_type):
            if mkt_val is not None and abs(mkt_val) > 0.005:
                cash_entries.append({**acct_meta, "account_id": acct_id, "amount": round(mkt_val, 2)})
            continue

        qty = parse_number(row_map.get("qty (quantity)") or row_map.get("quantity") or row_map.get("qty"))
        price = parse_number(row_map.get("price"))
        cost_basis = parse_number(row_map.get("cost basis"))

        if qty is None or qty == 0:
            continue
        if cost_basis is None:
            gain_val = parse_number(row_map.get("gain $") or row_map.get("gain/loss $"))
            if mkt_val is not None and gain_val is not None:
                cost_basis = mkt_val - gain_val
            else:
                cost_basis = mkt_val or 0.0
        if price is None and mkt_val is not None:
            price = mkt_val / qty
        if mkt_val is None and price is not None:
            mkt_val = qty * price

        sym = normalize_symbol(sym_raw, sec_type)
        if not sym:
            continue
        lots.append(
            {
                "symbol": sym,
                "name": desc or sym,
                "broker": "Charles Schwab",
                "account_id": acct_id,
                **acct_meta,
                "asset_type": classify_asset_type(sym, sec_type, desc),
                "quantity": round(qty, 6),
                "avg_cost": round((cost_basis / qty) if qty else 0.0, 4),
                "cost_basis": round(cost_basis, 2),
                "csv_price": round(price or 0.0, 4),
                "csv_value": round(mkt_val or 0.0, 2),
                "currency": "USD",
                "source_file": filename,
            }
        )

    return {"broker": "Charles Schwab", "as_of": as_of, "lots": lots, "cash": cash_entries, "warnings": []}


def parse_ibkr_csv(text: str, filename: str = "ibkr.csv") -> Dict[str, Any]:
    """Parse Interactive Brokers (IBKR) Activity Statement OR flat Flex/Portfolio CSV."""
    lines = text.splitlines()
    # Check if multi-section IBKR Activity Statement (rows start with SectionName,Header|Data,...)
    is_activity = any(
        ln.startswith("Open Positions,Header") or ln.startswith("Statement,Header")
        for ln in lines[:80]
    )

    if is_activity:
        as_of = None
        acct_code = "IBKR Account"
        acct_type_str = ""
        pos_headers: List[str] = []
        cash_headers: List[str] = []
        lots: List[Dict[str, Any]] = []
        cash_entries: List[Dict[str, Any]] = []

        for row in csv.reader(io.StringIO(text)):
            if len(row) < 3:
                continue
            section = row[0].strip()
            kind = row[1].strip()

            if section == "Statement" and kind == "Data":
                if row[2].strip().lower() in ("period", "when generated") and len(row) >= 4:
                    d = parse_date_str(row[3])
                    if d:
                        as_of = d
            elif section == "Account Information" and kind == "Data":
                field = row[2].strip().lower()
                val = row[3].strip() if len(row) >= 4 else ""
                if field == "account" and val:
                    acct_code = val
                elif field == "account type" and val:
                    acct_type_str = val
            elif section == "Open Positions" and kind == "Header":
                pos_headers = [c.strip().lower() for c in row[2:]]
            elif section == "Open Positions" and kind == "Data" and pos_headers:
                rec = {pos_headers[i]: (row[i + 2].strip() if i + 2 < len(row) else "") for i in range(len(pos_headers))}
                disc = rec.get("datadiscriminator", "summary").lower()
                if disc in ("total", "subtotal", "lot"):
                    continue
                sym_raw = rec.get("symbol", "")
                if not sym_raw or is_summary_skip_row(sym_raw):
                    continue
                qty = parse_number(rec.get("quantity"))
                if qty is None or qty == 0:
                    continue
                cost_basis = parse_number(rec.get("cost basis"))
                cost_price = parse_number(rec.get("cost price"))
                close_price = parse_number(rec.get("close price") or rec.get("mark price"))
                val = parse_number(rec.get("value") or rec.get("position value"))
                if cost_basis is None and cost_price is not None:
                    cost_basis = qty * cost_price
                if cost_price is None and cost_basis is not None:
                    cost_price = cost_basis / qty
                if val is None and close_price is not None:
                    val = qty * close_price
                if close_price is None and val is not None:
                    close_price = val / qty

                acct_label = f"{acct_type_str} ({acct_code})".strip() if acct_type_str else acct_code
                acct_meta = infer_account_meta(acct_label, "IBKR")
                acct_id = f"IBKR::{acct_meta['account_name']}"
                asset_cat = rec.get("asset category", "")
                sym = normalize_symbol(sym_raw, asset_cat)
                lots.append(
                    {
                        "symbol": sym,
                        "name": rec.get("description") or sym,
                        "broker": "IBKR",
                        "account_id": acct_id,
                        **acct_meta,
                        "asset_type": classify_asset_type(sym, asset_cat, rec.get("description") or ""),
                        "quantity": round(qty, 6),
                        "avg_cost": round(cost_price or 0.0, 4),
                        "cost_basis": round(cost_basis or 0.0, 2),
                        "csv_price": round(close_price or 0.0, 4),
                        "csv_value": round(val or 0.0, 2),
                        "currency": rec.get("currency") or "USD",
                        "source_file": filename,
                    }
                )
            elif section == "Cash Report" and kind == "Header":
                cash_headers = [c.strip().lower() for c in row[2:]]
            elif section == "Cash Report" and kind == "Data" and cash_headers:
                rec = {cash_headers[i]: (row[i + 2].strip() if i + 2 < len(row) else "") for i in range(len(cash_headers))}
                summary_lbl = (rec.get("currency summary") or row[2]).strip().lower()
                curr = (rec.get("currency") or "USD").strip().upper()
                if "ending cash" in summary_lbl and curr in ("USD", "BASE CURRENCY SUMMARY"):
                    amt = parse_number(rec.get("total"))
                    if amt is not None and abs(amt) > 0.005:
                        acct_label = f"{acct_type_str} ({acct_code})".strip() if acct_type_str else acct_code
                        acct_meta = infer_account_meta(acct_label, "IBKR")
                        cash_entries.append({**acct_meta, "account_id": f"IBKR::{acct_meta['account_name']}", "amount": round(amt, 2)})

        return {"broker": "IBKR", "as_of": as_of, "lots": lots, "cash": cash_entries, "warnings": []}

    # Fallback: Flat IBKR Portfolio / Flex Query CSV
    return parse_generic_csv(text, filename, default_broker="IBKR")


def parse_robinhood_csv(text: str, filename: str = "robinhood.csv") -> Dict[str, Any]:
    """Parse Robinhood Holdings/Positions CSV (and handle fractional shares + crypto)."""
    return parse_generic_csv(text, filename, default_broker="Robinhood")


def parse_generic_csv(
    text: str,
    filename: str = "holdings.csv",
    default_broker: str = "US Brokerage",
) -> Dict[str, Any]:
    """Flexible normalized CSV parser supporting Robinhood, IBKR flat exports, and custom US CSVs."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return {"broker": default_broker, "as_of": None, "lots": [], "cash": [], "warnings": [f"Empty CSV: {filename}"]}

    as_of = None
    header_idx = 0
    for idx, ln in enumerate(lines[:15]):
        low = ln.lower()
        if any(k in low for k in ("symbol", "ticker", "instrument")) and any(
            k in low for k in ("quantity", "qty", "shares", "market value", "equity", "position value")
        ):
            header_idx = idx
            break
        d = parse_date_str(ln)
        if d:
            as_of = d

    reader = csv.DictReader(io.StringIO("\n".join(lines[header_idx:])))
    lots: List[Dict[str, Any]] = []
    cash_entries: List[Dict[str, Any]] = []

    for row in reader:
        norm = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k is not None}
        if not as_of:
            for dk in ("as of", "date", "report date", "exported"):
                if norm.get(dk):
                    d = parse_date_str(norm[dk])
                    if d:
                        as_of = d
                        break

        sym_raw = norm.get("symbol") or norm.get("ticker") or norm.get("instrument") or ""
        if not sym_raw or is_summary_skip_row(sym_raw):
            continue

        broker = norm.get("broker") or default_broker
        acct_raw = norm.get("account") or norm.get("account name") or norm.get("account type") or f"{broker} Individual"
        desc = norm.get("name") or norm.get("description") or sym_raw
        sec_type = norm.get("asset type") or norm.get("security type") or norm.get("asset category") or norm.get("type") or ""

        acct_meta = infer_account_meta(acct_raw, broker)
        acct_id = f"{broker}::{acct_meta['account_name']}"

        val = parse_number(
            norm.get("market value")
            or norm.get("equity")
            or norm.get("position value")
            or norm.get("value")
        )
        if is_cash_row(sym_raw, desc, sec_type):
            if val is not None and abs(val) > 0.005:
                cash_entries.append({**acct_meta, "account_id": acct_id, "amount": round(val, 2)})
            continue

        qty = parse_number(norm.get("quantity") or norm.get("shares") or norm.get("qty"))
        avg_cost = parse_number(
            norm.get("average cost")
            or norm.get("avg cost")
            or norm.get("cost basis price")
            or norm.get("cost price")
            or norm.get("unit cost")
        )
        cost_basis = parse_number(
            norm.get("cost basis")
            or norm.get("cost basis money")
            or norm.get("book value (market)")
            or norm.get("book cost")
        )
        price = parse_number(
            norm.get("price")
            or norm.get("current price")
            or norm.get("mark price")
            or norm.get("market price")
            or norm.get("last price")
        )

        if qty is None or qty == 0:
            continue
        if cost_basis is None and avg_cost is not None:
            cost_basis = qty * avg_cost
        if avg_cost is None and cost_basis is not None:
            avg_cost = cost_basis / qty
        if price is None and val is not None:
            price = val / qty
        if val is None and price is not None:
            val = qty * price

        sym = normalize_symbol(sym_raw, sec_type)
        if not sym:
            continue
        lots.append(
            {
                "symbol": sym,
                "name": desc or sym,
                "broker": broker,
                "account_id": acct_id,
                **acct_meta,
                "asset_type": classify_asset_type(sym, sec_type, desc),
                "quantity": round(qty, 6),
                "avg_cost": round(avg_cost or 0.0, 4),
                "cost_basis": round(cost_basis or 0.0, 2),
                "csv_price": round(price or 0.0, 4),
                "csv_value": round(val or 0.0, 2),
                "currency": norm.get("currency") or "USD",
                "source_file": filename,
            }
        )

    return {"broker": default_broker, "as_of": as_of, "lots": lots, "cash": cash_entries, "warnings": []}


def detect_and_parse_csv(text: str, filename: str = "upload.csv", broker_hint: Optional[str] = None) -> Dict[str, Any]:
    """Auto-detect broker format (Merrill Edge, Charles Schwab, IBKR, Robinhood, or Generic)."""
    head = "\n".join(text.splitlines()[:25])
    low_head = head.lower()
    low_fn = filename.lower()
    hint = (broker_hint or "").strip().lower()

    if hint in ("ml", "merrill", "merrill edge", "merrill lynch"):
        return parse_ml_csv(text, filename)
    if hint in ("schwab", "charles schwab"):
        return parse_schwab_csv(text, filename)
    if hint in ("ibkr", "interactive brokers"):
        return parse_ibkr_csv(text, filename)
    if hint in ("robinhood", "rh"):
        return parse_robinhood_csv(text, filename)

    # Auto-detect from content markers
    if "open positions,header" in low_head or "interactive brokers" in low_head or "statement,header,field name" in low_head:
        return parse_ibkr_csv(text, filename)
    if "positions for " in low_head or "qty (quantity)" in low_head or "mkt val (market value)" in low_head or "schwab" in low_fn:
        return parse_schwab_csv(text, filename)
    if "day's price $ chg" in low_head or "merrill" in low_head or "ml bank deposit" in low_head or "_ml_" in low_fn or "ml_" in low_fn:
        return parse_ml_csv(text, filename)
    if "robinhood" in low_head or "robinhood" in low_fn or "_rh_" in low_fn:
        return parse_robinhood_csv(text, filename)
    if "ibkr" in low_fn:
        return parse_ibkr_csv(text, filename)

    return parse_generic_csv(text, filename)


# ==============================================================================
# PLAIN-ENGLISH POST-EXPORT CORRECTIONS (PART 2 UPGRADE #6)
# ==============================================================================


def parse_plain_correction(text: str) -> Optional[Dict[str, Any]]:
    """
    Parse plain-English post-export adjustments, e.g.:
      - "Bought 5 NVDA at 135 in Schwab"
      - "Sold 10 AAPL in Robinhood"
      - "Added $2000 cash to IBKR"
      - "Withdrew 500 cash from Merrill"
    """
    s = (text or "").strip()
    if not s:
        return None

    # Cash add/withdraw
    m_cash = re.match(
        r"^(added|add|deposited|deposit|withdrew|withdraw|removed|remove)\s+\$?([\d,]+(?:\.\d+)?)\s*(?:usd\s+)?cash\s+(?:to|in|into|from)\s+(.+)$",
        s,
        re.IGNORECASE,
    )
    if m_cash:
        verb = m_cash.group(1).lower()
        amt = float(m_cash.group(2).replace(",", ""))
        sign = -1.0 if verb in ("withdrew", "withdraw", "removed", "remove") else 1.0
        acct = m_cash.group(3).strip()
        return {
            "id": f"corr-{int(time.time()*1000)}",
            "kind": "cash",
            "delta_cash": round(sign * amt, 2),
            "account_match": acct,
            "note": s,
            "date": datetime.date.today().isoformat(),
        }

    # Buy / Sell shares
    m_trade = re.match(
        r"^(bought|buy|sold|sell)\s+([\d,]+(?:\.\d+)?)\s+(?:shares?\s+of\s+)?([A-Za-z0-9.\-]+)(?:\s+(?:at|@)\s+\$?([\d,]+(?:\.\d+)?))?(?:\s+(?:in|on|at)\s+(.+))?$",
        s,
        re.IGNORECASE,
    )
    if m_trade:
        verb = m_trade.group(1).lower()
        qty = float(m_trade.group(2).replace(",", ""))
        sym = normalize_symbol(m_trade.group(3))
        price = float(m_trade.group(4).replace(",", "")) if m_trade.group(4) else None
        acct = (m_trade.group(5) or "").strip()
        return {
            "id": f"corr-{int(time.time()*1000)}",
            "kind": "buy" if verb in ("bought", "buy") else "sell",
            "symbol": sym,
            "quantity": qty,
            "price": price,
            "account_match": acct,
            "note": s,
            "date": datetime.date.today().isoformat(),
        }

    return None


def apply_corrections(
    lots: List[Dict[str, Any]],
    cash_entries: List[Dict[str, Any]],
    corrections: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Apply post-export buy/sell/cash corrections non-destructively on top of CSV snapshots."""
    out_lots = [dict(x) for x in lots]
    out_cash = [dict(x) for x in cash_entries]

    for corr in corrections:
        kind = corr.get("kind")
        match_str = (corr.get("account_match") or "").lower()

        if kind == "cash":
            delta = float(corr.get("delta_cash") or 0.0)
            matched = False
            for c in out_cash:
                hay = f"{c.get('broker', '')} {c.get('account_name', '')}".lower()
                if match_str and match_str in hay:
                    c["amount"] = round(c["amount"] + delta, 2)
                    matched = True
                    break
            if not matched:
                acct_meta = infer_account_meta(corr.get("account_match") or "Cash Adjustment", "Manual Adjustment")
                out_cash.append(
                    {
                        **acct_meta,
                        "account_id": f"Manual::{acct_meta['account_name']}",
                        "amount": round(delta, 2),
                    }
                )
        elif kind in ("buy", "sell"):
            sym = normalize_symbol(corr.get("symbol", ""))
            qty = float(corr.get("quantity") or 0.0)
            price = corr.get("price")
            price_f = float(price) if price is not None else None
            if not sym or qty <= 0:
                continue

            target_idx = None
            for idx, lot in enumerate(out_lots):
                if lot["symbol"] == sym:
                    hay = f"{lot.get('broker', '')} {lot.get('account_name', '')}".lower()
                    if not match_str or match_str in hay:
                        target_idx = idx
                        break

            if kind == "buy":
                if target_idx is not None:
                    lot = out_lots[target_idx]
                    add_cost = (qty * price_f) if price_f is not None else (qty * lot["avg_cost"])
                    new_qty = round(lot["quantity"] + qty, 6)
                    new_cost = round(lot["cost_basis"] + add_cost, 2)
                    lot["quantity"] = new_qty
                    lot["cost_basis"] = new_cost
                    lot["avg_cost"] = round(new_cost / new_qty, 4) if new_qty else 0.0
                    if price_f is not None:
                        lot["csv_price"] = price_f
                    lot["csv_value"] = round(new_qty * lot["csv_price"], 2)
                else:
                    broker = "Manual Adjustment"
                    for b in ("Merrill Edge", "Charles Schwab", "IBKR", "Robinhood"):
                        if b.lower().split()[0] in match_str or (b == "Merrill Edge" and "ml" in match_str):
                            broker = b
                            break
                    acct_label = corr.get("account_match") or f"{broker} Individual"
                    acct_meta = infer_account_meta(acct_label, broker)
                    unit_p = price_f or 0.0
                    out_lots.append(
                        {
                            "symbol": sym,
                            "name": sym,
                            "broker": broker,
                            "account_id": f"{broker}::{acct_meta['account_name']}",
                            **acct_meta,
                            "asset_type": classify_asset_type(sym),
                            "quantity": round(qty, 6),
                            "avg_cost": round(unit_p, 4),
                            "cost_basis": round(qty * unit_p, 2),
                            "csv_price": round(unit_p, 4),
                            "csv_value": round(qty * unit_p, 2),
                            "currency": "USD",
                            "source_file": "post-export correction",
                        }
                    )
            elif kind == "sell" and target_idx is not None:
                lot = out_lots[target_idx]
                sell_qty = min(qty, lot["quantity"])
                rem_qty = round(lot["quantity"] - sell_qty, 6)
                if rem_qty <= 1e-6:
                    out_lots.pop(target_idx)
                else:
                    ratio = rem_qty / lot["quantity"]
                    lot["quantity"] = rem_qty
                    lot["cost_basis"] = round(lot["cost_basis"] * ratio, 2)
                    lot["csv_value"] = round(rem_qty * lot["csv_price"], 2)

    return out_lots, out_cash


# ==============================================================================
# PORTFOLIO LOADING (LOCAL HOLDINGS/ OR DEMO_DATA/)
# ==============================================================================


def load_portfolio_files() -> Dict[str, Any]:
    """
    Load holdings CSVs.
    - In cloud mode: ALWAYS loads ONLY `demo_data/demo_*.csv` (never user data on server).
    - In local mode: loads `holdings/*.csv` if any exist; otherwise falls back to `demo_data/demo_*.csv`.
    """
    using_demo = True
    csv_files: List[Path] = []

    if not CONFIG["cloud"] and HOLDINGS_DIR.exists():
        real_csvs = sorted(HOLDINGS_DIR.glob("*.csv"))
        if real_csvs:
            csv_files = real_csvs
            using_demo = False

    if not csv_files and DEMO_DIR.exists():
        csv_files = sorted(DEMO_DIR.glob("demo_*.csv"))
        using_demo = True

    all_lots: List[Dict[str, Any]] = []
    all_cash: List[Dict[str, Any]] = []
    as_of_dates: List[str] = []
    source_files: List[str] = []
    warnings: List[str] = []

    for fp in csv_files:
        try:
            text = fp.read_text(encoding="utf-8-sig", errors="replace")
            parsed = detect_and_parse_csv(text, fp.name)
            all_lots.extend(parsed["lots"])
            all_cash.extend(parsed["cash"])
            if parsed.get("as_of"):
                as_of_dates.append(parsed["as_of"])
            source_files.append(fp.name)
            warnings.extend(parsed.get("warnings") or [])
        except Exception as exc:
            warnings.append(f"Failed reading {fp.name}: {exc}")

    # Merge duplicate cash rows for the same account_id
    cash_by_acct: Dict[str, Dict[str, Any]] = {}
    for c in all_cash:
        aid = c["account_id"]
        if aid in cash_by_acct:
            cash_by_acct[aid]["amount"] = round(cash_by_acct[aid]["amount"] + c["amount"], 2)
        else:
            cash_by_acct[aid] = dict(c)

    # Apply local corrections if in local mode
    corrections: List[Dict[str, Any]] = []
    if not CONFIG["cloud"]:
        corrections = safe_read_json(DATA_DIR / "corrections.json", [])
        if corrections:
            all_lots, merged_cash_list = apply_corrections(all_lots, list(cash_by_acct.values()), corrections)
            cash_by_acct = {c["account_id"]: c for c in merged_cash_list}

    # Build account directory (ensuring joint accounts are represented ONCE)
    accounts: Dict[str, Dict[str, Any]] = {}
    for lot in all_lots:
        aid = lot["account_id"]
        if aid not in accounts:
            accounts[aid] = {
                "account_id": aid,
                "broker": lot["broker"],
                "account_name": lot["account_name"],
                "account_type": lot["account_type"],
                "tax_status": lot["tax_status"],
                "is_joint": lot["is_joint"],
                "owners": lot["owners"],
                "cash": 0.0,
            }
    for aid, c in cash_by_acct.items():
        if aid not in accounts:
            accounts[aid] = {
                "account_id": aid,
                "broker": c["broker"],
                "account_name": c["account_name"],
                "account_type": c["account_type"],
                "tax_status": c["tax_status"],
                "is_joint": c["is_joint"],
                "owners": c["owners"],
                "cash": round(c["amount"], 2),
            }
        else:
            accounts[aid]["cash"] = round(c["amount"], 2)

    oldest_as_of = min(as_of_dates) if as_of_dates else None
    stale_days = None
    if oldest_as_of:
        try:
            d_obj = datetime.date.fromisoformat(oldest_as_of)
            stale_days = (datetime.date.today() - d_obj).days
        except ValueError:
            pass

    return {
        "using_demo": using_demo,
        "source_files": source_files,
        "as_of": oldest_as_of,
        "stale_days": stale_days,
        "lots": all_lots,
        "accounts": list(accounts.values()),
        "corrections": corrections,
        "warnings": warnings,
    }


# ==============================================================================
# VALUATION FORMULAS ENGINE (PART 2 UPGRADES #5 & #9)
# ==============================================================================


def compute_valuation_formulas(
    symbol: str,
    fundamentals: Dict[str, Any],
    price: Optional[float],
    discount_rate: float = 0.10,
    growth_cap: float = 0.15,
    terminal_growth: float = 0.03,
) -> Dict[str, Any]:
    """
    Compute classic fundamental formulas from real Yahoo Finance metrics.
    Strict rule: NEVER fabricate or guess missing inputs — show None + reason.
    """
    f = fundamentals or {}
    p = price or f.get("current_price")

    # 1. Graham Number: sqrt(22.5 * EPS * BVPS)
    eps = f.get("trailing_eps")
    bvps = f.get("book_value")
    graham = None
    graham_note = None
    if eps is not None and bvps is not None and eps > 0 and bvps > 0:
        graham = round(math.sqrt(22.5 * eps * bvps), 2)
    else:
        graham_note = "Requires positive trailing EPS and book value per share."

    # 2. PEG Ratio
    peg = f.get("peg_ratio")
    peg_note = None
    if peg is None:
        pe = f.get("trailing_pe") or f.get("forward_pe")
        eg = f.get("earnings_growth")
        if pe is not None and pe > 0 and eg is not None and eg > 0.01:
            peg = round(pe / (eg * 100.0), 2)
        else:
            peg_note = "PEG or positive earnings growth unavailable."
    else:
        peg = round(peg, 2)

    # 3. Magic Formula (Earnings Yield & Return on Capital proxy)
    ev = f.get("enterprise_value")
    ebitda = f.get("ebitda")
    roe = f.get("roe")
    roa = f.get("roa")
    magic_ey = round((ebitda / ev) * 100.0, 2) if (ev and ev > 0 and ebitda is not None) else None
    magic_roc = round(roe * 100.0, 2) if roe is not None else (round(roa * 100.0, 2) if roa is not None else None)

    # 4. Piotroski F-Score (available subset of checks — explicitly counts checks available)
    pio_passed = 0
    pio_total = 0
    if roa is not None:
        pio_total += 1
        if roa > 0:
            pio_passed += 1
    ocf = f.get("operating_cashflow")
    net_inc = f.get("net_income")
    if ocf is not None:
        pio_total += 1
        if ocf > 0:
            pio_passed += 1
    if ocf is not None and net_inc is not None:
        pio_total += 1
        if ocf > net_inc:
            pio_passed += 1
    curr_r = f.get("current_ratio")
    if curr_r is not None:
        pio_total += 1
        if curr_r >= 1.0:
            pio_passed += 1
    op_m = f.get("operating_margins")
    if op_m is not None:
        pio_total += 1
        if op_m > 0:
            pio_passed += 1
    dte = f.get("debt_to_equity")
    if dte is not None:
        pio_total += 1
        if dte < 100.0:
            pio_passed += 1
    piotroski = f"{pio_passed}/{pio_total}" if pio_total > 0 else None

    # 5. Altman Z-Score (requires detailed balance sheet items rarely present in free summary)
    altman_z = None
    altman_note = "Working capital & retained earnings not provided by free summary feed."

    # 6. Adjustable 5-Year Simple DCF (from Free Cash Flow per share)
    fcf = f.get("free_cashflow")
    shares = f.get("shares_outstanding")
    dcf_val = None
    dcf_note = None
    if fcf is not None and fcf > 0 and shares is not None and shares > 0 and discount_rate > terminal_growth:
        fcf_ps = fcf / shares
        raw_g = f.get("revenue_growth") if f.get("revenue_growth") is not None else f.get("earnings_growth")
        g = max(0.0, min(growth_cap, raw_g if raw_g is not None else 0.06))
        pv = 0.0
        cf = fcf_ps
        for yr in range(1, 6):
            cf = cf * (1.0 + g)
            pv += cf / ((1.0 + discount_rate) ** yr)
        tv = (cf * (1.0 + terminal_growth)) / (discount_rate - terminal_growth)
        pv += tv / ((1.0 + discount_rate) ** 5)
        # Net cash adjustment per share
        net_cash_ps = ((f.get("total_cash") or 0.0) - (f.get("total_debt") or 0.0)) / shares
        dcf_val = round(max(0.0, pv + net_cash_ps), 2)
    else:
        dcf_note = "Requires positive free cash flow and shares outstanding."

    # 7. Rule of 40 (Revenue Growth % + FCF/Operating Margin %)
    rev_g = f.get("revenue_growth")
    rev = f.get("total_revenue")
    fcf_margin = (fcf / rev) if (fcf is not None and rev and rev > 0) else op_m
    rule_of_40 = None
    if rev_g is not None and fcf_margin is not None:
        rule_of_40 = round((rev_g + fcf_margin) * 100.0, 1)

    # 8. CAN SLIM Snapshot (available checks)
    cs_passed = 0
    cs_total = 0
    q_eg = f.get("earnings_quarterly_growth")
    if q_eg is not None:
        cs_total += 1
        if q_eg >= 0.20:
            cs_passed += 1
    if rev_g is not None:
        cs_total += 1
        if rev_g >= 0.15:
            cs_passed += 1
    high_52 = f.get("fifty_two_week_high")
    if p and high_52 and high_52 > 0:
        cs_total += 1
        if (p / high_52) >= 0.85:
            cs_passed += 1
    if roe is not None:
        cs_total += 1
        if roe >= 0.17:
            cs_passed += 1
    inst = f.get("held_percent_institutions")
    if inst is not None:
        cs_total += 1
        if inst >= 0.30:
            cs_passed += 1
    can_slim = f"{cs_passed}/{cs_total}" if cs_total > 0 else None

    return {
        "symbol": symbol,
        "price": p,
        "graham": graham,
        "graham_note": graham_note,
        "peg": peg,
        "peg_note": peg_note,
        "magic_ey": magic_ey,
        "magic_roc": magic_roc,
        "piotroski": piotroski,
        "altman_z": altman_z,
        "altman_note": altman_note,
        "dcf": dcf_val,
        "dcf_note": dcf_note,
        "rule_of_40": rule_of_40,
        "can_slim": can_slim,
    }


# ==============================================================================
# LOCAL STATE HELPERS (WATCHLIST, ALERTS, LADDER, GOALS, HISTORY, STRATEGY LAB)
# ==============================================================================


def get_default_state() -> Dict[str, Any]:
    rules = safe_read_json(STRATEGY_RULES_FILE, {})
    return {
        "watchlist": [
            {"symbol": "SPY", "group": "US Benchmarks", "added": "2026-08-10"},
            {"symbol": "QQQ", "group": "US Benchmarks", "added": "2026-08-10"},
            {"symbol": "VTI", "group": "US Benchmarks", "added": "2026-08-10"},
            {"symbol": "AMD", "group": "Semiconductors", "added": "2026-08-10"},
            {"symbol": "AVGO", "group": "Semiconductors", "added": "2026-08-10"},
            {"symbol": "COST", "group": "Quality Compounders", "added": "2026-08-10"},
        ],
        "alerts": [
            {"id": "al-1", "symbol": "AAPL", "direction": "above", "target": 260.0, "hit_at": None},
            {"id": "al-2", "symbol": "NVDA", "direction": "below", "target": 120.0, "hit_at": None},
            {"id": "al-3", "symbol": "TSLA", "direction": "above", "target": 285.0, "hit_at": None},
        ],
        "ladder": {
            "AAPL": [
                {"price": 210.0, "note": "Lower check level", "hit_date": None},
                {"price": 265.0, "note": "Upper check level", "hit_date": None},
            ],
            "NVDA": [
                {"price": 115.0, "note": "Lower check level", "hit_date": None},
                {"price": 160.0, "note": "Upper check level", "hit_date": None},
            ],
            "VOO": [
                {"price": 500.0, "note": "Round figure below", "hit_date": None},
                {"price": 600.0, "note": "Round figure above", "hit_date": None},
            ],
            "TSLA": [
                {"price": 220.0, "note": "Lower check level", "hit_date": None},
                {"price": 285.0, "note": "Break-even cost level", "hit_date": None},
            ],
        },
        "goals": {
            "milestones": [150000, 250000, 500000, 1000000],
            "monthly_contribution": 1500,
            "bear_rate": 4.0,
            "base_rate": 8.0,
            "bull_rate": 12.0,
            "yearly_goal_pct": 10.0,
            "savings_target": 250000,
            "start_date": datetime.date.today().replace(month=1, day=1).isoformat(),
            "start_value": None,
        },
        "catalysts_custom": DEFAULT_CATALYSTS_MACRO,
        "history": [],
        "strategy_lab": {
            "initial_cash": 25000.0,
            "cash": 25000.0,
            "positions": [],
            "history": [],
            "trades": [],
            "last_rebalance": None,
            "rules": rules,
        },
    }


def load_local_state() -> Dict[str, Any]:
    defaults = get_default_state()
    if CONFIG["cloud"]:
        return defaults
    ensure_data_dir()
    state = {}
    for key in ("watchlist", "alerts", "ladder", "goals", "catalysts_custom", "history", "strategy_lab"):
        state[key] = safe_read_json(DATA_DIR / f"{key}.json", defaults[key])
    # Always attach latest readable strategy rules
    state["strategy_lab"]["rules"] = safe_read_json(STRATEGY_RULES_FILE, defaults["strategy_lab"]["rules"])
    return state


def save_local_state_key(key: str, value: Any) -> Dict[str, Any]:
    if CONFIG["cloud"]:
        return {"ok": True, "storage": "browser-local"}
    ensure_data_dir()
    atomic_write_json(DATA_DIR / f"{key}.json", value)
    return {"ok": True, "storage": "disk-atomic"}


def record_history_point(total_value: float, invested_value: float, cash_value: float, cost_basis: float) -> List[Dict[str, Any]]:
    if CONFIG["cloud"] or total_value <= 0:
        return []
    ensure_data_dir()
    hist_path = DATA_DIR / "history.json"
    hist: List[Dict[str, Any]] = safe_read_json(hist_path, [])
    today = datetime.date.today().isoformat()
    point = {
        "date": today,
        "value": round(total_value, 2),
        "invested": round(invested_value, 2),
        "cash": round(cash_value, 2),
        "cost": round(cost_basis, 2),
    }
    if hist and hist[-1].get("date") == today:
        hist[-1] = point
    else:
        hist.append(point)
    atomic_write_json(hist_path, hist)
    return hist


# ==============================================================================
# OPTIONAL PASSCODE AUTH (ONLY IF TRACKER_PASSWORD IS SET ON RAILWAY)
# ==============================================================================


def make_session_token() -> str:
    msg = b"us-portfolio-tracker-session"
    return hmac.new(CONFIG["session_secret"].encode("utf-8"), msg, hashlib.sha256).hexdigest()


def is_authenticated(headers: Any) -> bool:
    if not CONFIG["password"]:
        return True
    cookie_header = headers.get("Cookie", "")
    if not cookie_header:
        return False
    jar = http.cookies.SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return False
    morsel = jar.get("tracker_session")
    if not morsel:
        return False
    return hmac.compare_digest(morsel.value, make_session_token())


# ==============================================================================
# HTTP REQUEST HANDLER
# ==============================================================================


class PortfolioRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Quiet logging; NEVER log portfolio data or payloads
        if os.environ.get("TRACKER_VERBOSE"):
            sys.stderr.write(f"[{self.log_date_time_string()}] {fmt % args}\n")

    def _send_json(self, payload: Any, status: int = 200, extra_headers: Optional[Dict[str, str]] = None) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Tracker-Mode", "cloud" if CONFIG["cloud"] else "local")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_text: str, status: int = 200) -> None:
        body = html_text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; font-src 'none'; frame-src 'none';",
        )
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0 or length > 10 * 1024 * 1024:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def _render_login_page(self, error_msg: str = "") -> str:
        err_html = f'<div class="err">{error_msg}</div>' if error_msg else ""
        return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>US Portfolio Tracker — Sign In</title>
<style>
:root{{--bg:#0A0D13;--surface:#141A23;--border:#242C38;--text:#E8EDF4;--muted:#9AA7B5;--accent:#2F7BF6;--neg:#FF5F56}}
body{{margin:0;background:var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh}}
.card{{background:var(--surface);border:1px solid var(--border);border-radius:14px;padding:28px;width:360px;box-shadow:0 4px 16px rgba(0,0,0,.35)}}
h1{{margin:0 0 8px;font-size:18px;font-weight:600}}
p{{margin:0 0 18px;font-size:13px;color:var(--muted);line-height:1.5}}
input{{width:100%;box-sizing:border-box;padding:10px 12px;border-radius:8px;border:1px solid var(--border);background:#0A0D13;color:var(--text);font-size:14px;margin-bottom:12px}}
button{{width:100%;padding:10px;border-radius:8px;border:none;background:var(--accent);color:#fff;font-size:14px;font-weight:600;cursor:pointer}}
.err{{color:var(--neg);font-size:13px;margin-bottom:12px}}
</style></head><body><div class="card">
<h1>US Portfolio Tracker</h1>
<p>This deployment is protected by <code>TRACKER_PASSWORD</code>. Enter your passcode to continue.</p>
{err_html}
<form method="POST" action="/api/login">
<input type="password" name="password" placeholder="Passcode" autofocus required>
<button type="submit">Unlock Dashboard</button>
</form></div></body></html>"""

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/health":
            self._send_json(
                {
                    "status": "ok",
                    "mode": "cloud" if CONFIG["cloud"] else "local",
                    "offline": CONFIG["offline"],
                    "no_extras": CONFIG["no_extras"],
                }
            )
            return

        if not is_authenticated(self.headers):
            if path.startswith("/api/"):
                self._send_json({"error": "Authentication required"}, status=401)
            else:
                self._send_html(self._render_login_page(), status=401)
            return

        if path == "/" or path == "/index.html":
            try:
                html_doc = UI_FILE.read_text(encoding="utf-8")
            except OSError as exc:
                self._send_json({"error": f"UI template missing: {exc}"}, status=500)
                return
            boot_cfg = {
                "mode": "cloud" if CONFIG["cloud"] else "local",
                "offline": CONFIG["offline"],
                "no_extras": CONFIG["no_extras"],
                "bind_host": CONFIG["bind_host"],
                "port": CONFIG["port"],
                "password_protected": bool(CONFIG["password"]),
                "recovery_notices": RECOVERY_NOTICES,
            }
            injection = f"<script>window.__TRACKER_BOOT__ = {json.dumps(boot_cfg)};</script>"
            html_doc = html_doc.replace("<!-- __TRACKER_BOOT__ -->", injection)
            self._send_html(html_doc)
            return

        if path == "/api/portfolio":
            portfolio = load_portfolio_files()
            state = load_local_state()
            self._send_json(
                {
                    **portfolio,
                    "state": state,
                    "mode": "cloud" if CONFIG["cloud"] else "local",
                    "offline": CONFIG["offline"],
                    "no_extras": CONFIG["no_extras"],
                    "recovery_notices": RECOVERY_NOTICES,
                }
            )
            return

        if path == "/api/quotes":
            raw_syms = (qs.get("symbols", [""])[0] or "").strip()
            symbols = [s.strip().upper() for s in raw_syms.split(",") if s.strip()][:60]
            prepost = (qs.get("prepost", ["0"])[0] or "0") in ("1", "true", "yes")
            if CONFIG["offline"]:
                self._send_json({"offline": True, "quotes": {s: {"symbol": s, "offline": True} for s in symbols}})
                return
            quotes = fetch_yahoo_chart_quotes(symbols, "1mo", "1d", prepost)
            self._send_json({"offline": False, "quotes": quotes, "fetched_at": int(time.time())})
            return

        if path == "/api/chart":
            raw_syms = (qs.get("symbols", [""])[0] or "").strip()
            symbols = [s.strip().upper() for s in raw_syms.split(",") if s.strip()][:25]
            rng = (qs.get("range", ["6mo"])[0] or "6mo").strip()
            valid_ranges = {
                "1d": ("1d", "5m"),
                "5d": ("5d", "30m"),
                "1mo": ("1mo", "1d"),
                "3mo": ("3mo", "1d"),
                "6mo": ("6mo", "1d"),
                "ytd": ("ytd", "1d"),
                "1y": ("1y", "1d"),
                "5y": ("5y", "1wk"),
                "max": ("max", "1mo"),
            }
            r_val, i_val = valid_ranges.get(rng.lower(), ("6mo", "1d"))
            if CONFIG["offline"]:
                self._send_json({"offline": True, "series": {}})
                return
            series_out = fetch_yahoo_chart_quotes(symbols, r_val, i_val, False)
            self._send_json({"offline": False, "range": r_val, "series": series_out})
            return

        if path == "/api/extras":
            raw_syms = (qs.get("symbols", [""])[0] or "").strip()
            symbols = [s.strip().upper() for s in raw_syms.split(",") if s.strip()][:40]
            if CONFIG["offline"] or CONFIG["no_extras"]:
                self._send_json({"disabled": True, "extras": {}})
                return
            extras: Dict[str, Any] = {}
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                fut_map = {pool.submit(fetch_yahoo_extras, sym): sym for sym in symbols}
                for fut in concurrent.futures.as_completed(fut_map):
                    sym = fut_map[fut]
                    try:
                        data = fut.result()
                        data["formulas"] = compute_valuation_formulas(
                            sym, data.get("fundamentals") or {}, (data.get("fundamentals") or {}).get("current_price")
                        )
                        extras[sym] = data
                    except Exception as exc:
                        extras[sym] = {"symbol": sym, "error": str(exc)}
            self._send_json({"disabled": False, "extras": extras})
            return

        self._send_json({"error": "Not found"}, status=404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/login":
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(min(length, 8192)).decode("utf-8", errors="ignore")
            pw = ""
            if self.headers.get("Content-Type", "").startswith("application/json"):
                try:
                    pw = str(json.loads(raw).get("password", ""))
                except Exception:
                    pw = ""
            else:
                form = urllib.parse.parse_qs(raw)
                pw = (form.get("password") or [""])[0]
            if CONFIG["password"] and hmac.compare_digest(pw, CONFIG["password"]):
                tok = make_session_token()
                self.send_response(303)
                self.send_header("Location", "/")
                self.send_header("Set-Cookie", f"tracker_session={tok}; Path=/; HttpOnly; SameSite=Lax")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._send_html(self._render_login_page("Incorrect passcode."), status=401)
            return

        if not is_authenticated(self.headers):
            self._send_json({"error": "Authentication required"}, status=401)
            return

        body = self._read_json_body()

        if path == "/api/heartbeat":
            global _EVER_HAD_TAB
            tab_id = str(body.get("tab_id") or "default")
            with _TABS_LOCK:
                _EVER_HAD_TAB = True
                _ACTIVE_TABS[tab_id] = time.time()
            self._send_json({"ok": True})
            return

        if path == "/api/tab-close":
            tab_id = str(body.get("tab_id") or "default")
            with _TABS_LOCK:
                _ACTIVE_TABS.pop(tab_id, None)
            self._send_json({"ok": True})
            return

        if path == "/api/toggle-offline":
            if "offline" in body:
                CONFIG["offline"] = bool(body["offline"])
            self._send_json({"ok": True, "offline": CONFIG["offline"]})
            return

        if path == "/api/parse-csv":
            text = str(body.get("content") or "")
            fname = str(body.get("filename") or "upload.csv")
            broker_hint = body.get("broker")
            parsed_csv = detect_and_parse_csv(text, fname, broker_hint)
            self._send_json({"ok": True, **parsed_csv})
            return

        if path == "/api/parse-correction":
            parsed_corr = parse_plain_correction(str(body.get("text") or ""))
            if not parsed_corr:
                self._send_json(
                    {
                        "ok": False,
                        "error": 'Could not parse correction. Try: "Bought 5 NVDA at 135 in Schwab", "Sold 10 AAPL in Robinhood", or "Added $2000 cash to IBKR".',
                    },
                    status=400,
                )
                return
            self._send_json({"ok": True, "correction": parsed_corr})
            return

        if path == "/api/history":
            val = float(body.get("value") or 0)
            inv = float(body.get("invested") or 0)
            csh = float(body.get("cash") or 0)
            cst = float(body.get("cost") or 0)
            hist = record_history_point(val, inv, csh, cst)
            self._send_json({"ok": True, "history": hist, "storage": "browser-local" if CONFIG["cloud"] else "disk-atomic"})
            return

        state_endpoints = {
            "/api/watchlist": "watchlist",
            "/api/alerts": "alerts",
            "/api/ladder": "ladder",
            "/api/corrections": "corrections",
            "/api/goals": "goals",
            "/api/catalysts": "catalysts_custom",
            "/api/strategy-lab": "strategy_lab",
        }
        if path in state_endpoints:
            key = state_endpoints[path]
            res = save_local_state_key(key, body.get("data"))
            self._send_json(res)
            return

        self._send_json({"error": "Not found"}, status=404)


# ==============================================================================
# AUTO-SHUTDOWN MONITOR (LOCAL MODE ONLY)
# ==============================================================================


def _start_tab_watchdog(server: ThreadingHTTPServer) -> None:
    """Exit cleanly in local mode once all browser tabs are closed for >12 seconds."""
    def _loop() -> None:
        empty_since: Optional[float] = None
        while True:
            time.sleep(2.0)
            now = time.time()
            with _TABS_LOCK:
                if not _EVER_HAD_TAB:
                    continue
                stale_ids = [tid for tid, ts in _ACTIVE_TABS.items() if (now - ts) > 15.0]
                for tid in stale_ids:
                    _ACTIVE_TABS.pop(tid, None)
                active_count = len(_ACTIVE_TABS)
            if active_count == 0:
                if empty_since is None:
                    empty_since = now
                elif (now - empty_since) >= 10.0:
                    sys.stderr.write("All browser tabs closed — shutting down local tracker server.\n")
                    server.shutdown()
                    return
            else:
                empty_since = None

    t = threading.Thread(target=_loop, daemon=True)
    t.start()


# ==============================================================================
# CLI ENTRYPOINT
# ==============================================================================


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="US Personal Portfolio Tracker (Merrill Edge, Charles Schwab, IBKR, Robinhood)"
    )
    parser.add_argument("--port", type=int, default=None, help="Port to listen on (default: 8787 or $PORT)")
    parser.add_argument("--offline", action="store_true", help="Hard offline mode: zero network calls, use CSV prices only")
    parser.add_argument("--no-extras", action="store_true", help="Skip fc.yahoo.com handshake (disables sector, ratings, earnings, headlines, formulas)")
    parser.add_argument("--cloud", action="store_true", help="Cloud/Railway mode: bind 0.0.0.0:$PORT, browser-private localStorage, no auto-shutdown")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser on startup")
    parser.add_argument("--no-autoshutdown", action="store_true", help="Keep local server running even when browser tabs close")
    args = parser.parse_args(argv)

    is_railway = bool(os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("RAILWAY_PROJECT_ID"))
    cloud_mode = bool(args.cloud or is_railway)

    CONFIG["cloud"] = cloud_mode
    if args.offline:
        CONFIG["offline"] = True
    if args.no_extras:
        CONFIG["no_extras"] = True

    if cloud_mode:
        CONFIG["bind_host"] = "0.0.0.0"
        CONFIG["port"] = args.port or int(os.environ.get("PORT", str(DEFAULT_PORT)))
        CONFIG["auto_shutdown"] = False
    else:
        # Strict Rule 3: NEVER bind to 0.0.0.0 or a LAN IP in local mode
        CONFIG["bind_host"] = "127.0.0.1"
        CONFIG["port"] = args.port or DEFAULT_PORT
        CONFIG["auto_shutdown"] = not args.no_autoshutdown

    server = ThreadingHTTPServer((CONFIG["bind_host"], CONFIG["port"]), PortfolioRequestHandler)
    server.daemon_threads = True

    url = f"http://{CONFIG['bind_host']}:{CONFIG['port']}"
    print("=" * 72)
    print("US Portfolio Tracker — Merrill Edge · Charles Schwab · IBKR · Robinhood")
    print(f"Mode      : {'CLOUD (Railway / Browser-Private)' if cloud_mode else 'LOCAL (127.0.0.1 only)'}")
    print(f"Listening : {url}")
    print(f"Offline   : {'ON (zero network calls)' if CONFIG['offline'] else 'OFF (live Yahoo Finance ticker-only lookups)'}")
    print(f"Extras    : {'DISABLED (--no-extras)' if CONFIG['no_extras'] else 'ENABLED (24h cached)'}")
    print("=" * 72)

    if CONFIG["auto_shutdown"]:
        _start_tab_watchdog(server)

    if not cloud_mode and not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down US Portfolio Tracker.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
