"""Stage-3 verifier checks: release requirements, via/top-level graph,
joint rule-3 requirement validity and rule-4 closure sets, as_of history,
stage-2/stage-1 legacy imports, stage-3 export/import/restart, dashboard HTTP.
"""
from __future__ import annotations

import copy
import itertools
import json
from pathlib import Path

import versions_s2 as V
from common import (FEED, OPS, SCANNER, TEAM_TOKENS, CheckFailure, Ctx, expect_equal,
                    expect_error, expect_fields, expect_ok, expect_status, expect_true,
                    make_reset, run_cases)
from checks_s2 import (_all, _deps, _reset, s2_advisory, s2_freeze, s2_release,
                       s2_scan, s2_yank)
from registry import check

FIX = Path(__file__).resolve().parent / "fixtures"
ECOSYSTEMS = ("plain", "wren", "heron", "crane")


def s3_release(ctx: Ctx, eco, package, version, day=0, requires=None, token=None):
    body = {"package": package, "version": version, "day": day}
    if eco is not None:
        body["ecosystem"] = eco
    if requires is not None:
        body["requires"] = requires
    return ctx.post("/releases", body, token=token or ctx.feed)


def req(pkg, intro=None, fixed=None):
    return {"package": pkg, "range": {"introduced": intro, "fixed": fixed}}


# --------------------------------------------------------- requirement helpers

def find_release(releases: dict, eco: str, pkg: str, version_text: str):
    """Release record matching version by ecosystem same-version order, or None."""
    for rel in releases.get((eco, pkg), []):
        if V.same(eco, rel["version"], version_text):
            return rel
    return None


def requires_of(releases: dict, eco: str, pkg: str, version_text: str) -> list[dict]:
    rel = find_release(releases, eco, pkg, version_text)
    return copy.deepcopy(rel["requires"]) if rel else []


def compute_via(running: dict, releases: dict) -> dict[tuple[str, str], list[str]]:
    """running: {(eco, pkg): version_text}; returns node -> sorted top-level package names."""
    nodes = sorted(running)
    edges: dict[tuple[str, str], set[tuple[str, str]]] = {n: set() for n in nodes}
    indeg = {n: 0 for n in nodes}
    for (eco, pkg) in nodes:
        for r in requires_of(releases, eco, pkg, running[(eco, pkg)]):
            target = (eco, r["package"])
            if target in running and target not in edges[(eco, pkg)]:
                edges[(eco, pkg)].add(target)
                indeg[target] += 1
    tops = [n for n in nodes if indeg[n] == 0]

    def reachable(src):
        seen, stack = set(), [src]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(edges[cur] - seen)
        return seen

    out = {}
    reach = {t: reachable(t) for t in tops}
    for n in nodes:
        names = sorted({t[1] for t in tops if n in reach[t]})
        out[n] = names
    return out


def rule3_errors(upgrades: list[dict], day: int, slots: int,
                 running: dict, windows: dict, frozen, releases: dict,
                 yanked: set, require_check: bool = True) -> list[str]:
    """Base rule-3 violations plus requirement validity after joint upgrades."""
    errs = []
    seen = set()
    cost_plain, groups = 0, set()
    per_dep: dict[str, dict[tuple[str, str], str]] = {}
    for u in upgrades:
        if not isinstance(u, dict):
            errs.append(f"upgrade not object {u!r}")
            continue
        for f in ("deployment_id", "ecosystem", "package", "version"):
            if not isinstance(u.get(f), str):
                errs.append(f"upgrade {f} not string {u!r}")
        if errs and any("upgrade " in e for e in errs[-3:]):
            if not all(isinstance(u.get(f), str)
                       for f in ("deployment_id", "ecosystem", "package", "version")):
                continue
        dep, eco, pkg, ver = (u["deployment_id"], u["ecosystem"], u["package"],
                              u["version"])
        if eco not in ECOSYSTEMS:
            errs.append(f"bad ecosystem {eco}")
            continue
        if dep not in running:
            errs.append(f"unknown deployment {dep}")
            continue
        if day % 7 not in windows[dep]:
            errs.append(f"{u} outside windows on day {day}")
        if frozen(dep, day):
            errs.append(f"{u} frozen deployment on day {day}")
        if (eco, pkg) not in running[dep]:
            errs.append(f"{u} package not run by {dep}")
            continue
        running_ver = running[dep][(eco, pkg)]
        rel = find_release(releases, eco, pkg, ver)
        if rel is None:
            errs.append(f"{u} version not released")
            continue
        if V.compare(eco, rel["version"], running_ver) <= 0:
            errs.append(f"{u} not newer than {running_ver}")
        if (eco, pkg, V.key(eco, rel["version"])) in yanked:
            errs.append(f"{u} targets yanked release")
        pair = (dep, eco, pkg)
        if pair in seen:
            errs.append(f"duplicate upgrade {pair}")
        seen.add(pair)
        if eco == "plain":
            cost_plain += 1
        else:
            groups.add((eco, pkg, V.key(eco, rel["version"])))
        per_dep.setdefault(dep, {})[(eco, pkg)] = rel["version"]
    cost = cost_plain + len(groups)
    if cost > slots:
        errs.append(f"slot cost {cost} > slots {slots}")
    if require_check and not errs:
        for dep, upgrades_map in per_dep.items():
            old = running[dep]
            new = dict(old)
            new.update(upgrades_map)
            upgraded = set(upgrades_map)
            # every requirement of an upgraded package holds
            for key in upgraded:
                eco, pkg = key
                for r in requires_of(releases, eco, pkg, new[key]):
                    rkey = (eco, r["package"])
                    if rkey not in new:
                        errs.append(f"{dep}: requirement {pkg}->{r['package']} not run")
                    elif not V.inside(eco, new[rkey], [r["range"]]):
                        errs.append(
                            f"{dep}: requirement of upgraded {eco} {pkg} on "
                            f"{r['package']} not held by {new[rkey]}")
            # every requirement on an upgraded package holds
            for qkey, qver in new.items():
                qeco, qpkg = qkey
                for r in requires_of(releases, qeco, qpkg, qver):
                    rkey = (qeco, r["package"])
                    if rkey in upgraded:
                        if not V.inside(qeco, new[rkey], [r["range"]]):
                            errs.append(
                                f"{dep}: requirement on upgraded {rkey} from "
                                f"{qpkg} not held by {new[rkey]}")
    return errs


def slot_cost(upgrades: list[dict], releases: dict) -> int:
    plain, groups = 0, set()
    for u in upgrades:
        eco = u["ecosystem"]
        if eco == "plain":
            plain += 1
        else:
            rel = find_release(releases, eco, u["package"], u["version"])
            key = V.key(eco, rel["version"]) if rel else V.key(eco, u["version"])
            groups.add((eco, u["package"], key))
    return plain + len(groups)


def candidate_upgrades_for(dep: str, plan_upgrades: list[dict], running: dict,
                           releases: dict, yanked: set) -> dict[tuple[str, str], list[str]]:
    """For each running package of dep with no upgrade in plan, list released non-yanked
    newer release version texts (ascending ecosystem order)."""
    planned = {(u["ecosystem"], u["package"]) for u in plan_upgrades
               if u["deployment_id"] == dep}
    out = {}
    for (eco, pkg), ver in running[dep].items():
        if (eco, pkg) in planned:
            continue
        cands = []
        for rel in releases.get((eco, pkg), []):
            if V.compare(eco, rel["version"], ver) <= 0:
                continue
            if (eco, pkg, V.key(eco, rel["version"])) in yanked:
                continue
            cands.append(rel["version"])
        if cands:
            cands = sorted(set(cands), key=V.sort_key(eco))
            out[(eco, pkg)] = cands
    return out


def find_closing_set(dep: str, aid: str, adv: dict, plan_upgrades: list[dict],
                     day: int, slots: int, running: dict, windows: dict, frozen,
                     releases: dict, yanked: set, max_sets: int = 1):
    """Return minimal-size upgrade sets S for dep (not in plan) such that plan+S obeys
    rule 3, slot cost <= slots, and exposure (dep,aid) closes; [] if none."""
    eco = adv["ecosystem"]
    pkg = adv["package"]
    if day % 7 not in windows[dep] or frozen(dep, day):
        return []
    planned = {(u["ecosystem"], u["package"]): u for u in plan_upgrades
               if u["deployment_id"] == dep}
    if (eco, pkg) in planned:
        return []
    current = running[dep][(eco, pkg)]
    cands = candidate_upgrades_for(dep, plan_upgrades, running, releases, yanked)
    closing_versions = [v for v in cands.get((eco, pkg), [])
                        if not V.inside(eco, v, adv["ranges"])]
    if not closing_versions:
        return []
    other_keys = sorted(k for k in cands if k != (eco, pkg))
    options = [closing_versions] + [cands[k] for k in other_keys]
    found: list[list[dict]] = []
    # enumerate combinations by total number of upgrades (minimal first)
    keys = [(eco, pkg)] + other_keys
    ranges = [range(len(o) + 1) for o in options]  # 0 = no upgrade for that package
    all_products = itertools.product(*ranges)
    by_size: dict[int, list] = {}
    for choice in all_products:
        chosen = [(keys[i], options[i][choice[i] - 1])
                  for i in range(len(keys)) if choice[i] > 0]
        if not any(k == (eco, pkg) for k, _ in chosen):
            continue
        by_size.setdefault(len(chosen), []).append(chosen)
    for size in sorted(by_size):
        for chosen in by_size[size]:
            add = [{"deployment_id": dep, "ecosystem": k[0], "package": k[1],
                    "version": v} for k, v in chosen]
            combined = list(plan_upgrades) + add
            if slot_cost(combined, releases) > slots:
                continue
            if rule3_errors(combined, day, slots, running, windows, frozen,
                            releases, yanked):
                continue
            # exposure closes: version of exposure package in combined not inside ranges
            new_ver = None
            for u in combined:
                if u["deployment_id"] == dep and u["ecosystem"] == eco \
                        and u["package"] == pkg:
                    rel = find_release(releases, eco, pkg, u["version"])
                    new_ver = rel["version"]
            if new_ver is None or V.inside(eco, new_ver, adv["ranges"]):
                continue
            found.append(add)
            if len(found) >= max_sets:
                return found
        if found:
            return found
    return []


