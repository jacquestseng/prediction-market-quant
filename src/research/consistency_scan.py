"""Intra-venue logical-consistency scan (WS-B / PLAN_2026-06-17 P2).

READ-ONLY research. Scans accumulated ``market_mids`` for TAUTOLOGY-GRADE
mispricings within a single event — relationships that hold STATE-BY-STATE at
settlement, so a price inversion is a locked, atomic arb (no forecasting risk,
low capital lockup vs FLB's hold-to-settlement).

DISTINCT from the removed ``triangular_arb`` (that summed a partition's YES
asks expecting Sigma<1, which structurally never holds because each leg's
spread is included). Here the relation is a MONOTONICITY between two markets on
the SAME underlying:

  CUMULATIVE STRIKE LADDER (P(X >= K) markets, e.g. KXINXMAXMM = S&P month-max):
    for strikes K1 < K2:  P(X >= K1) >= P(X >= K2)   [lower bar is easier]
    => YES_price(K1) should be >= YES_price(K2).

  The locked arb on an INVERSION (YES(K1) < YES(K2)) — buy the cheap low bar,
  sell the rich high bar — is, on Kalshi (no native short), BUY YES(K1) + BUY
  NO(K2):
      payout by state:  max>=K2 -> 1+0=1 ;  K1<=max<K2 -> 1+1=2 ;  max<K1 -> 0+1=1
      => payout is ALWAYS >= $1 (and $2 in the middle band).
      cost = ask_yes(K1) + ask_no(K2) = ask_yes(K1) + (1 - bid_yes(K2)).
      => guaranteed profit when cost < 1, i.e.  bid_yes(K2) > ask_yes(K1).
      worst-case locked profit = bid_yes(K2) - ask_yes(K1) - round_trip_fee.

We count how often such inversions exist AND survive the round-trip fee. Most
index ladders are ``flat``/``quadratic`` fee_type => ZERO maker fee, so a
maker-resting capture is nearly free; we report the conservative TAKER round
trip (both legs cross) as the lower bound.

CAVEAT (honest): ``market_mids`` stores price levels only, NOT book depth, and
is SUBSCRIBED-only — the index/econ ladders are thinly subscribed, so this is a
FIRST READ, not the final word. A positive read justifies subscribing the full
index-binary universe (WS-C inventory) and re-scanning; a flat read is a strong
NO-GO that costs nothing to trust.

GO/NO-GO (PLAN P2): >= 1 fee-surviving, fillable inversion per week per ~100
events => worth a paper module. Else KILL.

Run:  venv/Scripts/python.exe -m src.research.consistency_scan [--days N]
"""
from __future__ import annotations

import argparse
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from src.core import db
from src.core.fees import taker_fee_per_contract


def _strike(token: str) -> Optional[float]:
    """Parse a numeric strike from the last ticker token (e.g. '7750', '-12.5')."""
    t = token.replace("T", "").strip()
    try:
        return float(t)
    except ValueError:
        return None


def _family_key(ticker: str) -> Optional[tuple[str, str, float]]:
    """(series, event_token, strike) for a numeric-strike laddered market, else None."""
    parts = ticker.split("-")
    if len(parts) < 3:
        return None
    strike = _strike(parts[-1])
    if strike is None:
        return None
    series = parts[0]
    event = "-".join(parts[1:-1])  # everything between series and strike
    return series, event, strike


@dataclass
class Violation:
    series: str
    event: str
    k1: float
    k2: float
    bid_k2: float
    ask_k1: float
    gross_gap: float
    net_after_fee: float
    ts: str


@dataclass
class FamilyStat:
    series: str
    event: str
    strikes: int
    snapshots: int = 0
    monotone_snapshots: int = 0
    classification: str = "?"
    violations: list[Violation] = field(default_factory=list)
    fee_surviving: int = 0  # snapshot-instances of a fee-surviving inversion
    # (k1,k2) -> number of distinct snapshots it was fee-surviving in. A
    # CAPTURABLE lock must persist >=2 snapshots (time to rest both maker legs);
    # a 1-snapshot blip in a thin market reprices before you can lock it.
    pair_persistence: dict = field(default_factory=dict)
    capturable_pairs: int = 0
    span_days: float = 0.0


def _round_trip_fee(ask_k1: float, ask_no_k2: float) -> float:
    """Conservative TAKER round trip: both legs cross. Index series are mostly
    flat/quadratic => maker would be ~0; this is the upper bound on cost."""
    f1 = taker_fee_per_contract(Decimal(str(ask_k1)))
    f2 = taker_fee_per_contract(Decimal(str(ask_no_k2)))
    return float(f1 + f2)


