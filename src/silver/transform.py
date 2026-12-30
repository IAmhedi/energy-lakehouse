"""The Silver rules. Each function takes tables and returns a table; none reads or writes files."""

from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F

GERMAN_TIME = "Europe/Berlin"

PRICE_SCHEMA = "data array<struct<timestamp string, values struct<day_ahead_price double>>>"
WEATHER_SCHEMA = """array<struct<hourly struct<
    time array<string>,
    temperature_2m array<double>,
    wind_speed_100m array<double>,
    shortwave_radiation array<double>
>>>"""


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


def weather_hourly(raw: DataFrame, cities: DataFrame) -> DataFrame:
    """One row per city and hour.

    raw:    year, value (the whole response as text)
    cities: year, position, city (the response has no names; the Bronze manifest has the order)
    """
    by_city = raw.select("year", F.posexplode(F.from_json("value", WEATHER_SCHEMA)).alias("position", "answer"))
    hourly = by_city.select(
        "year",
        "position",
        F.explode(
            F.arrays_zip(
                "answer.hourly.time",
                "answer.hourly.temperature_2m",
                "answer.hourly.wind_speed_100m",
                "answer.hourly.shortwave_radiation",
            )
        ).alias("hour"),
    )
    return hourly.join(F.broadcast(cities), ["year", "position"], "left").select(
        "city",
        F.to_timestamp("hour.time", "yyyy-MM-dd'T'HH:mm").alias("time_utc"),
        F.col("hour.temperature_2m").alias("temperature_c"),
        F.col("hour.wind_speed_100m").alias("wind_speed_100m_kmh"),
        F.col("hour.shortwave_radiation").alias("radiation_previous_hour_wm2"),
    )


def price_weather_hourly(prices: DataFrame, weather: DataFrame) -> DataFrame:
    """One row per hour that has a price, with the average weather of all cities."""
    # Rounding hides the tiny differences that come from adding decimals in another order.
    hourly_prices = prices.groupBy(F.date_trunc("hour", "start_utc").alias("hour_utc")).agg(
        F.round(F.avg("price_eur_mwh"), 4).alias("price_eur_mwh"),
        F.min("price_eur_mwh").alias("lowest_price_eur_mwh"),
        F.max("price_eur_mwh").alias("highest_price_eur_mwh"),
        F.count("*").cast("int").alias("prices_in_hour"),
    )
    at_hour_start = weather.groupBy(F.col("time_utc").alias("hour_utc")).agg(
        F.round(F.avg("temperature_c"), 3).alias("temperature_c"),
        F.round(F.avg("wind_speed_100m_kmh"), 3).alias("wind_speed_100m_kmh"),
    )
    # Radiation stamped 13:00 is the average from 12:00 to 13:00, so it belongs to the 12:00 price.
    during_hour = weather.groupBy((F.col("time_utc") - F.expr("INTERVAL 1 HOUR")).alias("hour_utc")).agg(
        F.round(F.avg("radiation_previous_hour_wm2"), 3).alias("radiation_wm2")
    )
    joined = hourly_prices.join(at_hour_start, "hour_utc", "left").join(during_hour, "hour_utc", "left")
    return add_german_time(joined, "hour_utc")
