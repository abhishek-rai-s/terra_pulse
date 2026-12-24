<img src="frontend/public/logo.svg" width="52" align="left" alt="TerraPulse logo"/>

# TerraPulse

India-wide vegetation monitoring from Sentinel-2 imagery. AOIs are processed on demand and only requested 1 km cells/months are added to the local Zarr cache. Python/FastAPI + React/Leaflet, with Google Earth Engine imagery and Open-Meteo climate data.

## How it works

```
 each user request
 AOI + year range  -------------> queue missing cell-month pixels ---> reuse cached coverage
                                      durable SQLite worker            analysis + maps + ZIP
```

* **Incremental spatial cache.** Analysis requests inspect coverage per 1 km cell and completed month. The worker fetches only missing pixel coverage, then retains compatible cell-month Zarr products for later AOIs. The app never bootstraps the India raster as one dataset.
  For both vegetation and water, cached `no_imagery` months are rechecked only if they fall within the three most recent completed calendar months; older `no_imagery` results remain cached.
* **Classification is applied at query time**, from stored per-month max/min NDVI and observation counts. Changing a threshold in `config\settings.toml` takes effect immediately, with no re-download. The default rule (`[classification] rule = "max_count"`) marks a month, or a season with its months combined, vegetated when max NDVI is above 0.45 and, with two or more daily observations, at least two of them are above 0.40; a year counts its vegetated seasons (0-4). `rule = "amplitude"` restores the earlier rule, which also requires an NDVI amplitude above 0.20.
* **Map period controls.** Once map results are available, use the history-clock **Timelapse / Compare** icon at the bottom left of the map canvas to slide the controls in or out beside the button on the same row. Closing pauses playback and retains the selected periods and comparison mode.

## Quick start (Windows PowerShell, from this folder)

```powershell
Set-ExecutionPolicy -Scope Process Bypass
copy .env.example .env               # then set GEE_PROJECT_ID (see "Configuration and environment variables")
.\scripts\setup.ps1                  # venv + dependencies + checks config\settings.toml  (safe to re-run)
.\scripts\run-tests.ps1              # backend and frontend tests

.\scripts\start-backend.ps1          # API plus separate durable SQLite worker -> http://127.0.0.1:8000
# powershell -ExecutionPolicy Bypass -File ".\scripts\start-frontend.ps1"
.\scripts\start-frontend.ps1         # terminal 2 -> http://127.0.0.1:5173
```

See [the India grid and durable queue notes](docs/india-grid-queue.md) for the fixed grid definition, projection check, queue lifecycle, and on-demand sparse-cache behavior.
See [the administrative boundary tile notes](docs/administrative-boundaries.md) for the archive layout and how it is served.

Python 3.12-3.14 and Node.js LTS are required. `setup.ps1` creates and reuses `.venv`.

## On-demand processing

No national pre-download is needed. Start the backend and worker, draw or upload an AOI anywhere inside India, choose years, and submit. The durable queue checks existing cell-month pixel coverage and processes only missing coverage. The first request can take time; later overlapping AOIs reuse cached cells. Earth Engine calculates monthly products for missing cells.

## Cache lifecycle

Only completed calendar months are eligible. The queue retries transient processing failures and resumes abandoned jobs after worker restart. A change to the source, grid version, or pixel-processing settings creates a new compatible-product key; old cell products remain available until manually removed.

## One settings file: `config\settings.toml`

Every fixed variable lives there, with comments: CRS (`EPSG:7755`), 10 m pixel size, fixed origin, 1 km cell size, grid version, India boundary source, max cloud %, valid SCL classes, NDVI/classification thresholds and rules, seasons, retries, limits, and basemaps.

* Sections marked **[STORE]** define cached-product compatibility (grid, data source, cloud limit, SCL classes, high_ndvi_threshold). A change creates a new product key; old products are not mixed with new products.
* Everything else (classification, seasons, limits, basemaps, export options) applies on the next start with **no re-download**.

## Using the app (one page)

1. **Area**: draw or upload a polygon/rectangle anywhere inside India, or enter coordinates. Large areas remain bounded by the configured per-request limit; there is no whole-country cache operation.
2. **Years**: select the analysis period (within the configured source date range).
3. **Run analysis**, then browse the annual and seasonal map layers with period stepper, opacity and legend; read annual/seasonal/monthly charts and four KPIs. The **Administrative Boundaries** checkbox overlays interactive state, district, sub-district, and village boundaries from a versioned PMTiles archive (build it with `.\scripts\update-boundary-tiles.ps1 all`). Basemaps: Light (CARTO, default), OpenStreetMap, Satellite (Esri).
4. **Download all (ZIP)**: CSVs, `metadata.json` (all settings, thresholds, per-month status and scene IDs, definitions), `aoi.geojson`, and GeoTIFFs (annual and seasonal; set `include_monthly_rasters = true` in `config/settings.toml` to add monthly classes) in EPSG:7755. The screen shows only what a user needs; the detail is in `metadata.json`.

