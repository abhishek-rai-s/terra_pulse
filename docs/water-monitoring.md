# Dynamic World water monitoring

TerraPulse water analysis uses `GOOGLE/DYNAMICWORLD/V1` for monthly source metrics. Earth Engine only acquires data and computes the three monthly source layers; monthly classification, seasonal aggregation, annual intensity, area statistics, maps, and exports run in the TerraPulse backend.

## Cache contents and processing

The shared deterministic 1 km cell grid and sparse Zarr cache store only:

- `water_probability` — monthly mean water probability (`float32`, NoData `-9999`).
- `water_frequency` — monthly count of valid observations labelled water (`uint16`, NoData `65535`).
- `valid_count` — monthly count of valid observations (`uint16`, NoData `65535`).

The cache also has the shared cell-coverage array used by vegetation ingestion. No classified monthly mask, seasonal product, or annual product is persisted. Source cache identity includes the grid, Dynamic World collection, and source-processing version, but not water classification thresholds. Threshold changes therefore reuse source metrics.

Monthly classification requires probability `>= 0.40`, water-frequency ratio `>= 0.50`, and at least 2 observations by default. Seasonal groups are WN (Jan–Feb), SM (Mar–May), MO (Jun–Sep), and PM (Oct–Dec). Seasonal classification requires at least one valid month by default; annual intensity requires at least three valid seasonal classifications. These values are configurable under `[water]` in `config/settings.toml`.

No observations remain NoData. In particular, a valid month with zero water labels is distinct from an unavailable month. Annual intensity counts water classifications only among valid seasons; an intensity of 4 is not scientific proof of permanent water.

## Running and backfilling

1. Configure Earth Engine access using the existing GEE project and credentials (`GEE_PROJECT_ID` in `.env`, with ADC or `GOOGLE_APPLICATION_CREDENTIALS`).
2. Start the existing TerraPulse backend and durable worker.
3. Choose **Water (Dynamic World)** in the analysis panel, select an AOI and year range, and run the analysis.

The worker processes missing cell-months serially through the existing durable SQLite job queue. To backfill history, choose a range beginning in 2017; already complete cell-months and overlapping grid cells are reused. The API can preflight an AOI/year range with `POST /api/water/cache` and submit work with `POST /api/water/analyses`. Job status and results use `GET /api/analyses/{id}`; maps, CSV, and ZIP export use the shared analysis endpoints.

The surface-water ZIP includes monthly, seasonal, and annual CSVs, the AOI, metadata when available, and only monthly water-class, seasonal water-class, and annual water-intensity GeoTIFFs. Older water ZIPs are rebuilt on the next download.

Year ranges are processed as whole calendar months, and the in-progress month is excluded using the existing analysis cutoff.

To update after new Dynamic World data becomes available, rerun the water analysis for the affected period. Missing and previously unavailable cell-months are checked again; complete cached months are reused. No separate seasonal or annual update is needed.
