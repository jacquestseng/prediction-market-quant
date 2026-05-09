"""Backtest harness for Module 1 (CME-Kalshi macro arb).

Per CLAUDE.md T8 DoD: 6-month historical backtest using Becker for
Kalshi side and a manually-supplied CME FedWatch CSV for the CME side.

Status: STUB. The CME FedWatch tool does not expose a clean historical
JSON endpoint. The user must either (a) point this script at a manually
curated CSV (data/cme_fedwatch_history.csv with columns
meeting_date,bucket_low_bps,bucket_high_bps,probability,snapshot_date),
or (b) accept that this backtest cannot run yet. Without that input,
the report is emitted with n_trades=0 and a clear "blocker" note.

References:
- src/data/cme_fedwatch.py (CSV loader / live scraper helper)
- research/papers/diercks_katz_wright_2026_kalshi_macro_markets.pdf §3
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

_proj = Path(__file__).resolve().parents[2]
if str(_proj) not in sys.path:
    sys.path.insert(0, str(_proj))

from src.core.config import LOGS_DIR, PROJECT_ROOT


@dataclass
class CmeBacktestSummary:
    module: str
    n_trades: int
    hit_rate: float
    sharpe: float
    max_drawdown: float
    notes: list[str]
    blocker: bool
    config: dict


def _expected_csv_path() -> Path:
    return PROJECT_ROOT / "data" / "cme_fedwatch_history.csv"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=str(_expected_csv_path()))
    args = ap.parse_args()

    csv_path = Path(args.csv)
    notes: list[str] = []
    summary = CmeBacktestSummary(
        module="cme_macro",
        n_trades=0,
        hit_rate=0.0,
        sharpe=0.0,
        max_drawdown=0.0,
        notes=notes,
        blocker=True,
        config={"csv_path": str(csv_path)},
    )

    if not csv_path.exists():
        notes.append(
            f"CME FedWatch history CSV not found at {csv_path}. "
            "The CME FedWatch tool is JS-rendered and the JSON endpoint "
            "(/CmeWS/mvc/Volume/Details/F/41/G) returns futures volumes "
            "only — historical implied probabilities require manual "
            "snapshots. See src/data/cme_fedwatch.load_implied_probs_from_csv "
            "for the expected schema."
        )
        notes.append(
            "Module 1 is BLOCKED for paper-mode promotion until this CSV "
            "is supplied or a CME data subscription is set up."
        )
    else:
        # Future work (audit P2-21 disposition): historical replay via
        # Becker KXFED-* trades joined against snapshot FedWatch implied
        # probabilities. Requires either (a) the JSON-rendered FedWatch
        # historical archive (not currently exposed by CME) or (b) a
        # daily snapshot pipeline that captures live Yahoo ZQ data over
        # 30+ days for replay. The session-8 Yahoo-ZQ live path is the
        # forward-looking validator; backtest replay is Stage-2 work.
        notes.append(
            "CSV present. Historical replay is Stage-2 work (see code comment "
            "for data-acquisition path)."
        )

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = LOGS_DIR / f"backtest_cme_macro_{ts}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(asdict(summary), indent=2), encoding="utf-8")
    print(json.dumps(asdict(summary), indent=2))
    print(f"\n[cme-macro-backtest] wrote {out_path}")
    print("[cme-macro-backtest] BLOCKER: see notes; module not promotable.")
    return 2


if __name__ == "__main__":
    sys.exit(main())
