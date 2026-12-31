"""Checks that must pass before anything is written. Each returns a list of problems."""

from datetime import timedelta

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

# Wide limits. They catch wrong units or broken numbers, not unusual but real values.
LIMITS = {
    "price_eur_mwh": (-500, 5000),  # -500 is the market's own lower limit
    "temperature_c": (-40, 50),
    "wind_speed_100m_kmh": (0, 250),
    "radiation_previous_hour_wm2": (0, 1400),
}


# Prices are known a day ahead, but weather only after it happened.
HOURS_WITHOUT_WEATHER = 24


def _count(condition):
    return F.count(F.when(condition, 1))


def _values(columns):
    """Count empty and out-of-range values."""
    return [_count(F.col(c).isNull()).alias(f"empty_{c}") for c in columns] + [
        _count(~F.col(c).between(*LIMITS[c])).alias(f"range_{c}") for c in columns
    ]


def _value_problems(result, columns):
    problems = []
    for column in columns:
        if result[f"empty_{column}"]:
            problems.append(f"{result[f'empty_{column}']} empty values in {column}")
        if result[f"range_{column}"]:
            problems.append(f"{result[f'range_{column}']} values of {column} outside {LIMITS[column]}")
    return problems


def check_prices(prices: DataFrame, expected_rows: int) -> list[str]:
    seconds = F.unix_timestamp("start_utc")
    r = prices.agg(
        F.count("*").alias("rows"),
        F.countDistinct("start_utc").alias("times"),
        _count(~F.col("minutes").isin(15, 60)).alias("bad_hours"),
        F.sum(F.col("minutes") * 60).alias("covered"),
        (F.max(seconds + F.col("minutes") * 60) - F.min(seconds)).alias("span"),
        *_values(["price_eur_mwh"]),
    ).first()
    problems = _value_problems(r, ["price_eur_mwh"])
    if r["rows"] != expected_rows:
        problems.append(f"{r['rows']} rows, but Bronze has {expected_rows}")
    if r["times"] != r["rows"]:
        problems.append(f"{r['rows'] - r['times']} repeated or empty times")
    if r["bad_hours"]:
        problems.append(f"{r['bad_hours']} prices in hours that have neither 1 nor 4 prices")
    if r["covered"] != r["span"]:
        problems.append("the prices do not cover every minute from first to last")
    return problems


def check_weather(weather: DataFrame, expected_rows: int, cities: int) -> list[str]:
    columns = ["temperature_c", "wind_speed_100m_kmh", "radiation_previous_hour_wm2"]
    seconds = F.unix_timestamp("time_utc")
    r = weather.agg(
        F.count("*").alias("rows"),
        F.countDistinct("city", "time_utc").alias("keys"),
        F.countDistinct("city").alias("cities"),
        ((F.max(seconds) - F.min(seconds)) / 3600 + 1).alias("hours"),
        *_values(columns),
    ).first()
    problems = _value_problems(r, columns)
    if r["rows"] != expected_rows:
        problems.append(f"{r['rows']} rows, but Bronze has {expected_rows}")
    if r["keys"] != r["rows"]:
        problems.append(f"{r['rows'] - r['keys']} repeated or unnamed city hours")
    if r["cities"] != cities:
        problems.append(f"{r['cities']} cities, expected {cities}")
    if r["keys"] != (r["hours"] or 0) * cities:
        problems.append("some city hours are missing")
    return problems


def check_joined(joined: DataFrame, prices: DataFrame, weather: DataFrame) -> list[str]:
    seconds = F.unix_timestamp("hour_utc")
    r = joined.agg(
        F.count("*").alias("rows"),
        F.countDistinct("hour_utc").alias("hours"),
        ((F.max(seconds) - F.min(seconds)) / 3600 + 1).alias("span"),
        _count(F.col("price_eur_mwh").isNull()).alias("no_price"),
        F.max("hour_utc").alias("last"),
    ).first()
    price_hours = prices.select(F.date_trunc("hour", "start_utc")).distinct().count()
    # Price years start at German midnight, an hour before weather years start in UTC.
    # Today has prices but no weather yet. Only hours before the first weather and after
    # the last one may be empty.
    # Radiation comes from the next timestamp, so it starts and stops one hour earlier.
    first_weather, last_weather = weather.agg(F.min("time_utc"), F.max("time_utc")).first()
    hour = timedelta(hours=1)
    no_weather = joined.where(
        (F.col("temperature_c").isNull() | F.col("wind_speed_100m_kmh").isNull())
        & F.col("hour_utc").between(first_weather, last_weather)
    ).count()
    no_radiation = joined.where(
        F.col("radiation_wm2").isNull() & F.col("hour_utc").between(first_weather - hour, last_weather - hour)
    ).count()

    problems = []
    if not r["rows"] == r["hours"] == r["span"] == price_hours:
        problems.append(f"{r['rows']} rows for {price_hours} price hours: hours are missing or repeated")
    if r["no_price"]:
        problems.append(f"{r['no_price']} hours without a price")
    if no_weather or no_radiation:
        problems.append(f"{no_weather} hours without weather and {no_radiation} without radiation")
    if r["last"] and r["last"] - last_weather > HOURS_WITHOUT_WEATHER * hour:
        problems.append(f"weather stops at {last_weather}, too long before the prices; refresh both Bronze sources")
    return problems
