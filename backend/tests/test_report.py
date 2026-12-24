import pytest
import numpy as np
from datetime import datetime, timezone

from shapely.geometry import mapping, box

from terrapulse.report import (build_report, chapter_page_numbers,
                               local_playwright_chromium, slope_landcover_area_matrix,
                               _references)


def test_local_playwright_browser_uses_matching_revision_and_respects_override(tmp_path, monkeypatch):
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.setattr("sys.prefix", str(tmp_path))
    default = tmp_path / "default" / "chromium-1255" / "chrome-win64" / "chrome.exe"
    local = tmp_path / "playwright-browsers" / "chromium-1255" / "chrome-win64" / "chrome.exe"
    assert local_playwright_chromium(str(default)) is None
    local.parent.mkdir(parents=True)
    local.touch()
    assert local_playwright_chromium(str(default)) == str(local)
    shell = (tmp_path / "playwright-browsers" / "chromium_headless_shell-1255" / "chrome-headless-shell-win64"
             / "chrome-headless-shell.exe")
    shell.parent.mkdir(parents=True)
    shell.touch()
    assert local_playwright_chromium(str(default)) == str(shell)
    local.unlink()
    assert local_playwright_chromium(str(default)) == str(shell)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "custom"))
    assert local_playwright_chromium(str(default)) is None


def test_pdf_chapter_pages_match_printed_uppercase_markers_and_skip_contents():
    pages = [
        "Contents\nExecutive summary\n1. Regional setting and approach\nAnnexes: methods",
        "EXECUTIVE SUMMARY\nRegional at a glance",
        *[f"CHAPTER {number}\nA data-dependent heading" for number in range(1, 9)],
        "ANNEXES\nMethods, data limitations and supporting figures",
    ]
    numbers = chapter_page_numbers(pages)
    assert numbers["executive"] == 2
    assert numbers["ch-1"] == 3
    assert numbers["ch-8"] == 10
    assert numbers["annex"] == 11
    assert chapter_page_numbers(pages[:-1], ["ch-1"])["ch-1"] == 3
    with pytest.raises(ValueError, match="annex"):
        chapter_page_numbers(pages[:-1])


def test_pdf_chapter_pages_match_current_mixed_case_headings_without_using_contents():
    pages = [
        "Contents\nExecutive summary\n1. Regional setting and approach",
        "Executive summary\nRegional at a glance",
        *[f"Chapter {number}\nA data-dependent heading" for number in range(1, 9)],
        "Annexes\nMethods, data limitations and supporting figures",
    ]
    numbers = chapter_page_numbers(pages)
    assert numbers["executive"] == 2
    assert numbers["ch-1"] == 3
    assert numbers["ch-8"] == 10
    assert numbers["annex"] == 11


def test_report_references_include_survey_of_india_admin_boundaries():
    references = _references({}, None, None)

    assert {
        "id": "survey_of_india",
        "name": "Survey of India",
        "url": "https://surveyofindia.gov.in/",
    } in references


def test_slope_landcover_cross_tab_uses_percent_thresholds_and_row_ground_area():
    land_cover = np.array([[4, 4, 5], [4, 5, 5]], dtype=np.uint8)
    slope = np.array([[0.5, 2, 8], [16, 35, 29]], dtype=float)
    valid = np.array([[True, True, True], [True, True, False]])
    areas, pixels = slope_landcover_area_matrix(land_cover, slope, valid, np.array([0.01, 0.02]))

    assert areas[3].tolist() == pytest.approx([0.01, 0.01, 0, 0, 0.02, 0])
    assert areas[4].tolist() == pytest.approx([0, 0, 0, 0.01, 0, 0.02])
    assert pixels[3].tolist() == [1, 1, 0, 0, 1, 0]
    assert pixels[4].tolist() == [0, 0, 0, 1, 0, 1]


def _batch(selected=None, status="completed"):
    return {
        "id": "batch-report", "run_id": "RUN_20261202_001", "status": status,
        "step": 5, "start_year": 2020, "end_year": 2026,
        "selected_analyses": selected or ["area_profile", "terrain", "vegetation", "water", "groundwater"],
    }


