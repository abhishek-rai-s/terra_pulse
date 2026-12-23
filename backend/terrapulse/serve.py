"""python -m terrapulse.serve [--with-frontend] [--host H] [--port P]   Starts the API on the host/port from
settings.toml. TERRAPULSE_HOST / TERRAPULSE_PORT override them too (containers listen on 0.0.0.0)."""
import argparse, os, uvicorn
from . import _projenv  # noqa
from .settings import load, SettingsError
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--with-frontend", action="store_true", help="also serve the built frontend (frontend/dist)")
    ap.add_argument("--port", type=int, help="override server.port from settings.toml (or TERRAPULSE_PORT)")
    ap.add_argument("--host", help="override server.host from settings.toml (or TERRAPULSE_HOST), e.g. 0.0.0.0 in a container")
    a = ap.parse_args()
    host = a.host or os.getenv("TERRAPULSE_HOST")
    port = a.port or (int(os.environ["TERRAPULSE_PORT"]) if os.getenv("TERRAPULSE_PORT") else None)
    server = {**({"serve_frontend": True} if a.with_frontend else {}), **({"port": port} if port else {}),
              **({"host": host} if host else {})}
    try: S = load(overrides={"server": server} if server else None)
    except SettingsError as e: print(f"ERROR: {e}"); raise SystemExit(2)
    swept = S.sweep_tmp()  # staging leftovers of interrupted downloads / GEE requests
    if swept: print(f"Removed {swept} stale item(s) from {S.tmp_dir}")
    from .api import create_app
    import threading
    from .soil_aquifer import warm_sources
    # Pre-load the national soil/aquifer polygons in the background so the first report does not wait for them.
    threading.Thread(target=warm_sources, name="warm-soil-aquifer", daemon=True).start()
    from .dbconn import describe
    print(f"TerraPulse API on http://{S.server.host}:{S.server.port}   (docs: /api/docs)   data: {S.data_dir}   database: {describe(S.database)}")
    uvicorn.run(create_app(S), host=S.server.host, port=int(S.server.port), log_level="info")
if __name__ == "__main__": main()
