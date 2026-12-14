"""Durable SQLite-backed worker for analysis and export jobs.

Run separately from the API: ``python -m terrapulse.worker``.
"""
from __future__ import annotations

import argparse
import logging
import os
import time
import uuid

from . import _projenv  # noqa: F401
from .analysis import AnalysisService
from .cli import setup_logging
from .db import DB
from .runtime import analysis_runtime
from .settings import load


def main():
    parser = argparse.ArgumentParser(description="Process TerraPulse's durable SQLite job queue")
    parser.add_argument("--once", action="store_true", help="process at most one queued job and exit")
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    args = parser.parse_args()
    if args.poll_seconds <= 0:
        parser.error("--poll-seconds must be greater than zero")

    settings = load().ensure_dirs()
    setup_logging(settings)
    db = DB(settings.db_path)
    db.recover_abandoned_jobs()
    grid, store, _ = analysis_runtime(settings, db)
    service = AnalysisService(settings, db, grid, store)
    worker_id = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    log = logging.getLogger("terrapulse.worker")
    log.info("worker %s ready; SQLite queue; concurrency=1", worker_id)
    try:
        while True:
            did_work = service.run_one(worker_id)
            if args.once or not did_work:
                if args.once:
                    return
                time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        log.info("worker %s stopping", worker_id)


if __name__ == "__main__":
    main()
