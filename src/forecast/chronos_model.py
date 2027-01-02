"""Chronos-2, a free model from Amazon that has already learned from many kinds of time series.

It does not learn from our data. For each day, it looks at the 12 weeks before it and continues the
pattern. The model is inside the Docker image, so no internet is needed.
"""

import numpy as np
import pandas as pd

MODEL = "amazon/chronos-2"
COLUMN = "chronos_eur_mwh"
PRICE = "price_eur_mwh"
# It may see these for the day it predicts: weather forecasts from 48 hours ahead, and the calendar.
KNOWN_AHEAD = [
    "forecast_temperature_c",
    "forecast_wind_speed_100m_kmh",
    "forecast_radiation_wm2",
    "forecast_wind_in_windy_places_kmh",
    "is_holiday",
]
HOURS_BEFORE = 2048
LONGEST_DAY = 25  # when the clocks go back
DAYS_AT_ONCE = 8


def question(rows: pd.DataFrame, day: pd.Timestamp) -> dict:
    """What the model may see to predict this day. Nothing from the day's prices or later is in it."""
    start = int(rows["german_date"].searchsorted(day))
    end = int(rows["german_date"].searchsorted(day, side="right"))
    first = max(0, start - HOURS_BEFORE)
    known = rows[KNOWN_AHEAD].iloc[first:end].astype("float32").interpolate(limit_direction="both")
    hours_before, missing = start - first, LONGEST_DAY - (end - start)
    return {
        "target": rows[PRICE].iloc[first:start].to_numpy("float32"),
        "past_covariates": {name: known[name].to_numpy()[:hours_before] for name in known},
        # Every day is asked as 25 hours, repeating the last one. The extra answers are thrown away.
        "future_covariates": {name: np.pad(known[name].to_numpy()[hours_before:], (0, missing), "edge") for name in known},
    }


def add_chronos(rows: pd.DataFrame, first_day: pd.Timestamp) -> pd.DataFrame:
    """Add one column: what Chronos predicts for every hour from first_day on. rows must be in time order."""
    import torch  # slow to load, so only when needed
    from chronos import Chronos2Pipeline

    model = Chronos2Pipeline.from_pretrained(MODEL, device_map="cpu")
    days = rows.loc[rows["german_date"] >= first_day, "german_date"].unique()
    found = pd.Series(np.nan, rows.index)
    with torch.inference_mode():
        for i in range(0, len(days), DAYS_AT_ONCE):
            some = days[i:i + DAYS_AT_ONCE]
            answers, _ = model.predict_quantiles(
                [question(rows, day) for day in some], prediction_length=LONGEST_DAY, quantile_levels=[0.5])
            for day, answer in zip(some, answers, strict=True):
                hours = rows.index[rows["german_date"] == day]
                found[hours] = np.asarray(answer).reshape(LONGEST_DAY)[:len(hours)]
    return rows.assign(**{COLUMN: found})
