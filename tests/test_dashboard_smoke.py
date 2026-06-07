"""Render-all-routes smoke test for the operator dashboard (audit-55).

The dashboard had NO test coverage despite being 12.7k LOC and the
operator's primary surface. This test renders EVERY route and asserts it
returns non-empty HTML without raising — the safety net that makes the
audit-55 dashboard package-split (and any future change) provably sound:
if a page breaks, this fails instead of the operator hitting a 500.

Runs against the per-session tmp DB (conftest), i.e. mostly-empty data —
so it also exercises every page's empty-state path.
"""
from __future__ import annotations

import inspect

import pytest

from src.live import project_dashboard as dash


def _all_route_renderers():
    seen = {}
    for table in (dash._ROUTES, dash._PARAM_ROUTES):
        for path, fn in table.items():
            seen[path] = fn
    return seen


@pytest.mark.parametrize("path", sorted(_all_route_renderers().keys()))
def test_every_route_renders_non_empty_html(path):
    fn = _all_route_renderers()[path]
    # Routes accept either (query) or (); lambdas (e.g. /kalshi-flb) take
    # their own bound args. Try the common shapes.
    try:
        sig = inspect.signature(fn)
        n_params = len([
            p for p in sig.parameters.values()
            if p.default is inspect.Parameter.empty
            and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        ])
    except (ValueError, TypeError):
        n_params = 0
    html = fn({}) if n_params >= 1 else fn()
    assert isinstance(html, str)
    assert len(html) > 200, f"{path} rendered suspiciously short HTML"
    # Every page should be a full document with the shared shell.
    assert "<html" in html.lower() or "<!doctype" in html.lower(), (
        f"{path} did not render a full HTML document"
    )


def test_route_table_covers_nav_buckets():
    """Guard: the canonical landing + the 9 primary nav tabs + key
    drilldowns/legacy aliases are all wired."""
    for path in (
        # 9 primary tabs (IA-rework)
        "/overview", "/positions", "/edge", "/risk", "/venues",
        "/flow", "/markets", "/strategies", "/ops",
        # drilldowns + legacy aliases that must keep resolving
        "/weather", "/analyze", "/performance", "/system", "/promotion",
    ):
        assert path in dash._ROUTES or path in dash._PARAM_ROUTES, path
