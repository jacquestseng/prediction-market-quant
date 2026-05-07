"""Per-venue WebSocket consumers.

Each venue exposes a thin async client matching the same callback API:
    - on_book(snapshot)  — orderbook updates
    - on_trade(msg)      — public trade prints
    - on_fill(msg)       — private fill events (live/demo only)

So the runner can spawn one watcher task per active venue without
venue-specific branches in the hot path.
"""
