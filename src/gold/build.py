"""Rebuild the three Gold tables from Silver, then copy them to PostgreSQL.

docker compose run --rm gold
"""

import argparse
import sys
from datetime import timedelta
from pathlib import Path

from pyspark.errors import AnalysisException
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from src.gold import calendar, publish, quality, transform
from src.silver import session

DATA = Path(__file__).resolve().parents[2] / "data"

SORT_BY = {"calendar": ["german_date"], "price_hours": ["hour_utc"], "forecast_features": ["hour_utc"]}


class GoldError(Exception):
    pass


def build(
    spark: SparkSession, silver: DataFrame, weather_forecast: DataFrame, wind_forecast: DataFrame
) -> dict[str, DataFrame]:
    """Build and check all three tables. Nothing is written here."""
    silver = silver.cache()
    r = silver.agg(F.count("*").alias("rows"), F.min("german_date").alias("first"), F.max("german_date").alias("last")).first()
    if not r["rows"]:
        raise GoldError("the Silver table is empty")

    # The forecast needs one day more than the prices; the published calendar stops with them,
    # so the dashboard never offers a day that has no prices.
    next_day = r["last"] + timedelta(days=1)
    all_days = spark.createDataFrame(calendar.rows(r["first"], next_day), calendar.SCHEMA).cache()
    days = all_days.where(F.col("german_date") < next_day).cache()
    hours = transform.price_hours(silver).cache()
    features = transform.forecast_features(silver, all_days, weather_forecast, wind_forecast).cache()
    results = {
        "calendar": quality.check_calendar(days, hours),
        "price_hours": quality.check_price_hours(hours, r["rows"]),
        "forecast_features": quality.check_features(features, silver, weather_forecast),
    }
    problems = [f"{table}: {problem}" for table, found in results.items() for problem in found]
    if problems:
        raise GoldError("quality checks failed\n  " + "\n  ".join(problems))
    return {"calendar": days, "price_hours": hours, "forecast_features": features}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rebuild the Gold tables from Silver.")
    parser.add_argument("--silver-dir", type=Path, default=DATA / "silver")
    parser.add_argument("--gold-dir", type=Path, default=DATA / "gold")
    parser.add_argument("--schema", default="public", help="PostgreSQL schema to publish to")
    args = parser.parse_args(argv)

    spark = session.create()
    try:
        silver = spark.read.format("delta").load(str(args.silver_dir / "price_weather_hourly"))
        weather_forecast = spark.read.format("delta").load(str(args.silver_dir / "weather_forecast_hourly"))
        wind_forecast = spark.read.format("delta").load(str(args.silver_dir / "wind_forecast_hourly"))
        tables = build(spark, silver, weather_forecast, wind_forecast)
        for name, table in tables.items():
            session.save(table, args.gold_dir / name, SORT_BY[name])
        saved = {name: spark.read.format("delta").load(str(args.gold_dir / name)) for name in tables}
        for name, rows in publish.publish(saved, args.schema).items():
            print(f"{name:18} {rows:>7,} rows in Delta Lake and PostgreSQL")
    except GoldError as error:
        print(f"FAILED, nothing was written: {error}", file=sys.stderr)
        return 1
    except publish.PublishError as error:
        print(f"FAILED, Delta Lake is updated but PostgreSQL keeps its old tables: {error}", file=sys.stderr)
        return 1
    except AnalysisException as error:
        print(f"FAILED, could not read or write a table; has Silver been built? {error}", file=sys.stderr)
        return 1
    finally:
        spark.catalog.clearCache()
    return 0


if __name__ == "__main__":
    sys.exit(main())
