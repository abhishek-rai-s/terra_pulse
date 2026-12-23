"""python -m terrapulse.inspect_cli -- inspect cached products, jobs, and analyses."""
from .settings import load
from .db import DB


def size(p):
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0


def main():
    settings = load()
    db = DB(settings.database, wake_path=settings.worker_wake_path)
    products = db.list_cell_products(settings.store_hash)
    jobs = db.list_jobs()
    analyses = db.q("SELECT COUNT(*) AS n FROM analyses")[0]["n"]
    print(f"data dir : {settings.data_dir}\nstore hash: {settings.store_hash}   crs {settings.grid.crs}   pixel {settings.grid.pixel_size}")
    for folder in ("database", "store", "analyses", "logs"):
        print(f"  {folder:9s} {size(settings.data_dir / folder) / 1e6:10.1f} MB")
    print(f"\ncached cells: {len({item['cell_id'] for item in products})}")
    print(f"cached cell-month products: {len(products)}")
    print(f"failed cell-month products: {sum(item['status'] == 'failed' for item in products)}")
    print(f"analyses: {analyses}")
    print(f"queued/running jobs: {sum(item['status'] in ('queued', 'running') for item in jobs)}")


if __name__ == "__main__": main()
