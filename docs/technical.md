# TerraPulse technical notes

## Architecture

```text
config/settings.toml
        |
FastAPI API ---- SQLite durable job queue ---- worker.py
                                                |
                             Earth Engine monthly products
                                                |
                               sparse cell-month Zarr cache
                                                |
                           analysis.py, maps, reports, ZIP export

Open-Meteo climate services ---- SQLite climate cache
```

HTTP requests enqueue analysis and export work; a separate worker performs raster processing. The only satellite imagery source is Google Earth Engine. Climate data comes from Open-Meteo and is cached separately in the SQLite database.

## Google Earth Engine usage attribution

Every analysis run receives a unique lower-case Earth Engine workload tag in the form `terrapulse-YYYYMMDD-<12-character-id>`. The worker assigns it with `ee.data.setDefaultWorkloadTag()` before Earth Engine processing starts, so scene discovery and `getDownloadURL()` thumbnail computations inherit the run tag.

At run completion, TerraPulse queries Google Cloud Monitoring for `earthengine.googleapis.com/project/cpu/usage_time`, filtered by:

- The tagged workload: `metric.labels.workload_tag`
- The Earth Engine project: `resource.labels.resource_container`
- The run's processing start and end timestamps
- `resource.type = earthengine.googleapis.com/Project`

The metric is a raw `DELTA`, `DOUBLE` metric with EECU-seconds as its unit. TerraPulse sums each raw returned point once across all matching time series and pages. It does not add the Earth Engine profiler estimate to this result. The profiler remains supplementary diagnostic information.

Monitoring publication may be delayed. Configure retries with `TERRAPULSE_EECU_MONITOR_MAX_RETRIES` and `TERRAPULSE_EECU_MONITOR_RETRY_DELAY_SECONDS`; their defaults are 6 retries and 10 seconds.

The run report uses these statuses:

- `VERIFIED`: a matching completed-usage point was retrieved, or no Earth Engine operation was executed.
- `PENDING`: no matching completed usage was returned before retries ended.
- `UNAVAILABLE`: Cloud Monitoring credentials, permissions, project configuration, or the API client are unavailable.
- `ERROR`: querying Cloud Monitoring failed for another reason.

Google Cloud configuration requires the Monitoring API to be enabled and credentials with `monitoring.timeSeries.list`. TerraPulse accepts Application Default Credentials or the project's existing Earth Engine service-account credentials. It never embeds credential values in reports or source files.

The completed EECU metric covers successful Earth Engine requests only and is marked `VERIFIED` by the implementation only when matching completed points exist. It cannot prove attribution for failed requests or requests with a data-publication gap. Those limitations are retained in the report diagnostic text.

The run report's analysis processing summary includes Site Profile (LULC), terrain, runoff, vegetation, and surface water, with inclusive timings and attempt statuses. LULC discovery and raster URL request attempts are counted separately from vegetation and water monthly operations, and trigger the same workload-tagged Cloud Monitoring query. The cell-month cache totals cover vegetation and water only, not annual LULC cells.

Initial setup from a Windows terminal:

```powershell
gcloud auth login
gcloud auth application-default login
gcloud config set project abhi-project-1-513203
gcloud services enable monitoring.googleapis.com
gcloud projects add-iam-policy-binding abhi-project-1-513203 `
  --member="user:YOUR_EMAIL" `
  --role="roles/monitoring.viewer"
```

Alternatively, set `GOOGLE_APPLICATION_CREDENTIALS` to an existing service-account JSON file. Grant that service account `roles/monitoring.viewer` in the configured Earth Engine project. Do not commit the JSON key or print its contents.

## Sparse vegetation cache

Storage is `data/store/vegetation/<grid_version>/<product_hash>/<cell_id>/<year>/<month>.zarr`. Each group stores:

