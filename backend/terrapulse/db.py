"""Persistence for analyses, worker jobs, scene metadata, and sparse-cache indexing.

SQLite by default; PostgreSQL when the target is a ``postgresql://`` URL (see dbconn and DATABASE_URL)."""
from __future__ import annotations
import json, hashlib, datetime as dt, os, time
from contextlib import contextmanager
from pathlib import Path

from . import dbconn

MIGRATIONS = [
"""
CREATE TABLE scene_log(scene_id TEXT PRIMARY KEY, acquired TEXT NOT NULL, red TEXT, nir TEXT, scl TEXT, baseline TEXT, first_seen TEXT NOT NULL);
CREATE TABLE analyses(id TEXT PRIMARY KEY, hash TEXT NOT NULL, geometry TEXT NOT NULL, bbox TEXT NOT NULL, start_year INTEGER NOT NULL, end_year INTEGER NOT NULL,
  status TEXT NOT NULL, stage TEXT, progress TEXT, error TEXT, created TEXT NOT NULL, finished TEXT, signature TEXT,
  export_status TEXT, export_progress TEXT, export_error TEXT);
CREATE INDEX analyses_hash ON analyses(hash, status);
""",
"""
CREATE TABLE processing_jobs(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 4, available_at TEXT NOT NULL, locked_at TEXT, worker_id TEXT,
  last_error TEXT, created TEXT NOT NULL, updated TEXT NOT NULL);
CREATE INDEX processing_jobs_ready ON processing_jobs(status, available_at, created);
CREATE INDEX processing_jobs_worker ON processing_jobs(worker_id, status);
INSERT INTO processing_jobs(id,kind,status,available_at,created,updated)
  SELECT id,'analysis','queued',created,created,created FROM analyses WHERE status IN ('queued','running');
INSERT INTO processing_jobs(id,kind,status,available_at,created,updated)
  SELECT id || '-x','export','queued',created,created,created FROM analyses WHERE export_status IN ('queued','running');
""",
"""
CREATE TABLE cell_products(
  grid_version TEXT NOT NULL, cell_id TEXT NOT NULL, month TEXT NOT NULL, product_hash TEXT NOT NULL,
  status TEXT NOT NULL, storage_path TEXT NOT NULL, covered_pixels INTEGER NOT NULL DEFAULT 0,
  valid_pixels INTEGER, scene_ids TEXT NOT NULL DEFAULT '[]', warnings TEXT NOT NULL DEFAULT '[]',
  processed_at TEXT NOT NULL, seconds REAL,
  PRIMARY KEY(grid_version, cell_id, month, product_hash));
CREATE INDEX cell_products_month ON cell_products(month, product_hash, status);
  CREATE INDEX cell_products_coverage ON cell_products(grid_version, product_hash, status, cell_id, month);
""",
"""
ALTER TABLE processing_jobs ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0;
""",
"""
CREATE TABLE spatial_cells(
  grid_version TEXT NOT NULL, product_hash TEXT NOT NULL, cell_id TEXT NOT NULL,
  cell_x INTEGER NOT NULL, cell_y INTEGER NOT NULL,
  PRIMARY KEY(grid_version, product_hash, cell_id));
CREATE INDEX spatial_cells_lookup ON spatial_cells(grid_version, product_hash, cell_x, cell_y);
""",
"""
ALTER TABLE analyses ADD COLUMN product TEXT NOT NULL DEFAULT 'vegetation';
""",
"""
ALTER TABLE cell_products ADD COLUMN product TEXT NOT NULL DEFAULT 'vegetation';
""",
"""
CREATE TABLE runoff_jobs(
  job_id TEXT PRIMARY KEY, analysis_id TEXT NOT NULL, threshold_km2 REAL NOT NULL,
  FOREIGN KEY(job_id) REFERENCES processing_jobs(id),
  FOREIGN KEY(analysis_id) REFERENCES analyses(id));
""",
"""
ALTER TABLE runoff_jobs RENAME TO runoff_jobs_old;
CREATE TABLE runoff_jobs(
  job_id TEXT PRIMARY KEY, analysis_id TEXT NOT NULL, threshold_km2 REAL,
  FOREIGN KEY(job_id) REFERENCES processing_jobs(id),
  FOREIGN KEY(analysis_id) REFERENCES analyses(id));
INSERT INTO runoff_jobs SELECT job_id,analysis_id,threshold_km2 FROM runoff_jobs_old;
DROP TABLE runoff_jobs_old;
""",
"""
CREATE TABLE analysis_batches(
  id TEXT PRIMARY KEY, geometry TEXT NOT NULL, start_year INTEGER NOT NULL, end_year INTEGER NOT NULL,
  step INTEGER NOT NULL DEFAULT 0, terrain_id TEXT, runoff_id TEXT, vegetation_id TEXT, water_id TEXT,
  errors TEXT NOT NULL DEFAULT '[]',
  FOREIGN KEY(id) REFERENCES processing_jobs(id));
""",
"""
ALTER TABLE analysis_batches ADD COLUMN run_id TEXT;
""",
"""
ALTER TABLE analysis_batches ADD COLUMN area_profile_id TEXT;
""",
"""
ALTER TABLE analysis_batches ADD COLUMN sequence_version INTEGER NOT NULL DEFAULT 1;
""",
"""
ALTER TABLE processing_jobs ADD COLUMN stage TEXT;
UPDATE processing_jobs SET stage=(SELECT product FROM analyses WHERE analyses.id=processing_jobs.id)
  WHERE kind='analysis';
UPDATE processing_jobs SET stage='runoff' WHERE kind='runoff';
UPDATE processing_jobs SET stage='export' WHERE kind='export';
""",
"""
ALTER TABLE analysis_batches ADD COLUMN selected_analyses TEXT NOT NULL DEFAULT '["area_profile","terrain","vegetation","water","groundwater"]';
UPDATE processing_jobs SET stage=(SELECT product FROM analyses WHERE analyses.id=processing_jobs.id)
  WHERE kind='analysis' AND stage IS NULL;
UPDATE processing_jobs SET stage='runoff' WHERE kind='runoff' AND stage IS NULL;
UPDATE processing_jobs SET stage='export' WHERE kind='export' AND stage IS NULL;
""",
]

