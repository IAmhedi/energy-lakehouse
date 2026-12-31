"""Checks that must pass before Gold is saved. Each returns a list of problems."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from src.gold.transform import HISTORY_DAYS, HOURS_PER_GROUP, WEATHER_FORECASTS


def check_price_hours(hours: DataFrame, silver_rows: int) -> list[str]:
    r = hours.agg(F.count("*").alias("rows"), F.countDistinct("hour_utc").alias("keys")).first()
    flagged = lambda column: F.sum(F.col(column).cast("int"))
    # A German day has 24 hours, or 23 and 25 when the clocks change.
    bad_days = (
        hours.groupBy("german_date")
        .agg(
            F.count("*").alias("hours"),
            F.countDistinct("rank_in_day").alias("ranks"),
            F.max("rank_in_day").alias("last_rank"),
            flagged("is_cheapest_4").alias("cheap"),
            flagged("is_most_expensive_4").alias("expensive"),
        )
        .where(
            ~F.col("hours").between(23, 25)
            | (F.col("ranks") != F.col("hours"))
            | (F.col("last_rank") != F.col("hours"))
            | (F.col("cheap") != HOURS_PER_GROUP)
            | (F.col("expensive") != HOURS_PER_GROUP)
        )
        .count()
    )
    problems = []
    if not r["rows"] == r["keys"] == silver_rows:
        problems.append(f"{r['rows']} rows and {r['keys']} different hours, but Silver has {silver_rows}")
    if bad_days:
        problems.append(f"{bad_days} days are incomplete or wrongly ranked")
    return problems


def check_calendar(calendar: DataFrame, hours: DataFrame) -> list[str]:
    r = calendar.agg(
        F.count("*").alias("rows"),
        F.countDistinct("german_date").alias("days"),
        (F.datediff(F.max("german_date"), F.min("german_date")) + 1).alias("span"),
    ).first()
    problems = []
    if not r["rows"] == r["days"] == r["span"]:
        problems.append("days are missing or repeated")
    unknown = hours.join(calendar, "german_date", "left_anti").count()
    if unknown:
        problems.append(f"{unknown} price hours have no calendar day")
    return problems


def check_features(features: DataFrame, silver: DataFrame, weather_forecast: DataFrame) -> list[str]:
    first_day, last_day = silver.agg(F.min("german_date"), F.max("german_date")).first()
    expected = silver.where(F.col("german_date") >= F.date_add(F.lit(first_day), HISTORY_DAYS)).count()
    is_next_day = F.col("german_date") > F.lit(last_day)
    always = [c for c in features.columns if c not in ("price_eur_mwh", *WEATHER_FORECASTS)]
    # From the second day of the archive on, today's and the day before's forecasts must be there.
    archive_start = weather_forecast.agg(F.min("time_utc")).first()[0]
    has_forecast = F.col("hour_utc") >= F.lit(archive_start) + F.expr("INTERVAL 24 HOURS")
    empty = [F.count(F.when(F.col(c).isNull(), 1)).alias(c) for c in always]
    empty += [F.count(F.when(F.col(c).isNull() & has_forecast, 1)).alias(c) for c in WEATHER_FORECASTS]
    r = features.agg(
        F.count("*").alias("_rows"),
        F.countDistinct("hour_utc").alias("_keys"),
        F.count(F.when(is_next_day, 1)).alias("_next"),
        # Only the day to predict may lack a price, and it must not have one.
        F.count(F.when(F.col("price_eur_mwh").isNull() != is_next_day, 1)).alias("_answers"),
        *empty,
    ).first()
    problems = []
    if not r["_rows"] == r["_keys"] == expected + r["_next"]:
        problems.append(f"{r['_rows']} rows and {r['_keys']} different hours, expected {expected + r['_next']}")
    has_history = (last_day - first_day).days + 1 >= HISTORY_DAYS
    if has_history and r["_next"] not in (23, 24, 25):
        problems.append(f"the day to predict has {r['_next']} hours")
    if r["_answers"]:
        problems.append(f"{r['_answers']} hours have a price where none is expected, or the reverse")
    problems += [f"{r[c]} empty values in {c}" for c in (*always, *WEATHER_FORECASTS) if r[c]]
    return problems
