import math, sqlite3, numpy as np, pytest
from pyproj import Proj
from terrapulse.settings import load, SettingsError
from terrapulse.grid import build_grid, GridError
from terrapulse.core import *
from terrapulse.analysis import add_season_month, annual_category_map, new_season_acc, season_class
from terrapulse.dates import months_between
from terrapulse.db import DB, MIGRATIONS
from helpers import *

# ---------------- settings
def test_default_settings_load_and_region_is_10km():
    S = load(); w, s, e, n = S.bounds_lonlat
    assert S.grid.crs == "EPSG:7755" and S.grid.pixel_size == 10 and S.grid.version == "india_epsg7755_10m_v1" and S.data_source.start_year == 2017 and S.classification.max_ndvi_threshold == 0.45
    assert w < 75.3066 < e and s < 27.1567 < n
    assert (n - s) * 111.32 == pytest.approx(10, rel=0.01) and (e - w) * 111.32 * math.cos(math.radians(27.16)) == pytest.approx(10, rel=0.01)
    assert S.data_dir == S.root / "data"          # data lives inside the project folder

def test_settings_validation_messages(tmp_path):
    for ov, msg in [({"grid": {"crs": "EPSG:99999999"}}, "grid.crs"), ({"data_source": {"max_cloud_percent": 0}}, "max_cloud"),
                    ({"data_source": {"start_year": 2010}}, "start_year"), ({"seasons": {"WN": [1, 2], "SM": [2, 3]}}, "seasons"),
                    ({"processing": {"chunk_size": 0}}, "chunk_size"), ({"map": {"default_basemap": "nope"}}, "default_basemap")]:
        with pytest.raises(SettingsError, match=msg): load(overrides=ov)
    with pytest.raises(SettingsError, match="not found"): load(path=tmp_path / "x.toml")
    (tmp_path / "bad.toml").write_text("[paths\n"); 
    with pytest.raises(SettingsError, match="syntax"): load(path=tmp_path / "bad.toml")

def test_store_hash_depends_on_download_settings_only():
    a = load(); assert load(overrides={"classification": {"max_ndvi_threshold": 0.5}}).store_hash == a.store_hash       # no re-download
    assert load(overrides={"seasons": {"WN": [1], "SM": [2], "MO": [3], "PM": [4]}}).store_hash == a.store_hash
    assert load(overrides={"data_source": {"gee_project_id": "another-billing-project"}}).store_hash == a.store_hash
    assert load(overrides={"region": {"size_km": 40}}).store_hash == a.store_hash  # sparse mode uses the national boundary, not the legacy box
    for ov in ({"data_source": {"max_cloud_percent": 50}}, {"grid": {"origin_m": [4000010, 4000000]}}, {"ndvi": {"high_ndvi_threshold": 0.5}}):
        assert load(overrides=ov).store_hash != a.store_hash

# ---------------- core
def test_ndvi_values_and_nodata():
    assert ndvi(np.array([[2000]]), np.array([[4000]]))[0, 0] == pytest.approx(0.5, abs=1e-4)
    assert np.isnan(ndvi(np.array([[1000]]), np.array([[1000]]))[0, 0])             # zero denominator
    out = ndvi(np.array([[0, 2000]]), np.array([[0, 4000]]), red_nodata=0, nir_nodata=0); assert np.isnan(out[0, 0]) and np.isfinite(out[0, 1])


def test_from_i16_decodes_scaled_ndvi_and_nodata():
    # the store keeps NDVI as int16 scaled by 1e-4 (written by GEE, gee.py) with NODATA_I16 for missing values
    r = from_i16(np.array([5000, -1234, NODATA_I16, 10000], np.int16))
    assert np.allclose(r[[0, 1, 3]], [0.5, -0.1234, 1.0], atol=1e-4) and np.isnan(r[2])

def test_classification_rules():
    th = Thresholds(); f = lambda mx, mn, n, h, t=th: classify(np.array([mx], np.float32), np.array([mn], np.float32), np.array([n]), np.array([h]), t)
    assert f(.75, .09, 3, 2)[0][0] == CLASS_VEG
    assert f(.55, .50, 2, 2)[0][0] == CLASS_NONVEG                  # amplitude too small
    assert f(.60, .1, 2, 1)[0][0] == CLASS_NONVEG                   # only 1 obs > 0.4
    c, lim = f(.6, .6, 1, 1); assert c[0] == CLASS_VEG and lim[0] == 1
    assert f(np.nan, np.nan, 0, 0)[0][0] == CLASS_NODATA
    assert f(.75, .30, 3, 3)[0][0] == CLASS_VEG and f(.75, .30, 3, 3, Thresholds(require_min_ndvi=True))[0][0] == CLASS_NONVEG

