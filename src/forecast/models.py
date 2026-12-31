"""Three simple guesses and three models. Each learns from past rows and predicts new ones.

Every function takes (past, new) and returns one price per row of new.
"""

import pandas as pd
from sklearn.compose import make_column_transformer
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import HuberRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

ANSWER = "price_eur_mwh"
PRICES = [
    "same_hour_yesterday",
    "same_hour_2_days_ago",
    "same_hour_last_week",
    "same_hour_week_average",
    "yesterday_average",
    "yesterday_lowest",
    "yesterday_highest",
    "yesterday_last_hour",
]
# Older prices describe another market: less solar power, and the 2022 energy crisis.
# On 2025, two years gave smaller errors than one year or the whole history.
TRAINING_YEARS = 2


def training_rows(rows: pd.DataFrame, first_day: pd.Timestamp) -> pd.DataFrame:
    """The rows a model may learn from: the two years before the first day it predicts."""
    start = first_day - pd.DateOffset(years=TRAINING_YEARS)
    return rows[(rows["german_date"] >= start) & (rows["german_date"] < first_day)]


def same_hour_yesterday(past: pd.DataFrame, new: pd.DataFrame) -> pd.Series:
    return new["same_hour_yesterday"]


def week_average(past: pd.DataFrame, new: pd.DataFrame) -> pd.Series:
    return new["same_hour_week_average"]


def half_of_each(past: pd.DataFrame, new: pd.DataFrame) -> pd.Series:
    return (new["same_hour_yesterday"] + new["same_hour_week_average"]) / 2


def linear_regression(past: pd.DataFrame, new: pd.DataFrame) -> pd.Series:
    """One regression per hour of the day, because 03:00 and 13:00 follow different rules.

    Huber regression is a linear regression that extreme prices cannot pull too far.
    """
    inputs = [*PRICES, "weekday", "month", "is_holiday"]
    parts = []
    for hour, rows in new.groupby("german_hour"):
        model = make_pipeline(
            make_column_transformer(
                (StandardScaler(), PRICES),
                (OneHotEncoder(handle_unknown="ignore"), ["weekday", "month"]),
                remainder="passthrough",
            ),
            HuberRegressor(max_iter=1000),
        )
        same_hour = past[past["german_hour"] == hour]
        model.fit(same_hour[inputs], same_hour[ANSWER])
        parts.append(pd.Series(model.predict(rows[inputs]), rows.index))
    return pd.concat(parts).reindex(new.index)


def gradient_boosting(past: pd.DataFrame, new: pd.DataFrame) -> pd.Series:
    """Many small decision trees, each correcting the mistakes of those before it."""
    inputs = [*PRICES, "german_hour", "weekday", "month", "is_holiday"]
    model = HistGradientBoostingRegressor(
        loss="absolute_error",
        categorical_features=["weekday"],
        early_stopping=False,  # it would set aside random rows, and we never split at random
        random_state=0,
    )
    return pd.Series(model.fit(past[inputs], past[ANSWER]).predict(new[inputs]), new.index)


def average_of_both(past: pd.DataFrame, new: pd.DataFrame) -> pd.Series:
    """The two models make different mistakes, and averaging cancels part of them."""
    return (linear_regression(past, new) + gradient_boosting(past, new)) / 2


GUESSES = {
    "same hour yesterday": same_hour_yesterday,
    "average of the last 7 days": week_average,
    "half of each": half_of_each,
}
MODELS = {
    "linear regression": linear_regression,
    "gradient boosting": gradient_boosting,
    "average of both models": average_of_both,
}
# Chosen on 2025 by python3 -m src.forecast.evaluate, before looking at 2026.
CHOSEN = "average of both models"
SIMPLE_GUESS = "half of each"
