"""Gold tests. The table tests need Spark, and the publishing tests also need PostgreSQL.

docker compose run --rm gold python3 -m unittest
"""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:
    import psycopg
    import pyspark  # noqa: F401
except ImportError:
    raise unittest.SkipTest("PySpark is not installed; run these tests in Docker")

from src.gold import build, calendar, publish
from src.silver import session
from tests.test_bronze import german_time

spark = None

SILVER_SCHEMA = """hour_utc timestamp, price_eur_mwh double, lowest_price_eur_mwh double,
highest_price_eur_mwh double, prices_in_hour int, temperature_c double,
wind_speed_100m_kmh double, radiation_wm2 double, german_date date, german_hour int"""


def setUpModule():
    global spark
    spark = session.create()


def tearDownModule():
    spark.stop()


def default_price(day, hour):
    """A different price for every hour, so a wrong lookup is visible."""
    return day.toordinal() % 1000 + hour / 100


def silver_rows(start, end, price=default_price):
    rows, now = [], datetime(start.year, start.month, start.day, tzinfo=timezone.utc) - timedelta(hours=3)
    while (local := german_time(now)).date() <= end:
        if local.date() >= start:
            p = float(price(local.date(), local.hour))
            rows.append((now.replace(tzinfo=None), p, p, p, 1, 5.0, 20.0, 100.0, local.date(), local.hour))
        now += timedelta(hours=1)
    return rows


FORECAST_SCHEMA = """city string, time_utc timestamp, temperature_c double,
wind_speed_100m_kmh double, radiation_previous_hour_wm2 double"""


def forecast_rows(first, last):
    """Two cities. Every hour gets its own numbers, so a wrong shift is visible."""
    start = datetime(first.year, first.month, first.day)
    return [
        (city, start + timedelta(hours=i), i + extra, 2.0 * i + extra, 3.0 * i + extra)
        for i in range(((last - first).days + 1) * 24)
        for city, extra in (("North", 0.0), ("South", 10.0))
    ]


WIND_SCHEMA = "city string, time_utc timestamp, wind_speed_100m_kmh double"


def wind_rows(forecasts):
    """Two windy places for the same hours, with other numbers than the cities."""
    return [({"North": "Sea", "South": "Coast"}[r[0]], r[1], r[2] + 1000.0) for r in forecasts]


class GoldTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(spark.catalog.clearCache)

    def build(self, rows, forecasts=None, winds=None):
        spark.catalog.clearCache()
        if forecasts is None:
            forecasts = forecast_rows(rows[0][8] - timedelta(2), rows[-1][8] + timedelta(1))
        return build.build(
            spark,
            spark.createDataFrame(rows, SILVER_SCHEMA),
            spark.createDataFrame(forecasts, FORECAST_SCHEMA),
            spark.createDataFrame(winds or wind_rows(forecasts), WIND_SCHEMA),
        )

    def feature_rows(self, rows, day, forecasts=None):
        table = self.build(rows, forecasts)["forecast_features"]
        return table.where(table.german_date == day).orderBy("hour_utc").collect()


class Calendar(unittest.TestCase):
    def test_easter(self):
        for day in ((2019, 4, 21), (2024, 3, 31), (2025, 4, 20), (2026, 4, 5), (2038, 4, 25)):
            self.assertEqual(calendar.easter_sunday(day[0]), date(*day))

    def test_days(self):
        rows = calendar.rows(date(2026, 1, 1), date(2026, 12, 31))
        self.assertEqual(len(rows), 365)
        self.assertEqual(
            [row[0] for row in rows if row[7]],
            [date(2026, *d) for d in ((1, 1), (4, 3), (4, 6), (5, 1), (5, 14), (5, 25), (10, 3), (12, 25), (12, 26))],
        )
        self.assertEqual(
            rows[2], (date(2026, 1, 3), 2026, 1, "January", 6, "Saturday", True, False, None)
        )


