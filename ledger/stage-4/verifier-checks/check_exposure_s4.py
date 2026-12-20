#!/usr/bin/env python3
"""Independent Stage-4 Exposure acceptance checks (verifier-owned; includes stage-1/2/3 regressions).

Runs against any already-started Exposure service. Writes no product code.
See runbook.md for how the checks were built and how to run them.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from common import Api, CheckFailure, Ctx  # noqa: E402
from registry import CHECKS  # noqa: E402

# Import check modules for their registration side effects.
import checks_api  # noqa: E402,F401
import checks_fleet  # noqa: E402,F401
import checks_resilience  # noqa: E402,F401
import checks_s2  # noqa: E402,F401
import checks_s3  # noqa: E402,F401
import checks_s4  # noqa: E402,F401
import checks_quarter_s4  # noqa: E402,F401


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="e.g. http://127.0.0.1:8080")
    parser.add_argument("--container", help="Docker container name for kill -9 restart checks")
    parser.add_argument("--restart-cmd", help="shell command that hard-restarts the service")
    parser.add_argument("--only", help="regex selecting check ids")
    parser.add_argument("--skip-restart", action="store_true",
                        help="skip checks that need a restart")
    parser.add_argument("--report", help="write JSON results to this path")
    args = parser.parse_args()

    restart_cmd = args.restart_cmd
    if not restart_cmd and args.container:
        c = args.container
        restart_cmd = f"docker kill {c} >/dev/null && docker start {c} >/dev/null"

    api = Api(args.base_url)
    ctx = Ctx(api, args.base_url, restart_cmd=restart_cmd)

    # Readiness probe before running checks.
    try:
        health = api.get("/health", token=None, timeout=10.0, limit=10.0)
        if health.status != 200:
            print(f"FATAL: GET /health -> {health.status} {health.text[:200]}")
            return 2
    except CheckFailure as exc:
        print(f"FATAL: service not healthy at {args.base_url}: {exc}")
        return 2

    selected = []
    for cid, req, fn, kind in CHECKS:
        if args.only and not re.search(args.only, cid):
            continue
        if args.skip_restart and "restart" in cid:
            continue
        selected.append((cid, req, fn, kind))

    results = []
    passed = failed = skipped = policy_deviations = 0
    started = time.time()
    for cid, req, fn, kind in selected:
        t0 = time.perf_counter()
        try:
            fn(ctx)
            elapsed = time.perf_counter() - t0
            passed += 1
            tag = "PASS(policy)" if kind == "policy" else "PASS"
            results.append({"id": cid, "requirement": req, "kind": kind,
                            "status": "PASS", "elapsed_s": round(elapsed, 3)})
            print(f"{tag}  {cid}  [{req}]  ({elapsed:.2f}s)")
        except Exception as exc:  # noqa: BLE001
            elapsed = time.perf_counter() - t0
            if isinstance(exc, CheckFailure):
                msg = str(exc)
            else:
                msg = f"{type(exc).__name__}: {exc}"
                tb = traceback.format_exc(limit=4)
                msg += "\n" + tb.strip()
            if kind == "policy":
                # Lead refinement: a deviation from the specific planner policy
                # (max-weight/tie-newest/no-non-closing) is a policy-deviation finding
                # for lead/critic, not an automatic spec FAIL; rules 3/4 and loss are
                # enforced by the spec checks.
                policy_deviations += 1
                results.append({"id": cid, "requirement": req, "kind": kind,
                                "status": "POLICY_DEVIATION",
                                "elapsed_s": round(elapsed, 3), "error": msg})
                print(f"POLICY-DEVIATION  {cid}  [{req}]  ({elapsed:.2f}s)")
                print(f"      {msg}")
            else:
                failed += 1
                results.append({"id": cid, "requirement": req, "kind": kind,
                                "status": "FAIL", "elapsed_s": round(elapsed, 3),
                                "error": msg})
                print(f"FAIL  {cid}  [{req}]  ({elapsed:.2f}s)")
                print(f"      {msg}")
    api.close()
    total = time.time() - started
    print(f"\nSUMMARY: {passed} passed, {failed} failed, "
          f"{policy_deviations} policy-deviation(s), {skipped} skipped, "
          f"{len(selected)} selected in {total:.1f}s")
    if args.report:
        Path(args.report).write_text(json.dumps({
            "base_url": args.base_url,
            "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "passed": passed, "failed": failed,
            "policy_deviations": policy_deviations, "results": results,
        }, indent=2) + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
