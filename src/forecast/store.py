"""Read Gold, and save forecasts in Delta Lake and PostgreSQL. No Spark needed."""

from pathlib import Path

import pandas as pd
import psycopg
from deltalake import DeltaTable, write_deltalake
from psycopg import sql

GOLD = Path(__file__).resolve().parents[2] / "data" / "gold"
SCHEMA_SQL = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")


class ForecastError(Exception):
    pass


def read_features(gold: Path) -> pd.DataFrame:
    path = gold / "forecast_features"
    if not DeltaTable.is_deltatable(str(path)):
        raise ForecastError(f"{path} is missing; run Gold first")
    rows = DeltaTable(path).to_pandas(engine="datafusion").sort_values("hour_utc", ignore_index=True)
    rows["german_date"] = pd.to_datetime(rows["german_date"])
    return rows


def read(gold: Path, name: str) -> pd.DataFrame | None:
    path = gold / name
    return DeltaTable(path).to_pandas(engine="datafusion") if DeltaTable.is_deltatable(str(path)) else None


def save(gold: Path, name: str, rows: pd.DataFrame, mode: str) -> None:
    """mode is "append" or "overwrite". Either happens completely or not at all."""
    rows = rows.assign(german_date=rows["german_date"].dt.date) if "german_date" in rows else rows
    write_deltalake(gold / name, rows.reset_index(drop=True), mode=mode,
                    schema_mode="overwrite" if mode == "overwrite" else "merge")  # older rows may have fewer columns


def publish(gold: Path, names: list[str], schema: str = "public") -> None:
    """Copy whole tables to PostgreSQL. Readers see all the old rows or all the new ones."""
    try:
        with psycopg.connect(connect_timeout=10) as connection, connection.cursor() as cursor:
            cursor.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            cursor.execute(SCHEMA_SQL)
            for name in names:
                rows = read(gold, name)
                for column in rows.select_dtypes("datetimetz"):
                    rows[column] = rows[column].dt.tz_localize(None)  # still UTC, like the other tables
                rows = rows.astype(object).where(rows.notna(), None)
                data = [tuple(row) for row in rows.itertuples(index=False)]
                table, columns = sql.Identifier(name), sql.SQL(", ").join(map(sql.Identifier, rows.columns))
                cursor.execute(sql.SQL("DELETE FROM {}").format(table))
                with cursor.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(table, columns)) as copy:
                    for row in data:
                        copy.write_row(row)
                cursor.execute(sql.SQL("SELECT {} FROM {}").format(columns, table))
                if sorted(cursor.fetchall()) != sorted(data):
                    raise ForecastError(f"{name} in PostgreSQL does not match Delta Lake")
    except psycopg.Error as error:
        raise ForecastError(f"saved in Delta Lake, but not in PostgreSQL: {error}") from error
