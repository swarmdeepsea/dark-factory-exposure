"""Stage-1 verifier checks: runtime contract, auth, reset, tokens, releases, advisories."""
from __future__ import annotations

import copy

from common import (FEED, OPS, SCANNER, TEAM_TOKENS, CheckFailure, Ctx,
                    default_reset, expect_equal, expect_error, expect_fields, expect_ok,
                    expect_status, expect_true, make_reset, run_cases)
from registry import check


def _assert_state(ctx: Ctx, *, day: int, opens: int, overdue: int, exploited: int,
                  risk: int) -> None:
    s = ctx.summary()
    expect_fields(s, {"day": day, "open_exposures": opens, "overdue": overdue,
                      "exploited_open": exploited, "risk": risk}, "summary")
    e = ctx.exposures()
    expect_fields(e, {"has_more": False}, "exposures")
    expect_equal(len(e["exposures"]), opens, "open exposure count")


# ---------------------------------------------------------------- health/reset

@check("health_200_without_auth", "§4 GET /health")
def health(ctx: Ctx):
    ctx.reset()
    resp = ctx.get("/health", token=None)
    expect_status(resp, 200, "GET /health")
    # A health response must stay fast; request() already enforced the 1 s limit.


@check("reset_initial_state", "§4 reset replaces all state")
def reset_initial_state(ctx: Ctx):
    ctx.reset()
    _assert_state(ctx, day=0, opens=0, overdue=0, exploited=0, risk=0)
    d1 = ctx.deployment("d1")
    expect_fields(d1, {
        "deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0],
        "packages": [], "last_scan_day": None,
    }, "deployment d1 after reset")
    # teams can read own deployment; ops can read all
    resp = ctx.get("/deployments/d2", token=TEAM_TOKENS["t2"])
    expect_status(resp, 200, "t2 reads own d2")
    # The highest accepted day is 0 after reset, so day 0 is accepted.
    expect_status(ctx.release("libz", "1.0.0", day=0), 201, "release day 0 after reset")


@check("reset_empty_fleet_valid_and_ignores_auth", "§4 reset empty lists / auth")
def reset_empty_and_auth(ctx: Ctx):
    body = make_reset([], [])
    # Lead ruling: reset ignores Authorization (even a bogus header).
    resp = ctx.api.post("/_test/reset", body, token=None, key=None, limit=10.0,
                        headers={"Authorization": "Bearer not-a-real-token"})
    expect_status(resp, 204, "reset with empty teams/deployments and bogus auth")
    expect_equal(resp.text, "", "reset 204 has an empty body")
    ctx.body = body
    ctx.feed, ctx.scanner, ctx.ops = body["feed_token"], body["scanner_token"], body["ops_token"]
    ctx.teams = {}
    _assert_state(ctx, day=0, opens=0, overdue=0, exploited=0, risk=0)
    expect_status(ctx.release("libz", "1.0.0", day=0), 201)
    expect_error(ctx.rotate({"team_id": "t1", "token": "new-team-token"}, 0),
                 404, "not_found", "no teams exist after empty reset")
    # /_test/export and /_test/import also ignore a bogus Authorization header
    exp = ctx.api.get("/_test/export", token=None, limit=10.0,
                      headers={"Authorization": "Bearer bogus"})
    expect_status(exp, 200, "export ignores bogus auth")
    imp = ctx.api.post("/_test/import", exp.json(), token=None, key=None, limit=10.0,
                       headers={"Authorization": "Bearer bogus"})
    expect_status(imp, 204, "import ignores bogus auth")


@check("reset_clears_token_history_allows_reuse", "§4/lead ruling 2")
def reset_reuse_strings(ctx: Ctx):
    ctx.reset()
    # Reuse old token strings in a fresh reset body: history was cleared.
    fresh = make_reset(
        [{"team_id": "n1", "token": FEED}],
        [{"deployment_id": "nd1", "team_id": "n1", "criticality": 2,
          "windows": [1, 2]}],
        feed=OPS, scanner=TEAM_TOKENS["t1"], ops=SCANNER)
    ctx.reset(fresh)
    ctx.body = fresh
    ctx.feed, ctx.scanner, ctx.ops = OPS, TEAM_TOKENS["t1"], SCANNER
    ctx.teams = {"n1": FEED}
    expect_status(ctx.release("libz", "1.0.0", day=0), 201, "reused token string works")
    expect_status(ctx.get("/deployments/nd1", token=FEED), 200, "reused token as team works")
    # Reused strings act only with their new roles; the old identity is gone.
    expect_error(ctx.get("/summary", token=OPS), 403, "forbidden",
                 "reused ops-token string is now a feed token")
    expect_error(ctx.get("/deployments/nd1", token=TEAM_TOKENS["t1"]), 403, "forbidden",
                 "reused team-token string is now a scanner token")


@check("reset_resets_highest_day", "§3/§4 reset resets highest accepted day to 0")
def reset_resets_highest_day(ctx: Ctx):
    ctx.reset()
    expect_status(ctx.release("libz", "1.0.0", day=0), 201)
    expect_status(ctx.release("libz", "2.0.0", day=50), 201)
    expect_error(ctx.release("libz", "3.0.0", day=49), 409, "stale_time")
    ctx.reset()
    expect_status(ctx.release("libz", "1.0.0", day=0), 201, "day 0 release after reset")
    s = ctx.summary()
    expect_equal(s["day"], 0, "summary day after reset and day-0 request")


