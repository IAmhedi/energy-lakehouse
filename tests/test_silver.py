"""Silver tests. They need Spark, so run them in Docker; elsewhere they are skipped.

docker compose run --rm spark python3 -m unittest
"""

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

try:
    import pyspark  # noqa: F401
except ImportError:
    raise unittest.SkipTest("PySpark is not installed; run these tests in Docker")

from pyspark.sql import functions as F

from src.bronze import storage
from src.bronze.sources import CITIES, FORECAST_VARIABLES, WIND_VARIABLES, WINDY_PLACES
from src.silver import build, quality, session
from tests.test_bronze import encode, price_payload, weather_payload

spark = None


def setUpModule():
    global spark
    spark = session.create()


def tearDownModule():
    spark.stop()


class SilverTest(unittest.TestCase):
    """Writes small Bronze files, in the real Bronze format, for each test."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.addCleanup(spark.catalog.clearCache)
        self.root = Path(temporary.name)

    def save_bronze(self, start, end, change_prices=None, change_weather=None, cities=tuple(CITIES),
                    weather_end=None, change_forecast=None, change_wind=None):
        prices, weather = price_payload(start, end), weather_payload(start, weather_end or end)
        for city in weather:  # each hour gets its own number, so a wrong shift is visible
            hours = len(city["hourly"]["time"])
            for column in ("temperature_2m", "wind_speed_100m", "shortwave_radiation"):
                city["hourly"][column] = [float(i % 40) for i in range(hours)]
        price_rows, weather_rows = len(prices["data"]), len(weather) * hours
        if change_prices:
            change_prices(prices["data"])
        if change_weather:
            change_weather(weather)
        storage.save(self.root / "bronze/prices" / f"year={start.year}", encode(prices), {"rows": price_rows})
        storage.save(
            self.root / "bronze/weather" / f"year={start.year}",
            encode(weather),
            {"rows": weather_rows, "cities_in_response_order": list(cities)},
        )
        # Forecasts reach one day further, and use other numbers than the real weather.
        forecast = weather_payload(start, end + timedelta(days=1), FORECAST_VARIABLES)
        hours = len(forecast[0]["hourly"]["time"])
        for city in forecast:
            for column in FORECAST_VARIABLES:
                city["hourly"][column] = [float(i % 30 + 1) for i in range(hours)]
        if change_forecast:
            change_forecast(forecast)
        storage.save(
            self.root / "bronze/weather_forecast" / f"year={start.year}",
            encode(forecast),
            {"rows": len(CITIES) * hours, "cities_in_response_order": list(CITIES)},
        )
        wind = weather_payload(start, end + timedelta(days=1), WIND_VARIABLES, WINDY_PLACES)
        for number, place in enumerate(wind):
            place["hourly"][WIND_VARIABLES[0]] = [float(i % 50 + number) for i in range(hours)]
        if change_wind:
            change_wind(wind)
        storage.save(
            self.root / "bronze/wind_forecast" / f"year={start.year}",
            encode(wind),
            {"rows": len(WINDY_PLACES) * hours, "cities_in_response_order": list(WINDY_PLACES)},
        )

    def build(self):
        spark.catalog.clearCache()  # files change between cases, so forget the previous ones
        return build.build(spark, self.root / "bronze")

    def run_command(self):
        """Run the real command line. Returns the exit code and any error text."""
        errors = io.StringIO()
        arguments = ["--bronze-dir", str(self.root / "bronze"), "--silver-dir", str(self.root / "silver")]
        with redirect_stderr(errors), redirect_stdout(io.StringIO()):
            return build.main(arguments), errors.getvalue()

    def saved(self, table):
        return spark.read.format("delta").load(str(self.root / "silver" / table))


class Rules(SilverTest):
    def test_clocks_go_forward(self):
        self.save_bronze(date(2025, 3, 30), date(2025, 3, 30))
        hours = [r.german_hour for r in self.build()["price_weather_hourly"].orderBy("hour_utc").collect()]
        self.assertEqual(hours, [0, 1, *range(3, 24)])

    def test_clocks_go_back_with_15_minute_prices(self):
        self.save_bronze(date(2025, 10, 26), date(2025, 10, 26))
        tables = self.build()
        rows = tables["price_weather_hourly"].orderBy("hour_utc").collect()
        self.assertEqual([r.german_hour for r in rows], [0, 1, 2, 2, *range(3, 24)])
        self.assertEqual(len({r.hour_utc for r in rows}), 25)
        self.assertEqual({r.german_date for r in rows}, {date(2025, 10, 26)})
        self.assertEqual(tables["price_intervals"].count(), 100)

    def test_switch_to_15_minute_prices(self):
        def change(rows):
            rows[23]["values"]["day_ahead_price"] = 80.0  # last hourly price
            for row, price in zip(rows[24:28], (-10.0, 0.0, 20.0, 50.0)):
                row["values"]["day_ahead_price"] = price

        self.save_bronze(date(2025, 9, 30), date(2025, 10, 1), change_prices=change)
        tables = self.build()
        before, after = tables["price_weather_hourly"].orderBy("hour_utc").collect()[23:25]
        summary = lambda r: (r.price_eur_mwh, r.lowest_price_eur_mwh, r.highest_price_eur_mwh, r.prices_in_hour)
        self.assertEqual(summary(before), (80.0, 80.0, 80.0, 1))
        self.assertEqual(summary(after), (15.0, -10.0, 50.0, 4))
        minutes = {r.minutes: r["count"] for r in tables["price_intervals"].groupBy("minutes").count().collect()}
        self.assertEqual(minutes, {60: 24, 15: 96})

    def test_radiation_comes_from_the_next_timestamp(self):
        self.save_bronze(date(2024, 6, 1), date(2024, 6, 1))
        row = self.build()["price_weather_hourly"].where("hour_utc = '2024-06-01 12:00:00'").first()
        self.assertEqual((row.temperature_c, row.wind_speed_100m_kmh, row.radiation_wm2), (12.0, 12.0, 13.0))

    def test_only_the_first_price_hour_lacks_weather(self):
        self.save_bronze(date(2024, 1, 1), date(2024, 1, 2))
        rows = self.build()["price_weather_hourly"].orderBy("hour_utc").collect()
        self.assertEqual(rows[0].hour_utc, datetime(2023, 12, 31, 23))
        self.assertEqual([r.temperature_c is None for r in rows], [True] + [False] * 47)
        self.assertEqual(rows[0].radiation_wm2, 0.0)

    def test_negative_prices_are_kept(self):
        self.save_bronze(
            date(2024, 6, 1), date(2024, 6, 1),
            change_prices=lambda rows: rows[5]["values"].update(day_ahead_price=-500.0),
        )
        self.assertEqual(self.build()["price_weather_hourly"].agg(F.min("price_eur_mwh")).first()[0], -500.0)

    def test_city_names_follow_the_manifest_and_cities_are_averaged(self):
        def change(weather):
            for number, city in enumerate(weather):
                city["hourly"]["temperature_2m"] = [float(number)] * 24

        self.save_bronze(date(2024, 6, 1), date(2024, 6, 1), change_weather=change)
        tables = self.build()
        found = {(r.city, r.temperature_c) for r in tables["weather_hourly"].collect()}
        self.assertEqual(found, {(city, float(i)) for i, city in enumerate(CITIES)})
        self.assertEqual(tables["price_weather_hourly"].where("hour_utc = '2024-06-01'").first().temperature_c, 2.0)


    def test_year_and_month_files_are_read_together(self):
        def add_month_file(day):
            body = price_payload(day, day)
            storage.save(self.root / "bronze/prices/year=2025/month=06", encode(body), {"rows": len(body["data"])})

        self.save_bronze(date(2025, 6, 5), date(2025, 6, 5), weather_end=date(2025, 6, 6))
        add_month_file(date(2025, 6, 6))
        rows = self.build()["price_weather_hourly"].collect()
        self.assertEqual(len(rows), 48)
        self.assertEqual({r.german_date for r in rows}, {date(2025, 6, 5), date(2025, 6, 6)})
        for day, reason in ((date(2025, 6, 7), "do not cover every minute"), (date(2025, 6, 5), "repeated")):
            with self.subTest(reason), self.assertRaisesRegex(build.SilverError, reason):
                add_month_file(day)
                self.build()
        (self.root / "bronze/prices/year=2025/month=06/response.json.gz").write_bytes(b"broken")
        with self.assertRaisesRegex(build.SilverError, "damaged"):
            self.build()

    def test_forecasts_are_kept_apart_from_real_weather(self):
        self.save_bronze(date(2025, 6, 5), date(2025, 6, 5))
        tables = self.build()
        noon = lambda t: tables[t].where("time_utc = '2025-06-05 12:00:00' AND city = 'Berlin'").first()
        self.assertEqual(noon("weather_hourly").temperature_c, 12.0)
        self.assertEqual(tuple(noon("weather_forecast_hourly"))[2:], (13.0, 13.0, 13.0))
        self.assertEqual(tables["weather_hourly"].count(), 24 * 5)
        self.assertEqual(tables["weather_forecast_hourly"].count(), 48 * 5)

    def test_wind_in_the_windy_places(self):
        self.save_bronze(date(2025, 6, 5), date(2025, 6, 5))
        wind = self.build()["wind_forecast_hourly"]
        self.assertEqual(wind.columns, ["city", "time_utc", "wind_speed_100m_kmh"])
        self.assertEqual(wind.count(), 48 * 7)
        found = {r.city: r.wind_speed_100m_kmh for r in wind.where("time_utc = '2025-06-05 12:00:00'").collect()}
        self.assertEqual(found, {place: 12.0 + i for i, place in enumerate(WINDY_PLACES)})


class Failures(SilverTest):
    day = (date(2025, 10, 5), date(2025, 10, 5))

    def test_bad_prices_stop_the_build(self):
        cases = {
            "missing hour": (lambda rows: rows.__delitem__(slice(8, 12)), "do not cover every minute"),
            "missing quarter": (lambda rows: rows.pop(9), "neither 1 nor 4"),
            "duplicate": (lambda rows: rows.insert(9, rows[9]), "repeated"),
            "null": (lambda rows: rows[9]["values"].update(day_ahead_price=None), "1 empty values"),
            "wrong unit": (lambda rows: rows[9]["values"].update(day_ahead_price=90000.0), "outside"),
            "lost rows": (lambda rows: rows.__delitem__(slice(-4, None)), "but Bronze has 96"),
        }
        for name, (change, reason) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(build.SilverError, reason):
                self.save_bronze(*self.day, change_prices=change)
                self.build()

    def test_bad_weather_stops_the_build(self):
        def lose_hour(weather):
            for column in weather[1]["hourly"].values():
                del column[7]

        def repeat_hour(weather):
            weather[1]["hourly"]["time"][7] = weather[1]["hourly"]["time"][6]

        cases = {
            "missing hour": (lose_hour, "city hours are missing"),
            "duplicate": (repeat_hour, "repeated or unnamed"),
            "missing city": (lambda w: w.pop(), "4 cities, expected 5"),
            "null": (lambda w: w[0]["hourly"]["temperature_2m"].__setitem__(3, None), "1 empty values"),
            "wrong unit": (lambda w: w[0]["hourly"]["temperature_2m"].__setitem__(3, 290.0), "outside"),
        }
        for name, (change, reason) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(build.SilverError, reason):
                self.save_bronze(*self.day, change_weather=change)
                self.build()

    def test_bad_forecasts_stop_the_build(self):
        self.save_bronze(
            *self.day, change_forecast=lambda w: w[0]["hourly"]["wind_speed_100m_previous_day2"].__setitem__(3, None))
        with self.assertRaisesRegex(build.SilverError, "weather_forecast_hourly: 1 empty values"):
            self.build()

    def test_bad_wind_stops_the_build(self):
        cases = {
            "null": (lambda w: w[0]["hourly"][WIND_VARIABLES[0]].__setitem__(3, None), "1 empty values"),
            "missing place": (lambda w: w.pop(), "6 cities, expected 7"),
        }
        for name, (change, reason) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(build.SilverError, f"wind_forecast_hourly: .*{reason}"):
                self.save_bronze(*self.day, change_wind=change)
                self.build()

    def test_old_weather_stops_the_build(self):
        # Weather for the newest day is allowed to be missing, but not for longer.
        self.save_bronze(date(2025, 6, 5), date(2025, 6, 6), weather_end=date(2025, 6, 5))
        rows = self.build()["price_weather_hourly"].orderBy("hour_utc").collect()
        self.assertEqual(len(rows), 48)
        # German days start at 22:00 UTC, and radiation stops one hour earlier.
        self.assertEqual([r.temperature_c is None for r in rows], [True] * 2 + [False] * 24 + [True] * 22)
        self.assertEqual([r.radiation_wm2 is None for r in rows], [True] + [False] * 24 + [True] * 23)
        self.save_bronze(date(2025, 6, 5), date(2025, 6, 7), weather_end=date(2025, 6, 5))
        with self.assertRaisesRegex(build.SilverError, "refresh both Bronze sources"):
            self.build()

    def test_missing_or_damaged_bronze(self):
        self.assertIn("run Bronze first", self.run_command()[1])
        self.save_bronze(date(2023, 1, 1), date(2023, 1, 1))
        self.save_bronze(date(2025, 1, 1), date(2025, 1, 1))
        self.assertIn("year is missing", self.run_command()[1])
        self.save_bronze(date(2024, 1, 1), date(2024, 1, 1))
        (self.root / "bronze/prices/year=2024/response.json.gz").write_bytes(b"broken")
        code, errors = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("damaged", errors)


class Writing(SilverTest):
    def contents(self):
        return {name: sorted(map(tuple, self.saved(name).collect()), key=str) for name in build.SORT_BY}

    def test_running_twice_gives_the_same_tables(self):
        self.save_bronze(date(2025, 9, 30), date(2025, 10, 1))
        self.assertEqual(self.run_command(), (0, ""))
        first = self.contents()
        self.assertEqual(self.run_command(), (0, ""))
        self.assertEqual(self.contents(), first)

    def test_a_failed_run_keeps_the_old_tables(self):
        self.save_bronze(date(2025, 10, 5), date(2025, 10, 5))
        self.run_command()
        before = self.contents()
        with mock.patch.object(quality, "check_joined", return_value=["something is wrong"]):
            code, errors = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("something is wrong", errors)
        self.assertEqual(self.contents(), before)


if __name__ == "__main__":
    unittest.main()
