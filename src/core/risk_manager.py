"""Risk manager: caps, sizing, inventory skew, adverse-selection budget.

Implements CLAUDE.md Section E hard rules and the inventory dynamics from
research/papers/yang_2026_skilled_liquidity_provision.pdf §3.2 (Avellaneda-
Stoikov half-spread + skew). The execution layer queries the risk manager
before any order leaves the bot; refusal here is a guard rail.

References:
- research/papers/yang_2026_skilled_liquidity_provision.pdf       (P2)
- research/papers/dellavedova_2026_execution_not_information.pdf  (P1)
- research/papers/akey_gregoire_harvie_harvie_martineau_2026_who_wins.pdf
  (maker discipline; supports the adverse-selection budget shape).
- CLAUDE.md Section E

DESIGN CHOICE (not from research): rolling 50-fill adverse-selection
window is hand-picked. Yang 2026 uses a 100-trade window for the
"selectivity" measurement; we use 50 because our fill rate at $1k bankroll
will be much lower and 100 fills can take days. Reconsider once fill
volume is high enough.
"""
from __future__ import annotations

import json
import math
import os
from collections import defaultdict, deque, namedtuple
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional

from src.core.config import LOGS_DIR, Settings, get_settings
from src.core.domain import Fill, Market, Order
from src.core.logging import get_logger

logger = get_logger(__name__)


# Persistent adverse-selection window — survives runner restarts so
# widen_spread() doesn't go cold for the first 50 fills after every
# crash. Snapshotted on every record_fill() so a SIGKILL still leaves
# usable state on disk.
ADVERSE_TRACKER_PATH = LOGS_DIR / "adverse_selection_window.json"


# ---- adverse-selection tracking ---------------------------------------------


@dataclass
class _AdverseRecord:
    fill_price: Decimal
    mid_at_fill: Decimal
    side: str  # 'yes' or 'no'
    ts: datetime
    realised: Optional[Decimal] = None  # set ~5 min later
    venue: str = "kalshi"  # session-14: per-venue filter for widen_spread()
    ticker: str = ""       # 2026-05-08: required for settle_adverse_realised()
                            # mid lookup; was previously set as a dynamic
                            # attribute which got overwritten by subsequent
                            # fills before settlement could resolve.


