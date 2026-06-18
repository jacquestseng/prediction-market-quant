"""Options-implied basis monitor (WS-C2 / PLAN_2026-06-17 P1).

Measures the divergence between a Kalshi S&P-500 terminal-close binary ladder
(KXINXU = "S&P 500 above K at 4pm EDT on date D") and the OPTIONS-implied
risk-neutral distribution of the same close. The thesis (P1): SPX options price
a continuously-updated risk-neutral distribution; the Kalshi binary reprices
slower with retail noise, so |Kalshi mid - options digital| is a maker edge we
fade TOWARD the options anchor (we do NOT out-forecast options).

DATA-FIRST SPIKE — this logs divergence; it does NOT trade. GO/NO-GO is decided
from the accumulated log (see `notes/EXECUTION_PLAN_2026-06-18.md` WS-C2).

ARCHITECTURE / why the options input is a PARAMETER:
  - The Kalshi side is fetched autonomously here (REST, 24/7).
  - The options side (SPX spot + implied vol, or a full call curve) is supplied
    by the caller because IBKR is reachable two ways, neither script-native here:
      * v1 spike: the IBKR *MCP* (interactive-only — the operator/agent pastes a
        get_price_snapshot of SPX `last` + `implied_vol_underlying`).
      * production (C3): a direct IBKR API client (ib_insync reqSecDefOptParams +
        reqMktData) feeds the full call curve -> Breeden-Litzenberger (smile-aware).
  So `snapshot()` takes (spot, iv_annual) for the single-vol BS anchor, OR
  (strikes, calls) for the full B-L anchor. Both compare against the SAME live
  Kalshi ladder and append to one log.

SETTLEMENT MATCH (load-bearing): KXINXU settles on the official S&P-500 close at
4pm EDT; SPXW PM-settled options settle on the same close. The single-vol BS
anchor models P(S_{4pm} >= K) using spot + ATM IV over T = (close - now). CAVEATS
recorded with every row: the MCP `implied_vol_underlying` is a ~30D IV, not the
0DTE term point (use real 0DTE ATM IV once the chain is wired); single-vol misses
the skew (tails); spot must be the LIVE print, not a stale `is_close`.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

# US equity-index regular session in UTC (EDT; June). Vol scales in TRADING time,
# NOT calendar time — using calendar T on an intraday horizon makes sigma*sqrt(T)
# ~2.3x too small and grossly understates short-dated tail probabilities (caught
# on the first live run). Annualize on a 252-day x 6.5h trading year.
_RTH_OPEN = (13, 30)
_RTH_CLOSE = (20, 0)
_TRADING_SECONDS_PER_YEAR = 252 * 6.5 * 3600


def _trading_time_years(now: datetime, close: datetime) -> float:
    """RTH (13:30-20:00 UTC, Mon-Fri) seconds between now and close, annualized on
    a trading-time year. Assumes EDT (correct Mar-Nov); ignores holidays."""
    total = 0.0
    cur = now
    while cur < close:
        if cur.weekday() < 5:
            day_open = cur.replace(hour=_RTH_OPEN[0], minute=_RTH_OPEN[1], second=0, microsecond=0)
            day_close = cur.replace(hour=_RTH_CLOSE[0], minute=_RTH_CLOSE[1], second=0, microsecond=0)
            s, e = max(cur, day_open), min(close, day_close)
            if e > s:
                total += (e - s).total_seconds()
        cur = (cur + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(total / _TRADING_SECONDS_PER_YEAR, 1e-9)

from src.core.fees import taker_fee_per_contract
from src.research.options_basis.breeden_litzenberger import (
    bs_digital_prob_above,
    digital_prob_above,
)

# S&P-500 terminal-close above/below series (greater_or_equal threshold ladder).
KXINXU_SERIES = "KXINXU"
# Risk-free rate for discounting/drift (annual, cont). 0DTE: e^{rT}~1, ~irrelevant.
DEFAULT_R = 0.043
LOG_PATH = Path("data/options_basis/divergence_log.jsonl")


@dataclass
class StrikeRow:
    strike: float
    kalshi_yes_bid: float
    kalshi_yes_ask: float
    kalshi_mid: float
    options_prob: float          # options-implied P(close >= strike)
    gap: float                   # kalshi_mid - options_prob (Kalshi rich if >0)
    round_trip_fee: float        # Kalshi taker round trip at this price
    edge_after_fee: float        # |gap| - round_trip_fee  (>0 = potentially tradeable)
    kalshi_volume: int


@dataclass
class BasisSnapshot:
    ts: str
    event_ticker: str
    close_time: str
    minutes_to_close: float
    spot: Optional[float]
    iv_annual: Optional[float]
    anchor: str                  # 'single_vol_bs' | 'breeden_litzenberger'
    r: float
    T_years: float
    bs_median_strike: Optional[float]   # spot (sanity: should ~ Kalshi 50/50 strike)
    kalshi_atm_strike: Optional[float]  # Kalshi strike nearest mid 0.5
    spot_atm_divergence: Optional[float]
    n_strikes: int
    max_edge_after_fee: float
    rows: list


# --- Kalshi side (autonomous) -------------------------------------------------

async def fetch_kalshi_ladder(client, event_ticker: Optional[str] = None) -> dict:
    """Fetch the live KXINXU terminal-close ladder. If event_ticker is None,
    pick the MOST-LIQUID open KXINXU event (max total volume) — KXINXU lists thin
    intraday hourly events (H1100..) alongside the deep daily 4pm (H1600); the
    nearest-by-time is usually the thin hourly, so we rank by volume. Returns
    {event_ticker, close_time, strikes: [(K, yes_bid, yes_ask, vol)]}.
    """
    if event_ticker is None:
        mkts, _ = await client.get_markets(
            series_ticker=KXINXU_SERIES, status="open", limit=200, hydrate=False
        )
        vol_by_ev: dict[str, int] = {}
        for m in mkts:
            if m.event_ticker:
                vol_by_ev[m.event_ticker] = vol_by_ev.get(m.event_ticker, 0) + int(m.volume or 0)
        if not vol_by_ev:
            return {"event_ticker": None, "close_time": None, "strikes": []}
        event_ticker = max(vol_by_ev, key=lambda e: vol_by_ev[e])

    mkts, _ = await client.get_markets(
        event_ticker=event_ticker, status="open", limit=200, hydrate=False
    )
    strikes = []
    close_time = None
    for m in mkts:
        k = m.raw.get("floor_strike")
        if k is None:
            continue
        close_time = close_time or m.raw.get("close_time")
        yb = float(m.yes_bid) if m.yes_bid is not None else 0.0
        ya = float(m.yes_ask) if m.yes_ask is not None else 1.0
        strikes.append((float(k), yb, ya, int(m.volume or 0)))
    strikes.sort()
    return {"event_ticker": event_ticker, "close_time": close_time, "strikes": strikes}


# --- compose the divergence snapshot (pure) -----------------------------------

def _atm_strike(strikes: list) -> Optional[float]:
    """Kalshi strike whose yes-mid is nearest 0.5 (the implied median)."""
    best, bestd = None, 1e9
    for k, yb, ya, _v in strikes:
        mid = (yb + ya) / 2
        d = abs(mid - 0.5)
        if d < bestd:
            best, bestd = k, d
    return best


def build_snapshot(
    ladder: dict,
    *,
    now: datetime,
    spot: Optional[float] = None,
    iv_annual: Optional[float] = None,
    calls: Optional[list] = None,        # full call curve aligned to ladder strikes
    r: float = DEFAULT_R,
) -> BasisSnapshot:
    """Compose a divergence snapshot. Provide EITHER (spot, iv_annual) for the
    single-vol BS anchor OR `calls` (a call price aligned to each ladder strike)
    for the Breeden-Litzenberger anchor."""
    strikes = ladder["strikes"]
    close_time = ladder.get("close_time")
    ct = datetime.fromisoformat(close_time.replace("Z", "+00:00")) if close_time else now
    mins = max((ct - now).total_seconds() / 60.0, 0.0)
    # TRADING-time annualization (not calendar) — see _trading_time_years.
    T = _trading_time_years(now, ct)

    anchor = "breeden_litzenberger" if calls else "single_vol_bs"
    ks = [s[0] for s in strikes]

    def opt_prob(K: float) -> float:
        if calls:
            return digital_prob_above(ks, calls, K, r=r, T=T).prob_above
        if spot and iv_annual and iv_annual > 0:
            return bs_digital_prob_above(spot, K, r, iv_annual, T)
        return float("nan")

    rows: list[StrikeRow] = []
    max_edge = 0.0
    for k, yb, ya, vol in strikes:
        mid = (yb + ya) / 2
        op = opt_prob(k)
        gap = mid - op
        fee = float(taker_fee_per_contract(Decimal(str(max(min(mid, 0.99), 0.01)))))
        edge = abs(gap) - 2 * fee  # round trip (enter + exit/settle) conservative
        if not math.isnan(op):
            max_edge = max(max_edge, edge)
        rows.append(StrikeRow(k, yb, ya, round(mid, 4), round(op, 4) if not math.isnan(op) else op,
                              round(gap, 4) if not math.isnan(op) else op,
                              round(2 * fee, 4), round(edge, 4) if not math.isnan(op) else op, vol))

    atm = _atm_strike(strikes)
    spot_div = (spot - atm) if (spot and atm) else None
    return BasisSnapshot(
        ts=now.isoformat(), event_ticker=ladder.get("event_ticker"),
        close_time=close_time, minutes_to_close=round(mins, 1),
        spot=spot, iv_annual=iv_annual, anchor=anchor, r=r, T_years=T,
        bs_median_strike=spot, kalshi_atm_strike=atm,
        spot_atm_divergence=round(spot_div, 2) if spot_div is not None else None,
        n_strikes=len(strikes), max_edge_after_fee=round(max_edge, 4),
        rows=[asdict(r) for r in rows],
    )


def log_snapshot(snap: BasisSnapshot, path: Path = LOG_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(snap)) + "\n")


# --- semi-automated spike runner ---------------------------------------------
# Fetches the Kalshi ladder autonomously; takes the OPTIONS inputs (spot, iv)
# from the IBKR MCP snapshot you paste at RTH:
#   pmq-style:  python -m src.research.options_basis.basis_monitor --spot 7500.5 --iv 0.1384
# Logs one row to data/options_basis/divergence_log.jsonl and prints the table.

async def _amain(spot: Optional[float], iv: Optional[float], event: Optional[str],
                 r: float, log: bool) -> None:
    from src.core.venues.kalshi import KalshiClient

    client = KalshiClient()
    try:
        ladder = await fetch_kalshi_ladder(client, event_ticker=event)
    finally:
        await client.aclose()
    if not ladder["strikes"]:
        print("no open KXINXU ladder found")
        return
    now = datetime.now(timezone.utc)
    snap = build_snapshot(ladder, now=now, spot=spot, iv_annual=iv, r=r)

    print(f"=== options-implied basis | {snap.event_ticker} | close {snap.close_time} "
          f"| {snap.minutes_to_close:.0f}min | anchor={snap.anchor} ===")
    if spot is not None:
        print(f"  spot={spot}  iv_annual={iv}  T={snap.T_years*365.25:.3f}d  "
              f"Kalshi 50/50 strike={snap.kalshi_atm_strike}  "
              f"spot-ATM div={snap.spot_atm_divergence}  (large => stale spot or skew)")
    print(f"  {'strike':>8s} {'k_bid':>6s} {'k_ask':>6s} {'k_mid':>6s} "
          f"{'opt_P':>6s} {'gap':>7s} {'rtfee':>6s} {'edge':>7s} {'vol':>7s}")
    for row in snap.rows:
        # only show the liquid near-money band + any tradeable edge
        if row["kalshi_volume"] > 0 or abs(row["gap"] or 0) > 0.02:
            print(f"  {row['strike']:8.0f} {row['kalshi_yes_bid']:6.2f} {row['kalshi_yes_ask']:6.2f} "
                  f"{row['kalshi_mid']:6.3f} {row['options_prob']:6.3f} {row['gap']:7.3f} "
                  f"{row['round_trip_fee']:6.3f} {row['edge_after_fee']:7.3f} {row['kalshi_volume']:7d}")
    print(f"  max edge after round-trip fee: {snap.max_edge_after_fee:+.3f}  "
          f"(>0 = a strike where |Kalshi-options| beats fees)")
    if log:
        log_snapshot(snap)
        print(f"  logged -> {LOG_PATH}")


def main() -> None:
    import argparse
    import asyncio

    ap = argparse.ArgumentParser()
    ap.add_argument("--spot", type=float, default=None, help="live SPX index level (from IBKR MCP)")
    ap.add_argument("--iv", type=float, default=None, help="annual implied vol, e.g. 0.1384")
    ap.add_argument("--event", default=None, help="KXINXU event ticker (default: most liquid)")
    ap.add_argument("--r", type=float, default=DEFAULT_R)
    ap.add_argument("--asof-epoch", type=float, default=None,
                    help="the SPX snapshot's last.ts (unix). If >3min stale, the feed is "
                         "DELAYED (15-min IBKR feed) and the spot is INVALID for this trade.")
    ap.add_argument("--no-log", action="store_true")
    args = ap.parse_args()
    log = not args.no_log
    if args.asof_epoch is not None:
        import time
        lag_min = (time.time() - args.asof_epoch) / 60.0
        if lag_min > 3.0:
            print(f"!! SPX FEED IS {lag_min:.1f} MIN DELAYED — spot is stale; the options-basis "
                  f"comparison is INVALID (the index moves more than the basis within the delay). "
                  f"Not logging. Need a REAL-TIME SPX feed (paid CBOE subscription / C3).")
            log = False
    asyncio.run(_amain(args.spot, args.iv, args.event, args.r, log))


if __name__ == "__main__":
    main()
