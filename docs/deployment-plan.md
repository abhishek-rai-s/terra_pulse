# TerraPulse deployment plan: Vercel + Neon (free tier)

Status: **plan, not started** · Drafted 2026-12-14 against `main` @ `a8579f7`

## 1. Summary

Vercel will host the **frontend** and Neon will host the **database**. The Python backend
(API and job worker) cannot run on Vercel. It needs a third host: a small Linux VM or
container host with a persistent disk.

```
 Browser ──► Vercel (static React build)
                │  /api/*  rewrite (proxy, same origin, no CORS)
                ▼
          Backend host (Docker: API + worker) ──► Google Earth Engine, Open-Meteo
                │            │
                │            └─ persistent disk: zarr cell store, analyses, tiles, boundary index, run logs
                ▼
          Neon Postgres (free): analyses, job queue, cell index, climate and groundwater tables
```

## 2. Why the backend can't go on Vercel

| What the backend does | Why Vercel serverless can't do it |
|---|---|
| Long GEE analysis batches run by `terrapulse.worker`, a polling loop | Functions are request-scoped and time-limited, so there is no always-on process |
| Writes zarr rasters, GeoTIFFs, ZIP exports and run logs under `DATA_DIR` | Function file system is ephemeral (only `/tmp`, wiped between invocations) |
| Reads `data/Shapefiles/*.gpkg` and a ~0.9 GB `.terrapulse-boundaries.sqlite3` index | Far beyond the function bundle size limit |
| rasterio / GDAL / pyproj / geopandas, plus Chromium for PDF export (Playwright) | Native deps and a browser exceed the Python function size limit |

The frontend is a plain Vite SPA that calls relative `/api/...` paths
([frontend/src/api.ts](../frontend/src/api.ts)), so it suits Vercel well.

## 3. What has to change in the code

### 3.1 SQLite → Postgres (the main piece of work)

All app data lives in one SQLite file, `data/database/terrapulse.sqlite`, which is
**~75 MB today**. Three modules open it directly:

| Module | Tables | SQLite-only features in use |
|---|---|---|
| [db.py](../backend/terrapulse/db.py) | `analyses`, `processing_jobs`, `cell_products`, `spatial_cells`, `runoff_jobs`, `analysis_batches`, `scene_log` | `PRAGMA user_version` migrations, `BEGIN IMMEDIATE` queue locking, `INSERT OR IGNORE`, `rowid`, `executescript`, `?` placeholders, `sqlite3.Row` |
| [climatology.py](../backend/terrapulse/climatology.py) | Open-Meteo cache tables | `PRAGMA busy_timeout`, `PRAGMA table_info`, `CREATE TABLE IF NOT EXISTS` with ad-hoc column adds |
| [groundwater.py](../backend/terrapulse/groundwater.py) | groundwater cache tables | `INSERT OR REPLACE`, `PRAGMA table_info`, `PRAGMA foreign_keys` |

[boundaries.py](../backend/terrapulse/boundaries.py) also uses SQLite, but only to read
GeoPackages and the derived boundary index (read-only, rebuildable). **Leave those on
disk.** They are reference data, not app state, and they would use up Neon's free storage.

Changes:

1. **Add a driver and config.** Add `psycopg[binary,pool]>=3.2` to `backend/requirements.txt`.
   Add a `DATABASE_URL` env var to `.env.example` and `settings.py`. When it is set, use
   Postgres; otherwise keep SQLite so local development and tests still work.
2. **Add a small DB adapter** (for example, `terrapulse/dbconn.py`) that hides the dialect:
   - placeholders: `?` → `%s`
   - rows as dicts (`psycopg.rows.dict_row`)
   - one connection pool per process. `db.py` currently opens a new connection for every
     query, which is cheap in SQLite but slow over the network to Neon.
3. **Write a Postgres baseline schema.** Don't replay the 15 SQLite migrations (several use
   `ALTER TABLE ... RENAME` tricks). Write one `schema_pg.sql` for the current final shape,
   plus a `schema_version` table in place of `PRAGMA user_version`. Future migrations
   append to both.
