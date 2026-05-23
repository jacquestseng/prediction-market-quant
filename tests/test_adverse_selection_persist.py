"""Tests for AdverseSelectionTracker persistence across restarts.

Per session-12 audit (P3.9): the rolling 50-fill window was lost on
every runner restart, so widen_spread() went cold for the first 50
post-restart fills. With persistence, a SIGKILL still leaves a usable
window on disk that the next start can resume from.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.domain import Fill
from src.core.risk_manager import AdverseSelectionTracker


def _mk_fill(price: str = "0.55", side: str = "yes") -> Fill:
    return Fill(
        market_ticker="T-X-Y",
        side=side,
        action="buy",
        quantity=10,
        fill_price=Decimal(price),
        fee=Decimal("0"),
        fill_time=datetime.now(timezone.utc),
        simulated=True,
        client_order_id="pmq-test-x",
        rationale="test",
    )


def test_save_and_load_roundtrip(tmp_path):
    """Record fills, snapshot, restore — history matches."""
    path = tmp_path / "adv.json"
    a = AdverseSelectionTracker(persist_path=path)
    a.record_fill(_mk_fill("0.55"), Decimal("0.50"))
    a.record_fill(_mk_fill("0.60"), Decimal("0.58"))
    assert path.exists()

    b = AdverseSelectionTracker(persist_path=path)
    n = b.load()
    assert n == 2
    assert len(b.history) == 2
    assert b.history[0].fill_price == Decimal("0.55")
    assert b.history[0].mid_at_fill == Decimal("0.50")
    assert b.history[1].fill_price == Decimal("0.60")


def test_load_handles_missing_file(tmp_path):
    """Cold start: no file present → load returns 0, no exception."""
    path = tmp_path / "absent.json"
    a = AdverseSelectionTracker(persist_path=path)
    assert a.load() == 0
    assert len(a.history) == 0


def test_load_handles_corrupt_file(tmp_path):
    """Truncated / malformed JSON → load returns 0; doesn't raise."""
    path = tmp_path / "broken.json"
    path.write_text("{not valid json", encoding="utf-8")
    a = AdverseSelectionTracker(persist_path=path)
    assert a.load() == 0


def test_load_handles_partially_corrupt_records(tmp_path):
    """One valid + one malformed record → only valid one loaded."""
    import json as _json

    path = tmp_path / "partial.json"
    payload = {
        "window": 50,
        "history": [
            {
                "fill_price": "0.55",
                "mid_at_fill": "0.50",
                "side": "yes",
                "ts": "2026-05-07T13:00:00+00:00",
                "realised": None,
            },
            # Missing fill_price — should be skipped
            {"side": "no", "ts": "2026-05-07T13:01:00+00:00"},
        ],
    }
    path.write_text(_json.dumps(payload), encoding="utf-8")
    a = AdverseSelectionTracker(persist_path=path)
    n = a.load()
    assert n == 1
    assert a.history[0].fill_price == Decimal("0.55")


def test_save_is_atomic_via_tmp_rename(tmp_path):
    """A crash mid-write cannot leave a corrupt main file because we
    write to .tmp first and rename. Verify no .tmp leftover after a
    normal save (the rename happened)."""
    path = tmp_path / "atomic.json"
    a = AdverseSelectionTracker(persist_path=path)
    a.record_fill(_mk_fill("0.42"), Decimal("0.40"))
    assert path.exists()
    tmp = path.with_suffix(path.suffix + ".tmp")
    assert not tmp.exists()  # rename consumed the .tmp


def test_window_capped_at_50_after_load(tmp_path):
    """If a saved file has > window records, load preserves them but
    the next record_fill enforces the cap."""
    import json as _json

    path = tmp_path / "big.json"
    history = [
        {
            "fill_price": f"0.{50 + i % 10:02d}",
            "mid_at_fill": "0.50",
            "side": "yes",
            "ts": (datetime.now(timezone.utc) - timedelta(seconds=i)).isoformat(),
            "realised": None,
        }
        for i in range(60)
    ]
    path.write_text(
        _json.dumps({"window": 50, "history": history}), encoding="utf-8",
    )
    a = AdverseSelectionTracker(persist_path=path)
    a.load()
    assert len(a.history) == 60  # load preserves
    a.record_fill(_mk_fill("0.99"), Decimal("0.50"))
    assert len(a.history) == 50  # next fill prunes to window
    assert a.history[-1].fill_price == Decimal("0.99")