@check("reset_valid_replaces_state_and_tokens", "§4 reset replaces all state")
def reset_valid_replaces_state_and_tokens(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    ctx.ok_release("libz", "2.0.0", day=10)  # highest accepted day 10
    new_body = make_reset(
        [{"team_id": "k1", "token": "k1-token"}, {"team_id": "k2", "token": "k2-token"}],
        [{"deployment_id": "kdep", "team_id": "k2", "criticality": 4, "windows": [2, 5]}],
        feed="k-feed", scanner="k-scanner", ops="k-ops")
    ctx.reset(new_body)
    # Old tokens are unknown, not forbidden.
    expect_error(ctx.get("/summary", token=OPS), 401, "unauthenticated", "old ops token")
    expect_error(ctx.release("libz", "3.0.0", day=0, token=FEED), 401, "unauthenticated",
                 "old feed token")
    expect_error(ctx.get("/deployments/d1", token=TEAM_TOKENS["t1"]), 401,
                 "unauthenticated", "old team token")
    # New tokens work; old data is gone; highest day reset.
    _assert_state(ctx, day=0, opens=0, overdue=0, exploited=0, risk=0)
    dep = ctx.deployment("kdep")
    expect_fields(dep, {"deployment_id": "kdep", "team_id": "k2", "criticality": 4,
                        "packages": [], "last_scan_day": None}, "new deployment")
    expect_error(ctx.get("/deployments/d1", token=ctx.ops), 404, "not_found",
                 "old deployment gone")
    expect_status(ctx.release("libz", "1.0.0", day=0), 201, "day 0 accepted after reset")


@check("reset_invalid_bodies_422_and_unchanged", "§4 reset validation")
def reset_invalid_bodies(ctx: Ctx):
    ctx.reset()
    expect_status(ctx.release("libz", "1.0.0", day=0), 201)
    base = default_reset()

    def mutated(fn):
        b = copy.deepcopy(base)
        fn(b)
        return b

    raw_cases = [
        ("malformed json", "{", None),
        ("list body", None, "[]"),
        ("null body", None, "null"),
        ("string body", None, '"x"'),
        ("empty body", None, ""),
    ]
    body_cases = [
        ("empty object", {}),
        ("missing teams", {k: v for k, v in base.items() if k != "teams"}),
        ("missing deployments", {k: v for k, v in base.items() if k != "deployments"}),
        ("missing feed_token", {k: v for k, v in base.items() if k != "feed_token"}),
        ("missing scanner_token", {k: v for k, v in base.items() if k != "scanner_token"}),
        ("missing ops_token", {k: v for k, v in base.items() if k != "ops_token"}),
        ("extra top-level field", {**base, "extra": 1}),
        ("teams not list", mutated(lambda b: b.__setitem__("teams", {}))),
        ("team not object", mutated(lambda b: b["teams"].__setitem__(0, "x"))),
        ("team missing token", mutated(lambda b: b["teams"][0].pop("token"))),
        ("team missing team_id", mutated(lambda b: b["teams"][0].pop("team_id"))),
        ("team extra field", mutated(lambda b: b["teams"][0].__setitem__("x", 1))),
        ("team_id empty", mutated(lambda b: b["teams"][0].__setitem__("team_id", ""))),
        ("team_id bad char", mutated(lambda b: b["teams"][0].__setitem__("team_id", "t 1"))),
        ("team_id 65 chars", mutated(lambda b: b["teams"][0].__setitem__("team_id", "t" * 65))),
        ("team_id non-string", mutated(lambda b: b["teams"][0].__setitem__("team_id", 1))),
        ("team token empty", mutated(lambda b: b["teams"][0].__setitem__("token", ""))),
        ("team token non-string", mutated(lambda b: b["teams"][0].__setitem__("token", 7))),
        ("duplicate team_id", mutated(lambda b: b["teams"][1].__setitem__("team_id", "t1"))),
        ("duplicate team token", mutated(lambda b: b["teams"][1].__setitem__(
            "token", base["teams"][0]["token"]))),
        ("team token equals feed_token", mutated(lambda b: b["teams"][0].__setitem__(
            "token", base["feed_token"]))),
        ("team token equals own team_id", mutated(lambda b: b["teams"][0].__setitem__(
            "token", "t1"))),
        ("feed_token equals deployment_id", mutated(lambda b: b.__setitem__(
            "feed_token", "d1"))),
        ("feed_token equals ops_token", mutated(lambda b: b.__setitem__(
            "feed_token", base["ops_token"]))),
        ("scanner_token equals feed_token", mutated(lambda b: b.__setitem__(
            "scanner_token", base["feed_token"]))),
        ("feed_token empty", mutated(lambda b: b.__setitem__("feed_token", ""))),
        ("ops_token non-string", mutated(lambda b: b.__setitem__("ops_token", 5))),
        ("deployments not list", mutated(lambda b: b.__setitem__("deployments", {}))),
        ("deployment not object", mutated(lambda b: b["deployments"].__setitem__(0, 1))),
        ("deployment missing field", mutated(lambda b: b["deployments"][0].pop("windows"))),
        ("deployment extra field", mutated(lambda b: b["deployments"][0].__setitem__("x", 1))),
        ("deployment unknown team", mutated(lambda b: b["deployments"][0].__setitem__(
            "team_id", "nope"))),
        ("duplicate deployment_id", mutated(lambda b: b["deployments"][1].__setitem__(
            "deployment_id", "d1"))),
        ("team_id collides with deployment_id", mutated(lambda b: b.__setitem__(
            "teams", b["teams"] + [{"team_id": "d1", "token": "extra-token"}],
        ))),
        ("deployment_id empty", mutated(lambda b: b["deployments"][0].__setitem__(
            "deployment_id", ""))),
        ("deployment_id space", mutated(lambda b: b["deployments"][0].__setitem__(
            "deployment_id", "d 1"))),
        ("deployment_id 65 chars", mutated(lambda b: b["deployments"][0].__setitem__(
            "deployment_id", "d" * 65))),
        ("criticality 0", mutated(lambda b: b["deployments"][0].__setitem__(
            "criticality", 0))),
        ("criticality 6", mutated(lambda b: b["deployments"][0].__setitem__(
            "criticality", 6))),
        ("criticality bool", mutated(lambda b: b["deployments"][0].__setitem__(
            "criticality", True))),
        ("criticality float", mutated(lambda b: b["deployments"][0].__setitem__(
            "criticality", 3.0))),
        ("criticality string", mutated(lambda b: b["deployments"][0].__setitem__(
            "criticality", "3"))),
        ("windows empty", mutated(lambda b: b["deployments"][0].__setitem__("windows", []))),
        ("windows has 7", mutated(lambda b: b["deployments"][0].__setitem__("windows", [7]))),
        ("windows has -1", mutated(lambda b: b["deployments"][0].__setitem__("windows", [-1]))),
        ("windows duplicate", mutated(lambda b: b["deployments"][0].__setitem__(
            "windows", [0, 0]))),
        ("windows non-int", mutated(lambda b: b["deployments"][0].__setitem__(
            "windows", ["0"]))),
        ("windows bool", mutated(lambda b: b["deployments"][0].__setitem__(
            "windows", [True]))),
        ("windows not list", mutated(lambda b: b["deployments"][0].__setitem__(
            "windows", 0))),
    ]

    def send_raw(raw: str):
        return ctx.api.post("/_test/reset", None, token=None, key=None, raw=raw,
                            limit=10.0, timeout=15.0)

    def send_body(b):
        return ctx.api.post("/_test/reset", b, token=None, key=None, limit=10.0,
                            timeout=15.0)

    def check_case(label, resp):
        expect_error(resp, 422, "validation_failed", f"reset case {label}")
        # Nothing about the prior state may have changed.
        s = ctx.summary(OPS)
        expect_fields(s, {"day": 0, "open_exposures": 0, "overdue": 0,
                          "exploited_open": 0, "risk": 0}, f"summary after bad reset {label}")
        # Old release still exists (duplicate is 409 already_released, not 201).
        expect_error(ctx.release("libz", "1.0.0", day=0), 409, "already_released",
                     f"state preserved after bad reset {label}")

    for label, body, raw in raw_cases:
        if raw is not None:
            check_case(label, send_raw(raw))
        else:
            check_case(label, send_body(body))
    for label, body in body_cases:
        check_case(label, send_body(body))


# ------------------------------------------------------------------ auth

@check("auth_missing_unknown_tokens_401", "§5 authentication")
def auth_missing_unknown(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}], day=0)
    routes = [
        ("GET", "/summary", None),
        ("GET", "/exposures", None),
        ("GET", "/deployments/d1", None),
        ("GET", "/advisories/A1", None),
        ("POST", "/releases", {"package": "libz", "version": "1.2.0", "day": 0}),
        ("POST", "/advisories", {"advisory_id": "A2", "package": "libz",
                                 "ranges": [{"introduced": None, "fixed": None}],
                                 "severity": 1, "likelihood": 1, "day": 0}),
        ("POST", "/advisories/A1/exploited", {"day": 0}),
        ("POST", "/deployments/d1/scans", {"day": 0, "packages": []}),
        ("POST", "/deployments/d1/changes", {"day": 0, "criticality": 4}),
        ("POST", "/plans", {"day": 0, "slots": 1}),
        ("POST", "/tokens", {"role": "feed", "token": "new-tok", "day": 0}),
    ]

    def one(method, path, body, token, label):
        if method == "GET":
            resp = ctx.get(path, token=token)
        else:
            resp = ctx.post(path, body, token=token)
        expect_error(resp, 401, "unauthenticated", label)

    def case_headers():
        # missing header, unknown bearer, malformed schemes, empty bearer
        cases = [
            ("missing", None, None),
            ("unknown", "not-a-real-token", None),
            ("basic scheme", None, "Basic abc"),
            ("bearer empty", None, "Bearer"),
            ("other scheme", None, "Token abc"),
            ("token wrong case", "OPS-TOKEN-WRONG", None),
        ]
        for label, tok, header in cases:
            if header is not None:
                resp = ctx.get("/summary", token=None, headers={"Authorization": header})
            else:
                resp = ctx.get("/summary", token=tok)
            expect_error(resp, 401, "unauthenticated", f"GET /summary {label}")

    run_cases([("headers", case_headers)] + [
        (f"{m} {p} {label}",
         lambda m=m, p=p, b=b, t=t, l=label: one(m, p, b, t, f"{m} {p} {l}"))
        for m, p, b in routes for label, t in (("missing token", None),
                                               ("unknown token", "bogus"))
    ])
    # /_test/ endpoints and /health need no token
    expect_status(ctx.get("/health", token=None), 200, "/health without token")
    expect_status(ctx.get("/_test/export", token=None), 200, "/_test/export without token")
    doc = ctx.get("/_test/export", token=None).json()
    expect_status(ctx.api.post("/_test/import", doc, token=None, key=None, limit=10.0), 204,
                  "/_test/import without token")
    expect_status(ctx.api.post("/_test/reset", default_reset(), token=None, key=None,
                               limit=10.0), 204, "/_test/reset without token")


