"""60-second WebSocket smoke run on a live high-volume market.

Per CLAUDE.md T3 DoD:
  - prints book mid + best_yes_bid + best_no_bid each second
  - asserts best_yes_bid + best_no_bid <= 1.00
  - writes one JSON record per tick to logs/ws_smoke_<ticker>.jsonl
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir, os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.config import LOGS_DIR, get_settings, reset_settings_cache
from src.core.kalshi_api import KalshiClient
from src.data.kalshi_ws import KalshiWS


async def _pick_liquid_ticker() -> str:
    """Find a liquid market via the incentive programs list.

    LIP-eligible markets are ones Kalshi pays makers to quote on, so they
    almost always have a 2-sided book in real time. We then GET the
    market for each candidate and return the top-volume one that has
    non-zero bids on both sides.
    """
    async with KalshiClient() as c:
        inc = await c.get_incentives(status="active")
        seen: set[str] = set()
        tickers = []
        for i in inc:
            if i.market_ticker and i.market_ticker not in seen:
                seen.add(i.market_ticker)
                tickers.append(i.market_ticker)
        # Probe up to N at random; pick the highest volume that's 2-sided.
        import random
        random.shuffle(tickers)
        scan_n = min(40, len(tickers))
        cands = []
        for t in tickers[:scan_n]:
            try:
                m = await c.get_market(t)
            except Exception:
                continue
            if (
                m.yes_bid and m.yes_bid > Decimal("0")
                and m.no_bid and m.no_bid > Decimal("0")
            ):
                cands.append(m)
        cands.sort(key=lambda m: m.volume, reverse=True)
        print(
            f"[pick] LIP-eligible total={len(tickers)} scanned={scan_n} "
            f"two_sided={len(cands)} top_vol={cands[0].volume if cands else 0}"
        )
        if cands:
            return cands[0].ticker
        # fall back to first LIP ticker even if currently empty
        return tickers[0] if tickers else ""


async def main(seconds: int = 60) -> None:
    reset_settings_cache()
    settings = get_settings()
    print(settings.summary())

    ticker = os.environ.get("WS_SMOKE_TICKER") or await _pick_liquid_ticker()
    print(f"[smoke] target ticker = {ticker}")

    log_path = LOGS_DIR / f"ws_smoke_{ticker}.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(log_path, "w", encoding="utf-8")

    ws = KalshiWS(settings=settings, tickers=[ticker])

    invariant_violations = 0
    n_updates = 0

    def on_book(snap) -> None:
        nonlocal invariant_violations, n_updates
        n_updates += 1
        b, n = snap.best_yes_bid, snap.best_no_bid
        if b is not None and n is not None and (b + n) > Decimal("1.001"):
            invariant_violations += 1
        rec = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "ticker": snap.ticker,
            "best_yes_bid": str(b) if b is not None else None,
            "best_no_bid": str(n) if n is not None else None,
            "derived_yes_ask": str(snap.derived_yes_ask) if snap.derived_yes_ask else None,
            "mid": str(snap.mid) if snap.mid is not None else None,
            "spread": str(snap.spread) if snap.spread is not None else None,
        }
        fh.write(json.dumps(rec) + "\n")
        fh.flush()

    ws.mirror.subscribe(ticker, on_book)

    async def _heartbeat() -> None:
        """Print mirror state every second so we can see liveness even
        when the market is quiet (no deltas)."""
        for i in range(seconds):
            await asyncio.sleep(1)
            snap = ws.mirror.get(ticker)
            print(
                f"  [{i+1:02d}s] {ticker} mid={snap.mid} "
                f"yes_bid={snap.best_yes_bid} no_bid={snap.best_no_bid} "
                f"updates={n_updates}"
            )

    try:
        await ws.connect()
        await ws.subscribe_orderbooks([ticker])
        await ws.subscribe_trades([ticker])
        await asyncio.gather(
            ws.run_for(seconds=seconds),
            _heartbeat(),
            return_exceptions=True,
        )
    finally:
        fh.close()

    print(f"\n[done] updates={n_updates} invariant_violations={invariant_violations}")
    print(f"[done] log: {log_path}")
    assert invariant_violations == 0, (
        f"book invariant violated {invariant_violations} times"
    )


if __name__ == "__main__":
    s = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    asyncio.run(main(s))
