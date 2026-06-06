"""Per-module kill criteria (CLAUDE.md Section I).

Defaults from the brief, with refinements from
notes/metrics_decision.md. Supervisor consults this daily;
auto-disables any module that breaches.

Criteria (post-2026-05-06 session 3 metric refresh):
- lip_mm: 3 consecutive weeks of NEGATIVE WEEKLY SORTINO in paper.
  (Replaced Sharpe — adverse selection events make returns heavy-
  left-tailed, and Sortino penalizes downside without punishing
  upside variance.)
- flb_residual: 3 consecutive weeks where ALL THREE hold:
    (a) hit_rate < 85%
    (b) weekly Sortino < 0
    (c) ann_return_on_locked_capital_pct < 1%  (matches the entry gate)
  (audit-59: cme_macro removed — Module 3 deleted.)
  (audit-66j: all three metrics are computed over FLB's CURRENT
   allowlisted universe only — see check_flb_residual — so historical
   now-excluded leak-market settlements can't false-trip the auto-disable
   of a strategy that is healthy on the universe it still trades.)
- weather_ensemble (Module 12, paper): 3 consecutive weeks of NEGATIVE
  WEEKLY SORTINO (same shape as lip_mm). Hit-rate is NOT a reliable
  kill metric here, so the calibration is Sortino-only.

Hit-rate floor of 85% is per-band weighted, refined from the brief's
flat 90% — Bürgi paper expects 78% at the 70-80¢ band so a uniform
90% would auto-disable healthy long-tail trading.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

from src.core.db import cursor
from src.core.logging import get_logger

logger = get_logger(__name__)


@dataclass
class KillCheck:
    module_id: str
    breached: bool
    distance: int  # weeks/misses to breach (0 = breached now)
    reason: str
    snapshot: dict


# ---- Helpers --------------------------------------------------------------


def _module_effective_mode(module_id: str) -> Optional[str]:
    """The mode a module actually trades in — its per-module override
    (logs/module_modes.json) else the global Kalshi mode. The kill
    checks evaluate each module against THIS mode's fills so a
    paper-override module is judged on its paper activity and a live
    module on its live activity (P6). Returns None (= all modes, the
    legacy behaviour) if the mode can't be resolved.

    NOTE: the venue default is the KALSHI global mode. Every module in
    CHECKS is Kalshi-only today, so this is correct. When a Polymarket
    module is ever added to CHECKS, resolve its default from
    ``polymarket_mode`` (mirror RiskManager._is_off_mode_fill's venue
    branch) so a PM-live module under KALSHI_MODE=paper isn't judged on
    the wrong mode's (empty) fills.
    """
    try:
        from src.core.module_modes import effective_mode_for_module
        from src.core.config import get_settings
        return effective_mode_for_module(
            module_id=module_id,
            venue_default_mode=str(get_settings().mode),
        )
    except Exception:
        return None


def _weekly_sortinos(
    module_id: str, *, weeks: int = 8, mode: Optional[str] = None,
    ticker_filter: Optional[Callable[[str], bool]] = None,
    return_weeks: bool = False,
):
    """Most recent N weekly Sortino values for a module.

    Per CLAUDE.md §I, the primary risk-adjusted metric is Sortino
    (downside-only deviation), not Sharpe — prediction-market returns
    are heavy-left-tailed so penalising upside variance is wrong.

    Computed as:
        sortino_week = mean(daily_pnls) / downside_std × sqrt(252)
    where downside_std = stdev of negative-only daily returns. Days
    with positive P&L contribute zero to the downside term. If a week
    has no losing days, downside_std is set to a tiny epsilon (the
    Sortino is then capped at a large positive value, not infinity).

    Audit-56: per-day realised P&L now comes from the MODE-AWARE
    ``db_rollup.realised_by_day`` (on-the-fly from fills) rather than the
    mode-blind ``daily_pnl`` rollup, so a module that has both paper and
    live history doesn't blend modes into the auto-disable decision (P6).
    Identical to the old result for a single-mode module; the check_*
    callers pass each module's EFFECTIVE mode.
    """
    from src.core.db_rollup import realised_by_day
    cutoff = (datetime.now(timezone.utc).date() - timedelta(weeks=weeks)).isoformat()
    by_day = realised_by_day(
        module_id, mode=mode, since_iso=cutoff, ticker_filter=ticker_filter)
    if not by_day:
        return {} if return_weeks else []
    import math
    by_week: dict[tuple[int, int], list[float]] = {}
    for day, e in by_day.items():
        wk = date.fromisoformat(day).isocalendar()[:2]  # (year, week)
        by_week.setdefault(wk, []).append(float(e["pnl"]))
    weekly = sorted(by_week.items())
    sortinos: list[float] = []
    wk_map: dict[tuple[int, int], float] = {}  # audit follow-up #11
    for _wk, vals in weekly:
        if len(vals) < 2:
            sortinos.append(0.0)
            wk_map[_wk] = 0.0
            continue
        m = sum(vals) / len(vals)
        downside = [v for v in vals if v < 0]
        if not downside:
            # No losing days in this week: cap at a large positive
            # number rather than infinity. Sign matches mean.
            _v = 10.0 if m > 0 else 0.0 if m == 0 else -10.0
            sortinos.append(_v)
            wk_map[_wk] = _v
            continue
        # Lower-partial-moment denominator: stdev of negative-only days
        # vs zero (not vs the mean) per the standard Sortino formula.
        dvar = sum(v * v for v in downside) / len(downside)
        dstd = math.sqrt(dvar) or 1e-9
        _v = (m / dstd) * math.sqrt(252)
        sortinos.append(_v)
        wk_map[_wk] = _v
    return wk_map if return_weeks else sortinos


# Backwards-compat shim — older imports still call _weekly_sharpes.
# Returns the Sortino series since that is what the kill checks
# actually require (CLAUDE.md §I).
_weekly_sharpes = _weekly_sortinos


def sortino_trend(
    module_id: str, *, weeks: int = 4, mode: Optional[str] = None,
    ticker_filter: Optional[Callable[[str], bool]] = None,
) -> Optional[float]:
    """Audit-22 F4: return the weekly slope of the Sortino series for
    `module_id` over the most recent `weeks`. Positive = improving,
    negative = decaying. Returns None if not enough weeks of data.

    The kill criteria fire on 3 consecutive weeks of negative Sortino
    AND poor hit rate AND poor return-on-locked-capital — by then the
    strategy has been bleeding for weeks. This trend gives the
    operator early warning so they can manually pause and investigate
    before the kill criterion forces it. Used by the weekly report
    and surfaced on the dashboard.

    Slope is computed via a simple least-squares fit:
        slope = Σ((x_i - x̄)(y_i - ȳ)) / Σ((x_i - x̄)²)
    over (week_index, sortino) pairs. No SciPy dependency.
    """
    sortinos = _weekly_sortinos(
        module_id, weeks=weeks, mode=mode, ticker_filter=ticker_filter)
    # Drop empty leading weeks (no fills); we want the trend across
    # observed performance only.
    sortinos = [s for s in sortinos if s != 0.0]
    if len(sortinos) < 3:
        return None
    n = len(sortinos)
    xs = list(range(n))
    x_mean = sum(xs) / n
    y_mean = sum(sortinos) / n
    num = sum((xs[i] - x_mean) * (sortinos[i] - y_mean) for i in range(n))
    den = sum((xs[i] - x_mean) ** 2 for i in range(n))
    if den == 0:
        return 0.0
    return num / den


def _weekly_ann_return_on_locked_capital(
    module_id: str, *, weeks: int = 8, mode: Optional[str] = None,
    ticker_filter: Optional[Callable[[str], bool]] = None,
    return_weeks: bool = False,
):
    """Per-week annualised return on locked capital (%).

    Uses the same metric the FLB entry-gate enforces — per
    notes/metrics_decision.md, capital lockup is the dominant cost
    on prediction markets and per-week ROIC is what kills
    deterministic-arb strategies.

    Realised P&L per day comes from the mode-aware ``realised_by_day``
    (audit-56). We approximate locked capital from the same window's
    fills table by summing per-fill capital-at-risk per day (cost basis
    ≈ amount locked). Annualised by × 52.
    """
    from src.core.db_rollup import realised_by_day
    cutoff = (datetime.now(timezone.utc).date() - timedelta(weeks=weeks)).isoformat()
    # Audit-56: realised P&L from the mode-aware on-the-fly source (see
    # _weekly_sortinos) and the capital-at-risk denominator filtered by
    # the same mode, so a paper-override module's fills can't dilute a
    # live module's ROIC (or vice versa).
    by_day = realised_by_day(
        module_id, mode=mode, since_iso=cutoff, ticker_filter=ticker_filter)
    # Audit-56b: bucket capital-at-risk by SETTLEMENT day (joining to
    # market_resolutions), matching realised_by_day's settlement-day axis
    # and settled-only set. Pre-fix the denominator grouped by FILL day,
    # so for any market that settled on a different day than it filled the
    # week's settlement P&L was divided by a DIFFERENT week's capital base
    # — frequently 0 → ROIC collapsed to the 1e-9 floor and exploded. Now
    # numerator and denominator share one day axis.
    cap_where = [
        "f.module_id = ?",
        "r.settlement_value_cents IS NOT NULL",
        "date(COALESCE(r.settled_ts, f.ts)) >= ?",
    ]
    cap_params: list = [module_id, cutoff]
    if mode:
        cap_where.append("f.mode = ?")
        cap_params.append(mode)
    with cursor() as c:
        # Audit P1-3: locked-capital denominator must be COLLATERAL,
        # not cash flow. For SELL @ 0.05 qty=100, cash flow is $5 but
        # capital locked at venue is $95. Pre-fix the denominator
        # used cash flow, inflating ann_return_on_locked_capital ~19×
        # on short-favored strategies — making the FLB kill criterion
        # (the third AND-condition <1%) effectively never trigger.
        # Now: per-fill capital_at_risk = action='buy'  → fill_price × qty
        #                               = action='sell' → (1-fill_price) × qty
        # Audit-66j: select market_ticker per row (no SQL GROUP BY) so the
        # numerator's ``ticker_filter`` can be applied to the SAME rows in
        # Python before per-day aggregation — keeping numerator and
        # denominator on an identical (allowed-universe, settlement-day) set.
        c.execute(
            "SELECT date(COALESCE(r.settled_ts, f.ts)) AS day, "
            "       f.market_ticker AS market_ticker, "
            "       CASE WHEN f.action = 'sell' "
            "            THEN (1.0 - CAST(f.fill_price AS REAL)) * f.qty "
            "            ELSE CAST(f.fill_price AS REAL) * f.qty END "
            "         AS capital_at_risk "
            "  FROM fills f "
            "  JOIN market_resolutions r ON r.market_ticker = f.market_ticker "
            " WHERE " + " AND ".join(cap_where),
            cap_params,
        )
        notional_rows = c.fetchall()
    if not by_day or not notional_rows:
        return {} if return_weeks else []
    pnl_by_day = {day: float(e["pnl"]) for day, e in by_day.items()}
    cap_by_day: dict[str, float] = {}
    for r in notional_rows:
        if ticker_filter is not None and not ticker_filter(r["market_ticker"]):
            continue
        cap_by_day[r["day"]] = (
            cap_by_day.get(r["day"], 0.0) + float(r["capital_at_risk"] or 0.0)
        )
    by_week_pnl: dict[tuple[int, int], float] = {}
    by_week_cap: dict[tuple[int, int], float] = {}
    for day, pnl in pnl_by_day.items():
        try:
            d = date.fromisoformat(day)
        except (TypeError, ValueError):
            continue
        wk = d.isocalendar()[:2]
        by_week_pnl[wk] = by_week_pnl.get(wk, 0.0) + pnl
        by_week_cap[wk] = by_week_cap.get(wk, 0.0) + cap_by_day.get(day, 0.0)
    weekly = sorted(by_week_pnl.keys())
    out: list[float] = []
    wk_map: dict[tuple[int, int], float] = {}  # audit follow-up #11
    for wk in weekly:
        cap = by_week_cap.get(wk, 0.0) or 1e-9
        weekly_ret = by_week_pnl[wk] / cap
        _v = weekly_ret * 52.0 * 100.0  # → annualised pct
        out.append(_v)
        wk_map[wk] = _v
    return wk_map if return_weeks else out


def _weekly_hit_rates(
    module_id: str, *, weeks: int = 8, mode: Optional[str] = None,
    ticker_filter: Optional[Callable[[str], bool]] = None,
    return_weeks: bool = False,
):
    # Audit-56: mode-aware per-day win/n from the on-the-fly source (see
    # _weekly_sortinos), n-weighted into a per-ISO-week hit rate.
    from src.core.db_rollup import realised_by_day
    cutoff = (datetime.now(timezone.utc).date() - timedelta(weeks=weeks)).isoformat()
    by_day = realised_by_day(
        module_id, mode=mode, since_iso=cutoff, ticker_filter=ticker_filter)
    if not by_day:
        return {} if return_weeks else []
    by_week: dict[tuple[int, int], list[tuple[float, int]]] = {}
    for day, e in by_day.items():
        wk = date.fromisoformat(day).isocalendar()[:2]
        n = int(e["n"])
        if n:
            by_week.setdefault(wk, []).append((e["wins"] / n, n))
    weekly = sorted(by_week.items())
    rates: list[float] = []
    wk_map: dict[tuple[int, int], float] = {}  # audit follow-up #11
    for _wk, entries in weekly:
        total = sum(n for _, n in entries)
        if total == 0:
            continue
        weighted = sum(rate * n for rate, n in entries) / total
        rates.append(weighted)
        wk_map[_wk] = weighted
    return wk_map if return_weeks else rates


# ---- Module-specific checks -----------------------------------------------


def check_lip_mm() -> KillCheck:
    """3 consecutive weeks of negative weekly Sortino in paper.
    Per CLAUDE.md §I — prior version used Sharpe which over-penalises
    upside variance."""
    sortinos = _weekly_sortinos("lip_mm", mode=_module_effective_mode("lip_mm"))
    if len(sortinos) < 3:
        return KillCheck("lip_mm", False, 3, "insufficient data",
                         {"sortinos": sortinos})
    last3 = sortinos[-3:]
    n_neg = sum(1 for s in last3 if s < 0)
    breached = n_neg == 3
    return KillCheck(
        "lip_mm",
        breached=breached,
        distance=3 - n_neg,
        reason=("3 consecutive weeks of negative Sortino" if breached
                else f"{n_neg}/3 negative weeks"),
        snapshot={"last3_sortinos": last3, "all": sortinos},
    )


def check_flb_residual() -> KillCheck:
    """3 consecutive weeks where the per-band weighted hit rate falls
    below the Bürgi/Deng/Whelan (2026) Table 4 expected hit rate.

    Per-band targets (paper_win_rate, from src/strategies/flb_residual.py
    `_FAVORITE_BANDS`):
      [0.70, 0.80) → 0.78
      [0.80, 0.90) → 0.88
      [0.90, 0.95) → 0.95
      [0.95, 0.99) → 0.98

    Uniform 85% (the previous threshold) penalised healthy 70-80¢ band
    activity even when realized hit rate sat at the Bürgi target. The
    weighted floor is computed as the n-weighted average of the per-
    band targets given the current week's per-band fill counts. If we
    don't have per-band data (legacy fills pre-2026-05-06), we fall
    back to a uniform 85% conservative floor.

    Audit-66j: ALL THREE conditions are evaluated over FLB's CURRENT
    allowlisted universe only (``is_allowed_series and not
    is_excluded_series``), mirroring the audit-64 forward-test-gate fix.
    Pre-66j the weekly Sortino / hit-rate / ann-return summed EVERY FLB
    fill, so settlements of the now-excluded audit-58/61 leak series
    (golf / spot-ladders / 3-way soccer / WTA, −$96 of historical
    outliers FLB no longer trades) registered triple-breach weeks and
    could false-auto-disable a strategy that is +$63 / 89% on the
    universe it actually trades today. Judging a strategy on a universe
    it can no longer enter is the wrong kill question.
    """
    # Audit-66j: FLB allowed-universe predicate (Kalshi-scoped, denylist
    # wins) — the single gate FLB's live order path enforces, reused here
    # so the kill decision matches the trade decision.
    from src.strategies.flb_config import (
        is_allowed_series as _is_allowed, is_excluded_series as _is_excluded,
    )

    def _flb_allowed(ticker: str) -> bool:
        return bool(ticker) and _is_allowed(ticker) and not _is_excluded(ticker)

    _flb_mode = _module_effective_mode("flb_residual")
    # Audit follow-up #11: fetch all three settled-metric series WEEK-KEYED
    # (return_weeks=True) and align on ISO WEEK, not list position.
    # _weekly_hit_rates drops zero-fill weeks while Sortino/ann-return are
    # computed from a settlement-day axis and the per-band target from a
    # separate all-fills query — so a position-zip could compare DIFFERENT
    # weeks across the four AND-conditions of the triple-breach. Intersecting
    # on weeks present in all three series guarantees the AND compares the
    # same week. (Risk direction was a missed/delayed kill, not a spurious
    # one; this makes the consecutive-week semantics exact.)
    rates_w = _weekly_hit_rates(
        "flb_residual", mode=_flb_mode, ticker_filter=_flb_allowed,
        return_weeks=True)
    sortinos_w = _weekly_sortinos(
        "flb_residual", mode=_flb_mode, ticker_filter=_flb_allowed,
        return_weeks=True)
    ann_w = _weekly_ann_return_on_locked_capital(
        "flb_residual", mode=_flb_mode, ticker_filter=_flb_allowed,
        return_weeks=True)
    common_weeks = sorted(set(rates_w) & set(sortinos_w) & set(ann_w))
    if len(common_weeks) < 3:
        return KillCheck(
            "flb_residual", False, 3, "insufficient data",
            {"rates": list(rates_w.values()),
             "sortinos": list(sortinos_w.values()),
             "ann_returns": list(ann_w.values())},
        )

    # Compute the per-week target floor from actual per-band fill counts.
    cutoff = (datetime.now(timezone.utc).date() - timedelta(weeks=8)).isoformat()
    # Single source of truth for per-band targets — see flb_config.BAND_TARGETS
    from src.strategies.flb_config import BAND_TARGETS
    weekly_targets: dict[tuple[int, int], float] = {}
    try:
        with cursor() as c:
            c.execute(
                """SELECT f.ts, f.fill_price, f.market_ticker
                     FROM fills f
                    WHERE f.module_id = 'flb_residual' AND f.ts >= ?
                    ORDER BY f.ts""",
                (cutoff,),
            )
            rows = c.fetchall()
        # Bin by ISO week and compute the n-weighted target per week.
        # Audit-66j: same allowed-universe filter as the hit-rate series so
        # the per-week TARGET floor is computed from the SAME fills the
        # realized hit rate is — a band mix from now-excluded series can't
        # skew the threshold against the current universe.
        per_week_bands: dict[tuple[int, int], list[float]] = {}
        for r in rows:
            try:
                if not _flb_allowed(r["market_ticker"]):
                    continue
                d = datetime.fromisoformat(r["ts"].replace("Z", "+00:00")).date()
                price = float(r["fill_price"])
            except (TypeError, ValueError):
                continue
            wk = d.isocalendar()[:2]
            for lo, hi, tgt in BAND_TARGETS:
                if lo <= price < hi:
                    per_week_bands.setdefault(wk, []).append(tgt)
                    break
        for wk, targets in per_week_bands.items():
            if targets:
                weekly_targets[wk] = sum(targets) / len(targets)
    except Exception:
        pass

    # Take the 3 most-recent COMMON weeks and read every metric at that exact
    # week (per-band target falls back to the uniform 85% floor for a week
    # without per-band data). This is the audit follow-up #11 alignment.
    last3_weeks = common_weeks[-3:]
    last3 = [rates_w[wk] for wk in last3_weeks]
    last3_s = [sortinos_w[wk] for wk in last3_weeks]
    last3_a = [ann_w[wk] for wk in last3_weeks]
    have_all_targets = all(wk in weekly_targets for wk in last3_weeks)
    last3_targets = [weekly_targets.get(wk, 0.85) for wk in last3_weeks]
    if have_all_targets:
        target_label = (
            f"per-band weighted [{', '.join(f'{t:.2%}' for t in last3_targets)}]"
        )
    else:
        target_label = "uniform 85% (fallback)"
    threshold_used = sum(last3_targets) / len(last3_targets)

    # Per CLAUDE.md §I, the FLB kill criterion requires ALL THREE conditions
    # to be true for 3 consecutive weeks — now compared week-aligned.
    rates = last3  # back-compat name used in the snapshot below
    n_breach = sum(
        1 for rate, tgt, sor, ann in zip(last3, last3_targets, last3_s, last3_a)
        if (rate < tgt and sor < 0 and ann < 1.0)
    )
    breached = n_breach == 3
    return KillCheck(
        "flb_residual",
        breached=breached,
        distance=3 - n_breach,
        reason=(
            f"3 consecutive weeks: hit_rate < {target_label} AND "
            "Sortino < 0 AND ann_ret < 1%"
            if breached
            else f"{n_breach}/3 triple-breach weeks"
        ),
        snapshot={
            "last3_rates": last3,
            "last3_targets": last3_targets,
            "last3_sortinos": last3_s,
            "last3_ann_returns": last3_a,
            "threshold_used": threshold_used,
            "all_rates": rates,
        },
    )


# Audit-64: check_triangular_arb removed — triangular_arb (Module 11)
# deleted (0 signals ever; Σ yes_ask < 1 structurally never holds on
# Kalshi). No kill criterion needed for a non-existent module.


def check_weather_ensemble() -> KillCheck:
    """Module 12 (weather_ensemble). Audit-50.

    Same shape as lip_mm: 3 consecutive weeks of NEGATIVE WEEKLY
    SORTINO. Hit-rate is NOT a reliable kill metric for weather because
    the strategy trades probabilistic-edge markets (60% true → market
    at 50% = take YES) where 40% of fills will lose by construction —
    the value is in CLV/ROI, not hit rate. Sortino captures the
    downside-weighted PnL story directly.

    Sortino floor mirrors lip_mm because both strategies have similar
    cash-flow shapes (high frequency, modest per-trade edge). If a
    different threshold makes sense after we have ≥30 settled paper
    fills, the calibration moves here.
    """
    sortinos = _weekly_sortinos(
        "weather_ensemble", mode=_module_effective_mode("weather_ensemble"))
    if len(sortinos) < 3:
        return KillCheck(
            "weather_ensemble", False, 3, "insufficient data",
            {"sortinos": sortinos},
        )
    last3 = sortinos[-3:]
    n_neg = sum(1 for s in last3 if s < 0)
    breached = n_neg == 3
    return KillCheck(
        "weather_ensemble",
        breached=breached,
        distance=3 - n_neg,
        reason=("3 consecutive weeks of negative Sortino" if breached
                else f"{n_neg}/3 negative weeks"),
        snapshot={"last3_sortinos": last3, "all": sortinos},
    )


CHECKS = {
    "lip_mm": check_lip_mm,
    "flb_residual": check_flb_residual,
    "weather_ensemble": check_weather_ensemble,
}


def run_all_checks() -> list[KillCheck]:
    return [fn() for fn in CHECKS.values()]


# ---- Auto-disable wiring (audit P0-4 / kill criteria evaluator) ----
#
# Pre-fix: run_all_checks() returned KillCheck objects but nothing in
# the codebase consumed them. CLAUDE.md §I promised "auto-disabled at
# the next runner restart" — that wiring did not exist. Modules
# breached and kept trading.
#
# Fix: persist disabled-module state in a small JSON file at
# logs/disabled_modules.json (one source of truth), and the runner
# reads it at startup to skip strategy instantiation. The supervisor's
# daily checker writes it.
#
# JSON file is preferred over a DB table because (a) it's read at
# runner cold-start before DB connection is established and (b) it's
# trivially auditable / editable by the operator.

import json as _json
from pathlib import Path as _Path

DISABLED_MODULES_PATH: _Path = (
    _Path(__file__).resolve().parents[2] / "logs" / "disabled_modules.json"
)
"""JSON: {"disabled": [{"module_id": str, "reason": str, "since_iso": str}, ...]}"""


def load_disabled_modules() -> dict[str, dict]:
    """Returns {module_id: {reason, since_iso}}.

    Audit-21 P4 / edge P0-12: pre-fix this returned empty dict on
    corruption (fail-OPEN — re-enabled previously-disabled modules).
    A truncated/invalid JSON file then re-enabled every breached
    strategy until the next supervisor daily check (24h), during which
    the broken strategy could run and lose more capital.

    Now: fail-CLOSED. Raise SystemExit on parse failure so the runner
    refuses to start until the operator restores from a backup or
    deletes the corrupt file deliberately. A missing file is fine
    (first run / fresh install) — that's still empty.
    """
    if not DISABLED_MODULES_PATH.exists():
        return {}
    try:
        text = DISABLED_MODULES_PATH.read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(
            f"disabled_modules.json could not be read ({exc}). "
            f"Refusing to start — fix file permissions or delete "
            f"the file (will reset to no-modules-disabled)."
        )
    try:
        data = _json.loads(text)
    except _json.JSONDecodeError as exc:
        raise SystemExit(
            f"disabled_modules.json is corrupt ({exc}) at "
            f"{DISABLED_MODULES_PATH}. Refusing to start — modules "
            f"that breached kill criteria might re-enable themselves "
            f"silently otherwise. Restore from backups/<date>/logs/ or "
            f"manually rewrite as: '{{\"disabled\":[]}}' "
            f"if you intend to clear all disabled modules."
        )
    out: dict[str, dict] = {}
    for entry in (data.get("disabled") or []):
        mid = entry.get("module_id")
        if mid:
            out[str(mid)] = {
                "reason": entry.get("reason", ""),
                "since_iso": entry.get("since_iso", ""),
                # Audit-59 B4: explicit provenance. "operator" = manual
                # `pmq disable-module`; "kill_criterion" = auto-disable on
                # a breach. Legacy records (pre-B4) have no field → "" and
                # readiness falls back to its reason-keyword heuristic.
                "source": entry.get("source", ""),
            }
    return out


def disable_module(
    module_id: str, *, reason: str, source: str = "operator",
) -> None:
    """Mark a module disabled. Idempotent — re-disabling preserves
    the original since_iso so the operator can see how long it's been
    out. Atomic-write via temp+rename so a half-write can't corrupt
    the file.

    Audit-59 B4: ``source`` records provenance explicitly —
    "operator" (manual `pmq disable-module`, the default) vs
    "kill_criterion" (auto-disable on a breach). Readiness uses this to
    decide whether a disabled module BLOCKS live promotion (kill-criterion
    disables are a warning sign; operator disables are normal workflow),
    replacing the brittle reason-keyword heuristic.
    """
    current = load_disabled_modules()
    if module_id not in current:
        current[module_id] = {
            "reason": reason,
            "since_iso": datetime.now(timezone.utc).isoformat(),
            "source": source,
        }
        _write_disabled(current)
        logger.warning(
            "module_disabled",
            extra={"module_id": module_id, "reason": reason, "source": source},
        )


def enable_module(module_id: str) -> None:
    """Manually re-enable a module. Operator action — kill criteria
    don't re-enable on their own. Logged in notes/decisions.md per
    CLAUDE.md §I weekly-review cadence."""
    current = load_disabled_modules()
    if module_id in current:
        del current[module_id]
        _write_disabled(current)
        logger.info("module_enabled", extra={"module_id": module_id})


def _write_disabled(current: dict[str, dict]) -> None:
    DISABLED_MODULES_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "disabled": [
            {"module_id": mid, **data}
            for mid, data in sorted(current.items())
        ]
    }
    tmp = DISABLED_MODULES_PATH.with_suffix(".tmp")
    tmp.write_text(_json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(DISABLED_MODULES_PATH)


def evaluate_and_apply() -> list[KillCheck]:
    """Run all checks and disable any breached module that isn't
    already disabled. Returns the list of checks for caller logging.

    Wired from src/live/supervisor._daily_snapshot — runs once a day.
    Operators can also invoke via `pmq killcheck` if added.

    POLICY (audit-56b): this auto-disables a breached module regardless of
    mode — INCLUDING a paper-override module mid-forward-test. That is
    intended: a strategy with 3 consecutive negative-Sortino weeks (or the
    FLB triple-breach) is FAILING its forward test, so halting it is the
    correct outcome rather than burning more paper cycles. It is also
    recoverable and non-silent — the supervisor raises a CRITICAL alert on
    breach and the operator re-enables with `pmq enable-module <id>` if the
    dip was transient. Note (audit-56) the checks read each module's
    EFFECTIVE-mode fills, so a paper module is judged on its paper activity.
    """
    checks = run_all_checks()
    for check in checks:
        if check.breached:
            disable_module(
                check.module_id, reason=check.reason,
                source="kill_criterion",
            )
    return checks


__all__ = [
    "KillCheck",
    "check_lip_mm",
    "check_flb_residual",
    "check_weather_ensemble",
    "run_all_checks",
    "evaluate_and_apply",
    "load_disabled_modules",
    "disable_module",
    "enable_module",
    "DISABLED_MODULES_PATH",
    "CHECKS",
]
