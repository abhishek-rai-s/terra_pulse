> Synthetic example. It is not a live analysis or a Cloud Monitoring result.

# TerraPulse – Run Performance Report

## 1. Run Overview

| Parameter | Value |
|---|---|
| Run ID | RUN_20261124_001 |
| Run Date | 24 November 2026 |
| Start Time | 24 November 2026, 13:05:26.241 IST |
| Completion Time | 24 November 2026, 13:05:26.350 IST |
| Run Status | Completed |
| AOI centroid (latitude, longitude) | 28.050000, 77.050000 |
| Location (village / sub-district / district / state / country) | [Example village 1, Example village 2] / [Example sub-district] / [Example district] / [Example state] / [India] |
| AOI Area | 12.500 km² |
| AOI Type | Polygon |
| AOI Geometry SHA-256 | ea6d80b9ea5d93c91e66a68576d2d13262f94941a8d987e9ad09033ac3138cfa |
| Time Period | 2020–2021 |
| Processing Type | Partially Cached |
| Cache Utilisation | 40.00% |
| Request received | 24 November 2026, 13:05:26.241 IST |
| Processing started | 24 November 2026, 13:05:26.261 IST |
| Processing completed | 24 November 2026, 13:05:26.350 IST |
| Response received | 24 November 2026, 13:05:26.322 IST |
| Results displayed | 24 November 2026, 13:05:26.322 IST |

## 2. Overall Performance Summary

| Parameter | Value |
|---|---|
| Total time (Click to Display) | 4.200 seconds (0.070 minutes) |
| Total backend processing time | 0.069 seconds (0.001 minutes) |
| Total frontend rendering time | 0.300 seconds (0.005 minutes) |
| Profiled GEE EECU-seconds (partial estimate) | 0.150 |
| Total GEE EECU-seconds | Unavailable (Unavailable: Profiler values are partial; the separate raster download is not captured.) |
| Total GEE EECU-hours | Unavailable |
| GEE monthly retrieval operations | 1 |
| GEE scene-discovery operations | 0 |
| LULC annual discovery requests | 0 |
| LULC raster URL requests | 0 |
| Number of cached cell-month operations | 4 |
| Number of fresh cell-month operations | 6 |

### Analysis processing summary

| Analysis | Status | Attempts | Processing time |
|---|---|---:|---|
| Site Profile (LULC) | Not recorded | 0 | Unavailable |
| Terrain | Not recorded | 0 | Unavailable |
| Runoff | Not recorded | 0 | Unavailable |
| Vegetation | Completed | 1 | 0.065 seconds (0.001 minutes) |
| Surface Water | Not recorded | 0 | Unavailable |

Processing times are inclusive and sum recorded attempts. LULC request counts include attempts; cell-month cache totals cover vegetation and water only.

### Download, cache-write, and climatology timings

| Module | Process | Operations | Wall-clock time |
|---|---|---:|---|
| climatology | Climatology query | 1 | 0.028 seconds (0.000 minutes) |
| vegetation | Cache write | 1 | 0.010 seconds (0.000 minutes) |
| vegetation | Raster download | 1 | 0.020 seconds (0.000 minutes) |

These wall-clock timings may overlap other stages and must not be added to inclusive totals. Climatology is recorded when its request finishes.

## 3. Processing Configuration

- **Earth Engine collection:** test collection

## 4. GEE Computational Consumption Summary

| Module | Dataset | Profiled requests | Sum of displayed EECU-seconds (partial estimate) |
|---|---|---:|---:|
| vegetation | test collection | 1 / 1 | 0.150 |

Profiler figures sum rounded numeric rows; they are partial estimates, not a verified total or billable usage. Rows marked '-' are excluded. The separate raster download is not captured. Failed requests may not have performance metrics. See Appendix B for individual profiles.

## 5. Cache Performance

| Parameter | Value |
|---|---|
| Processing Classification | Partially Cached |
| Requested cell-month pixels | 100 |
| Retrieved from Cache (pixels) | 40 |
| Freshly Processed (pixels) | 60 |
| Cache Percentage | 40.00% |
| Cached cell-month operations | 4 |
| Fresh cell-month operations | 6 |
| GEE computational consumption | Unavailable EECU-seconds (Unavailable) |