| Variable | Type | Meaning | No-data |
|---|---|---|---|
| `max_ndvi`, `min_ndvi` | int16 | Monthly maximum/minimum NDVI multiplied by 10,000 | -32768 |
| `n_valid` | uint8 | Valid daily observations | 0 |
| `n_above` | uint8 | Valid observations above `ndvi.high_ndvi_threshold` | 0 |
| `coverage` | bool | Pixels processed, including no-imagery/cloud-masked pixels | false |

Cells are 1 km squares on the fixed EPSG:7755 grid with 10 m pixels. The cache key includes the grid, India boundary fingerprint, Earth Engine collection, and pixel-affecting settings. Analyses classify the stored metrics at request time, so classification thresholds do not invalidate cached imagery.

For each missing cell-month, Earth Engine builds same-day first-valid mosaics and computes the monthly metrics. Returned four-band GeoTIFFs are validated for dimensions, CRS, affine transform, integer encoding, nodata/count consistency, and month-length limits before the cache is updated. Existing covered pixels are retained.

## Site Profile (annual land cover)

Site Profile is the first step of new standard analysis batches, before terrain. It reads all annual 10 m categorical rasters from the reference Earth Engine collection (`projects/sat-io/open-datasets/landcover/ESRI_Global-LULC_10m_TS`), aligned to the existing EPSG:7755 10 m grid with nearest-neighbour resampling. The source values `1, 2, 4, 5, 7, 8, 9, 10, 11` map to TerraPulse class IDs `1–9`; the class names and palette follow the reference implementation. Source no-data is represented as unclassified and reported separately; unexpected class codes are rejected rather than silently remapped.

Each annual raster is cached as a 100 × 100 `uint8` array per existing 1 km cell at `data/store/area_profile/<grid_version>/<source-and-grid-key>/<cell_id>/<year>.npy`. The key includes the grid, processing version, source collection and the discovered annual item IDs/assets. SQLite's `cell_products` and `spatial_cells` tables index the cached year/cell products. Results use the durable analysis worker and are written under `data/analyses/<id>/`.

Annual class areas and AOI shares use TerraPulse's local projected-grid ground-area weights. First-to-last flows compare the earliest and latest available years in the requested period on the shared pixel grid, including pixels classified in either year. A one-sided missing classification is shown as Unclassified / No data, not a confirmed change; pixels unclassified in both years are excluded. The existing 9×9 `matrix_km2` still contains classified-to-classified transitions; `flow_matrix_km2` uses `flow_class_codes` to include one-sided flows. A single available year has no transition diagram. Existing profiles must be rerun to calculate the expanded flows, but their annual cell caches remain reusable. The results list intersecting administrative areas using the local boundary GeoPackages, with warnings when a layer is unavailable. `POST /api/area-profiles` also queues a standalone API analysis, `GET /api/area-profiles/{id}` reports status/results, `GET /api/area-profiles/{id}/preview?year=...` returns an AOI-masked PNG and legend, and `GET /api/area-profiles/{id}/class-at-point?year=...&lon=...&lat=...` identifies the cached class at a map click. The shared timeline and comparison controls select the land-cover year; months and seasons use their calendar year, and unavailable years have no land-cover overlay. The Results panel links class selection across the annual composition chart, transition diagram, and map overlay.

Site Profile keeps the administrative profile above Land Cover, Soil Profile, and Aquifer sub-panels. The first summary row shows the most extensive classified land cover in the selected map year and the largest net class-area gain and loss between the first and last available years; these net differences may include changes in missing classification. The second row shows the prominent soil type from ICAR agro-ecological sub-regions, soil texture and principal aquifer by AOI area. The soil-type chart appears above soil texture; the sub-regions are not displayed separately. Interpretation buttons show category text; land-cover and soil-type entries are placeholders until supplied. Soil-type areas use equal-area polygon intersections and exclude conflicting overlaps. The transition diagram scales node bars and ribbons using the same area scale; node totals reflect the flows available in the saved profile. Hovering or focusing a class in the diagram or annual legend shows its endpoint areas, AOI shares, net change, and largest mapped incoming and outgoing transitions. No-data flows are excluded from those major class-to-class transitions.

