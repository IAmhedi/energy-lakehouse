"""Forecast tests. The publishing test also needs PostgreSQL.

docker compose run --rm forecast python3 -m unittest tests.test_forecast
"""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

try:
    import numpy as np
    import pandas as pd
    import psycopg
    import sklearn  # noqa: F401
except ImportError:
    raise unittest.SkipTest("scikit-learn is not installed; run these tests in the forecast container")

from src.forecast import chronos_model, evaluate, models, predict, store


def feature_rows(start, end, next_day=True):
    """Hourly rows like Gold's, with random inputs and an answer that follows a simple rule."""
    days = pd.date_range(start, end, freq="D")
    random = np.random.default_rng(1)
    rows = pd.DataFrame({"german_date": days.repeat(24), "german_hour": np.tile(range(24), len(days))})
    # German winter time is enough here: Gold's own tests cover the clock changes.
    rows.insert(0, "hour_utc", (rows.german_date + pd.to_timedelta(rows.german_hour - 1, "h")).dt.tz_localize("UTC"))
    rows["month"], rows["weekday"] = rows.german_date.dt.month, rows.german_date.dt.day_of_week + 1
    rows["is_weekend"], rows["is_holiday"] = rows.weekday >= 6, False
    for name in models.PRICES:
        rows[name] = random.uniform(0, 200, len(rows)).round(2)
    for name in models.WEATHER:
        rows[name] = random.uniform(0, 60, len(rows)).round(1)
        rows.loc[rows.german_date < "2024-02-01", name] = np.nan  # before the archive starts
    rows["price_eur_mwh"] = rows.same_hour_yesterday * 0.5 + rows.german_hour - 30.0 * rows.is_weekend
    rows["price_eur_mwh"] -= rows.forecast_wind_speed_100m_kmh.fillna(30.0)
    if next_day:
        rows.loc[rows.german_date == days[-1], "price_eur_mwh"] = np.nan
    return rows


def fake_chronos(rows, first_day):
    """A quick stand-in, because the real model takes about a second per day. It never sees the answers either."""
    guess = rows.same_hour_yesterday * 0.5 + rows.german_hour - 30.0
    return rows.assign(**{chronos_model.COLUMN: guess.where(rows.german_date >= first_day)})


class Scores(unittest.TestCase):
    def test_known_answer(self):
        real = pd.DataFrame({
            "hour_utc": range(12),
            "german_date": pd.to_datetime(["2026-01-01"] * 6 + ["2026-01-02"] * 6),
            "price_eur_mwh": [1.0, 2, 3, 4, 5, 6, 10, 10, 10, 10, 10, 90],
        })
        # Day 1: picks hours 2 to 5 instead of 0 to 3. Day 2: all equal, so the first four count.
        predicted = pd.Series([9.0, 8, 3, 4, 5, 6, 10, 10, 10, 10, 10, 10])
        self.assertEqual(evaluate.score(real, predicted), {
            "average_error": round((8 + 6 + 80) / 12, 2),
            "price_in_4_hours": (4.5 + 10) / 2,
            "best_possible_price": (2.5 + 10) / 2,
            "right_hours_of_4": 3.0,
            "days": 2,
        })


