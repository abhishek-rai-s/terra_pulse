"""Durable worker for analysis and export jobs (queue in SQLite or PostgreSQL).

Run separately from the API: ``python -m terrapulse.worker``.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
import uuid

from . import _projenv  # noqa: F401
from .analysis import AnalysisService
from .cli import setup_logging
from .db import DB
from .runtime import analysis_runtime
from .settings import load


def _wait_for_exit(pid: int) -> None:
    """Block until process `pid` has ended (returns at once if it already has)."""
    if sys.platform == "win32":
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if handle:
            kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)  # INFINITE
        return
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(1)


def stop_with_parent(pid: int) -> None:
    """End this worker when process `pid` (the backend window) ends, even in the middle of a job.

    Closing a console window kills its script without running cleanup, and the worker has no window of its own.
    An interrupted job stays recorded as running and is queued again when the next worker starts."""
    def watch():
        _wait_for_exit(pid)
        logging.getLogger("terrapulse.worker").info("backend window closed; worker stopping")
        os._exit(0)
    threading.Thread(target=watch, name="parent-watch", daemon=True).start()


def _wake_stamp(path):
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def wait_for_work(wake_path, idle_seconds, poll_seconds, sleep=time.sleep, clock=time.monotonic):
    """Sleep until a job is queued (the API touches ``wake_path``) or ``idle_seconds`` pass.

    Watching a local file costs nothing, so the database is only asked every ``idle_seconds`` while the queue is
    empty. That lets a scale-to-zero PostgreSQL host (Neon) suspend instead of answering a query every second.
    The periodic check still finds retries whose delay has passed and jobs queued by other means."""
    stamp, deadline = _wake_stamp(wake_path), clock() + idle_seconds
    while clock() < deadline:
        sleep(min(poll_seconds, max(deadline - clock(), 0)))
        if _wake_stamp(wake_path) != stamp:
            return True
    return False


def main():
    parser = argparse.ArgumentParser(description="Process TerraPulse's durable job queue")
    parser.add_argument("--once", action="store_true", help="process at most one queued job and exit")
    parser.add_argument("--poll-seconds", type=float, default=1.0,
                        help="how often an idle worker looks for the API's wake-up signal (default 1)")
    parser.add_argument("--idle-poll-seconds", type=float, default=None,
                        help="how often an idle worker asks the database for jobs anyway "
                             "(default: 60 with PostgreSQL, --poll-seconds with SQLite)")
    parser.add_argument("--parent-pid", type=int, help="stop when this process ends (set by the start scripts)")
    args = parser.parse_args()
    if args.poll_seconds <= 0:
        parser.error("--poll-seconds must be greater than zero")
    if args.idle_poll_seconds is not None and args.idle_poll_seconds <= 0:
        parser.error("--idle-poll-seconds must be greater than zero")
    if args.parent_pid:
        stop_with_parent(args.parent_pid)

    settings = load().ensure_dirs()
    setup_logging(settings)
    db = DB(settings.database, wake_path=settings.worker_wake_path)
    idle_seconds = args.idle_poll_seconds or (60.0 if db.postgres else args.poll_seconds)
    db.recover_abandoned_jobs()
    grid, store, _ = analysis_runtime(settings, db)
    service = AnalysisService(settings, db, grid, store)
    worker_id = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    log = logging.getLogger("terrapulse.worker")
    log.info("worker %s ready; queue in %s; concurrency=1; idle database check every %gs",
             worker_id, db.describe(), idle_seconds)
    try:
        while True:
            did_work = service.run_one(worker_id)
            if args.once:
                service.run_logger.wait_for_usage()
                return
            if not did_work:
                wait_for_work(settings.worker_wake_path, idle_seconds, args.poll_seconds)
    except KeyboardInterrupt:
        log.info("worker %s stopping", worker_id)


if __name__ == "__main__":
    main()
