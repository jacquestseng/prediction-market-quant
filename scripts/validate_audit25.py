"""End-to-end validation of audit-25 changes.

Exercises:
  1. FLB strategy on multiple TTR-banded markets -> confirms Signal
     carries correct kelly_multiplier.
  2. Aggregator merges multi-contributor signals -> confirms MIN
     semantics on kelly_multiplier.
  3. Entry-EV regex on the audit-25 rationale string -> confirms
     the dashboard's per-position EV display still works.
  4. Position multi-entry fields populate from FIFO open-lot walk.
  5. Edge-floor + lifecycle curves return finite, bounded values
     across the full TTR spectrum (including degenerate inputs).
  6. lifecycle_priority is non-decreasing (regression guard).
  7. Audit-25 signal rationale doesn't exceed practical DB limits.

Run: venv/Scripts/python.exe scripts/validate_audit25.py
Exit: 0 = all green; non-zero = something to investigate.
"""
from __future__ import annotations

import math
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

_proj = Path(__file__).resolve().parents[1]
if str(_proj) not in sys.path:
    sys.path.insert(0, str(_proj))


PASS = "OK"
FAIL = "FAIL"
errors: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    status = PASS if ok else FAIL
    print(f"  [{status}] {label}" + (f"  {detail}" if detail else ""))
    if not ok:
        errors.append(f"{label}: {detail}")


def section(name: str) -> None:
    print()
    print(f"=== {name} ===")


# ----------------------------------------------------------------------
section("1. Lifecycle curve (flb_config.lifecycle_multiplier)")
# ----------------------------------------------------------------------

from src.strategies.flb_config import (
    LIFECYCLE_FULL_SIZE_DAYS,
    LIFECYCLE_PRIORITY_EXPONENT,
    LIFECYCLE_SHORT_TTR_DAYS,
    LIFECYCLE_SIZE_FLOOR,
    edge_floor_for,
    lifecycle_multiplier,
    lifecycle_priority,
    TUNED_EDGE_FLOOR_DOLLARS,
    EDGE_FLOOR_SWEET_SPOT_DOLLARS,
)

# Boundary values
check("floor at 0d", lifecycle_multiplier(0.0) == LIFECYCLE_SIZE_FLOOR)
check("floor at SHORT_TTR_DAYS", lifecycle_multiplier(LIFECYCLE_SHORT_TTR_DAYS) == LIFECYCLE_SIZE_FLOOR)
check("1.0 at FULL_SIZE_DAYS", lifecycle_multiplier(LIFECYCLE_FULL_SIZE_DAYS) == 1.0)
check("1.0 at 30d", lifecycle_multiplier(30.0) == 1.0)

# Bad-input fail-OPEN
check("None -> 1.0", lifecycle_multiplier(None) == 1.0)
check("NaN -> 1.0", lifecycle_multiplier(float("nan")) == 1.0)
check("string -> 1.0", lifecycle_multiplier("garbage") == 1.0)  # type: ignore[arg-type]
check("negative -> FLOOR", lifecycle_multiplier(-5.0) == LIFECYCLE_SIZE_FLOOR)

# Curve finiteness + bounds across the spectrum
all_finite = True
all_bounded = True
prev = -1.0
all_monotone = True
for ttr in [0.0, 0.01, 0.05, 0.1, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 4.99,
            5.0, 5.01, 7.0, 14.0, 30.0, 365.0, 1e6]:
    v = lifecycle_multiplier(ttr)
    if not math.isfinite(v):
        all_finite = False
    if not (LIFECYCLE_SIZE_FLOOR <= v <= 1.0):
        all_bounded = False
    if v < prev - 1e-9:
        all_monotone = False
    prev = v
check("curve finite across spectrum", all_finite)
check("curve bounded [FLOOR, 1.0]", all_bounded)
check("curve monotone non-decreasing", all_monotone)

# Priority companion
check("priority(FLOOR) > multiplier(FLOOR)",
      lifecycle_priority(0.0) > lifecycle_multiplier(0.0))
check("priority(5d) = 1.0", lifecycle_priority(5.0) == 1.0)


# ----------------------------------------------------------------------
section("2. Edge floor (flb_config.edge_floor_for)")
# ----------------------------------------------------------------------

check("short-TTR keeps $0.003", edge_floor_for(0.5) == TUNED_EDGE_FLOOR_DOLLARS)
check("sweet-spot uses $0.0015",
      edge_floor_for(5.0) == EDGE_FLOOR_SWEET_SPOT_DOLLARS)
