"""The Gold rules. Each function takes tables and returns a table; none reads or writes files."""

from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F

from src.silver.transform import add_german_time, average_weather

HOURS_PER_GROUP = 4  # "cheap" and "expensive" mean the 4 lowest and 4 highest hours of a day
HISTORY_DAYS = 7  # the forecast looks back one week
# The first three are averages of the five cities, the last one of the windy places.
FORECAST_NAMES = ("temperature_c", "wind_speed_100m_kmh", "radiation_wm2", "wind_in_windy_places_kmh")
WEATHER_FORECASTS = [
    f"forecast_{name}{when}"
    for when in ("", "_day_before")
    for name in FORECAST_NAMES
]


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


def forecast_features(
    silver: DataFrame, calendar: DataFrame, weather_forecast: DataFrame, wind_forecast: DataFrame
) -> DataFrame:
    """One row per hour to predict, holding only facts known before the auction.

    The auction for a day closes around noon the day before. By then every price of that day
    before is known, because it was set another day earlier. Its weather is not known, so only
    forecasts made 48 hours ahead are used, never the real weather. price_eur_mwh is the answer
    to predict, never an input. The last day is the one after the newest price: its answer is
    still empty.

    calendar must include that extra day. Weather forecasts are empty before the archive starts.
    """
    hours = silver.select("hour_utc", "german_date", "german_hour", "price_eur_mwh")
    first_day, last_day, last_hour = hours.agg(
        F.min("german_date"), F.max("german_date"), F.max("hour_utc")
    ).first()
    # A German day has at most 25 hours. Make that many, then keep those of the next day.
    ahead = silver.sparkSession.range(1, 26).select(
        (F.lit(last_hour) + F.make_dt_interval(hours="id")).alias("hour_utc")
    )
    next_day = add_german_time(ahead, "hour_utc").where(F.col("german_date") == F.date_add(F.lit(last_day), 1))
    to_predict = hours.unionByName(next_day, allowMissingColumns=True)

    # History needs 24 hours in every day. Averaging joins the two 02:00 hours of the October
    # clock change; 02:00 does not exist on the March one, so 01:00 stands in for it.
    known = hours.groupBy("german_date", "german_hour").agg(F.avg("price_eur_mwh").alias("price"))
    before = known.select("german_date", (F.col("german_hour") + 1).alias("german_hour"), F.col("price").alias("before"))
    key = ["german_date", "german_hour"]
    grid = (
        calendar.select("german_date")
        .crossJoin(silver.sparkSession.range(24).select(F.col("id").cast("int").alias("german_hour")))
        .join(known, key, "left")
        .join(before, key, "left")
        .withColumn("price", F.coalesce("price", F.when(F.col("german_hour") == 2, F.col("before"))))
        .withColumn("day", F.datediff("german_date", F.lit(first_day)))
    )
    same_hour = Window.partitionBy("german_hour").orderBy("day")
    ago = lambda first, last: F.round(F.avg("price").over(same_hour.rangeBetween(-first, -last)), 4)
    by_hour = grid.select(
        *key,
        ago(1, 1).alias("same_hour_yesterday"),
        ago(2, 2).alias("same_hour_2_days_ago"),
        ago(HISTORY_DAYS, HISTORY_DAYS).alias("same_hour_last_week"),
        ago(HISTORY_DAYS, 1).alias("same_hour_week_average"),
    )
    by_day = hours.groupBy(F.date_add("german_date", 1).alias("german_date")).agg(
        F.round(F.avg("price_eur_mwh"), 4).alias("yesterday_average"),
        F.min("price_eur_mwh").alias("yesterday_lowest"),
        F.max("price_eur_mwh").alias("yesterday_highest"),
        F.max_by("price_eur_mwh", "hour_utc").alias("yesterday_last_hour"),
    )
    wind = wind_forecast.groupBy(F.col("time_utc").alias("hour_utc")).agg(
        F.round(F.avg("wind_speed_100m_kmh"), 3).alias("wind_in_windy_places_kmh")
    )
    forecast = average_weather(weather_forecast).join(wind, "hour_utc", "left")
    # Yesterday's prices came with yesterday's weather, so the change in weather matters.
    day_before = forecast.withColumn("hour_utc", F.col("hour_utc") + F.expr("INTERVAL 24 HOURS"))
    for name in FORECAST_NAMES:
        forecast = forecast.withColumnRenamed(name, f"forecast_{name}")
        day_before = day_before.withColumnRenamed(name, f"forecast_{name}_day_before")
    return (
        to_predict.join(by_hour, key, "left")
        .join(by_day, "german_date", "left")
        .join(forecast, "hour_utc", "left")
        .join(day_before, "hour_utc", "left")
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
            "same_hour_yesterday",
            "same_hour_2_days_ago",
            "same_hour_last_week",
            "same_hour_week_average",
            "yesterday_average",
            "yesterday_lowest",
            "yesterday_highest",
            "yesterday_last_hour",
            *WEATHER_FORECASTS,
            "price_eur_mwh",
        )
    )
