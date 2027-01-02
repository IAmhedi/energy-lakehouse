"""One page: when is electricity cheapest tomorrow, and can you trust the answer?

docker compose up -d app
"""

from datetime import timedelta

import altair as alt
import pandas as pd
import streamlit as st

from src.app import data

# The same meaning as in the Power BI dashboard: blue is cheap. Purple is our forecast.
CHEAP, OTHER, FORECAST, INK, MUTED = "#257DE0", "#C2C2C2", "#6A4CE2", "#191919", "#666666"
MODEL = "average of all three, with weather"
SHOWN = {
    MODEL: "Our model",
    "average of both, with weather": "Our model without Chronos",
    "average of both, without weather": "Our model without Chronos or weather",
    "half of each": "Half yesterday, half 7-day average",
    "same hour yesterday": "Same hour yesterday",
    "average of the last 7 days": "Average of the last 7 days",
}


def euros(value: float) -> str:
    return f"{'−' if round(value) < 0 else ''}€{abs(value):,.0f}/MWh"


def long_date(day) -> str:
    return f"{day:%A}, {day.day} {day:%B %Y}"


def style(chart: alt.Chart, height: int) -> alt.Chart:
    return (
        chart.properties(height=height)
        .configure_view(strokeWidth=0)
        .configure_axis(labelColor=MUTED, titleColor=MUTED, gridColor="#E8E8E8", domain=False, ticks=False, labelFontSize=12)
        .configure_legend(labelColor=INK, labelFontSize=13, orient="top", title=None, symbolStrokeWidth=3)
    )


def hours_axis(labels: list[str]) -> alt.X:
    return alt.X("Hour:N", sort=labels, title="Start of the hour, German time",
                 axis=alt.Axis(labelAngle=0, values=labels[::3]))


def show_next_day(forecast: pd.DataFrame) -> None:
    today = data.german_today()
    if forecast.empty or forecast.german_date[0] < today:
        st.subheader("Tomorrow")
        st.info("There is no forecast for tomorrow yet. It should be made before the auction at noon German time.")
        return
    day = forecast.german_date[0]
    name = {today: "Today", today + timedelta(days=1): "Tomorrow"}.get(day, "Next")
    st.subheader(f"{name}: cheapest {data.periods(forecast, 'is_predicted_cheapest_4')}")
    average = forecast.predicted_eur_mwh.mean()
    cheapest = forecast.predicted_eur_mwh[forecast.is_predicted_cheapest_4].mean()
    st.write(
        f"{long_date(day)}. The 4 cheapest hours should cost about **{euros(cheapest)}** on average, "
        f"against {euros(average)} for the whole day."
    )
    labels = data.hour_labels(forecast.german_hour)
    table = pd.DataFrame({
        "Hour": labels,
        "Predicted price, €/MWh": forecast.predicted_eur_mwh,
        "Low": forecast.low_eur_mwh,
        "High": forecast.high_eur_mwh,
        "Hours": forecast.is_predicted_cheapest_4.map({True: "4 cheapest hours", False: "Other hours"}),
    })
    bars = alt.Chart(table).mark_bar(cornerRadiusEnd=3).encode(
        x=hours_axis(labels),
        y=alt.Y("Predicted price, €/MWh:Q", title="€/MWh"),
        color=alt.Color("Hours:N", scale=alt.Scale(domain=["4 cheapest hours", "Other hours"], range=[CHEAP, OTHER])),
        tooltip=["Hour", *(alt.Tooltip(f"{name}:Q", format=".1f") for name in ("Predicted price, €/MWh", "Low", "High"))],
    )
    ranges = alt.Chart(table).mark_rule(color=INK, opacity=0.55, strokeWidth=1.5).encode(
        x=hours_axis(labels), y=alt.Y("Low:Q", title="€/MWh"), y2="High:Q")
    st.altair_chart(style(bars + ranges, 300), width="stretch", theme=None)
    st.caption("The thin lines show the range. It aims to hold the real price 8 times out of 10; its real score is below.")
    made = forecast.made_at_utc[0]
    if forecast.made_before_auction.all():
        st.caption(f"Made on {made:%d %B %Y at %H:%M} UTC, before the auction that set the real prices.")
    else:
        st.caption(f"Made on {made:%d %B %Y at %H:%M} UTC, after the auction. The real prices could already be known.")


