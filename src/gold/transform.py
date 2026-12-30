"""The Gold rules. Each function takes tables and returns a table; none reads or writes files."""

from functools import reduce

from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F

HOURS_PER_GROUP = 4  # "cheap" and "expensive" mean the 4 lowest and 4 highest hours of a day
HISTORY_DAYS = 7  # the forecast looks back one week


def price_hours(silver: DataFrame) -> DataFrame:
    """One row per hour, compared with the other hours of the same German day."""
    day = Window.partitionBy("german_date")
    # If two hours cost the same, the earlier one comes first, so the result never changes.
    cheapest_first = day.orderBy("price_eur_mwh", "hour_utc")
    rank, hours = F.row_number().over(cheapest_first), F.count("*").over(day)
    return silver.select(
        "hour_utc",
        "german_date",
        "german_hour",
        "price_eur_mwh",
        "lowest_price_eur_mwh",
        "highest_price_eur_mwh",
        F.round(F.col("price_eur_mwh") - F.avg("price_eur_mwh").over(day), 4).alias("difference_from_day_average"),
        rank.alias("rank_in_day"),
        (rank <= HOURS_PER_GROUP).alias("is_cheapest_4"),
        (rank > hours - HOURS_PER_GROUP).alias("is_most_expensive_4"),
        (F.col("price_eur_mwh") < 0).alias("is_below_zero"),
        "temperature_c",
        "wind_speed_100m_kmh",
        "radiation_wm2",
    )


def forecast_features(silver: DataFrame, calendar: DataFrame) -> DataFrame:
    """One row per hour to predict, holding only facts known before the auction.

    The auction for a day closes around noon the day before. By then every price of that day
    before is known, because it was set another day earlier. Its weather is not known, so no
    weather is used here. price_eur_mwh is the answer to predict, never an input.
    """
    # Averaging joins the two 02:00 hours of the October clock change.
    by_hour = silver.groupBy("german_date", "german_hour").agg(F.avg("price_eur_mwh").alias("price"))
    by_day = silver.groupBy(F.date_add("german_date", 1).alias("german_date")).agg(
        F.round(F.avg("price_eur_mwh"), 4).alias("yesterday_average"),
        F.min("price_eur_mwh").alias("yesterday_lowest"),
        F.max("price_eur_mwh").alias("yesterday_highest"),
    )

    def same_hour(days: int, name: str) -> list[DataFrame]:
        later = F.date_add("german_date", days).alias("german_date")
        return [
            by_hour.select(later, "german_hour", F.col("price").alias(name)),
            # 02:00 does not exist on the March clock change, so 01:00 stands in for it.
            by_hour.select(later, (F.col("german_hour") + 1).alias("german_hour"), F.col("price").alias(f"{name}_before")),
        ]

    lookups = same_hour(1, "same_hour_yesterday") + same_hour(HISTORY_DAYS, "same_hour_last_week")
    with_history = reduce(lambda left, right: left.join(right, ["german_date", "german_hour"], "left"), lookups, silver)
    first_day = silver.agg(F.min("german_date")).first()[0]
    return (
        with_history.join(by_day, "german_date", "left")
        .join(calendar, "german_date", "left")
        .where(F.col("german_date") >= F.date_add(F.lit(first_day), HISTORY_DAYS))
        .select(
            "hour_utc",
            "german_date",
            "german_hour",
            "month",
            "weekday",
            "is_weekend",
            "is_holiday",
            F.round(F.coalesce("same_hour_yesterday", "same_hour_yesterday_before"), 4).alias("same_hour_yesterday"),
            F.round(F.coalesce("same_hour_last_week", "same_hour_last_week_before"), 4).alias("same_hour_last_week"),
            "yesterday_average",
            "yesterday_lowest",
            "yesterday_highest",
            "price_eur_mwh",
        )
    )