def test_season_classification_aggregates_monthly_metrics_and_handles_single_observation():
    th = Thresholds()
    acc = new_season_acc((1, 1))
    first = classify(np.array([[.7]]), np.array([[.6]]), np.array([[2]]), np.array([[1]]), th)[0]
    second = classify(np.array([[.5]]), np.array([[.3]]), np.array([[2]]), np.array([[1]]), th)[0]
    assert first[0, 0] == CLASS_NONVEG and second[0, 0] == CLASS_NONVEG
    add_season_month(acc, first, np.array([[.7]]), np.array([[.6]]), np.array([[2]], np.uint8), np.array([[1]], np.uint8))
    add_season_month(acc, second, np.array([[.5]]), np.array([[.3]]), np.array([[2]], np.uint8), np.array([[1]], np.uint8))
    assert season_class(acc, th)[0, 0] == CLASS_VEG

    single = new_season_acc((1, 1))
    only = classify(np.array([[.6]]), np.array([[.6]]), np.array([[1]]), np.array([[1]]), th)[0]
    add_season_month(single, only, np.array([[.6]]), np.array([[.6]]), np.array([[1]], np.uint8), np.array([[1]], np.uint8))
    assert season_class(single, th)[0, 0] == CLASS_VEG

def test_annual_category_counts_known_seasons_and_keeps_all_missing_as_nodata():
    th = Thresholds()
    seasons = {name: new_season_acc((1, 2)) for name in ("WN", "SM", "MO", "PM")}
    for name, ndvi_value in (("WN", .6), ("SM", .6), ("MO", .3)):
        acc = seasons[name]
        cls, _ = classify(np.full((1, 2), ndvi_value), np.full((1, 2), ndvi_value),
                          np.ones((1, 2), np.uint8), np.ones((1, 2), np.uint8), th)
        add_season_month(acc, cls, np.full((1, 2), ndvi_value), np.full((1, 2), ndvi_value),
                         np.ones((1, 2), np.uint8), np.ones((1, 2), np.uint8))
    categories = annual_category_map(seasons, th)
    assert categories.tolist() == [[2, 2]]

    all_missing = {name: new_season_acc((1, 1)) for name in seasons}
    assert annual_category_map(all_missing, th).tolist() == [[CLASS_NODATA]]

# ---------------- grid
def test_region_grid_geometry_and_areas():
    S = load(); g = build_grid(S)
    assert g.crs == "EPSG:7755" and not g.geographic and g.pixel_size == 10
    assert g.width * 10 == pytest.approx(10000, rel=0.03) and g.height * 10 == pytest.approx(10000, rel=0.03)
    a = g.row_area_km2(0, g.height); assert a.min() > 0 and a.max() / a.min() < 1.01
    assert float(a.sum() * g.width) == pytest.approx(100, rel=0.08)
    r0, r1, c0, c1 = g.window_for_bounds((g.bounds[0] + 100, g.bounds[1] + 100, g.bounds[2] - 100, g.bounds[3] - 100)); assert 0 < r0 < r1 < g.height and 0 < c0 < c1 < g.width
    with pytest.raises(GridError): g.window_for_bounds((10, 10, 11, 11))
    with pytest.raises(GridError): build_grid(load(overrides={"limits": {"max_region_pixels": 1000}}))

def test_projected_grid_supported():
    S = load(); g = build_grid(S)
    assert not g.geographic and np.allclose(g.row_area_km2(0, 3), 1e-4, rtol=.05) and g.width * 10 == pytest.approx(10000, rel=0.03)

def test_grid_cell_ids_and_10m_alignment_are_fixed():
    g = build_grid(load())
    assert g.cell_indices(4000000, 4000000) == (0, 0)
    assert g.cell_id(12, -4) == "india_epsg7755_10m_v1_12_-4"
    assert (g.transform.c - g.grid_origin[0]) % 10 == 0 and (g.transform.f - g.grid_origin[1]) % 10 == 0
    from terrapulse.boundaries import load_india_geometry
    boundary = load_india_geometry(load().boundary_path).boundary
    lines = []
    pending = [boundary]
    while pending:
        part = pending.pop()
        if part.geom_type == "LineString": lines.append(part)
        elif hasattr(part, "geoms"): pending.extend(part.geoms)
    total_length = sum(line.length for line in lines)
    edge_points = [line.interpolate(line.length * i / max(1, round(1002 * line.length / total_length)))
                   for line in lines for i in range(max(1, round(1002 * line.length / total_length)))]
    edge_factors = [Proj("EPSG:7755").get_factors(point.x, point.y) for point in edge_points]
    max_linear_scale_error = max(abs(k - 1) for f in edge_factors for k in (f.meridional_scale, f.parallel_scale))
    assert max_linear_scale_error < 0.025  # 2.5% edge distortion budget; sampled boundary max was 2.41%