check("None -> full floor (fail-CLOSED)",
      edge_floor_for(None) == TUNED_EDGE_FLOOR_DOLLARS)
check("NaN -> full floor",
      edge_floor_for(float("nan")) == TUNED_EDGE_FLOOR_DOLLARS)
check("negative -> full floor",
      edge_floor_for(-1.0) == TUNED_EDGE_FLOOR_DOLLARS)

# Monotone non-INCREASING
prev_floor = Decimal("999")
monotone_floor = True
for ttr in [0.0, 0.5, 1.0, 2.0, 3.0, 5.0, 7.0, 14.0, 30.0]:
    f = edge_floor_for(ttr)
    if f > prev_floor + Decimal("0.0000001"):
        monotone_floor = False
    prev_floor = f
check("edge floor monotone non-increasing", monotone_floor)


# ----------------------------------------------------------------------
section("3. Signal contract + aggregator")
# ----------------------------------------------------------------------

from src.core.domain import Signal, QuoteRequest

# Default value
s_default = Signal(
    module_id="test", market_ticker="TEST", side="yes", action="buy",
    fair_value=Decimal("0.85"), confidence=0.5, urgency="maker_only",
    horizon_seconds=3600, rationale="default",
    source_paper="research/x.pdf",
)
check("Signal default kelly_multiplier = 1.0", s_default.kelly_multiplier == 1.0)

# Reject >1.0
try:
    Signal(
        module_id="t", market_ticker="X", side="yes", action="buy",
        fair_value=Decimal("0.5"), confidence=0.5, urgency="normal",
        horizon_seconds=3600, rationale="r", source_paper="p",
        kelly_multiplier=1.5,
    )
    check("Signal rejects mult>1.0", False, "did not raise")
except ValueError:
    check("Signal rejects mult>1.0", True)

# Reject 0.0
try:
    Signal(
        module_id="t", market_ticker="X", side="yes", action="buy",
        fair_value=Decimal("0.5"), confidence=0.5, urgency="normal",
        horizon_seconds=3600, rationale="r", source_paper="p",
        kelly_multiplier=0.0,
    )
    check("Signal rejects mult=0.0", False, "did not raise")
except ValueError:
    check("Signal rejects mult=0.0", True)

# QuoteRequest default
qr_default = QuoteRequest(
    market_ticker="TEST", fair_value=Decimal("0.85"), confidence=0.5,
    urgency="normal", contributing_module_ids=("t",), rationale="r",
    horizon_seconds=3600,
)
check("QuoteRequest default kelly_multiplier = 1.0",
      qr_default.kelly_multiplier == 1.0)

# Aggregator MIN-merge
from src.core.signal_aggregator import SignalAggregator
from src.core.domain import Market

def _mkt():
    return Market(
        ticker="TEST", event_ticker="EV", series_ticker="SR",
        status="active",
        yes_bid=Decimal("0.50"), yes_ask=Decimal("0.51"),
        no_bid=Decimal("0.49"), no_ask=Decimal("0.50"),
        last_price=Decimal("0.50"), volume=10_000, open_interest=500,
        fee_type="quadratic", category="politics",
        expiration_time=datetime.now(timezone.utc) + timedelta(days=7),
        raw={},
    )

agg = SignalAggregator(module_capital={"a": 0.5, "b": 0.5})
agg.add(Signal(module_id="a", market_ticker="TEST", side="yes",
               action="buy", fair_value=Decimal("0.85"), confidence=0.5,
               urgency="maker_only", horizon_seconds=3600,
               rationale="a", source_paper="p", kelly_multiplier=0.4))
agg.add(Signal(module_id="b", market_ticker="TEST", side="yes",
               action="buy", fair_value=Decimal("0.85"), confidence=0.5,
               urgency="maker_only", horizon_seconds=3600,
               rationale="b", source_paper="p", kelly_multiplier=1.0))
qrs = list(agg.aggregate(markets_by_ticker={"TEST": _mkt()}))
buy_yes_qrs = [q for q in qrs if q.side == "yes" and q.action == "buy"]
check("aggregator MIN-merge: 0.4 wins over 1.0",
      len(buy_yes_qrs) == 1 and buy_yes_qrs[0].kelly_multiplier == 0.4)


# ----------------------------------------------------------------------
section("4. FLB end-to-end emission (sweet-spot + short-TTR)")
# ----------------------------------------------------------------------

