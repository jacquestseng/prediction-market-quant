"""Audit-30 P12 regression tests for universe-scanner tightening.

The bot's market-discovery pipeline has four primary knobs:
  - `FLB_REFRESH_SECONDS`: how often `_build_watchlist` rescans
  - FLB pagination cap: how deep we walk Kalshi's open-market list
  - LIP probe count: how many LIP-eligible markets we GET per refresh
  - `DEFAULT_FLB_WATCHLIST_SIZE`: how many distinct markets we subscribe

Pre-audit-30-P12 these were tuned for a much lower rate-limit budget
than Basic-tier actually offers (200 read tokens/sec = 20 requests/sec
of the default 10-token cost). Total scanner usage measured at <2,400
tokens per refresh × 1/hr = ~0.07% of read budget. Massive headroom.

This file locks in the tightened values so a future refactor can't
silently regress them back to the old conservative defaults.

Source: research/kalshi_docs/getting_started/rate_limits.md
"""
from __future__ import annotations

import os
import sys

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def test_flb_refresh_cadence_is_at_most_10_minutes():
    """FLB watchlist must rebuild at LEAST every 10 minutes so markets
    entering the favorite-band get subscribed within the same trading
    session that minted them. Pre-audit-30-P12 the cadence was 1 hour;
    if a future refactor regresses past 10min, this test pins it."""
    from src.live.runner import Runner
    assert Runner.FLB_REFRESH_SECONDS <= 10 * 60, (
        f"FLB refresh tightened to ≤10min in audit-30 P12; "
        f"current: {Runner.FLB_REFRESH_SECONDS}s. Slower than 10min "
        f"means newly-eligible markets sit unsubscribed for too long."
    )


def test_flb_watchlist_size_is_at_least_50():
    """DEFAULT_FLB_WATCHLIST_SIZE bounds how many distinct markets FLB
    can quote concurrently. Bürgi 2026 expected fills scale linearly
    with N active markets at our size; the watchlist size is the
    binding constraint when eligible candidates exceed the cap."""
    from src.live.runner import Runner
    assert Runner.DEFAULT_FLB_WATCHLIST_SIZE >= 50, (
        f"audit-30 P12 raised the cap to 60; current: "
        f"{Runner.DEFAULT_FLB_WATCHLIST_SIZE}. Smaller than 50 means "
        f"we truncate eligible markets and leave fills on the table."
    )


def test_flb_tail_coverage_is_authoritative_via_per_series_probe():
    """FLB must see the LONG-TAIL low-volume allowlisted markets (Bürgi Table 6:
    lowest-volume quintile has the HIGHEST residual ψ). audit-30 P12 served this
    by paginating the generic open-market scan to 20 pages (4000 markets).
    audit-81 REPLACED that mechanism: the per-series discovery probe
    (`_flb_discover_series` + a PAGINATED exact-series probe) now probes EVERY
    allowlisted series WHOLE — all volume tiers, not just the high-volume head —
    so it is the AUTHORITATIVE tail coverage, and the generic scan was reduced to
    a high-volume backstop. This test pins the NEW invariant: (1) the per-series
    discovery is wired in, (2) the exact-series probe paginates (so a large series
    isn't truncated at 200), and (3) the generic scan remains a reasonable
    backstop. Coverage is preserved; only the mechanism moved."""
    import inspect, re
    from src.live.runner import Runner
    src = inspect.getsource(Runner._build_watchlist)
    # (1) the authoritative per-series discovery is called
    assert "_flb_discover_series" in src, (
        "FLB tail coverage now comes from the per-series probe "
        "`_flb_discover_series`; it must be wired into _build_watchlist."
    )
    # (2) the exact-series probe paginates (range(N>=2)) so large allowlisted
    #     series (e.g. KXHOUSERACE near an election) aren't truncated at 200.
    page_ranges = [int(m) for m in re.findall(r"for\s+_pg\s+in\s+range\((\d+)\)", src)]
    assert page_ranges and max(page_ranges) >= 2, (
        "the per-series exact probe must paginate (range>=2) for completeness; "
        f"found {page_ranges}"
    )
    # (3) the generic scan remains a sane backstop (>=8 pages)
    caps = [int(m) for m in re.findall(r"while\s+page\s*<\s*(\d+)", src)]
    assert caps and max(caps) >= 8, (
        f"generic-scan backstop too small: {caps}"
    )


def test_lip_probe_size_is_at_least_300():
    """The LIP probe sample is period-reward-sorted and bounded.
    Pre-audit-30-P12 the bound was 200 of ~4,600 LIP-eligible markets
    (4.3% coverage). Audit-30 P12 bumped to 300 (~6.5%). Larger
    samples = more EV-dense LIP coverage at trivial token cost."""
    import inspect
    from src.live.runner import Runner
    src = inspect.getsource(Runner._build_watchlist)
    # The "probe_n = min(N, len(sample))" line caps the probe size.
    import re
    matches = re.findall(r"probe_n\s*=\s*min\((\d+)\s*,", src)
    assert matches, (
        "Couldn't locate the LIP probe-cap line; refactor likely "
        "moved it. Update this test to track the new location."
    )
    cap = max(int(m) for m in matches)
    assert cap >= 300, (
        f"audit-30 P12 raised the LIP probe cap to 300; current: "
        f"{cap}. Smaller than 300 means we sample fewer of the "
        f"highest-period_reward LIP markets per refresh."
    )


def test_rate_limit_budget_headroom_remains_comfortable():
    """Sanity check on total scanner token cost vs Basic-tier budget.
    Refresh cost ≈ probe_size × 10 + n_pages × 10 + n_weather_series × 10
    All-Kalshi-reads, billed at 10 tokens default. Basic tier read
    budget is 200/sec = 720,000/hr. Even with the tightened settings,
    scanner usage should stay below 10% of budget — a comfortable
    headroom for ad-hoc REST traffic (reconcile, settlements, balance
    polls, exchange-status, fill backfill).
    (Audit-64: the triangular_arb event-sibling probe was removed with
    the module — its ~30 series/refresh no longer count.)"""
    from src.live.runner import Runner
    # Refresh budget in tokens (each call = 10 tokens default)
    probe_calls = 300       # LIP probe
    page_calls = 20         # FLB pagination
    weather_calls = 30      # ~13 live weather series + headroom
    misc_per_refresh = 50   # category + fee_type lookups (cached)
    calls_per_refresh = probe_calls + page_calls + weather_calls + misc_per_refresh
    tokens_per_refresh = calls_per_refresh * 10
    refreshes_per_hour = 3600 / Runner.FLB_REFRESH_SECONDS
    hourly_tokens = tokens_per_refresh * refreshes_per_hour
    basic_tier_hourly_budget = 200 * 3600
    utilization = hourly_tokens / basic_tier_hourly_budget
    assert utilization < 0.10, (
        f"Scanner alone using {utilization*100:.1f}% of Basic-tier "
        f"read budget — leaves no headroom for other REST traffic. "
        f"Cut the refresh rate or shrink probe sizes."
    )
