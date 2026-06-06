"""Audit-66j A2: shadow forward-test collector (src/research/shadow_collector.py).

Replays FLB's band-entry over price_history → shadow_signals (one per market,
first band-entry, correct favorite side/price), joins to settlement for CLV,
and feeds flb_shadow.segment_analysis(source="shadow").
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.research.shadow_collector import (
    materialize_shadow_signals, shadow_clv_rows,
)
from src.research.flb_shadow import segment_analysis


def _ph(ticker, mids, *, start_hours_ago=72):
    """Seed a price_history path (list of yes mids) for a market."""
    base = datetime.now(timezone.utc) - timedelta(hours=start_hours_ago)
    with db.cursor() as c:
        for i, m in enumerate(mids):
            ts = (base + timedelta(minutes=10 * i)).isoformat()
            c.execute(
                "INSERT INTO price_history (ts, venue, market_ticker, yes_bid, "
                " yes_ask, mid, last_price) VALUES (?,?,?,?,?,?,?)",
                (ts, "kalshi", ticker, str(m - 0.01), str(m + 0.01), str(m), str(m)),
            )
        db.get_conn().commit()


def _settle(ticker, yes):
    ts = datetime.now(timezone.utc).isoformat()
    with db.cursor() as c:
        c.execute(
            "INSERT OR REPLACE INTO market_resolutions "
            "(market_ticker, settlement_value_cents, settled_ts, source, "
            " market_result, ingested_ts) VALUES (?,?,?,?,?,?)",
            (ticker, 100 if yes else 0, ts, "test", "yes" if yes else "no", ts),
        )
        db.get_conn().commit()


def test_materialize_first_band_entry_yes_favorite():
    # mid climbs 0.60 → 0.80; enters [0.75,0.97] at 0.80 → YES favorite @ 0.80
    _ph("KXTESTSH-evtA-A", [0.60, 0.70, 0.80, 0.90])
    s = materialize_shadow_signals()
    assert s["shadow_entries"] >= 1
    with db.cursor() as c:
        c.execute("SELECT favorite_side, entry_price FROM shadow_signals "
                  "WHERE market_ticker='KXTESTSH-evtA-A'")
        row = c.fetchone()
    assert row is not None
    assert row["favorite_side"] == "yes"
    assert abs(float(row["entry_price"]) - 0.80) < 1e-6


def test_materialize_no_favorite_and_skips_never_in_band():
    _ph("KXTESTSH-evtB-A", [0.40, 0.30, 0.20])   # NO favorite reaches 0.80
    _ph("KXTESTSH-evtC-A", [0.45, 0.50, 0.55])   # never in band → skipped
    materialize_shadow_signals()
    with db.cursor() as c:
        c.execute("SELECT favorite_side, entry_price FROM shadow_signals "
                  "WHERE market_ticker='KXTESTSH-evtB-A'")
        b = c.fetchone()
        c.execute("SELECT 1 FROM shadow_signals WHERE market_ticker='KXTESTSH-evtC-A'")
        never = c.fetchone()
    assert b["favorite_side"] == "no"
    assert abs(float(b["entry_price"]) - 0.80) < 1e-6   # 1 - 0.20
    assert never is None


def test_shadow_clv_and_segmentation():
    # Entry is the FIRST in-band price (0.78), not 0.80.
    # YES favorite @0.78 that WINS → CLV = 1 - 0.78 = +0.22
    _ph("KXTESTSH-win-A", [0.78, 0.80])
    _settle("KXTESTSH-win-A", yes=True)
    # YES favorite @0.78 that LOSES → CLV = 0 - 0.78 = -0.78
    _ph("KXTESTSH-lose-A", [0.78, 0.80])
    _settle("KXTESTSH-lose-A", yes=False)
    materialize_shadow_signals()

    rows = {r["market_ticker"]: r for r in shadow_clv_rows()}
    assert abs(rows["KXTESTSH-win-A"]["clv"] - 0.22) < 1e-6
    assert abs(rows["KXTESTSH-lose-A"]["clv"] - (-0.78)) < 1e-6

    seg = segment_analysis(source="shadow")
    assert seg.get("source") == "shadow"
    assert seg["n_fills"] >= 2  # 2 settled shadow markets
    univ = {s["segment"]: s for s in seg["by_universe"]}
    assert "excluded/other" in univ  # KXTESTSH is not allowlisted


def test_materialize_idempotent():
    """Audit-66j #20: re-running keeps the EARLIEST entry_ts, refreshes
    last_seen, and writes 0 new rows the second time."""
    _ph("KXTESTSH-idem-A", [0.78, 0.80, 0.82])
    first = materialize_shadow_signals()
    assert first["new_entries_written"] >= 1
    with db.cursor() as c:
        c.execute("SELECT entry_ts FROM shadow_signals WHERE market_ticker='KXTESTSH-idem-A'")
        entry_ts_1 = c.fetchone()["entry_ts"]
    second = materialize_shadow_signals()
    assert second["new_entries_written"] == 0          # nothing new
    with db.cursor() as c:
        c.execute("SELECT entry_ts FROM shadow_signals WHERE market_ticker='KXTESTSH-idem-A'")
        entry_ts_2 = c.fetchone()["entry_ts"]
    assert entry_ts_1 == entry_ts_2                     # earliest preserved


def test_shadow_no_favorite_winning_clv():
    """Audit-66j #20: a NO favorite that WINS → CLV = 1 - entry (positive),
    pinning the favorite-axis conversion on the NO side."""
    _ph("KXTESTSH-nowin-A", [0.40, 0.20])              # NO favorite @ 0.80
    _settle("KXTESTSH-nowin-A", yes=False)             # NO wins
    materialize_shadow_signals()
    rows = {r["market_ticker"]: r for r in shadow_clv_rows()}
    r = rows["KXTESTSH-nowin-A"]
    assert r["favorite_side"] == "no"
    assert abs(r["clv"] - 0.20) < 1e-6                 # 1.0 - 0.80
