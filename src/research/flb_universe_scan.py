"""FLB clean-binary universe discovery (audit-77).

The FLB allowlist (`flb_config.ALLOWED_SERIES_PREFIXES`) is SAFE-BY-DEFAULT: a
Kalshi series trades real money only after an operator reviews + adds it. That
posture is the project's hard-won lesson (audit-58/59) — structure rejects the
multi-outcome leak but CANNOT detect informed adverse selection (match-fixing
tennis tiers + toxic mention markets are structurally IDENTICAL to clean ones),
so a permissive live classifier is unsafe.

The cost of safe-by-default is that EPISODIC clean-binary series (politics
"will X happen by date" events list briefly around news, 0 open most days) can
be MISSED simply because no one was scanning when they listed. This module is
the SAFE substitute for a live auto-classifier: a re-runnable, READ-ONLY scan
that classifies the whole live Kalshi universe by leg structure and reports
clean-binary candidate series that are NOT yet on the allowlist (and not
denylisted), for operator review. It places NO orders and changes NO config.

Run via `pmq flb-discover`.

Structure taxonomy (per Bürgi: FLB is a BINARY-market phenomenon):
  - single_binary        : 1 leg/event — a standalone "will X happen" yes/no.
  - complementary_binary : 2 legs/event summing to ~1 — clean head-to-head.
        ^ these two are the FLB-ELIGIBLE clean-binary structures.
  - multi_outcome        : 3+ legs partitioning one event (sum ~1) — a FIELD;
        a 0.84 leg is the longshot-OVERpriced side, residual undefined. REJECT.
  - independent_binaries : 2+ legs that do NOT sum to ~1 (sum>>1) — the
        "mention" class (each leg an independent yes/no). Structurally binary
        but the SAYING subclass is toxic (informed flow) — allowlist-ONLY,
        never auto-suggested as a clean add.
  - ladder               : any leg carries a numeric threshold/count strike
        (-T<n>, floor/cap strike) — a continuous-underlying ladder. REJECT.
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Optional

from src.core.logging import get_logger
from src.strategies.flb_config import is_allowed_series, is_excluded_series

logger = get_logger(__name__)

# A trailing numeric/threshold strike suffix => count/price ladder (multi-outcome
# continuous underlying), e.g. ...-T220, ...-B38, ...-A25, ...-T1266.85, ...-2,
# ...->38. Mirrors the spot-ladder structural exclusion (KXTRUTHSOCIAL/KXTRUEV
# class). The `has_strike` raw-field flag is the PRIMARY signal; this is the
# fallback heuristic. A single leading uppercase letter (T/B/A strike code) is
# tolerated, but a multi-letter team/leg code (COL, DJT, BOO) or an hour code
# (H5) is NOT matched — those carry no ladder semantics.
_LADDER_SUFFIX = re.compile(r"-(?:[TBA]?-?\d+(?:\.\d+)?|[<>]=?\d+)$")

# Sum-of-yes-mids bands for the structural test. A clean partition sums to ~1
# (allowing for spread/vig); independent binaries sum well above 1.
_PARTITION_LO = 0.70
_PARTITION_HI = 1.35
_COMPLEMENTARY_LO = 0.80
_COMPLEMENTARY_HI = 1.20
_INDEPENDENT_MIN_SUM = 1.6


def classify_event_structure(
    legs: list[dict],
) -> str:
    """Classify one event (its list of leg dicts) into the structure taxonomy.

    Each leg dict needs: ``ticker`` (str), ``yes_mid`` (float|None),
    ``has_strike`` (bool — a numeric floor/cap strike on the market).

    PURE FUNCTION (no network) so it is unit-testable. Returns one of:
    single_binary | complementary_binary | multi_outcome |
    independent_binaries | ladder | ambiguous.
    """
    n = len(legs)
    if n == 0:
        return "ambiguous"
    ladder = any(
        leg.get("has_strike") or _LADDER_SUFFIX.search(leg.get("ticker", ""))
        for leg in legs
    )
    if ladder:
        return "ladder"
    mids = [leg.get("yes_mid") for leg in legs if leg.get("yes_mid") is not None]
    s = sum(mids) if mids else None
    if n == 1:
        return "single_binary"
    if n == 2 and (s is None or _COMPLEMENTARY_LO <= s <= _COMPLEMENTARY_HI):
        return "complementary_binary"
    if n >= 2 and s is not None and s > _INDEPENDENT_MIN_SUM:
        return "independent_binaries"
    if n >= 3 and (s is None or _PARTITION_LO <= s <= _PARTITION_HI):
        return "multi_outcome"
    return "ambiguous"


CLEAN_BINARY_STRUCTURES = ("single_binary", "complementary_binary")


def allowlist_status(series_prefix: str) -> str:
    """ALLOW (traded), DENY (denylisted), or MISSING (neither) for a series."""
    probe = series_prefix + "-X"
    if is_excluded_series(probe):
        return "DENY"
    if is_allowed_series(probe):
        return "ALLOW"
    return "MISSING"


def _yes_mid(m) -> Optional[float]:
    try:
        if m.yes_bid is not None and m.yes_ask is not None:
            return (float(m.yes_bid) + float(m.yes_ask)) / 2.0
        if getattr(m, "last_price", None) is not None:
            return float(m.last_price)
    except (TypeError, ValueError):
        pass
    return None


async def scan_kalshi_universe(client, max_pages: int = 400) -> dict:
    """Page the live Kalshi open universe (READ-ONLY, mve-excluded, hydrate=False
    for speed), group by event, classify structure, and aggregate per series.

    Returns a dict with `series` (per-series rollup) and `summary`.

    audit-78: default raised 60 → 400 pages. Kalshi's open universe is ~64.7k
    markets (~325 pages); the old 60-page (12k) cap TRUNCATED 80% of the
    exchange — the low-volume tail where Bürgi residual is HIGHEST — so the
    discovery tool was silently missing the bulk of the clean-binary universe
    (notably the 281-series Elections class). 400 covers the full book with
    headroom; pagination stops early when the cursor is exhausted.
    """
    markets = []
    cursor = None
    pages = 0
    while pages < max_pages:
        try:
            batch, cursor = await client.get_markets(
                status="open", limit=200, cursor=cursor,
                mve_filter="exclude", hydrate=False,
            )
        except Exception as exc:  # noqa: BLE001 - read-only research, never fatal
            logger.warning("flb_discover_page_failed",
                           extra={"page": pages, "error": str(exc)})
            break
        markets.extend(batch)
        pages += 1
        if not cursor:
            break

    events: dict[str, list] = defaultdict(list)
    for m in markets:
        events[m.event_ticker or m.ticker].append(m)

    # series -> {struct: event_count}, and clean-binary in-band market count
    series_struct: dict[str, dict] = defaultdict(lambda: defaultdict(int))
    series_inband: dict[str, int] = defaultdict(int)
    for legs_m in events.values():
        series = legs_m[0].series_ticker or legs_m[0].ticker.split("-")[0]
        legs = [{
            "ticker": m.ticker,
            "yes_mid": _yes_mid(m),
            "has_strike": (m.raw or {}).get("floor_strike") is not None
            or (m.raw or {}).get("cap_strike") is not None,
        } for m in legs_m]
        struct = classify_event_structure(legs)
        series_struct[series][struct] += 1
        if struct in CLEAN_BINARY_STRUCTURES:
            for leg in legs:
                mm = leg["yes_mid"]
                if mm is not None and 0.75 <= max(mm, 1.0 - mm) <= 0.97:
                    series_inband[series] += 1

    rows = []
    for series, sc in series_struct.items():
        clean = sum(sc.get(k, 0) for k in CLEAN_BINARY_STRUCTURES)
        rows.append({
            "series": series,
            "status": allowlist_status(series),
            "clean_binary_events": clean,
            "inband_markets": series_inband.get(series, 0),
            "structures": dict(sc),
        })
    rows.sort(key=lambda r: (-r["inband_markets"], -r["clean_binary_events"]))

    missing_clean = [
        r for r in rows
        if r["status"] == "MISSING" and r["clean_binary_events"] > 0
    ]
    return {
        "series": rows,
        "summary": {
            "markets_scanned": len(markets),
            "pages": pages,
            "events": len(events),
            "n_series": len(rows),
            "missing_clean_binary_series": len(missing_clean),
            "missing_clean_inband_markets": sum(
                r["inband_markets"] for r in missing_clean
            ),
        },
    }
