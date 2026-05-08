"""Tiny rich-based stdout dashboard for the live runner.

Refreshes every ~2s with mode, balance, open positions, top-5 quoted
markets, last 5 fills.

DESIGN CHOICE (not from research): we read the latest paper-mode fills
log file under logs/paper/ rather than instrumenting the runner directly.
This keeps the dashboard process entirely separate from the runner —
the operator can launch it after-the-fact to inspect a running session
without restarting anything.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Console
from rich.live import Live
from rich.table import Table
from rich.text import Text

from src.core.config import LOGS_DIR, LOGS_PAPER_DIR, get_settings


def _latest_jsonl(dir_: Path, prefix: str) -> Path | None:
    if not dir_.exists():
        return None
    cands = sorted(dir_.glob(f"{prefix}*.jsonl"))
    return cands[-1] if cands else None


def _tail_fills(path: Path | None, n: int = 5) -> list[dict]:
    if path is None or not path.exists():
        return []
    out: deque = deque(maxlen=n)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except Exception:
                    continue
    except OSError:
        return []
    return list(out)


def render() -> Table:
    settings = get_settings()
    fills_path = _latest_jsonl(LOGS_PAPER_DIR, "fills_")
    last_fills = _tail_fills(fills_path, n=5)

    t = Table(title=f"pmq  mode={settings.mode}  env={settings.kalshi_env}")
    t.add_column("Field")
    t.add_column("Value")
    t.add_row("REST base", settings.rest_base)
    t.add_row("WS URL", settings.ws_url)
    t.add_row(
        "Bankroll (paper / live)",
        f"${settings.bankroll_for('paper'):,.2f} / "
        f"${settings.bankroll_for('live'):,.2f}",
    )
    t.add_row("Mode color", _mode_color(settings.mode))
    t.add_row("Latest paper fills log", str(fills_path) if fills_path else "(none yet)")
    t.add_row("Last fill ts", last_fills[-1]["ts"] if last_fills else "-")
    t.add_row("Last 5 fills", ", ".join(
        f"{f.get('action','?')}:{f.get('ticker','?')}@{f.get('fill_price','?')}"
        for f in last_fills
    ) or "-")
    return t


def _mode_color(mode: str) -> str:
    if mode == "live":
        return "[bold red]LIVE — real money[/bold red]"
    if mode == "demo":
        return "[bold red]DEMO — fake money[/bold red]"
    if mode == "paper":
        return "[green]paper — simulated[/green]"
    return f"[yellow]{mode}[/yellow]"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="Render once and exit")
    args = ap.parse_args()

    console = Console()
    if args.once:
        console.print(render())
        return 0

    with Live(render(), refresh_per_second=0.5, console=console) as live:
        try:
            while True:
                live.update(render())
                import time as _t
                _t.sleep(2)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    sys.exit(main())
