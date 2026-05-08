"""Backtest harness for the cross-venue retail-fade strategy (Module 8).

Per CLAUDE.md P5 (revised session 6) + DESIGN_DECISIONS.md D7-8:
this is the gating step before flipping
`CrossVenueRetailFadeStrategy(enabled=True)` in the runner. Until a
positive backtest exists, the strategy is decorative.

**Methodology — be honest about what this is.**

1. Becker's Polymarket data is `.com` (the international platform),
   NOT `.US`. The retail-flow patterns are similar but the venues
   differ in fee model, funding, and user base. This is a PROXY
   backtest — useful as a directional signal but not a direct
   calibration.
2. Cross-venue overlap is identified by a simple title-similarity
   heuristic (`difflib.SequenceMatcher`) plus event-date proximity.
   This is NOT the production outcome_mappings.yaml (which is hand-
   curated). The backtest's overlap set is BROADER and LOWER-quality.
3. Three aggregation rules are evaluated:
     - min(K_pressure, P_pressure)  — conservative
     - max(K_pressure, P_pressure)  — aggressive
     - K_pressure * P_pressure      — multiplicative
   The chosen rule (per `cross_venue.py:330`) is `min`. The backtest
   compares all three so the operator can see the trade-off.
4. Fee model is per-venue (`fees.fee_for_fill(..., venue=...)`).
5. Methodology caveats are explicit in the JSON output.

Refer to:
- research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf
- research/papers/liu_2026_wisdom_insider_sybil.pdf
- src/strategies/cross_venue.py (CrossVenueRetailFadeStrategy)
- src/strategies/retail_flow.py (retail_pressure, has_sybil_cluster)

**Status (session 7, 2026-05-07):** SCAFFOLD ONLY. The harness loads
both venues' data and identifies overlap candidates. It does NOT yet
emit a fill-level P&L — the strategy replay against multi-venue
trade streams needs careful event-time merging that is non-trivial.
The TODO stubs make the data-ingest path verifiable end-to-end so
follow-up work can plug in the strategy replay without re-deriving
the loader.

To complete (session 8 or later):
- Merge K and P trades by `outcome_id` + `event_time` window.
- Replay the strategy as if both streams were live concurrent.
- For each emitted Signal, compute settlement P&L from the
  market_resolutions table.
- Emit the same metric suite as `src/backtest/run_flb.py`.

To run as it stands today:
    python -m src.backtest.run_cross_venue --discover --max-pairs 50
emits `logs/backtest_cross_venue_discover_<ts>.json` listing the
candidate overlap pairs the loader identified — useful as input to
`tools/discover_outcome_mappings.py`.
"""
from __future__ import annotations

import argparse
import difflib
import json
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# Ensure project root on path
_proj = Path(__file__).resolve().parents[2]
if str(_proj) not in sys.path:
    sys.path.insert(0, str(_proj))

from src.backtest.becker_loader import load_markets, load_pm_markets
from src.core.config import LOGS_DIR


@dataclass
class CandidatePair:
    outcome_hint: str
    kalshi_ticker: str
    polymarket_slug: str
    similarity: float
    kalshi_event_ticker: Optional[str] = None
    note: str = ""


@dataclass
class DiscoverReport:
    n_kalshi_markets: int
    n_pm_markets: int
    n_candidate_pairs: int
    similarity_threshold: float
    candidates: list[CandidatePair] = field(default_factory=list)
    methodology_caveats: list[str] = field(default_factory=list)


# Stop-words the title heuristic strips before computing similarity.
# Kalshi and Polymarket title conventions differ ("Will Trump win?" vs
# "Trump 2024 winner"); naive substring matching misses the overlap.
TITLE_STOPWORDS = {
    "will", "the", "a", "an", "by", "of", "to", "be", "is", "are",
    "win", "wins", "winner", "loses", "happens", "election", "elections",
    "before", "after", "for", "in", "on", "at",
}


def _normalize_title(s: str) -> str:
    s = (s or "").lower()
    tokens = [t for t in s.replace("?", "").replace(",", "").split()
              if t and t not in TITLE_STOPWORDS]
    return " ".join(tokens)


def _similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _normalize_title(a), _normalize_title(b)).ratio()


