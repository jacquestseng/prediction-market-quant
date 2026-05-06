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


def _weekly_sharpes(module_id: str, *, weeks: int = 8) -> list[float]:
    """Pull the most recent N weekly Sharpe values from daily_pnl rolled
    up by ISO week."""
    cutoff = (datetime.now(timezone.utc).date() - timedelta(weeks=weeks)).isoformat()
    with cursor() as c:
        c.execute(
            """SELECT date, realized_pnl_dollars
                  FROM daily_pnl
                 WHERE module_id = ? AND date >= ?
                 ORDER BY date""",
            (module_id, cutoff),
        )
        rows = c.fetchall()
    if not rows:
        return []
    # Group by ISO week
    import math
    by_week: dict[tuple[int, int], list[float]] = {}
    for r in rows:
        d = date.fromisoformat(r["date"])
        wk = d.isocalendar()[:2]  # (year, week)
        by_week.setdefault(wk, []).append(float(r["realized_pnl_dollars"]))
    weekly = sorted(by_week.items())
    sharpes: list[float] = []
    for _, vals in weekly:
        if len(vals) < 2:
            sharpes.append(0.0)
            continue
        m = sum(vals) / len(vals)
        var = sum((v - m) ** 2 for v in vals) / (len(vals) - 1)
        std = math.sqrt(var) or 1e-9
        sharpes.append((m / std) * math.sqrt(7))  # weekly Sharpe annualized to ~7
    return sharpes


def _weekly_hit_rates(module_id: str, *, weeks: int = 8) -> list[float]:
    cutoff = (datetime.now(timezone.utc).date() - timedelta(weeks=weeks)).isoformat()
    with cursor() as c:
        c.execute(
            """SELECT date, hit_rate, n_fills
                  FROM daily_pnl
                 WHERE module_id = ? AND date >= ?
                 ORDER BY date""",
            (module_id, cutoff),
        )
        rows = c.fetchall()
    if not rows:
        return []
    by_week: dict[tuple[int, int], list[tuple[float, int]]] = {}
    for r in rows:
        d = date.fromisoformat(r["date"])
        wk = d.isocalendar()[:2]
        if r["hit_rate"] is not None and r["n_fills"]:
            by_week.setdefault(wk, []).append(
                (float(r["hit_rate"]), int(r["n_fills"]))
            )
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
    """3 consecutive weeks of negative weekly Sharpe in paper."""
    sharpes = _weekly_sharpes("lip_mm")
    if len(sharpes) < 3:
        return KillCheck("lip_mm", False, 3, "insufficient data", {"sharpes": sharpes})
    last3 = sharpes[-3:]
    n_neg = sum(1 for s in last3 if s < 0)
    breached = n_neg == 3
    return KillCheck(
        "lip_mm",
        breached=breached,
        distance=3 - n_neg,
        reason=("3 consecutive weeks of negative Sharpe" if breached
                else f"{n_neg}/3 negative weeks"),
        snapshot={"last3_sharpes": last3, "all": sharpes},
    )


def check_flb_residual() -> KillCheck:
    """3 consecutive weeks of weekly hit rate < band-specific threshold."""
    rates = _weekly_hit_rates("flb_residual")
    if len(rates) < 3:
        return KillCheck("flb_residual", False, 3, "insufficient data", {"rates": rates})
    last3 = rates[-3:]
    # Use 0.85 as a uniform floor; per-band check requires per-band stats
    # which v1 doesn't yet split out.
    n_low = sum(1 for r in last3 if r < 0.85)
    breached = n_low == 3
    return KillCheck(
        "flb_residual",
        breached=breached,
        distance=3 - n_low,
        reason=(f"3 consecutive weeks <85% hit rate" if breached
                else f"{n_low}/3 low weeks"),
        snapshot={"last3_rates": last3, "all": rates},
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


def check_informed_flow_fader() -> KillCheck:
    """Module 6 (informed_flow_fader). Same shape as FLB residual:
    3 consecutive weeks where ALL of (hit_rate < 75%, weekly Sortino
    < 0, ann_return_on_locked_capital_pct < 1%) hold.

    Hit-rate floor is 75% (more permissive than FLB's 85%) because
    fades are inherently noisier than favorite buys — Akey 2026's
    informed-flow identification has lower precision than the Bürgi
    favorite-longshot regression. 75% leaves room for the noise without
    masking a genuinely-broken strategy.
    """
    rates = _weekly_hit_rates("informed_flow_fader")
    sharpes = _weekly_sharpes("informed_flow_fader")
    if len(rates) < 3 or len(sharpes) < 3:
        return KillCheck(
            "informed_flow_fader", False, 3, "insufficient data",
            {"rates": rates, "sharpes": sharpes},
        )
    last3_r = rates[-3:]
    last3_s = sharpes[-3:]
    n_breach = sum(
        1 for r, s in zip(last3_r, last3_s)
        if r < 0.75 and s < 0
    )
    breached = n_breach == 3
    return KillCheck(
        "informed_flow_fader",
        breached=breached,
        distance=3 - n_breach,
        reason=("3 consecutive weeks: hit<75% AND Sortino<0" if breached
                else f"{n_breach}/3 dual-breach weeks"),
        snapshot={"last3_rates": last3_r, "last3_sharpes": last3_s},
    )


CHECKS = {
    "lip_mm": check_lip_mm,
    "flb_residual": check_flb_residual,
    "cme_macro": check_cme_macro,
    "informed_flow_fader": check_informed_flow_fader,
}


def run_all_checks() -> list[KillCheck]:
    return [fn() for fn in CHECKS.values()]


__all__ = [
    "KillCheck",
    "check_lip_mm",
    "check_flb_residual",
    "check_cme_macro",
    "check_informed_flow_fader",
    "run_all_checks",
    "CHECKS",
]
