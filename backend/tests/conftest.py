import os

from terrapulse import _projenv
_projenv.sanitize()

# settings.toml no longer carries a Cloud project ID (it comes from .env / the environment). Tests never call
# Earth Engine, so give them a placeholder that also keeps them from picking up a developer's real project.
os.environ["GEE_PROJECT_ID"] = "test-project"
for _name in ("DATA_DIR", "CACHE_DIR", "RUN_LOGS_DIR"):  # tests choose their own folders
    os.environ.pop(_name, None)
