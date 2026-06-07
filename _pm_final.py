import sqlite3
c = sqlite3.connect('db/pmq.sqlite')
c.row_factory = sqlite3.Row
print("=== PM order status distribution (all-time) ===")
for r in c.execute("SELECT status, COUNT(*) n FROM orders WHERE venue='polymarket' GROUP BY status ORDER BY n DESC").fetchall():
    print(f"   {r['status']:32} {r['n']}")
print("\nPM orders total:", c.execute("SELECT COUNT(*) n FROM orders WHERE venue='polymarket'").fetchone()['n'])
print("PM orders RESTING (submitted/open):", c.execute("SELECT COUNT(*) n FROM orders WHERE venue='polymarket' AND status IN ('submitted','open')").fetchone()['n'])
print("PM fills:", c.execute("SELECT COUNT(*) n FROM fills WHERE venue='polymarket'").fetchone()['n'])
print("pm_trades:", c.execute("SELECT COUNT(*) n FROM pm_trades").fetchone()['n'])
print("\nmost recent PM orders:")
for r in c.execute("SELECT market_ticker, side, action, limit_price, status, ts FROM orders WHERE venue='polymarket' ORDER BY id DESC LIMIT 8").fetchall():
    print(f"   {str(r['ts'])[11:19]} {r['market_ticker'][:38]:38} {r['side']} {r['action']} @{r['limit_price']} {r['status']}")
c.close()
