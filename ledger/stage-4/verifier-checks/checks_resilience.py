"""Stage-1 verifier checks: idempotency, check ordering, export/import, restart, concurrency."""
from __future__ import annotations

import copy
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from common import (Api, FEED, OPS, SCANNER, TEAM_TOKENS, CheckFailure, Ctx,
                    default_deployments, default_reset, expect_equal, expect_error,
                    expect_fields, expect_status, expect_true, make_reset, run_cases)
from registry import check


def _setup_basic(ctx: Ctx) -> None:
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)


# ---------------------------------------------------------------- idempotency

@check("idempotency_key_required_all_routes", "§12 Idempotency-Key requirement")
def idem_header_all(ctx: Ctx):
    _setup_basic(ctx)
    ctx.ok_release("libq", "1.0.0", day=0)
    routes = [
        ("releases", "/releases", ctx.feed,
         {"package": "libnew", "version": "1.0.0", "day": 0}),
        ("advisories", "/advisories", ctx.feed,
         {"advisory_id": "B", "package": "libz",
          "ranges": [{"introduced": None, "fixed": None}], "severity": 10,
          "likelihood": 10, "day": 0}),
        ("exploited", "/advisories/A1/exploited", ctx.feed, {"day": 0}),
        ("scans", "/deployments/d1/scans", ctx.scanner,
         {"day": 0, "packages": []}),
        ("changes", "/deployments/d1/changes", ctx.ops, {"day": 0, "criticality": 4}),
        ("tokens", "/tokens", ctx.ops,
         {"role": "feed", "token": "brand-new-feed", "day": 0}),
        ("plans", "/plans", ctx.ops, {"day": 0, "slots": 1}),
    ]
    for label, path, token, body in routes:
        for hlabel, key in (("missing", None), ("empty", ""), ("201 chars", "k" * 201)):
            expect_error(ctx.api.post(path, body, token=token, key=key),
                         422, "validation_failed", f"{label} {hlabel} key")
            # nothing changed, day did not rise
            expect_fields(ctx.summary(), {"day": 0, "open_exposures": 1},
                          f"state after {label} {hlabel} key")
    # No route above took effect
    expect_fields(ctx.deployment("d1"), {"packages": [{"package": "libz",
                                                       "version": "1.0.0"}],
                                         "last_scan_day": 0})
    expect_fields(ctx.advisory_get("A1"), {"exploited_day": None})
    expect_error(ctx.get("/advisories/B", token=ctx.ops), 404, "not_found")
    expect_error(ctx.get("/summary", token="brand-new-feed"), 401, "unauthenticated")
    # 1-char and 200-char keys are valid
    expect_status(ctx.api.post("/releases",
                               {"package": "libnew", "version": "1.0.0", "day": 0},
                               token=ctx.feed, key="k"), 201, "1-char key")
    expect_status(ctx.api.post("/advisories",
                               {"advisory_id": "B", "package": "libz",
                                "ranges": [{"introduced": None, "fixed": None}],
                                "severity": 10, "likelihood": 10, "day": 0},
                               token=ctx.feed, key="x" * 200), 201, "200-char key")


@check("idempotency_replay_release_advisory_flag", "§12 replay success")
def idem_replay_1(ctx: Ctx):
    ctx.reset()
    k_rel = "key-rel-1"
    body = {"package": "libz", "version": "1.0.0", "day": 0}
    first = ctx.api.post("/releases", body, token=ctx.feed, key=k_rel)
    expect_status(first, 201)
    again = ctx.api.post("/releases", body, token=ctx.feed, key=k_rel)
    expect_equal((again.status, again.json()), (first.status, first.json()),
                 "release replay status+body identical")
    expect_error(ctx.release("libz", "1.0.0", day=0), 409, "already_released",
                 "replay did not release twice")
    # advisory
    k_adv = "key-adv-1"
    abody = {"advisory_id": "A1", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
             "severity": 75, "likelihood": 100, "day": 0}
    first = ctx.api.post("/advisories", abody, token=ctx.feed, key=k_adv)
    expect_status(first, 201)
    again = ctx.api.post("/advisories", abody, token=ctx.feed, key=k_adv)
    expect_equal((again.status, again.json()), (first.status, first.json()),
                 "advisory replay status+body identical")
    expect_error(ctx.advisory("A1", "libz", [{"introduced": None, "fixed": None}], day=0),
                 409, "already_exists", "replay did not create a second advisory")
    # flag: replay after the day advanced returns the original response (day 0)
    k_flag = "key-flag-1"
    fbody = {"day": 0}
    first = ctx.api.post("/advisories/A1/exploited", fbody, token=ctx.feed, key=k_flag)
    expect_status(first, 200)
    expect_fields(first.json(), {"advisory": {"exploited_day": 0}})
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=5)  # raises day
    again = ctx.api.post("/advisories/A1/exploited", fbody, token=ctx.feed, key=k_flag)
    expect_equal((again.status, again.json()), (first.status, first.json()),
                 "flag replay after day advance returns original 200")
    expect_fields(ctx.advisory_get("A1"), {"exploited_day": 0},
                  "replayed flag did not change exploited_day")
    expect_error(ctx.flag("A1", 5), 409, "already_exploited")