| Module | Requested cell-month operations | Cached operations | Fresh operations | Cached pixels | Fresh pixels |
|---|---:|---:|---:|---:|---:|
| vegetation | 10 | 4 | 6 | 40 | 60 |

## 6. Errors and Warnings

No errors recorded.

## 7. Final Assessment

- Total user-perceived duration: 4.200 seconds.
- Slowest measured detail or independent stage: Frontend rendering (0.300 seconds).
- Cache utilisation: 40.00% (Partially Cached).
- Run outcome: Completed.

## Appendix A. Detailed Process Timing

Numbered sub-processes are nested within their parent; inclusive totals already contain their child timings. Do not add parent and child durations. Sibling and independent stages can overlap. Climatology is requested separately when its panel loads and is not included in the batch backend total.

| # | Process | Scope | Type | Module / dataset | Start (IST) | End (IST) | Duration (sec) | Status |
|---:|---|---|---|---|---|---|---:|---|
| 1 | Backend processing | Total (inclusive) | API | — | 24 November 2026, 13:05:26.261 IST | 24 November 2026, 13:05:26.335 IST | 0.069 | Completed |
| 1.1 | Vegetation processing | Total (inclusive) | GEE / Local | vegetation / test collection | 24 November 2026, 13:05:26.261 IST | 24 November 2026, 13:05:26.334 IST | 0.065 | Completed |
| 1.1.1 | Cache checking | Detail | Cache | vegetation | 24 November 2026, 13:05:26.280 IST | 24 November 2026, 13:05:26.294 IST | 0.000 | Completed |
| 1.1.2 | Monthly Earth Engine retrieval | Total (inclusive) | GEE | vegetation / test collection | 24 November 2026, 13:05:26.294 IST | 24 November 2026, 13:05:26.334 IST | 0.040 | Completed |
| 1.1.2.1 | Raster download | Detail | Network | vegetation / test collection | 24 November 2026, 13:05:26.299 IST | 24 November 2026, 13:05:26.319 IST | 0.020 | Completed |
| 1.1.2.2 | Cache write | Detail | Cache | vegetation / test collection | 24 November 2026, 13:05:26.320 IST | 24 November 2026, 13:05:26.330 IST | 0.010 | Completed |
| 2 | Frontend rendering | Independent | Frontend | — | 24 November 2026, 13:05:26.322 IST | 24 November 2026, 13:05:26.322 IST | 0.300 | Completed |
| 3 | Climatology query | Independent | Network / Local | climatology / Open-Meteo | 24 November 2026, 13:05:26.322 IST | 24 November 2026, 13:05:26.350 IST | 0.028 | Completed |

## Appendix B. Detailed GEE Profiles

| # | Module | Dataset | Request | EECU-seconds (partial estimate) | Status |
|---:|---|---|---|---:|---|
| 1 | vegetation | test collection | 2020-01 scene IDs | 0.150 | Captured |

The provider uses interactive downloads; no Earth Engine batch task IDs are available.

### Profile 1: vegetation — 2020-01 scene IDs

     EECU·s PeakMem Count  Description
      0.125     20k     8  (plumbing)
      0.025      4k     3  Algorithm example
       -         3k     1  Algorithm other

