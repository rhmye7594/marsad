# منظومة الرصد البيئي والنهري — single small container (app + scheduler)
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Africa/Cairo

WORKDIR /app

# psql client is used by the backup command; curl by the healthcheck
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client curl \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY scripts ./scripts

RUN useradd --create-home --uid 10001 marsad \
 && mkdir -p /app/data/logs /app/data/backups \
 && chown -R marsad:marsad /app
USER marsad

EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s \
  CMD curl -fsS http://127.0.0.1:8000/healthz || exit 1

# Honour $PORT when the host assigns one (Render, Cloud Run), default 8000.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