def check_s3_plan(plan: dict, day: int, slots: int, running: dict, windows: dict,
                  frozen, releases: dict, yanked: set, advisories: dict,
                  require_closing_optional: bool = False):
    """Hard stage-3 rule 3 (incl. requirements) and rule 4 (closure sets) validation.
    advisories: {aid: {ecosystem, package, ranges, severity}}."""
    expect_fields(plan, {"day": day, "slots": slots}, "plan echo")
    ups = plan.get("upgrades")
    expect_true(isinstance(ups, list), f"plan upgrades list: {plan!r}")
    errs = rule3_errors(ups, day, slots, running, windows, frozen, releases, yanked)
    expect_true(not errs, f"rule 3 violation on day {day}: {errs[:3]}")
    cost = slot_cost(ups, releases)
    expect_true(cost <= slots, f"slot cost {cost} > slots {slots}")
    if cost < slots:
        planned = {(u["deployment_id"], u["ecosystem"], u["package"]) for u in ups}
        for dep in sorted(running):
            if day % 7 not in windows[dep] or frozen(dep, day):
                continue
            for aid, adv in advisories.items():
                key = (adv["ecosystem"], adv["package"])
                if key not in running[dep]:
                    continue
                if not V.inside(adv["ecosystem"], running[dep][key], adv["ranges"]):
                    continue
                # already closed by plan?
                closed = False
                for u in ups:
                    if (u["deployment_id"], u["ecosystem"], u["package"]) == \
                            (dep, adv["ecosystem"], adv["package"]):
                        rel = find_release(releases, u["ecosystem"], u["package"],
                                           u["version"])
                        if rel and not V.inside(u["ecosystem"], rel["version"],
                                                adv["ranges"]):
                            closed = True
                if closed or (dep, adv["ecosystem"], adv["package"]) in planned:
                    continue
                sets = find_closing_set(dep, aid, adv, ups, day, slots, running,
                                        windows, frozen, releases, yanked, 1)
                if sets:
                    raise CheckFailure(
                        f"rule 4: plan uses {cost} of {slots} slots while set "
                        f"{sets[0]} for {dep} would close {aid}")
    return ups, cost


def s3_via_rows(ctx: Ctx, **params):
    r = ctx.exposures(**params)
    return {(e["deployment_id"], e["advisory_id"]): e for e in r["exposures"]}


# ============================================================ requires API

@check("s3_release_requires_validation_and_record", "§Requirements")
def release_requires_api(ctx: Ctx):
    _reset(ctx)
    # record always shows requires, [] when omitted
    r = expect_ok(s3_release(ctx, None, "libz", "1.0.0", day=0), 201)
    expect_fields(r, {"release": {"ecosystem": "plain", "package": "libz",
                                  "version": "1.0.0", "day": 0, "requires": []}},
                  "release without requires")
    r = expect_ok(s3_release(ctx, "wren", "app", "2.1.0", day=0, requires=[
        req("libz", "1.2.0", "2.0.0")]), 201)
    want_req = [{"package": "libz", "range": {"introduced": "1.2.0",
                                              "fixed": "2.0.0"}}]
    expect_fields(r, {"release": {"ecosystem": "wren", "package": "app",
                                  "version": "2.1.0", "day": 0,
                                  "requires": want_req}},
                  "release with requires echoes text")
    # named package need not have a release; null bounds valid
    expect_status(s3_release(ctx, None, "a", "1.0.0", day=0, requires=[
        req("b", None, None)]), 201, "unreleased required package, null/null range")
    expect_status(s3_release(ctx, None, "c", "1.0.0", day=0, requires=[
        req("d", "1.0.0", None), req("e", None, "2.0.0")]), 201,
        "open bounds and two requirements")
    # up to 10 requirements valid
    up_to_10 = [req(f"p{i}", "1.0.0", "2.0.0") for i in range(10)]
    expect_status(s3_release(ctx, None, "ten", "1.0.0", day=0, requires=up_to_10),
                  201, "10 requirements")
    # invalid requires bodies
    bad = [
        ("requires not list", {"requires": {"package": "x", "range": {
            "introduced": None, "fixed": None}}}),
        ("requires string", {"requires": "x"}),
        ("11 requirements", {"requires": [req(f"p{i}") for i in range(11)]}),
        ("requirement not object", {"requires": ["x"]}),
        ("requirement empty", {"requires": [{}]}),
        ("missing package", {"requires": [{"range": {"introduced": None,
                                                     "fixed": None}}]}),
        ("missing range", {"requires": [{"package": "x"}]}),
        ("extra req field", {"requires": [{"package": "x", "range": {
            "introduced": None, "fixed": None}, "extra": 1}]}),
        ("extra range field", {"requires": [{"package": "x", "range": {
            "introduced": None, "fixed": None, "extra": 1}}]}),
        ("range missing introduced", {"requires": [{"package": "x", "range": {
            "fixed": "2.0.0"}}]}),
        ("range missing fixed", {"requires": [{"package": "x", "range": {
            "introduced": "1.0.0"}}]}),
        ("self package", {"requires": [req("badself")]}),
        ("duplicate required package", {"requires": [req("x", "1.0.0", "2.0.0"),
                                                     req("x", "2.0.0", "3.0.0")]}),
        ("bad package name", {"requires": [req("X", "1.0.0", "2.0.0")]}),
        ("package non-string", {"requires": [req(5, "1.0.0", "2.0.0")]}),
        ("bad range version", {"requires": [req("x", "1.0", "2.0.0")]}),
        ("range introduced==fixed", {"requires": [req("x", "2.0.0", "2.0.0")]}),
        ("range introduced>fixed", {"requires": [req("x", "3.0.0", "2.0.0")]}),
        ("range version non-string", {"requires": [req("x", 5, None)]}),
        ("ecosystem field in requirement", {"requires": [{"package": "x",
            "ecosystem": "plain", "range": {"introduced": None, "fixed": None}}]}),
        ("requires null", {"requires": None}),
    ]
    cases = []
    for i, (label, extra) in enumerate(bad):
        body = {"package": "badself", "version": "1.0.0", "day": 0, **{
            k: v for k, v in extra.items() if k != "requires"},
            "requires": extra["requires"]}
        cases.append((label, lambda body=body, label=label: expect_error(
            ctx.post("/releases", body, token=ctx.feed), 422, "validation_failed",
            label)))
    # wrong-ecosystem range bounds for wren / heron / crane
    cases.append(("wren bad bound 2.0", lambda: expect_error(
        s3_release(ctx, "wren", "badw", "1.0.0", day=0,
                   requires=[req("x", "2.0", "3.0")]), 422, "validation_failed")))
    cases.append(("wren numeric pre leading zero", lambda: expect_error(
        s3_release(ctx, "wren", "badw2", "1.0.0", day=0,
                   requires=[req("x", "1.0.0-01", "2.0.0")]), 422,
        "validation_failed")))
    cases.append(("heron bad bound", lambda: expect_error(
        s3_release(ctx, "heron", "badh", "1.0", day=0,
                   requires=[req("x", "2.0.0.0.0.0", "3.0")]), 422,
        "validation_failed")))
    cases.append(("crane bad bound", lambda: expect_error(
        s3_release(ctx, "crane", "badc", "1.0", day=0,
                   requires=[req("x", "a1", "2.0")]), 422, "validation_failed")))
    cases.append(("plain range plain bad bound", lambda: expect_error(
        s3_release(ctx, None, "badp", "1.0.0", day=0,
                   requires=[req("x", "2.0", "3.0")]), 422, "validation_failed")))
    # duplicate release even with different/empty requires
    expect_error(s3_release(ctx, "wren", "app", "2.1.0+build", day=0),
                 409, "already_released", "same-version duplicate with requires")
    run_cases(cases)
    # successful earlier requests remain; summary day unchanged (all day0)
    expect_status(s3_release(ctx, "heron", "heronapp", "2.0", day=0, requires=[
        req("libz", "1.0", "3.0")]), 201)
    expect_status(s3_release(ctx, "crane", "craneapp", "1.2", day=0, requires=[
        req("libz", "1.0", "2.0")]), 201)


# ============================================================ via graphs

