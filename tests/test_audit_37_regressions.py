"""Audit-37 (2026-05-24, second wave) regression pins.

Audit-36 shipped 6 fixes for the 20h drought wave. The deep follow-up
dispatched 3 parallel agents covering kalshi venue client, backtest
correctness, and news_killswitch + polymarket. Findings:

CRITICAL:
1. batch_cancel_orders used wrong method/path/body — 404'd live on
   2026-05-12 when news_killswitch tried to fire. Fix to V2 spec
   (DELETE /portfolio/events/orders/batched, body shape
   {"orders": [{"order_id": "..."}]}).
2. batch_create_orders + cancel_order on legacy paths (still works on
   legacy as of 2026-05-24 per live logs, but should migrate).
3. paramsearch SELL YES path inverted (pre-session-19 form).

HIGH:
4. Polymarket _assert_writable didn't enforce PMQ_PM_B1_READY ack —
   any CLI process bypassing the runner could place PM orders.
5. news_killswitch _paused_until used time.monotonic() — lost on
   runner restart inside the 60s window (disarms Mitts-Ofir defense
   exactly when news crashes the runner).
6. Cross-strike sibling-edge cache read REST-cached Market.{yes,no}_bid;
   should prefer live WS snap.

MEDIUM:
7. Category cap outstanding overhang used event-scoped sum
   (under-counts category overhang across multiple events).
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def test_batch_cancel_uses_v2_endpoint_and_delete_method():
    """audit-37 CRITICAL: pre-fix POSTed to /portfolio/orders/batch_cancel
    which returns 404. V2 is DELETE /portfolio/events/orders/batched
    with body {"orders": [{"order_id": "..."}]}."""
    src = Path(PROJECT_ROOT, "src", "core", "venues", "kalshi.py").read_text(
        encoding="utf-8"
    )
    # Path migrated
    assert "/portfolio/events/orders/batched" in src, (
        "audit-37 V2 path migration removed: batch_cancel must use "
        "/portfolio/events/orders/batched per "
        "research/kalshi_docs/api_reference/batch_cancel_orders_v2.md."
    )
    # Method migrated from POST to DELETE — pin by inspecting the
    # actual call inside _go (rationale comment can still reference
    # the legacy path for documentation).
    block = src.split("def batch_cancel_orders")[1].split(
        "def create_order_group"
    )[0]
    assert "self.delete(" in block, (
        "audit-37 batch_cancel method: V2 spec is DELETE, not POST. "
        "Call site must use self.delete(...)."
    )
    # Body shape uses 'orders' (V2) not 'order_ids' (V1)
    block = src.split("def batch_cancel_orders")[1].split(
        "def create_order_group"
    )[0]
    assert '"orders":' in block, (
        "audit-37 batch_cancel body shape: V2 spec is "
        "{\"orders\": [{\"order_id\": ...}]}, not {\"order_ids\": [...]}."
    )
    # The body-construction line must not use {"order_ids": ...}.
    # Find it specifically.
    body_lines = [
        ln for ln in block.split("\n")
        if "body = " in ln or "body= " in ln
    ]
    assert all('"order_ids":' not in ln for ln in body_lines), (
        "audit-37 batch_cancel body shape leftover: still constructing "
        "{\"order_ids\": ...} somewhere. V2 needs "
        "{\"orders\": [{\"order_id\": ...}]}."
    )


def test_batch_create_uses_v2_batched_path():
    """audit-37 CRITICAL: batch_create_orders must use V2 path
    /portfolio/events/orders/batched (was /batch which 404s).
    Currently unused in live code but broken-as-shipped."""
    src = Path(PROJECT_ROOT, "src", "core", "venues", "kalshi.py").read_text(
        encoding="utf-8"
    )
    block = src.split("def batch_create_orders")[1].split(
        "def batch_cancel_orders"
    )[0]
    assert "/portfolio/events/orders/batched" in block, (
        "audit-37 batch_create V2 path missing"
    )
    assert "/portfolio/events/orders/batch\"" not in block, (
        "audit-37 leftover: legacy /portfolio/events/orders/batch "
        "still referenced (returns 404)."
    )


def test_cancel_order_uses_v2_path():
    """audit-37: single cancel_order migrated to V2 path. The legacy
    path still works on Kalshi's side as of 2026-05-24 (deprecation
    note said no earlier than May 6 — they extended) so this is
    forward-compat migration."""
    src = Path(PROJECT_ROOT, "src", "core", "venues", "kalshi.py").read_text(
        encoding="utf-8"
    )
    block = src.split("def cancel_order(self, order_id: str)")[1].split(
        "def batch_create_orders"
    )[0]
    assert "/portfolio/events/orders/" in block, (
        "audit-37 cancel_order V2 path missing"
    )


def test_paramsearch_buys_favorite_no_sell_paths():
    """audit-37: paramsearch must mirror session-19 canonical FLB
    form (always BUY favorite; longshot path becomes BUY NO @ 1-p,
    not SELL YES @ p). The `flb_canonical_form` memory pins this."""
    src = Path(
        PROJECT_ROOT, "src", "backtest", "run_flb_paramsearch.py"
    ).read_text(encoding="utf-8")
    block = src.split("def _decide_action(")[1].split("def _eval_cfg")[0]
    # New: returns 3-tuple (action, side, price)
    assert 'return ("buy", "no", no_price)' in block, (
        "audit-37 paramsearch longshot path must BUY NO at 1-p, not "
        "SELL YES at p. Pre-fix paramsearch results were structurally "
        "non-comparable to live FLB behavior."
    )
    # Old SELL path gone
    assert 'return ("sell"' not in block, (
        "audit-37 leftover: SELL path still in paramsearch _decide_action."
    )


def test_polymarket_writable_requires_b1_ready_ack():
    """audit-37: _assert_writable enforces PMQ_PM_B1_READY=1 for any
    PM venue write call. Pre-fix only the runner's startup checked
    this — separate processes (pmq flatten, panic-stop CLI) could
    bypass."""
    src = Path(PROJECT_ROOT, "src", "core", "venues", "base.py").read_text(
        encoding="utf-8"
    )
    assert "PMQ_PM_B1_READY" in src, (
        "audit-37 PM ack gate missing in _assert_writable. Any PM "
        "write call MUST require PMQ_PM_B1_READY=1 — pre-fix CLI "
        "processes bypassed the runner's startup check."
    )


def test_news_killswitch_persists_pause_state():
    """audit-37: _paused_until uses time.time() (unix wall-clock) and
    is persisted to logs/news_paused.json. Pre-fix the in-process
    time.monotonic() value was lost on runner restart, silently
    disarming the Mitts-Ofir defense exactly when news triggers a
    restart cascade."""
    src = Path(PROJECT_ROOT, "src", "live", "news_killswitch.py").read_text(
        encoding="utf-8"
    )
    assert "_save_pause_state" in src, (
        "audit-37 pause-state persistence missing"
    )
    assert "_load_pause_state" in src, (
        "audit-37 pause-state load-on-init missing"
    )
    assert "news_paused.json" in src, (
        "audit-37 pause-state file path missing"
    )
    # is_paused must use time.time(), not time.monotonic()
    block = src.split("def is_paused")[1].split("\n    def ")[0]
    assert "time.time()" in block, (
        "audit-37 is_paused must use time.time() (wall-clock unix) "
        "for restart-portable pause comparison."
    )


def test_news_killswitch_pause_roundtrip(tmp_path, monkeypatch):
    """Behavior test: pause state survives a fresh NewsKillswitch
    instantiation (simulates restart)."""
    from src.live import news_killswitch
    from src.live.news_killswitch import NewsKillswitch, RE_QUOTE_PAUSE_SECONDS

    class _Stub:
        async def get(self, *a, **k):
            return {"orders": []}

    # Redirect the state file into tmp_path
    state_file = tmp_path / "news_paused.json"
    monkeypatch.setattr(
        NewsKillswitch, "_state_path",
        lambda self: state_file,
    )

    ks1 = NewsKillswitch(client=_Stub(), watches_provider=lambda: [])
    ks1._paused_until["KXFOO"] = time.time() + 30
    ks1._save_pause_state()
    assert state_file.exists()

    # Simulate restart — fresh instance reads from disk
    ks2 = NewsKillswitch(client=_Stub(), watches_provider=lambda: [])
    assert ks2.is_paused("KXFOO"), (
        "audit-37 pause-state must survive a fresh NewsKillswitch "
        "instantiation. Pre-fix _paused_until was in-memory only."
    )

    # Expired entries must NOT be reloaded
    ks2._paused_until["KXBAR"] = time.time() - 10  # already expired
    ks2._save_pause_state()
    ks3 = NewsKillswitch(client=_Stub(), watches_provider=lambda: [])
    assert not ks3.is_paused("KXBAR"), (
        "audit-37 expired pause entries must NOT be loaded back. "
        "Same restart-portability invariant."
    )


def test_cross_strike_sibling_edge_uses_snap():
    """audit-37: _flb_best_sibling_edge_cached rebuild prefers
    execution.latest_snap(ticker) over REST-cached Market bid/ask.
    Pre-fix the cache could be minutes stale on a fast-moving strike,
    making the sibling-edge ranking lie."""
    src = Path(PROJECT_ROOT, "src", "live", "runner.py").read_text(
        encoding="utf-8"
    )
    # Find the rebuild loop and pin snap-preference
    assert "self.execution.latest_snap(tk)" in src, (
        "audit-37 cross-strike sibling-edge fix missing: rebuild must "
        "read snap-based bid/ask via execution.latest_snap()."
    )


def test_risk_manager_category_cap_uses_category_outstanding():
    """audit-37: per_category cap check uses category-scoped outstanding
    sum (not event-scoped). Pre-fix `outstanding_event` was reused for
    the category check, under-counting overhang across events."""
    src = Path(PROJECT_ROOT, "src", "core", "risk_manager.py").read_text(
        encoding="utf-8"
    )
    assert "_outstanding_category_notional" in src, (
        "audit-37 category-cap fix missing: evaluate() per_category "
        "branch must use a category-scoped outstanding sum, not the "
        "event-scoped one."
    )
    # The evaluate() call site uses the new helper
    block = src.split("def evaluate(")[1].split("def ")[0]
    assert "_outstanding_category_notional" in block, (
        "audit-37 category-cap call-site not wired into evaluate()."
    )


def test_execution_has_latest_snap_getter():
    """audit-37: ExecutionLayer (live + paper) exposes latest_snap()
    so the runner's cross-strike rebuild can read live WS state."""
    src = Path(PROJECT_ROOT, "src", "core", "execution.py").read_text(
        encoding="utf-8"
    )
    assert "def latest_snap" in src, (
        "audit-37 execution.latest_snap() getter missing"
    )
