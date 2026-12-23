# Running TerraPulse on a server with Docker

This runbook puts the API and the job worker on one Linux server. Compose starts two containers from the same
image, and the API also serves the built frontend. The database is Neon (`DATABASE_URL`) or, if that is empty,
a SQLite file on the server's disk. Everything else the app reads and writes is in `./data` on the server.

Files: [Dockerfile](../Dockerfile), [docker-compose.yml](../docker-compose.yml),
[deploy/Caddyfile](../deploy/Caddyfile). Background and choices: [deployment-plan.md](deployment-plan.md).

## 1. Server

- Linux VM, 2 vCPU / 8 GB RAM. Raster processing and Chromium for PDF export both need the memory.
- Disk: 25 GB or more for `./data`.
- Suggested: Google Cloud `e2-standard-2` in `asia-south1` (Mumbai), close to Neon in Singapore.
- Install Docker Engine with the compose plugin (`docker compose version` should work).
- To use HTTPS (Caddy, §5), open ports 80 and 443.

## 2. Code and settings

```bash
git clone https://github.com/abhishek-rai-s/terra_pulse.git terrapulse && cd terrapulse
cp .env.example .env && nano .env
```

Set these in `.env`:

| Variable | Value |
|---|---|
| `DATABASE_URL` | Neon **main** branch, **pooled** connection string. Leave empty to use SQLite in `./data`. |
| `GEE_PROJECT_ID` | Earth Engine Cloud project |
| `TERRAPULSE_PUBLIC_MODE=1`, `TERRAPULSE_ACCESS_CODE`, `TERRAPULSE_ADMIN_CODE` | required on a public address: visitors are asked for the access code |
| `OPEN_METEO_API_KEY`, `OPEN_METEO_API_BASE_URL` | if you have a commercial Open-Meteo plan |

Leave `DATA_DIR`, `CACHE_DIR` and `TERRAPULSE_TEST_DATABASE_URL` empty. The compose file pins the paths inside
the container.

## 3. Earth Engine key

Create a service account in the Earth Engine Cloud project and register it for Earth Engine. Download its JSON
key and put it on the server:

```bash
mkdir -p secrets && mv ~/key.json secrets/gee-service-account.json && chmod 600 secrets/gee-service-account.json
```

`secrets/` is git-ignored. Without this file, compose would create an empty folder in its place and Earth Engine
would fail to start.

## 4. Reference data (once, ~5 GB)

The app needs `data/Shapefiles` (2.0 GB) and `data/boundaries` (3.1 GB, which includes the built map tiles).
Copy both folders from a working machine. For example, from Windows:

```powershell
scp -r data\Shapefiles data\boundaries user@server:~/terrapulse/data/
```

Then let the container user (UID 1000) write to `data`:

```bash
sudo chown -R 1000:1000 data
```

Everything else under `data/` (analyses, store, cache, logs) starts empty and fills as analyses run.

## 5. Start

```bash
docker compose up -d --build                    # API on 127.0.0.1:8000 of the server
docker compose ps                               # api should become "healthy" (~1-2 min)
docker compose logs -f api worker               # look for "database: PostgreSQL at ..." and "worker ... ready"
```

With HTTPS on your own domain, point a DNS A record at the server first. Then:

```bash
TERRAPULSE_DOMAIN=terrapulse.example.org docker compose --profile https up -d --build
```

Caddy gets the certificate itself. Without a domain, reach the app through an SSH tunnel:
`ssh -L 8000:localhost:8000 user@server`, then open http://localhost:8000.

## 6. Update

```bash
git pull && docker compose up -d --build
```

The database schema is created or upgraded when the API starts. A run that is in progress when the worker
restarts is queued again automatically.

## 7. Operate

- **Backups:** snapshot the VM disk daily (it holds `./data`). Neon keeps its own history.
- **Space:** run `docker compose exec api python -m terrapulse.clean`, see [README](../README.md#cleaning-caches-and-temporary-files),
  to clear caches and temp files. Run `docker image prune` after updates.
- **Jobs:** `docker compose exec worker python -m terrapulse.jobs list` (or `cancel <id>`, `cancel-all`).
- **Neon free plan:** when no jobs are queued, the worker asks the database only once a minute. Neon can then
  suspend unless someone has the app open in a browser tab. Watch usage in the Neon console.
