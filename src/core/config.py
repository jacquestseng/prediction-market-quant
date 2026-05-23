"""Configuration loader and runtime settings.

Loads from .env via python-dotenv (already in requirements.txt). Validates
critical fields at import time. Pretty-prints the active configuration in
red/bold when running in 'live' or 'demo' (CLAUDE.md P6.d).

Why dataclass instead of pydantic-settings:
- requirements.txt does not include pydantic. Adding a heavy dep just for
  config parsing is overkill; the validation we need is mode-gating, not
  schema generation.

DESIGN CHOICE (not from research): single global `settings` instance loaded
at import. Avoid threading a Settings object through every constructor; the
only mutation we ever do is at startup, and tests can monkey-patch
get_settings() if they need a different mode.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

from src.core.domain import RunMode

# ---- ANSI helpers (no rich dep needed for the bold-red startup banner) -------

_RED_BOLD = "\033[1;31m"
_RESET = "\033[0m"


def _red_bold(s: str) -> str:
    return f"{_RED_BOLD}{s}{_RESET}"


# ---- Project paths -----------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LOGS_DIR = PROJECT_ROOT / "logs"
LOGS_PAPER_DIR = LOGS_DIR / "paper"
LOGS_LIVE_DIR = LOGS_DIR / "live"
LOGS_DEMO_DIR = LOGS_DIR / "demo"
LOGS_BACKTEST_DIR = LOGS_DIR / "backtest"
RESEARCH_DIR = PROJECT_ROOT / "research"
BECKER_DATA_DIR = RESEARCH_DIR / "datasets" / "becker" / "data"


# ---- URL maps for prod/demo --------------------------------------------------

PROD_REST_BASE = "https://api.elections.kalshi.com/trade-api/v2"
DEMO_REST_BASE = "https://demo-api.kalshi.co/trade-api/v2"
# Per research/kalshi_docs/specs/asyncapi.yaml: WS host is
# external-api-ws.kalshi.com (different host from REST). Path is
# /trade-api/ws/v2; sign that path (without query) for the handshake using
# the same RSA-PSS scheme as REST.
PROD_WS_URL = "wss://api.elections.kalshi.com/trade-api/ws/v2"
PROD_WS_PATH = "/trade-api/ws/v2"
DEMO_WS_URL = "wss://demo-api.kalshi.co/trade-api/ws/v2"
DEMO_WS_PATH = "/trade-api/ws/v2"


# ---- Errors ------------------------------------------------------------------


class ConfigError(RuntimeError):
    """Configuration is incomplete or self-inconsistent."""


class ModeViolation(RuntimeError):
    """A code path attempted to do something its KALSHI_MODE forbids.
    Per CLAUDE.md P6: write paths are gated; only 'live' and 'demo' may
    place real orders. Raised by the execution layer when this contract
    is broken."""


# ---- Settings ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Settings:
    """Resolved runtime configuration. All Kalshi-touching code reads from
    a single instance via get_settings()."""

    # KALSHI_ENV controls which Kalshi *environment* the network layer
    # talks to (prod vs the demo testbed). KALSHI_MODE controls *what we
    # do* with that connection (paper-sim vs real writes). They are
    # independent: paper mode against prod is the default workflow.
    kalshi_env: str  # 'prod' | 'demo'
    mode: RunMode

    # Auth (resolved against env)
    api_key_id: str
    private_key_path: Path

    # Bankroll. Paper and live are separate books — paper is a notional
    # configured for the sim; live's source of truth is the venue API
    # (read at runtime via db.latest_live_balance_usd). The
    # `bankroll_usd_live` env var only matters as a cold-start fallback
    # before the first heartbeat lands. `bankroll_usd` is the legacy
    # single-knob default that both _paper and _live fall back to when
    # neither is set explicitly.
    bankroll_usd: Decimal
    bankroll_usd_paper: Optional[Decimal] = None
    bankroll_usd_live: Optional[Decimal] = None

    # Tier (used by the rate limiter; defaults to Basic per Kalshi default)
    rate_limit_tier: str = "basic"

    # Module sizing caps (overridable via env: KALSHI_CAP_*_PCT).
    #
    # Audit-32 (2026-05-23) re-tune for FLB-only deployment. The
    # audit-24 P9.1 values (5% / 15% / 25%) targeted ~5 concurrent
    # events, but the bot was actually finding 6-7 events at a time
    # — the per-module cap was binding at ~94% for days on end and
    # capital wouldn't free up until multi-week positions settled.
    # Without more concurrent slots, the n>=100 settled-fills bar
    # required to statistically justify any cap-raise was
    # unreachable (chicken-and-egg).
    #
    # The new values are derived in CLAUDE.md audit-32 (Kelly math:
    # per-event 5% = 1/10 single-trade Kelly stays UNCHANGED — the
    # per-trade conservatism is preserved. Per-module 35% = 7
    # concurrent slots at 1/10 Kelly each = 0.7 × full Kelly
    # aggregate, ~91% of full-Kelly long-run growth vs 75% at the
    # old 25% cap. Per-category 20% preserves the "tighter than
    # per_module so it binds" invariant). Tail risk is bounded by
    # the daily-loss kill switch at 10% regardless of per-module
    # value, so the structural worst-case-day is unchanged.
    #
    # Natural ordering preserved: per_event (5) < per_category (20)
    # < per_module (35). Revert to audit-24 P9.1 values
    # (5 / 15 / 25) when a 2nd live module activates so cross-
    # module concentration stays bounded.
    per_event_cap_pct: float = 0.05
    per_category_cap_pct: float = 0.20
    per_module_cap_pct: float = 0.35

    # Avellaneda-Stoikov gamma (risk aversion). 0.1 is the starter value
    # specified in CLAUDE.md Section E.
    as_gamma: float = 0.1

    # Kelly fraction
    kelly_fraction: float = 0.25

    # Misc
    log_level: str = "INFO"

    # Polymarket.US mode (independent of Kalshi per CLAUDE.md P6 revised).
    # PM has NO demo environment; legal values are 'backtest'|'paper'|'live'.
    # The runner falls back to 'paper' when POLYMARKET_MODE is unset.
    polymarket_mode: RunMode = "paper"

    # ---- derived URLs ----

    def bankroll_for(self, mode: Optional[str]) -> Decimal:
        """Configured bankroll for ``mode``. Live / demo callers should
        prefer ``db.latest_live_balance_usd()`` (the venue API) — this
        method's live value is just the cold-start fallback."""
        if (mode or "").lower() in ("live", "demo"):
            return self.bankroll_usd_live or self.bankroll_usd
        return self.bankroll_usd_paper or self.bankroll_usd

    @property
    def rest_base(self) -> str:
        return PROD_REST_BASE if self.kalshi_env == "prod" else DEMO_REST_BASE

    @property
    def ws_url(self) -> str:
        return PROD_WS_URL if self.kalshi_env == "prod" else DEMO_WS_URL

    @property
    def is_real_money(self) -> bool:
        """True when EITHER venue is in 'live' mode (placing real-currency
        orders against prod). 'demo' uses fake money; 'paper' and
        'backtest' never touch the write API at all.

        Audit P2-2: pre-fix this only checked the Kalshi mode. A
        Kalshi-paper / PM-live setup returned False — operator
        displays would say 'no real money' while PM was placing live
        orders. Now: OR across both venues so any live-money path
        flips this to True.
        """
        return self.mode == "live" or self.polymarket_mode == "live"

    def summary(self) -> str:
        """Human-readable startup banner.

        For 'live' or 'demo' modes this is bold-red so it's impossible to
        miss in a terminal. CLAUDE.md P6.d.
        """
        lines = [
            "=" * 64,
            f"KALSHI_MODE:     {self.mode}",
            f"POLYMARKET_MODE: {self.polymarket_mode}",
            f"KALSHI_ENV:      {self.kalshi_env}",
            f"REST base:       {self.rest_base}",
            f"WS URL:          {self.ws_url}",
            f"Key ID:          {self.api_key_id}",
            f"Key path:        {self.private_key_path}",
            f"Bankroll (paper):  ${self.bankroll_for('paper'):,.2f} (env config)",
            f"Bankroll (live):   from venue API at runtime "
            f"(fallback ${self.bankroll_for('live'):,.2f})",
            f"Active mode: {self.mode}",
            f"Rate tier:       {self.rate_limit_tier}",
            "=" * 64,
        ]
        body = "\n".join(lines)
        if self.mode in ("live", "demo") or self.polymarket_mode == "live":
            if self.mode == "live" or self.polymarket_mode == "live":
                warn = "REAL ORDERS WILL BE PLACED"
            else:
                warn = "DEMO ORDERS (FAKE MONEY) WILL BE PLACED"
            return _red_bold(f"{body}\n!!! {warn} !!!")
        return body


