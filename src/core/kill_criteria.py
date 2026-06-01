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
- cme_macro: 5 consecutive misses on FOMC outcome after CME-Kalshi
  gap > 5¢. (Discrete events; statistical metrics are noise-
  dominated at small N — keep as-is.)

Hit-rate floor of 85% is per-band weighted, refined from the brief's
flat 90% — Bürgi paper expects 78% at the 70-80¢ band so a uniform
90% would auto-disable healthy long-tail trading.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional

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
) -> list[float]:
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
    by_day = realised_by_day(module_id, mode=mode, since_iso=cutoff)
    if not by_day:
        return []
    import math
    by_week: dict[tuple[int, int], list[float]] = {}
    for day, e in by_day.items():
        wk = date.fromisoformat(day).isocalendar()[:2]  # (year, week)
        by_week.setdefault(wk, []).append(float(e["pnl"]))
    weekly = sorted(by_week.items())
    sortinos: list[float] = []
    for _, vals in weekly:
        if len(vals) < 2:
            sortinos.append(0.0)
            continue
        m = sum(vals) / len(vals)
        downside = [v for v in vals if v < 0]
        if not downside:
            # No losing days in this week: cap at a large positive
            # number rather than infinity. Sign matches mean.
            sortinos.append(10.0 if m > 0 else 0.0 if m == 0 else -10.0)
            continue
        # Lower-partial-moment denominator: stdev of negative-only days
        # vs zero (not vs the mean) per the standard Sortino formula.
        dvar = sum(v * v for v in downside) / len(downside)
        dstd = math.sqrt(dvar) or 1e-9
        sortinos.append((m / dstd) * math.sqrt(252))
    return sortinos


# Backwards-compat shim — older imports still call _weekly_sharpes.
# Returns the Sortino series since that is what the kill checks
# actually require (CLAUDE.md §I).
_weekly_sharpes = _weekly_sortinos


def sortino_trend(
    module_id: str, *, weeks: int = 4, mode: Optional[str] = None,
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
    sortinos = _weekly_sortinos(module_id, weeks=weeks, mode=mode)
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
) -> list[float]:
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
    by_day = realised_by_day(module_id, mode=mode, since_iso=cutoff)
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
        c.execute(
            "SELECT date(COALESCE(r.settled_ts, f.ts)) AS day, "
            "       SUM(CASE WHEN f.action = 'sell' "
            "                THEN (1.0 - CAST(f.fill_price AS REAL)) * f.qty "
            "                ELSE CAST(f.fill_price AS REAL) * f.qty END) "
            "         AS capital_at_risk "
            "  FROM fills f "
            "  JOIN market_resolutions r ON r.market_ticker = f.market_ticker "
            " WHERE " + " AND ".join(cap_where) + " "
            " GROUP BY day",
            cap_params,
        )
        notional_rows = c.fetchall()
    if not by_day or not notional_rows:
        return []
    pnl_by_day = {day: float(e["pnl"]) for day, e in by_day.items()}
    cap_by_day = {r["day"]: float(r["capital_at_risk"] or 0.0)
                  for r in notional_rows}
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
    for wk in weekly:
        cap = by_week_cap.get(wk, 0.0) or 1e-9
        weekly_ret = by_week_pnl[wk] / cap
        out.append(weekly_ret * 52.0 * 100.0)  # → annualised pct
    return out


