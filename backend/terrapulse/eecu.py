"""Google Earth Engine EECU attribution and Cloud Monitoring collection."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
import uuid
from typing import Any


EECU_METRIC = "earthengine.googleapis.com/project/cpu/usage_time"
EECU_RESOURCE = "earthengine.googleapis.com/Project"


def generate_workload_tag(now: dt.datetime | None = None) -> str:
    timestamp = (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y%m%d")
    suffix = uuid.uuid4().hex[:12]
    tag = f"terrapulse-{timestamp}-{suffix}"
    if not re.fullmatch(r"[a-z0-9][-_a-z0-9]{0,61}[a-z0-9]", tag):
        raise ValueError("Generated EECU workload tag is invalid")
    return tag


def calculate_eecu_hours(seconds: float | None) -> float | None:
    if not isinstance(seconds, (int, float)):
        return None
    return float(seconds) / 3600.0


def initialize_eecu_tracking(S, workload_tag: str) -> str:
    """Initialize Earth Engine and assign the run tag before computation."""
    from .gee import initialize_earth_engine

    if not workload_tag:
        raise ValueError("A workload tag is required")
    project = getattr(S.data_source, "gee_project_id", "") or os.getenv("GEE_PROJECT_ID")
    if not project:
        raise RuntimeError("No Google Cloud project ID is configured")
    ee = initialize_earth_engine(S)
    ee.data.setDefaultWorkloadTag(workload_tag)
    return project


def get_monitoring_credentials():
    """Use ADC first, then the existing TerraPulse service-account key."""
    monitoring_scope = "https://www.googleapis.com/auth/monitoring.read"
    try:
        import google.auth
        from google.auth.transport.requests import Request

        credentials, authenticated_project = google.auth.default(
            scopes=[monitoring_scope]
        )
        credentials.refresh(Request())
        return credentials, authenticated_project
    except Exception as adc_error:
        key_file = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
        if key_file:
            try:
                from google.oauth2 import service_account

                credentials = service_account.Credentials.from_service_account_file(
                    key_file,
                    scopes=[monitoring_scope],
                )
                with open(key_file, encoding="utf8") as stream:
                    project_id = json.load(stream).get("project_id")
                credentials.refresh(Request())
                return credentials, project_id
            except Exception as service_error:
                raise RuntimeError(
                    "Google Monitoring authentication failed. "
                    "ADC: "
                    f"{adc_error}. Service-account credentials: {service_error}"
                ) from service_error
        raise RuntimeError(
            "Cloud Monitoring authentication unavailable. "
            "Configure Application Default Credentials with "
            "`gcloud auth application-default login`, or set "
            "GOOGLE_APPLICATION_CREDENTIALS to a service-account JSON key."
        ) from adc_error


def _monitoring_client():
    try:
        from google.cloud import monitoring_v3
    except ImportError as exc:
        raise RuntimeError(
            "google-cloud-monitoring is not installed; install the backend requirements"
        ) from exc
    return monitoring_v3


def _point_seconds(point: Any) -> float | None:
    value = getattr(point, "value", None)
    if value is None:
        return None
    for attr in ("double_value", "int64_value"):
        if hasattr(value, attr):
            candidate = getattr(value, attr)
            if isinstance(candidate, (int, float)):
                return float(candidate)
    return None


def query_eecu_usage(
    project_id: str,
    workload_tag: str,
    start: dt.datetime,
    end: dt.datetime,
) -> dict[str, Any]:
    """Sum raw completed EECU intervals for one tagged run."""
    monitoring = _monitoring_client()
    credentials, _ = get_monitoring_credentials()
    client = monitoring.MetricServiceClient(credentials=credentials)
    name = f"projects/{project_id}"
    interval = monitoring.TimeInterval(
        start_time=start if start.tzinfo else start.replace(tzinfo=dt.timezone.utc),
        end_time=end if end.tzinfo else end.replace(tzinfo=dt.timezone.utc),
    )
    metric_filter = (
        f'metric.type = "{EECU_METRIC}" '
        f'AND metric.labels.workload_tag = "{workload_tag}" '
        f'AND resource.type = "{EECU_RESOURCE}" '
        f'AND resource.labels.resource_container = "{project_id}"'
    )
    seconds = 0.0
    series_count = 0
    point_count = 0
    numeric_point_count = 0
    page_token = None
    while True:
        request = monitoring.ListTimeSeriesRequest(
            name=name,
            filter=metric_filter,
            interval=interval,
            view=monitoring.ListTimeSeriesRequest.TimeSeriesView.FULL,
            page_size=100000,
        )
        if page_token:
            request.page_token = page_token
        pager = client.list_time_series(request=request)
        for series in pager:
            series_count += 1
            for point in series.points:
                point_count += 1
                value = _point_seconds(point)
                if value is not None:
                    seconds += value
                    numeric_point_count += 1
        next_page_token = getattr(pager, "next_page_token", "")
        if not next_page_token:
            break
        page_token = next_page_token
    return {
        "seconds": seconds,
        "series_count": series_count,
        "point_count": point_count,
        "numeric_point_count": numeric_point_count,
    }


def wait_for_eecu_metrics(
    project_id: str,
    workload_tag: str,
    start: dt.datetime,
    end: dt.datetime,
    *,
    max_retries: int | None = None,
    retry_delay_seconds: float | None = None,
    gee_executed: bool = True,
) -> dict[str, Any]:
    """Query Cloud Monitoring, retrying delayed usage publication."""
    if max_retries is None:
        max_retries = int(os.getenv("TERRAPULSE_EECU_MONITOR_MAX_RETRIES", "6"))
    if retry_delay_seconds is None:
        retry_delay_seconds = float(
            os.getenv("TERRAPULSE_EECU_MONITOR_RETRY_DELAY_SECONDS", "10")
        )
    max_retries = max(0, max_retries)
    retry_delay_seconds = max(0.0, retry_delay_seconds)
    last_query = None
    for retry in range(max_retries + 1):
        last_query = dt.datetime.now(dt.timezone.utc)
        try:
            result = query_eecu_usage(project_id, workload_tag, start, end)
            result["retried"] = retry
            result["last_query_at"] = last_query.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            if result["point_count"] > 0:
                numeric_count = result.get("numeric_point_count", result["point_count"])
                result["status"] = (
                    "VERIFIED"
                    if numeric_count == result["point_count"]
                    else "PARTIAL"
                )
                result["hours"] = calculate_eecu_hours(result["seconds"])
                if result["status"] == "PARTIAL":
                    result["note"] = (
                        "Cloud Monitoring returned usable completed usage points, "
                        "but some matching points did not contain numeric values."
                    )
                return result
            if not gee_executed:
                result["status"] = "VERIFIED"
                result["seconds"] = 0.0
                result["hours"] = 0.0
                result["note"] = "No Earth Engine computation was executed."
                return result
            if retry < max_retries:
                time.sleep(retry_delay_seconds)
        except Exception as exc:
            text = str(exc).lower()
            try:
                from google.api_core.exceptions import (
                    PermissionDenied,
                    Unauthenticated,
                )

                permission_error = isinstance(exc, (PermissionDenied,))
                authentication_error = isinstance(exc, (Unauthenticated,))
            except ImportError:
                permission_error = False
                authentication_error = False
            unavailable = (
                permission_error
                or authentication_error
                or "credentials" in text
                or "permission denied" in text
                or "403" in text
                or "401" in text
                or "not installed" in text
            )
            if permission_error:
                diagnostic = (
                    "Cloud Monitoring authentication succeeded, but the account "
                    "lacks monitoring.timeSeries.list permission."
                )
            elif authentication_error or "credentials" in text:
                diagnostic = (
                    "Cloud Monitoring authentication unavailable. "
                    "Configure ADC with `gcloud auth application-default login`."
                )
            else:
                diagnostic = f"Cloud Monitoring query failed: {exc}"
            return {
                "seconds": None,
                "hours": None,
                "status": "UNAVAILABLE" if unavailable else "ERROR",
                "note": diagnostic,
                "retried": retry,
                "last_query_at": last_query.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "series_count": 0,
                "point_count": 0,
            }
    return {
        "seconds": None,
        "hours": None,
        "status": "PENDING",
        "note": "Completed EECU metrics are not available yet; Cloud Monitoring delivery is delayed.",
        "retried": max_retries,
        "last_query_at": last_query.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "series_count": 0,
        "point_count": 0,
    }
