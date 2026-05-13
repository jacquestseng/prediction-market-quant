"""audit-23.18 forensic + repair tool.

ONE-SHOT script triggered by operator after the 2026-05-13 data-integrity
incident. Three concrete symptoms motivated the script:

  1. Duplicate fill rows in DB (id 608/609 same kalshi_order_id).
  2. Missed fills (KXWTI 4@$0.94 BUY YES order=submitted but never had a
     fill ingested — bot blind to the resulting Kalshi position).
  3. Stale 'submitted' rows (28 in DB; some live on Kalshi, some filled
     hours ago without WS notification, some genuinely cancelled).

What it does (read-only by default):

  Phase A — pull canonical state from Kalshi REST:
    GET /portfolio/orders?status=resting   (every resting order today)
    GET /portfolio/orders?status=executed  (recent filled orders, if exposed)
    GET /portfolio/fills (last 7 days)
    GET /portfolio/positions

  Phase B — diff against local DB:
    * For each bot 'submitted' row: is its kalshi_order_id in REST resting?
      -> If yes: still live. Mark for cancel.
      -> If no, but client_order_id matches a Kalshi fill: filled-but-not-
        ingested. Mark for fill-backfill.
      -> If no, and no fill recorded: cancelled silently. Mark cancelled.
    * For each Kalshi fill: is it in our fills table (by kalshi_order_id +
      ts within 60s)? If not, it's a missed fill. Mark for ingest.
    * Position drift: compare /portfolio/positions vs list_positions output.

  Phase C — apply repairs (only when --apply is passed):
    * Cancel all live resting orders the bot can no longer manage
      (since the runner is supposed to be shut down).
    * INSERT missing fills with module_id resolved from local orders
      table when possible (manflatten / dbg / gasflat prefixes get
      module='manual_flatten' instead of 'unknown').
    * UPDATE orders SET status='filled'/'cancelled' appropriately.
    * DELETE duplicate fill rows (deterministic: keep the MIN(id)).

Usage:
  venv/Scripts/python.exe scripts/audit_23_18_repair.py            # dry run
  venv/Scripts/python.exe scripts/audit_23_18_repair.py --apply    # repair

Safety:
  * Defaults to dry-run. Repairs only run with explicit --apply.
  * Cancel actions go through KalshiClient.cancel_order — same path as
    runner; mode-gated by Settings.mode.
  * NO new orders placed under any circumstance.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

# Windows cp1252 console can't render unicode arrows; force utf-8.
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
from decimal import Decimal
from pathlib import Path

# Make src.* importable when run from project root.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.core import db
from src.core.kalshi_api import KalshiClient
from src.core.config import get_settings


def _print_section(title: str) -> None:
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


async def _fetch_resting(client: KalshiClient) -> list[dict]:
    """GET /portfolio/orders?status=resting (all pages)."""
    out: list[dict] = []
    cursor = None
    for _ in range(20):  # bounded paging
        params: dict = {"status": "resting", "limit": 1000}
        if cursor:
            params["cursor"] = cursor
        try:
            data = await client.get("/portfolio/orders", params=params)
        except Exception as exc:
            print(f"  [ERR] resting fetch failed: {type(exc).__name__}: {exc}")
            break
        page = data.get("orders") or []
        out.extend(page)
        cursor = data.get("cursor")
        if not cursor or not page:
            break
    return out


async def _fetch_fills(client: KalshiClient, days: int = 7) -> list[dict]:
    """GET /portfolio/fills (last `days` days, paginated)."""
    out: list[dict] = []
    cursor = None
    min_ts = int(
        (datetime.now(timezone.utc) - timedelta(days=days)).timestamp()
    )
    for _ in range(50):
        params: dict = {"limit": 1000, "min_ts": min_ts}
        if cursor:
            params["cursor"] = cursor
        try:
            data = await client.get("/portfolio/fills", params=params)
        except Exception as exc:
            print(f"  [ERR] fills fetch failed: {type(exc).__name__}: {exc}")
            break
        page = data.get("fills") or []
        out.extend(page)
        cursor = data.get("cursor")
        if not cursor or not page:
            break
    return out


async def _fetch_positions(client: KalshiClient) -> list[dict]:
    try:
        data = await client.get("/portfolio/positions", params={"limit": 500})
    except Exception as exc:
        print(f"  [ERR] positions fetch failed: {type(exc).__name__}: {exc}")
        return []
    return data.get("market_positions") or []


def _load_local_submitted() -> list[sqlite3.Row]:
    with db.cursor() as c:
        c.execute(
            "SELECT id, ts, mode, module_id, market_ticker, action, side, qty, "
            "       limit_price, status, client_order_id, kalshi_order_id, order_group_id "
            "  FROM orders "
            " WHERE status='submitted' AND mode IN ('live','demo') "
            " ORDER BY ts"
        )
        return list(c.fetchall())


def _local_fills_for_kalshi_order(kid: str) -> list[sqlite3.Row]:
    with db.cursor() as c:
        c.execute(
            "SELECT id, ts, qty, fill_price, action, side FROM fills "
            " WHERE kalshi_order_id = ? ORDER BY ts",
            (kid,),
        )
        return list(c.fetchall())


def _local_fill_exists(kid: str | None, ts_iso: str, qty: int) -> bool:
    """Return True iff a fill matching (kalshi_order_id, qty) exists
    within +/-15 minutes of ts_iso (or matches by kalshi_order_id at all
    with qty equal — the +/-15min window absorbs REST vs WS ts skew).

    Notes:
      * We deliberately do NOT dedupe by fill_price — the local fill
        stores fill_price in the side convention chosen at ingest
        (yes_price_dollars for side='yes', no_price_dollars for
        side='no'), while Kalshi REST always exposes both. If we keyed
        on price we'd ingest twice for any side='no' fill recorded
        locally as YES-axis.
      * For the trade_id era (audit-23.18 schema migration) the caller
        should prefer dedupe by trade_id; this helper is fallback for
        rows pre-dating the column."""
    if not kid:
        return False
    try:
        ts_dt = datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        ts_dt = None
    with db.cursor() as c:
        if ts_dt is not None:
            lo = (ts_dt - timedelta(minutes=15)).isoformat()
            hi = (ts_dt + timedelta(minutes=15)).isoformat()
            c.execute(
                "SELECT id FROM fills "
                " WHERE kalshi_order_id = ? AND qty = ? "
                "   AND ts BETWEEN ? AND ?",
                (kid, qty, lo, hi),
            )
        else:
            c.execute(
                "SELECT id FROM fills WHERE kalshi_order_id = ? AND qty = ?",
                (kid, qty),
            )
        return c.fetchone() is not None


def _dups() -> list[tuple[int, int, str, str, int, str]]:
    """Find duplicate fill rows: same (kalshi_order_id, qty, fill_price)
    with multiple ids AND no distinguishing trade_id.

    Audit-23.18 refinement: if two rows share (kid, qty, px) but have
    DISTINCT trade_ids, they're legitimate partial fills, not dups.
    The KXAPRPOTUS 608/619 pair (post-repair) is exactly this case:
    same order_id, both rounded to 11ct, same $0.27, but trade_ids
    ed069233 and b4dc56eb — Kalshi reported them as TWO distinct
    fills (11.42 + 11.00 contracts on the same parent order).
    """
    with db.cursor() as c:
        c.execute(
            """SELECT MIN(id) AS keep_id, GROUP_CONCAT(id) AS all_ids,
                      GROUP_CONCAT(COALESCE(trade_id,'')) AS all_trade_ids,
                      kalshi_order_id, market_ticker, qty, fill_price,
                      COUNT(*) AS n, COUNT(DISTINCT trade_id) AS n_tids,
                      SUM(CASE WHEN trade_id IS NULL THEN 1 ELSE 0 END) AS n_null
                 FROM fills
                WHERE kalshi_order_id IS NOT NULL
                GROUP BY kalshi_order_id, qty, fill_price
               HAVING n > 1"""
        )
        out: list[tuple[int, int, str, str, str, int, str]] = []
        for r in c.fetchall():
            # Distinct, non-null trade_ids for every row -> legitimate
            # partials (not duplicates).
            if r["n_null"] == 0 and r["n_tids"] == r["n"]:
                continue
            out.append((
                r["keep_id"], r["n"], r["all_ids"], r["kalshi_order_id"],
                r["market_ticker"], r["qty"], r["fill_price"],
            ))
        return out


def _resolve_module_for_external_order(cli_order_id: str | None) -> str:
    """Guess a sensible module_id for an external (manflatten) fill.

    Convention from session 23.18: manual flatten orders use cli prefixes
    like ``pmq-manflatten-*``, ``pmq-dbg-*``, ``pmq-gasflat-*``. Tag them
    as ``manual_flatten`` instead of ``unknown`` — same data lineage,
    clearer attribution on the dashboard."""
    if not cli_order_id:
        return "unknown"
    s = str(cli_order_id).lower()
    if "manflatten" in s or "manual" in s:
        return "manual_flatten"
    if "dbg" in s or "gasflat" in s:
        return "manual_flatten"
    return "unknown"


async def run(apply: bool) -> int:
    settings = get_settings()
    print(f"audit-23.18 repair tool ({'APPLY' if apply else 'DRY-RUN'})")
    print(f"  Kalshi mode: {settings.mode}")
    print(f"  DB path:     {db.DB_PATH}")

    async with KalshiClient() as client:
        _print_section("Phase A — pull canonical state from Kalshi REST")
        resting = await _fetch_resting(client)
        fills = await _fetch_fills(client, days=7)
        positions = await _fetch_positions(client)
        print(f"  resting orders:    {len(resting)}")
        print(f"  fills (7 days):    {len(fills)}")
        print(f"  positions:         {len(positions)}")

        _print_section("Phase B — diff against local DB")
        local_submitted = _load_local_submitted()
        print(f"  local 'submitted' (live/demo): {len(local_submitted)}")

        # Map Kalshi resting by client_order_id and by order_id.
        resting_by_kid: dict[str, dict] = {}
        resting_by_cid: dict[str, dict] = {}
        for o in resting:
            kid = o.get("order_id")
            cid = o.get("client_order_id")
            if kid:
                resting_by_kid[kid] = o
            if cid:
                resting_by_cid[cid] = o

        # Map Kalshi fills by order_id (one order can have many fills).
        fills_by_kid: dict[str, list[dict]] = {}
        for f in fills:
            kid = f.get("order_id")
            if not kid:
                continue
            fills_by_kid.setdefault(kid, []).append(f)

        # Classify each local 'submitted' row.
        still_resting: list[tuple[sqlite3.Row, dict]] = []
        filled_unbooked: list[tuple[sqlite3.Row, list[dict]]] = []
        silently_cancelled: list[sqlite3.Row] = []

        for row in local_submitted:
            kid = row["kalshi_order_id"]
            cid = row["client_order_id"]
            r_obj = None
            if kid and kid in resting_by_kid:
                r_obj = resting_by_kid[kid]
            elif cid and cid in resting_by_cid:
                r_obj = resting_by_cid[cid]
            if r_obj is not None:
                still_resting.append((row, r_obj))
                continue
            fs = fills_by_kid.get(kid, []) if kid else []
            if fs:
                filled_unbooked.append((row, fs))
                continue
            silently_cancelled.append(row)

        print(f"\n  CLASSIFICATION:")
        print(f"    still resting on Kalshi:        {len(still_resting):>3}")
        print(f"    filled-but-not-booked locally:  {len(filled_unbooked):>3}")
        print(f"    silently cancelled (no fill):   {len(silently_cancelled):>3}")

        if still_resting:
            print(f"\n  STILL RESTING (will be cancelled if --apply):")
            for row, r_obj in still_resting:
                print(
                    f"    id={row['id']} {row['ts']} {row['module_id']:<14} "
                    f"{row['market_ticker']:<32} {row['action']} {row['side']} "
                    f"{row['qty']}@{row['limit_price']} kal={row['kalshi_order_id']}"
                )

        if filled_unbooked:
            print(f"\n  FILLED-BUT-NOT-BOOKED (will be ingested if --apply):")
            for row, fs in filled_unbooked:
                tot = sum(int(Decimal(str(f.get("count_fp", 0)))) for f in fs)
                print(
                    f"    id={row['id']} {row['module_id']:<14} {row['market_ticker']:<32} "
                    f"{row['action']} {row['side']} {row['qty']}@{row['limit_price']} "
                    f"kal={row['kalshi_order_id']}  -> {len(fs)} fills tot={tot}"
                )
                for f in fs:
                    print(
                        f"        trade_id={f.get('trade_id')} ts={f.get('created_time')} "
                        f"qty={f.get('count_fp')} yes_px={f.get('yes_price_dollars')} "
                        f"no_px={f.get('no_price_dollars')} fee={f.get('fee_cost')} "
                        f"side={f.get('side')} action={f.get('action')}"
                    )

        if silently_cancelled:
            print(f"\n  SILENTLY CANCELLED (will mark cancelled if --apply):")
            for row in silently_cancelled[:10]:
                print(
                    f"    id={row['id']} {row['ts']} {row['module_id']:<14} "
                    f"{row['market_ticker']:<32} {row['action']} {row['side']} "
                    f"{row['qty']}@{row['limit_price']} kal={row['kalshi_order_id']}"
                )
            if len(silently_cancelled) > 10:
                print(f"    ... and {len(silently_cancelled) - 10} more")

        # Missed fills: Kalshi has a fill that the bot has no record of.
        _print_section("Phase B.2 — Kalshi fills with no local row")
        missing_fills: list[dict] = []
        for f in fills:
            kid = f.get("order_id")
            qty_dec = Decimal(str(f.get("count_fp", 0)))
            if qty_dec <= 0:
                continue
            qty_int = int(qty_dec.quantize(Decimal("1")))
            ts = f.get("created_time") or ""
            if not _local_fill_exists(kid, ts, qty_int):
                missing_fills.append(f)
        print(f"  missing fills: {len(missing_fills)}")
        for f in missing_fills[:30]:
            side = f.get("side") or "yes"
            px = (
                f.get("yes_price_dollars") if side == "yes"
                else f.get("no_price_dollars")
            )
            print(
                f"    trade_id={f.get('trade_id')} kal={f.get('order_id')} "
                f"{f.get('ticker'):<32} {f.get('action')} {side} "
                f"qty={f.get('count_fp')} px={px} ts={f.get('created_time')} "
                f"cli={f.get('client_order_id')}"
            )

        # Position drift.
        _print_section("Phase B.3 — Position drift snapshot")
        kalshi_pos: dict[str, int] = {}
        for p in positions:
            t = p.get("ticker") or p.get("market_ticker")
            ps = p.get("position_fp") or p.get("position")
            if t is None or ps is None:
                continue
            try:
                kalshi_pos[t] = int(
                    Decimal(str(ps)).quantize(
                        Decimal("1"), rounding=__import__("decimal").ROUND_HALF_UP
                    )
                )
            except (ArithmeticError, ValueError):
                continue
        from src.core.positions import list_positions
        bot_pos: dict[str, int] = {}
        for p in list_positions(include_closed=False, mode_filter="live"):
            bot_pos[p.market_ticker] = bot_pos.get(p.market_ticker, 0) + int(p.net_yes)

        all_t = sorted(set(kalshi_pos) | set(bot_pos))
        drift_rows = []
        for t in all_t:
            k = kalshi_pos.get(t, 0)
            b = bot_pos.get(t, 0)
            if k != b:
                drift_rows.append((t, k, b, k - b))
        print(f"  drift rows: {len(drift_rows)}")
        for t, k, b, d in drift_rows:
            print(f"    {t:<36} kalshi={k:+}  bot={b:+}  d{d:+}")

        # Duplicates.
        _print_section("Phase B.4 — Duplicate fill rows")
        dups = _dups()
        print(f"  duplicate groups: {len(dups)}")
        for keep_id, n, all_ids, kid, ticker, qty, px in dups:
            print(
                f"    keep id={keep_id}, all=[{all_ids}], n={n}, "
                f"{ticker} kal={kid} qty={qty} px={px}"
            )

        if not apply:
            print()
            print("DRY RUN — nothing was modified. Pass --apply to repair.")
            return 0

        # ----- APPLY -----
        _print_section("Phase C — applying repairs")

        # 1) Cancel still-resting orders.
        cancelled = 0
        for row, r_obj in still_resting:
            kid = r_obj.get("order_id") or row["kalshi_order_id"]
            if not kid:
                continue
            try:
                await client.cancel_order(kid)
                with db.cursor() as c:
                    c.execute(
                        "UPDATE orders SET status='cancelled' WHERE id=?",
                        (row["id"],),
                    )
                cancelled += 1
                print(
                    f"  CANCELLED kal={kid} "
                    f"{row['market_ticker']} {row['action']} {row['side']} "
                    f"{row['qty']}@{row['limit_price']}"
                )
            except Exception as exc:
                print(f"  [ERR] cancel kal={kid}: {type(exc).__name__}: {exc}")

        # 2) Ingest filled-but-not-booked fills.
        ingested = 0
        for row, fs in filled_unbooked:
            for f in fs:
                kid = f.get("order_id")
                cid = f.get("client_order_id") or row["client_order_id"]
                trade_id = f.get("trade_id") or f.get("fill_id")
                qty_dec = Decimal(str(f.get("count_fp", 0)))
                if qty_dec <= 0:
                    continue
                qty = int(qty_dec.quantize(
                    Decimal("1"),
                    rounding=__import__("decimal").ROUND_HALF_UP,
                ))
                action = f.get("action") or row["action"]
                side = f.get("side") or row["side"]
                if side == "yes":
                    px = str(f.get("yes_price_dollars", "0"))
                else:
                    px = str(f.get("no_price_dollars", "0"))
                fee = str(f.get("fee_cost", "0"))
                ts = f.get("created_time") or datetime.now(timezone.utc).isoformat()
                if _local_fill_exists(kid, ts, qty):
                    continue
                module_id = row["module_id"] or _resolve_module_for_external_order(cid)
                with db.cursor() as c:
                    try:
                        c.execute(
                            """INSERT INTO fills
                            (ts, mode, module_id, market_ticker, side, action, qty,
                             fill_price, fee, simulated, client_order_id, kalshi_order_id,
                             fee_type, fee_model_version, venue, event_ticker, raw_json)
                            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (
                                ts,
                                row["mode"],
                                module_id,
                                row["market_ticker"],
                                side,
                                action,
                                qty,
                                px,
                                fee,
                                0,
                                cid,
                                kid,
                                None,
                                "centicent_2026_02",
                                "kalshi",
                                None,
                                json.dumps({
                                    "source": "audit_23_18_repair",
                                    "trade_id": trade_id,
                                    "raw": f,
                                }),
                            ),
                        )
                        ingested += 1
                        print(
                            f"  INGESTED {row['market_ticker']} {action} {side} "
                            f"{qty}@{px}  kal={kid} trade={trade_id}"
                        )
                    except sqlite3.IntegrityError:
                        pass  # already there via dedupe-index
            with db.cursor() as c:
                c.execute(
                    "UPDATE orders SET status='filled' WHERE id=?",
                    (row["id"],),
                )

        # 3) Mark silently-cancelled orders as cancelled.
        scancelled = 0
        for row in silently_cancelled:
            with db.cursor() as c:
                c.execute(
                    "UPDATE orders SET status='cancelled' WHERE id=?",
                    (row["id"],),
                )
            scancelled += 1

        # 4) Remove duplicate fill rows (keep MIN id).
        ddeleted = 0
        for keep_id, n, all_ids, kid, ticker, qty, px in dups:
            ids = [int(x) for x in str(all_ids).split(",")]
            ids.sort()
            drop = ids[1:]  # keep MIN
            for d in drop:
                with db.cursor() as c:
                    c.execute("DELETE FROM fills WHERE id=?", (d,))
                ddeleted += 1
                print(f"  DELETED dup fill id={d} ({ticker} {qty}@{px})")

        # 5) For Kalshi fills with no local order (no kalshi_order_id match),
        #    insert with module='manual_flatten' (or 'unknown'). These are the
        #    operator's raw-POST flatten fills.
        manual_ingested = 0
        for f in missing_fills:
            kid = f.get("order_id")
            cid = f.get("client_order_id")
            trade_id = f.get("trade_id") or f.get("fill_id")
            qty_dec = Decimal(str(f.get("count_fp", 0)))
            if qty_dec <= 0:
                continue
            qty = int(qty_dec.quantize(
                Decimal("1"),
                rounding=__import__("decimal").ROUND_HALF_UP,
            ))
            ticker = f.get("ticker") or f.get("market_ticker")
            action = f.get("action") or "buy"
            side = f.get("side") or "yes"
            if side == "yes":
                px = str(f.get("yes_price_dollars", "0"))
            else:
                px = str(f.get("no_price_dollars", "0"))
            fee = str(f.get("fee_cost", "0"))
            ts = f.get("created_time") or datetime.now(timezone.utc).isoformat()
            # If covered by Phase B.1 ingest above, skip.
            if _local_fill_exists(kid, ts, qty):
                continue
            module_id = _resolve_module_for_external_order(cid)
            with db.cursor() as c:
                try:
                    c.execute(
                        """INSERT INTO fills
                        (ts, mode, module_id, market_ticker, side, action, qty,
                         fill_price, fee, simulated, client_order_id, kalshi_order_id,
                         fee_type, fee_model_version, venue, event_ticker, raw_json)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            ts,
                            "live",
                            module_id,
                            ticker,
                            side,
                            action,
                            qty,
                            px,
                            fee,
                            0,
                            cid,
                            kid,
                            None,
                            "centicent_2026_02",
                            "kalshi",
                            None,
                            json.dumps({
                                "source": "audit_23_18_repair_phase_c5",
                                "trade_id": trade_id,
                                "raw": f,
                            }),
                        ),
                    )
                    manual_ingested += 1
                    print(
                        f"  MANUAL-FLATTEN INGEST  {ticker} {action} {side} "
                        f"{qty}@{px}  kal={kid} trade={trade_id} mod={module_id}"
                    )
                except sqlite3.IntegrityError:
                    pass

        print()
        print("REPAIR SUMMARY")
        print(f"  resting orders cancelled:        {cancelled}")
        print(f"  filled fills ingested:           {ingested}")
        print(f"  manual-flatten fills ingested:   {manual_ingested}")
        print(f"  submitted rows marked cancelled: {scancelled}")
        print(f"  duplicate fill rows deleted:     {ddeleted}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument(
        "--apply",
        action="store_true",
        help="apply repairs (default = dry run, read-only)",
    )
    args = p.parse_args()
    return asyncio.run(run(apply=args.apply))


if __name__ == "__main__":
    sys.exit(main())