def test_report_keeps_module_states_and_does_not_invent_findings():
    geometry = mapping(box(0, 0, 1, 1))
    report = build_report(
        batch=_batch(status="running"), geometry=geometry,
        analyses={
            "area_profile": {"id": "p", "status": "completed"},
            "vegetation": {"id": "v", "status": "running"},
            "water": {"id": "w", "status": "failed", "error": "source unavailable"},
        },
        results={"area_profile": {"aoi": {"area_km2": 1}, "annual": []}},
        climate=None, groundwater=None,
    )

    assert report["modules"]["area_profile"]["status"] == "completed"
    assert report["modules"]["area_profile"]["data"]["aoi"]["area_km2"] == 1
    assert report["modules"]["terrain"]["status"] == "pending"
    assert report["modules"]["vegetation"]["status"] == "pending"
    assert report["modules"]["water"]["status"] == "failed"
    assert report["modules"]["climate"]["status"] == "not_assessed"
    assert report["findings"] == []
    assert all(item["status"] == "not_assessed" for item in report["insight_catalogue"])
    assert any(item["module"] == "water" for item in report["data_quality"]["not_assessed"])


def test_report_preserves_runoff_job_identity_for_catchment_request():
    batch = {**_batch(), "runoff_id": "job-1"}
    network = {"type": "FeatureCollection", "features": []}
    report = build_report(batch=batch, geometry=mapping(box(0, 0, 1, 1)),
                          analyses={"terrain": {"id": "terrain-1", "status": "completed"}},
                          results={"terrain": {"summary": {}}}, climate=None, groundwater=None,
                          runoff=network)
    assert report["modules"]["terrain"]["analysis_id"] == "terrain-1"
    assert report["modules"]["terrain"]["data"]["runoff_id"] == "job-1"
    assert report["modules"]["terrain"]["data"]["runoff"] == network


def test_report_uses_depth_bgl_and_marks_outside_aoi_wells_as_regional():
    geometry = mapping(box(75, 26, 75.01, 26.01))
    groundwater = {
        "source": {"name": "India-WRIS Ground Water Level"},
        "stations": [
            {"station_id": "inside", "station_status": "active", "qc_status": "qc_approved",
             "groundwater_mbgl": 4.0, "month": "2024-07", "longitude": 75.005,
             "latitude": 26.005, "distance_km": 0.0},
            {"station_id": "regional", "station_status": "active", "qc_status": "qc_approved",
             "groundwater_mbgl": 8.0, "month": "2024-07", "longitude": 75.02,
             "latitude": 26.02, "distance_km": 2.1},
            {"station_id": "inside-excluded", "station_status": "excluded", "qc_status": "qc_rejected",
             "groundwater_mbgl": None, "month": "2024-07", "longitude": 75.006,
             "latitude": 26.006, "distance_km": 0.2},
        ],
    }
    report = build_report(batch=_batch(), analyses={}, results={}, geometry=geometry,
                          climate=None, groundwater=groundwater)

    assert report["groundwater"]["inside_aoi_station_count"] == 2
    assert report["groundwater"]["regional_station_count"] == 1
    assert report["groundwater"]["regional_stations_with_valid_records"] == 1
    metric = report["modules"]["groundwater"]["metrics"]["regional_depth"]
    assert metric["unit"] == "m bgl"
    assert metric["value"] == [{"month": "2024-07", "mean_depth_m_bgl": 8.0, "stations_used": 1}]
    assert any(flag["id"] == "regional_wells" for flag in report["data_quality"]["flags"])


def test_report_flags_terrain_no_data_and_rule_based_products():
    geometry = mapping(box(0, 0, 1, 1))
    report = build_report(
        batch=_batch(), geometry=geometry,
        analyses={"terrain": {"id": "t", "status": "completed"},
                  "vegetation": {"id": "v", "status": "completed"}},
        climate=None, groundwater=None,
        results={
            "terrain": {"summary": {"aoi_pixels": 100, "valid_aoi_pixels": 80, "valid_aoi_pct": 80},
                        "source": {"resolution_m": 15}},
            "vegetation": {"monthly": [{"month": "2024-01", "status": "partial"}],
                           "seasonal": [], "annual": [], "coverage": {}},
            "water": {"monthly": [], "seasonal": [], "annual": [], "coverage": {}},
        },
    )

    flag_ids = {flag["id"] for flag in report["data_quality"]["flags"]}
    assert {"potential_terrain_classes", "terrain_nodata", "rule_based_vegetation",
            "vegetation_coverage_gaps"} <= flag_ids