class PriceHours(GoldTest):
    def test_ranks_and_flags(self):
        day = date(2026, 6, 10)
        # 13:00 to 16:00 are cheap, and the first two of them cost the same.
        prices = {13: -5, 14: -5, 15: -2, 16: 0, 18: 90, 19: 100, 20: 95, 21: 85}
        rows = silver_rows(day, day, lambda _, hour: prices.get(hour, 50))
        table = {r.german_hour: r for r in self.build(rows)["price_hours"].collect()}
        self.assertEqual([h for h in sorted(table) if table[h].is_cheapest_4], [13, 14, 15, 16])
        self.assertEqual([h for h in sorted(table) if table[h].is_most_expensive_4], [18, 19, 20, 21])
        self.assertEqual([h for h in sorted(table) if table[h].is_below_zero], [13, 14, 15])
        self.assertEqual([table[h].rank_in_day for h in (13, 14, 15, 16, 19)], [1, 2, 3, 4, 24])
        average = sum(prices.get(h, 50) for h in range(24)) / 24
        self.assertAlmostEqual(table[19].difference_from_day_average, 100 - average, places=3)

    def test_clock_change_days(self):
        for day, hours in ((date(2026, 3, 29), 23), (date(2026, 10, 25), 25)):
            with self.subTest(day=day):
                rows = self.build(silver_rows(day, day))["price_hours"].collect()
                self.assertEqual(sorted(r.rank_in_day for r in rows), list(range(1, hours + 1)))
                self.assertEqual(sum(r.is_most_expensive_4 for r in rows), 4)

    def test_incomplete_or_repeated_hours_stop_the_build(self):
        rows = silver_rows(date(2026, 6, 10), date(2026, 6, 11))
        for name, bad in (("missing", rows[:20] + rows[22:]), ("repeated", rows + rows[:1])):
            with self.subTest(name), self.assertRaisesRegex(build.GoldError, "price_hours"):
                self.build(bad)