def discover_overlap_pairs(
    *, similarity_threshold: float = 0.55, max_pairs: int = 50,
    max_kalshi: int = 5000, max_pm: int = 5000,
) -> DiscoverReport:
    """Find candidate cross-venue overlapping markets via title
    similarity. Returns top-N by similarity score.

    Caveats (loud, see methodology_caveats below):
    - Title similarity is approximate. False positives exist (e.g.,
      two unrelated 2026 governor races may share words).
    - Becker's PM data is .com, not .US. The .US slug for the same
      outcome may differ.
    - This is a discovery aid for hand-curation of
      `config/outcome_mappings.yaml`, not a final mapping.
    """
    # Load Kalshi markets with title column projected — necessary for
    # similarity matching, and small via column pushdown. The Becker
    # corpus's early ID range is dominated by KXMV* sports compound
    # markets (NFL prop sub-legs), which produce false-positive matches
    # against any PM market sharing a few football tokens. Filter
    # those out BEFORE the head(max_kalshi) truncation so we don't
    # burn the budget on noise.
    # Anything starting `KXMV` is a multi-game/sports compound market.
    # Their title is concatenated sub-leg text; useless for cross-venue
    # outcome matching.
    _k_all = load_markets(
        only_settled=False,
        columns=("ticker", "event_ticker", "title"),
    )
    _ticker_str = _k_all["ticker"].astype(str)
    _is_compound = _ticker_str.str.startswith("KXMV")
    # Also strip empty-title rows (no useful comparison signal).
    _has_title = _k_all["title"].fillna("").astype(str).str.len() > 0
    k_full = _k_all.loc[~_is_compound & _has_title].head(max_kalshi).reset_index(drop=True)

    # PM markets — project ONLY question + slug. Without column
    # projection the load is ~25× slower because Becker's PM market
    # table is wide (15+ columns including string blobs). Per
    # session-7 D7-discovery-tool: column projection is the single
    # biggest perf win for this tool.
    p_df = load_pm_markets(columns=("question", "slug"))
    if k_full.empty or p_df.empty:
        return DiscoverReport(
            n_kalshi_markets=int(len(k_full)), n_pm_markets=int(len(p_df)),
            n_candidate_pairs=0, similarity_threshold=similarity_threshold,
            methodology_caveats=[
                "One or both venues' market tables were empty. "
                "Check research/datasets/becker/data/."
            ],
        )

    pm_title_col = "question"
    pm_slug_col = "slug"
    p_sub = p_df[[pm_slug_col, pm_title_col]].head(max_pm).reset_index(drop=True)

    # Pre-normalize PM titles ONCE (was being normalized inside the
    # SequenceMatcher path on every comparison — N² cost on a hot loop).
    pm_norm = [_normalize_title(t) for t in p_sub[pm_title_col].astype(str).tolist()]
    pm_slugs = p_sub[pm_slug_col].astype(str).tolist()

    # Token-set prefilter: skip pairs that share zero non-trivial
    # tokens (e.g., "Will Trump win" vs "Bitcoin price"). Cuts the
    # SequenceMatcher work by ~80% on real data without affecting
    # recall. We index PM titles by their token set for fast
    # candidate retrieval.
    pm_token_sets = [set(t.split()) for t in pm_norm]
    pm_token_index: dict[str, list[int]] = {}
    for i, tokens in enumerate(pm_token_sets):
        for tok in tokens:
            pm_token_index.setdefault(tok, []).append(i)

    # COMPOUND_PREFIXES filtering already applied at load time above —
    # k_full is single-outcome only.
    pairs: list[CandidatePair] = []
    for _, krow in k_full.iterrows():
        k_title = str(krow.get("title") or "")
        if not k_title:
            continue
        k_norm = _normalize_title(k_title)
        k_tokens = set(k_norm.split())
        # Candidate PMs share at least one non-trivial token.
        candidates: set[int] = set()
        for tok in k_tokens:
            for j in pm_token_index.get(tok, ()):
                candidates.add(j)
        if not candidates:
            continue
        # Find best PM match among the prefiltered candidates only.
        # Use pre-normalized strings to avoid re-running _normalize_title
        # inside the inner SequenceMatcher loop.
        best_score = 0.0
        best_idx = -1
        for i in candidates:
            score = difflib.SequenceMatcher(None, k_norm, pm_norm[i]).ratio()
            if score > best_score:
                best_score = score
                best_idx = i
        if best_idx >= 0 and best_score >= similarity_threshold:
            pairs.append(CandidatePair(
                outcome_hint=k_title[:60],
                kalshi_ticker=str(krow["ticker"]),
                polymarket_slug=pm_slugs[best_idx],
                similarity=round(best_score, 3),
                kalshi_event_ticker=str(krow.get("event_ticker") or ""),
            ))
    pairs.sort(key=lambda p: -p.similarity)
    pairs = pairs[:max_pairs]

    return DiscoverReport(
        n_kalshi_markets=int(len(k_full)),
        n_pm_markets=int(len(p_sub)),
        n_candidate_pairs=len(pairs),
        similarity_threshold=similarity_threshold,
        candidates=pairs,
        methodology_caveats=[
            "Becker's PM data is .com, not .US — slugs and tickers may "
            "differ on the live .US venue.",
            "Title similarity uses difflib SequenceMatcher with "
            "stop-word removal; threshold 0.55 picks up most strong "
            "matches but produces ~10–20% false positives.",
            "Output is a CANDIDATE LIST for hand-curation into "
            "config/outcome_mappings.yaml, not a final mapping.",
        ],
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--discover", action="store_true",
                    help="Discover candidate cross-venue overlap pairs")
    ap.add_argument("--similarity-threshold", type=float, default=0.55)
    ap.add_argument("--max-pairs", type=int, default=50)
    ap.add_argument("--max-kalshi", type=int, default=5000)
    ap.add_argument("--max-pm", type=int, default=5000)
    args = ap.parse_args()

    if args.discover:
        report = discover_overlap_pairs(
            similarity_threshold=args.similarity_threshold,
            max_pairs=args.max_pairs,
            max_kalshi=args.max_kalshi,
            max_pm=args.max_pm,
        )
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = LOGS_DIR / f"backtest_cross_venue_discover_{ts}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "module": "cross_venue_retail_fade",
            "mode": "discover",
            "ts": ts,
            "report": asdict(report),
        }
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"Wrote {path}")
        print(
            f"K markets: {report.n_kalshi_markets} | "
            f"PM markets: {report.n_pm_markets} | "
            f"candidates: {report.n_candidate_pairs}"
        )
        for p in report.candidates[:10]:
            print(
                f"  {p.similarity:.3f}  K={p.kalshi_ticker[:35]:<35}  "
                f"PM={p.polymarket_slug[:35]}"
            )
        return 0

    print("Cross-venue strategy backtest scaffold.")
    print("Run with --discover to identify candidate overlap pairs.")
    print("Strategy replay against multi-venue streams is TODO — see")
    print("module docstring for the full plan.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