def test_report_generates_traceable_findings_and_withholds_large_coverage_drift():
    geometry = mapping(box(75, 26, 75.1, 26.1))
    climate = {
        "summary": {
            "annual_mean_mm": 900.0,
            "wettest_month": "Jul",
            "wettest_month_mm": 300.0,
            "annual_mean_temperature_c": 25.0,
            "warmest_month": "May",
            "warmest_month_c": 32.0,
            "coldest_month": "Jan",
            "coldest_month_c": 18.0,
        },
        "annual": [
            {"year": 2020, "precipitation_total_mm": 800},
            {"year": 2021, "precipitation_total_mm": 900},
            {"year": 2022, "precipitation_total_mm": 1000},
        ],
    }
    report = build_report(
        batch=_batch(), geometry=geometry,
        analyses={"climate": {"status": "completed"}},
        climate=climate, groundwater=None,
        results={
            "vegetation": {
                "monthly": [
                    {"month": "2020-01", "status": "valid", "observed_pct": 60},
                    {"month": "2025-12", "status": "valid", "observed_pct": 100},
                ],
                "seasonal": [{"year": 2025, "season": "MO", "vegetation_km2": 4.0}],
            },
            "water": {"monthly": [], "seasonal": []},
            "area_profile": {
                "aoi": {"area_km2": 10},
                "annual": [
                    {"year": 2020, "classes": [
                        {"code": 4, "name": "Crops", "area_km2": 6.0, "share_of_aoi_percent": 60},
                        {"code": 1, "name": "Water", "area_km2": 1.0, "share_of_aoi_percent": 10},
                    ]},
                    {"year": 2025, "classes": [
                        {"code": 4, "name": "Crops", "area_km2": 7.0, "share_of_aoi_percent": 70},
                        {"code": 1, "name": "Water", "area_km2": 2.0, "share_of_aoi_percent": 20},
                    ]},
                ],
            },
        },
    )

    rule_ids = {finding["rule_id"] for finding in report["findings"]}
    assert {"CLM-01", "CLM-02", "CLM-03", "CLM-04", "LUC-01", "VEG-01"} <= rule_ids
    assert all("rule_id" in finding and "evidence_type" in finding and "confidence" in finding
               for finding in report["findings"])
    assert any(flag["id"] == "DQ-03" and "Vegetation" in flag["message"]
               for flag in report["data_quality"]["flags"])


def test_report_withholds_disagreeing_water_change():
    geometry = mapping(box(75, 26, 75.1, 26.1))
    report = build_report(
        batch=_batch(), geometry=geometry,
        analyses={}, climate=None, groundwater=None,
        results={
            "area_profile": {"aoi": {"area_km2": 10}, "annual": [
                {"year": 2020, "classes": [{"name": "Water", "area_km2": 2.0}]},
                {"year": 2025, "classes": [{"name": "Water", "area_km2": 3.0}]},
            ]},
            "water": {"monthly": [], "seasonal": [], "change": {"change_km2": -0.5}},
        },
    )
    assert any(flag["id"] == "DQ-02" for flag in report["data_quality"]["flags"])


def test_incomplete_december_fires_one_flag_covering_all_affected_modules():
    geometry = mapping(box(75, 26, 75.1, 26.1))
    december = f"{datetime.now(timezone.utc).year}-12"
    report = build_report(
        batch=_batch(), geometry=geometry,
        analyses={}, climate=None, groundwater=None,
        results={
            "vegetation": {"monthly": [{"month": december, "vegetation_km2": 1.0}], "seasonal": []},
            "water": {"monthly": [{"month": december, "water_km2": 0.2}], "seasonal": []},
        },
    )
    dq11 = [flag for flag in report["data_quality"]["flags"] if flag["id"] == "DQ-11"]
    assert len(dq11) == 1
    assert set(dq11[0]["modules"]) == {"vegetation", "water"}
    assert dq11[0]["period"] == december


def test_report_adds_coverage_caveat_for_low_valid_season():
    geometry = mapping(box(75, 26, 75.1, 26.1))
    report = build_report(
        batch=_batch(), geometry=geometry,
        analyses={"vegetation": {"status": "completed"}},
        climate=None, groundwater=None,
        results={"vegetation": {
            "monthly": [],
            "seasonal": [
                {"year": 2025, "season": "MO", "vegetation_km2": 4.0, "valid_share": 40},
            ],
        }},
    )
    assert any(flag["id"] == "DQ-04" for flag in report["data_quality"]["flags"])