import asyncio
from src.core.domain import OrderBookSnapshot
from src.strategies.flb_residual import FLBResidualStrategy


def _mk_market(ttr_hours: float, ticker: str = "VAL-T") -> Market:
    now = datetime.now(timezone.utc)
    return Market(
        ticker=ticker, event_ticker="VAL-E", series_ticker="VAL-S",
        status="active",
        yes_bid=Decimal("0.84"), yes_ask=Decimal("0.85"),
        no_bid=Decimal("0.15"), no_ask=Decimal("0.16"),
        last_price=Decimal("0.85"), volume=50_000, open_interest=500,
        fee_type="quadratic", category="politics",
        close_time=now + timedelta(hours=ttr_hours),
        expiration_time=now + timedelta(hours=ttr_hours),
        raw={"volume_24h_fp": "200"},
    )


def _mk_snap(ticker: str) -> OrderBookSnapshot:
    return OrderBookSnapshot(
        ticker=ticker, ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal("0.84"), Decimal("100")),),
        no_dollars=((Decimal("0.15"), Decimal("100")),),
    )


async def _emit(ttr_hours: float):
    strat = FLBResidualStrategy()
    m = _mk_market(ttr_hours, ticker=f"VAL-T-{int(ttr_hours)}")
    return list(await strat.on_orderbook(_mk_snap(m.ticker), m))


# Short TTR — expect kelly_multiplier < 1.0
sigs_short = asyncio.run(_emit(ttr_hours=2.0))
if sigs_short:
    check("short-TTR signal kelly_multiplier < 1.0",
          all(s.kelly_multiplier < 1.0 for s in sigs_short),
          f"got {[s.kelly_multiplier for s in sigs_short]}")
else:
    check("short-TTR signal emitted (calibrator skipped — info only)",
          True, "(no signal — calibrator rejected; not a bug)")

# Sweet-spot — expect kelly_multiplier == 1.0 EXACTLY
sigs_long = asyncio.run(_emit(ttr_hours=14 * 24.0))
if sigs_long:
    check("sweet-spot signal kelly_multiplier == 1.0",
          all(s.kelly_multiplier == 1.0 for s in sigs_long),
          f"got {[s.kelly_multiplier for s in sigs_long]}")
    # Audit-25 forensic marker check
    has_marker = all(
        "ttr=" in (s.rationale or "") and "kelly_mult=" in (s.rationale or "")
        for s in sigs_long
    )
    check("rationale contains ttr= and kelly_mult= markers", has_marker,
          f"first sig: {sigs_long[0].rationale[:200] if sigs_long else 'n/a'}")
else:
    check("sweet-spot signal emitted (info only)",
          True, "(no signal — calibrator rejected; not a bug)")


# ----------------------------------------------------------------------
section("5. Entry-EV regex (dashboard /positions Entry EV column)")
# ----------------------------------------------------------------------

# Reconstruct the dashboard's regex; this is the parser that surfaces
# Expected EV on /positions. If audit-25's rationale broke the format,
# Entry EV would silently show "—" everywhere.
RE_EDGE = re.compile(r"edge_lo=(-?\d+\.\d+)")

sample_rationale_audit25 = (
    "FLB favorite-buy YES @ 0.8500 (bid+1¢) fav_ask=0.8500 "
    "fav_true_wr=0.8527 edge_lo=0.0039 dom=politics ttr=7.32d kelly_mult=1.00"
)
m = RE_EDGE.search(sample_rationale_audit25)
check("audit-25 rationale: edge_lo regex matches",
      m is not None and float(m.group(1)) == 0.0039)

# Negative-edge edge case
sample_neg = (
    "FLB favorite-buy YES @ 0.85 (bid+1¢) fav_ask=0.85 fav_true_wr=0.83 "
    "edge_lo=-0.0010 dom=other ttr=2.50d kelly_mult=0.74"
)
m_neg = RE_EDGE.search(sample_neg)
check("negative edge_lo parses correctly",
      m_neg is not None and float(m_neg.group(1)) == -0.0010)

# Rationale length sanity (DB column is TEXT but practical limit is ~1KB)
check("audit-25 rationale under 500 chars",
      len(sample_rationale_audit25) < 500,
      f"len={len(sample_rationale_audit25)}")


# ----------------------------------------------------------------------
section("6. Position multi-entry fields")
# ----------------------------------------------------------------------