@check("auth_role_matrix_403_404", "§5 caller permissions")
def auth_role_matrix(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}], day=0)
    t1, t2 = ctx.teams["t1"], ctx.teams["t2"]
    release_body = {"package": "libz", "version": "1.2.0", "day": 0}
    advisory_body = {"advisory_id": "A2", "package": "libz",
                     "ranges": [{"introduced": None, "fixed": None}],
                     "severity": 1, "likelihood": 1, "day": 0}
    cases = [
        ("releases scanner 403", lambda: expect_error(
            ctx.post("/releases", release_body, token=ctx.scanner), 403, "forbidden")),
        ("releases ops 403", lambda: expect_error(
            ctx.post("/releases", release_body, token=ctx.ops), 403, "forbidden")),
        ("releases team 403", lambda: expect_error(
            ctx.post("/releases", release_body, token=t1), 403, "forbidden")),
        ("advisories scanner 403", lambda: expect_error(
            ctx.post("/advisories", advisory_body, token=ctx.scanner), 403, "forbidden")),
        ("advisories ops 403", lambda: expect_error(
            ctx.post("/advisories", advisory_body, token=ctx.ops), 403, "forbidden")),
        ("advisories team 403", lambda: expect_error(
            ctx.post("/advisories", advisory_body, token=t1), 403, "forbidden")),
        ("exploited scanner 403", lambda: expect_error(
            ctx.flag("A1", 0, token=ctx.scanner), 403, "forbidden")),
        ("exploited ops 403", lambda: expect_error(
            ctx.flag("A1", 0, token=ctx.ops), 403, "forbidden")),
        ("exploited team 403", lambda: expect_error(
            ctx.flag("A1", 0, token=t1), 403, "forbidden")),
        ("GET advisory feed 403", lambda: expect_error(
            ctx.get("/advisories/A1", token=ctx.feed), 403, "forbidden")),
        ("GET advisory scanner 403", lambda: expect_error(
            ctx.get("/advisories/A1", token=ctx.scanner), 403, "forbidden")),
        ("GET advisory team 403", lambda: expect_error(
            ctx.get("/advisories/A1", token=t1), 403, "forbidden")),
        ("GET advisory unknown id feed 403", lambda: expect_error(
            ctx.get("/advisories/NOPE", token=ctx.feed), 403, "forbidden")),
        ("GET advisory unknown id ops 404", lambda: expect_error(
            ctx.get("/advisories/NOPE", token=ctx.ops), 404, "not_found")),
        ("scan feed 403", lambda: expect_error(
            ctx.scan("d1", {}, 0, token=ctx.feed), 403, "forbidden")),
        ("scan ops 403", lambda: expect_error(
            ctx.scan("d1", {}, 0, token=ctx.ops), 403, "forbidden")),
        ("scan team 403", lambda: expect_error(
            ctx.scan("d1", {}, 0, token=t1), 403, "forbidden")),
        ("change feed 403", lambda: expect_error(
            ctx.post("/deployments/d1/changes", {"day": 0, "criticality": 4},
                     token=ctx.feed), 403, "forbidden")),
        ("change scanner 403", lambda: expect_error(
            ctx.post("/deployments/d1/changes", {"day": 0, "criticality": 4},
                     token=ctx.scanner), 403, "forbidden")),
        ("change team 403", lambda: expect_error(
            ctx.post("/deployments/d1/changes", {"day": 0, "criticality": 4},
                     token=t1), 403, "forbidden")),
        ("GET deployment feed 403", lambda: expect_error(
            ctx.get("/deployments/d1", token=ctx.feed), 403, "forbidden")),
        ("GET deployment scanner 403", lambda: expect_error(
            ctx.get("/deployments/d1", token=ctx.scanner), 403, "forbidden")),
        ("GET deployment unknown id feed 403", lambda: expect_error(
            ctx.get("/deployments/NOPE", token=ctx.feed), 403, "forbidden")),
        ("GET deployment own team 200", lambda: expect_status(
            ctx.get("/deployments/d1", token=t1), 200)),
        ("GET deployment other team 404", lambda: expect_error(
            ctx.get("/deployments/d1", token=t2), 404, "not_found")),
        ("GET deployment unknown team 404", lambda: expect_error(
            ctx.get("/deployments/NOPE", token=t1), 404, "not_found")),
        ("GET exposures feed 403", lambda: expect_error(
            ctx.get("/exposures", token=ctx.feed), 403, "forbidden")),
        ("GET exposures scanner 403", lambda: expect_error(
            ctx.get("/exposures", token=ctx.scanner), 403, "forbidden")),
        ("GET exposures team 200", lambda: expect_status(
            ctx.get("/exposures", token=t1), 200)),
        ("plan feed 403", lambda: expect_error(
            ctx.plan(0, 1, token=ctx.feed), 403, "forbidden")),
        ("plan scanner 403", lambda: expect_error(
            ctx.plan(0, 1, token=ctx.scanner), 403, "forbidden")),
        ("plan team 403", lambda: expect_error(
            ctx.plan(0, 1, token=t1), 403, "forbidden")),
        ("summary feed 403", lambda: expect_error(
            ctx.get("/summary", token=ctx.feed), 403, "forbidden")),
        ("summary scanner 403", lambda: expect_error(
            ctx.get("/summary", token=ctx.scanner), 403, "forbidden")),
        ("summary team 403", lambda: expect_error(
            ctx.get("/summary", token=t1), 403, "forbidden")),
        ("tokens feed 403", lambda: expect_error(
            ctx.rotate({"role": "feed", "token": "x-new"}, 0, token=ctx.feed),
            403, "forbidden")),
        ("tokens scanner 403", lambda: expect_error(
            ctx.rotate({"role": "feed", "token": "x-new"}, 0, token=ctx.scanner),
            403, "forbidden")),
        ("tokens team 403", lambda: expect_error(
            ctx.rotate({"role": "feed", "token": "x-new"}, 0, token=t1),
            403, "forbidden")),
    ]
    run_cases(cases)