# PostgreSQL starts from the schema MIGRATIONS ends with, instead of replaying them (several rebuild tables in
# SQLite-only ways). A migration added to MIGRATIONS needs its PostgreSQL form appended to PG_MIGRATIONS.
PG_BASELINE_VERSION = 15
PG_BASELINE = """
CREATE TABLE scene_log(scene_id TEXT PRIMARY KEY, acquired TEXT NOT NULL, red TEXT, nir TEXT, scl TEXT, baseline TEXT, first_seen TEXT NOT NULL);
CREATE TABLE analyses(id TEXT PRIMARY KEY, hash TEXT NOT NULL, geometry TEXT NOT NULL, bbox TEXT NOT NULL, start_year INTEGER NOT NULL, end_year INTEGER NOT NULL,
  status TEXT NOT NULL, stage TEXT, progress TEXT, error TEXT, created TEXT NOT NULL, finished TEXT, signature TEXT,
  export_status TEXT, export_progress TEXT, export_error TEXT, product TEXT NOT NULL DEFAULT 'vegetation');
CREATE INDEX analyses_hash ON analyses(hash, status);
CREATE TABLE processing_jobs(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 4, available_at TEXT NOT NULL, locked_at TEXT, worker_id TEXT,
  last_error TEXT, created TEXT NOT NULL, updated TEXT NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0, stage TEXT);
CREATE INDEX processing_jobs_ready ON processing_jobs(status, available_at, created);
CREATE INDEX processing_jobs_worker ON processing_jobs(worker_id, status);
CREATE TABLE cell_products(
  grid_version TEXT NOT NULL, cell_id TEXT NOT NULL, month TEXT NOT NULL, product_hash TEXT NOT NULL,
  status TEXT NOT NULL, storage_path TEXT NOT NULL, covered_pixels INTEGER NOT NULL DEFAULT 0,
  valid_pixels INTEGER, scene_ids TEXT NOT NULL DEFAULT '[]', warnings TEXT NOT NULL DEFAULT '[]',
  processed_at TEXT NOT NULL, seconds DOUBLE PRECISION, product TEXT NOT NULL DEFAULT 'vegetation',
  PRIMARY KEY(grid_version, cell_id, month, product_hash));
CREATE INDEX cell_products_month ON cell_products(month, product_hash, status);
CREATE INDEX cell_products_coverage ON cell_products(grid_version, product_hash, status, cell_id, month);
CREATE TABLE spatial_cells(
  grid_version TEXT NOT NULL, product_hash TEXT NOT NULL, cell_id TEXT NOT NULL,
  cell_x INTEGER NOT NULL, cell_y INTEGER NOT NULL,
  PRIMARY KEY(grid_version, product_hash, cell_id));
CREATE INDEX spatial_cells_lookup ON spatial_cells(grid_version, product_hash, cell_x, cell_y);
CREATE TABLE runoff_jobs(
  job_id TEXT PRIMARY KEY, analysis_id TEXT NOT NULL, threshold_km2 DOUBLE PRECISION,
  FOREIGN KEY(job_id) REFERENCES processing_jobs(id),
  FOREIGN KEY(analysis_id) REFERENCES analyses(id));
CREATE TABLE analysis_batches(
  id TEXT PRIMARY KEY, geometry TEXT NOT NULL, start_year INTEGER NOT NULL, end_year INTEGER NOT NULL,
  step INTEGER NOT NULL DEFAULT 0, terrain_id TEXT, runoff_id TEXT, vegetation_id TEXT, water_id TEXT,
  errors TEXT NOT NULL DEFAULT '[]', run_id TEXT, area_profile_id TEXT, sequence_version INTEGER NOT NULL DEFAULT 1,
  selected_analyses TEXT NOT NULL DEFAULT '["area_profile","terrain","vegetation","water","groundwater"]',
  FOREIGN KEY(id) REFERENCES processing_jobs(id));
"""
PG_MIGRATIONS: list[str] = []   # PG_MIGRATIONS[i] is MIGRATIONS[PG_BASELINE_VERSION + i] for PostgreSQL
assert len(MIGRATIONS) == PG_BASELINE_VERSION + len(PG_MIGRATIONS), "add the PostgreSQL form of the new migration to PG_MIGRATIONS"
# Indexes only affect speed, so they are added without a schema version: older code can still open the database.
EXTRA_INDEXES = (
    "CREATE INDEX IF NOT EXISTS cell_products_processed ON cell_products(processed_at)",
    "CREATE INDEX IF NOT EXISTS cell_products_years ON cell_products(grid_version, product, cell_id, month, status, valid_pixels)",
)

