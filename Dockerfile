# TerraPulse backend image: FastAPI API + job worker, with the built frontend and Chromium (PDF export).
# One image, two processes: see docker-compose.yml. Everything the app writes, and the reference data it reads
# (data/Shapefiles, data/boundaries), lives on the volume mounted at /app/data.

# ---- 1. frontend build ----------------------------------------------------------------------------------------
FROM node:22-bookworm-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# the app imports ../config/references.json (shared with the backend)
COPY config/references.json /src/config/references.json
RUN npm run build

# ---- 2. backend runtime ---------------------------------------------------------------------------------------
FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_RETRIES=10 \
    PIP_DEFAULT_TIMEOUT=60 \
    PYTHONPATH=/app/backend \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    TERRAPULSE_HOST=0.0.0.0
WORKDIR /app

# Python dependencies (wheels bundle GDAL/PROJ). The cache mount keeps downloaded wheels between builds, so a
# build interrupted by a network error resumes instead of downloading everything again.
COPY backend/requirements.txt backend/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip pip install -r backend/requirements.txt
# Chromium headless shell and its system libraries, for PDF export (Playwright's bundled Node needs libatomic1
# first). Headless launches use only the shell, so the full browser (~450 MB more) is not installed.
RUN echo 'Acquire::Retries "5";' > /etc/apt/apt.conf.d/80-retries \
 && apt-get update && apt-get install -y --no-install-recommends libatomic1 \
 && python -m playwright install --with-deps --only-shell chromium \
 && rm -rf /var/lib/apt/lists/*

COPY backend/terrapulse backend/terrapulse
COPY backend/config backend/config
COPY config config
COPY scripts/build_boundary_tiles.py scripts/build_boundary_tiles.py
COPY --from=frontend /src/frontend/dist frontend/dist

# Run as an unprivileged user. On the host, the mounted data folder must be writable by this UID
# (e.g. sudo chown -R 1000:1000 data). Override with --build-arg UID=... to match your host user.
ARG UID=1000
RUN useradd --uid ${UID} --create-home --shell /usr/sbin/nologin terrapulse \
 && mkdir -p /app/data /app/run_logs \
 && chown -R terrapulse:terrapulse /app/data /app/run_logs /ms-playwright
USER terrapulse

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=8).status == 200 else 1)"

# Default: the API, also serving the built frontend (same origin, and what the PDF renderer opens).
CMD ["python", "-m", "terrapulse.serve", "--with-frontend"]
