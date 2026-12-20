"""Stage-1 verifier checks: deployments, scans, changes, exposures, summary, plans."""
from __future__ import annotations

import copy

from common import (FEED, OPS, SCANNER, TEAM_TOKENS, CheckFailure, Ctx,
                    default_deployments, default_reset, expect_equal, expect_error,
                    expect_fields, expect_ok, expect_status, expect_true, make_reset,
                    named, run_cases)
from registry import check


def _deps(*specs) -> list[dict]:
    """Build deployment dicts from (deployment_id, team_id, criticality, windows)."""
    out = []
    for dep_id, team, crit, windows in specs:
        out.append({"deployment_id": dep_id, "team_id": team, "criticality": crit,
                    "windows": list(windows)})
    return out


def _reset_with(ctx: Ctx, deployments: list[dict], teams: list[dict] | None = None) -> None:
    teams = teams or [{"team_id": "t1", "token": TEAM_TOKENS["t1"]},
                      {"team_id": "t2", "token": TEAM_TOKENS["t2"]}]
    ctx.reset(make_reset(teams, deployments))


def _all_windows():
    return [0, 1, 2, 3, 4, 5, 6]


# ------------------------------------------------------------------ deployments

@check("deployments_get_shape_and_visibility", "§8 GET deployment")
def deployment_get(ctx: Ctx):
    ctx.reset()
    d1 = ctx.deployment("d1")
    expect_fields(d1, {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                       "windows": [0], "packages": [], "last_scan_day": None})
    # Team sees its own deployment; shape identical.
    d3 = ctx.deployment("d3", token=ctx.teams["t1"])
    expect_fields(d3, {"deployment_id": "d3", "team_id": "t1", "criticality": 1,
                       "windows": _all_windows(), "packages": [], "last_scan_day": None})
    # Team sees another team's deployment as 404, not 403.
    expect_error(ctx.get("/deployments/d2", token=ctx.teams["t1"]), 404, "not_found")
    expect_error(ctx.get("/deployments/d1", token=ctx.teams["t2"]), 404, "not_found")
    expect_error(ctx.get("/deployments/NOPE", token=ctx.ops), 404, "not_found")
    # Windows are reported as configured; non-sorted input stays as given.
    _reset_with(ctx, _deps(("x1", "t1", 5, [4, 1, 6])))
    x1 = ctx.deployment("x1")
    expect_fields(x1, {"deployment_id": "x1", "team_id": "t1", "criticality": 5,
                       "windows": [4, 1, 6]}, "windows preserved")


# ------------------------------------------------------------------ scans

@check("scans_replace_sort_empty_and_last_scan_day", "§8 scans")
def scans_basic(ctx: Ctx):
    ctx.reset()
    for pkg in ("libz", "liba", "libm", "pkg10", "pkg2"):
        ctx.ok_release(pkg, "1.0.0", day=0)
    ctx.ok_release("libm", "2.0.0", day=0)
    # Unsorted input -> sorted package order in scan response and GET.
    resp = ctx.scan("d1", [("libz", "1.0.0"), ("liba", "1.0.0"), ("libm", "1.0.0")], day=4)
    dep = expect_ok(resp, 200, "scan d1 day 4")["deployment"]
    want_pkgs = [{"package": "liba", "version": "1.0.0"},
                 {"package": "libm", "version": "1.0.0"},
                 {"package": "libz", "version": "1.0.0"}]
    expect_fields(dep, {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                        "windows": [0], "packages": want_pkgs, "last_scan_day": 4})
    expect_fields(ctx.deployment("d1"), {"packages": want_pkgs, "last_scan_day": 4})
    # String order: "pkg10" before "pkg2".
    dep2 = ctx.ok_scan("d1", {"pkg2": "1.0.0", "pkg10": "1.0.0"}, day=4)
    expect_equal([p["package"] for p in dep2["packages"]], ["pkg10", "pkg2"],
                 "string package order")
    # A scan replaces everything running.
    dep3 = ctx.ok_scan("d1", {"libm": "2.0.0"}, day=5)
    expect_fields(dep3, {"packages": [{"package": "libm", "version": "2.0.0"}],
                         "last_scan_day": 5})
    # Empty scan means it runs nothing, and updates last_scan_day.
    dep4 = ctx.ok_scan("d1", {}, day=6)
    expect_fields(dep4, {"packages": [], "last_scan_day": 6})
    expect_fields(ctx.deployment("d1"), {"packages": [], "last_scan_day": 6})
    # A second deployment's last_scan_day is independent.
    expect_fields(ctx.deployment("d2"), {"packages": [], "last_scan_day": None})