# ------------------------------------------------------------------ tokens

@check("tokens_rotation_roles_and_revocation", "§5 POST /tokens")
def tokens_rotation(ctx: Ctx):
    ctx.reset()
    t1, t2 = ctx.teams["t1"], ctx.teams["t2"]
    # rotate feed
    resp = ctx.rotate({"role": "feed", "token": "feed-rotated-1"}, 1)
    expect_status(resp, 200, "rotate feed")
    data = resp.json()
    expect_true(isinstance(data.get("token"), dict), f"response has token object: {data!r}")
    expect_fields(data["token"], {"role": "feed", "day": 1}, "rotate feed response")
    expect_true("feed-rotated-1" not in resp.text, "response must not repeat the new token")
    expect_equal(ctx.summary()["day"], 1, "rotation raises highest accepted day")
    expect_error(ctx.release("libz", "1.0.0", day=1, token=ctx.feed), 401,
                 "unauthenticated", "old feed token revoked")
    expect_status(ctx.post("/releases", {"package": "libz", "version": "1.0.0", "day": 1},
                           token="feed-rotated-1"), 201, "new feed token works")
    expect_error(ctx.rotate({"role": "feed", "token": "feed-rotated-2"}, 1,
                            token="feed-rotated-1"), 403, "forbidden",
                 "feed token is not ops")
    # rotate scanner
    old_scanner = ctx.scanner
    resp = ctx.ok_rotate({"role": "scanner", "token": "scanner-rotated-1"}, 1)
    expect_fields(resp["token"], {"role": "scanner", "day": 1},
                  "rotate scanner response")
    expect_error(ctx.scan("d1", {}, 1, token=old_scanner), 401, "unauthenticated",
                 "old scanner token revoked")
    expect_status(ctx.scan("d1", {}, 1, token="scanner-rotated-1"), 200,
                  "new scanner token works")
    expect_error(ctx.post("/releases", {"package": "libz", "version": "2.0.0", "day": 1},
                          token="scanner-rotated-1"), 403, "forbidden",
                 "scanner token is not feed")
    # rotate team
    resp = ctx.rotate({"team_id": "t1", "token": "t1-rotated-1"}, 2)
    expect_status(resp, 200, "rotate team t1")
    data = resp.json()
    expect_fields(data["token"], {"team_id": "t1", "day": 2}, "rotate team response")
    expect_true("t1-rotated-1" not in resp.text, "response must not repeat the new token")
    expect_error(ctx.get("/deployments/d1", token=t1), 401, "unauthenticated",
                 "old team token revoked")
    expect_status(ctx.get("/deployments/d1", token="t1-rotated-1"), 200,
                  "new team token works on own deployment")
    expect_error(ctx.get("/deployments/d2", token="t1-rotated-1"), 404, "not_found",
                 "new team token is still team t1 only")
    expect_error(ctx.get("/summary", token="t1-rotated-1"), 403, "forbidden",
                 "team token is not ops")
    expect_status(ctx.get("/deployments/d2", token=t2), 200, "team t2 token unaffected")
    # Rotating t2 with t1's active token is token_taken
    expect_error(ctx.rotate({"team_id": "t2", "token": "t1-rotated-1"}, 2),
                 409, "token_taken")
    ctx.ok_rotate({"team_id": "t1", "token": "t1-rotated-2"}, 2)
    expect_error(ctx.get("/deployments/d1", token="t1-rotated-1"), 401,
                 "unauthenticated", "previous rotated team token revoked")