@check("s3_via_top_level_graphs", "§Top-level packages/via")
def via_graphs(ctx: Ctx):
    _reset(ctx, _deps(
        ("d_chain", "t1", 3, _all()), ("d_multi", "t2", 3, _all()),
        ("d_diamond", "t1", 3, _all()), ("d_cycle", "t2", 3, _all()),
        ("d_broken", "t1", 3, _all()), ("d_none", "t2", 3, _all()),
        ("d_self", "t1", 3, _all()), ("d_edges", "t2", 3, _all()),
        ("d_sort", "t1", 3, _all())))
    all_range = req("libz", None, None)
    # plain graph packages (same name 'libz' reused across deployments)
    for pkg, ver, requires in [
        ("app", "1.0.0", [req("mid", "1.0.0", "2.0.0")]),
        ("mid", "1.0.0", [req("libz", "1.0.0", "2.0.0")]),
        ("libz", "1.0.0", []),
    ]:
        expect_status(s3_release(ctx, None, pkg, ver, day=0, requires=requires), 201)
    expect_status(s3_release(ctx, None, "api", "1.0.0", day=0,
                             requires=[req("libz", "1.0.0", "2.0.0")]), 201)
    expect_status(s3_release(ctx, None, "worker", "1.0.0", day=0,
                             requires=[req("libz", "1.0.0", "2.0.0")]), 201)
    expect_status(s3_release(ctx, None, "top", "1.0.0", day=0, requires=[
        req("left", "1.0.0", "2.0.0"), req("right", "1.0.0", "2.0.0")]), 201)
    for pkg in ("left", "right"):
        expect_status(s3_release(ctx, None, pkg, "1.0.0", day=0,
                                 requires=[req("libz", "1.0.0", "2.0.0")]), 201)
    expect_status(s3_release(ctx, None, "p1", "1.0.0", day=0, requires=[
        req("p2", "1.0.0", "2.0.0"), req("libz", "1.0.0", "2.0.0")]), 201)
    expect_status(s3_release(ctx, None, "p2", "1.0.0", day=0,
                             requires=[req("p1", "1.0.0", "2.0.0")]), 201)
    expect_status(s3_release(ctx, None, "brokenapp", "1.0.0", day=0,
                             requires=[req("libz", "2.0.0", "3.0.0")]), 201)
    expect_status(s3_release(ctx, None, "libq", "1.0.0", day=0), 201)
    expect_status(s3_release(ctx, None, "app10", "1.0.0", day=0,
                             requires=[all_range]), 201)
    expect_status(s3_release(ctx, None, "app2", "1.0.0", day=0,
                             requires=[all_range]), 201)
    # wren same-version-as-scanned lookup (build metadata spelling)
    expect_status(s3_release(ctx, "wren", "wapp", "2.0.0", day=0,
                             requires=[req("libz", "1.0.0", "2.0.0")]), 201)
    expect_status(s3_release(ctx, "wren", "libz", "1.4.0", day=0), 201)
    # heron trailing zero spelling
    expect_status(s3_release(ctx, "heron", "happ", "2.0", day=0,
                             requires=[req("libz", "1.0", "3.0")]), 201)
    expect_status(s3_release(ctx, "heron", "libz", "1.0", day=0), 201)
    # advisories on libz and mid/app etc (plain, wren, heron)
    for aid, pkg in [("A-libz", "libz"), ("A-mid", "mid"), ("A-app", "app"),
                     ("A-p1", "p1"), ("A-left", "left")]:
        expect_status(s2_advisory(ctx, aid, None, pkg,
                                  [{"introduced": None, "fixed": None}],
                                  severity=50, day=0), 201)
    expect_status(s2_advisory(ctx, "A-wlibz", "wren", "libz",
                              [{"introduced": None, "fixed": None}], day=0), 201)
    expect_status(s2_advisory(ctx, "A-hlibz", "heron", "libz",
                              [{"introduced": None, "fixed": None}], day=0), 201)
    # scans
    scans = {
        "d_chain": [("plain", "app", "1.0.0"), ("plain", "mid", "1.0.0"),
                    ("plain", "libz", "1.0.0")],
        "d_multi": [("plain", "api", "1.0.0"), ("plain", "worker", "1.0.0"),
                    ("plain", "libz", "1.0.0")],
        "d_diamond": [("plain", "top", "1.0.0"), ("plain", "left", "1.0.0"),
                      ("plain", "right", "1.0.0"), ("plain", "libz", "1.0.0")],
        "d_cycle": [("plain", "p1", "1.0.0"), ("plain", "p2", "1.0.0"),
                    ("plain", "libz", "1.0.0")],
        "d_broken": [("plain", "brokenapp", "1.0.0"), ("plain", "libz", "1.0.0")],
        "d_none": [("plain", "libz", "1.0.0")],
        "d_self": [("plain", "libz", "1.0.0"), ("plain", "libq", "1.0.0")],
        "d_edges": [("plain", "app10", "1.0.0"), ("plain", "app2", "1.0.0"),
                    ("plain", "libz", "1.0.0")],
        "d_sort": [("plain", "app10", "1.0.0"), ("plain", "app2", "1.0.0"),
                   ("plain", "libz", "1.0.0")],
    }
    for dep, entries in scans.items():
        expect_status(s2_scan(ctx, dep, entries, day=0), 200, f"scan {dep}")
    # separate wren/heron deployments on extra ids
    # use d_sort? no, add deployments via a second reset? Instead use d_self? no
    # scan wren/heron on d_none would overwrite; keep separate dedicated check below.

    def via_of(dep, aid):
        return s3_via_rows(ctx)[(dep, aid)]["via"]

    cases = [
        ("chain libz via app", lambda: expect_equal(
            via_of("d_chain", "A-libz"), ["app"], "chain libz via")),
        ("chain mid via app", lambda: expect_equal(
            via_of("d_chain", "A-mid"), ["app"], "chain mid via")),
        ("chain app via app", lambda: expect_equal(
            via_of("d_chain", "A-app"), ["app"], "chain app via")),
        ("multi via sorted api,worker", lambda: expect_equal(
            via_of("d_multi", "A-libz"), ["api", "worker"], "multiple tops sorted")),
        ("diamond via top once", lambda: expect_equal(
            via_of("d_diamond", "A-libz"), ["top"], "diamond via no repeats")),
        ("diamond left via top", lambda: expect_equal(
            via_of("d_diamond", "A-left"), ["top"], "diamond left via")),
        ("cycle via empty", lambda: expect_equal(
            via_of("d_cycle", "A-libz"), [], "cycle all requiring -> []")),
        ("cycle p1 via empty", lambda: expect_equal(
            via_of("d_cycle", "A-p1"), [], "cycle p1 via []")),
        ("broken requirement edge still exists", lambda: expect_equal(
            via_of("d_broken", "A-libz"), ["brokenapp"],
            "requirement edge exists even when range does not hold")),
        ("unrelated running package is top-level self", lambda: expect_equal(
            via_of("d_none", "A-libz"), ["libz"], "exposure package itself via")),
        ("raw string order app10 before app2", lambda: expect_equal(
            via_of("d_edges", "A-libz"), ["app10", "app2"], "raw package order")),
        ("sort edge same", lambda: expect_equal(
            via_of("d_sort", "A-libz"), ["app10", "app2"], "raw order")),
    ]
    run_cases(cases)
    # rescan changes graph: app2.0.0 released with no requirements; d_chain upgrade
    expect_status(s3_release(ctx, None, "app", "2.0.0", day=0), 201)
    expect_status(s2_scan(ctx, "d_chain", [("plain", "app", "2.0.0"),
                                           ("plain", "mid", "1.0.0"),
                                           ("plain", "libz", "1.0.0")], day=0), 200)
    expect_equal(via_of("d_chain", "A-libz"), ["mid"],
                 "after app no longer requires mid, mid becomes top-level")


@check("s3_via_same_version_lookup_and_missing_required", "§Requirements/via")
def via_version_lookup(ctx: Ctx):
    _reset(ctx, _deps(("dw", "t1", 3, _all()), ("dh", "t2", 3, _all()),
                      ("dmiss", "t1", 3, _all()), ("dnotrun", "t2", 3, _all())))
    # wren app release 2.0.0 requires wren libz; scan reports 2.0.0+build (same version)
    expect_status(s3_release(ctx, "wren", "app", "2.0.0", day=0, requires=[
        req("libz", "1.0.0", "2.0.0")]), 201)
    expect_status(s3_release(ctx, "wren", "libz", "1.4.0", day=0), 201)
    expect_status(s2_advisory(ctx, "AW", "wren", "libz",
                              [{"introduced": None, "fixed": None}], day=0), 201)
    expect_status(s2_scan(ctx, "dw", [("wren", "app", "2.0.0+build"),
                                      ("wren", "libz", "1.4.0")], day=0), 200)
    # heron app 2.0 requires heron libz; scan reports 2.0.0 (same version trailing zero)
    expect_status(s3_release(ctx, "heron", "app", "2.0", day=0, requires=[
        req("libz", "1.0", "3.0")]), 201)
    expect_status(s3_release(ctx, "heron", "libz", "1.0", day=0), 201)
    expect_status(s2_advisory(ctx, "AH", "heron", "libz",
                              [{"introduced": None, "fixed": None}], day=0), 201)
    expect_status(s2_scan(ctx, "dh", [("heron", "app", "2.0.0"),
                                      ("heron", "libz", "1.0")], day=0), 200)
    # missing required package: app requires libz but deployment does not run libz
    expect_status(s3_release(ctx, None, "app", "1.0.0", day=0, requires=[
        req("libz", "1.0.0", "2.0.0")]), 201)
    expect_status(s3_release(ctx, None, "libz", "1.0.0", day=0), 201)
    expect_status(s2_advisory(ctx, "APAPP", None, "app",
                              [{"introduced": None, "fixed": None}], day=0), 201)
    expect_status(s2_advisory(ctx, "APLIBZ", None, "libz",
                              [{"introduced": None, "fixed": None}], day=0), 201)
    expect_status(s2_scan(ctx, "dmiss", [("plain", "app", "1.0.0")], day=0), 200)
    rows = s3_via_rows(ctx)
    expect_fields(rows[("dmiss", "APAPP")], {"via": ["app"]},
                  "missing required package: app still top-level")
    expect_true(("dmiss", "APLIBZ") not in rows, "missing required package has no exposure")
    # app requires libz exists in releases but deployment doesn't run app -> libz top-level
    expect_status(s2_scan(ctx, "dnotrun", [("plain", "libz", "1.0.0")], day=0), 200)
    rows = s3_via_rows(ctx)
    expect_fields(rows[("dnotrun", "APLIBZ")], {"via": ["libz"]},
                  "requirer not running: libz top-level")
    expect_fields(rows[("dw", "AW")], {"via": ["app"]},
                  "wren release lookup matched 2.0.0+build to 2.0.0")
    expect_fields(rows[("dh", "AH")], {"via": ["app"]},
                  "heron release lookup matched 2.0.0 to 2.0")


