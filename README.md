# Energy Lakehouse

**When is electricity cheapest, and can we predict it?**

![Dashboard of German electricity prices in 2026: cheapest at 13:00, most expensive at 19:00](dashboard/dashboard.png)

**What the data says so far:**

- **The cheapest hour moved from 03:00 in 2019 to 13:00 in 2026.** Midday was the cheapest time in 4 of 12 months in 2019, and in 9 of 12 in 2026.
- **Winter is different.** In January, November and December 2026, power was still cheapest at night.
- **Weekends are cheaper:** by 27% on average in 2026.
- **Prices fell below zero in 474 hours of 2026.**
- **Next-day prices can be predicted better than by guessing.** The forecast's average error in 2026 was €18.9/MWh, 44% lower than the best simple guess.

For the dashboard, 2026 covers 1 January to 27 December. The forecast was tested on the whole year.

## What is in it

| Part | What it does |
|---|---|
| Bronze | Stores raw electricity prices and weather, as received |
| Silver | Cleans, tests and joins the data |
| Gold | Serves ready-to-use tables for BI and AI |
| Dashboard | Shows when electricity is cheap and expensive |
| Forecast | Predicts the next day's prices |
| Web page | Shows the forecast and how far it can be trusted |
| Daily run | Does all of it every morning, with Airflow |
| [Cloud cost](docs/cloud-cost.md) | Estimates what it would cost on Azure, and how to keep that low |

- **BI stream:** a dashboard of the cheapest and most expensive hours
- **AI stream:** a next-day price forecast

## Quick start

You need Git, Python 3.12 and Docker Desktop, running. The Docker images take several gigabytes, and the first download of the data up to about fifteen minutes.

```powershell
git clone https://github.com/IAmhedi/energy-lakehouse.git
cd energy-lakehouse
Copy-Item .env.example .env
```

Open `.env` and choose a password for the local database. Then run these one after another:

```powershell
python -m src.bronze.load
docker compose run --rm spark
docker compose run --rm gold
docker compose run --rm forecast python3 -m src.forecast.evaluate
docker compose up -d app
```

Open http://localhost:8501 to see how well the forecast did. To get a new forecast every morning, [let Airflow run everything](#run-everything-every-day). The sections below explain each step.

## Run Bronze

You need Python 3.12 and nothing else: no packages, API keys or Docker. Run these from the project folder.