class Chronos(unittest.TestCase):
    """The only tests that run the real Chronos."""

    def rows(self):
        rows = feature_rows("2025-09-01", "2025-12-10", next_day=False)
        return rows.assign(price_eur_mwh=100 + 50 * np.sin(rows.german_hour / 24 * 2 * np.pi))  # the same every day

    def test_it_continues_a_pattern_and_never_sees_the_day_or_later(self):
        rows, days = self.rows(), ["2025-12-08", "2025-12-09", "2025-12-10"]
        before = chronos_model.add_chronos(rows, pd.Timestamp(days[0]))
        found = before[before.german_date >= days[0]]
        self.assertTrue(before[chronos_model.COLUMN][before.german_date < days[0]].isna().all())
        self.assertLess((found[chronos_model.COLUMN] - found.price_eur_mwh).abs().mean(), 5)

        changed = rows.copy()
        changed.loc[changed.german_date >= days[1], "price_eur_mwh"] = 900.0
        after = chronos_model.add_chronos(changed, pd.Timestamp(days[0]))
        difference = (after[chronos_model.COLUMN] - before[chronos_model.COLUMN]).abs().groupby(rows.german_date).max()
        self.assertLess(difference[days[0]], 0.01)
        self.assertLess(difference[days[1]], 0.01)
        self.assertGreater(difference[days[2]], 10)  # the check can fail: the day after does see the change

    def test_what_it_may_see(self):
        rows = self.rows()
        day = pd.Timestamp("2025-12-09")
        for hours in (23, 24, 25):  # 23 and 25 when the clocks change
            with self.subTest(hours=hours):
                one_day = rows[rows.german_date == day]
                short = pd.concat([rows[rows.german_date < day], one_day[:hours], one_day[:max(0, hours - 24)], rows[rows.german_date > day]])
                asked = chronos_model.question(short, day)
                self.assertEqual(asked["target"].tolist(), rows[rows.german_date < day].price_eur_mwh[-2048:].astype("float32").tolist())
                self.assertEqual(set(asked["future_covariates"]), set(chronos_model.KNOWN_AHEAD))
                for name, values in asked["future_covariates"].items():
                    self.assertEqual(len(values), 25)
                    self.assertEqual(len(asked["past_covariates"][name]), len(asked["target"]))
                wind = one_day.forecast_wind_speed_100m_kmh.astype("float32").tolist()
                expected = {23: wind[:23] + [wind[22]] * 2, 24: wind + [wind[23]], 25: wind + [wind[0]]}[hours]
                self.assertEqual(asked["future_covariates"]["forecast_wind_speed_100m_kmh"].tolist(), expected)


