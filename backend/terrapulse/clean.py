"""python -m terrapulse.clean [options]   Remove caches, temporary files and build output.

Default (always safe; everything is rebuilt automatically):
  Python/pytest/ruff/mypy caches, leftover .tmp-pytest-* folders, frontend build output and Vite/Vitest caches,
  <data_dir>/tmp staging files and the rendered report-PDF cache (<data_dir>/reports/*.pdf).

Opt-in (rebuilt on demand, but slow to rebuild or needed by a user action):
  --exports              per-analysis export ZIPs and staging bundles (users press "Prepare download" again)
  --repair-cache         repaired/projected soil-aquifer pickles in <cache_dir>/soil_aquifer (rebuilt at next start,
                         takes minutes)
  --boundary-build-cache <data_dir>/boundaries/cache: per-layer intermediates used only by
                         scripts/build_boundary_tiles.py (the app serves <data_dir>/boundaries/tiles)
  --run-logs-older-than DAYS   run reports (RUN_*.md) older than DAYS days

Never touched: analysis results, the Zarr/terrain/land-cover store, the database, source GeoPackages, served tiles.
Use --dry-run to list what would be removed.
"""
from __future__ import annotations

import argparse
import shutil
import time
from pathlib import Path

from .settings import ROOT, SettingsError, load


def _size(path: Path) -> int:
    try:
        if path.is_file():
            return path.stat().st_size
        return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    except OSError:
        return 0


def _targets(args, S) -> list[Path]:
    found: list[Path] = []
    for base in (ROOT / "backend", ROOT / "scripts"):
        found += list(base.rglob("__pycache__"))
    for name in (".pytest_cache", ".ruff_cache", ".mypy_cache"):
        found += [p for base in (ROOT, ROOT / "backend") for p in [base / name] if p.exists()]
    found += list(ROOT.glob(".tmp-pytest-*")) + list((ROOT / "backend").glob(".tmp-pytest-*"))
    for base in (ROOT, ROOT / "frontend"):
        found += [p for p in (base / "node_modules" / ".vite", base / "node_modules" / ".vitest-cache") if p.exists()]
    found += [p for p in [ROOT / "frontend" / "dist"] if p.exists()]
    if S is not None:
        if S.tmp_dir.is_dir():
            found += list(S.tmp_dir.iterdir())
        found += list((S.data_dir / "reports").glob("*.pdf"))
        if args.exports and S.analyses_dir.is_dir():
            found += list(S.analyses_dir.glob("*/terrapulse_*.zip")) + list(S.analyses_dir.glob("*/bundle"))
            found += list(S.analyses_dir.glob("*/*.partial"))
        if args.repair_cache:
            found += [p for p in [S.cache_dir / "soil_aquifer"] if p.exists()]
        if args.boundary_build_cache:
            found += [p for p in [S.data_dir / "boundaries" / "cache"] if p.exists()]
        if args.run_logs_older_than is not None and S.run_logs_dir.is_dir():
            cutoff = time.time() - args.run_logs_older_than * 86400
            found += [p for p in S.run_logs_dir.rglob("RUN_*.md") if p.stat().st_mtime < cutoff]
    return found


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="list what would be removed, remove nothing")
    ap.add_argument("--exports", action="store_true")
    ap.add_argument("--repair-cache", action="store_true")
    ap.add_argument("--boundary-build-cache", action="store_true")
    ap.add_argument("--run-logs-older-than", type=float, metavar="DAYS")
    args = ap.parse_args(argv)
    try:
        S = load()
    except SettingsError as exc:  # still clean the code caches when settings are incomplete
        print(f"Settings unavailable ({exc}); skipping data folders.")
        S = None
    total, failed = 0, 0
    for path in _targets(args, S):
        size = _size(path)
        if args.dry_run:
            print(f"would remove {size / 1e6:9.1f} MB  {path}")
            total += size
            continue
        try:
            shutil.rmtree(path) if path.is_dir() else path.unlink()
            total += size
        except OSError as exc:
            failed += 1
            print(f"could not remove {path}: {exc}")
    print(f"{'Would free' if args.dry_run else 'Freed'} {total / 1e6:.1f} MB" + (f"; {failed} item(s) failed" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
