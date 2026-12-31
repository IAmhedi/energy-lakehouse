"""Rebuild the four Silver tables from Bronze.

docker compose run --rm spark
"""

import argparse
import sys
from pathlib import Path

from pyspark.sql import DataFrame, SparkSession

from src.bronze import storage
from src.bronze.sources import FORECAST_SUFFIX
from src.silver import quality, session, transform

DATA = Path(__file__).resolve().parents[2] / "data"


class SilverError(Exception):
    pass


def read_manifests(bronze: Path, source: str) -> dict[int, dict]:
    """Check every Bronze file against its checksum, and return the manifests by year."""
    manifests = {}
    for folder in sorted((bronze / source).glob("year=*")):
        saved = storage.load(folder)
        if saved is None:
            raise SilverError(f"{folder} is damaged or incomplete; run Bronze again")
        manifests[int(folder.name.removeprefix("year="))] = saved[1]
    if not manifests:
        raise SilverError(f"no Bronze files in {bronze / source}; run Bronze first")
    years = sorted(manifests)
    if years != list(range(years[0], years[-1] + 1)):
        raise SilverError(f"a {source} year is missing between {years[0]} and {years[-1]}")
    return manifests


def read_weather(spark: SparkSession, folder: Path, manifests: dict[int, dict], suffix: str = "") -> DataFrame:
    raw = spark.read.text(str(folder), wholetext=True)
    city_rows = [
        (year, position, city)
        for year, manifest in manifests.items()
        for position, city in enumerate(manifest["cities_in_response_order"])
    ]
    return transform.weather_hourly(raw, spark.createDataFrame(city_rows, "year int, position int, city string"), suffix)


def check_weather(weather: DataFrame, manifests: dict[int, dict]) -> list[str]:
    rows = sum(manifest["rows"] for manifest in manifests.values())
    cities = {city for manifest in manifests.values() for city in manifest["cities_in_response_order"]}
    return quality.check_weather(weather, rows, len(cities))


def build(spark: SparkSession, bronze: Path) -> dict[str, DataFrame]:
    """Build and check all four tables. Nothing is written here."""
    price_files = read_manifests(bronze, "prices")
    weather_files = read_manifests(bronze, "weather")
    forecast_files = read_manifests(bronze, "weather_forecast")

    raw_prices = spark.read.schema(transform.PRICE_SCHEMA).json(str(bronze / "prices"), multiLine=True)
    prices = transform.price_intervals(raw_prices).cache()
    weather = read_weather(spark, bronze / "weather", weather_files).cache()
    forecast = read_weather(spark, bronze / "weather_forecast", forecast_files, FORECAST_SUFFIX).cache()
    joined = transform.price_weather_hourly(prices, weather).cache()

    expected_prices = sum(manifest["rows"] for manifest in price_files.values())
    results = {
        "price_intervals": quality.check_prices(prices, expected_prices),
        "weather_hourly": check_weather(weather, weather_files),
        "weather_forecast_hourly": check_weather(forecast, forecast_files),
        "price_weather_hourly": quality.check_joined(joined, prices, weather),
    }
    problems = [f"{table}: {problem}" for table, found in results.items() for problem in found]
    if problems:
        raise SilverError("quality checks failed\n  " + "\n  ".join(problems))
    return {
        "price_intervals": prices,
        "weather_hourly": weather,
        "weather_forecast_hourly": forecast,
        "price_weather_hourly": joined,
    }


SORT_BY = {
    "price_intervals": ["start_utc"],
    "weather_hourly": ["city", "time_utc"],
    "weather_forecast_hourly": ["city", "time_utc"],
    "price_weather_hourly": ["hour_utc"],
}


def write(tables: dict[str, DataFrame], silver: Path) -> None:
    for name, table in tables.items():
        session.save(table, silver / name, SORT_BY[name])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rebuild the Silver tables from Bronze.")
    parser.add_argument("--bronze-dir", type=Path, default=DATA / "bronze")
    parser.add_argument("--silver-dir", type=Path, default=DATA / "silver")
    args = parser.parse_args(argv)

    spark = session.create()
    try:
        tables = build(spark, args.bronze_dir)
        write(tables, args.silver_dir)
        for name in tables:
            rows = spark.read.format("delta").load(str(args.silver_dir / name)).count()
            print(f"{name:24} {rows:>7,} rows saved")
    except SilverError as error:
        print(f"FAILED, nothing was written: {error}", file=sys.stderr)
        return 1
    finally:
        spark.catalog.clearCache()
    return 0


if __name__ == "__main__":
    sys.exit(main())
