"""LIP MM expected-vs-realized reconciliation harness.

Replays paper-mode session logs over a fixed lookback (default 7 days),
computes the predicted LIP score per snapshot per
research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md, and
compares predicted to realized rewards.

Realized rewards are pulled from the cached /incentive_programs response
(in paper mode we are not paid; the comparison is therefore between our
internal scoring model and the eligibility metadata Kalshi publishes —
once we have live data the comparison becomes apples-to-apples).

Output: logs/lip_reconcile_<ts>.json with per-market and aggregate
predicted vs realized.

Per CLAUDE.md A3: catch model bugs (DiscountFactor decay, qualifying-size
walk) before live mode."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Iterable, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.config import LOGS_DIR, LOGS_PAPER_DIR
from src.core.kalshi_api import KalshiClient
from src.core.logging import get_logger
from src.strategies.lip_market_maker import (
    estimate_lip_reward_per_contract_per_second,
)

logger = get_logger(__name__)


@dataclass
class _MarketRollup:
    market_ticker: str
    n_quote_records: int = 0
    sum_predicted_score: Decimal = Decimal("0")
    sum_predicted_reward_dollars: Decimal = Decimal("0")
    realized_reward_dollars: Decimal = Decimal("0")
    incentive_present: bool = False


@dataclass
class ReconcileSummary:
    period_start: str
    period_end: str
    n_session_files: int
    n_quote_records: int
    n_markets: int
    aggregate_predicted_dollars: float
    aggregate_realized_dollars: float
    drift_dollars: float
    drift_pct: float
    per_market: dict[str, dict] = field(default_factory=dict)
    config: dict = field(default_factory=dict)


def _iter_paper_session_jsonls(after: datetime) -> Iterable[Path]:
    if not LOGS_PAPER_DIR.exists():
        return ()
    cutoff_ts = after.timestamp()
    out: list[Path] = []
    for p in LOGS_PAPER_DIR.glob("session_*.jsonl"):
        try:
            if p.stat().st_mtime >= cutoff_ts:
                out.append(p)
        except OSError:
            continue
    return out


def _parse_lip_quote_record(rec: dict) -> Optional[tuple[str, Decimal]]:
    """Pull (ticker, quote_size) from a structured LIP-MM signal record.

    The runner emits log entries like:
       {"event": "...", "rationale": "LIP-MM bid yes@0.49 fv=...", "ticker": "..."}
    Format from the strategy's Signal.rationale; we don't have a
    dedicated field for quote size in the v1 logs, so we approximate
    quote_size = LIPMarketMaker.target_size = 20 contracts (the bot's
    current default). Refresher tightens this once we have richer logs."""
    rationale = rec.get("rationale", "") or rec.get("msg", "")
    if "LIP-MM" not in rationale:
        return None
    ticker = rec.get("ticker") or rec.get("market_ticker") or ""
    if not ticker:
        return None
    # In v1 we used a constant size — see runner default (50 cap, but quote
    # _target_size yields ~20 at $1000 bankroll).
    return (ticker, Decimal("20"))


async def _fetch_lip_metadata() -> dict[str, dict]:
    """Live snapshot of /incentive_programs. Maps market_ticker -> raw row."""
    out: dict[str, dict] = {}
    try:
        async with KalshiClient() as c:
            inc = await c.get_incentives(status="active")
            for i in inc:
                if i.market_ticker:
                    out[i.market_ticker] = i.raw or {}
    except Exception as exc:
        logger.warning("lip_reconcile_metadata_fetch_failed", extra={"error": str(exc)})
    return out


def _predicted_reward_per_record(
    *,
    quote_size: Decimal,
    pool_size_dollars: Decimal,
    qualifying_size: Decimal,
    seconds_per_quote: int,
) -> Decimal:
    """Per-record predicted LIP earn:
    quote_size / qualifying_size * pool/(seconds_in_period) * seconds_per_quote.

    Per kalshi_lip_scoring_formula.md.
    """
    per_sec = estimate_lip_reward_per_contract_per_second(
        pool_size_dollars=pool_size_dollars,
        your_size=quote_size,
        total_qualifying_size=qualifying_size,
        seconds_in_period=86400,
    )
    return per_sec * Decimal(seconds_per_quote)


async def run_reconcile(
    *,
    days: int = 7,
    pool_size_dollars: Decimal = Decimal("100"),
    qualifying_size: Decimal = Decimal("500"),
    seconds_per_quote: int = 5,
) -> ReconcileSummary:
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)

    files = list(_iter_paper_session_jsonls(start))
    rollup: dict[str, _MarketRollup] = defaultdict(
        lambda: _MarketRollup(market_ticker="")
    )

    n_records = 0
    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            parsed = _parse_lip_quote_record(rec)
            if parsed is None:
                continue
            ticker, qsize = parsed
            r = rollup[ticker]
            r.market_ticker = ticker
            r.n_quote_records += 1
            r.sum_predicted_reward_dollars += _predicted_reward_per_record(
                quote_size=qsize,
                pool_size_dollars=pool_size_dollars,
                qualifying_size=qualifying_size,
                seconds_per_quote=seconds_per_quote,
            )
            r.sum_predicted_score += qsize  # proxy: sum of contract-seconds
            n_records += 1

    # Pull live LIP metadata to verify markets we predicted on are still
    # in the program. In paper mode realized = 0 (we don't get paid); the
    # 'realized' here flags whether the market was eligible at all during
    # the window — a sanity check for our LIP-eligible filter.
    metadata = await _fetch_lip_metadata()
    for ticker, r in rollup.items():
        r.incentive_present = ticker in metadata

    aggregate_pred = sum(
        (r.sum_predicted_reward_dollars for r in rollup.values()), Decimal("0")
    )
    aggregate_real = Decimal("0")  # paper mode; populated when live
    drift = aggregate_pred - aggregate_real
    drift_pct = float(
        (drift / aggregate_pred * Decimal(100)) if aggregate_pred > 0 else Decimal(0)
    )

    per_market: dict[str, dict] = {}
    for ticker, r in rollup.items():
        per_market[ticker] = {
            "n_quote_records": r.n_quote_records,
            "predicted_reward_dollars": float(r.sum_predicted_reward_dollars.quantize(Decimal("0.0001"))),
            "realized_reward_dollars": float(r.realized_reward_dollars),
            "incentive_currently_active": r.incentive_present,
        }

    return ReconcileSummary(
        period_start=start.isoformat(),
        period_end=end.isoformat(),
        n_session_files=len(files),
        n_quote_records=n_records,
        n_markets=len(rollup),
        aggregate_predicted_dollars=float(aggregate_pred.quantize(Decimal("0.0001"))),
        aggregate_realized_dollars=float(aggregate_real),
        drift_dollars=float(drift.quantize(Decimal("0.0001"))),
        drift_pct=round(drift_pct, 4),
        per_market=per_market,
        config={
            "days": days,
            "pool_size_dollars": str(pool_size_dollars),
            "qualifying_size": str(qualifying_size),
            "seconds_per_quote": seconds_per_quote,
        },
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--seconds-per-quote", type=int, default=5)
    args = ap.parse_args()

    summary = asyncio.run(run_reconcile(
        days=args.days, seconds_per_quote=args.seconds_per_quote,
    ))
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = LOGS_DIR / f"lip_reconcile_{ts}.json"
    out.write_text(json.dumps(asdict(summary), indent=2), encoding="utf-8")
    print(json.dumps(asdict(summary), indent=2))
    print(f"\n[lip-reconcile] wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
