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

    # Money — paper and live are SEPARATE BOOKS per audit-10.5. Pre-fix
    # there was a single `bankroll_usd` shared by both modes; an
    # operator with $1k paper play-money and $5k of real-money deposit
    # would have caps computed against $1k for both. That breaks the
    # whole point of P6 mode discipline (paper and live treated as
    # totally distinct). `bankroll_usd` is now legacy "default" — when
    # `bankroll_usd_paper` / `bankroll_usd_live` are unset they fall
    # back to it. Helper `bankroll_for(mode)` is the canonical reader.
    bankroll_usd: Decimal
    bankroll_usd_paper: Optional[Decimal] = None
    bankroll_usd_live: Optional[Decimal] = None

    # Tier (used by the rate limiter; defaults to Basic per Kalshi default)
    rate_limit_tier: str = "basic"

    # Module sizing caps (overridable in .env later)
    per_event_cap_pct: float = 0.05
    per_category_cap_pct: float = 0.25
    per_module_cap_pct: float = 0.20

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
        """Return the configured bankroll for the given mode.

        Audit-10.5.1: paper and live have DIFFERENT primary sources.
          • Paper / backtest: env config (notional, for the sim).
          • Live / demo: the venue API balance is the source of
            truth; this method only returns the env override (used
            as a cold-start fallback before the first heartbeat
            lands). Callers wanting the actual live bankroll should
            go through ``db.latest_live_balance_usd()``.

        The legacy single ``bankroll_usd`` env is the fallback for
        either when the per-mode env vars are unset.
        """
        m = (mode or "").lower()
        if m in ("live", "demo"):
            return self.bankroll_usd_live or self.bankroll_usd
        # paper, backtest, or unknown all map to paper bankroll
        return self.bankroll_usd_paper or self.bankroll_usd

    @property
    def rest_base(self) -> str:
        return PROD_REST_BASE if self.kalshi_env == "prod" else DEMO_REST_BASE

    @property
    def ws_url(self) -> str:
        return PROD_WS_URL if self.kalshi_env == "prod" else DEMO_WS_URL

    @property
    def is_real_money(self) -> bool:
        """True only when we are placing real-currency orders against prod.
        'demo' uses fake money; 'paper' and 'backtest' never touch the
        write API at all."""
        return self.mode == "live"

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
            f"Bankroll (paper): ${self.bankroll_for('paper'):,.2f}",
            f"Bankroll (live):  ${self.bankroll_for('live'):,.2f}",
            f"Active bankroll: ${self.bankroll_for(self.mode):,.2f} (mode={self.mode})",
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
    (notes/kalshi_flb_deep_audit.md row 7): a shell-set KALSHI_ENV would
    silently override the .env value and route prod traffic to demo or
    vice versa. We pop the shell-set values before load_dotenv() so .env
    is the only source of truth for environment selection.
    """
    for k in ("KALSHI_ENV",):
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

    # Audit-10.5: per-mode bankrolls. paper and live are separate books;
    # caps + Kelly should size off the right one based on mode.
    # Env-var resolution:
    #   KALSHI_BANKROLL_USD_PAPER  → paper-mode static base (default = KALSHI_BANKROLL_USD)
    #   KALSHI_BANKROLL_USD_LIVE   → live/demo-mode static base (default = KALSHI_BANKROLL_USD)
    # When the operator doesn't separate them, both fall back to the
    # legacy single number — single-bankroll setups keep working.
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
        per_event_cap_pct=float(os.environ.get("KALSHI_CAP_EVENT_PCT", "0.05")),
        per_category_cap_pct=float(os.environ.get("KALSHI_CAP_CATEGORY_PCT", "0.25")),
        per_module_cap_pct=float(os.environ.get("KALSHI_CAP_MODULE_PCT", "0.20")),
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
