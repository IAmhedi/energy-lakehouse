"""Download raw prices, weather and weather forecasts, one file per source and year.

python -m src.bronze.load --source all --from-year 2019
"""

import argparse
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from src.bronze import storage
from src.bronze.download import Downloader, DownloadError
from src.bronze.sources import FIRST_YEAR, SOURCES, Source

log = logging.getLogger("bronze")

DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "data" / "bronze"
# Weather for the last few days of a year can still be revised in early January.
SETTLING_DAYS = 7


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def is_finished(manifest: dict, url: str, year: int) -> bool:
    """Finished: we asked for exactly this, and did so after the year had settled."""
    fetched = datetime.fromisoformat(manifest["fetched_at"]).date()
    return manifest["url"] == url and fetched >= date(year + 1, 1, 1) + timedelta(SETTLING_DAYS)


def load_year(source: Source, year: int, root: Path, downloader: Downloader) -> str:
    # Germany is ahead of UTC, so today in UTC has always started in Germany too.
    newest = utc_now().date() - timedelta(days=source.days_behind)
    start, end = max(date(year, 1, 1), source.first_day), min(date(year, 12, 31), newest)
    if end < start:
        return "nothing to load"

    url = source.url(start, end)
    folder = storage.year_folder(root, source.name, year)
    saved = storage.load(folder)
    if saved and is_finished(saved[1], url, year):
        return "already finished, skipped"

    body = downloader.get(url)
    fetched_at = utc_now().isoformat(timespec="seconds")
    try:
        stats = source.check(body, start, end)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"unexpected response format: {error!r}") from error
    storage.save(
        folder,
        body,
        {
            "source": source.name,
            "url": url,
            "fetched_at": fetched_at,
            "last_day": end.isoformat(),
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
            try:
                log.info("%s %d: %s", name, year, load_year(source, year, root, downloader))
            except (DownloadError, ValueError, OSError) as error:
                failures += 1
                log.error("%s %d: FAILED, %s", name, year, error)
    if failures:
        log.error("%d year(s) failed. Files saved earlier are unchanged; run again.", failures)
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
