"""Check the saved Bronze files again, without using the network.

python -m src.bronze.check
"""

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

from src.bronze import storage
from src.bronze.load import DEFAULT_ROOT, last_day, utc_now
from src.bronze.sources import FIRST_YEAR, SOURCES


def check_year(source_name: str, year: int, root: Path) -> dict:
    """The files of a year must be intact, complete, and follow each other without a gap."""
    source = SOURCES[source_name]
    next_day = max(date(year, 1, 1), source.first_day)
    results = []
    for folder in storage.folders(root, source_name, year):
        saved = storage.load(folder)
        if saved is None:
            raise ValueError(f"{folder.name} is damaged or does not match its checksum")
        body, manifest = saved
        end = last_day(manifest)
        results.append(source.check(body, next_day, end))
        next_day = end + timedelta(days=1)
    if not results:
        raise ValueError("missing")
    newest = utc_now().date() - timedelta(days=source.days_behind)
    if year < newest.year and next_day.year == year:
        raise ValueError(f"stops before {next_day}; run the loader again")
    return {"rows": sum(r["rows"] for r in results), "first": results[0]["first"], "last": results[-1]["last"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the saved Bronze files.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_ROOT)
    root = parser.parse_args(argv).data_dir

    failures = 0
    for name, source in SOURCES.items():
        # On 1 January the new year has prices but no complete day of weather yet.
        last_year = (utc_now().date() - timedelta(days=source.days_behind)).year
        total = 0
        for year in range(max(FIRST_YEAR, source.first_day.year), last_year + 1):
            try:
                stats = check_year(name, year, root)
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                failures += 1
                print(f"{name:16} {year}  FAILED: {error}")
                continue
            total += stats["rows"]
            print(f"{name:16} {year}  {stats['rows']:>7,} rows  {stats['first']} to {stats['last']}")
        print(f"{name:16} total {total:>7,} rows\n")
    print(f"{failures} problem(s) found" if failures else "All files complete: no gaps, no nulls")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
