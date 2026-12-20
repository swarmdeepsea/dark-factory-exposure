#!/usr/bin/env python3
"""Stage-4 Exposure timing / volume / concurrency check (verifier-owned).

Full data volume across all four ecosystems with shared-slot plans, a yank and a freeze,
180 plan days, export/import at volume, and 50 requests in flight. See runbook.md.
"""
from __future__ import annotations

import argparse
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import versions_s2 as V  # noqa: E402
from common import (Api, CheckFailure, expect_status, make_reset)  # noqa: E402

LIMIT = 1.0
SLOW_RESET_LIMIT = 10.0
BASE_URL: list[str] = [""]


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
        top = sorted(self.samples, key=lambda x: x[1], reverse=True)[:4]
        print(f"[{label}] requests={len(vals)} max={max(vals):.3f}s "
              f"p95={p95:.3f}s mean={statistics.mean(vals):.3f}s "
              f"slow={len(self.slow)} errors={len(self.errors)} "
              f"top4={[(l, round(t, 3)) for l, t in top]}")


def post_timed(api: Api, meter: Meter, label, path, body, token, limit=LIMIT,
               key="__auto__", timeout=15.0):
    t0 = time.perf_counter()
    resp = api.post(path, body, token=token, key=key, limit=timeout, timeout=timeout)
    el = time.perf_counter() - t0
    meter.record(label, el, limit)
    return resp


def get_timed(api: Api, meter: Meter, label, path, token, params=None, limit=LIMIT,
              timeout=15.0):
    t0 = time.perf_counter()
    resp = api.get(path, token=token, params=params, limit=timeout, timeout=timeout)
    el = time.perf_counter() - t0
    meter.record(label, el, limit)
    return resp


def slot_cost(upgrades: list[dict]) -> int:
    plain = 0
    groups = set()
    for u in upgrades:
        if u["ecosystem"] == "plain":
            plain += 1
        else:
            groups.add((u["ecosystem"], u["package"],
                        V.key(u["ecosystem"], u["version"])))
    return plain + len(groups)