@check("tokens_taken_includes_previously_held", "§5 token_taken")
def tokens_taken(ctx: Ctx):
    ctx.reset()
    cases = [
        ("current feed token for feed", {"role": "feed", "token": ctx.feed}),
        ("current ops token for feed", {"role": "feed", "token": ctx.ops}),
        ("current scanner token for feed", {"role": "feed", "token": ctx.scanner}),
        ("team token for feed", {"role": "feed", "token": ctx.teams["t1"]}),
        ("feed token for team t1", {"team_id": "t1", "token": ctx.feed}),
        ("team t2 token for team t1", {"team_id": "t1", "token": ctx.teams["t2"]}),
        ("own current token for team t1", {"team_id": "t1", "token": ctx.teams["t1"]}),
        ("ops token for team t2", {"team_id": "t2", "token": ctx.ops}),
        ("scanner token for scanner", {"role": "scanner", "token": ctx.scanner}),
        ("new token equals a team id", {"role": "feed", "token": "t1"}),
        ("new token equals a deployment id", {"role": "feed", "token": "d1"}),
    ]
    run_cases([(label, lambda b=b: expect_error(
        ctx.rotate(b, 1), 409, "token_taken", label)) for label, b in cases])
    # Previously held token stays taken after it is replaced.
    ctx.ok_rotate({"role": "feed", "token": "feed-old-1"}, 1)
    ctx.ok_rotate({"role": "feed", "token": "feed-new-2"}, 1)
    expect_error(ctx.rotate({"role": "scanner", "token": "feed-old-1"}, 1),
                 409, "token_taken", "previously held feed token")
    expect_error(ctx.rotate({"role": "scanner", "token": "feed-new-2"}, 1),
                 409, "token_taken", "currently held feed token")


@check("tokens_invalid_bodies", "§5 POST /tokens validation")
def tokens_invalid(ctx: Ctx):
    ctx.reset()
    good = {"role": "feed", "token": "fresh-token-x", "day": 0}
    bad = [
        ("empty", {}),
        ("missing token", {"role": "feed", "day": 0}),
        ("missing day", {"role": "feed", "token": "tok"}),
        ("missing role and team", {"token": "tok", "day": 0}),
        ("role and team_id both", {"role": "feed", "team_id": "t1", "token": "tok",
                                   "day": 0}),
        ("role ops", {"role": "ops", "token": "tok", "day": 0}),
        ("role team", {"role": "team", "token": "tok", "day": 0}),
        ("role admin", {"role": "admin", "token": "tok", "day": 0}),
        ("role empty", {"role": "", "token": "tok", "day": 0}),
        ("role non-string", {"role": 1, "token": "tok", "day": 0}),
        ("token empty", {"role": "feed", "token": "", "day": 0}),
        ("token non-string", {"role": "feed", "token": 12, "day": 0}),
        ("team_id empty", {"team_id": "", "token": "tok", "day": 0}),
        ("team_id bad char", {"team_id": "t 1", "token": "tok", "day": 0}),
        ("team_id non-string", {"team_id": 1, "token": "tok", "day": 0}),
        ("extra field", {"role": "feed", "token": "tok", "day": 0, "extra": 1}),
        ("day -1", {"role": "feed", "token": "tok", "day": -1}),
        ("day string", {"role": "feed", "token": "tok", "day": "0"}),
        ("day bool", {"role": "feed", "token": "tok", "day": True}),
        ("day float", {"role": "feed", "token": "tok", "day": 0.0}),
    ]
    run_cases([(label, lambda b=b: expect_error(
        ctx.post("/tokens", b, token=ctx.ops), 422, "validation_failed", label))
        for label, b in bad])
    # valid body for an unknown team is 404 not_found
    expect_error(ctx.rotate({"team_id": "nope", "token": "fresh"}, 0), 404, "not_found")
    # malformed JSON body
    expect_error(ctx.post("/tokens", raw="{", token=ctx.ops), 422, "validation_failed")
    # day is stale -> 409 stale_time (body is valid)
    expect_status(ctx.release("libz", "1.0.0", day=5), 201)
    expect_error(ctx.rotate({"role": "feed", "token": "fresh-5"}, 4), 409, "stale_time")
    # body validation comes before state: unknown team + extra field -> 422
    expect_error(ctx.rotate({"team_id": "nope", "token": "fresh", "extra": 1}, 5),
                 422, "validation_failed")
    # state order: unknown team 404 before token_taken 409
    expect_error(ctx.rotate({"team_id": "nope", "token": ctx.ops}, 5), 404, "not_found",
                 "unknown team checked before token_taken")
    # stale_time comes before state: stale day + unknown team -> 409 stale_time
    expect_error(ctx.rotate({"team_id": "nope", "token": "fresh"}, 4), 409, "stale_time")
    # missing Idempotency-Key is 422 validation_failed even when team is unknown
    expect_error(ctx.post("/tokens", {"team_id": "nope", "token": "fresh", "day": 5},
                          token=ctx.ops, key=None), 422, "validation_failed")
    # nothing above raised the day: day 5 accepted, day 6 accepted
    expect_status(ctx.release("libz", "2.0.0", day=5), 201)


