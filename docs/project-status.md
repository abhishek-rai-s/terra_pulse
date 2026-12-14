# Project status and handoff

Updated: 2026-11-29

This file is a short handoff note for future TerraPulse work. The detailed behavior and setup instructions remain in `README.md` and the topic notes under `docs/`.

## Project

TerraPulse is a Windows-oriented India geospatial analysis app. The backend is Python/FastAPI with a durable SQLite worker; the frontend is React/TypeScript with Leaflet. Earth Engine supplies satellite products, Open-Meteo supplies climate observations, and local GeoPackages supply other spatial sources. Raster products are processed on demand and cached sparsely by grid cell and month.

## Work present in the current workspace

The current source and documentation describe these implemented areas:

- Vegetation analysis with Sentinel-2, a sparse Zarr cache, durable queued processing, maps, charts, and exports.
- Dynamic World surface-water monitoring and cache behavior.
- Open-Meteo climatology with daily/monthly SQLite caching and rainfall, temperature, and soil-moisture views.
- India-WRIS groundwater monitoring with editable administrative aliases, SQLite observation caching, GEM-15 station elevations, AOI-centroid IDW charts, and a groundwater station map layer.
- Site Profile support for land cover, soil texture, and aquifer summaries from local sources.
- GEM-15 terrain processing, terrain statistics and maps, contours, flow accumulation, runoff corridors, and contributing-area selection.
- Versioned administrative boundary tiles and local boundary metadata.
- Public-link sharing through Cloudflare quick tunnels, including access-code handling and public-mode restrictions.
- Per-run Markdown performance reports, processing-stage timings, cache statistics, and Earth Engine usage attribution diagnostics.
- Expanded UI for combined analysis runs, maps/layers, charts, downloads, and status reporting.

These are descriptions of the current workspace, not a claim that every path has been manually validated or committed.

## Validation and known follow-up

- `docs/manual-test-checklist.md` states that the browser checklist has **not yet been executed**. Run the documented browser workflow before calling the full UI behavior verified.
- `docs/technical.md` notes that multi-item/multi-zone source mosaics, production-sized performance, vertical-offset limitations, and representative live-AOI results still need validation. Three-dimensional terrain and elevation cross-sections are deferred.
- Live Earth Engine processing requires a configured project and credentials; mock-based tests do not validate a live imagery run.
- Check `docs/troubleshooting.md`, `docs/india-grid-queue.md`, `docs/administrative-boundaries.md`, `docs/water-monitoring.md`, and `docs/soil_aquifer_classification.md` for operational details and constraints.

## Workspace state at handoff

At the time of this note, Git reported many modified tracked files and untracked implementation, test, asset, and documentation files across `backend/`, `frontend/`, `config/`, `scripts/`, and `docs/`. The latest visible commit was `d723049` (`Add Dynamic World surface-water monitoring alongside vegetation`), following `a5f503b` (`Initial TerraPulse source baseline`). Treat all current uncommitted changes as user work: inspect before editing, staging, reverting, or cleaning anything. No tests or manual checks were run while writing this note.

## Useful starting points

- Setup and feature overview: `README.md`
- Architecture and implementation details: `docs/technical.md`
- Queue and sparse-cache behavior: `docs/india-grid-queue.md`
- Not-yet-executed browser checks: `docs/manual-test-checklist.md`
- Run report sample: `docs/run-performance-sample.md`
