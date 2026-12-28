# Energy Lakehouse

**When is electricity cheapest, and can we predict it?**

> 🚧 Work in progress. Bronze is ready; Silver is next.

## Plan

| Layer | What it does | Status |
|---|---|---|
| Bronze | Stores raw electricity prices and weather, as received | Ready |
| Silver | Cleans, tests and joins the data | Next |
| Gold | Serves ready-to-use tables for BI and AI | Planned |

- **BI stream:** a dashboard of the cheapest and most expensive hours
- **AI stream:** a next-day price forecast

## Run Bronze

You need Python 3.12 and nothing else: no packages, API keys or Docker. Run these from the project folder.

Download everything from 2019 to yesterday (about five minutes, because requests are spaced out to respect the APIs' limits):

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

Run the tests, which don't use the network either:

```powershell
python -m unittest
```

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

## Things to know about the data

- Prices come in 60-minute steps until 30 September 2025 and in 15-minute steps from 1 October 2025.
- Price years follow German local time and weather years follow UTC, so the first price hour of 2019 has no matching weather.
- Solar radiation is the average of the hour *before* its timestamp. Price timestamps mark the *start* of their period.
- The weather is a record of what happened, not a forecast made the day before. A fair next-day price forecast must not use it as if it had been known in advance.

## Sources and licences

- **Prices:** [Bundesnetzagentur | SMARD.de](https://www.smard.de/), through the [Energy-Charts API](https://api.energy-charts.info/) by Fraunhofer ISE. Licence: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- **Weather:** [Weather data by Open-Meteo.com](https://open-meteo.com/). Licence: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The free API is for **non-commercial use only**; commercial use needs a paid plan.

Bronze stores both unchanged. Later layers will clean and combine them.

## Planned stack

Python, SQL, Spark, Airflow, PostgreSQL, Docker and Power BI