@dataclass
class AdverseSelectionTracker:
    """Rolling 50-fill window measuring (fill_price - mid_t+5min).

    Per Yang 2026 §3.2 + Akey 2026 (informed-flow filter): if the resting
    order tends to fill just before the mid moves against it, we are
    losing money to informed flow. Widen the spread when realised
    adverse_selection > LIP rebate + maker savings.

    The window is snapshotted to ``ADVERSE_TRACKER_PATH`` after every
    fill so the heuristic survives runner restarts. Without persistence
    the first 50 fills after every restart had no widening signal —
    a real cost in live mode.
    """

    window: int = 50
    history: deque[_AdverseRecord] = field(default_factory=deque)
    persist_path: Optional[Path] = None
    expected_mode: Optional[str] = None
    """Mode tag baked into the persisted snapshot. On load we refuse to
    accept a snapshot whose ``mode`` differs from this — a stale
    backtest-mode window must NEVER seed a live runner's widen_spread()
    heuristic, and vice versa. Set to ``settings.mode`` by RiskManager."""

    def record_fill(self, fill: Fill, mid_at_fill: Decimal) -> None:
        rec = _AdverseRecord(
            fill_price=fill.fill_price,
            mid_at_fill=mid_at_fill,
            side=fill.side,
            ts=fill.fill_time,
            venue=getattr(fill, "venue", "kalshi") or "kalshi",
            ticker=fill.market_ticker,
        )
        self.history.append(rec)
        while len(self.history) > self.window:
            self.history.popleft()
        # Best-effort snapshot. Persistence failures must NOT abort
        # the fill recording — the in-memory state is the source of
        # truth during a session; the file is just a restart aid.
        try:
            self._save()
        except Exception as exc:
            logger.debug(
                "adverse_tracker_save_failed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )

    def settle_realised(self, mid_5min_later: dict[datetime, Decimal]) -> None:
        """Backfill realised adverse-selection for any record old enough.

        Caller passes a dict of fill_time -> mid 5 minutes later. We only
        compute realised once. Per session-13 cleanup (R10): the result
        is quantized to 4 decimal places ($0.0001) on assignment so a
        long-running tracker doesn't accumulate trailing-digit noise
        when ``average_realised`` sums hundreds of records."""
        any_updated = False
        _Q = Decimal("0.0001")
        for rec in self.history:
            if rec.realised is None and rec.ts in mid_5min_later:
                m = mid_5min_later[rec.ts]
                # adverse selection = signed move against our side, in $/contract
                if rec.side == "yes":
                    rec.realised = (rec.fill_price - m).quantize(_Q)  # we paid more than fair
                else:
                    rec.realised = (m - rec.fill_price).quantize(_Q)
                any_updated = True
        if any_updated:
            try:
                self._save()
            except Exception:
                pass

    def average_realised(self, *, venue: Optional[str] = None) -> Decimal:
        """Mean of realised adverse-selection (fill_price − mid+5min).

        ``venue`` (session-14): if set, restrict to records on that
        venue. The Kalshi LIP MM consumes this via ``widen_spread()``
        and must NOT see PM fills (different fee model, different
        retail-flow patterns). PM eventually gets its own
        widen-spread strategy and would call with venue='polymarket'.

        ``venue=None`` (default) means "all venues" — kept for
        backwards-compat with existing call sites that pre-date the
        per-venue split.
        """
        if venue is None:
            vals = [r.realised for r in self.history if r.realised is not None]
        else:
            vals = [r.realised for r in self.history
                    if r.realised is not None and getattr(r, "venue", "kalshi") == venue]
        if not vals:
            return Decimal("0")
        return (sum(vals, Decimal("0")) / Decimal(len(vals))).quantize(Decimal("0.0001"))

    # ---- persistence ----

    def _save(self) -> None:
        """Atomic-write the window to ``persist_path`` (no-op if unset).
        Atomic = write to .tmp then rename, so a crash mid-write can't
        produce a half-baked file the next start would refuse to load.

        The ``mode`` field is included so a future ``load`` can refuse
        to accept a snapshot from a different mode — see ``load`` docstring.
        """
        if self.persist_path is None:
            return
        records = [
            {
                "fill_price": str(r.fill_price),
                "mid_at_fill": str(r.mid_at_fill),
                "side": r.side,
                "ts": r.ts.isoformat(),
                "realised": (None if r.realised is None else str(r.realised)),
                "venue": getattr(r, "venue", "kalshi"),
                # Audit-66j (audit follow-up #14): persist the ticker too —
                # settle_adverse_realised() needs it for the mid lookup, so
                # without it a restored window could never settle realised AS.
                "ticker": getattr(r, "ticker", ""),
            }
            for r in self.history
        ]
        payload = {
            "window": self.window,
            "mode": self.expected_mode,
            "history": records,
        }
        self.persist_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.persist_path.with_suffix(self.persist_path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(self.persist_path)

    def load(self) -> int:
        """Restore history from ``persist_path``. Returns the number of
        records loaded (0 if the file is missing, malformed, empty, or
        from a different mode than ``self.expected_mode``).
        Idempotent — replaces any in-memory history.

        Mode-mismatch refusal (R5): an adverse-selection window from a
        backtest run must never seed a live RiskManager and vice versa.
        Backtest fills are simulated against historical data and the
        widen_spread() signal would be meaningless live. We log + return
        0; the next ``record_fill`` will overwrite the file with the
        current mode tag."""
        if self.persist_path is None or not self.persist_path.exists():
            return 0
        try:
            raw = self.persist_path.read_text(encoding="utf-8")
            payload = json.loads(raw)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning(
                "adverse_tracker_load_failed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )
            return 0
        # Mode-mismatch refusal — only enforced when we have an
        # expected_mode set. Snapshots written before the mode tag
        # existed have ``mode=None`` and are accepted (one-time
        # migration grace). After this load, ``_save`` will rewrite
        # with the current mode.
        snapshot_mode = payload.get("mode")
        if (
            self.expected_mode is not None
            and snapshot_mode is not None
            and snapshot_mode != self.expected_mode
        ):
            logger.warning(
                "adverse_tracker_mode_mismatch_refused",
                extra={
                    "expected_mode": self.expected_mode,
                    "snapshot_mode": snapshot_mode,
                    "path": str(self.persist_path),
                },
            )
            return 0
        try:
            self.window = int(payload.get("window", self.window))
        except (TypeError, ValueError):
            pass
        self.history.clear()
        for r in payload.get("history") or []:
            try:
                rec = _AdverseRecord(
                    fill_price=Decimal(str(r["fill_price"])),
                    mid_at_fill=Decimal(str(r["mid_at_fill"])),
                    side=str(r["side"]),
                    ts=datetime.fromisoformat(r["ts"]),
                    realised=(None if r.get("realised") is None
                              else Decimal(str(r["realised"]))),
                    venue=str(r.get("venue") or "kalshi"),
                    ticker=str(r.get("ticker") or ""),  # audit follow-up #14
                )
            except (KeyError, TypeError, ValueError):
                continue
            self.history.append(rec)
        return len(self.history)


# ---- helpers ---------------------------------------------------------------


def _capital_at_risk_from_position(p) -> Decimal:
    """Audit-22b P0: capital-at-risk for cap rollups.

    The position object's `notional_usd` field is in YES-equivalent
    dollars (cost basis × signed YES qty), which is the right metric
    for MTM% display but the WRONG metric for risk caps because:
      • For a long-YES position (BUY YES @ $p), cash spent = qty × p.
        notional_usd = qty × p as well — they agree.
      • For a long-NO / short-YES position (BUY NO @ $p), cash spent
        = qty × p but notional_usd = qty × (1-p). At p=0.86 the
        rollup under-counts by ~6×, defeating the per-event cap.

    Capital at risk is the maximum loss if the contract settles
    against the position. Formula:
      net_yes > 0:  qty × avg_yes_eq_price          (long-YES cash)
      net_yes < 0:  qty × (1 - avg_yes_eq_price)    (NO cash / YES collateral)

    Where avg_yes_eq_price is the YES-equivalent entry price (the
    same one positions.py exposes as Position.avg_fill_price).

    Returns Decimal("0") on degenerate inputs so the caller never
    crashes on missing data (cap rollups must not block evaluate()).
    """
    if p is None or p.net_yes == 0:
        return Decimal("0")
    avg = getattr(p, "avg_fill_price", None)
    if avg is None or avg <= 0 or avg >= Decimal("1"):
        # Audit-33 (2026-05-23): when avg_fill_price is degenerate
        # (None / ≤0 / ≥1), fall back to the SAFE-CONSERVATIVE upper
        # bound `|qty|` (max $1 loss per contract on a binary). Pre-
        # audit-33 fell back to `|notional_usd|` which is the YES-
        # equivalent number — under-counts NO-favorite shorts by up to
        # 6× (the MIAKSTOWERS28 pattern the audit-22b P0 fix targeted).
        # Low real-world probability (FLB never trades at p≥0.97 and
        # data is well-formed), but the fail-open path existed and
        # silently downgraded caps on NO shorts.
        return Decimal(abs(int(p.net_yes)))
    if p.net_yes > 0:
        # Long YES: cash spent = qty × yes_eq_price
        return (Decimal(p.net_yes) * avg).quantize(Decimal("0.01"))
    # Short YES (long NO): cash spent = qty × (1 - yes_eq_price)
    return (Decimal(-p.net_yes) * (Decimal("1") - avg)).quantize(Decimal("0.01"))


# Synthetic netted position for the cap/MTM rollups (2026-06-08). Carries
# exactly the fields _capital_at_risk_from_position + the rollups read.
_NetPos = namedtuple(
    "_NetPos",
    ["market_ticker", "venue", "module_id", "net_yes",
     "avg_fill_price", "event_ticker"],
)


def _group_net_positions(positions):
    """Net OPPOSING legs on the same (venue, ticker) before they hit the
    cap + MTM rollups (2026-06-08 audit).

    The exposure rollups credit ``_capital_at_risk_from_position`` PER
    position. capital-at-risk is always positive, so two opposite-side
    legs on the same ticker — most commonly a ``manual_flatten`` long
    offsetting a strategy short (every operator flatten creates one) —
    were SUMMED, inflating exposure (e.g. flb_residual −53 ($48) +
    manual_flatten +33 ($3.30) = $51 for a position whose NET is 20 NO ≈
    $18). The venue nets these (Kalshi's event_exposure_dollars nets);
    the bot's caps + MTM book must too, or the per-event/module cap
    over-counts and the MTM `_open_position` write (keyed by (venue,
    ticker)) last-write-wins one leg instead of the net.

    Behaviour: a (venue, ticker) with NO opposing legs (the overwhelming
    common case — single position, or same-direction) passes through
    UNCHANGED → byte-identical caps/MTM. A ticker WITH opposing legs is
    netted at AVERAGE-COST (matching Kalshi): the net qty carries the
    dominant-direction legs' weighted-avg yes-equivalent price, attributed
    to the dominant module. Fully-flat (net 0) yields nothing.
    """
    # Group by (venue, ticker, MODE). Mode is in the key so a live and a
    # paper position on the same ticker (a dashboard mode_filter=None view)
    # are NEVER netted against each other. The RiskManager callers pass
    # single-mode-per-venue position sets, so this is byte-identical there.
    groups: dict = defaultdict(list)
    for p in positions:
        groups[(
            (getattr(p, "venue", "kalshi") or "kalshi"),
            p.market_ticker,
            getattr(p, "mode", None),
        )].append(p)
    for (pv, ticker, _pmode), plist in groups.items():
        has_long = any(p.net_yes > 0 for p in plist)
        has_short = any(p.net_yes < 0 for p in plist)
        if not (has_long and has_short):
            # No opposing legs → unchanged (byte-identical).
            for p in plist:
                yield p
            continue
        net_yes_total = sum(p.net_yes for p in plist)
        if net_yes_total == 0:
            continue  # fully flat across modules → zero exposure
        dom = [
            p for p in plist
            if p.net_yes != 0 and (p.net_yes > 0) == (net_yes_total > 0)
        ]
        dom_qty = sum(abs(p.net_yes) for p in dom)
        if dom_qty == 0:
            continue
        num = sum(
            Decimal(abs(p.net_yes)) * (p.avg_fill_price or Decimal("0"))
            for p in dom
        )
        dom_avg = (num / Decimal(dom_qty)).quantize(Decimal("0.0001"))
        rep = max(dom, key=lambda p: abs(p.net_yes))
        yield _NetPos(
            market_ticker=ticker,
            venue=pv,
            module_id=rep.module_id,
            net_yes=net_yes_total,
            avg_fill_price=dom_avg,
            event_ticker=getattr(rep, "event_ticker", None),
        )


# ---- position book ---------------------------------------------------------


@dataclass
class _Position:
    yes_contracts: int = 0  # signed: positive = long YES, negative = short YES
    realised_pnl: Decimal = Decimal("0")
    last_mid: Optional[Decimal] = None
    # 2026-06-10 (cap-breach fix): carry the cap-bucket metadata so
    # _apply_inmemory_exposure_floor can re-arm the per-event / per-module /
    # per-category buckets with the SAME keys evaluate()/the sizer read, even
    # when the _market_event_tickers cache is cold (the post-restart window
    # where the floor previously resolved the wrong event key). Populated in
    # record_fill (authoritative) and hydrate_from_db (restart).
    venue: Optional[str] = None
    event_ticker: Optional[str] = None
    module_id: Optional[str] = None
    category: Optional[str] = None


class PositionBook:
    """Tracks net inventory per market for skew/cap checks.

    Thread-safety: all reads and writes happen on the asyncio event loop;
    no locks required as long as that invariant holds."""

    def __init__(self) -> None:
        self._pos: dict[str, _Position] = defaultdict(_Position)

    def apply_fill(self, fill: Fill) -> None:
        p = self._pos[fill.market_ticker]
        signed_qty = fill.quantity if fill.action == "buy" else -fill.quantity
        if fill.side == "yes":
            p.yes_contracts += signed_qty
        else:
            # buying NO is equivalent to selling YES on the YES leg
            p.yes_contracts -= signed_qty

    def tag(
        self, ticker: str, *, venue: Optional[str] = None,
        event_ticker: Optional[str] = None, module_id: Optional[str] = None,
        category: Optional[str] = None,
    ) -> None:
        """Attach cap-bucket metadata to a held ticker (2026-06-10). Only
        overwrites a field when a non-None value is supplied, so an untagged
        apply_fill never wipes known metadata."""
        p = self._pos[ticker]
        if venue is not None:
            p.venue = venue
        if event_ticker is not None:
            p.event_ticker = event_ticker
        if module_id is not None:
            p.module_id = module_id
        if category is not None:
            p.category = category

    def net_yes(self, ticker: str) -> int:
        return self._pos[ticker].yes_contracts

    def all_positions(self) -> dict[str, _Position]:
        return dict(self._pos)

    def hydrate_from_db(self, *, mode: str, venue: str = "kalshi") -> int:
        """Audit-23.15: rebuild the in-memory book from persisted fills.

        The pre-fix book was reset to empty on every runner restart.
        That broke cap math: a position opened on day 1 was invisible
        to the runner on day 2, so caps re-armored an already-deployed
        outcome. Also fired permanent reconciliation-drift CRITICAL
        because reconcile_positions compared Kalshi's full view against
        this empty book.

        Called once at runner startup. Filters by (mode, venue) so a
        Kalshi-live runner doesn't load paper or PM fills. Skips
        markets that already resolved (no live exposure). Returns the
        count of tickers loaded.
        """
        from src.core import db
        loaded = 0
        try:
            with db.cursor() as c:
                c.execute(
                    "SELECT f.market_ticker, f.side, f.action, f.qty, "
                    "       f.event_ticker, f.module_id, r.market_result "
                    "  FROM fills f "
                    "  LEFT JOIN market_resolutions r "
                    "    ON r.market_ticker = f.market_ticker "
                    " WHERE f.mode = ? "
                    "   AND COALESCE(f.venue, 'kalshi') = ? "
                    " ORDER BY f.ts ASC",
                    (mode, venue),
                )
                rows = list(c.fetchall())
        except Exception:
            return 0
        tickers_seen: set[str] = set()
        for r in rows:
            if r["market_result"] is not None:
                continue  # settled markets have zero live exposure
            ticker = r["market_ticker"]
            qty = int(r["qty"])
            signed = qty if r["action"] == "buy" else -qty
            if r["side"] == "no":
                signed = -signed
            p = self._pos[ticker]
            p.yes_contracts += signed
            # 2026-06-10: carry cap-bucket metadata so the exposure floor
            # resolves the right (venue, event/module) keys immediately at
            # restart, before any book update warms _market_event_tickers.
            p.venue = venue
            if r["event_ticker"]:
                p.event_ticker = r["event_ticker"]
            if r["module_id"]:
                p.module_id = r["module_id"]
            tickers_seen.add(ticker)
        # Drop entries that net to zero (manually closed pre-restart)
        for t in list(self._pos.keys()):
            if self._pos[t].yes_contracts == 0:
                del self._pos[t]
            elif t in tickers_seen:
                loaded += 1
        return loaded


# ---- Avellaneda-Stoikov dynamics --------------------------------------------


def avellaneda_stoikov_half_spread(
    *, gamma: float, sigma: float, t_remaining_seconds: float, min_tick: float = 0.01
) -> float:
    """Reservation half-spread in dollars.

    Per research/papers/yang_2026_skilled_liquidity_provision.pdf §3.2:
        half_spread = max(min_tick, gamma * sigma**2 * T_remaining)
    """
    return max(min_tick, gamma * (sigma ** 2) * t_remaining_seconds)


def avellaneda_stoikov_skew(
    *, gamma: float, sigma: float, t_remaining_seconds: float, inventory: int
) -> float:
    """Reservation skew in dollars (positive = quote higher, neg = lower).

    Per Yang 2026 §3.2:
        skew = -gamma * inventory * sigma**2 * T_remaining
    Negative skew when inventory>0 means we *bid lower* and *ask lower*
    so we lean toward selling and away from buying — pulling inventory
    back toward zero.
    """
    return -gamma * inventory * (sigma ** 2) * t_remaining_seconds


# ---- Sizing -----------------------------------------------------------------


def kelly_size_dollars(
    *, edge: Decimal, price: Decimal, bankroll_usd: Decimal, fraction: float = 0.25
) -> Decimal:
    """Kelly-fractional bet size in dollars at price `price` with `edge`
    expected return per dollar staked.

    **CONTRACT — `price` MUST be the cash cost per contract on the
    trading side**, NOT the YES-equivalent price. For:
        BUY YES @ $0.85  → price=$0.85, payoff=$1−$0.85=$0.15
        BUY NO  @ $0.85  → price=$0.85, payoff=$1−$0.85=$0.15  (same)
        SELL YES @ $0.85 → price=$0.85, payoff=$1−$0.85=$0.15  (collateral)
    A future caller passing `yes_eq_price` ($0.15 for a BUY NO @ $0.85)
    would over-size by 0.85/0.15 ≈ 5.6× because Kelly's payoff term
    would explode. The downstream `_max_contracts_under_caps` clamp in
    runner.py uses the same `price` arg consistently, so both sides
    must match — caller's responsibility.

    Per CLAUDE.md Section E: default to 1/4 Kelly. If edge or price is
    zero or non-positive, return 0.
    """
    if edge <= Decimal("0") or price <= Decimal("0") or price >= Decimal("1"):
        return Decimal("0")
    # Kelly fraction f* = edge / (1 - price) for a binary contract paying $1
    #   when correct and $0 otherwise. We then scale by `fraction`.
    payoff = Decimal("1") - price
    if payoff <= Decimal("0"):
        return Decimal("0")
    f_star = edge / payoff
    f = Decimal(str(fraction)) * f_star
    if f <= Decimal("0"):
        return Decimal("0")
    # Audit-23.13: clip Kelly fraction at 1.0 as defense-in-depth.
    # If a caller passes a mis-calibrated `edge` larger than the
    # payoff (e.g., axis-leak bug producing a phantom 0.89 edge at
    # payoff=0.06), f_star explodes (14.83×) and the position would
    # size to 100% of bankroll on a single trade. Kelly criterion
    # mathematically never recommends >100% bankroll on one bet;
    # capping at 1.0 here matches the theoretical max and protects
    # against any future axis-confusion bug.
    if f > Decimal("1"):
        f = Decimal("1")
    return (bankroll_usd * f).quantize(Decimal("0.01"))


# ---- Risk manager ----------------------------------------------------------


class RiskManager:
    """Single-process source-of-truth for caps, inventory, and the
    adverse-selection budget. Strategies, the signal aggregator, and the
    execution layer all defer to this object's allow()/size()/skew()
    methods.

    Tracks daily P&L per UTC date for the kill switch — replaces the
    Decimal(0) placeholder in kalshi-flb (notes/kalshi_flb_deep_audit.md
    row 11). Realized P&L accumulates from every record_fill() call;
    the kill switch fires when |daily_loss| exceeds
    settings.bankroll_usd * MAX_DAILY_LOSS_PCT (default 10%; per
    audit-24 P9: 5% tripped on every max-cap loss at FLB's 91% hit
    rate, ~30%/day prob — kill switch should catch SYSTEMATIC
    failure not normal variance. 10% trips on 2-loss day (~1x/month)).
    Override via KALSHI_DAILY_LOSS_PCT.

    (Audit-67-followup-3: the persistent-zero-fill-retry suppression that used
    to be described here was removed. Its increment hook was never wired — the
    streak was only ever reset, never incremented, so the suppression branch in
    evaluate() always returned False, i.e. it was dead/phantom. Wiring it would
    have risked throttling FLB's legitimate patient maker quoting [not filling
    is normal for a maker], and the runaway-placement case it nominally guarded
    is already bounded by FLB's 30s per-ticker emit floor + the cap-reject
    cooldown + the order-place retry backoff. Removed rather than wired.)
    """

    MAX_DAILY_LOSS_PCT = 0.10

    # Per CLAUDE.md P5 (revised session 6): combined notional cap when
    # *different* module_ids hold positions on the same outcome across
    # venues. Single-venue per-event cap is 5%; cross-venue genuine
    # multi-strategy exposure gets a modest uplift to 7% to reward
    # independence without fully revoking the capital-lockup lesson.
    CROSS_VENUE_PER_OUTCOME_CAP_PCT = 0.07

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self.settings = settings or get_settings()
        # Operating-mode net_yes book: live Kalshi + in-mode PM fills.
        # Consumed by LIVE modules' position_fn (flb_residual).
        self.positions = PositionBook()
        # Off-mode (paper-override) net_yes book (2026-06-08). A
        # paper-override module under a live runner (flb_underconfident,
        # weather_ensemble, sports_model) keeps its OWN self-awareness
        # here so its simulated fills never pollute the operating book.
        # Pre-split, net_yes(ticker) summed live + paper fills whenever a
        # live and a paper-override module shared a ticker — which is
        # ACTIVE: flb_residual (live) and flb_underconfident (paper) both
        # trade the KX...MENTION / KXTRUMP* universe, so FLB's live
        # concentration/direction guards saw a mode-mixed inventory.
        # In a fully-paper runner every module is in-mode, so this book
        # stays empty and behaviour is identical to the single-book past.
        self._positions_offmode = PositionBook()
        # Persisted across restarts: the rolling 50-fill window is the
        # signal feeding widen_spread(). Cold-restarting it means the
        # first 50 post-restart fills have no widening — a real cost
        # in live mode (Yang 2026 §3.2 baseline).
        # ``expected_mode`` lets the tracker refuse a stale snapshot
        # from a different mode (e.g., a backtest window seeding a
        # live runner) per session-13 R5.
        #
        # SCOPE LIMITATION (session-13 audit Issue 2): the mode tag
        # comes from KALSHI_MODE only. The tracker is currently
        # Kalshi-centric — its only consumer is widen_spread() which
        # only feeds the Kalshi LIP MM. When PM gains position-based
        # adverse-selection tracking (post-30-day promotion gate), add
        # a `venue` field to _AdverseRecord and filter
        # average_realised() per venue. Until then, mixed-venue
        # scenarios (paper-K + live-PM) are safe because PM fills
        # don't contribute adverse records — record_fill is invoked
        # once per fill regardless of venue, but PM-side fills aren't
        # filtered out today. Future work: tag adverse records with
        # venue and filter in average_realised(venue=...).
        self.adverse = AdverseSelectionTracker(
            persist_path=ADVERSE_TRACKER_PATH,
            expected_mode=str(self.settings.mode),
        )
        n_loaded = self.adverse.load()
        if n_loaded:
            logger.info(
                "adverse_tracker_restored",
                extra={"n_records": n_loaded, "path": str(ADVERSE_TRACKER_PATH)},
            )
        # Per-event $-exposure: positive USD currently long
        self._exposure_usd: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        # Per-category $-exposure
        self._category_exposure_usd: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        # Per-module $-exposure
        self._module_exposure_usd: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        # Daily P&L accumulator, keyed (venue, local_date) -> realized
        # P&L in dollars. Audit-56c: per-VENUE so the daily-loss kill
        # switch protects each venue's real money independently —
        # KALSHI_MODE and POLYMARKET_MODE are independent (P6), so a
        # paper-Kalshi day must not blend with a live-PM day. In the
        # single-live-venue config (Kalshi live, PM paper) this is
        # byte-identical to the old single accumulator.
        self._daily_pnl_usd: dict[tuple[str, str], Decimal] = defaultdict(
            lambda: Decimal("0")
        )
        # Sticky kill-switch latch PER VENUE: venue -> local trip date.
        # Keeps that venue's switch tripped for the rest of the day even
        # if its MTM drawdown recovers; auto-clears at the next date.
        self._kill_switch_tripped_date: dict[str, str] = {}
        # Cross-venue outcome positions per CLAUDE.md P5 (revised). Keyed
        # by (outcome_id, venue, module_id) -> filled notional in USD.
        # Tracks REALIZED positions (post-fill) — pre-fill maker quotes
        # don't count, which is what enables maker-pair pre-fill flow
        # (P5 case d). The runner's post-fill cleanup task is responsible
        # for cancelling the other-side maker on the first fill.
        self._outcome_position_usd: dict[tuple[str, str, str], Decimal] = defaultdict(
            lambda: Decimal("0")
        )
        # Per-ticker rolling mid history — fuels settle_adverse_realised()
        # which Yang 2026 §3.2 needs to compute (fill_price - mid_5min_later).
        # Audit (2026-05-08): without this, AdverseSelectionTracker.history
        # collected 50 records but realised was None on every one — so
        # average_realised() returned 0 and LIP MM never widened on
        # adverse fills. Mid history is keyed by ticker; each entry is
        # (timestamp, mid_dollars). Bounded per ticker to keep memory
        # constant; at 1 sample/sec/ticker × 100 tickers × 30min retention
        # = 180k samples ≈ 4MB.
        self._mid_history: dict[str, deque[tuple[datetime, Decimal]]] = defaultdict(
            lambda: deque(maxlen=2000)  # ~30min at 1Hz
        )
        # Mark-to-market position book — feeds the daily-loss kill switch
        # so an open short collapsing 80¢ doesn't sit invisible until
        # settlement. Keyed by (venue, ticker) -> (signed_qty, avg_cost).
        # Avg cost is recomputed on each fill so realised vs unrealised
        # P&L decompose cleanly.
        self._open_position: dict[tuple[str, str], tuple[int, Decimal]] = defaultdict(
            lambda: (0, Decimal("0"))
        )
        # Per-module mode overrides (logs/module_modes.json), loaded once
        # lazily. Used by _is_off_mode_fill to keep a paper-override
        # module's simulated fills out of the LIVE risk-control books
        # (2026-05-30 incident — see record_fill). Module modes only
        # change across runner restarts, so a per-instance cache is safe.
        self._module_mode_overrides: Optional[dict[str, str]] = None
        # Latest mid for MTM, keyed by (venue, ticker). Audit P1-4:
        # previously keyed by ticker only, so the same ticker on K and
        # PM would collide; the second update wins and one venue's MTM
        # was wrong. The runner passes venue= explicitly now.
        self._latest_mid: dict[tuple[str, str], Decimal] = {}
        # Per-(venue, ticker) market category cache so the exposure
        # rebuilder can attribute per-category exposure correctly. Filled
        # on every record_fill from the Market object passed in.
        self._market_categories: dict[tuple[str, str], str] = {}
        # Per-(venue, ticker) market.event_ticker cache. Populated by
        # the runner's book-update handler and on every record_fill so
        # `_refresh_exposure_rollups` can key per-event exposure by the
        # SAME string evaluate() does. Without this, the rollup fell
        # back to a `parts[:-1].join('-')` heuristic which produces the
        # wrong key for any Kalshi market with >2 dash-segments. On
        # MLB-HR and NHL-GOAL series the heuristic generated
        # "KXMLBHR-DATE-PLAYER" while evaluate() reads
        # "KXMLBHR-DATE" — so cap rollups never aggregated within the
        # event and per-event caps were silently bypassed (verified:
        # 108 NO contracts × $0.85 = $92 of risk on a $55 cap).
        self._market_event_tickers: dict[tuple[str, str], str] = {}
        # Exposure-cache TTL: the cap check refreshes from positions.py
        # at most every ``_EXPOSURE_REFRESH_TTL`` seconds OR after each
        # fill (cache-bust below). Session-19 fix: replaces the buggy
        # sign-by-buy/sell delta-update which let shorts subtract from
        # exposure and allowed per-event cap breaches.
        self._exposure_cache_ts: float = 0.0

        # Audit-10.1: HYDRATE per-event/category/module exposure from
        # OPEN positions in the DB. Pre-fix the runner started fresh
        # every restart — `_exposure_usd` defaulted to 0 — so a
        # cap-breaching market (e.g. 5 fills accumulating to 158% of
        # the per-event cap across 5 supervised restarts) was never
        # blocked because the cap was checking against a clean
        # in-memory state. Now we read open positions at startup and
        # populate the rollups, so caps survive restarts.
        try:
            self._hydrate_exposure_from_db()
        except Exception as exc:
            logger.warning(
                "exposure_hydration_failed",
                extra={"error": f"{type(exc).__name__}: {exc}"},
            )

    def _hydrate_exposure_from_db(self) -> None:
        """Load existing open-position exposure into the in-memory
        rollups so caps survive runner restarts.

        Reads list_positions(include_closed=False) — the canonical
        positions API — and credits |notional_usd| against:
          • _exposure_usd[event_ticker]  (per-event cap)
          • _category_exposure_usd[category]  (per-category cap)
          • _module_exposure_usd[module_id]  (per-module cap)
          • _open_position[(venue, ticker)]  (MTM book)

        Audit-56c: hydrate EACH venue at ITS OWN operating mode (Kalshi
        @ settings.mode, Polymarket @ settings.polymarket_mode) so a
        live-PM position isn't lost on restart when Kalshi is in paper
        (and vice versa). In the single-live-venue config (Kalshi live,
        PM paper) this loads exactly the same Kalshi-live set as before
        (PM-paper has no fills), so it's byte-identical there."""
        from src.core.positions import list_positions
        n_loaded = 0
        seen_positions = []
        for _venue in self._RISK_VENUES:
            try:
                for _p in list_positions(
                    include_closed=False, mode_filter=self._venue_mode(_venue),
                ):
                    if (_p.venue or "kalshi") == _venue:
                        seen_positions.append(_p)
            except Exception as exc:
                # Audit-59: do NOT swallow silently. A failed hydration
                # leaves this venue's exposure rollup blank, so the
                # per-event/category/module caps wouldn't bind on the next
                # live order — the operator MUST know. (Was a bare
                # `continue`.) Other venues still load.
                logger.warning(
                    "exposure_hydration_failed",
                    extra={"venue": _venue,
                           "error": f"{type(exc).__name__}: {exc}"},
                )
                continue
        # 2026-06-08: net opposing same-(venue,ticker) legs (e.g. a
        # manual_flatten offsetting a strategy short) before crediting the
        # caps + MTM book — otherwise the two legs are SUMMED, inflating
        # exposure and last-write-wins the MTM position.
        for p in _group_net_positions(seen_positions):
            # Audit-22b P0: cap rollup MUST use capital-at-risk (cash
            # spent for buy / collateral committed for sell), NOT the
            # YES-equivalent notional from p.notional_usd. Pre-fix the
            # MIAKSTOWERS28 trade slipped 4 fills past a $50 cap because
            # BUY NO @ $0.86 contributes abs(notional_usd) =
            # qty × yes_eq_price = qty × 0.14 ≈ $7 to the rollup, while
            # _max_contracts_under_caps correctly sized against
            # qty × 0.86 ≈ $43 cash. The two views disagreed by
            # (1-p)/p ≈ 6× on high-favorite NO buys; the cap thought
            # 13% used when actual was 86% used.
            notional_abs = _capital_at_risk_from_position(p)
            # Per-event: derive event_ticker from market_ticker as
            # everything before the last hyphen-segment (Kalshi
            # convention: EVENT-DATE-STRIKE).
            parts = p.market_ticker.split("-")
            event = "-".join(parts[:-1]) if len(parts) > 1 else p.market_ticker
            # audit-68b: venue-key (see _refresh_exposure_rollups).
            pv = getattr(p, "venue", "kalshi") or "kalshi"
            self._exposure_usd[(pv, event)] += notional_abs
            self._module_exposure_usd[(pv, p.module_id)] += notional_abs
            # Category lookup is best-effort — positions don't carry
            # it directly. Default 'uncategorized' (American spelling
            # — must match the key used in evaluate() at line 1000 and
            # _refresh_exposure_rollups() at line 849). Pre-fix this
            # used 'uncategorised' (British) which never collided with
            # the American key the cap check used, so the hydrated
            # exposure was permanently invisible to the per-category
            # cap until the next refresh cycle.
            self._category_exposure_usd[(pv, "uncategorized")] += notional_abs
            # MTM book — sign by net YES qty, with avg cost.
            if p.avg_fill_price is not None and p.net_yes != 0:
                self._open_position[(p.venue, p.market_ticker)] = (
                    p.net_yes, p.avg_fill_price,
                )
            n_loaded += 1
        if n_loaded:
            logger.info(
                "exposure_hydrated_from_db",
                extra={
                    "n_positions": n_loaded,
                    "n_events": len(self._exposure_usd),
                    "total_exposure_usd": str(sum(self._exposure_usd.values())),
                },
            )

    def rehydrate_from_db(self) -> None:
        """Rebuild the in-memory MTM/exposure books from the DB fills.

        Called by the reconcile loop after REST backfill ingests
        WS-missed fills. Backfill writes rows directly to the `fills`
        table and does NOT route through record_fill, so without this the
        ``_open_position`` MTM book — and therefore the MTM leg of the
        kill switch (``unrealised_pnl()``) and the per-position stop-loss
        (``positions_breaching_stop_loss()``) — stayed blind to a
        backfilled (often losing) position until the next process restart
        (2026-05-30 audit, HIGH). Since REST backfill is the PRIMARY live
        fill path, this closed the very WS-gap class the kill switch
        exists to cover.

        ``_hydrate_exposure_from_db`` accumulates with ``+=``, so we clear
        the rollups + MTM book first, then rebuild. The realised-PnL leg
        (``_daily_pnl_usd``) is left untouched: it is persisted on every
        record_fill and the MTM-leg rebuild is what closes the
        backfilled-position blind spot.
        """
        self._open_position.clear()
        self._exposure_usd.clear()
        self._category_exposure_usd.clear()
        self._module_exposure_usd.clear()
        self._hydrate_exposure_from_db()
        self._exposure_cache_ts = 0.0
        self._bankroll_cache = None  # type: ignore[assignment]
        self._equity_cache = None  # type: ignore[assignment]
        self._cap_base_cache = None  # type: ignore[assignment]
        logger.info(
            "risk_rehydrated_from_db",
            extra={"n_open_positions": len(self._open_position)},
        )

    # ---- caps ---------------------------------------------------------

    # Bankroll the caps + Kelly sizing compound off. Per Kelly
    # criterion, sizing is a fraction of CURRENT wealth, not initial
    # wealth. Cached 60s so each cap check doesn't re-query the DB —
    # caps fire on every signal and DB latency would dominate
    # evaluate() on a busy book.
    _BANKROLL_CACHE_TTL_SECONDS = 60.0

    def dynamic_bankroll(self) -> Decimal:
        """Active bankroll for caps + Kelly. Compounds with realised P&L.

        Both modes compound the same way:
          effective_cap = configured_bankroll + cum_realised_pnl
          bankroll = min(venue_balance, effective_cap)  [live only]
          bankroll = effective_cap                       [paper]

        Wins (after SETTLEMENT) grow caps; losses shrink caps. Unrealised
        MTM does NOT compound — too volatile to size against.

        The `min(venue, ...)` clamp in live is a safety against venue
        cash dropping unexpectedly. The configured value (audit-23.13)
        is the operator's STARTING capital. Wins compound on top of it.

        Audit-23.13 evolution:
        - Pre-fix-1: bankroll = venue_balance directly (ignored config).
        - Pre-fix-2: bankroll = min(venue, configured). One-direction
          dynamic only (wins didn't compound; the $100 was a hard
          ceiling even after gains). User-flagged: "my bankroll still
          at $100 after winning trades — not dynamic."
        - Post-fix: bankroll = min(venue, configured + cum_realised).
          Wins compound, losses shrink, venue cash is the safety cap.
        """
        import time as _time
        now = _time.time()
        cached = getattr(self, "_bankroll_cache", None)
        if cached is not None and (now - cached[0] < self._BANKROLL_CACHE_TTL_SECONDS):
            return cached[1]
        from src.core import db
        mode = (self.settings.mode or "").lower()
        try:
            cum_realised = self._cumulative_realised_pnl()
        except Exception:
            cum_realised = Decimal("0")
        if mode in ("live", "demo"):
            # Audit-24: when KALSHI_BANKROLL_USD_LIVE is UNSET (None),
            # the operator wants to size against the full venue cash.
            # No self-imposed cap; bankroll = venue balance compounded
            # by realised. When SET, the legacy behavior holds: a
            # self-imposed ceiling clamps any sudden venue-cash jump.
            #
            # Audit-24 P6: ``venue="kalshi"`` so PM fiat balance ($70
            # of unused PM cash, say) does NOT inflate the Kalshi-only
            # sizing bankroll. RiskManager is shared by both venues
            # but the per-event/per-module caps in this codebase are
            # Kalshi-scoped today (Modules 7-9 cross-venue are wired
            # but enabled=False). When cross-venue strategies activate
            # they'll need a per-venue dynamic_bankroll variant; for
            # now Kalshi-only is the right scope.
            live_bal = db.latest_live_balance_usd(venue="kalshi")
            configured_raw = self.settings.bankroll_usd_live
            if configured_raw is None:
                # No cap — use Kalshi venue cash + realised P&L compounding.
                # Realised P&L is already reflected IN venue cash
                # (cash settled to the account), so we don't add it
                # again. Just use the venue balance.
                #
                # Audit-72 (cap-breach ROOT CAUSE): the old else-branch
                # here substituted settings.bankroll_usd ($1000 default)
                # whenever the venue balance read None OR ZERO — a
                # fail-OPEN fallback that DOUBLED the cap basis on a ~$300
                # account every time a balance fetch failed (the heartbeat
                # used to record failures as $0). risk_capital_base,
                # dynamic_equity, every per-event/module/category cap, the
                # FLB per-ticker contract cap, and Kelly sizing ALL key off
                # this number, so one phantom $1000 inflated every risk
                # layer simultaneously (46-53-ct orders passed a ~27-ct
                # cap). Live money must fail CLOSED:
                #   * balance known & > 0  → use it (and remember it);
                #   * balance known & == 0 → $0 (the $1 floor below blocks
                #     new risk — correct for an empty/fully-deployed
                #     account);
                #   * balance UNKNOWN      → last good value this process
                #     saw, else $1 (no new risk until the feed recovers —
                #     the heartbeat loop alerts CRITICAL after 5 straight
                #     failures). NEVER an env-configured constant.
                if live_bal is not None and live_bal > Decimal("0"):
                    v = live_bal.quantize(Decimal("0.01"))
                    self._last_good_live_balance_usd = v
                elif live_bal is not None:
                    # Venue-confirmed $0 — fail closed via the $1 floor.
                    v = live_bal.quantize(Decimal("0.01"))
                else:
                    last_good = getattr(
                        self, "_last_good_live_balance_usd", None
                    )
                    if last_good is not None:
                        v = last_good
                        logger.warning(
                            "dynamic_bankroll_using_last_good_balance",
                            extra={"last_good_usd": str(last_good)},
                        )
                    else:
                        v = Decimal("1")
                        logger.error(
                            "dynamic_bankroll_balance_unknown_fail_closed",
                            extra={
                                "detail": (
                                    "no venue balance available and no "
                                    "last-good value — bankroll floored "
                                    "to $1 (new risk blocked)"
                                ),
                            },
                        )
            else:
                # Legacy capped path
                configured = configured_raw.quantize(Decimal("0.01"))
                effective_cap = (
                    configured + cum_realised
                ).quantize(Decimal("0.01"))
                if live_bal is not None and live_bal > Decimal("0"):
                    v = min(
                        live_bal.quantize(Decimal("0.01")),
                        effective_cap,
                    )
                else:
                    v = effective_cap
        else:
            v = (self.settings.bankroll_for("paper") + cum_realised).quantize(
                Decimal("0.01")
            )
        if v < Decimal("1"):
            v = Decimal("1")
        self._bankroll_cache = (now, v)
        return v

    def _cumulative_realised_pnl(
        self, *, venue: Optional[str] = None,
    ) -> Decimal:
        """Sum of realised P&L across all settled fills in the active
        mode. Settlement-aware; matches db_rollup._realised_pnl.

        Audit P1-5: an optional ``venue`` filter avoids cross-venue
        bleed in mixed-mode runs (Kalshi-paper + PM-live). Without it,
        a paper Kalshi fill and a paper PM fill both have mode='paper'
        and would sum together — fine when both venues share the same
        bankroll envelope, but if a future refactor splits per-venue
        bankrolls this filter is the hook.
        """
        from src.core import db
        total = Decimal("0")
        sql = (
            "SELECT f.fill_price, f.qty, f.fee, f.action, f.side, f.venue, "
            "       r.settlement_value_cents "
            "  FROM fills f "
            "  JOIN market_resolutions r "
            "         ON r.market_ticker = f.market_ticker "
            " WHERE f.mode = ? "
            "   AND r.settlement_value_cents IS NOT NULL "
        )
        params: list = [str(self.settings.mode)]
        if venue is not None:
            sql += "   AND (f.venue = ? OR f.venue IS NULL) "
            params.append(venue)
        # Audit-56c: use the canonical realised-P&L (single source of
        # truth) so this — which feeds dynamic_bankroll/equity → Kelly
        # sizing + caps — can't drift from the dashboard/auto-disable.
        from src.core.pnl import realised_pnl_per_fill
        with db.cursor() as c:
            c.execute(sql, params)
            for row in c.fetchall():
                try:
                    total += realised_pnl_per_fill(
                        action=row["action"], side=row["side"],
                        qty=int(row["qty"]),
                        fill_price=Decimal(str(row["fill_price"])),
                        fee=Decimal(str(row["fee"])),
                        settlement_value_cents=int(row["settlement_value_cents"]),
                    )
                except (TypeError, ValueError, ArithmeticError):
                    continue
        return total.quantize(Decimal("0.01"))

    def dynamic_equity(self) -> Decimal:
        """Audit-24 P7: equity = cash + open-positions MTM.

        The right base for Kelly sizing + per-event/per-module caps.
        Pre-audit-24 P7, caps were a % of cash, which:
          - SHRINK as capital deploys (cash drops as collateral locks)
          - Prevent natural compounding (caps tied to deployable cash,
            not total wealth)

        Equity = cash + sum(open_position_MTM where MTM = collateral +
        unrealised P&L) is invariant to deployment timing — caps stay
        stable as positions open and close.

        Daily-loss kill switch stays on `dynamic_bankroll` (cash) for
        a conservative safety net — a sudden MTM drop shouldn't make
        the kill threshold un-trippable.

        Cached on the same TTL as dynamic_bankroll to keep cap-check
        latency in line.
        """
        import time as _time
        now = _time.time()
        cached = getattr(self, "_equity_cache", None)
        if cached is not None and (now - cached[0] < self._BANKROLL_CACHE_TTL_SECONDS):
            return cached[1]
        cash = self.dynamic_bankroll()
        collateral_sum, unrealised_sum = self._open_positions_collateral_unrealised()
        v = (cash + collateral_sum + unrealised_sum).quantize(Decimal("0.01"))
        if v < Decimal("1"):
            v = Decimal("1")
        self._equity_cache = (now, v)
        return v

    def _open_positions_collateral_unrealised(self) -> tuple[Decimal, Decimal]:
        """Cost-basis collateral and unrealised P&L of open positions, summed.

        Factored out of dynamic_equity (2026-06-10) so the RISK-CAP base
        (``risk_capital_base``) can use cost-collateral WITHOUT the
        unrealised term while ``dynamic_equity`` (Kelly mark-to-market
        wealth) keeps both. Byte-identical to the prior inline loop.
        """
        from src.core.positions import list_positions, consolidated_view
        collateral_sum = Decimal("0")
        unrealised_sum = Decimal("0")
        try:
            mode = (self.settings.mode or "").lower()
            opens = consolidated_view(list_positions(
                include_closed=False, mode_filter=mode,
            ))
            for p in opens:
                try:
                    qty = abs(int(p.net_yes or 0))
                    px = p.avg_fill_price or Decimal("0")
                    if int(p.net_yes or 0) >= 0:
                        collateral = Decimal(qty) * px
                    else:
                        collateral = Decimal(qty) * (Decimal("1") - px)
                    collateral_sum += collateral
                    unrealised_sum += (p.unrealised_pnl_usd or Decimal("0"))
                except (TypeError, ValueError, ArithmeticError):
                    continue
        except Exception:
            return (Decimal("0"), Decimal("0"))
        return (collateral_sum, unrealised_sum)

    def risk_capital_base(self) -> Decimal:
        """RISK-CAP bankroll base = cash + cost-basis collateral, EXCLUDING
        unrealised P&L (2026-06-10 cap-breach fix).

        The mathematically correct base for per-event/module/category
        CONCENTRATION CAPS on an ILLIQUID, hold-to-settlement, negatively-
        skewed binary book (FLB), distinct from ``dynamic_equity`` (which
        adds unrealised for Kelly mark-to-market wealth):

          * Unrealised P&L is NOT redeployable wealth — positions are held
            to resolution, so a paper mark you can't liquidate must not size
            new (correlated) bets. Using it over-bets into the left tail.
          * A per-EVENT cap must be INDEPENDENT of that event's own position
            value: letting a favorite's unrealised gain inflate equity →
            inflate that event's cap → admit MORE of the same event directly
            subverts the cap's purpose (the procyclical loop behind the
            recurring live cap breaches). Verified: 13 ≥1.5× breaches /3 days.

        Deploy-invariant (= initial bankroll + realised P&L), so it keeps the
        audit-24 P7 benefit (caps don't shrink as cash locks into collateral)
        WITHOUT the unrealised inflation. Mirrors the daily-loss kill switch,
        which is deliberately kept on cash (never equity) for the same reason.
        The reconcile cap-breach sweep uses the SAME base so the two
        enforcers agree (was: gate on equity, sweep on cash → false-flag
        churn). Cached on the equity TTL.
        """
        import time as _time
        now = _time.time()
        cached = getattr(self, "_cap_base_cache", None)
        if cached is not None and (now - cached[0] < self._BANKROLL_CACHE_TTL_SECONDS):
            return cached[1]
        cash = self.dynamic_bankroll()
        collateral_sum, _unrealised = self._open_positions_collateral_unrealised()
        v = (cash + collateral_sum).quantize(Decimal("0.01"))
        if v < Decimal("1"):
            v = Decimal("1")
        self._cap_base_cache = (now, v)
        return v

    def per_event_cap(self) -> Decimal:
        # 2026-06-10: cap base = risk_capital_base (cash + cost-collateral,
        # NO unrealised) — see risk_capital_base() for why a concentration
        # cap must not be inflated by hold-to-settlement paper gains.
        # (Was dynamic_equity since audit-24 P7; the deploy-invariance that
        # motivated P7 is preserved, only the procyclical unrealised term
        # is dropped.)
        return (self.risk_capital_base() * Decimal(str(self.settings.per_event_cap_pct))).quantize(
            Decimal("0.01")
        )

    def per_category_cap(self) -> Decimal:
        return (self.risk_capital_base() * Decimal(str(self.settings.per_category_cap_pct))).quantize(
            Decimal("0.01")
        )

    def per_module_cap(self) -> Decimal:
        return (self.risk_capital_base() * Decimal(str(self.settings.per_module_cap_pct))).quantize(
            Decimal("0.01")
        )

    # audit-68b: per-venue cap basis. Kalshi DELEGATES to the unchanged
    # equity-based methods above (byte-identical live behaviour). A non-Kalshi
    # venue (Polymarket) sizes off its OWN dynamic bankroll — for PM-paper that
    # is the paper notional ($1000) + PM-only realised, so live-Kalshi FLB
    # exposure no longer caps paper-PM FLB (and vice-versa). Paired with the
    # venue-keyed exposure buckets, this completes the per-venue risk envelope
    # (audit-56c) — no longer "latent" now that FLB paper-quotes PM daily.
    def per_event_cap_for(self, venue: str) -> Decimal:
        if venue == "kalshi":
            return self.per_event_cap()
        return (self._dynamic_bankroll_for(venue)
                * Decimal(str(self.settings.per_event_cap_pct))).quantize(Decimal("0.01"))

    def per_category_cap_for(self, venue: str) -> Decimal:
        if venue == "kalshi":
            return self.per_category_cap()
        return (self._dynamic_bankroll_for(venue)
                * Decimal(str(self.settings.per_category_cap_pct))).quantize(Decimal("0.01"))

    def per_module_cap_for(self, venue: str) -> Decimal:
        if venue == "kalshi":
            return self.per_module_cap()
        return (self._dynamic_bankroll_for(venue)
                * Decimal(str(self.settings.per_module_cap_pct))).quantize(Decimal("0.01"))

    def daily_loss_cap(self) -> Decimal:
        """Daily loss cap = 10% of bankroll (audit-24 P9; was 5%).
        At FLB's 91% hit rate and a 5% per-event cap, the 5% daily
        cap tripped on every max-cap loss (~30%/day prob) — the
        kill switch should catch SYSTEMATIC failure not normal
        variance. 10% trips on 2-loss day (~1x/month).
        Audit-10.4: compounds with realised gains.
        Audit-23.13: env-overridable via KALSHI_DAILY_LOSS_PCT.
        Audit-24 P7: still on CASH (dynamic_bankroll), not equity —
        the kill switch should remain reachable on a sudden MTM
        drop; using equity could push the threshold above realisable
        cash and make the kill un-trippable.
        """
        pct = float(os.environ.get(
            "KALSHI_DAILY_LOSS_PCT", str(self.MAX_DAILY_LOSS_PCT),
        ))
        return (self.dynamic_bankroll() * Decimal(str(pct))).quantize(
            Decimal("0.01")
        )

    # ---- Audit-59 (A9): per-venue kill-switch cap basis --------------
    # audit-56c made the daily-loss kill switch PER-VENUE (latch + daily
    # PnL accumulator + position legs), but the CAP it compared against
    # still derived from Kalshi balance only — so a future PM-live
    # drawdown would have tripped against a Kalshi-sized cap. These
    # helpers thread venue into the cap basis. `venue=='kalshi'` delegates
    # to the UNCHANGED public dynamic_bankroll()/daily_loss_cap() so the
    # only live venue today is byte-identical (every FLB-sizing caller of
    # the public methods is untouched). The PM branch is latent until
    # PM-live promotion — HUMAN: review the PM bankroll semantics below
    # before flipping POLYMARKET_MODE=live (PM has no self-imposed
    # bankroll cap config, so it sizes off venue cash uncapped).
    def _dynamic_bankroll_for(self, venue: str) -> Decimal:
        if venue == "kalshi":
            return self.dynamic_bankroll()
        from src.core import db
        mode = (self._venue_mode(venue) or "").lower()
        try:
            cum_realised = self._cumulative_realised_pnl(venue=venue)
        except Exception:
            cum_realised = Decimal("0")
        if mode in ("live", "demo"):
            live_bal = db.latest_live_balance_usd(venue=venue)
            if live_bal is not None and live_bal > Decimal("0"):
                v = live_bal.quantize(Decimal("0.01"))
                _lg = getattr(self, "_last_good_venue_balance_usd", None)
                if _lg is None:
                    _lg = {}
                    self._last_good_venue_balance_usd = _lg
                _lg[venue] = v
            elif live_bal is not None:
                # Venue-confirmed $0 — fail closed via the $1 floor below.
                v = live_bal.quantize(Decimal("0.01"))
            else:
                # Audit-72: balance UNKNOWN → fail CLOSED (same class as
                # the Kalshi dynamic_bankroll fix — the old $1000 default
                # substitute was a fail-OPEN cap inflation). Last good
                # value for THIS venue, else $1 (no new risk).
                _lg = getattr(self, "_last_good_venue_balance_usd", None) or {}
                last_good = _lg.get(venue)
                if last_good is not None:
                    v = last_good
                else:
                    v = Decimal("1")
                    logger.error(
                        "venue_bankroll_balance_unknown_fail_closed",
                        extra={"venue": venue},
                    )
        else:
            v = (self.settings.bankroll_for("paper") + cum_realised).quantize(
                Decimal("0.01")
            )
        if v < Decimal("1"):
            v = Decimal("1")
        return v

    def _daily_loss_cap_for(self, venue: str) -> Decimal:
        if venue == "kalshi":
            return self.daily_loss_cap()
        pct = float(os.environ.get(
            "KALSHI_DAILY_LOSS_PCT", str(self.MAX_DAILY_LOSS_PCT),
        ))
        return (self._dynamic_bankroll_for(venue) * Decimal(str(pct))).quantize(
            Decimal("0.01")
        )

    # Audit-21 P5 / live-deployment H6: per-position stop-loss bound.
    # Without this, a single position can ride from $0.40 → $0.05
    # without auto-flatten — the LIP MM near-expiry path triggers on
    # TIME, not P&L. 3% of bankroll is the bound: a position deeply
    # underwater past this gets a CRITICAL alert; the operator
    # decides whether to manually flatten (no auto-flatten today;
    # auto would race with strategy logic).
    PER_POSITION_STOP_LOSS_PCT = 0.03

    def positions_breaching_stop_loss(self) -> list[tuple[str, str, Decimal]]:
        """Return [(venue, ticker, unrealised_loss_usd)] for positions
        whose unrealised loss exceeds PER_POSITION_STOP_LOSS_PCT of
        bankroll. The runner checks this hourly and emits a CRITICAL
        alert for each — operator decides whether to act.
        """
        bound = (
            self.dynamic_bankroll()
            * Decimal(str(self.PER_POSITION_STOP_LOSS_PCT))
        )
        breaching: list[tuple[str, str, Decimal]] = []
        for (venue, ticker), (qty, avg_cost) in self._open_position.items():
            if qty == 0:
                continue
            mid = self._latest_mid.get((venue, ticker))
            if mid is None:
                mid = self._latest_mid.get(("kalshi", ticker))
                if mid is None:
                    continue
            unreal = (mid - avg_cost) * Decimal(qty)
            if unreal <= -bound:
                breaching.append((venue, ticker, unreal))
        return breaching

    def cross_venue_per_outcome_cap(self) -> Decimal:
        """Per CLAUDE.md P5 (revised): combined cross-venue notional
        cap on the same outcome from different modules. 7% of bankroll
        — an uplift over the 5% single-venue per-event cap that rewards
        genuine multi-strategy independence.

        Audit P0-13: this used static settings.bankroll_usd while every
        other cap (per_event, per_module, per_category, daily_loss) uses
        dynamic_bankroll(). Result: cross-venue cap diverged from reality
        after a few weeks of live as realised P&L compounded into the
        other caps but not this one. Fixed.
        """
        return (
            self.dynamic_bankroll()
            * Decimal(str(self.CROSS_VENUE_PER_OUTCOME_CAP_PCT))
        ).quantize(Decimal("0.01"))

    def cross_venue_outcome_lock_check(
        self, *, order: Order, market: Market, module_id: str
    ) -> list[str]:
        """Per CLAUDE.md P5 (revised, session 6) — cross-venue safety guard.

        Returns a list of rejection reasons (empty if the order is
        allowed). Rules:

        a) Same-outcome lock when same module: if `module_id` already
           has a position on `outcome_id` at the OTHER venue, the new
           order on the same outcome at this venue is blocked. Captures
           the kalshi-arb failure mode (capital locked on both sides
           of the same thesis with the same module).

        b) Multi-strategy uplift: if positions from DIFFERENT module_ids
           exist on the same outcome across venues, sum notionals + this
           order; block if total > cross_venue_per_outcome_cap (7%).

        c) Lead-lag and read-only flows: this method only fires on a
           proposed Order, so a strategy that READS one venue and never
           constructs a cross-venue Order is automatically safe.

        d) Maker-pair pre-fill: positions are tracked POST-fill only,
           so two maker-only quotes on the same outcome (one per venue)
           pass the lock until one fills. The runner's fill handler is
           responsible for cancelling the other-side maker on the first
           fill (Stage 3 work for live mode).

        If `market.outcome_id` is None (most markets are venue-unique),
        this method returns immediately with no rejection.
        """
        reasons: list[str] = []
        outcome_id = getattr(market, "outcome_id", None)
        if outcome_id is None:
            return reasons

        order_venue = getattr(order, "venue", "kalshi")
        # Audit P2-9 / cross-venue cap consistency: use collateral-aware
        # capital-at-risk to match _outstanding_order_notional and
        # evaluate(). Pre-fix used raw limit_price × qty (cash flow);
        # under-counted shorts in the cross-venue prospective_total.
        if order.action == "sell":
            notional = (Decimal("1") - order.limit_price) * Decimal(order.quantity)
        else:
            notional = order.limit_price * Decimal(order.quantity)

        # Inventory by venue/module on this outcome
        same_module_other_venue: list[tuple[str, Decimal]] = []
        other_modules_same_outcome: list[tuple[str, str, Decimal]] = []
        for (oid, venue, mid), held in self._outcome_position_usd.items():
            if oid != outcome_id:
                continue
            if held <= Decimal("0"):
                continue
            if mid == module_id and venue != order_venue:
                same_module_other_venue.append((venue, held))
            elif mid != module_id:
                other_modules_same_outcome.append((venue, mid, held))

        # Rule (a): same module, same outcome, other venue → blocked.
        if same_module_other_venue:
            others = ", ".join(
                f"{v}=${h:.2f}" for v, h in same_module_other_venue
            )
            reasons.append(
                f"cross_venue_outcome_lock_same_module: module={module_id} "
                f"already holds outcome={outcome_id} on other venue(s) [{others}]; "
                f"opening {order_venue} would burn capital on both sides "
                f"of the same thesis (CLAUDE.md P5 case a)."
            )
            return reasons  # short-circuit; rule (a) is dispositive

        # Rule (b): multi-strategy uplift cap. Sum existing same-outcome
        # notional from other modules + this order's notional + this
        # module's existing position on this venue (if any).
        same_module_same_venue_held = self._outcome_position_usd[
            (outcome_id, order_venue, module_id)
        ]
        existing_others_total = sum(
            (h for _, _, h in other_modules_same_outcome), Decimal("0")
        )
        prospective_total = (
            existing_others_total + same_module_same_venue_held + notional
        )
        cap = self.cross_venue_per_outcome_cap()
        if prospective_total > cap:
            details = ", ".join(
                f"{m}@{v}=${h:.2f}" for v, m, h in other_modules_same_outcome
            ) or "(none other)"
            reasons.append(
                f"cross_venue_outcome_cap_exceeded: outcome={outcome_id} "
                f"prospective_total=${prospective_total:.2f} > cap=${cap:.2f} "
                f"(other-module exposure: {details}; "
                f"this-module-this-venue: ${same_module_same_venue_held:.2f}; "
                f"new order: ${notional:.2f}) — CLAUDE.md P5 case b."
            )

        return reasons

    @staticmethod
    def _local_today_iso() -> str:
        """Return today's ISO date in America/Los_Angeles (operator
        local time). Audit P0-21: pre-fix the daily-loss kill switch
        bucketed by UTC date — at 5pm PT the UTC date rolls over and
        the day's accumulated loss reset to 0, allowing another full
        5%-of-bankroll budget. Aligning on PT means the kill switch
        respects the operator's day boundary.

        zoneinfo is stdlib in Python 3.9+; falls back to UTC if the
        IANA tz database isn't available (Windows occasionally lacks
        it; we ship tzdata as a dep for safety)."""
        from datetime import datetime as _dt
        try:
            from zoneinfo import ZoneInfo
            return _dt.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        except Exception:
            from datetime import timezone as _tz
            return _dt.now(_tz.utc).date().isoformat()

    # Venues whose real-money exposure the risk envelope tracks
    # independently (audit-56c). Kalshi and Polymarket.US have
    # independent operating modes (P6), so the daily-loss kill switch +
    # daily-PnL accumulator are keyed per-venue.
    _RISK_VENUES: tuple[str, ...] = ("kalshi", "polymarket")

    def _venue_mode(self, venue: str) -> str:
        """Operating mode for a venue (P6: independent per venue)."""
        if venue == "polymarket":
            return str(getattr(self.settings, "polymarket_mode", "paper"))
        return str(self.settings.mode)

    def daily_pnl_today(self, venue: Optional[str] = None) -> Decimal:
        # Lazy-hydrate from DB on first call after restart so a mid-day
        # crash + restart doesn't reset the accumulator. Audit P1-11:
        # pre-fix _daily_pnl_usd was in-memory only; a supervisor
        # restart at 12:01 PT after a -4.9% morning would reset to 0
        # and another -5% could slip through before trip.
        #
        # Audit-56c: per-venue. ``venue=None`` aggregates across venues
        # (back-compat for callers that don't split by venue).
        today = self._local_today_iso()
        if not getattr(self, "_daily_pnl_hydrated", False):
            self._hydrate_daily_pnl_today()
            self._daily_pnl_hydrated = True
        if venue is not None:
            return self._daily_pnl_usd[(venue, today)]
        return sum(
            (val for (vn, d), val in self._daily_pnl_usd.items() if d == today),
            Decimal("0"),
        )

    def _hydrate_daily_pnl_today(self) -> None:
        """Restore today's per-venue _daily_pnl_usd accumulators from the
        ``daily_pnl_kill_switch`` table. Idempotent. Only hydrates a
        venue's row when its persisted mode matches that venue's current
        operating mode (a stale-mode accumulator is meaningless).
        """
        from src.core import db
        today = self._local_today_iso()
        try:
            with db.cursor() as c:
                c.execute(
                    "SELECT venue, mode, total_usd FROM daily_pnl_kill_switch "
                    " WHERE date = ?",
                    (today,),
                )
                rows = c.fetchall()
        except Exception:
            return
        for row in rows:
            try:
                venue = (row["venue"] or "kalshi")
                if str(row["mode"]) != self._venue_mode(venue):
                    continue
                if row["total_usd"] is not None:
                    self._daily_pnl_usd[(venue, today)] = Decimal(str(row["total_usd"]))
            except (ArithmeticError, ValueError, KeyError):
                continue

    def _persist_daily_pnl_today(
        self, venue: str = "kalshi", day: Optional[str] = None,
    ) -> None:
        """Write a venue's accumulator for ``day`` (PT-local, defaults to
        today) to DB. Called from record_fill after every update so a
        restart can reload. Audit-56c: ``day`` is threaded from the FILL's
        PT date so a fill processed just after the PT-midnight rollover (or
        a backfilled older fill) persists the bucket it actually mutated,
        not the current-wall-clock bucket."""
        from src.core import db
        today = day or self._local_today_iso()
        total = self._daily_pnl_usd.get((venue, today), Decimal("0"))
        try:
            with db.cursor() as c:
                c.execute(
                    "INSERT INTO daily_pnl_kill_switch (date, venue, mode, total_usd, updated_ts) "
                    " VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(date, venue, mode) DO UPDATE SET "
                    "  total_usd=excluded.total_usd, updated_ts=excluded.updated_ts",
                    (today, venue, self._venue_mode(venue), str(total),
                     datetime.now(timezone.utc).isoformat()),
                )
        except Exception:
            pass  # best-effort; the in-memory copy is the operating one

    def unrealised_pnl(self, venue: Optional[str] = None) -> Decimal:
        """Mark every open position to its latest mid. Critical because
        record_fill()'s realised P&L only books fees and immediate
        slippage — an open short collapsing 80¢ would otherwise sit
        invisible until settlement, hours past when the daily-loss kill
        switch should have fired. Audit (2026-05-08): we held 15 long at
        $0.78 cost on a market trading $0.05 mid, $11 unrealised loss
        completely missed by the kill switch.

        Audit-56c: ``venue`` filter sums only that venue's open positions
        (the per-venue kill switch). ``None`` sums all (back-compat)."""
        total = Decimal("0")
        for (v, ticker), (qty, avg_cost) in self._open_position.items():
            if qty == 0:
                continue
            if venue is not None and v != venue:
                continue
            # Look up latest mid by (venue, ticker) — same key shape as
            # _open_position. Audit P1-4: pre-fix keyed by ticker only
            # so a PM market with same ticker as Kalshi would mask one
            # venue's mid.
            mid = self._latest_mid.get((v, ticker))
            if mid is None:
                # Backward-compat fallback: try plain ticker (legacy
                # caller paths that haven't been updated yet).
                mid = self._latest_mid.get(("kalshi", ticker))
                if mid is None:
                    continue
            # Long YES: gain = (mid - cost) * qty;  short YES: gain = (cost - mid) * |qty|
            total += (mid - avg_cost) * Decimal(qty)
        return total.quantize(Decimal("0.01"))

    def kill_switch_active(self, venue: Optional[str] = None) -> bool:
        """Returns True if either the open-MTM book or today's per-fill
        proxy is below -daily_loss_cap (independently — NOT summed).

        Pre-2026-05-09 evening: the formula was
            total = daily_pnl_today + unrealised_pnl
        which DOUBLE-COUNTED slippage. A BUY YES @ $0.40 with mid_at_fill
        $0.39 registered:
          • daily_pnl_today += (0.39 − 0.40) × +1 = −$0.01  (slippage)
          • _open_position recorded cost=$0.40
          • unrealised_pnl computed (0.39 − 0.40) × +1 = −$0.01 (mid-vs-cost)
        Total impact: −$0.02 for what is actually a 1¢ slippage. With
        100s of fills/day and a 5%-of-bankroll cap, the kill switch
        could trip on accumulated double-counted slippage even when
        the bot was profitable. Combined with the Phase 1.6 paper-fill
        regression (NO-side fills computing phantom (1−2p)·qty losses
        because mid_at_fill fell back to fill_price on no-axis), the
        result was a kill-switch trip on a +$25 unrealised position.

        Fix: evaluate each metric INDEPENDENTLY:
          1. unrealised_pnl alone — captures both open-position MTM
             AND slippage on today's fills (via cost basis vs mid).
             No double-count.
          2. daily_pnl_today alone — kept as a fast pickoff detector.
             Original intent: catch real-time fills WAY above mid.

        Either trip independently fires the kill. Both share the same
        cap so the operator's "5% of bankroll" budget is preserved
        without being double-charged.

        Audit M1: comparison is ``<= -cap`` (no negation) to avoid
        floating-point comparison fragility near zero.

        Sticky-per-day (2026-05-30): once the switch trips on a given
        local trading date it STAYS tripped until the date rolls over —
        a kill switch that un-trips when an MTM drawdown bounces back is
        not a kill switch. Pre-fix, the unrealised leg recovered minutes
        after a trip and ``evaluate()`` silently resumed placing orders.
        The latch auto-clears at the next local-date boundary (when the
        daily-loss budget refreshes), so normal trading resumes the next
        day with no operator action. ``self._kill_switch_tripped_date``
        holds the latched date (now per-venue, see below).

        Audit-56c: per-VENUE. ``kill_switch_active(venue)`` checks that
        venue's own unrealised + daily-PnL legs and latches per-venue, so
        a paper-Kalshi drawdown can't halt live-PM trading or vice versa
        (P6 independence). ``venue=None`` returns True if ANY venue's
        switch is active — the "are we halted at all?" question used by
        the runner's global cancel-all/alert handler. ``evaluate()`` passes
        the ORDER's venue so each order is gated by its own venue only. In
        the single-live-venue config this is identical to the old global
        switch.
        """
        if venue is None:
            return any(self.kill_switch_active(venue=v) for v in self._RISK_VENUES)
        today = self._local_today_iso()
        if self._kill_switch_tripped_date.get(venue) == today:
            return True
        # Audit-59 (A9): cap basis is now per-venue (kalshi delegates to
        # the unchanged daily_loss_cap() → byte-identical live path).
        cap = -self._daily_loss_cap_for(venue)
        if (self.unrealised_pnl(venue=venue) <= cap
                or self.daily_pnl_today(venue=venue) <= cap):
            self._kill_switch_tripped_date[venue] = today
            return True
        return False

    # ---- decision API ------------------------------------------------

    _EXPOSURE_REFRESH_TTL = 5.0  # seconds — cap-check freshness ceiling

    def _refresh_exposure_rollups(self) -> None:
        """Rebuild per-event/category/module exposure rollups from the
        canonical ``positions.list_positions()`` source.

        Session-19 fix: replaces the buggy "sign-by-buy/sell" delta
        update path. The prior implementation did
        ``_exposure[event] += sign × notional`` where sign=-1 for sells.
        On a short YES position this caused the running total to
        DECREASE on each fill, making the cap check see ~$0 exposure
        while the actual capital at risk was $50+. Verified breach:
        per-event cap $52, real exposure $94 (181% of cap).

        Now we compute exposure as ``Σ |notional|`` over open positions,
        matching what the dashboard /risk page shows. Cached for
        ``_EXPOSURE_REFRESH_TTL`` seconds — busted on every
        ``record_fill`` so a freshly-filled order is reflected on the
        next cap check.
        """
        from src.core.positions import list_positions
        new_event: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        new_cat: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        new_mod: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        # Audit-56c follow-up: load EACH venue at ITS OWN operating mode
        # (mirrors _hydrate_exposure_from_db). Pre-fix this did a single
        # mode_filter=settings.mode pass, so under KALSHI_MODE=paper +
        # POLYMARKET_MODE=live it wiped live-PM filled exposure from the
        # caps within _EXPOSURE_REFRESH_TTL (5s) of every fill/evaluate,
        # leaving PM-live position growth unbounded by per-event/category/
        # module caps. Byte-identical for the current Kalshi-live/PM-paper
        # config (Kalshi@live + PM@paper-with-no-fills == the old set).
        positions = None
        _last_exc: Optional[BaseException] = None
        for _attempt in range(3):
            try:
                positions = []
                for _venue in self._RISK_VENUES:
                    for _p in list_positions(
                        include_closed=False, mode_filter=self._venue_mode(_venue),
                    ):
                        if (_p.venue or "kalshi") == _venue:
                            positions.append(_p)
                break
            except Exception as exc:  # noqa: BLE001
                positions = None
                _last_exc = exc
        if positions is None:
            # 2026-06-10 (cap-breach fix): the DB read failed — WAL
            # write-burst contention (heavy market_mids persistence on the
            # loop during a watchlist rebuild) is the documented culprit, and
            # both live cap-breach orders fired seconds after a rebuild.
            # Pre-fix this SILENTLY returned, leaving the cap gate trusting a
            # possibly-stale rollup with NO signal it was stale. Now: (1) LOG
            # it so it's diagnosable, (2) DON'T bump _exposure_cache_ts so the
            # next _maybe_refresh_exposure RETRIES immediately instead of
            # trusting the snapshot for the full 5s TTL, and (3) still re-arm
            # the in-memory exposure FLOOR against the previous rollup so a
            # freshly-held event can't be invisible even while reads fail.
            logger.warning(
                "exposure_rollup_refresh_failed", extra={"err": repr(_last_exc)},
            )
            self._apply_inmemory_exposure_floor()
            return
        # 2026-06-08: net opposing same-(venue,ticker) legs (manual_flatten
        # offsetting a strategy position) so the caps reflect the venue's
        # NET exposure, not the SUM of both legs.
        for p in _group_net_positions(positions):
            # Audit-22b P0: use capital-at-risk, not yes-eq notional.
            # See _hydrate_exposure_from_db for the failure mode this
            # closes (MIAKSTOWERS28 cap breach via 6× under-counting).
            notional_abs = _capital_at_risk_from_position(p)
            if notional_abs <= 0:
                continue
            # Audit-23 P0: per-event exposure MUST key on the actual
            # Kalshi `market.event_ticker` (or PM equivalent), not a
            # string-split of the market_ticker. The heuristic fails
            # on any Kalshi market deeper than 2 dash-segments — for
            # KXMLBHR-26MAY091610WSHMIA-MIAKSTOWERS28-1 the heuristic
            # produced "KXMLBHR-26MAY091610WSHMIA-MIAKSTOWERS28" while
            # market.event_ticker is "KXMLBHR-26MAY091610WSHMIA".
            # evaluate()'s `_exposure_usd[event_ticker]` lookup
            # ALWAYS read 0, so per-event caps never bound multi-fill
            # positions on player-prop markets. Verified breach:
            # 108 NO contracts × $0.85 = $92 of risk on a $55 cap.
            # Source-of-truth precedence:
            #   1. fills.event_ticker (persisted on every new fill;
            #      survives runner restart and bypasses any in-memory
            #      cache cold-start)
            #   2. registered cache from runner's book-update path
            #      (covers cold-start before any fill happens)
            #   3. CONSERVATIVE fallback: use the FULL market_ticker
            #      as the event key. This over-aggregates (treats each
            #      market as its own event) so caps are TIGHTER than
            #      intended — never looser. Vastly preferable to the
            #      legacy heuristic that broke caps silently.
            event: Optional[str] = getattr(p, "event_ticker", None)
            if not event:
                event = self._market_event_tickers.get(
                    (p.venue, p.market_ticker)
                )
            if not event:
                event = p.market_ticker
            # audit-68b: VENUE-KEY the exposure buckets. The caps are
            # per-venue (a Kalshi-live FLB position and a Polymarket-paper FLB
            # position must NOT share the per-module envelope — that pooling
            # starved paper-PM FLB AND under-counted live-Kalshi room). Cap
            # READS scope to the order's venue; the cap BASIS is per-venue too
            # (per_*_cap_for(venue)). Kalshi stays byte-identical.
            pv = getattr(p, "venue", "kalshi") or "kalshi"
            new_event[(pv, event)] += notional_abs
            new_mod[(pv, p.module_id)] += notional_abs
            cat = self._market_categories.get(
                (p.venue, p.market_ticker), "uncategorized"
            )
            new_cat[(pv, cat)] += notional_abs
        # Atomic swap so a cap check mid-rebuild never sees a half-built
        # state.
        self._exposure_usd = new_event
        self._category_exposure_usd = new_cat
        self._module_exposure_usd = new_mod
        # 2026-06-10 (cap-breach fix): floor any held event the DB rebuild
        # reported as empty. Runs on the FRESH new_event, so a successful read
        # that silently DROPPED a held position (the GRIVAN invisible-exposure
        # breach) is re-armed before the next cap check. No-op on the normal
        # path (a present non-zero bucket is left exactly as cost-basis built
        # it), so byte-identical when list_positions is complete.
        self._apply_inmemory_exposure_floor()
        # Audit-22 E2: prune _latest_mid and _market_categories of
        # tickers we no longer hold a position on. Without this, both
        # dicts accumulated entries forever — every market ever quoted
        # left a stale (venue, ticker) → mid/category that never got
        # cleared. On a 30-day live run this can grow to 10k+ entries.
        # The runner re-populates on every fresh book update, so
        # pruning here is safe.
        live_keys = {(p.venue, p.market_ticker) for p in positions}
        if len(self._latest_mid) > 4 * max(1, len(live_keys)):
            self._latest_mid = {
                k: v for k, v in self._latest_mid.items()
                if k in live_keys
            }
        if len(self._market_categories) > 4 * max(1, len(live_keys)):
            self._market_categories = {
                k: v for k, v in self._market_categories.items()
                if k in live_keys
            }
        import time as _time
        self._exposure_cache_ts = _time.time()

    def _apply_inmemory_exposure_floor(self) -> None:
        """Guarantee every held event/module/category has a non-zero exposure
        bucket (2026-06-10 cap-breach fix + audit follow-up).

        Root cause of the GRIVAN 3.6× live breach: ``list_positions()`` (a DB
        read on the hot cap-check path) transiently returned WITHOUT a held
        position under WAL write-burst contention, so the per-event/module/
        category buckets read ~$0 and BOTH the runner sizer and ``evaluate()``
        handed out full headroom on a position already at cap. The in-memory
        net_yes book is updated synchronously in ``record_fill`` on the event
        loop and NEVER depends on a DB read, so it is the authoritative live
        record of what we hold.

        Re-arms ALL THREE caps (per-event, per-module, per-category) — the
        follow-up audit showed flooring only per-event left the per-module cap
        (FLB runs near it) breachable by the same DB drop. Each held position
        carries its own ``venue``/``event_ticker``/``module_id``/``category``
        metadata (set in record_fill + hydrate_from_db), so the floor resolves
        the SAME keys ``evaluate()`` looks up even when the ``_market_*`` caches
        are cold (the post-restart window where the prior per-event-only floor
        resolved a wrong self-event key and silently failed).

        Operating book ONLY (``self.positions``): the rollup loads each venue at
        its operating mode, so an off-mode (paper-override) position must NOT be
        credited into a live venue bucket (it isn't in the live rollup) — that
        would wrongly BLOCK a live trade. Floors ONLY a bucket the rebuild
        reported ``<= 0`` for something we hold; a present non-zero bucket is
        left exactly as the cost-basis rebuild computed it, so the normal path
        is byte-identical. Price proxy = latest mid (≈ cost for a stable
        favorite); conservative $1/contract bound when no mid is known.
        """
        ev_held: dict[tuple, Decimal] = {}
        mod_held: dict[tuple, Decimal] = {}
        cat_held: dict[tuple, Decimal] = {}
        try:
            items = list(self.positions.all_positions().items())
        except Exception:  # noqa: BLE001
            return
        for ticker, pos in items:
            ny = int(getattr(pos, "yes_contracts", 0) or 0)
            if ny == 0:
                continue
            # Resolve keys from the position's own metadata first (correct even
            # with a cold _market_* cache), then the caches, then conservative
            # fallbacks — mirroring the rollup's key precedence.
            venue = getattr(pos, "venue", None)
            if not venue:
                for v in self._RISK_VENUES:
                    if (v, ticker) in self._market_event_tickers or (v, ticker) in self._latest_mid:
                        venue = v
                        break
                venue = venue or "kalshi"
            event = (
                getattr(pos, "event_ticker", None)
                or self._market_event_tickers.get((venue, ticker))
                or ticker  # conservative self-event key (over-aggregates)
            )
            mid = self._latest_mid.get((venue, ticker))
            try:
                m = Decimal(str(mid)) if mid is not None else None
            except (TypeError, ValueError, ArithmeticError):
                m = None
            if m is not None and Decimal("0") < m < Decimal("1"):
                car = Decimal(abs(ny)) * (m if ny > 0 else (Decimal("1") - m))
            else:
                car = Decimal(abs(ny))  # conservative $1/contract bound
            ev_held[(venue, event)] = ev_held.get((venue, event), Decimal("0")) + car
            module_id = getattr(pos, "module_id", None)
            if module_id:
                mod_held[(venue, module_id)] = mod_held.get((venue, module_id), Decimal("0")) + car
            category = (
                getattr(pos, "category", None)
                or self._market_categories.get((venue, ticker))
                or "uncategorized"
            )
            cat_held[(venue, category)] = cat_held.get((venue, category), Decimal("0")) + car

        def _floor(bucket: dict, held: dict, kind: str) -> None:
            for key, floor in held.items():
                if floor > 0 and bucket.get(key, Decimal("0")) <= 0:
                    bucket[key] = floor.quantize(Decimal("0.01"))
                    logger.warning(
                        "exposure_floor_applied",
                        extra={"kind": kind, "venue": key[0], "key": key[1],
                               "floor_usd": str(floor)},
                    )

        _floor(self._exposure_usd, ev_held, "event")
        _floor(self._module_exposure_usd, mod_held, "module")
        _floor(self._category_exposure_usd, cat_held, "category")

    def _maybe_refresh_exposure(self) -> None:
        """Refresh the exposure rollups if cache is older than TTL."""
        import time as _time
        if (_time.time() - self._exposure_cache_ts) > self._EXPOSURE_REFRESH_TTL:
            self._refresh_exposure_rollups()

    # Orders TTL — only orders submitted within this window count as
    # "still live in the book" for cap-check purposes. Source-of-truth
    # constant lives in lip_mm_config so risk_manager and the maker
    # quote-refresh cadence stay aligned. See
    # lip_mm_config.OUTSTANDING_ORDER_TTL_SECONDS for the rationale
    # (3× QUOTE_REFRESH_SECONDS so prior orders age out before the
    # next refresh's risk check).
    @property
    def _OUTSTANDING_ORDER_TTL_SECONDS(self) -> int:  # noqa: N802
        from src.strategies.lip_mm_config import OUTSTANDING_ORDER_TTL_SECONDS
        return OUTSTANDING_ORDER_TTL_SECONDS

    # Grace window during which a just-placed 'submitted' order counts
    # toward caps even before its kalshi_order_id write-back lands (closes
    # the audit-69d cap-undercount window on a failed/locked write-back).
    # 120s comfortably covers the write-back + WS-fill-backfill path while
    # being short enough that a stray never-confirmed row ages out quickly.
    _OUTSTANDING_ORDER_GRACE_SECONDS = 120

    def _outstanding_order_notional(
        self,
        *,
        event_ticker: Optional[str] = None,
        module_id: Optional[str] = None,
        venue: Optional[str] = None,
    ) -> Decimal:
        """Sum collateral-aware capital-at-risk over RECENT orders
        (status='submitted' AND ts within the last
        ``_OUTSTANDING_ORDER_TTL_SECONDS``).

        Audit P0-11 fix: previously summed `limit_price × qty` for ALL
        orders, which under-counted SELL collateral by ~19× on cheap
        markets (resting SELL YES @ $0.05 qty=89 has $84.66 collateral
        but rolled up as $4.45). Now per-row:
          - BUY  YES: cash         = limit_price × qty
          - SELL YES: collateral   = (1-limit_price) × qty   ← yes-axis short
          - BUY  NO : cash         = limit_price × qty       ← cash to buy NO
          - SELL NO : collateral   = (1-limit_price) × qty
        Both action='sell' on either side cost (1-p)×qty in capital.
        Both action='buy' on either side cost p×qty.

        Audit P0-12 fix: PM tickers don't follow Kalshi's EVENT-DATE-STRIKE
        prefix convention. For PM, market_ticker IS the event slug.
        We accept a ``venue`` arg and use exact-match on PM, prefix-match
        on Kalshi. Without this PM in-flight overhang was invisible to
        the per-event cap check.

        Used by ``evaluate()`` so the cap check counts in-flight orders,
        not just filled ones.

        Audit-23.14.3: removed the OUTSTANDING_ORDER_TTL_SECONDS (90s)
        cutoff. The assumption — "orders older than 3× quote-refresh
        would have been cancelled by Kalshi's order_group expiry" —
        only holds when the bot's own cancel-replace cycle fires
        properly. The kalshi_order_id capture bug (pre-23.14) left
        old orders alive on Kalshi without the bot tracking them.
        When the bid book moved, dozens of stale SELL YES quotes at
        $0.28 ALL filled simultaneously, pushing KXAPRPOTUS to 23 ct
        ($16.69, 3.2× the $5.17 per-event cap) — while the cap
        check thought "open exposure" was just the last 90 seconds
        worth. Now: count EVERY status='submitted' row with a
        captured kalshi_order_id. `reconcile_orders` keeps the
        status accurate (zombies → 'cancelled') so this set tracks
        real venue state. The TTL-style protection still applies
        implicitly for orders that never got their kalshi_order_id
        captured — those don't represent real venue state anyway and
        the reconcile loop sweeps them within 6h.
        """
        from src.core import db
        try:
            with db.cursor() as c:
                # 2026-06-08 (audit-69d CRITICAL): also count a JUST-PLACED
                # order whose kalshi_order_id write-back hasn't landed. A
                # real order can be live on the venue (create_order
                # returned an id) while the local row still has
                # kalshi_order_id=NULL — db.update_order_status silently
                # swallows an OperationalError (DB lock) on the write-back,
                # so the id may never land until reconcile (≤5min). Without
                # this grace clause that live order's exposure was INVISIBLE
                # to the cap check for that whole window → a maker GTC could
                # fill past the per-event/module cap. Counting `ts >= grace`
                # closes the window (conservative: a failed-PLACEMENT row,
                # marked 'failed' by the runner, isn't 'submitted' so it
                # isn't counted; a never-confirmed zombie ages out of the
                # grace window and is swept by reconcile within 6h).
                from datetime import datetime, timedelta, timezone
                grace_cutoff = (
                    datetime.now(timezone.utc)
                    - timedelta(seconds=self._OUTSTANDING_ORDER_GRACE_SECONDS)
                ).isoformat()
                base_sql = (
                    "SELECT side, action, limit_price, qty, venue "
                    "  FROM orders "
                    " WHERE status = 'submitted' "
                    "   AND (kalshi_order_id IS NOT NULL OR ts >= ?) "
                )
                params: list = [grace_cutoff]
                if event_ticker is not None:
                    if venue == "polymarket":
                        # PM market_ticker == event_ticker (slug) — exact match
                        base_sql += "   AND market_ticker = ? "
                        params.append(event_ticker)
                    else:
                        # Kalshi: prefix match on EVENT-DATE-STRIKE family.
                        # Audit P2-16: escape SQL wildcards in event_ticker
                        # so a future event with `_` or `%` in the name
                        # doesn't over-match. Kalshi tickers don't use
                        # underscores today but defending against future
                        # changes costs nothing.
                        escaped = (
                            event_ticker
                            .replace("\\", "\\\\")
                            .replace("%", "\\%")
                            .replace("_", "\\_")
                        )
                        base_sql += "   AND market_ticker LIKE ? ESCAPE '\\' "
                        params.append(escaped + "-%")
                elif module_id is not None:
                    base_sql += "   AND module_id = ? "
                    params.append(module_id)
                else:
                    return Decimal("0")
                if venue is not None:
                    # Filter by venue when provided (avoids cross-venue
                    # bleed in the rollup; same event_ticker on K vs PM
                    # would otherwise double-count).
                    base_sql += "   AND (venue = ? OR venue IS NULL) "
                    params.append(venue)
                c.execute(base_sql, params)
                rows = c.fetchall()
        except Exception:
            return Decimal("0")
        total = Decimal("0")
        for row in rows:
            try:
                side, action, lp_str, qty, _v = (
                    row["side"], row["action"], row["limit_price"],
                    int(row["qty"]), row["venue"],
                )
                lp = Decimal(str(lp_str))
                # Capital at risk: action=='buy' uses lp; action=='sell'
                # uses (1-lp). Side (yes/no) doesn't change collateral
                # because the YES-axis flip cancels with the action flip:
                #   BUY NO @ p costs p (cash) — same as BUY YES @ p costs p
                #   SELL NO @ p collateralises (1-p) — same as SELL YES
                if action == "sell":
                    cap_at_risk = (Decimal("1") - lp) * Decimal(qty)
                else:
                    cap_at_risk = lp * Decimal(qty)
                total += cap_at_risk
            except (TypeError, ArithmeticError, KeyError, ValueError):
                continue
        return total.quantize(Decimal("0.01"))

    def _outstanding_category_notional(
        self,
        *,
        category: str,
        venue: Optional[str] = None,
    ) -> Decimal:
        """Sum capital-at-risk over RECENT submitted orders whose
        market_ticker maps to ``category`` via the in-memory
        ``_market_categories`` cache (populated by
        ``register_market_metadata``).

        Audit-37: pre-fix the per-category cap check in evaluate()
        accidentally reused `outstanding_event` (event-scoped sum) for
        the category-level outstanding term — under-counting category
        overhang when multiple events in the same category had in-flight
        orders. Latent in FLB-only mode because per_module binds first
        (35% < 4×20%), but materializes when a second live module
        activates. This helper closes the gap.

        Note: orders table doesn't carry category, so this requires a
        full submitted-orders scan + ticker→category lookup. Caching
        opportunity if cap-binding becomes hot; for now the scan is
        O(open orders) which is bounded by the per_module cap.
        """
        if not category:
            return Decimal("0")
        from src.core import db
        try:
            with db.cursor() as c:
                base_sql = (
                    "SELECT market_ticker, side, action, limit_price, "
                    "       qty, venue "
                    "  FROM orders "
                    " WHERE status = 'submitted' "
                    "   AND kalshi_order_id IS NOT NULL "
                )
                params: list = []
                if venue is not None:
                    base_sql += "   AND (venue = ? OR venue IS NULL) "
                    params.append(venue)
                c.execute(base_sql, params)
                rows = c.fetchall()
        except Exception:
            return Decimal("0")
        total = Decimal("0")
        for row in rows:
            try:
                tkr = row["market_ticker"]
                ord_venue = row["venue"] or venue or "kalshi"
                cat = self._market_categories.get((ord_venue, tkr))
                if cat != category:
                    continue
                action = row["action"]
                lp = Decimal(str(row["limit_price"]))
                qty = int(row["qty"])
                if action == "sell":
                    cap_at_risk = (Decimal("1") - lp) * Decimal(qty)
                else:
                    cap_at_risk = lp * Decimal(qty)
                total += cap_at_risk
            except (TypeError, ArithmeticError, KeyError, ValueError):
                continue
        return total.quantize(Decimal("0.01"))

    def evaluate(
        self, *, order: Order, market: Market, module_id: str
    ) -> tuple[bool, tuple[str, ...]]:
        """Risk-check a proposed order. Returns (ok, reasons).

        All checks run; rejection reasons are accumulated rather than
        short-circuiting so the operator can see every constraint a
        trade fails. Pattern adopted from kalshi-flb's
        `risk_manager.evaluate()` (notes/kalshi_flb_deep_audit.md row 1).

        Caps are checked against |notional| from the canonical positions
        source (refreshed at most every ``_EXPOSURE_REFRESH_TTL`` seconds,
        cache-busted on each record_fill). The cap check ALSO includes
        outstanding-order |notional| via ``_outstanding_order_notional``
        so a flotilla of in-flight maker orders cannot collectively
        fill past the cap (session-19 audit: 5009+ qty=1 orders sitting
        on KXATPMATCH-26MAY09SINOFN-SIN had collectively pushed real
        exposure to $79 / 152% of cap before any single new order's
        cap check fired).
        """
        self._maybe_refresh_exposure()
        # Capital-at-risk for THIS order = max possible cash loss if the
        # market settles against us:
        #   BUY YES @ p:   max loss = qty × p          (entire premium)
        #   SELL YES @ p:  max loss = qty × (1 - p)    (collateral)
        #   BUY NO @ p:    max loss = qty × p          (entire premium)
        #   SELL NO @ p:   max loss = qty × (1 - p)    (collateral)
        # Session-19 fix for the "user flagged $0.06 SELL YES qty=89"
        # case: pre-fix the cap saw $5.34 notional when real capital
        # at risk was $83.66 collateral. That's why a short on a
        # longshot blew past per-event cap.
        if order.action == "buy":
            notional = order.limit_price * Decimal(order.quantity)
        else:  # sell — capital at risk is the collateral side
            notional = (Decimal("1") - order.limit_price) * Decimal(order.quantity)
        # Per-(event, module, category) outstanding-order overhang —
        # add this to the rollups before the cap check so multiple
        # in-flight maker orders can't collectively breach.
        order_venue = getattr(order, "venue", None) or getattr(market, "venue", "kalshi")
        outstanding_event = self._outstanding_order_notional(
            event_ticker=market.event_ticker, module_id=None,
            venue=order_venue,
        )
        outstanding_module = self._outstanding_order_notional(
            event_ticker=None, module_id=module_id,
            venue=order_venue,
        )
        reasons: list[str] = []

        # Audit-56c: gate on the ORDER's venue kill switch (per-venue), so
        # a paper-Kalshi trip can't block a live-PM order and vice versa.
        if self.kill_switch_active(venue=order_venue):
            # Audit-58 B6: the switch trips on EITHER leg (realised daily P&L
            # OR open-position MTM); show both + the cap so the operator knows
            # which one fired instead of always seeing only the realised leg.
            # Audit-59 (A9): per-venue cap (kalshi → unchanged daily_loss_cap()).
            _cap = self._daily_loss_cap_for(order_venue)
            _daily = -self.daily_pnl_today(venue=order_venue)
            try:
                _unreal = -self.unrealised_pnl(venue=order_venue)
            except Exception:
                _unreal = None
            _legs = f"realised_loss=${_daily:.2f}"
            if _unreal is not None:
                _legs += f", unrealised_loss=${_unreal:.2f}"
            _tripped = "realised" if _daily >= float(_cap) else "unrealised"
            reasons.append(
                f"daily_loss_kill_switch[{order_venue}]: {_legs} (cap "
                f"${float(_cap):.2f}; tripped on {_tripped} leg)"
            )

        # Effective exposure = filled |notional| + outstanding-order
        # |notional| + this order's |notional|. The "+ outstanding"
        # piece is the session-19 fix for multi-quote-same-market cap
        # breaches — without it, 100 in-flight orders can collectively
        # push fills past cap.
        # audit-68b: venue-scoped exposure reads + per-venue cap basis (Kalshi
        # byte-identical via per_*_cap_for("kalshi")).
        _ev_used = self._exposure_usd[(order_venue, market.event_ticker)]
        _ev_cap = self.per_event_cap_for(order_venue)
        effective_event = _ev_used + outstanding_event + notional
        if effective_event > _ev_cap:
            reasons.append(
                f"per_event_cap_exceeded: ${effective_event:.2f} "
                f"(filled ${_ev_used:.2f} + "
                f"open ${outstanding_event:.2f} + new ${notional:.2f}) "
                f"would exceed cap ${_ev_cap:.2f} on "
                f"event_ticker={market.event_ticker}"
            )

        category_key = market.category or "uncategorized"
        # Audit-37: outstanding overhang for the category check now uses
        # the category-scoped sum (was: event-scoped sum). Pre-fix the
        # category cap under-counted overhang when multiple events in
        # the same category had in-flight orders. Latent in FLB-only
        # mode (per_module 35% binds first vs per_category 20% × N
        # categories) but materializes when a 2nd live module shares
        # the category budget.
        outstanding_category = self._outstanding_category_notional(
            category=category_key, venue=order_venue,
        )
        _cat_used = self._category_exposure_usd[(order_venue, category_key)]
        _cat_cap = self.per_category_cap_for(order_venue)
        effective_category = _cat_used + outstanding_category + notional
        if effective_category > _cat_cap:
            reasons.append(
                f"per_category_cap_exceeded: category={category_key} "
                f"effective ${effective_category:.2f} "
                f"(filled ${_cat_used:.2f} + "
                f"open ${outstanding_category:.2f} + new ${notional:.2f}) "
                f"would exceed cap ${_cat_cap:.2f}"
            )

        _mod_used = self._module_exposure_usd[(order_venue, module_id)]
        _mod_cap = self.per_module_cap_for(order_venue)
        effective_module = _mod_used + outstanding_module + notional
        if effective_module > _mod_cap:
            reasons.append(
                f"per_module_cap_exceeded: module={module_id} "
                f"effective ${effective_module:.2f} > cap ${_mod_cap:.2f}"
            )

        # Audit-67-followup-3: the persistent-zero-fill-retry suppression branch
        # was removed here — it was dead (its increment hook was never wired, so
        # it always returned False) and wiring it risked throttling FLB's
        # legitimate patient maker quoting. See the class docstring.

        # P5 (revised session 6): cross-venue outcome lock. Only fires
        # when market.outcome_id is set (cross-venue overlap markets);
        # the vast majority of markets are venue-unique and skip this.
        reasons.extend(
            self.cross_venue_outcome_lock_check(
                order=order, market=market, module_id=module_id,
            )
        )

        return (not reasons), tuple(reasons)

    def allow(self, *, order: Order, market: Market, module_id: str) -> tuple[bool, str]:
        """Backwards-compatible single-reason wrapper around evaluate().

        Kept so existing tests and call sites keep working; new code
        should call evaluate() directly to see all binding reasons."""
        ok, reasons = self.evaluate(order=order, market=market, module_id=module_id)
        return ok, ("ok" if ok else reasons[0].split(":", 1)[0])

    def kelly_size(self, *, edge: Decimal, price: Decimal) -> int:
        """Convert Kelly-fractional dollar size into a contract count.

        At price P each contract costs $P, so contracts = floor($size / P).
        """
        # Audit-10.4: Kelly sized off DYNAMIC bankroll so position
        # sizing compounds with realised gains (per Kelly criterion).
        size_usd = kelly_size_dollars(
            edge=edge,
            price=price,
            bankroll_usd=self.dynamic_bankroll(),
            fraction=self.settings.kelly_fraction,
        )
        if size_usd <= Decimal("0"):
            return 0
        n = int(size_usd / price)
        return max(0, n)

    def half_spread(
        self, *, sigma: float, t_remaining_seconds: float, market: Market
    ) -> Decimal:
        # Honour LIP rebate as part of the maker savings; we widen the
        # baseline only when realised adverse selection eats those savings.
        # Per-venue filter (session-14): we widen Kalshi quotes based on
        # Kalshi-side adverse selection only — PM has its own fee model
        # and retail-flow regime, so mixing them would be misleading.
        venue = getattr(market, "venue", "kalshi") or "kalshi"
        base = avellaneda_stoikov_half_spread(
            gamma=self.settings.as_gamma,
            sigma=sigma,
            t_remaining_seconds=t_remaining_seconds,
        )
        adv = float(self.adverse.average_realised(venue=venue))
        # If recent adverse selection is positive (we are losing), widen
        # by that amount (in dollars per contract).
        widen = max(0.0, adv)
        return Decimal(str(round(base + widen, 4)))

    def skew(
        self, *, sigma: float, t_remaining_seconds: float, market: Market
    ) -> Decimal:
        inv = self.positions.net_yes(market.ticker)
        s = avellaneda_stoikov_skew(
            gamma=self.settings.as_gamma,
            sigma=sigma,
            t_remaining_seconds=t_remaining_seconds,
            inventory=inv,
        )
        return Decimal(str(round(s, 4)))

    def widen_spread(self, *, venue: str = "kalshi") -> bool:
        """Per CLAUDE.md Section E: if realised adverse selection on the
        rolling 50-fill window (filtered to ``venue``) exceeds (LIP
        rebate + maker savings), widen. Defaults to ``venue='kalshi'``
        because the only consumer today is the Kalshi LIP MM."""
        return self.adverse.average_realised(venue=venue) > Decimal("0.005")

    # ---- ledger updates ----------------------------------------------

    def register_market_metadata(
        self, *, ticker: str, venue: str, event_ticker: str,
        category: Optional[str] = None,
    ) -> None:
        """Register per-(venue, ticker) event_ticker + category so the
        exposure rollup can key per-event exposure by the SAME
        ``market.event_ticker`` that evaluate() reads.

        Without this, ``_refresh_exposure_rollups`` falls back to a
        string-split heuristic which generates a different key than
        evaluate() and the per-event cap silently breaks for any
        Kalshi market with more than two dash-segments (MLB-HR,
        NHL-GOAL, NBA-REB, etc — entire sports player-prop universe).

        Idempotent. Cheap. Wire from the runner's book-update handler
        and from any code path that gets a fresh Market object.
        """
        if not ticker or not venue or not event_ticker:
            return
        key = (venue, ticker)
        self._market_event_tickers[key] = event_ticker
        if category:
            self._market_categories[key] = category

    def update_mid(
        self, *, ticker: str, ts: datetime, mid: Decimal,
        venue: str = "kalshi",
    ) -> None:
        """Record a per-(venue, ticker) mid sample. Cheap (deque append).
        Fuels settle_adverse_realised() and unrealised_pnl(). Wired from
        the runner's book-update handler.

        Audit P1-4: ``venue`` defaults to 'kalshi' for backward compat,
        but the runner passes the actual venue explicitly. The same
        ticker name on K vs PM no longer collides in the latest-mid map.
        """
        # Mid history is per-ticker only (used for AS ±5min lookup which
        # is still per-ticker — adverse selection is venue-internal).
        self._mid_history[ticker].append((ts, mid))
        self._latest_mid[(venue, ticker)] = mid

    def mid_at(
        self, *, ticker: str, ts: datetime, tolerance_seconds: float = 90.0
    ) -> Optional[Decimal]:
        """Return the mid closest to ``ts`` (within ±tolerance_seconds).
        Used by settle_adverse_realised() to look up mid-5min-after-fill.

        Tolerance bound (2026-05-08): without it, sparse markets produce
        forward-biased AS — if mid samples exist at +30s and +5min later
        than the target, the old code returned the +5min sample which
        massively overshoots the 5-min mark and inflates realised AS.
        We now require a sample within tolerance, else return None
        (caller treats as "not yet settleable").
        """
        from datetime import timedelta as _td
        hist = self._mid_history.get(ticker)
        if not hist:
            return None
        tol = _td(seconds=tolerance_seconds)
        best: Optional[tuple[float, Decimal]] = None
        for sample_ts, mid in hist:
            delta = abs((sample_ts - ts).total_seconds())
            if (sample_ts - ts) > tol:
                # samples are append-ordered, so once we're past +tol
                # we can stop scanning
                break
            if delta <= tolerance_seconds:
                if best is None or delta < best[0]:
                    best = (delta, mid)
        return best[1] if best else None

    def settle_adverse_realised(self) -> int:
        """Backfill realised AS for any fill ≥5min old that's never been
        settled. Returns the number of records updated. Designed to be
        called periodically (heartbeat) — idempotent.

        Yang 2026 §3.2: realised AS = (fill_price - mid_5min_later) for
        long maker fills, sign-flipped for shorts. Without this method
        running, the AS history accumulated records but every realised
        was None — so average_realised() returned 0 and LIP MM never
        widened. Audit (2026-05-08).
        """
        from datetime import timedelta as _td
        from datetime import datetime as _dt, timezone as _tz
        FIVE_MIN = _td(minutes=5)
        mid_lookup: dict[datetime, Decimal] = {}
        now_ts = _dt.now(_tz.utc)
        for rec in self.adverse.history:
            if rec.realised is not None:
                continue
            target_ts = rec.ts + FIVE_MIN
            ticker = getattr(rec, "ticker", None) or getattr(rec, "_ticker", None)
            # Records pre-dating the ticker-tagged version don't carry a
            # ticker; for those we can't lookup mid history. Skip; new
            # records (post-fix) will resolve.
            if ticker is None:
                continue
            # Audit P1-10: widen tolerance for older fills. On thin
            # markets the mid may not update for minutes at a time, so
            # the default 90s window misses every settle. For fills
            # whose target_ts is >30 min in the past (well-stale), use
            # a 5-min tolerance — coarser but lets average_realised()
            # actually accumulate signal on illiquid markets.
            target_age = (now_ts - target_ts).total_seconds()
            if target_age > 1800:  # 30 min stale
                tol = 300.0
            elif target_age > 600:  # 10 min stale
                tol = 180.0
            else:
                tol = 90.0
            mid = self.mid_at(ticker=ticker, ts=target_ts, tolerance_seconds=tol)
            if mid is not None:
                mid_lookup[rec.ts] = mid
        if mid_lookup:
            self.adverse.settle_realised(mid_lookup)
        return len(mid_lookup)

    def net_yes_book_for_module(self, module_id: str) -> "PositionBook":
        """Return the net_yes book a module's position_fn should read.

        Operating book (self.positions) for an in-mode module (live
        flb_residual on a live runner); off-mode book
        (self._positions_offmode) for a paper-override module under a
        live/demo runner (flb_underconfident / weather_ensemble /
        sports_model). This is the read side of the two-book split — it
        keeps each module's inventory self-awareness mode-pure so a paper
        module's simulated fills can't inflate a live module's
        concentration / direction guards (and vice-versa).

        Resolved once at wiring time (per-run modes are static).
        venue='kalshi' basis: every paper-override module is Kalshi-only,
        and PM (paper) shares the operating book but is namespace-disjoint
        from Kalshi tickers. In a fully-paper runner every module is
        in-mode, so this always returns self.positions (single-book
        behaviour, unchanged)."""
        venue_default = str(self.settings.mode)
        try:
            from src.core.module_modes import (
                effective_mode_for_module, load_module_modes,
            )
            # Use the SAME override source as _is_off_mode_fill (the
            # injected/cached self._module_mode_overrides, lazily loaded
            # from logs/module_modes.json) so the read side and the
            # write side agree on which book a module owns.
            if self._module_mode_overrides is None:
                self._module_mode_overrides = load_module_modes()
            eff = effective_mode_for_module(
                module_id=module_id, venue_default_mode=venue_default,
                overrides=self._module_mode_overrides,
            )
            is_off = eff != venue_default
        except Exception:
            is_off = False
        return self._positions_offmode if is_off else self.positions

    def _is_off_mode_fill(
        self, *, fill: Fill, market: Market, module_id: str
    ) -> bool:
        """True when this fill's module trades in a DIFFERENT effective
        mode than the runner operates in for the fill's venue — i.e. a
        paper-override module's simulated fill under a live/demo runner.
        Such fills must NOT touch the live risk-control books
        (_open_position MTM/kill-switch/stop-loss, daily realised-PnL,
        cross-venue notional).

        Keys on the per-module override (logs/module_modes.json), NOT on
        ``fill.simulated`` alone: a fully-paper runner's fills are all
        simulated and MUST still populate its (paper) risk books, and a
        test fill (simulated=True, no override) under the default mode is
        tracked unchanged. FLB/weather etc. never share a ticker, so the
        shared PositionBook's per-ticker net_yes() stays mode-pure; only
        the aggregate live books need this guard.
        """
        venue = getattr(fill, "venue", getattr(market, "venue", "kalshi")) or "kalshi"
        if venue == "polymarket":
            venue_default = str(getattr(self.settings, "polymarket_mode", "paper"))
        else:
            venue_default = str(self.settings.mode)
        try:
            from src.core.module_modes import (
                effective_mode_for_module,
                load_module_modes,
            )
            if self._module_mode_overrides is None:
                self._module_mode_overrides = load_module_modes()
            eff = effective_mode_for_module(
                module_id=module_id,
                venue_default_mode=venue_default,
                overrides=self._module_mode_overrides,
            )
            return eff != venue_default
        except Exception:
            # Audit-58 A10: fail-CLOSED. If we cannot resolve the module's
            # effective mode under a writable (live/demo) runner, treat the
            # fill as off-mode (isolate from the live risk books) UNLESS it is
            # an explicitly real (non-simulated) fill — that's the runner's
            # own live module and belongs in the books. A simulated fill, or
            # one we can't classify, is isolated. This matches module_modes'
            # fail-closed posture and prevents a replay of the audit-56
            # paper-leaks-into-live incident if resolution throws mid-run.
            if venue_default in ("live", "demo"):
                is_real = not bool(getattr(fill, "simulated", False))
                return not is_real  # isolate unless proven a real live fill
            return False

    def record_fill(
        self,
        *,
        fill: Fill,
        market: Market,
        module_id: str,
        mid_at_fill: Decimal,
    ) -> None:
        # Route the in-memory net_yes book by the fill's effective mode so
        # a paper-override module's simulated fills NEVER pollute the
        # operating-mode book a LIVE module (flb_residual) reads for its
        # concentration / direction-conflict guards. self.positions =
        # operating-mode book; self._positions_offmode = paper-override
        # book. _off_mode is reused below to gate the live risk-control
        # state (MTM/kill-switch/daily-PnL/cross-venue).
        _off_mode = self._is_off_mode_fill(
            fill=fill, market=market, module_id=module_id,
        )
        (self._positions_offmode if _off_mode else self.positions).apply_fill(fill)
        # Cache the market category so the exposure rebuilder can
        # attribute per-category exposure correctly. Without this the
        # rebuilder defaults to "uncategorized" for everything.
        venue_for_cat = (
            getattr(fill, "venue", getattr(market, "venue", "kalshi")) or "kalshi"
        )
        cat = market.category or "uncategorized"
        self._market_categories[(venue_for_cat, fill.market_ticker)] = cat
        # Audit-23 P0: register the parent event_ticker so the rollup
        # keys per-event exposure correctly. Without this the rollup
        # falls back to a heuristic that disagrees with evaluate()'s
        # `market.event_ticker` lookup, breaking per-event caps on
        # any market deeper than 2 dash-segments.
        ev = getattr(market, "event_ticker", None)
        if ev:
            self._market_event_tickers[(venue_for_cat, fill.market_ticker)] = ev
        # 2026-06-10: tag the in-memory position with its cap-bucket metadata
        # so _apply_inmemory_exposure_floor re-arms the right (venue, event/
        # module/category) keys even when the _market_* caches are cold.
        (self._positions_offmode if _off_mode else self.positions).tag(
            fill.market_ticker, venue=venue_for_cat, event_ticker=ev,
            module_id=module_id, category=cat,
        )
        # Bust the exposure cache so the next evaluate() refreshes
        # rollups from positions.list_positions(). Session-19 fix:
        # the prior implementation did `_exposure[event] += sign × notional`
        # where sign=-1 on sells caused the running total to *decrease*
        # on shorts, masking per-event cap breaches. Refreshing from
        # positions.py guarantees the cap sees actual capital at risk.
        self._exposure_cache_ts = 0.0
        # Audit P1-12: also bust the bankroll cache on every fill so
        # the daily-loss cap (5% of bankroll) reflects the latest
        # realised P&L immediately. Pre-fix the 60s TTL meant a $-50
        # realised hit could be invisible to caps for up to 60s, and
        # an extra 5% × ($50/bankroll) of loss could slip through the
        # daily-loss kill switch in that window.
        self._bankroll_cache = None  # type: ignore[assignment]
        # 2026-06-10: also bust the equity / cap-base caches so the
        # per-event/module/category caps (now on risk_capital_base) and
        # Kelly equity reflect the just-realised P&L immediately, not up
        # to 60s late. Pairs with the _exposure_cache_ts bust above.
        self._equity_cache = None  # type: ignore[assignment]
        self._cap_base_cache = None  # type: ignore[assignment]
        # Tag the AS record with ticker so settle_adverse_realised() can
        # look up mid_5min_later. Backwards-compat: older record_fill
        # path didn't tag, those records are skipped on settle (logged
        # once on construction).
        #
        # Audit-30 P13: skip simulated (paper) fills. The AS budget feeds
        # widen_spread() which adjusts LIVE maker quotes — a polluted
        # signal from paper fills (different fill price dynamics vs the
        # live book) would inflate apparent adverse selection and
        # widen spreads on live orders unnecessarily. In the current
        # config this is latent (only flb_residual is live; lip_mm is
        # disabled), but it would activate the moment a paper-override
        # module is re-enabled alongside a live module.
        if not getattr(fill, "simulated", False):
            self.adverse.record_fill(fill, mid_at_fill)

        # ---- Mode isolation (CLAUDE.md P6; 2026-05-30 incident) --------
        # Everything below maintains the LIVE risk-control state: the
        # _open_position MTM book (per-position stop-loss + the MTM
        # daily-loss kill switch via unrealised_pnl()), the daily
        # realised-PnL accumulator (the kill switch's other leg), and the
        # cross-venue notional tracker. These must reflect ONLY fills in
        # the runner's operating mode. A paper-override module (e.g.
        # weather_ensemble under KALSHI_MODE=live) emits SIMULATED fills;
        # folding them in fabricated 20 phantom weather shorts that drove
        # unrealised P&L to -$30.65 and tripped the LIVE daily-loss kill
        # switch (realised was +$2.66), halted the runner's heartbeat
        # loop, and fired 17 false CRITICAL reconciliation/stop-loss
        # alerts. The DB `fills` rows are already mode-stamped
        # (paper/simulated); this keeps the in-memory live books
        # consistent. The off-mode fill's net_yes() self-awareness was
        # already routed to self._positions_offmode above, so a
        # paper-override module sharing a ticker with a live module
        # (flb_residual + flb_underconfident on the KXTRUMP* universe) no
        # longer corrupts the operating book. The prior
        # "off_mode_fill_on_live_held_ticker" warning that guarded the
        # single-book mode-purity invariant is retired — with separate
        # books the shared-ticker case is structurally safe (it would now
        # false-alarm on every legitimate paper fill).
        if _off_mode:
            logger.debug(
                "record_fill_live_risk_skipped_off_mode",
                extra={
                    "module_id": module_id,
                    "ticker": fill.market_ticker,
                    "simulated": bool(getattr(fill, "simulated", False)),
                    "operating_mode": str(self.settings.mode),
                },
            )
            return

        # MTM position book — keyed by (venue, ticker). Net signed YES
        # qty + average YES-EQUIVALENT cost basis.
        #
        # YES-equivalent units (positions_yes_equivalent memory): the book
        # stores everything in YES-axis dollars so unrealised_pnl() can
        # subtract a yes-axis mid against a same-axis cost. Pre-this-fix
        # the book stored raw fill_price + a sign-by-action delta; this
        # was the SAME bug class that positions.py was patched for
        # session-19 — a BUY NO @ $0.85 was bookkept as a +qty long with
        # cost=$0.85, then unrealised_pnl(mid=$0.20) returned
        # (0.20 - 0.85) * +10 = -$6.50 of "loss" on what's actually a
        # $0.50 PROFIT (BUY NO @ 0.85, mid yes=0.20 ⇒ mid no=0.80, gain
        # = 0.80 - 0.85 = -$0.05/contract is OK; example chosen for
        # signaling axis confusion only — see test_risk_mtm_axis tests).
        # The daily-loss kill switch reads this book; wrong axis → wrong
        # kill decisions.
        venue = getattr(fill, "venue", getattr(market, "venue", "kalshi")) or "kalshi"
        pkey = (venue, fill.market_ticker)
        prev_qty, prev_cost = self._open_position[pkey]
        # Sign convention follows positions._signed_qty:
        #   BUY YES → +qty (long YES)
        #   SELL YES → -qty (short YES)
        #   BUY NO  → -qty (long NO == short YES)
        #   SELL NO → +qty
        delta_qty = fill.quantity
        if fill.action == "sell":
            delta_qty = -delta_qty
        if fill.side == "no":
            delta_qty = -delta_qty
        # YES-equivalent fill price: $p for a YES fill, $(1-p) for NO.
        # This is the cost-per-contract on the YES axis.
        yes_eq_price = (
            fill.fill_price if fill.side == "yes"
            else (Decimal("1") - fill.fill_price)
        )
        new_qty = prev_qty + delta_qty
        # Cost-basis update rules (audit M2 fix):
        #   1. Opening from flat: cost = yes_eq_price.
        #   2. Adding to existing direction: weighted avg in yes-eq.
        #   3. Reducing same direction (no flip): keep prior cost.
        #   4. Side flip: residual at this fill's yes_eq_price.
        if prev_qty == 0:
            new_cost = yes_eq_price
        elif prev_qty * delta_qty > 0:
            tot_cost = prev_cost * Decimal(abs(prev_qty)) + yes_eq_price * Decimal(abs(delta_qty))
            denom = abs(prev_qty) + abs(delta_qty)
            new_cost = (tot_cost / Decimal(denom)) if denom > 0 else yes_eq_price
        else:
            if abs(delta_qty) >= abs(prev_qty) and new_qty != 0:
                new_cost = yes_eq_price
            else:
                new_cost = prev_cost
        self._open_position[pkey] = (new_qty, new_cost.quantize(Decimal("0.0001")))

        # Cross-venue outcome bookkeeping per CLAUDE.md P5 (revised).
        # We track the absolute capital-at-risk held on (outcome_id,
        # venue, module_id) — direction-agnostic, because under P5
        # case (a) ANY same-outcome cross-venue position from the same
        # module locks capital, regardless of whether it's hedge or
        # pyramid.
        #
        # Audit P1.2 / integration F11: cross-venue outcome lock cap
        # tracker. Pre-fix:
        #   delta = cap_at_risk if action=='buy' else -cap_at_risk
        #   new_held = max(0, prev + delta)
        # treated EVERY SELL as a close-out — a SELL that OPENS a short
        # registered −cap_at_risk and floored to 0. Result: the first
        # cross-venue short never tripped the lock check at line 712,
        # allowing same-module-same-outcome shorts on both venues
        # (CLAUDE.md P5.a violation).
        #
        # New approach: ALWAYS use position-derived capital. After each
        # fill, recompute capital-at-risk for THIS (venue, ticker) from
        # the in-memory position book (which we just updated above) and
        # store it. Cross-venue summation works at lock-check time by
        # iterating self._outcome_position_usd entries for the same
        # outcome_id.
        outcome_id = getattr(market, "outcome_id", None)
        fill_venue = getattr(fill, "venue", getattr(market, "venue", "kalshi"))
        if outcome_id is not None:
            key = (outcome_id, fill_venue, module_id)
            # Position-derived capital-at-risk for this market. Same
            # formula as positions.py YES-equivalent: long pays
            # avg_cost per contract; short collateralizes (1-avg_cost).
            pos_qty, pos_cost = self._open_position[pkey]
            if pos_qty > 0:
                # Long YES: capital-at-risk = qty × avg_cost
                cap_for_market = Decimal(pos_qty) * pos_cost
            elif pos_qty < 0:
                # Short YES: capital-at-risk = |qty| × (1 - avg_cost)
                cap_for_market = Decimal(abs(pos_qty)) * (Decimal("1") - pos_cost)
            else:
                cap_for_market = Decimal("0")
            # ASSIGN (not +=) is CORRECT here: cap_for_market is the
            # CUMULATIVE capital-at-risk of THIS market's current net
            # position (recomputed from _open_position on every fill), not
            # a per-fill delta — so accumulating would double-count a
            # multi-fill single-market position. The key omits the ticker,
            # but OutcomeMappingTable enforces a 1:1 outcome_id↔ticker
            # mapping, so two distinct markets can never share one
            # (outcome_id, venue, module) key; there is no multi-market-
            # per-outcome case to SUM. (audit-69d: the prior comment
            # claimed a sum was needed — it was not, and a `+=` would have
            # introduced a real double-count. If Stage-2 cross-venue ever
            # relaxes the 1:1 mapping, re-key this dict by ticker and sum
            # across tickers in cross_venue_outcome_lock_check instead.)
            self._outcome_position_usd[key] = cap_for_market.quantize(Decimal("0.01"))

        # Daily P&L: a fill's *immediate* mark-to-market vs the mid is
        # the realized impact for the kill switch. Settlement P&L lands
        # later; this is a conservative proxy that catches getting
        # picked off in real time. notes/kalshi_flb_deep_audit.md row 11.
        #
        # YES-equivalent axis (same fix as the position book above): mid
        # is yes-axis. We compare against yes_eq_price (= fill_price for
        # YES, 1-fill_price for NO). signed_qty follows the convention
        # set in positions._signed_qty.
        signed_qty = Decimal(delta_qty)  # already signed with NO flip applied
        mtm = (mid_at_fill - yes_eq_price) * signed_qty
        # Subtract the fill's fee from realized P&L
        mtm -= fill.fee
        # Audit P0-21: bucket by PT-local date, not UTC. The kill
        # switch reads daily_pnl_today() with the same convention.
        # Fall back to fill's UTC date if zoneinfo unavailable.
        try:
            from zoneinfo import ZoneInfo
            day = fill.fill_time.astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()
        except Exception:
            day = fill.fill_time.date().isoformat()
        # Audit-56c: per-venue daily-PnL accumulator (the kill switch is
        # per-venue). `venue` was resolved above from the fill/market.
        self._daily_pnl_usd[(venue, day)] += mtm
        # Audit P1-11: persist so a supervisor restart preserves the
        # day's accumulated loss for the kill switch. Audit-56c: persist
        # the EXACT (venue, day) bucket just mutated, not re-derived today.
        self._persist_daily_pnl_today(venue, day=day)

        logger.info(
            "fill_recorded",
            extra={
                "module_id": module_id,
                "ticker": fill.market_ticker,
                "side": fill.side,
                "action": fill.action,
                "quantity": fill.quantity,
                "fill_price": str(fill.fill_price),
                "fee": str(fill.fee),
                "simulated": fill.simulated,
                "net_yes": self.positions.net_yes(fill.market_ticker),
                "daily_pnl_usd_today": str(self._daily_pnl_usd[(venue, day)]),
            },
        )
