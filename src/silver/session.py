"""One small Spark session, set up for Delta Lake."""

from pyspark.sql import SparkSession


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