@check("idempotency_replay_scan_change_tokens_plan", "§12 replay changes nothing")
def idem_replay_2(ctx: Ctx):
    # scan replay does not revert a later scan
    _setup_basic(ctx)
    k_scan = "key-scan-1"
    old_scan = {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}
    first = ctx.api.post("/deployments/d1/scans", old_scan, token=ctx.scanner, key=k_scan)
    expect_status(first, 200)
    ctx.ok_scan("d1", {}, day=1)
    again = ctx.api.post("/deployments/d1/scans", old_scan, token=ctx.scanner, key=k_scan)
    expect_equal((again.status, again.json()), (first.status, first.json()),
                 "scan replay returns original response")
    expect_fields(ctx.deployment("d1"), {"packages": [], "last_scan_day": 1},
                  "scan replay did not revert deployment")
    expect_equal(ctx.exposures()["exposures"], [], "exposure stays closed")
    # change replay does not revert a later change
    ctx.reset()
    k_ch = "key-change-1"
    old_ch = {"day": 0, "criticality": 5}
    first = ctx.api.post("/deployments/d1/changes", old_ch, token=ctx.ops, key=k_ch)
    expect_status(first, 200)
    expect_fields(first.json(), {"deployment": {"criticality": 5}})
    ctx.ok_change("d1", 1, criticality=2)
    again = ctx.api.post("/deployments/d1/changes", old_ch, token=ctx.ops, key=k_ch)
    expect_equal((again.status, again.json()), (first.status, first.json()),
                 "change replay returns original response")
    expect_fields(ctx.deployment("d1"), {"criticality": 2},
                  "change replay did not revert deployment")
    # token replay does not rotate again
    ctx.reset()
    k_tok = "key-token-1"
    old_rot = {"role": "feed", "token": "feed-r1", "day": 0}
    first = ctx.api.post("/tokens", old_rot, token=ctx.ops, key=k_tok)
    expect_status(first, 200)
    ctx.ok_rotate({"role": "feed", "token": "feed-r2"}, 1)
    again = ctx.api.post("/tokens", old_rot, token=ctx.ops, key=k_tok)
    expect_equal((again.status, again.json()), (first.status, first.json()),
                 "token replay returns original response")
    expect_status(ctx.release("libz", "1.0.0", day=1, token="feed-r2"), 201,
                  "current rotated token still active after replay")
    expect_error(ctx.release("libz", "2.0.0", day=1, token="feed-r1"), 401,
                 "unauthenticated", "overwritten token not reactivated by replay")
    # plan replay does not create a second plan or error
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libz", "1.2.0", day=0)
    ctx.ok_advisory("A", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    k_plan = "key-plan-1"
    # d3 has all windows, so day 1 is in its maintenance window
    ctx.ok_scan("d3", {"libz": "1.0.0"}, day=0)
    pbody = {"day": 1, "slots": 1}
    first = ctx.api.post("/plans", pbody, token=ctx.ops, key=k_plan)
    expect_status(first, 201)
    expect_equal(len(first.json()["plan"]["upgrades"]), 1)
    again = ctx.api.post("/plans", pbody, token=ctx.ops, key=k_plan)
    expect_equal((again.status, again.json()), (first.status, first.json()),
                 "plan replay returns original 201")
    expect_error(ctx.plan(1, 1), 409, "already_planned",
                 "exactly one plan for the day")


@check("idempotency_refusals_cached_then_reuse", "§12 refusals cached")
def idem_refusals(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    # first refusal: 409 already_released
    k_dup = "ref-dup"
    dup_body = {"package": "libz", "version": "1.0.0", "day": 0}
    first = ctx.api.post("/releases", dup_body, token=ctx.feed, key=k_dup)
    expect_error(first, 409, "already_released")
    first_json = first.json()
    ctx.ok_release("libq", "1.0.0", day=5)  # advance day
    again = ctx.api.post("/releases", dup_body, token=ctx.feed, key=k_dup)
    expect_error(again, 409, "already_released", "cached refusal replay")
    expect_equal(again.json(), first_json, "cached refusal body identical")
    expect_error(ctx.api.post("/releases",
                              {"package": "libz", "version": "2.0.0", "day": 5},
                              token=ctx.feed, key=k_dup),
                 409, "idempotency_key_reuse", "same key, different body")
    # stale_time refusal cached
    k_stale = "ref-stale"
    stale_body = {"package": "libz", "version": "2.0.0", "day": 3}
    first = ctx.api.post("/releases", stale_body, token=ctx.feed, key=k_stale)
    expect_error(first, 409, "stale_time")
    again = ctx.api.post("/releases", stale_body, token=ctx.feed, key=k_stale)
    expect_error(again, 409, "stale_time", "cached stale refusal")
    expect_equal(again.json(), first.json())
    # reuse before stale_time: same key different body on an older day -> reuse, not stale
    expect_error(ctx.api.post("/releases",
                              {"package": "libz", "version": "3.0.0", "day": 2},
                              token=ctx.feed, key=k_stale),
                 409, "idempotency_key_reuse",
                 "key reuse is checked before stale_time")
    # unknown_release refusal cached; later release does not make the replay succeed
    k_unk = "ref-unknown-release"
    unk_body = {"day": 5, "packages": [{"package": "libz", "version": "9.9.9"}]}
    first = ctx.api.post("/deployments/d1/scans", unk_body, token=ctx.scanner, key=k_unk)
    expect_error(first, 409, "unknown_release")
    ctx.ok_release("libz", "9.9.9", day=6)
    again = ctx.api.post("/deployments/d1/scans", unk_body, token=ctx.scanner, key=k_unk)
    expect_error(again, 409, "unknown_release", "cached unknown_release replay")
    expect_equal(again.json(), first.json())
    expect_fields(ctx.deployment("d1"),
                  {"packages": [{"package": "libz", "version": "1.0.0"}],
                   "last_scan_day": 0}, "replayed failed scan did not apply")
    # 409 already_exploited refusal cached
    expect_status(ctx.flag("A1", 6), 200)
    k_expl = "ref-exploited"
    first = ctx.api.post("/advisories/A1/exploited", {"day": 6}, token=ctx.feed,
                         key=k_expl)
    expect_error(first, 409, "already_exploited")
    again = ctx.api.post("/advisories/A1/exploited", {"day": 6}, token=ctx.feed,
                         key=k_expl)
    expect_error(again, 409, "already_exploited", "cached already_exploited replay")
    expect_equal(again.json(), first.json())
    # 409 already_planned refusal cached
    expect_status(ctx.plan(7, 0), 201)
    k_planned = "ref-planned"
    first = ctx.api.post("/plans", {"day": 7, "slots": 1}, token=ctx.ops, key=k_planned)
    expect_error(first, 409, "already_planned")
    again = ctx.api.post("/plans", {"day": 7, "slots": 1}, token=ctx.ops, key=k_planned)
    expect_error(again, 409, "already_planned", "cached already_planned replay")
    expect_equal(again.json(), first.json())
    expect_error(ctx.api.post("/plans", {"day": 7, "slots": 2}, token=ctx.ops,
                              key=k_planned),
                 409, "idempotency_key_reuse", "same key different body for plan")
    # 409 token_taken refusal cached
    k_taken = "ref-taken"
    tbody = {"role": "feed", "token": ctx.ops, "day": 7}
    first = ctx.api.post("/tokens", tbody, token=ctx.ops, key=k_taken)
    expect_error(first, 409, "token_taken")
    again = ctx.api.post("/tokens", tbody, token=ctx.ops, key=k_taken)
    expect_error(again, 409, "token_taken", "cached token_taken replay")
    expect_equal(again.json(), first.json())
    # summary day unchanged by replays and refusals (max accepted is 7 from plan)
    expect_equal(ctx.summary()["day"], 7, "day after refusals/replays")


@check("idempotency_reuse_diff_body_or_path", "§12 key reuse 409")
def idem_reuse(ctx: Ctx):
    ctx.reset()
    k = "reuse-key-1"
    first = ctx.api.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0},
                         token=ctx.feed, key=k)
    expect_status(first, 201)
    expect_error(ctx.api.post("/releases",
                              {"package": "libz", "version": "1.1.0", "day": 0},
                              token=ctx.feed, key=k),
                 409, "idempotency_key_reuse", "same path different body")
    # v1.1.0 was not created
    expect_status(ctx.release("libz", "1.1.0", day=0), 201,
                  "version from reused request not created")
    # same key different path, same body (two advisory exploit routes)
    ctx.ok_advisory("A1", "libz", [{"introduced": None, "fixed": None}], day=0)
    ctx.ok_advisory("A2", "libz", [{"introduced": None, "fixed": None}], day=0)
    k2 = "reuse-key-path-feed"
    body = {"day": 0}
    first = ctx.api.post("/advisories/A1/exploited", body, token=ctx.feed, key=k2)
    expect_status(first, 200)
    expect_error(ctx.api.post("/advisories/A2/exploited", body, token=ctx.feed, key=k2),
                 409, "idempotency_key_reuse", "different path same body")
    expect_fields(ctx.advisory_get("A2"), {"exploited_day": None},
                  "A2 not flagged by reused key")
    # same for scanner paths
    k3 = "reuse-key-path-scan"
    sbody = {"day": 0, "packages": []}
    expect_status(ctx.api.post("/deployments/d1/scans", sbody, token=ctx.scanner, key=k3),
                  200)
    expect_error(ctx.api.post("/deployments/d2/scans", sbody, token=ctx.scanner, key=k3),
                 409, "idempotency_key_reuse", "different scan path same body")
    expect_fields(ctx.deployment("d2"), {"packages": [], "last_scan_day": None},
                  "d2 not scanned by reused key")