def volume_stage(api: Api, meter: Meter) -> dict:
    teams = [{"team_id": f"t{i:02d}", "token": f"vol2-team-token-{i:02d}"}
             for i in range(20)]
    deployments = [{"deployment_id": f"d{i:03d}", "team_id": f"t{i % 20:02d}",
                    "criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6]}
                   for i in range(300)]
    reset = make_reset(teams, deployments, feed="vol2-feed", scanner="vol2-scanner",
                       ops="vol2-ops")
    feed, scanner, ops = reset["feed_token"], reset["scanner_token"], reset["ops_token"]
    r = post_timed(api, meter, "reset(300 dep)", "/_test/reset", reset, token=None,
                   limit=SLOW_RESET_LIMIT, key=None)
    expect_status(r, 204, "volume reset")

    ecos = ["plain", "wren", "heron", "crane"]

    def versions(eco: str) -> tuple[str, list[str]]:
        if eco in ("plain", "wren"):
            return "0.5.0", [f"1.{m}.0" for m in range(29)]
        return "0.5", [f"1.{m}" for m in range(29)]

    packages = []
    for i in range(100):
        eco = ecos[i // 25]
        pkg = f"p{i:03d}"
        run_v, closing = versions(eco)
        packages.append((eco, pkg, run_v, closing))

    aborted = False
    rel_count = 0
    pkgs_by_eco = {}
    for idx, (eco, pkg, run_v, closing) in enumerate(packages):
        pkgs_by_eco.setdefault(eco, []).append(pkg)
    next_pkg = {}
    for eco, lst in pkgs_by_eco.items():
        for j, pkg in enumerate(lst):
            next_pkg[(eco, pkg)] = lst[(j + 1) % len(lst)]
    for eco, pkg, run_v, closing in packages:
        for v in [run_v] + closing:
            reqs = [] if v == run_v else [{
                "package": next_pkg[(eco, pkg)],
                "range": {"introduced": None, "fixed": None}}]
            r = post_timed(api, meter, f"release {eco} {pkg} {v}", "/releases",
                           {"ecosystem": eco, "package": pkg, "version": v, "day": 0,
                            "requires": reqs},
                           token=feed)
            if r.status != 201:
                meter.errors.append(f"release {eco} {pkg} {v}: {r.status} {r.text[:120]}")
                aborted = True
                break
            rel_count += 1
            if len(meter.slow) > 3 or len(meter.errors) > 3:
                aborted = True
                break
        if aborted:
            break
    print(f"[volume] releases registered: {rel_count}/3000")
    if aborted:
        return {"aborted": True}

    adv_count = 0
    for eco, pkg, run_v, closing in packages:
        intro = "0.0.0" if eco in ("plain", "wren") else "0.0"
        fixed = "1.0.0" if eco in ("plain", "wren") else "1.0"
        for j in range(6):
            aid = f"ADV2-{pkg}-{j}"
            r = post_timed(api, meter, f"advisory {aid}", "/advisories", {
                "advisory_id": aid, "ecosystem": eco, "package": pkg,
                "ranges": [{"introduced": intro, "fixed": fixed}],
                "severity": 30, "likelihood": 100, "day": 0}, token=feed)
            if r.status != 201:
                meter.errors.append(f"advisory {aid}: {r.status} {r.text[:120]}")
                if len(meter.errors) > 3:
                    return {"aborted": True}
            else:
                adv_count += 1
            if len(meter.slow) > 3:
                return {"aborted": True}
    print(f"[volume] advisories registered: {adv_count}/600")

    # each deployment runs the first 30 packages (25 plain + 5 wren) at running version
    running = [(eco, pkg, run_v) for eco, pkg, run_v, _ in packages[:30]]
    for i in range(300):
        dep = f"d{i:03d}"
        r = post_timed(api, meter, f"scan {dep} (30 pkg)", f"/deployments/{dep}/scans",
                       {"day": 0, "packages": [
                           {"ecosystem": e, "package": p, "version": v}
                           for e, p, v in running]}, token=scanner)
        if r.status != 200:
            meter.errors.append(f"scan {dep}: {r.status} {r.text[:120]}")
            if len(meter.errors) > 3:
                return {"aborted": True}
        if len(meter.slow) > 3:
            return {"aborted": True}
    print("[volume] 300 scans x 30 packages (54,000 exposures) done")

    # stage-2 yank + freeze at volume (day 0; no effect on summary counts)
    r = post_timed(api, meter, "yank p000 1.28.0", "/yanks",
                   {"ecosystem": "plain", "package": "p000", "version": "1.28.0",
                    "day": 0}, token=feed)
    expect_status(r, 200, "volume yank")
    r = post_timed(api, meter, "freeze d000 0..200", "/freezes",
                   {"deployment_id": "d000", "from": 0, "until": 200, "day": 0},
                   token=ops)
    expect_status(r, 201, "volume freeze")

    want_summary = {"day": 0, "open_exposures": 54000, "overdue": 0,
                    "exploited_open": 0, "risk": 54000 * 3 * 30}
    r = get_timed(api, meter, "GET summary after scans", "/summary", token=ops)
    expect_status(r, 200, "summary")
    got = r.json()
    if {k: got.get(k) for k in want_summary} != want_summary:
        meter.errors.append(f"summary: want {want_summary}, got {got}")
    r = get_timed(api, meter, "GET summary?as_of=0 at volume", "/summary", token=ops,
                  params={"as_of": 0})
    expect_status(r, 200, "summary as_of 0")
    got = r.json()
    if {k: got.get(k) for k in want_summary} != want_summary:
        meter.errors.append(f"summary as_of 0: want {want_summary}, got {got}")
    r = get_timed(api, meter, "GET exposures?as_of=0 limit 500", "/exposures",
                  token=ops, params={"as_of": 0, "limit": 500})
    expect_status(r, 200, "exposures as_of 0")
    page0 = r.json()
    if len(page0.get("exposures", [])) != 500 or page0.get("has_more") is not True:
        meter.errors.append("exposures as_of=0 page wrong")

    plan_days = 0
    for day in range(180):
        r = post_timed(api, meter, f"plan day {day} (slots 1)", "/plans",
                       {"day": day, "slots": 1}, token=ops)
        if r.status != 201:
            meter.errors.append(f"plan day {day}: {r.status} {r.text[:120]}")
            break
        ups = r.json().get("plan", {}).get("upgrades", [])
        try:
            cost = slot_cost(ups)
        except Exception as exc:  # noqa: BLE001
            meter.errors.append(f"plan day {day}: bad upgrade shape {exc}")
            break
        if cost > 1 or cost == 0:
            meter.errors.append(f"plan day {day}: slot cost {cost}, {len(ups)} upgrades")
            break
        plan_days += 1
        if len(meter.errors) > 3:
            break
    print(f"[volume] plan days completed: {plan_days}/180")

    want_end = {"day": 179, "open_exposures": 54000, "overdue": 0,
                "exploited_open": 0, "risk": 54000 * 3 * 30}
    r = get_timed(api, meter, "GET summary day 179", "/summary", token=ops)
    expect_status(r, 200)
    got = r.json()
    if {k: got.get(k) for k in want_end} != want_end:
        meter.errors.append(f"summary end: want {want_end}, got {got}")
    want_90 = {"day": 90, "open_exposures": 54000, "overdue": 0,
               "exploited_open": 0, "risk": 54000 * 3 * 30}
    r = get_timed(api, meter, "GET summary?as_of=90 at volume", "/summary", token=ops,
                  params={"as_of": 90})
    expect_status(r, 200, "summary as_of 90")
    got = r.json()
    if {k: got.get(k) for k in want_90} != want_90:
        meter.errors.append(f"summary as_of 90: want {want_90}, got {got}")
    r = get_timed(api, meter, "GET exposures?as_of=90 limit 500", "/exposures",
                  token=ops, params={"as_of": 90, "limit": 500})
    expect_status(r, 200, "exposures as_of 90")
    page90 = r.json()
    if len(page90.get("exposures", [])) != 500 or page90.get("has_more") is not True:
        meter.errors.append("exposures as_of=90 page wrong")
    r = get_timed(api, meter, "GET deployment d000?as_of=90", "/deployments/d000",
                  token=ops, params={"as_of": 90})
    expect_status(r, 200, "deployment as_of 90")
    dep90 = r.json().get("deployment", {})
    if len(dep90.get("packages", [])) != 30 or dep90.get("last_scan_day") != 0:
        meter.errors.append(f"deployment as_of 90 wrong: {dep90}")
    r = get_timed(api, meter, "GET summary?as_of=180 invalid", "/summary", token=ops,
                  params={"as_of": 180})
    if r.status != 422:
        meter.errors.append(f"summary as_of 180 expected 422, got {r.status}")

    r = get_timed(api, meter, "GET /_test/export at volume", "/_test/export", token=None)
    expect_status(r, 200, "export at volume")
    doc = r.json()
    size_mb = len(r.text) / (1024 * 1024)
    print(f"[volume] export document size: {size_mb:.2f} MB")
    r = post_timed(api, meter, "reset small before import", "/_test/reset",
                   {"teams": [], "deployments": [], "feed_token": "rsf",
                    "scanner_token": "rss", "ops_token": "rso"}, token=None,
                   limit=SLOW_RESET_LIMIT, key=None)
    expect_status(r, 204)
    r = post_timed(api, meter, "POST /_test/import at volume", "/_test/import", doc,
                   token=None, limit=SLOW_RESET_LIMIT, key=None, timeout=20.0)
    expect_status(r, 204, "import at volume")
    r = get_timed(api, meter, "GET summary after import", "/summary", token=ops)
    expect_status(r, 200)
    got = r.json()
    if {k: got.get(k) for k in want_end} != want_end:
        meter.errors.append(f"summary after import: want {want_end}, got {got}")

    # ---- stage-4 features at full volume: amendment, withdrawal, acceptance,
    # known/as_of reads, accepted-aware plan, export/import of full history ----
    r = post_timed(api, meter, "amend advisory at volume", "/advisories/ADV2-p000-0/amendments",
                   {"day": 179, "severity": 35}, token=feed)
    expect_status(r, 200, "volume amendment")
    r = post_timed(api, meter, "withdraw advisory at volume", "/advisories/ADV2-p001-0/withdrawal",
                   {"day": 179}, token=feed)
    expect_status(r, 200, "volume withdrawal")
    r = post_timed(api, meter, "accept exposure at volume", "/acceptances",
                   {"deployment_id": "d001", "advisory_id": "ADV2-p000-0",
                    "until": 400, "day": 179}, token=ops)
    expect_status(r, 201, "volume acceptance")
    for label, path, params in [
        ("known exposures volume", "/exposures", {"as_of": 90, "known": 179, "limit": 500}),
        ("known summary volume", "/summary", {"as_of": 90, "known": 179}),
        ("known current summary volume", "/summary", {"as_of": 179, "known": 179}),
        ("known current exposures volume", "/exposures",
         {"as_of": 179, "known": 179, "limit": 500}),
        ("deployment as_of volume", "/deployments/d000", {"as_of": 90}),
    ]:
        r = get_timed(api, meter, label, path, token=ops, params=params)
        expect_status(r, 200, label)
    r = get_timed(api, meter, "known 180 invalid", "/summary", token=ops,
                  params={"as_of": 179, "known": 180})
    if r.status != 422:
        meter.errors.append(f"known 180 expected 422 got {r.status}")
    r = get_timed(api, meter, "known without as_of invalid", "/summary", token=ops,
                  params={"known": 179})
    if r.status != 422:
        meter.errors.append(f"known without as_of expected 422 got {r.status}")
    r = post_timed(api, meter, "release day180 at volume", "/releases",
                   {"package": "newpkg", "version": "1.0.0", "day": 180}, token=feed)
    expect_status(r, 201, "volume day180 release")
    r = post_timed(api, meter, "plan day180 (accepted-aware)", "/plans",
                   {"day": 180, "slots": 1}, token=ops)
    expect_status(r, 201, "volume plan day180")
    r = get_timed(api, meter, "summary before export after new events", "/summary",
                  token=ops)
    expect_status(r, 200)
    saved_summary = r.json()
    r = get_timed(api, meter, "GET /_test/export after stage-4 events", "/_test/export",
                  token=None)
    expect_status(r, 200, "stage-4 volume export")
    doc4 = r.json()
    size4 = len(r.text) / (1024 * 1024)
    r = post_timed(api, meter, "reset small before stage-4 import", "/_test/reset",
                   {"teams": [], "deployments": [], "feed_token": "rsf",
                    "scanner_token": "rss", "ops_token": "rso"}, token=None,
                   limit=SLOW_RESET_LIMIT, key=None)
    expect_status(r, 204)
    r = post_timed(api, meter, "POST /_test/import stage-4 volume", "/_test/import",
                   doc4, token=None, limit=SLOW_RESET_LIMIT, key=None, timeout=20.0)
    expect_status(r, 204, "stage-4 volume import")
    r = get_timed(api, meter, "GET summary after stage-4 import", "/summary", token=ops)
    expect_status(r, 200)
    if r.json() != saved_summary:
        meter.errors.append(f"stage-4 import summary mismatch: {r.json()} != "
                            f"{saved_summary}")
    return {"aborted": False, "releases": rel_count, "advisories": adv_count,
            "plan_days": plan_days, "export_mb": round(size_mb, 2),
            "stage4_export_mb": round(size4, 2)}


def concurrency_stage(api: Api, meter: Meter) -> None:
    teams = [{"team_id": "t1", "token": "conc2-t1"}]
    deployments = [{"deployment_id": f"c{i:02d}", "team_id": "t1", "criticality": 3,
                    "windows": [0, 1, 2, 3, 4, 5, 6]} for i in range(50)]
    reset = make_reset(teams, deployments, feed="conc2-feed", scanner="conc2-scanner",
                       ops="conc2-ops")
    r = post_timed(api, meter, "concurrency reset", "/_test/reset", reset, token=None,
                   limit=SLOW_RESET_LIMIT, key=None)
    expect_status(r, 204)
    feed, scanner, ops = reset["feed_token"], reset["scanner_token"], reset["ops_token"]
    for eco, pkg, v1, v2 in [("plain", "libz", "1.0.0", "1.2.0"),
                             ("wren", "libz", "1.0.0", "1.2.0")]:
        for v in (v1, v2):
            r = post_timed(api, meter, f"concurrency release {eco} {v}", "/releases",
                           {"ecosystem": eco, "package": pkg, "version": v, "day": 0},
                           token=feed)
            expect_status(r, 201)
        r = post_timed(api, meter, "concurrency advisory", "/advisories", {
            "advisory_id": f"AC-{eco}", "ecosystem": eco, "package": pkg,
            "ranges": [{"introduced": v1, "fixed": v2}],
            "severity": 50, "likelihood": 100, "day": 0}, token=feed)
        expect_status(r, 201)
    barrier = threading.Barrier(50)
    times: list[float] = []
    errors: list[str] = []

    def scan_worker(i: int):
        a = Api(BASE_URL[0])
        try:
            barrier.wait(timeout=10)
            body = {"day": 0, "packages": [
                {"ecosystem": "plain", "package": "libz", "version": "1.0.0"},
                {"ecosystem": "wren", "package": "libz", "version": "1.0.0"}]}
            t0 = time.perf_counter()
            r = a.post(f"/deployments/c{i:02d}/scans", body, token=scanner,
                       key=f"c2-scan-{i}", limit=15.0, timeout=15.0)
            el = time.perf_counter() - t0
            times.append(el)
            if r.status != 200:
                errors.append(f"scan {i}: {r.status} {r.text[:100]}")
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

    expected = {"day": 0, "open_exposures": 100, "overdue": 0, "exploited_open": 0,
                "risk": 100 * 3 * 50}
    barrier = threading.Barrier(50)
    times = []

    def read_worker(i: int):
        a = Api(BASE_URL[0])
        try:
            barrier.wait(timeout=10)
            t0 = time.perf_counter()
            if i % 2 == 0:
                r = a.get("/summary", token=ops, limit=15.0, timeout=15.0)
                ok = r.status == 200 and {k: r.json().get(k) for k in expected} == expected
            else:
                r = a.get("/exposures", token=ops, params={"limit": 500},
                          limit=15.0, timeout=15.0)
                ok = r.status == 200 and len(r.json().get("exposures", [])) == 100
            el = time.perf_counter() - t0
            times.append(el)
            if not ok:
                errors.append(f"read {i}: {r.status}")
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

    # 50 concurrent same-day plan requests -> one 201, rest already_planned
    barrier = threading.Barrier(50)
    times = []
    statuses: list[int] = []

    def plan_worker(i: int):
        a = Api(BASE_URL[0])
        try:
            barrier.wait(timeout=10)
            t0 = time.perf_counter()
            r = a.post("/plans", {"day": 1, "slots": 1}, token=ops,
                       key=f"c2-plan-{i}", limit=15.0, timeout=15.0)
            el = time.perf_counter() - t0
            times.append(el)
            statuses.append(r.status)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"plan {i}: {exc}")
        finally:
            a.close()

    with ThreadPoolExecutor(max_workers=50) as pool:
        list(pool.map(plan_worker, range(50)))
    meter.samples.extend(("concurrent plan", t) for t in times)
    for t in times:
        if t > LIMIT + 1e-6:
            meter.slow.append(f"concurrent plan: {t:.3f}s > 1s")
    print(f"[concurrency] 50 concurrent plans: max={max(times) if times else 0:.3f}s "
          f"201s={statuses.count(201)} 409s={statuses.count(409)}")
    if statuses.count(201) != 1 or statuses.count(409) != 49:
        meter.errors.append(f"concurrent plan statuses: 201={statuses.count(201)} "
                            f"409={statuses.count(409)}")
    meter.errors.extend(errors[:5])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--skip-volume", action="store_true")
    parser.add_argument("--skip-concurrency", action="store_true")
    args = parser.parse_args()
    BASE_URL[0] = args.base_url.rstrip("/")
    api = Api(args.base_url)
    meter = Meter()
    try:
        h = api.get("/health", token=None, limit=10.0, timeout=10.0)
        if h.status != 200:
            print(f"FATAL: /health -> {h.status}")
            return 2
        if not args.skip_volume:
            print("=== volume stage ===")
            t0 = time.perf_counter()
            info = volume_stage(api, meter)
            print(f"[volume] stage took {time.perf_counter() - t0:.1f}s: {info}")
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
    print("TIMING CHECK S4:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
