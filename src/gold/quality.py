"""Checks that must pass before Gold is saved. Each returns a list of problems."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

from src.gold.transform import HISTORY_DAYS, HOURS_PER_GROUP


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


def check_features(features: DataFrame, silver: DataFrame) -> list[str]:
    first_day = silver.agg(F.min("german_date")).first()[0]
    expected = silver.where(F.col("german_date") >= F.date_add(F.lit(first_day), HISTORY_DAYS)).count()
    empty = [F.count(F.when(F.col(c).isNull(), 1)).alias(c) for c in features.columns]
    r = features.agg(F.count("*").alias("_rows"), F.countDistinct("hour_utc").alias("_keys"), *empty).first()
    problems = []
    if not r["_rows"] == r["_keys"] == expected:
        problems.append(f"{r['_rows']} rows and {r['_keys']} different hours, expected {expected}")
    problems += [f"{r[c]} empty values in {c}" for c in features.columns if r[c]]
    return problems