@check("idempotency_scoped_to_caller_and_survives_rotation", "§12 caller scope")
def idem_scope(ctx: Ctx):
    ctx.reset()
    key = "shared-key-string"
    expect_status(ctx.api.post("/releases",
                               {"package": "libz", "version": "1.0.0", "day": 0},
                               token=ctx.feed, key=key), 201, "feed uses key")
    expect_status(ctx.api.post("/deployments/d1/scans",
                               {"day": 0, "packages": []},
                               token=ctx.scanner, key=key), 200,
                  "scanner uses same key string independently")
    expect_status(ctx.api.post("/plans", {"day": 0, "slots": 0}, token=ctx.ops, key=key),
                  201, "ops uses same key string independently")
    # key survives feed token rotation
    k = "feed-key-across-rotation"
    body = {"package": "libq", "version": "1.0.0", "day": 1}
    first = ctx.api.post("/releases", body, token=ctx.feed, key=k)
    expect_status(first, 201)
    old_feed = ctx.feed
    ctx.ok_rotate({"role": "feed", "token": "feed-rotated-scope"}, 1)
    expect_error(ctx.api.post("/releases", body, token=old_feed, key=k),
                 401, "unauthenticated", "old token fails at token check")
    again = ctx.api.post("/releases", body, token=ctx.feed, key=k)
    expect_equal((again.status, again.json()), (first.status, first.json()),
                 "new feed token replays old key")
    expect_error(ctx.api.post("/releases",
                              {"package": "libq", "version": "2.0.0", "day": 1},
                              token=ctx.feed, key=k),
                 409, "idempotency_key_reuse", "new token, same key, different body")
    # key survives scanner token rotation
    old_scanner = ctx.scanner
    ctx.ok_rotate({"role": "scanner", "token": "scanner-rotated-scope"}, 1)
    k2 = "scanner-key-across-rotation"
    sbody = {"day": 1, "packages": [{"package": "libz", "version": "1.0.0"}]}
    first = ctx.api.post("/deployments/d1/scans", sbody, token=ctx.scanner, key=k2)
    expect_status(first, 200)
    ctx.ok_rotate({"role": "scanner", "token": "scanner-rotated-2"}, 1)
    expect_error(ctx.api.post("/deployments/d1/scans", sbody, token=old_scanner, key=k2),
                 401, "unauthenticated")
    again = ctx.api.post("/deployments/d1/scans", sbody, token=ctx.scanner, key=k2)
    expect_equal((again.status, again.json()), (first.status, first.json()),
                 "new scanner token replays old key")


@check("idempotency_reset_clears_keys", "§4 reset clears all state")
def idem_reset(ctx: Ctx):
    ctx.reset()
    k = "key-before-reset"
    expect_status(ctx.api.post("/releases",
                               {"package": "libz", "version": "1.0.0", "day": 0},
                               token=ctx.feed, key=k), 201)
    ctx.reset()
    expect_status(ctx.api.post("/releases",
                               {"package": "libq", "version": "2.0.0", "day": 0},
                               token=ctx.feed, key=k), 201,
                  "key history cleared by reset")


@check("idempotency_canonical_json_and_not_stored_on_early_failures",
       "§12 lead ruling 4")
def idem_canonical_early(ctx: Ctx):
    ctx.reset()
    k = "canon-key"
    first = ctx.api.post("/releases", None, token=ctx.feed, key=k,
                         raw='{"package":"libz","version":"1.0.0","day":0}')
    expect_status(first, 201, "raw first release")
    # Same logical JSON body in different key order/whitespace is the same body.
    again = ctx.api.post("/releases", None, token=ctx.feed, key=k,
                         raw='{ "day": 0, "version": "1.0.0", "package": "libz" }')
    expect_equal((again.status, again.json()), (first.status, first.json()),
                 "canonical JSON body replay")
    # Requests failing body validation are not stored under the key.
    k2 = "not-stored-body"
    bad = ctx.api.post("/releases", {"package": "libz", "version": "bad", "day": 0},
                       token=ctx.feed, key=k2)
    expect_error(bad, 422, "validation_failed")
    ok = ctx.api.post("/releases", {"package": "libz", "version": "2.0.0", "day": 0},
                      token=ctx.feed, key=k2)
    expect_status(ok, 201, "key from a body-422 request is not stored")
    # Requests failing path-id validation are not stored under the key.
    k3 = "not-stored-path"
    bad = ctx.api.post("/deployments/NOPE/scans", {"day": 0, "packages": []},
                       token=ctx.scanner, key=k3)
    expect_error(bad, 404, "not_found")
    ok = ctx.api.post("/deployments/d1/scans", {"day": 0, "packages": []},
                      token=ctx.scanner, key=k3)
    expect_status(ok, 200, "key from a path-404 request is not stored")


# ---------------------------------------------------------------- ordering

@check("ordering_token_then_role", "§4 request check order")
def ordering_token_role(ctx: Ctx):
    _setup_basic(ctx)
    # Unknown token outranks role, path id, body, key, stale_time, state.
    cases = [
        ("unknown token on plan bad body", lambda: expect_error(ctx.api.post(
            "/plans", {"day": 99, "slots": -1}, token="bogus", key=None),
            401, "unauthenticated")),
        ("unknown token on unknown deployment scan", lambda: expect_error(
            ctx.api.post("/deployments/NOPE/scans", {}, token="bogus", key=None),
            401, "unauthenticated")),
        ("missing token on flag unknown advisory no key", lambda: expect_error(
            ctx.post("/advisories/NOPE/exploited", {"day": 99}, token=None, key=None),
            401, "unauthenticated")),
    ]
    run_cases(cases)
    # Known wrong role outranks path id, body, key, stale_time, state.
    role_cases = [
        ("feed on plan", lambda: expect_error(ctx.api.post(
            "/plans", {"day": 99, "slots": -1}, token=ctx.feed, key=None),
            403, "forbidden")),
        ("feed on unknown deployment GET", lambda: expect_error(
            ctx.get("/deployments/NOPE", token=ctx.feed), 403, "forbidden")),
        ("feed on unknown advisory exploited with bad body", lambda: expect_error(
            ctx.post("/advisories/NOPE/exploited", {}, token=ctx.feed, key=None),
            404, "not_found")),
        ("scanner on unknown deployment change", lambda: expect_error(
            ctx.post("/deployments/NOPE/changes", {}, token=ctx.scanner, key=None),
            403, "forbidden")),
        ("ops on advisory GET allowed path id next", lambda: expect_error(
            ctx.get("/advisories/NOPE", token=ctx.ops), 404, "not_found")),
    ]
    run_cases(role_cases)


