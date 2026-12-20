"""Check registry for the Stage-1 Exposure verifier suite."""
from __future__ import annotations

CHECKS: list[tuple[str, str, object, str]] = []


def check(cid: str, requirement: str, kind: str = "spec"):
    """Register a check. `kind` is "spec" (hard PASS/FAIL) or "policy" (a lead-ruled
    planner-policy deviation is reported separately, not an automatic spec FAIL)."""
    def deco(fn):
        CHECKS.append((cid, requirement, fn, kind))
        return fn
    return deco
