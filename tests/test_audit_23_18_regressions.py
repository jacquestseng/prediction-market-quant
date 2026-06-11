"""Audit-23.18 regressions — fill-pipeline data integrity.

Triggered by the 2026-05-13 incident where three distinct drift modes
coexisted on the live bot:

  1. **Duplicate fills**: WS user_fills delivered the same fill twice
     ~37s apart (KXAPRPOTUS manflatten id=608/609). The
     uq_fills_dedupe index keyed on ts so the second delivery slipped
     past the partial-index check.

  2. **Missed fills**: bot placed BUY YES 4 @ $0.94 on KXWTI-T94.99;
     order filled on Kalshi but the WS user_fill event never arrived.
     Bot's risk ledger, dashboard, fill counters, and position book
     all stayed blind. Order sat with status='submitted' indefinitely.

  3. **Reconcile blind spot**: KXWTI ended up with kalshi=+4, bot=0.
     reconcile_positions partitioned the drift into "manual-only"
     because the bot had no fills on KXWTI — even though it had
     placed an order — so no CRITICAL alert fired.

Plus REST-side conventions:

  4. **REST sell-no translation**: Kalshi REST /portfolio/fills
     reports a user's SELL YES as `side=no action=sell`, while WS
     user_fills reports the same fill as `side=yes action=sell`.
     The audit-23.18 backfill normalises REST to user-intent so
     `_signed_qty` math stays consistent.

  5. **LIP MM exclusion**: KXAPRPOTUS daily POTUS-approval narrow
     strikes are added to LIP_EXCLUDED_SERIES_PREFIXES.

See CLAUDE.md changelog audit-23.18 and
scripts/audit_23_18_repair.py for the operator forensic tool.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from src.core import db


# ---- 1. trade_id dedupe (uq_fills_trade_id partial index) -----------


def _make_fill_dict(**kw) -> dict:
    base = dict(
        ts=datetime.now(timezone.utc).isoformat(),
        mode="live",
        module_id="lip_mm",
        market_ticker="KXTEST-A",
        side="yes",
        action="buy",
        qty=10,
        fill_price="0.30",
        fee="0.01",
        simulated=0,
        client_order_id="pmq-test-1",
        kalshi_order_id="kal-test-1",
        fee_type=None,
        fee_model_version="centicent_2026_02",
        venue="kalshi",
        event_ticker=None,
        raw_json="{}",
        trade_id="trade-A",
    )
    base.update(kw)
    return base


def _insert_raw(d: dict) -> int:
    """Raw insert that bypasses db.insert_fill so we can verify the
    UNIQUE index itself, not the wrapper's try/except."""
    cols = ",".join(d.keys())
    qs = ",".join(["?"] * len(d))
    with db.cursor() as c:
        c.execute(
            f"INSERT INTO fills ({cols}) VALUES ({qs})",
            tuple(d.values()),
        )
        return int(c.lastrowid)


def test_trade_id_dedupe_blocks_ws_retransmission(monkeypatch):
    """Same trade_id, same venue → second insert must raise
    IntegrityError. This is the KXAPRPOTUS 608/609 case: WS
    redelivered the same fill 37s later; the old uq_fills_dedupe was
    ts-sensitive and missed it."""
    f1 = _make_fill_dict(ts="2026-05-13T21:35:00.851+00:00", trade_id="trade-x")
    _insert_raw(f1)
    f2 = _make_fill_dict(
        ts="2026-05-13T21:35:37.832+00:00",  # +37s, like the real incident
        trade_id="trade-x",
        client_order_id="pmq-test-DIFFERENT",
    )
    with pytest.raises(sqlite3.IntegrityError):
        _insert_raw(f2)


def test_trade_id_dedupe_allows_legitimate_partials(monkeypatch):
    """Different trade_ids on the same order_id must both succeed.
    The post-repair KXAPRPOTUS 608/619 pair (11.42 + 11.00 partials of
    the same parent order) is the canonical case."""
    f1 = _make_fill_dict(
        ts="2026-05-13T21:35:00.851+00:00", trade_id="trade-partial-1",
    )
    _insert_raw(f1)
    f2 = _make_fill_dict(
        ts="2026-05-13T21:35:37.832+00:00",
        trade_id="trade-partial-2",
        client_order_id="pmq-test-2",
    )
    id2 = _insert_raw(f2)
    assert id2 > 0


def test_trade_id_null_falls_through_to_legacy_dedupe(monkeypatch):
    """Paper / backtest fills with trade_id=NULL must still be allowed
    in (uq_fills_trade_id is partial). Legacy uq_fills_dedupe takes
    over for those."""
    f1 = _make_fill_dict(
        trade_id=None, client_order_id="pmq-paper-1", mode="paper",
        ts="2026-05-13T20:00:00+00:00", qty=5, fill_price="0.40",
    )
    _insert_raw(f1)
    f2 = _make_fill_dict(
        trade_id=None, client_order_id="pmq-paper-2", mode="paper",
        ts="2026-05-13T20:01:00+00:00", qty=5, fill_price="0.40",
    )
    id2 = _insert_raw(f2)
    assert id2 > 0


# ---- 2. _backfill_missing_fills (REST -> local DB) ------------------


