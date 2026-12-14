import concurrent.futures
import datetime as dt
import re

from terrapulse.run_logging import RunLogger, collect_timings, timed_operation


def test_run_report_records_monotonic_stages_and_does_not_infer_eecu(tmp_path):
    logger = RunLogger(tmp_path)
    run_id = logger.create(
        {"type": "Polygon", "coordinates": [[
            [77.0, 28.0], [77.1, 28.0], [77.1, 28.1], [77.0, 28.1], [77.0, 28.0],
        ]]},
        2020,
        2021,
        {"Earth Engine collection": "test collection"},
        client_started_at=dt.datetime.now(dt.timezone.utc),
        aoi_area_km2=12.5,
    )
    parent_id = logger.start_processing(run_id)
    stage_id = logger.start_stage(
        run_id, "Cache checking", "Cache", module="vegetation", parent_id=parent_id,
    )
    logger.finish_stage(run_id, stage_id)
    logger.update_cache(
        run_id, "vegetation", 100, 40, 100,
        gee_monthly_operations=1,
        requested_operations=10,
        cached_operations=4,
        fresh_operations=6,
    )
    logger.record_displayed(
        run_id,
        dt.datetime.now(dt.timezone.utc),
        total_user_seconds=4.2,
        response_received_at=dt.datetime.now(dt.timezone.utc),
        frontend_render_seconds=0.3,
    )
    logger.finish_stage(run_id, parent_id)
    logger.finish_run(run_id, "Completed")

    report_path = tmp_path / "run_logs" / run_id[4:8] / run_id[8:10] / f"{run_id}.md"
    report = report_path.read_text(encoding="utf-8")
    assert re.fullmatch(r"RUN_\d{8}_\d{3,}", run_id)
    assert "Total time (Click to Display) | 4.200 seconds (0.070 minutes)" in report
    assert "Cache Percentage | 40.00%" in report
    assert "Number of cached cell-month operations | 4" in report
    assert "Number of fresh cell-month operations | 6" in report
    assert "Verified GEE EECU-seconds (Cloud Monitoring total) | Unavailable" in report
    assert "separate raster download is not captured" in report.lower()
    assert "| climatology | Climatology query | 0 | Not recorded |" in report
    assert "Results displayed |" in report
    assert "Completed" in report
    assert "| Site Profile (LULC) | Not recorded | 0 | Unavailable |" in report


def test_lulc_summary_tracks_requests_and_triggers_cloud_monitoring(tmp_path, monkeypatch):
    seen = []
    def monitoring(_project, _tag, _start, _end, **kwargs):
        seen.append(kwargs)
        return {"seconds": 1.25, "status": "VERIFIED"}
    monkeypatch.setattr("terrapulse.eecu.wait_for_eecu_metrics", monitoring)
    logger = RunLogger(tmp_path)
    run_id = logger.create({"type": "Polygon"}, 2020, 2021, {},
                           workload_tag="test-tag", gee_project_id="test-project")
    parent = logger.start_processing(run_id)
    stage = logger.start_stage(run_id, "Site Profile processing", "GEE / Local",
                               module="area_profile", parent_id=parent)
    timings = []
    with collect_timings(timings.append):
        with timed_operation("LULC annual discovery", "GEE"):
            pass
        with timed_operation("LULC raster URL creation", "GEE"):
            pass
    logger.record_timed_stages(run_id, "area_profile", "reference collection", timings)
    logger.update_cache(run_id, "vegetation", 100, 100, 100)
    logger.finish_stage(run_id, stage)
    logger.finish_stage(run_id, parent)
    logger.finish_run(run_id, "Completed")
    report = logger._path(run_id).read_text(encoding="utf-8")
    assert "| Site Profile (LULC) | Completed | 1 |" in report
    assert "LULC annual discovery requests | 1" in report
    assert "LULC raster URL requests | 1" in report
    assert "Verified GEE EECU-seconds (Cloud Monitoring total) | 1.2500 (VERIFIED)" in report
    assert seen == [{"gee_executed": True}]


