"""Predict the prices of the day after the newest one in Gold.

docker compose run --rm forecast
"""

import argparse
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from src.forecast import chronos_model, store
from src.forecast.evaluate import cheapest_hours
from src.forecast.models import (
    ANSWER, CHOSEN, GUESSES, RANGE_DAYS, SIMPLE_GUESS, TRAINING_YEARS, predict_all, price_range, training_rows,
)

GERMANY = ZoneInfo("Europe/Berlin")
AUCTION_IS_OVER = 99  # exit code: nothing went wrong, but it is too late to predict


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def auction_closes(day: date) -> datetime:
    """Prices for a day are set in an auction that closes at noon the day before."""
    return datetime.combine(day - timedelta(days=1), time(12), GERMANY)


def forecast(rows: pd.DataFrame, now: datetime) -> pd.DataFrame:
    new = rows[rows[ANSWER].isna()]
    if new["german_date"].nunique() != 1 or not 23 <= len(new) <= 25:
        raise store.ForecastError("Gold does not have exactly one day to predict; run Gold again")
    day = new["german_date"].iloc[0]
    past = training_rows(rows, day)
    if past["german_date"].nunique() < TRAINING_YEARS * 365:
        raise store.ForecastError(f"the model needs {TRAINING_YEARS} years of prices before {day.date()}")
    # The range needs Chronos's predictions for the last days too.
    rows = chronos_model.add_chronos(rows, day - pd.Timedelta(days=RANGE_DAYS))
    past, new = training_rows(rows, day), rows.loc[new.index].drop(columns=ANSWER)
    predicted = predict_all(past, new, weather=True)[CHOSEN].round(2)
    table = new[["hour_utc", "german_date", "german_hour"]].assign(
        predicted_eur_mwh=predicted,
        **price_range(past, new, predicted),
        simple_guess_eur_mwh=GUESSES[SIMPLE_GUESS](past, new).round(2),
    )
    return table.assign(
        is_predicted_cheapest_4=cheapest_hours(table, "predicted_eur_mwh"),
        model=CHOSEN,
        made_at_utc=pd.Timestamp(now).floor("s"),
        made_before_auction=now < auction_closes(day.date()),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Predict the next day's prices.")
    parser.add_argument("--gold-dir", type=Path, default=store.GOLD)
    parser.add_argument("--schema", default="public", help="PostgreSQL schema to publish to")
    parser.add_argument("--only-before-auction", action="store_true",
                        help=f"once the auction has closed, save nothing and exit with {AUCTION_IS_OVER}")
    args = parser.parse_args(argv)
    now = utc_now()
    try:
        table = forecast(store.read_features(args.gold_dir), now)
        day = table["german_date"].iloc[0].date()
        saved = store.read(args.gold_dir, "price_forecast")
        if saved is not None and (saved["german_date"] == day).any():
            # Never rewrite a forecast: the saved ones are an honest record of what we said.
            print(f"{day} already has a forecast, which is kept")
            table = saved[saved["german_date"] == day].sort_values("hour_utc")
        elif args.only_before_auction and now >= auction_closes(day):
            print(f"Too late to predict {day}: its auction has closed. Nothing saved.")
            return AUCTION_IS_OVER
        else:
            store.save(args.gold_dir, "price_forecast", table, "append")
        store.publish(args.gold_dir, ["price_forecast"], args.schema)
    except store.ForecastError as error:
        print(f"FAILED: {error}", file=sys.stderr)
        return 1

    print(f"Forecast for {day}, EUR/MWh, with its likely range (* marks the 4 cheapest hours)")
    for row in table.itertuples():
        star = "*" if row.is_predicted_cheapest_4 else ""
        print(f"  {row.german_hour:02}:00  {row.predicted_eur_mwh:7.2f}  ({row.low_eur_mwh:.0f} to {row.high_eur_mwh:.0f}) {star}")
    if not table["made_before_auction"].all():
        print("NOTE: made after the auction closed, so the real prices could already be known.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