The Analysis results panel includes **Vegetation**, the chapter-based **Summary report**, and **Climatology**. Climatology inherits the same AOI and global year range, with Rainfall, Temperature and Soil Moisture views. Values are weather-model/reanalysis estimates, not physical rain-gauge measurements.

The Summary report presents saved outputs in seven chapters: Area Profile; Terrain and Hydrological Assessment; Climate; Soil Moisture; Vegetation; Surface Water; and Groundwater. Choose **Full report** and enter a required site name to identify the area in the report and its PDF; cancel to return without opening it. The name is part of the report link, not saved to the analysis. It uses concise summaries and charts rather than large collapsible data tables. Main report maps are square PNG images composed from the configured satellite basemap and saved layers, fitted to the AOI with a 500 m margin and additional space as needed to preserve geographic proportions; the groundwater map expands to include all regional stations. The overview includes local administrative outlines and state, district and subdistrict locator images. Map imagery requires access to the configured tile provider; missing layers and boundaries are identified in the report. See [the report source inventory](docs/summary-report-inventory.md). Choose **Download PDF** to create an A4 publication PDF or **Print report** for the browser fallback. PDF export uses Playwright Chromium. After installing backend requirements, install its browser once:

```powershell
$env:PLAYWRIGHT_BROWSERS_PATH = (Join-Path (Resolve-Path .venv).Path 'playwright-browsers')
.venv\Scripts\python.exe -m playwright install --only-shell chromium
```

`--only-shell` installs just the Chromium headless shell (about 290 MB), which renders the same PDF as the full browser; the full browser adds about 450 MB and is not needed. An existing `chromium-<revision>` folder from an earlier full install can be deleted once `chromium_headless_shell-<revision>` is present.

The **Full report** site-name dialog is a floating window styled like **Download**. Enter a name and choose **Open report**, or dismiss it with **Cancel**, the close button, Escape, or a click outside the window.

Report maps sit to the right of their explanatory paragraphs; charts and tables occupy centered rows. Narrative paragraphs, prose lists and definitions use the shared `.report-runner-text` class. This layout also applies to PDF/print, while narrow screens stack paragraphs above maps.

When `PLAYWRIGHT_BROWSERS_PATH` is unset, PDF export also checks for the matching Chromium version under `.venv\playwright-browsers`, preferring the headless shell. If the browser is installed elsewhere, set `PLAYWRIGHT_BROWSERS_PATH` in the same PowerShell session before starting the backend (for example, before `.\scripts\start-backend.ps1`). An explicitly configured path takes precedence.

In development, keep the Vite frontend running at `http://127.0.0.1:5173` while exporting. If it uses another URL, set `TERRAPULSE_PRINT_FRONTEND_URL`. Production export uses the frontend served by FastAPI. The PDF includes a linked contents page with page numbers extracted from the rendered document. When opened from the analysis panel, the report uses its chart width to preserve the panel chart proportions in both the web view and PDF; direct report links use a 600-pixel reference width.

#### Extending the report

- The report object is assembled in `backend/terrapulse/report.py`; it reads saved module results and carries each metric's source, method, period and coverage. Add a derived metric there only when its source fields and calculation can be traced.
- Add or reorder chapters in `frontend/src/components/SummaryReport.tsx` and the `CHAPTERS` list. The same component feeds both the web view and `/report/print`.
- Add a data-quality flag in `build_report` using available result metadata. Keep thresholds provisional/configurable until the Logic and Data-Flag Specification is reconciled; keep findings empty when required evidence is insufficient.
- When report JSON or web layout changes, bump `REPORT_SCHEMA_VERSION` or `REPORT_TEMPLATE_VERSION` in `report.py`. When print layout changes, bump `PDF_TEMPLATE_VERSION`; the next PDF request then uses a new cache key.

The Site Profile integrates local WRIS-derived soil texture and aquifer GeoPackages. Soil Texture and Aquifer Profile sub-panels report AOI percentages, expand source descriptions and interpretations, and expose principal/major aquifer map views. See [Soil texture and aquifer classification](docs/soil_aquifer_classification.md) for source fields, CRS, hierarchy and limitations.

### Open-Meteo historical climate data