def test_database_job_queue_is_durable_deduplicated_and_recovers(tmp_path):
    db = DB(tmp_path / "jobs.sqlite")
    db.create_analysis("job-a", "hash", {"type": "Polygon"}, [0, 0, 1, 1], 2020, 2020, "signature")
    assert db.create_analysis("job-b", "hash", {"type": "Polygon"}, [0, 0, 1, 1], 2020, 2020, "signature") == "job-a"
    db.enqueue_job("job-a", "analysis")
    assert db.q("SELECT count(*) AS n FROM processing_jobs")[0]["n"] == 1
    assert db.job("job-a")["stage"] == "vegetation"
    claimed = db.claim_job("worker-1")
    assert claimed["id"] == "job-a" and claimed["attempts"] == 1
    db.recover_abandoned_jobs()
    assert db.job("job-a")["status"] == "queued" and db.get_analysis("job-a")["status"] == "queued"
    assert db.claim_job("worker-2")["id"] == "job-a"
    db.finish_job("job-a", True)
    assert db.job("job-a")["status"] == "completed" and db.get_analysis("job-a")["status"] == "completed"

def test_job_stage_migration_preserves_existing_jobs(tmp_path):
    path = tmp_path / "old-jobs.sqlite"
    with sqlite3.connect(path) as connection:
        for migration in MIGRATIONS[:-1]:
            connection.executescript(migration)
        connection.execute(f"PRAGMA user_version={len(MIGRATIONS) - 1}")
        connection.execute("INSERT INTO analyses(id,hash,geometry,bbox,start_year,end_year,status,created,product) VALUES('a','h','{}','[]',2020,2020,'queued','now','water')")
        connection.execute("INSERT INTO processing_jobs(id,kind,status,available_at,created,updated) VALUES('a','analysis','queued','now','now','now')")
    db = DB(path)
    assert db.job("a")["stage"] == "water"
    assert db.list_jobs()[0]["stage"] == "water"

def test_runoff_migration_preserves_existing_jobs_and_accepts_automatic_threshold(tmp_path):
    path = tmp_path / "old-runoff.sqlite"
    with sqlite3.connect(path) as connection:
        for migration in MIGRATIONS[:8]:
            connection.executescript(migration)
        connection.execute("PRAGMA user_version=8")
        connection.execute("INSERT INTO analyses(id,hash,geometry,bbox,start_year,end_year,status,created) VALUES('a','h','{}','[]',0,0,'completed','now')")
        connection.execute("INSERT INTO processing_jobs(id,kind,status,available_at,created,updated) VALUES('old','runoff','queued','now','now','now')")
        connection.execute("INSERT INTO runoff_jobs VALUES('old','a',0.25)")
    db = DB(path)
    assert db.runoff_job("old")["threshold_km2"] == 0.25
    db.enqueue_runoff("new", "a", None, False)
    assert db.runoff_job("new")["threshold_km2"] is None

def test_queued_jobs_can_be_cancelled_and_stay_cancelled_after_recovery(tmp_path):
    db = DB(tmp_path / "cancel.sqlite")
    for aid in ("cancel-a", "cancel-b", "running-c"):
        db.create_analysis(aid, aid, {"type": "Polygon"}, [0, 0, 1, 1], 2020, 2020, aid)
    assert db.claim_job("worker", "running-c")["id"] == "running-c"
    assert db.cancel_job("cancel-a") == "cancelled"
    assert db.cancel_job("running-c") == "cancel_requested"
    assert db.cancel_all_jobs() == {"cancelled": 1, "requested": 1}
    db.recover_abandoned_jobs()
    assert db.job("cancel-a")["status"] == "cancelled"
    assert db.get_analysis("cancel-a")["status"] == "interrupted"
    assert db.job("cancel-b")["status"] == "cancelled"
    assert db.job("running-c")["status"] == "cancelled"
    assert db.get_analysis("running-c")["status"] == "interrupted"

def test_months_between(): assert months_between("2020-11", "2021-02") == ["2020-11", "2020-12", "2021-01", "2021-02"]
