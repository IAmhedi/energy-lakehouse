"""Test the models fairly: choose on 2025, then look at 2026.

docker compose run --rm forecast python3 -m src.forecast.evaluate
"""

import argparse
import sys
from pathlib import Path

import pandas as pd

from src.forecast import chronos_model, store
from src.forecast.models import ANSWER, CHOSEN, GUESSES, RANGE_DAYS, SIMPLE_GUESS, predict_all, price_range, training_rows

CHOICE_YEAR, TEST_YEAR = 2025, 2026
HOURS = 4
RANGE = ["low_eur_mwh", "high_eur_mwh"]


def backtest(rows: pd.DataFrame, year: int) -> pd.DataFrame:
    """Predict a past year month by month, with ranges. Each month, we learn again from earlier days only."""
    parts = []
    known = rows[rows[ANSWER].notna() & (rows["german_date"].dt.year <= year)]
    # Chronos never learns from our data, so it predicts each day once, from the prices before that day.
    known = chronos_model.add_chronos(known, pd.Timestamp(year, 1, 1) - pd.Timedelta(days=RANGE_DAYS))
    for month, new in known[known["german_date"].dt.year == year].groupby(known["german_date"].dt.month):
        past = training_rows(known, pd.Timestamp(year, month, 1))
        questions = new.drop(columns=ANSWER)  # a model cannot use an answer it never sees
        predicted = {name: guess(past, questions) for name, guess in GUESSES.items()}
        for weather in (False, True):
            predicted |= predict_all(past, questions, weather)
        parts.append(pd.DataFrame(predicted).join(price_range(past, questions, predicted[CHOSEN])))
    return pd.concat(parts)


def cheapest_hours(rows: pd.DataFrame, price: str) -> pd.Series:
    """True for the 4 cheapest hours of each day. If two cost the same, the earlier one counts."""
    order = rows.sort_values([price, "hour_utc"]).groupby("german_date").cumcount()
    return (order < HOURS).reindex(rows.index)


def score(rows: pd.DataFrame, predicted: pd.Series) -> dict:
    """rows has the real prices. Each day counts the same when comparing its 4 cheapest hours."""
    rows = rows.assign(predicted=predicted)
    picked, best = cheapest_hours(rows, "predicted"), cheapest_hours(rows, ANSWER)
    return {
        "average_error": round((rows["predicted"] - rows[ANSWER]).abs().mean(), 2),
        "price_in_4_hours": round(rows.loc[picked, ANSWER].mean(), 2),
        "best_possible_price": round(rows.loc[best, ANSWER].mean(), 2),
        "right_hours_of_4": round((picked & best).sum() / rows["german_date"].nunique(), 2),
        "days": rows["german_date"].nunique(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Test the forecast models on past years.")
    parser.add_argument("--gold-dir", type=Path, default=store.GOLD)
    parser.add_argument("--schema", default="public", help="PostgreSQL schema to publish to")
    args = parser.parse_args(argv)
    try:
        rows = store.read_features(args.gold_dir)
        scores = []
        for year in (CHOICE_YEAR, TEST_YEAR):
            predictions = backtest(rows, year)
            real = rows.loc[predictions.index]
            ranges = predictions[RANGE]
            predictions = predictions.drop(columns=RANGE)
            found = [{"year": year, "model": name, **score(real, predictions[name])} for name in predictions]
            scores += found
            table = pd.DataFrame(found).drop(columns="year").set_index("model")
            print(f"{year}, {'used to choose the model' if year == CHOICE_YEAR else 'the final test'}\n{table.to_string()}")
            inside = real[ANSWER].between(ranges[RANGE[0]], ranges[RANGE[1]]).mean()
            print(f"The real price was in the range in {inside:.0%} of hours. The aim is 80%.\n")
            best = table["average_error"].drop(list(GUESSES)).idxmin()
            if year == CHOICE_YEAR and best != CHOSEN:
                print(f"NOTE: {best} was better in {year}, but models.py uses {CHOSEN}\n")
        test = real[["hour_utc", "german_date", "german_hour"]].assign(
            predicted_eur_mwh=predictions[CHOSEN].round(2),
            **ranges,
            simple_guess_eur_mwh=predictions[SIMPLE_GUESS].round(2),
            price_eur_mwh=real[ANSWER],
        )
        store.save(args.gold_dir, "forecast_test", test, "overwrite")
        store.save(args.gold_dir, "forecast_scores", pd.DataFrame(scores), "overwrite")
        store.publish(args.gold_dir, ["forecast_test", "forecast_scores"], args.schema)
    except store.ForecastError as error:
        print(f"FAILED: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