@check("ordering_path_ids_before_body_key_stale", "§4 request check order")
def ordering_path(ctx: Ctx):
    _setup_basic(ctx)
    ctx.ok_scan("d2", {}, day=10)  # max day 10
    cases = [
        ("scan unknown dep malformed body no key", lambda: expect_error(
            ctx.api.post("/deployments/NOPE/scans", {}, token=ctx.scanner, key=None),
            404, "not_found")),
        ("scan unknown dep stale-ish missing day", lambda: expect_error(
            ctx.api.post("/deployments/NOPE/scans", {"day": 1}, token=ctx.scanner),
            404, "not_found")),
        ("change unknown dep malformed body no key", lambda: expect_error(
            ctx.api.post("/deployments/NOPE/changes", {"day": 1, "slots": "x"},
                         token=ctx.ops, key=None), 404, "not_found")),
        ("flag unknown advisory malformed body no key", lambda: expect_error(
            ctx.api.post("/advisories/NOPE/exploited", {"day": -1}, token=ctx.feed,
                         key=None), 404, "not_found")),
        ("GET deployment unknown ops", lambda: expect_error(
            ctx.get("/deployments/NOPE", token=ctx.ops), 404, "not_found")),
        ("GET advisory unknown ops", lambda: expect_error(
            ctx.get("/advisories/NOPE", token=ctx.ops), 404, "not_found")),
    ]
    run_cases(cases)
    expect_equal(ctx.summary()["day"], 10, "unknown path id failures did not change day")


@check("ordering_body_before_key_stale", "§4 request check order")
def ordering_body(ctx: Ctx):
    _setup_basic(ctx)
    ctx.ok_scan("d2", {}, day=10)
    cases = [
        ("release invalid body stale day", lambda: expect_error(
            ctx.api.post("/releases", {"package": "libz", "version": "bad", "day": 5},
                         token=ctx.feed, key=None), 422, "validation_failed")),
        ("release extra field stale day", lambda: expect_error(
            ctx.api.post("/releases", {"package": "libz", "version": "2.0.0",
                                       "day": 5, "x": 1},
                         token=ctx.feed, key=None), 422, "validation_failed")),
        ("scan duplicate package stale day", lambda: expect_error(
            ctx.api.post("/deployments/d1/scans",
                         {"day": 5, "packages": [{"package": "libz", "version": "1.0.0"},
                                                 {"package": "libz", "version": "1.0.0"}]},
                         token=ctx.scanner), 422, "validation_failed")),
        ("advisory missing field stale day", lambda: expect_error(
            ctx.api.post("/advisories", {"advisory_id": "B", "package": "libz",
                                         "ranges": [], "severity": 1, "likelihood": 1,
                                         "day": 5},
                         token=ctx.feed), 422, "validation_failed")),
        ("plan slots invalid stale day", lambda: expect_error(
            ctx.api.post("/plans", {"day": 5, "slots": -1}, token=ctx.ops),
            422, "validation_failed")),
        ("token invalid role stale day", lambda: expect_error(
            ctx.api.post("/tokens", {"role": "nope", "token": "x", "day": 5},
                         token=ctx.ops), 422, "validation_failed")),
        ("change missing change field stale day", lambda: expect_error(
            ctx.api.post("/deployments/d1/changes", {"day": 5}, token=ctx.ops),
            422, "validation_failed")),
        ("flag extra field stale day", lambda: expect_error(
            ctx.api.post("/advisories/A1/exploited", {"day": 5, "x": 1}, token=ctx.feed),
            422, "validation_failed")),
    ]
    run_cases(cases)
    expect_equal(ctx.summary()["day"], 10, "body failures did not change day")