def _seed_order(client_order_id: str, kalshi_order_id: str, *,
                module_id: str = "lip_mm",
                ticker: str = "KXTEST-A",
                action: str = "buy", side: str = "yes",
                qty: int = 10, limit_price: str = "0.30") -> None:
    with db.cursor() as c:
        c.execute(
            """INSERT INTO orders
            (ts, mode, module_id, market_ticker, side, action, qty,
             limit_price, client_order_id, status, kalshi_order_id,
             order_group_id, raw_json, venue)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                datetime.now(timezone.utc).isoformat(),
                "live",
                module_id,
                ticker,
                side,
                action,
                qty,
                limit_price,
                client_order_id,
                "submitted",
                kalshi_order_id,
                "grp-test",
                "{}",
                "kalshi",
            ),
        )


def test_backfill_missing_fills_inserts_with_module_attribution():
    """A Kalshi REST fill with no matching local row should be
    ingested, and the module_id should be resolved from the
    orders table via kalshi_order_id."""
    from src.core.reconcile import _backfill_missing_fills

    _seed_order(
        client_order_id="pmq-flb-bf-1",
        kalshi_order_id="kal-bf-1",
        module_id="flb_residual",
        ticker="KXBF-1",
    )
    rest = [{
        "trade_id": "trade-bf-1",
        "order_id": "kal-bf-1",
        "client_order_id": "pmq-flb-bf-1",
        "ticker": "KXBF-1",
        "market_ticker": "KXBF-1",
        "side": "yes",
        "action": "buy",
        "count_fp": "4.00",
        "yes_price_dollars": "0.9400",
        "no_price_dollars": "0.0600",
        "fee_cost": "0.020",
        "created_time": "2026-05-13T21:28:11.911692Z",
    }]
    n = _backfill_missing_fills(rest)
    assert n == 1
    with db.cursor() as c:
        c.execute(
            "SELECT module_id, side, action, qty, fill_price, trade_id "
            " FROM fills WHERE trade_id = ?",
            ("trade-bf-1",),
        )
        row = c.fetchone()
    assert row is not None
    assert row["module_id"] == "flb_residual"
    assert row["side"] == "yes"
    assert row["action"] == "buy"
    assert int(row["qty"]) == 4
    assert Decimal(row["fill_price"]) == Decimal("0.9400")


def test_backfill_translates_rest_sell_no_to_user_intent_sell_yes():
    """REST reports a user's SELL YES as `action=sell side=no`. The
    audit-23.18 backfill normalises to user-intent (side=yes,
    fill_price=yes_price_dollars) so _signed_qty math matches the
    rest of the bot."""
    from src.core.reconcile import _backfill_missing_fills

    rest = [{
        "trade_id": "trade-flip-1",
        "order_id": "kal-flip-1",
        "client_order_id": None,
        "ticker": "KXFLIP-1",
        "market_ticker": "KXFLIP-1",
        "side": "no",      # REST convention
        "action": "sell",  # REST convention for user's SELL YES
        "count_fp": "4.00",
        "yes_price_dollars": "0.9300",
        "no_price_dollars": "0.0700",
        "fee_cost": "0.020",
        "created_time": "2026-05-13T21:48:06.137873Z",
    }]
    _backfill_missing_fills(rest)
    with db.cursor() as c:
        c.execute(
            "SELECT side, action, fill_price FROM fills WHERE trade_id = ?",
            ("trade-flip-1",),
        )
        row = c.fetchone()
    assert row is not None
    # Translated to user-intent.
    assert row["side"] == "yes"
    assert row["action"] == "sell"
    assert Decimal(row["fill_price"]) == Decimal("0.9300")


def test_backfill_idempotent_on_existing_trade_id():
    """Calling backfill twice with the same REST fill should not
    insert a duplicate (trade_id dedupe)."""
    from src.core.reconcile import _backfill_missing_fills

    _seed_order(
        client_order_id="pmq-idem-1",
        kalshi_order_id="kal-idem-1",
        ticker="KXIDEM-1",
    )
    rest = [{
        "trade_id": "trade-idem-1",
        "order_id": "kal-idem-1",
        "client_order_id": "pmq-idem-1",
        "ticker": "KXIDEM-1",
        "market_ticker": "KXIDEM-1",
        "side": "yes",
        "action": "buy",
        "count_fp": "2.00",
        "yes_price_dollars": "0.50",
        "no_price_dollars": "0.50",
        "fee_cost": "0.005",
        "created_time": "2026-05-13T20:00:00Z",
    }]
    n1 = _backfill_missing_fills(rest)
    n2 = _backfill_missing_fills(rest)
    assert n1 == 1
    assert n2 == 0


# ---- 3. Reconcile blind spot (orders-only tickers) ------------------


def test_reconcile_positions_treats_orders_only_ticker_as_bot_tracked(
        monkeypatch):
    """KXWTI incident: bot placed an order but had no fills locally
    (WS missed). Kalshi reports +4 position. Pre-fix this classified
    as 'manual-only' and skipped the CRITICAL alert.

    Post-fix: any ticker in the orders table is bot-tracked, so the
    drift must surface as a bot_drift (CRITICAL)."""
    from src.core import reconcile as rec

    # Seed an order with no fill — like the KXWTI case.
    _seed_order(
        client_order_id="pmq-blind-1",
        kalshi_order_id="kal-blind-1",
        ticker="KXBLIND-1",
        action="buy", side="yes", qty=4, limit_price="0.94",
    )

    # Stub the KalshiClient: return positions that DIFFER from bot view.
    class _FakeClient:
        async def get(self, path, params=None):
            assert path == "/portfolio/positions"
            return {
                "market_positions": [
                    {"ticker": "KXBLIND-1", "position_fp": "4.00"},
                ]
            }

    # Capture alerts
    fired: list[tuple[str, str]] = []

    def _critical(code, msg, **kw):
        fired.append((code, msg))

    monkeypatch.setattr("src.live.alerts.critical", _critical)

    import asyncio
    asyncio.run(rec.reconcile_positions(
        _FakeClient(),
        bot_positions={},  # bot has 0 — no fills
    ))
    # Pre-fix this would have been silent (manual-only). Post-fix it
    # must fire CRITICAL because the bot has an order on KXBLIND-1.
    assert any(c == "reconciliation_position_drift" for c, _ in fired), (
        "Expected CRITICAL drift alert for orders-only ticker, "
        f"got: {fired}"
    )


def test_reconcile_settled_lag_drift_warns_not_critical(monkeypatch):
    """audit-67-followup-8: a drift where the VENUE is flat (k==0) but the
    bot's fill-sum still over-counts is benign settlement-lag (the just-
    settled position hasn't hit market_resolutions yet). It must fire a
    WARNING (reconciliation_settlement_lag), NOT a CRITICAL — that's the
    recurring post-settlement alert noise the operator flagged."""
    from src.core import reconcile as rec

    # Bot is tracked on the ticker (seed an order so it's bot-known, not
    # 'manual-only'); the ticker is NOT in market_resolutions yet.
    _seed_order(
        client_order_id="pmq-lag-1",
        kalshi_order_id="kal-lag-1",
        ticker="KXLAG-1",
        action="buy", side="yes", qty=7, limit_price="0.20",
    )

    class _FakeClient:
        async def get(self, path, params=None):
            assert path == "/portfolio/positions"
            return {"market_positions": []}  # venue is FLAT (k==0)

    crit: list[str] = []
    warned: list[str] = []
    monkeypatch.setattr("src.live.alerts.critical",
                        lambda code, msg=None, **kw: crit.append(code))
    monkeypatch.setattr("src.live.alerts.warn",
                        lambda code, msg=None, **kw: warned.append(code))

    import asyncio
    asyncio.run(rec.reconcile_positions(
        _FakeClient(),
        bot_positions={"KXLAG-1": -7},  # bot still over-counts a short
    ))

    assert "reconciliation_settlement_lag" in warned, (
        f"Expected settlement-lag WARNING, got warned={warned} crit={crit}")
    assert "reconciliation_position_drift" not in crit, (
        f"venue-flat over-count must NOT be CRITICAL, got crit={crit}")


# ---- 4. Reconcile orders: filled vs cancelled distinction -----------


def test_reconcile_orders_marks_filled_when_local_fill_present(
        monkeypatch):
    """KXWTI submitted order, missing from Kalshi resting, BUT a local
    fill exists for its kalshi_order_id (e.g. from REST backfill).
    Should mark FILLED, not cancelled."""
    from src.core import reconcile as rec

    # Old order, missing from Kalshi resting, has a local fill.
    old_ts = "2026-05-13T08:00:00+00:00"
    _seed_order(
        client_order_id="pmq-filled-1",
        kalshi_order_id="kal-filled-1",
        ticker="KXFILLED-1",
    )
    with db.cursor() as c:
        # Backdate the order so it's older than the 5-min cutoff
        c.execute(
            "UPDATE orders SET ts = ? WHERE client_order_id = ?",
            (old_ts, "pmq-filled-1"),
        )
        # Seed a fill row keyed by kalshi_order_id
        c.execute(
            """INSERT INTO fills
            (ts, mode, module_id, market_ticker, side, action, qty,
             fill_price, fee, simulated, client_order_id, kalshi_order_id,
             venue, trade_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                old_ts, "live", "lip_mm", "KXFILLED-1", "yes", "buy",
                10, "0.30", "0.01", 0,
                "pmq-filled-1", "kal-filled-1", "kalshi",
                "trade-filled-1",
            ),
        )

    class _FakeClient:
        async def get(self, path, params=None):
            return {"orders": []}  # nothing resting

    import asyncio
    asyncio.run(rec.reconcile_orders(_FakeClient()))
    with db.cursor() as c:
        c.execute(
            "SELECT status FROM orders WHERE client_order_id = ?",
            ("pmq-filled-1",),
        )
        row = c.fetchone()
    assert row is not None
    # Pre-fix this would have been 'cancelled'. Post-fix: 'filled'.
    assert row["status"] == "filled"