Results initially open on Summary. Enabling Annual Land cover switches the shared map period to Annual and selects 2025 when available, otherwise the latest available land-cover year; the period can still be changed manually afterward. Charts can be expanded into an interactive floating window and closed with its close button, Escape, or a click outside.

Results report Earth Engine as the source for each year. The datasets popover reports the latest year in the reference collection (availability can vary by location); its tooltip distinguishes the latest locally cached year. Source terms and attribution should be checked in the collection. Previously cached mixed-source profiles must be rerun to use the new source.

## GEM-15 terrain processing core

`terrapulse.terrain_source` reads the official GEM-15 STAC `dtm` asset as a windowed COG and caches each source-aligned window under the existing 1 km cell ID at `data/store/terrain/<grid_version>/<source_key>/<cell_id>/halo-2/dtm.tif`. The cached GeoTIFF keeps the COG's native 15 m pixels, local UTM CRS, and affine transform; a two-pixel native-grid halo is included by default. Overlap between neighboring windows is intentional so downstream processing can use boundary context without resampling cell-by-cell.

`terrapulse.terrain` assembles supplied source windows to a projected 15 m grid and supports alignment to a source transform. `terrapulse.terrain_processing` provides Horn slope, priority-flood depression conditioning, D8 flow accumulation, TWI, robust median/MAD thresholds, AOI-area-weighted elevation/TWI histograms and slope-class areas, and elevation contours. Hydrology uses surrounding valid cells outside the AOI when the caller provides contextual windows; NoData remains a barrier.

For new terrain analyses, the contour interval is the 1, 2, 5, or 10 multiple of a power of ten closest to one tenth of the valid AOI elevation range, with a minimum of 1 m. Contour levels are multiples of that interval within the AOI's elevation range; their lines are generated using the contextual raster and clipped to the AOI. A flat AOI produces no contour lines or interval. The chosen interval is saved in `summary.contour_interval_m`; existing results retain their saved contours, while a changed processing signature causes reruns to use the new method.

The cached metadata records the GEM-15 v1 source, EGM96 vertical datum, CC BY 4.0 licence, and required Google attribution. `POST /api/terrain/analyses` validates an AOI and queues work on the existing durable analysis worker; `GET /api/terrain/analyses/{id}` returns status and, on completion, summary, contour GeoJSON, source metadata, and paths to persisted GeoTIFFs. The worker discovers intersecting STAC items, reads/caches context windows using the existing 1 km cell IDs, and writes analysis products beneath `data/analyses/<id>/`.

`GET /api/terrain/analyses/{id}/layers` lists the available terrain rasters and `GET /api/terrain/analyses/{id}/preview?layer=...` returns a map-ready PNG and legend, masked and cropped to the AOI; the 3 km processing context remains available for hydrology. TWI classes use AOI median M and median absolute deviation MAD, with fixed boundaries M − 1.4826×MAD, M and M + 1.4826×MAD. Low is below the first boundary, Moderate includes the first and is below M, High includes M through the third boundary, and Very high is above the third. When MAD is zero, values equal to M fall into High. The histogram marks these three boundaries, with the median coinciding with the middle boundary. New analyses use this method; saved analyses retain their old classification until the user applies the fixed-MAD classification, which calls `POST /api/terrain/analyses/{id}/thresholds` with `{}` and updates the persisted class raster, result and metadata without recalculating TWI. The changed processing signature prevents old results being reused as new analyses. When Terrain is selected, the Results panel stacks Elevation, Slope, and Potential Water Accumulation sections, with histograms and source and methodology notes. The Potential Water Accumulation map shows the wetness classes. Continuous TWI and contributing area remain available through the raster API, but are not separate map controls.