TerraPulse retrieves daily values through the Open-Meteo Historical Weather API from FastAPI. Rainfall uses ERA5 at 0.25� (~25 km); mean, maximum and minimum 2 m temperature and soil moisture use ERA5-Land at 0.1� (~11 km). Rainfall remains on ERA5 because the selected ERA5-Land product does not provide the required precipitation variable. Soil moisture uses the daily means for 0�7, 7�28, 28�100 and 0�100 cm; the first three non-overlapping layers form the depth profile, while the provider's 0�100 cm mean is reported separately. The backend uses `Asia/Kolkata`, batches up to 20 coordinates per request, caches daily values and monthly aggregates in SQLite, and fetches only missing dates. It preserves previously cached climate values when soil fields are added and computes partial boundary months from their exact daily observations. Each product uses its own sampling grid; AOI cell values are weighted by exact overlap area in an equal-area projection. Climate map overlays are currently hidden. Rainfall sums daily totals into mm/month; temperatures and volumetric soil moisture are averaged over valid daily observations. Climate annual totals require complete years, and monthly distributions use complete months. An AOI smaller than a grid cell uses its intersecting representative grid cell.

The soil-moisture view reports the selected-period 0�100 cm profile average, surface and deepest-layer averages, and a comparison of the rainfall-wettest and rainfall-driest configured TerraPulse seasons. Its three-layer profile can be filtered by year and season. Monthly box plots use complete-year AOI monthly means as observations, not daily samples; unavailable measurements remain missing rather than zero.

