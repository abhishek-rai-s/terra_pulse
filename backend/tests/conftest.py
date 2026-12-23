import os

from terrapulse import _projenv
_projenv.sanitize()

# settings.toml no longer carries a Cloud project ID (it comes from .env / the environment). Tests never call
# Earth Engine, so give them a placeholder that also keeps them from picking up a developer's real project.
os.environ["GEE_PROJECT_ID"] = "test-project"
for _name in ("DATA_DIR", "CACHE_DIR", "RUN_LOGS_DIR"):  # tests choose their own folders
    os.environ.pop(_name, None)

# Tests use their own SQLite files, never the DATABASE_URL in a developer's .env (settings.load() only fills
# variables that are unset, so an empty value here wins). To run the suite against PostgreSQL instead, set
# TERRAPULSE_TEST_DATABASE_URL to a direct (non-pooled) URL of a database you can scratch, e.g. a Neon dev branch:
# everything then runs in a throwaway schema, emptied before each test and dropped at the end.
_TEST_PG_URL = os.environ.get("TERRAPULSE_TEST_DATABASE_URL", "").strip()
os.environ["DATABASE_URL"] = ""

if _TEST_PG_URL:
    import uuid
    from urllib.parse import quote

    import psycopg
    import pytest

    from terrapulse import dbconn

    # Like the SQLite files under each test's tmp_path, every test gets a schema no earlier test used: after each
    # test DATABASE_URL moves to a new, empty schema. A database opened by a module-scoped fixture keeps its own
    # schema for the whole module. All of them are dropped at the end of the run.
    _SCHEMAS: list[str] = []
    _SEP = "&" if "?" in _TEST_PG_URL else "?"

    def _use_new_schema():
        name = "pytest_" + uuid.uuid4().hex[:10]
        with psycopg.connect(_TEST_PG_URL, autocommit=True) as connection:
            connection.execute(f"CREATE SCHEMA {name}")
        _SCHEMAS.append(name)
        os.environ["DATABASE_URL"] = f"{_TEST_PG_URL}{_SEP}options={quote('-csearch_path=' + name)}"

    @pytest.fixture(scope="session", autouse=True)
    def _postgres_schemas():
        _use_new_schema()
        try:
            yield
        finally:
            dbconn.close_pools()
            with psycopg.connect(_TEST_PG_URL, autocommit=True) as connection:
                for name in _SCHEMAS:
                    connection.execute(f"DROP SCHEMA IF EXISTS {name} CASCADE")

    @pytest.fixture(autouse=True)
    def _fresh_postgres_schema_afterwards(_postgres_schemas):
        yield
        _use_new_schema()