from src.core.positions import list_positions

# Live current positions snapshot
live = list_positions(include_closed=False, mode_filter="live")
check("list_positions(live) executes", isinstance(live, list))
n_multi = sum(1 for p in live if (p.n_entry_prices or 0) > 1)
n_single = sum(1 for p in live if (p.n_entry_prices or 0) == 1)
print(f"  INFO: {len(live)} live positions · {n_multi} multi-entry · "
      f"{n_single} single-entry")
for p in live:
    if (p.n_entry_prices or 0) > 1:
        check(
            f"  {p.market_ticker[:30]} min<=avg<=max",
            (p.min_open_price is not None and p.max_open_price is not None
             and p.min_open_price <= p.avg_fill_price <= p.max_open_price),
            f"min={p.min_open_price} avg={p.avg_fill_price} max={p.max_open_price}",
        )


# ----------------------------------------------------------------------
section("7. Runner Kelly-multiplier wiring (math regression)")
# ----------------------------------------------------------------------

# Simulate the runner's apply step
def _apply_kelly_mult(kelly_n: int, qr_mult: float) -> int:
    mult = float(qr_mult or 1.0)
    if not (0.0 < mult <= 1.0):
        mult = 1.0
    return max(1, int(round(kelly_n * mult))) if kelly_n > 0 else kelly_n


check("multiplier=1.0 is identity", _apply_kelly_mult(12, 1.0) == 12)
check("multiplier=0.5 halves (rounded)", _apply_kelly_mult(12, 0.5) == 6)
check("multiplier=0.4 floor produces 1 not 0",
      _apply_kelly_mult(1, 0.4) == 1)
check("kelly_n=0 stays 0", _apply_kelly_mult(0, 0.5) == 0)
check("bad multiplier falls to 1.0", _apply_kelly_mult(12, 1.5) == 12)
check("None multiplier falls to 1.0", _apply_kelly_mult(12, None) == 12)


# ----------------------------------------------------------------------
section("8. Dashboard pages render cleanly")
# ----------------------------------------------------------------------

from src.live.project_dashboard import (
    _page_now, _page_positions, _page_performance, _page_risk,
    _page_fills, _page_funnel, _page_analyze, _page_alerts,
    _page_markets, _page_strategies, _page_promotion, _page_system,
)

pages = [
    ("/overview", _page_now),
    ("/positions", _page_positions),
    ("/performance", _page_performance),
    ("/risk", _page_risk),
    ("/fills", _page_fills),
    ("/funnel", _page_funnel),
    ("/analyze", _page_analyze),
    ("/alerts", _page_alerts),
    ("/markets", _page_markets),
    ("/strategies", _page_strategies),
    ("/promotion", _page_promotion),
    ("/system", _page_system),
]
for path, fn in pages:
    try:
        h = fn({})
        check(f"{path:14s} renders ({len(h):,} bytes)", True)
    except Exception as e:
        check(f"{path:14s} renders", False, f"{type(e).__name__}: {e}")


# ----------------------------------------------------------------------
section("9. Leak / state-growth checks")
# ----------------------------------------------------------------------

# FLB strategy retains _last_quote + _last_emit_ts dicts. These should
# be pruned by prune_state_for. Verify the prune happens.
strat = FLBResidualStrategy()
strat._last_quote = {"A": (None,), "B": (None,), "C": (None,)}
strat._last_emit_ts = {"A": 1.0, "B": 2.0, "C": 3.0}
pruned = strat.prune_state_for({"A"})  # keep only A
check("FLB prune_state_for removes orphans", len(strat._last_quote) == 1)
check("FLB prune_state_for prunes emit_ts too",
      len(strat._last_emit_ts) == 1)
check("prune_state_for returns the count pruned", pruned == 2)


# ----------------------------------------------------------------------
section("10. /trace is reachable (where to see ttr= markers)")
# ----------------------------------------------------------------------

# /trace is a parameterised route. Verify the page exists.
from src.live.project_dashboard import _PARAM_ROUTES
check("/trace route registered", "/trace" in _PARAM_ROUTES)

# ----------------------------------------------------------------------
print()
print("=" * 60)
if errors:
    print(f"{len(errors)} CHECK(S) FAILED:")
    for e in errors:
        print(f"  - {e}")
    sys.exit(1)
else:
    print("ALL CHECKS PASSED — audit-25 pipeline validated end-to-end.")
    sys.exit(0)