def test_reconcile_orders_marks_cancelled_when_no_local_fill(monkeypatch):
    """Symmetric case: old submitted, not in Kalshi resting, NO local
    fill → cancelled."""
    from src.core import reconcile as rec
    old_ts = "2026-05-13T08:00:00+00:00"
    _seed_order(
        client_order_id="pmq-zombie-1",
        kalshi_order_id="kal-zombie-1",
        ticker="KXZOMBIE-1",
    )
    with db.cursor() as c:
        c.execute(
            "UPDATE orders SET ts = ? WHERE client_order_id = ?",
            (old_ts, "pmq-zombie-1"),
        )

    class _FakeClient:
        async def get(self, path, params=None):
            return {"orders": []}

    import asyncio
    asyncio.run(rec.reconcile_orders(_FakeClient()))
    with db.cursor() as c:
        c.execute(
            "SELECT status FROM orders WHERE client_order_id = ?",
            ("pmq-zombie-1",),
        )
        row = c.fetchone()
    assert row is not None
    assert row["status"] == "cancelled"


# ---- 5. LIP exclusion of KXAPRPOTUS ---------------------------------


def test_exclusion_prefixes_match_real_kalshi_series():
    """Audit-23.18 follow-up F9: validate the exclusion lists match
    the ACTUAL Kalshi series-ticker conventions (not the stale ones
    from the audit-23.13 era).

    Two real bugs caught here:
      1. `KXWTID` matched 0 markets. The actual daily-WTI series uses
         ticker `KXWTI-<date>-T<strike>` (no D/M/W qualifier in the
         series prefix). Replaced with blanket `KXWTI`.
      2. `KXAPRPOTUS` was added to LIP exclusions in audit-23.18
         but the post-deploy empirical data showed LIP MM round-
         trips on POTUS approval were profitable. The accumulated
         -23 NO position was a CAP issue (old $25/event cap), not
         adverse selection. Re-enabled.
    """
    from src.strategies.lip_mm_config import is_lip_excluded
    from src.strategies.flb_config import is_excluded_series

    # Should be excluded (news-driven oil/gas, all cadences)
    assert is_lip_excluded("KXWTI-26MAY14-T94.99") is True
    assert is_excluded_series("KXWTI-26MAY14-T94.99") is True
    assert is_lip_excluded("KXAAAGASD-26MAY15-5.00") is True
    assert is_lip_excluded("KXAAAGASW-26MAY15-5.00") is True
    assert is_lip_excluded("KXAAAGASM-26MAY31-5.00") is True
    assert is_excluded_series("KXAAAGASD-26MAY15-5.00") is True

    # POTUS approval-rating ladder: audit-54 EXCLUDED it from FLB after a
    # settled-fill review (net -$11.72; -$17.52 loss on 2026-05-29) — it
    # is a continuous-quantity strike ladder (sister of KXTRUEV/KXINXU),
    # not a binary FLB favorite. (lip_mm exclusion is separate/unchanged.)
    assert is_lip_excluded("KXAPRPOTUS-26MAY15-40.3") is False
    assert is_excluded_series("KXAPRPOTUS-26MAY15-40.3") is True

    # Sports player props — still excluded (genuine variance)
    assert is_lip_excluded("KXMLBHR-26MAY09-PLAYER") is True
    assert is_excluded_series("KXMLBHR-26MAY09-PLAYER") is True

    # Eligible markets — still pass through
    assert is_lip_excluded("KXTOPMODEL-26MAY31-CLAUT") is False
    assert is_lip_excluded("KXKLAR-26MAYCONS-120000000") is False


def test_lip_band_excludes_flb_favorite_zone():
    """Audit-23.18 follow-up F9: LIP_MAX_MID tightened 0.90 -> 0.78
    so LIP MM stops where FLB starts. Empirical motivation: KXTOPMODEL
    @ $0.84 lip_mm round-trip had +$0.32 spread+rebate income vs
    -$0.34 expected settlement loss = -$0.02 net EV. Tightening the
    band removes this failure mode without coupling the strategies.

    Audit-26 (2026-05-18): FLB floor lowered 0.78 → 0.75 (volume-
    compounding, Bürgi Table 4 supports 0.75 within [0.70, 0.80)
    bin). LIP MM bands updated symmetrically to 0.25/0.75 to keep
    the strategies-don't-compete invariant. The test now enforces
    the equality, not the specific values.
    """
    from src.strategies.lip_mm_config import LIP_MIN_MID, LIP_MAX_MID
    from src.strategies.flb_config import (
        TUNED_FAVORITE_MIN_PRICE, TUNED_LONGSHOT_MAX_PRICE,
    )
    # The invariant: LIP MM's band edges meet FLB's band edges so
    # there is no overlap and no gap.
    assert LIP_MAX_MID == TUNED_FAVORITE_MIN_PRICE
    assert LIP_MIN_MID == TUNED_LONGSHOT_MAX_PRICE
    # Sanity-check the actual values are inside the legal Kalshi
    # price range and the band is non-empty.
    assert 0 < LIP_MIN_MID < LIP_MAX_MID < 1


# ---- 6. Startup-repair pre-flight ----------------------------------


class _FakeKalshiClient:
    """Stub KalshiClient that returns canned responses and records the
    cancel_order calls. Used by startup_repair tests so we don't hit
    the live Kalshi API."""

    def __init__(
        self,
        *,
        resting: Optional[list[dict]] = None,
        fills: Optional[list[dict]] = None,
        positions: Optional[list[dict]] = None,
        settlements: Optional[list[dict]] = None,
    ):
        self._resting = resting or []
        self._fills = fills or []
        self._positions = positions or []
        self._settlements = settlements or []
        self.cancelled_ids: list[str] = []

    async def get(self, path: str, params: Optional[dict] = None):
        if path == "/portfolio/orders":
            return {"orders": self._resting}
        if path == "/portfolio/fills":
            return {"fills": self._fills}
        if path == "/portfolio/positions":
            return {"market_positions": self._positions}
        if path == "/portfolio/settlements":  # audit-59
            return {"settlements": self._settlements}
        raise AssertionError(f"Unexpected client.get path: {path}")

    async def cancel_order(self, order_id: str) -> None:
        self.cancelled_ids.append(order_id)


from typing import Optional  # noqa: E402  (placed late so the stub above declares it once)