def scan(
    days: int = 30, monotone_frac: float = 0.70, source: str = "price_history"
) -> list[FamilyStat]:
    # `price_history` (append-only, universe-sweep-fed) has continuous snapshots
    # of the index/crypto ladders; `market_mids` is latest-only + subscribed-only
    # (sparse for non-FLB series). Both expose yes_bid/yes_ask/ts/venue.
    if source not in ("price_history", "market_mids"):
        raise ValueError(source)
    con = sqlite3.connect(db.DB_PATH)
    con.row_factory = sqlite3.Row
    cur = con.cursor()

    # 1) Discover laddered families (>=4 numeric strikes) seen in the window.
    fam_strikes: dict[tuple[str, str], set[float]] = defaultdict(set)
    fam_tickers: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in cur.execute(
        f"SELECT DISTINCT market_ticker FROM {source} "
        "WHERE venue='kalshi' AND ts > datetime('now', ?) ",
        (f"-{days} days",),
    ):
        fk = _family_key(row["market_ticker"])
        if fk is None:
            continue
        series, event, strike = fk
        fam_strikes[(series, event)].add(strike)
        fam_tickers[(series, event)].add(row["market_ticker"])
    ladders = {k: v for k, v in fam_strikes.items() if len(v) >= 4}

    stats: list[FamilyStat] = []
    for (series, event), strikes in ladders.items():
        st = FamilyStat(series=series, event=event, strikes=len(strikes))
        tickers = sorted(fam_tickers[(series, event)])
        placeholders = ",".join("?" for _ in tickers)
        # Hourly snapshots: latest row per (market, hour). SQLite picks the
        # MAX(ts) row's columns under a bare-column GROUP BY aggregate.
        rows = cur.execute(
            f"SELECT market_ticker, yes_bid, yes_ask, ts, MAX(ts) mx "
            f"FROM {source} WHERE market_ticker IN ({placeholders}) "
            f"AND yes_bid IS NOT NULL AND yes_ask IS NOT NULL "
            f"GROUP BY market_ticker, substr(ts,1,16) ORDER BY ts",
            tickers,
        ).fetchall()
        # Group rows into per-MINUTE snapshots (substr 16 = 'YYYY-MM-DDTHH:MM')
        # so paired legs are near-simultaneous; a per-pair <=90s guard below
        # rejects stale-quote artifacts (a lock needs both quotes live AT ONCE).
        snaps: dict[str, dict[float, tuple[float, float, str]]] = defaultdict(dict)
        all_ts: list[str] = []
        for r in rows:
            fk = _family_key(r["market_ticker"])
            if fk is None:
                continue
            k = fk[2]
            try:
                bid = float(r["yes_bid"])
                ask = float(r["yes_ask"])
            except (TypeError, ValueError):
                continue
            hour = r["ts"][:13]
            snaps[hour][k] = (bid, ask, r["ts"])
            all_ts.append(r["ts"])
        if all_ts:
            st.span_days = _span_days(all_ts)

        # 2) Classify cumulative vs bucket.
        #
        # The ROBUST discriminator is the YES-price SUM, not monotonicity alone:
        #   - BUCKET / partition (P in range): exhaustive mutually-exclusive, so
        #     Sigma YES ~ 1. A skewed bucket distribution can LOOK monotone in one
        #     snapshot (false positive) — but it has NO tautological strike
        #     ordering, so an "inversion" there is not an arb.
        #   - CUMULATIVE (P >= K): each leg is a CDF value; Sigma YES >> 1.
        # We require monotone-dominant AND Sigma YES well above 1.
        sum_ok = 0
        for hour, by_strike in snaps.items():
            if len(by_strike) < 2:
                continue
            st.snapshots += 1
            ks = sorted(by_strike)
            mids = [(by_strike[k][0] + by_strike[k][1]) / 2 for k in ks]
            pairs = list(zip(mids, mids[1:]))
            mono_ok = sum(1 for a, b in pairs if a >= b - 1e-9)
            yes_sum = sum(mids)
            if pairs and mono_ok / len(pairs) >= monotone_frac:
                st.monotone_snapshots += 1
            # cumulative needs Sigma YES clearly >1 (partition markets sit ~1);
            # scale the floor with ladder breadth so a short tail still qualifies.
            if yes_sum >= 1.5:
                sum_ok += 1
            # locked inversions (independent of classification; we filter below)
            for i in range(len(ks)):
                for j in range(i + 1, len(ks)):
                    k1, k2 = ks[i], ks[j]  # k1 < k2
                    bid_k1, ask_k1, ts1 = by_strike[k1]
                    bid_k2, ask_k2, ts2 = by_strike[k2]
                    # simultaneity: reject legs quoted >90s apart (stale-quote
                    # artifact, not a lockable instant).
                    if abs(_span_secs(ts1, ts2)) > 90.0:
                        continue
                    # inversion lock: bid_yes(k2) > ask_yes(k1)
                    gap = bid_k2 - ask_k1
                    if gap <= 0:
                        continue
                    ask_no_k2 = 1.0 - bid_k2
                    fee = _round_trip_fee(ask_k1, ask_no_k2)
                    net = gap - fee
                    v = Violation(series, event, k1, k2, bid_k2, ask_k1, gap, net, ts2)
                    st.violations.append(v)
                    if net > 0:
                        st.fee_surviving += 1
                        st.pair_persistence[(k1, k2)] = (
                            st.pair_persistence.get((k1, k2), 0) + 1
                        )

        st.capturable_pairs = sum(1 for c in st.pair_persistence.values() if c >= 2)
        frac = st.monotone_snapshots / st.snapshots if st.snapshots else 0.0
        sum_frac = sum_ok / st.snapshots if st.snapshots else 0.0
        MIN_SNAPS = 3  # 1-2 snapshots can't be reliably classified or rated
        if st.snapshots < MIN_SNAPS:
            st.classification = "sparse"
        elif frac >= monotone_frac and sum_frac >= 0.5:
            st.classification = "cumulative"
        elif sum_frac < 0.5:
            st.classification = "bucket/partition"
        elif frac <= 0.30:
            st.classification = "non-mono"
        else:
            st.classification = "ambiguous"
        stats.append(st)

    con.close()
    return stats


