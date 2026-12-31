# Streamlit needs an older pyarrow than the forecast, so the page has its own image.
FROM python:3.12-slim

RUN pip install --no-cache-dir streamlit==1.69.0 pandas==3.1.2 "psycopg[binary]==3.3.11" tzdata==2026.6

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app
WORKDIR /app
# A web page has no reason to run as root.
RUN useradd --create-home app
USER app
