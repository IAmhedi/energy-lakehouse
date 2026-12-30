# Versions are pinned so everyone builds the same tables.
FROM spark:4.3.0-java21-python3

USER root

# Fetch Delta Lake once, while building the image, so runs need no network.
RUN echo ':quit' | /opt/spark/bin/spark-shell \
        --conf spark.jars.ivy=/tmp/ivy \
        --packages io.delta:delta-spark_4.3_2.13:4.5.0 \
    && cp /tmp/ivy/jars/*.jar /opt/spark/jars/ \
    && rm -rf /tmp/ivy

# The PostgreSQL client, used to publish Gold.
RUN python3 -m pip install --no-cache-dir "psycopg[binary]==3.3.11"

# Let plain `python3` find the PySpark that comes with Spark.
RUN site="$(python3 -c 'import site; print(site.getsitepackages()[0])')" \
    && mkdir -p "$site" \
    && ls -d /opt/spark/python /opt/spark/python/lib/py4j-*.zip > "$site/spark.pth"

ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