class ForecastFeatures(GoldTest):
    def test_history(self):
        rows = silver_rows(date(2026, 6, 1), date(2026, 6, 9))
        found = self.feature_rows(rows, date(2026, 6, 8))
        self.assertEqual(len(found), 24)
        noon = found[12]
        yesterday, last_week = date(2026, 6, 7), date(2026, 6, 1)
        self.assertEqual(noon.german_hour, 12)
        self.assertAlmostEqual(noon.same_hour_yesterday, default_price(yesterday, 12), places=3)
        self.assertAlmostEqual(noon.same_hour_last_week, default_price(last_week, 12), places=3)
        self.assertAlmostEqual(noon.yesterday_lowest, default_price(yesterday, 0), places=3)
        self.assertAlmostEqual(noon.yesterday_highest, default_price(yesterday, 23), places=3)
        self.assertAlmostEqual(noon.yesterday_average, default_price(yesterday, 11.5), places=3)
        self.assertEqual((noon.month, noon.weekday, noon.is_weekend, noon.is_holiday), (6, 1, False, False))
        self.assertAlmostEqual(noon.same_hour_2_days_ago, default_price(date(2026, 6, 6), 12), places=3)
        self.assertAlmostEqual(noon.same_hour_week_average, default_price(date(2026, 6, 4), 12), places=3)
        self.assertAlmostEqual(noon.yesterday_last_hour, default_price(yesterday, 23), places=3)
        # The first week has no week of history, so it is left out.
        self.assertEqual(self.feature_rows(rows, date(2026, 6, 7)), [])

    def test_the_next_day_is_ready_to_predict(self):
        # Ordinary, 23-hour and 25-hour days, and a new year.
        for day, hours in (
            (date(2026, 6, 9), 24), (date(2026, 3, 29), 23), (date(2026, 10, 25), 25), (date(2027, 1, 1), 24),
        ):
            with self.subTest(day=day):
                tables = self.build(silver_rows(day - timedelta(8), day - timedelta(1)))
                features = tables["forecast_features"]
                self.assertEqual(features.agg({"german_date": "max"}).first()[0], day)
                rows = features.where(features.german_date == day).orderBy("hour_utc").collect()
                self.assertEqual(len(rows), hours)
                self.assertEqual({r.price_eur_mwh for r in rows}, {None})
                self.assertEqual({r.is_holiday for r in rows}, {day == date(2027, 1, 1)})
                self.assertAlmostEqual(
                    rows[-1].same_hour_yesterday, default_price(day - timedelta(1), 23), places=3)
                # It has the same inputs as when its prices are known later.
                later = self.feature_rows(silver_rows(day - timedelta(8), day), day)
                inputs = lambda found: [tuple(r)[:-1] for r in found]
                self.assertEqual(inputs(rows), inputs(later))
                # The dashboard's calendar does not include it.
                self.assertEqual(tables["calendar"].agg({"german_date": "max"}).first()[0], day - timedelta(1))

    def test_clock_changes(self):
        # The day after 02:00 was skipped, 01:00 stands in for it.
        spring = self.feature_rows(silver_rows(date(2026, 3, 20), date(2026, 3, 30)), date(2026, 3, 30))
        self.assertEqual(len(spring), 24)
        self.assertAlmostEqual(spring[2].same_hour_yesterday, default_price(date(2026, 3, 29), 1), places=3)
        # The day after 02:00 happened twice, the two are averaged.
        rows = silver_rows(date(2026, 10, 15), date(2026, 10, 26))
        twice = [i for i, r in enumerate(rows) if r[8] == date(2026, 10, 25) and r[9] == 2]
        self.assertEqual(len(twice), 2)
        for i, price in zip(twice, (10.0, 30.0)):
            rows[i] = (rows[i][0], price, price, price, *rows[i][4:])
        autumn = self.feature_rows(rows, date(2026, 10, 26))
        self.assertEqual((len(autumn), autumn[2].same_hour_yesterday), (24, 20.0))

    def test_weather_forecasts(self):
        rows = silver_rows(date(2026, 6, 1), date(2026, 6, 9))
        forecasts = forecast_rows(date(2026, 6, 7), date(2026, 6, 10))
        table = {r.hour_utc: r for r in self.build(rows, forecasts)["forecast_features"].collect()}
        weather = lambda hour: tuple(table[hour])[-9:-1]
        # 12:00 UTC on the third day is hour 60 of the forecast, and the cities average +5.
        # Radiation comes from the next timestamp.
        self.assertEqual(weather(datetime(2026, 6, 9, 12)), (65.0, 125.0, 188.0, 1065.0, 41.0, 77.0, 116.0, 1041.0))
        # The day to predict has them too, up to its last hour.
        last = max(table)
        self.assertEqual((last, table[last].price_eur_mwh), (datetime(2026, 6, 10, 21), None))
        self.assertNotIn(None, weather(last))
        # Before the archive starts they are empty, and that is allowed.
        early = self.build(rows, forecast_rows(date(2026, 6, 9), date(2026, 6, 10)))["forecast_features"]
        self.assertEqual(early.where("german_date = '2026-06-08' AND forecast_temperature_c IS NOT NULL").count(), 0)

    def test_missing_forecasts_stop_the_build(self):
        rows = silver_rows(date(2026, 6, 1), date(2026, 6, 9))
        # 24 hours, and one more for radiation, which comes from the next timestamp.
        with self.assertRaisesRegex(build.GoldError, "(?s)24 empty .*forecast_temperature_c\n.*25 empty .*_wm2\n"):
            self.build(rows, [r for r in forecast_rows(date(2026, 6, 1), date(2026, 6, 10))
                              if r[1] < datetime(2026, 6, 9, 22)])

    def test_missing_wind_stops_the_build(self):
        rows, forecasts = silver_rows(date(2026, 6, 1), date(2026, 6, 9)), forecast_rows(date(2026, 6, 1), date(2026, 6, 10))
        winds = [r for r in wind_rows(forecasts) if r[1] < datetime(2026, 6, 9, 22)]
        with self.assertRaisesRegex(build.GoldError, "24 empty values in forecast_wind_in_windy_places_kmh$"):
            self.build(rows, forecasts, winds)

    def test_nothing_from_the_predicted_day_or_later_leaks_in(self):
        day = date(2026, 6, 9)
        start, end = date(2026, 6, 1), date(2026, 6, 11)
        rows = silver_rows(start, end)
        # Change every price and all weather from the predicted day onwards.
        changed = [
            r if r[8] < day else (r[0], 9999.0, 9999.0, 9999.0, 1, -30.0, 200.0, 900.0, r[8], r[9]) for r in rows
        ]
        inputs = lambda found: [{k: v for k, v in r.asDict().items() if k != "price_eur_mwh"} for r in found]
        before, after = self.feature_rows(rows, day), self.feature_rows(changed, day)
        self.assertEqual(inputs(before), inputs(after))
        self.assertEqual({r.price_eur_mwh for r in after}, {9999.0})  # only the answer changed


