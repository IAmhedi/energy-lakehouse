"""Tests of the daily run's plan. They start no containers.

docker compose run --rm --no-deps airflow python -m unittest tests.test_daily
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

try:
    from airflow.timetables.base import DataInterval, TimeRestriction
except ImportError:
    raise unittest.SkipTest("Airflow is not installed; run these tests in the airflow container")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dags"))
with mock.patch.dict(os.environ, {"PROJECT_DIR": "/project", "POSTGRES_PASSWORD": "not-for-pages"}):
    from daily import dag


def utc(*when):
    return datetime(*when, tzinfo=timezone.utc)


class Steps(unittest.TestCase):
    def test_order(self):
        self.assertEqual({task.task_id: set(task.upstream_task_ids) for task in dag.tasks}, {
            "download_prices": set(),
            "download_weather": set(),
            "download_weather_forecast": {"download_weather"},
            "download_wind_forecast": {"download_weather_forecast"},
            "build_silver": {"download_prices", "download_wind_forecast"},
            "build_gold": {"build_silver"},
            "forecast": {"build_gold"},
        })
        # Each step needs all the steps before it, so a failure stops the rest.
        self.assertEqual({task.trigger_rule.value for task in dag.tasks}, {"all_success"})

    def test_downloads_are_retried_until_late_morning(self):
        for task in dag.tasks:
            waiting = task.retries * task.retry_delay
            expected = timedelta(hours=3) if task.task_id.startswith("download") else timedelta(minutes=2)
            self.assertEqual(waiting, expected, task.task_id)

    def test_only_steps_that_use_the_database_get_its_password_and_no_page_shows_it(self):
        for task in dag.tasks:
            uses_database = task.task_id in {"build_gold", "forecast"}
            self.assertEqual("not-for-pages" in str(vars(task).get("_private_environment")), uses_database)
            self.assertNotIn("not-for-pages", str([getattr(task, name) for name in task.template_fields]))


class Times(unittest.TestCase):
    def next_run(self, now, last):
        with mock.patch("airflow.timetables.trigger.utcnow", lambda: now):
            return dag.timetable.next_dagrun_info(
                last_automated_data_interval=DataInterval.exact(last),
                restriction=TimeRestriction(earliest=dag.start_date, latest=None, catchup=dag.catchup),
            ).run_after

    def test_eight_in_the_morning_in_germany_all_year(self):
        self.assertEqual(self.next_run(utc(2027, 1, 14, 12), last=utc(2027, 1, 14, 7)), utc(2027, 1, 15, 7))
        self.assertEqual(self.next_run(utc(2027, 7, 14, 12), last=utc(2027, 7, 14, 6)), utc(2027, 7, 15, 6))
        # Across both clock changes.
        self.assertEqual(self.next_run(utc(2027, 3, 27, 12), last=utc(2027, 3, 27, 7)), utc(2027, 3, 28, 6))
        self.assertEqual(self.next_run(utc(2027, 10, 30, 12), last=utc(2027, 10, 30, 6)), utc(2027, 10, 31, 7))

    def test_after_days_without_the_computer_only_the_latest_morning_runs(self):
        self.assertEqual(self.next_run(utc(2027, 1, 20, 15), last=utc(2027, 1, 14, 7)), utc(2027, 1, 20, 7))


if __name__ == "__main__":
    unittest.main()
