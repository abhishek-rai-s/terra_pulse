"""Incremental, per-run Markdown performance reports."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from zoneinfo import ZoneInfo

_IST = ZoneInfo("Asia/Kolkata")
_DATA_RE = re.compile(r"<!-- TERRAPULSE_RUN_DATA:(\{.*\}) -->", re.DOTALL)
_PROCESS_LOCK = threading.RLock()
_TIMING_SINK = ContextVar("run_timing_sink", default=None)


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(value: dt.datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds")


def _local(value: str | None) -> str:
    if not value:
        return "Unavailable"
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        formatted = parsed.astimezone(_IST).strftime("%d %B %Y, %H:%M:%S.%f")
        return f"{formatted[:-3]} IST"
    except ValueError:
        return "Unavailable"


def _duration(value: float | None) -> str:
    return f"{value:.3f}" if isinstance(value, (int, float)) else "Unavailable"


def _eecu_seconds(value: float | None) -> str:
    return f"{value:.4f}" if isinstance(value, (int, float)) else "Unavailable"


def _eecu_hours(value: float | None) -> str:
    return f"{value:.8f}" if isinstance(value, (int, float)) else "Unavailable"


def _iso_from_storage(value: str | None) -> str:
    return value or "Unavailable"


def _time_with_minutes(value: float | None) -> str:
    if not isinstance(value, (int, float)):
        return "Unavailable"
    return f"{value:.3f} seconds ({value / 60:.3f} minutes)"


def _lulc_requests(data: dict, process: str) -> int:
    return sum(1 for stage in data["stages"]
               if stage["module"] == "area_profile" and stage["process"] == process)


def _gee_executed(data: dict) -> bool:
    cache = data["cache"]
    return bool(cache["gee_monthly_operations"] or cache["gee_discovery_operations"]
                or data.get("gee_profiles") or _lulc_requests(data, "LULC annual discovery")
                or _lulc_requests(data, "LULC raster URL creation"))


@contextmanager
def collect_timings(sink):
    token = _TIMING_SINK.set(sink)
    try:
        yield
    finally:
        _TIMING_SINK.reset(token)


@contextmanager
def timed_operation(process: str, process_type: str):
    sink = _TIMING_SINK.get()
    if sink is None:
        yield
        return
    started_at = _iso(_utcnow())
    start = time.perf_counter()
    status = "Completed"
    try:
        yield
    except BaseException:
        status = "Failed"
        raise
    finally:
        sink({
            "process": process, "type": process_type, "started_at": started_at,
            "ended_at": _iso(_utcnow()), "duration_seconds": time.perf_counter() - start,
            "status": status,
        })


def _profile_seconds(profile: str) -> float | None:
    lines = profile.splitlines()
    if not lines or "EECU" not in lines[0] or "Description" not in lines[0]:
        return None
    values = []
    for line in lines[1:]:
        columns = line.split()
        if not columns:
            continue
        if len(columns) < 4:
            return None
        if columns[0] == "-":
            continue
        try:
            value = float(columns[0])
        except ValueError:
            return None
        if not 0 <= value < float("inf"):
            return None
        values.append(value)
    return sum(values) if values else None


class RunLogger:
    def __init__(self, project_root: Path, directory: Path | None = None):
        """Run reports go to `directory` (settings.run_logs_dir) or, by default, <project_root>/run_logs."""
        self.root = Path(directory) if directory else Path(project_root) / "run_logs"
        self._monotonic_starts: dict[tuple[str, str], float] = {}

    @contextmanager
    def _locked(self):
        self.root.mkdir(parents=True, exist_ok=True)
        lock_path = self.root / ".writer.lock"
        with _PROCESS_LOCK, lock_path.open("a+b") as lock_file:
            if os.name == "nt":
                import msvcrt

                lock_file.seek(0)
                if lock_file.read(1) == b"":
                    lock_file.seek(0)
                    lock_file.write(b"0")
                    lock_file.flush()
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _path(self, run_id: str) -> Path:
        match = re.fullmatch(r"RUN_(\d{8})_\d{3,}", run_id)
        if not match:
            raise ValueError("Invalid run ID")
        date = match.group(1)
        return self.root / date[:4] / date[4:6] / f"{run_id}.md"

    def exists(self, run_id: str) -> bool:
        return self._path(run_id).is_file()

    def _read(self, path: Path) -> dict:
        match = _DATA_RE.search(path.read_text(encoding="utf-8"))
        if not match:
            raise ValueError(f"Run report data is missing from {path}")
        return json.loads(match.group(1))

    def _write(self, path: Path, data: dict) -> None:
        content = self._render(data)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp_name, path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)

    def create(
        self,
        geometry: dict,
        start_year: int,
        end_year: int,
        configuration: dict,
        client_started_at: dt.datetime | None = None,
        aoi_area_km2: float | None = None,
        workload_tag: str | None = None,
        gee_project_id: str | None = None,
    ) -> str:
        received = _utcnow()
        started = _iso(client_started_at) if client_started_at else _iso(received)
        if workload_tag is None:
            from .eecu import generate_workload_tag
            workload_tag = generate_workload_tag(received)
        with self._locked():
            local_date = received.astimezone(_IST).strftime("%Y%m%d")
            directory = self.root / local_date[:4] / local_date[4:6]
            directory.mkdir(parents=True, exist_ok=True)
            existing = [
                int(match.group(1))
                for path in directory.glob(f"RUN_{local_date}_*.md")
                if (match := re.fullmatch(rf"RUN_{local_date}_(\d+)\.md", path.name))
            ]
            sequence = max(existing, default=0) + 1
            while True:
                run_id = f"RUN_{local_date}_{sequence:03d}"
                path = self._path(run_id)
                data = {
                    "run_id": run_id,
                    "status": "Queued",
                    "initiated_at": started,
                    "request_received_at": _iso(received),
                    "processing_started_at": None,
                    "processing_completed_at": None,
                    "response_received_at": None,
                    "results_displayed_at": None,
                    "total_user_seconds": None,
                    "backend_seconds": None,
                    "frontend_render_seconds": None,
                    "aoi": {
                        "geometry_sha256": hashlib.sha256(
                            json.dumps(geometry, sort_keys=True, separators=(",", ":")).encode("utf-8")
                        ).hexdigest(),
                        "area_km2": aoi_area_km2,
                        "type": geometry.get("type", "Unavailable"),
                    },
                    "period": f"{start_year}–{end_year}",
                    "configuration": configuration,
                    "stages": [],
                    "cache": {
                        "classification": "Unavailable",
                        "requested_cell_month_pixels": None,
                        "cached_pixels": None,
                        "fresh_pixels": None,
                        "requested_cell_month_operations": None,
                        "cached_operations": None,
                        "fresh_operations": None,
                        "cache_percentage": None,
                        "gee_monthly_operations": 0,
                        "gee_discovery_operations": 0,
                        "modules": {},
                    },
                    "eecu": {
                        "seconds": None,
                        "hours": None,
                        "status": "Pending",
                        "note": "Awaiting processing results.",
                        "source": "Google Cloud Monitoring",
                        "workload_tag": workload_tag,
                        "gee_project_id": gee_project_id or os.getenv("GEE_PROJECT_ID") or "Unavailable",
                        "processing_start_timestamp": None,
                        "processing_end_timestamp": None,
                        "last_monitoring_query_timestamp": None,
                        "monitoring_retries": 0,
                    },
                    "gee_profiles": [],
                    "errors": [],
                }
                try:
                    fd, temp_name = tempfile.mkstemp(
                        prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent
                    )
                    try:
                        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
                            output.write(self._render(data))
                            output.flush()
                            os.fsync(output.fileno())
                        os.link(temp_name, path)
                    finally:
                        if os.path.exists(temp_name):
                            os.unlink(temp_name)
                    return run_id
                except FileExistsError:
                    sequence += 1

    def _mutate(self, run_id: str, action) -> None:
        path = self._path(run_id)
        with self._locked():
            data = self._read(path)
            action(data)
            self._write(path, data)

    def start_stage(
        self,
        run_id: str,
        process: str,
        process_type: str,
        module: str | None = None,
        dataset: str | None = None,
        parent_id: str | None = None,
    ) -> str:
        stage_id = uuid.uuid4().hex
        started_at = _iso(_utcnow())

        def append(data):
            data["stages"].append({
                "id": stage_id,
                "process": process,
                "type": process_type,
                "module": module,
                "dataset": dataset,
                "parent_id": parent_id,
                "started_at": started_at,
                "ended_at": None,
                "duration_seconds": None,
                "status": "Running",
                "error": None,
            })

        self._mutate(run_id, append)
        self._monotonic_starts[(run_id, stage_id)] = time.perf_counter()
        return stage_id

    def finish_stage(self, run_id: str, stage_id: str, status: str = "Completed", error: str | None = None) -> None:
        ended_at = _iso(_utcnow())
        elapsed_start = self._monotonic_starts.pop((run_id, stage_id), None)
        elapsed = time.perf_counter() - elapsed_start if elapsed_start is not None else None

        def finish(data):
            stage = next((item for item in data["stages"] if item["id"] == stage_id), None)
            if stage is None or stage["ended_at"] is not None:
                return
            stage.update(ended_at=ended_at, duration_seconds=elapsed, status=status, error=error)

        self._mutate(run_id, finish)

    def start_processing(self, run_id: str) -> str:
        self.close_open_stages(run_id, "Interrupted", "Worker restarted before this stage completed.")
        stage_id = self.start_stage(run_id, "Backend processing", "API")
        def start(data):
            started_at = data["processing_started_at"] or data["stages"][-1]["started_at"]
            data.update(processing_started_at=started_at, status="Running")
            data["eecu"]["processing_start_timestamp"] = started_at
        self._mutate(run_id, start)
        return stage_id

    def get_eecu_metadata(self, run_id: str) -> dict:
        data = self._read(self._path(run_id))
        return {
            "workload_tag": data["eecu"]["workload_tag"],
            "gee_project_id": data["eecu"]["gee_project_id"],
            "processing_started_at": data["processing_started_at"],
        }

    def record_eecu_measurement(self, run_id: str, measurement: dict) -> None:
        def update(data):
            eecu = data["eecu"]
            seconds = measurement.get("seconds")
            eecu.update(
                seconds=seconds,
                hours=(seconds / 3600.0) if isinstance(seconds, (int, float)) else None,
                status=measurement["status"],
                note=measurement["note"],
                last_monitoring_query_timestamp=measurement.get("last_query_at"),
                monitoring_retries=measurement.get("retried", 0),
            )
            if data["processing_completed_at"]:
                eecu["processing_end_timestamp"] = data["processing_completed_at"]
        self._mutate(run_id, update)

    def close_open_stages(
        self,
        run_id: str,
        status: str,
        error: str | None = None,
        exclude_ids: tuple[str, ...] = (),
    ) -> None:
        ended_at = _iso(_utcnow())

        def finish(data):
            for stage in data["stages"]:
                if stage["ended_at"] is not None or stage["id"] in exclude_ids:
                    continue
                elapsed_start = self._monotonic_starts.pop((run_id, stage["id"]), None)
                stage.update(
                    ended_at=ended_at,
                    duration_seconds=max(0.0, time.perf_counter() - elapsed_start)
                    if elapsed_start is not None else None,
                    status=status,
                    error=error,
                )

        self._mutate(run_id, finish)

    def add_error(self, run_id: str, message: str, category: str = "Processing") -> None:
        timestamp = _iso(_utcnow())
        self._mutate(run_id, lambda data: data["errors"].append({
            "timestamp": timestamp,
            "category": category,
            "message": str(message),
        }))

    def record_aoi_location(self, run_id: str, latitude: float, longitude: float, names: dict) -> None:
        def update(data):
            data["aoi"]["latitude"] = latitude
            data["aoi"]["longitude"] = longitude
            data["aoi"]["administrative_names"] = names
        self._mutate(run_id, update)

    def record_timed_stages(self, run_id: str, module: str, dataset: str, timings: list[dict]) -> None:
        def append(data):
            for timing in timings:
                data["stages"].append({
                    "id": uuid.uuid4().hex,
                    "process": timing["process"],
                    "type": timing["type"],
                    "module": module,
                    "dataset": dataset,
                    "parent_id": timing.get("parent_id"),
                    "started_at": timing["started_at"],
                    "ended_at": timing["ended_at"],
                    "duration_seconds": timing["duration_seconds"],
                    "status": timing["status"],
                    "error": None,
                })
            if module == "area_profile" and _gee_executed(data):
                data["eecu"].update(seconds=None, hours=None, status="Unavailable",
                                    note="Earth Engine requests were made; Cloud Monitoring has not yet been queried.")
        self._mutate(run_id, append)

    def record_groundwater_refresh(self, run_id: str, timing: dict, result: dict | None = None,
                                   error: str | None = None, cancelled: bool = False) -> None:
        def append(data):
            failed_requests = result["failed_requests"] if result is not None else 0
            message = error or (f"{failed_requests} WRIS request group(s) failed." if failed_requests else None)
            status = "Cancelled" if cancelled else "Failed" if error else "Completed with errors" if failed_requests else "Completed"
            data["stages"].append({
                "id": uuid.uuid4().hex, "process": "Groundwater refresh", "type": timing["type"],
                "module": "groundwater", "dataset": "India-WRIS / GEM-15", "parent_id": None,
                "started_at": timing["started_at"], "ended_at": timing["ended_at"],
                "duration_seconds": timing["duration_seconds"], "status": status, "error": message,
            })
            data["groundwater"] = {
                "status": status, "districts": result["districts"] if result is not None else None,
                "observations_updated": result["observations_updated"] if result is not None else None,
                "failed_requests": failed_requests if result is not None else None,
                "elevation_sampling": result["elevation_sampling"] if result is not None else None,
            }
            if message:
                data["errors"].append({"timestamp": timing["ended_at"], "category": "Groundwater", "message": message})
        self._mutate(run_id, append)

    def record_gee_profiles(self, run_id: str, module: str, dataset: str, profiles: list[dict]) -> None:
        def append(data):
            records = data.setdefault("gee_profiles", [])
            for profile in profiles:
                text = profile["profile"]
                error = profile["error"]
                seconds = _profile_seconds(text) if not error else None
                if seconds is None and not error:
                    error = "Profiler returned no usable EECU rows."
                records.append({
                    "module": module, "dataset": dataset, "operation": profile["operation"],
                    "profile": text, "error": error, "seconds": seconds,
                })
            data["eecu"].update(
                seconds=None, hours=None, status="Unavailable",
                note="Profiler values are partial; the separate raster download is not captured.",
            )
        self._mutate(run_id, append)

    def update_cache(
        self,
        run_id: str,
        module: str,
        requested_pixels: int,
        cached_before_pixels: int,
        cached_after_pixels: int,
        gee_monthly_operations: int = 0,
        gee_discovery_operations: int = 0,
        requested_operations: int | None = None,
        cached_operations: int | None = None,
        fresh_operations: int | None = None,
    ) -> None:
        def update(data):
            cache = data["cache"]
            fresh_pixels = max(0, cached_after_pixels - cached_before_pixels)
            cache["modules"][module] = {
                "requested_pixels": requested_pixels,
                "cached_pixels": cached_before_pixels,
                "fresh_pixels": fresh_pixels,
                "requested_operations": requested_operations,
                "cached_operations": cached_operations,
                "fresh_operations": fresh_operations,
            }
            cache["requested_cell_month_pixels"] = sum(
                item["requested_pixels"] for item in cache["modules"].values()
            )
            cache["cached_pixels"] = sum(item["cached_pixels"] for item in cache["modules"].values())
            cache["fresh_pixels"] = sum(item["fresh_pixels"] for item in cache["modules"].values())
            operations = [
                item for item in cache["modules"].values()
                if item["requested_operations"] is not None
            ]
            cache["requested_cell_month_operations"] = sum(
                item["requested_operations"] for item in operations
            ) if operations else None
            cache["cached_operations"] = sum(
                item["cached_operations"] for item in operations
            ) if operations else None
            cache["fresh_operations"] = sum(
                item["fresh_operations"] for item in operations
            ) if operations else None
            requested = cache["requested_cell_month_pixels"]
            cached = cache["cached_pixels"]
            cache["cache_percentage"] = round(cached / requested * 100, 2) if requested else None
            cache["classification"] = (
                "Fully Cached" if requested and cached >= requested else
                "Fresh Processing" if cached == 0 else
                "Partially Cached" if requested else
                "Unavailable"
            )
            cache["gee_monthly_operations"] += gee_monthly_operations
            cache["gee_discovery_operations"] += gee_discovery_operations
            if gee_monthly_operations or gee_discovery_operations:
                data["eecu"].update(
                    seconds=None,
                    hours=None,
                    status="Unavailable",
                    note="Profiler values are partial; the separate raster download is not captured.",
                )
            elif not _gee_executed(data):
                data["eecu"].update(seconds=0, hours=0, status="VERIFIED", note="No Earth Engine computation was executed.")

        self._mutate(run_id, update)

    def record_response_received(self, run_id: str, timestamp: dt.datetime | None = None) -> None:
        value = _iso(timestamp or _utcnow())
        self._mutate(run_id, lambda data: data.update(response_received_at=value))

    def record_displayed(
        self,
        run_id: str,
        displayed_at: dt.datetime,
        total_user_seconds: float,
        response_received_at: dt.datetime | None = None,
        frontend_render_seconds: float | None = None,
    ) -> None:
        displayed = _iso(displayed_at)
        response = _iso(response_received_at) if response_received_at else None

        def update(data):
            data["results_displayed_at"] = displayed
            if response:
                data["response_received_at"] = response
            data["total_user_seconds"] = max(0.0, float(total_user_seconds))
            data["frontend_render_seconds"] = (
                max(0.0, float(frontend_render_seconds))
                if frontend_render_seconds is not None else None
            )
            if not any(stage["process"] == "Frontend rendering" for stage in data["stages"]):
                data["stages"].append({
                    "id": uuid.uuid4().hex,
                    "process": "Frontend rendering",
                    "type": "Frontend",
                    "module": None,
                    "dataset": None,
                    "parent_id": None,
                    "started_at": data["response_received_at"],
                    "ended_at": displayed,
                    "duration_seconds": data["frontend_render_seconds"],
                    "status": "Completed",
                    "error": None,
                })

        self._mutate(run_id, update)


    def finish_run(self, run_id: str, status: str, error: str | None = None) -> None:
        finished_at = _iso(_utcnow())
        path = self._path(run_id)
        collect_monitoring = False
        with self._locked():
            data = self._read(path)
            if data["processing_completed_at"]:
                return
            data["processing_completed_at"] = finished_at
            data["eecu"]["processing_end_timestamp"] = finished_at
            data["status"] = status
            if error:
                data["errors"].append({
                    "timestamp": finished_at,
                    "category": "Processing",
                    "message": str(error),
                })
            backend_stages = [
                stage["duration_seconds"] for stage in data["stages"]
                if stage["process"] == "Backend processing" and stage["duration_seconds"] is not None
            ]
            if backend_stages:
                data["backend_seconds"] = sum(backend_stages)
            if not _gee_executed(data):
                data["eecu"].update(
                    seconds=0,
                    hours=0,
                    status="VERIFIED",
                    note="No Earth Engine computation was executed.",
                )
            for stage in data["stages"]:
                if stage["ended_at"] is None:
                    stage["ended_at"] = finished_at
                    stage["status"] = status
                    stage["error"] = error
                    elapsed_start = self._monotonic_starts.pop((run_id, stage["id"]), None)
                    stage["duration_seconds"] = (
                        max(0.0, time.perf_counter() - elapsed_start) if elapsed_start is not None else None
                    )
            self._write(path, data)
            collect_monitoring = _gee_executed(data)
        if collect_monitoring:
            try:
                metadata = self.get_eecu_metadata(run_id)
                project_id = metadata["gee_project_id"]
                workload_tag = metadata["workload_tag"]
                started_at = dt.datetime.fromisoformat(
                    metadata["processing_started_at"].replace("Z", "+00:00")
                )
                ended_at = dt.datetime.fromisoformat(finished_at.replace("Z", "+00:00"))
                if project_id == "Unavailable" or not workload_tag:
                    self.record_eecu_measurement(run_id, {
                        "seconds": None,
                        "status": "UNAVAILABLE",
                        "note": "Google Cloud project ID or workload tag is unavailable.",
                        "retried": 0,
                        "last_query_at": _iso(_utcnow()),
                    })
                else:
                    from .eecu import wait_for_eecu_metrics
                    measurement = wait_for_eecu_metrics(
                        project_id,
                        workload_tag,
                        started_at,
                        ended_at,
                        gee_executed=True,
                    )
                    measurement.setdefault("seconds", None)
                    measurement.setdefault("note", "Cloud Monitoring completed usage measurement.")
                    if measurement["status"] == "VERIFIED":
                        seconds = float(measurement["seconds"])
                        measurement["seconds"] = seconds
                        measurement["note"] = (
                            "Completed successful-request EECU usage from Google Cloud Monitoring."
                            " Failed requests are not reported by this metric."
                        )
                    self.record_eecu_measurement(run_id, measurement)
            except Exception as exc:
                self.record_eecu_measurement(run_id, {
                    "seconds": None,
                    "status": "ERROR",
                    "note": f"Could not collect Cloud Monitoring EECU usage: {exc}",
                    "retried": 0,
                    "last_query_at": _iso(_utcnow()),
                })

    @staticmethod
    def _table(rows: list[tuple[str, str]]) -> str:
        return "| Parameter | Value |\n|---|---|\n" + "\n".join(
            f"| {key} | {value} |" for key, value in rows
        )

    def _render(self, data: dict) -> str:
        area = data["aoi"]["area_km2"]
        area_value = f"{area:.3f} km²" if isinstance(area, (int, float)) else "Unavailable"
        cache = data["cache"]
        cache_percent = (
            f"{cache['cache_percentage']:.2f}%" if isinstance(cache["cache_percentage"], (int, float)) else "Unavailable"
        )
        eecu = data["eecu"]
        aoi = data["aoi"]
        latitude, longitude = aoi.get("latitude"), aoi.get("longitude")
        coordinates = (
            f"{latitude:.6f}, {longitude:.6f}" if isinstance(latitude, (int, float))
            and isinstance(longitude, (int, float)) else "Unavailable"
        )
        admin_names = aoi.get("administrative_names", {})
        location = " / ".join(
            "[" + ", ".join(str(name).replace("|", "\\|").replace("\n", " ") for name in admin_names.get(level, [])) + "]"
            if admin_names.get(level) else "[Unavailable]"
            for level in ("village", "subdistrict", "district", "state", "country")
        )
        eecu_seconds = _eecu_seconds(eecu["seconds"])
        eecu_hours = _eecu_hours(eecu["hours"])
        profiles = data.get("gee_profiles", [])
        measured_profiles = [item for item in profiles if item["seconds"] is not None]
        profiled_seconds = sum(item["seconds"] for item in measured_profiles) if measured_profiles else None
        stage_rows = [
            "| # | Process | Scope | Type | Module / dataset | Start (IST) | End (IST) | Duration (sec) | Status |",
            "|---:|---|---|---|---|---|---|---:|---|",
        ]
        stage_ids = {stage["id"] for stage in data["stages"]}
        children = {}
        for stage in data["stages"]:
            parent = stage["parent_id"] if stage["parent_id"] in stage_ids else None
            children.setdefault(parent, []).append(stage)
        ordered = []
        def append_children(parent, prefix):
            for index, stage in enumerate(sorted(children.get(parent, []), key=lambda item: item["started_at"] or ""), 1):
                number = f"{prefix}.{index}" if prefix else str(index)
                ordered.append((stage, number))
                append_children(stage["id"], number)
        append_children(None, "")
        for stage, number in ordered:
            module = " / ".join(part for part in (stage["module"], stage["dataset"]) if part) or "—"
            scope = "Total (inclusive)" if children.get(stage["id"]) else "Detail" if "." in number else "Independent"
            stage_rows.append(
                f"| {number} | {stage['process']} | {scope} | {stage['type']} | {module} | "
                f"{_local(stage['started_at'])} | {_local(stage['ended_at'])} | "
                f"{_duration(stage['duration_seconds'])} | {stage['status']} |"
            )
        if not data["stages"]:
            stage_rows.append("| — | No processing stages recorded | — | — | — | — | — | — | — |")
        errors = "\n".join(
            f"- **{_local(item['timestamp'])} ({item['category']}):** {item['message']}"
            for item in data["errors"]
        ) or "No errors recorded."
        overview = self._table([
            ("Run ID", data["run_id"]),
            ("Run Date", _local(data["initiated_at"]).split(",")[0]),
            ("Start Time", _local(data["initiated_at"])),
            ("Completion Time", _local(data["processing_completed_at"])),
            ("Run Status", data["status"]),
            ("AOI centroid (latitude, longitude)", coordinates),
            ("Location (village / sub-district / district / state / country)", location),
            ("AOI Area", area_value),
            ("AOI Type", data["aoi"]["type"]),
            ("AOI Geometry SHA-256", data["aoi"]["geometry_sha256"]),
            ("Time Period", data["period"]),
            ("Processing Type", cache["classification"]),
            ("Cache Utilisation", cache_percent),
            ("Request received", _local(data["request_received_at"])),
            ("Processing started", _local(data["processing_started_at"])),
            ("Processing completed", _local(data["processing_completed_at"])),
            ("Response received", _local(data["response_received_at"])),
            ("Results displayed", _local(data["results_displayed_at"])),
        ])
        performance = self._table([
            ("Total time (Click to Display)", _time_with_minutes(data["total_user_seconds"])),
            ("Total backend processing time", _time_with_minutes(data["backend_seconds"])),
            ("Total frontend rendering time", _time_with_minutes(data["frontend_render_seconds"])),
            ("Supplementary profiled GEE EECU-seconds (not authoritative)", _duration(profiled_seconds)),
            ("Verified GEE EECU-seconds (Cloud Monitoring total)", f"{eecu_seconds} ({eecu['status']})"),
            ("Verified GEE EECU-hours (Cloud Monitoring total)", eecu_hours),
            ("GEE monthly retrieval operations", str(cache["gee_monthly_operations"])),
            ("GEE scene-discovery operations", str(cache["gee_discovery_operations"])),
            ("LULC annual discovery requests", str(_lulc_requests(data, "LULC annual discovery"))),
            ("LULC raster URL requests", str(_lulc_requests(data, "LULC raster URL creation"))),
            ("Number of cached cell-month operations", str(cache["cached_operations"] if cache["cached_operations"] is not None else "Unavailable")),
            ("Number of fresh cell-month operations", str(cache["fresh_operations"] if cache["fresh_operations"] is not None else "Unavailable")),
        ])
        module_summary = [
            "| Analysis | Status | Attempts | Processing time |",
            "|---|---|---:|---|",
        ]
        for module, process, label in (
            ("area_profile", "Site Profile processing", "Site Profile (LULC)"),
            ("terrain", "Terrain processing", "Terrain"),
            ("runoff", "Runoff processing", "Runoff"),
            ("vegetation", "Vegetation processing", "Vegetation"),
            ("water", "Water processing", "Surface Water"),
            ("groundwater", "Groundwater refresh", "Groundwater"),
        ):
            stages = [stage for stage in data["stages"]
                      if stage["module"] == module and stage["process"] == process]
            durations = [stage["duration_seconds"] for stage in stages]
            elapsed = sum(durations) if durations and all(value is not None for value in durations) else None
            module_summary.append(
                f"| {label} | {stages[-1]['status'] if stages else 'Not recorded'} | "
                f"{len(stages)} | {_time_with_minutes(elapsed)} |"
            )
        breakdown_rows = [
            "| Module | Process | Operations | Wall-clock time |",
            "|---|---|---:|---|",
        ]
        groundwater = data.get("groundwater") or {}
        elevations = groundwater.get("elevation_sampling") or {}
        groundwater_summary = self._table([
            ("Status", groundwater.get("status", "Not recorded")),
            ("Nearby districts", str(groundwater.get("districts") if groundwater.get("districts") is not None else "Unavailable")),
            ("Observations processed", str(groundwater.get("observations_updated") if groundwater.get("observations_updated") is not None else "Unavailable")),
            ("WRIS request groups failed", str(groundwater.get("failed_requests") if groundwater.get("failed_requests") is not None else "Unavailable")),
            ("Station elevations sampled", str(elevations.get("sampled", "Unavailable"))),
            ("Station elevations unavailable", str(elevations.get("missing", "Unavailable"))),
        ])
        breakdown_names = {"Raster download", "Cache write", "Climatology query"}
        groups = sorted({
            (stage["module"], stage["process"])
            for stage in data["stages"]
            if stage["module"] and stage["process"] in breakdown_names and stage["duration_seconds"] is not None
        })
        for module, process in groups:
            items = [
                stage for stage in data["stages"]
                if stage["module"] == module and stage["process"] == process and stage["duration_seconds"] is not None
            ]
            breakdown_rows.append(
                f"| {module} | {process} | {len(items)} | "
                f"{_time_with_minutes(sum(stage['duration_seconds'] for stage in items))} |"
            )
        if ("climatology", "Climatology query") not in groups:
            breakdown_rows.append("| climatology | Climatology query | 0 | Not recorded |")
        cache_table = self._table([
            ("Processing Classification", cache["classification"]),
            ("Requested cell-month pixels", str(cache["requested_cell_month_pixels"] if cache["requested_cell_month_pixels"] is not None else "Unavailable")),
            ("Retrieved from Cache (pixels)", str(cache["cached_pixels"] if cache["cached_pixels"] is not None else "Unavailable")),
            ("Freshly Processed (pixels)", str(cache["fresh_pixels"] if cache["fresh_pixels"] is not None else "Unavailable")),
            ("Cache Percentage", cache_percent),
            ("Cached cell-month operations", str(cache["cached_operations"] if cache["cached_operations"] is not None else "Unavailable")),
            ("Fresh cell-month operations", str(cache["fresh_operations"] if cache["fresh_operations"] is not None else "Unavailable")),
            ("GEE computational consumption", f"{eecu_seconds} EECU-seconds ({eecu['status']})"),
        ])
        module_rows = [
            "| Module | Requested cell-month operations | Cached operations | Fresh operations | Cached pixels | Fresh pixels |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for module, values in cache["modules"].items():
            module_rows.append(
                f"| {module} | {values['requested_operations'] if values['requested_operations'] is not None else 'Unavailable'} | "
                f"{values['cached_operations'] if values['cached_operations'] is not None else 'Unavailable'} | "
                f"{values['fresh_operations'] if values['fresh_operations'] is not None else 'Unavailable'} | "
                f"{values['cached_pixels']} | {values['fresh_pixels']} |"
            )
        profile_summary = [
            "| Module | Dataset | Profiled requests | Sum of displayed EECU-seconds (partial estimate) |",
            "|---|---|---:|---:|",
        ]
        for module, dataset in sorted({(item["module"], item["dataset"]) for item in profiles}):
            items = [item for item in profiles if item["module"] == module and item["dataset"] == dataset]
            measured = [item["seconds"] for item in items if item["seconds"] is not None]
            profile_summary.append(
                f"| {module} | {dataset} | {len(measured)} / {len(items)} | "
                f"{_duration(sum(measured) if measured else None)} |"
            )
        if not profiles:
            profile_summary.append("| — | — | 0 / 0 | Unavailable |")
        profile_details = [
            "| # | Module | Dataset | Request | EECU-seconds (partial estimate) | Status |",
            "|---:|---|---|---|---:|---|",
        ]
        for number, item in enumerate(profiles, 1):
            error = item["error"]
            status = f"Unavailable: {error}" if error else "Captured"
            status = str(status).replace("|", "\\|").replace("\n", " ")
            profile_details.append(
                f"| {number} | {item['module']} | {item['dataset']} | {item['operation']} | "
                f"{_duration(item['seconds'])} | {status} |"
            )
        if not profiles:
            profile_details.append("| — | — | — | No profiles recorded | Unavailable | — |")
        profile_raw = []
        for number, item in enumerate(profiles, 1):
            profile_raw.append(f"### Profile {number}: {item['module']} — {item['operation']}\n\n")
            profile_raw.append("\n".join(f"    {line}" for line in item["profile"].splitlines()) or "No profiler output.")
            profile_raw.append("\n\n")
        config_rows = "\n".join(f"- **{key}:** {value}" for key, value in data["configuration"].items()) or "- Unavailable"
        total = data["total_user_seconds"]
        slowest = max(
            (stage for stage in data["stages"] if stage["duration_seconds"] is not None and not children.get(stage["id"])),
            key=lambda stage: stage["duration_seconds"],
            default=None,
        )
        assessment = (
            f"- Total user-perceived duration: {_duration(total)} seconds."
            if total is not None else "- Total user-perceived duration: unavailable; the frontend did not confirm a render."
        )
        if slowest:
            assessment += f"\n- Slowest measured detail or independent stage: {slowest['process']} ({_duration(slowest['duration_seconds'])} seconds)."
        assessment += f"\n- Cache utilisation: {cache_percent} ({cache['classification']})."
        assessment += f"\n- Run outcome: {data['status']}."
        monitoring_table = self._table([
            ("Run ID", data["run_id"]),
            ("Workload tag", eecu["workload_tag"]),
            ("Google Cloud project ID", eecu["gee_project_id"]),
            ("Processing start timestamp", _iso_from_storage(eecu["processing_start_timestamp"])),
            ("Processing end timestamp", _iso_from_storage(eecu["processing_end_timestamp"])),
            ("EECU-seconds", eecu_seconds),
            ("EECU-hours", eecu_hours),
            ("Measurement source", eecu["source"]),
            ("Measurement status", eecu["status"]),
            ("Last monitoring query timestamp", _iso_from_storage(eecu["last_monitoring_query_timestamp"])),
            ("Number of monitoring retries", str(eecu["monitoring_retries"])),
        ])
        return (
            "# TerraPulse – Run Performance Report\n\n"
            "## 1. Run Overview\n\n"
            f"{overview}\n\n## 2. Overall Performance Summary\n\n"
            f"{performance}\n\n### Analysis processing summary\n\n"
            + "\n".join(module_summary)
            + "\n\nProcessing times are inclusive and sum recorded attempts. "
            "LULC request counts include attempts; cell-month cache totals cover vegetation and water only. "
            "Groundwater runs independently; the run status and backend total describe the worker batch.\n\n"
            f"### Groundwater refresh\n\n{groundwater_summary}\n\n"
            "### Download, cache-write, and climatology timings\n\n"
            + "\n".join(breakdown_rows)
            + "\n\nThese wall-clock timings may overlap other stages and must not be added to inclusive totals. "
            "Climatology is recorded when its request finishes.\n\n"
            f"## 3. Processing Configuration\n\n{config_rows}\n\n"
            "## 4. GEE Computational Consumption Summary\n\n"
            f"{monitoring_table}\n\n"
            "**What these measurements indicate**\n\n"
            "- **Cloud Monitoring is the authoritative total.** The EECU-seconds and EECU-hours above represent completed successful Earth Engine request consumption for this exact workload tag. They are not derived from elapsed wall-clock time.\n"
            "- **The profiler is supplementary.** The detailed profiler estimates indicate EECU consumption visible across the selected individual scene-discovery operations. They do not include all raster-download-related computation and may contain rounded or missing rows.\n"
            "- **The two values are separate and must not be added together.** The profiler estimate is not a breakdown guaranteed to sum to the Cloud Monitoring total.\n\n"
            + "\n".join(profile_summary)
            + "\n\nProfiler figures sum rounded numeric rows; they are partial estimates, not a verified total or billable usage. "
            "Rows marked '-' are excluded. The separate raster download is not captured. "
            "Failed requests may not have performance metrics. See Appendix B for individual profiles.\n\n"
            f"## 5. Cache Performance\n\n"
            f"{cache_table}\n\n" + "\n".join(module_rows) + f"\n\n## 6. Errors and Warnings\n\n{errors}\n\n"
            f"## 7. Final Assessment\n\n{assessment}\n\n"
            "## Appendix A. Detailed Process Timing\n\n"
            "Numbered sub-processes are nested within their parent; inclusive totals already contain their child timings. "
            "Do not add parent and child durations. Sibling and independent stages can overlap. "
            "Climatology is requested separately when its panel loads and is not included in the batch backend total.\n\n"
            + "\n".join(stage_rows)
            + "\n\n## Appendix B. Detailed GEE Profiles\n\n"
            + "\n".join(profile_details)
            + "\n\nThe provider uses interactive downloads; no Earth Engine batch task IDs are available.\n\n"
            + "".join(profile_raw)
            + f"<!-- TERRAPULSE_RUN_DATA:{json.dumps(data, separators=(',', ':'), ensure_ascii=True)} -->\n"
        )
