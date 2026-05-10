import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from datetime import datetime, timezone, timedelta
from src.core import db

cut = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
out = []
with db.cursor() as c:
    c.execute("SELECT COUNT(*) AS n FROM signals")
    out.append(f"signals total: {c.fetchone()['n']:,}")
    c.execute("SELECT COUNT(*) AS n FROM signals WHERE ts < ?", (cut,))
    out.append(f"signals >30d old: {c.fetchone()['n']:,}")
    c.execute("SELECT MIN(ts) AS lo, MAX(ts) AS hi FROM signals")
    r = c.fetchone()
    out.append(f"signals range: {r['lo']} -> {r['hi']}")
    c.execute("SELECT status, COUNT(*) AS n FROM orders GROUP BY status")
    for r in c.fetchall():
        out.append(f"orders {r['status']}: {r['n']:,}")
    c.execute("SELECT COUNT(*) AS n FROM market_resolutions")
    out.append(f"resolutions total: {c.fetchone()['n']:,}")

text = "\n".join(out)
Path("scripts/_db_inspect_output.txt").write_text(text + "\n")
print(text)
