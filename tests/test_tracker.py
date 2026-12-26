#!/usr/bin/env python3
"""Automated verification suite for US Portfolio Tracker."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tracker  # noqa: E402


class TestBrokerParsers(unittest.TestCase):
    def test_merrill_edge_parser(self) -> None:
        text = (ROOT / "demo_data" / "demo_ml_holdings.csv").read_text(encoding="utf-8")
        res = tracker.detect_and_parse_csv(text, "demo_ml_holdings.csv")
        self.assertEqual(res["broker"], "Merrill Edge")
        self.assertEqual(res["as_of"], "2026-08-10")
        self.assertEqual(len(res["lots"]), 4)
        self.assertEqual(len(res["cash"]), 2)
        self.assertAlmostEqual(sum(l["cost_basis"] for l in res["lots"]), 27920.0, places=2)
        self.assertAlmostEqual(sum(l["csv_value"] for l in res["lots"]), 31105.0, places=2)
        self.assertAlmostEqual(sum(c["amount"] for c in res["cash"]), 3650.0, places=2)
        joint_lots = [l for l in res["lots"] if l["is_joint"]]
        self.assertEqual(len(joint_lots), 2)
        self.assertEqual(joint_lots[0]["owners"], ["Primary", "Partner"])

    def test_charles_schwab_parser(self) -> None:
        text = (ROOT / "demo_data" / "demo_schwab_holdings.csv").read_text(encoding="utf-8")
        res = tracker.detect_and_parse_csv(text, "demo_schwab_holdings.csv")
        self.assertEqual(res["broker"], "Charles Schwab")
        self.assertEqual(res["as_of"], "2026-08-10")
        self.assertEqual(len(res["lots"]), 5)
        self.assertEqual(len(res["cash"]), 2)
        self.assertAlmostEqual(sum(l["cost_basis"] for l in res["lots"]), 23835.0, places=2)
        self.assertAlmostEqual(sum(l["csv_value"] for l in res["lots"]), 27660.0, places=2)
        self.assertAlmostEqual(sum(c["amount"] for c in res["cash"]), 3950.0, places=2)
        roth_lots = [l for l in res["lots"] if "Roth" in l["account_type"]]
        self.assertEqual(len(roth_lots), 2)
        self.assertEqual(roth_lots[0]["tax_status"], "Tax-Advantaged")

    def test_ibkr_activity_statement_parser(self) -> None:
        text = (ROOT / "demo_data" / "demo_ibkr_holdings.csv").read_text(encoding="utf-8")
        res = tracker.detect_and_parse_csv(text, "demo_ibkr_holdings.csv")
        self.assertEqual(res["broker"], "IBKR")
        self.assertEqual(res["as_of"], "2026-08-10")
        self.assertEqual(len(res["lots"]), 4)
        self.assertEqual(len(res["cash"]), 1)
        syms = {l["symbol"] for l in res["lots"]}
        self.assertIn("BRK-B", syms)  # BRK B normalized to BRK-B
        self.assertAlmostEqual(sum(l["cost_basis"] for l in res["lots"]), 16150.0, places=2)
        self.assertAlmostEqual(sum(l["csv_value"] for l in res["lots"]), 18560.0, places=2)
        self.assertAlmostEqual(res["cash"][0]["amount"], 4200.0, places=2)

    def test_robinhood_parser(self) -> None:
        text = (ROOT / "demo_data" / "demo_robinhood_holdings.csv").read_text(encoding="utf-8")
        res = tracker.detect_and_parse_csv(text, "demo_robinhood_holdings.csv")
        self.assertEqual(res["broker"], "Robinhood")
        self.assertEqual(res["as_of"], "2026-08-10")
        self.assertEqual(len(res["lots"]), 5)
        self.assertEqual(len(res["cash"]), 1)
        syms = {l["symbol"] for l in res["lots"]}
        self.assertIn("BTC-USD", syms)
        self.assertIn("ETH-USD", syms)
        self.assertAlmostEqual(sum(l["cost_basis"] for l in res["lots"]), 14800.0, places=2)
        self.assertAlmostEqual(sum(l["csv_value"] for l in res["lots"]), 15540.0, places=2)
        self.assertAlmostEqual(res["cash"][0]["amount"], 1150.0, places=2)

    def test_combined_demo_totals(self) -> None:
        old_cloud = tracker.CONFIG["cloud"]
        tracker.CONFIG["cloud"] = True  # force demo_data load
        try:
            pf = tracker.load_portfolio_files()
        finally:
            tracker.CONFIG["cloud"] = old_cloud
        self.assertTrue(pf["using_demo"])
        self.assertEqual(len(pf["lots"]), 18)
        self.assertEqual(len(pf["accounts"]), 7)
        inv_cost = sum(l["cost_basis"] for l in pf["lots"])
        inv_val = sum(l["csv_value"] for l in pf["lots"])
        cash = sum(a["cash"] for a in pf["accounts"])
        self.assertAlmostEqual(inv_cost, 82705.0, places=2)
        self.assertAlmostEqual(inv_val, 92865.0, places=2)
        self.assertAlmostEqual(cash, 12950.0, places=2)
        self.assertAlmostEqual(inv_val + cash, 105815.0, places=2)
        self.assertAlmostEqual(inv_val - inv_cost, 10160.0, places=2)


class TestCorrectionsAndPersistence(unittest.TestCase):
    def test_plain_english_corrections(self) -> None:
        c_buy = tracker.parse_plain_correction("Bought 5 NVDA at 135 in Schwab")
        self.assertIsNotNone(c_buy)
        self.assertEqual(c_buy["kind"], "buy")
        self.assertEqual(c_buy["symbol"], "NVDA")
        self.assertEqual(c_buy["quantity"], 5.0)
        self.assertEqual(c_buy["price"], 135.0)

        c_cash = tracker.parse_plain_correction("Added $2,000 cash to IBKR")
        self.assertIsNotNone(c_cash)
        self.assertEqual(c_cash["kind"], "cash")
        self.assertEqual(c_cash["delta_cash"], 2000.0)

        c_sell = tracker.parse_plain_correction("Sold 10 AAPL in Robinhood")
        self.assertIsNotNone(c_sell)
        self.assertEqual(c_sell["kind"], "sell")
        self.assertEqual(c_sell["quantity"], 10.0)

    def test_atomic_write_and_backup_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "history.json"
            tracker.atomic_write_json(p, [{"date": "2026-08-09", "value": 100000}])
            tracker.atomic_write_json(p, [{"date": "2026-08-10", "value": 105000}])
            # Backup should exist from second write
            bak = p.with_suffix(".json.bak")
            self.assertTrue(bak.exists())
            # Corrupt primary file
            p.write_text("{CORRUPT JSON!!!", encoding="utf-8")
            recovered = tracker.safe_read_json(p, [])
            self.assertEqual(len(recovered), 1)
            self.assertEqual(recovered[0]["date"], "2026-08-09")


class TestFormulasAndPrivacy(unittest.TestCase):
    def test_valuation_formulas_never_guess(self) -> None:
        empty = tracker.compute_valuation_formulas("XYZ", {}, 100.0)
        self.assertIsNone(empty["graham"])
        self.assertIsNone(empty["peg"])
        self.assertIsNone(empty["dcf"])
        self.assertIsNone(empty["altman_z"])

        sample = tracker.compute_valuation_formulas(
            "AAPL",
            {
                "trailing_eps": 8.0,
                "book_value": 10.0,
                "peg_ratio": 2.1,
                "enterprise_value": 3000e9,
                "ebitda": 150e9,
                "roe": 1.2,
                "roa": 0.25,
                "operating_cashflow": 120e9,
                "net_income": 100e9,
                "current_ratio": 1.1,
                "operating_margins": 0.31,
                "free_cashflow": 100e9,
                "shares_outstanding": 15e9,
                "revenue_growth": 0.08,
                "total_revenue": 400e9,
                "total_cash": 60e9,
                "total_debt": 100e9,
            },
            200.0,
        )
        self.assertAlmostEqual(sample["graham"], round((22.5 * 8.0 * 10.0) ** 0.5, 2), places=2)
        self.assertEqual(sample["peg"], 2.1)
        self.assertIsNotNone(sample["dcf"])
        self.assertGreater(sample["dcf"], 0)
        self.assertIsNotNone(sample["rule_of_40"])
        self.assertIsNone(sample["altman_z"])

    def test_zero_external_resources_in_html(self) -> None:
        html = (ROOT / "ui" / "dashboard.html").read_text(encoding="utf-8")
        self.assertNotIn("https://", html)
        self.assertNotIn("http://", html)
        self.assertNotIn("fonts.googleapis.com", html)
        self.assertNotIn("cdn.jsdelivr.net", html)
        self.assertNotIn("unpkg.com", html)

    def test_offline_mode_makes_zero_network_calls(self) -> None:
        old_offline = tracker.CONFIG["offline"]
        tracker.CONFIG["offline"] = True
        try:
            q = tracker.fetch_yahoo_chart_quotes("AAPL")
            ex = tracker.fetch_yahoo_extras("AAPL")
            self.assertTrue(q.get("offline"))
            self.assertTrue(ex.get("disabled"))
        finally:
            tracker.CONFIG["offline"] = old_offline


class TestHttpServerEndpoints(unittest.TestCase):
    def test_health_and_offline_endpoints(self) -> None:
        old_off = tracker.CONFIG["offline"]
        old_cloud = tracker.CONFIG["cloud"]
        tracker.CONFIG["offline"] = True
        tracker.CONFIG["cloud"] = True
        server = tracker.ThreadingHTTPServer(("127.0.0.1", 0), tracker.PortfolioRequestHandler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as r:
                h = json.loads(r.read().decode())
                self.assertEqual(h["status"], "ok")
                self.assertTrue(h["offline"])
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
                body = r.read().decode()
                self.assertIn("US Portfolio Tracker", body)
                self.assertIn("window.__TRACKER_BOOT__", body)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/portfolio", timeout=5) as r:
                pf = json.loads(r.read().decode())
                self.assertEqual(len(pf["lots"]), 18)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/quotes?symbols=AAPL,VOO", timeout=5) as r:
                qd = json.loads(r.read().decode())
                self.assertTrue(qd["offline"])
        finally:
            server.shutdown()
            server.server_close()
            tracker.CONFIG["offline"] = old_off
            tracker.CONFIG["cloud"] = old_cloud


if __name__ == "__main__":
    unittest.main(verbosity=2)