def test_profiles_are_partial_and_reported_in_appendices(tmp_path):
    logger = RunLogger(tmp_path)
    run_id = logger.create({"type": "Polygon"}, 2020, 2020, {})
    logger.update_cache(run_id, "vegetation", 100, 100, 100)
    logger.record_gee_profiles(run_id, "water", "Dynamic World", [
        {"operation": "2020-01 scene IDs", "profile": (
            " EECU·s PeakMem Count  Description\n"
            "  0.123     19k     8  (plumbing)\n"
            "  0.005     4k      2  Algorithm test\n"
            "   -        3k      1  Algorithm other\n"
        ), "error": None},
        {"operation": "2020-01 raster URL creation", "profile": "", "error": "Profiler unavailable"},
    ])
    logger.update_cache(run_id, "water", 100, 100, 100, gee_discovery_operations=1)
    logger.finish_run(run_id, "Completed")
    report = (tmp_path / "run_logs" / run_id[4:8] / run_id[8:10] / f"{run_id}.md").read_text(encoding="utf-8")
    assert "Verified GEE EECU-seconds (Cloud Monitoring total) | Unavailable" in report
    assert "Verified GEE EECU-hours (Cloud Monitoring total) | Unavailable" in report
    assert "Supplementary profiled GEE EECU-seconds (not authoritative) | 0.128" in report
    assert "| water | Dynamic World | 1 / 2 | 0.128 |" in report
    assert "Unavailable: Profiler unavailable" in report
    assert "Algorithm test" in report
    assert "Cloud Monitoring is the authoritative total" in report
    assert "The two values are separate and must not be added together" in report
    assert report.index("Supplementary profiled GEE EECU-seconds") < report.index(
        "Verified GEE EECU-seconds (Cloud Monitoring total)"
    ) < report.index("Verified GEE EECU-hours (Cloud Monitoring total)")
    assert report.index("GEE Computational Consumption Summary") < report.index("Appendix A. Detailed Process Timing")
    assert report.index("Appendix A. Detailed Process Timing") < report.index("Appendix B. Detailed GEE Profiles")


def test_run_overview_displays_centroid_and_all_intersecting_names(tmp_path):
    logger = RunLogger(tmp_path)
    run_id = logger.create({"type": "Polygon"}, 2020, 2020, {})
    logger.record_aoi_location(run_id, 28.1234567, 77.7654321, {
        "village": ["First", "Second"], "subdistrict": ["Sub"],
        "district": [], "state": ["State"], "country": ["India"],
    })
    report = logger._path(run_id).read_text(encoding="utf-8")
    assert "AOI centroid (latitude, longitude) | 28.123457, 77.765432" in report
    assert "[First, Second] / [Sub] / [Unavailable] / [State] / [India]" in report
    assert report.index("AOI centroid") < report.index("Location (village") < report.index("AOI Area")


def test_timing_breakdown_nests_details_and_keeps_climatology_independent(tmp_path):
    logger = RunLogger(tmp_path)
    run_id = logger.create({"type": "Polygon"}, 2020, 2020, {})
    parent = logger.start_stage(run_id, "Vegetation processing", "Local")
    retrieval = logger.start_stage(run_id, "Monthly Earth Engine retrieval", "GEE", parent_id=parent)
    logger.finish_stage(run_id, retrieval)
    logger.finish_stage(run_id, parent)
    timestamp = dt.datetime.now(dt.timezone.utc).isoformat()
    logger.record_timed_stages(run_id, "vegetation", "test", [
        {"process": "Raster download", "type": "Network", "parent_id": retrieval,
         "started_at": timestamp, "ended_at": timestamp, "duration_seconds": 60.0, "status": "Completed"},
        {"process": "Cache write", "type": "Cache", "parent_id": retrieval,
         "started_at": timestamp, "ended_at": timestamp, "duration_seconds": 2.0, "status": "Completed"},
    ])
    logger.record_timed_stages(run_id, "climatology", "Open-Meteo", [
        {"process": "Climatology query", "type": "Network / Local",
         "started_at": timestamp, "ended_at": timestamp, "duration_seconds": 3.0, "status": "Completed"},
    ])
    report = logger._path(run_id).read_text(encoding="utf-8")
    assert "| vegetation | Raster download | 1 | 60.000 seconds (1.000 minutes) |" in report
    assert "| vegetation | Cache write | 1 | 2.000 seconds (0.033 minutes) |" in report
    assert "| climatology | Climatology query | 1 | 3.000 seconds (0.050 minutes) |" in report
    assert "| 1 | Vegetation processing | Total (inclusive) |" in report
    assert "| 1.1 | Monthly Earth Engine retrieval | Total (inclusive) |" in report
    assert "| 1.1.1 | Raster download | Detail |" in report
    assert "| 1.1.2 | Cache write | Detail |" in report
    assert "| 2 | Climatology query | Independent |" in report
    assert "&nbsp;" not in report and "↳" not in report
    assert "Do not add parent and child durations" in report


