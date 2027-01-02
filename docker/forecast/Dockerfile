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

# Chronos, the ready-trained model, about 2 GB with what it needs. This PyTorch is the one without
# graphics card support, which is much smaller.
RUN pip install --no-cache-dir torch==2.16.0 --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir chronos-forecasting==3.0.0 transformers==5.27.1
ENV HF_HOME=/models
RUN python3 -c "from huggingface_hub import snapshot_download; \
snapshot_download('amazon/chronos-2', revision='915ec4364a8c2ad819c5cbfaf17fb092943969b0')" \
    && mkdir -p /models/hub/models--amazon--chronos-2/refs \
    && printf 915ec4364a8c2ad819c5cbfaf17fb092943969b0 > /models/hub/models--amazon--chronos-2/refs/main
# The model is in the image from here on, so the forecast never goes online for it.
ENV HF_HUB_OFFLINE=1

ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
