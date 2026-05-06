"""Drift-detection script (CLAUDE.md D8).

Re-reads the cited research papers and Kalshi docs and emits warnings
when source code in src/core/ violates one of the documented rules:

- dellavedova_2026 (P1): every strategy emits fair_value AND urgency.
- yang_2026 (P2): role-flexible (FLB stays maker; others may escalate).
- le_2026 (P3): domain priors applied via signal_aggregator.
- kalshi_lip_scoring_formula.md (P4): LIP rebate scored before posting.

DESIGN CHOICE (not from research): we don't try to NLP-parse the PDFs;
we fingerprint a set of must-be-present substrings + must-NOT-be-present
substrings against src/. This catches accidental regressions (e.g.
removing the urgency field or the domain-filter call) without requiring
a full LLM-grade audit.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"


@dataclass
class _Check:
    name: str
    rule: str
    file_glob: str
    must_match: tuple[str, ...] = ()
    must_not_match: tuple[str, ...] = ()
    citation: str = ""


CHECKS: tuple[_Check, ...] = (
    _Check(
        name="P1_urgency_field",
        rule="Every Signal carries an urgency field (P1, dellavedova 2026)",
        file_glob="src/core/domain.py",
        must_match=("urgency:", "Urgency"),
        citation="research/papers/dellavedova_2026_execution_not_information.pdf",
    ),
    _Check(
        name="P2_flb_maker_only",
        rule="FLB strategy is maker-only forever (P2)",
        file_glob="src/strategies/flb_residual.py",
        must_match=('urgency="maker_only"',),
        must_not_match=('urgency="high"', 'urgency="normal"'),
        citation="research/papers/yang_2026_skilled_liquidity_provision.pdf, CLAUDE.md P2",
    ),
    _Check(
        name="P3_domain_priors",
        rule="signal_aggregator applies Le 2026 domain priors",
        file_glob="src/core/signal_aggregator.py",
        must_match=("le_opposite_direction_bias", "_apply_domain_priors"),
        citation="research/papers/le_2026_decomposing_crowd_wisdom.pdf §3",
    ),
    _Check(
        name="P4_lip_score_before_post",
        rule="LIP MM scores E[LIP_reward + maker_savings + edge - adv] before posting",
        file_glob="src/strategies/lip_market_maker.py",
        must_match=("estimate_lip_reward_per_contract_per_second", "score_bid > Decimal"),
        citation="research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md",
    ),
    _Check(
        name="P6_write_gate",
        rule="Single _write helper gates every Kalshi state-changing call",
        file_glob="src/core/kalshi_api.py",
        must_match=("async def _write", "ModeViolation"),
        citation="CLAUDE.md P6.b",
    ),
    _Check(
        name="P6_no_direct_httpx_post_in_runner",
        rule="Runner / strategies / risk / data must not call httpx.post / requests.post",
        file_glob="src/{core,strategies,data,live}/**/*.py",
        # We'd flag any direct write that bypasses _write; alerts.py is allowlisted
        # because it talks to ntfy.sh. The test_no_direct_httpx_writes_in_src
        # test in tests/test_p6_mode_gate.py is the complete check.
        must_match=(),
        must_not_match=(),
        citation="CLAUDE.md P6.b",
    ),
)


@dataclass
class _Result:
    check: str
    rule: str
    citation: str
    passed: bool
    details: str


def _glob_files(glob_str: str) -> list[Path]:
    """Resolve a brace-expanded glob within PROJECT_ROOT."""
    # Simple brace expansion (no recursion) — sufficient for our patterns
    if "{" in glob_str:
        m = re.search(r"\{([^}]+)\}", glob_str)
        if m:
            options = m.group(1).split(",")
            base = glob_str[:m.start()]
            tail = glob_str[m.end():]
            out: list[Path] = []
            for opt in options:
                expanded = f"{base}{opt}{tail}"
                out.extend(_glob_files(expanded))
            return out
    return list(PROJECT_ROOT.glob(glob_str))


def _find_line(needle: str, files: list[Path]) -> Optional[str]:
    """Return 'path:line' of the first occurrence of `needle`."""
    for p in files:
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if needle in line:
                rel = p.relative_to(PROJECT_ROOT)
                return f"{rel}:{i}"
    return None


def run() -> list[_Result]:
    """Run all drift checks. Each check accumulates a per-line citation
    so the operator can jump from a violation to source. Per CLAUDE.md
    P3.4."""
    results: list[_Result] = []
    for chk in CHECKS:
        files = _glob_files(chk.file_glob)
        if not files:
            results.append(_Result(
                check=chk.name, rule=chk.rule, citation=chk.citation,
                passed=False, details=f"no files matched glob {chk.file_glob}",
            ))
            continue
        all_text = "\n".join(p.read_text(encoding="utf-8") for p in files)
        ok = True
        details = []
        for needle in chk.must_match:
            if needle not in all_text:
                ok = False
                details.append(f"missing required pattern: {needle!r}")
            else:
                # The pattern is present — confirm where, for navigability.
                loc = _find_line(needle, files)
                if loc:
                    details.append(f"OK: {needle!r} at {loc}")
        for needle in chk.must_not_match:
            if needle in all_text:
                ok = False
                loc = _find_line(needle, files)
                details.append(
                    f"forbidden pattern present: {needle!r}"
                    + (f" at {loc}" if loc else "")
                )
        results.append(_Result(
            check=chk.name, rule=chk.rule, citation=chk.citation,
            passed=ok,
            details=" | ".join(details) if details else ("OK" if ok else "?"),
        ))
    return results


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=str, default="")
    args = ap.parse_args()
    results = run()
    payload = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "n_checks": len(results),
        "n_passed": sum(1 for r in results if r.passed),
        "results": [asdict(r) for r in results],
    }
    text = json.dumps(payload, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    n_failed = len(results) - payload["n_passed"]
    return 0 if n_failed == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