def now() -> str: return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")
def hash_json(o) -> str: return hashlib.sha256(json.dumps(o, sort_keys=True, default=str).encode()).hexdigest()[:16]

class DB:
    """``target`` is the SQLite file or a PostgreSQL URL (Settings.database). ``wake_path``, if given, is touched
    whenever a job is queued, so an idle worker notices at once without asking the database (see worker.py)."""
    def __init__(self, target, wake_path=None):
        self.target = target if dbconn.is_postgres(target) else str(target)
        self.postgres = dbconn.is_postgres(target)
        self.path = None if self.postgres else self.target   # the SQLite file, for code that copies or inspects it
        self.wake_path = Path(wake_path) if wake_path else None
        self.migrate()
    def describe(self): return dbconn.describe(self.target)
    def conn(self, autocommit=False):
        c = dbconn.connect(self.target, autocommit=autocommit)
        if c.sqlite: c.execute("PRAGMA foreign_keys=ON"); c.execute("PRAGMA journal_mode=WAL")
        return c
    @contextmanager
    def tx(self):
        """One write transaction at a time, as SQLite's BEGIN IMMEDIATE gives (an advisory lock on PostgreSQL)."""
        c = dbconn.retry_on_lost_connection(self._begin_write, what="write transaction")
        try:
            yield c; c.commit()
        except BaseException:
            try: c.rollback()
            except dbconn.DB_ERRORS:
                if c.sqlite: raise
                # The connection itself dropped: the server has already discarded the transaction.
            raise
        finally: c.close()
    def _begin_write(self):
        # Opening the transaction is the step a stale pooled connection fails on, before any write is sent,
        # so tx() can safely retry it on a fresh connection.
        c = self.conn()
        try:
            if c.sqlite: c.execute("BEGIN IMMEDIATE")
            else: c.lock(dbconn.WRITE_LOCK_KEY)
            return c
        except BaseException:
            c.close(); raise
    def q(self, sql, args=()):
        def read():
            c = self.conn(autocommit=True)
            try: return [dict(r) for r in c.execute(sql, args).fetchall()]
            finally: c.close()
        return dbconn.retry_on_lost_connection(read, what="query")
    def wake_worker(self):
        if self.wake_path is None: return
        try: self.wake_path.write_text(str(time.time_ns()), encoding="ascii")
        except OSError: pass   # the worker still finds the job at its next idle check
    def migrate(self):
        if self.postgres: return self._migrate_postgres()
        c = self.conn()
        try:
            v = c.execute("PRAGMA user_version").fetchone()[0]
            if v > len(MIGRATIONS): raise RuntimeError(f"database schema v{v} is newer than this software")
            for i in range(v, len(MIGRATIONS)): c.executescript("BEGIN;" + MIGRATIONS[i] + f"PRAGMA user_version={i+1};COMMIT;")
            for sql in EXTRA_INDEXES: c.execute(sql)
            if v < 5:
                for row in c.execute("SELECT DISTINCT grid_version,product_hash,cell_id FROM cell_products").fetchall():
                    try:
                        _, cell_x, cell_y = row["cell_id"].rsplit("_", 2)
                        c.execute("INSERT OR IGNORE INTO spatial_cells VALUES(?,?,?,?,?)",
                                  (row["grid_version"], row["product_hash"], row["cell_id"], int(cell_x), int(cell_y)))
                    except (ValueError, AttributeError):
                        continue
        finally: c.close()

    def _migrate_postgres(self):
        with dbconn.connect(self.target) as c:
            c.lock(dbconn.SCHEMA_LOCK_KEY)
            c.execute("CREATE TABLE IF NOT EXISTS schema_version(version INTEGER NOT NULL)")
            row = c.execute("SELECT version FROM schema_version").fetchone()
            v = row[0] if row else 0
            if v > len(MIGRATIONS): raise RuntimeError(f"database schema v{v} is newer than this software")
            if v == 0:
                c.executescript(PG_BASELINE)
                v = PG_BASELINE_VERSION
            elif v < PG_BASELINE_VERSION:
                raise RuntimeError(f"PostgreSQL schema v{v} predates the baseline v{PG_BASELINE_VERSION}")
            for sql in PG_MIGRATIONS[v - PG_BASELINE_VERSION:]:
                c.executescript(sql)
            v = len(MIGRATIONS)
            c.execute("DELETE FROM schema_version")
            c.execute("INSERT INTO schema_version(version) VALUES(?)", (v,))
            for sql in EXTRA_INDEXES: c.execute(sql)

    def log_scenes(self, scenes):
        with self.tx() as c:
            for s in scenes:
                c.execute("INSERT INTO scene_log VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING", (s.id, s.datetime.isoformat(), s.red, s.nir, s.scl, s.baseline, now()))

    # ---- analyses
    def create_analysis(self, aid, h, geometry, bbox, y0, y1, signature, product="vegetation"):
        with self.tx() as c:
            existing = c.execute("SELECT id FROM analyses WHERE hash=? AND signature=? AND status IN ('queued','running') ORDER BY created DESC, id DESC LIMIT 1",
                                 (h, signature)).fetchone()
            if existing: return existing["id"]
            c.execute("INSERT INTO analyses(id,hash,geometry,bbox,start_year,end_year,status,stage,created,signature,product) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (aid, h, json.dumps(geometry), json.dumps(bbox), y0, y1, "queued", "queued", now(), signature, product))
            c.execute("INSERT INTO processing_jobs(id,kind,status,available_at,created,updated,stage) VALUES(?,'analysis','queued',?,?,?,?)",
                      (aid, now(), now(), now(), product))
        self.wake_worker()
        return aid
    def get_analysis(self, aid):
        r = self.q("SELECT * FROM analyses WHERE id=?", (aid,)); return r[0] if r else None
    def update_analysis(self, aid, **kw):
        for k in ("progress", "export_progress"):
            if k in kw and not isinstance(kw[k], str): kw[k] = json.dumps(kw[k])
        with self.tx() as c: c.execute(f"UPDATE analyses SET {','.join(k+'=?' for k in kw)} WHERE id=?", (*kw.values(), aid))
    def find_analysis(self, h, signature):
        r = self.q("SELECT * FROM analyses WHERE hash=? AND signature=? AND status IN ('completed','queued','running') ORDER BY created DESC, id DESC LIMIT 1", (h, signature)); return r[0] if r else None

    def enqueue_job(self, job_id, kind, max_attempts=4):
        stamp = now()
        with self.tx() as c:
            c.execute("INSERT INTO processing_jobs(id,kind,status,max_attempts,available_at,created,updated,stage) "
                      "VALUES(?,?,'queued',?,?,?,?,CASE WHEN ?='analysis' THEN (SELECT product FROM analyses WHERE id=?) ELSE ? END) "
                      "ON CONFLICT(id) DO UPDATE SET status='queued',attempts=0,max_attempts=excluded.max_attempts,available_at=excluded.available_at,locked_at=NULL,worker_id=NULL,last_error=NULL,updated=excluded.updated,stage=excluded.stage "
                      "WHERE processing_jobs.status!='running'", (job_id, kind, max_attempts, stamp, stamp, stamp, kind, job_id, kind))
        self.wake_worker()

    def enqueue_runoff(self, job_id, analysis_id, threshold_km2, result_exists):
        stamp = now()
        with self.tx() as c:
            row = c.execute("SELECT status FROM processing_jobs WHERE id=?", (job_id,)).fetchone()
            if row and (row["status"] in ("queued", "running") or
                        (row["status"] == "completed" and result_exists)):
                return
            c.execute(
                "INSERT INTO processing_jobs(id,kind,status,available_at,created,updated,stage) "
                "VALUES(?,'runoff','queued',?,?,?,'runoff') ON CONFLICT(id) DO UPDATE SET "
                "status='queued',attempts=0,available_at=excluded.available_at,locked_at=NULL,"
                "worker_id=NULL,last_error=NULL,cancel_requested=0,updated=excluded.updated",
                (job_id, stamp, stamp, stamp),
            )
            c.execute(
                "INSERT INTO runoff_jobs(job_id,analysis_id,threshold_km2) VALUES(?,?,?) "
                "ON CONFLICT(job_id) DO UPDATE SET analysis_id=excluded.analysis_id,threshold_km2=excluded.threshold_km2",
                (job_id, analysis_id, threshold_km2),
            )
        self.wake_worker()

    def create_analysis_batch(self, batch_id, geometry, y0, y1, run_id=None, selected_analyses=None):
        stamp = now()
        with self.tx() as c:
            c.execute("INSERT INTO processing_jobs(id,kind,status,available_at,created,updated) VALUES(?,'batch','queued',?,?,?)",
                      (batch_id, stamp, stamp, stamp))
            c.execute("INSERT INTO analysis_batches(id,geometry,start_year,end_year,run_id,sequence_version,selected_analyses) VALUES(?,?,?,?,?,3,?)",
                      (batch_id, json.dumps(geometry), y0, y1, run_id, json.dumps(selected_analyses if selected_analyses is not None
                       else ["area_profile", "terrain", "vegetation", "water", "groundwater"])))
        self.wake_worker()

    def analysis_batch(self, batch_id):
        rows = self.q(
            "SELECT b.*,j.status,j.last_error FROM analysis_batches b "
            "JOIN processing_jobs j ON j.id=b.id WHERE b.id=?", (batch_id,)
        )
        return rows[0] if rows else None

    def update_analysis_batch(self, batch_id, **values):
        if "errors" in values:
            values["errors"] = json.dumps(values["errors"])
        with self.tx() as c:
            c.execute(f"UPDATE analysis_batches SET {','.join(k+'=?' for k in values)} WHERE id=?",
                      (*values.values(), batch_id))

    def update_job_stage(self, job_id, stage):
        with self.tx() as c:
            c.execute("UPDATE processing_jobs SET stage=?,updated=? WHERE id=?",
                      (stage, now(), job_id))

    def runoff_job(self, job_id):
        rows = self.q(
            "SELECT r.analysis_id,r.threshold_km2,j.status,j.last_error "
            "FROM runoff_jobs r JOIN processing_jobs j ON j.id=r.job_id WHERE r.job_id=?", (job_id,)
        )
        return rows[0] if rows else None

    def claim_job(self, worker_id, job_id=None):
        stamp = now()
        with self.tx() as c:
            sql = "SELECT id,kind,attempts,max_attempts FROM processing_jobs WHERE status='queued' AND available_at<=?"
            args = [stamp]
            if job_id is not None: sql += " AND id=?"; args.append(job_id)
            sql += " ORDER BY created LIMIT 1"
            row = c.execute(sql, args).fetchone()
            if not row: return None
            changed = c.execute("UPDATE processing_jobs SET status='running',attempts=attempts+1,locked_at=?,worker_id=?,updated=? WHERE id=? AND status='queued'",
                                (stamp, worker_id, stamp, row['id'])).rowcount
            if changed == 0: return None
            if row['kind'] == 'analysis': c.execute("UPDATE analyses SET status='running',stage='starting' WHERE id=?", (row['id'],))
            elif row['kind'] == 'export': c.execute("UPDATE analyses SET export_status='running' WHERE id=?", (row['id'][:-2],))
            return {**dict(row), 'attempts': row['attempts'] + 1}

    def finish_job(self, job_id, success, error=None, retry_delay=0, retryable=True):
        stamp = now()
        with self.tx() as c:
            row = c.execute("SELECT kind,attempts,max_attempts,cancel_requested FROM processing_jobs WHERE id=?", (job_id,)).fetchone()
            if not row: return
            cancelled = bool(row["cancel_requested"])
            retry = not cancelled and not success and retryable and row['attempts'] < row['max_attempts']
            state = 'cancelled' if cancelled else ('completed' if success else ('queued' if retry else 'failed'))
            available = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=retry_delay)).isoformat(timespec='microseconds') if retry else stamp
            c.execute("UPDATE processing_jobs SET status=?,available_at=?,locked_at=NULL,worker_id=NULL,last_error=?,updated=? WHERE id=?",
                      (state, available, "Cancelled from terminal." if cancelled else error, stamp, job_id))
            if row['kind'] == 'analysis':
                status = 'interrupted' if cancelled else ('completed' if success else ('queued' if retry else 'failed'))
                stage = 'cancelled' if cancelled else ('done' if success else ('retrying' if retry else 'failed'))
                final_error = "Cancelled from terminal." if cancelled else error
                c.execute("UPDATE analyses SET status=?,stage=?,error=?,finished=? WHERE id=?",
                          (status, stage, final_error, stamp if (cancelled or not retry) else None, job_id))
            elif row['kind'] == 'export':
                status = 'failed' if cancelled else ('ready' if success else ('queued' if retry else 'failed'))
                final_error = "Cancelled from terminal." if cancelled else error
                c.execute("UPDATE analyses SET export_status=?,export_error=? WHERE id=?", (status, final_error, job_id[:-2]))

    def job(self, job_id):
        rows = self.q("SELECT * FROM processing_jobs WHERE id=?", (job_id,)); return rows[0] if rows else None

    def list_jobs(self, statuses=None):
        sql = "SELECT id,kind,stage,status,attempts,max_attempts,created,updated,last_error,cancel_requested FROM processing_jobs"
        args = ()
        if statuses:
            sql += " WHERE status IN (" + ",".join("?" for _ in statuses) + ")"
            args = tuple(statuses)
        return self.q(sql + " ORDER BY created,id", args)

    def cancel_job(self, job_id):
        stamp = now(); message = "Cancelled from terminal."
        with self.tx() as c:
            row = c.execute("SELECT id,kind,status FROM processing_jobs WHERE id=?", (job_id,)).fetchone()
            if not row: return "not_found"
            if row["status"] == "running":
                c.execute("UPDATE processing_jobs SET cancel_requested=1,last_error=?,updated=? WHERE id=? AND status='running'",
                          (message, stamp, job_id))
                return "cancel_requested"
            if row["status"] != "queued": return row["status"]
            c.execute("UPDATE processing_jobs SET status='cancelled',locked_at=NULL,worker_id=NULL,last_error=?,updated=? WHERE id=? AND status='queued'",
                      (message, stamp, job_id))
            if row["kind"] == "analysis":
                c.execute("UPDATE analyses SET status='interrupted',stage='cancelled',error=?,finished=? WHERE id=? AND status='queued'",
                          (message, stamp, job_id))
            elif row["kind"] == "export":
                c.execute("UPDATE analyses SET export_status='failed',export_error=? WHERE id=? AND export_status='queued'",
                          (message, job_id[:-2]))
            return "cancelled"

    def cancel_all_jobs(self):
        stamp = now(); message = "Cancelled from terminal."
        with self.tx() as c:
            rows = c.execute("SELECT id,kind,status FROM processing_jobs WHERE status IN ('queued','running')").fetchall()
            queued = [r for r in rows if r["status"] == "queued"]
            running = [r for r in rows if r["status"] == "running"]
            c.execute("UPDATE processing_jobs SET status='cancelled',locked_at=NULL,worker_id=NULL,last_error=?,updated=? WHERE status='queued'",
                      (message, stamp))
            c.execute("UPDATE processing_jobs SET cancel_requested=1,last_error=?,updated=? WHERE status='running'",
                      (message, stamp))
            for row in queued:
                self._set_cancelled_analysis(c, row["kind"], row["id"], message, stamp)
            return {"cancelled": len(queued), "requested": len(running),
                    "cancelled_batches": [row["id"] for row in queued if row["kind"] == "batch"]}

    @staticmethod
    def _set_cancelled_analysis(connection, kind, job_id, message, stamp):
        if kind == "analysis":
            connection.execute("UPDATE analyses SET status='interrupted',stage='cancelled',error=?,finished=? WHERE id=? AND status='queued'",
                               (message, stamp, job_id))
        elif kind == "export":
            connection.execute("UPDATE analyses SET export_status='failed',export_error=? WHERE id=? AND export_status='queued'",
                               (message, job_id[:-2]))

    def cancellation_requested(self, job_id):
        rows = self.q("SELECT cancel_requested FROM processing_jobs WHERE id=?", (job_id,))
        return bool(rows and rows[0]["cancel_requested"])

    def cancel_groundwater(self, run_id):
        with self.tx() as c:
            cursor = c.execute(
                "UPDATE processing_jobs SET cancel_requested=1 WHERE id IN "
                "(SELECT id FROM analysis_batches WHERE run_id=?)", (run_id,))
            return cursor.rowcount > 0

    def groundwater_cancelled(self, run_id):
        rows = self.q(
            "SELECT j.cancel_requested, j.status FROM processing_jobs j "
            "JOIN analysis_batches b ON b.id=j.id WHERE b.run_id=?", (run_id,))
        return bool(rows and (rows[0]["cancel_requested"] or rows[0]["status"] == "cancelled"))

    def get_cell_product(self, grid_version, cell_id, month, product_hash):
        rows = self.q("SELECT * FROM cell_products WHERE grid_version=? AND cell_id=? AND month=? AND product_hash=?",
                      (grid_version, cell_id, month, product_hash))
        return rows[0] if rows else None

    def put_cell_product(self, grid_version, cell_id, month, product_hash, status, storage_path,
                         covered_pixels, valid_pixels, scene_ids, warnings, seconds, product="vegetation"):
        self.put_cell_products(grid_version, month, product_hash, [{
            "cell_id": cell_id, "status": status, "storage_path": storage_path, "covered_pixels": covered_pixels,
            "valid_pixels": valid_pixels, "scene_ids": scene_ids, "warnings": warnings, "seconds": seconds}], product)

    def put_cell_products(self, grid_version, month, product_hash, records, product="vegetation"):
        """Index one month's cells in a single transaction (two batched statements, not two per cell)."""
        stamp, products, cells = now(), [], []
        for record in records:
            cell_id = record["cell_id"]
            products.append((grid_version, cell_id, month, product_hash, record["status"], str(record["storage_path"]),
                             int(record["covered_pixels"]), record["valid_pixels"], json.dumps(record["scene_ids"]),
                             json.dumps(record["warnings"]), stamp, record["seconds"], product))
            try:
                _, cell_x, cell_y = cell_id.rsplit("_", 2)
                cells.append((grid_version, product_hash, cell_id, int(cell_x), int(cell_y)))
            except (ValueError, AttributeError):
                pass
        if not products: return
        with self.tx() as c:
            c.executemany("INSERT INTO cell_products(grid_version,cell_id,month,product_hash,status,storage_path,covered_pixels,valid_pixels,scene_ids,warnings,processed_at,seconds,product) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
                          "ON CONFLICT(grid_version,cell_id,month,product_hash) DO UPDATE SET status=excluded.status,storage_path=excluded.storage_path,covered_pixels=excluded.covered_pixels,valid_pixels=excluded.valid_pixels,scene_ids=excluded.scene_ids,warnings=excluded.warnings,processed_at=excluded.processed_at,seconds=excluded.seconds,product=excluded.product",
                          products)
            if cells:
                c.executemany("INSERT INTO spatial_cells VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING", cells)

    def cached_cells_in_window(self, grid_version, product_hash, month, x0, x1, y0, y1):
        """Return cached cell coordinates intersecting a grid window via the spatial index."""
        return self.q("SELECT DISTINCT s.cell_id,s.cell_x,s.cell_y FROM spatial_cells s "
                      "JOIN cell_products p USING(grid_version,product_hash,cell_id) "
                      "WHERE s.grid_version=? AND s.product_hash=? AND s.cell_x BETWEEN ? AND ? "
                      "AND s.cell_y BETWEEN ? AND ? AND p.month=? ORDER BY s.cell_y,s.cell_x",
                      (grid_version, product_hash, x0, x1, y0, y1, month))

    def list_cell_products(self, product_hash=None):
        sql = "SELECT * FROM cell_products"; args = ()
        if product_hash is not None: sql += " WHERE product_hash=?"; args = (product_hash,)
        return self.q(sql + " ORDER BY month,cell_id", args)

    def cell_products_version(self):
        """Changes whenever a cell-month is added, replaced or removed."""
        row = self.q("SELECT COUNT(*) AS n, MAX(processed_at) AS latest FROM cell_products")[0]
        return row["n"], row["latest"]

    def cell_coverage_years(self, grid_version, product_hash=None, product=None):
        """One row per cached cell/year with valid pixels, optionally across product versions."""
        sql = (
            "SELECT cell_id, CAST(substr(month,1,4) AS INTEGER) AS year, COUNT(DISTINCT month) AS months "
            "FROM cell_products WHERE grid_version=? "
        )
        args = [grid_version]
        if product_hash is not None:
            sql += "AND product_hash=? "
            args.append(product_hash)
        if product is not None:
            sql += "AND product=? "
            args.append(product)
        sql += ("AND status IN ('valid','partial') AND COALESCE(valid_pixels,0)>0 "
                "GROUP BY cell_id, substr(month,1,4) ORDER BY cell_id, year")
        return self.q(sql, tuple(args))

    def cell_product_versions(self, grid_version, cell_ids, first_month, last_month, product_hash, provenance=False):
        """Cached cell-months for these cells and months; provenance adds each one's scene IDs and warnings."""
        extra = ",scene_ids,warnings" if provenance else ""
        results = []
        for offset in range(0, len(cell_ids), 400):
            batch = cell_ids[offset:offset+400]
            if not batch: continue
            marks = ",".join("?" for _ in batch)
            results.extend(self.q(f"SELECT cell_id,month,status,storage_path,covered_pixels,valid_pixels,processed_at{extra} FROM cell_products "
                f"WHERE grid_version=? AND product_hash=? AND cell_id IN ({marks}) AND month BETWEEN ? AND ? ORDER BY month,cell_id",
                (grid_version, product_hash, *batch, first_month, last_month)))
        return results

    def recover_abandoned_jobs(self):
        stamp = now()
        with self.tx() as c:
            cancelled = c.execute("SELECT id,kind FROM processing_jobs WHERE status='running' AND cancel_requested=1").fetchall()
            c.execute("UPDATE processing_jobs SET status='cancelled',locked_at=NULL,worker_id=NULL,last_error='Cancelled from terminal.',updated=? WHERE status='running' AND cancel_requested=1", (stamp,))
            for row in cancelled:
                if row["kind"] == "analysis":
                    c.execute("UPDATE analyses SET status='interrupted',stage='cancelled',error='Cancelled from terminal.',finished=? WHERE id=? AND status='running'", (stamp, row["id"]))
                elif row["kind"] == "export":
                    c.execute("UPDATE analyses SET export_status='failed',export_error='Cancelled from terminal.' WHERE id=? AND export_status='running'", (row["id"][:-2],))
            c.execute("UPDATE processing_jobs SET status='queued',locked_at=NULL,worker_id=NULL,available_at=?,updated=? WHERE status='running' AND cancel_requested=0", (stamp, stamp))
            c.execute("UPDATE analyses SET status='queued',stage='queued',error=NULL WHERE status='running' AND id IN (SELECT id FROM processing_jobs WHERE status='queued' AND kind='analysis')")
            c.execute("UPDATE analyses SET export_status='queued',export_error=NULL WHERE export_status='running' AND id IN (SELECT substr(id,1,length(id)-2) FROM processing_jobs WHERE status='queued' AND kind='export')")