<!-- TERRAPULSE_RUN_DATA:{"run_id":"RUN_20261124_001","status":"Completed","initiated_at":"2026-11-24T07:35:26.241+00:00","request_received_at":"2026-11-24T07:35:26.241+00:00","processing_started_at":"2026-11-24T07:35:26.261+00:00","processing_completed_at":"2026-11-24T07:35:26.350+00:00","response_received_at":"2026-11-24T07:35:26.322+00:00","results_displayed_at":"2026-11-24T07:35:26.322+00:00","total_user_seconds":4.2,"backend_seconds":0.06919749999906344,"frontend_render_seconds":0.3,"aoi":{"geometry_sha256":"ea6d80b9ea5d93c91e66a68576d2d13262f94941a8d987e9ad09033ac3138cfa","area_km2":12.5,"type":"Polygon","latitude":28.05,"longitude":77.05,"administrative_names":{"village":["Example village 1","Example village 2"],"subdistrict":["Example sub-district"],"district":["Example district"],"state":["Example state"],"country":["India"]}},"period":"2020\u20132021","configuration":{"Earth Engine collection":"test collection"},"stages":[{"id":"a1629be670824ba48479aed7e6809d72","process":"Backend processing","type":"API","module":null,"dataset":null,"parent_id":null,"started_at":"2026-11-24T07:35:26.261+00:00","ended_at":"2026-11-24T07:35:26.335+00:00","duration_seconds":0.06919749999906344,"status":"Completed","error":null},{"id":"b70f57538f5b40a1af3aa22f2ca62446","process":"Cache checking","type":"Cache","module":"vegetation","dataset":null,"parent_id":"sample-vegetation","started_at":"2026-11-24T07:35:26.280+00:00","ended_at":"2026-11-24T07:35:26.294+00:00","duration_seconds":2.479999966453761e-05,"status":"Completed","error":null},{"id":"44304a8dbbf148bd85b82e881faea5a1","process":"Frontend rendering","type":"Frontend","module":null,"dataset":null,"parent_id":null,"started_at":"2026-11-24T07:35:26.322+00:00","ended_at":"2026-11-24T07:35:26.322+00:00","duration_seconds":0.3,"status":"Completed","error":null},{"id":"sample-vegetation","process":"Vegetation processing","type":"GEE / Local","module":"vegetation","dataset":"test collection","parent_id":"a1629be670824ba48479aed7e6809d72","started_at":"2026-11-24T07:35:26.261+00:00","ended_at":"2026-11-24T07:35:26.334+00:00","duration_seconds":0.065,"status":"Completed","error":null},{"id":"sample-retrieval","process":"Monthly Earth Engine retrieval","type":"GEE","module":"vegetation","dataset":"test collection","parent_id":"sample-vegetation","started_at":"2026-11-24T07:35:26.294+00:00","ended_at":"2026-11-24T07:35:26.334+00:00","duration_seconds":0.04,"status":"Completed","error":null},{"id":"sample-download","process":"Raster download","type":"Network","module":"vegetation","dataset":"test collection","parent_id":"sample-retrieval","started_at":"2026-11-24T07:35:26.299+00:00","ended_at":"2026-11-24T07:35:26.319+00:00","duration_seconds":0.02,"status":"Completed","error":null},{"id":"sample-write","process":"Cache write","type":"Cache","module":"vegetation","dataset":"test collection","parent_id":"sample-retrieval","started_at":"2026-11-24T07:35:26.320+00:00","ended_at":"2026-11-24T07:35:26.330+00:00","duration_seconds":0.01,"status":"Completed","error":null},{"id":"sample-climate","process":"Climatology query","type":"Network / Local","module":"climatology","dataset":"Open-Meteo","parent_id":null,"started_at":"2026-11-24T07:35:26.322+00:00","ended_at":"2026-11-24T07:35:26.350+00:00","duration_seconds":0.028,"status":"Completed","error":null}],"cache":{"classification":"Partially Cached","requested_cell_month_pixels":100,"cached_pixels":40,"fresh_pixels":60,"requested_cell_month_operations":10,"cached_operations":4,"fresh_operations":6,"cache_percentage":40.0,"gee_monthly_operations":1,"gee_discovery_operations":0,"modules":{"vegetation":{"requested_pixels":100,"cached_pixels":40,"fresh_pixels":60,"requested_operations":10,"cached_operations":4,"fresh_operations":6}}},"eecu":{"seconds":null,"hours":null,"status":"Unavailable","note":"Profiler values are partial; the separate raster download is not captured."},"errors":[],"gee_profiles":[{"module":"vegetation","dataset":"test collection","operation":"2020-01 scene IDs","profile":" EECU\u00b7s PeakMem Count  Description\n  0.125     20k     8  (plumbing)\n  0.025      4k     3  Algorithm example\n   -         3k     1  Algorithm other\n","error":null,"seconds":0.15}]} -->