@check("ordering_key_then_stale_then_state", "§4 request check order")
def ordering_state(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libz", "1.2.0", day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=0)
    expect_status(ctx.flag("A1", 0), 200)
    expect_status(ctx.plan(0, 1), 201)
    ctx.ok_release("libq", "1.0.0", day=30)  # max day 30 (stay stale beyond scan window)
    # missing / invalid keys -> 422 before stale_time
    expect_error(ctx.api.post("/releases",
                              {"package": "libq", "version": "2.0.0", "day": 5},
                              token=ctx.feed, key=None),
                 422, "validation_failed", "missing key before stale")
    expect_error(ctx.api.post("/releases",
                              {"package": "libq", "version": "2.0.0", "day": 5},
                              token=ctx.feed, key=""),
                 422, "validation_failed", "empty key before stale")
    expect_error(ctx.api.post("/releases",
                              {"package": "libq", "version": "2.0.0", "day": 5},
                              token=ctx.feed, key="k" * 201),
                 422, "validation_failed", "201-char key before stale")
    # stale_time before state checks
    state_cases = [
        ("duplicate release stale", lambda: ctx.release("libz", "1.0.0", 5),
         409, "stale_time"),
        ("duplicate advisory stale", lambda: ctx.advisory(
            "A1", "libz", [{"introduced": None, "fixed": None}], day=5),
         409, "stale_time"),
        ("unknown_release stale", lambda: ctx.scan("d1", {"libz": "9.9.9"}, day=5),
         409, "stale_time"),
        ("already_exploited stale", lambda: ctx.flag("A1", 5),
         409, "stale_time"),
        ("already_planned stale", lambda: ctx.plan(0, 1),
         409, "stale_time"),
        ("token_taken stale", lambda: ctx.rotate({"role": "feed", "token": ctx.ops}, 5),
         409, "stale_time"),
        ("unknown team stale", lambda: ctx.rotate({"team_id": "NOPE", "token": "zz"}, 5),
         409, "stale_time"),
    ]
    for label, fn, status, code in state_cases:
        expect_error(fn(), status, code, f"stale before state: {label}")
    expect_equal(ctx.summary()["day"], 30, "stale failures did not change day")
    # Non-stale state errors are reported normally
    expect_error(ctx.release("libz", "1.0.0", day=30), 409, "already_released")
    expect_error(ctx.rotate({"team_id": "NOPE", "token": "zz"}, 30), 404, "not_found")
    expect_error(ctx.plan(0, 1), 409, "stale_time")
    # key reuse is checked before stale_time
    k = "key-used-at-day-30"
    expect_status(ctx.api.post("/releases",
                               {"package": "libq", "version": "3.0.0", "day": 30},
                               token=ctx.feed, key=k), 201)
    expect_error(ctx.api.post("/releases",
                              {"package": "libq", "version": "4.0.0", "day": 30},
                              token=ctx.feed, key=k),
                 409, "idempotency_key_reuse", "reuse before state")


# ---------------------------------------------------------------- export/import

@check("export_import_roundtrip_behaviour", "§13 state transfer")
def export_import_roundtrip(ctx: Ctx):
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libz", "1.2.0", day=0)
    ctx.ok_release("libq", "1.0.0", day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=80, likelihood=100, day=0)
    ctx.ok_advisory("A2", "libq", [{"introduced": "1.0.0", "fixed": "2.0.0"}],
                    severity=95, likelihood=100, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=1)
    ctx.ok_scan("d2", {"libz": "1.0.0", "libq": "1.0.0"}, day=2)
    ctx.ok_change("d1", 3, criticality=5, windows=[0, 5])
    ctx.ok_change("d2", 3, windows=[1, 2])
    expect_status(ctx.flag("A1", 4), 200)
    ctx.ok_rotate({"role": "feed", "token": "feed-R"}, 4)
    ctx.ok_rotate({"team_id": "t1", "token": "t1-R"}, 4)
    # recorded idempotent request (success) and refusal
    krel = "rt-release-key"
    rel_body = {"package": "libq", "version": "2.0.0", "day": 4}
    rel_first = ctx.api.post("/releases", rel_body, token=ctx.feed, key=krel)
    expect_status(rel_first, 201)
    kdup = "rt-dup-key"
    dup_body = {"package": "libq", "version": "1.0.0", "day": 5}
    dup_first = ctx.api.post("/releases", dup_body, token=ctx.feed, key=kdup)
    expect_error(dup_first, 409, "already_released")
    plan = ctx.ok_plan(5, 1)
    expect_equal(len(plan["upgrades"]), 1, "plan day 5 has one upgrade")
    # snapshot
    saved_summary = ctx.summary()
    saved_exposures = ctx.exposures(limit=500)
    saved_deps = {d: ctx.deployment(d) for d in ("d1", "d2", "d3")}
    saved_advs = {a: ctx.advisory_get(a) for a in ("A1", "A2")}
    doc_resp = ctx.get("/_test/export", token=None)
    expect_status(doc_resp, 200, "export")
    doc = doc_resp.json()
    expect_true(isinstance(doc, dict), f"export is a JSON object: {type(doc).__name__}")
    # export must not mutate state
    expect_fields(ctx.summary(), saved_summary, "export does not mutate summary")
    # Replace with a completely different state on the target service.
    alt = make_reset(
        [{"team_id": "z1", "token": "z1-token"}],
        [{"deployment_id": "zdep", "team_id": "z1", "criticality": 2, "windows": [0]}],
        feed="z-feed", scanner="z-scanner", ops="z-ops")
    ctx.reset(alt)
    ctx.ok_release("ghost", "9.9.9", day=0)
    ctx.ok_scan("zdep", {"ghost": "9.9.9"}, day=0)
    ctx.ok_release("ghost", "8.8.8", day=50)  # target had a higher day
    # import
    imp = ctx.api.post("/_test/import", doc, token=None, key=None, limit=10.0,
                       timeout=15.0)
    expect_status(imp, 204, "import exported document")
    # restore ctx tokens to the imported state
    ctx.feed = "feed-R"
    ctx.scanner = SCANNER
    ctx.ops = OPS
    ctx.teams = {"t1": "t1-R", "t2": TEAM_TOKENS["t2"]}
    # snapshot equal
    expect_fields(ctx.summary(), saved_summary, "summary restored")
    expect_equal(ctx.exposures(limit=500), saved_exposures, "exposures restored")
    for d, saved in saved_deps.items():
        expect_fields(ctx.deployment(d), saved, f"deployment {d} restored")
    for a, saved in saved_advs.items():
        expect_fields(ctx.advisory_get(a), saved, f"advisory {a} restored")
    # temporary target state is gone
    expect_error(ctx.get("/deployments/zdep", token=ctx.ops), 404, "not_found")
    expect_error(ctx.get("/summary", token="z1-token"), 401, "unauthenticated")
    expect_error(ctx.get("/summary", token="z-ops"), 401, "unauthenticated")
    # tokens restored / revoked appropriately
    expect_error(ctx.release("libz", "3.0.0", day=5, token=FEED), 401,
                 "unauthenticated", "old feed token still revoked after import")
    expect_error(ctx.get("/deployments/d1", token=TEAM_TOKENS["t1"]), 401,
                 "unauthenticated", "old t1 token still revoked after import")
    expect_status(ctx.get("/deployments/d1", token="t1-R"), 200)
    expect_status(ctx.release("libz", "3.0.0", day=5), 201, "rotated feed token works")
    # highest accepted day restored to 5 (target had 50)
    expect_error(ctx.release("libz", "4.0.0", day=4), 409, "stale_time",
                 "imported highest day is 5")
    # state checks
    expect_error(ctx.release("libq", "1.0.0", day=5), 409, "already_released")
    expect_error(ctx.advisory("A1", "libz", [{"introduced": None, "fixed": None}], day=5),
                 409, "already_exists")
    expect_error(ctx.flag("A1", 5), 409, "already_exploited")
    expect_error(ctx.plan(5, 1), 409, "already_planned")
    expect_error(ctx.scan("d1", {"ghost": "9.9.9"}, day=5), 409, "unknown_release",
                 "temporary ghost release gone")
    # idempotency records restored
    again = ctx.api.post("/releases", rel_body, token=ctx.feed, key=krel)
    expect_equal((again.status, again.json()), (rel_first.status, rel_first.json()),
                 "cached success replay after import")
    expect_error(ctx.api.post("/releases",
                              {"package": "libq", "version": "2.0.0", "day": 5},
                              token=ctx.feed, key=krel),
                 409, "idempotency_key_reuse", "key reuse after import")
    again = ctx.api.post("/releases", dup_body, token=ctx.feed, key=kdup)
    expect_equal((again.status, again.json()), (dup_first.status, dup_first.json()),
                 "cached refusal replay after import")
    # scanner change closes the exposure after import
    ctx.ok_scan("d1", {"libz": "1.2.0"}, day=5)
    left = [(e["deployment_id"], e["advisory_id"])
            for e in ctx.exposures()["exposures"]]
    expect_equal(left, [("d2", "A1"), ("d2", "A2")],
                 "exposure closed after scan following import")


@check("export_import_invalid_documents_atomic", "§13 invalid import 422")
def export_import_invalid(ctx: Ctx):
    _setup_basic(ctx)
    ctx.ok_scan("d2", {"libz": "1.0.0"}, day=3)
    saved_summary = ctx.summary()
    saved_exposures = ctx.exposures()
    doc = ctx.get("/_test/export", token=None).json()
    cases = []
    for label, raw in [("malformed", "{"), ("null", "null"), ("list", "[]"),
                       ("string", '"x"'), ("empty object", "{}")]:
        cases.append((label, lambda raw=raw: expect_error(
            ctx.api.post("/_test/import", None, token=None, key=None, raw=raw,
                         limit=10.0, timeout=15.0),
            422, "validation_failed", f"invalid import {label}")))

    def send(body):
        return ctx.api.post("/_test/import", body, token=None, key=None, limit=10.0,
                            timeout=15.0)

    cases.append(("foreign object", lambda: expect_error(
        send({"foo": "bar"}), 422, "validation_failed", "foreign object")))
    if isinstance(doc, dict) and doc:
        missing_key = copy.deepcopy(doc)
        removed = sorted(missing_key)[0]
        missing_key.pop(removed)
        cases.append((f"export missing key {removed}", lambda: expect_error(
            send(missing_key), 422, "validation_failed",
            f"doc missing {removed}")))
        extra_key = copy.deepcopy(doc)
        extra_key["verify-not-produced"] = 1
        cases.append(("export with extra field", lambda: expect_error(
            send(extra_key), 422, "validation_failed", "doc with extra field")))
    run_cases(cases)
    s = ctx.summary()
    expect_fields(s, saved_summary, "summary unchanged after invalid imports")
    expect_equal(ctx.exposures(), saved_exposures, "exposures unchanged")
    expect_error(ctx.release("libz", "1.0.0", day=3), 409, "already_released")
    expect_error(ctx.release("libz", "4.0.0", day=2), 409, "stale_time")


# ---------------------------------------------------------------- restart

@check("restart_kill9_preserves_state_and_idempotency", "§2/§12 persistence")
def restart_state(ctx: Ctx):
    if not ctx.restart_cmd:
        raise CheckFailure("restart check requires --container or --restart-cmd")
    ctx.reset()
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libz", "1.2.0", day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=75, likelihood=100, day=0)
    ctx.ok_scan("d1", {"libz": "1.0.0"}, day=2)
    ctx.ok_change("d1", 3, criticality=5)
    expect_status(ctx.flag("A1", 4), 200)
    ctx.ok_rotate({"role": "feed", "token": "feed-restart"}, 4)
    ctx.ok_rotate({"team_id": "t1", "token": "t1-restart"}, 4)
    k1 = "restart-key-success"
    rbody = {"package": "libq", "version": "1.0.0", "day": 4}
    r_first = ctx.api.post("/releases", rbody, token=ctx.feed, key=k1)
    expect_status(r_first, 201)
    k2 = "restart-key-refusal"
    dbody = {"package": "libz", "version": "1.0.0", "day": 4}
    d_first = ctx.api.post("/releases", dbody, token=ctx.feed, key=k2)
    expect_error(d_first, 409, "already_released")
    k3 = "restart-key-plan"
    pbody = {"day": 5, "slots": 1}
    p_first = ctx.api.post("/plans", pbody, token=ctx.ops, key=k3)
    expect_status(p_first, 201)
    saved_summary = ctx.summary()
    saved_exposures = ctx.exposures()
    saved_deps = {d: ctx.deployment(d) for d in ("d1", "d2", "d3")}
    saved_adv = ctx.advisory_get("A1")
    elapsed = ctx.restart()
    expect_true(elapsed <= 60.0, f"restart to healthy took {elapsed:.1f}s > 60s")
    expect_fields(ctx.summary(), saved_summary, "summary after kill -9 restart")
    expect_equal(ctx.exposures(), saved_exposures, "exposures after restart")
    for d, saved in saved_deps.items():
        expect_fields(ctx.deployment(d), saved, f"deployment {d} after restart")
    expect_fields(ctx.advisory_get("A1"), saved_adv, "advisory after restart")
    # tokens and rotation history survived
    expect_error(ctx.release("libz", "3.0.0", day=5, token=FEED), 401,
                 "unauthenticated", "old feed after restart")
    expect_error(ctx.get("/deployments/d1", token=TEAM_TOKENS["t1"]), 401,
                 "unauthenticated", "old t1 after restart")
    expect_status(ctx.release("libz", "3.0.0", day=5), 201, "new feed token after restart")
    expect_status(ctx.get("/deployments/d1", token="t1-restart"), 200)
    # highest day and entity state survived
    expect_error(ctx.release("libz", "4.0.0", day=4), 409, "stale_time")
    expect_error(ctx.release("libz", "1.0.0", day=5), 409, "already_released")
    expect_error(ctx.advisory("A1", "libz", [{"introduced": None, "fixed": None}], day=5),
                 409, "already_exists")
    expect_error(ctx.flag("A1", 5), 409, "already_exploited")
    expect_error(ctx.plan(5, 1), 409, "already_planned")
    # idempotency successes and refusals survived (day currently 5)
    again = ctx.api.post("/releases", rbody, token=ctx.feed, key=k1)
    expect_equal((again.status, again.json()), (r_first.status, r_first.json()),
                 "success replay after restart")
    again = ctx.api.post("/releases", dbody, token=ctx.feed, key=k2)
    expect_equal((again.status, again.json()), (d_first.status, d_first.json()),
                 "refusal replay after restart")
    again = ctx.api.post("/plans", pbody, token=ctx.ops, key=k3)
    expect_equal((again.status, again.json()), (p_first.status, p_first.json()),
                 "plan replay after restart")
    expect_error(ctx.api.post("/releases", dbody, token=ctx.feed, key=k1),
                 409, "idempotency_key_reuse")
    expect_status(ctx.api.post("/releases",
                               {"package": "libz", "version": "2.1.0", "day": 5},
                               token=ctx.feed, key="fresh-key-after-restart"), 201)


@check("restart_second_crash_keeps_new_state", "§2 no clean shutdown durability")
def restart_second(ctx: Ctx):
    if not ctx.restart_cmd:
        raise CheckFailure("restart check requires --container or --restart-cmd")
    _setup_basic(ctx)
    ctx.restart()
    # new write after first restart, then immediate hard restart
    expect_status(ctx.flag("A1", 1), 200)
    ctx.ok_change("d1", 2, criticality=4)
    ctx.ok_scan("d2", {"libz": "1.0.0"}, day=3)
    saved = ctx.summary()
    ctx.restart()
    expect_fields(ctx.summary(), saved, "summary after second kill -9")
    expect_fields(ctx.advisory_get("A1"), {"exploited_day": 1})
    expect_fields(ctx.deployment("d1"), {"criticality": 4, "last_scan_day": 0})
    expect_fields(ctx.deployment("d2"), {"packages": [{"package": "libz",
                                                       "version": "1.0.0"}],
                                         "last_scan_day": 3})


# ---------------------------------------------------------------- concurrency

def _parallel(fn, count: int, timeout: float = 30.0):
    """Run fn(i, api) in `count` threads released together by a barrier."""
    barrier = threading.Barrier(count)
    results: list = [None] * count

    def worker(i: int):
        api = Api(ctx_base_url[0])
        try:
            barrier.wait(timeout=10.0)
            results[i] = fn(i, api)
        except Exception as exc:  # noqa: BLE001
            results[i] = exc
        finally:
            api.close()

    with ThreadPoolExecutor(max_workers=count) as pool:
        list(pool.map(worker, range(count)))
    return results


ctx_base_url: list[str] = [""]


def _install_base_url(ctx: Ctx) -> None:
    ctx_base_url[0] = ctx.base_url


@check("concurrency_50_reads", "§2 concurrent requests")
def conc_reads(ctx: Ctx):
    _install_base_url(ctx)
    dep_ids = [f"d{i:02d}" for i in range(1, 11)]
    ctx.reset(make_reset(
        [{"team_id": "t1", "token": TEAM_TOKENS["t1"]}],
        [{"deployment_id": d, "team_id": "t1", "criticality": 3,
          "windows": [0, 1, 2, 3, 4, 5, 6]} for d in dep_ids]))
    ctx.ok_release("libz", "1.0.0", day=0)
    for aid in ("A1", "A2", "A3", "A4"):
        ctx.ok_advisory(aid, "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}],
                        severity=50, day=0)
    for d in dep_ids:
        ctx.ok_scan(d, {"libz": "1.0.0"}, day=0)
    expected_summary = ctx.summary()
    expected_exposures = ctx.exposures(limit=500)

    def fn(i, api):
        kind = i % 3
        if kind == 0:
            r = api.get("/exposures", token=OPS, params={"limit": 500}, limit=1.0)
            if r.status != 200 or r.json() != expected_exposures:
                return f"bad exposures response {r.status}"
        elif kind == 1:
            r = api.get("/summary", token=OPS, limit=1.0)
            if r.status != 200 or r.json() != expected_summary:
                return f"bad summary response {r.status}"
        else:
            d = dep_ids[i % len(dep_ids)]
            r = api.get(f"/deployments/{d}", token=TEAM_TOKENS["t1"], limit=1.0)
            if r.status != 200 or r.json()["deployment"]["deployment_id"] != d:
                return f"bad deployment response {r.status}"
        return None

    results = _parallel(fn, 50)
    errs = [r for r in results if r is not None]
    expect_true(not errs, f"concurrent read errors: {errs[:5]}")


@check("concurrency_same_day_plan_one_201", "§1/§10/§2 concurrency")
def conc_plan(ctx: Ctx):
    _install_base_url(ctx)
    _setup_basic(ctx)
    ctx.ok_release("libz", "1.2.0", day=0)
    body = {"day": 0, "slots": 1}

    def fn(i, api):
        r = api.post("/plans", body, token=OPS, key=f"conc-plan-{i}", limit=1.0)
        return (r.status, r.json())

    results = _parallel(fn, 10)
    expect_true(all(not isinstance(r, Exception) for r in results),
                f"exceptions: {[r for r in results if isinstance(r, Exception)]}")
    statuses = [r[0] for r in results]
    expect_equal(statuses.count(201), 1, f"exactly one plan 201, got {statuses}")
    expect_equal(statuses.count(409), 9, f"nine 409 already_planned, got {statuses}")
    for status, body_json in results:
        if status == 409:
            expect_equal(body_json["error"]["code"], "already_planned",
                         "409 code for racing plan")
        if status == 201:
            expect_equal(len(body_json["plan"]["upgrades"]), 1)


@check("concurrency_same_key_idempotent_retries", "§12 concurrent retries")
def conc_idem(ctx: Ctx):
    _install_base_url(ctx)
    _setup_basic(ctx)
    ctx.ok_release("libz", "1.2.0", day=0)

    def plan_fn(i, api):
        r = api.post("/plans", {"day": 0, "slots": 1}, token=OPS, key="same-key-plan",
                     limit=1.0)
        return (r.status, r.text)

    results = _parallel(plan_fn, 10)
    statuses = [r[0] for r in results]
    bodies = [r[1] for r in results]
    expect_equal(set(statuses), {201},
                 f"all concurrent same-key retries return 201, got {statuses}")
    expect_equal(len(set(bodies)), 1, "all concurrent same-key retries same body")

    def release_fn(i, api):
        r = api.post("/releases", {"package": "libq", "version": "1.0.0", "day": 0},
                     token=FEED, key="same-key-release", limit=1.0)
        return (r.status, r.text)

    results2 = _parallel(release_fn, 10)
    expect_equal({r[0] for r in results2}, {201},
                 f"all concurrent release retries 201, got {[r[0] for r in results2]}")
    expect_equal(len({r[1] for r in results2}), 1, "release retries same body")
    expect_error(ctx.release("libq", "1.0.0", day=0), 409, "already_released")


@check("concurrency_same_key_different_bodies", "§12 key reuse under race")
def conc_idem_reuse(ctx: Ctx):
    _install_base_url(ctx)
    ctx.reset()
    bodies = [{"package": f"pkg{i}", "version": "1.0.0", "day": 0} for i in range(8)]

    def fn(i, api):
        r = api.post("/releases", bodies[i], token=FEED, key="race-reuse-key", limit=1.0)
        return i, r.status, r.json()

    results = _parallel(fn, 8)
    created = [r[0] for r in results if r[1] == 201]
    reused = [r for r in results if r[1] == 409]
    expect_equal(len(created), 1, f"exactly one 201, got {[(r[0], r[1]) for r in results]}")
    expect_equal(len(reused), 7, f"seven 409 reuse, got {[(r[0], r[1]) for r in results]}")
    for _, status, body in reused:
        expect_equal(body["error"]["code"], "idempotency_key_reuse",
                     "racing key reuse code")
    winner = created[0]
    for i in range(8):
        resp = ctx.release(f"pkg{i}", "1.0.0", day=0)
        if i == winner:
            expect_error(resp, 409, "already_released", f"winner pkg{i} released once")
        else:
            expect_status(resp, 201, f"loser pkg{i} not released")


@check("concurrency_duplicate_entities", "§1/§6/§7/§10 concurrency")
def conc_duplicates(ctx: Ctx):
    _install_base_url(ctx)
    # same release race
    ctx.reset()
    body = {"package": "libz", "version": "1.0.0", "day": 0}
    results = _parallel(lambda i, api: (
        api.post("/releases", body, token=FEED, key=f"dup-rel-{i}", limit=1.0).status),
        10)
    expect_equal(results.count(201), 1, f"one release 201, got {results}")
    expect_equal(results.count(409), 9, f"nine release 409, got {results}")
    # same advisory race
    abody = {"advisory_id": "A1", "package": "libz",
             "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
             "severity": 50, "likelihood": 10, "day": 0}
    results = _parallel(lambda i, api: (
        api.post("/advisories", abody, token=FEED, key=f"dup-adv-{i}", limit=1.0).status),
        10)
    expect_equal(results.count(201), 1, f"one advisory 201, got {results}")
    expect_equal(results.count(409), 9, f"nine advisory 409, got {results}")
    # same exploit flag race
    results = _parallel(lambda i, api: (
        api.post("/advisories/A1/exploited", {"day": 0}, token=FEED,
                 key=f"dup-flag-{i}", limit=1.0).status), 10)
    expect_equal(results.count(200), 1, f"one flag 200, got {results}")
    expect_equal(results.count(409), 9, f"nine flag 409, got {results}")
    expect_fields(ctx.advisory_get("A1"), {"exploited_day": 0})
    # concurrent full-replacement scans do not mix package lists
    ctx.ok_release("libz", "1.2.0", day=0)
    ctx.ok_release("libq", "1.0.0", day=0)
    set_a = [{"ecosystem": "plain", "package": "libq", "version": "1.0.0"},
             {"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]
    set_b = [{"ecosystem": "plain", "package": "libz", "version": "1.2.0"}]

    def scan_fn(i, api):
        packages = set_a if i % 2 == 0 else set_b
        r = api.post("/deployments/d1/scans", {"day": 0, "packages": packages},
                     token=SCANNER, key=f"conc-scan-{i}", limit=1.0)
        return r.status

    results = _parallel(scan_fn, 10)
    expect_equal(set(results), {200}, f"all concurrent scans 200, got {results}")
    dep = ctx.deployment("d1")
    expect_true(dep["packages"] in (set_a, set_b),
                f"scan result is one complete package set, got {dep['packages']!r}")
    expect_equal(dep["last_scan_day"], 0)
    exp = ctx.exposures()["exposures"]
    if dep["packages"] == set_b:
        expect_equal(exp, [], "fixed version final -> no exposure")
    else:
        expect_equal(len(exp), 1, "vulnerable version final -> one exposure")
        expect_fields(exp[0], {"deployment_id": "d1", "advisory_id": "A1",
                               "version": "1.0.0"})


@check("concurrency_mixed_scans_and_reads", "§2 concurrent requests")
def conc_mixed(ctx: Ctx):
    _install_base_url(ctx)
    dep_ids = [f"d{i:02d}" for i in range(1, 16)]
    ctx.reset(make_reset(
        [{"team_id": "t1", "token": TEAM_TOKENS["t1"]}],
        [{"deployment_id": d, "team_id": "t1", "criticality": 3,
          "windows": [0, 1, 2, 3, 4, 5, 6]} for d in dep_ids]))
    ctx.ok_release("libz", "1.0.0", day=0)
    ctx.ok_release("libz", "1.2.0", day=0)
    ctx.ok_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                    severity=50, day=0)

    def fn(i, api):
        if i < 15:
            d = dep_ids[i]
            ver = "1.0.0" if i < 10 else "1.2.0"
            r = api.post(f"/deployments/{d}/scans",
                         {"day": 0, "packages": [{"package": "libz", "version": ver}]},
                         token=SCANNER, key=f"mix-scan-{i}", limit=1.0)
            return None if r.status == 200 else f"scan {d} -> {r.status} {r.text[:120]}"
        if i % 2 == 0:
            r = api.get("/exposures", token=OPS, params={"limit": 500}, limit=1.0)
            return None if r.status == 200 else f"exposures -> {r.status}"
        r = api.get("/summary", token=OPS, limit=1.0)
        return None if r.status == 200 else f"summary -> {r.status}"

    results = _parallel(fn, 50)
    errs = [r for r in results if r is not None]
    expect_true(not errs, f"mixed concurrency errors: {errs[:5]}")
    exp = ctx.exposures(limit=500)["exposures"]
    expect_equal(len(exp), 10, f"exactly 10 vulnerable deployments exposed, got {len(exp)}")
    s = ctx.summary()
    expect_fields(s, {"day": 0, "open_exposures": 10, "overdue": 0,
                      "exploited_open": 0, "risk": 10 * 3 * 50})


@check("concurrency_50_distinct_releases", "§2 concurrent requests")
def conc_releases(ctx: Ctx):
    _install_base_url(ctx)
    ctx.reset()

    def fn(i, api):
        r = api.post("/releases",
                     {"package": f"p{i:02d}", "version": "1.0.0", "day": 0},
                     token=FEED, key=f"conc-rel-{i}", limit=1.0)
        return r.status

    results = _parallel(fn, 50)
    expect_equal(results.count(201), 50, f"50 concurrent releases 201, got {results}")
    # all 50 are present (duplicates refused)
    for i in range(50):
        expect_error(ctx.release(f"p{i:02d}", "1.0.0", day=0), 409, "already_released",
                     f"p{i:02d} persisted")


@check("export_concurrent_with_writes_self_consistent", "§1/§13 concurrent export")
def export_concurrent(ctx: Ctx):
    """F-01 regression: every GET /_test/export taken while writes are running must be a
    self-consistent document that POST /_test/import accepts (204)."""
    from common import expect_ok
    teams = [{"team_id": "t1", "token": "pr-tt1"}]
    deps = [{"deployment_id": f"d{i:03d}", "team_id": "t1", "criticality": 3,
             "windows": [0, 1, 2, 3, 4, 5, 6]} for i in range(60)]
    ctx.reset(make_reset(teams, deps, feed="pr-feed", scanner="pr-scanner",
                         ops="pr-ops"))
    pkgs = [f"p{i:02d}" for i in range(20)]
    versions = ["0.5.0"] + [f"1.{i}.0" for i in range(15)]
    for pkg in pkgs:
        for v in versions:
            expect_status(ctx.release(pkg, v, day=0), 201, f"setup release {pkg} {v}")
    for pkg in pkgs:
        for j in range(8):
            resp = ctx.advisory(f"ADV-{pkg}-{j}", pkg,
                                [{"introduced": "0.0.0", "fixed": "1.0.0"}],
                                severity=30, day=0)
            expect_status(resp, 201, f"setup advisory {pkg} {j}")
    running = {p: "0.5.0" for p in pkgs}
    for i in range(60):
        ctx.ok_scan(f"d{i:03d}", running, day=0)
    for day in range(12):
        expect_status(ctx.plan(day, 100), 201, f"setup plan day {day}")
    current_day = ctx.summary()["day"]
    expect_equal(current_day, 11, "setup highest day")
    stop = threading.Event()
    writer_stats = {"ok": 0, "err": 0}
    docs: list[tuple[int, str]] = []
    lock = threading.Lock()

    def writer(idx: int):
        api = Api(ctx.base_url)
        try:
            n = 0
            pkg = f"racepkg{idx}"
            while not stop.is_set():
                r = api.post("/releases",
                             {"package": pkg, "version": f"0.{n}.0", "day": current_day},
                             token=ctx.feed, limit=5.0, timeout=10.0)
                if r.status == 201:
                    writer_stats["ok"] += 1
                else:
                    writer_stats["err"] += 1
                n += 1
        finally:
            api.close()

    def exporter():
        api = Api(ctx.base_url)
        local = []
        try:
            for _ in range(25):
                r = api.get("/_test/export", token=None, limit=10.0, timeout=15.0)
                local.append((r.status, r.text))
        finally:
            api.close()
        with lock:
            docs.extend(local)

    wt = [threading.Thread(target=writer, args=(i,), daemon=True) for i in range(2)]
    for t in wt:
        t.start()
    time.sleep(0.05)
    et = [threading.Thread(target=exporter) for _ in range(4)]
    for t in et:
        t.start()
    for t in et:
        t.join(timeout=60)
    stop.set()
    for t in wt:
        t.join(timeout=10)
    expect_true(writer_stats["ok"] > 0,
                f"writers made no accepted progress during export: {writer_stats}")
    expect_true(len(docs) == 100, f"collected {len(docs)} exports, expected 100")
    bad_status = [s for s, _ in docs if s != 200]
    expect_true(not bad_status, f"export statuses not 200: {bad_status[:5]}")
    failures = []
    for idx, (_, text) in enumerate(docs):
        r = ctx.api.post("/_test/import", None, token=None, key=None, raw=text,
                         limit=10.0, timeout=20.0)
        if r.status != 204:
            failures.append((idx, r.status, r.text[:140]))
    expect_true(not failures,
                f"{len(failures)}/{len(docs)} exports from concurrent writes failed to "
                f"import (writer accepted {writer_stats['ok']}): {failures[:5]}")


@check("strict_path_trailing_slash_404", "§4/lead ruling 8 strict routing")
def trailing_slash(ctx: Ctx):
    _setup_basic(ctx)
    cases = [
        ("GET", "/summary/", None, ctx.ops),
        ("GET", "/exposures/", None, ctx.ops),
        ("GET", "/health/", None, None),
        ("GET", "/deployments/d1/", None, ctx.ops),
        ("GET", "/advisories/A1/", None, ctx.ops),
        ("POST", "/releases/", {"package": "libq", "version": "1.0.0", "day": 0},
         ctx.feed),
    ]
    for method, path, body, token in cases:
        if method == "GET":
            resp = ctx.get(path, token=token)
        else:
            resp = ctx.post(path, body, token=token)
        expect_error(resp, 404, "not_found", f"trailing slash path {method} {path}")


@check("unknown_route_method_and_malformed_path_404", "§4/lead ruling 8")
def unknown_routes(ctx: Ctx):
    _setup_basic(ctx)
    for method, path in [("GET", "/no-such-route"), ("POST", "/no-such-route"),
                         ("GET", "/releases"), ("DELETE", "/summary"),
                         ("PUT", "/deployments/d1")]:
        resp = ctx.api.request(method, path, token=ctx.ops, body={} if method != "GET"
                               else None, key=None)
        expect_error(resp, 404, "not_found", f"{method} {path}")
    # Malformed path ids are 404 not_found, not 422.
    for method, path, body, token in [
        ("GET", "/deployments/bad%20id", None, ctx.ops),
        ("GET", "/advisories/bad%20id", None, ctx.ops),
        ("POST", "/deployments/bad%20id/scans", {"day": 0, "packages": []}, ctx.scanner),
        ("POST", "/deployments/bad%20id/changes", {"day": 0, "criticality": 4}, ctx.ops),
        ("POST", "/advisories/bad%20id/exploited", {"day": 0}, ctx.feed),
    ]:
        resp = ctx.api.request(method, path, token=token, body=body, key=None)
        expect_error(resp, 404, "not_found", f"malformed path id {method} {path}")
