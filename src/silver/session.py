"""One small Spark session set up for Delta Lake, and one way to save a table."""

from pathlib import Path

from pyspark.sql import DataFrame, SparkSession


def create() -> SparkSession:
    spark = (
        SparkSession.builder.appName("energy-lakehouse")
        .master("local[4]")
        .config("spark.sql.extensions", "io.delta.sql.DeltaSparkSessionExtension")
        .config("spark.sql.catalog.spark_catalog", "org.apache.spark.sql.delta.catalog.DeltaCatalog")
        # Never depend on the computer's own time zone.
        .config("spark.sql.session.timeZone", "UTC")
        # The default of 200 is meant for big data; ours is a few megabytes.
        .config("spark.sql.shuffle.partitions", "4")
        .config("spark.ui.enabled", "false")
        .config("spark.ui.showConsoleProgress", "false")
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")
    return spark


def save(table: DataFrame, path: Path, sort_by: list[str]) -> None:
    """Replace a whole Delta table. Delta swaps in the new version in one step."""
    # One file per table is plenty for this size.
    table.coalesce(1).sortWithinPartitions(*sort_by).write.format("delta").mode("overwrite").option(
        "overwriteSchema", "true"
    ).save(str(path))