@check("scans_validation_errors_and_state_unchanged", "§8/§4 scan validation")
def scans_invalid(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libq", "1.0.0", day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=1)
    before = ctx.deployment("d1")

    body_bad = [
        ("empty", {}),
        ("missing day", {"packages": []}),
        ("missing packages", {"day": 1}),
        ("extra field", {"day": 1, "packages": [], "x": 1}),
        ("packages not list", {"day": 1, "packages": {}}),
        ("package entry not object", {"day": 1, "packages": ["libz"]}),
        ("package entry missing version", {"day": 1, "packages": [{"package": "libz"}]}),
        ("package entry missing package", {"day": 1, "packages": [{"version": "1.0.0"}]}),
        ("package entry extra field", {"day": 1, "packages": [
            {"package": "libz", "version": "1.0.0", "x": 1}]}),
        ("duplicate package same version", {"day": 1, "packages": [
            {"package": "libz", "version": "1.0.0"}, {"package": "libz", "version": "1.0.0"}]}),
        ("duplicate package other version", {"day": 1, "packages": [
            {"package": "libz", "version": "1.0.0"}, {"package": "libz", "version": "1.1.0"}]}),
        ("duplicate package even unknown release", {"day": 1, "packages": [
            {"package": "libz", "version": "9.9.9"}, {"package": "libz", "version": "9.9.9"}]}),
        ("invalid package name", {"day": 1, "packages": [
            {"package": "Libz", "version": "1.0.0"}]}),
        ("invalid version text", {"day": 1, "packages": [
            {"package": "libz", "version": "1.0"}]}),
        ("day -1", {"day": -1, "packages": []}),
        ("day string", {"day": "1", "packages": []}),
        ("day float", {"day": 1.0, "packages": []}),
        ("day bool", {"day": True, "packages": []}),
    ]
    cases = []
    for label, body in body_bad:
        cases.append((label, lambda body=body, label=label: expect_error(
            ctx.post("/deployments/d1/scans", body, token=ctx.scanner),
            422, "validation_failed", label)))

    def check_unknown_release(label, body):
        expect_error(ctx.post("/deployments/d2/scans", body, token=ctx.scanner),
                     409, "unknown_release", label)
        expect_fields(ctx.deployment("d2"), {"packages": [], "last_scan_day": None},
                      f"state unchanged after {label}")

    cases += [
        ("unreleased version of released package", lambda: check_unknown_release(
            "unreleased version", {"day": 1, "packages": [
                {"package": "libz", "version": "1.2.0"}]})),
        ("unreleased package", lambda: check_unknown_release(
            "unreleased package", {"day": 1, "packages": [
                {"package": "ghost", "version": "1.0.0"}]})),
        ("version released under another package", lambda: check_unknown_release(
            "wrong package", {"day": 2, "packages": [
                {"package": "libz", "version": "1.0.0"},
                {"package": "ghost", "version": "1.0.0"}]})),
    ]
    # unknown deployment id checked before body
    cases.append(("unknown deployment before body", lambda: expect_error(
        ctx.post("/deployments/NOPE/scans", {}, token=ctx.scanner),
        404, "not_found", "unknown deployment malformed body")))
    cases.append(("malformed json", lambda: expect_error(
        ctx.post("/deployments/d1/scans", raw="{", token=ctx.scanner),
        422, "validation_failed", "malformed json")))
    run_cases(cases)
    # Everything above must leave d1 and the highest accepted day untouched (day stayed 1).
    expect_fields(ctx.deployment("d1"), {"packages": before["packages"],
                                         "last_scan_day": 1}, "d1 unchanged after failures")
    expect_equal(ctx.summary()["day"], 1, "failed scans must not raise day")
    # stage-4 late scans: a scan up to 14 days below highest accepted day is accepted;
    # beyond 14 days is 409 stale_time (max day raised to 20 via d2 scan)
    expect_status(ctx.scan("d2", {}, day=20), 200, "scan day 20 raises highest day")
    expect_error(ctx.scan("d1", {}, day=5), 409, "stale_time",
                 "scan 15 days below highest")
    expect_fields(ctx.deployment("d1"), {"packages": before["packages"],
                                         "last_scan_day": 1}, "d1 unchanged after stale scan")
    # equal day accepted
    expect_status(ctx.scan("d1", {"libz": "1.0.0"}, day=20), 200,
                  "same-day/highest-day scan accepted")


# ------------------------------------------------------------------ changes

@check("changes_basic_and_validation", "§8 changes")
def changes_basic(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=1)
    # criticality + windows in one change
    dep = ctx.ok_change("d1", 1, criticality=5, windows=[1, 4])
    expect_fields(dep, {"deployment_id": "d1", "team_id": "t1", "criticality": 5,
                        "windows": [1, 4],
                        "packages": [{"package": "libz", "version": "1.0.0"}],
                        "last_scan_day": 1}, "change both")
    expect_fields(ctx.deployment("d1"), {"criticality": 5, "windows": [1, 4],
                                         "last_scan_day": 1})
    # criticality only keeps windows
    dep = ctx.ok_change("d1", 2, criticality=2)
    expect_fields(dep, {"criticality": 2, "windows": [1, 4]}, "change criticality only")
    # windows only keeps criticality
    dep = ctx.ok_change("d1", 3, windows=[6])
    expect_fields(dep, {"criticality": 2, "windows": [6]}, "change windows only")
    before = ctx.deployment("d1")
    bad = [
        ("empty", {}),
        ("only day", {"day": 3}),
        ("missing day", {"criticality": 4}),
        ("extra field", {"day": 3, "criticality": 4, "x": 1}),
        ("criticality 0", {"day": 3, "criticality": 0}),
        ("criticality 6", {"day": 3, "criticality": 6}),
        ("criticality bool", {"day": 3, "criticality": True}),
        ("criticality float", {"day": 3, "criticality": 4.0}),
        ("criticality string", {"day": 3, "criticality": "4"}),
        ("criticality null", {"day": 3, "criticality": None}),
        ("windows empty", {"day": 3, "windows": []}),
        ("windows 7", {"day": 3, "windows": [7]}),
        ("windows -1", {"day": 3, "windows": [-1]}),
        ("windows dup", {"day": 3, "windows": [1, 1]}),
        ("windows non-int", {"day": 3, "windows": ["1"]}),
        ("windows bool", {"day": 3, "windows": [True]}),
        ("windows not list", {"day": 3, "windows": 1}),
        ("day -1", {"day": -1, "criticality": 4}),
        ("day string", {"day": "3", "criticality": 4}),
        ("day float", {"day": 3.0, "criticality": 4}),
        ("day bool", {"day": True, "criticality": 4}),
    ]
    cases = [(label, lambda b=b, label=label: expect_error(
        ctx.post("/deployments/d1/changes", b, token=ctx.ops),
        422, "validation_failed", label)) for label, b in bad]
    cases.append(("unknown deployment before body", lambda: expect_error(
        ctx.post("/deployments/NOPE/changes", {}, token=ctx.ops),
        404, "not_found", "unknown deployment malformed body")))
    cases.append(("malformed json", lambda: expect_error(
        ctx.post("/deployments/d1/changes", raw="{", token=ctx.ops),
        422, "validation_failed", "malformed json")))
    run_cases(cases)
    expect_fields(ctx.deployment("d1"), before, "deployment unchanged after bad changes")
    expect_equal(ctx.summary()["day"], 3, "failed changes must not raise day")
    expect_error(ctx.change("d1", 2, criticality=4), 409, "stale_time")
    expect_fields(ctx.deployment("d1"), before, "deployment unchanged after stale change")


@check("changes_weight_fixby_and_plans", "§8/§11/§10 change effects")
def changes_effects(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libz", "1.2.0", day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, likelihood=100, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    e = ctx.exposures()["exposures"][0]
    expect_fields(e, {"deployment_id": "d1", "advisory_id": "A1", "opened_day": 0,
                      "fix_by": 90, "overdue": False, "exploited": False})
    expect_fields(ctx.summary(), {"day": 0, "open_exposures": 1, "overdue": 0,
                                  "exploited_open": 0, "risk": 3 * 50})
    ctx.ok_change("d1", 1, criticality=5)
    e = ctx.exposures()["exposures"][0]
    expect_fields(e, {"opened_day": 0, "fix_by": 90}, "fix_by unchanged by change")
    expect_fields(ctx.summary(), {"day": 1, "risk": 5 * 50}, "weight uses new criticality")
    ctx.ok_change("d1", 2, criticality=1)
    expect_fields(ctx.summary(), {"day": 2, "risk": 1 * 50}, "weight uses changed criticality")
    # windows reset & plan selection. Day 3 is mod 7 = 3.
    _reset_with(ctx, _deps(
        ("d1", "t1", 3, [0]),
        ("d2", "t2", 5, [0, 3]),
        ("d3", "t1", 1, _all_windows()),
    ))
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libz", "1.2.0", day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    for d in ("d1", "d2", "d3"):
        ctx.ok_scan(d, {"libz": "1.0.0"}, day=0)
    # At day 1 change d1 to windows [1], d2 to windows [4].
    ctx.ok_change("d1", 1, windows=[1])
    ctx.ok_change("d2", 1, windows=[4])
    plan1 = ctx.ok_plan(1, 10)
    got1 = sorted((u["deployment_id"], u["package"], u["version"]) for u in plan1["upgrades"])
    expect_equal(got1, [("d1", "libz", "1.2.0"), ("d3", "libz", "1.2.0")],
                 "day-1 plan after window changes")
    plan4 = ctx.ok_plan(4, 10)
    got4 = sorted((u["deployment_id"], u["package"], u["version"]) for u in plan4["upgrades"])
    expect_equal(got4, [("d2", "libz", "1.2.0"), ("d3", "libz", "1.2.0")],
                 "day-4 plan after window changes")


@check("changes_at_day_zero_affect_same_day_plan", "§8 change from its day on")
def changes_same_day_plan(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libz", "1.2.0", day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    for d in ("d1", "d2", "d3"):
        ctx.ok_scan(d, {"libz": "1.0.0"}, day=0)
    # Day 0 change accepted (equal to highest accepted day 0).
    ctx.ok_change("d1", 0, windows=[2])
    plan0 = ctx.ok_plan(0, 10)
    got0 = sorted(u["deployment_id"] for u in plan0["upgrades"])
    expect_equal(got0, ["d2", "d3"], "d1 excluded from day 0 plan under new windows [2]")
    plan2 = ctx.ok_plan(2, 10)
    got2 = sorted(u["deployment_id"] for u in plan2["upgrades"])
    expect_equal(got2, ["d1", "d3"], "d1 included on day 2")


# ------------------------------------------------------------------ exposures

@check("exposures_open_by_scan_and_by_advisory", "§9 exposure opening")
def exposures_open(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=75, likelihood=100, day=0)
    expect_equal(ctx.exposures()["exposures"], [], "no exposure before scan")
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    e = ctx.exposures()["exposures"]
    expect_equal(len(e), 1)
    expect_fields(e[0], {"deployment_id": "d1", "advisory_id": "A1",
                         "package": "libz", "version": "1.0.0", "opened_day": 0,
                         "fix_by": 30, "exploited": False, "overdue": False})

    # Advisory publication after the scan opens on the publication day.
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    expect_equal(ctx.exposures()["exposures"], [], "no advisory yet")
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=75, likelihood=100, day=2)
    e = ctx.exposures()["exposures"]
    expect_equal(len(e), 1)
    expect_fields(e[0], {"opened_day": 2, "fix_by": 32, "version": "1.0.0"})
    # Scan after advisory opens on the scan day.
    ctx.ok_scan("d2", {"libz": "1.0.0"}, day=3)
    pairs = [(x["deployment_id"], x["advisory_id"], x["opened_day"], x["fix_by"])
             for x in ctx.exposures()["exposures"]]
    expect_equal(pairs, [("d1", "A1", 2, 32), ("d2", "A1", 3, 33)],
                 "exposures opened by publication and scan")


@check("exposures_flag_marks_future_exposures", "§9/§11 exploited applies to future")
def exposures_flag_future(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=75, likelihood=100, day=0)
    expect_status(ctx.flag("A", 0), 200)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=1)
    e = ctx.exposures()["exposures"]
    expect_equal(len(e), 1)
    expect_fields(e[0], {"deployment_id": "d1", "advisory_id": "A", "opened_day": 1,
                         "fix_by": 31, "exploited": True, "overdue": False},
                  "exposure opened after flag is exploited immediately")
    expect_fields(ctx.summary(), {"day": 1, "exploited_open": 1,
                                  "risk": 3 * 75 * 10})


@check("exposures_range_boundaries", "§3/§9 ranges")
def exposures_ranges(ctx: Ctx):
    # [1.0.0, 1.2.0) membership with running version changes over days.
    ctx.reset()
    for v in ("0.9.9", "1.0.0", "1.1.0", "1.2.0", "2.0.0"):
        ctx.ok_release("libz", v, day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=75, day=0)
    ctx.ok_scan("d1", {"libz": "0.9.9"}, day=0)
    expect_equal(ctx.exposures()["exposures"], [], "below introduced")
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=1)
    e = ctx.exposures()["exposures"]
    expect_equal(len(e), 1, "v == introduced is inside")
    expect_fields(e[0], {"version": "1.0.0", "opened_day": 1, "fix_by": 31,
                         "package": "libz"})
    ctx.ok_scan("d1", {"libz": "1.1.0"}, day=2)
    e = ctx.exposures()["exposures"]
    expect_equal(len(e), 1, "still inside while version moves within range")
    expect_fields(e[0], {"version": "1.1.0", "opened_day": 1, "fix_by": 31},
                  "exposure stays open, version tracks latest scan, fix_by unchanged")
    ctx.ok_scan("d1", {"libz": "1.2.0"}, day=3)
    expect_equal(ctx.exposures()["exposures"], [], "v == fixed is outside")
    ctx.ok_scan("d1", {"libz": "2.0.0"}, day=4)
    expect_equal(ctx.exposures()["exposures"], [], "above fixed is outside")
    ctx.ok_scan("d1", {"libz": "0.9.9"}, day=5)
    expect_equal(ctx.exposures()["exposures"], [], "back below introduced")

    # null introduced: every version below fixed is inside.
    _reset_with(ctx, _deps(("d1", "t1", 3, _all_windows()),
                           ("d2", "t2", 3, _all_windows()),
                           ("d3", "t1", 3, _all_windows())))
    for pkg in ("liba", "libb", "libc"):
        for v in ("0.9.9", "1.9.9", "2.0.0"):
            ctx.ok_release(pkg, v, day=0)
        ctx.ok_advisory(f"A-{pkg}", pkg, [{"introduced": None, "fixed": "2.0.0"}],
                        severity=50, day=0)
    ctx.ok_scan("d1", {"liba": "0.9.9"}, day=0)
    ctx.ok_scan("d2", {"libb": "1.9.9"}, day=0)
    ctx.ok_scan("d3", {"libc": "2.0.0"}, day=0)
    pairs = sorted(x["deployment_id"] for x in ctx.exposures()["exposures"])
    expect_equal(pairs, ["d1", "d2"], "null introduced: below fixed exposed, equal not")

    # introduced with null fixed.
    ctx.reset()
    for v in ("0.9.9", "1.0.0", "2.0.0"):
        ctx.ok_release("libz", v, day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.0.0", "fixed": None}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "0.9.9"}, day=0)
    ctx.ok_scan("d2", {"libz": "1.0.0"}, day=0)
    ctx.ok_scan("d3", {"libz": "2.0.0"}, day=0)
    pairs = sorted(x["deployment_id"] for x in ctx.exposures()["exposures"])
    expect_equal(pairs, ["d2", "d3"], "null fixed: at/above introduced exposed")

    # both null -> all versions inside.
    ctx.reset()
    for v in ("0.0.0", "5.5.5"):
        ctx.ok_release("libz", v, day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": None, "fixed": None}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "0.0.0"}, day=0)
    ctx.ok_scan("d2", {"libz": "5.5.5"}, day=0)
    expect_equal(sorted(x["deployment_id"] for x in ctx.exposures()["exposures"]),
                 ["d1", "d2"], "both null range matches all versions")

    # Multiple ranges: union with gap.
    ctx.reset()
    for v in ("1.0.5", "1.1.0", "1.15.0", "1.2.5", "1.3.0"):
        ctx.ok_release("libz", v, day=0)
    ctx.ok_advisory("A", "libz", [
        {"introduced": "1.0.0", "fixed": "1.1.0"},
        {"introduced": "1.2.0", "fixed": "1.3.0"},
        {"introduced": "1.15.0", "fixed": "1.16.0"},
    ], severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.5"}, day=0)
    ctx.ok_scan("d2", {"libz": "1.1.0"}, day=0)
    ctx.ok_scan("d3", {"libz": "1.2.5"}, day=1)
    exp = ctx.exposures()["exposures"]
    expect_equal(sorted(x["deployment_id"] for x in exp), ["d1", "d3"],
                 "multi-range union and gap")

    # Numeric version comparison inside ranges: 1.10.0 > 1.9.0.
    ctx.reset()
    for v in ("1.9.0", "1.10.0", "1.10.1"):
        ctx.ok_release("libz", v, day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.10.0", "fixed": "1.10.1"}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.9.0"}, day=0)
    ctx.ok_scan("d2", {"libz": "1.10.0"}, day=0)
    ctx.ok_scan("d3", {"libz": "1.10.1"}, day=0)
    expect_equal(sorted(x["deployment_id"] for x in ctx.exposures()["exposures"]),
                 ["d2"], "numeric version comparison in ranges")


@check("exposures_close_and_reopen_new", "§9 closing and reopening")
def exposures_reopen(ctx: Ctx):
    ctx.reset()
    for v in ("1.0.0", "1.2.0"):
        ctx.ok_release("libz", v, day=0)
    ctx.ok_release("libq", "1.0.0", day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=90, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=2)
    e = ctx.exposures()["exposures"][0]
    expect_fields(e, {"opened_day": 2, "fix_by": 9}, "severity 90 -> +7")
    ctx.ok_scan("d1", {"libz": "1.2.0"}, day=4)
    expect_equal(ctx.exposures()["exposures"], [], "fixed version closes exposure")
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=5)
    e = ctx.exposures()["exposures"][0]
    expect_fields(e, {"opened_day": 5, "fix_by": 12},
                  "reopened exposure gets new opened_day and fix_by")
    # Dropping the package closes the exposure.
    ctx.ok_scan("d1", {"libq": "1.0.0"}, day=6)
    expect_equal(ctx.exposures()["exposures"], [], "removing package closes exposure")


@check("exposures_fix_by_severity_thresholds", "§9 fix_by thresholds")
def exposures_fix_by(ctx: Ctx):
    _reset_with(ctx, _deps(("d1", "t1", 3, _all_windows())))
    severities = [0, 39, 40, 69, 70, 89, 90, 100]
    want_offsets = [180, 180, 90, 90, 30, 30, 7, 7]
    packages = {}
    for i, sev in enumerate(severities):
        pkg = f"pkg{i}"
        packages[pkg] = "1.0.0"
        ctx.ok_release(pkg, "1.0.0", day=0)
        ctx.ok_advisory(f"A{i}", pkg, [{"introduced": "1.0.0", "fixed": "2.0.0"}],
                        severity=sev, day=0)
    ctx.ok_scan("d1", packages, day=3)
    exp = {e["advisory_id"]: e for e in ctx.exposures()["exposures"]}
    expect_equal(len(exp), len(severities), "one exposure per advisory")
    for i, sev in enumerate(severities):
        e = exp[f"A{i}"]
        expect_fields(e, {"opened_day": 3, "fix_by": 3 + want_offsets[i],
                          "package": f"pkg{i}", "version": "1.0.0",
                          "exploited": False, "overdue": False},
                      f"severity {sev}")


@check("exposures_exploited_overdue_and_risk", "§9/§11 exploited, overdue, risk")
def exposures_risk(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libz", "2.0.0", day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=75, likelihood=100, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    e = ctx.exposures()["exposures"][0]
    expect_fields(e, {"opened_day": 0, "fix_by": 30, "exploited": False,
                      "overdue": False})
    expect_fields(ctx.summary(), {"day": 0, "open_exposures": 1, "overdue": 0,
                                  "exploited_open": 0, "risk": 3 * 75})
    # Day 30: not yet overdue (strictly greater than fix_by).
    ctx.ok_release("libq", "1.0.0", day=30)
    e = ctx.exposures()["exposures"][0]
    expect_fields(e, {"overdue": False, "fix_by": 30}, "day == fix_by not overdue")
    expect_fields(ctx.summary(), {"day": 30, "overdue": 0, "risk": 3 * 75})
    # Day 31: overdue x5.
    ctx.ok_release("libq", "2.0.0", day=31)
    e = ctx.exposures()["exposures"][0]
    expect_fields(e, {"overdue": True, "exploited": False, "fix_by": 30},
                  "day > fix_by overdue")
    expect_fields(ctx.summary(), {"day": 31, "open_exposures": 1, "overdue": 1,
                                  "exploited_open": 0, "risk": 3 * 75 * 5})
    # Exploited on day 31: x10 as well (exploited_day <= day).
    expect_status(ctx.flag("A", 31), 200)
    e = ctx.exposures()["exposures"][0]
    expect_fields(e, {"exploited": True, "overdue": True, "fix_by": 30,
                      "opened_day": 0}, "flagged exposure")
    expect_fields(ctx.summary(), {"day": 31, "open_exposures": 1, "overdue": 1,
                                  "exploited_open": 1, "risk": 3 * 75 * 5 * 10})

    # Exploited before fix_by: x10, no x5; flag day raises summary day.
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=75, likelihood=100, day=0)
    ctx.ok_scan("d2", {"libz": "1.0.0"}, day=0)  # d2 criticality 5
    expect_fields(ctx.summary(), {"risk": 5 * 75, "day": 0})
    expect_status(ctx.flag("A", 2), 200)
    expect_fields(ctx.exposures()["exposures"][0], {"opened_day": 0, "fix_by": 30})
    expect_fields(ctx.summary(), {"day": 2, "risk": 5 * 75 * 10, "exploited_open": 1,
                                  "overdue": 0})


@check("exposures_ordering_visibility_filters_pagination", "§9 GET /exposures")
def exposures_listing(ctx: Ctx):
    deployments = _deps(("d2", "t1", 3, _all_windows()),
                        ("d10", "t2", 3, _all_windows()),
                        ("d1", "t1", 3, _all_windows()),
                        ("d3", "t1", 3, _all_windows()))
    _reset_with(ctx, deployments)
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libq", "1.0.0", day=0)
    for aid, pkg in [("A2", "libz"), ("A10", "libz"), ("A1", "libq"), ("a1", "libz")]:
        ctx.ok_advisory(aid, pkg, [{"introduced": None, "fixed": None}],
                        severity=50, day=0)
    ctx.ok_scan("d2", {"libz": "1.0.0", "libq": "1.0.0"}, day=0)
    ctx.ok_scan("d10", {"libz": "1.0.0"}, day=0)
    ctx.ok_scan("d1", {"libq": "1.0.0"}, day=0)
    ctx.ok_scan("d3", {}, day=0)
    full_pairs = [
        ("d1", "A1"),
        ("d10", "A10"), ("d10", "A2"), ("d10", "a1"),
        ("d2", "A1"), ("d2", "A10"), ("d2", "A2"), ("d2", "a1"),
    ]
    t1_pairs = [p for p in full_pairs if not p[0] == "d10"]
    t2_pairs = [p for p in full_pairs if p[0] == "d10"]

    def pairs(resp):
        return [(e["deployment_id"], e["advisory_id"]) for e in resp["exposures"]]

    cases = []
    cases.append(("ops full ordering", lambda: (
        lambda r: (expect_equal(pairs(r), full_pairs, "ops ordering"),
                   expect_fields(r, {"has_more": False})))(ctx.exposures())))
    cases.append(("team t1 filtering", lambda: (
        lambda r: (expect_equal(pairs(r), t1_pairs, "t1 ordering"),
                   expect_fields(r, {"has_more": False})))(ctx.exposures(token=ctx.teams["t1"]))))
    cases.append(("team t2 filtering", lambda: (
        lambda r: (expect_equal(pairs(r), t2_pairs, "t2 ordering"),
                   expect_fields(r, {"has_more": False})))(ctx.exposures(token=ctx.teams["t2"]))))

    def walk(token, limit, expected, extra_params=None):
        collected, after, pages = [], None, 0
        while True:
            params = {"limit": limit, **(extra_params or {})}
            if after is not None:
                params["after"] = after
            r = ctx.exposures(token=token, **params)
            got = pairs(r)
            collected.extend(got)
            pages += 1
            remaining = len(expected) - len(collected)
            expect_equal(r["has_more"], remaining > 0,
                         f"has_more at page {pages} ({len(collected)}/{len(expected)})")
            if not r["has_more"]:
                break
            expect_true(bool(got), "non-final page is non-empty")
            after = f"{got[-1][0]}/{got[-1][1]}"
            if pages > 50:
                raise CheckFailure("pagination did not terminate")
        expect_equal(collected, expected, f"pagination walk limit={limit}")

    cases.append(("pagination limit 3 ops", lambda: walk(ctx.ops, 3, full_pairs)))
    cases.append(("pagination limit 1 ops", lambda: walk(ctx.ops, 1, full_pairs)))
    cases.append(("pagination limit 500 ops", lambda: walk(ctx.ops, 500, full_pairs)))
    cases.append(("pagination team t1 limit 2",
                  lambda: walk(ctx.teams["t1"], 2, t1_pairs)))
    cases.append(("pagination team t2 limit 1",
                  lambda: walk(ctx.teams["t2"], 1, t2_pairs)))

    def after_case(after, expected_pairs, label):
        r = ctx.exposures(after=after)
        expect_equal(pairs(r), expected_pairs, f"after={after!r} {label}")
        expect_fields(r, {"has_more": False})

    cases.append(("after first pair", lambda: after_case(
        "d1/A1", [p for p in full_pairs if p > ("d1", "A1")], "after")))
    cases.append(("after nonexistent position", lambda: after_case(
        "d15/A1", [p for p in full_pairs if p > ("d15", "A1")], "nonexistent")))
    cases.append(("after end", lambda: after_case("zzz/zzz", [], "end")))
    cases.append(("after combined with limit", lambda: (
        lambda r: (expect_equal(pairs(r),
                                [p for p in full_pairs if p > ("d10", "A2")][:2],
                                "after+limit"),
                   expect_fields(r, {"has_more": True})))(ctx.exposures(
            after="d10/A2", limit=2))))

    def invalid_after(value):
        expect_error(ctx.get("/exposures", token=ctx.ops, params={"after": value}),
                     422, "validation_failed", f"after={value!r}")

    for bad_after in ("d1", "d1/", "/A1", "d1/A1/x", "d1/bad id", "bad id/A1",
                      "d 1/A1", "d1/A 1"):
        cases.append((f"after invalid {bad_after!r}",
                      lambda v=bad_after: invalid_after(v)))

    def invalid_limit(value):
        expect_error(ctx.get("/exposures", token=ctx.ops, params={"limit": value}),
                     422, "validation_failed", f"limit={value!r}")

    for bad_limit in ("0", "501", "-1", "abc", "1.5", "1e2"):
        cases.append((f"limit invalid {bad_limit!r}",
                      lambda v=bad_limit: invalid_limit(v)))
    cases.append(("limit boundaries 1 and 500", lambda: (
        expect_status(ctx.get("/exposures", token=ctx.ops, params={"limit": "1"}), 200),
        expect_status(ctx.get("/exposures", token=ctx.ops, params={"limit": "500"}), 200))))

    # deployment_id filter
    def filter_case(token, dep_id, expected):
        r = ctx.exposures(token=token, deployment_id=dep_id)
        expect_equal(pairs(r), expected, f"filter {dep_id}")
        expect_fields(r, {"has_more": False})

    cases += [
        ("filter d2 ops", lambda: filter_case(ctx.ops, "d2",
                                              [p for p in full_pairs if p[0] == "d2"])),
        ("filter d1 ops", lambda: filter_case(ctx.ops, "d1", [("d1", "A1")])),
        ("filter d3 empty ops", lambda: filter_case(ctx.ops, "d3", [])),
        ("filter d2 own team", lambda: filter_case(ctx.teams["t1"], "d2",
                                                   [p for p in full_pairs if p[0] == "d2"])),
        ("filter d2 by other team 404", lambda: expect_error(
            ctx.get("/exposures", token=ctx.teams["t1"], params={"deployment_id": "d10"}),
            404, "not_found")),
        ("filter d10 by t2", lambda: filter_case(ctx.teams["t2"], "d10", t2_pairs)),
        ("filter unknown ops 404", lambda: expect_error(
            ctx.get("/exposures", token=ctx.ops, params={"deployment_id": "NOPE"}),
            404, "not_found")),
        ("filter unknown team 404", lambda: expect_error(
            ctx.get("/exposures", token=ctx.teams["t1"], params={"deployment_id": "NOPE"}),
            404, "not_found")),
        ("filter + limit + after", lambda: (
            lambda r: (expect_equal(pairs(r), [("d2", "A10")], "filter+after+limit"),
                       expect_fields(r, {"has_more": True})))(ctx.exposures(
                deployment_id="d2", after="d2/A1", limit=1))),
        # Lead ruling 5: query syntax 422 wins over deployment_id 404; extra params ignored
        ("422 wins over 404 limit+deployment_id", lambda: expect_error(
            ctx.get("/exposures", token=ctx.ops,
                    params={"deployment_id": "NOPE", "limit": "0"}),
            422, "validation_failed", "bad limit and unknown deployment_id")),
        ("422 wins over 404 after+deployment_id", lambda: expect_error(
            ctx.get("/exposures", token=ctx.ops,
                    params={"deployment_id": "NOPE", "after": "not-a-cursor"}),
            422, "validation_failed", "bad after and unknown deployment_id")),
        ("unknown extra query params ignored", lambda: (
            lambda r: (expect_equal(pairs(r), full_pairs, "extra query params"),
                       expect_fields(r, {"has_more": False})))(ctx.exposures(
                token=ctx.ops, foo="bar", extra="1"))),
    ]
    run_cases(cases)


@check("exposures_default_limit_100", "§4/§9 default limit")
def exposures_default_limit(ctx: Ctx):
    dep_ids = [f"d{i:02d}" for i in range(1, 27)]
    _reset_with(ctx, _deps(*[(d, "t1", 3, _all_windows()) for d in dep_ids]))
    ctx.ok_release("libz", "1.0.0", day=0)
    adv_ids = [f"A{i}" for i in range(4)]
    for aid in adv_ids:
        ctx.ok_advisory(aid, "libz", [{"introduced": None, "fixed": None}],
                        severity=50, day=0)
    for d in dep_ids:
        ctx.ok_scan(d, {"libz": "1.0.0"}, day=0)
    # 26 * 4 = 104 open exposures
    r = ctx.exposures()
    expect_equal(len(r["exposures"]), 100, "default limit is 100")
    expect_fields(r, {"has_more": True})
    r2 = ctx.exposures(limit=500)
    expect_equal(len(r2["exposures"]), 104, "limit 500 returns all 104")
    expect_fields(r2, {"has_more": False})
    # first 100 are the first pairs in order
    pairs = [(e["deployment_id"], e["advisory_id"]) for e in r2["exposures"]]
    expect_equal(pairs, sorted(pairs), "ordering with 104 rows")
    expect_equal([(e["deployment_id"], e["advisory_id"]) for e in r["exposures"]],
                 pairs[:100], "default page is first 100 in order")
    last = f"{pairs[99][0]}/{pairs[99][1]}"
    r3 = ctx.exposures(after=last)
    expect_equal([(e["deployment_id"], e["advisory_id"]) for e in r3["exposures"]],
                 pairs[100:], "after 100th returns remaining 4")
    expect_fields(r3, {"has_more": False})


# ------------------------------------------------------------------ summary

@check("summary_day_only_rises_on_200_201", "§3/§11 highest accepted day")
def summary_day(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=10)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}], day=10)
    # Make a plan at day 10
    ctx.ok_plan(10, 0)
    refusals = [
        ("401", lambda: ctx.release("libz", "9.0.0", 50, token="bogus"), 401,
         "unauthenticated"),
        ("403", lambda: ctx.post("/releases",
                                 {"package": "libz", "version": "9.0.0", "day": 50},
                                 token=ctx.ops), 403, "forbidden"),
        ("404 path", lambda: ctx.post("/deployments/NOPE/scans",
                                      {"day": 50, "packages": []}, token=ctx.scanner),
         404, "not_found"),
        ("404 team", lambda: ctx.rotate({"team_id": "NOPE", "token": "zz"}, 50),
         404, "not_found"),
        ("404 flag", lambda: ctx.flag("NOPE", 50), 404, "not_found"),
        ("422 release", lambda: ctx.post("/releases",
                                         {"package": "libz", "version": "bad", "day": 50},
                                         token=ctx.feed), 422, "validation_failed"),
        ("422 missing key", lambda: ctx.api.post(
            "/releases", {"package": "libz", "version": "9.0.0", "day": 50},
            token=ctx.feed, key=None), 422, "validation_failed"),
        ("409 already_released", lambda: ctx.release("libz", "1.0.0", 50),
         409, "already_released"),
        ("409 already_exists", lambda: ctx.advisory("A1", "libz", [
            {"introduced": None, "fixed": None}], day=50), 409, "already_exists"),
        ("409 unknown_release", lambda: ctx.scan("d1", {"libz": "9.9.9"}, day=50),
         409, "unknown_release"),
        ("409 token_taken", lambda: ctx.rotate({"role": "feed", "token": ctx.ops}, 50),
         409, "token_taken"),
    ]
    for label, fn, status, code in refusals:
        expect_error(fn(), status, code, f"day raise attempt {label}")
        expect_equal(ctx.summary()["day"], 10, f"day unchanged after {label}")
    # 409 already_planned at same day 10
    expect_error(ctx.plan(10, 1), 409, "already_planned")
    expect_equal(ctx.summary()["day"], 10, "day unchanged after already_planned")
    # Accepted requests raise day: change (200), scan (200), exploit (200), token (200)
    ctx.ok_change("d1", 12, criticality=4)
    expect_equal(ctx.summary()["day"], 12, "change raises day")
    ctx.ok_scan("d1", {}, day=13)
    expect_equal(ctx.summary()["day"], 13, "scan raises day")
    expect_status(ctx.flag("A1", 14), 200)
    expect_equal(ctx.summary()["day"], 14, "flag raises day")
    ctx.ok_rotate({"role": "feed", "token": "feed-day-15"}, 15)
    expect_equal(ctx.summary()["day"], 15, "token rotation raises day")
    # stale request refused
    expect_error(ctx.release("libz", "3.0.0", 14), 409, "stale_time")
    expect_equal(ctx.summary()["day"], 15)