# ============================================================ plans requirements

def _plan_setup(ctx, deployments, releases_spec, scans, advisories=None):
    _reset(ctx, deployments)
    rels = {}
    for eco, pkg, ver, requires in releases_spec:
        eco_n = eco or "plain"
        expect_status(s3_release(ctx, eco, pkg, ver, day=0, requires=requires), 201,
                      f"release {eco} {pkg} {ver}")
        rels.setdefault((eco_n, pkg), []).append({"version": ver,
                                                  "requires": requires})
    advs = {}
    for aid, eco, pkg, ranges, sev in (advisories or []):
        eco_n = eco or "plain"
        expect_status(s2_advisory(ctx, aid, eco, pkg, ranges, severity=sev, day=0),
                      201, f"advisory {aid}")
        advs[aid] = {"ecosystem": eco_n, "package": pkg, "ranges": ranges,
                     "severity": sev}
    running, windows = {}, {}
    for dep, entries in scans.items():
        expect_status(s2_scan(ctx, dep, entries, day=0), 200, f"scan {dep}")
        running[dep] = {((e or "plain"), p): v for e, p, v in entries}
        windows[dep] = _all()
    return rels, advs, running, windows


def _day_state(advs, running):
    out = []
    for dep in sorted(running):
        for aid, adv in advs.items():
            key = (adv["ecosystem"], adv["package"])
            if key in running[dep] and V.inside(adv["ecosystem"], running[dep][key],
                                               adv["ranges"]):
                out.append((dep, aid, adv))
    return out


@check("s3_plans_rule3_rule4_spec_example", "§Plans rule 3/4 closure sets")
def plans_spec_example(ctx: Ctx):
    specs = [
        (None, "libz", "1.0.0", []), (None, "libz", "1.1.0", []),
        (None, "libz", "2.0.0", []),
        (None, "api", "1.0.0", [req("libz", None, "1.1.0")]),
        (None, "api", "2.0.0", [req("libz", "1.1.0", None)]),
        (None, "worker", "1.0.0", [req("libz", None, "1.1.0")]),
        (None, "worker", "2.0.0", [req("libz", "1.1.0", "2.0.0")]),
    ]
    rels, advs, running, windows = _plan_setup(
        ctx, _deps(("d1", "t1", 3, _all())), specs,
        {"d1": [(None, "libz", "1.0.0"), (None, "api", "1.0.0"),
                (None, "worker", "1.0.0")]},
        [("A", None, "libz", [{"introduced": "1.0.0", "fixed": "1.1.0"}], 50)])
    frozen = lambda d, day: False
    # slots=3: closure set libz 1.1.0 + api 2.0.0 + worker 2.0.0 required
    plan = ctx.ok_plan(0, 3)
    ups, cost = check_s3_plan(plan, 0, 3, running, windows, frozen, rels, set(),
                              advs)
    got = sorted((u["deployment_id"], u["package"], u["version"]) for u in ups)
    expect_equal(got, [("d1", "api", "2.0.0"), ("d1", "libz", "1.1.0"),
                       ("d1", "worker", "2.0.0")],
                 "slots=3 closure set moves both clients and libz to 1.1.0")
    expect_equal(cost, 3)
    # slots=5: still includes the minimal closure set (no need for extra)
    plan = ctx.ok_plan(1, 5)
    ups5, cost5 = check_s3_plan(plan, 1, 5, running, windows, frozen, rels, set(),
                                advs)
    got5 = sorted((u["deployment_id"], u["package"], u["version"]) for u in ups5)
    expect_equal(got5, got, "slots=5 still uses minimal legal closure set")
    # slots=2: no set fits -> plan must make no invalid upgrade; empty is valid
    plan = ctx.ok_plan(2, 2)
    ups2, cost2 = check_s3_plan(plan, 2, 2, running, windows, frozen, rels, set(),
                                advs)
    expect_equal(ups2, [], "slots=2: no rule-3 legal set closes exposure -> empty")


@check("s3_plans_rule3_requirements_joint_and_untouched", "§Plans rule 3")
def plans_requirements_joint(ctx: Ctx):
    # (a) untouched broken requirement allowed while upgrading unrelated package
    specs = [
        (None, "a", "1.0.0", [req("b", "2.0.0", "3.0.0")]),
        (None, "b", "1.0.0", []),
        (None, "c", "1.0.0", []), (None, "c", "1.2.0", []),
    ]
    rels, advs, running, windows = _plan_setup(
        ctx, _deps(("d1", "t1", 3, _all())), specs,
        {"d1": [(None, "a", "1.0.0"), (None, "b", "1.0.0"), (None, "c", "1.0.0")]},
        [("AC", None, "c", [{"introduced": "1.0.0", "fixed": "1.2.0"}], 50)])
    frozen = lambda d, day: False
    plan = ctx.ok_plan(0, 2)
    ups, cost = check_s3_plan(plan, 0, 2, running, windows, frozen, rels, set(),
                              advs)
    expect_equal([(u["package"], u["version"]) for u in ups], [("c", "1.2.0")],
                 "untouched broken a->b requirement does not block c upgrade")

    # (b) requirement on upgraded package broken, requiring package has no newer version
    specs = [
        (None, "app", "1.0.0", [req("libz", None, "1.1.0")]),
        (None, "libz", "1.0.0", []), (None, "libz", "1.1.0", []),
    ]
    rels, advs, running, windows = _plan_setup(
        ctx, _deps(("d1", "t1", 3, _all())), specs,
        {"d1": [(None, "app", "1.0.0"), (None, "libz", "1.0.0")]},
        [("A", None, "libz", [{"introduced": "1.0.0", "fixed": "1.1.0"}], 50)])
    plan = ctx.ok_plan(0, 5)
    ups, cost = check_s3_plan(plan, 0, 5, running, windows, frozen, rels, set(),
                              advs)
    expect_equal(ups, [], "upgrading libz would break app's requirement; no set fits")

    # (c) same, but app 2.0 also available and requires libz >=1.1 -> joint set
    specs = [
        (None, "app", "1.0.0", [req("libz", None, "1.1.0")]),
        (None, "app", "2.0.0", [req("libz", "1.1.0", None)]),
        (None, "libz", "1.0.0", []), (None, "libz", "1.1.0", []),
    ]
    rels, advs, running, windows = _plan_setup(
        ctx, _deps(("d1", "t1", 3, _all())), specs,
        {"d1": [(None, "app", "1.0.0"), (None, "libz", "1.0.0")]},
        [("A", None, "libz", [{"introduced": "1.0.0", "fixed": "1.1.0"}], 50)])
    plan = ctx.ok_plan(0, 2)
    ups, cost = check_s3_plan(plan, 0, 2, running, windows, frozen, rels, set(),
                              advs)
    expect_equal(sorted((u["package"], u["version"]) for u in ups),
                 [("app", "2.0.0"), ("libz", "1.1.0")],
                 "slots=2 joint closure set upgrades client and libz")
    plan = ctx.ok_plan(1, 1)
    ups1, _ = check_s3_plan(plan, 1, 1, running, windows, frozen, rels, set(), advs)
    expect_equal(ups1, [], "slots=1 no legal closure set fits")

    # (d) requirement of an upgraded package forces companion upgrade of dependency
    specs = [
        (None, "app", "1.0.0", []),
        (None, "app", "2.0.0", [req("libz", "2.0.0", "3.0.0")]),
        (None, "libz", "1.0.0", []), (None, "libz", "2.0.0", []),
    ]
    rels, advs, running, windows = _plan_setup(
        ctx, _deps(("d1", "t1", 3, _all())), specs,
        {"d1": [(None, "app", "1.0.0"), (None, "libz", "1.0.0")]},
        [("A", None, "app", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 50)])
    plan = ctx.ok_plan(0, 2)
    ups, cost = check_s3_plan(plan, 0, 2, running, windows, frozen, rels, set(),
                              advs)
    expect_equal(sorted((u["package"], u["version"]) for u in ups),
                 [("app", "2.0.0"), ("libz", "2.0.0")],
                 "app 2.0 requires libz 2.0 -> companion upgrade")
    plan = ctx.ok_plan(1, 1)
    ups1, _ = check_s3_plan(plan, 1, 1, running, windows, frozen, rels, set(), advs)
    expect_equal(ups1, [], "slots=1 cannot upgrade app alone (requirement of upgraded)")


