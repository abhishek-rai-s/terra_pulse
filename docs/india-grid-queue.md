# India grid and durable processing queue

## Grid definition

The configured raster CRS is EPSG:7755 (WGS 84 / India NSF LCC), with 10 m pixels. The fixed anchor is `(4000000, 4000000)` metres and the version is `india_epsg7755_10m_v1`. Cell indices are:

```text
x_index = floor((easting - origin_x) / 1000)
y_index = floor((northing - origin_y) / 1000)
cell_id = india_epsg7755_10m_v1_<x_index>_<y_index>
```

The GeoPackage source is `data/Shapefiles/INDIA_STATES.gpkg` (the repository does not contain the singular `INDIA_STATE.gpkg` name). AOI analysis clips to this national outline and to the configured raster extent. Geographic AOI inputs remain WGS84; source rasters are warped onto the EPSG:7755 grid.

An edge audit read the state geometries and sampled 1,002 boundary coordinates. The maximum local linear scale deviation was 2.41% (minimum scale 0.98053, maximum 1.02409). Four extreme boundary points are also checked in the automated tests against a 2.5% linear distortion budget. The stored pixel grid is exactly aligned to 10 m increments from the fixed anchor. EPSG:7755 is conformal, not equal-area, so pixel-area weights correct projected area by local meridional and parallel scale factors; reported AOI area uses WGS84 geodesic area.

## Durable jobs

Analysis and export submissions are recorded in `processing_jobs` in the existing SQLite database. The API only enqueues work. The separate `terrapulse.worker` process claims jobs in an immediate transaction, records attempts and status, retries unexpected failures with exponential delay, and requeues abandoned running work when it starts. The configured launcher starts one hidden worker alongside the API; keep one worker process for this SQLite deployment. Its concurrency is bounded at one job at a time.

The `stage` column identifies the active or last batch stage (`area_profile`, which includes land cover, `terrain`, `runoff`, `vegetation`, or `water`), or the product for an individual analysis job. A queued batch has no stage until processing starts. Groundwater refresh runs separately in parallel and is represented in the application's progress indicator, not in this worker queue.

Run a worker directly for operations or diagnostics with `python -m terrapulse.worker`; `--once` processes one available job. The API response and status endpoints continue to use the existing analysis/export status fields.

The footer's **Data coverage** switch requests the visible map bounds from `/api/coverage`. Only cells with at least one year of vegetation, surface water or land-cover data are shown; groundwater alone does not make a cell visible. The API returns cached 1 km cells, or aggregated grid blocks at wide or dense views, with colors showing the average year count of vegetation, surface water, land cover and groundwater, or the share of cached cells respectively. At the individual-cell zoom, the tooltip shows groundwater years for the intersecting district: a year counts when at least one full month of requests has completed for all mapped WRIS districts and configured agencies. Completed empty responses count; failed or partially completed requests do not. This indicates district request coverage, not the presence of observations or usable interpolation at a particular cell. Panning or zooming and groundwater refresh completion update the visible coverage. Hover for cache details; double-click a grid block to fit the full extent of its cached 1 km cells, including cells outside the current view. A single cached cell is fitted to that cell. Drawing tools retain their normal double-click behavior. This is a cell-level summary, so it does not imply every pixel in a cell has valid observations.

### Terminal job controls (Windows PowerShell)

From the project root, list job IDs and states with `.\scripts\jobs.ps1 list`. Cancel one analysis or export with `.\scripts\jobs.ps1 cancel <job-id>`; `.\scripts\jobs.ps1 cancel-all` cancels queued jobs and requests cancellation for running jobs. Running work stops at its next processing checkpoint. These commands update SQLite job and analysis/export statuses without deleting cached raster data.

## On-demand cache behavior

Sparse caching is the only mode. It does not allocate a country-sized raster or run a national pre-download. An analysis request clips the AOI to the India boundary, identifies intersecting 1 km cells, and checks each requested month for pixel coverage. For missing cell-months, the worker queries Earth Engine and requests only the missing pixel window. It merges values into staged cell-month Zarr groups while retaining already cached pixels. Coverage tracks processed pixels separately from valid observations, so cloud-masked and no-imagery pixels are not repeatedly fetched as if they were missing.

Storage is `data/store/vegetation/<grid_version>/<product_hash>/<cell_id>/<year>/<month>.zarr`. Each group stores the existing four monthly products plus a pixel coverage mask and product metadata. The product key includes the source, processing settings, grid, CRS, origin and boundary fingerprint. Existing EPSG:4326 monolithic data is not read in sparse mode and is left in place.

## Earth Engine processing

Earth Engine reads `COPERNICUS/S2_SR_HARMONIZED`, applies the configured scene cloud filter and SCL classes (default 4, 5, 6), forms deterministic same-day first-valid mosaics, and calculates monthly metrics server-side from those daily observations. It returns one four-band GeoTIFF per missing cell-month window: `max_ndvi`, `min_ndvi` (NDVI scaled by 10,000), `n_valid`, and `n_above` (integer observation counts). The interchange raster uses int32 bands; the validated backend arrays are cast to cache int16 NDVI and uint8 counts, with `-32768` NDVI nodata and zero counts. Metrics retain the current definitions; they are not calculated from a monthly median. B4/B8 use a common scale which cancels in NDVI.

Set `GEE_PROJECT_ID` in `.env` (copy `.env.example`) or the process environment; `data_source.gee_project_id` in `config/settings.toml` is left empty in the repository and is only a fallback. Authenticate the API and worker with Application Default Credentials or `GOOGLE_APPLICATION_CREDENTIALS`. The configured Cloud project must be registered for Earth Engine and have the Earth Engine API enabled; the principal needs Earth Engine access and Service Usage Consumer where required. `/api/health/gee` performs an explicit live check. No credentials are stored in the repository. Each monthly product's cache hash includes a processing version and collection.

GEE requests are bounded to the missing-pixel bounding window and use the fixed CRS transform. The worker stages the returned GeoTIFF under `data/tmp`, checks band count/order, dimensions, CRS, affine transform, integer encoding, nodata/count consistency and monthly count limits, then removes the staging file. It merges only the missing pixel mask into a staged Zarr replacement and updates SQLite after the Zarr group is published. A cell-month is never modified while Earth Engine is still producing its output. Small windows use `getDownloadURL` (32 MB maximum); larger workloads would need persisted Earth Engine export tasks. Zarr attributes record source, collection, processing version, band types/nodata, grid, metric scale and mask settings. Durable API submissions still run in the separate SQLite worker (one worker at a time). The monthly product adapter is mock-tested; live GEE product generation and quotas still require verification.

### Validation

The GEE provider boundary, monthly GeoTIFF validation and cache-reuse tests run without GEE credentials. Live GEE product generation and production quotas still require verification with representative AOIs.
