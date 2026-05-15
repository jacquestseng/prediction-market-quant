"""Post-restart verification — run this any time to confirm audit-25
is live on the running bot.

Usage: venv/Scripts/python.exe scripts/check_audit25_live.py

Reports:
  1. Whether the runner has been restarted since the audit-25 code
     went in (signals after restart show ttr= markers).
  2. Latest FLB signals with the new marker, if any.
  3. Heartbeat freshness (runner alive?).
  4. Latest 5 signals raw rationale (so you can SEE the difference).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

_proj = Path(__file__).resolve().parents[1]
if str(_proj) not in sys.path:
    sys.path.insert(0, str(_proj))

from src.core import db


def main() -> int:
    now = datetime.now(timezone.utc)

    # 1. Heartbeat check
    with db.cursor() as c:
        c.execute("SELECT ts, raw_json FROM heartbeats ORDER BY id DESC LIMIT 1")
        hb = c.fetchone()
    if hb is None:
        print("[FAIL] No heartbeats — bot has never been alive on this DB.")
        return 1
    try:
        hb_ts = datetime.fromisoformat(hb["ts"].replace("Z", "+00:00"))
        if hb_ts.tzinfo is None:
            hb_ts = hb_ts.replace(tzinfo=timezone.utc)
    except Exception:
        hb_ts = None
    if hb_ts is None or (now - hb_ts).total_seconds() > 300:
        secs_ago = "?" if hb_ts is None else f"{int((now - hb_ts).total_seconds())}s ago"
        print(f"[WARN] Heartbeat is STALE — last seen {secs_ago}. Runner may be stopped.")
        print(f"       Run: pmq start")
        return 1
    print(f"[OK]  Heartbeat fresh ({int((now - hb_ts).total_seconds())}s ago)")

    # 2. Audit-25 marker count in last hour
    cutoff_iso = (now - timedelta(hours=1)).isoformat()
    with db.cursor() as c:
        c.execute(
            "SELECT COUNT(*) AS n FROM signals "
            " WHERE module_id='flb_residual' AND rationale LIKE '%ttr=%' "
            "   AND ts > ?",
            (cutoff_iso,),
        )
        n_audit25 = c.fetchone()["n"] or 0
        c.execute(
            "SELECT COUNT(*) AS n FROM signals "
            " WHERE module_id='flb_residual' AND ts > ?",
            (cutoff_iso,),
        )
        n_total = c.fetchone()["n"] or 0

    print(
        f"[INFO] FLB signals in last 1h: {n_total} total, "
        f"{n_audit25} with audit-25 ttr= marker"
    )
    if n_total == 0:
        print(
            "       (No FLB signals in last hour — markets quiet, "
            "or runner just restarted, or universe empty.)"
        )
    elif n_audit25 == 0 and n_total > 0:
        print(
            "[FAIL] FLB is emitting but NO signals carry the ttr= marker."
        )
        print(
            "       The runner is running PRE-audit-25 code. Restart: "
            "pmq stop; pmq start"
        )
        return 1
    elif n_audit25 == n_total:
        print(
            "[OK]  All recent FLB signals carry the audit-25 marker — "
            "the new code is LIVE."
        )
    else:
        print(
            f"[WARN] Mixed: {n_total - n_audit25} pre-audit-25 + "
            f"{n_audit25} post-audit-25. Restart finished mid-window?"
        )

    # 3. Show latest 5 FLB signals with rationale
    with db.cursor() as c:
        c.execute(
            "SELECT ts, market_ticker, rationale FROM signals "
            " WHERE module_id='flb_residual' ORDER BY ts DESC LIMIT 5"
        )
        rows = list(c.fetchall())
    print()
    print("Latest 5 FLB signals:")
    for r in rows:
        rat = (r["rationale"] or "")
        marker = " [AUDIT-25]" if "ttr=" in rat else " [PRE-AUDIT-25]"
        print(f"  {r['ts']:30s} {r['market_ticker'][:25]:25s}{marker}")
        # Trim long rationale for readability
        if len(rat) > 130:
            rat = rat[:130] + "..."
        print(f"    {rat}")
    print()

    # 4. Position multi-entry summary (audit-25 dashboard feature)
    from src.core.positions import list_positions
    live = list_positions(include_closed=False, mode_filter="live")
    multi = [p for p in live if (p.n_entry_prices or 0) > 1]
    print(f"Open positions: {len(live)} live · {len(multi)} multi-entry")
    for p in multi[:5]:
        print(
            f"  {p.market_ticker[:30]:30s}  net={p.net_yes:+d}  "
            f"avg=${float(p.avg_fill_price):.4f}  "
            f"range=${float(p.min_open_price):.4f}-${float(p.max_open_price):.4f}  "
            f"({p.n_entry_prices} entries)"
        )

    # 5. Active modules
    try:
        from src.core.kill_criteria import load_disabled_modules
        disabled = load_disabled_modules()
    except Exception:
        disabled = {}
    print()
    print(f"Disabled modules: {len(disabled)} "
          f"({', '.join(disabled.keys()) if disabled else 'none'})")

    return 0


if __name__ == "__main__":
    sys.exit(main())
