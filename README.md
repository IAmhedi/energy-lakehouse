# Energy Lakehouse

**When is electricity cheapest, and can we predict it?**

![Dashboard of German electricity prices in 2026: cheapest at 13:00, most expensive at 19:00](dashboard/dashboard.png)

**What the data says so far:**

- **The cheapest hour moved from 03:00 in 2019 to 13:00 in 2026.** Midday was the cheapest time in 4 of 12 months in 2019, and in 9 of 12 in 2026.
- **Winter is different.** In January, November and December 2026, power was still cheapest at night.
- **Weekends are cheaper:** by 27% on average in 2026.
- **Prices fell below zero in 474 hours of 2026.**
- **Next-day prices can be predicted better than by guessing.** The forecast's average error in 2026 was €25.8/MWh, 24% lower than the best simple guess.

2026 covers 1 January to 27 December.

> 🚧 Work in progress. The data pipeline, the dashboard and a first forecast are ready. Weather forecasts as an extra input, a Streamlit page and daily runs come next.

## Plan

| Layer | What it does | Status |
|---|---|---|
| Bronze | Stores raw electricity prices and weather, as received | Ready |
| Silver | Cleans, tests and joins the data | Ready |
| Gold | Serves ready-to-use tables for BI and AI | Ready |
| Dashboard | Shows when electricity is cheap and expensive | Ready |
| Forecast | Predicts the next day's prices | First version ready |

- **BI stream:** a dashboard of the cheapest and most expensive hours
- **AI stream:** a next-day price forecast

## Run Bronze

You need Python 3.12 and nothing else: no packages, API keys or Docker. Run these from the project folder.

