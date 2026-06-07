from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

def _page_logs(_query: dict | None = None) -> str:
    body = '<div class="section-title">Recent log files</div>'
    files: list[Path] = []
    for sub in ("paper", "live", "demo", "backtest"):
        d = LOGS_DIR / sub
        if d.exists():
            for f in sorted(d.glob("session_*.jsonl"), reverse=True)[:5]:
                files.append(f)
    rows = [[
        f'<code class="text-xs">{html.escape(str(f.relative_to(LOGS_DIR)))}</code>',
        f'<span class="mono text-xs">{datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M")}</span>',
        f"{f.stat().st_size:,} B",
    ] for f in files[:20]]
    body += _table(rows, ["file", "mtime", "size"], num_cols={2})
    body += (
        '<div class="text-xs text-gray-500 mt-3">'
        'Tail JSONL files directly with <code>pmq logs</code> or <code>tail -f</code>.'
        '</div>'
    )
    return _layout("Logs", body, active_path="/logs")




# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
