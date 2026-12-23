"""Inspect and cancel queued TerraPulse jobs from a terminal."""
from __future__ import annotations

import argparse

from . import _projenv  # noqa: F401
from .db import DB
from .settings import load


def main(argv=None):
    parser = argparse.ArgumentParser(description="Inspect or cancel TerraPulse background jobs")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="show queued, running and recent job IDs")
    cancel = commands.add_parser("cancel", help="cancel one queued job by ID")
    cancel.add_argument("job_id")
    commands.add_parser("cancel-all", help="cancel queued jobs and request cancellation of running jobs")
    args = parser.parse_args(argv)

    settings = load().ensure_dirs()
    db = DB(settings.database, wake_path=settings.worker_wake_path)
    if args.command == "list":
        jobs = db.list_jobs()
        if not jobs:
            print("No jobs found.")
            return 0
        print(f"{'JOB ID':<18} {'TYPE':<10} {'STAGE':<14} {'STATUS':<12} {'ATTEMPTS':<10} CREATED")
        for job in jobs:
            attempts = f"{job['attempts']}/{job['max_attempts']}"
            status = "cancelling" if job["status"] == "running" and job["cancel_requested"] else job["status"]
            print(f"{job['id']:<18} {job['kind']:<10} {job['stage'] or '-':<14} {status:<12} {attempts:<10} {job['created']}")
        return 0

    if args.command == "cancel":
        outcome = db.cancel_job(args.job_id)
        if outcome == "cancelled":
            print(f"Cancelled queued job {args.job_id}. Cached data was not deleted.")
            return 0
        if outcome == "not_found":
            print(f"No job found with ID {args.job_id}.")
            return 1
        if outcome == "cancel_requested":
            print(f"Cancellation requested for running job {args.job_id}; it will stop at a processing checkpoint.")
            return 0
        print(f"Job {args.job_id} is already {outcome}; nothing changed.")
        return 0

    counts = db.cancel_all_jobs()
    print(f"Cancelled {counts['cancelled']} queued job(s); requested cancellation of {counts['requested']} running job(s). Cached data was not deleted.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