def _weekly_hit_rates(
    module_id: str, *, weeks: int = 8, mode: Optional[str] = None,
) -> list[float]:
    # Audit-56: mode-aware per-day win/n from the on-the-fly source (see
    # _weekly_sortinos), n-weighted into a per-ISO-week hit rate.
    from src.core.db_rollup import realised_by_day
    cutoff = (datetime.now(timezone.utc).date() - timedelta(weeks=weeks)).isoformat()
    by_day = realised_by_day(module_id, mode=mode, since_iso=cutoff)
    if not by_day:
        return []
    by_week: dict[tuple[int, int], list[tuple[float, int]]] = {}
    for day, e in by_day.items():
        wk = date.fromisoformat(day).isocalendar()[:2]
        n = int(e["n"])
        if n:
            by_week.setdefault(wk, []).append((e["wins"] / n, n))
    weekly = sorted(by_week.items())
    rates: list[float] = []
    for _, entries in weekly:
        total = sum(n for _, n in entries)
        if total == 0:
            continue
        weighted = sum(rate * n for rate, n in entries) / total
        rates.append(weighted)
    return rates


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
    """
    _flb_mode = _module_effective_mode("flb_residual")
    rates = _weekly_hit_rates("flb_residual", mode=_flb_mode)
    if len(rates) < 3:
        return KillCheck("flb_residual", False, 3, "insufficient data", {"rates": rates})

    # Compute the per-week target floor from actual per-band fill counts.
    cutoff = (datetime.now(timezone.utc).date() - timedelta(weeks=8)).isoformat()
    # Single source of truth for per-band targets — see flb_config.BAND_TARGETS
    from src.strategies.flb_config import BAND_TARGETS
    weekly_targets: dict[tuple[int, int], float] = {}
    try:
        with cursor() as c:
            c.execute(
                """SELECT f.ts, f.fill_price
                     FROM fills f
                    WHERE f.module_id = 'flb_residual' AND f.ts >= ?
                    ORDER BY f.ts""",
                (cutoff,),
            )
            rows = c.fetchall()
        # Bin by ISO week and compute the n-weighted target per week.
        per_week_bands: dict[tuple[int, int], list[float]] = {}
        for r in rows:
            try:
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

    last3 = rates[-3:]
    # Pull the matching weekly targets in order
    weekly = sorted(weekly_targets.items())
    last3_targets = [t for _, t in weekly[-3:]] if weekly else []
    if len(last3_targets) < 3:
        # Fallback: uniform 85% (legacy behaviour)
        last3_targets = [0.85] * 3
        target_label = "uniform 85%"
    else:
        target_label = (
            f"per-band weighted [{', '.join(f'{t:.2%}' for t in last3_targets)}]"
        )
    threshold_used = sum(last3_targets) / len(last3_targets)

    # Per CLAUDE.md §I, the FLB kill criterion requires ALL THREE
    # conditions to be true for 3 consecutive weeks — hit-rate alone
    # is too sensitive to small-N weeks. Weekly Sortino and weekly
    # ann-return-on-locked-capital are computed mode-aware from fills via
    # realised_by_day (audit-56); fall back to "insufficient" if either
    # series is short.
    sortinos = _weekly_sortinos("flb_residual", mode=_flb_mode)
    ann_returns = _weekly_ann_return_on_locked_capital("flb_residual", mode=_flb_mode)
    if len(sortinos) < 3 or len(ann_returns) < 3:
        return KillCheck(
            "flb_residual", False, 3,
            "insufficient data for sortino/ann-return condition",
            {"rates": rates, "sortinos": sortinos, "ann_returns": ann_returns},
        )
    last3_s = sortinos[-3:]
    last3_a = ann_returns[-3:]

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


def check_cme_macro() -> KillCheck:
    """5 consecutive FOMC misses with gap > 5¢."""
    # Simplified for v1: pull recent reconciliation rows. A full impl
    # would join FOMC outcomes against /portfolio/fills.
    with cursor() as c:
        c.execute(
            """SELECT * FROM reconciliation
                  WHERE source = 'cme_fomc_outcome'
                  ORDER BY id DESC LIMIT 5"""
        )
        rows = c.fetchall()
    if len(rows) < 5:
        return KillCheck("cme_macro", False, 5, "insufficient FOMC outcomes", {"rows": len(rows)})
    n_miss = sum(1 for r in rows if (r["note"] or "").startswith("miss"))
    breached = n_miss == 5
    return KillCheck(
        "cme_macro",
        breached=breached,
        distance=5 - n_miss,
        reason=(f"5 consecutive FOMC misses" if breached else f"{n_miss}/5 misses"),
        snapshot={"recent_rows": [dict(r) for r in rows]},
    )


def check_triangular_arb() -> KillCheck:
    """Module 11 (triangular_arb). Audit-25.

    Same triple-condition shape as FLB residual:
    3 consecutive weeks where ALL of
      (a) weekly hit_rate < 80%
      (b) weekly Sortino < 0
      (c) ann_return_on_locked_capital_pct < 1%
    must hold for breach.

    Hit-rate floor at 80% — slightly more permissive than FLB's
    85% because basket trades have asymmetric outcomes (each leg
    independently wins/loses; basket "hit" only requires ANY leg
    to settle YES, which structurally inflates hit rate on K≥3
    baskets). 80% leaves headroom for genuine variance without
    masking calibration drift.

    Capital-lockup return floor (1%/week) matches FLB —
    multi-outcome events span weeks-to-months so the lockup
    cost is comparable.
    """
    _tri_mode = _module_effective_mode("triangular_arb")
    rates = _weekly_hit_rates("triangular_arb", mode=_tri_mode)
    sortinos = _weekly_sortinos("triangular_arb", mode=_tri_mode)
    ann_returns = _weekly_ann_return_on_locked_capital("triangular_arb", mode=_tri_mode)
    if (
        len(rates) < 3 or len(sortinos) < 3 or len(ann_returns) < 3
    ):
        return KillCheck(
            "triangular_arb", False, 3, "insufficient data",
            {"rates": rates, "sortinos": sortinos,
             "ann_returns": ann_returns},
        )
    last3_r = rates[-3:]
    last3_s = sortinos[-3:]
    last3_a = ann_returns[-3:]
    n_breach = sum(
        1 for r, s, a in zip(last3_r, last3_s, last3_a)
        if (r < 0.80 and s < 0 and a < 1.0)
    )
    breached = n_breach == 3
    return KillCheck(
        "triangular_arb",
        breached=breached,
        distance=3 - n_breach,
        reason=(
            "3 consecutive weeks: hit<80% AND Sortino<0 AND ann_ret<1%"
            if breached
            else f"{n_breach}/3 triple-breach weeks"
        ),
        snapshot={
            "last3_rates": last3_r,
            "last3_sortinos": last3_s,
            "last3_ann_returns": last3_a,
        },
    )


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
    "cme_macro": check_cme_macro,
    "triangular_arb": check_triangular_arb,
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
    "check_cme_macro",
    "check_triangular_arb",
    "check_weather_ensemble",
    "run_all_checks",
    "evaluate_and_apply",
    "load_disabled_modules",
    "disable_module",
    "enable_module",
    "DISABLED_MODULES_PATH",
    "CHECKS",
]
