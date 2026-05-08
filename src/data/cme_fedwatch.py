"""CME FedWatch implied-probability scraper.

Per research/papers/diercks_katz_wright_2026_kalshi_macro_markets.pdf §3:
the Fed-funds futures market on CME implies probabilities of FOMC rate
decisions; Kalshi's KXFED market series tracks the same outcomes. When
the two diverge by more than ~5pp, Module 1 emits an arbitrage signal.

CME publishes the FedWatch tool at
  https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html
The page is JavaScript-rendered. Per the user's brief, the underlying
JSON endpoint is roughly
  https://www.cmegroup.com/CmeWS/mvc/Volume/Details/F/41/G
which returns Fed-funds futures volumes; the FedWatch page itself
derives implied probabilities from those futures and a calibration ladder.

DESIGN CHOICE (not from research): rather than reverse-engineer CME's
calibration model, this module exposes two entry points:

1. fetch_cme_implied_probs() — best-effort scraper. Tries the JSON URL
   first; if it returns futures-only data, the user must run their own
   FedWatch logic on top. Returns a dict[meeting_date, dict[bucket, prob]]
   or raises a clear NotImplementedError.

2. load_implied_probs_from_csv(path) — for offline backtests, loads a
   manually-saved CME FedWatch snapshot per date from CSV. Schema:
       meeting_date,bucket_low_bps,bucket_high_bps,probability
   This is the path explicitly approved in the user's brief: "manual
   CSV import for CME if no API history is feasible".
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Iterable, Optional

import httpx

# Public FedWatch JSON-ish endpoint (subject to change)
_CME_VOLUME_URL = "https://www.cmegroup.com/CmeWS/mvc/Volume/Details/F/41/G"
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


@dataclass(frozen=True)
class FedWatchProb:
    meeting_date: date
    bucket_low_bps: int
    bucket_high_bps: int
    probability: Decimal


async def fetch_cme_volumes_raw(*, timeout_s: float = 15.0) -> dict:
    """Fetch the raw CME volume JSON. Returns the parsed body or raises.

    The exact shape can shift; callers should treat this as a probe to
    verify reachability and then prefer load_implied_probs_from_csv for
    deterministic backtests."""
    async with httpx.AsyncClient(
        timeout=timeout_s,
        headers={"User-Agent": _BROWSER_UA, "Accept": "application/json"},
    ) as c:
        r = await c.get(_CME_VOLUME_URL)
        r.raise_for_status()
        return r.json()


def load_implied_probs_from_csv(path: Path) -> list[FedWatchProb]:
    """Load a manually-curated CME FedWatch snapshot from CSV.

    Schema: meeting_date,bucket_low_bps,bucket_high_bps,probability
    `meeting_date` MUST be strictly YYYY-MM-DD (10 chars, no time
    component). Audit L2: previously used datetime.fromisoformat()
    which silently accepts ISO variants like "2026-05-08T13:00:00"
    and silently widens the contract — meeting_date should be a
    pure date for the FOMC ticker mapping to be deterministic.

    `probability` is a fraction in [0, 1]. The lows/highs are basis
    points (e.g. 425, 450 for the 4.25–4.50% bucket).
    """
    out: list[FedWatchProb] = []
    with open(path, newline="", encoding="utf-8") as fh:
        rdr = csv.DictReader(fh)
        for row_idx, row in enumerate(rdr, start=2):  # 2 = first data row (1=header)
            md_raw = (row.get("meeting_date") or "").strip()
            try:
                md = datetime.strptime(md_raw, "%Y-%m-%d").date()
            except ValueError as exc:
                raise ValueError(
                    f"meeting_date in {path} row {row_idx} must be strict "
                    f"YYYY-MM-DD, got {md_raw!r}: {exc}"
                ) from exc
            out.append(
                FedWatchProb(
                    meeting_date=md,
                    bucket_low_bps=int(row["bucket_low_bps"]),
                    bucket_high_bps=int(row["bucket_high_bps"]),
                    probability=Decimal(row["probability"]),
                )
            )
    return out


def fetch_implied_probs_yahoo(
    *,
    fomc_meeting_dates: Optional[list[date]] = None,
    year: Optional[int] = None,
) -> list[FedWatchProb]:
    """Free CME-FedWatch substitute via Yahoo Finance ZQ futures.

    Audit C5 path forward: replaces both the broken CmeWS endpoint and
    the manual-CSV workflow. Pulls 30-day Fed Funds futures (ZQ*) from
    Yahoo, derives implied avg-monthly EFFR per contract, then
    distributes probability across 25bp buckets via two-bucket
    interpolation (see src/data/cme_fedwatch_yahoo.py for the model).

    Each ZQ contract (one per month) maps to the FOMC meeting in that
    month — the contract's implied avg EFFR proxies the post-meeting
    rate. The caller passes the FOMC meeting calendar (`fomc_meeting_dates`)
    so we can label each FedWatchProb with the right meeting_date.
    Without a calendar we use the 1st of the contract month as a
    placeholder (callers should override).
    """
    from src.data.cme_fedwatch_yahoo import (
        fetch_fedwatch_via_yahoo,
        MONTH_CODES,
    )

    rows = fetch_fedwatch_via_yahoo(year=year)
    if not rows:
        return []

    # Build month_code -> meeting_date
    meeting_by_month: dict[int, date] = {}
    if fomc_meeting_dates:
        for md in fomc_meeting_dates:
            meeting_by_month[md.month] = md
    out: list[FedWatchProb] = []
    yyyy = year or date.today().year
    for r in rows:
        if r.probability <= 0:
            continue
        month_code = r.contract_month
        month_num = MONTH_CODES.get(month_code, None)
        if month_num is None:
            continue
        md = meeting_by_month.get(month_num) or date(yyyy, month_num, 1)
        out.append(FedWatchProb(
            meeting_date=md,
            bucket_low_bps=r.bucket_low_bps,
            bucket_high_bps=r.bucket_high_bps,
            probability=Decimal(str(r.probability)),
        ))
    return out


# 2026 FOMC meeting calendar — public schedule, hardcoded so the
# strategy works offline. Update annually from
# https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm
FOMC_2026_MEETINGS: list[date] = [
    date(2026, 1, 28),
    date(2026, 3, 18),
    date(2026, 4, 29),
    date(2026, 6, 17),
    date(2026, 7, 29),
    date(2026, 9, 16),
    date(2026, 10, 28),
    date(2026, 12, 9),
]


def map_kalshi_kxfed_ticker(
    *, meeting_date: date, bucket_low_bps: int, bucket_high_bps: int
) -> str:
    """Heuristic mapping from a FedWatch bucket to a Kalshi KXFED ticker.

    DESIGN CHOICE (not from research): Kalshi's KXFED ticker convention
    looks like KXFED-YYYYMMM-T<low>.<high> (verify against
    research/kalshi_docs/sdks/python_markets_api.md or by enumerating
    the live KXFED series). This helper builds the canonical form; the
    runner verifies by calling get_market(ticker) and tolerating 404.
    """
    yyyy = f"{meeting_date.year % 100:02d}"
    mmm = meeting_date.strftime("%b").upper()  # JAN, FEB, ...
    return f"KXFED-{yyyy}{mmm}-T{bucket_low_bps}.{bucket_high_bps}"
