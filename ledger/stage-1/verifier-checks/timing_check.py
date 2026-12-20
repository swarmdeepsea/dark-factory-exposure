#!/usr/bin/env python3
"""Stage-1 Exposure timing / volume / concurrency check (verifier-owned).

Drives the spec's data-volume limits and measures per-request latency against the
1 s (10 s for reset/import) limit, plus 50-in-flight concurrency. See runbook.md.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from common import (Api, CheckFailure, OPS, SCANNER, TEAM_TOKENS, default_reset,  # noqa: E402
                    describe, expect_fields, expect_status, make_reset)

LIMIT = 1.0
SLOW_RESET_LIMIT = 10.0


class Meter:
    def __init__(self):
        self.samples: list[tuple[str, float]] = []
        self.slow: list[str] = []
        self.errors: list[str] = []

    def record(self, label: str, elapsed: float, limit: float) -> None:
        self.samples.append((label, elapsed))
        if elapsed > limit + 1e-6:
            self.slow.append(f"{label}: {elapsed:.3f}s > {limit}s")

    def summary(self, label: str) -> None:
        if not self.samples:
            return
        vals = sorted(e for _, e in self.samples)
        p95 = vals[min(len(vals) - 1, int(len(vals) * 0.95))]
        print(f"[{label}] requests={len(vals)} max={max(vals):.3f}s "
              f"p95={p95:.3f}s mean={statistics.mean(vals):.3f}s "
              f"slow={len(self.slow)} errors={len(self.errors)}")


def post_timed(api: Api, meter: Meter, label: str, path: str, body, token: str,
               limit: float = LIMIT, key: str | None = "__auto__", timeout: float = 15.0):
    started = time.perf_counter()
    resp = api.post(path, body, token=token, key=key, limit=timeout, timeout=timeout)
    elapsed = time.perf_counter() - started
    meter.record(label, elapsed, limit)
    return resp


def get_timed(api: Api, meter: Meter, label: str, path: str, token: str,
              params: dict | None = None, limit: float = LIMIT, timeout: float = 15.0):
    started = time.perf_counter()
    resp = api.get(path, token=token, params=params, limit=timeout, timeout=timeout)
    elapsed = time.perf_counter() - started
    meter.record(label, elapsed, limit)
    return resp


def volume_stage(api: Api, meter: Meter) -> dict:
    """Full data-volume state: 20 teams, 300 deployments, 100 packages, 3000 releases,
    600 advisories, 30 packages per deployment, 180 plan days."""
    teams = [{"team_id": f"t{i:02d}", "token": f"vol-team-token-{i:02d}"}
             for i in range(20)]
    deployments = [{"deployment_id": f"d{i:03d}", "team_id": f"t{i % 20:02d}",
                    "criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6]}
                   for i in range(300)]
    reset = make_reset(teams, deployments, feed="vol-feed-token",
                       scanner="vol-scanner-token", ops="vol-ops-token")
    feed, scanner, ops = reset["feed_token"], reset["scanner_token"], reset["ops_token"]
    t0 = time.perf_counter()
    resp = post_timed(api, meter, "reset(300 dep)", "/_test/reset", reset, token=None,
                      limit=SLOW_RESET_LIMIT, key=None)
    expect_status(resp, 204, "volume reset")
    print(f"[volume] reset took {time.perf_counter() - t0:.3f}s")

    packages = [f"p{i:03d}" for i in range(100)]
    # 100 packages x 30 releases = 3000 releases. 0.5.0 is the running vulnerable version;
    # 1.0.0 .. 1.28.0 are newer releases (29 of them, including closing versions).
    aborted = False
    rel_count = 0
    for pkg in packages:
        versions = ["0.5.0"] + [f"1.{m}.0" for m in range(29)]
        for v in versions:
            resp = post_timed(api, meter, f"release {pkg} {v}", "/releases",
                              {"package": pkg, "version": v, "day": 0}, token=feed)
            if resp.status != 201:
                meter.errors.append(f"release {pkg} {v}: {describe(resp)}")
                aborted = True
                break
            rel_count += 1
            if len(meter.slow) > 3 or len(meter.errors) > 3:
                aborted = True
                break
        if aborted:
            break
    print(f"[volume] releases registered: {rel_count}/3000"
          f"{' (aborted early)' if aborted else ''}")
    if aborted:
        return {"aborted": True}

    adv_count = 0
    for pkg in packages:
        for j in range(6):
            aid = f"ADV-{pkg}-{j}"
            body = {"advisory_id": aid, "package": pkg,
                    "ranges": [{"introduced": "0.0.0", "fixed": "1.0.0"}],
                    "severity": 30, "likelihood": 100, "day": 0}
            resp = post_timed(api, meter, f"advisory {aid}", "/advisories", body,
                              token=feed)
            if resp.status != 201:
                meter.errors.append(f"advisory {aid}: {describe(resp)}")
                if len(meter.errors) > 3:
                    return {"aborted": True}
            else:
                adv_count += 1
            if len(meter.slow) > 3:
                return {"aborted": True}
    print(f"[volume] advisories registered: {adv_count}/600")

    running = [(pkg, "0.5.0") for pkg in packages[:30]]
    for i in range(300):
        dep = f"d{i:03d}"
        resp = post_timed(api, meter, f"scan {dep} (30 pkg)",
                          f"/deployments/{dep}/scans",
                          {"day": 0, "packages": [{"package": p, "version": v}
                                                  for p, v in running]},
                          token=scanner)
        if resp.status != 200:
            meter.errors.append(f"scan {dep}: {describe(resp)}")
            if len(meter.errors) > 3:
                return {"aborted": True}
        if len(meter.slow) > 3:
            return {"aborted": True}
    print("[volume] 300 scans of 30 packages each done; 54,000 exposures expected")

    expected_summary = {"day": 0, "open_exposures": 54000, "overdue": 0,
                        "exploited_open": 0, "risk": 54000 * 3 * 30}
    resp = get_timed(api, meter, "GET summary after scans", "/summary", token=ops)
    expect_status(resp, 200, "summary after scans")
    got = resp.json()
    if {k: got.get(k) for k in expected_summary} != expected_summary:
        meter.errors.append(f"summary after scans: want {expected_summary}, got {got}")
    resp = get_timed(api, meter, "GET exposures limit 500", "/exposures", token=ops,
                     params={"limit": 500})
    expect_status(resp, 200, "exposures at volume")
    page = resp.json()
    if len(page.get("exposures", [])) != 500 or page.get("has_more") is not True:
        meter.errors.append(
            f"exposures page at volume: len={len(page.get('exposures', []))} "
            f"has_more={page.get('has_more')}")

    # 180 plan days
    plan_days = 0
    for day in range(180):
        resp = post_timed(api, meter, f"plan day {day} (slots 100)", "/plans",
                          {"day": day, "slots": 100}, token=ops)
        if resp.status != 201:
            meter.errors.append(f"plan day {day}: {describe(resp)}")
            break
        plan = resp.json().get("plan", {})
        if len(plan.get("upgrades", [])) != 100:
            meter.errors.append(
                f"plan day {day}: expected 100 upgrades, got "
                f"{len(plan.get('upgrades', []))}")
            break
        plan_days += 1
        if len(meter.slow) > 3:
            break
    print(f"[volume] plan days completed: {plan_days}/180")

    resp = get_timed(api, meter, "GET summary day 179", "/summary", token=ops)
    expect_status(resp, 200, "summary at end")
    got = resp.json()
    want_end = {"day": 179, "open_exposures": 54000, "overdue": 0,
                "exploited_open": 0, "risk": 54000 * 3 * 30}
    if {k: got.get(k) for k in want_end} != want_end:
        meter.errors.append(f"summary at end: want {want_end}, got {got}")

    # Export (1 s limit) and import (10 s limit) of the full volume state.
    resp = get_timed(api, meter, "GET /_test/export at volume", "/_test/export",
                     token=None, limit=LIMIT)
    expect_status(resp, 200, "export at volume")
    doc = resp.json()
    size_mb = len(resp.text) / (1024 * 1024)
    print(f"[volume] export document size: {size_mb:.2f} MB")
    reset_small = default_reset()
    resp = post_timed(api, meter, "reset small before import", "/_test/reset",
                      reset_small, token=None, limit=SLOW_RESET_LIMIT, key=None)
    expect_status(resp, 204)
    resp = post_timed(api, meter, "POST /_test/import at volume", "/_test/import", doc,
                      token=None, limit=SLOW_RESET_LIMIT, key=None, timeout=20.0)
    expect_status(resp, 204, "import at volume")
    resp = get_timed(api, meter, "GET summary after import", "/summary", token=ops)
    expect_status(resp, 200)
    got = resp.json()
    if {k: got.get(k) for k in want_end} != want_end:
        meter.errors.append(f"summary after volume import: want {want_end}, got {got}")
    return {"aborted": False, "release_count": rel_count, "advisory_count": adv_count,
            "plan_days": plan_days, "export_mb": round(size_mb, 2)}


def concurrency_stage(api: Api, meter: Meter) -> None:
    """50 requests in flight: scans, then reads, then 50 distinct releases."""
    # 50 concurrent scans on 50 distinct deployments
    dep_ids = [f"c{i:02d}" for i in range(50)]
    teams = [{"team_id": "t1", "token": TEAM_TOKENS["t1"]}]
    deployments = [{"deployment_id": d, "team_id": "t1", "criticality": 3,
                    "windows": [0, 1, 2, 3, 4, 5, 6]} for d in dep_ids]
    reset = make_reset(teams, deployments, feed="conc-feed-token",
                       scanner="conc-scanner-token", ops="conc-ops-token")
    resp = post_timed(api, meter, "concurrency reset", "/_test/reset", reset,
                      token=None, limit=SLOW_RESET_LIMIT, key=None)
    expect_status(resp, 204)
    feed, scanner, ops = reset["feed_token"], reset["scanner_token"], reset["ops_token"]
    for v in ("1.0.0", "1.2.0"):
        resp = post_timed(api, meter, f"concurrency release {v}", "/releases",
                          {"package": "libz", "version": v, "day": 0}, token=feed)
        expect_status(resp, 201)
    resp = post_timed(api, meter, "concurrency advisory", "/advisories",
                      {"advisory_id": "A1", "package": "libz",
                       "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                       "severity": 50, "likelihood": 100, "day": 0}, token=feed)
    expect_status(resp, 201)

    barrier = threading.Barrier(50)
    times: list[float] = []
    errors: list[str] = []

    def scan_worker(i: int):
        a = Api(meter_base_url[0])
        try:
            barrier.wait(timeout=10)
            body = {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}
            t0 = time.perf_counter()
            r = a.post(f"/deployments/{dep_ids[i]}/scans", body, token=scanner,
                       key=f"conc-scan-{i}", limit=15.0, timeout=15.0)
            el = time.perf_counter() - t0
            times.append(el)
            if r.status != 200:
                errors.append(f"scan {i}: {describe(r)}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"scan {i}: {exc}")
        finally:
            a.close()

    with ThreadPoolExecutor(max_workers=50) as pool:
        list(pool.map(scan_worker, range(50)))
    meter.samples.extend(("concurrent scan", t) for t in times)
    for t in times:
        if t > LIMIT + 1e-6:
            meter.slow.append(f"concurrent scan: {t:.3f}s > 1s")
    print(f"[concurrency] 50 concurrent scans: max={max(times) if times else 0:.3f}s")

    # 50 concurrent reads after the scans
    barrier = threading.Barrier(50)
    times = []
    expected = {"day": 0, "open_exposures": 50, "overdue": 0, "exploited_open": 0,
                "risk": 50 * 3 * 50}

    def read_worker(i: int):
        a = Api(meter_base_url[0])
        try:
            barrier.wait(timeout=10)
            t0 = time.perf_counter()
            if i % 2 == 0:
                r = a.get("/summary", token=ops, limit=15.0, timeout=15.0)
                ok = r.status == 200 and {k: r.json().get(k) for k in expected} == expected
            else:
                r = a.get("/exposures", token=ops, params={"limit": 500}, limit=15.0,
                          timeout=15.0)
                ok = r.status == 200 and len(r.json().get("exposures", [])) == 50
            el = time.perf_counter() - t0
            times.append(el)
            if not ok:
                errors.append(f"read {i}: {describe(r)[:160]}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"read {i}: {exc}")
        finally:
            a.close()

    with ThreadPoolExecutor(max_workers=50) as pool:
        list(pool.map(read_worker, range(50)))
    meter.samples.extend(("concurrent read", t) for t in times)
    for t in times:
        if t > LIMIT + 1e-6:
            meter.slow.append(f"concurrent read: {t:.3f}s > 1s")
    print(f"[concurrency] 50 concurrent reads: max={max(times) if times else 0:.3f}s")
    meter.errors.extend(errors[:5])

    # 50 concurrent distinct releases on a fresh state
    resp = post_timed(api, meter, "concurrency reset 2", "/_test/reset",
                      make_reset(teams, [], feed="conc-feed-token",
                                 scanner="conc-scanner-token", ops="conc-ops-token"),
                      token=None, limit=SLOW_RESET_LIMIT, key=None)
    expect_status(resp, 204)
    barrier = threading.Barrier(50)
    times = []
    errors = []

    def rel_worker(i: int):
        a = Api(meter_base_url[0])
        try:
            barrier.wait(timeout=10)
            t0 = time.perf_counter()
            r = a.post("/releases", {"package": f"c{i:02d}", "version": "1.0.0", "day": 0},
                       token=feed, key=f"conc-rel-{i}", limit=15.0, timeout=15.0)
            el = time.perf_counter() - t0
            times.append(el)
            if r.status != 201:
                errors.append(f"release {i}: {describe(r)}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"release {i}: {exc}")
        finally:
            a.close()

    with ThreadPoolExecutor(max_workers=50) as pool:
        list(pool.map(rel_worker, range(50)))
    meter.samples.extend(("concurrent release", t) for t in times)
    for t in times:
        if t > LIMIT + 1e-6:
            meter.slow.append(f"concurrent release: {t:.3f}s > 1s")
    print(f"[concurrency] 50 concurrent releases: max={max(times) if times else 0:.3f}s "
          f"201s={50 - len(errors)}/50")
    meter.errors.extend(errors[:5])


meter_base_url = [""]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--skip-volume", action="store_true",
                        help="skip the 3000-release/600-advisory/180-day volume stage")
    parser.add_argument("--skip-concurrency", action="store_true")
    args = parser.parse_args()
    meter_base_url[0] = args.base_url.rstrip("/")
    api = Api(args.base_url)
    meter = Meter()
    try:
        health = api.get("/health", token=None, limit=10.0, timeout=10.0)
        if health.status != 200:
            print(f"FATAL: /health -> {health.status}")
            return 2
        if not args.skip_volume:
            print("=== volume stage ===")
            started = time.perf_counter()
            info = volume_stage(api, meter)
            print(f"[volume] stage took {time.perf_counter() - started:.1f}s: {info}")
            meter.summary("volume")
        if not args.skip_concurrency:
            print("=== concurrency stage ===")
            concurrency_stage(api, meter)
            meter.summary("concurrency")
    except CheckFailure as exc:
        meter.errors.append(str(exc))
        print(f"FAIL: {exc}")
    finally:
        api.close()
    ok = not meter.slow and not meter.errors
    if meter.slow:
        print(f"FAIL: {len(meter.slow)} request(s) over the latency limit:")
        for line in meter.slow[:10]:
            print("  " + line)
    if meter.errors:
        print(f"FAIL: {len(meter.errors)} functional error(s):")
        for line in meter.errors[:10]:
            print("  " + line)
    print("TIMING CHECK:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
