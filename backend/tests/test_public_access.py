import base64

import pytest
from fastapi.testclient import TestClient

from terrapulse.api import create_app
from helpers import make_settings

CODE, ADMIN = "viewer-code-123", "admin-code-456"


def basic(code=CODE, user="guest"):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{code}".encode()).decode()}


@pytest.fixture
def public(tmp_path, monkeypatch):
    monkeypatch.setenv("TERRAPULSE_PUBLIC_MODE", "1")
    monkeypatch.setenv("TERRAPULSE_ACCESS_CODE", CODE)
    monkeypatch.setenv("TERRAPULSE_ADMIN_CODE", ADMIN)
    app = create_app(make_settings(tmp_path))
    return TestClient(app), app


def test_local_mode_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.delenv("TERRAPULSE_PUBLIC_MODE", raising=False)
    client = TestClient(create_app(make_settings(tmp_path)))
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/docs").status_code == 200
    assert "x-frame-options" not in client.get("/api/health").headers


def test_public_mode_fails_closed_without_access_code(tmp_path, monkeypatch):
    monkeypatch.setenv("TERRAPULSE_PUBLIC_MODE", "1")
    monkeypatch.delenv("TERRAPULSE_ACCESS_CODE", raising=False)
    with pytest.raises(RuntimeError, match="ACCESS_CODE"):
        TestClient(create_app(make_settings(tmp_path))).get("/api/health")


def test_requires_access_code(public):
    client, _ = public
    response = client.get("/api/health")
    assert response.status_code == 401 and "Basic" in response.headers["www-authenticate"]
    assert client.get("/api/health", headers=basic("wrong-code-000")).status_code == 401
    assert client.get("/api/health", headers={"Authorization": "Basic !!notbase64"}).status_code == 401
    assert client.get("/api/health", headers=basic()).status_code == 200
    assert client.get("/api/config", headers=basic()).status_code == 200


def test_security_headers_and_hidden_endpoints(public):
    client, _ = public
    ok = client.get("/api/health", headers=basic())
    assert ok.headers["x-content-type-options"] == "nosniff" and ok.headers["x-frame-options"] == "DENY"
    for path in ("/api/docs", "/api/redoc", "/api/openapi.json", "/api/health/gee"):
        assert client.get(path, headers=basic()).status_code == 404, path


def test_admin_endpoints_need_admin_code(public):
    client, app = public
    assert client.get("/api/analyses", headers=basic()).status_code == 404
    assert client.get("/api/analyses", headers={**basic(), "X-TerraPulse-Admin": ADMIN}).status_code == 200
    assert client.get("/api/analyses", headers={**basic(), "X-TerraPulse-Admin": CODE}).status_code == 404
    body = {"geometry": {"type": "Point", "coordinates": [0, 0]}, "start_year": 2020, "end_year": 2020}
    assert client.post("/api/water/cache", json=body, headers=basic()).status_code == 404


def test_viewers_cannot_cancel_everyones_jobs(public):
    client, app = public
    job = app.state.db.cancel_all_jobs
    calls = []
    app.state.db.cancel_all_jobs = lambda: calls.append(1) or job()
    assert client.post("/api/jobs/cancel-all", json={}, headers=basic()).json() == {"cancelled": 0, "requested": 0}
    assert not calls
    assert client.post("/api/jobs/cancel-all", json={}, headers={**basic(), "X-TerraPulse-Admin": ADMIN}).status_code == 200
    assert calls


def test_oversized_upload_is_rejected_before_parsing(public):
    client, _ = public
    response = client.post("/api/aoi/upload", files={"file": ("big.geojson", b"x" * 7_000_000)}, headers=basic())
    assert response.status_code == 413


def test_repeated_failures_are_rate_limited(public):
    client, _ = public
    for _ in range(10):
        assert client.get("/api/health", headers=basic("wrong-code-000")).status_code == 401
    assert client.get("/api/health", headers=basic("wrong-code-000")).status_code == 429
    assert client.get("/api/health", headers=basic()).status_code == 429


def test_admin_code_must_differ_from_access_code(tmp_path, monkeypatch):
    monkeypatch.setenv("TERRAPULSE_PUBLIC_MODE", "1")
    monkeypatch.setenv("TERRAPULSE_ACCESS_CODE", CODE)
    monkeypatch.setenv("TERRAPULSE_ADMIN_CODE", CODE)
    with pytest.raises(RuntimeError, match="differ"):
        TestClient(create_app(make_settings(tmp_path))).get("/api/health")
