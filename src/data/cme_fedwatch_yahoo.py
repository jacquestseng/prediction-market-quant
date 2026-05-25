"""CME FedWatch implied probabilities via Yahoo Finance Fed Funds futures.

Free, no-key, no-cost fallback when CME's CmeWS endpoint is unreachable
(it 404'd session-12). Yahoo Finance carries 30-Day Fed Funds futures
under symbology `ZQ<month-letter><year>.CBT` (e.g. `ZQM26.CBT` = June
2026 contract).

Methodology — TWO-BUCKET INTERPOLATION (audit C5 upgrade):
    implied_FFR = 100 - settle_price        # e.g. 96.365 → 3.635%
    implied_bps = round(implied_FFR * 100)  # 363.5 bps
    Find adjacent 25bp buckets [lo, hi) and [hi, hi+25):
      w_lo = (hi - implied_bps) / 25        # share for the lower bucket
      w_hi = 1 - w_lo                       # share for the upper bucket
    Probability mass goes to BOTH buckets weighted by proximity, not
    just the bucket the implied rate happens to fall in.

This is a proper probability distribution (sums to 1, smooth across
bucket boundaries) — meaningfully closer to CME's published tool than
the previous single-bucket mass-point model that put 100% in one
bucket. The mass-point model produced zero probability in adjacent
buckets even when the implied rate was 0.5bp from the boundary, which
is wrong: a small change in implied_FFR shouldn't cause a 100% jump
in bucket probability.

Limitations vs CME's official tree (still present, accepted):
- CME's tool uses a multi-meeting BACKWARD-INDUCTION tree (the implied
  rate for the post-FOMC contract minus pre-FOMC tells you the
  expected step). We compute per-contract spot probabilities, not
  meeting-decision-conditional probabilities. For the cme_macro
  module's gap signal (>5pp Kalshi-vs-CME divergence), the per-contract
  rate is sufficient because Kalshi rate-decision contracts are also
  per-meeting-month. Where they diverge meaningfully is over the
  multi-meeting horizon — flagged in CmeMacroStrategy module docs.
- We do not have FOMC meeting day-of-month weighting. ZQ settles to
  the average daily EFFR over the contract month; for a meeting on
  day D of an N-day month with pre-meeting rate r_pre and post-meeting
  rate r_post, the implied avg = (D·r_pre + (N-D)·r_post)/N. We use
  the implied avg directly as a proxy for r_post — accurate when D≈0
  (meeting early in month, e.g., FOMC on the 1st), less accurate when
  D is large. Documented; absent EFFR data we can't undo the bias.

References:
- research/papers/diercks_katz_wright_2026_kalshi_macro_markets.pdf
- https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html
- pyfedwatch did probability tree but depends on pandas_datareader
  which broke on Python 3.12 (distutils removed). We kept dep-light.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Optional

logger = logging.getLogger(__name__)


# Month-code → month number (CME futures convention)
MONTH_CODES: dict[str, int] = {
    "F": 1, "G": 2, "H": 3, "J": 4, "K": 5, "M": 6,
    "N": 7, "Q": 8, "U": 9, "V": 10, "X": 11, "Z": 12,
}

# Standard FOMC rate-decision buckets in basis points (25bp ladder).
# Range chosen to span typical FOMC outcomes: rates 100-700bp covers
# nearly any plausible cycle.
BUCKETS_BPS: list[tuple[int, int]] = [
    (lo, lo + 25) for lo in range(100, 700, 25)
]


@dataclass(frozen=True)
class YahooFedWatchProb:
    """One probability row, ready for the CSV writer."""

    contract_month: str       # e.g. 'M26' for June 2026
    settle_price: float       # raw futures settle (e.g., 96.365)
    implied_ffr_pct: float    # 100 - settle_price (e.g., 3.635)
    bucket_low_bps: int
    bucket_high_bps: int
    probability: float        # in [0, 1]; 1.0 for the matching bucket


def _yahoo_symbol(month_code: str, year_2digit: int) -> str:
    """Build Yahoo Finance symbol for CME 30-Day Fed Funds future."""
    return f"ZQ{month_code}{year_2digit:02d}.CBT"


def fetch_settle_prices(
    *, year: int, month_codes: Optional[list[str]] = None
) -> dict[str, float]:
    """Fetch settle prices for the given months. Returns {month_code: price}.

    Default: pull all 12 months. yfinance is lazy-imported so the
    project still works without it (graceful degradation on
    cme_fedwatch_yahoo import attempts in environments without yf)."""
    try:
        import yfinance as yf
    except ImportError:
        raise RuntimeError(
            "yfinance not installed — `pip install yfinance` to use the "
            "Yahoo Finance FedWatch fallback. CME's public CmeWS endpoint "
            "is currently 404."
        )

    # Audit-43: yfinance logs ERROR for every 404 (off-cycle ZQ contract
    # months that don't exist). We probe 12 months but only 6-8 trade
    # actively, so each fedwatch_refresh tick produces 4-6 ERROR lines.
    # Demote yfinance to CRITICAL so only true library failures surface.
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)

    if month_codes is None:
        month_codes = list(MONTH_CODES.keys())

    out: dict[str, float] = {}
    yy = year % 100
    for code in month_codes:
        sym = _yahoo_symbol(code, yy)
        try:
            t = yf.Ticker(sym)
            info = t.info or {}
            price = info.get("regularMarketPrice") or info.get("previousClose")
            if price is not None and price > 0:
                out[code] = float(price)
        except Exception as exc:
            logger.debug("yahoo_fetch_failed",
                         extra={"symbol": sym, "error": str(exc)})
    return out


def implied_probabilities(
    settle_prices: dict[str, float],
) -> list[YahooFedWatchProb]:
    """Convert settle prices → implied probabilities per 25bp bucket.

    Two-bucket interpolation (audit C5 upgrade): probability mass is
    split between adjacent 25bp buckets weighted by the implied rate's
    proximity to each bucket center. Total mass per contract = 1.0
    (matching CME's tool's normalization).

    Example: implied = 387 bps
        bucket [375, 400): w = (400 - 387) / 25 = 0.52
        bucket [400, 425): w = (387 - 375) / 25 = 0.48 (= 1 - 0.52)
        all other buckets: 0.0

    Edge case: implied falls outside our bucket range [100, 700) bps —
    cap to the nearest bucket (100% in the boundary bucket).
    """
    out: list[YahooFedWatchProb] = []
    for month_code, settle in sorted(
        settle_prices.items(), key=lambda kv: MONTH_CODES.get(kv[0][0], 99)
    ):
        implied_pct = 100.0 - settle
        implied_bps = implied_pct * 100  # keep float for interpolation
        # Find which 25bp bucket holds the implied rate
        for bucket_lo, bucket_hi in BUCKETS_BPS:
            # Default 0.0 contribution
            prob = 0.0
            # Edge: implied below first bucket — pin to it
            if implied_bps < BUCKETS_BPS[0][0]:
                if (bucket_lo, bucket_hi) == BUCKETS_BPS[0]:
                    prob = 1.0
            # Edge: implied above last bucket — pin to it
            elif implied_bps >= BUCKETS_BPS[-1][1]:
                if (bucket_lo, bucket_hi) == BUCKETS_BPS[-1]:
                    prob = 1.0
            # Normal case: linear interpolation between adjacent buckets
            elif bucket_lo <= implied_bps < bucket_hi:
                # share for THIS bucket = how close implied is to bucket_lo
                # vs bucket_hi (closer to lo → larger share for this bucket).
                # Use bucket midpoints: implied at midpoint → 1.0 here.
                mid_this = (bucket_lo + bucket_hi) / 2.0
                if implied_bps <= mid_this:
                    # implied is in [bucket_lo, mid_this] — fully attributed to this bucket
                    # plus a fraction to the LOWER neighbor.
                    if bucket_lo == BUCKETS_BPS[0][0]:
                        prob = 1.0  # no lower neighbor
                    else:
                        # share: (implied - (mid_this - 25)) / 25
                        prob = (implied_bps - (mid_this - 25)) / 25.0
                else:
                    # implied is in (mid_this, bucket_hi] — split with UPPER neighbor.
                    if bucket_hi == BUCKETS_BPS[-1][1]:
                        prob = 1.0
                    else:
                        prob = (mid_this + 25 - implied_bps) / 25.0
            elif (
                bucket_hi == int(round(implied_bps - (implied_bps % 25))) + 25
                or bucket_lo == int(round(implied_bps - (implied_bps % 25))) + 25
            ):
                # Adjacent (upper neighbor) — share = 1 - this_bucket_share
                pass  # handled by the elif above for the active bucket; this
                      # branch only fires for the adjacent bucket, computed below
            # Adjacent-bucket fill (handles the OTHER bucket of the split)
            if (
                prob == 0.0
                and BUCKETS_BPS[0][0] <= implied_bps < BUCKETS_BPS[-1][1]
            ):
                # Compute the active bucket boundaries
                active_lo = int(implied_bps - (implied_bps % 25))
                active_hi = active_lo + 25
                active_mid = active_lo + 12.5
                if implied_bps <= active_mid:
                    # split with lower neighbor
                    if bucket_lo == active_lo - 25 and bucket_hi == active_lo:
                        prob = 1.0 - ((implied_bps - (active_mid - 25)) / 25.0)
                else:
                    # split with upper neighbor
                    if bucket_lo == active_hi and bucket_hi == active_hi + 25:
                        prob = 1.0 - ((active_mid + 25 - implied_bps) / 25.0)
            out.append(YahooFedWatchProb(
                contract_month=month_code,
                settle_price=round(settle, 4),
                implied_ffr_pct=round(implied_pct, 4),
                bucket_low_bps=bucket_lo,
                bucket_high_bps=bucket_hi,
                probability=round(max(0.0, min(1.0, prob)), 4),
            ))
    return out


def fetch_fedwatch_via_yahoo(
    *, year: Optional[int] = None,
) -> list[YahooFedWatchProb]:
    """End-to-end: fetch + compute. Returns probability rows ready for
    CSV writeout. Empty list if nothing could be fetched."""
    if year is None:
        year = date.today().year
    prices = fetch_settle_prices(year=year)
    if not prices:
        # Try next year's contracts too if this year is late
        prices = fetch_settle_prices(year=year + 1)
    if not prices:
        return []
    return implied_probabilities(prices)


__all__ = [
    "YahooFedWatchProb",
    "fetch_settle_prices",
    "implied_probabilities",
    "fetch_fedwatch_via_yahoo",
]