def test_concurrent_reports_get_unique_ids_and_are_not_overwritten(tmp_path):
    logger = RunLogger(tmp_path)

    def create_report(_):
        return logger.create(
            {"type": "Polygon"},
            2020,
            2020,
            {},
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        run_ids = list(executor.map(create_report, range(16)))

    assert len(set(run_ids)) == 16
    report_paths = [
        tmp_path / "run_logs" / run_id[4:8] / run_id[8:10] / f"{run_id}.md"
        for run_id in run_ids
    ]
    assert all(path.is_file() for path in report_paths)
    assert len(list((tmp_path / "run_logs").rglob("RUN_*.md"))) == 16


def test_fully_cached_run_reports_zero_only_without_gee_operations(tmp_path):
    logger = RunLogger(tmp_path)
    run_id = logger.create({"type": "Polygon"}, 2020, 2020, {})
    logger.update_cache(
        run_id, "vegetation", 100, 100, 100,
        requested_operations=1, cached_operations=1, fresh_operations=0,
    )
    logger.finish_run(run_id, "Completed")

    report = (tmp_path / "run_logs" / run_id[4:8] / run_id[8:10] / f"{run_id}.md").read_text(encoding="utf-8")
    assert "Verified GEE EECU-seconds (Cloud Monitoring total) | 0.0000 (VERIFIED)" in report


def test_eecu_report_records_workload_metadata_and_exact_precision(tmp_path):
    logger = RunLogger(tmp_path)
    run_id = logger.create(
        {"type": "Polygon"},
        2020,
        2020,
        {},
        workload_tag="terrapulse-20261125-abc123",
        gee_project_id="test-project",
    )
    logger.record_eecu_measurement(run_id, {
        "seconds": 1.234567,
        "status": "VERIFIED",
        "note": "Cloud Monitoring completed usage.",
        "retried": 2,
        "last_query_at": "2026-11-25T12:00:00.000Z",
    })
    report = logger._path(run_id).read_text(encoding="utf-8")
    assert "Workload tag | terrapulse-20261125-abc123" in report
    assert "Google Cloud project ID | test-project" in report
    assert "EECU-seconds | 1.2346" in report
    assert "EECU-hours | 0.00034294" in report
    assert "Number of monitoring retries | 2" in report


def test_wait_for_eecu_metrics_marks_delayed_data_pending(monkeypatch):
    from terrapulse.eecu import wait_for_eecu_metrics

    monkeypatch.setattr(
        "terrapulse.eecu.query_eecu_usage",
        lambda *_args: {"seconds": 0.0, "series_count": 0, "point_count": 0},
    )
    started = dt.datetime(2026, 11, 25, tzinfo=dt.timezone.utc)
    result = wait_for_eecu_metrics(
        "test-project",
        "terrapulse-20261125-abc123",
        started,
        started,
        max_retries=2,
        retry_delay_seconds=0,
        gee_executed=True,
    )
    assert result["status"] == "PENDING"
    assert result["seconds"] is None
    assert result["retried"] == 2


def test_wait_for_eecu_metrics_sums_verified_points(monkeypatch):
    from terrapulse.eecu import wait_for_eecu_metrics

    monkeypatch.setattr(
        "terrapulse.eecu.query_eecu_usage",
        lambda *_args: {"seconds": 12.5, "series_count": 2, "point_count": 3},
    )
    started = dt.datetime(2026, 11, 25, tzinfo=dt.timezone.utc)
    result = wait_for_eecu_metrics(
        "test-project",
        "terrapulse-20261125-abc123",
        started,
        started,
        max_retries=1,
        retry_delay_seconds=0,
        gee_executed=True,
    )
    assert result["status"] == "VERIFIED"
    assert result["seconds"] == 12.5


def test_wait_for_eecu_metrics_marks_missing_numeric_values_partial(monkeypatch):
    from terrapulse.eecu import wait_for_eecu_metrics

    monkeypatch.setattr(
        "terrapulse.eecu.query_eecu_usage",
        lambda *_args: {
            "seconds": 4.25,
            "series_count": 2,
            "point_count": 3,
            "numeric_point_count": 2,
        },
    )
    started = dt.datetime(2026, 11, 25, tzinfo=dt.timezone.utc)
    result = wait_for_eecu_metrics(
        "test-project",
        "terrapulse-20261125-abc123",
        started,
        started,
        max_retries=0,
        gee_executed=True,
    )
    assert result["status"] == "PARTIAL"
    assert result["seconds"] == 4.25


def test_get_monitoring_credentials_uses_adc(monkeypatch):
    from google.auth.credentials import AnonymousCredentials
    from terrapulse.eecu import get_monitoring_credentials

    credentials = AnonymousCredentials()
    monkeypatch.setattr(
        "google.auth.default",
        lambda scopes=None: (credentials, "adc-project"),
    )
    monkeypatch.setattr(
        credentials,
        "refresh",
        lambda request: None,
        raising=False,
    )
    resolved, project = get_monitoring_credentials()
    assert resolved is credentials
    assert project == "adc-project"


def test_wait_for_eecu_metrics_diagnoses_permission_denied(monkeypatch):
    from google.api_core.exceptions import PermissionDenied
    from terrapulse.eecu import wait_for_eecu_metrics

    def denied(*_args):
        raise PermissionDenied("403 Permission denied")

    monkeypatch.setattr("terrapulse.eecu.query_eecu_usage", denied)
    started = dt.datetime(2026, 11, 25, tzinfo=dt.timezone.utc)
    result = wait_for_eecu_metrics(
        "test-project",
        "terrapulse-20261125-abc123",
        started,
        started,
        max_retries=0,
        gee_executed=True,
    )
    assert result["status"] == "UNAVAILABLE"
    assert "monitoring.timeSeries.list" in result["note"]