class Models(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(chronos_model, "add_chronos", fake_chronos)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_models_learn_a_rule_the_guesses_cannot(self):
        rows = feature_rows("2024-01-01", "2026-02-28", next_day=False)
        predictions = evaluate.backtest(rows, 2026)
        self.assertEqual(set(predictions), {*models.GUESSES} | {
            f"{name}, {weather}" for weather in ("with weather", "without weather")
            for name in ("linear regression", "gradient boosting", "average of both")}
            | {"Chronos, with weather", "average of all three, with weather"} | {*evaluate.RANGE})
        np.testing.assert_allclose(predictions["average of all three, with weather"], predictions[[
            "linear regression, with weather", "gradient boosting, with weather", "Chronos, with weather"]].mean(axis=1))
        predictions = predictions.drop(columns=evaluate.RANGE)
        real = rows.loc[predictions.index]
        self.assertEqual(real.german_date.nunique(), 59)
        errors = {name: evaluate.score(real, predictions[name])["average_error"] for name in predictions}
        self.assertLess(errors["linear regression, with weather"], 1)
        self.assertLess(errors["gradient boosting, with weather"], 6)
        # Wind moves these prices by up to 30 either way, which only the weather models can know.
        self.assertGreater(errors["average of both, without weather"], 10)
        self.assertGreater(min(errors[name] for name in models.GUESSES), 20)

    def test_the_test_never_learns_from_the_month_it_predicts_or_later(self):
        rows = feature_rows("2024-01-01", "2026-02-28", next_day=False)
        changed = rows.copy()
        changed.loc[changed.german_date >= "2026-02-01", "price_eur_mwh"] = 9999.0
        before, after = evaluate.backtest(rows, 2026), evaluate.backtest(changed, 2026)
        pd.testing.assert_frame_equal(before, after)
        # The check above can fail: January's answers do change February's predictions.
        changed = rows.copy()
        changed.loc[changed.german_date.dt.strftime("%Y-%m") == "2026-01", "price_eur_mwh"] = 9999.0
        after, february = evaluate.backtest(changed, 2026), rows.german_date >= "2026-02-01"
        self.assertFalse(before[february.loc[before.index]].equals(after[february.loc[before.index]]))

    def test_training_uses_the_two_years_before(self):
        rows = feature_rows("2023-01-01", "2026-03-10", next_day=False)
        used = models.training_rows(rows, pd.Timestamp("2026-03-01")).german_date
        self.assertEqual((used.min(), used.max()), (pd.Timestamp("2024-03-01"), pd.Timestamp("2026-02-28")))

    def test_the_range_comes_from_recent_errors_at_about_the_same_hour(self):
        past = feature_rows("2025-01-01", "2025-12-31", next_day=False)
        new = feature_rows("2026-01-01", "2026-01-01", next_day=False)
        # We were always right, except in the last 60 days: 10 to 30 too low at noon, 5 too high at midnight.
        asked = []

        def predict_all(earlier, recent, weather):
            asked.append((earlier.german_date.max(), recent.german_date.min(), "price_eur_mwh" in recent))
            error = recent.german_hour.map({12: 20.0, 0: -5.0}).fillna(0.0)
            error += recent.german_date.dt.day.mod(3).sub(1) * 10.0 * (recent.german_hour == 12)
            return {models.CHOSEN: past.price_eur_mwh.loc[recent.index] - error}

        with mock.patch.object(models, "predict_all", predict_all):
            found = models.price_range(past, new, pd.Series(100.0, new.index)).set_axis(new.german_hour)
        self.assertEqual(asked, [(pd.Timestamp("2025-11-01"), pd.Timestamp("2025-11-02"), False)])
        for hour, low, high in ((5, 100, 100), (11, 100, 130), (12, 100, 130), (13, 100, 130), (23, 95, 100), (1, 95, 100)):
            with self.subTest(hour=hour):
                self.assertEqual(tuple(found.loc[hour]), (low, high))

    def test_the_range_holds_8_of_10_prices(self):
        rows = feature_rows("2024-01-01", "2026-02-28", next_day=False)
        rows["price_eur_mwh"] += np.random.default_rng(2).normal(0, 20, len(rows))
        found = evaluate.backtest(rows, 2026)
        inside = rows.price_eur_mwh.loc[found.index].between(found.low_eur_mwh, found.high_eur_mwh).mean()
        self.assertAlmostEqual(inside, 0.8, delta=0.05)


class Predicting(unittest.TestCase):
    schema = "forecast_test"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.gold = Path(temporary.name)
        self.now = datetime(2026, 1, 14, 9, tzinfo=timezone.utc)
        for patcher in (mock.patch.object(predict, "utc_now", lambda: self.now),
                        mock.patch.object(chronos_model, "add_chronos", fake_chronos)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def save_features(self, rows):
        store.save(self.gold, "forecast_features", rows, "overwrite")

    def run_command(self, command=predict, *options):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = command.main(["--gold-dir", str(self.gold), "--schema", self.schema, *options])
        return code, output.getvalue(), errors.getvalue()

    def test_auction_time_follows_german_clocks(self):
        for day, utc_hour in ((date(2026, 1, 15), 11), (date(2026, 7, 15), 10)):
            self.assertEqual(
                predict.auction_closes(day).astimezone(timezone.utc).replace(tzinfo=None),
                datetime(day.year, day.month, day.day - 1, utc_hour),
            )

    def test_problems_are_reported(self):
        self.assertIn("run Gold first", self.run_command()[2])
        self.save_features(feature_rows("2024-01-01", "2026-01-15", next_day=False))
        self.assertIn("exactly one day", self.run_command()[2])
        self.save_features(feature_rows("2024-06-01", "2026-01-15"))
        code, _, errors = self.run_command()
        self.assertEqual(code, 1)
        self.assertIn("needs 2 years", errors)
        self.assertIsNone(store.read(self.gold, "price_forecast"))

    @unittest.skipUnless(os.environ.get("PGHOST"), "PostgreSQL is not running")
    def test_forecasts_are_saved_and_never_rewritten(self):
        self.query(f"DROP SCHEMA IF EXISTS {self.schema} CASCADE; CREATE SCHEMA {self.schema}")
        self.addCleanup(self.query, f"DROP SCHEMA {self.schema} CASCADE")
        select = f"SELECT * FROM {self.schema}.price_forecast ORDER BY hour_utc"

        self.save_features(feature_rows("2024-01-01", "2026-01-15"))
        code, output, errors = self.run_command()
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("Forecast for 2026-01-15", output)
        self.assertNotIn("NOTE", output)
        first = self.query(select)
        self.assertEqual(len(first), 24)
        self.assertEqual(first[0][:3], (datetime(2026, 1, 14, 23), date(2026, 1, 15), 0))
        self.assertTrue(all(low <= predicted <= high for _, _, _, predicted, low, high, *_ in first))
        cheapest = {r[2] for r in sorted(first, key=lambda r: (r[3], r[0]))[:4]}
        self.assertEqual({r[2] for r in first if r[7]}, cheapest)
        self.assertEqual({r[8:] for r in first}, {(models.CHOSEN, datetime(2026, 1, 14, 9), True)})

        # Later the same day, with other inputs: the first forecast stays.
        self.now = datetime(2026, 1, 14, 15, tzinfo=timezone.utc)
        changed = feature_rows("2024-01-01", "2026-01-15")
        changed["same_hour_yesterday"] += 50
        self.save_features(changed)
        code, output, _ = self.run_command()
        self.assertEqual(code, 0)
        self.assertIn("already has a forecast", output)
        self.assertEqual(self.query(select), first)

        # A saved forecast is still shown when it is too late for a new one.
        self.assertEqual(self.run_command(predict, "--only-before-auction")[0], 0)

        # The daily run skips the next day once its auction has closed, from noon in Germany.
        self.save_features(feature_rows("2024-01-01", "2026-01-16"))
        self.now = datetime(2026, 1, 15, 11, tzinfo=timezone.utc)
        code, output, _ = self.run_command(predict, "--only-before-auction")
        self.assertEqual(code, predict.AUCTION_IS_OVER)
        self.assertIn("Too late", output)
        # Airflow knows this exit code as "skipped".
        plan = Path(__file__).resolve().parents[1] / "dags" / "daily.py"
        self.assertIn(f"AUCTION_IS_OVER = {code} ", plan.read_text(encoding="utf-8"))
        self.assertEqual(self.query(select), first)

        # By hand, the next day is added, and marked as made too late.
        self.now = datetime(2026, 1, 15, 15, tzinfo=timezone.utc)
        code, output, _ = self.run_command()
        self.assertIn("NOTE: made after the auction", output)
        both = self.query(select)
        self.assertEqual((len(both), both[:24]), (48, first))
        self.assertEqual({r[10] for r in both[24:]}, {False})

        # One minute before noon is still in time.
        self.now = datetime(2026, 1, 16, 10, 59, tzinfo=timezone.utc)
        self.save_features(feature_rows("2024-01-01", "2026-01-17"))
        self.assertEqual(self.run_command(predict, "--only-before-auction")[0], 0)
        self.assertEqual(self.query(select.replace("*", "bool_and(made_before_auction)").split(" ORDER")[0]
                                    + " WHERE german_date = '2026-01-17'"), [(True,)])

    @unittest.skipUnless(os.environ.get("PGHOST"), "PostgreSQL is not running")
    def test_forecasts_saved_before_the_ranges_existed_are_kept(self):
        schema = "forecast_ranges_test"
        self.query(f"DROP SCHEMA IF EXISTS {schema} CASCADE; CREATE SCHEMA {schema}")
        self.addCleanup(self.query, f"DROP SCHEMA {schema} CASCADE")
        old = pd.DataFrame({
            "hour_utc": [pd.Timestamp("2026-01-13 23:00")], "german_date": [pd.Timestamp("2026-01-14")], "german_hour": [0],
            "predicted_eur_mwh": [50.0], "simple_guess_eur_mwh": [60.0], "is_predicted_cheapest_4": [True],
            "model": ["a"], "made_at_utc": [pd.Timestamp("2026-01-13 09:00")], "made_before_auction": [True],
        })
        new = old.assign(hour_utc=pd.Timestamp("2026-01-14 23:00"), low_eur_mwh=40.0, high_eur_mwh=70.0)
        for rows in (old, new):
            store.save(self.gold, "price_forecast", rows, "append")
            store.publish(self.gold, ["price_forecast"], schema)
        self.assertEqual(
            self.query(f"SELECT predicted_eur_mwh, low_eur_mwh, high_eur_mwh FROM {schema}.price_forecast ORDER BY hour_utc"),
            [(50, None, None), (50, 40, 70)],
        )

    @unittest.skipUnless(os.environ.get("PGHOST"), "PostgreSQL is not running")
    def test_the_evaluation_command(self):
        schema = self.schema = "forecast_scores_test"
        self.query(f"DROP SCHEMA IF EXISTS {schema} CASCADE; CREATE SCHEMA {schema}")
        self.addCleanup(self.query, f"DROP SCHEMA {schema} CASCADE")
        rows = feature_rows("2024-01-01", "2026-01-15")
        self.save_features(rows[(rows.german_date < "2025-02-01") | (rows.german_date >= "2025-12-01")])
        code, output, errors = self.run_command(evaluate)
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("2026, the final test", output)
        self.assertEqual(self.query(f"SELECT count(*), min(days) FROM {schema}.forecast_scores"), [(22, 14)])
        # The day without prices yet is not part of the test.
        self.assertEqual(self.query(f"SELECT count(*) FROM {schema}.forecast_test"), [(14 * 24,)])

    def query(self, text):
        with psycopg.connect() as connection:
            cursor = connection.execute(text)
            return cursor.fetchall() if cursor.description else None


if __name__ == "__main__":
    unittest.main()
