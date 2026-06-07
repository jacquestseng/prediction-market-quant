"""Operator dashboard — thin router + HTTP server.

The dashboard is a package: the shared infrastructure layer (theme/CSS,
layout shell, KPI/table/chart components, formatting + analytics helpers)
lives in `src/live/dashboard/shared.py`; the page renderers live one-module-
per-tab under `src/live/dashboard/pages/`. This module wires the URL routes
to those page renderers and runs the HTTP server. Unchanged entrypoint:
`python -m src.live.project_dashboard`.
"""
from src.live.dashboard.shared import *  # noqa: F401,F403  (infra layer)

# Page renderers (one module per tab — see src/live/dashboard/pages/).
from src.live.dashboard.pages.overview import _page_now
from src.live.dashboard.pages.promotion import _page_promotion
from src.live.dashboard.pages.performance import _page_performance, _page_performance_drill
from src.live.dashboard.pages.markets import _page_markets
from src.live.dashboard.pages.fills import _page_fills
from src.live.dashboard.pages.funnel import _page_funnel
from src.live.dashboard.pages.analyze import _page_analyze
from src.live.dashboard.pages.positions import _page_positions
from src.live.dashboard.pages.system import _page_system
from src.live.dashboard.pages.strategies import _page_strategies
from src.live.dashboard.pages.weather import _page_weather
from src.live.dashboard.pages.backtests import _page_backtests
from src.live.dashboard.pages.risk import _page_risk
from src.live.dashboard.pages.lab import _page_lab
from src.live.dashboard.pages.logs import _page_logs
from src.live.dashboard.pages.alerts import _page_alerts
from src.live.dashboard.pages.research import _page_research
from src.live.dashboard.pages.trace import _page_trace
from src.live.dashboard.pages.venues import _page_venues
from src.live.dashboard.pages.edge import _page_edge as _page_edge_diag
# IA-rework Phase 2: the 4 MERGED primary tabs (Edge, Strategies, Flow, Ops).
from src.live.dashboard.pages.merged import (
    _page_edge,              # MERGED: performance + analyze + edge
    _page_strategies_merged,  # MERGED: strategies + gates
    _page_flow,               # MERGED: fills + funnel
    _page_ops,                # MERGED: system + alerts + logs
)


# ---- Server --------------------------------------------------------------


_PARAM_ROUTES: dict[str, Any] = {
    "/trace": _page_trace,
    "/performance": _page_performance,
    "/markets": _page_markets,
    "/fills": _page_fills,
    "/positions": _page_positions,
    "/funnel": _page_funnel,
    # Audit-23.16: /analyze takes mode/days/module via query string.
    "/analyze": _page_analyze,
}

_ROUTES = {
    # ── IA-rework Phase 2: 9 primary tabs (the nav). ──────────────────
    # /overview is the CANONICAL landing URL; /now and / are legacy
    # aliases so old bookmarks don't break.
    "/": _page_now,             # default landing
    "/overview": _page_now,     # CANONICAL (nav label "Pulse")
    "/now": _page_now,          # legacy alias
    "/risk": _page_risk,
    "/venues": _page_venues,
    "/markets": _page_markets,
    # The 4 MERGED primary tabs.
    "/edge": _page_edge,                    # performance + analyze + edge
    "/strategies": _page_strategies_merged,  # strategies + gates
    "/flow": _page_flow,                    # fills + funnel
    "/ops": _page_ops,                      # system + alerts + logs
    # ── Drilldowns / off-nav (reachable from inside a tab, the header
    #    search box, or a typed/bookmarked URL). ───────────────────────
    "/edge-diagnostics": _page_edge_diag,  # the FLB-decay+premise section alone
    "/strategies-only": _page_strategies,  # the module control center alone
    "/weather": _page_weather,   # weather_ensemble drilldown
    "/backtests": _page_backtests,
    "/lab": _page_lab,           # A/B simulator
    "/research": _page_research,
    # ── Legacy routes — now drilldowns into / aliases of a merged tab.
    #    Kept live so every old bookmark/deep-link still renders. ───────
    "/performance": _page_performance,  # → also lives in Edge
    "/analyze": _page_analyze,          # → also lives in Edge
    "/fills": _page_fills,              # → also lives in Flow
    "/funnel": _page_funnel,            # → also lives in Flow
    "/system": _page_system,            # → also lives in Ops
    "/alerts": _page_alerts,            # → also lives in Ops
    "/logs": _page_logs,                # → also lives in Ops
    "/promotion": _page_strategies_merged,  # Gates folded into Strategies
    "/killcriteria": _page_strategies_merged,
    "/params": _page_ops,               # config-snapshots history in Ops
    "/kalshi-flb": lambda: _page_performance_drill("flb_residual"),
}


