"""The daily run: download new data, rebuild the tables, then predict the next day.

Airflow only gives the orders. Each step runs in the same Docker image as when it is started by hand.
"""

import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from airflow.providers.docker.operators.docker import DockerOperator
from airflow.sdk import DAG
from airflow.timetables.trigger import CronTriggerTimetable
from docker.types import Mount

GERMANY = "Europe/Berlin"
# Docker starts the steps from outside this container, so it needs the folder's path on the computer.
PROJECT = Mount(target="/app", source=os.environ["PROJECT_DIR"], type="bind")
# For the steps that use PostgreSQL. The password is private, so Airflow's pages do not show it.
DATABASE = {"PGHOST": "postgres", "PGUSER": "energy", "PGDATABASE": "energy"}
PASSWORD = {"PGPASSWORD": os.environ["POSTGRES_PASSWORD"]}
AUCTION_IS_OVER = 99  # the forecast's exit code for "too late", which is not a failure


def step(name: str, image: str, command: str, **options) -> DockerOperator:
    return DockerOperator(
        task_id=name,
        image=f"energy-lakehouse-{image}",
        command=f"python3 -m {command}",
        mounts=[PROJECT],
        mount_tmp_dir=False,
        network_mode="energy-lakehouse_default",
        auto_remove="force",
        **options,
    )


def download(source: str) -> DockerOperator:
    """A website that is down often comes back, so keep trying until about 11:00."""
    return step(
        f"download_{source}",
        "forecast",  # any image with Python will do
        f"src.bronze.load --source {source}",
        retries=6,
        retry_delay=timedelta(minutes=30),
    )


with DAG(
    dag_id="daily",
    description="Download, rebuild, predict",
    # 08:00 in Germany leaves four hours before the auction closes at noon.
    schedule=CronTriggerTimetable("0 8 * * *", timezone=GERMANY),
    start_date=datetime(2027, 1, 1, tzinfo=ZoneInfo(GERMANY)),
    catchup=False,  # missed days are not repeated one by one: a run loads everything that is missing
    max_active_runs=1,  # two runs would write the same files
    default_args={"retries": 1, "retry_delay": timedelta(minutes=2), "execution_timeout": timedelta(hours=1)},
) as dag:
    silver = step("build_silver", "spark", "src.silver.build")
    gold = step("build_gold", "spark", "src.gold.build", environment=DATABASE, private_environment=PASSWORD)
    forecast = step(
        "forecast",
        "forecast",
        "src.forecast.predict --only-before-auction",
        environment=DATABASE | {"OMP_NUM_THREADS": "4"},
        private_environment=PASSWORD,
        skip_on_exit_code=AUCTION_IS_OVER,
    )

    # The three weather sources share one website and its limits, so they take turns.
    download("weather") >> download("weather_forecast") >> download("wind_forecast") >> silver
    download("prices") >> silver >> gold >> forecast
