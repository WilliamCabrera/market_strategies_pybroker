FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends make \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# El código y los datos se montan como volumen en /app (ver docker-compose.yml)
ENV IN_DOCKER=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp
