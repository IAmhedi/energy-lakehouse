"""Check the saved Bronze files again, without using the network.

python -m src.bronze.check
"""

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from src.bronze import storage
from src.bronze.load import DEFAULT_ROOT, utc_now
from src.bronze.sources import FIRST_YEAR, SOURCES


def check_year(source_name: str, year: int, root: Path) -> dict:
    saved = storage.load(storage.year_folder(root, source_name, year))
    if saved is None:
        raise ValueError("missing, damaged, or does not match its checksum")
    body, manifest = saved
    # Files saved before last_day was recorded stop the day before they were downloaded.
    day_before = datetime.fromisoformat(manifest["fetched_at"]).date() - timedelta(days=1)
    last_day = date.fromisoformat(manifest.get("last_day", day_before.isoformat()))
    return SOURCES[source_name].check(body, date(year, 1, 1), min(date(year, 12, 31), last_day))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the saved Bronze files.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_ROOT)
    root = parser.parse_args(argv).data_dir

    failures = 0
    for name, source in SOURCES.items():
        # On 1 January the new year has prices but no complete day of weather yet.
        last_year = (utc_now().date() - timedelta(days=source.days_behind)).year
        total = 0
        for year in range(FIRST_YEAR, last_year + 1):
            try:
                stats = check_year(name, year, root)
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                failures += 1
                print(f"{name:8} {year}  FAILED: {error}")
                continue
            total += stats["rows"]
            print(f"{name:8} {year}  {stats['rows']:>7,} rows  {stats['first']} to {stats['last']}")
        print(f"{name:8} total {total:>7,} rows\n")
    print(f"{failures} problem(s) found" if failures else "All files complete: no gaps, no nulls")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
