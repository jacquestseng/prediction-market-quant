import sqlite3, json
c = sqlite3.connect('db/pmq.sqlite')
c.row_factory = sqlite3.Row
print("=== a recent pm_trade raw_json (the REAL trade message structure) ===")
r = c.execute("SELECT market_slug, price, size, taker_side, raw_json FROM pm_trades ORDER BY id DESC LIMIT 1").fetchone()
print("stored market_slug:", repr(r['market_slug']), "price:", repr(r['price']), "size:", repr(r['size']), "taker_side:", repr(r['taker_side']))
try:
    raw = json.loads(r['raw_json'] or '{}')
    print("raw_json keys:", list(raw.keys()))
    print(json.dumps(raw, indent=2)[:900])
except Exception as e:
    print("raw parse err:", e, "| raw:", str(r['raw_json'])[:300])
c.close()