Elevation previews use the original continuous elevation palette stretched to the valid AOI's 2nd and 98th elevation percentiles, with values outside those limits clamped to the end colours. The horizontal legend shows these display limits; NoData remains transparent. Histogram bar colours use the same AOI-specific stretch and interpolation at each bin's centre and are returned with the preview legend, including for saved analyses, without recomputing the raster.

The TWI histogram takes its class colours from the classified map legend and changes colour at the class thresholds within a bin. Bar height represents the total area in that histogram interval, not an area apportioned by colour. New terrain results classify slope by percent gradient (`100 × tan(slope in degrees)`): nearly level 0–1%, very gently sloping 1–3%, gently sloping 3–8%, moderately sloping 8–15%, moderately steep 15–30%, and steep above 30%. The summary identifies the class with the largest area. The terrain processing signature changes to prevent reuse of old degree-based classifications; saved older results retain their legacy labels until a new analysis is run. The slope raster and its statistics remain in degrees. The TWI and slope class legends, slope tooltip, and predominant-slope card express class areas as percentages of the total rasterized AOI area (AOI pixel count multiplied by pixel area), including NoData. Each legend reports NoData using that product's own valid area; slope and TWI coverage can differ. Percentages are unavailable when the required area metadata is missing or inconsistent. The slope chart scales its vertical axis to the largest class area and shows the hovered class and its area.

Hillshade is a visual-only preview derived from the saved elevation grid, including for existing analyses. Horn gradients use the surrounding grid before AOI clipping, with illumination from the northwest at 45 degrees; NoData neighborhoods remain transparent. The preview is preloaded, so its independent, default-off control does not trigger processing. It blends above analytical rasters using a contrast-enhanced soft-light effect, below contours and runoff, independently of analytical layer opacity. The enhancement is visual and does not change terrain statistics or hydrology.

Potential Runoff Corridors are extracted by a durable worker job from the persisted D8 downstream-index and contributing-area grids; no elevation, slope, routing or TWI recalculation is needed. The threshold is the 90th percentile of contributing area across all valid pixels in the processing context, including non-stream pixels; cells at or above the threshold qualify. Ties at the threshold can result in more than 10% qualifying. The analysis panel shows the cell-count histogram, median, threshold and displayed corridor count. Its horizontal axis and bins use logarithmic contributing-area intervals, while its vertical axis uses log₁₀(count + 1), allowing zero-count bins while labels and tooltips show actual cell counts. `POST /api/terrain/analyses/{id}/runoff` accepts an empty JSON object and returns a job ID; `GET /api/terrain/analyses/{id}/runoff/{job_id}` reports its state and GeoJSON when complete. At each confluence the branch with the greatest accumulated length inside the AOI continues downstream; other branches end at the junction, so links are not duplicated. Isolated cells are omitted and displayed linework is clipped to the AOI, possibly into multiple pieces for one corridor. Corridor length and downstream-end contributing area refer to the full joined corridor in the available processing coverage, not just its visible portion. Results are saved under the analysis `runoff/` directory and reused for unchanged input grids and method; older cached networks are refreshed. The current model uses the existing 3 km context; boundary effects can truncate contributing areas.

Displayed nonzero measurements with magnitude below 0.01 are rounded to one significant digit; chart ticks and range endpoints retain additional precision when needed to remain distinguishable. Other measurements retain their existing precision. This formatting does not change the runoff threshold used for extraction. Bars below the threshold are pale; qualifying intervals use the map's colour scale at the geometric midpoint of the qualifying portion. A bin crossing the threshold is split visually, but its height and tooltip describe the entire bin, not counts apportioned by colour. If no map colour range is available, qualifying intervals are grey.

