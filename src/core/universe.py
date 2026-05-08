"""Market universe selector (CLAUDE.md G8).

Single component that, every 5 minutes, queries /markets, /events, and
/incentive_programs, scores each market for each module's eligibility,
and emits a universe snapshot to the DB. Modules subscribe instead of
polling. Avoids duplicate REST calls and gives one canonical view of
'which markets are we considering.'

DESIGN CHOICE (not from research): we keep the snapshot in-memory on
the runner AND mirror it to a small `universe_snapshots` rollup in
config_snapshots (raw_json) so the dashboard can reconstruct the
universe at any past time without rerunning.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Iterable, Optional

from src.core import db
from src.core.domain import Market
from src.core.kalshi_api import KalshiClient
from src.core.logging import get_logger

logger = get_logger(__name__)


@dataclass
class UniverseEntry:
    """A market plus per-module eligibility flags."""

    market: Market
    lip_eligible: bool = False
    flb_eligible: bool = False
    cme_eligible: bool = False
    sports_eligible: bool = False
    political_eligible: bool = False
    is_two_sided: bool = False
    score_volume: int = 0


def _flb_eligible(m: Market) -> bool:
    """FLB filter: bias-zone price, two-sided, not weather/entertainment."""
    if not m.yes_bid or not m.no_bid:
        return False
    cat = (m.category or "").lower()
    if "weather" in cat or "entertainment" in cat:
        return False
    from src.core.domain import derive_yes_ask
    yes_ask_imp = derive_yes_ask(m.no_bid)
    if yes_ask_imp is None or m.yes_bid is None:
        return False
    # Bias-zone gate: favorite buy 0.78-0.99 OR longshot sell <= 0.18
    return (
        Decimal("0.78") <= yes_ask_imp <= Decimal("0.99")
        or m.yes_bid <= Decimal("0.18")
    )


def _cme_eligible(m: Market) -> bool:
    return m.ticker.startswith("KXFED-") or m.ticker.startswith("KXFOMC")


def _sports_eligible(m: Market) -> bool:
    cat = (m.category or "").lower()
    return "sport" in cat or m.ticker.startswith("KXNBA") or m.ticker.startswith("KXNFL")


def _political_eligible(m: Market) -> bool:
    cat = (m.category or "").lower()
    return "politic" in cat or "election" in cat or m.ticker.startswith("KXSEN") or m.ticker.startswith("KXPRES")


class UniverseSelector:
    """Periodic universe snapshot service.

    Lifecycle:
        u = UniverseSelector(client)
        await u.refresh()          # one-shot
        # or run u.run_loop() in the runner's task tree
    """

    REFRESH_SECONDS = 5 * 60

    def __init__(self, client: KalshiClient) -> None:
        self.client = client
        self._entries: dict[str, UniverseEntry] = {}
        self._last_refresh: Optional[float] = None

    @property
    def entries(self) -> dict[str, UniverseEntry]:
        return self._entries

    async def refresh(self, *, max_probe: int = 100) -> int:
        """Refresh the universe. Returns the number of entries kept."""
        try:
            inc = await self.client.get_incentives(status="active")
        except Exception as exc:
            logger.warning("universe_inc_failed", extra={"error": str(exc)})
            inc = []
        lip_set = {i.market_ticker for i in inc if i.market_ticker}

        new_entries: dict[str, UniverseEntry] = {}
        # Probe LIP-eligible markets first (most likely to be tradeable)
        for ticker in list(lip_set)[:max_probe]:
            try:
                m = await self.client.get_market(ticker)
            except Exception:
                continue
            entry = UniverseEntry(
                market=m,
                lip_eligible=True,
                flb_eligible=_flb_eligible(m),
                cme_eligible=_cme_eligible(m),
                sports_eligible=_sports_eligible(m),
                political_eligible=_political_eligible(m),
                is_two_sided=(
                    m.yes_bid is not None and m.yes_bid > Decimal("0")
                    and m.no_bid is not None and m.no_bid > Decimal("0")
                ),
                score_volume=int(m.volume),
            )
            new_entries[ticker] = entry

        self._entries = new_entries
        self._last_refresh = time.monotonic()
        # Persist universe snapshot to DB
        try:
            db.insert_config_snapshot(
                mode="universe",
                raw={
                    "n_markets": len(new_entries),
                    "n_lip": sum(1 for e in new_entries.values() if e.lip_eligible),
                    "n_flb": sum(1 for e in new_entries.values() if e.flb_eligible),
                    "n_cme": sum(1 for e in new_entries.values() if e.cme_eligible),
                    "n_sports": sum(1 for e in new_entries.values() if e.sports_eligible),
                    "n_political": sum(1 for e in new_entries.values() if e.political_eligible),
                    "tickers_top20_by_volume": [
                        e.market.ticker for e in sorted(
                            new_entries.values(), key=lambda x: -x.score_volume
                        )[:20]
                    ],
                },
            )
        except Exception:
            pass
        logger.info("universe_refreshed", extra={"n": len(new_entries)})
        return len(new_entries)

    async def run_loop(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await self.refresh()
            except Exception as exc:
                logger.warning("universe_refresh_failed", extra={"error": str(exc)})
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.REFRESH_SECONDS)
            except asyncio.TimeoutError:
                continue


__all__ = ["UniverseEntry", "UniverseSelector"]