@check("s3_plans_rule3_shared_slots_yanks_freezes", "§Plans rule 3/4 with shared slots")
def plans_shared_requirements(ctx: Ctx):
    # wren shared-slot closure set across two deployments
    specs = [
        ("wren", "libz", "1.0.0", []), ("wren", "libz", "1.4.0", []),
        ("wren", "app", "1.0.0", [req("libz", "1.0.0", "1.4.0")]),
        ("wren", "app", "2.0.0", [req("libz", "1.4.0", "2.0.0")]),
        ("wren", "app", "2.1.0", [req("libz", "1.4.0", "2.0.0")]),
    ]
    rels, advs, running, windows = _plan_setup(
        ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 3, _all())), specs,
        {"d1": [("wren", "libz", "1.0.0"), ("wren", "app", "1.0.0")],
         "d2": [("wren", "libz", "1.0.0"), ("wren", "app", "1.0.0")]},
        [("A", "wren", "libz", [{"introduced": "1.0.0", "fixed": "1.4.0"}], 50)])
    frozen = lambda d, day: False
    # 2 deployments x {wren libz 1.4.0, wren app 2.x}: groups cost 1 each per version;
    # app target version must be same for both deployments to share group (2.0.0)
    plan = ctx.ok_plan(0, 2)
    ups, cost = check_s3_plan(plan, 0, 2, running, windows, frozen, rels, set(),
                              advs)
    expect_equal(cost, 2, "wren libz 1.4.0 + wren app 2.0.0 share 2 slots")
    pairs = sorted((u["deployment_id"], u["package"], u["version"]) for u in ups)
    app_versions = {u["version"] for u in ups if u["package"] == "app"}
    libz_versions = {u["version"] for u in ups if u["package"] == "libz"}
    expect_true(app_versions <= {"2.0.0", "2.1.0"} and len(app_versions) == 1,
                f"one shared app target version: {ups}")
    expect_equal(libz_versions, {"1.4.0"}, "shared libz target 1.4.0")
    expect_equal(sorted({(u["deployment_id"], u["package"]) for u in ups}),
                 [("d1", "app"), ("d1", "libz"), ("d2", "app"), ("d2", "libz")],
                 "shared closure set covers both deployments within 2 slots")
    # yank app 2.0.0: must use app 2.1.0 still 2 slots
    expect_status(s2_yank(ctx, "wren", "app", "2.0.0", day=0), 200)
    rels_y = {(e, p): [r for r in lst if not (p == "app" and r["version"] == "2.0.0")]
              for (e, p), lst in rels.items()}
    yanked = {("wren", "app", V.key("wren", "2.0.0"))}
    plan = ctx.ok_plan(1, 2)
    ups, cost = check_s3_plan(plan, 1, 2, running, windows, frozen, rels_y, yanked,
                              advs)
    pairs = sorted({(u["package"], u["version"]) for u in ups})
    expect_equal(pairs, [("app", "2.1.0"), ("libz", "1.4.0")],
                 "yanked companion version skipped")
    # freeze d2 on day 2 -> only d1 closure set needed; cost 2
    expect_status(s2_freeze(ctx, "d2", 2, 2, 2), 201)
    plan = ctx.ok_plan(2, 2)
    ups, cost = check_s3_plan(plan, 2, 2, running, windows,
                              lambda d, day: d == "d2" and day == 2,
                              rels_y, yanked, advs)
    expect_equal(sorted({u["deployment_id"] for u in ups}), ["d1"],
                 "frozen deployment excluded from closure set")


# ============================================================ as_of history

