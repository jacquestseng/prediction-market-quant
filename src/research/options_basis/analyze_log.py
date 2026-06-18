"""Analyze the options-basis divergence log -> WS-C2 GO/NO-GO read.

Reads data/options_basis/divergence_log.jsonl (written by basis_monitor) and
computes the three GO/NO-GO signals from the recipe:

  (a) MAGNITUDE — on the near-ATM band, is |gap| regularly above maker cost?
  (b) DIRECTION (lead-lag) — after a gap opens at t, does the KALSHI mid move
      TOWARD the options prob by t+1 (mean-reversion => options lead => fade-able)
      or does the options prob move toward Kalshi (binary leads => toxic)?
  (c) is left to a settlement join (needs resolutions) — reported as TODO here.

DIRECTION is the load-bearing test (invariant to a static IV-horizon bias). It
needs >=2 snapshots of the SAME strike over time; with one snapshot only (a) is
available. READ-ONLY.

Run: python -m src.research.options_basis.analyze_log [--near 0.15] [--cost 0.02]
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path

from src.research.options_basis.basis_monitor import LOG_PATH


def load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def analyze(snaps: list[dict], near: float = 0.15, cost: float = 0.02) -> dict:
    """near: |kalshi_mid-0.5| <= near defines the near-ATM band (skew-robust).
    cost: maker cost proxy (half-spread + adverse selection) for the edge bar."""
    # filter to usable snapshots (valid options anchor + small stale-spot divergence)
    usable = [s for s in snaps if s.get("spot_atm_divergence") is None
              or abs(s["spot_atm_divergence"]) <= 30]
    stale = len(snaps) - len(usable)

    # (a) magnitude on near-ATM strikes
    near_gaps: list[float] = []
    for s in usable:
        for r in s["rows"]:
            op = r.get("options_prob")
            if op is None or (isinstance(op, float) and op != op):
                continue
            if abs(r["kalshi_mid"] - 0.5) <= near:
                near_gaps.append(abs(r["gap"]))
    mag = {
        "n_near_atm_obs": len(near_gaps),
        "median_abs_gap": round(statistics.median(near_gaps), 4) if near_gaps else None,
        "p90_abs_gap": round(sorted(near_gaps)[int(0.9 * len(near_gaps)) - 1], 4) if near_gaps else None,
        "frac_above_cost": round(sum(g > cost for g in near_gaps) / len(near_gaps), 3) if near_gaps else None,
    }

    # (b) lead-lag: per (event,strike) series ordered by ts, does kalshi move toward options?
    by_key: dict[tuple, list[dict]] = defaultdict(list)
    for s in usable:
        for r in s["rows"]:
            op = r.get("options_prob")
            if op is None or (isinstance(op, float) and op != op):
                continue
            by_key[(s["event_ticker"], r["strike"])].append(
                {"ts": s["ts"], "k": r["kalshi_mid"], "o": op, "gap": r["gap"]})
    toward, away, n_pairs = 0, 0, 0
    for key, seq in by_key.items():
        seq.sort(key=lambda x: x["ts"])
        for prev, cur in zip(seq, seq[1:]):
            dk = cur["k"] - prev["k"]            # how Kalshi moved
            # prev gap = kalshi - options; if gap>0 Kalshi rich, "toward options" = Kalshi falls
            if abs(prev["gap"]) < 1e-9 or abs(dk) < 1e-9:
                continue
            n_pairs += 1
            moved_toward = (prev["gap"] > 0 and dk < 0) or (prev["gap"] < 0 and dk > 0)
            toward += moved_toward
            away += not moved_toward
    direction = {
        "n_transitions": n_pairs,
        "kalshi_moved_toward_options": toward,
        "kalshi_moved_away": away,
        "toward_frac": round(toward / n_pairs, 3) if n_pairs else None,
        "note": "toward_frac > ~0.6 => options LEAD (fade-able); ~0.5 => no lead; "
                "<0.4 => binary leads (toxic). Needs many transitions to trust.",
    }
    return {"n_snapshots": len(snaps), "usable": len(usable), "stale_skipped": stale,
            "magnitude": mag, "direction": direction}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--near", type=float, default=0.15)
    ap.add_argument("--cost", type=float, default=0.02)
    ap.add_argument("--path", default=str(LOG_PATH))
    args = ap.parse_args()
    snaps = load(Path(args.path))
    if not snaps:
        print(f"no log at {args.path} — run basis_monitor at RTH first.")
        return
    res = analyze(snaps, near=args.near, cost=args.cost)
    print(json.dumps(res, indent=2))
    m, d = res["magnitude"], res["direction"]
    print("\nVERDICT INPUTS:")
    print(f"  (a) magnitude: median |gap|={m['median_abs_gap']} vs cost {args.cost}; "
          f"{(m['frac_above_cost'] or 0)*100:.0f}% of near-ATM obs beat cost")
    if d["n_transitions"]:
        print(f"  (b) direction: Kalshi moved toward options {d['toward_frac']} of "
              f"{d['n_transitions']} transitions ({d['note'].split('=>')[0].strip()})")
    else:
        print("  (b) direction: need >=2 timed snapshots of the same strike (run monitor repeatedly)")
    print("  (c) settlement CLV: TODO — join to market_resolutions once events settle")


if __name__ == "__main__":
    main()
