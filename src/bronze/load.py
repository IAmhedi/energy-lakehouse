"""Download raw prices, weather, and weather and wind forecasts.

One file per source and year, except the current year's prices, which come by month.

python -m src.bronze.load --source all --from-year 2019
"""

import argparse
import logging
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from src.bronze import storage
from src.bronze.download import Downloader, DownloadError
from src.bronze.sources import FIRST_YEAR, SOURCES, Source

log = logging.getLogger("bronze")

DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "data" / "bronze"
# The last few days can still be revised, so a period stays open a week longer.
SETTLING_DAYS = 7


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Period:
    """One request, and the folder for its answer."""

    name: str
    folder: Path
    start: date
    end: date
    closes: date  # the last day of the year or month, which end has not always reached


def periods(source: Source, year: int, root: Path) -> list[Period]:
    """The requests that together cover a year, up to the newest day the source has."""
    # Germany is ahead of UTC, so today in UTC has always started in Germany too.
    newest = utc_now().date() - timedelta(days=source.days_behind)
    start, closes = max(date(year, 1, 1), source.first_day), date(year, 12, 31)
    end = min(closes, newest)
    if end < start:
        return []
    folder = storage.year_folder(root, source.name, year)
    whole_year = [Period(str(year), folder, start, end, closes)]
    if not source.current_year_by_month:
        return whole_year

    saved = storage.load(folder)
    covered = last_day(saved[1]) if saved else None
    has_months = any(folder.glob("month=*"))
    if covered == closes or (covered is None and not has_months and year < newest.year):
        return whole_year
    # A year file that stops early is kept, and the months continue where it ends.
    # One that cannot be read would only get in the way of the months that replace it.
    if saved is None:
        storage.remove(folder)
    else:
        start = covered + timedelta(days=1)
    months = []
    while start <= end:
        next_month = (start.replace(day=1) + timedelta(days=32)).replace(day=1)
        month_closes = next_month - timedelta(days=1)
        month = storage.month_folder(root, source.name, year, start.month)
        months.append(Period(f"{year}-{start.month:02}", month, start, min(month_closes, end), month_closes))
        start = next_month
    return months


def last_day(manifest: dict) -> date:
    """Older manifests have no last_day, but the last price carries its German date."""
    return date.fromisoformat(manifest.get("last_day", manifest["last"][:10]))


def is_finished(manifest: dict, url: str, closes: date) -> bool:
    """Finished: we asked for exactly this, and did so after the period had settled."""
    fetched = datetime.fromisoformat(manifest["fetched_at"]).date()
    return manifest["url"] == url and fetched > closes + timedelta(SETTLING_DAYS)


def load_period(source: Source, period: Period, downloader: Downloader) -> str:
    url = source.url(period.start, period.end)
    saved = storage.load(period.folder)
    if saved and is_finished(saved[1], url, period.closes):
        return "already finished, skipped"

    try:
        body = downloader.get(url)
    except DownloadError as error:
        if saved and saved[1]["url"] == url:
            # We already have every day asked for, and only looked for corrections.
            return f"WARNING, kept the saved file, which is complete but not checked for corrections: {error}"
        raise
    fetched_at = utc_now().isoformat(timespec="seconds")
    try:
        stats = source.check(body, period.start, period.end)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"unexpected response format: {error!r}") from error
    storage.save(
        period.folder,
        body,
        {
            "source": source.name,
            "url": url,
            "fetched_at": fetched_at,
            "first_day": period.start.isoformat(),
            "last_day": period.end.isoformat(),
            "licence": source.licence,
            **source.details,
            **stats,
        },
    )
    return f"saved {stats['rows']:,} rows, {stats['first']} to {stats['last']}"


def run(sources: list[str], years: range, root: Path) -> int:
    """Load everything asked for. One failure does not stop the rest, but is reported."""
    failures = 0
    for name in sources:
        source = SOURCES[name]
        downloader = Downloader(source.seconds_between_requests)
        for year in years:
            wanted = periods(source, year, root)
            if not wanted:
                log.info("%s %d: nothing to load", name, year)
            for period in wanted:
                try:
                    log.info("%s %s: %s", name, period.name, load_period(source, period, downloader))
                except (DownloadError, ValueError, OSError) as error:
                    failures += 1
                    log.error("%s %s: FAILED, %s", name, period.name, error)
    if failures:
        log.error("%d download(s) failed. Files saved earlier are unchanged; run again.", failures)
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    # On 31 December, tomorrow's weather forecast already belongs to the next year.
    last_year = (utc_now().date() + timedelta(days=1)).year
    parser = argparse.ArgumentParser(description="Download raw data to Bronze.")
    parser.add_argument("--source", choices=[*SOURCES, "all"], default="all")
    parser.add_argument("--from-year", type=int, default=FIRST_YEAR)
    parser.add_argument("--to-year", type=int, default=last_year)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args(argv)
    if not FIRST_YEAR <= args.from_year <= args.to_year <= last_year:
        parser.error(f"years must run from {FIRST_YEAR} to {last_year}, first to last")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout)
    sources = list(SOURCES) if args.source == "all" else [args.source]
    return run(sources, range(args.from_year, args.to_year + 1), args.data_dir)


if __name__ == "__main__":
    sys.exit(main())
