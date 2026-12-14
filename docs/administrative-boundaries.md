# Administrative boundary tiles

TerraPulse can render administrative boundaries from a versioned PMTiles vector archive. The original GeoPackages in `data/Shapefiles` remain the source of truth and are never modified. When no archive has been built, the map shows a message asking you to run `.\scripts\update-boundary-tiles.ps1 all`.

## Building the archive

Run from the repository root:

```powershell
.\scripts\update-boundary-tiles.ps1 all
.\scripts\update-boundary-tiles.ps1 villages
.\scripts\update-boundary-tiles.ps1 states districts
```

Name the layers to update (`country`, `states`, `districts`, `subdistricts`, `villages`, or `all`); `INDIA_*.gpkg` file names also work. With no names it prints usage and does nothing. Layers you don't name keep their previously built tiles; a layer that was never built and isn't named is left out of the archive. The script merges the layers into one versioned archive, verifies it and activates it. It installs any missing Python packages (`geopandas`, `pyogrio`, `pyarrow`, `pmtiles`) and needs no other tools.

After changing a source file, run it again for that layer. Each layer is cached in `data/boundaries/cache` by its source hash, so an unchanged named layer is reused and the run finishes in seconds. Add `-Force` to rebuild the named layers anyway. The village layer is large, so its first build takes hours. The two newest archives are kept for rollback. Hard-refresh the browser afterwards.

The village source layer expects `id` (unique and non-null), `village`, `vlcode`, `sdcode`, `dtcode`, and `stcode`. The generated tiles expose `village` as `town_village_name` for map popups.

Layers and zoom ranges: `country` 0–9, `states` 0–9, `districts` 6–11, `subdistricts` 8–13, `villages` 10–15. The country outline is drawn as a single red line (about 2.5 px).

Symbology (colour, width in px, opacity, solid/dot/dash line type) is defined once in `frontend/src/boundaryStyles.ts`; the map layers and the legend both read it, and changing it needs no tile rebuild.

## Archive layout

The build produces these files (they can also be supplied from elsewhere):

* `data/boundaries/tiles/<version>.pmtiles`
* `data/boundaries/manifests/<version>.json`
* `data/boundaries/manifest.json` (active version)

The manifest lists the version, archive file name and the vector layers (`id`, `min_zoom`, `max_zoom`, `fields`, `key_fields`). Expected layer ids are `states`, `districts`, `subdistricts` and `villages`; each feature should carry a unique `tp_id`. Keep old versioned archives available while clients may still have the prior manifest cached.

## Serving

The API serves the active manifest at `/api/boundaries/tiles/manifest` and the versioned archive at the URL in that manifest. Manifest responses are revalidated; versioned archive responses are immutable and support HTTP byte ranges for PMTiles clients. A byte-range request should return HTTP `206 Partial Content`.

The map uses the tile layer’s attributes for hover highlighting and click popups. A missing, malformed or unreadable archive is reported as an error.

## Roll back

Copy a saved manifest from `data/boundaries/manifests/<version>.json` over `data/boundaries/manifest.json`. Its archive must still exist in `data/boundaries/tiles`.
