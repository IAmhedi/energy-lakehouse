"""Tests of the web page. They run the real page without a browser.

docker compose run --rm app python3 -m unittest tests.test_app
"""

import os
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

try:
    import pandas as pd
    import psycopg
    import streamlit
    from streamlit.testing.v1 import AppTest
except ImportError:
    raise unittest.SkipTest("Streamlit is not installed; run these tests in the app container")

from src.app import data

TODAY = date(2026, 12, 30)


def forecast(day, cheap=(1, 2, 3, 13), hours=tuple(range(24)), before_auction=True):
    start = datetime(day.year, day.month, day.day) - timedelta(hours=1)
    return pd.DataFrame({
        "hour_utc": [start + timedelta(hours=i) for i in range(len(hours))],
        "german_date": day,
        "german_hour": hours,
        "predicted_eur_mwh": [-20.0 if h in cheap else 100.0 for h in hours],
        "low_eur_mwh": [-50.0 if h in cheap else 70.0 for h in hours],
        "high_eur_mwh": [10.0 if h in cheap else 130.0 for h in hours],
        "is_predicted_cheapest_4": [h in cheap for h in hours],
        "made_at_utc": datetime(2026, 12, 30, 9),
        "made_before_auction": before_auction,
    })


def past_days():
    """Three days: the model is wrong by 10, 20 and 300, the guess always by 50."""
    parts = []
    for i, error in enumerate((10.0, 20.0, 300.0)):
        day = forecast(date(2026, 12, 1) + timedelta(days=i))[["hour_utc", "german_date", "german_hour"]]
        price = [10.0 if h < 4 else 100.0 for h in range(24)]
        parts.append(day.assign(price_eur_mwh=price, predicted_eur_mwh=[p + error for p in price],
                                low_eur_mwh=[p + error - 15 for p in price], high_eur_mwh=[p + error + 15 for p in price],
                                simple_guess_eur_mwh=[p + 50.0 for p in price]))
    return pd.concat(parts, ignore_index=True)


def scores():
    names = {
        "average of all three, with weather": 20.0, "average of both, with weather": 22.0, "average of both, without weather": 25.0, "half of each": 40.0,
        "same hour yesterday": 45.0, "average of the last 7 days": 50.0, "gradient boosting, with weather": 1.0,
    }
    return pd.DataFrame([
        {"year": year, "model": name, "average_error": error, "price_in_4_hours": 33.0}
        for year in (2025, 2026) for name, error in names.items()
    ])


class Calculations(unittest.TestCase):
    def test_periods(self):
        for cheap, words in (
            ((1, 2, 3, 13), "01:00–04:00 and 13:00–14:00"),
            ((0, 21, 22, 23), "00:00–01:00 and 21:00–00:00"),
            ((12, 13, 14, 15), "12:00–16:00"),
            ((1, 5, 9, 13), "01:00–02:00, 05:00–06:00, 09:00–10:00 and 13:00–14:00"),
        ):
            with self.subTest(cheap):
                self.assertEqual(data.periods(forecast(TODAY, cheap), "is_predicted_cheapest_4"), words)

    def test_repeated_hour_in_october(self):
        self.assertEqual(data.hour_labels(pd.Series([1, 2, 2, 3])), ["01:00", "02:00", "02:00 (2nd)", "03:00"])

    def test_errors_and_picked_hours(self):
        errors = data.daily_errors(past_days())
        self.assertEqual(errors.model.round(6).tolist(), [10, 20, 300])
        self.assertEqual(errors.guess.round(6).tolist(), [50, 50, 50])
        self.assertEqual(data.picked_and_average(past_days()), (10.0, 85.0))
        self.assertAlmostEqual(data.share_in_range(past_days()), 1 / 3)  # only wrong by less than 15 on day one


class Page(unittest.TestCase):
    def open(self, **changes):
        tables = {"forecast": forecast(TODAY + timedelta(1)), "test": past_days(), "scores": scores(), **changes}
        streamlit.cache_data.clear()
        for name, result in (("load", tables), ("german_today", TODAY)):
            patcher = mock.patch.object(data, name, return_value=result)
            patcher.start()
            self.addCleanup(patcher.stop)
        page = AppTest.from_file("/app/src/app/page.py", default_timeout=20).run()
        self.assertFalse(page.exception, page.exception)
        return page

    def text(self, page):
        return "\n".join(e.value for kind in ("subheader", "markdown", "caption", "info", "error") for e in page.get(kind))

    def test_an_ordinary_day(self):
        text = self.text(self.open())
        self.assertIn("Tomorrow: cheapest 01:00–04:00 and 13:00–14:00", text)
        self.assertIn("Thursday, 31 December 2026", text)
        self.assertIn("**−€20/MWh**", text)
        self.assertIn("against €80/MWh for the whole day", text)
        self.assertIn("before the auction that set the real prices", text)
        self.assertIn("50% better than the best simple guess", text)
        self.assertIn("2 of 3 days", text)
        self.assertIn("aims to hold the real price 8 times out of 10", text)
        self.assertIn("range held the real price in 33% of hours", text)
        self.assertIn("worst day was 3 December, with an average error of €300/MWh", text)

    def test_a_late_forecast_says_so(self):
        text = self.text(self.open(forecast=forecast(TODAY + timedelta(1), before_auction=False)))
        self.assertIn("could already be known", text)

    def test_a_forecast_for_today_is_not_called_tomorrow(self):
        text = self.text(self.open(forecast=forecast(TODAY)))
        self.assertIn("Today: cheapest", text)
        self.assertNotIn("Tomorrow", text)

    def test_no_forecast_or_an_old_one(self):
        for name, table in (("none", forecast(TODAY).iloc[:0]), ("old", forecast(TODAY - timedelta(1)))):
            with self.subTest(name):
                text = self.text(self.open(forecast=table))
                self.assertIn("no forecast for tomorrow yet", text)
                self.assertNotIn("cheapest 01:00", text)
                self.assertIn("The honest score", text)  # the rest of the page still works

    def test_choosing_days(self):
        page = self.open()
        self.assertIn("Wednesday, 2 December 2026. On average, our forecast was wrong by **€20/MWh**", self.text(page))
        page.radio[0].set_value("Our worst day").run()
        self.assertIn("wrong by **€300/MWh**, and the best simple guess by €50/MWh", self.text(page))
        page.radio[0].set_value("Choose a date").run()
        page.date_input[0].set_value(date(2026, 12, 1)).run()
        self.assertFalse(page.exception)
        self.assertIn("Tuesday, 1 December 2026. On average, our forecast was wrong by **€10/MWh**", self.text(page))

    def test_never_tested(self):
        self.assertIn("not been tested", self.text(self.open(test=past_days().iloc[:0])))


class Database(unittest.TestCase):
    def test_problems_are_explained(self):
        page = AppTest.from_file("/app/src/app/page.py", default_timeout=20)
        for host, options, message in (
            ("localhost", "", "Is Docker running?"),
            (os.environ.get("PGHOST", ""), "-c search_path=nothing_here", "has not been run yet"),
        ):
            with self.subTest(message), mock.patch.dict(os.environ, PGHOST=host, PGOPTIONS=options):
                streamlit.cache_data.clear()
                page.run()
                self.assertFalse(page.exception)
                self.assertIn(message, page.error[0].value)

    def test_the_page_cannot_change_data(self):
        with psycopg.connect() as connection, self.assertRaises(psycopg.errors.ReadOnlySqlTransaction):
            connection.execute("DELETE FROM price_forecast")


if __name__ == "__main__":
    unittest.main()
