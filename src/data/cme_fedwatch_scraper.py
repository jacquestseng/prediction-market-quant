"""CME FedWatch implied-probability scraper (CLAUDE.md G6).

Runs daily via supervisor. Scrapes current FedWatch implied
probabilities and appends to data/cme_fedwatch_history.csv.

DESIGN CHOICE (not from research): CME's FedWatch web tool is JS-
rendered, but their public CME-Group endpoints expose underlying Fed
funds futures volume + price data. The implied-probability calc is:
    P(rate_bucket) = (FFR_settle - rate_bucket_lo) / (rate_bucket_hi - rate_bucket_lo)
clamped to [0,1] per FOMC bucket. This avoids needing a headless
browser. The scraper records the raw spot rate and bucket math for
reproducibility.

For backfill, the wayback machine snapshots
https://web.archive.org/web/*/cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html
provide the JS-rendered HTML at past dates; the supplemental script
`fetch_wayback_history.py` (TBD) parses those.

References:
- research/papers/diercks_katz_wright_2026_kalshi_macro_markets.pdf
- src/data/cme_fedwatch.py (existing helper for ticker mapping)
"""
from __future__ import annotations

import argparse
import csv
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

import httpx

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.logging import get_logger

logger = get_logger(__name__)


CSV_PATH = PROJECT_ROOT / "data" / "cme_fedwatch_history.csv"
CSV_HEADER = ("date", "meeting_date", "outcome_bucket", "implied_probability", "source", "raw")


# ---- Best-effort scraper -------------------------------------------------


CME_FUTURES_PRICES_URL = (
    "https://www.cmegroup.com/CmeWS/mvc/Quotes/Future/305/G"
)


def _fetch_ffr_settles() -> dict[str, float]:
    """Pull the CME 30-day Fed Funds futures settle prices.

    Returns {contract_month_str: settle_pct}, e.g. {"JAN26": 99.55}.
    The implied effective FFR for that month = 100 - settle_pct.

    Returns empty dict on any error — callers must handle missing data.
    """
    try:
        r = httpx.get(CME_FUTURES_PRICES_URL, timeout=10.0)
        r.raise_for_status()
        data = r.json()
    except Exception as exc:
        logger.warning("cme_fetch_failed", extra={"error": str(exc)})
        return {}
    out: dict[str, float] = {}
    for q in data.get("quotes", []) or []:
        month = q.get("expirationMonth") or q.get("expiration") or ""
        settle = q.get("priorSettle") or q.get("last") or q.get("settle")
        try:
            if month and settle:
                out[month.upper()] = float(settle)
        except (TypeError, ValueError):
            continue
    return out


# ---- 25bp bucket helpers --------------------------------------------------


_RATE_BUCKETS_BPS = [
    (0, 25), (25, 50), (50, 75), (75, 100), (100, 125), (125, 150),
    (150, 175), (175, 200), (200, 225), (225, 250), (250, 275),
    (275, 300), (300, 325), (325, 350), (350, 375), (375, 400),
    (400, 425), (425, 450), (450, 475), (475, 500), (500, 525),
    (525, 550), (550, 575), (575, 600),
]


def _bucket_probability(implied_rate_pct: float, bucket_lo_bps: int, bucket_hi_bps: int) -> float:
    """Naive linear bucket assignment — implied rate is treated as a
    deterministic point so the probability is 1 if it falls in the
    bucket and 0 otherwise. CME's actual calc uses the futures
    distribution; this simpler model is documented as an approximation
    in research/papers/diercks_katz_wright_2026_kalshi_macro_markets.pdf
    §3 (we use the deterministic model and rely on the gap signal, not
    the absolute probability)."""
    rate_bps = implied_rate_pct * 100
    if bucket_lo_bps <= rate_bps < bucket_hi_bps:
        return 1.0
    return 0.0


# ---- CSV writer -----------------------------------------------------------


def _ensure_csv() -> None:
    CSV_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not CSV_PATH.exists():
        with open(CSV_PATH, "w", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerow(CSV_HEADER)


def append_today(*, ffr_settles: Optional[dict[str, float]] = None) -> int:
    """Append rows for today's snapshot. Returns count appended.

    If `ffr_settles` is None, fetches from CME directly."""
    _ensure_csv()
    today = date.today().isoformat()
    rows: list[tuple] = []
    settles = ffr_settles if ffr_settles is not None else _fetch_ffr_settles()
    if not settles:
        logger.warning("cme_no_data", extra={})
        return 0
    for month, settle in settles.items():
        implied = 100.0 - settle
        for lo_bps, hi_bps in _RATE_BUCKETS_BPS:
            p = _bucket_probability(implied, lo_bps, hi_bps)
            if p > 0:
                rows.append((
                    today,
                    month,
                    f"{lo_bps:.0f}-{hi_bps:.0f}bps",
                    p,
                    "cme_ffr_futures",
                    f"settle={settle} implied={implied:.4f}",
                ))
    if not rows:
        return 0
    with open(CSV_PATH, "a", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerows(rows)
    return len(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    args = ap.parse_args()
    n = append_today()
    print(f"[cme-fedwatch] appended {n} rows to {CSV_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