# ---- Loader -----------------------------------------------------------------


_loaded_settings: Optional[Settings] = None


def _resolve_keys(env_name: str) -> tuple[str, Path]:
    """Pick the correct API key + private-key path for the active env."""
    if env_name == "prod":
        key_id = os.environ.get("KALSHI_API_KEY_ID", "")
        key_path = os.environ.get("KALSHI_PRIVATE_KEY_PATH", "")
    elif env_name == "demo":
        key_id = os.environ.get("KALSHI_DEMO_API_KEY_ID", "")
        key_path = os.environ.get("KALSHI_DEMO_PRIVATE_KEY_PATH", "")
    else:
        raise ConfigError(f"Unknown KALSHI_ENV={env_name!r}; expected 'prod' or 'demo'")

    if not key_id:
        raise ConfigError(f"Missing KALSHI_API_KEY_ID for env={env_name}")
    if not key_path:
        raise ConfigError(f"Missing KALSHI_PRIVATE_KEY_PATH for env={env_name}")
    p = Path(key_path)
    if not p.exists():
        raise ConfigError(f"Private key file not found: {p}")
    return key_id, p


def load_settings(*, override_mode: Optional[RunMode] = None) -> Settings:
    """Read .env, validate, and return Settings.

    Re-reads on every call by design — tests construct purpose-built modes.
    The runner uses get_settings() (cached).

    Env-pollution defense per kalshi-flb's Hard Rule #1
    (notes/kalshi_flb_deep_audit.md row 7) and CLAUDE.md P6.d ("mode
    confusion has caused real losses on real bots — make it impossible
    to be unsure which mode is on"). python-dotenv's load_dotenv() does
    NOT override existing env vars, so a shell-set KALSHI_MODE=paper
    silently wins over KALSHI_MODE=live in .env. For safety-critical
    mode/env vars we pop the shell-set values before load_dotenv() so
    .env is the unambiguous source of truth. KALSHI_ENV got this
    defense in the original audit; KALSHI_MODE + POLYMARKET_MODE
    deserve the same — both gate real-money writes per P6.
    Pytest is exempted: conftest stubs load_dotenv to a no-op and
    relies on monkeypatched env vars as the test source of truth.
    """
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        for k in ("KALSHI_ENV", "KALSHI_MODE", "POLYMARKET_MODE"):
            os.environ.pop(k, None)
    load_dotenv()

    env_name = os.environ.get("KALSHI_ENV", "prod").lower()
    raw_mode = (override_mode or os.environ.get("KALSHI_MODE", "paper")).lower()

    if raw_mode not in ("backtest", "paper", "demo", "live"):
        raise ConfigError(
            f"KALSHI_MODE must be one of backtest|paper|demo|live, got {raw_mode!r}"
        )
    mode: RunMode = raw_mode  # type: ignore[assignment]

    # POLYMARKET_MODE: independent gating per CLAUDE.md P6 (revised). PM
    # has NO demo environment so 'demo' is not a legal value here. Fail
    # fast on a typo (M4 audit fix — silent permissive comparison was a
    # latent foot-gun on promotion).
    raw_pm_mode = (os.environ.get("POLYMARKET_MODE", "paper") or "paper").lower()
    if raw_pm_mode not in ("backtest", "paper", "live"):
        raise ConfigError(
            f"POLYMARKET_MODE must be one of backtest|paper|live, got "
            f"{raw_pm_mode!r}. Polymarket.US has no demo environment."
        )
    pm_mode: RunMode = raw_pm_mode  # type: ignore[assignment]

    key_id, key_path = _resolve_keys(env_name)

    # Bankroll validation (M3 audit fix). 0 makes every cap 0 (silent
    # risk-block); negative makes caps permissive. Either way the runner
    # is misconfigured. We require strictly positive.
    bankroll = Decimal(os.environ.get("KALSHI_BANKROLL_USD", "1000"))
    if bankroll <= 0:
        raise ConfigError(
            f"KALSHI_BANKROLL_USD must be > 0, got {bankroll}. Caps + Kelly "
            f"sizing degenerate at 0; negative bankroll makes caps permissive."
        )

    # Per-mode bankrolls. Paper is sim notional; live's source of truth
    # is the venue API at runtime — KALSHI_BANKROLL_USD_LIVE is the
    # cold-start fallback only. Both fall back to the single legacy
    # KALSHI_BANKROLL_USD when unset.
    bankroll_paper_env = os.environ.get("KALSHI_BANKROLL_USD_PAPER", "").strip()
    bankroll_live_env = os.environ.get("KALSHI_BANKROLL_USD_LIVE", "").strip()
    bankroll_paper: Optional[Decimal] = None
    bankroll_live: Optional[Decimal] = None
    if bankroll_paper_env:
        bankroll_paper = Decimal(bankroll_paper_env)
        if bankroll_paper <= 0:
            raise ConfigError(
                f"KALSHI_BANKROLL_USD_PAPER must be > 0, got {bankroll_paper}."
            )
    if bankroll_live_env:
        bankroll_live = Decimal(bankroll_live_env)
        if bankroll_live <= 0:
            raise ConfigError(
                f"KALSHI_BANKROLL_USD_LIVE must be > 0, got {bankroll_live}."
            )

    # Ensure log dirs exist so callers don't have to defensively mkdir
    for d in (LOGS_DIR, LOGS_PAPER_DIR, LOGS_LIVE_DIR, LOGS_DEMO_DIR, LOGS_BACKTEST_DIR):
        d.mkdir(parents=True, exist_ok=True)

    s = Settings(
        kalshi_env=env_name,
        mode=mode,
        api_key_id=key_id,
        private_key_path=key_path,
        bankroll_usd=bankroll,
        bankroll_usd_paper=bankroll_paper,
        bankroll_usd_live=bankroll_live,
        rate_limit_tier=os.environ.get("KALSHI_RATE_TIER", "basic"),
        # Audit-33 (2026-05-23): the env-var fallbacks here MUST mirror
        # the Settings dataclass defaults, otherwise load_settings()
        # silently downgrades the production caps. Pre-audit-33 the
        # fallbacks were stale at audit-24 P9.1 values (0.15 / 0.25)
        # while the dataclass defaults were already audit-32 (0.20 /
        # 0.35), so the running bot at audit-32 time was actually at
        # 5/15/25, not the documented 5/20/35. test_audit_32_caps
        # passed because it instantiated Settings(...) directly,
        # bypassing load_settings. The deeper-audit shipped a guard
        # test (test_load_settings_matches_dataclass_defaults) that
        # catches future drift.
        per_event_cap_pct=float(os.environ.get("KALSHI_CAP_EVENT_PCT", "0.05")),
        per_category_cap_pct=float(os.environ.get("KALSHI_CAP_CATEGORY_PCT", "0.20")),
        per_module_cap_pct=float(os.environ.get("KALSHI_CAP_MODULE_PCT", "0.35")),
        as_gamma=float(os.environ.get("AS_GAMMA", "0.1")),
        kelly_fraction=float(os.environ.get("KELLY_FRACTION", "0.25")),
        log_level=os.environ.get("LOG_LEVEL", "INFO"),
        polymarket_mode=pm_mode,
    )
    return s


def get_settings() -> Settings:
    """Cached settings accessor. The first call loads .env and prints the
    startup banner; subsequent calls return the same instance."""
    global _loaded_settings
    if _loaded_settings is None:
        _loaded_settings = load_settings()
    return _loaded_settings


def reset_settings_cache() -> None:
    """For tests: clears the cached Settings so the next get_settings()
    rereads the environment."""
    global _loaded_settings
    _loaded_settings = None


# ---- CLI smoke test ---------------------------------------------------------

if __name__ == "__main__":
    s = get_settings()
    print(s.summary())
    sys.exit(0)
