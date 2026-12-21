# syntax=docker/dockerfile:1
# One image: the FastAPI backend serving the built React dashboard.

# ---- 1. build the dashboard ----
FROM node:22-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---- 2. runtime ----
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV=production \
    HOST=0.0.0.0 \
    PORT=8000 \
    DB_PATH=/data/finops.db \
    BACKUP_DIR=/data/backups \
    STATIC_DIR=/app/static \
    SCHEDULER_ENABLED=true

WORKDIR /app
COPY backend/requirements.txt ./
RUN pip install -r requirements.txt
COPY backend/finops ./finops
COPY --from=ui /ui/dist ./static

# Run as a non-root user; /data is the only writable location (mount a volume here).
RUN useradd --system --uid 10001 --home /app finops \
    && mkdir -p /data/backups && chown -R finops /data
USER finops
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os,urllib.request as u; u.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8000'), timeout=4)"

# Exactly one process: it also runs the daily ingest scheduler, so do not scale this out.
CMD ["python", "-m", "finops.cli", "serve"]
