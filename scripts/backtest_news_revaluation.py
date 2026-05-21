"""Audit-30 P18: empirical backtest of the news-revaluation filter.

For each settled FLB live fill, reconstruct the 24h-ago yes-axis mid from
Kalshi's candlesticks endpoint and measure the delta from the entry
yes-axis price. Then bucket by |delta| and compute hit-rate + P&L per
bucket. The filter is supported if losses concentrate in high-delta
buckets.

Methodology notes:
  - Series ticker = first hyphenated segment of the market ticker.
  - Window: [entry_ts - 25h, entry_ts + 30min]. We pick the bar whose
    end_period_ts is closest to (entry_ts - 86400).
  - Yes-axis mid = (yes_bid.close + yes_ask.close)/2 of that bar.
  - Fill-time yes_axis price is the qty-weighted average of fill prices,
    converted to YES-axis (NO-side fills → 1-p).
  - Only consider settled positions where market_resolutions has a row.

Run: venv/Scripts/python.exe scripts/backtest_news_revaluation.py
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone

sys.stdout.reconfigure(encoding="utf-8")


def yes_axis_price(side: str, action: str, fill_price: float) -> float:
    """Convert a fill record to its YES-axis price (NO fills → 1-p)."""
    return fill_price if side == "yes" else (1 - fill_price)


def to_epoch(ts_str: str) -> int:
    return int(datetime.fromisoformat(ts_str.replace("Z", "+00:00")).timestamp())


def series_of(ticker: str) -> str:
    """Series ticker is the prefix before the first hyphen. Works for
    every Kalshi market ticker we've seen."""
    return ticker.split("-", 1)[0]


def fetch_candle_24h_ago(ticker: str, entry_epoch: int) -> tuple[float | None, int]:
    """Return (yes_mid_24h_ago, n_bars_returned).

    Strategy:
      1. Window = [entry-25h, entry+0.5h], period=60 (hourly).
      2. Pick bar with end_period_ts closest to (entry-86400).
      3. Compute close yes-mid; if bar lacks one side, fall back to
         the previous_dollars price field.
    """
    series = series_of(ticker)
    target = entry_epoch - 86400
    start = entry_epoch - 25 * 3600
    end = entry_epoch + 1800
    url = (
        f"https://api.elections.kalshi.com/trade-api/v2/series/"
        f"{series}/markets/{ticker}/candlesticks"
        f"?start_ts={start}&end_ts={end}&period_interval=60"
    )
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = json.loads(resp.read())
        bars = data.get("candlesticks", [])
    except urllib.error.HTTPError as e:
        return None, -e.code
    except Exception:
        return None, -1
    if not bars:
        return None, 0
    bars.sort(key=lambda b: abs(b.get("end_period_ts", 0) - target))
    closest = bars[0]
    yb = closest.get("yes_bid", {}).get("close_dollars")
    ya = closest.get("yes_ask", {}).get("close_dollars")
    if yb is not None and ya is not None:
        try:
            return (float(yb) + float(ya)) / 2.0, len(bars)
        except (TypeError, ValueError):
            pass
    prev = closest.get("price", {}).get("previous_dollars")
    if prev is not None:
        try:
            return float(prev), len(bars)
        except (TypeError, ValueError):
            pass
    return None, len(bars)


