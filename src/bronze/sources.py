"""The four sources: how to ask for one year, and how to tell the answer is complete.

The checks only accept or reject a response. They never change it: cleaning is Silver's job.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from typing import Callable
from urllib.parse import urlencode

FIRST_YEAR = 2019  # first full year of the DE-LU price zone (created in October 2018)
PRICE_ZONE = "DE-LU"
# North, east, west, centre and south. Order matters: weather responses carry no city names.
CITIES = {
    "Hamburg": (53.55, 9.99),
    "Berlin": (52.52, 13.41),
    "Cologne": (50.94, 6.96),
    "Frankfurt": (50.11, 8.68),
    "Munich": (48.14, 11.58),
}
# Where the wind turbines are: three places at sea, two near the North Sea coast, two inland.
WINDY_PLACES = {
    "North Sea west": (54.0, 6.6),
    "North Sea Helgoland": (54.45, 7.7),
    "Baltic Sea": (54.83, 14.07),
    "Emden": (53.37, 7.2),
    "Husum": (54.48, 9.05),
    "Prenzlau": (53.32, 13.86),
    "Magdeburg": (52.13, 11.63),
}
WEATHER_VARIABLES = ("temperature_2m", "wind_speed_100m", "shortwave_radiation")
# "previous_day2" is what was forecast 48 hours before each hour. Prices for a day are set at
# noon the day before, so this was always known in time. "previous_day1" (24 hours) was not.
FORECAST_SUFFIX = "_previous_day2"
FORECAST_VARIABLES = tuple(name + FORECAST_SUFFIX for name in WEATHER_VARIABLES)
WIND_VARIABLES = ("wind_speed_100m" + FORECAST_SUFFIX,)

HOUR = timedelta(hours=1)
QUARTER = timedelta(minutes=15)


class IncompleteResponse(ValueError):
    """The API answered, but the data is not a complete copy of what we asked for."""


def price_url(start: date, end: date) -> str:
    query = urlencode({"bzn": PRICE_ZONE, "start": start, "end": end})
    return f"https://api.energy-charts.info/v2/price?{query}"


def open_meteo_url(address: str, places: dict, variables: tuple[str, ...], start: date, end: date) -> str:
    query = urlencode(
        {
            "latitude": ",".join(str(lat) for lat, _ in places.values()),
            "longitude": ",".join(str(lon) for _, lon in places.values()),
            "start_date": start,
            "end_date": end,
            "hourly": ",".join(variables),
            "timezone": "UTC",
        },
        safe=",",
    )
    return f"https://{address}?{query}"


def check_prices(body: bytes, start: date, end: date) -> dict:
    """Every German local day from start to end must be covered, with no gap and no null."""
    payload = json.loads(body)
    if payload["bidding_zone"] != PRICE_ZONE:
        raise IncompleteResponse(f"wrong bidding zone: {payload['bidding_zone']}")
    rows = payload["data"]
    if len(rows) < 2:
        raise IncompleteResponse(f"only {len(rows)} price rows")

    nulls = sum(row["values"]["day_ahead_price"] is None for row in rows)
    if nulls:
        raise IncompleteResponse(f"{nulls} prices are null")

    # Timestamps carry their UTC offset, so subtracting them is safe across clock changes.
    times = [datetime.fromisoformat(row["timestamp"]) for row in rows]
    if times[0].replace(tzinfo=None) != datetime(start.year, start.month, start.day):
        raise IncompleteResponse(f"prices start at {times[0]}, expected {start} 00:00")

    # The market moved from 60 to 15 minute steps. It may do so once, and never back:
    # an hour-long step after that would really be three missing quarters.
    step = times[1] - times[0]
    if step not in (HOUR, QUARTER):
        raise IncompleteResponse(f"unexpected step of {step} after {times[0]}")
    for before, after in zip(times, times[1:]):
        gap = after - before
        if gap == QUARTER:
            step = QUARTER
        elif gap != step:
            raise IncompleteResponse(f"gap or duplicate between {before} and {after}")

    closes_at = times[-1].replace(tzinfo=None) + step
    next_day = end + timedelta(days=1)
    if closes_at != datetime(next_day.year, next_day.month, next_day.day):
        raise IncompleteResponse(f"prices stop at {times[-1]}, expected the end of {end}")

    return {"rows": len(rows), "first": rows[0]["timestamp"], "last": rows[-1]["timestamp"]}


def check_weather(places: dict, variables: tuple[str, ...], body: bytes, start: date, end: date) -> dict:
    """Every place must have every UTC hour from start to end, for every variable."""
    payload = json.loads(body)
    if not isinstance(payload, list) or len(payload) != len(places):
        raise IncompleteResponse(f"expected a list of {len(places)} places")

    midnight = datetime(start.year, start.month, start.day)
    hours = ((end - start).days + 1) * 24
    expected = [(midnight + i * HOUR).strftime("%Y-%m-%dT%H:%M") for i in range(hours)]

    for (name, (lat, lon)), city in zip(places.items(), payload):
        # The API answers for its nearest grid point, so allow a small distance.
        if abs(city["latitude"] - lat) > 0.3 or abs(city["longitude"] - lon) > 0.3:
            raise IncompleteResponse(f"{name}: coordinates belong to another place")
        if city["utc_offset_seconds"] != 0:
            raise IncompleteResponse(f"{name}: times are not in UTC")
        if city["hourly"]["time"] != expected:
            raise IncompleteResponse(f"{name}: hours are missing, repeated or out of range")
        for variable in variables:
            values = city["hourly"][variable]
            if len(values) != hours or None in values:
                raise IncompleteResponse(f"{name}: {variable} has missing values")

    return {
        "rows": hours * len(places),
        "first": expected[0] + "Z",
        "last": expected[-1] + "Z",
    }


@dataclass(frozen=True)
class Source:
    name: str
    url: Callable[[date, date], str]
    check: Callable[[bytes, date, date], dict]
    first_day: date
    days_behind: int  # how old the newest complete day is; -1 is tomorrow
    seconds_between_requests: float
    current_year_by_month: bool  # small requests, for an API that struggles with large ones
    licence: str
    details: dict


SOURCES = {
    "prices": Source(
        name="prices",
        url=price_url,
        check=check_prices,
        first_day=date(FIRST_YEAR, 1, 1),
        days_behind=0,  # today's prices were already set yesterday, around noon
        seconds_between_requests=31,  # limit: about 2 requests a minute
        current_year_by_month=True,
        licence="CC BY 4.0, Bundesnetzagentur | SMARD.de, via energy-charts.info",
        details={"bidding_zone": PRICE_ZONE},
    ),
    "weather": Source(
        name="weather",
        url=partial(open_meteo_url, "archive-api.open-meteo.com/v1/archive", CITIES, WEATHER_VARIABLES),
        check=partial(check_weather, CITIES, WEATHER_VARIABLES),
        first_day=date(FIRST_YEAR, 1, 1),
        days_behind=1,  # today's weather is still happening
        # One year for five cities counts as about 130 calls; the limit is 600 a minute.
        seconds_between_requests=20,
        current_year_by_month=False,
        licence="CC BY 4.0, Weather data by Open-Meteo.com (free API: non-commercial use only)",
        details={"cities_in_response_order": list(CITIES)},
    ),
    "weather_forecast": Source(
        name="weather_forecast",
        url=partial(open_meteo_url, "previous-runs-api.open-meteo.com/v1/forecast", CITIES, FORECAST_VARIABLES),
        check=partial(check_weather, CITIES, FORECAST_VARIABLES),
        first_day=date(2024, 2, 18),  # the first complete day in the archive
        days_behind=-1,  # tomorrow is what we want to predict
        seconds_between_requests=20,
        current_year_by_month=False,
        licence="CC BY 4.0, Weather data by Open-Meteo.com (free API: non-commercial use only)",
        details={"cities_in_response_order": list(CITIES)},
    ),
    "wind_forecast": Source(
        name="wind_forecast",
        url=partial(open_meteo_url, "previous-runs-api.open-meteo.com/v1/forecast", WINDY_PLACES, WIND_VARIABLES),
        check=partial(check_weather, WINDY_PLACES, WIND_VARIABLES),
        first_day=date(2024, 2, 18),
        days_behind=-1,
        seconds_between_requests=20,
        current_year_by_month=False,
        licence="CC BY 4.0, Weather data by Open-Meteo.com (free API: non-commercial use only)",
        details={"cities_in_response_order": list(WINDY_PLACES)},
    ),
}