4. **Translate dialect-specific SQL:**
   - `INSERT OR IGNORE` → `INSERT ... ON CONFLICT DO NOTHING`
   - `INSERT OR REPLACE` → `INSERT ... ON CONFLICT (pk) DO UPDATE SET ...`
   - `ORDER BY rowid DESC` → order by `created`, or add an `id BIGSERIAL` column
   - `PRAGMA table_info` checks → `information_schema.columns`, or drop them, since the
     baseline schema already has every column
   - JSON columns stored as `TEXT` can stay `TEXT` for the first cut. Move them to `JSONB` later.
5. **Job-queue claim.** Replace the `BEGIN IMMEDIATE` claim in `run_one` / the claim query
   with `SELECT ... FOR UPDATE SKIP LOCKED LIMIT 1` inside a transaction. This is also what
   would make it safe to run more than one worker later.
6. **No data migration (decided 2026-12-21: fresh start).** Neon starts empty, with only the
   baseline schema. No `migrate_to_pg` script is needed. Caches (cell products, climate,
   groundwater) rebuild on demand as people run analyses, so the first runs on the server
   take longer than local ones.
7. **Tests.** Run `scripts/run-tests.ps1` against SQLite as before, and add a CI/local run
   against a Postgres container (or a Neon branch) using `DATABASE_URL`.

### 3.2 Backend container

1. **Add a `Dockerfile`** (Python 3.12-slim base):
   - install `backend/requirements.txt`, which already has manylinux wheels for
     rasterio/pyproj/shapely/pyogrio
   - run `playwright install --with-deps --only-shell chromium` for PDF export
   - copy `backend/`, `config/`, `scripts/build_boundary_tiles.py`
2. **Add `docker-compose.yml`** with two services from the same image:
   - `api`: `python -m terrapulse.serve`
   - `worker`: `python -m terrapulse.worker`

   Both mount one volume at `DATA_DIR` and share `.env`.
3. **Bind address.** `[server] host = "127.0.0.1"` in `config/settings.toml` must become
   `0.0.0.0` inside the container. Add a `--host` flag or `TERRAPULSE_HOST` env override to
   [serve.py](../backend/terrapulse/serve.py) rather than editing the shared settings file.
4. **Root `requirements.txt` is not deployable.** It is a UTF-16 `pip freeze` of a whole
   workstation (torch, streamlit, jupyter, geemap…). Either delete it or regenerate it from
   `backend/requirements.txt`. It must not end up in the image, and Vercel must not detect
   it as a Python project.
5. **Earth Engine auth.** Use a GCP **service account** registered for Earth Engine on
   `GEE_PROJECT_ID`. Mount its key and set `GOOGLE_APPLICATION_CREDENTIALS`. The
   `gcloud auth application-default login` used locally does not work on a server.