# ------------------------------------------------------------------ releases

VALID_PACKAGES = ["a", "0", "a-b", "a--b", "a-", "0-a", "z" * 64, "1" + "a" * 63]
INVALID_PACKAGES = ["", "-a", "A", "a_b", "a.b", "a b", "a/b", "z" * 65, 5, None,
                    "ä", "a\n"]
VALID_VERSIONS = ["0.0.0", "1.2.3", "1.10.0", "1.9.0", "999999999.999999999.999999999",
                  "0.10.0", "10.0.1"]
INVALID_VERSIONS = ["1.2", "1.2.3.4", "01.2.3", "1.02.3", "1.2.03", "00.0.0", "0.00.0",
                    "0.0.00", "v1.2.3", "1.2.3-rc1", "1.2.3+build", " 1.2.3", "1.2.3 ",
                    "1.2.3\n", "", ".1.2", "1.2.", "1..2", "-1.0.0", "1.-2.0",
                    "1000000000.0.0", "0.1000000000.0", "0.0.1000000000", "1,2,3",
                    "1.2.3a", "１.2.3", 123, None, ["1.2.3"]]


@check("releases_valid_shapes_and_packages", "§6 releases")
def releases_valid(ctx: Ctx):
    ctx.reset()
    day = 0
    for pkg in VALID_PACKAGES:
        resp = ctx.release(pkg, "1.0.0", day)
        data = expect_ok(resp, 201, f"release {pkg} 1.0.0")
        expect_fields(data, {"release": {"package": pkg, "version": "1.0.0", "day": day}},
                      "release response")
        day += 1
    # versions compare/validate across boundaries; same version under another package is distinct
    for i, ver in enumerate(VALID_VERSIONS):
        resp = ctx.release("libz", ver, day)
        expect_fields(expect_ok(resp, 201, f"release libz {ver}"),
                      {"release": {"package": "libz", "version": ver, "day": day}})
    expect_status(ctx.release("libq", "1.0.0", day), 201,
                  "same version for a different package is a distinct release")
    expect_equal(ctx.summary()["day"], day, "summary day follows accepted release days")


