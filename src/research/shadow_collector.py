"""Shadow forward-test collector (audit-66j A2).

Materializes HYPOTHETICAL FLB favorite-longshot entries over the BROAD observed
universe — every market in `price_history` (politics, sports, mention, weather,
crypto, …), NOT just the allowlist — by replaying FLB's structural ENTRY
condition offline:

    a market "enters" the moment its FAVORITE (the side priced >= 0.5) first
    sits inside FLB's [0.75, 0.97] band — mimicking FLB's first maker fill on
    the favorite.

One row per market (the first band-entry) → `shadow_signals`. Joined later to
`market_resolutions` for the shadow settlement CLV, then segmented + significance-
tested by `flb_shadow.segment_analysis(source="shadow")`.

WHY this is safe + sound:
  - OBSERVE-ONLY. No orders, no capital. Trading stays gated by the allowlist;
    this only records what FLB WOULD have considered, to DISCOVER never-traded
    profitable segments (the operator's question).
  - It rides the `price_history` collector (already running) + the runner's
    watchlist rotation, so coverage broadens for free over time. NO new network,
    NO live-path change.
  - It models only the STRUCTURAL entry (favorite-in-band) — not FLB's full
    edge-floor / annualized-EV / news gates. That is deliberate: a broad SCREEN
    to find profitable SEGMENTS; the live FLB gates refine WITHIN a promoted
    series. And the screen is OPTIMISTIC (assumes the maker fills at the
    observed favorite price, ignoring queue + adverse selection) — so a positive
    shadow segment is a candidate to VALIDATE in real paper, never a proof.

Re-run on a schedule (the supervisor wires it; `pmq shadow-sweep` runs it now).
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from src.core import db
from src.strategies.flb_config import (
    TUNED_FAVORITE_MIN_PRICE, TUNED_FAVORITE_MAX_PRICE,
)

BAND_LO = float(TUNED_FAVORITE_MIN_PRICE)   # 0.75
BAND_HI = float(TUNED_FAVORITE_MAX_PRICE)   # 0.97


def _favorite(mid: float) -> tuple[str, float]:
    """(favorite_side, favorite_price) for a YES-mid."""
    return ("yes", mid) if mid >= 0.5 else ("no", 1.0 - mid)


def materialize_shadow_signals(
    *, band_lo: float = BAND_LO, band_hi: float = BAND_HI,
    venue: str = "kalshi",
) -> dict:
    """Replay the band-entry over price_history; upsert one shadow entry per
    market (first time its favorite is in [band_lo, band_hi]). Idempotent:
    re-running keeps the EARLIEST entry and refreshes last_seen_ts."""
    with db.cursor() as c:
        c.execute(
            "SELECT market_ticker, ts, mid FROM price_history "
            "WHERE venue = ? AND mid IS NOT NULL ORDER BY market_ticker, ts",
            (venue,),
        )
        rows = c.fetchall()

    # First in-band favorite per market + the latest ts seen.
    entry: dict[str, tuple[str, float, str]] = {}   # ticker -> (side, price, ts)
    last_seen: dict[str, str] = {}
    for r in rows:
        t = r["market_ticker"]
        ts = r["ts"]
        last_seen[t] = ts
        if t in entry:
            continue
        try:
            mid = float(r["mid"])
        except (TypeError, ValueError):
            continue
        if not (0.0 < mid < 1.0):
            continue
        side, fav = _favorite(mid)
        if band_lo <= fav <= band_hi:
            entry[t] = (side, fav, ts)

    n_written = 0
    with db.cursor() as c:
        for t, (side, price, ts) in entry.items():
            series = t.split("-")[0]
            # Preserve the earliest entry_ts on re-run; always refresh last_seen.
            c.execute(
                "SELECT entry_ts FROM shadow_signals WHERE market_ticker=? AND venue=?",
                (t, venue),
            )
            existing = c.fetchone()
            if existing is None:
                c.execute(
                    "INSERT INTO shadow_signals "
                    "(market_ticker, venue, series, favorite_side, entry_price, "
                    " entry_ts, last_seen_ts) VALUES (?,?,?,?,?,?,?)",
                    (t, venue, series, side, str(round(price, 4)), ts,
                     last_seen.get(t, ts)),
                )
                n_written += 1
            else:
                c.execute(
                    "UPDATE shadow_signals SET last_seen_ts=? "
                    "WHERE market_ticker=? AND venue=?",
                    (last_seen.get(t, ts), t, venue),
                )
        db.get_conn().commit()

    return {
        "markets_scanned": len(last_seen),
        "shadow_entries": len(entry),
        "new_entries_written": n_written,
        "band": [band_lo, band_hi],
    }


def shadow_clv_rows(*, venue: str = "kalshi") -> list[dict]:
    """Settled shadow entries with their settlement CLV (favorite axis):
    CLV = (1 if the favorite won else 0) - entry_price. One row per market."""
    with db.cursor() as c:
        c.execute(
            "SELECT s.market_ticker, s.series, s.favorite_side, s.entry_price, "
            "       s.entry_ts, r.settlement_value_cents, "
            "       COALESCE(r.settled_ts, s.last_seen_ts) AS settle_ts "
            "  FROM shadow_signals s JOIN market_resolutions r "
            "    ON r.market_ticker = s.market_ticker "
            " WHERE s.venue = ? AND r.settlement_value_cents IS NOT NULL",
            (venue,),
        )
        rows = c.fetchall()
    out: list[dict] = []
    for r in rows:
        try:
            entry = float(r["entry_price"])
            sv = int(r["settlement_value_cents"])
        except (TypeError, ValueError):
            continue
        # Audit-66j (audit follow-up #13): price the CLV continuously off the
        # payout (mirrors flb_shadow._records_from_fills) so a void/partial
        # settlement (sv=50) costs the same in both code paths — instead of
        # binarizing it as a near-full favorite loss. favorite_won stays a
        # boolean for display only.
        payout = sv / 100.0                       # ∈ {0, 0.5, 1}
        fav_payout = payout if r["favorite_side"] == "yes" else (1.0 - payout)
        clv = fav_payout - entry
        fav_won = (sv == 100) if r["favorite_side"] == "yes" else (sv == 0)
        out.append({
            "market_ticker": r["market_ticker"], "series": r["series"],
            "favorite_side": r["favorite_side"], "entry_price": entry,
            "entry_ts": r["entry_ts"], "settle_ts": r["settle_ts"],
            "favorite_won": fav_won, "clv": clv,
        })
    return out


__all__ = ["materialize_shadow_signals", "shadow_clv_rows", "BAND_LO", "BAND_HI"]
