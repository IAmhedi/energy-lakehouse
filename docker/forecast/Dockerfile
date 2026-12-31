# No Spark here: about 70,000 rows fit easily in one small Python program.
# Versions are pinned so everyone gets the same forecast.
FROM python:3.12-slim

RUN pip install --no-cache-dir \
        scikit-learn==1.10.0 \
        pandas==3.1.2 \
        pyarrow==27.0.0 \
        deltalake==1.7.0 \
        "psycopg[binary]==3.3.11" \
        tzdata==2026.6

ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