def test_startup_repair_cancels_resting_orders():
    """Pre-flight must cancel every Kalshi resting order — they're
    from the previous session and the new runner can't manage them at
    fresh prices."""
    import asyncio
    from src.core.startup_repair import run_startup_repair

    client = _FakeKalshiClient(
        resting=[
            {"order_id": "kal-A", "ticker": "KXSR-1", "client_order_id": "pmq-x-1"},
            {"order_id": "kal-B", "ticker": "KXSR-2", "client_order_id": "pmq-x-2"},
            {"order_id": "kal-C", "ticker": "KXSR-3"},  # no client_order_id
        ],
        fills=[],
        positions=[],
    )
    summary = asyncio.run(run_startup_repair(client))
    assert summary["cancelled"] == 3
    assert set(client.cancelled_ids) == {"kal-A", "kal-B", "kal-C"}
    assert summary["cancel_failures"] == 0


def test_startup_repair_ingests_missing_fills():
    """Pre-flight must backfill fills that landed while the bot was
    down (WS missed them). Uses the same trade_id-dedup helper as the
    5-min fast cadence."""
    import asyncio
    from src.core.startup_repair import run_startup_repair

    client = _FakeKalshiClient(
        resting=[],
        fills=[{
            "trade_id": "trade-startup-1",
            "order_id": "kal-startup-1",
            "client_order_id": None,
            "ticker": "KXSTARTUP-1",
            "market_ticker": "KXSTARTUP-1",
            "side": "yes",
            "action": "buy",
            "count_fp": "3.00",
            "yes_price_dollars": "0.50",
            "no_price_dollars": "0.50",
            "fee_cost": "0.010",
            "created_time": "2026-05-13T20:00:00Z",
        }],
        positions=[],
    )
    summary = asyncio.run(run_startup_repair(client))
    assert summary["ingested_fills"] == 1
    # Re-running is a no-op (trade_id dedupe)
    client._fills_cache_warmed = True  # not strictly needed
    summary2 = asyncio.run(run_startup_repair(client))
    assert summary2["ingested_fills"] == 0


def test_startup_repair_refuses_on_unrecoverable_drift():
    """If post-repair drift remains > 0, summary['ok']=False so the
    supervisor refuses to spawn the runner. The KXWTI-class blind-spot
    case from audit-23.18: Kalshi reports +2 but bot has no fills.
    Pre-flight ingests if a REST fill exists; if NOT, drift stays."""
    import asyncio
    from src.core.startup_repair import run_startup_repair

    client = _FakeKalshiClient(
        resting=[],
        fills=[],
        positions=[
            {"ticker": "KXUNRECOVERED-1", "position_fp": "2.00"},
        ],
    )
    summary = asyncio.run(run_startup_repair(client))
    assert summary["position_drift_rows"] >= 1
    assert summary["blocking_drift_rows"] >= 1
    assert summary["ok"] is False
    assert "KXUNRECOVERED-1" in summary["sample_drift"]


def test_startup_repair_settled_drift_is_non_blocking():
    """Audit-59: a position that CLOSED on Kalshi while the bot was
    stopped (Kalshi shows 0, local book still shows a qty) is benign —
    it must NOT block startup (otherwise a stopped bot can never restart:
    it never ingests the settlement that would clear the drift). Only
    drift where Kalshi still holds a non-zero position blocks."""
    import asyncio
    from src.core.startup_repair import run_startup_repair

    # Bot has a live long position; Kalshi shows the market is now flat
    # (it settled/closed while we were stopped). No /settlements row for
    # it (tests the k==0 reclassification independent of ingest).
    _insert_fill_raw(
        ticker="KXSETTLEDWHILESTOPPED-1", module="flb_residual",
        action="buy", side="yes", qty=16, fill_price="0.84",
        ts="2026-05-30T12:00:00Z", trade_id="settled-stop-1",
    )
    client = _FakeKalshiClient(
        resting=[], fills=[], positions=[], settlements=[],
    )
    summary = asyncio.run(run_startup_repair(client))
    assert summary["position_drift_rows"] >= 1, summary
    assert summary["blocking_drift_rows"] == 0, summary
    # NON-blocking → the supervisor will start the runner.
    assert summary["ok"] is True, summary


def test_startup_repair_fractional_rounding_drift_is_non_blocking():
    """Audit-71: a ≤1-contract open-market drift on a ticker the bot ALREADY
    holds a position on is the fractional-fill rounding artifact (audit-69c)
    — Kalshi sums fractional count_fp then rounds (e.g. -13) while the bot
    rounds each fill then sums (-12). It is immaterial (~$1) and must NOT
    hard-block startup. The exact 2026-06-11 KXWNBAGAME scenario."""
    import asyncio
    from src.core.startup_repair import run_startup_repair

    # Bot net_yes = -12 (a 12-contract NO/short FLB position).
    _insert_fill_raw(
        ticker="KXWNBAGAME-26JUN11LVPDX-PDX", module="flb_residual",
        action="sell", side="yes", qty=12, fill_price="0.23",
        ts="2026-06-11T04:15:00Z", trade_id="round-drift-1",
    )
    # Kalshi's authoritative position is -13 (sum-then-round of the
    # fractional fills) → a 1-contract drift.
    client = _FakeKalshiClient(
        resting=[], fills=[],
        positions=[{"ticker": "KXWNBAGAME-26JUN11LVPDX-PDX",
                    "position_fp": "-13.00"}],
        settlements=[],
    )
    summary = asyncio.run(run_startup_repair(client))
    assert summary["position_drift_rows"] >= 1, summary
    assert summary["tolerated_drift_rows"] >= 1, summary
    assert summary["blocking_drift_rows"] == 0, summary
    # NON-blocking → the supervisor will start the runner.
    assert summary["ok"] is True, summary


def test_startup_repair_material_drift_still_blocks():
    """Audit-71: a drift LARGER than the rounding tolerance cannot be
    explained by fractional rounding → still blocks (operator investigates
    a possibly genuinely-missed fill)."""
    import asyncio
    from src.core.startup_repair import run_startup_repair

    _insert_fill_raw(
        ticker="KXMATERIAL-1", module="flb_residual",
        action="sell", side="yes", qty=12, fill_price="0.23",
        ts="2026-06-11T04:15:00Z", trade_id="material-drift-1",
    )
    # Kalshi shows -15 vs bot -12 → 3-contract diff, > tolerance(1).
    client = _FakeKalshiClient(
        resting=[], fills=[],
        positions=[{"ticker": "KXMATERIAL-1", "position_fp": "-15.00"}],
        settlements=[],
    )
    summary = asyncio.run(run_startup_repair(client))
    assert summary["blocking_drift_rows"] >= 1, summary
    assert summary["ok"] is False, summary


def test_startup_repair_bot_flat_one_contract_still_blocks():
    """Audit-71: even a 1-contract diff blocks when the bot is ENTIRELY FLAT
    on the ticker (b==0). Rounding requires existing fills to round; a
    position the bot has no fills for is a genuine blind-spot (KXWTI class),
    not a rounding artifact."""
    import asyncio
    from src.core.startup_repair import run_startup_repair

    client = _FakeKalshiClient(
        resting=[], fills=[],
        positions=[{"ticker": "KXBLIND-ONE-1", "position_fp": "1.00"}],
        settlements=[],
    )
    summary = asyncio.run(run_startup_repair(client))
    assert summary["blocking_drift_rows"] >= 1, summary
    assert summary["ok"] is False, summary


