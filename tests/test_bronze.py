"""Bronze tests. No test uses the network: responses are built here."""

import http.client
import io
import json
import tempfile
import unittest
import urllib.error
from datetime import date, datetime, timedelta, timezone
from email.message import Message
from email.utils import format_datetime
from pathlib import Path
from unittest import mock

from src.bronze import check, load, storage
from src.bronze.download import Downloader, DownloadError, retry_after_seconds
from src.bronze.sources import (
    CITIES, FORECAST_VARIABLES, SOURCES, WEATHER_VARIABLES, WIND_VARIABLES, WINDY_PLACES, IncompleteResponse,
    check_prices, price_url,
)

CET, CEST = timezone(timedelta(hours=1)), timezone(timedelta(hours=2))


def last_sunday(year, month):
    day = date(year, month, 31)
    return day - timedelta(days=(day.weekday() + 1) % 7)


def german_time(utc):
    """German clock time, including summer time (changes at 01:00 UTC)."""
    summer = [
        datetime(d.year, d.month, d.day, 1, tzinfo=timezone.utc)
        for d in (last_sunday(utc.year, 3), last_sunday(utc.year, 10))
    ]
    return utc.astimezone(CEST if summer[0] <= utc < summer[1] else CET)


def price_payload(start, end, quarters_from=date(2025, 10, 1)):
    rows, now = [], datetime(start.year, start.month, start.day, tzinfo=timezone.utc)
    now -= timedelta(hours=german_time(now).utcoffset().seconds // 3600)  # German midnight
    while (local := german_time(now)).date() <= end:
        rows.append({"timestamp": local.isoformat(), "values": {"day_ahead_price": 50.0}})
        now += timedelta(minutes=15 if local.date() >= quarters_from else 60)
    return {"bidding_zone": "DE-LU", "data": rows}


def weather_payload(start, end, variables=WEATHER_VARIABLES, places=CITIES):
    hours = ((end - start).days + 1) * 24
    first = datetime(start.year, start.month, start.day)
    times = [(first + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(hours)]
    return [
        {
            "latitude": lat + 0.02, "longitude": lon - 0.02, "utc_offset_seconds": 0,
            "hourly": {"time": list(times), **{v: [1.0] * hours for v in variables}},
        }
        for lat, lon in places.values()
    ]


def encode(payload):
    return json.dumps(payload).encode()


class PriceChecks(unittest.TestCase):
    def test_full_years_including_clock_changes(self):
        for year, rows in ((2019, 8760), (2020, 8784), (2025, 15387)):
            with self.subTest(year=year):
                start, end = date(year, 1, 1), date(year, 12, 31)
                self.assertEqual(check_prices(encode(price_payload(start, end)), start, end)["rows"], rows)

    def test_bad_responses_are_rejected(self):
        start, end = date(2025, 9, 25), date(2025, 10, 5)

        def broken(change):
            payload = price_payload(start, end)
            change(payload)
            return encode(payload)

        def drop_three_quarters(payload):
            del payload["data"][-20:-17]  # leaves a 60 minute step, which must not pass

        cases = {
            "gap": (lambda p: p["data"].pop(5), "gap or duplicate"),
            "three missing quarters": (drop_three_quarters, "gap or duplicate"),
            "duplicate": (lambda p: p["data"].insert(5, p["data"][5]), "gap or duplicate"),
            "late start": (lambda p: p["data"].pop(0), "prices start at"),
            "early end": (lambda p: p["data"].pop(), "prices stop at"),
            "null": (lambda p: p["data"][3]["values"].update(day_ahead_price=None), "null"),
            "empty": (lambda p: p["data"].clear(), "only 0 price rows"),
            "other zone": (lambda p: p.update(bidding_zone="FR"), "wrong bidding zone"),
        }
        check_prices(broken(lambda p: None), start, end)  # unbroken, it passes
        for name, (change, reason) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(IncompleteResponse, reason):
                check_prices(broken(change), start, end)


class WeatherChecks(unittest.TestCase):
    start, end = date(2024, 2, 27), date(2024, 3, 1)

    def test_complete(self):
        body = encode(weather_payload(self.start, self.end))
        self.assertEqual(SOURCES["weather"].check(body, self.start, self.end)["rows"], 4 * 24 * len(CITIES))
        # Measured weather must never pass for a forecast.
        with self.assertRaises(KeyError):
            SOURCES["weather_forecast"].check(body, self.start, self.end)

    def test_windy_places_are_not_the_cities(self):
        check_wind = lambda places: SOURCES["wind_forecast"].check(
            encode(weather_payload(self.start, self.end, WIND_VARIABLES, places)), self.start, self.end)
        self.assertEqual(check_wind(WINDY_PLACES)["rows"], 4 * 24 * 7)
        with self.assertRaises(IncompleteResponse):
            check_wind(CITIES)

    def test_bad_responses_are_rejected(self):
        cases = {
            "missing city": lambda p: p.pop(),
            "cities swapped": lambda p: p.reverse(),
            "missing hour": lambda p: p[1]["hourly"]["time"].pop(7),
            "null": lambda p: p[2]["hourly"]["temperature_2m"].__setitem__(-1, None),
            "short column": lambda p: p[0]["hourly"]["shortwave_radiation"].pop(),
            "local time": lambda p: p[0].update(utc_offset_seconds=3600),
        }
        for name, change in cases.items():
            payload = weather_payload(self.start, self.end)
            change(payload)
            with self.subTest(name), self.assertRaises(IncompleteResponse):
                SOURCES["weather"].check(encode(payload), self.start, self.end)


class Urls(unittest.TestCase):
    def test_urls(self):
        start, end = date(2019, 1, 1), date(2019, 12, 31)
        self.assertEqual(
            price_url(start, end),
            "https://api.energy-charts.info/v2/price?bzn=DE-LU&start=2019-01-01&end=2019-12-31",
        )
        url = SOURCES["weather_forecast"].url(start, end)
        self.assertTrue(url.startswith("https://previous-runs-api.open-meteo.com/v1/forecast?"))
        self.assertIn("hourly=temperature_2m_previous_day2,wind_speed_100m_previous_day2,shortwave_", url)
        url = SOURCES["wind_forecast"].url(start, end)
        self.assertIn("latitude=54.0,54.45,54.83,53.37,54.48,53.32,52.13&", url)
        self.assertIn("hourly=wind_speed_100m_previous_day2&timezone=UTC", url)
        url = SOURCES["weather"].url(start, end)
        self.assertTrue(url.startswith("https://archive-api.open-meteo.com/v1/archive?"))
        self.assertIn("latitude=53.55,52.52,50.94,50.11,48.14&", url)
        self.assertIn("hourly=temperature_2m,wind_speed_100m,shortwave_radiation&timezone=UTC", url)


def http_error(status, retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("http://test", status, "error", headers, io.BytesIO(b"why"))


class Downloads(unittest.TestCase):
    """Uses a fake clock, so no test really waits."""

    def setUp(self):
        self.clock = 1000.0
        self.request_times = []
        self.answers = []
        for target, fake in (
            ("time.monotonic", lambda: self.clock),
            ("time.sleep", self.sleep),
            ("urllib.request.urlopen", self.urlopen),
        ):
            patcher = mock.patch(f"src.bronze.download.{target}", fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def sleep(self, seconds):
        self.clock += seconds

    def urlopen(self, request, timeout):
        self.request_times.append(self.clock)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer)

    def waits(self):
        return [b - a for a, b in zip(self.request_times, self.request_times[1:])]

    def test_requests_are_spaced_out(self):
        self.answers = [b"a", b"b", b"c"]
        downloader = Downloader(31)
        self.assertEqual([downloader.get("http://test") for _ in range(3)], [b"a", b"b", b"c"])
        self.assertEqual(self.waits(), [31, 31])

    def test_retry_after_is_honoured(self):
        self.answers = [http_error(429, "90"), b"ok"]
        self.assertEqual(Downloader(31).get("http://test"), b"ok")
        self.assertEqual(self.waits(), [90])

    def test_429_without_retry_after_waits_a_minute(self):
        self.answers = [http_error(429), b"ok"]
        Downloader(1).get("http://test")
        self.assertEqual(self.waits(), [60])

    def test_temporary_failures_are_retried(self):
        self.answers = [
            http_error(503), urllib.error.URLError("no network"), TimeoutError(),
            http.client.IncompleteRead(b"half"), b"ok",
        ]
        self.assertEqual(Downloader(1).get("http://test"), b"ok")
        self.assertEqual(self.waits(), [5, 10, 20, 40])

    def test_gives_up_eventually(self):
        self.answers = [http_error(500)] * 5
        with self.assertRaises(DownloadError):
            Downloader(1).get("http://test")

    def test_permanent_errors_and_very_long_waits_fail_at_once(self):
        for error in (http_error(400), http_error(429, "86400")):
            self.request_times, self.answers = [], [error]
            with self.subTest(error.code), self.assertRaises(DownloadError):
                Downloader(1).get("http://test")
            self.assertEqual(len(self.request_times), 1)

    def test_retry_after_formats(self):
        self.assertEqual(retry_after_seconds("12"), 12)
        self.assertIsNone(retry_after_seconds(None))
        self.assertIsNone(retry_after_seconds("nonsense"))
        later = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=100), usegmt=True)
        self.assertAlmostEqual(retry_after_seconds(later), 100, delta=5)


class FakeDownloader:
    """Answers like the real APIs, from the dates in the URL."""

    def __init__(self):
        self.urls = []
        self.fail_on = None

    def get(self, url):
        self.urls.append(url)
        if self.fail_on and self.fail_on in url:
            raise DownloadError("server is down")
        parts = dict(p.split("=") for p in url.split("?")[1].split("&"))
        if "bzn" in parts:
            return encode(price_payload(date.fromisoformat(parts["start"]), date.fromisoformat(parts["end"])))
        days = date.fromisoformat(parts["start_date"]), date.fromisoformat(parts["end_date"])
        if parts["hourly"] == WIND_VARIABLES[0]:
            return encode(weather_payload(*days, WIND_VARIABLES, WINDY_PLACES))
        return encode(weather_payload(*days, FORECAST_VARIABLES if "previous-runs" in url else WEATHER_VARIABLES))


class Loading(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.api = FakeDownloader()
        self.now = datetime(2026, 3, 10, 8, tzinfo=timezone.utc)
        for target, fake in (
            ("load.Downloader", lambda interval: self.api),
            ("load.utc_now", lambda: self.now),
            ("check.utc_now", lambda: self.now),
        ):
            patcher = mock.patch(f"src.bronze.{target}", fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        for module in ("logging.basicConfig", "builtins.print"):
            patcher = mock.patch(module)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_loader(self, *arguments):
        """Run the command line and return (exit code, URLs requested)."""
        self.api.urls = []
        with mock.patch("src.bronze.load.log"):
            code = load.main(["--data-dir", str(self.root), *arguments])
        return code, self.api.urls

    def files(self):
        return sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file())

    def test_raw_body_and_manifest(self):
        code, urls = self.run_loader("--source", "prices", "--from-year", "2019", "--to-year", "2019")
        self.assertEqual(code, 0)
        self.assertEqual(self.files(), ["prices/year=2019/_manifest.json", "prices/year=2019/response.json.gz"])
        body, manifest = storage.load(self.root / "prices" / "year=2019")
        self.assertEqual(body, self.api.get(urls[0]))
        self.assertEqual(manifest["url"], urls[0])
        self.assertEqual(manifest["fetched_at"], "2026-03-10T08:00:00+00:00")
        self.assertEqual(manifest["rows"], 8760)
        self.assertIn("CC BY 4.0", manifest["licence"])
        self.assertEqual(len(manifest["sha256"]), 64)

    def test_second_run_only_refreshes_the_current_year(self):
        code, urls = self.run_loader("--from-year", "2025")
        self.assertEqual((code, len(urls)), (0, 10))
        # A past year is one request; the current year's prices come by month.
        self.assertEqual(
            [url.split("DE-LU&")[1] for url in urls[:4]],
            ["start=2025-01-01&end=2025-12-31", "start=2026-01-01&end=2026-01-31",
             "start=2026-02-01&end=2026-02-28", "start=2026-03-01&end=2026-03-10"],
        )
        # Today's prices are known, today's weather is not finished, and tomorrow is forecast.
        self.assertIn("end_date=2026-03-09", urls[5])
        self.assertIn("end_date=2026-03-11", urls[7])
        self.assertIn("end_date=2026-03-11", urls[9])
        before = self.files()
        code, urls = self.run_loader("--from-year", "2025")
        self.assertEqual((code, len(urls)), (0, 4))
        self.assertIn("start=2026-03-01&end=2026-03-10", urls[0])
        self.assertTrue(all("start_date=2026-01-01" in url for url in urls[1:]))
        self.assertEqual(self.files(), before)

    def test_a_year_is_refreshed_until_it_has_settled(self):
        only_2025 = ("--source", "weather", "--from-year", "2025", "--to-year", "2025")
        for day, requests in ((3, 1), (7, 1), (8, 1), (9, 0)):
            self.now = datetime(2026, 1, day, tzinfo=timezone.utc)
            with self.subTest(day=day):
                self.assertEqual(len(self.run_loader(*only_2025)[1]), requests)

    def test_new_years_day_has_prices_but_no_weather_yet(self):
        self.now = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
        code, urls = self.run_loader("--from-year", "2026")
        self.assertEqual((code, len(urls)), (0, 3))
        self.assertIn("start=2026-01-01&end=2026-01-01", urls[0])
        self.assertIn("start_date=2026-01-01&end_date=2026-01-02", urls[1])
        with mock.patch.object(check, "FIRST_YEAR", 2026):
            self.assertEqual(check.main(["--data-dir", str(self.root)]), 0)

    def test_on_31_december_only_the_forecast_reaches_the_new_year(self):
        self.now = datetime(2025, 12, 31, 8, tzinfo=timezone.utc)
        code, urls = self.run_loader("--from-year", "2025")
        self.assertEqual((code, len(urls)), (0, 12 + 1 + 2 * 2))
        self.assertIn("start_date=2026-01-01&end_date=2026-01-01", urls[-1])
        with mock.patch.object(check, "FIRST_YEAR", 2025):
            self.assertEqual(check.main(["--data-dir", str(self.root)]), 0)

    def test_forecasts_start_with_the_first_complete_day(self):
        code, urls = self.run_loader("--source", "weather_forecast", "--from-year", "2023", "--to-year", "2024")
        self.assertEqual((code, len(urls)), (0, 1))
        self.assertIn("start_date=2024-02-18&end_date=2024-12-31", urls[0])

    def save_partial_year(self):
        """A year file as the first version of the loader saved it: no last_day, stops on 27 February."""
        start, end = date(2026, 1, 1), date(2026, 2, 27)
        body = encode(price_payload(start, end))
        stats = check_prices(body, start, end)
        storage.save(self.root / "prices" / "year=2026", body,
                     {"url": price_url(start, end), "fetched_at": "2026-02-28T20:00:00+00:00", **stats})

    def ranges(self, urls):
        return [url.split("start=")[1].replace("&end=", " to ") for url in urls]

    def check_files(self, first_year):
        with mock.patch.object(check, "FIRST_YEAR", first_year):
            with mock.patch.dict("src.bronze.check.SOURCES", {"prices": SOURCES["prices"]}, clear=True):
                return check.main(["--data-dir", str(self.root)])

    def test_months_continue_where_a_year_file_stops(self):
        self.save_partial_year()
        year_file = storage.load(self.root / "prices" / "year=2026")
        prices = ("--source", "prices", "--from-year", "2026")
        code, urls = self.run_loader(*prices)
        self.assertEqual((code, self.ranges(urls)), (0, ["2026-02-28 to 2026-02-28", "2026-03-01 to 2026-03-10"]))
        self.assertEqual(storage.load(self.root / "prices" / "year=2026"), year_file)
        self.assertEqual(self.check_files(2026), 0)
        # The next day, only the open month is asked for.
        self.now += timedelta(days=1)
        self.assertEqual(self.ranges(self.run_loader(*prices)[1]), ["2026-03-01 to 2026-03-11"])
        # A lost month is noticed, and loaded again.
        storage.remove(self.root / "prices" / "year=2026" / "month=02")
        self.assertEqual(self.check_files(2026), 1)
        self.assertEqual(len(self.run_loader(*prices)[1]), 2)
        self.assertEqual(self.check_files(2026), 0)

    def test_a_damaged_year_file_is_replaced_by_months(self):
        self.save_partial_year()
        (self.root / "prices" / "year=2026" / "response.json.gz").write_bytes(b"broken")
        code, urls = self.run_loader("--source", "prices", "--from-year", "2026")
        self.assertEqual((code, self.ranges(urls)), (0, [
            "2026-01-01 to 2026-01-31", "2026-02-01 to 2026-02-28", "2026-03-01 to 2026-03-10"]))
        self.assertEqual(self.check_files(2026), 0)

    def test_the_months_stay_when_the_year_is_over(self):
        self.now = datetime(2026, 12, 20, 8, tzinfo=timezone.utc)
        prices = ("--source", "prices", "--from-year", "2026")
        self.run_loader(*prices)
        self.now = datetime(2027, 1, 3, 8, tzinfo=timezone.utc)
        self.assertEqual(self.check_files(2026), 1)  # the last days of 2026 are still missing
        self.assertEqual(self.ranges(self.run_loader(*prices)[1]), [
            "2026-12-01 to 2026-12-31", "2027-01-01 to 2027-01-03"])
        self.assertEqual(self.check_files(2026), 0)
        self.now = datetime(2027, 2, 20, 8, tzinfo=timezone.utc)
        self.assertEqual(self.ranges(self.run_loader(*prices)[1]), [
            "2026-12-01 to 2026-12-31", "2027-01-01 to 2027-01-31", "2027-02-01 to 2027-02-20"])
        self.assertEqual(self.ranges(self.run_loader(*prices)[1]), ["2027-02-01 to 2027-02-20"])

    def test_one_failed_month_does_not_lose_the_others(self):
        self.api.fail_on = "start=2026-02"
        prices = ("--source", "prices", "--from-year", "2026")
        self.assertEqual(self.run_loader(*prices)[0], 1)
        self.assertEqual(self.check_files(2026), 1)
        self.api.fail_on = None
        code, urls = self.run_loader(*prices)
        self.assertEqual((code, self.ranges(urls)), (0, ["2026-02-01 to 2026-02-28", "2026-03-01 to 2026-03-10"]))
        self.assertEqual(self.check_files(2026), 0)

    def test_a_complete_file_is_enough_when_looking_for_corrections_fails(self):
        december = self.root / "prices" / "year=2026" / "month=12"
        prices = ("--source", "prices", "--from-year", "2026")
        for self.now in (datetime(2026, 12, 20, 8, tzinfo=timezone.utc), datetime(2027, 1, 1, 8, tzinfo=timezone.utc)):
            self.run_loader(*prices)
        storage.remove(self.root / "prices" / "year=2027" / "month=01")
        saved = storage.load(december)
        self.api.fail_on = "start=2026-12"
        # December stays as it was, and January still loads.
        code, urls = self.run_loader(*prices)
        self.assertEqual((code, self.ranges(urls)), (0, ["2026-12-01 to 2026-12-31", "2027-01-01 to 2027-01-01"]))
        self.assertEqual(storage.load(december), saved)
        self.assertEqual(self.check_files(2026), 0)
        # It is not marked as checked, so the next run tries again.
        self.assertIn("2026-12-01 to 2026-12-31", self.ranges(self.run_loader(*prices)[1]))
        # A missing day is still a failure, and so is a damaged file.
        self.now += timedelta(days=1)
        self.api.fail_on = "start=2027-01"
        self.assertEqual(self.run_loader(*prices)[0], 1)
        (december / "response.json.gz").write_bytes(b"broken")
        self.api.fail_on = "start=2026-12"
        self.assertEqual(self.run_loader(*prices)[0], 1)

    def test_damaged_file_is_downloaded_again(self):
        one_year = ("--source", "prices", "--from-year", "2020", "--to-year", "2020")
        self.run_loader(*one_year)
        path = self.root / "prices" / "year=2020" / "response.json.gz"
        path.write_bytes(path.read_bytes()[:500])
        self.assertEqual(len(self.run_loader(*one_year)[1]), 1)
        self.assertEqual(len(self.run_loader(*one_year)[1]), 0)

    def test_interrupted_run_leaves_no_broken_file(self):
        one_year = ("--source", "weather", "--from-year", "2026", "--to-year", "2026")
        self.run_loader(*one_year)
        folder = self.root / "weather" / "year=2026"
        old_body = storage.load(folder)[0]
        self.now += timedelta(days=1)

        # Stopped while swapping the new data in: the old copy is still whole.
        with mock.patch("src.bronze.storage.os.replace", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_loader(*one_year)
        self.assertEqual(storage.load(folder)[0], old_body)

        # Stopped between data and manifest: noticed, and repaired by the next run.
        real_replace, calls = storage.os.replace, []

        def stop_at_second(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise KeyboardInterrupt
            real_replace(source, target)

        with mock.patch("src.bronze.storage.os.replace", stop_at_second):
            with self.assertRaises(KeyboardInterrupt):
                self.run_loader(*one_year)
        self.assertIsNone(storage.load(folder))
        self.assertEqual(self.run_loader(*one_year)[0], 0)
        self.assertIsNotNone(storage.load(folder))
        self.assertEqual(len(self.files()), 2)

    def test_one_failure_gives_exit_1_but_other_years_still_load(self):
        self.api.fail_on = "start=2020"
        code, _ = self.run_loader("--source", "prices", "--from-year", "2019", "--to-year", "2021")
        self.assertEqual(code, 1)
        self.assertEqual({f.split("/")[1] for f in self.files()}, {"year=2019", "year=2021"})

    def test_bad_response_is_not_saved_and_keeps_the_old_file(self):
        current = ("--source", "prices", "--from-year", "2026")
        self.run_loader(*current)
        folder = self.root / "prices" / "year=2026" / "month=03"
        old = storage.load(folder)
        self.assertIsNotNone(old)
        for body in (b"<html>oops</html>", b"{}", b"[]", b'{"bidding_zone": "DE-LU", "data": []}'):
            with self.subTest(body), mock.patch.object(self.api, "get", return_value=body):
                self.assertEqual(self.run_loader(*current)[0], 1)
                self.assertEqual(storage.load(folder), old)

    def test_bad_years_are_refused(self):
        for years in (("2018", "2020"), ("2021", "2020"), ("2020", "2027")):
            with self.subTest(years), mock.patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as stopped:
                    self.run_loader("--from-year", years[0], "--to-year", years[1])
                self.assertEqual(stopped.exception.code, 2)

    def test_check_command(self):
        with mock.patch.object(check, "FIRST_YEAR", 2025):
            self.run_loader("--from-year", "2025")
            self.assertEqual(check.main(["--data-dir", str(self.root)]), 0)
            # Files saved by the first version of the loader have no last_day.
            folder = self.root / "weather" / "year=2026"
            body, manifest = storage.load(folder)
            del manifest["last_day"]
            storage.save(folder, body, manifest)
            self.assertEqual(check.main(["--data-dir", str(self.root)]), 0)
            (self.root / "weather" / "year=2025" / "response.json.gz").unlink()
            self.assertEqual(check.main(["--data-dir", str(self.root)]), 1)


if __name__ == "__main__":
    unittest.main()
