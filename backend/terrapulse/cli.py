"""Application log setup shared by the API and background worker."""
import logging
from logging.handlers import RotatingFileHandler

def setup_logging(S):
    S.ensure_dirs(); root = logging.getLogger("terrapulse")
    if not any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        fh = RotatingFileHandler(S.logs_dir / "terrapulse.log", maxBytes=5_000_000, backupCount=3, encoding="utf8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")); root.addHandler(fh); root.setLevel(logging.INFO)