Download prices from 2019 to today, weather to yesterday and weather forecasts to tomorrow (up to about fifteen minutes the first time, because requests are spaced out to respect the APIs' limits):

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

**Each source ends on a different day.** Today's prices were already set yesterday, today's weather is not over yet, and tomorrow's weather is only a forecast.

Both commands exit with `0` if all is well and `1` if anything failed. Wrong options to a command exit with `2`.

## What Bronze stores

| Source | Content | Together, the files hold |
|---|---|---|
| `prices` | German day-ahead prices (zone DE-LU), EUR/MWh | Every German local day |
| `weather` | Temperature (°C), wind speed at 100 m (km/h) and solar radiation (W/m²) for Hamburg, Berlin, Cologne, Frankfurt and Munich | Every UTC hour |
| `weather_forecast` | The same weather values for the same cities, as forecast 48 hours ahead. From 18 February 2024, when the archive becomes complete | Every UTC hour |
| `wind_forecast` | Wind speed at 100 m, as forecast 48 hours ahead, for seven places with many wind turbines nearby: three at sea, two near the North Sea coast and two inland. From the same day | Every UTC hour |

```text
data/bronze/prices/year=2019/response.json.gz            the exact API response, compressed
data/bronze/prices/year=2019/_manifest.json              URL, fetch time, SHA-256 checksum, licence, row count
data/bronze/prices/year=2027/month=01/response.json.gz   the current year's prices, one file per month
```

`data/` is not in Git. Anyone can rebuild it with the command above.

**Running it again is safe.** Finished files are skipped, and open ones are downloaded again. A year or month counts as finished once it was downloaded more than a week after its end, because recent values can still be revised. Damaged files are found by their checksum and downloaded again.

**The current year's prices come by month.** The price API sometimes times out, above all on large requests. Small ones are easier to repeat, and one failed month does not lose the others.

**Looking for corrections may fail.** If a saved file already has every day asked for, a failed new download is only a warning. The file is kept, and the next run tries again.

**Incomplete responses are never saved.** Each one is checked for its date range, gaps, duplicates and empty values. If a check fails, the previous file stays as it was.

## Set up Docker

Silver and Gold need Docker Desktop, running. Before the first start, copy `.env.example` to `.env`, open it and choose a password for the local PostgreSQL. Git ignores `.env`.

```powershell
Copy-Item .env.example .env
```

## Run Silver

The first command also builds the image, which downloads Spark (about 800 MB) and Delta Lake once.

Rebuild all five tables from Bronze:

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
| `weather_forecast_hourly` | One city, one hour, as forecast 48 hours ahead |
| `wind_forecast_hourly` | One windy place, one hour, as forecast 48 hours ahead |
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

**The forecast table does not cheat.** Next-day prices are set around noon the day before. So the inputs are only the calendar, yesterday's prices (already published by then), older prices from the last seven days, and weather and wind forecasts made 48 hours ahead. The actual weather is left out. A test changes everything from the predicted day onwards and proves that the inputs stay the same.

**Delta Lake is the main copy, PostgreSQL is a copy for Power BI.** All three tables are replaced together in one transaction and compared with Delta Lake before it completes. If anything fails, PostgreSQL keeps its old tables.

**Clock changes:** when 02:00 is skipped in March, 01:00 stands in for it in the history. When 02:00 happens twice in October, the two are averaged.

## Run the forecast

Predict the day after the newest prices. To predict tomorrow, run Bronze, Silver, Gold and this **before noon German time**, when the auction closes:

```powershell
docker compose run --rm forecast
```

Repeat the test on past years (about 20 minutes, because Chronos predicts two years day by day):

```powershell
docker compose run --rm forecast python3 -m src.forecast.evaluate
```

Run the forecast tests:

```powershell
docker compose run --rm forecast python3 -m unittest tests.test_forecast
```

| Table | One row is |
|---|---|
| `price_forecast` | One predicted hour, with its likely range. A saved forecast is never rewritten, and it records whether it was made before the auction closed |
| `forecast_test` | One hour of 2026, with the predicted price, its range and the real price |
| `forecast_scores` | One model in one year |

They are stored like Gold: Delta Lake is the main copy, PostgreSQL the second.

## How good is the forecast?

The model was chosen on 2025, then tested on 2026. It learns again each month, only from the two years before. The version without weather came first and was tested on 2026 too; the decision to add weather was still made on 2025, where it cut the error from 17.7 to 14.9. Wind from the windy places was added later in the same way: on 2025 it cut the error to 14.0, and on 2026 from 22.3 to 20.8.

Chronos was added last, again because of 2025: the error fell from 14.0 to 13.0. It was the simplest idea that clearly helped; a mix of five models was only 0.1 better. Swapping in LightGBM or CatBoost, adding neighbouring countries' weather, or predicting demand, wind and solar power first did not clearly help. On 2026 it then cut the error from 20.8 to 18.9.

| 2026 | Average error, €/MWh | Real price in the 4 hours it picked as cheapest, €/MWh |
|---|---|---|
| Same hour yesterday | 35.7 | 71.5 |
| Average of the last 7 days | 38.7 | 67.5 |
| Half of each | 33.9 | 68.5 |
| Both models, without weather | 25.8 | 67.0 |
| Linear regression, with weather | 21.8 | 67.0 |
| Gradient boosting, with weather | 22.6 | 66.3 |
| Both models, with weather | 20.8 | 65.9 |
| Chronos, with weather | 18.6 | 65.5 |
| **All three, with weather (used)** | **18.9** | **65.5** |
| *Knowing the real prices* | *0* | *63.6* |

- **Weather forecasts help:** they cut the error of our own two models by 19%, and in every month of 2026. Almost a third of that comes from the wind in the windy places: the five cities are where people live, not where the turbines are.
- **It predicts prices clearly better** than any simple guess, in every month.
- **It finds cheap hours only a little better.** The average of the last 7 days is close: both get about 3 of the 4 cheapest hours right.
- **It is weakest from September to December.** From October to December it guessed about €11/MWh too low on average.
- **Its range is a little too narrow.** Each forecast has a low and a high price that should hold the real price in 80% of hours. In 2026 they held it in 73%, and in March and September only in 53%.

**How is the range made?** We predict the last 60 days as if they were unknown, and look at how wrong that was around the same hour of the day. The range leaves out the lowest and the highest 10% of those errors. It was chosen on 2025 among five versions. There it holds 79%. It is too narrow when prices suddenly become wilder than in the last 60 days. It was not adjusted after seeing 2026, because then the test would no longer be honest.

**Why forecasts from 48 hours ahead?** The archive offers fixed distances. 24 hours ahead would include forecasts made after the noon auction, which is cheating. 48 hours is always early enough, so real use could do slightly better with fresher forecasts.

**Why three models?** Linear regression is easy to explain; gradient boosting finds patterns that are not straight lines; [Chronos-2](https://huggingface.co/amazon/chronos-2) is a free model from Amazon that has already learned from many kinds of time series. They make different mistakes, so on 2025 their average beat each of them. On 2026 Chronos alone was slightly better. The average stays, because changing it after seeing 2026 would be choosing with the answers in hand.

**Could Chronos have seen these prices before?** It is published ready trained, in October 2025, so some prices of 2025 could have been in its training. Those of 2026 could not, which makes 2026 the fairer test.

**Why not Spark?** About 70,000 rows fit easily in one small Python program. It starts faster and needs less memory.

## Run everything every day

Airflow runs the steps above by itself, in this order:

```text
prices ────────────────────────────────────┐
                                           ├─→ Silver → Gold → forecast
weather → weather forecast → wind forecast ┘
```

Build the images once, then start it. The Airflow image is large (about 3.4 GB):

```powershell
docker compose build
```

```powershell
docker compose up -d airflow
```

It starts a first run straight away. Open http://localhost:8080 to follow it. The user is `admin`, and this shows the password Airflow made up:

```powershell
docker compose exec airflow cat simple_auth_manager_passwords.json.generated
```

- **Every day at 08:00 German time.** The auction closes at noon, which leaves time for problems. The computer must be awake and Docker Desktop running.
- **Downloads are tried up to 7 times,** half an hour apart. If one still fails, nothing after it runs, and the tables stay as they were.
- **Started late?** The missed morning runs as soon as Airflow is back. Once the auction has closed, the tables are still updated but the forecast is skipped, so the record never holds a late "prediction".
- **Each step runs in its own image,** the same as by hand. Airflow only gives the orders. Do not start steps by hand during a run, because both would write the same files.

Turn it off with `docker compose stop airflow`. Until then, it starts again together with Docker.

Run its tests:

```powershell
docker compose run --rm --no-deps airflow python -m unittest tests.test_daily
```

**Why Airflow and not a simple timer?** A timer only starts things. Airflow knows the order, repeats only the step that failed, and keeps a history of every run.

**What would change for production?** This is Airflow's simple mode for one computer, which its makers do not recommend for production. Also, to start the other containers it controls Docker, which is almost as powerful as controlling the computer. That is acceptable here because only this computer can reach it. A client would get a managed Airflow or Kubernetes, with limited rights and alerts when a run fails.

## What would it cost in the cloud?

About €25 a month on Azure if it is built to match its size, and about €1,230 on a large managed platform. The work takes under five minutes a day, so nearly all the money goes to what stays on in between. [The cost note](docs/cloud-cost.md) has the details, the prices and the script that does the sums.

## Open the forecast page

```powershell
docker compose up -d app
```

Then open http://localhost:8501. It shows the next day's cheapest hours and the likely range of each price, compares the predicted and real prices of any day in the test, and gives the model's score, including its worst day. Stop it with `docker compose stop app`.

Run its tests:

```powershell
docker compose run --rm app python3 -m unittest tests.test_app
```

- **It only reads PostgreSQL,** and its connection is read-only, so opening the page never changes anything.
- **Only this computer can reach it.** Putting it online would need hosting, and a check of the weather licence below.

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
- `weather` is a record of what happened. A fair price forecast must not use it as if it had been known in advance, so the model only uses `weather_forecast` and `wind_forecast`.

## Sources and licences

The code is under the [MIT licence](LICENSE). The data is not: it keeps the licences of its sources.

- **Prices:** [Bundesnetzagentur | SMARD.de](https://www.smard.de/), through the [Energy-Charts API](https://api.energy-charts.info/) by Fraunhofer ISE. Licence: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- **Weather and weather forecasts:** [Weather data by Open-Meteo.com](https://open-meteo.com/). Licence: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The free API is for **non-commercial use only**; commercial use needs a paid plan.

The Federal Network Agency is reviewing how wholesale prices will be licensed in future. On 1 January 2027, [its terms](https://www.smard.de/home/datennutzung) still offered them under CC BY 4.0. Check both sources' current terms before you reuse the data.

The Power BI file contains a copy of the hourly prices and weather, under the same licences.

Bronze stores them unchanged. Silver converts, averages and joins them. Gold ranks and compares the prices.

## Built with

Python, SQL, Spark, scikit-learn, Chronos, Airflow, PostgreSQL, Docker, Power BI and Streamlit
