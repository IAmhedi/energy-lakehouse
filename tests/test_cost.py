"""Tests of the cloud cost estimate. They use the saved prices, not the network.

python -m unittest tests.test_cost
"""

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from src.cost import estimate

NOTE = Path(__file__).resolve().parents[1] / "docs" / "cloud-cost.md"


class Estimate(unittest.TestCase):
    def setUp(self):
        self.saved = json.loads(estimate.SAVED_PRICES.read_text(encoding="utf-8"))

    def test_the_note_shows_exactly_what_the_script_calculates(self):
        note = NOTE.read_text(encoding="utf-8").splitlines()
        for line in estimate.tables(self.saved).splitlines():
            self.assertIn(line, note)
        self.assertIn(self.saved["date"], NOTE.read_text(encoding="utf-8"))

    def test_sums_with_easy_prices(self):
        easy = {"euros_per_dollar": 0.5, "dollars": {name: {"price": 2.0} for name in estimate.METERS}}
        setups = estimate.setups(easy)
        # Every price is 1 euro, so each part is simply its quantity.
        self.assertEqual(setups["Lean"]["Database, always on"], 730 + 32)
        self.assertEqual(setups["Same as today"], {
            "Server, always on": 730, "Disk, 64 GB": 1, "Internet address": 730})
        self.assertEqual(setups["Big-company style"]["Microsoft Fabric F8, always on"], 8 * 730)
        # By hand: 379 s with 2 CPUs and 4 GB, 300 s with 0.25 and 0.5, and 3,600 s with 0.5 and 1.
        self.assertAlmostEqual(sum(estimate.computing()), (758 + 75 + 1800 + 1516 + 150 + 3600) * 365 / 12)

    def test_prices_are_asked_in_dollars_and_must_be_unambiguous(self):
        def answer(*items):
            return mock.patch("urllib.request.urlopen", lambda *_, **__: io.BytesIO(
                json.dumps({"Items": [{"retailPrice": p, "tierMinimumUnits": t} for p, t in items]}).encode()))

        meter = estimate.METERS["files"]
        with answer((0.02, 0), (0.01, 51200)):
            self.assertEqual(estimate.download_price(meter, "USD"), 0.02)
        for items in ((), ((1, 0), (2, 0))):
            with answer(*items), self.assertRaises(ValueError):
                estimate.download_price(meter, "USD")
        self.assertTrue(all(item["price"] > 0 for item in self.saved["dollars"].values()))

    def test_command(self):
        with redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
            self.assertEqual(estimate.main([]), 0)


if __name__ == "__main__":
    unittest.main()