Selecting a corridor reconstructs its D8 cell path and reverse-traverses from cells intersecting its AOI-visible geometry, including upstream cells below the corridor threshold. A tributary's shared terminal junction is assigned to the receiving corridor, so selecting the tributary does not include neighbouring branches. When the only visible part lies in that junction cell, the immediately upstream cell is used instead. The selected line is highlighted along its full saved path, including outside the AOI. A single cell mask supplies the displayed polygon, total area, rasterized-AOI share, and means from available elevation and slope cells; upstream corridor counts cover mapped corridors only. Hovering over the contributing area shows these statistics. Boundary stretches adjacent to the raster or NoData edge are dashed and flagged as potentially clipped; an AOI crossing alone is not clipping. Clicking elsewhere clears the selection, and selecting another corridor replaces it. `POST /api/terrain/analyses/{id}/runoff/{job_id}/catchment` accepts `{"feature_id": "..."}` and returns a GeoJSON feature; results are cached in memory by network and raster versions. The existing context and NoData limit the available upstream area.

The terrain summary reports the Very high wetness-class area and its percentage of total rasterized AOI area. It also reports the longest connected qualifying runoff path, maximizing the path length inside the AOI even when it passes through confluences or temporarily leaves the AOI. Its upstream area counts all valid D8 cells inside the rasterized AOI that drain to the downstream cell of the path's last AOI-intersecting link, including cells below the corridor threshold. The percentage uses total rasterized AOI area; NoData cells cannot contribute, and upstream flow outside the 3 km processing context may be missing. A cached runoff result without this summary is recalculated from saved grids. The runoff map colours each corridor by its downstream-end contributing area in the full processing coverage, using a logarithmic colour scale with a matching legend; this is distinct from the card's AOI-only upstream area. Selected corridors remain highlighted.

The analysis worker processes one job at a time. Data coverage is enabled on app startup. The Run analysis dropdown selects Land cover, Terrain (including runoff), Vegetation, Surface Water, and Groundwater; all are selected initially, the Select all checkbox toggles all choices, at least one is required, and choices persist until changed or the page is reloaded. Clicking Run analysis switches off data coverage and queues only selected worker stages in the order Site Profile, Terrain/Runoff, Vegetation, Surface Water. Groundwater runs independently when selected. When Groundwater is selected without Terrain, the usual AOI/context GEM-15 windows and station elevations are prepared without terrain derivatives or runoff. Unselected result tabs are disabled. Climatology runs independently on every accepted run. Failed steps are reported and remaining steps continue; completed results and map layers are available immediately. Existing independent jobs retain their place, and selections and progress survive worker recovery. The Summary tab is still a placeholder. The progress bar estimates selected stages by step rather than elapsed time; runoff has no intermediate percentage.

Multi-item and multi-zone source mosaics, production-sized performance, vertical-offset limitations, and representative live-AOI results still require validation. Three-dimensional terrain and elevation cross-sections are intentionally deferred.

## SQLite and job lifecycle

SQLite stores analysis records, durable worker jobs, scene acquisition metadata, and the sparse-cell spatial/product index. Analysis and export jobs are claimable, retryable, cancellable, and recovered after worker restart. Use `scripts/jobs.ps1` to inspect or cancel work and `scripts/inspect.ps1` to view cache/database sizes.

The climate service stores Open-Meteo daily values and versioned monthly aggregates in SQLite. Soil moisture and temperature products share daily rows while retaining per-field fetch state, so adding variables does not overwrite previously cached observations.

The optional administrative-boundary overlay builds a SQLite R-tree sidecar index for local GeoPackages. Index entries are invalidated when a source file changes.

## Grid and area calculations

The grid uses EPSG:7755, 10 m pixels, anchor `(4000000, 4000000)` metres, 1 km cells, and version `india_epsg7755_10m_v1`. `INDIA_STATES.gpkg` supplies the supported area. Pixel-area weights correct projection scale when computing area statistics; AOI area uses WGS84 geodesic area.

## Limitations

Live Earth Engine product generation, production quotas, and representative-AOI output still require validation. There is one analysis worker per deployment. Before exposing the API beyond localhost, add authentication, HTTPS/reverse proxy, quotas, and appropriate operational controls.