def test_integrated_assessment_and_sector_priorities_are_rule_supported():
    geometry = mapping(box(75, 26, 75.1, 26.1))
    report = build_report(
        batch=_batch(), geometry=geometry,
        analyses={"terrain": {"status": "completed"}},
        climate={
            "summary": {
                "annual_mean_mm": 900,
                "wettest_month": "Jul",
                "wettest_month_mm": 300,
            },
            "annual": [],
        },
        groundwater=None,
        results={
            "vegetation": {
                "monthly": [],
                "seasonal": [{"year": 2025, "season": "MO", "vegetation_km2": 4.0}],
            },
            "water": {
                "monthly": [],
                "seasonal": [{"year": 2025, "season": "MO", "water_km2": 1.0}],
            },
            "terrain": {
                "summary": {"slope_classes": [
                    {"class": "0-3", "area_km2": 8},
                    {"class": "3-10", "area_km2": 2},
                ]},
            },
        },
    )
    assert report["integrated_assessment"]
    assert report["sector_priorities"]
    assert all(row["evidence"] for row in report["sector_priorities"])
    assert all(row["status"] == "Potential intervention requiring assessment"
               for row in report["sector_priorities"])


def test_sector_priority_rows_have_rule_ids():
    report = build_report(
        batch=_batch(), geometry=mapping(box(75, 26, 75.1, 26.1)),
        analyses={}, climate={
            "summary": {"annual_mean_mm": 900, "wettest_month": "Jul", "wettest_month_mm": 300},
            "annual": [],
        }, groundwater=None,
        results={
            "vegetation": {"monthly": [], "seasonal": [
                {"year": 2025, "season": "MO", "vegetation_km2": 4.0},
            ]},
        },
    )
    assert all(priority.get("rule_ids") for priority in report["sector_priorities"])


@pytest.mark.parametrize("case_name,area_km2,climate_available,with_wells,missing_climate", [
    ("reference", 5.18, True, False, False),
    ("very-small-urban", 0.4, True, True, False),
    ("large-rural", 1200.0, True, False, False),
    ("coastal", 20.0, True, True, False),
    ("hill-steep", 8.0, True, False, False),
    ("wells-inside", 6.0, True, True, False),
    ("cloudy-gaps", 4.0, True, False, False),
    ("missing-climate", 7.0, False, False, True),
    ("strong-land-cover-change", 9.0, True, False, False),
    ("state-boundary", 11.0, True, False, False),
])
def test_ten_aoi_acceptance_matrix_builds(case_name, area_km2, climate_available,
                                          with_wells, missing_climate):
    geometry = mapping(box(75, 26, 75 + 0.01, 26 + 0.01))
    climate = {
        "summary": {
            "annual_mean_mm": 850,
            "wettest_month": "Jul",
            "wettest_month_mm": 250,
        },
        "annual": [],
        "monthly": [],
    } if climate_available else None
    groundwater = {"source": {"name": "India-WRIS"}, "stations": [{
        "station_id": "w1", "station_status": "active", "qc_status": "qc_approved",
        "groundwater_mbgl": 5.0, "month": "2025-07",
        "longitude": 75.005 if with_wells else 75.02,
        "latitude": 26.005 if with_wells else 26.02,
        "distance_km": 0.0 if with_wells else 6.0,
    }]} if with_wells or case_name != "missing-climate" else None

    report = build_report(
        batch=_batch(), geometry=geometry,
        analyses={"area_profile": {"status": "completed"}},
        results={"area_profile": {
            "aoi": {"area_km2": area_km2},
            "annual": [],
            "classes": [],
        }},
        climate=climate, groundwater=groundwater,
    )

    assert report["schema_version"]
    assert isinstance(report["findings"], list)
    assert isinstance(report["data_quality"]["flags"], list)
    if area_km2 < 1:
        assert any(flag["id"] == "DQ-12" for flag in report["data_quality"]["flags"])


def test_area_text_shifts_to_square_metres_below_half_a_square_kilometre():
    from terrapulse.report import area_text
    assert area_text(0) == "0 km²"
    assert area_text(0.03) == "30,000 m²"
    assert area_text(0.4321) == "432,100 m²"
    assert area_text(0.0000004) == "<1 m²"
    assert area_text(0.5) == "0.50 km²"
    assert area_text(12.345) == "12.35 km²"
    assert area_text(0.2, signed=True) == "+200,000 m²"
    assert area_text(-0.2, signed=True) == "-200,000 m²"
