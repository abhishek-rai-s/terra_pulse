from argparse import Namespace

from terrapulse.clean import _targets
from terrapulse.settings import load


def test_clean_never_selects_results_store_database_or_tiles(tmp_path):
    S = load(overrides={"paths": {"data_dir": str(tmp_path / "data"), "cache_dir": str(tmp_path / "cache"),
                                  "run_logs_dir": str(tmp_path / "run_logs")}})
    keep = [S.db_path, S.data_dir / "store" / "veg" / "0.zarr" / "zarr.json",
            S.analyses_dir / "a1" / "result.json", S.analyses_dir / "a1" / "rasters" / "dem.tif",
            S.analyses_dir / "a1" / "crop_intensity" / "b1" / "rasters" / "crop_intensity_2026.tif",
            S.data_dir / "boundaries" / "tiles" / "india-admin.pmtiles"]
    removable = {"tmp": S.tmp_dir / "gee-month-1.tif", "pdf": S.data_dir / "reports" / "k.pdf",
                 "zip": S.analyses_dir / "a1" / "terrapulse_a1_2017-2026.zip",
                 "pickle": S.cache_dir / "soil_aquifer" / "soil-projected-x.pkl",
                 "tiles-cache": S.data_dir / "boundaries" / "cache" / "villages-x.pmtiles"}
    for path in [*keep, *removable.values()]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")

    default = Namespace(exports=False, repair_cache=False, boundary_build_cache=False, run_logs_older_than=None)
    everything = Namespace(exports=True, repair_cache=True, boundary_build_cache=True, run_logs_older_than=0)
    selected_default = {p.resolve() for p in _targets(default, S)}
    selected_all = {p.resolve() for p in _targets(everything, S)}

    assert {removable["tmp"].resolve(), removable["pdf"].resolve()} <= selected_default
    assert removable["zip"].resolve() not in selected_default  # exports are opt-in
    for path in keep:
        assert not any(path.resolve() == s or s in path.resolve().parents for s in selected_all), path
    assert removable["zip"].resolve() in selected_all
    assert (S.cache_dir / "soil_aquifer").resolve() in selected_all
    assert (S.data_dir / "boundaries" / "cache").resolve() in selected_all