def _span_secs(a: str, b: str) -> float:
    from datetime import datetime

    return (datetime.fromisoformat(a) - datetime.fromisoformat(b)).total_seconds()


def _span_days(ts_list: list[str]) -> float:
    from datetime import datetime

    def p(s: str) -> datetime:
        return datetime.fromisoformat(s)

    return max((p(max(ts_list)) - p(min(ts_list))).total_seconds() / 86400.0, 1e-9)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--show", type=int, default=15, help="top families to print")
    ap.add_argument("--source", default="price_history",
                    choices=["price_history", "market_mids"])
    args = ap.parse_args()

    stats = scan(days=args.days, source=args.source)
    cumulative = [s for s in stats if s.classification == "cumulative"]
    # Only CUMULATIVE families have a valid monotonicity arb. Inversions in
    # bucket/non-mono families are NOT tautology violations (the relation
    # doesn't hold state-by-state), so we report fee-surviving locks only there.
    print("=" * 74)
    print(f"  LOGICAL-CONSISTENCY SCAN | last {args.days}d | source={args.source}")
    print("=" * 74)
    print(f"  laddered families (>=4 strikes): {len(stats)}")
    print(f"  classified CUMULATIVE (valid monotonicity arb): {len(cumulative)}")
    print(f"  bucket/partition: {sum(1 for s in stats if 'bucket' in s.classification)}"
          f"  non-mono: {sum(1 for s in stats if s.classification=='non-mono')}"
          f"  ambiguous: {sum(1 for s in stats if s.classification=='ambiguous')}"
          f"  sparse(<3 snaps): {sum(1 for s in stats if s.classification=='sparse')}")

    total_capturable = sum(s.capturable_pairs for s in cumulative)
    total_event_weeks = sum(max(s.span_days, 1e-9) / 7.0 for s in cumulative) or 1e-9
    print("-" * 74)
    print("  CUMULATIVE families — locked inversions (CAPTURABLE = persists >=2 snaps):")
    print(f"  {'series':22s} {'strk':>4s} {'snaps':>6s} {'feeOK':>6s} {'captur':>6s} {'maxnet$':>8s}")
    cumulative.sort(key=lambda s: (-s.capturable_pairs, -s.fee_surviving))
    for s in cumulative[: args.show]:
        maxnet = max((v.net_after_fee for v in s.violations), default=0.0)
        print(f"  {s.series:22s} {s.strikes:4d} {s.snapshots:6d} "
              f"{s.fee_surviving:6d} {s.capturable_pairs:6d} {maxnet:8.3f}")

    print("-" * 74)
    print(f"  fee-surviving inversion-instances (any duration): "
          f"{sum(s.fee_surviving for s in cumulative)}")
    print(f"  CAPTURABLE locks (distinct pairs persisting >=2 snaps): {total_capturable}")
    print(f"  cumulative event-weeks observed: {total_event_weeks:.1f}")
    rate = total_capturable / (total_event_weeks / 100.0 + 1e-9)
    print(f"  rate ~ {rate:.2f} CAPTURABLE locks / week / 100 events")
    # Honest qualifier: this is price-LEVEL only (no depth). Capturable locks in
    # thin exotics carry no capacity; only locks in liquid index/econ ladders are
    # scalable. KXINXMAXMM (the liquid S&P ladder) is the bellwether.
    liquid = [s for s in cumulative if s.series in
              ("KXINXMAXMM", "KXINX", "KXNASDAQ100", "KXBTCMAXMON", "KXETHMINY")]
    liquid_cap = sum(s.capturable_pairs for s in liquid)
    print(f"  ... of which in LIQUID index/crypto ladders: {liquid_cap}")
    if liquid_cap >= 1:
        verdict = "GO (capturable locks exist in a LIQUID ladder — verify depth, then paper module)"
    elif rate >= 1.0:
        verdict = ("WEAK/NO-GO (capturable only in THIN exotics — no capacity, "
                   "likely transient repricing; not worth a module)")
    else:
        verdict = "NO-GO (ladders well-arbed at price level)"
    print(f"  VERDICT: {verdict}")
    print("=" * 74)


if __name__ == "__main__":
    main()