Download prices from 2019 to today and weather to yesterday (about five minutes, because requests are spaced out to respect the APIs' limits):

```powershell
python -m src.bronze.load
```

Choose a source and years:

```powershell
python -m src.bronze.load --source prices --from-year 2024 --to-year 2025
```

Check the saved files without using the network:

```powershell
python -m src.bronze.check
```

Run the Bronze tests, which don't use the network either:

```powershell
python -m unittest
```

**Prices run one day ahead of the weather,** because today's prices were already set yesterday.

Both commands exit with `0` if all is well and `1` if anything failed. Wrong options to a command exit with `2`.

## What Bronze stores

| Source | Content | One file per year holds |
|---|---|---|
| `prices` | German day-ahead prices (zone DE-LU), EUR/MWh | Every German local day |
| `weather` | Temperature (°C), wind speed at 100 m (km/h) and solar radiation (W/m²) for Hamburg, Berlin, Cologne, Frankfurt and Munich | Every UTC hour |

```text
data/bronze/prices/year=2019/response.json.gz   the exact API response, compressed
data/bronze/prices/year=2019/_manifest.json     URL, fetch time, SHA-256 checksum, licence, row count
```

`data/` is not in Git. Anyone can rebuild it with the command above.

**Running it again is safe.** Finished years are skipped. The current year is downloaded again and replaces its old file. A year counts as finished once it was downloaded on or after 8 January of the next year, because recent weather can still be revised. Damaged files are found by their checksum and downloaded again.

**Incomplete responses are never saved.** Each one is checked for its date range, gaps, duplicates and empty values. If a check fails, the previous file stays as it was.

## Set up Docker

Silver and Gold need Docker Desktop, running. Before the first start, copy `.env.example` to `.env`, open it and choose a password for the local PostgreSQL. Git ignores `.env`.

```powershell
Copy-Item .env.example .env
```

## Run Silver

The first command also builds the image, which downloads Spark (about 800 MB) and Delta Lake once.

Rebuild all three tables from Bronze:

```powershell
docker compose run --rm spark
```

The build exits with `0` if all is well and `1` if a check failed.

## What Silver stores

Each table is a Delta Lake table in `data/silver/`. All times are in UTC, and the price tables also have the German date and hour.

| Table | One row is |
|---|---|
| `price_intervals` | One original price, lasting 60 or 15 minutes |
| `weather_hourly` | One city, one hour |
| `price_weather_hourly` | One hour, with its price and the average weather of the five cities |

- **Hourly price:** the average of the hour's prices. The lowest and highest are kept too, because 15-minute prices can differ a lot within an hour.
- **Solar radiation:** taken from the next timestamp, because each value describes the hour that just ended.
- **Negative prices:** kept. They are real.
- **First price hour of 2019:** kept, with temperature and wind empty, because weather starts an hour later.
- **Newest day:** kept without weather, which is only known afterwards. If the weather is more than a day behind, the build stops.

**Bad data stops the build.** Before anything is written, Silver checks Bronze's checksums, row counts, duplicates, missing hours, empty values and impossible values. If a check fails, the old tables stay as they were.

**Every run rebuilds everything.** The data is small, so this is simpler and safer than updating parts of it. Each table is replaced in one step, and Delta Lake keeps its earlier versions.

**Does this need Spark?** No. A few megabytes would run faster and cheaper in a lighter tool. Spark is here to show a pattern that also works when the data no longer fits on one machine.

## Run Gold

Rebuild the Gold tables from Silver and copy them to PostgreSQL, which starts by itself:

```powershell
docker compose run --rm gold
```

Run the tests for Bronze, Silver and Gold (a few minutes):

```powershell
docker compose run --rm gold python3 -m unittest
```

Stop PostgreSQL when you are done. Its data is kept:

```powershell
docker compose stop
```

## What Gold stores

| Table | One row is | Used for |
|---|---|---|
| `price_hours` | One hour: price, weather, rank within its day, and flags for the 4 cheapest, the 4 most expensive and below zero | Dashboard |
| `calendar` | One German day: month, weekday, weekend and national holiday | Dashboard and forecast |
| `forecast_features` | One hour to predict, with only facts known the day before. Includes the next day, whose price is still empty | Forecast |

**The forecast table does not cheat.** Next-day prices are set around noon the day before. So the inputs are only the calendar, yesterday's prices (already published by then) and older prices from the last seven days. The actual weather of the predicted day is left out. A test changes everything from the predicted day onwards and proves that the inputs stay the same.

**Delta Lake is the main copy, PostgreSQL is a copy for Power BI.** All three tables are replaced together in one transaction and compared with Delta Lake before it completes. If anything fails, PostgreSQL keeps its old tables.

**Clock changes:** when 02:00 is skipped in March, 01:00 stands in for it in the history. When 02:00 happens twice in October, the two are averaged.

## Run the forecast

Predict the day after the newest prices. To predict tomorrow, run Bronze, Silver, Gold and this **before noon German time**, when the auction closes:

```powershell
docker compose run --rm forecast
```

Repeat the test on past years (about half a minute):

```powershell
docker compose run --rm forecast python3 -m src.forecast.evaluate
```

Run the forecast tests:

```powershell
docker compose run --rm forecast python3 -m unittest tests.test_forecast
```

| Table | One row is |
|---|---|
| `price_forecast` | One predicted hour. A saved forecast is never rewritten, and it records whether it was made before the auction closed |
| `forecast_test` | One hour of 2026, with the predicted and the real price |
| `forecast_scores` | One model in one year |

They are stored like Gold: Delta Lake is the main copy, PostgreSQL the second.

## How good is the forecast?

The model was chosen on 2025, then tested once on 2026 (1 January to 27 December). It learns again each month, only from the two years before.

| 2026 | Average error, €/MWh | Real price in the 4 hours it picked as cheapest, €/MWh |
|---|---|---|
| Same hour yesterday | 35.7 | 72.0 |
| Average of the last 7 days | 38.6 | 68.0 |
| Half of each | 33.9 | 69.0 |
| Linear regression | 26.2 | 69.0 |
| Gradient boosting | 28.4 | 68.8 |
| **Average of both models (used)** | **25.8** | **67.5** |
| *Knowing the real prices* | *0* | *64.1* |

- **It predicts prices clearly better** than any simple guess, in every month of 2026.
- **It finds cheap hours only slightly better.** The average of the last 7 days is almost as good: both get about 3 of the 4 cheapest hours right.
- **It is weakest from September to December,** when errors were largest. From October to December it also guessed about €13/MWh too low on average. It knows nothing about the coming weather yet.

**Why two models?** Linear regression is easy to explain; gradient boosting finds patterns that are not straight lines. They make different mistakes, so their average beats both.

**Why not Spark?** About 70,000 rows fit easily in one small Python program. It starts faster and needs less memory.

## Open the dashboard

Open `dashboard/energy-dashboard.pbix` in Power BI Desktop, which is free. The data is saved inside the file, so it opens without Docker.

To load newer data, rebuild Bronze, Silver and Gold, keep Docker running and click **Refresh**. Sign in as described below.

| File in `dashboard/` | What it is |
|---|---|
| `energy-dashboard.pbix` | The Power BI report |
| `measures.dax` | Its formulas, with a check against numbers calculated in PostgreSQL |
| `energy-theme.json` | Its colours and fonts |
| `mockup.html` | The design drawn before building it |

- **Each hour is compared with its own day,** so expensive months do not hide the daily pattern.
- **Blue always means cheap and orange always means expensive.** The colour scale is fixed, so years can be compared.
- **Titles are formulas,** so they stay true when a filter changes.

## Connect Power BI to your own copy

1. In Power BI Desktop, choose **Get data > PostgreSQL database**.
2. Server: `localhost`. Database: `energy`. Mode: **Import**.
3. When asked to sign in, choose **Database**. User: `energy`. Password: the one in your `.env` file.
4. Select `public.calendar` and `public.price_hours`.
5. In the model view, check that they are linked by `german_date`, with one calendar day to many hours.

If Power BI warns that the connection is not encrypted, you can accept it here: PostgreSQL only listens on your own computer.

Changing the password in `.env` later does not change it in a PostgreSQL that already exists.

## Things to know about the data

- Prices come in 60-minute steps until 30 September 2025 and in 15-minute steps from 1 October 2025.
- Price years follow German local time and weather years follow UTC, so the first price hour of 2019 has no matching weather.
- Solar radiation is the average of the hour *before* its timestamp. Price timestamps mark the *start* of their period.
- The weather is a record of what happened, not a forecast made the day before. A fair next-day price forecast must not use it as if it had been known in advance.

## Sources and licences

- **Prices:** [Bundesnetzagentur | SMARD.de](https://www.smard.de/), through the [Energy-Charts API](https://api.energy-charts.info/) by Fraunhofer ISE. Licence: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- **Weather:** [Weather data by Open-Meteo.com](https://open-meteo.com/). Licence: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The free API is for **non-commercial use only**; commercial use needs a paid plan.

Bronze stores both unchanged. Silver converts, averages and joins them. Gold ranks and compares the prices.

## Planned stack

Python, SQL, Spark, scikit-learn, Airflow, PostgreSQL, Docker, Power BI and Streamlit