The standard public endpoint is configured in `config/settings.toml`. Copy `.env.example` to `.env` only to change the endpoint or configure credentials; `.env` is ignored by Git. Open-Meteo limits the public API and its terms restrict it to non-commercial use. For commercial deployment, configure the appropriate Open-Meteo customer endpoint and `OPEN_METEO_API_KEY`; do not assume the public endpoint is permitted. Open-Meteo requires CC BY 4.0 attribution. See the [Historical Weather API documentation](https://open-meteo.com/en/docs/historical-weather-api), [terms](https://open-meteo.com/en/terms), and [pricing/access plans](https://open-meteo.com/en/pricing).

Dates beyond the archive publication window are labelled unavailable and remain missing rather than becoming zero. The source panel reports the latest successfully cached observation date and attribution.

## Where data lives

`data\store\vegetation\<grid_version>\<product_hash>\<cell_id>\<year>\<month>.zarr` (on-demand cell products) · `data\database\terrapulse.sqlite` (analyses, durable jobs, scene metadata, and sparse-cache index) · `data\analyses\<id>\` (results, ZIPs) · `data\logs\terrapulse.log` · `data\cache\` (rebuildable caches) · `data\tmp\` (short-lived staging) · `data\reports\` (cached report PDFs). All of these follow `DATA_DIR` (see below). Climate cache data is also stored in SQLite. Source imagery itself is streamed and not kept. `.\scripts\inspect.ps1` shows cache sizes and queued jobs. Saved analyses are historical outputs; delete them only if you no longer need those results; deleting `data\store\vegetation` clears the on-demand raster cache.

## Configuration and environment variables

`config\settings.toml` holds the fixed settings. Machine-specific values go in `.env` (copy `.env.example`; it is git-ignored) or the process environment, which takes precedence:

| Variable | Purpose | Default |
|---|---|---|
| `GEE_PROJECT_ID` | Earth Engine Cloud project (required) | none |
| `GOOGLE_APPLICATION_CREDENTIALS` | Service-account key file, if not using ADC | ADC |
| `DATA_DIR` | Analyses, store, database, tiles, logs, `tmp\` | `data` (`[paths] data_dir`) |
| `CACHE_DIR` | Rebuildable caches (repaired soil/aquifer polygons) | `<DATA_DIR>\cache` |
| `RUN_LOGS_DIR` | Run performance reports | `run_logs` |
| `OPEN_METEO_API_BASE_URL`, `OPEN_METEO_API_KEY` | Climate endpoint and key | public endpoint |
| `PLAYWRIGHT_BROWSERS_PATH`, `TERRAPULSE_PRINT_FRONTEND_URL` | PDF export (environment only, not read from `.env`) | see PDF export above |

Source GeoPackages (`data\Shapefiles`) are inputs and stay at the paths configured in `settings.toml` and `backend\config\soil_aquifer_classification.json`.

## Cleaning caches and temporary files

```powershell
.\scripts\clean.ps1 --dry-run        # list what would be removed
.\scripts\clean.ps1                  # code caches, frontend build, <DATA_DIR>\tmp, cached report PDFs
.\scripts\clean.ps1 --exports --run-logs-older-than 30   # also export ZIPs and old run reports
cd frontend; npm run clean           # frontend dist and Vite/Vitest caches only
```

Opt-in flags: `--exports` (users press *Prepare download* again), `--repair-cache` (rebuilt at the next start, takes minutes), `--boundary-build-cache` (`<DATA_DIR>\boundaries\cache`, only needed to rebuild tiles), `--run-logs-older-than DAYS`. Analysis results, the Zarr store, the database, source data and served tiles are never touched. The server also removes `<DATA_DIR>\tmp` leftovers older than 6 hours at startup and keeps the 20 most recent report PDFs.

## Google Earth Engine setup

Copy `.env.example` to `.env` and set `GEE_PROJECT_ID` to your registered Cloud project ID (`data_source.gee_project_id` in `config/settings.toml` is left empty in the repository and is only a fallback). Authenticate the API and worker with ADC or a protected service-account credential. GEE generates monthly pixel-level metrics for missing grid windows; TerraPulse validates the GeoTIFF and caches the results in Zarr. See docs/india-grid-queue.md for processing and cache details.

## Sharing TerraPulse through a Public Link

This gives other people an HTTPS link to your locally running TerraPulse using a [Cloudflare quick tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/trycloudflare/). All processing, the SQLite database, caches and downloads stay on your computer; Cloudflare only relays traffic. Viewers install nothing.

**How it is wired:** the tunnel forwards to one local port (`8787`, loopback only). FastAPI serves the built UI at `/` and the API at `/api/*`, so no extra reverse proxy is needed and the Vite dev server is never exposed. Your normal local setup (`start-frontend.ps1` / `start-backend.ps1` on ports 5173/8000) is unchanged and can run at the same time.

### One-time setup

1. Install Cloudflare's client: `winget install --id Cloudflare.cloudflared`, then close and reopen your terminal. No Cloudflare account or login is needed for quick tunnels.
2. Make sure `.\scripts\setup.ps1` has been run (the `.venv` exists) and Earth Engine credentials work as they do locally.

### Start sharing

Double-click `start_terrapulse_share.bat` (or run it from a terminal). It checks `cloudflared`, rebuilds the frontend if its sources changed, starts the worker (only if one is not already running), starts the API in public mode, opens the tunnel, and prints:

```
Public URL  : https://<random-words>.trycloudflare.com
Access code : <generated code>
```

Send people the URL **and** the access code. The browser asks for a login: any username, the access code as the password. The code is generated once and kept in `.share\access-code.txt` (git-ignored); set `TERRAPULSE_ACCESS_CODE` (8+ characters) to choose your own. The URL changes every time you start the tunnel.

### Stop sharing

Press **Enter** in the script window, or run `stop_terrapulse_share.bat` (also works if the window was closed). It stops only what the share script started (tunnel, public API and, if it started it, the worker); your regular local TerraPulse and any worker you started yourself keep running. Stopping the worker interrupts a running job; it is recovered the next time a worker starts.

### What public mode protects

Public mode is on only for the API process started by the share script (`TERRAPULSE_PUBLIC_MODE=1`, see `backend\terrapulse\public_access.py`):

- Every request needs the access code; repeated wrong codes from one address are temporarily blocked. An unlisted URL is not treated as security.
- `/api/docs`, `/api/redoc`, `/api/openapi.json` and `/api/health/gee` return 404.
- `GET /api/analyses` (lists everyone's AOIs) and `POST /api/water/cache` are admin-only. `POST /api/jobs/cancel-all` (the UI's "clear" button) is a no-op for viewers so they cannot cancel each other's jobs. Admin access needs the `X-TerraPulse-Admin` header with the code in `.share\admin-code.txt`.
- Request bodies over 6 MB are rejected before parsing (the AOI upload limit stays 5 MB with its file-type checks).
- The server listens on `127.0.0.1` only. `data\`, the SQLite files, Zarr stores and `.env` are never served; downloads only expose fixed per-analysis files; path traversal returns the app shell, not files.
- CORS is unchanged (strict list); the public site is same-origin, so none is needed.

Anyone with the code can run analyses, which use your Earth Engine/Open-Meteo quota and your CPU. Share the code only with people you trust, and stop the tunnel when you are done.

### Troubleshooting

| Symptom | Fix |
|---|---|
| "cloudflared is not installed" | Run the `winget` command above and reopen the terminal. |
| "No public URL was issued" / tunnel exits | Check your internet connection and `.share\logs\tunnel.err.log`. If `%USERPROFILE%\.cloudflared\config.yml` exists, rename it (it disables quick tunnels). If UDP/QUIC is blocked, add `--protocol http2` to the `cloudflared` arguments in `scripts\share.ps1`. |
| "Port 8787 is already in use" | Stop the other program or set `TERRAPULSE_SHARE_PORT` to another port. |
| The API does not become healthy | Read `.share\logs\api.err.log` (the script prints its last lines). |
| Browser shows the login again / 401 | Wrong code. Check `.share\access-code.txt`. After 10 wrong attempts a client is blocked for a minute (429). |
| 429 Too Many Requests | Wait one minute. |
| Link not reachable right after start | New `trycloudflare.com` names can take up to a minute to propagate. |
| Cloudflare error 524 / timeout | Cloudflare closes any single request that takes about 100 seconds. Analyses and exports run in the worker and are polled, so this normally only affects a very slow single request such as the first Open-Meteo fetch. Retry once it is cached. |
| Analyses stay queued | The worker is not running. Check `.share\logs\worker.err.log` and that Earth Engine credentials are valid. |
| Edited the UI but see old UI | Run `scripts\share.ps1 start -Rebuild` (it also rebuilds automatically when sources are newer than `frontend\dist`). |

### Limitations

- The link works **only while your computer is on, awake and online, and the services and tunnel keep running**. Sleep, shutdown, Wi-Fi changes or closing the tunnel take it offline.
- Quick tunnels are for demos: random URL on every start, no uptime guarantee, no Cloudflare Access login. For a stable URL, use a named tunnel with your own domain and Cloudflare Access (requires a Cloudflare account; not set up here).
- Speed depends on your home upload bandwidth, and analyses use your machine's CPU alongside whatever else you run. There is a single worker, so users' jobs queue behind each other.
- Basic-auth credentials travel over HTTPS (Cloudflare terminates TLS) but are one shared code, not per-user accounts.

## Validation

Run `.\scripts\run-tests.ps1` for the backend and frontend test suites. Provider behavior is covered with mocked Earth Engine responses; live imagery processing still requires a configured Earth Engine project and credentials. Use `docs\manual-test-checklist.md` for browser checks.

## Automatic run performance reports

Each Run Analysis submission creates one Markdown report under
`run_logs\<year>\<month>\RUN_<YYYYMMDD>_<sequence>.md`. The ID is unique under a
cross-process file lock, and report replacements are atomic. Reports are updated
as the durable worker processes the batch and are retained for queued
cancellations, processing failures, and completed runs.
The run overview shows the centroid of the requested AOI as latitude/longitude
and all intersecting village, sub-district, district, state and country names
from the local administrative GeoPackages. The centroid can lie outside an
irregular or multipart AOI. Missing or unmatched levels are shown as unavailable.

The browser starts a monotonic timer on the Run Analysis click. It records
response receipt separately and posts the final click-to-display duration only
after the results panel is visible across two animation frames. If the browser
cannot confirm that render, the report leaves the display timestamp and duration
unavailable. Backend timing uses `time.perf_counter()`; report timestamps are
stored in UTC and displayed in Asia/Kolkata.

The worker records the actual terrain, runoff, cache-check, monthly Earth
Engine retrieval, and local analysis stages that execute. Cache coverage is
measured in requested cell-month pixels from the sparse-cache index. The
reported Earth Engine count is the number of monthly retrieval operations, not
the number of internal Earth Engine API calls.
The timing appendix uses hierarchical numbering for raster-download and cache-write timings
under their inclusive parent stages; parent and child durations must not be
added together. Climatology queries are recorded separately when the panel
loads and may overlap the batch; they are not included in backend batch time.

Earth Engine scene-discovery calls and raster URL creation are profiled with
`ee.profilePrinting()` during a logged batch. Reports include per-module
summaries and the raw profiles in Appendix B. The sum of displayed numeric rows
is a rounded partial estimate, not a verified or billable total: the separate
raster download is not captured, `-` rows are excluded, and failed requests
may lack metrics. The full EECU total remains unavailable whenever Earth Engine
work ran; wall-clock time is never substituted. The profiler adds extra API
requests and processing time. A run with no recorded Earth Engine work reports
zero. Profiles are attached only when the analysis executes in the batch
worker's process; a job claimed by another worker is not attributed to the
batch report. Cloud Monitoring and run-specific workload tags are not configured.

`backend\tests\test_run_logging.py` verifies unique concurrent report creation,
render timing persistence, cache classification, and that missing EECU data is
not represented as zero. See [the synthetic sample report](docs/run-performance-sample.md).
