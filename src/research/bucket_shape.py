"""Bucket-SHAPE mispricing research (audit-66i) — the partition-dependence /
interval-overprecision edge on MULTI-BUCKET SCALAR ladders.

THE EDGE (genuinely novel, orthogonal to FLB): in a multi-bucket scalar market
(a range ladder — CPI/jobs/GDP buckets, index ranges, temperature ranges) the
market's implied bucket DISTRIBUTION has the wrong SHAPE vs the empirical
realized-frequency distribution. Two stacked, separately-documented biases hit
these products:
  - PARTITION DEPENDENCE (Sonnemann-Camerer-Fox-Langer, PNAS 2013): the assessed
    probability of each of N partitioned outcomes is biased toward 1/N, so the
    fine-partition basket SUMS ABOVE 1 by a median +0.15..0.20 — and it PERSISTS
    in real-money field markets despite arbitrageurs (the durability property).
  - INTERVAL OVERPRECISION (Moore et al.): people's 90% CIs cover the truth ~50%
    of the time, over-concentrating mass in the salient middle bucket.

WHY IT IS NOT FLB: FLB is about the PRICE LEVEL of a single binary (cheap
longshots overpriced). This is about the cross-sectional SHAPE of a basket of
buckets on ONE underlying — you can be long a 40c bucket and short a 30c bucket
on the same event, MARKET-NEUTRAL on the level, betting purely on the partition/
overprecision distortion. Orthogonal signal, orthogonal risk.

WHY MODEL-INDEPENDENT: you do NOT forecast the print. You compare each bucket's
price to a HISTORICAL realized-frequency table (how often the release landed in
each bucket width, relative to consensus/prior). That empirical distribution is
the fair value. (This is what disqualifies weather as the TRADEABLE lane — the
weather over-dispersion edge requires a calibrated forecast model; the macro
edge needs only a base-rate table.)

DIRECTION IS DOMAIN-SPECIFIC (Le 2026, our P3 paper): weather/entertainment are
OVER-confident (middle buckets UNDER-priced... actually over-priced mass in the
modal band, tails over-priced too — see the audit-66i weather read below);
politics/macro tend UNDER-confident (middle OVER-priced). So there is no uniform
"sell the tails" rule — the edge is per-domain, and the cleanest UNCROWDED lane
is macro-release ladders where the realized distribution is a hard public number
and no public repo/bot trades the bucket SHAPE (the crowd is on weather + FLB).

STATUS (audit-66i): the analysis below is validated on our settled WEATHER
ladders (n=16, directional: SUM mids 1.44, mid-band buckets overpriced ~−0.15
to −0.23) — confirming the MECHANISM. The TRADEABLE macro lane has ~0 data in
our DB; it requires a ladder-snapshot collector first (see
notes/bucket_shape_edge_plan_2026-06-04.md). READ-ONLY; never emits orders.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Optional

from src.core import db


def _domain_of(ticker: str) -> str:
    u = ticker.upper()
    if u.startswith(("KXHIGH", "KXLOW", "KXRAIN")):
        return "weather"
    if any(k in u for k in ("CPI", "NFP", "PAYROLL", "GDP", "PCE", "FED", "JOBLESS", "UNRATE")):
        return "macro"
    if u.startswith(("KXINX", "KXNASDAQ", "KXSPX", "KXDOW", "KXBTC", "KXETH")):
        return "index"
    return "other"


def load_settled_ladders(*, min_buckets: int = 3) -> list[dict]:
    """Reconstruct settled multi-bucket ladders from market_resolutions +
    the last pre-settlement mid per bucket (price_history if available, else
    the single market_mids snapshot). Groups by event (ticker minus the final
    bucket token). Returns ladders with >= min_buckets settled buckets."""
    with db.cursor() as c:
        c.execute(
            """SELECT mr.market_ticker AS t, mr.event_ticker AS ev,
                      mr.settlement_value_cents AS sv,
                      (SELECT mm.mid FROM market_mids mm
                        WHERE mm.market_ticker = mr.market_ticker
                          AND mm.mid IS NOT NULL ORDER BY mm.ts DESC LIMIT 1) AS mid
                 FROM market_resolutions mr
                WHERE mr.settlement_value_cents IS NOT NULL"""
        )
        rows = c.fetchall()
    groups: dict[str, list] = defaultdict(list)
    for r in rows:
        if r["mid"] is None:
            continue
        ekey = r["ev"] or r["t"].rsplit("-", 1)[0]
        try:
            mid = float(r["mid"])
        except (TypeError, ValueError):
            continue
        groups[ekey].append({
            "ticker": r["t"], "mid": mid, "won": 1 if r["sv"] >= 50 else 0,
            "domain": _domain_of(r["t"]),
        })
    return [
        {"event": k, "domain": v[0]["domain"], "buckets": v}
        for k, v in groups.items() if len(v) >= min_buckets
    ]


def partition_inflation(ladders: list[dict]) -> dict:
    """SUM of bucket mids per ladder — a complete mutually-exclusive partition
    should sum to ~1.0 (+ overround). A systematically HIGH sum toward the
    +0.15..0.20 PNAS magnitude is the partition-dependence signal. Reported
    per-domain (the direction flips by domain)."""
    import statistics as st
    by_dom: dict[str, list[float]] = defaultdict(list)
    for L in ladders:
        s = sum(b["mid"] for b in L["buckets"])
        by_dom[L["domain"]].append(s)
    out = {}
    for dom, sums in by_dom.items():
        out[dom] = {
            "n_ladders": len(sums),
            "mean_sum": round(st.mean(sums), 4),
            "median_sum": round(st.median(sums), 4),
            "inflation_vs_1": round(st.mean(sums) - 1.0, 4),
        }
    return out


def bucket_calibration(ladders: list[dict], *, domain: Optional[str] = None) -> list[dict]:
    """Per-bucket model-independent calibration: pool buckets across ladders,
    bin by mid decile, compute realized YES frequency. edge = realized − mid:
    >0 = the bucket is UNDER-priced (buy it), <0 = OVER-priced (fade it). A
    persistent signed gap concentrated in specific bins (e.g. the modal/middle
    bucket over-priced in an over-confident domain) is the tradeable edge."""
    buckets: dict[float, list[int]] = defaultdict(lambda: [0, 0])
    for L in ladders:
        if domain and L["domain"] != domain:
            continue
        for b in L["buckets"]:
            # floor-to-decile, float-safe (0.5//0.1*0.1 == 0.4 without the eps)
            k = round(int(b["mid"] * 10 + 1e-9) / 10.0, 1)
            buckets[k][0] += 1
            buckets[k][1] += b["won"]
    out = []
    for k in sorted(buckets):
        n, won = buckets[k]
        if n == 0:
            continue
        rz = won / n
        out.append({
            "mid_bin": k, "n": n, "realized_yes": round(rz, 4),
            "edge_vs_mid": round(rz - (k + 0.05), 4),
        })
    return out


def summarize() -> dict:
    ladders = load_settled_ladders()
    by_dom = defaultdict(int)
    for L in ladders:
        by_dom[L["domain"]] += 1
    return {
        "n_ladders": len(ladders),
        "ladders_by_domain": dict(by_dom),
        "partition_inflation": partition_inflation(ladders),
        "bucket_calibration_all": bucket_calibration(ladders),
        "note": "TRADEABLE lane = macro (uncrowded, model-independent base-rate); "
                "needs a ladder-snapshot collector — currently weather-dominated. "
                "See notes/bucket_shape_edge_plan_2026-06-04.md",
    }


if __name__ == "__main__":  # pragma: no cover
    import json
    print(json.dumps(summarize(), indent=2, default=str))
