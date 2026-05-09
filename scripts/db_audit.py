"""Audit-22b H1 helper: investigate DB bloat sources."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.core import db

with db.cursor() as c:
    c.execute("SELECT COUNT(*) AS n FROM market_resolutions r "
              "WHERE NOT EXISTS (SELECT 1 FROM fills f WHERE f.market_ticker = r.market_ticker) "
              "AND NOT EXISTS (SELECT 1 FROM orders o WHERE o.market_ticker = r.market_ticker)")
    print(f"orphan market_resolutions: {c.fetchone()['n']:,}")
    c.execute("SELECT MIN(ts) AS lo, MAX(ts) AS hi FROM signals")
    r = c.fetchone()
    print(f"signals: {r['lo']} -> {r['hi']}")
    c.execute("SELECT MIN(ts) AS lo, MAX(ts) AS hi FROM orders")
    r = c.fetchone()
    print(f"orders:  {r['lo']} -> {r['hi']}")
    c.execute("SELECT MIN(settled_ts) AS lo, MAX(settled_ts) AS hi FROM market_resolutions")
    r = c.fetchone()
    print(f"resolutions settled_ts range: {r['lo']} -> {r['hi']}")
    # Per-mode order count
    c.execute("SELECT mode, COUNT(*) AS n FROM orders GROUP BY mode")
    for r in c.fetchall():
        print(f"  orders mode={r['mode']}: {r['n']:,}")
