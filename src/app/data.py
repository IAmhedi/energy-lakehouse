"""What the page shows: read from PostgreSQL, then simple calculations. No Streamlit here."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import psycopg

HOURS = 4


class NoData(Exception):
    """The message is shown to the reader."""


def german_today() -> date:
    return datetime.now(ZoneInfo("Europe/Berlin")).date()


def load() -> dict[str, pd.DataFrame]:
    """Connection details come from the standard PGHOST, PGUSER, PGPASSWORD... variables."""
    queries = {
        "forecast": "SELECT * FROM price_forecast WHERE german_date = (SELECT max(german_date) FROM price_forecast)"
                    " ORDER BY hour_utc",
        "test": "SELECT * FROM forecast_test ORDER BY hour_utc",
        "scores": "SELECT * FROM forecast_scores",
    }
    try:
        with psycopg.connect(connect_timeout=5) as connection:
            tables = {}
            for name, query in queries.items():
                cursor = connection.execute(query)
                tables[name] = pd.DataFrame(cursor.fetchall(), columns=[c.name for c in cursor.description])
            return tables
    except psycopg.errors.UndefinedTable as error:
        raise NoData("The forecast has not been run yet.") from error
    except psycopg.OperationalError as error:
        raise NoData("The database cannot be reached. Is Docker running?") from error


def hour_labels(hours: pd.Series) -> list[str]:
    """02:00 happens twice when the clocks go back, so the second one is marked."""
    repeated = hours.duplicated()
    return [f"{hour:02}:00" + (" (2nd)" if again else "") for hour, again in zip(hours, repeated)]


def periods(day: pd.DataFrame, chosen: str) -> str:
    """The chosen hours in words: neighbours are joined, so 1, 2, 3 and 13 give 01:00-04:00 and 13:00-14:00."""
    day = day.reset_index(drop=True)
    parts, start = [], None
    for i, is_chosen in enumerate([*day[chosen], False]):
        if is_chosen and start is None:
            start = i
        elif not is_chosen and start is not None:
            parts.append(f"{day.german_hour[start]:02}:00–{(day.german_hour[i - 1] + 1) % 24:02}:00")
            start = None
    return ", ".join(parts[:-1]) + (" and " if len(parts) > 1 else "") + parts[-1]


def daily_errors(test: pd.DataFrame) -> pd.DataFrame:
    """One row per day: the average error of the model and of the simple guess."""
    return pd.DataFrame({
        "model": (test.predicted_eur_mwh - test.price_eur_mwh).abs(),
        "guess": (test.simple_guess_eur_mwh - test.price_eur_mwh).abs(),
    }).groupby(test.german_date).mean()


def share_in_range(test: pd.DataFrame) -> float:
    """How often the real price was inside the range. The aim is 0.8."""
    return test.price_eur_mwh.between(test.low_eur_mwh, test.high_eur_mwh).mean()


def picked_and_average(test: pd.DataFrame) -> tuple[float, float]:
    """The real price in the 4 hours the model picked each day, and in all hours."""
    order = test.sort_values(["predicted_eur_mwh", "hour_utc"]).groupby("german_date").cumcount()
    return test.price_eur_mwh[order < HOURS].mean(), test.price_eur_mwh.mean()