@check("releases_duplicate_409_and_day_not_raised", "§6/§3 duplicates")
def releases_duplicate(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.2.0", day=2)
    expect_error(ctx.release("libz", "1.2.0", day=3), 409, "already_released")
    expect_error(ctx.release("libz", "1.2.0", day=50), 409, "already_released")
    s = ctx.summary()
    expect_equal(s["day"], 2, "409 already_released must not raise highest accepted day")
    # a different version at intermediate day still accepted
    expect_status(ctx.release("libz", "1.3.0", day=20), 201,
                  "day not raised by refused higher-day duplicate")
    # equal day accepted
    expect_status(ctx.release("libz", "1.4.0", day=20), 201, "same day as highest accepted")
    # stale day refused before state check
    expect_error(ctx.release("libz", "1.2.0", day=19), 409, "stale_time")
    expect_error(ctx.release("libz", "9.9.9", day=19), 409, "stale_time")


@check("releases_invalid_bodies_422", "§3/§6 release validation")
def releases_invalid(ctx: Ctx):
    ctx.reset()
    cases = []
    for label, raw in [("malformed json", "{"), ("list body", "[]"), ("null", "null")]:
        cases.append((label, lambda raw=raw: expect_error(
            ctx.post("/releases", raw=raw, token=ctx.feed), 422, "validation_failed", label)))
    base = {"package": "libz", "version": "1.0.0", "day": 0}
    bad_bodies = [
        ("empty object", {}),
        ("missing package", {"version": "1.0.0", "day": 0}),
        ("missing version", {"package": "libz", "day": 0}),
        ("missing day", {"package": "libz", "version": "1.0.0"}),
        ("extra field", {**base, "extra": 1}),
        ("day -1", {**base, "day": -1}),
        ("day float", {**base, "day": 0.0}),
        ("day string", {**base, "day": "0"}),
        ("day bool", {**base, "day": False}),
        ("day null", {**base, "day": None}),
    ]
    for label, body in bad_bodies:
        cases.append((label, lambda body=body: expect_error(
            ctx.release(body.get("package", "libz"), body.get("version", "1.0.0"),
                        body.get("day", 0)), 422, "validation_failed", label)
            if set(body) == {"package", "version", "day"} else
            expect_error(ctx.post("/releases", body, token=ctx.feed),
                         422, "validation_failed", label)))
    for pkg in INVALID_PACKAGES:
        cases.append((f"package {pkg!r}", lambda pkg=pkg: expect_error(
            ctx.post("/releases", {"package": pkg, "version": "1.0.0", "day": 0},
                     token=ctx.feed), 422, "validation_failed", f"package {pkg!r}")))
    for ver in INVALID_VERSIONS:
        cases.append((f"version {ver!r}", lambda ver=ver: expect_error(
            ctx.post("/releases", {"package": "libz", "version": ver, "day": 0},
                     token=ctx.feed), 422, "validation_failed", f"version {ver!r}")))
    run_cases(cases)
    # Invalid requests must not raise highest accepted day; day 0 still available.
    expect_status(ctx.release("libz", "1.0.0", day=0), 201)


@check("releases_missing_or_bad_idempotency_key", "§12 header requirement")
def releases_idempotency_header(ctx: Ctx):
    ctx.reset()
    body = {"package": "libz", "version": "1.0.0", "day": 0}
    expect_error(ctx.api.post("/releases", body, token=ctx.feed, key=None),
                 422, "validation_failed", "missing key")
    expect_error(ctx.api.post("/releases", body, token=ctx.feed, key=""),
                 422, "validation_failed", "empty key")
    expect_error(ctx.api.post("/releases", body, token=ctx.feed, key="k" * 201),
                 422, "validation_failed", "201-char key")
    expect_status(ctx.api.post("/releases", body, token=ctx.feed, key="k"),
                  201, "1-char key")
    expect_status(ctx.api.post("/releases",
                               {"package": "libz", "version": "2.0.0", "day": 0},
                               token=ctx.feed, key="x" * 200),
                  201, "200-char key")


# ------------------------------------------------------------------ advisories

def _range(intro="1.0.0", fixed="1.2.0"):
    return {"introduced": intro, "fixed": fixed}


def _adv_body(**over):
    b = {"advisory_id": "A1", "package": "libz",
         "ranges": [_range()], "severity": 75, "likelihood": 120, "day": 3}
    b.update(over)
    return b


@check("advisories_valid_shapes_ranges_bounds", "§7 advisories")
def advisories_valid(ctx: Ctx):
    ctx.reset()
    resp = ctx.advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                        severity=75, likelihood=120, day=3)
    data = expect_ok(resp, 201, "create A1")
    expect_fields(data, {"advisory": {
        "advisory_id": "A1", "package": "libz", "severity": 75, "likelihood": 120,
        "published_day": 3, "exploited_day": None,
        "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
    }}, "advisory response")
    expect_fields(ctx.advisory_get("A1"), {
        "advisory_id": "A1", "package": "libz", "severity": 75, "likelihood": 120,
        "published_day": 3, "exploited_day": None,
        "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
    }, "GET advisory A1")
    # Package need not have a release yet.
    expect_status(ctx.advisory("A-no-release", "not-yet-released",
                               [{"introduced": None, "fixed": None}], day=3), 201,
                  "advisory for unreleased package")
    # Range boundary forms are valid: null introduced / null fixed / both null
    for i, r in enumerate([{"introduced": None, "fixed": "2.0.0"},
                           {"introduced": "1.0.0", "fixed": None},
                           {"introduced": None, "fixed": None},
                           {"introduced": "0.0.0", "fixed": "0.0.1"}]):
        expect_status(ctx.advisory(f"R{i}", "libz", [r], severity=0, likelihood=0, day=3),
                      201, f"range form {r}")
    # Severity / likelihood bounds and range counts
    expect_status(ctx.advisory("S0", "libz", [_range()], severity=0, likelihood=0, day=3),
                  201, "min severity/likelihood")
    expect_status(ctx.advisory("S100", "libz", [_range()], severity=100, likelihood=1000,
                               day=3), 201, "max severity/likelihood")
    ten = [_range("1.0.0", "1.1.0"), _range("1.2.0", "1.3.0"), _range("1.4.0", "1.5.0"),
           _range("1.6.0", "1.7.0"), _range("1.8.0", "1.9.0"), _range("2.0.0", "2.1.0"),
           _range("2.2.0", "2.3.0"), _range("2.4.0", "2.5.0"), _range("2.6.0", "2.7.0"),
           _range("2.8.0", "2.9.0")]
    expect_status(ctx.advisory("TEN", "libz", ten, day=3), 201, "10 ranges")
    # advisory_id allowed characters and max length
    for i, aid in enumerate(["a", "A_.:-9", "A" * 64]):
        expect_status(ctx.advisory(aid, "libz", [_range()], day=3), 201,
                      f"advisory_id {aid[:20]!r}")
    expect_equal(ctx.summary()["day"], 3, "advisory day raises summary day")


@check("advisories_duplicate_and_exploited", "§7 duplicate and exploit flag")
def advisories_duplicate_flag(ctx: Ctx):
    ctx.reset()
    ctx.ok_advisory("A1", "libz", [_range()], severity=80, day=2)
    expect_error(ctx.advisory("A1", "otherpkg", [{"introduced": None, "fixed": None}],
                              day=50), 409, "already_exists")
    expect_equal(ctx.summary()["day"], 2, "409 already_exists must not raise day")
    expect_status(ctx.release("libz", "1.0.0", day=10), 201,
                  "day not raised by refused duplicate advisory at day 50")
    # flag at same day as current highest is accepted (monotonic)
    resp = ctx.flag("A1", 10)
    data = expect_ok(resp, 200, "flag A1")
    expect_fields(data, {"advisory": {"advisory_id": "A1", "published_day": 2,
                                      "exploited_day": 10}}, "flag response")
    expect_fields(ctx.advisory_get("A1"), {"exploited_day": 10}, "GET after flag")
    expect_error(ctx.flag("A1", 11), 409, "already_exploited")
    expect_error(ctx.flag("A1", 50), 409, "already_exploited")
    expect_equal(ctx.summary()["day"], 10, "409 already_exploited must not raise day")
    expect_error(ctx.flag("NOPE", 10), 404, "not_found")
    expect_error(ctx.flag("NOPE", 50), 404, "not_found")
    expect_equal(ctx.summary()["day"], 10, "404 must not raise day")
    expect_error(ctx.flag("A1", 9), 409, "stale_time")
    expect_status(ctx.release("libz", "2.0.0", day=10), 201)