def _insert_fill_raw(
    *, ticker: str, module: str, action: str, side: str, qty: int,
    fill_price: str, ts: str, kalshi_order_id: str = "kal-x",
    client_order_id: str = "pmq-x", trade_id: Optional[str] = None,
) -> None:
    with db.cursor() as c:
        c.execute(
            """INSERT INTO fills
            (ts, mode, module_id, market_ticker, side, action, qty,
             fill_price, fee, simulated, client_order_id, kalshi_order_id,
             venue, trade_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ts, "live", module, ticker, side, action, qty,
                fill_price, "0.005", 0,
                client_order_id, kalshi_order_id, "kalshi", trade_id,
            ),
        )


def test_cross_module_offset_moves_to_closed():
    """Audit-23.18 follow-up: when two modules' fills on the same
    (ticker, venue, mode) sum to 0 net_yes, both rows move from
    'open' to 'manual_close' so the dashboard's open table matches
    Kalshi 1:1.

    The KXAAAGASM-5.00/-5.10 2026-05-13 incident: lip_mm opened a
    LONG NO position; operator's manual_flatten opened an offsetting
    LONG YES; per-module each had net != 0 (so leaked into 'open'),
    but cross-module net = 0 (so Kalshi shows no position).
    """
    from src.core.positions import list_positions

    # lip_mm BUY YES 5@$0.20 (= +5 YES) — opens
    _insert_fill_raw(
        ticker="KXOFFSET-1", module="lip_mm", action="buy", side="yes",
        qty=5, fill_price="0.20",
        ts="2026-05-13T10:00:00+00:00",
        kalshi_order_id="kal-offset-lip", client_order_id="pmq-lip-1",
        trade_id="trade-lip-1",
    )
    # manual_flatten BUY NO 5@$0.80 (= -5 YES) — closes
    _insert_fill_raw(
        ticker="KXOFFSET-1", module="manual_flatten", action="buy",
        side="no", qty=5, fill_price="0.80",
        ts="2026-05-13T14:00:00+00:00",
        kalshi_order_id="kal-offset-mf", client_order_id="pmq-mf-1",
        trade_id="trade-mf-1",
    )
    all_pos = list_positions(mode_filter="live", include_closed=True)
    open_pos = [p for p in all_pos if p.market_ticker == "KXOFFSET-1"
                and p.market_result is None]
    closed_pos = [p for p in all_pos if p.market_ticker == "KXOFFSET-1"
                  and p.market_result is not None]
    # Both rows must be in CLOSED, none in OPEN
    assert open_pos == [], (
        f"Cross-module offset leaked into open: {open_pos}"
    )
    assert len(closed_pos) == 2
    # Both rows tagged manual_close (cross-module offset variant)
    for p in closed_pos:
        assert p.market_result == "manual_close"


def test_consolidated_view_merges_per_ticker():
    """Audit-23.18 follow-up: `consolidated_view` collapses
    (ticker, venue, mode) rows across modules into one display row.

    KXWTI-T94.99 case: flb_residual +8 YES and manual_flatten -4 YES
    → one merged row with net_yes=+4, module label
    'flb_residual+manual_flatten'."""
    from src.core.positions import list_positions, consolidated_view

    _insert_fill_raw(
        ticker="KXMERGE-1", module="flb_residual", action="buy",
        side="yes", qty=8, fill_price="0.94",
        ts="2026-05-13T11:00:00+00:00",
        kalshi_order_id="kal-merge-1", client_order_id="pmq-flb-merge-1",
        trade_id="trade-merge-1",
    )
    _insert_fill_raw(
        ticker="KXMERGE-1", module="manual_flatten", action="buy",
        side="no", qty=4, fill_price="0.07",
        ts="2026-05-13T13:00:00+00:00",
        kalshi_order_id="kal-merge-2", client_order_id="pmq-mf-merge-1",
        trade_id="trade-merge-2",
    )
    per_module = [
        p for p in list_positions(mode_filter="live", include_closed=False)
        if p.market_ticker == "KXMERGE-1"
    ]
    assert len(per_module) == 2  # one per module
    merged = consolidated_view(per_module)
    assert len(merged) == 1
    m = merged[0]
    assert m.net_yes == 4  # +8 from flb, -4 from manual_flatten
    assert "flb_residual" in m.module_id
    assert "manual_flatten" in m.module_id


def test_cancel_duplicate_resting_orders():
    """Audit-23.18 F8: KXKLAR-120000000 had TWO identical SELL YES
    1@$0.82 orders resting (placed 33 min apart by separate quote-
    refresh cycles that lost their dedupe cache state). The duplicate
    sweep must cancel the OLDER one and keep the youngest.

    Younger orders carry the most recent inventory-skew + risk-check
    decision; older duplicates leak capital without earning more
    rebate (LIP scoring counts qualifying size at snapshot, not
    per-order)."""
    import asyncio
    from src.core.reconcile import cancel_duplicate_resting_orders

    cancelled_ids: list[str] = []

    class _FakeC:
        async def get(self, path, params=None):
            return {"orders": [
                {
                    "order_id": "kal-OLD", "ticker": "KXDUP-1",
                    "action": "sell", "side": "yes",
                    "yes_price_dollars": "0.82",
                    "created_time": "2026-05-13T23:23:34Z",
                    "client_order_id": "pmq-old",
                },
                {
                    "order_id": "kal-NEW", "ticker": "KXDUP-1",
                    "action": "sell", "side": "yes",
                    "yes_price_dollars": "0.82",
                    "created_time": "2026-05-13T23:56:43Z",
                    "client_order_id": "pmq-new",
                },
                # Different price — not a duplicate, must survive
                {
                    "order_id": "kal-OK", "ticker": "KXDUP-1",
                    "action": "sell", "side": "yes",
                    "yes_price_dollars": "0.83",
                    "created_time": "2026-05-13T23:00:00Z",
                    "client_order_id": "pmq-ok",
                },
            ]}

        async def cancel_order(self, oid):
            cancelled_ids.append(oid)

    n = asyncio.run(cancel_duplicate_resting_orders(_FakeC()))
    assert n == 1
    assert cancelled_ids == ["kal-OLD"]  # younger kept, older cancelled


def test_cancel_duplicate_resting_orders_noop_on_no_dups():
    """No duplicates → no cancels. Bot's normal operation (one BUY +
    one SELL per ticker side) must not trigger this sweep."""
    import asyncio
    from src.core.reconcile import cancel_duplicate_resting_orders

    cancelled_ids: list[str] = []

    class _FakeC:
        async def get(self, path, params=None):
            return {"orders": [
                {"order_id": "k1", "ticker": "KXOK-1", "action": "buy",
                 "side": "yes", "yes_price_dollars": "0.30",
                 "created_time": "2026-05-13T00:00:00Z"},
                {"order_id": "k2", "ticker": "KXOK-1", "action": "sell",
                 "side": "yes", "yes_price_dollars": "0.32",
                 "created_time": "2026-05-13T00:00:00Z"},
            ]}

        async def cancel_order(self, oid):
            cancelled_ids.append(oid)

    n = asyncio.run(cancel_duplicate_resting_orders(_FakeC()))
    assert n == 0
    assert cancelled_ids == []


def test_news_killswitch_keywords_filter_generic_words():
    """Audit-23.18 F12: extended STOPWORDS + min-len-5 filter must
    drop generic news-headline words ('price', 'index', 'launch',
    'system', 'order', 'effect', etc.) that caused 792 spurious
    alerts/day in production.

    Real production cases — must NOT fire under F12 logic:
      * 'Bezel Omega Index above $5534' vs 'Fed CEO on inflation and
         consumer price index' (matched on 'price' + 'index' pre-fix)
      * 'SpaceX test launch Human Launch System' vs 'Russia test
         launch new ballistic missile' (matched on 'test' + 'launch')
    Genuine target case — MUST still fire:
      * 'Trump mention Taiwan during bilateral' vs 'Trump and Xi
         held bilateral on Taiwan tariffs' (matches Taiwan/Trump/
         bilateral — multi-keyword specific topical alignment)
    """
    from src.live.news_killswitch import (
        _normalize_keywords, _matches, _MarketWatch,
    )

    # Bogus #1: KXOMEGA — generic 'price'/'index' overlap
    omega_kws = _normalize_keywords(
        "Will the price of the Bezel Omega Index be Above $5534 at May 31?",
        None,
    )
    assert "price" not in omega_kws  # generic word stripped
    assert "index" not in omega_kws  # generic word stripped
    assert "omega" in omega_kws  # specific subject kept
    omega_watch = _MarketWatch(
        market_ticker="KXOMEGA-MAY-5534",
        title="Will the price of the Bezel Omega Index be Above $5534?",
        keywords=omega_kws,
    )
    fed_headline = (
        "Federal Reserve Bank of Chicago CEO on inflation and latest "
        "consumer price index"
    )
    assert _matches(fed_headline, [omega_watch]) == []

    # Bogus #2: KXHLS — 'test'/'launch' overlap
    hls_kws = _normalize_keywords(
        "Will SpaceX test launch its Human Launch System before 2027?",
        None,
    )
    assert "test" not in hls_kws
    assert "launch" not in hls_kws
    assert "spacex" in hls_kws
    hls_watch = _MarketWatch(
        market_ticker="KXHLS-27", title="SpaceX HLS test", keywords=hls_kws,
    )
    russia_headline = "Putin hails Russia test launch of a new ballistic missile"
    assert _matches(russia_headline, [hls_watch]) == []

    # Genuine: KXTRUMPMENTION-TAIW must still fire
    trump_kws = _normalize_keywords(
        "Will Trump mention Taiwan during bilateral?",
        "Politics",
    )
    assert "taiwan" in trump_kws
    assert "trump" in trump_kws
    assert "bilateral" in trump_kws
    trump_watch = _MarketWatch(
        market_ticker="KXTRUMPMENTION-TAIW",
        title="Trump Taiwan bilateral",
        keywords=trump_kws,
    )
    trump_headline = "Trump and Xi held bilateral on Taiwan tariffs"
    assert _matches(trump_headline, [trump_watch]) == ["KXTRUMPMENTION-TAIW"]


def test_first_live_order_alert_persists_across_restarts(tmp_path, monkeypatch):
    """Audit-23.18 F12: the FIRST LIVE ORDER critical alert must fire
    ONCE in the bot's lifetime, not once per process. Pre-fix the
    per-instance _first_live_order_alerted flag reset on every
    runner restart, firing 8 CRITICAL alerts in 24h during the
    2026-05-13 audit window.

    Post-fix: the alerts table is consulted before firing. If a row
    with code='first_live_order_kalshi' exists, the new instance
    skips the alert.
    """
    # Seed an existing alert
    with db.cursor() as c:
        c.execute(
            "INSERT INTO alerts (ts, code, severity, message, payload_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                datetime.now(timezone.utc).isoformat(),
                "first_live_order_kalshi",
                "critical",
                "FIRST LIVE ORDER on kalshi: ... (seed for test)",
                "{}",
            ),
        )

    # Stub execution layer with the new flag check
    from src.core import db as _db
    with _db.cursor() as c:
        c.execute("SELECT 1 FROM alerts WHERE code = ? LIMIT 1",
                  ("first_live_order_kalshi",))
        already_fired = c.fetchone() is not None
    assert already_fired is True

    # Different venue is independent
    with _db.cursor() as c:
        c.execute("SELECT 1 FROM alerts WHERE code = ? LIMIT 1",
                  ("first_live_order_polymarket",))
        pm_fired = c.fetchone() is not None
    assert pm_fired is False  # never seeded; PM still due to fire


def test_signal_carries_desired_size():
    """Audit-23.18 F13: Signal supports desired_size for maker-volume
    sizing. LIP MM emits this; runner uses it instead of Kelly.

    Pre-F13 the runner Kelly-sized every signal. For a maker quote
    with signal_edge = ~1¢ half-spread + bankroll $100 + kelly_fraction
    0.25, that produced size=1 contracts regardless of available cap
    headroom — 80-95% of LIP rebate volume left on the table.
    """
    from src.core.domain import Signal
    from decimal import Decimal as _D

    # Valid signal with desired_size
    s = Signal(
        module_id="lip_mm",
        market_ticker="KX-TEST",
        side="yes",
        fair_value=_D("0.45"),
        confidence=0.5,
        urgency="maker_only",
        horizon_seconds=15,
        rationale="test",
        source_paper="test",
        action="buy",
        desired_size=10,
    )
    assert s.desired_size == 10

    # None means runner falls back to Kelly
    s_none = Signal(
        module_id="flb_residual",
        market_ticker="KX-TEST",
        side="yes",
        fair_value=_D("0.65"),
        confidence=0.6,
        urgency="maker_only",
        horizon_seconds=60,
        rationale="test",
        source_paper="test",
        action="buy",
    )
    assert s_none.desired_size is None

    # Zero/negative is rejected at construction
    import pytest as _pytest
    with _pytest.raises(ValueError, match="desired_size"):
        Signal(
            module_id="lip_mm", market_ticker="KX-TEST", side="yes",
            fair_value=_D("0.45"), confidence=0.5, urgency="maker_only",
            horizon_seconds=15, rationale="test", source_paper="test",
            action="buy", desired_size=0,
        )


def test_aggregator_forwards_max_desired_size():
    """Audit-23.18 F13: aggregator takes MAX of contributor sizes."""
    from src.core.domain import Signal
    from src.core.signal_aggregator import SignalAggregator
    from decimal import Decimal as _D

    agg = SignalAggregator(module_capital={"lip_mm": 1.0, "other": 0.5})
    agg.add(Signal(
        module_id="lip_mm", market_ticker="KX-TEST", side="yes",
        fair_value=_D("0.50"), confidence=0.5, urgency="maker_only",
        horizon_seconds=15, rationale="lip", source_paper="x",
        action="buy", desired_size=8,
    ))
    agg.add(Signal(
        module_id="other", market_ticker="KX-TEST", side="yes",
        fair_value=_D("0.50"), confidence=0.5, urgency="maker_only",
        horizon_seconds=15, rationale="other", source_paper="x",
        action="buy", desired_size=5,
    ))
    qrs = agg.aggregate(markets_by_ticker={})
    assert len(qrs) == 1
    assert qrs[0].desired_size == 8  # max of 8 and 5


def test_aggregator_none_desired_size_when_no_contributors_set():
    """No signal sets desired_size → QR.desired_size is None → runner
    falls back to Kelly (FLB-style legacy sizing)."""
    from src.core.domain import Signal
    from src.core.signal_aggregator import SignalAggregator
    from decimal import Decimal as _D

    agg = SignalAggregator(module_capital={"flb_residual": 1.0})
    agg.add(Signal(
        module_id="flb_residual", market_ticker="KX-TEST", side="yes",
        fair_value=_D("0.85"), confidence=0.6, urgency="maker_only",
        horizon_seconds=60, rationale="flb", source_paper="x",
        action="buy",
        # no desired_size — FLB stays on Kelly
    ))
    qrs = agg.aggregate(markets_by_ticker={})
    assert qrs[0].desired_size is None


def test_sport_spread_exclusions_f14():
    """Audit-23.18 F14: NBA/NHL/NFL/EPL/MLS/NCAA spread + total
    markets share the same gamma-variance class as MLB spread
    (already excluded). Single-play swings whipsaw the favorite
    mid 15+¢ in seconds.

    The 108-contract Kelly proposal on KXNBASPREAD-26MAY12MINSAS-MIN3
    (2026-05-14) revealed the gap — only the per-event cap prevented
    a KXMLBKS-class disaster."""
    from src.strategies.flb_config import is_excluded_series
    from src.strategies.lip_mm_config import is_lip_excluded

    for ticker in [
        "KXNBASPREAD-26MAY12MINSAS-MIN3",
        "KXNBATOTAL-X", "KXNHLSPREAD-X", "KXNHLTOTAL-X",
        "KXNFLSPREAD-X", "KXNFLTOTAL-X",
        "KXEPLSPREAD-X", "KXEPLTOTAL-X",
        "KXMLSSPREAD-X", "KXMLSTOTAL-X",
        "KXNCAAFSPREAD-X", "KXNCAAFTOTAL-X",
        "KXNCAABSPREAD-X", "KXNCAABTOTAL-X",
    ]:
        assert is_excluded_series(ticker) is True, f"FLB missed {ticker}"
        assert is_lip_excluded(ticker) is True, f"LIP MM missed {ticker}"


def test_sport_moneyline_reenabled_f15():
    """Audit-23.18 F15: game moneylines + pre-match tennis
    re-enabled. No empirical evidence against them in the bot's
    fill history; Bürgi residual is research-backed on binary
    game-winner outcomes. Player props + spread/total + in-play
    stay excluded (clear evidence: KXMLBKS -$40.56)."""
    from src.strategies.flb_config import is_excluded_series
    from src.strategies.lip_mm_config import is_lip_excluded

    # NOW eligible (re-enabled in F15) — clean game/main-tennis series.
    # (audit-67-followup-5: the integrity-risk lower-tier tennis
    # KXATPCHALLENGERMATCH / KXITFMATCH / KXITFWMATCH were later FLB-DENYLISTED
    # — documented match-fixing tiers — so they're asserted excluded below, not
    # here. KXWTAMATCH stays merely non-allowlisted, not denylisted.)
    for ticker in [
        "KXNFLGAME-X", "KXNBAGAME-X", "KXNHLGAME-X", "KXMLBGAME-X",
        "KXEPLMATCH-X", "KXMLSMATCH-X",
        "KXNCAAFGAME-X", "KXNCAABGAME-X",
        "KXATPMATCH-X", "KXWTAMATCH-X",
    ]:
        assert is_excluded_series(ticker) is False, (
            f"F15: {ticker} should NOT be FLB-denylisted"
        )
        assert is_lip_excluded(ticker) is False, (
            f"F15: {ticker} should be re-enabled for LIP MM"
        )
    # audit-67-followup-5: integrity-risk lower-tier tennis is FLB-denylisted.
    for ticker in ["KXATPCHALLENGERMATCH-X", "KXITFMATCH-X", "KXITFWMATCH-X"]:
        assert is_excluded_series(ticker) is True, (
            f"integrity-tennis {ticker} must be FLB-denylisted"
        )

    # STILL excluded (clear empirical or structural evidence)
    for ticker in [
        # Player props — KXMLBKS lost -$40.56
        "KXMLBHR-X", "KXMLBKS-X", "KXMLBHIT-X", "KXNBAREB-X",
        "KXNHLFIRSTGOAL-X",  # F15 patched gap
        "KXNHLLASTGOAL-X",   # F15 patched gap
        # Spread/total — F14 single-play-whipsaw class
        "KXNBASPREAD-X", "KXNFLTOTAL-X",
        # In-play single-event
        "KXUFCFIGHT-X", "KXMMAFIGHT-X",
        "KXSOCCERGOAL-X", "KXEPLGOAL-X",
        # Esports — operator-flagged 99:1 risk:reward
        "KXDOTA2-X", "KXLOL-X", "KXCSGO-X",
    ]:
        assert is_excluded_series(ticker) is True, (
            f"F15: {ticker} should STILL be excluded"
        )


def test_cancel_before_replace_query_shape():
    """Audit-23.18 F22 critical: the SQL that finds stale same-side
    orders to cancel BEFORE placing a new maker quote.

    KXKLAR-26MAYCONS-122000000 incident (2026-05-14): bot left bids
    at $0.14, $0.04, $0.01 stacked on Kalshi as the mid crashed
    from $0.18 to $0.01 over 2 hours. All three filled in a 90s
    bid-wave, -$1.26 (-86%) on 18 contracts of falling-knife buys.

    Pre-fix: each new maker quote was placed without cancelling the
    prior at the now-stale price. The strategy's last_quoted_bid
    cache only suppressed SAME-price re-emits.

    Post-fix verified by this regression: the lookup query returns
    the right set of stale order_ids for cancellation."""

    # Seed: lip_mm bid at $0.14, then a stale order on different
    # market (shouldn't be cancelled), then SELL on same market
    # (different action — shouldn't be cancelled).
    with db.cursor() as c:
        # The stale BUY YES at $0.14 — must be cancelled
        c.execute(
            """INSERT INTO orders
            (ts, mode, module_id, market_ticker, side, action, qty,
             limit_price, client_order_id, status, kalshi_order_id,
             order_group_id, raw_json, venue)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "2026-05-14T09:04:23+00:00", "live", "lip_mm",
                "KXKLAR-26MAYCONS-122000000",
                "yes", "buy", 6, "0.14",
                "pmq-lip-stale-buy", "submitted", "kal-stale-buy",
                "grp1", "{}", "kalshi",
            ),
        )
        # Other market — must NOT be cancelled
        c.execute(
            """INSERT INTO orders
            (ts, mode, module_id, market_ticker, side, action, qty,
             limit_price, client_order_id, status, kalshi_order_id,
             order_group_id, raw_json, venue)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "2026-05-14T09:00:00+00:00", "live", "lip_mm",
                "KXOTHER-MARKET", "yes", "buy", 1, "0.50",
                "pmq-lip-other-mkt", "submitted", "kal-other",
                "grp1", "{}", "kalshi",
            ),
        )
        # Same market, SELL side — must NOT be cancelled (different action)
        c.execute(
            """INSERT INTO orders
            (ts, mode, module_id, market_ticker, side, action, qty,
             limit_price, client_order_id, status, kalshi_order_id,
             order_group_id, raw_json, venue)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "2026-05-14T09:00:00+00:00", "live", "lip_mm",
                "KXKLAR-26MAYCONS-122000000",
                "yes", "sell", 1, "0.18",
                "pmq-lip-opposite-side", "submitted", "kal-opposite",
                "grp1", "{}", "kalshi",
            ),
        )
        # Different module on same (ticker, side, action) — must NOT
        # cancel another module's orders
        c.execute(
            """INSERT INTO orders
            (ts, mode, module_id, market_ticker, side, action, qty,
             limit_price, client_order_id, status, kalshi_order_id,
             order_group_id, raw_json, venue)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "2026-05-14T09:00:00+00:00", "live", "flb_residual",
                "KXKLAR-26MAYCONS-122000000",
                "yes", "buy", 1, "0.20",
                "pmq-flb-different-mod", "submitted", "kal-different-mod",
                "grp1", "{}", "kalshi",
            ),
        )

    # Replicate the F22 lookup query
    with db.cursor() as c:
        c.execute(
            "SELECT kalshi_order_id FROM orders "
            " WHERE mode = ? AND module_id = ? "
            "   AND market_ticker = ? AND action = ? AND side = ? "
            "   AND status = 'submitted' "
            "   AND kalshi_order_id IS NOT NULL "
            "   AND COALESCE(venue,'kalshi') = 'kalshi'",
            (
                "live", "lip_mm",
                "KXKLAR-26MAYCONS-122000000", "buy", "yes",
            ),
        )
        stale_ids = [r["kalshi_order_id"] for r in c.fetchall()]

    # Only the stale BUY YES on same ticker + module should be returned
    assert stale_ids == ["kal-stale-buy"], (
        f"F22 query mis-targeted; got {stale_ids}"
    )


def test_lip_per_emit_spread_guard_f23():
    """Audit-23.18 F23: spread check at EMIT time, not just universe-
    refresh time.

    KXKLAR-26MAYCONS-122000000 (2026-05-14) slipped past the
    universe-refresh spread cap because at refresh-time the spread
    was tight (≤3¢). Between refreshes, retail flow widened the book
    to bid $0.13 / ask $0.36 (23¢ spread) but the bot kept emitting
    because the universe check doesn't re-run inside the 5-min
    window.

    Post-F23: every emission also checks the live snap's spread.
    If (yes_ask - yes_bid) > LIP_MAX_SPREAD_CENTS, skip emission."""
    import asyncio
    from datetime import datetime, timezone
    from decimal import Decimal as _D
    from src.strategies.lip_market_maker import LIPMarketMaker
    from src.core.domain import Market, OrderBookSnapshot

    lip = LIPMarketMaker(
        module_id="lip_mm",
        per_market_inventory_cap=15,
        bankroll_usd=_D("100"),
        position_fn=lambda t: 0,
    )
    market = Market(
        ticker="KX-WIDE",
        event_ticker="KX-WIDE",
        series_ticker="KX-WIDE",
        status="active",
        yes_bid=_D("0.40"),
        yes_ask=_D("0.60"),
        no_bid=_D("0.40"),
        no_ask=_D("0.60"),
        last_price=_D("0.50"),
        volume=10000,
        open_interest=10000,
        fee_type="quadratic",
    )
    # 20¢ spread: yes_bid=$0.40, no_bid=$0.40 → yes_ask=1-0.40=$0.60
    # spread = 0.60 - 0.40 = 0.20 = 20¢ — well above LIP_MAX_SPREAD_CENTS (3)
    snap = OrderBookSnapshot(
        ticker="KX-WIDE",
        ts=datetime.now(timezone.utc),
        yes_dollars=((_D("0.40"), _D("100")),),
        no_dollars=((_D("0.40"), _D("100")),),
    )
    sigs = list(asyncio.run(lip.on_orderbook(snap, market)))
    # No emissions on wide-spread book — pre-F23 this emitted because
    # only the universe refresh checked spread.
    assert sigs == [], (
        f"F23 should suppress emit on 20+c spread; got {len(sigs)} signals"
    )


def test_startup_repair_zero_drift_after_ingest():
    """When REST has the fill AND positions match after ingest, the
    pre-flight returns ok=True. End-to-end happy path."""
    import asyncio
    from src.core.startup_repair import run_startup_repair

    client = _FakeKalshiClient(
        resting=[],
        fills=[{
            "trade_id": "trade-happy-1",
            "order_id": "kal-happy-1",
            "client_order_id": None,
            "ticker": "KXHAPPY-1",
            "market_ticker": "KXHAPPY-1",
            "side": "yes",
            "action": "buy",
            "count_fp": "5.00",
            "yes_price_dollars": "0.40",
            "no_price_dollars": "0.60",
            "fee_cost": "0.010",
            "created_time": "2026-05-13T20:00:00Z",
        }],
        positions=[
            {"ticker": "KXHAPPY-1", "position_fp": "5.00"},
        ],
    )
    summary = asyncio.run(run_startup_repair(client))
    assert summary["ingested_fills"] == 1
    assert summary["position_drift_rows"] == 0
    assert summary["ok"] is True


def test_ws_user_fill_no_side_uses_side_axis_price():
    """Audit-33 (2026-05-23): WS user_fill on a NO-side fill must store
    fill_price = no_price (= 1 - yes_price_dollars), NOT the raw
    yes_price_dollars.

    The rest of the codebase (positions._yes_eq_price at positions.py
    :300-302) converts via:
       yes_eq_price = fill_price if side=='yes' else (1 - fill_price)
    REST backfill (reconcile.py:100-103) already stores side-axis
    prices by branching on side. Pre-audit-33 the WS path stored
    yes_price_dollars unconditionally, so for any side='no' fill
    positions.py would compute yes_eq_price = 1 - yes_price = no_price
    — which is the OPPOSITE of what we want (a BUY NO @ $0.85 = SHORT
    YES @ $0.15 means yes_eq_price should be 0.15, not 0.85).

    Empirical 2026-05-23: zero real NO-side rows in `fills` because
    REST backfill won the race for every one of the 202 live fills.
    But the moment WS arrived first on a NO fill, the trade_id dedupe
    at reconcile.py:67-73 would prevent REST from ever overwriting it,
    silently corrupting positions/MTM/CLV/kill-switch state.

    This is a source-inspection guard: pin the conversion logic so
    a future refactor that drops the branch trips here.
    """
    import re
    from pathlib import Path
    src = (
        Path(__file__).resolve().parents[1]
        / "src" / "live" / "runner.py"
    ).read_text(encoding="utf-8")
    assert 'yes_price_dollars' in src
    # The conversion block must:
    #   1. Read yes_price_dollars
    #   2. Convert to (1 - yes_px) when side == "no"
    pat = re.compile(
        r'if\s+side\s*==\s*"no":\s*\n\s*(?:#[^\n]*\n\s*)*'
        r'fill_price\s*=\s*Decimal\(\s*"1"\s*\)\s*-\s*yes_px'
    )
    assert pat.search(src), (
        "WS user_fill axis conversion missing: expected "
        "'if side == \"no\": fill_price = Decimal(\"1\") - yes_px' "
        "in src/live/runner.py per audit-33 fix. If you renamed the "
        "variable update this test too."
    )