def main() -> None:
    conn = sqlite3.connect("db/pmq.sqlite")
    conn.row_factory = sqlite3.Row
    c = conn.cursor()

    rows = c.execute(
        """SELECT f.market_ticker, f.side, f.action, f.qty, f.fill_price, f.ts,
                  r.market_result
           FROM fills f
           LEFT JOIN market_resolutions r ON f.market_ticker = r.market_ticker
           WHERE f.module_id='flb_residual' AND f.simulated=0
             AND r.market_result IS NOT NULL
           ORDER BY f.ts""",
    ).fetchall()

    positions: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        positions[r["market_ticker"]].append(dict(r))

    print(f"Backtesting filter across {len(positions)} settled FLB live positions")
    print(
        f'{"Ticker":42s} {"entry":>6s} {"24h_ago":>8s} '
        f'{"delta":>6s} {"result":>6s} {"pnl":>7s} {"bars":>4s}'
    )

    records = []
    for tk, fills in positions.items():
        total_q = 0
        sum_yes = 0.0
        sum_ts = 0
        for f in fills:
            q = f["qty"]
            yp = yes_axis_price(f["side"], f["action"], float(f["fill_price"]))
            ts = to_epoch(f["ts"])
            total_q += q
            sum_yes += q * yp
            sum_ts += q * ts
        avg_yes = sum_yes / total_q
        avg_ts = int(sum_ts / total_q)

        long_yes = long_no = 0
        cash = 0.0
        for f in fills:
            q = f["qty"]
            p = float(f["fill_price"])
            if f["side"] == "yes":
                if f["action"] == "buy":
                    long_yes += q
                    cash += q * p
                else:
                    cl = min(long_yes, q)
                    ex = q - cl
                    cash -= cl * p
                    long_yes -= cl
                    cash += ex * (1 - p)
                    long_no += ex
            else:
                if f["action"] == "buy":
                    long_no += q
                    cash += q * p
                else:
                    cl = min(long_no, q)
                    ex = q - cl
                    cash -= cl * p
                    long_no -= cl
                    cash += ex * (1 - p)
                    long_yes += ex
        res = fills[0]["market_result"]
        if res == "yes":
            payout = long_yes * 1.0
        elif res == "no":
            payout = long_no * 1.0
        else:
            payout = 0.5 * (long_yes + long_no)
        pnl = payout - cash

        p24, nbars = fetch_candle_24h_ago(tk, avg_ts)
        delta = abs(avg_yes - p24) if p24 is not None else None
        delta_str = f"{delta:>6.3f}" if delta is not None else "    -"
        p24_str = f"{p24:>8.3f}" if p24 is not None else "       -"
        records.append(
            {"ticker": tk, "avg_ts": avg_ts, "entry_yes": avg_yes,
             "p24": p24, "delta": delta, "result": res, "pnl": pnl}
        )
        print(
            f"{tk:42s} {avg_yes:>6.3f} {p24_str} {delta_str} "
            f"{res:>6s} {pnl:>+7.2f} {nbars:>4d}"
        )
        time.sleep(0.05)

    def bucket_of(d):
        if d is None:
            return "no_data"
        if d > 0.30:
            return ">0.30"
        if d > 0.20:
            return "0.20-0.30"
        if d > 0.15:
            return "0.15-0.20"
        if d > 0.10:
            return "0.10-0.15"
        if d > 0.05:
            return "0.05-0.10"
        return "<0.05"

    buckets = defaultdict(list)
    for r in records:
        buckets[bucket_of(r["delta"])].append(r)
    print("\n=== Bucket analysis ===")
    print(
        f'{"bucket":12s} {"n":>3s} {"W":>3s} {"L":>3s} {"P":>3s} '
        f'{"sum_pnl":>10s} {"avg_pnl":>9s}'
    )
    for b in ("no_data", "<0.05", "0.05-0.10", "0.10-0.15",
              "0.15-0.20", "0.20-0.30", ">0.30"):
        rs = buckets[b]
        if not rs:
            continue
        n = len(rs)
        w = sum(1 for r in rs if r["pnl"] > 0.5)
        l = sum(1 for r in rs if r["pnl"] < -0.5)
        p = sum(1 for r in rs if -0.5 <= r["pnl"] <= 0.5)
        s = sum(r["pnl"] for r in rs)
        a = s / n
        print(
            f'{b:12s} {n:>3d} {w:>3d} {l:>3d} {p:>3d} '
            f'${s:>+9.2f} ${a:>+8.2f}'
        )

    # Filter simulation at 20¢
    has_data = [r for r in records if r["delta"] is not None]
    print(
        f"\nCoverage: {len(has_data)}/{len(records)} positions have "
        "candlestick data 24h before entry"
    )
    if has_data:
        for thresh in (0.15, 0.20, 0.25, 0.30):
            rejected = [r for r in has_data if r["delta"] > thresh]
            kept = [r for r in records if r not in rejected]
            total_with = sum(r["pnl"] for r in records)
            total_without = sum(r["pnl"] for r in kept)
            print(
                f"\nFilter at {thresh}¢: rejects {len(rejected)} markets "
                f"(${sum(r['pnl'] for r in rejected):+.2f} P&L removed); "
                f"keeps {len(kept)} (${total_without:+.2f}); "
                f"vs no-filter ${total_with:+.2f}"
            )
            if rejected:
                print(f"  Rejected:")
                for r in rejected:
                    print(
                        f'    {r["ticker"]:42s} delta={r["delta"]:.3f} '
                        f'result={r["result"]} pnl=${r["pnl"]:+.2f}'
                    )


if __name__ == "__main__":
    main()