@check("advisories_invalid_bodies_422", "§3/§7 advisory validation")
def advisories_invalid(ctx: Ctx):
    ctx.reset()
    cases = []
    for label, raw in [("malformed json", "{"), ("list body", "[]")]:
        cases.append((label, lambda raw=raw: expect_error(
            ctx.post("/advisories", raw=raw, token=ctx.feed), 422, "validation_failed",
            label)))
    bad = [
        ("empty", {}),
        ("missing advisory_id", {k: v for k, v in _adv_body().items() if k != "advisory_id"}),
        ("missing package", {k: v for k, v in _adv_body().items() if k != "package"}),
        ("missing ranges", {k: v for k, v in _adv_body().items() if k != "ranges"}),
        ("missing severity", {k: v for k, v in _adv_body().items() if k != "severity"}),
        ("missing likelihood", {k: v for k, v in _adv_body().items() if k != "likelihood"}),
        ("missing day", {k: v for k, v in _adv_body().items() if k != "day"}),
        ("extra field", {**_adv_body(), "extra": 1}),
        ("ranges empty", _adv_body(ranges=[])),
        ("ranges 11", _adv_body(ranges=[_range(f"{i}.0.0", f"{i}.1.0") for i in range(11)])),
        ("ranges not list", _adv_body(ranges={"introduced": None, "fixed": None})),
        ("range not object", _adv_body(ranges=["1.0.0"])),
        ("range empty object", _adv_body(ranges=[{}])),
        ("range missing introduced", _adv_body(ranges=[{"fixed": "1.2.0"}])),
        ("range missing fixed", _adv_body(ranges=[{"introduced": "1.0.0"}])),
        ("range extra field", _adv_body(ranges=[{"introduced": "1.0.0", "fixed": "1.2.0",
                                                 "x": 1}])),
        ("range introduced == fixed", _adv_body(ranges=[_range("1.2.0", "1.2.0")])),
        ("range introduced > fixed", _adv_body(ranges=[_range("1.3.0", "1.2.0")])),
        ("severity -1", _adv_body(severity=-1)),
        ("severity 101", _adv_body(severity=101)),
        ("severity float", _adv_body(severity=50.0)),
        ("severity string", _adv_body(severity="50")),
        ("severity bool", _adv_body(severity=True)),
        ("severity null", _adv_body(severity=None)),
        ("likelihood -1", _adv_body(likelihood=-1)),
        ("likelihood 1001", _adv_body(likelihood=1001)),
        ("likelihood float", _adv_body(likelihood=50.0)),
        ("likelihood string", _adv_body(likelihood="50")),
        ("likelihood bool", _adv_body(likelihood=False)),
        ("day -1", _adv_body(day=-1)),
        ("day float", _adv_body(day=3.0)),
        ("day string", _adv_body(day="3")),
        ("day bool", _adv_body(day=True)),
        ("advisory_id empty", _adv_body(advisory_id="")),
        ("advisory_id 65", _adv_body(advisory_id="A" * 65)),
        ("advisory_id space", _adv_body(advisory_id="A 1")),
        ("advisory_id slash", _adv_body(advisory_id="A/1")),
        ("advisory_id @", _adv_body(advisory_id="A@1")),
        ("advisory_id non-string", _adv_body(advisory_id=1)),
        ("package uppercase", _adv_body(package="Libz")),
        ("package empty", _adv_body(package="")),
        ("package 65", _adv_body(package="a" * 65)),
    ]
    for label, body in bad:
        cases.append((label, lambda body=body: expect_error(
            ctx.post("/advisories", body, token=ctx.feed), 422, "validation_failed", label)))
    for ver in ["1.2", "01.2.3", "v1.0.0", "", "1.2.3.4", 5, True]:
        for field in ("introduced", "fixed"):
            r = _range()
            r[field] = ver
            body = _adv_body(ranges=[r])
            cases.append((f"range {field} {ver!r}", lambda body=body, field=field, ver=ver:
                          expect_error(ctx.post("/advisories", body, token=ctx.feed),
                                       422, "validation_failed",
                                       f"range {field} {ver!r}")))
    run_cases(cases)
    # Exploited body validation
    ctx.ok_advisory("OK", "libz", [_range()], day=0)
    cases2 = []
    for label, resp_fn in [
        ("flag missing day", lambda: ctx.post("/advisories/OK/exploited", {},
                                              token=ctx.feed)),
        ("flag extra field", lambda: ctx.post("/advisories/OK/exploited",
                                              {"day": 0, "x": 1}, token=ctx.feed)),
        ("flag day -1", lambda: ctx.post("/advisories/OK/exploited", {"day": -1},
                                         token=ctx.feed)),
        ("flag day string", lambda: ctx.post("/advisories/OK/exploited", {"day": "0"},
                                             token=ctx.feed)),
        ("flag day float", lambda: ctx.post("/advisories/OK/exploited", {"day": 0.0},
                                            token=ctx.feed)),
        ("flag malformed json", lambda: ctx.post("/advisories/OK/exploited", raw="{",
                                                 token=ctx.feed)),
    ]:
        cases2.append((label, lambda f=resp_fn, label=label: expect_error(
            f(), 422, "validation_failed", label)))
    run_cases(cases2)
    # Bad requests must not have raised the day.
    expect_status(ctx.release("libz", "1.0.0", day=0), 201)