# ------------------------------------------------------------------ plans

@check("plans_validation_day_and_already_planned", "§10 plan validation/invariants")
def plans_validation(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libz", "1.2.0", day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    ctx.ok_scan("d3", {"libz": "1.0.0"}, day=0)
    # validation
    bad = [
        ("empty", {}),
        ("missing day", {"slots": 1}),
        ("missing slots", {"day": 0}),
        ("slots -1", {"day": 0, "slots": -1}),
        ("slots 1001", {"day": 0, "slots": 1001}),
        ("slots float", {"day": 0, "slots": 1.0}),
        ("slots string", {"day": 0, "slots": "1"}),
        ("slots bool", {"day": 0, "slots": True}),
        ("slots null", {"day": 0, "slots": None}),
        ("extra field", {"day": 0, "slots": 1, "x": 1}),
        ("day -1", {"day": -1, "slots": 1}),
        ("day string", {"day": "0", "slots": 1}),
        ("day float", {"day": 0.0, "slots": 1}),
        ("day bool", {"day": True, "slots": 1}),
    ]
    cases = [(label, lambda b=b, label=label: expect_error(
        ctx.post("/plans", b, token=ctx.ops), 422, "validation_failed", label))
        for label, b in bad]
    cases.append(("malformed json", lambda: expect_error(
        ctx.post("/plans", raw="{", token=ctx.ops), 422, "validation_failed")))
    cases.append(("missing key", lambda: expect_error(
        ctx.api.post("/plans", {"day": 0, "slots": 1}, token=ctx.ops, key=None),
        422, "validation_failed")))
    run_cases(cases)
    expect_equal(ctx.summary()["day"], 0, "failed plans do not raise day")
    expect_equal(ctx.exposures()["exposures"][0]["opened_day"], 0)
    # slots 0 returns empty plan and records the day
    plan = ctx.ok_plan(5, 0)
    expect_fields(plan, {"day": 5, "slots": 0, "upgrades": []}, "slots 0 plan")
    expect_equal(ctx.summary()["day"], 5, "plan day raises highest accepted day")
    expect_error(ctx.release("libz", "3.0.0", 4), 409, "stale_time")
    expect_error(ctx.plan(5, 1), 409, "already_planned", "second plan same day")
    expect_error(ctx.plan(5, 0), 409, "already_planned", "second plan same day same body")
    # Failed plan at higher day doesn't block that day or raise it.
    expect_error(ctx.post("/plans", {"day": 6, "slots": -1}, token=ctx.ops),
                 422, "validation_failed")
    expect_equal(ctx.summary()["day"], 5)
    plan6 = ctx.ok_plan(6, 1)
    expect_fields(plan6, {"day": 6, "slots": 1})
    expect_equal(len(plan6["upgrades"]), 1, "day 6 plan after failed attempt")
    expect_error(ctx.plan(4, 1), 409, "stale_time")
    # slots 1000 accepted; day 7 (mod 7 = 0) includes d1 and d3
    plan7 = ctx.ok_plan(7, 1000)
    expect_fields(plan7, {"day": 7, "slots": 1000})
    expect_equal(len(plan7["upgrades"]), 2, "d1 and d3 windowed on day 7")
    # reset clears plans
    ctx.reset()
    expect_status(ctx.plan(0, 0), 201, "plan day 0 works after reset")


def _validate_rule3(ctx: Ctx, plan: dict, day: int, slots: int,
                    running: dict[str, dict[str, str]],
                    windows: dict[str, list[int]],
                    releases: set[tuple[str, str]],
                    crit: dict[str, int] | None = None) -> None:
    """Check rule 3 of §1 for every upgrade in a plan and basic plan shape."""
    expect_fields(plan, {"day": day, "slots": slots}, "plan echo")
    upgrades = plan.get("upgrades")
    expect_true(isinstance(upgrades, list), f"plan upgrades is a list: {plan!r}")
    expect_true(len(upgrades) <= slots, f"{len(upgrades)} upgrades exceed slots {slots}")
    seen = set()
    for u in upgrades:
        expect_true(isinstance(u, dict), f"upgrade is object: {u!r}")
        for field in ("deployment_id", "package", "version"):
            expect_true(isinstance(u.get(field), str),
                        f"upgrade {field} must be a string: {u!r}")
        d, pkg, v = u["deployment_id"], u["package"], u["version"]
        expect_true(d in running, f"upgrade for unknown deployment {d}")
        expect_true(day % 7 in windows[d],
                    f"upgrade {u} for deployment outside windows on day {day}")
        expect_true(pkg in running[d], f"upgrade {u} for package not run by {d}")
        expect_true((pkg, v) in releases, f"upgrade version {v} not released for {pkg}")
        expect_true(_ver_gt(v, running[d][pkg]),
                    f"upgrade {u} is not newer than running {running[d][pkg]}")
        key = (d, pkg)
        expect_true(key not in seen, f"duplicate upgrade for {key}")
        seen.add(key)


def _ver_tuple(v: str) -> tuple[int, int, int]:
    return tuple(int(x) for x in v.split("."))  # type: ignore[return-value]


def _ver_gt(a: str, b: str) -> bool:
    return _ver_tuple(a) > _ver_tuple(b)


def _inside(v: str, ranges: list[dict]) -> bool:
    vt = _ver_tuple(v)
    for r in ranges:
        intro = None if r["introduced"] is None else _ver_tuple(r["introduced"])
        fixed = None if r["fixed"] is None else _ver_tuple(r["fixed"])
        if (intro is None or vt >= intro) and (fixed is None or vt < fixed):
            return True
    return False


@check("plans_rule3_windows_packages_and_versions", "§1 rules 3, §10")
def plans_rule3(ctx: Ctx):
    deployments = _deps(
        ("d1", "t1", 3, [0]),
        ("d2", "t2", 5, [0, 3]),
        ("d3", "t1", 1, _all_windows()),
    )
    _reset_with(ctx, deployments)
    for v in ("1.0.0", "1.2.0"):
        ctx.ok_release("libz", v, day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    running = {"d1": {"libz": "1.0.0"}, "d2": {"libz": "1.0.0"},
               "d3": {"libz": "1.0.0"}}
    windows = {"d1": [0], "d2": [0, 3], "d3": _all_windows()}
    releases = {("libz", "1.0.0"), ("libz", "1.2.0")}
    for d, run in running.items():
        ctx.ok_scan(d, run, day=0)
    for day, expected_deps in [(1, ["d3"]), (3, ["d2", "d3"]), (7, ["d1", "d2", "d3"])]:
        plan = ctx.ok_plan(day, 10)
        _validate_rule3(ctx, plan, day, 10, running, windows, releases)
        expect_equal(sorted(u["deployment_id"] for u in plan["upgrades"]),
                     sorted(expected_deps), f"day {day} windowed deployments")
        for u in plan["upgrades"]:
            expect_equal(u["package"], "libz", "only the running vulnerable package")
            expect_equal(u["version"], "1.2.0", "only closing release")
    # Deployments only upgrade packages they run; no upgrades for running-nothing d4.
    deployments = _deps(
        ("d1", "t1", 3, _all_windows()), ("d2", "t2", 3, _all_windows()),
        ("d3", "t1", 3, _all_windows()), ("d4", "t2", 3, _all_windows()),
    )
    _reset_with(ctx, deployments)
    for pkg, v in (("libz", "1.0.0"), ("libz", "1.2.0"), ("libq", "2.0.0"),
                   ("libq", "2.1.0")):
        ctx.ok_release(pkg, v, day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    ctx.ok_advisory("A2", "libq", [{"introduced": "2.0.0", "fixed": "2.1.0"}],
                    severity=50, day=0)
    running = {
        "d1": {"libz": "1.0.0"},
        "d2": {"libq": "2.0.0"},
        "d3": {"libz": "1.0.0", "libq": "2.0.0"},
        "d4": {},
    }
    for d, run in running.items():
        ctx.ok_scan(d, run, day=0)
    windows = {d: _all_windows() for d in running}
    releases = {("libz", "1.0.0"), ("libz", "1.2.0"), ("libq", "2.0.0"), ("libq", "2.1.0")}
    plan = ctx.ok_plan(0, 10)
    _validate_rule3(ctx, plan, 0, 10, running, windows, releases)
    got = sorted((u["deployment_id"], u["package"], u["version"]) for u in plan["upgrades"])
    want = [("d1", "libz", "1.2.0"), ("d2", "libq", "2.1.0"),
            ("d3", "libq", "2.1.0"), ("d3", "libz", "1.2.0")]
    expect_equal(got, want, "rule 4: every closable deployment+package upgraded up to slots")


@check("plans_rule4_completeness_and_slots", "§1 rule 4, §10 slots")
def plans_rule4(ctx: Ctx):
    dep_ids = [f"d{i}" for i in range(1, 6)]
    _reset_with(ctx, _deps(*[(d, "t1", 3, _all_windows()) for d in dep_ids]))
    for v in ("1.0.0", "1.1.0", "1.2.0", "1.3.0"):
        ctx.ok_release("libz", v, day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    for d in dep_ids:
        ctx.ok_scan(d, {"libz": "1.0.0"}, day=0)
    releases = {("libz", v) for v in ("1.0.0", "1.1.0", "1.2.0", "1.3.0")}
    running = {d: {"libz": "1.0.0"} for d in dep_ids}
    windows = {d: _all_windows() for d in dep_ids}

    def do(day, slots, wanted_len):
        plan = ctx.ok_plan(day, slots)
        _validate_rule3(ctx, plan, day, slots, running, windows, releases)
        # Rule 3 allows at most one upgrade per (deployment, package) and there are only
        # 5 pairs and one running package; rule 4 forces the slot-filling count.
        expect_equal(len(plan["upgrades"]), wanted_len,
                     f"slots={slots} upgrades count (rule 4)")
        return plan

    do(0, 0, 0)
    do(1, 1, 1)
    do(2, 2, 2)
    do(3, 5, 5)
    do(4, 10, 5)

    # No closable upgrade: newer releases all still inside range -> empty plan even with slots.
    _reset_with(ctx, _deps(("d1", "t1", 3, _all_windows())))
    for v in ("1.0.0", "1.1.0", "1.1.5"):
        ctx.ok_release("libz", v, day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    expect_equal(ctx.ok_plan(0, 10)["upgrades"], [],
                 "no released version closes the exposure -> no upgrade")
    # Unfixable exposure on an outside-window deployment: empty plan.
    expect_equal(ctx.ok_plan(1, 10)["upgrades"], [])
    _reset_with(ctx, _deps(("d1", "t1", 3, [0])))
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libz", "1.2.0", day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    expect_equal(ctx.ok_plan(1, 10)["upgrades"], [],
                 "deployment outside windows not upgraded on day 1")
    p = ctx.ok_plan(7, 10)
    expect_equal(len(p["upgrades"]), 1, "windowed on day 7 (7 mod 7 == 0)")


@check("plans_numeric_versions_and_only_released", "§3/§10 version ordering")
def plans_versions(ctx: Ctx):
    _reset_with(ctx, _deps(("d1", "t1", 3, _all_windows())))
    for v in ("1.9.0", "1.9.5", "1.10.0"):
        ctx.ok_release("libz", v, day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.9.0", "fixed": "1.10.0"}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.9.0"}, day=0)
    plan = ctx.ok_plan(0, 1)
    expect_equal(len(plan["upgrades"]), 1)
    expect_fields(plan["upgrades"][0], {"deployment_id": "d1", "package": "libz",
                                        "version": "1.10.0"},
                  "numeric version comparison picks 1.10.0 (released, closes)")
    # Only older version released -> no upgrade (downgrade forbidden).
    _reset_with(ctx, _deps(("d1", "t1", 3, _all_windows())))
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libz", "0.9.0", day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    expect_equal(ctx.ok_plan(0, 1)["upgrades"], [],
                 "no released newer closing version -> no upgrade")


@check("plans_order_and_policy_per_lead_ruling", "§14/lead ruling 7 planner policy",
       kind="policy")
def plans_policy(ctx: Ctx):
    # Ordering: weight closed desc, then lower deployment_id, then package.
    _reset_with(ctx, _deps(
        ("d1", "t1", 3, _all_windows()),
        ("d2", "t2", 3, _all_windows()),
        ("d3", "t1", 5, _all_windows()),
    ))
    for pkg in ("liba", "libz"):
        ctx.ok_release(pkg, "1.0.0", day=0)
        ctx.ok_release(pkg, "1.2.0", day=0)
        ctx.ok_advisory(f"A-{pkg}", pkg,
                        [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                        severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    ctx.ok_scan("d2", {"libz": "1.0.0"}, day=0)
    ctx.ok_scan("d3", {"liba": "1.0.0", "libz": "1.0.0"}, day=0)
    plan = ctx.ok_plan(0, 4)
    got = [(u["deployment_id"], u["package"], u["version"]) for u in plan["upgrades"]]
    want = [("d3", "liba", "1.2.0"), ("d3", "libz", "1.2.0"),
            ("d1", "libz", "1.2.0"), ("d2", "libz", "1.2.0")]
    expect_equal(got, want, "plan upgrade order: weight closed desc, deployment_id, package")
    # Pick the released newer version closing the most total open weight; tie -> newest.
    _reset_with(ctx, _deps(("d1", "t1", 3, _all_windows())))
    for v in ("1.0.0", "1.2.0", "1.5.0", "1.6.0"):
        ctx.ok_release("libz", v, day=0)
    ctx.ok_advisory("B1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=80, day=0)
    ctx.ok_advisory("B2", "libz", [{"introduced": "1.0.0", "fixed": "1.5.0"}],
                    severity=30, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    plan = ctx.ok_plan(0, 1)
    expect_equal(len(plan["upgrades"]), 1)
    u = plan["upgrades"][0]
    expect_fields(u, {"deployment_id": "d1", "package": "libz"}, "plain policy upgrade")
    # any released newer version that closes at least one open exposure is acceptable
    expect_true(u["version"] in ("1.2.0", "1.5.0", "1.6.0"),
                f"chosen version should close an exposure, got {u!r}")
    # No non-closing upgrades: a newer in-range release alone produces no upgrade.
    _reset_with(ctx, _deps(("d1", "t1", 3, _all_windows())))
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libz", "1.1.0", day=0)
    ctx.ok_advisory("C1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    expect_equal(ctx.ok_plan(0, 5)["upgrades"], [],
                 "no non-closing upgrades")


@check("plans_do_not_change_running_or_exposures", "§10/§1 rule 1")
def plans_no_state_change(ctx: Ctx):
    ctx.reset()
    for v in ("1.0.0", "1.2.0"):
        ctx.ok_release("libz", v, day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    before_dep = ctx.deployment("d1")
    before_exp = ctx.exposures()["exposures"]
    plan = ctx.ok_plan(0, 1)
    expect_equal(len(plan["upgrades"]), 1)
    expect_fields(ctx.deployment("d1"), before_dep,
                  "plan must not change what the deployment runs")
    expect_equal(ctx.exposures()["exposures"], before_exp,
                 "plan must not change exposures before scanner reports")
    # Once the scanner reports the planned version, the exposure closes.
    ctx.ok_scan("d1", {"libz": "1.2.0"}, day=1)
    expect_equal(ctx.exposures()["exposures"], [], "scanner report closes exposure")
    expect_fields(ctx.deployment("d1"), {"packages": [{"package": "libz",
                                                       "version": "1.2.0"}],
                                         "last_scan_day": 1})