6. **Reference data on the volume (~2.5 GB: `Shapefiles` 2.0 GB, boundary tiles 0.47 GB).** Copy `data/Shapefiles/`
   (admin GeoPackages, which the backend reads for AOI and report names, plus soil/aquifer sources) to the
   server's data volume once. For the map's boundary tiles, copy only the active set, built locally:
   `python scripts/boundary_deploy_set.py --out <folder>` (add `--rollback <version>` to include one older set),
   then copy `<folder>/boundaries` to `DATA_DIR/boundaries`. Never copy `data/boundaries/cache/`,
   `test-builds/` or old archives. Serving (nginx, CDN) is in
   [administrative-boundaries.md](administrative-boundaries.md#production-serving).

### 3.3 Frontend on Vercel

1. **Add `frontend/vercel.json`:**
   ```json
   {
     "rewrites": [
       { "source": "/api/:path*", "destination": "https://api.<your-domain>/api/:path*" },
       { "source": "/((?!api/).*)", "destination": "/index.html" }
     ]
   }
   ```
   The proxy keeps the browser on one origin, so `fetch("/api/...")` needs no change and
   there is no CORS. If you'd rather not proxy, add a `VITE_API_BASE` prefix in `api.ts`
   and put the Vercel URL in `[server] origins`.
2. **Vercel project settings:**
   - Root Directory: `frontend`
   - Framework: Vite
   - Build: `npm run build`
   - Output: `dist`
   - Node 20+
   - **Keep "Include files outside the root directory" on.** The app imports
     `../config/references.json` (see `fs.allow` in
     [vite.config.ts](../frontend/vite.config.ts)).
3. **Large downloads.** Vercel's external rewrites proxy responses, but check ZIP/GeoTIFF
   exports and PDF downloads through the proxy. If they hit size or time limits, serve
   download links directly from the backend domain instead.

### 3.4 Access control

The app has no user accounts. A public URL lets anyone queue GEE jobs and spend your Earth
Engine quota. Use the existing opt-in guard in
[public_access.py](../backend/terrapulse/public_access.py) and set these on the backend:

- `TERRAPULSE_PUBLIC_MODE=1`
- `TERRAPULSE_ACCESS_CODE`
- `TERRAPULSE_ADMIN_CODE`

Also check that the Basic-auth prompt (`WWW-Authenticate`) works through the Vercel
rewrite. If it doesn't, add Vercel's own password protection or Deployment Protection
instead.

## 4. Neon free-tier fit

Check the current limits on Neon's pricing page before relying on these. At the time of
writing, the free plan gives roughly **0.5 GB storage per project**, a monthly compute-hour
allowance, and **scale-to-zero after ~5 min idle**.

| Concern | Impact | Mitigation |
|---|---|---|
| **The worker polls every 1 s** (`--poll-seconds 1.0`) | Neon never scales to zero and compute runs 24/7, which uses up the free allowance within the month | Idle back-off: poll every 1 s while jobs exist, then step up to 30–60 s when the queue is empty. Or have the API wake the worker (`NOTIFY`, an HTTP ping, a shared file trigger). Run with `--poll-seconds 30` at minimum. |
| The frontend polls `/api/store/status` every 8 s while a tab is open | Keeps compute awake only while someone is using the app | Acceptable |
| Storage: 75 MB now; `cell_products`, `spatial_cells` and climate caches grow with every new area | Can reach 0.5 GB over time | Leave rasters on disk (already the case). Set up a Neon usage alert. Prune old caches with the existing `clean` command. Upgrade or archive if it grows. |
| Cold start after idle (~0.5–1 s) | First request after a quiet period is slower | Acceptable. Set `connect_timeout=10` and retry once. |
| Connection limits | The pool in each process, times 2 processes | Use the **pooled** connection string (`-pooler` host) with `sslmode=require` and small pools (max ~5). |

## 5. Next steps (in order)

### Phase 0 — Decisions (½ day)
- [ ] Choose the backend host. **Recommended: one small Linux VM with Docker** (e.g. GCP
  Compute Engine e2-medium in `asia-south1`, which is close to India users, has the same
  GCP project as Earth Engine, and an attached persistent disk). Alternatives: Fly.io /
  Railway / Render with a persistent volume. Avoid any host without a persistent disk.
- [ ] Choose the domain (e.g. `app.<domain>` → Vercel, `api.<domain>` → backend).
- [x] Migrate or start fresh → **fresh start** (decided 2026-12-21; §3.1 step 6).
- [ ] Confirm the Open-Meteo terms for your use (the public endpoint is non-commercial; see
  `.env.example`).

### Phase 1 — Accounts and infrastructure (½ day)
- [x] Create the Neon project (done 2026-12-23 with `neonctl`):
  - project `terrapulse` (`patient-bonus-12701653`), AWS `ap-southeast-1` Singapore (Neon
    has no Mumbai region), PostgreSQL 18
  - database `terrapulse`, owner `terrapulse_owner`
  - branches `main` (production) and `dev` (local testing)
  - the pooled `dev` connection string is in the local `.env` as `DATABASE_URL`
- [ ] Create the GCP service account, register it for Earth Engine, and download its key
  (store it as a secret, never in git).
- [ ] Provision the backend VM or container host with a data volume of **≥ 25 GB**. Because
  of the fresh start, only reference data is copied: `Shapefiles` (2.0 GB) and the active
  boundary tile set (0.47 GB, from `scripts/boundary_deploy_set.py`). `analyses`, `store` and `cache` start empty on the server and grow
  with use (locally they are ~5 GB together after a few weeks of testing). Point `api.<domain>` at it and set up TLS (Caddy or nginx
  with Let's Encrypt).
- [ ] Create the Vercel project from the GitHub repo and set Root Directory to `frontend`.

### Phase 2 — Postgres support in code (2–4 days, on branch `feat/postgres`)
- [x] §3.1 steps 1–5:
  - `terrapulse/dbconn.py` gives one connection API over both databases: SQLite by default,
    PostgreSQL when `DATABASE_URL` is set.
  - `PG_BASELINE` in `db.py` is the Postgres schema.
  - The SQL was rewritten to run on both databases.
  - The job-queue claim is serialised by an advisory lock, matching `BEGIN IMMEDIATE`.
- [x] Worker idle back-off (§4): an idle worker watches `data/database/worker.wake` (touched by
  the API on every enqueue) and only queries Postgres every 60 s (`--idle-poll-seconds`).
- [ ] Tests pass on SQLite and on Postgres. Postgres runs use `scripts\run-tests.ps1 -Postgres`
  with `TERRAPULSE_TEST_DATABASE_URL`.

### Phase 3 — Containerise the backend (1 day, on branch `chore/docker`)
- [ ] `Dockerfile`, `docker-compose.yml`, `.dockerignore` (exclude `data/`, `run_logs/`,
  `frontend/node_modules`, `.venv`)
- [ ] Host override in `serve.py`
- [ ] Clean up or remove the root `requirements.txt`
- [ ] Build locally, run against a Neon **branch** (not the main branch), and complete one
  full analysis batch plus a PDF export

### Phase 4 — Frontend on Vercel (½ day)
- [ ] Add `frontend/vercel.json` with the rewrites (§3.3)
- [ ] Deploy a preview and check:
  - map loads
  - `/api/config` works through the proxy
  - AOI upload
  - an analysis batch runs end-to-end
  - report renders
  - ZIP and PDF download

### Phase 5 — Go live (½ day)
- [ ] Set the backend env vars (table below) and `docker compose up -d`
- [ ] Create the baseline schema in the Neon main branch (empty database; fresh start)
- [ ] Copy the reference data onto the volume: `Shapefiles`, and the boundary tile set from
  `scripts/boundary_deploy_set.py` (no need to build tiles on the server)
- [ ] Assign the production domain in Vercel
- [ ] Smoke test with `docs/manual-test-checklist.md`

### Phase 6 — Operate
- [ ] Back up the data volume (snapshots). Neon keeps its own history; check the free-plan
  restore window.
- [ ] Neon usage alert at ~70% of storage and compute
- [ ] Log rotation for `RUN_LOGS_DIR`. Run `clean` on a schedule (cron) for tmp and caches.
- [ ] Restart policy `unless-stopped` for both containers. Uptime check on `/api/config`.

## 6. Environment variables

**Backend (server `.env` / secrets):**

| Variable | Value |
|---|---|
| `DATABASE_URL` | Neon pooled string, `postgresql://…-pooler…/terrapulse?sslmode=require` *(new)* |
| `GEE_PROJECT_ID` | Earth Engine Cloud project |
| `GOOGLE_APPLICATION_CREDENTIALS` | path to the mounted service-account key |
| `DATA_DIR` | volume mount, e.g. `/data` |
| `CACHE_DIR`, `RUN_LOGS_DIR` | optional, under `/data` |
| `OPEN_METEO_API_BASE_URL`, `OPEN_METEO_API_KEY` | as in `.env.example` |
| `PLAYWRIGHT_BROWSERS_PATH` | where the image installed Chromium |
| `TERRAPULSE_PRINT_FRONTEND_URL` | public Vercel URL, so the PDF renderer can open the report page |
| `TERRAPULSE_PUBLIC_MODE`, `TERRAPULSE_ACCESS_CODE`, `TERRAPULSE_ADMIN_CODE` | access control (§3.4) |
| `TERRAPULSE_HOST` | `0.0.0.0` *(new)* |

**Vercel:** none needed with the rewrite approach. If you use `VITE_API_BASE` instead, set
it here.

## 7. Open questions and risks

- **PDF export over the proxy.** The Playwright renderer opens `TERRAPULSE_PRINT_FRONTEND_URL`.
  With access control on, it must be able to authenticate (or reach a local, unprotected
  route). Test this early.
- **Free-tier ceilings.** Neon free is fine for a pilot. Plan to upgrade if storage or
  compute alerts fire regularly.
- **Vercel Hobby plan** is for non-commercial use. A Sattva/commercial deployment probably
  needs Vercel Pro.
- **Frontend test baseline** has known flaky failures. Don't treat a red frontend suite as
  a deploy blocker without comparing against that baseline.
