"""Stage-2 verifier checks: ecosystems, versions, shared slots, yanks, freezes,
stage-1 export import, stage-2 state transfer/durability, dashboard HTTP surface."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import versions_s2 as V
from common import (FEED, OPS, SCANNER, TEAM_TOKENS, CheckFailure, Ctx, expect_equal,
                    expect_error, expect_fields, expect_ok, expect_status, expect_true,
                    make_reset, run_cases)
from registry import check

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _all():
    return [0, 1, 2, 3, 4, 5, 6]


def _deps(*specs):
    return [{"deployment_id": d, "team_id": t, "criticality": c, "windows": list(w)}
            for d, t, c, w in specs]


def _reset(ctx: Ctx, deployments=None, teams=None):
    teams = teams or [{"team_id": "t1", "token": TEAM_TOKENS["t1"]},
                      {"team_id": "t2", "token": TEAM_TOKENS["t2"]}]
    ctx.reset(make_reset(teams, deployments if deployments is not None
                         else _deps(("d1", "t1", 3, _all()),
                                    ("d2", "t2", 5, _all()),
                                    ("d3", "t1", 1, _all()))))


def s2_release(ctx: Ctx, eco, package, version, day=0, token=None):
    body = {"package": package, "version": version, "day": day}
    if eco is not None:
        body["ecosystem"] = eco
    return ctx.post("/releases", body, token=token or ctx.feed)


def s2_advisory(ctx: Ctx, advisory_id, eco, package, ranges, *, severity=50,
                likelihood=100, day=0, token=None):
    body = {"advisory_id": advisory_id, "package": package, "ranges": ranges,
            "severity": severity, "likelihood": likelihood, "day": day}
    if eco is not None:
        body["ecosystem"] = eco
    return ctx.post("/advisories", body, token=token or ctx.feed)


def s2_scan(ctx: Ctx, deployment_id, entries, day=0, token=None):
    """entries: list of (ecosystem or None, package, version)."""
    pkgs = []
    for eco, pkg, ver in entries:
        e = {"package": pkg, "version": ver}
        if eco is not None:
            e["ecosystem"] = eco
        pkgs.append(e)
    return ctx.post(f"/deployments/{deployment_id}/scans",
                    {"day": day, "packages": pkgs}, token=token or ctx.scanner)


def s2_yank(ctx: Ctx, eco, package, version, day, token=None):
    body = {"package": package, "version": version, "day": day}
    if eco is not None:
        body["ecosystem"] = eco
    return ctx.post("/yanks", body, token=token or ctx.feed)


def s2_freeze(ctx: Ctx, deployment_id, frm, until, day, token=None):
    return ctx.post("/freezes", {"deployment_id": deployment_id, "from": frm,
                                 "until": until, "day": day},
                    token=token or ctx.ops)


def _exposures_pairs(rows):
    return [(r["deployment_id"], r["advisory_id"]) for r in rows]


def _slot_cost(upgrades) -> int:
    cost = 0
    groups = set()
    for u in upgrades:
        eco = u["ecosystem"]
        if eco == "plain":
            cost += 1
        else:
            groups.add((eco, u["package"], V.key(eco, u["version"])))
    return cost + len(groups)


def _plan_exposures(running, advisories):
    """Expected open exposures from running packages and advisory specs.

    running: {dep: {(eco, pkg): version_text}}
    advisories: {aid: {ecosystem, package, ranges, ...}}
    Returns list of (dep, aid, eco, pkg, version).
    """
    out = []
    for dep in sorted(running):
        for aid, adv in advisories.items():
            key = (adv["ecosystem"], adv["package"])
            if key in running[dep] and V.inside(adv["ecosystem"], running[dep][key],
                                               adv["ranges"]):
                out.append((dep, aid, adv["ecosystem"], adv["package"],
                            running[dep][key]))
    return out


def check_s2_plan(plan, day, slots, running, windows, frozen, releases, yanked,
                  advisories, require_closing=False):
    """Hard rule-3 / slot / rule-4 validation for a stage-2 plan.

    releases: {(eco, pkg): [release_text, ...]} (same-version duplicates absent)
    yanked: set of (eco, pkg, version_key)
    frozen: callable(dep, day) -> bool
    """
    expect_fields(plan, {"day": day, "slots": slots}, "plan echo")
    upgrades = plan.get("upgrades")
    expect_true(isinstance(upgrades, list), f"plan upgrades list: {plan!r}")
    seen_pairs = set()
    exposures = _plan_exposures(running, advisories)
    for u in upgrades:
        expect_true(isinstance(u, dict), f"upgrade object: {u!r}")
        for f in ("deployment_id", "ecosystem", "package", "version"):
            expect_true(isinstance(u.get(f), str), f"upgrade {f} string: {u!r}")
        dep, eco, pkg, ver = (u["deployment_id"], u["ecosystem"], u["package"],
                              u["version"])
        expect_true(eco in V.ECOSYSTEMS, f"upgrade ecosystem valid: {u!r}")
        expect_true(dep in running, f"upgrade for unknown deployment {dep}")
        expect_true(day % 7 in windows[dep],
                    f"upgrade {u} outside windows on day {day}")
        expect_true(not frozen(dep, day), f"upgrade {u} for frozen deployment on day {day}")
        expect_true((eco, pkg) in running[dep],
                    f"upgrade {u} for package {eco} {pkg} not run by {dep}")
        rels = releases.get((eco, pkg), [])
        matching = [r for r in rels if V.same(eco, r, ver)]
        expect_true(bool(matching),
                    f"upgrade version {u} is not released for {eco} {pkg}")
        expect_true(V.compare(eco, ver, running[dep][(eco, pkg)]) > 0,
                    f"upgrade {u} not newer than running "
                    f"{running[dep][(eco, pkg)]}")
        expect_true((eco, pkg, V.key(eco, ver)) not in yanked,
                    f"upgrade {u} targets a yanked release")
        pair = (dep, eco, pkg)
        expect_true(pair not in seen_pairs, f"duplicate upgrade for {pair}")
        seen_pairs.add(pair)
    cost = _slot_cost(upgrades)
    expect_true(cost <= slots,
                f"plan uses {cost} slots > slots {slots} ({len(upgrades)} upgrades)")
    # Rule 4, counting slots: fewer than slots used only when no further allowed
    # upgrade would close an open exposure.
    if cost < slots:
        for dep, aid, eco, pkg, running_ver in exposures:
            if (dep, eco, pkg) in seen_pairs:
                continue
            if day % 7 not in windows[dep] or frozen(dep, day):
                continue
            adv = advisories[aid]
            for rel in releases.get((eco, pkg), []):
                if V.compare(eco, rel, running_ver) <= 0:
                    continue
                if (eco, pkg, V.key(eco, rel)) in yanked:
                    continue
                if V.inside(eco, rel, adv["ranges"]):
                    continue
                raise CheckFailure(
                    f"rule 4: plan uses {cost} of {slots} slots while upgrading "
                    f"{dep} {eco} {pkg} to {rel} would close {aid}")
    if require_closing:
        for u in upgrades:
            dep, eco, pkg, ver = (u["deployment_id"], u["ecosystem"], u["package"],
                                  u["version"])
            closes = False
            for d2, aid, e2, p2, _r in exposures:
                if (d2, e2, p2) == (dep, eco, pkg) and not V.inside(
                        eco, ver, advisories[aid]["ranges"]):
                    closes = True
                    break
            expect_true(closes, f"policy: upgrade {u} closes no open exposure")
    return upgrades, cost


# ============================================================ ecosystems

@check("s2_ecosystems_identity_records_and_validation", "§Ecosystems")
def ecosystems_identity(ctx: Ctx):
    _reset(ctx)
    # omitted ecosystem defaults to plain; explicit plain is the same package
    r = s2_release(ctx, None, "libz", "1.0.0")
    expect_fields(expect_ok(r, 201, "plain default release"),
                  {"release": {"ecosystem": "plain", "package": "libz",
                               "version": "1.0.0", "day": 0}}, "default plain release")
    expect_error(s2_release(ctx, "plain", "libz", "1.0.0"), 409, "already_released",
                 "explicit plain is the same package")
    # same name, different ecosystems are distinct packages
    expect_fields(expect_ok(s2_release(ctx, "wren", "libz", "1.0.0"), 201),
                  {"release": {"ecosystem": "wren", "package": "libz",
                               "version": "1.0.0", "day": 0}})
    expect_fields(expect_ok(s2_release(ctx, "crane", "libz", "1.0.0"), 201),
                  {"release": {"ecosystem": "crane", "package": "libz",
                               "version": "1.0.0", "day": 0}})
    expect_fields(expect_ok(s2_release(ctx, "heron", "libz", "1.0"), 201),
                  {"release": {"ecosystem": "heron", "package": "libz",
                               "version": "1.0", "day": 0}})
    expect_error(s2_release(ctx, "wren", "libz", "1.0.0"), 409, "already_released")
    # invalid ecosystem values on release / advisory / scan
    cases = []
    for val in ("rust", "PLAIN", "", "plain ", "Wren", 5, True, None):
        cases.append((f"release ecosystem {val!r}", lambda val=val: expect_error(
            ctx.post("/releases", {"ecosystem": val, "package": "bad", "version": "1.0.0",
                                   "day": 0}, token=ctx.feed),
            422, "validation_failed", f"release ecosystem {val!r}")))
        cases.append((f"advisory ecosystem {val!r}", lambda val=val: expect_error(
            ctx.post("/advisories", {
                "advisory_id": f"BAD-{str(val)}", "ecosystem": val, "package": "libz",
                "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
                "severity": 10, "likelihood": 10, "day": 0}, token=ctx.feed),
            422, "validation_failed", f"advisory ecosystem {val!r}")))
        if val is None:
            cases.append((f"scan ecosystem {val!r}", lambda: expect_error(
                ctx.post("/deployments/d1/scans", {"day": 0, "packages": [
                    {"ecosystem": None, "package": "libz", "version": "1.0.0"}]},
                    token=ctx.scanner), 422, "validation_failed",
                "scan explicit null ecosystem")))
        else:
            cases.append((f"scan ecosystem {val!r}", lambda val=val: expect_error(
                s2_scan(ctx, "d1", [(val, "libz", "1.0.0")], day=0),
                422, "validation_failed", f"scan ecosystem {val!r}")))
    run_cases(cases)
    # unknown release is per (ecosystem, package): release a version only in plain
    expect_status(s2_release(ctx, None, "libz", "9.0.0", day=0), 201)
    expect_error(s2_scan(ctx, "d2", [("wren", "libz", "9.0.0")], day=0),
                 409, "unknown_release", "cross-ecosystem version not released")
    expect_error(s2_scan(ctx, "d2", [("crane", "libz", "9.0.0")], day=0),
                 409, "unknown_release", "cross-ecosystem version not released")
    expect_status(s2_scan(ctx, "d2", [("plain", "libz", "9.0.0")], day=0), 200,
                  "plain release known")
    # heron 1.0.0 equals released heron 1.0 (trailing zero) -> known release
    expect_status(s2_scan(ctx, "d2", [("heron", "libz", "1.0.0")], day=0), 200,
                  "heron 1.0.0 same version as released 1.0")
    expect_error(s2_scan(ctx, "d2", [("heron", "libz", "1!0.0")], day=0),
                 409, "unknown_release", "heron epoch 1 not released")
    # advisory range bounds validated in the advisory's ecosystem
    expect_error(s2_advisory(ctx, "R1", "plain", "libz",
                             [{"introduced": "2.0", "fixed": "3.0"}]), 422,
                 "validation_failed", "plain requires three components")
    expect_error(s2_advisory(ctx, "R2", "wren", "libz",
                             [{"introduced": "2.0", "fixed": "3.0"}]), 422,
                 "validation_failed", "wren requires three components")
    expect_status(s2_advisory(ctx, "R3", "heron", "libz",
                              [{"introduced": "2.0", "fixed": "3.0"}], day=0), 201,
                  "heron range valid")
    expect_status(s2_advisory(ctx, "R4", "crane", "libz",
                              [{"introduced": "2.0", "fixed": "3.0"}], day=0), 201,
                  "crane range valid")
    # deployment packages ordered by ecosystem name, then package name (string order)
    expect_status(s2_release(ctx, "wren", "aaa", "1.0.0", day=0), 201)
    dep = expect_ok(s2_scan(ctx, "d1", [
        ("wren", "libz", "1.0.0"), ("plain", "libz", "1.0.0"),
        ("crane", "libz", "1.0.0"), ("heron", "libz", "1.0"),
        ("wren", "aaa", "1.0.0")], day=0), 200)["deployment"]
    got = [(p["ecosystem"], p["package"], p["version"]) for p in dep["packages"]]
    expect_equal(got, [("crane", "libz", "1.0.0"), ("heron", "libz", "1.0"),
                       ("plain", "libz", "1.0.0"), ("wren", "aaa", "1.0.0"),
                       ("wren", "libz", "1.0.0")],
                 "deployment packages order: ecosystem then package string order")
    expect_fields(ctx.deployment("d1"), {"packages": dep["packages"]})


@check("s2_ecosystems_exposures_and_filter", "§Ecosystems/GET /exposures filter")
def ecosystems_exposures_filter(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all()),
                      ("d3", "t1", 1, _all())))
    # releases across ecosystems for package libz + libq
    specs = [
        ("plain", "libz", "1.0.0", "2.0.0"),
        ("wren", "libz", "1.0.0", "2.0.0"),
        ("heron", "libz", "1.0", "2.0"),
        ("crane", "libz", "1.0", "2.0"),
        ("wren", "libq", "1.0.0", "1.2.0"),
    ]
    for eco, pkg, v1, v2 in specs:
        expect_status(s2_release(ctx, eco, pkg, v1, day=0), 201,
                      f"release {eco} {pkg} {v1}")
        expect_status(s2_release(ctx, eco, pkg, v2, day=0), 201,
                      f"release {eco} {pkg} {v2}")
    advisories = {
        "A-plain": ("plain", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}]),
        "A-wren": ("wren", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}]),
        "A-heron": ("heron", "libz", [{"introduced": "1.0", "fixed": "2.0"}]),
        "A-crane": ("crane", "libz", [{"introduced": "1.0", "fixed": "2.0"}]),
        "A-wrenq": ("wren", "libq", [{"introduced": "1.0.0", "fixed": "1.2.0"}]),
    }
    for aid, (eco, pkg, ranges) in advisories.items():
        expect_status(s2_advisory(ctx, aid, eco, pkg, ranges, severity=50, day=0),
                      201, f"advisory {aid}")
    expect_status(s2_scan(ctx, "d1", [("plain", "libz", "1.0.0"),
                                      ("wren", "libz", "1.0.0"),
                                      ("wren", "libq", "1.0.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d2", [("heron", "libz", "1.0"),
                                      ("crane", "libz", "1.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d3", [("crane", "libz", "2.0")], day=0), 200)

    def pair_list(r):
        return [(e["deployment_id"], e["advisory_id"], e["ecosystem"], e["package"])
                for e in r["exposures"]]

    def pairs(token=None, **params):
        return pair_list(ctx.exposures(token=token, **params))

    expected_all = [
        ("d1", "A-plain", "plain", "libz"),
        ("d1", "A-wren", "wren", "libz"),
        ("d1", "A-wrenq", "wren", "libq"),
        ("d2", "A-crane", "crane", "libz"),
        ("d2", "A-heron", "heron", "libz"),
    ]
    cases = [
        ("ops all", lambda: expect_equal(pairs(), expected_all, "all exposures")),
        ("plain", lambda: expect_equal(pairs(ecosystem="plain"), expected_all[:1],
                                       "plain")),
        ("wren", lambda: expect_equal(pairs(ecosystem="wren"), expected_all[1:3],
                                      "wren")),
        ("heron", lambda: expect_equal(pairs(ecosystem="heron"),
                                       [expected_all[4]], "heron")),
        ("crane", lambda: expect_equal(
            sorted(pairs(ecosystem="crane")), [
                ("d2", "A-crane", "crane", "libz")], "crane")),
        ("team t1 wren", lambda: expect_equal(
            pairs(token=ctx.teams["t1"], ecosystem="wren"), expected_all[1:3],
            "team wren")),
        ("team t2 crane", lambda: expect_equal(
            pairs(token=ctx.teams["t2"], ecosystem="crane"),
            [("d2", "A-crane", "crane", "libz")], "team crane")),
        ("filter + deployment_id", lambda: expect_equal(
            pairs(ecosystem="crane", deployment_id="d3"), [], "crane d3 (fixed)")),
    ]
    for bad in ("rust", "PLAIN", "", "plain ", "wren2"):
        cases.append((f"invalid ecosystem {bad!r}", lambda bad=bad: expect_error(
            ctx.get("/exposures", token=ctx.ops, params={"ecosystem": bad}),
            422, "validation_failed", f"ecosystem={bad!r}")))
    cases.append(("repeated ecosystem parameter 422", lambda: expect_error(
        ctx.api.get("/exposures", token=ctx.ops,
                    params=[("ecosystem", "wren"), ("ecosystem", "plain")]),
        422, "validation_failed", "repeated ecosystem")))
    cases.append(("unknown extra params ignored with ecosystem", lambda: expect_equal(
        pair_list(ctx.exposures(ecosystem="wren", foo="bar")),
        expected_all[1:3], "wren + extra params")))
    cases.append(("ecosystem filter before pagination", lambda: (
        lambda r: (expect_equal(pair_list(r), expected_all[1:2], "wren limit 1"),
                   expect_fields(r, {"has_more": True})))(ctx.exposures(
            ecosystem="wren", limit=1))))
    cases.append(("ecosystem + after cursor", lambda: expect_equal(
        pair_list(ctx.exposures(ecosystem="wren", after="d1/A-wren")),
        expected_all[2:3], "wren after first")))
    # field shape includes ecosystem beside package
    rows = ctx.exposures(ecosystem="heron")["exposures"]
    expect_fields(rows[0], {"deployment_id": "d2", "advisory_id": "A-heron",
                            "ecosystem": "heron", "package": "libz",
                            "version": "1.0", "opened_day": 0, "fix_by": 90,
                            "exploited": False, "overdue": False}, "heron exposure")
    # invalid ecosystem still wins over unknown deployment_id
    cases.append(("ecosystem 422 wins over deployment 404", lambda: expect_error(
        ctx.get("/exposures", token=ctx.ops,
                params={"ecosystem": "rust", "deployment_id": "NOPE"}),
        422, "validation_failed")))
    run_cases(cases)


# ============================================================ versions

def _range_order_cases(ctx, eco, pairs, eq_pairs, package):
    cases = []
    for i, (older, newer) in enumerate(pairs):
        aid = f"ORD-{eco}-{i}"
        expect_true(V.compare(eco, older, newer) == -1,
                    f"verifier self-check: {eco} {older} < {newer}")
        cases.append((f"{eco} {older} < {newer}", lambda aid=aid, older=older,
                      newer=newer: expect_status(
            s2_advisory(ctx, aid, eco, package,
                        [{"introduced": older, "fixed": newer}],
                        severity=10, day=0), 201,
            f"{eco} range {older} -> {newer}")))
        cases.append((f"{eco} reversed {newer} > {older}", lambda older=older,
                      newer=newer, rid=f"REV-{eco}-{i}": expect_error(
            s2_advisory(ctx, rid, eco, package,
                        [{"introduced": newer, "fixed": older}], day=0),
            422, "validation_failed", f"reversed {newer} -> {older}")))
    for i, (a, b) in enumerate(eq_pairs):
        expect_true(V.same(eco, a, b), f"verifier self-check: {eco} {a} == {b}")
        cases.append((f"{eco} same version {a} == {b}", lambda a=a, b=b,
                      eid=f"EQ-{eco}-{i}": expect_error(
            s2_advisory(ctx, eid, eco, package,
                        [{"introduced": a, "fixed": b}], day=0),
            422, "validation_failed", f"introduced==fixed by {eco} order")))
    run_cases(cases)


@check("s2_version_grammar_wren", "§Versions wren")
def versions_wren_grammar(ctx: Ctx):
    _reset(ctx)
    valid = ["1.4.0", "1.4.0-rc.2", "1.4.0+exp.7", "1.4.0-rc.2+exp.7",
             "0.0.0-0", "1.0.0-alpha-1.2+0.abc-X", "1.0.0-0a", "1.10.0",
             "1.4.0--", "1.4.0+01"]
    for i, ver in enumerate(valid):
        resp = s2_release(ctx, "wren", f"p{i}", ver, day=0)
        expect_fields(expect_ok(resp, 201, f"wren release {ver}"),
                      {"release": {"ecosystem": "wren", "package": f"p{i}",
                                   "version": ver, "day": 0}},
                      f"wren release {ver}")
    invalid = ["1.4", "1.4.0.1", "01.4.0", "1.04.0", "1.4.00", "1.4.0-", "1.4.0+",
               "1.4.0-01", "1.4.0-a..b", "1.4.0-.a", "1.4.0-a.", "1.4.0-a_b",
               "1.4.0-a+b+c", "v1.4.0", " 1.4.0", "1.4.0 ", "1.4.0\n", "1.4.0-ä",
               "1000000000.0.0", 123, None]
    cases = [("valid release", lambda: None)]
    for i, ver in enumerate(invalid):
        cases.append((f"wren invalid release {ver!r}", lambda ver=ver: expect_error(
            ctx.post("/releases", {"ecosystem": "wren", "package": "bad",
                                   "version": ver, "day": 0}, token=ctx.feed),
            422, "validation_failed", f"wren invalid {ver!r}")))
        if ver is not None:
            cases.append((f"wren invalid range {ver!r}", lambda ver=ver, idx=i: expect_error(
                s2_advisory(ctx, f"BADW-{idx}", "wren", "bad",
                            [{"introduced": ver, "fixed": "2.0.0"}], day=0),
                422, "validation_failed", f"wren range {ver!r}")))
    # length > 64 vs 64
    ok64 = "1.0.0+" + "a" * 58
    bad65 = "1.0.0+" + "a" * 59
    expect_equal(len(ok64), 64)
    expect_equal(len(bad65), 65)
    cases.append(("64-char wren version ok", lambda: expect_status(
        s2_release(ctx, "wren", "len", ok64, day=0), 201)))
    cases.append(("65-char wren version invalid", lambda: expect_error(
        s2_release(ctx, "wren", "len", bad65, day=0), 422, "validation_failed")))
    # scan version validated in wren grammar
    expect_status(s2_release(ctx, "wren", "libz", "1.0.0", day=0), 201)
    cases.append(("scan invalid wren version", lambda: expect_error(
        s2_scan(ctx, "d1", [("wren", "libz", "2.0")], day=0),
        422, "validation_failed", "scan wren 2.0")))
    run_cases(cases)


@check("s2_version_grammar_heron", "§Versions heron")
def versions_heron_grammar(ctx: Ctx):
    _reset(ctx)
    valid = ["2.0", "2", "1.4.2", "1!0.3", "2.0rc1", "2.0.post3", "3.1.dev0",
             "2.0a0", "2.0b1", "2.0.1.2.3", "0!0", "999999999.0.0.0.999999999"]
    cases = []
    for i, ver in enumerate(valid):
        cases.append((f"heron valid {ver}", lambda i=i, ver=ver: expect_fields(
            expect_ok(s2_release(ctx, "heron", f"p{i}", ver, day=0), 201,
                      f"heron release {ver}"),
            {"release": {"ecosystem": "heron", "package": f"p{i}", "version": ver,
                         "day": 0}})))
    invalid = ["2.0.1.2.3.4", "2.0rc", "2.0a", "2.0b", "2.0.post", "2.0.dev", "2.0alpha1",
               "2.0-1", "2.0_1", "2.0.post01", "2.0rc01", "2.0.dev00", "01!0.3",
               "1!01.3", "1!0.03", "!0.3", "v2.0", "2.", ".2", "2..0", "",
               "2.0.post1a", "2.0a1b", " 2.0", "2.0 ", 5, None]
    for ver in invalid:
        cases.append((f"heron invalid release {ver!r}", lambda ver=ver: expect_error(
            ctx.post("/releases", {"ecosystem": "heron", "package": "bad",
                                   "version": ver, "day": 0}, token=ctx.feed),
            422, "validation_failed", f"heron invalid {ver!r}")))
    cases.append(("heron invalid range", lambda: expect_error(
        s2_advisory(ctx, "BADH", "heron", "bad",
                    [{"introduced": "2.0alpha1", "fixed": "2.1"}], day=0),
        422, "validation_failed")))
    cases.append(("heron 65 chars invalid", lambda: expect_error(
        s2_release(ctx, "heron", "len", "1.0" + "0" * 0 + ".post1" + "0" * 60, day=0),
        422, "validation_failed")))
    cases.append(("scan invalid heron version", lambda: expect_error(
        s2_scan(ctx, "d1", [("heron", "libz", "2.0.0.0.0.0")], day=0),
        422, "validation_failed")))
    run_cases(cases)


@check("s2_version_grammar_crane", "§Versions crane")
def versions_crane_grammar(ctx: Ctx):
    _reset(ctx)
    valid = ["1.2", "1.2-3", "2:0.9~rc1-1", "1.10+dfsg.1", "0:1.2", "1.2~", "1.2+",
             "1.02", "1.2-00", "000000001", "1.2-123456789", "2:1.0.0-0"]
    cases = []
    for i, ver in enumerate(valid):
        cases.append((f"crane valid {ver}", lambda i=i, ver=ver: expect_fields(
            expect_ok(s2_release(ctx, "crane", f"p{i}", ver, day=0), 201,
                      f"crane release {ver}"),
            {"release": {"ecosystem": "crane", "package": f"p{i}", "version": ver,
                         "day": 0}})))
    invalid = ["a1", "1.2-", "1-2-3", "1234567890.1", "1.2-1234567890", "1.0000000000",
               "1.2_1", ":1.2", "1:2:3", "01:1.2", "1!", "1.2 3", " 1.2", "1.2 ",
               ".1", "", "1.2-1a_b", "1.2/a", "1:1.1234567890", 7, None]
    for ver in invalid:
        cases.append((f"crane invalid release {ver!r}", lambda ver=ver: expect_error(
            ctx.post("/releases", {"ecosystem": "crane", "package": "bad",
                                   "version": ver, "day": 0}, token=ctx.feed),
            422, "validation_failed", f"crane invalid {ver!r}")))
    ok64 = "1" + "a" * 63
    bad65 = "1" + "a" * 64
    expect_equal((len(ok64), len(bad65)), (64, 65))
    cases.append(("crane 64 ok", lambda: expect_status(
        s2_release(ctx, "crane", "len", ok64, day=0), 201)))
    cases.append(("crane 65 invalid", lambda: expect_error(
        s2_release(ctx, "crane", "len", bad65, day=0), 422, "validation_failed")))
    cases.append(("crane scan invalid", lambda: expect_error(
        s2_scan(ctx, "d1", [("crane", "libz", "a1")], day=0),
        422, "validation_failed")))
    run_cases(cases)


@check("s2_version_order_and_equality_wren", "§Versions wren order")
def versions_wren_order(ctx: Ctx):
    _reset(ctx)
    pairs = [
        ("1.4.0-alpha", "1.4.0-alpha.1"),
        ("1.4.0-alpha.beta", "1.4.0-beta"),
        ("1.4.0-beta", "1.4.0-beta.2"),
        ("1.4.0-beta.2", "1.4.0-beta.11"),
        ("1.4.0-beta.11", "1.4.0-rc.1"),
        ("1.4.0-rc.1", "1.4.0"),
        ("1.4.0-alpha", "1.4.0-1"),
        ("1.4.0-2", "1.4.0-10"),
        ("1.4.0-a", "1.4.0-a-b"),
        ("1.4.0-rc.1", "1.4.0-rc.1.0"),
        ("1.4.0-rc.1+build.5", "1.4.0"),
        ("1.9.0", "1.10.0"),
        ("1.9.0", "1.10.0-alpha"),
        ("1.4.0-1", "1.4.0-2"),
    ]
    eq = [("1.4.0", "1.4.0+exp.7"), ("1.4.0+a", "1.4.0+b"),
          ("1.4.0-rc.1+x", "1.4.0-rc.1+y")]
    _range_order_cases(ctx, "wren", pairs, eq, "ord")
    # range containment boundaries with equivalent spellings
    expect_status(s2_release(ctx, "wren", "libz", "1.4.0-rc.1", day=0), 201)
    expect_status(s2_release(ctx, "wren", "libz", "1.4.0", day=0), 201)
    expect_status(s2_advisory(ctx, "A", "wren", "libz",
                              [{"introduced": "1.4.0-rc.1", "fixed": "1.4.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [("wren", "libz", "1.4.0-rc.1+exp.7")], day=0), 200)
    expect_status(s2_scan(ctx, "d2", [("wren", "libz", "1.4.0+build")], day=0), 200)
    rows = {e["deployment_id"]: e for e in ctx.exposures()["exposures"]}
    expect_equal(sorted(rows), ["d1"], "wren boundary: pre-release inside, release outside")
    expect_fields(rows["d1"], {"version": "1.4.0-rc.1+exp.7", "ecosystem": "wren",
                               "package": "libz"})


@check("s2_version_order_and_equality_heron", "§Versions heron order")
def versions_heron_order(ctx: Ctx):
    _reset(ctx)
    pairs = [
        ("2.0.dev0", "2.0a0"), ("2.0a0", "2.0b0"), ("2.0b0", "2.0rc0"),
        ("2.0rc0", "2.0"), ("2.0", "2.0.post0"), ("2.0.dev1", "2.0.dev2"),
        ("2.0a1", "2.0a2"), ("2.0b1", "2.0b2"), ("2.0rc1", "2.0rc10"),
        ("2.0.post1", "2.0.post10"), ("1.0", "2.0"),
        ("2.0", "2.0.0.0.1"), ("2.0.9", "2.1"), ("999.0", "1!0.0"),
        ("1!0.0", "2!0.0"), ("2.0rc1", "2.0rc2"), ("2.0a1", "2.0rc0"),
        ("2.0rc9", "2.0"), ("2.0", "2.0.post1"), ("1.0.post9", "1.0.1.dev0"),
    ]
    eq = [("2.0", "2.0.0"), ("2.0", "0!2.0"), ("2.0", "2.0.0.0.0"),
          ("2.0.1", "2.0.1.0.0")]
    _range_order_cases(ctx, "heron", pairs, eq, "ord")
    expect_status(s2_release(ctx, "heron", "libz", "2.0rc1", day=0), 201)
    expect_status(s2_release(ctx, "heron", "libz", "2.0", day=0), 201)
    expect_status(s2_advisory(ctx, "A", "heron", "libz",
                              [{"introduced": "2.0rc1", "fixed": "2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [("heron", "libz", "0!2.0rc1")], day=0), 200)
    expect_status(s2_scan(ctx, "d2", [("heron", "libz", "2.0.0")], day=0), 200)
    rows = {e["deployment_id"]: e for e in ctx.exposures()["exposures"]}
    expect_equal(sorted(rows), ["d1"], "heron: rc1 spelling inside, 2.0.0 == fixed outside")
    expect_fields(rows["d1"], {"version": "0!2.0rc1", "ecosystem": "heron"})


@check("s2_version_order_and_equality_crane", "§Versions crane order")
def versions_crane_order(ctx: Ctx):
    _reset(ctx)
    pairs = [
        ("1.2~rc1", "1.2"), ("1.2~", "1.2"), ("1.2", "1.2a"), ("1.2a", "1.2b"),
        ("1.2b", "1.2."), ("1.2.", "1.2+"), ("1.2", "1.2-1"), ("1.2-2", "1.2-10"),
        ("1.2-3", "1.2+1"), ("1.2", "1.10"), ("1.9", "1.10"),
        ("9.9", "1:0.1"), ("1:9.9", "2:0.1"), ("1.2a", "1.2.1"),
        ("2:0.9~rc1-1", "2:0.9-1"), ("1.2", "1.2+dfsg.1"),
        ("1.2A", "1.2a"), ("1.2a1", "1.2a2"), ("1.2a2", "1.2a10"),
        ("1.2-1", "1.2-1.1"),
    ]
    eq = [("1.2", "1.2-0"), ("1.2", "1.02"), ("1.2", "0:1.2"), ("1.2", "1.2-00"),
          ("1.2-0", "1.2-000"), ("2:1.2", "2:01.02"), ("1.0-01", "1.0-1")]
    _range_order_cases(ctx, "crane", pairs, eq, "ord")
    expect_status(s2_release(ctx, "crane", "libz", "1.2", day=0), 201)
    expect_status(s2_release(ctx, "crane", "libz", "1.10", day=0), 201)
    expect_status(s2_advisory(ctx, "A", "crane", "libz",
                              [{"introduced": "1.2", "fixed": "1.10"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [("crane", "libz", "1.02")], day=0), 200)
    expect_status(s2_scan(ctx, "d2", [("crane", "libz", "1.010")], day=0), 200)
    rows = {e["deployment_id"]: e for e in ctx.exposures()["exposures"]}
    expect_equal(sorted(rows), ["d1"], "crane: 1.02 == introduced in, 1.010 == fixed out")
    expect_fields(rows["d1"], {"version": "1.02", "ecosystem": "crane"})


@check("s2_same_version_equality_and_record_text", "§Versions same version/records")
def versions_same_and_text(ctx: Ctx):
    # wren: build metadata ignored, release text preserved, yank names release as released
    _reset(ctx)
    r = expect_ok(s2_release(ctx, "wren", "libz", "1.4.0+exp.7", day=0), 201)
    expect_fields(r, {"release": {"ecosystem": "wren", "package": "libz",
                                  "version": "1.4.0+exp.7", "day": 0}})
    expect_error(s2_release(ctx, "wren", "libz", "1.4.0+other", day=0),
                 409, "already_released", "wren build metadata ignored")
    expect_error(s2_release(ctx, "wren", "libz", "1.4.0", day=0),
                 409, "already_released", "wren release == release+build")
    expect_status(s2_release(ctx, "wren", "libz", "1.4.0-rc.1", day=0), 201)
    # scan with equivalent spelling accepted; stores scanned text
    expect_status(s2_scan(ctx, "d1", [("wren", "libz", "1.4.0+other")], day=0), 200)
    dep = ctx.deployment("d1")
    expect_equal(dep["packages"], [{"ecosystem": "wren", "package": "libz",
                                    "version": "1.4.0+other"}],
                 "deployment keeps scan text")
    # advisory range text preserved; plan names the release as released
    _reset(ctx)
    expect_status(s2_release(ctx, "wren", "libz", "1.4.0-rc.1", day=0), 201)
    expect_status(s2_release(ctx, "wren", "libz", "1.4.0+exp.7", day=0), 201)
    expect_status(s2_advisory(ctx, "A", "wren", "libz",
                              [{"introduced": "1.4.0-rc.1", "fixed": "1.4.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [("wren", "libz", "1.4.0-rc.1+scan")], day=0), 200)
    e = ctx.exposures()["exposures"][0]
    expect_fields(e, {"ecosystem": "wren", "package": "libz",
                      "version": "1.4.0-rc.1+scan"}, "exposure keeps scan text")
    plan = ctx.ok_plan(0, 1)
    expect_fields(plan["upgrades"][0], {"deployment_id": "d1", "ecosystem": "wren",
                                        "package": "libz", "version": "1.4.0+exp.7"},
                  "upgrade names release as released")
    y = expect_ok(s2_yank(ctx, "wren", "libz", "1.4.0+different", day=0), 200)
    expect_fields(y, {"yank": {"ecosystem": "wren", "package": "libz",
                               "version": "1.4.0+exp.7", "day": 0}},
                  "yank names release as released")
    expect_error(s2_yank(ctx, "wren", "libz", "1.4.0", day=0),
                 409, "already_yanked", "second yank by equivalent spelling")

    # heron equality: 2.0 == 2.0.0 == 0!2.0; padding; release/scan/yank text
    _reset(ctx)
    expect_status(s2_release(ctx, "heron", "libz", "2.0", day=0), 201)
    expect_error(s2_release(ctx, "heron", "libz", "2.0.0", day=0), 409, "already_released")
    expect_error(s2_release(ctx, "heron", "libz", "0!2.0", day=0), 409, "already_released")
    expect_status(s2_scan(ctx, "d1", [("heron", "libz", "2.0.0.0.0")], day=0), 200)
    expect_equal(ctx.deployment("d1")["packages"][0]["version"], "2.0.0.0.0",
                 "heron deployment keeps scanned spelling")
    y = expect_ok(s2_yank(ctx, "heron", "libz", "0!2.0.0", day=0), 200)["yank"]
    expect_fields(y, {"ecosystem": "heron", "package": "libz", "version": "2.0"},
                  "heron yank names release as released")

    # crane equality: 1.2 == 1.2-0 == 0:1.2 == 1.02 == 1.2-00
    _reset(ctx)
    expect_status(s2_release(ctx, "crane", "libz", "1.2", day=0), 201)
    for eqv in ("1.2-0", "0:1.2", "1.02", "1.2-00"):
        expect_error(s2_release(ctx, "crane", "libz", eqv, day=0), 409,
                     "already_released", f"crane same version {eqv}")
    expect_status(s2_scan(ctx, "d1", [("crane", "libz", "1.02")], day=0), 200)
    expect_equal(ctx.deployment("d1")["packages"][0]["version"], "1.02",
                 "crane keeps scanned spelling")
    y = expect_ok(s2_yank(ctx, "crane", "libz", "1.2-000", day=0), 200)["yank"]
    expect_fields(y, {"ecosystem": "crane", "package": "libz", "version": "1.2"})


# ============================================================ shared slots

@check("s2_plans_shared_slot_non_plain_group", "§Plans shared slots")
def shared_slots_group(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all()),
                      ("d3", "t1", 1, _all())))
    expect_status(s2_release(ctx, "heron", "libz", "1.0", day=0), 201)
    expect_status(s2_release(ctx, "heron", "libz", "2.0", day=0), 201)
    expect_status(s2_advisory(ctx, "A", "heron", "libz",
                              [{"introduced": "1.0", "fixed": "2.0"}],
                              severity=50, day=0), 201)
    running = {}
    for d in ("d1", "d2", "d3"):
        expect_status(s2_scan(ctx, d, [("heron", "libz", "1.0")], day=0), 200)
        running[d] = {("heron", "libz"): "1.0"}
    windows = {d: _all() for d in running}
    releases = {("heron", "libz"): ["1.0", "2.0"]}
    advisories = {"A": {"ecosystem": "heron", "package": "libz",
                        "ranges": [{"introduced": "1.0", "fixed": "2.0"}]}}
    frozen = lambda d, day: False
    # slots=1: three upgrades share one slot
    plan = ctx.ok_plan(0, 1)
    upgrades, cost = check_s2_plan(plan, 0, 1, running, windows, frozen,
                                   releases, set(), advisories)
    expect_equal(cost, 1, "heron libz 2.0 on 3 deployments takes one slot")
    expect_equal(sorted((u["deployment_id"], u["ecosystem"], u["package"],
                         u["version"]) for u in upgrades),
                 [("d1", "heron", "libz", "2.0"), ("d2", "heron", "libz", "2.0"),
                  ("d3", "heron", "libz", "2.0")],
                 "shared-slot group covers all three deployments")
    # slots=2: still 3 upgrades, cost 1 < 2, rule 4 satisfied (nothing further closable)
    plan = ctx.ok_plan(1, 2)
    upgrades, cost = check_s2_plan(plan, 1, 2, running, windows, frozen,
                                   releases, set(), advisories)
    expect_equal(cost, 1)
    expect_equal(len(upgrades), 3)


@check("s2_plans_shared_slot_versions_ecosystems_mixed", "§Plans shared slots")
def shared_slots_mixed(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 3, _all()),
                      ("d3", "t1", 3, _all()), ("d4", "t2", 3, _all())))
    # d1 needs heron libz 2.0; d2 needs heron libz 2.1 (runs 2.0); d3 needs crane libz 2.0;
    # d4 plain libz needs 1.2.0. Each non-plain version group is one slot; plain is one each.
    for eco, pkg, ver in [("heron", "libz", "1.0"), ("heron", "libz", "2.0"),
                          ("heron", "libz", "2.1"), ("crane", "libz", "1.0"),
                          ("crane", "libz", "2.0"), ("plain", "libz", "1.0.0"),
                          ("plain", "libz", "1.2.0")]:
        expect_status(s2_release(ctx, eco, pkg, ver, day=0), 201)
    advs = [
        ("A1", "heron", "libz", "1.0", "2.0"),
        ("A2", "heron", "libz", "2.0", "2.1"),
        ("A3", "crane", "libz", "1.0", "2.0"),
        ("A4", "plain", "libz", "1.0.0", "1.2.0"),
    ]
    advisories = {}
    for aid, eco, pkg, a, b in advs:
        expect_status(s2_advisory(ctx, aid, eco, pkg,
                                  [{"introduced": a, "fixed": b}],
                                  severity=50, day=0), 201)
        advisories[aid] = {"ecosystem": eco, "package": pkg,
                           "ranges": [{"introduced": a, "fixed": b}]}
    run = {
        "d1": ("heron", "libz", "1.0"),
        "d2": ("heron", "libz", "2.0"),
        "d3": ("crane", "libz", "1.0"),
        "d4": ("plain", "libz", "1.0.0"),
    }
    running = {}
    for dep, (eco, pkg, ver) in run.items():
        expect_status(s2_scan(ctx, dep, [(eco, pkg, ver)], day=0), 200)
        running[dep] = {(eco, pkg): ver}
    windows = {d: _all() for d in running}
    releases = {("heron", "libz"): ["1.0", "2.0", "2.1"],
                ("crane", "libz"): ["1.0", "2.0"],
                ("plain", "libz"): ["1.0.0", "1.2.0"]}
    frozen = lambda d, day: False
    # slots=1: exactly one slot; only one group can be chosen
    plan = ctx.ok_plan(0, 1)
    up, cost = check_s2_plan(plan, 0, 1, running, windows, frozen,
                             releases, set(), advisories)
    expect_equal(cost, 1, "slots=1 plan costs exactly one slot")
    expect_true(len(up) >= 1, "slots=1 plan has at least one upgrade")
    # slots=2: two slots
    plan = ctx.ok_plan(1, 2)
    up, cost = check_s2_plan(plan, 1, 2, running, windows, frozen,
                             releases, set(), advisories)
    expect_equal(cost, 2, "slots=2 plan costs two slots")
    expect_true(len(up) >= 2, "slots=2 plan covers at least two pairs/groups")
    # slots=3: within 3 slots; slots=5: rule 4 covers all four closable pairs
    for day, slots in ((2, 3), (3, 5)):
        plan = ctx.ok_plan(day, slots)
        up, cost = check_s2_plan(plan, day, slots, running, windows, frozen,
                                 releases, set(), advisories)
        expect_true(cost <= slots, f"day {day}: cost {cost} <= {slots}")
        if slots == 5:
            pairs = sorted((u["deployment_id"], u["ecosystem"], u["package"])
                           for u in up)
            expect_equal(pairs, [("d1", "heron", "libz"), ("d2", "heron", "libz"),
                                 ("d3", "crane", "libz"), ("d4", "plain", "libz")],
                         "slots=5 rule 4 covers every closable pair")


@check("s2_plans_shared_slot_plain_each_and_free_members", "§Plans shared slots")
def shared_slots_plain(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 3, _all()),
                      ("d3", "t1", 3, _all())))
    expect_status(s2_release(ctx, None, "libz", "1.0.0", day=0), 201)
    expect_status(s2_release(ctx, None, "libz", "1.2.0", day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    running, advisories = {}, {"A": {"ecosystem": "plain", "package": "libz",
                                     "ranges": [{"introduced": "1.0.0",
                                                 "fixed": "1.2.0"}]}}
    for d in ("d1", "d2", "d3"):
        expect_status(s2_scan(ctx, d, [(None, "libz", "1.0.0")], day=0), 200)
        running[d] = {("plain", "libz"): "1.0.0"}
    windows = {d: _all() for d in running}
    releases = {("plain", "libz"): ["1.0.0", "1.2.0"]}
    frozen = lambda d, day: False
    for day, slots, want_len in ((0, 1, 1), (1, 2, 2), (2, 3, 3), (3, 5, 3)):
        plan = ctx.ok_plan(day, slots)
        up, cost = check_s2_plan(plan, day, slots, running, windows, frozen,
                                 releases, set(), advisories)
        expect_equal(cost, want_len, f"plain slots={slots}: each upgrade one slot")
        expect_equal(len(up), want_len, f"plain slots={slots}: upgrade count")
    # non-plain group free members forced by rule 4 when slots remain
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 3, _all()),
                      ("d3", "t1", 3, _all())))
    expect_status(s2_release(ctx, "crane", "libz", "1.0", day=0), 201)
    expect_status(s2_release(ctx, "crane", "libz", "2.0", day=0), 201)
    expect_status(s2_advisory(ctx, "C", "crane", "libz",
                              [{"introduced": "1.0", "fixed": "2.0"}],
                              severity=50, day=0), 201)
    running = {}
    for d in ("d1", "d2", "d3"):
        expect_status(s2_scan(ctx, d, [("crane", "libz", "1.0")], day=0), 200)
        running[d] = {("crane", "libz"): "1.0"}
    releases = {("crane", "libz"): ["1.0", "2.0"]}
    advisories = {"C": {"ecosystem": "crane", "package": "libz",
                        "ranges": [{"introduced": "1.0", "fixed": "2.0"}]}}
    plan = ctx.ok_plan(0, 2)
    up, cost = check_s2_plan(plan, 0, 2, running, windows, frozen, releases,
                             set(), advisories)
    expect_equal(cost, 1)
    expect_equal(len(up), 3, "slots=2: rule 4 requires all free crane group members")


@check("s2_plans_shared_slots_yanked_and_frozen", "§Plans/§Yanks/§Freezes")
def shared_slots_yank_freeze(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 3, _all()),
                      ("d3", "t1", 3, _all())))
    expect_status(s2_release(ctx, "heron", "libz", "1.0", day=0), 201)
    expect_status(s2_release(ctx, "heron", "libz", "2.0", day=0), 201)
    expect_status(s2_release(ctx, "heron", "libz", "2.1", day=0), 201)
    expect_status(s2_advisory(ctx, "A", "heron", "libz",
                              [{"introduced": "1.0", "fixed": "2.0"}],
                              severity=50, day=0), 201)
    running = {}
    for d in ("d1", "d2", "d3"):
        expect_status(s2_scan(ctx, d, [("heron", "libz", "1.0")], day=0), 200)
        running[d] = {("heron", "libz"): "1.0"}
    windows = {d: _all() for d in running}
    advisories = {"A": {"ecosystem": "heron", "package": "libz",
                        "ranges": [{"introduced": "1.0", "fixed": "2.0"}]}}
    # freeze d2 on day 1; yank heron libz 2.0 before day 1 plan
    expect_status(s2_freeze(ctx, "d2", 1, 1, 0), 201)
    y = expect_ok(s2_yank(ctx, "heron", "libz", "2.0.0", day=0), 200)["yank"]
    expect_fields(y, {"ecosystem": "heron", "package": "libz", "version": "2.0"})
    releases = {("heron", "libz"): ["1.0", "2.0", "2.1"]}
    yanked = {("heron", "libz", V.key("heron", "2.0"))}
    frozen = lambda d, day: d == "d2" and day == 1
    plan = ctx.ok_plan(1, 2)
    up, cost = check_s2_plan(plan, 1, 2, running, windows, frozen, releases,
                             yanked, advisories)
    got = sorted((u["deployment_id"], u["version"]) for u in up)
    expect_equal(got, [("d1", "2.1"), ("d3", "2.1")],
                 "yanked 2.0 skipped; frozen d2 excluded; 2.1 closes for d1/d3")
    expect_equal(cost, 1, "heron libz 2.1 on d1/d3 shares one slot")


# ============================================================ yanks

@check("s2_yanks_api_validation_idempotency_and_effect", "§Yanked releases")
def yanks_api(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 3, _all()),
                      ("d3", "t1", 3, _all())))
    # plain default release, then yank by equivalent/no ecosystem
    expect_status(s2_release(ctx, None, "libz", "1.0.0", day=0), 201)
    expect_status(s2_release(ctx, None, "libz", "1.2.0", day=0), 201)
    expect_status(s2_release(ctx, None, "libz", "1.3.0", day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    # unknown release / wrong ecosystem -> 409 unknown_release
    expect_error(s2_yank(ctx, None, "libz", "9.9.9", day=0), 409, "unknown_release")
    expect_error(s2_yank(ctx, "wren", "libz", "1.0.0", day=0), 409, "unknown_release")
    expect_error(s2_yank(ctx, "crane", "libz", "1.2", day=0), 409, "unknown_release")
    # invalid bodies
    bad = [
        ("empty", {}),
        ("missing package", {"version": "1.0.0", "day": 0}),
        ("missing version", {"package": "libz", "day": 0}),
        ("missing day", {"package": "libz", "version": "1.0.0"}),
        ("extra field", {"package": "libz", "version": "1.0.0", "day": 0, "x": 1}),
        ("bad ecosystem", {"ecosystem": "rust", "package": "libz", "version": "1.0.0",
                           "day": 0}),
        ("invalid plain version", {"package": "libz", "version": "1.0", "day": 0}),
        ("day -1", {"package": "libz", "version": "1.0.0", "day": -1}),
        ("day string", {"package": "libz", "version": "1.0.0", "day": "0"}),
        ("day float", {"package": "libz", "version": "1.0.0", "day": 0.0}),
    ]
    cases = [(label, lambda b=b, label=label: expect_error(
        ctx.post("/yanks", b, token=ctx.feed), 422, "validation_failed", label))
        for label, b in bad]
    cases.append(("malformed json", lambda: expect_error(
        ctx.post("/yanks", raw="{", token=ctx.feed), 422, "validation_failed")))
    cases.append(("missing key", lambda: expect_error(
        ctx.api.post("/yanks", {"package": "libz", "version": "1.0.0", "day": 0},
                     token=ctx.feed, key=None), 422, "validation_failed")))
    cases.append(("scanner role 403", lambda: expect_error(
        s2_yank(ctx, None, "libz", "1.0.0", 0, token=ctx.scanner), 403, "forbidden")))
    cases.append(("ops role 403", lambda: expect_error(
        s2_yank(ctx, None, "libz", "1.0.0", 0, token=ctx.ops), 403, "forbidden")))
    cases.append(("team role 403", lambda: expect_error(
        s2_yank(ctx, None, "libz", "1.0.0", 0, token=ctx.teams["t1"]), 403, "forbidden")))
    run_cases(cases)
    # valid yank with key; response shape, day raise, idempotent replay
    k = "yank-key-1"
    body = {"package": "libz", "version": "1.2.0", "day": 5}
    first = ctx.api.post("/yanks", body, token=ctx.feed, key=k)
    expect_fields(expect_ok(first, 200, "yank 1.2.0"),
                  {"yank": {"ecosystem": "plain", "package": "libz",
                            "version": "1.2.0", "day": 5}}, "yank response")
    expect_equal(ctx.summary()["day"], 5, "yank raises highest accepted day")
    expect_error(ctx.release("libz", "1.4.0", day=4), 409, "stale_time")
    expect_error(s2_yank(ctx, None, "libz", "1.2.0", day=5), 409, "already_yanked")
    expect_error(s2_yank(ctx, None, "libz", "1.2.1", day=5), 409, "unknown_release")
    again = ctx.api.post("/yanks", body, token=ctx.feed, key=k)
    expect_equal((again.status, again.json()), (first.status, first.json()),
                 "yank replay exact")
    expect_error(ctx.api.post("/yanks", {"package": "libz", "version": "1.3.0",
                                         "day": 5}, token=ctx.feed, key=k),
                 409, "idempotency_key_reuse")
    # cached refusal
    k2 = "yank-key-dup"
    dbody = {"package": "libz", "version": "1.2.0", "day": 5}
    first_dup = ctx.api.post("/yanks", dbody, token=ctx.feed, key=k2)
    expect_error(first_dup, 409, "already_yanked")
    ctx.ok_release("libq", "1.0.0", day=6)
    again_dup = ctx.api.post("/yanks", dbody, token=ctx.feed, key=k2)
    expect_error(again_dup, 409, "already_yanked", "cached yank refusal")
    expect_equal(again_dup.json(), first_dup.json())
    # stale day before already_yanked / unknown_release
    k3 = "yank-key-stale"
    expect_error(ctx.api.post("/yanks", {"package": "libz", "version": "1.2.0",
                                         "day": 4}, token=ctx.feed, key=k3),
                 409, "stale_time")
    expect_error(ctx.api.post("/yanks", {"package": "libz", "version": "9.9.9",
                                         "day": 4}, token=ctx.feed, key=k3 + "b"),
                 409, "stale_time")
    # yank day itself excluded from plans: closing 1.2.0 yanked, 1.3.0 non-yanked chosen
    plan = expect_ok(ctx.plan(6, 1), 201)["plan"]
    expect_equal(plan["upgrades"], [{"deployment_id": "d1", "ecosystem": "plain",
                                     "package": "libz", "version": "1.3.0"}],
                 "plan skips yanked 1.2.0 and picks 1.3.0")
    # yanked 1.3.0 too -> no upgrade for d1 even with free slots; scan of yanked allowed
    expect_status(s2_yank(ctx, None, "libz", "1.3.0", day=6), 200)
    expect_status(s2_scan(ctx, "d3", [(None, "libz", "1.2.0")], day=6), 200,
                  "scan may report yanked release")
    expect_fields(ctx.deployment("d3"), {"packages": [{"ecosystem": "plain",
                                                       "package": "libz",
                                                       "version": "1.2.0"}]})
    expect_status(s2_scan(ctx, "d2", [(None, "libz", "1.0.0")], day=6), 200)
    plan7 = expect_ok(ctx.plan(7, 5), 201)["plan"]
    expect_equal(plan7["upgrades"], [], "only closing releases yanked -> no upgrade")
    # existing exposures unaffected by yanks
    exp = ctx.exposures()["exposures"]
    expect_equal(sorted(e["deployment_id"] for e in exp), ["d1", "d2"],
                 "yanking does not close exposures")


# ============================================================ freezes

@check("s2_freezes_api_auth_validation_idempotency", "§Freezes")
def freezes_api(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 3, _all())))
    t1, t2 = ctx.teams["t1"], ctx.teams["t2"]
    # team own and ops succeed; response shape
    resp = s2_freeze(ctx, "d1", 12, 15, 10, token=t1)
    expect_fields(expect_ok(resp, 201, "team own freeze"),
                  {"freeze": {"deployment_id": "d1", "from": 12, "until": 15,
                              "day": 10}}, "freeze response")
    expect_equal(ctx.summary()["day"], 10, "freeze raises highest accepted day")
    expect_status(s2_freeze(ctx, "d2", 10, 10, 10, token=ctx.ops), 201, "ops freeze")
    # foreign/unknown deployment is 404 (not 403); feed/scanner 403
    cases = [
        ("foreign team deployment 404", lambda: expect_error(
            s2_freeze(ctx, "d2", 11, 12, 10, token=t1), 404, "not_found")),
        ("unknown deployment team 404", lambda: expect_error(
            s2_freeze(ctx, "NOPE", 11, 12, 10, token=t1), 404, "not_found")),
        ("unknown deployment ops 404", lambda: expect_error(
            s2_freeze(ctx, "NOPE", 11, 12, 10, token=ctx.ops), 404, "not_found")),
        ("feed role 403", lambda: expect_error(
            s2_freeze(ctx, "d1", 11, 12, 10, token=ctx.feed), 403, "forbidden")),
        ("scanner role 403", lambda: expect_error(
            s2_freeze(ctx, "d1", 11, 12, 10, token=ctx.scanner), 403, "forbidden")),
        ("stale unknown deployment -> stale_time", lambda: expect_error(
            s2_freeze(ctx, "NOPE", 11, 12, 9, token=ctx.ops), 409, "stale_time")),
        ("stale foreign team -> stale_time", lambda: expect_error(
            s2_freeze(ctx, "d2", 11, 12, 9, token=t1), 409, "stale_time")),
        ("missing key on unknown deployment -> 422", lambda: expect_error(
            ctx.api.post("/freezes", {"deployment_id": "NOPE", "from": 11, "until": 12,
                                      "day": 10}, token=t1, key=None),
            422, "validation_failed")),
    ]
    bad = [
        ("empty", {}),
        ("missing deployment_id", {"from": 11, "until": 12, "day": 10}),
        ("missing from", {"deployment_id": "d1", "until": 12, "day": 10}),
        ("missing until", {"deployment_id": "d1", "from": 11, "day": 10}),
        ("missing day", {"deployment_id": "d1", "from": 11, "until": 12}),
        ("extra field", {"deployment_id": "d1", "from": 11, "until": 12, "day": 10,
                         "x": 1}),
        ("from < day", {"deployment_id": "d1", "from": 9, "until": 12, "day": 10}),
        ("until < from", {"deployment_id": "d1", "from": 12, "until": 11, "day": 10}),
        ("day -1", {"deployment_id": "d1", "from": 0, "until": 1, "day": -1}),
        ("from negative", {"deployment_id": "d1", "from": -1, "until": 1, "day": 10}),
        ("from string", {"deployment_id": "d1", "from": "11", "until": 12, "day": 10}),
        ("until float", {"deployment_id": "d1", "from": 11, "until": 12.0, "day": 10}),
        ("from bool", {"deployment_id": "d1", "from": True, "until": 12, "day": 10}),
        ("deployment_id invalid", {"deployment_id": "bad id", "from": 11,
                                   "until": 12, "day": 10}),
    ]
    for label, b in bad:
        cases.append((label, lambda b=b, label=label: expect_error(
            ctx.post("/freezes", b, token=ctx.ops), 422, "validation_failed", label)))
    cases.append(("malformed json", lambda: expect_error(
        ctx.post("/freezes", raw="{", token=ctx.ops), 422, "validation_failed")))
    cases.append(("missing key", lambda: expect_error(
        ctx.api.post("/freezes", {"deployment_id": "d1", "from": 11, "until": 12,
                                  "day": 10}, token=ctx.ops, key=None),
        422, "validation_failed")))
    run_cases(cases)
    # idempotent replay + reuse + cached refusal
    k = "freeze-key-1"
    fbody = {"deployment_id": "d1", "from": 11, "until": 12, "day": 10}
    first = ctx.api.post("/freezes", fbody, token=ctx.ops, key=k)
    expect_status(first, 201, "freeze with key")
    again = ctx.api.post("/freezes", fbody, token=ctx.ops, key=k)
    expect_equal((again.status, again.json()), (first.status, first.json()))
    expect_error(ctx.api.post("/freezes", {"deployment_id": "d1", "from": 11,
                                           "until": 13, "day": 10}, token=ctx.ops,
                              key=k), 409, "idempotency_key_reuse")
    kref = "freeze-key-refusal"
    rbody = {"deployment_id": "d2", "from": 11, "until": 12, "day": 10}
    firstref = ctx.api.post("/freezes", rbody, token=t1, key=kref)
    expect_error(firstref, 404, "not_found")
    againref = ctx.api.post("/freezes", rbody, token=t1, key=kref)
    expect_error(againref, 404, "not_found", "cached freeze 404")
    expect_equal(againref.json(), firstref.json())


@check("s2_freezes_plan_exclusion_boundaries_and_exposures", "§Freezes semantics")
def freezes_semantics(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 3, _all())))
    for v in ("1.0.0", "1.2.0"):
        expect_status(s2_release(ctx, None, "libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    for d in ("d1", "d2"):
        expect_status(s2_scan(ctx, d, [(None, "libz", "1.0.0")], day=0), 200)
    # freeze d1 days 5..7, and another disjoint freeze d1 days 10..10
    expect_status(s2_freeze(ctx, "d1", 5, 7, 0), 201)
    expect_status(s2_freeze(ctx, "d1", 10, 10, 0), 201)
    # future freeze d2 day 20..20 does not affect day 4
    expect_status(s2_freeze(ctx, "d2", 20, 20, 0), 201)
    expectations = {
        4: [("d1", "1.2.0"), ("d2", "1.2.0")],
        5: [("d2", "1.2.0")],
        6: [("d2", "1.2.0")],
        7: [("d2", "1.2.0")],
        8: [("d1", "1.2.0"), ("d2", "1.2.0")],
        10: [("d2", "1.2.0")],
        11: [("d1", "1.2.0"), ("d2", "1.2.0")],
        20: [("d1", "1.2.0")],
        21: [("d1", "1.2.0"), ("d2", "1.2.0")],
    }
    for day in sorted(expectations):
        plan = ctx.ok_plan(day, 5)
        got = sorted((u["deployment_id"], u["version"]) for u in plan["upgrades"])
        expect_equal(got, expectations[day], f"day {day} freeze window effect")
    # freeze does not change exposure or summary counts
    exp = ctx.exposures()["exposures"]
    expect_equal(sorted(e["deployment_id"] for e in exp), ["d1", "d2"])
    expect_fields(ctx.summary(), {"day": 21, "open_exposures": 2, "risk": 2 * 3 * 50})
    # deployment GET still lists packages/running unchanged
    expect_fields(ctx.deployment("d1"), {"packages": [{"ecosystem": "plain",
                                                       "package": "libz",
                                                       "version": "1.0.0"}]})


# ============================================================ stage-1 import

@check("s2_import_stage1_export_continuity", "§Upgrades/§13 stage-1 import")
def stage1_import(ctx: Ctx):
    doc = json.loads((FIXTURES / "stage1_export.json").read_text())
    exp = json.loads((FIXTURES / "stage1_expectations.json").read_text())
    # start from a different state then import the stage-1 export
    ctx.reset()
    expect_status(ctx.release("libz", "9.0.0", day=0), 201)
    # tampered / truncated stage-1 documents are 422 atomic
    tampered = copy.deepcopy(doc)
    tampered["sha256"] = "0" * 64
    truncated = {k: v for k, v in doc.items() if k != "payload"}
    for label, bad_doc in (("tampered", tampered), ("truncated", truncated)):
        bad = ctx.api.post("/_test/import", None, token=None, key=None,
                           raw=json.dumps(bad_doc), limit=10.0, timeout=20.0)
        expect_error(bad, 422, "validation_failed", f"stage-1 import {label}")
        expect_fields(ctx.summary(), {"day": 0, "open_exposures": 0},
                      f"atomic after {label} stage-1 import")
        expect_error(ctx.release("libz", "9.0.0", day=0), 409, "already_released",
                     f"existing state kept after {label}")
    imp = ctx.api.post("/_test/import", None, token=None, key=None,
                       raw=json.dumps(doc), limit=10.0, timeout=20.0)
    expect_status(imp, 204, "stage-1 export import")
    active = exp["active_tokens"]
    ctx.feed, ctx.scanner, ctx.ops = active["feed"], active["scanner"], active["ops"]
    ctx.teams = {"t1": active["t1"], "t2": active["t2"]}
    # summary and exposures as the stage-1 exporter had, now with ecosystem plain
    expect_fields(ctx.summary(), exp["summary"], "summary after stage-1 import")
    rows = ctx.exposures()["exposures"]
    want_rows = (exp["exposures"]["exposures"] if isinstance(exp["exposures"], dict)
                 else exp["exposures"])
    expect_equal(len(rows), len(want_rows))
    for got, want in zip(rows, want_rows):
        expect_fields(got, {**want, "ecosystem": "plain"},
                      "exposure after stage-1 import")
    # deployment records: packages now carry ecosystem plain, same running text
    for dep, want in exp["deployments"].items():
        got = ctx.deployment(dep)
        want_pkgs = [{**p, "ecosystem": "plain"} for p in want["packages"]]
        expect_fields(got, {**want, "packages": want_pkgs},
                      f"deployment {dep} after stage-1 import")
    expect_fields(ctx.advisory_get("A1"),
                  {**exp["advisory_A1"], "ecosystem": "plain"},
                  "advisory A1 after stage-1 import")
    # old stage-1 tokens are 401; rotated tokens work; token history preserved
    expect_error(ctx.get("/summary", token=exp["old_tokens"]["feed"]), 401,
                 "unauthenticated", "old feed token")
    expect_error(ctx.get("/deployments/d1", token=exp["old_tokens"]["t1"]), 401,
                 "unauthenticated", "old team token")
    expect_status(ctx.get("/summary", token=ctx.ops), 200)
    expect_status(ctx.get("/deployments/d1", token=ctx.teams["t1"]), 200)
    expect_error(ctx.rotate({"role": "scanner", "token": exp["old_tokens"]["feed"]}, 5),
                 409, "token_taken", "imported token history")
    # highest accepted day continues; plan exists; duplicate plain identity
    expect_error(ctx.release("libz", "2.5.0", day=4), 409, "stale_time")
    expect_error(ctx.plan(5, 1), 409, "already_planned")
    expect_error(s2_release(ctx, None, "libz", "1.0.0", day=5), 409, "already_released")
    expect_error(s2_release(ctx, "plain", "libz", "1.0.0", day=5), 409,
                 "already_released", "stage-1 packages are plain")
    # replay cached stage-1 responses exactly as they were (no ecosystem injected)
    for r in exp["replays"]:
        resp = ctx.api.post(r["path"], r["body"], token=r["caller_token"], key=r["key"])
        expect_equal((resp.status, resp.json()), (r["status"], r["json"]),
                     f"stage-1 cached replay {r['path']} {r['key']}")
    expect_error(ctx.api.post("/releases", exp["replays"][0]["body"],
                              token=ctx.feed, key=exp["replays"][0]["key"]) if False
                 else ctx.api.post("/releases",
                                   {"package": "libz", "version": "2.0.0", "day": 5},
                                   token=ctx.feed, key=exp["replays"][0]["key"]),
                 409, "idempotency_key_reuse")
    # quarter continues: new plain scan with default ecosystem, exposure updates, new plan
    expect_status(ctx.scan("d2", {"libz": "1.2.0"}, day=6), 200,
                  "default ecosystem scan matches imported plain release")
    rows = ctx.exposures()["exposures"]
    expect_equal([(r["deployment_id"], r["advisory_id"]) for r in rows],
                 [("d1", "A1")], "scan closed d2 exposure; d1 still open")
    plan6 = expect_ok(ctx.plan(6, 1), 201)["plan"]
    # d1 windows include [0,5]; day 6 mod 7 = 6 not in [0,5]; d2 windows [0,3] too -> none
    expect_equal(plan6["upgrades"], [], "window check on imported deployments")
    plan7 = expect_ok(ctx.plan(7, 1), 201)["plan"]  # day7 mod7=0 in d1 windows [0,5]
    expect_fields(plan7["upgrades"], [
        {"deployment_id": "d1", "ecosystem": "plain", "package": "libz",
         "version": "1.2.0"}], "stage-2 plan continues from imported plain state")
    # stage-1 export with ecosystem=plain still fields; export stage-2 roundtrip done below


@check("s2_export_import_roundtrip_and_invalid_atomic", "§Upgrades/§13 stage-2 state")
def s2_roundtrip(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all())))
    for eco, pkg, ver in [("heron", "libz", "1.0"), ("heron", "libz", "2.0"),
                          ("crane", "libz", "1.2"), ("crane", "libz", "1.3"),
                          ("plain", "libq", "1.0.0"), ("plain", "libq", "2.0.0")]:
        expect_status(s2_release(ctx, eco, pkg, ver, day=0), 201)
    expect_status(s2_advisory(ctx, "A1", "heron", "libz",
                              [{"introduced": "1.0", "fixed": "2.0"}],
                              severity=60, day=0), 201)
    expect_status(s2_advisory(ctx, "A2", "crane", "libz",
                              [{"introduced": "1.2", "fixed": "1.3"}],
                              severity=70, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [("heron", "libz", "1.0"),
                                      ("crane", "libz", "1.2")], day=1), 200)
    expect_status(s2_scan(ctx, "d2", [("heron", "libz", "1.0")], day=2), 200)
    expect_status(s2_freeze(ctx, "d2", 7, 8, 2), 201)
    expect_status(ctx.flag("A1", 3), 200)
    expect_status(s2_yank(ctx, "crane", "libz", "1.3", day=4), 200)
    k = "s2-roundtrip-key"
    rbody = {"ecosystem": "heron", "package": "libq", "version": "1.0", "day": 4}
    first = ctx.api.post("/releases", rbody, token=ctx.feed, key=k)
    expect_status(first, 201)
    plan = ctx.ok_plan(5, 2)
    saved_summary = ctx.summary()
    saved_exposures = ctx.exposures(limit=500)
    saved_deps = {d: ctx.deployment(d) for d in ("d1", "d2")}
    saved_adv = ctx.advisory_get("A1")
    doc = ctx.get("/_test/export", token=None).json()
    # target: fresh different state, then import
    alt = make_reset([{"team_id": "z1", "token": "z-tok"}],
                     [{"deployment_id": "zd", "team_id": "z1", "criticality": 2,
                       "windows": [0]}], feed="z-f", scanner="z-s", ops="z-o")
    ctx.reset(alt)
    ctx.ok_release("ghost", "9.9.9", day=0)
    ctx.ok_release("ghost", "8.8.8", day=40)
    imp = ctx.api.post("/_test/import", doc, token=None, key=None, limit=10.0,
                       timeout=20.0)
    expect_status(imp, 204, "stage-2 import")
    ctx.feed, ctx.scanner, ctx.ops = FEED, SCANNER, OPS
    ctx.teams = dict(TEAM_TOKENS)
    expect_fields(ctx.summary(), saved_summary, "summary restored")
    expect_equal(ctx.exposures(limit=500), saved_exposures, "exposures restored")
    for d, want in saved_deps.items():
        expect_fields(ctx.deployment(d), want, f"deployment {d} restored")
    expect_fields(ctx.advisory_get("A1"), saved_adv, "advisory restored")
    # yanked release stays yanked; freeze stays effective; plans/day restored
    expect_error(ctx.plan(5, 2), 409, "already_planned")
    expect_error(s2_release(ctx, "crane", "libz", "1.3", day=5), 409,
                 "already_released")
    plan6 = expect_ok(ctx.plan(6, 2), 201)["plan"]
    for u in plan6["upgrades"]:
        expect_true(not (u["ecosystem"] == "crane" and u["package"] == "libz"
                         and u["version"] == "1.3"),
                    "yank state survived import")
    expect_error(s2_yank(ctx, "crane", "libz", "1.3", day=6), 409, "already_yanked")
    expect_error(s2_scan(ctx, "d1", [("plain", "ghost", "9.9.9")], day=6), 409,
                 "unknown_release", "temporary target state gone")
    plan7 = expect_ok(ctx.plan(7, 2), 201)["plan"]
    got7 = sorted((u["deployment_id"], u["ecosystem"], u["package"], u["version"])
                  for u in plan7["upgrades"])
    expect_equal(got7, [("d1", "heron", "libz", "2.0")],
                 "imported freeze excludes d2 on day 7; crane 1.3 still yanked")
    expect_error(ctx.release("libz", "9.0.0", day=4), 409, "stale_time")
    # idempotency replay exact
    again = ctx.api.post("/releases", rbody, token=ctx.feed, key=k)
    expect_equal((again.status, again.json()), (first.status, first.json()))
    expect_error(ctx.api.post("/releases",
                              {"ecosystem": "heron", "package": "libq",
                               "version": "2.0", "day": 6}, token=ctx.feed, key=k),
                 409, "idempotency_key_reuse")
    # invalid imports leave state unchanged
    s_before = ctx.summary()
    drop_key = "data" if "data" in doc else sorted(doc.keys())[0]
    missing = {k2: v for k2, v in doc.items() if k2 != drop_key}
    expect_true(len(missing) < len(doc), "verifier expects truncated export to drop a key")
    for label, payload in [("tampered", {**doc, "sha256": "0" * 64}),
                           ("foreign", {"foo": "bar"}),
                           ("truncated", missing)]:
        r = ctx.api.post("/_test/import", payload, token=None, key=None, limit=10.0,
                         timeout=20.0)
        expect_error(r, 422, "validation_failed", f"invalid import {label}")
        expect_fields(ctx.summary(), s_before, f"atomic after invalid {label}")


@check("s2_restart_preserves_stage2_state", "§2 durability stage-2 state")
def s2_restart(ctx: Ctx):
    if not ctx.restart_cmd:
        raise CheckFailure("restart check requires --container or --restart-cmd")
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all())))
    for eco, pkg, ver in [("wren", "libz", "1.4.0-rc.1"), ("wren", "libz", "1.4.0"),
                          ("wren", "libz", "1.5.0"), ("crane", "libz", "1.2"),
                          ("crane", "libz", "1.3")]:
        expect_status(s2_release(ctx, eco, pkg, ver, day=0), 201)
    expect_status(s2_advisory(ctx, "W", "wren", "libz",
                              [{"introduced": "1.4.0-rc.1", "fixed": "1.4.0"}],
                              severity=60, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [("wren", "libz", "1.4.0-rc.1+x")], day=1), 200)
    expect_status(s2_freeze(ctx, "d1", 2, 2, 1), 201)
    expect_status(s2_yank(ctx, "wren", "libz", "1.4.0+b", day=2), 200)
    key = "s2-restart-key"
    # crane 1.3-0 equals 1.3 (already released) -> refusal cached under key
    first = ctx.api.post("/releases", {"ecosystem": "crane", "package": "libz",
                                       "version": "1.3-0", "day": 2},
                         token=ctx.feed, key=key)
    expect_error(first, 409, "already_released")
    saved_summary = ctx.summary()
    saved_exp = ctx.exposures()
    saved_d1 = ctx.deployment("d1")
    ctx.restart()
    expect_fields(ctx.summary(), saved_summary, "summary after restart")
    expect_equal(ctx.exposures(), saved_exp, "exposures after restart")
    expect_fields(ctx.deployment("d1"), saved_d1, "deployment after restart")
    expect_error(ctx.api.post("/releases", {"ecosystem": "crane", "package": "libz",
                                            "version": "1.3-0", "day": 2},
                              token=ctx.feed, key=key), 409, "already_released",
                 "cached stage-2 refusal replay after restart")
    expect_error(s2_yank(ctx, "wren", "libz", "1.4.0", day=2), 409, "already_yanked")
    plan = ctx.ok_plan(3, 1)
    expect_fields(plan["upgrades"][0], {"deployment_id": "d1", "ecosystem": "wren",
                                        "package": "libz", "version": "1.5.0"},
                  "yank/freeze/ecosystem state survived restart: day3 not frozen, "
                  "1.4.0 yanked -> 1.5.0")


@check("s2_dashboard_http_surface", "§Dashboard HTTP")
def dashboard_http(ctx: Ctx):
    _reset(ctx)
    resp = ctx.get("/dashboard", token=None)
    expect_status(resp, 200, "GET /dashboard no token")
    expect_true("text/html" in resp.headers.get("content-type", "").lower()
                or "<html" in resp.text.lower(), "dashboard is served as HTML")
    # no external script/link/img/style URLs in the document source
    import re
    for m in re.finditer(r'(?:src|href)\s*=\s*["\']([^"\']+)["\']', resp.text, re.I):
        url = m.group(1).strip()
        if url.startswith(("http://", "https://", "//")):
            expect_true(False, f"dashboard references external URL {url!r}")
    for m in re.finditer(r'url\(\s*["\']?(https?:)?//', resp.text, re.I):
        expect_true(False, "dashboard CSS references external URL")
    # ignores bogus auth header
    resp2 = ctx.api.get("/dashboard", token=None,
                        headers={"Authorization": "Bearer bogus"})
    expect_status(resp2, 200, "dashboard ignores auth header")
    # trailing slash is an unknown path -> 404 not_found (ruling 8 strict routing)
    expect_error(ctx.get("/dashboard/", token=None), 404, "not_found")
    # data-testid contract present in static HTML or rendered JS source
    for tid in ("dashboard-token", "dashboard-open", "dashboard-refresh",
                "exposures-ecosystem", "exposures"):
        expect_true(tid in resp.text, f"dashboard source mentions testid {tid}")
    # reset/import/export still no auth; dashboard does not raise highest day
    expect_equal(ctx.summary()["day"], 0)


@check("s2_yanks_freezes_order_and_replay_before_stale", "§Yanks/§Freezes check order")
def yanks_freezes_order(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 3, _all())))
    expect_status(s2_release(ctx, None, "libz", "1.0.0", day=0), 201)
    kf = "ord-freeze-key"
    fbody = {"deployment_id": "d1", "from": 0, "until": 2, "day": 0}
    f_first = ctx.api.post("/freezes", fbody, token=ctx.teams["t1"], key=kf)
    expect_fields(expect_ok(f_first, 201, "freeze day 0"),
                  {"freeze": {"deployment_id": "d1", "from": 0, "until": 2,
                              "day": 0}})
    ky = "ord-yank-key"
    ybody = {"package": "libz", "version": "1.0.0", "day": 0}
    y_first = ctx.api.post("/yanks", ybody, token=ctx.feed, key=ky)
    expect_fields(expect_ok(y_first, 200, "yank day 0"),
                  {"yank": {"ecosystem": "plain", "package": "libz",
                            "version": "1.0.0", "day": 0}})
    # advance to day 5
    ctx.ok_release("libq", "1.0.0", day=5)
    # repeat before stale_time returns the first response and changes nothing
    a = ctx.api.post("/freezes", fbody, token=ctx.teams["t1"], key=kf)
    expect_equal((a.status, a.json()), (f_first.status, f_first.json()),
                 "freeze replay after day advance")
    a = ctx.api.post("/yanks", ybody, token=ctx.feed, key=ky)
    expect_equal((a.status, a.json()), (y_first.status, y_first.json()),
                 "yank replay after day advance")
    expect_error(ctx.api.post("/freezes", {"deployment_id": "d1", "from": 0,
                                           "until": 3, "day": 0},
                              token=ctx.teams["t1"], key=kf),
                 409, "idempotency_key_reuse")
    expect_error(ctx.api.post("/yanks", {"package": "libz", "version": "1.0.0",
                                         "day": 5}, token=ctx.feed, key=ky),
                 409, "idempotency_key_reuse")
    # stale_time before state for new keys
    expect_error(s2_yank(ctx, None, "libz", "1.0.0", day=0), 409, "stale_time",
                 "stale before already_yanked")
    expect_error(s2_yank(ctx, None, "libz", "9.9.9", day=0), 409, "stale_time",
                 "stale before unknown_release")
    expect_error(s2_freeze(ctx, "d1", 0, 1, 0, token=ctx.ops), 409, "stale_time")
    expect_error(s2_freeze(ctx, "NOPE", 0, 1, 0, token=ctx.ops), 409, "stale_time")
    # non-stale state errors
    expect_error(s2_yank(ctx, None, "libz", "1.0.0", day=5), 409, "already_yanked")
    expect_error(s2_yank(ctx, None, "libz", "9.9.9", day=5), 409, "unknown_release")
    expect_status(s2_freeze(ctx, "d1", 5, 5, 5), 201, "second freeze (disjoint) allowed")
    expect_status(s2_freeze(ctx, "d1", 5, 6, 5), 201,
                  "overlapping freeze allowed")
    # check order: token -> role -> body -> key -> stale -> state
    cases = [
        ("yank unknown token bad body no key", lambda: expect_error(
            ctx.api.post("/yanks", {}, token="bogus", key=None), 401,
            "unauthenticated")),
        ("yank ops role bad body no key", lambda: expect_error(
            ctx.api.post("/yanks", {}, token=ctx.ops, key=None), 403, "forbidden")),
        ("yank scanner role bad body no key", lambda: expect_error(
            ctx.api.post("/yanks", {}, token=ctx.scanner, key=None), 403, "forbidden")),
        ("yank bad body before key/stale", lambda: expect_error(
            ctx.api.post("/yanks", {"package": "libz", "version": "bad", "day": 0},
                         token=ctx.feed, key=None), 422, "validation_failed")),
        ("yank valid body missing key before stale", lambda: expect_error(
            ctx.api.post("/yanks", {"package": "libz", "version": "1.0.0", "day": 0},
                         token=ctx.feed, key=None), 422, "validation_failed")),
        ("yank 201-char key", lambda: expect_error(
            ctx.api.post("/yanks", {"package": "libz", "version": "1.0.0", "day": 5},
                         token=ctx.feed, key="k" * 201), 422, "validation_failed")),
        ("freeze unknown token", lambda: expect_error(
            ctx.api.post("/freezes", {}, token="bogus", key=None), 401,
            "unauthenticated")),
        ("freeze feed role before body", lambda: expect_error(
            ctx.api.post("/freezes", {}, token=ctx.feed, key=None), 403,
            "forbidden")),
        ("freeze scanner role before body", lambda: expect_error(
            ctx.api.post("/freezes", {}, token=ctx.scanner, key=None), 403,
            "forbidden")),
        ("freeze team foreign invalid body 422", lambda: expect_error(
            ctx.api.post("/freezes", {"deployment_id": "d2", "from": 5},
                         token=ctx.teams["t1"], key=None), 422, "validation_failed")),
        ("freeze team foreign valid body missing key 422", lambda: expect_error(
            ctx.api.post("/freezes", {"deployment_id": "d2", "from": 5,
                                      "until": 5, "day": 5},
                         token=ctx.teams["t1"], key=None), 422, "validation_failed")),
        ("freeze team foreign valid body stale 409", lambda: expect_error(
            ctx.api.post("/freezes", {"deployment_id": "d2", "from": 0,
                                      "until": 1, "day": 0},
                         token=ctx.teams["t1"], key="fr-stale-foreign"), 409,
            "stale_time")),
        ("freeze team foreign non-stale 404", lambda: expect_error(
            ctx.api.post("/freezes", {"deployment_id": "d2", "from": 5,
                                      "until": 5, "day": 5},
                         token=ctx.teams["t1"], key="fr-foreign"), 404,
            "not_found")),
        ("GET /freezes is unknown route 404", lambda: expect_error(
            ctx.get("/freezes", token=ctx.ops), 404, "not_found")),
    ]
    run_cases(cases)


@check("s2_plans_policy_closing_and_order", "§Plans/ruling 3-4 planner policy",
       kind="policy")
def plans_policy_s2(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all()),
                      ("d3", "t1", 1, _all())))
    for eco, pkg, ver in [("plain", "libz", "1.0.0"), ("plain", "libz", "1.2.0"),
                          ("heron", "libz", "1.0"), ("heron", "libz", "2.0")]:
        expect_status(s2_release(ctx, eco, pkg, ver, day=0), 201)
    expect_status(s2_advisory(ctx, "P", "plain", "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_advisory(ctx, "H", "heron", "libz",
                              [{"introduced": "1.0", "fixed": "2.0"}],
                              severity=50, day=0), 201)
    # d1 plain libz crit3 -> closes weight 150
    # d2,d3 heron libz crit5+crit1 -> group closes weight 250+50 = 300
    expect_status(s2_scan(ctx, "d1", [("plain", "libz", "1.0.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d2", [("heron", "libz", "1.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d3", [("heron", "libz", "1.0")], day=0), 200)
    running = {"d1": {("plain", "libz"): "1.0.0"},
               "d2": {("heron", "libz"): "1.0"},
               "d3": {("heron", "libz"): "1.0"}}
    windows = {d: _all() for d in running}
    releases = {("plain", "libz"): ["1.0.0", "1.2.0"],
                ("heron", "libz"): ["1.0", "2.0"]}
    advisories = {
        "P": {"ecosystem": "plain", "package": "libz",
              "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}]},
        "H": {"ecosystem": "heron", "package": "libz",
              "ranges": [{"introduced": "1.0", "fixed": "2.0"}]},
    }
    plan = ctx.ok_plan(0, 2)
    upgrades, cost = check_s2_plan(plan, 0, 2, running, windows,
                                   lambda d, day: False, releases, set(),
                                   advisories, require_closing=True)
    expect_equal(cost, 2)
    got = [(u["deployment_id"], u["ecosystem"], u["package"], u["version"])
           for u in upgrades]
    expect_equal(got, [("d2", "heron", "libz", "2.0"),
                       ("d3", "heron", "libz", "2.0"),
                       ("d1", "plain", "libz", "1.2.0")],
                 "plan order: slot-group weight closed desc, then dep/ecosystem/package")
