# Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `settings.toml: ...` error at start | The message names the invalid key. Fix `config\settings.toml` and restart. |
| Earth Engine initialization fails | Confirm the Cloud project is registered for Earth Engine, the API is enabled, and the API and worker have ADC or a valid `GOOGLE_APPLICATION_CREDENTIALS` service account. |
| Analysis remains queued | Start `scripts\start-backend.ps1`, which launches the API and worker, or inspect/cancel queued work with `scripts\jobs.ps1`. |
| Analysis fails while processing imagery | Check `data\logs\terrapulse.log`; transient job failures retry automatically. Rerun a failed analysis to retry failed cell-months. |
| Monthly product rejected | The backend validates band order, dimensions, CRS, transform, dtype, nodata, and observation counts before cache publication. Review the error in the analysis response and backend log. |
| Months show "Cloud-masked" | Imagery existed, but all pixels failed the configured SCL mask. No values are invented. |
| Open-Meteo climate data unavailable | Check connectivity, configured endpoint, request limits, date availability, and any required API credentials. Unavailable observations remain missing. |
| Out of memory | Reduce AOI size; the per-request area limit is configured in `limits.max_aoi_km2`. |
| `CRSError: The EPSG code is unknown` | Another program (PostgreSQL/PostGIS, QGIS) set a global `PROJ_LIB`/`PROJ_DATA`. TerraPulse ignores it in-process and the scripts clear it for their process. |
| `pip install` fails | Use a supported 64-bit Python version and rerun `scripts\setup.ps1`. |
| `running scripts is disabled` | Run `Set-ExecutionPolicy -Scope Process Bypass` in that PowerShell window. |
| Frontend: "Backend not reachable" | Start `scripts\start-backend.ps1`; host and port come from `[server]` in settings. |
| Blank basemap | Offline or the tile provider is blocked; switch basemap. Analysis processing is separate. |
| Disk filling | Run `scripts\inspect.ps1`. Remove saved `data\analyses\` results only if you no longer need them; removing `data\store\vegetation\` clears the raster cache. |