def show_past_day(test: pd.DataFrame, errors: pd.DataFrame) -> None:
    year = test.german_date.iloc[-1].year
    st.subheader("Can you trust it? Compare any day")
    ranked = errors.model.sort_values(kind="stable")
    examples = {"A typical day": ranked.index[len(ranked) // 2], "Our worst day": ranked.index[-1]}
    choice = st.radio("Show", [*examples, "Choose a date"], horizontal=True)
    day = examples.get(choice) or st.date_input(
        f"Day in {year}", value=errors.index.max(), min_value=errors.index.min(), max_value=errors.index.max(),
        format="DD/MM/YYYY",
    )
    rows = test[test.german_date == day].reset_index(drop=True)
    if rows.empty:
        st.info("There are no results for this day.")
        return
    model, guess = errors.loc[day]
    st.write(
        f"{long_date(day)}. On average, our forecast was wrong by **{euros(model)}**, "
        f"and the best simple guess by {euros(guess)}."
    )
    labels = data.hour_labels(rows.german_hour)
    table = pd.DataFrame({
        "Hour": labels, "Predicted": rows.predicted_eur_mwh, "Low": rows.low_eur_mwh, "High": rows.high_eur_mwh,
        "Real": rows.price_eur_mwh,
    })
    long = table.melt("Hour", ["Real", "Predicted"], var_name="Line", value_name="Price")
    base = alt.Chart(long).encode(x=hours_axis(labels), y=alt.Y("Price:Q", title="€/MWh"))
    colour = alt.Color("Line:N", scale=alt.Scale(domain=["Real", "Predicted"], range=[INK, FORECAST]))
    band = alt.Chart(table).mark_area(color=FORECAST, opacity=0.15).encode(
        x=hours_axis(labels), y=alt.Y("Low:Q", title="€/MWh"), y2="High:Q")
    lines = base.mark_line(strokeWidth=2.5).encode(color=colour)
    nearest = alt.selection_point(nearest=True, on="pointerover", fields=["Hour"], empty=False)
    rule = (
        alt.Chart(table).mark_rule(color=MUTED)
        .encode(
            x=hours_axis(labels),
            opacity=alt.condition(nearest, alt.value(0.5), alt.value(0)),
            tooltip=["Hour", *(alt.Tooltip(f"{name}:Q", format=".1f") for name in ("Real", "Predicted", "Low", "High"))],
        )
        .add_params(nearest)
    )
    st.altair_chart(style(band + lines + rule, 300), width="stretch", theme=None)
    st.caption("The shaded area is the range we would have given: wide means less sure.")
    with st.expander("Show these prices as a table"):
        st.dataframe(table, hide_index=True, width="stretch")


def show_scores(test: pd.DataFrame, errors: pd.DataFrame, scores: pd.DataFrame) -> None:
    first, last = errors.index.min(), errors.index.max()
    scores = scores[(scores.year == last.year) & scores.model.isin(SHOWN)].set_index("model")
    ours, guesses = scores.average_error[MODEL], scores.average_error.drop([m for m in SHOWN if m.endswith(" weather")])
    st.subheader(f"The honest score for {last.year}: {1 - ours / guesses.min():.0%} better than the best simple guess")
    st.write(
        f"Average error in €/MWh, so shorter is better. Tested on {len(errors)} days, "
        f"{first.day} {first:%B} to {last.day} {last:%B}, always learning only from earlier days."
    )
    table = pd.DataFrame({
        "Method": [SHOWN[m] for m in scores.index],
        "Average error": scores.average_error.round(1),
        "Price in its 4 picked hours": scores.price_in_4_hours.round(1),
    }).sort_values("Average error")
    names = list(table["Method"])
    base = alt.Chart(table).encode(
        y=alt.Y("Method:N", sort=names, title=None, axis=alt.Axis(labelLimit=260, labelColor=INK, labelFontSize=13)),
        x=alt.X("Average error:Q", axis=None),
        tooltip=["Method", "Average error", "Price in its 4 picked hours"],
    )
    bars = base.mark_bar(cornerRadiusEnd=3, height=20).encode(
        color=alt.condition(alt.datum.Method == SHOWN[MODEL], alt.value(FORECAST), alt.value(OTHER))
    )
    values = base.mark_text(align="left", dx=6, color=INK, fontSize=13).encode(text=alt.Text("Average error:Q", format=".1f"))
    st.altair_chart(style(bars + values, 190), width="stretch", theme=None)

    picked, average = data.picked_and_average(test)
    week = scores.price_in_4_hours["average of the last 7 days"]
    worst = errors.model.idxmax()
    st.markdown(
        f"- **Using its 4 cheapest hours paid off:** they cost {euros(picked)} on average, against {euros(average)} "
        f"for all hours. The simple 7-day average gets close, at {euros(week)}.\n"
        f"- **It beat the best simple guess on {(errors.model < errors.guess).sum()} of {len(errors)} days,** so not always.\n"
        f"- **Its range held the real price in {data.share_in_range(test):.0%} of hours.** The aim is 80%.\n"
        f"- **It can be very wrong.** Its worst day was {worst.day} {worst:%B}, with an average error of "
        f"{euros(errors.model.max())}."
    )


@st.cache_data(ttl=60, show_spinner="Reading the forecast…")
def load() -> dict[str, pd.DataFrame]:
    return data.load()


def main() -> None:
    st.set_page_config(page_title="When is electricity cheapest tomorrow?", page_icon="⚡", layout="centered")
    st.title("When is electricity cheapest tomorrow?")
    st.write("Predicted hourly prices for Germany, from past prices, the calendar and weather forecasts.")
    try:
        tables = load()
    except data.NoData as problem:
        st.error(str(problem))
        return
    show_next_day(tables["forecast"])
    if tables["test"].empty or tables["scores"].empty:
        st.info("The model has not been tested on past days yet.")
    else:
        errors = data.daily_errors(tables["test"])
        show_past_day(tables["test"], errors)
        show_scores(tables["test"], errors, tables["scores"])
    st.divider()
    st.caption(
        "These are wholesale prices, before taxes and network fees. €100/MWh is 10 cents per kWh.  \n"
        "Prices: [Bundesnetzagentur | SMARD.de](https://www.smard.de/) via Energy-Charts. "
        "Weather: [Open-Meteo.com](https://open-meteo.com/). Both CC BY 4.0, changed: averaged and used to predict."
    )


main()
