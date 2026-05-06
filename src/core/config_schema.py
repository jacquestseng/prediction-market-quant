"""Typed configuration object covering every tunable parameter.

Snapshot to config_snapshots table on every runner start so we can
answer 'what config was running on date X?' from the DB. Per CLAUDE.md
G7.

DESIGN CHOICE (not from research): a single dataclass that subsumes
Settings + per-module risk caps + AS gamma + refresh intervals + feature
flags. This is intentionally the only place a tunable lives outside
.env / strategy code constants. New parameters added to this dataclass
must also be wired through Settings.summary().
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Optional

from src.core.config import Settings, get_settings


@dataclass(frozen=True)
class FullConfig:
    """Complete runtime configuration snapshot."""

    # ---- mode + env ----
    mode: str
    kalshi_env: str
    rest_base: str
    ws_url: str

    # ---- bankroll + caps ----
    bankroll_usd: str  # Decimal-as-string for JSON-friendly storage
    per_event_cap_pct: float
    per_category_cap_pct: float
    per_module_cap_pct: float

    # ---- AS / Kelly ----
    as_gamma: float
    kelly_fraction: float

    # ---- per-module capital allocation ----
    module_capital_allocation: dict[str, float] = field(default_factory=dict)

    # ---- runner intervals ----
    lip_refresh_seconds: int = 300
    heartbeat_seconds: int = 60
    universe_refresh_seconds: int = 300

    # ---- feature flags (Part 6 modules) ----
    flag_news_killswitch: bool = False
    flag_pinnacle_sports: bool = False
    flag_polymarket_signal: bool = False
    flag_le_compression: bool = False

    # ---- rate limit tier ----
    rate_limit_tier: str = "basic"

    # ---- order group ----
    order_group_contracts_limit: int = 1000

    @classmethod
    def from_settings(
        cls,
        settings: Optional[Settings] = None,
        *,
        module_capital: Optional[dict[str, float]] = None,
        flags: Optional[dict[str, bool]] = None,
    ) -> "FullConfig":
        s = settings or get_settings()
        flags = flags or {}
        return cls(
            mode=s.mode,
            kalshi_env=s.kalshi_env,
            rest_base=s.rest_base,
            ws_url=s.ws_url,
            bankroll_usd=str(s.bankroll_usd),
            per_event_cap_pct=s.per_event_cap_pct,
            per_category_cap_pct=s.per_category_cap_pct,
            per_module_cap_pct=s.per_module_cap_pct,
            as_gamma=s.as_gamma,
            kelly_fraction=s.kelly_fraction,
            module_capital_allocation=dict(module_capital or {}),
            rate_limit_tier=s.rate_limit_tier,
            flag_news_killswitch=bool(flags.get("news_killswitch", False)),
            flag_pinnacle_sports=bool(flags.get("pinnacle_sports", False)),
            flag_polymarket_signal=bool(flags.get("polymarket_signal", False)),
            flag_le_compression=bool(flags.get("le_compression", False)),
        )

    def as_dict(self) -> dict:
        return asdict(self)


__all__ = ["FullConfig"]