@unittest.skipUnless(os.environ.get("PGHOST"), "PostgreSQL is not running")
class Publishing(GoldTest):
    """Uses its own PostgreSQL schema, so the real tables are never touched."""

    schema = "gold_test"

    def setUp(self):
        super().setUp()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.query(f"DROP SCHEMA IF EXISTS {self.schema} CASCADE; CREATE SCHEMA {self.schema}")
        self.addCleanup(self.query, f"DROP SCHEMA {self.schema} CASCADE")

    def query(self, text):
        with psycopg.connect() as connection:
            cursor = connection.execute(text)
            return cursor.fetchall() if cursor.description else None

    def contents(self):
        return {t: self.query(f"SELECT * FROM {self.schema}.{t} ORDER BY 1") for t in publish.ORDER}

    def run_command(self):
        errors = io.StringIO()
        with redirect_stderr(errors), redirect_stdout(io.StringIO()):
            code = build.main([
                "--silver-dir", str(self.root / "silver"), "--gold-dir", str(self.root / "gold"),
                "--schema", self.schema,
            ])
        return code, errors.getvalue()

    def save_silver(self, rows):
        table = spark.createDataFrame(rows, SILVER_SCHEMA)
        session.save(table, self.root / "silver" / "price_weather_hourly", ["hour_utc"])
        forecasts = spark.createDataFrame(forecast_rows(date(2026, 5, 30), date(2026, 6, 10)), FORECAST_SCHEMA)
        session.save(forecasts, self.root / "silver" / "weather_forecast_hourly", ["time_utc"])
        winds = spark.createDataFrame(wind_rows(forecast_rows(date(2026, 5, 30), date(2026, 6, 10))), WIND_SCHEMA)
        session.save(winds, self.root / "silver" / "wind_forecast_hourly", ["time_utc"])

    def test_the_whole_command(self):
        code, errors = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("has Silver been built?", errors)

        rows = silver_rows(date(2026, 6, 1), date(2026, 6, 9))
        self.save_silver(rows)
        self.assertEqual(self.run_command(), (0, ""))
        first = self.contents()
        self.assertEqual({t: len(r) for t, r in first.items()},
                         {"calendar": 9, "price_hours": 216, "forecast_features": 72})
        self.assertEqual(self.run_command(), (0, ""))
        self.assertEqual(self.contents(), first)

        # Bad Silver data changes nothing.
        self.save_silver(rows[:50] + rows[60:])
        code, errors = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("nothing was written", errors)
        self.assertEqual(self.contents(), first)

    def test_a_failed_copy_keeps_the_old_tables(self):
        tables = self.build(silver_rows(date(2026, 6, 1), date(2026, 6, 9)))
        publish.publish(tables, self.schema)
        before = self.contents()
        # The calendar copies first and succeeds; the repeated hours then fail.
        broken = {**tables, "price_hours": tables["price_hours"].union(tables["price_hours"])}
        with self.assertRaisesRegex(publish.PublishError, "duplicate key"):
            publish.publish(broken, self.schema)
        self.assertEqual(self.contents(), before)


if __name__ == "__main__":
    unittest.main()