_VALID_TZ_NAMES = frozenset(name for name, _ in _TZ_CHOICES)


def _read_tz_cookie(cookie_header: Optional[str]) -> str:
    """Audit-23.13: parse `pmq_tz=...` from the Cookie header. Returns
    the saved TZ name if it round-trips through ZoneInfo, otherwise
    the default PT. Tolerant: malformed cookies fall back rather
    than 500-ing the page.
    """
    if not cookie_header:
        return "America/Los_Angeles"
    try:
        for part in cookie_header.split(";"):
            kv = part.strip().split("=", 1)
            if len(kv) != 2 or kv[0] != "pmq_tz":
                continue
            tz_name = urllib.parse.unquote(kv[1]).strip()
            try:
                from zoneinfo import ZoneInfo as _ZI
                _ZI(tz_name)
                return tz_name
            except Exception:
                return "America/Los_Angeles"
    except Exception:
        pass
    return "America/Los_Angeles"


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        # Audit-23.13: per-request TZ contextvar from `pmq_tz` cookie.
        # Set BEFORE the renderer runs so every helper down the call
        # tree (`_fmt_pt`, `_today_start_in_user_tz_utc`, etc.) sees
        # the operator's choice.
        tz_name = _read_tz_cookie(self.headers.get("Cookie"))
        _USER_TZ_VAR.set(tz_name)

        renderer = _ROUTES.get(path)
        param_renderer = _PARAM_ROUTES.get(path)
        if renderer is None and param_renderer is None:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"not found")
            return
        # Audit-10.2 root-cause fix for "toggle still does not work":
        # the dispatcher was DROPPING the query dict for _ROUTES
        # entries (only _PARAM_ROUTES received it). So /now ?mode=paper
        # was rendered as /now with no query — _page_now's filter
        # branch never fired. Now ALL handlers receive the query;
        # handlers that don't take a query param accept *args/**kwargs
        # via their `query: dict | None = None` signature.
        try:
            if param_renderer is not None:
                html_text = param_renderer(query)
            else:
                # Pass query if the handler accepts it; otherwise call
                # bare. Detection via try/except keeps legacy lambda
                # entries (e.g. /kalshi-flb → lambda) working.
                import inspect
                try:
                    sig = inspect.signature(renderer)
                    if len(sig.parameters) >= 1:
                        html_text = renderer(query)
                    else:
                        html_text = renderer()
                except (TypeError, ValueError):
                    # Fallback: try with query first, then without
                    try:
                        html_text = renderer(query)
                    except TypeError:
                        html_text = renderer()
        except Exception as exc:
            import traceback
            tb = traceback.format_exc()
            self.send_response(500)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(f"render error: {exc}\n\n{tb}".encode())
            return
        body = html_text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # Audit-23.14: kill all browser caching. The meta http-equiv
        # refresh fires correctly, but without these headers a
        # bfcache hit (back/forward, tab restore, mobile suspend)
        # serves the prior snapshot and the dashboard looks frozen
        # even though the server-side data is fresh. no-store also
        # forces revalidation on every meta-refresh tick instead of
        # relying on browser heuristics.
        self.send_header(
            "Cache-Control", "no-store, no-cache, must-revalidate, max-age=0"
        )
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        # Audit L4: dashboard binds to 127.0.0.1 only (local op), but
        # we still set tight headers so that a CDN compromise is
        # contained AND the page can't be framed/clickjacked. CSP only
        # whitelists the four CDNs we actually use; everything else
        # (data:, blob:, eval()-from-3p) is blocked.
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; "
            # 'unsafe-inline' kept for the per-page <style>/<script> blocks
            # the dashboard inlines. 'unsafe-eval' kept because Tailwind's
            # Play CDN JIT-compiles classes at runtime via Function().
            "script-src 'self' 'unsafe-inline' 'unsafe-eval' "
            "https://cdn.tailwindcss.com https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' "
            "https://fonts.googleapis.com https://cdn.jsdelivr.net; "
            "font-src https://fonts.gstatic.com; "
            "img-src 'self' data:; "
            "frame-ancestors 'none'; "
            "base-uri 'self';"
        )
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=_BIND_PORT)
    ap.add_argument("--host", default=_BIND_HOST)
    ap.add_argument(
        "--i-know-binding-publicly-is-risky",
        action="store_true",
        help=(
            "Required to bind to anything other than 127.0.0.1. The "
            "dashboard has no auth — exposing it on the LAN means anyone "
            "on the network can read every position, fill, and signal. "
            "Confirms with this flag that you understand."
        ),
    )
    args = ap.parse_args()
    # Audit P2-1: dashboard binds 127.0.0.1 by default, but --host
    # accepts arbitrary values without warning. A mistyped or
    # auto-completed `--host 0.0.0.0` exposes private trading data on
    # the LAN. Require explicit acknowledgement for any non-localhost
    # bind.
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        if not args.i_know_binding_publicly_is_risky:
            print(
                f"[dashboard] REFUSED: --host {args.host} is not localhost. "
                f"The dashboard has no auth. Pass "
                f"--i-know-binding-publicly-is-risky to override.",
                flush=True,
            )
            return 2
        print(
            f"[dashboard] WARNING: binding to {args.host} — anyone on the "
            f"network can read positions/fills/signals. No auth.",
            flush=True,
        )
    db.get_conn()
    print(f"[dashboard] http://{args.host}:{args.port}")
    # Audit-23.13: dashboard-side paper-autoclose background thread.
    # Pre-fix the user's expired-but-open paper positions sat on the
    # Open tab for up to 1 hour (supervisor's hourly cadence) or
    # indefinitely if the supervisor was down. The dashboard process
    # has zero cost running this — it's idempotent (won't overwrite
    # real resolutions) and cleans up the UI within 2 minutes of
    # expiry. Runs on a separate thread so it can't block HTTP requests.
    import threading as _threading
    def _autoclose_loop():
        import time as _time
        from src.core.settlements import paper_autoclose_expired
        # Warm-up: run once immediately so an operator opening the
        # dashboard sees a clean Open tab right away.
        try:
            paper_autoclose_expired(grace_seconds=120)
        except Exception:
            pass
        while True:
            _time.sleep(120)  # every 2 min
            try:
                paper_autoclose_expired(grace_seconds=120)
            except Exception:
                pass
    _t = _threading.Thread(
        target=_autoclose_loop, name="dashboard_autoclose",
        daemon=True,
    )
    _t.start()
    # Audit-23.14.3: pre-bind guard. If another dashboard is already
    # listening on this port, refuse to start. Pre-fix the user could
    # have multiple dashboard processes alive (one bound to the port,
    # the others looping in connection-refused) and `pmq dashboard`
    # would silently keep adding more. Symptom: "dashboard keeps
    # serving old code" because the visible one was the FIRST to
    # bind, not the most recent. We probe HTTP /now on the target
    # port before binding; if a 200 comes back, we shut down with a
    # clear message instead of crashing on bind.
    import socket as _socket
    try:
        with _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM) as s:
            s.settimeout(1.0)
            in_use = s.connect_ex((args.host, args.port)) == 0
    except Exception:
        in_use = False
    if in_use:
        print(
            f"\n[dashboard] PORT {args.port} ALREADY IN USE. Another "
            f"dashboard process is already listening — refusing to "
            f"start a duplicate.\n"
            f"  Active build (this process): {_BUILD_VERSION}\n"
            f"  To replace it: kill the existing PID and rerun.\n"
            f"  PowerShell: Get-NetTCPConnection -LocalPort {args.port} "
            f"-State Listen | %{{ Stop-Process -Id $_.OwningProcess -Force }}\n",
            file=sys.stderr,
        )
        return 1
    server = ThreadingHTTPServer((args.host, args.port), _Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

