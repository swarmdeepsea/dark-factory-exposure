"""Check registry for the Stage-1 Exposure verifier suite."""
from __future__ import annotations

CHECKS: list[tuple[str, str, object]] = []


def check(cid: str, requirement: str):
    def deco(fn):
        CHECKS.append((cid, requirement, fn))
        return fn
    return deco