def test_realised_round_trips_when_present(tmp_path):
    """A record with realised set should serialise it and restore it."""
    path = tmp_path / "realised.json"
    a = AdverseSelectionTracker(persist_path=path)
    a.record_fill(_mk_fill("0.55"), Decimal("0.50"))
    fill_ts = a.history[0].ts
    a.settle_realised({fill_ts: Decimal("0.45")})
    assert a.history[0].realised is not None

    b = AdverseSelectionTracker(persist_path=path)
    b.load()
    assert b.history[0].realised is not None
    assert b.history[0].realised == Decimal("0.10")  # 0.55 - 0.45 = 0.10


# ---- R5: mode-tag refusal -------------------------------------------------


def test_mode_mismatch_refused(tmp_path):
    """A snapshot saved as 'live' must NOT load into a 'paper' tracker."""
    path = tmp_path / "modeswap.json"
    a = AdverseSelectionTracker(persist_path=path, expected_mode="live")
    a.record_fill(_mk_fill("0.55"), Decimal("0.50"))
    assert path.exists()

    # New tracker with a different mode
    b = AdverseSelectionTracker(persist_path=path, expected_mode="paper")
    n = b.load()
    assert n == 0  # refused
    assert len(b.history) == 0


def test_same_mode_loads(tmp_path):
    """A snapshot saved as 'paper' loads cleanly into a 'paper' tracker."""
    path = tmp_path / "samemode.json"
    a = AdverseSelectionTracker(persist_path=path, expected_mode="paper")
    a.record_fill(_mk_fill("0.55"), Decimal("0.50"))

    b = AdverseSelectionTracker(persist_path=path, expected_mode="paper")
    n = b.load()
    assert n == 1


def test_legacy_snapshot_without_mode_loads(tmp_path):
    """Snapshots from before the mode tag was introduced have no
    `mode` field. Backwards-compat: accept once, then the next save
    will rewrite with the current tag."""
    import json as _json

    path = tmp_path / "legacy.json"
    payload = {
        "window": 50,
        "history": [{
            "fill_price": "0.55",
            "mid_at_fill": "0.50",
            "side": "yes",
            "ts": "2026-05-07T13:00:00+00:00",
            "realised": None,
        }],
        # NO "mode" key — legacy
    }
    path.write_text(_json.dumps(payload), encoding="utf-8")

    b = AdverseSelectionTracker(persist_path=path, expected_mode="live")
    assert b.load() == 1


def test_save_includes_mode_tag(tmp_path):
    """After save, the file's payload must contain mode: <expected>."""
    import json as _json

    path = tmp_path / "withmode.json"
    a = AdverseSelectionTracker(persist_path=path, expected_mode="paper")
    a.record_fill(_mk_fill("0.55"), Decimal("0.50"))
    payload = _json.loads(path.read_text(encoding="utf-8"))
    assert payload["mode"] == "paper"


# ---- R10: decimal quantization in settle_realised --------------------------


def test_settle_realised_quantizes_to_4dp(tmp_path):
    """Long-running trackers should not accumulate trailing-digit noise.
    Verify settle_realised stores .quantize(Decimal('0.0001'))."""
    path = tmp_path / "quantize.json"
    a = AdverseSelectionTracker(persist_path=path, expected_mode="paper")
    # Use prices that, naive-subtracted, would have > 4dp
    fill = _mk_fill("0.55555")  # 5dp
    a.record_fill(fill, Decimal("0.50001"))  # 5dp
    fill_ts = a.history[0].ts
    a.settle_realised({fill_ts: Decimal("0.40004")})
    realised = a.history[0].realised
    # 0.55555 - 0.40004 = 0.15551 → quantized to 4dp: 0.1555
    # (ROUND_HALF_EVEN — banker's rounding default)
    assert realised is not None
    # Check it has at most 4 decimal places — exponent ≥ -4
    exp = realised.as_tuple().exponent
    assert exp >= -4, f"realised exponent={exp}, expected ≥ -4"


# ---- Session 14 T2: venue-aware tracker -----------------------------------


