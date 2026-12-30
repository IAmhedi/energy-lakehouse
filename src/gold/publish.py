"""Copy the Gold tables to PostgreSQL. Readers see all the old tables or all the new ones."""

from pathlib import Path

import psycopg
from psycopg import sql
from pyspark.sql import DataFrame

SCHEMA_SQL = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
ORDER = {"calendar": "german_date", "price_hours": "hour_utc", "forecast_features": "hour_utc"}


class PublishError(Exception):
    pass


def publish(tables: dict[str, DataFrame], schema: str = "public") -> dict[str, int]:
    """Connection details come from the standard PGHOST, PGUSER, PGPASSWORD... variables."""
    # Fetch everything first, so the database is only busy for the copy itself.
    data = {name: [tuple(row) for row in tables[name].orderBy(key).collect()] for name, key in ORDER.items()}
    try:
        with psycopg.connect(connect_timeout=10) as connection, connection.cursor() as cursor:
            # Leaving this block normally commits everything; any error undoes everything.
            cursor.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            cursor.execute(SCHEMA_SQL)
            for name, key in ORDER.items():
                table = sql.Identifier(name)
                columns = sql.SQL(", ").join(map(sql.Identifier, tables[name].columns))
                with cursor.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(table, columns)) as copy:
                    for row in data[name]:
                        copy.write_row(row)
                # Read it all back: the copy must be identical to Delta Lake.
                cursor.execute(
                    sql.SQL("SELECT {} FROM {} ORDER BY {}").format(columns, table, sql.Identifier(key))
                )
                if cursor.fetchall() != data[name]:
                    raise PublishError(f"{name} in PostgreSQL does not match Delta Lake")
    except psycopg.Error as error:
        raise PublishError(f"PostgreSQL: {error}") from error
    return {name: len(rows) for name, rows in data.items()}