@check("s3_as_of_history_snapshots_and_filters", "§Reading the past as_of")
def as_of_history(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all()),
                      ("d3", "t1", 1, _all()), ("d4", "t1", 2, _all()),
                      ("d5", "t2", 4, _all())))
    snaps = {}

    def capture(day):
        summ = ctx.summary()
        exps = ctx.exposures(limit=500)
        deps = {d: ctx.deployment(d) for d in ("d1", "d2", "d3", "d4", "d5")}
        snaps[day] = (summ, exps, deps)

    # day 0 releases/advisories/scans
    for eco, pkg, ver, requires in [
        (None, "libz", "1.0.0", []), (None, "libz", "1.1.0", []),
        (None, "libz", "1.2.0", []),
        (None, "app", "1.0.0", [req("libz", "1.0.0", "1.1.0")]),
        (None, "app", "2.0.0", [req("libz", "1.1.0", "2.0.0")]),
        (None, "worker", "1.0.0", [req("libz", None, "1.1.0")]),
        (None, "worker", "2.0.0", [req("libz", "1.1.0", "2.0.0")]),
        (None, "libq", "1.0.0", []),
        (None, "p1", "1.0.0", [req("p2", "1.0.0", "2.0.0")]),
        (None, "p2", "1.0.0", [req("p1", "1.0.0", "2.0.0")]),
        ("wren", "libz", "1.0.0", []), ("wren", "libz", "1.4.0", []),
        ("wren", "api", "1.0.0", [req("libz", "1.0.0", "1.4.0")]),
        ("wren", "api", "2.0.0", [req("libz", "1.4.0", "2.0.0")]),
        ("wren", "worker", "1.0.0", [req("libz", "1.0.0", "1.4.0")]),
        ("heron", "libz", "1.0", []), ("heron", "libz", "2.0", []),
        ("heron", "app", "1.0", [req("libz", "1.0", "2.0")]),
        ("heron", "app", "2.0", [req("libz", "2.0", "3.0")]),
    ]:
        expect_status(s3_release(ctx, eco, pkg, ver, day=0, requires=requires), 201)
    for aid, eco, pkg, a, b, sev in [
        ("A-plibz", None, "libz", "1.0.0", "1.1.0", 75),
        ("A-wlibz", "wren", "libz", "1.0.0", "1.4.0", 95),
        ("A-hlibz", "heron", "libz", "1.0", "2.0", 50),
        ("A-app", None, "app", "1.0.0", "3.0.0", 80),
        ("A-p1", None, "p1", "1.0.0", "2.0.0", 60),
    ]:
        expect_status(s2_advisory(ctx, aid, eco, pkg,
                                  [{"introduced": a, "fixed": b}], severity=sev,
                                  day=0), 201)
    expect_status(s2_scan(ctx, "d1", [
        ("plain", "libz", "1.0.0"), ("plain", "app", "1.0.0"),
        ("plain", "worker", "1.0.0"), ("plain", "libq", "1.0.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d2", [
        ("plain", "libz", "1.0.0"), ("plain", "libq", "1.0.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d3", [
        ("wren", "libz", "1.0.0"), ("wren", "api", "1.0.0"),
        ("heron", "libz", "1.0"), ("heron", "app", "1.0")], day=0), 200)
    capture(0)
    # day 1: advance day without touching exposures/deployments
    expect_status(s3_release(ctx, None, "dummy", "1.0.0", day=1), 201)
    capture(1)
    # day 2: changes (criticality/windows)
    expect_status(ctx.change("d1", 2, criticality=5, windows=[1, 2, 3, 4, 5, 6]), 200)
    expect_status(ctx.change("d3", 2, criticality=4), 200)
    capture(2)
    # day 3: exploit flags
    expect_status(ctx.flag("A-plibz", 3), 200)
    expect_status(ctx.flag("A-wlibz", 3), 200)
    capture(3)
    # day 4: d1 upgrades app/worker/libz -> libz exposure closes, app remains via app
    expect_status(s2_scan(ctx, "d1", [
        ("plain", "libz", "1.1.0"), ("plain", "app", "2.0.0"),
        ("plain", "worker", "2.0.0"), ("plain", "libq", "1.0.0")], day=4), 200)
    capture(4)
    # day 5: reopen libz exposure with via ["app"] only (worker removed)
    expect_status(s2_scan(ctx, "d1", [
        ("plain", "libz", "1.0.0"), ("plain", "app", "2.0.0"),
        ("plain", "libq", "1.0.0")], day=5), 200)
    capture(5)
    # day 6: yank, freeze, token rotate
    expect_status(s2_yank(ctx, None, "libz", "1.2.0", day=6), 200)
    expect_status(s2_freeze(ctx, "d2", 6, 7, 6), 201)
    expect_status(ctx.rotate({"team_id": "t1", "token": "s3-t1-token-2"}, 6), 200)
    capture(6)
    # day 7: d5 cycle deployment scanned; d4 still unscanned
    expect_status(s2_scan(ctx, "d5", [
        ("plain", "p1", "1.0.0"), ("plain", "p2", "1.0.0"),
        ("plain", "libz", "1.0.0")], day=7), 200)
    capture(7)
    # day 8: plan (does not change running); highest day advances to 8
    expect_status(ctx.plan(8, 3), 201)
    capture(8)
    # day 9: d3 upgrades wren packages; wren libz closes, heron libz stays
    expect_status(s2_scan(ctx, "d3", [
        ("wren", "libz", "1.4.0"), ("wren", "api", "2.0.0"),
        ("wren", "worker", "1.0.0"), ("heron", "libz", "1.0"),
        ("heron", "app", "1.0")], day=9), 200)
    capture(9)
    # day 10: d2 drops libz -> plain libz exposure on d2 closes
    expect_status(s2_scan(ctx, "d2", [("plain", "libq", "1.0.0")], day=10), 200)
    capture(10)
    # day 11: d4 first scan; change d2 criticality
    expect_status(ctx.change("d2", 11, criticality=2), 200)
    expect_status(s2_scan(ctx, "d4", [
        ("plain", "app", "1.0.0"), ("plain", "libz", "1.0.0")], day=11), 200)
    capture(11)
    # day 12: release/rotate/plan advance day
    expect_status(s3_release(ctx, None, "dummy2", "1.0.0", day=12), 201)
    expect_status(ctx.rotate({"role": "feed", "token": "s3-feed-2"}, 12), 200)
    expect_status(ctx.plan(12, 2), 201)
    capture(12)
    highest = 12
    expect_equal(ctx.summary()["day"], highest)
    # d1 now uses new rotated team token; d2 still t2
    t1tok = "s3-t1-token-2"
    # every day as_of snapshots
    cases = []
    for day in range(highest + 1):
        want_s, want_e, want_d = snaps[day]
        def check_day(day=day, want_s=want_s, want_e=want_e, want_d=want_d):
            r = ctx.get("/exposures", token=ctx.ops,
                        params={"limit": 500, "as_of": day})
            expect_status(r, 200, f"exposures as_of {day}")
            expect_equal(r.json(), want_e, f"exposures as_of {day}")
            r = ctx.get("/summary", token=ctx.ops, params={"as_of": day})
            expect_status(r, 200, f"summary as_of {day}")
            expect_equal(r.json(), want_s, f"summary as_of {day}")
            for dep, want in want_d.items():
                r = ctx.get(f"/deployments/{dep}", token=ctx.ops,
                            params={"as_of": day})
                expect_status(r, 200, f"deployment {dep} as_of {day}")
                expect_equal(r.json()["deployment"], want,
                             f"deployment {dep} as_of {day}")
        cases.append((f"day {day} snapshots", check_day))

    def _snapset(day):
        return snaps[day]

    # filters/team/pagination/deployment on selected as_of
    for day in (0, 4, 5, 8, 12):
        want_exps = _snapset(day)[1]["exposures"]

        def filt(day=day, want_exps=want_exps):
            for eco in ECOSYSTEMS:
                r = ctx.get("/exposures", token=ctx.ops,
                            params={"as_of": day, "ecosystem": eco, "limit": 500})
                expect_status(r, 200)
                want = [e for e in want_exps if e["ecosystem"] == eco]
                expect_equal(r.json()["exposures"], want,
                             f"as_of {day} ecosystem {eco}")
            # deployment filter
            for dep in ("d1", "d2", "d3", "d4", "d5"):
                r = ctx.get("/exposures", token=ctx.ops,
                            params={"as_of": day, "deployment_id": dep, "limit": 500})
                expect_status(r, 200)
                want = [e for e in want_exps if e["deployment_id"] == dep]
                expect_equal(r.json()["exposures"], want,
                             f"as_of {day} deployment {dep}")
            # pagination walk limit 2
            got, after = [], None
            while True:
                params = {"as_of": day, "limit": 2}
                if after:
                    params["after"] = after
                r = ctx.get("/exposures", token=ctx.ops, params=params)
                expect_status(r, 200)
                page = r.json()["exposures"]
                got.extend(page)
                if not r.json()["has_more"]:
                    break
                after = f"{page[-1]['deployment_id']}/{page[-1]['advisory_id']}"
            expect_equal(got, want_exps, f"as_of {day} pagination walk")
        cases.append((f"filters/pagination as_of {day}", filt))
    # team scoping
    def team_scope():
        # at day 12 t1 owns d1,d3,d4
        want_all = _snapset(12)[1]["exposures"]
        for tok, owned in ((t1tok, {"d1", "d3", "d4"}),
                           (ctx.teams["t2"], {"d2", "d5"})):
            r = ctx.get("/exposures", token=tok, params={"as_of": 12, "limit": 500})
            expect_status(r, 200)
            expect_equal(r.json()["exposures"],
                         [e for e in want_all if e["deployment_id"] in owned],
                         f"team as_of scoping {owned}")
            # other team's deployment filter 404
            other = sorted({"d1", "d2", "d3", "d4", "d5"} - owned)[0]
            expect_error(ctx.get("/exposures", token=tok,
                                 params={"as_of": 12, "deployment_id": other}),
                         404, "not_found", f"team foreign deployment filter {other}")
            # deployment GET foreign as_of 404
            expect_error(ctx.get(f"/deployments/{other}", token=tok,
                                 params={"as_of": 12}), 404, "not_found")
        # team own deployment GET as_of equals ops snapshot
        r = ctx.get("/deployments/d3", token=t1tok, params={"as_of": 12})
        expect_status(r, 200)
        expect_equal(r.json()["deployment"], _snapset(12)[2]["d3"])
    cases.append(("team scoping", team_scope))

    # validation and ordering
    def bad_as_of():
        for path, tok in (("/exposures", ctx.ops), ("/summary", ctx.ops),
                          ("/deployments/d1", ctx.ops)):
            for bad in ("-1", "13", "abc", "1.5", "", " 1"):
                expect_error(ctx.get(path, token=tok, params={"as_of": bad}),
                             422, "validation_failed", f"{path} as_of={bad!r}")
            expect_error(ctx.api.get(path, token=tok,
                                     params=[("as_of", "5"), ("as_of", "6")]),
                         422, "validation_failed", f"{path} repeated as_of")
        # as_of=13 > highest12; boundary 0 and 12 valid
        for path in ("/exposures", "/summary", "/deployments/d1"):
            expect_status(ctx.get(path, token=ctx.ops, params={"as_of": 0}), 200)
            expect_status(ctx.get(path, token=ctx.ops, params={"as_of": 12}), 200)
        # as_of validation before deployment_id ownership state
        expect_error(ctx.get("/exposures", token=ctx.ops,
                             params={"as_of": 13, "deployment_id": "NOPE"}),
                     422, "validation_failed", "bad as_of beats unknown deployment")
        expect_error(ctx.get("/exposures", token=ctx.ops,
                             params={"as_of": -1, "deployment_id": "NOPE"}),
                     422, "validation_failed")
        expect_error(ctx.get("/exposures", token=ctx.ops,
                             params={"as_of": 5, "deployment_id": "NOPE"}),
                     404, "not_found")
        expect_error(ctx.get("/exposures", token=ctx.ops,
                             params={"as_of": 5, "limit": 0}),
                     422, "validation_failed")
        expect_error(ctx.get("/exposures", token=ctx.ops,
                             params={"as_of": 5, "after": "bad"}),
                     422, "validation_failed")
        for bad in ("+1", "1 ", "1e1"):
            expect_error(ctx.get("/exposures", token=ctx.ops,
                                 params={"as_of": bad}), 422, "validation_failed",
                         f"as_of={bad!r}")
        # path id 404 is checked before as_of validation on deployment GET
        expect_error(ctx.get("/deployments/NOPE", token=ctx.ops,
                             params={"as_of": 13}), 404, "not_found",
                     "unknown deployment path before as_of validation")
    cases.append(("validation/order", bad_as_of))
    run_cases(cases)
    # specific history facts worth making explicit
    e4 = {(e["deployment_id"], e["advisory_id"]): e for e in _snapset(4)[1]["exposures"]}
    e5 = {(e["deployment_id"], e["advisory_id"]): e for e in _snapset(5)[1]["exposures"]}
    e0 = {(e["deployment_id"], e["advisory_id"]): e for e in _snapset(0)[1]["exposures"]}
    e7 = {(e["deployment_id"], e["advisory_id"]): e for e in _snapset(7)[1]["exposures"]}
    expect_true(("d1", "A-plibz") not in e4, "d1 libz exposure closed at day4")
    expect_true(("d1", "A-plibz") in e5, "d1 libz exposure reopened at day5")
    expect_fields(e0[("d1", "A-plibz")], {"via": ["app", "worker"], "opened_day": 0,
                                          "version": "1.0.0"})
    expect_fields(e5[("d1", "A-plibz")], {"via": ["app"], "opened_day": 5,
                                          "version": "1.0.0"})
    expect_fields(e7[("d5", "A-p1")], {"via": [], "ecosystem": "plain",
                                       "package": "p1"})
    # overdue boundary: wren libz severity 95 opened day0 -> fix_by 7
    expect_fields(e7[("d3", "A-wlibz")], {"opened_day": 0, "fix_by": 7,
                                          "exploited": True, "overdue": False})
    e8 = {(e["deployment_id"], e["advisory_id"]): e for e in _snapset(8)[1]["exposures"]}
    expect_fields(e8[("d3", "A-wlibz")], {"fix_by": 7, "overdue": True})
    # as_of reset clears history
    ctx.reset()
    expect_status(ctx.get("/summary", token=ctx.ops, params={"as_of": 0}), 200)
    expect_equal(ctx.get("/summary", token=ctx.ops, params={"as_of": 0}).json()["day"], 0)
    expect_error(ctx.get("/summary", token=ctx.ops, params={"as_of": 1}),
                 422, "validation_failed", "as_of after reset > highest 0")


# ============================================================ legacy imports

@check("s3_import_stage2_export_continuity_and_as_of_bound", "§Upgrades stage-2 import")
def import_stage2(ctx: Ctx):
    doc = json.loads((FIX / "stage2_export.json").read_text())
    exp = json.loads((FIX / "stage2_expectations.json").read_text())
    ctx.reset()
    expect_status(ctx.release("libz", "9.0.0", day=0), 201)
    tampered = {**doc, "sha256": "0" * 64}
    drop = "data" if "data" in doc else sorted(doc)[0]
    truncated = {k: v for k, v in doc.items() if k != drop}
    for label, bad_doc in (("tampered", tampered), ("truncated", truncated)):
        r = ctx.api.post("/_test/import", bad_doc, token=None, key=None, limit=10.0,
                         timeout=20.0)
        expect_error(r, 422, "validation_failed", f"stage-2 import {label}")
        expect_fields(ctx.summary(), {"day": 0, "open_exposures": 0},
                      f"atomic after {label}")
        expect_error(ctx.release("libz", "9.0.0", day=0), 409, "already_released")
    r = ctx.api.post("/_test/import", doc, token=None, key=None, limit=10.0, timeout=20.0)
    expect_status(r, 204, "stage-2 export import")
    active = exp["active_tokens"]
    ctx.feed, ctx.scanner, ctx.ops = active["feed"], active["scanner"], active["ops"]
    ctx.teams = {"t1": active["t1"], "t2": active["t2"]}
    expect_fields(ctx.summary(), exp["summary"], "summary after stage-2 import")
    want_rows = exp["exposures"]["exposures"] if isinstance(exp["exposures"], dict) \
        else exp["exposures"]
    got_rows = ctx.exposures(limit=500)["exposures"]
    expect_equal(len(got_rows), len(want_rows))
    for got, want in zip(got_rows, want_rows):
        expect_fields(got, {**want, "via": [want["package"]]},
                      "exposure after stage-2 import adds via (no requirements)")
    for dep, want in exp["deployments"].items():
        expect_fields(ctx.deployment(dep), want, f"deployment {dep} restored")
    for aid, want in exp["advisories"].items():
        expect_fields(ctx.advisory_get(aid), want, f"advisory {aid} restored")
    # old tokens revoked; rotated tokens work; token history preserved
    expect_error(ctx.get("/summary", token=exp["old_tokens"]["feed"]), 401,
                 "unauthenticated")
    expect_error(ctx.get("/deployments/d1", token=exp["old_tokens"]["t1"]), 401,
                 "unauthenticated")
    expect_status(ctx.get("/summary", token=ctx.ops), 200)
    expect_status(ctx.get("/deployments/d1", token=ctx.teams["t1"]), 200)
    expect_error(ctx.rotate({"role": "scanner", "token": exp["old_tokens"]["feed"]}, 5),
                 409, "token_taken")
    # legacy import as_of lower bound: highest day recorded 5
    expect_error(ctx.get("/summary", token=ctx.ops, params={"as_of": 4}),
                 422, "validation_failed", "as_of below legacy highest day")
    expect_error(ctx.get("/exposures", token=ctx.ops, params={"as_of": 4}),
                 422, "validation_failed")
    expect_error(ctx.get("/deployments/d1", token=ctx.ops, params={"as_of": 4}),
                 422, "validation_failed")
    expect_error(ctx.get("/summary", token=ctx.ops, params={"as_of": 6}),
                 422, "validation_failed", "as_of > current highest 5")
    s5 = ctx.get("/summary", token=ctx.ops, params={"as_of": 5})
    expect_status(s5, 200, "as_of at legacy highest day")
    expect_fields(s5.json(), exp["summary"])
    e5 = ctx.get("/exposures", token=ctx.ops, params={"as_of": 5, "limit": 500})
    expect_status(e5, 200)
    expect_equal(len(e5.json()["exposures"]), len(want_rows))
    # cached old stage-2 responses replay exact old shape (no requires field)
    for r in exp["replays"]:
        resp = ctx.api.post(r["path"], r["body"], token=r["caller_token"], key=r["key"])
        expect_equal((resp.status, resp.json()), (r["status"], r["json"]),
                     f"stage-2 cached replay {r['path']} {r['key']}")
    expect_error(ctx.api.post("/releases", {"package": "libz", "version": "9.0.0",
                                            "day": 5}, token=ctx.feed,
                              key=exp["replays"][0]["key"]),
                 409, "idempotency_key_reuse")
    expect_error(ctx.plan(5, 2), 409, "already_planned")
    expect_error(s2_release(ctx, "crane", "libz", "1.3", day=5), 409,
                 "already_released")
    # yank + freeze state preserved; new release response shows requires []
    r = expect_ok(s3_release(ctx, None, "extra", "1.0.0", day=6), 201)
    expect_fields(r, {"release": {"ecosystem": "plain", "package": "extra",
                                  "version": "1.0.0", "day": 6, "requires": []}},
                  "new stage-3 release shows requires []")
    expect_error(s2_yank(ctx, "crane", "libz", "1.3", day=6), 409, "already_yanked")
    # as_of=5 still shows imported state; as_of=6 valid after new request
    s5b = ctx.get("/summary", token=ctx.ops, params={"as_of": 5})
    expect_status(s5b, 200)
    expect_fields(s5b.json(), exp["summary"])
    expect_error(ctx.get("/summary", token=ctx.ops, params={"as_of": 4}),
                 422, "validation_failed", "legacy lower bound persists")
    s6 = ctx.get("/summary", token=ctx.ops, params={"as_of": 6})
    expect_status(s6, 200)
    expect_fields(s6.json(), {"day": 6, "open_exposures": exp["summary"][
        "open_exposures"]})
    # plan day 7 slots 5: imported freeze d2 day7..8 excludes d2; yanked crane 1.3
    plan = expect_ok(ctx.plan(7, 5), 201)["plan"]
    ups = plan["upgrades"]
    expect_true(all(u["deployment_id"] == "d1" for u in ups),
                f"imported freeze excludes d2 on day7: {ups}")
    expect_true(all(u["ecosystem"] != "crane" for u in ups),
                "imported yank excludes crane libz 1.3")
    expect_true(len(ups) >= 1, "d1 has plain/wren libz upgrades on day7")
    # stage-3 export carries the legacy floor through another round-trip
    doc3 = ctx.get("/_test/export", token=None).json()
    ctx.reset()
    r = ctx.api.post("/_test/import", doc3, token=None, key=None, limit=10.0,
                     timeout=20.0)
    expect_status(r, 204, "stage-3 re-import preserving legacy floor")
    ctx.feed, ctx.scanner, ctx.ops = active["feed"], active["scanner"], active["ops"]
    ctx.teams = {"t1": active["t1"], "t2": active["t2"]}
    expect_error(ctx.get("/summary", token=ctx.ops, params={"as_of": 4}),
                 422, "validation_failed", "legacy floor persists after re-import")
    expect_status(ctx.get("/summary", token=ctx.ops, params={"as_of": 5}), 200)
    expect_status(ctx.get("/summary", token=ctx.ops, params={"as_of": 7}), 200)
    expect_equal(ctx.summary()["day"], 7, "highest day restored")
    # reset clears floor and history
    ctx.reset()
    expect_status(ctx.get("/summary", token=ctx.ops, params={"as_of": 0}), 200)
    expect_error(ctx.get("/summary", token=ctx.ops, params={"as_of": 1}),
                 422, "validation_failed", "reset clears legacy floor")


@check("s3_stage1_import_as_of_lower_bound_and_replay", "§Upgrades stage-1 import")
def import_stage1_as_of(ctx: Ctx):
    doc = json.loads((FIX / "stage1_export.json").read_text())
    exp = json.loads((FIX / "stage1_expectations.json").read_text())
    ctx.reset()
    r = ctx.api.post("/_test/import", doc, token=None, key=None, limit=10.0,
                     timeout=20.0)
    expect_status(r, 204, "stage-1 export import")
    active = exp["active_tokens"]
    ctx.feed, ctx.scanner, ctx.ops = active["feed"], active["scanner"], active["ops"]
    ctx.teams = {"t1": active["t1"], "t2": active["t2"]}
    # legacy lower bound highest day 5
    expect_error(ctx.get("/summary", token=ctx.ops, params={"as_of": 4}),
                 422, "validation_failed", "as_of below legacy highest day")
    expect_error(ctx.get("/exposures", token=ctx.ops, params={"as_of": 4}),
                 422, "validation_failed")
    expect_error(ctx.get("/deployments/d1", token=ctx.ops, params={"as_of": 4}),
                 422, "validation_failed")
    expect_error(ctx.get("/summary", token=ctx.ops, params={"as_of": 6}),
                 422, "validation_failed", "above current highest")
    s5 = ctx.get("/summary", token=ctx.ops, params={"as_of": 5})
    expect_status(s5, 200)
    expect_fields(s5.json(), exp["summary"])
    want_rows = exp["exposures"]["exposures"] if isinstance(exp["exposures"], dict) \
        else exp["exposures"]
    e5 = ctx.get("/exposures", token=ctx.ops, params={"as_of": 5, "limit": 500})
    expect_status(e5, 200)
    rows = e5.json()["exposures"]
    expect_equal(len(rows), len(want_rows))
    for got, want in zip(rows, want_rows):
        expect_fields(got, {**want, "ecosystem": "plain", "via": ["libz"]},
                      "stage-1 imported exposure at as_of 5")
    # exact old-shape stage-1 replay
    for r in exp["replays"]:
        resp = ctx.api.post(r["path"], r["body"], token=r["caller_token"], key=r["key"])
        expect_equal((resp.status, resp.json()), (r["status"], r["json"]),
                     f"stage-1 cached replay {r['key']}")
    # new scan day6 closes d2; as_of 5 still shows imported state, as_of 6 new
    expect_status(ctx.scan("d2", {"libz": "1.2.0"}, day=6), 200)
    s5b = ctx.get("/summary", token=ctx.ops, params={"as_of": 5})
    expect_status(s5b, 200)
    expect_fields(s5b.json(), exp["summary"])
    s6 = ctx.get("/summary", token=ctx.ops, params={"as_of": 6})
    expect_status(s6, 200)
    expect_fields(s6.json(), {"day": 6, "open_exposures": 1,
                              "exploited_open": 1})
    rows6 = ctx.get("/exposures", token=ctx.ops, params={"as_of": 6}).json()["exposures"]
    expect_equal([(e["deployment_id"], e["advisory_id"]) for e in rows6],
                 [("d1", "A1")], "as_of 6 reflects new scan")
    expect_error(ctx.get("/summary", token=ctx.ops, params={"as_of": 4}),
                 422, "validation_failed", "lower bound persists after new day")
    # new release response includes requires []
    r = expect_ok(s3_release(ctx, None, "brandnew", "1.0.0", day=6), 201)
    expect_fields(r, {"release": {"package": "brandnew", "version": "1.0.0",
                                  "day": 6, "requires": []}})


# ============================================================ stage-3 state transfer & restart

@check("s3_export_import_roundtrip_with_history_requires", "§Upgrades/§13 history")
def s3_roundtrip(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all())))
    for eco, pkg, ver, requires in [
        (None, "libz", "1.0.0", []), (None, "libz", "1.1.0", []),
        (None, "app", "1.0.0", [req("libz", None, "1.1.0")]),
        (None, "app", "2.0.0", [req("libz", "1.1.0", None)]),
        ("wren", "libz", "1.0.0", []), ("wren", "libz", "1.4.0", []),
        ("wren", "api", "1.0.0", [req("libz", "1.0.0", "1.4.0")]),
    ]:
        expect_status(s3_release(ctx, eco, pkg, ver, day=0, requires=requires), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.1.0"}],
                              severity=75, day=0), 201)
    expect_status(s2_advisory(ctx, "W", "wren", "libz",
                              [{"introduced": "1.0.0", "fixed": "1.4.0"}],
                              severity=90, day=0), 201)
    def capture():
        return {"summary": ctx.summary(), "exposures": ctx.exposures(limit=500),
                "deps": {d: ctx.deployment(d) for d in ("d1", "d2")}}

    snaps = {}
    expect_status(s2_scan(ctx, "d1", [("plain", "libz", "1.0.0"),
                                      ("plain", "app", "1.0.0")], day=1), 200)
    snaps[1] = capture()
    expect_status(s2_scan(ctx, "d2", [("wren", "libz", "1.0.0"),
                                      ("wren", "api", "1.0.0")], day=2), 200)
    snaps[2] = capture()
    expect_status(ctx.change("d1", 3, criticality=5), 200)
    snaps[3] = capture()
    expect_status(ctx.flag("W", 4), 200)
    k = "s3-key-rel"
    rbody = {"package": "libq", "version": "1.0.0", "day": 4}
    first = ctx.api.post("/releases", rbody, token=ctx.feed, key=k)
    expect_status(first, 201)
    snaps[4] = capture()
    kref = "s3-key-ref"
    dbody = {"package": "libz", "version": "1.0.0", "day": 5}
    firstref = ctx.api.post("/releases", dbody, token=ctx.feed, key=kref)
    expect_error(firstref, 409, "already_released")
    expect_status(ctx.plan(5, 3), 201)
    snaps[5] = capture()
    snap5 = snaps[5]
    expect_status(s2_yank(ctx, None, "libz", "1.1.0", day=5), 200)
    doc = ctx.get("/_test/export", token=None).json()
    # target alt state then import
    alt = make_reset([{"team_id": "z1", "token": "z-tok"}],
                     [{"deployment_id": "zd", "team_id": "z1", "criticality": 2,
                       "windows": [0]}], feed="z-f", scanner="z-s", ops="z-o")
    ctx.reset(alt)
    ctx.ok_release("ghost", "9.9.9", day=0)
    r = ctx.api.post("/_test/import", doc, token=None, key=None, limit=10.0,
                     timeout=20.0)
    expect_status(r, 204, "stage-3 import")
    ctx.feed, ctx.scanner, ctx.ops = FEED, SCANNER, OPS
    ctx.teams = dict(TEAM_TOKENS)
    expect_fields(ctx.summary(), snap5["summary"], "current summary restored")
    expect_equal(ctx.exposures(limit=500), snap5["exposures"], "current exposures")
    for dep, want in snap5["deps"].items():
        expect_fields(ctx.deployment(dep), want, f"deployment {dep} restored")
    # history restored: as_of every snapshot day
    for day, snap in sorted(snaps.items()):
        r = ctx.get("/exposures", token=ctx.ops, params={"as_of": day, "limit": 500})
        expect_status(r, 200)
        expect_equal(r.json(), snap["exposures"],
                     f"as_of {day} exposures history restored")
        r = ctx.get("/summary", token=ctx.ops, params={"as_of": day})
        expect_status(r, 200)
        expect_equal(r.json(), snap["summary"], f"as_of {day} summary history restored")
        for dep, want in snap["deps"].items():
            r = ctx.get(f"/deployments/{dep}", token=ctx.ops, params={"as_of": day})
            expect_status(r, 200)
            expect_equal(r.json()["deployment"], want,
                         f"as_of {day} deployment {dep} history restored")
    expect_error(ctx.get("/summary", token=ctx.ops, params={"as_of": 6}),
                 422, "validation_failed", "above highest 5 after import")
    # cached replay exact; yank survived; requires survived (plan day6 closure set)
    again = ctx.api.post("/releases", rbody, token=ctx.feed, key=k)
    expect_equal((again.status, again.json()), (first.status, first.json()))
    againref = ctx.api.post("/releases", dbody, token=ctx.feed, key=kref)
    expect_equal((againref.status, againref.json()),
                 (firstref.status, firstref.json()))
    expect_error(s2_yank(ctx, None, "libz", "1.1.0", day=6), 409, "already_yanked")
    # day6 plan slots 3: d1 plain libz needs upgrade to >1.1.0 (but 1.1.0 yanked,
    # and no other plain libz release) -> cannot close; wren d2 libz ->1.4.0 requires
    # upgrading wren api to2.0.0 (ver req 1.4.0) but api2.0 not released; no closure
    # instead verify requires preserved by exporting/releasing new versions after import
    expect_status(s3_release(ctx, None, "libz", "1.2.0", day=6), 201)
    expect_status(s3_release(ctx, "wren", "api", "2.0.0", day=6, requires=[
        req("libz", "1.4.0", "2.0.0")]), 201)
    plan = expect_ok(ctx.plan(7, 3), 201)["plan"]
    # wren closure set needs api2 + libz1.4; plain libz1.2 upgrade breaks app1.0
    # requirement unless app upgraded; app2 needs libz>=1.1, released -> joint set
    ups = plan["upgrades"]
    by_key = {(u["deployment_id"], u["ecosystem"], u["package"]): u["version"]
              for u in ups}
    if ("d2", "wren", "libz") in by_key:
        expect_true(("d2", "wren", "api") in by_key,
                    f"wren libz upgrade must carry api companion: {ups}")
    if ("d1", "plain", "libz") in by_key:
        expect_true(("d1", "plain", "app") in by_key,
                    f"plain libz upgrade must carry app companion: {ups}")
    expect_true(len(ups) >= 2,
                f"slots=3 rule 4 requires a joint closure set: {ups}")


@check("s3_restart_preserves_requires_via_history", "§2 durability stage-3")
def s3_restart(ctx: Ctx):
    if not ctx.restart_cmd:
        raise CheckFailure("restart check requires --container or --restart-cmd")
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all())))
    for eco, pkg, ver, requires in [
        (None, "libz", "1.0.0", []), (None, "libz", "1.1.0", []),
        (None, "app", "1.0.0", [req("libz", None, "1.1.0")]),
        (None, "app", "2.0.0", [req("libz", "1.1.0", None)]),
    ]:
        expect_status(s3_release(ctx, eco, pkg, ver, day=0, requires=requires), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.1.0"}],
                              severity=75, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [("plain", "libz", "1.0.0"),
                                      ("plain", "app", "1.0.0")], day=1), 200)
    snap1 = {"summary": ctx.summary(), "exposures": ctx.exposures(limit=500),
             "d1": ctx.deployment("d1")}
    expect_status(ctx.flag("A", 2), 200)
    expect_status(ctx.plan(2, 2), 201)
    snap2 = {"summary": ctx.summary(), "exposures": ctx.exposures(limit=500),
             "d1": ctx.deployment("d1")}
    ctx.restart()
    expect_fields(ctx.summary(), snap2["summary"], "current summary after restart")
    expect_equal(ctx.exposures(limit=500), snap2["exposures"])
    expect_fields(ctx.deployment("d1"), snap2["d1"])
    for day, snap in ((1, snap1), (2, snap2)):
        r = ctx.get("/summary", token=ctx.ops, params={"as_of": day})
        expect_status(r, 200)
        expect_equal(r.json(), snap["summary"], f"as_of {day} after restart")
        r = ctx.get("/exposures", token=ctx.ops, params={"as_of": day, "limit": 500})
        expect_status(r, 200)
        expect_equal(r.json(), snap["exposures"], f"as_of {day} exposures after restart")
        r = ctx.get("/deployments/d1", token=ctx.ops, params={"as_of": day})
        expect_status(r, 200)
        expect_equal(r.json()["deployment"], snap["d1"])
    # requires survived restart: day3 plan must carry app companion with libz upgrade
    plan = expect_ok(ctx.plan(3, 2), 201)["plan"]
    by_key = {(u["ecosystem"], u["package"]): u["version"] for u in plan["upgrades"]}
    expect_true(("plain", "libz") in by_key and ("plain", "app") in by_key,
                f"requires survived restart: plan {plan['upgrades']}")


@check("s3_dashboard_http_surface", "§Dashboard HTTP stage-3")
def dashboard_http(ctx: Ctx):
    r = ctx.get("/dashboard", token=None)
    expect_status(r, 200, "GET /dashboard")
    expect_true("text/html" in r.headers.get("content-type", "").lower()
                or "<html" in r.text.lower(), "dashboard served as HTML")
    res = ctx.get("/dashboard/", token=None)
    expect_error(res, 404, "not_found")