def _mk_fill_venue(
    venue: str = "kalshi",
    price: str = "0.55",
    *,
    fill_time: Optional[datetime] = None,
) -> Fill:
    """Helper to build a Fill with explicit venue tag.

    Audit-35: `fill_time` kwarg added. Pre-fix the helper hard-coded
    `datetime.now()` for every call — two back-to-back calls in the
    same microsecond landed at the same `ts`, and downstream tests
    that key dicts by ts (e.g. settle_realised) collapsed two records
    into one. Pass distinct fill_times when testing multi-record
    behavior.
    """
    return Fill(
        market_ticker="T-X-Y",
        side="yes",
        action="buy",
        quantity=10,
        fill_price=Decimal(price),
        fee=Decimal("0"),
        fill_time=fill_time or datetime.now(timezone.utc),
        simulated=True,
        client_order_id=f"pmq-test-{venue}-{datetime.now(timezone.utc).timestamp()}",
        rationale="venue test",
        venue=venue,
    )


def test_record_fill_captures_venue(tmp_path):
    """record_fill copies the Fill's venue tag onto the _AdverseRecord."""
    path = tmp_path / "venue.json"
    a = AdverseSelectionTracker(persist_path=path, expected_mode="paper")
    a.record_fill(_mk_fill_venue("kalshi", "0.55"), Decimal("0.50"))
    a.record_fill(_mk_fill_venue("polymarket", "0.62"), Decimal("0.60"))
    assert a.history[0].venue == "kalshi"
    assert a.history[1].venue == "polymarket"


def test_average_realised_filters_by_venue(tmp_path):
    """When multiple venues feed records, average_realised(venue=)
    isolates each side. Critical: the Kalshi LIP MM must NOT widen
    based on PM fills.

    Audit-35 (2026-05-23): explicit distinct fill_times required.
    Pre-fix the helper used `datetime.now()` for both fills, which
    landed in the same microsecond on modern hardware. `settle_realised`
    keys the backfill dict by ts, so collision → only one record
    updated → test fails with `-0.0500 != 0.0250`. Now each fixture
    fill carries a hand-set, distinct ts.
    """
    from datetime import timedelta as _td
    path = tmp_path / "filter.json"
    a = AdverseSelectionTracker(persist_path=path, expected_mode="paper")
    t0 = datetime.now(timezone.utc)
    # Kalshi side: adverse selection of 0.10 (paid more than fair)
    fk = _mk_fill_venue("kalshi", "0.55", fill_time=t0)
    a.record_fill(fk, Decimal("0.50"))  # mid_at_fill
    # Polymarket side: adverse selection of -0.05 (favorable fill)
    fp = _mk_fill_venue(
        "polymarket", "0.55", fill_time=t0 + _td(seconds=1),
    )
    a.record_fill(fp, Decimal("0.55"))
    # Backfill realised values
    a.settle_realised({
        a.history[0].ts: Decimal("0.45"),  # Kalshi: 0.55 - 0.45 = +0.10 adverse
        a.history[1].ts: Decimal("0.60"),  # PM: 0.55 - 0.60 = -0.05 favorable
    })
    # All-venue average: (+0.10 + -0.05) / 2 = +0.025
    all_avg = a.average_realised()
    assert all_avg == Decimal("0.0250")
    # Kalshi-filtered: just +0.10
    k_avg = a.average_realised(venue="kalshi")
    assert k_avg == Decimal("0.1000")
    # PM-filtered: just -0.05
    p_avg = a.average_realised(venue="polymarket")
    assert p_avg == Decimal("-0.0500")


def test_load_preserves_venue(tmp_path):
    """Persisted snapshot includes venue; reload restores it."""
    path = tmp_path / "preserve.json"
    a = AdverseSelectionTracker(persist_path=path, expected_mode="paper")
    a.record_fill(_mk_fill_venue("polymarket", "0.55"), Decimal("0.50"))
    b = AdverseSelectionTracker(persist_path=path, expected_mode="paper")
    b.load()
    assert len(b.history) == 1
    assert b.history[0].venue == "polymarket"


def test_legacy_record_without_venue_defaults_to_kalshi(tmp_path):
    """Pre-T2 snapshots have no `venue` field. Load grace: default
    to 'kalshi' (the only venue at the time those records were saved)."""
    import json as _json

    path = tmp_path / "legacy_venue.json"
    payload = {
        "window": 50,
        "mode": "paper",
        "history": [
            {
                "fill_price": "0.55",
                "mid_at_fill": "0.50",
                "side": "yes",
                "ts": "2026-05-07T13:00:00+00:00",
                "realised": "0.05",
                # NO venue field
            }
        ],
    }
    path.write_text(_json.dumps(payload), encoding="utf-8")
    b = AdverseSelectionTracker(persist_path=path, expected_mode="paper")
    b.load()
    assert b.history[0].venue == "kalshi"
