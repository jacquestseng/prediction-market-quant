"""Pin that every nested coroutine in `_runner_lifecycle` declares
every outer-scope variable it assigns to as `nonlocal`.

Pre-fix (audit-31): `_emit_health` assigned to `last_hourly_settlement`
and `last_paper_autoclose` without declaring them nonlocal. Python
treated those names as new locals, so the FIRST read inside the
function (the periodic-check guards) raised `UnboundLocalError`. The
exception was swallowed by `gather(return_exceptions=True)` and
`_emit_health` died after one tick for the entire supervisor lifetime
— with no observability into the cause until the audit-31 diagnostic
shim was added. This test catches the pattern statically so a future
refactor that introduces a new `last_*` tracker (or anything else)
can't silently break the same way.
"""
from __future__ import annotations

import ast
import os
import sys

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def _supervisor_tree() -> ast.Module:
    path = os.path.join(PROJECT_ROOT, "src", "live", "supervisor.py")
    with open(path, encoding="utf-8") as f:
        return ast.parse(f.read())


def _outer_func(tree: ast.Module) -> ast.AsyncFunctionDef:
    """Find the AsyncFunctionDef that contains `_emit_health` nested
    inside it (this is `_runner_lifecycle` today, but tests should
    not depend on the name)."""
    for c in ast.walk(tree):
        if isinstance(c, (ast.AsyncFunctionDef, ast.FunctionDef)):
            nested = [
                x for x in ast.walk(c)
                if isinstance(x, ast.AsyncFunctionDef) and x.name == "_emit_health"
            ]
            if nested and c.name != "_emit_health":
                return c
    raise AssertionError("could not find outer function containing _emit_health")


def _top_level_assignments(func: ast.AsyncFunctionDef) -> set[str]:
    """Names assigned at the OUTER function's top level (would be
    closed over by nested functions)."""
    out: set[str] = set()
    for c in func.body:
        if isinstance(c, ast.AnnAssign) and isinstance(c.target, ast.Name):
            out.add(c.target.id)
        elif isinstance(c, ast.Assign):
            for tgt in c.targets:
                if isinstance(tgt, ast.Name):
                    out.add(tgt.id)
    return out


def _coro_assignments(coro: ast.AsyncFunctionDef) -> set[str]:
    out: set[str] = set()
    for c in ast.walk(coro):
        if isinstance(c, ast.Assign):
            for tgt in c.targets:
                if isinstance(tgt, ast.Name):
                    out.add(tgt.id)
        elif isinstance(c, ast.AugAssign):
            if isinstance(c.target, ast.Name):
                out.add(c.target.id)
    return out


def _coro_nonlocals(coro: ast.AsyncFunctionDef) -> set[str]:
    out: set[str] = set()
    for c in ast.walk(coro):
        if isinstance(c, ast.Nonlocal):
            for n in c.names:
                out.add(n)
    return out


def test_every_nested_coroutine_declares_assigned_outer_vars_as_nonlocal():
    """For every coroutine nested inside `_runner_lifecycle`, any name
    that (a) it assigns to AND (b) exists as a top-level local of the
    outer function MUST be declared `nonlocal`. Otherwise Python treats
    the name as a new local and the first read raises UnboundLocalError.
    """
    tree = _supervisor_tree()
    outer = _outer_func(tree)
    outer_locals = _top_level_assignments(outer)

    failures: list[str] = []
    nested = [
        c for c in ast.walk(outer)
        if isinstance(c, ast.AsyncFunctionDef) and c.name != outer.name
    ]
    assert nested, "expected at least one nested coroutine"

    for coro in nested:
        assigned = _coro_assignments(coro)
        nonlocals = _coro_nonlocals(coro)
        # Names that are both assigned in the inner coro AND exist as
        # outer locals MUST be declared nonlocal.
        needs = (assigned & outer_locals) - nonlocals
        if needs:
            failures.append(
                f"{coro.name} assigns to outer-scope names without "
                f"`nonlocal`: {sorted(needs)} — Python would treat "
                f"these as new locals and raise UnboundLocalError on "
                f"first read."
            )

    assert not failures, (
        "supervisor.py has nested coroutines that assign to outer-scope "
        "names without `nonlocal` (audit-31 regression):\n  "
        + "\n  ".join(failures)
    )


def test_emit_health_has_critical_outer_trackers_as_nonlocal():
    """Pin the specific names that triggered audit-31. Even if some
    future refactor restructures the nesting, these particular trackers
    must be nonlocal in any coroutine that schedules periodic work."""
    tree = _supervisor_tree()
    outer = _outer_func(tree)
    emit_health = next(
        c for c in ast.walk(outer)
        if isinstance(c, ast.AsyncFunctionDef) and c.name == "_emit_health"
    )
    nonlocals = _coro_nonlocals(emit_health)
    for name in ("last_hourly_settlement", "last_paper_autoclose"):
        assert name in nonlocals, (
            f"`{name}` must be declared nonlocal in _emit_health "
            f"(audit-31). Without it, the periodic-check guards raise "
            f"UnboundLocalError and the coroutine dies silently after "
            f"its first tick."
        )
