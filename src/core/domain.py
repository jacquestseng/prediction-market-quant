"""Domain objects shared across all modes (backtest / paper / demo / live).

These dataclasses are deliberately frozen and minimal. They are the contract
between strategies, the signal aggregator, the risk manager, and the
execution layer. Anything that crosses one of those seams must be one of
these types — not a dict, not a tuple, not a kwargs blob.

Field naming follows research/kalshi_docs/specs/openapi.yaml. In particular,
the Kalshi V2 wire format uses fixed-point dollar **strings** for prices
("0.4200") and fixed-point contract count strings for sizes ("13.00"). We
parse those into Decimal at the boundary so the rest of the codebase stays
in native Python types.

References:
- research/kalshi_docs/getting_started/orderbook_responses.md
- research/kalshi_docs/getting_started/fixed_point_migration.md
- research/kalshi_docs/api_reference/create_order_v2.md
- research/papers/dellavedova_2026_execution_not_information.pdf  (P1)
- research/papers/yang_2026_skilled_liquidity_provision.pdf       (P2)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Iterable, Literal, Optional

# ---- Type aliases for clarity at call sites -----------------------------------

Side = Literal["yes", "no"]
"""Strategy-side language. We always reason in YES/NO at the strategy layer
even though the V2 order endpoint quotes everything as bid/ask on the YES
leg (see api_reference/create_order_v2.md: 'sell YES is economically
equivalent to buy NO at 1 - price'). The conversion happens in
src/core/kalshi_api.py at the wire boundary, not here."""

Action = Literal["buy", "sell"]
Urgency = Literal["maker_only", "normal", "high"]
"""P1+P2: every Signal carries an urgency. maker_only is the default;
'high' allows the execution layer to escalate to a taker fill if
(estimated_edge - spread - adverse_selection_estimate) > margin."""

TimeInForce = Literal["fill_or_kill", "good_till_canceled", "immediate_or_cancel"]
SelfTradePrevention = Literal["taker_at_cross", "maker"]
RunMode = Literal["backtest", "paper", "demo", "live"]
"""See CLAUDE.md P6 for the meaning of each mode and the gating rules."""

Venue = Literal["kalshi", "polymarket"]
"""Per CLAUDE.md P5 (revised session 6): both Kalshi and Polymarket are
first-class execution venues. Each Market, Order, Fill, and Signal
carries the venue tag so the execution layer can route correctly and
the risk manager can enforce the cross_venue_outcome_lock. Default is
'kalshi' for backward compat with code paths written before session 6."""


# ---- Constants ----------------------------------------------------------------

ONE_DOLLAR = Decimal("1.00")
ZERO = Decimal("0")
MIN_TICK = Decimal("0.01")
"""Most Kalshi markets quote at 1¢ ticks. A few sub-penny markets exist; we
only check this constant where logic actually depends on the tick — never
hard-code "0.01" in business code."""

MAX_LIMIT_PRICE = Decimal("0.99")
"""Kalshi rejects orders at $1.00 (no upside) and $0.00 (no downside).
The legal upper bound for a limit price is $0.99, lower bound MIN_TICK.
Centralised here so strategies don't hardcode 0.99 in business code."""


# ---- Decimal helpers ---------------------------------------------------------


def to_decimal(x: str | int | float | Decimal) -> Decimal:
    """Coerce a wire value (often a fixed-point string) into Decimal.

    The Kalshi V2 wire format always sends prices and counts as strings to
    avoid binary-float drift; we preserve that discipline by passing through
    Decimal() rather than float().
    """
    if isinstance(x, Decimal):
        return x
    return Decimal(str(x))


def yes_equivalent_price(side: str, fill_price: Decimal) -> Decimal:
    """Convert a fill's wire price into yes-axis units.

    For YES fills: returns the price as-is.
    For NO fills: returns 1 - price (the implied YES probability).

    Audit-21 P7: consolidates the yes-eq logic that was duplicated in
    `positions._yes_eq_price` (operates on dict rows) and inline in
    `risk_manager.record_fill`. Centralised so future axis-confusion
    bugs surface in one place. The sister bug `positions_yes_equivalent`
    memory documented why this matters: BUY NO @ \$0.85 is yes-eq
    SHORT YES @ \$0.15; using raw fill_price as yes-axis produces
    bookkeeping errors that cascade into MTM, kill switch, dashboards.
    """
    return fill_price if side == "yes" else (ONE_DOLLAR - fill_price)


def yes_equivalent_signed_qty(side: str, action: str, qty: int) -> int:
    """Convert a fill's (side, action, qty) into signed YES contracts.

    BUY YES → +qty (long YES)
    SELL YES → -qty (short YES)
    BUY NO  → -qty (long NO == short YES)
    SELL NO → +qty (short NO == long YES)

    Same convention as `positions._signed_qty`. Single source of truth
    so future changes don't drift between callers.
    """
    signed = qty
    if action == "sell":
        signed = -signed
    if side == "no":
        signed = -signed
    return signed


def derive_yes_ask(best_no_bid: Decimal | None) -> Decimal | None:
    """yes_ask = $1.00 - best_no_bid. Per orderbook_responses.md, Kalshi's
    orderbook returns bids only and the asks must be derived this way.
    Returns None when the NO side is empty (no implied YES ask exists)."""
    if best_no_bid is None:
        return None
    return ONE_DOLLAR - best_no_bid


def derive_no_ask(best_yes_bid: Decimal | None) -> Decimal | None:
    """no_ask = $1.00 - best_yes_bid. Symmetric to derive_yes_ask."""
    if best_yes_bid is None:
        return None
    return ONE_DOLLAR - best_yes_bid


# ---- Signal -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Signal:
    """Strategy output: 'I think YES on this market is worth fair_value;
    here's how confident I am, and how much urgency I want around the fill.'

    The signal aggregator (src/core/signal_aggregator.py) combines signals
    from multiple modules on the same ticker into a single QuoteRequest.

    Per CLAUDE.md P1: every strategy must emit a fair_value AND an urgency
    score. Per P3: the aggregator may apply domain priors (politics /
    weather / sports) before forwarding to risk + execution.
    """

    module_id: str
    market_ticker: str
    side: Side
    fair_value: Decimal
    confidence: float  # in [0, 1]
    urgency: Urgency
    horizon_seconds: int  # how long the strategy expects this view to hold
    rationale: str
    source_paper: str  # path under research/ that motivates this signal
    venue: Venue = "kalshi"  # P5 (revised): venue routing; default Kalshi
    action: Action = "buy"
    """Buy-or-sell intent. Default 'buy' for backward compat with
    existing strategies. LIP MM uses both 'buy' (bid-side maker
    quote) and 'sell' (ask-side maker quote) to emit a two-sided
    quote pair; without this field, the aggregator collapsed both
    into a single mid-priced order and half the LIP intent never
    became real orders (session-17 fix)."""
    desired_size: Optional[int] = None
    """Audit-23.18 F13: maker-quote target size in contracts.
    When SET, the runner uses this (clamped by per-event/module/
    category caps) instead of Kelly-derived sizing. When None
    (default), the runner falls back to Kelly. The split matters
    because the two sizing models have different inputs:
      * LIP MM: rebate scales with size up to LIP target_size (the
        Kalshi pool's qualifying volume). Each contract earns a
        proportional share — quote-at-target-size is +EV all the way
        up to the per-event cap.
      * FLB: directional bet sized on calibrated edge per contract.
        Kelly is the correct framework here (and the signal_edge
        encodes the alpha).
    Pre-F13 the runner Kelly-sized LIP MM signals; signal_edge for a
    maker quote = half-spread ~1¢, Kelly cash budget = $0.50, sized
    to 1 contract. The bot was leaving 80-95% of available LIP rebate
    volume on the table."""
    kelly_multiplier: float = 1.0
    """Audit-25: Della Vedova lifecycle-timing scale on Kelly sizing.
    Strategies can request a fraction of the Kelly-derived size — never
    a multiple — to encode out-of-band intuitions the calibrator doesn't
    have access to. FLB uses this to shrink positions in short-TTR
    markets (1h–24h) where the empirical realized ROI is materially
    lower than the calibrated edge_lo would suggest (Della Vedova
    2026 §4: ~70% of bot edge is lifecycle timing).

    Must be in (0, 1]. The runner multiplies kelly_n by this BEFORE
    clamping by per-event/per-module/per-category caps; values >1.0
    are rejected at __post_init__ time to keep this strictly a
    size-reduction lever (no strategy can size LARGER than Kelly via
    this path — caps are the only legitimate upper bound).

    The aggregator takes MIN across contributors: if two strategies
    fire on the same (ticker, side, action) and one wants 0.5× while
    the other wants 1.0×, the conservative 0.5× wins. Matches the
    project's defense-in-depth posture (the LEAST permissive opinion
    among contributors carries the day for cap-affecting fields)."""

    def __post_init__(self) -> None:
        if not (0.0 <= self.confidence <= 1.0):
            raise ValueError(f"confidence must be in [0,1], got {self.confidence!r}")
        if not (Decimal("0") <= self.fair_value <= ONE_DOLLAR):
            raise ValueError(f"fair_value must be in [0, 1.00], got {self.fair_value!r}")
        if self.desired_size is not None and self.desired_size <= 0:
            raise ValueError(
                f"desired_size must be positive when set, got {self.desired_size!r}"
            )
        if not (0.0 < self.kelly_multiplier <= 1.0):
            raise ValueError(
                f"kelly_multiplier must be in (0, 1], got {self.kelly_multiplier!r}"
            )


# ---- Order --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Order:
    """An intent to place a single order. Constructed by the execution layer
    after the risk manager approves a QuoteRequest. The execution layer is
    the ONE place that turns Orders into Kalshi V2 wire payloads (or into
    paper/backtest simulated fills).

    `mode` is recorded on every Order so logs and the paper-mode ledger can
    never lose track of which mode produced the order. CLAUDE.md P6.d.
    """

    market_ticker: str
    side: Side
    action: Action
    quantity: int
    limit_price: Decimal
    time_in_force: TimeInForce
    client_order_id: str
    mode: RunMode
    self_trade_prevention: SelfTradePrevention = "taker_at_cross"
    post_only: bool = False
    order_group_id: Optional[str] = None  # P4 / circuit breaker plumbing
    rationale: str = ""
    venue: Venue = "kalshi"  # P5 (revised): execution layer routes by venue
    outcome_id: Optional[str] = None
    """The cross-venue outcome key (e.g., FOMC-Dec-25bp). Populated when
    the universe selector knows the same outcome trades on the other
    venue too — used by RiskManager.cross_venue_outcome_lock to enforce
    P5. None for venue-unique outcomes."""

    def __post_init__(self) -> None:
        if self.quantity <= 0:
            raise ValueError(f"quantity must be positive, got {self.quantity}")
        if not (Decimal("0") < self.limit_price < ONE_DOLLAR):
            # Kalshi rejects 0 and 1.00 limit prices; binary outcome only.
            raise ValueError(
                f"limit_price must be in (0, 1.00) exclusive, got {self.limit_price!r}"
            )


# ---- Fill ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Fill:
    """An actual or simulated fill. `simulated=True` means this fill came
    from the paper or backtest simulator and never touched the exchange."""

    market_ticker: str
    side: Side
    action: Action
    quantity: int
    fill_price: Decimal
    fee: Decimal
    fill_time: datetime
    simulated: bool
    client_order_id: Optional[str] = None
    order_id: Optional[str] = None
    rationale: str = ""
    venue: Venue = "kalshi"  # P5 (revised)
    outcome_id: Optional[str] = None  # cross-venue outcome key

    def __post_init__(self) -> None:
        if self.fill_time.tzinfo is None:
            raise ValueError("fill_time must be timezone-aware (use UTC)")


# ---- Market -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Market:
    """A snapshot of a Kalshi market's static + slow-moving fields. Built by
    src/core/kalshi_api.KalshiClient.get_market from /markets/{ticker}.

    Field names mirror the OpenAPI schema where possible. We deliberately do
    NOT reproduce every Market field from the spec — only the ones the
    strategies and risk plumbing actually consume. Add new fields here when
    a strategy needs them and update the wire parser at the same time.

    `lip_eligible` and `vip_eligible` are populated by joining against
    GET /incentives (api_reference/get_incentives.md). They do not come
    directly from /markets/{ticker}.
    """

    ticker: str
    event_ticker: str
    series_ticker: str
    status: str  # 'open' | 'closed' | 'settled' | ...
    yes_bid: Optional[Decimal]
    yes_ask: Optional[Decimal]  # implied via 1 - best_no_bid
    no_bid: Optional[Decimal]
    no_ask: Optional[Decimal]   # implied via 1 - best_yes_bid
    last_price: Optional[Decimal]
    volume: int
    open_interest: int
    fee_type: str  # Kalshi: 'quadratic'|'quadratic_with_maker_fees'|'flat'
    # Session-19: fee_type lives on the SERIES per Kalshi OpenAPI spec —
    # not the market. KalshiClient hydrates it from /v2/series/{ticker}
    # via _series_fee_cache, alongside fee_multiplier (default 1.0).
    fee_multiplier: float = 1.0
    fee_overrides: dict[str, str] = field(default_factory=dict)
    lip_eligible: bool = False
    vip_eligible: bool = False
    category: Optional[str] = None
    close_time: Optional[datetime] = None
    expiration_time: Optional[datetime] = None
    raw: dict = field(default_factory=dict)  # the raw wire payload, for debugging
    venue: Venue = "kalshi"  # P5 (revised): which venue this market lives on
    outcome_id: Optional[str] = None
    """Cross-venue outcome identifier — same outcome on K and P share the
    same outcome_id. Populated by config/outcome_mappings.yaml in the
    universe selector. None for venue-unique markets (most are)."""


# ---- Order book snapshot ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OrderBookSnapshot:
    """Snapshot of the orderbook for a single market.

    The wire format stores `yes_dollars` and `no_dollars` (see
    research/kalshi_docs/specs/openapi.yaml: OrderbookCountFp). Each list is
    sorted ascending by price, so the *last* element is the best bid for
    that side.

    NB: Kalshi returns BIDS ONLY. The yes_ask and no_ask are derived via
    1 - best_no_bid and 1 - best_yes_bid respectively. Per
    research/kalshi_docs/getting_started/orderbook_responses.md.
    """

    ticker: str
    ts: datetime  # UTC, ms-precision recommended
    yes_dollars: tuple[tuple[Decimal, Decimal], ...]  # ((price, size), ...)
    no_dollars: tuple[tuple[Decimal, Decimal], ...]

    # ---- best-of-book ----------------------------------------------------

    @property
    def best_yes_bid(self) -> Optional[Decimal]:
        return self.yes_dollars[-1][0] if self.yes_dollars else None

    @property
    def best_no_bid(self) -> Optional[Decimal]:
        return self.no_dollars[-1][0] if self.no_dollars else None

    @property
    def derived_yes_ask(self) -> Optional[Decimal]:
        return derive_yes_ask(self.best_no_bid)

    @property
    def derived_no_ask(self) -> Optional[Decimal]:
        return derive_no_ask(self.best_yes_bid)

    # ---- derived aggregates ---------------------------------------------

    @property
    def mid(self) -> Optional[Decimal]:
        """Midpoint of the YES quote; None if either side is empty."""
        b, a = self.best_yes_bid, self.derived_yes_ask
        if b is None or a is None:
            return None
        return (b + a) / Decimal(2)

    @property
    def spread(self) -> Optional[Decimal]:
        b, a = self.best_yes_bid, self.derived_yes_ask
        if b is None or a is None:
            return None
        return a - b

    def total_yes_size_within(self, depth_dollars: Decimal) -> Decimal:
        """Total YES contracts available within `depth_dollars` of the best YES bid."""
        if not self.yes_dollars:
            return ZERO
        best = self.best_yes_bid
        assert best is not None
        total = ZERO
        for price, size in reversed(self.yes_dollars):
            if best - price > depth_dollars:
                break
            total += size
        return total

    def total_no_size_within(self, depth_dollars: Decimal) -> Decimal:
        if not self.no_dollars:
            return ZERO
        best = self.best_no_bid
        assert best is not None
        total = ZERO
        for price, size in reversed(self.no_dollars):
            if best - price > depth_dollars:
                break
            total += size
        return total


# ---- Incentive ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Incentive:
    """One row from GET /incentives. Used to mark Market.lip_eligible and
    Market.vip_eligible. The exact field set is wider on the wire; we only
    keep what the LIP scorer (src/strategies/lip_market_maker.py) needs."""

    market_ticker: str
    program: Literal["LIP", "VIP", "BOTH"]
    raw: dict = field(default_factory=dict)


# ---- QuoteRequest ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class QuoteRequest:
    """Aggregator output: a single combined view of fair value for a ticker,
    along with the recommended action. The risk manager turns this into one
    or more concrete Orders (sized, capped, skewed for inventory).

    fair_value is the confidence-weighted aggregate from contributing
    Signals. urgency is the *max* urgency across them — escalation wins.
    """

    market_ticker: str
    fair_value: Decimal
    confidence: float
    urgency: Urgency
    contributing_module_ids: tuple[str, ...]
    rationale: str
    horizon_seconds: int
    side: Side = "yes"
    action: Action = "buy"
    """Per session-17: aggregator emits one QR per (ticker, side, action)
    cohort so a two-sided maker (LIP MM bid + ask) becomes two QRs
    instead of one collapsed mid-priced order. Defaults preserve
    backward-compat with existing single-direction strategies."""
    desired_size: Optional[int] = None
    """Audit-23.18 F13: forwarded from Signal.desired_size. When the
    aggregator merges multiple signals on the same (ticker, side,
    action), it takes MAX of their desired_size values — the most
    aggressive maker wins. The runner clamps to per-event /
    per-module / per-category caps before placing the order."""
    kelly_multiplier: float = 1.0
    """Audit-25: forwarded from Signal.kelly_multiplier. Aggregator
    takes the MIN across contributors (most-conservative wins). Runner
    multiplies kelly_n by this before clamping caps. Strictly in (0, 1]
    — see Signal.kelly_multiplier docstring."""


__all__ = [
    "Side",
    "Action",
    "Urgency",
    "TimeInForce",
    "SelfTradePrevention",
    "RunMode",
    "Venue",
    "ONE_DOLLAR",
    "ZERO",
    "MIN_TICK",
    "to_decimal",
    "yes_equivalent_price",
    "yes_equivalent_signed_qty",
    "derive_yes_ask",
    "derive_no_ask",
    "Signal",
    "Order",
    "Fill",
    "Market",
    "OrderBookSnapshot",
    "Incentive",
    "QuoteRequest",
]
