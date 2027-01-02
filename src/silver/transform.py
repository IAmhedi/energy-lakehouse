"""The Silver rules. Each function takes tables and returns a table; none reads or writes files."""

from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F

GERMAN_TIME = "Europe/Berlin"

PRICE_SCHEMA = "data array<struct<timestamp string, values struct<day_ahead_price double>>>"


# The names in the responses, and ours.
WEATHER_COLUMNS = {
    "temperature_2m": "temperature_c",
    "wind_speed_100m": "wind_speed_100m_kmh",
    "shortwave_radiation": "radiation_previous_hour_wm2",
}


def add_german_time(table: DataFrame, utc_column: str) -> DataFrame:
    german = F.from_utc_timestamp(utc_column, GERMAN_TIME)
    return table.withColumn("german_date", F.to_date(german)).withColumn("german_hour", F.hour(german))


def price_intervals(raw: DataFrame) -> DataFrame:
    """One row per original price, in UTC. raw has PRICE_SCHEMA, one row per file."""
    prices = raw.select(F.explode("data").alias("row")).select(
        # The text includes its UTC offset, so the hour repeated in October stays unambiguous.
        F.to_timestamp("row.timestamp").alias("start_utc"),
        F.col("row.values.day_ahead_price").alias("price_eur_mwh"),
    )
    # One price in an hour lasts 60 minutes; four last 15. Any other count is caught by quality.py.
    same_hour = Window.partitionBy(F.date_trunc("hour", "start_utc"))
    prices = prices.withColumn("minutes", (60 / F.count("*").over(same_hour)).cast("int"))
    return add_german_time(prices, "start_utc")


def weather_hourly(
    raw: DataFrame, cities: DataFrame, suffix: str = "", variables: tuple[str, ...] = tuple(WEATHER_COLUMNS)
) -> DataFrame:
    """One row per city and hour. suffix is how the response's column names end.

    raw:    year, value (the whole response as text)
    cities: year, position, city (the response has no names; the Bronze manifest has the order)
    """
    names = [name + suffix for name in variables]
    columns = ", ".join(f"{name} array<double>" for name in names)
    schema = f"array<struct<hourly struct<time array<string>, {columns}>>>"
    by_city = raw.select("year", F.posexplode(F.from_json("value", schema)).alias("position", "answer"))
    hourly = by_city.select(
        "year",
        "position",
        F.explode(F.arrays_zip(*(f"answer.hourly.{name}" for name in ("time", *names)))).alias("hour"),
    )
    return hourly.join(F.broadcast(cities), ["year", "position"], "left").select(
        "city",
        F.to_timestamp("hour.time", "yyyy-MM-dd'T'HH:mm").alias("time_utc"),
        *(F.col(f"hour.{name}{suffix}").alias(WEATHER_COLUMNS[name]) for name in variables),
    )


def average_weather(weather: DataFrame) -> DataFrame:
    """One row per hour, averaging the cities. Works for real and for forecast weather."""
    # Rounding hides the tiny differences that come from adding decimals in another order.
    at_hour_start = weather.groupBy(F.col("time_utc").alias("hour_utc")).agg(
        F.round(F.avg("temperature_c"), 3).alias("temperature_c"),
        F.round(F.avg("wind_speed_100m_kmh"), 3).alias("wind_speed_100m_kmh"),
    )
    # Radiation stamped 13:00 is the average from 12:00 to 13:00, so it belongs to the 12:00 price.
    during_hour = weather.groupBy((F.col("time_utc") - F.expr("INTERVAL 1 HOUR")).alias("hour_utc")).agg(
        F.round(F.avg("radiation_previous_hour_wm2"), 3).alias("radiation_wm2")
    )
    return at_hour_start.join(during_hour, "hour_utc", "full")


def price_weather_hourly(prices: DataFrame, weather: DataFrame) -> DataFrame:
    """One row per hour that has a price, with the average weather of all cities."""
    hourly_prices = prices.groupBy(F.date_trunc("hour", "start_utc").alias("hour_utc")).agg(
        F.round(F.avg("price_eur_mwh"), 4).alias("price_eur_mwh"),
        F.min("price_eur_mwh").alias("lowest_price_eur_mwh"),
        F.max("price_eur_mwh").alias("highest_price_eur_mwh"),
        F.count("*").cast("int").alias("prices_in_hour"),
    )
    return add_german_time(hourly_prices.join(average_weather(weather), "hour_utc", "left"), "hour_utc")
