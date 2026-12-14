import os
import time

from terrapulse.api import _prune_pdf_cache
from terrapulse.run_logging import RunLogger
from terrapulse.settings import ROOT, load


def test_path_env_overrides_settings_but_not_explicit_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "env-data"))
    monkeypatch.setenv("CACHE_DIR", str(tmp_path / "env-cache"))
    monkeypatch.setenv("RUN_LOGS_DIR", str(tmp_path / "env-logs"))
    S = load()
    assert S.data_dir == tmp_path / "env-data"
    assert S.cache_dir == tmp_path / "env-cache"
    assert S.run_logs_dir == tmp_path / "env-logs"
    assert S.tmp_dir == tmp_path / "env-data" / "tmp"
    explicit = load(overrides={"paths": {"data_dir": str(tmp_path / "explicit")}})
    assert explicit.data_dir == tmp_path / "explicit"  # tests and callers that pass a path keep it


def test_path_defaults_keep_existing_locations(monkeypatch):
    for name in ("DATA_DIR", "CACHE_DIR", "RUN_LOGS_DIR"):
        monkeypatch.delenv(name, raising=False)
    S = load(overrides={"paths": {"data_dir": "data"}})
    assert S.data_dir == ROOT / "data"
    assert S.cache_dir == ROOT / "data" / "cache"
    assert S.run_logs_dir == ROOT / "run_logs"


def test_sweep_tmp_removes_only_stale_leftovers(tmp_path):
    S = load(overrides={"paths": {"data_dir": str(tmp_path)}})
    S.tmp_dir.mkdir(parents=True)
    old_file, old_dir, fresh = S.tmp_dir / "gee-month-old.tif", S.tmp_dir / "terrapulse_download_old", S.tmp_dir / "fresh.zip"
    old_file.write_bytes(b"x"); old_dir.mkdir(); (old_dir / "a.shp").write_bytes(b"x"); fresh.write_bytes(b"x")
    stale = time.time() - 7 * 3600
    for path in (old_file, old_dir):
        os.utime(path, (stale, stale))
    assert S.sweep_tmp() == 2
    assert [p.name for p in S.tmp_dir.iterdir()] == ["fresh.zip"]


def test_prune_pdf_cache_keeps_newest(tmp_path):
    for index in range(5):
        pdf = tmp_path / f"{index}.pdf"
        pdf.write_bytes(b"%PDF")
        os.utime(pdf, (1000 + index, 1000 + index))
    _prune_pdf_cache(tmp_path, keep=2)
    assert sorted(p.name for p in tmp_path.glob("*.pdf")) == ["3.pdf", "4.pdf"]


def test_run_logger_uses_configured_directory(tmp_path):
    assert RunLogger(tmp_path).root == tmp_path / "run_logs"
    assert RunLogger(tmp_path, tmp_path / "elsewhere").root == tmp_path / "elsewhere"
