"""Stage-4 verifier checks: advisory amendments/withdrawals, late exploits (since),
moment-based exposure timeline, late scans, known+as_of snapshots, accepted risk,
failed upgrades, stage-3 export import and stage-4 state transfer/restart.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import versions_s2 as V
from common import (FEED, OPS, SCANNER, TEAM_TOKENS, CheckFailure, Ctx, expect_equal,
                    expect_error, expect_fields, expect_ok, expect_status, expect_true,
                    make_reset, run_cases)
from checks_s2 import (_all, _deps, _reset, s2_advisory, s2_freeze, s2_scan,
                       s2_yank)
from checks_s3 import (candidate_upgrades_for, check_s3_plan, find_closing_set,
                       find_release, req, rule3_errors, s3_release, slot_cost)
from registry import check

FIX = Path(__file__).resolve().parent / "fixtures"
_OMIT = object()


def s4_amend(ctx: Ctx, aid: str, day: int, *, ranges=_OMIT, severity=_OMIT,
             token: str | None = None, key: str | None = "__auto__"):
    body = {"day": day}
    if ranges is not _OMIT:
        body["ranges"] = ranges
    if severity is not _OMIT:
        body["severity"] = severity
    return ctx.post(f"/advisories/{aid}/amendments", body,
                    token=token or ctx.feed, key=key)


def s4_withdraw(ctx: Ctx, aid: str, day: int, *, token: str | None = None,
                key: str | None = "__auto__", extra: dict | None = None):
    body = {"day": day, **(extra or {})}
    return ctx.post(f"/advisories/{aid}/withdrawal", body,
                    token=token or ctx.feed, key=key)


def s4_flag(ctx: Ctx, aid: str, day: int, *, since=_OMIT, token: str | None = None,
            key: str | None = "__auto__", extra: dict | None = None):
    body = {"day": day, **(extra or {})}
    if since is not _OMIT:
        body["since"] = since
    return ctx.post(f"/advisories/{aid}/exploited", body,
                    token=token or ctx.feed, key=key)


def s4_accept(ctx: Ctx, dep: str, aid: str, until: int, day: int, *,
              token: str | None = None, key: str | None = "__auto__"):
    return ctx.post("/acceptances", {"deployment_id": dep, "advisory_id": aid,
                                     "until": until, "day": day},
                    token=token or ctx.ops, key=key)


def _exp_rows(ctx: Ctx, **params):
    r = ctx.exposures(**params)
    return r["exposures"]


def _row_map(rows):
    return {(e["deployment_id"], e["advisory_id"]): e for e in rows}


# ============================================================ amendments / withdrawals

@check("s4_amendments_api_record_and_effects", "§Amendments")
def amendments_api(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all())))
    for v in ("1.0.0", "1.1.0", "1.2.0", "1.3.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    a = expect_ok(s2_advisory(ctx, "A1", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=75, likelihood=100, day=0), 201)["advisory"]
    expect_fields(a, {"amended_day": None, "withdrawn_day": None,
                      "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                      "severity": 75, "published_day": 0, "exploited_day": None})
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    e = _row_map(_exp_rows(ctx))[("d1", "A1")]
    expect_fields(e, {"opened_day": 0, "fix_by": 30, "accepted_until": None})

    # validation matrix
    bad = []
    for label, fn in [
        ("empty", lambda: s4_amend(ctx, "A1", 1)),
        ("missing day", lambda: ctx.post("/advisories/A1/amendments",
                                         {"severity": 80}, token=ctx.feed)),
        ("ranges empty", lambda: s4_amend(ctx, "A1", 1, ranges=[])),
        ("11 ranges", lambda: s4_amend(ctx, "A1", 1, ranges=[
            {"introduced": f"{i}.0.0", "fixed": f"{i}.1.0"} for i in range(11)])),
        ("bad range bounds", lambda: s4_amend(ctx, "A1", 1, ranges=[
            {"introduced": "2.0.0", "fixed": "1.0.0"}])),
        ("range missing fixed", lambda: s4_amend(ctx, "A1", 1, ranges=[
            {"introduced": "1.0.0"}])),
        ("range extra field", lambda: s4_amend(ctx, "A1", 1, ranges=[
            {"introduced": "1.0.0", "fixed": "1.2.0", "x": 1}])),
        ("severity -1", lambda: s4_amend(ctx, "A1", 1, severity=-1)),
        ("severity 101", lambda: s4_amend(ctx, "A1", 1, severity=101)),
        ("severity float", lambda: s4_amend(ctx, "A1", 1, severity=50.0)),
        ("severity string", lambda: s4_amend(ctx, "A1", 1, severity="50")),
        ("severity bool", lambda: s4_amend(ctx, "A1", 1, severity=True)),
        ("severity null", lambda: s4_amend(ctx, "A1", 1, severity=None)),
        ("ranges null", lambda: s4_amend(ctx, "A1", 1, ranges=None)),
        ("extra field", lambda: ctx.post(
            "/advisories/A1/amendments", {"day": 1, "severity": 80, "x": 1},
            token=ctx.feed)),
        ("day -1", lambda: s4_amend(ctx, "A1", -1, severity=80)),
        ("day string", lambda: ctx.post("/advisories/A1/amendments",
                                        {"day": "1", "severity": 80},
                                        token=ctx.feed)),
        ("day float", lambda: ctx.post("/advisories/A1/amendments",
                                       {"day": 1.0, "severity": 80},
                                       token=ctx.feed)),
        ("day bool", lambda: ctx.post("/advisories/A1/amendments",
                                      {"day": True, "severity": 80},
                                      token=ctx.feed)),
        ("malformed json", lambda: ctx.post("/advisories/A1/amendments", raw="{",
                                            token=ctx.feed)),
        ("missing key", lambda: s4_amend(ctx, "A1", 1, severity=80, key=None)),
        ("empty key", lambda: s4_amend(ctx, "A1", 1, severity=80, key="")),
        ("201 key", lambda: s4_amend(ctx, "A1", 1, severity=80, key="k" * 201)),
        ("unknown advisory before body", lambda: ctx.post(
            "/advisories/NOPE/amendments", {}, token=ctx.feed, key=None)),
    ]:
        bad.append((label, lambda fn=fn, label=label: expect_error(
            fn() if label not in ("unknown advisory before body",) else
            ctx.post("/advisories/NOPE/amendments", {}, token=ctx.feed, key=None),
            404 if label == "unknown advisory before body" else 422,
            "not_found" if label == "unknown advisory before body"
            else "validation_failed", label)))
    # wrong roles
    for label, tok in (("scanner", ctx.scanner), ("ops", ctx.ops),
                       ("team", ctx.teams["t1"])):
        bad.append((label, lambda tok=tok: expect_error(
            s4_amend(ctx, "A1", 1, severity=80, token=tok), 403, "forbidden")))
    run_cases(bad)
    # wren version bounds validated in advisory ecosystem
    expect_status(s3_release(ctx, "wren", "wl", "1.0.0", day=0), 201)
    expect_status(s2_advisory(ctx, "W1", "wren", "wl",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_error(s4_amend(ctx, "W1", 0, ranges=[
        {"introduced": "1.0", "fixed": "1.2"}]), 422, "validation_failed",
        "wren amendment rejects plain-style bounds")
    expect_status(s4_amend(ctx, "W1", 0, ranges=[
        {"introduced": "1.0.0", "fixed": "1.2.0"}], severity=60), 200)
    # heron/crane ecosystem bounds and wrong-type range elements
    expect_status(s2_advisory(ctx, "H1", "heron", "hx",
                              [{"introduced": "2.0", "fixed": "2.1"}],
                              severity=50, day=0), 201)
    expect_error(s4_amend(ctx, "H1", 0, ranges=[
        {"introduced": "2.0.0.0.0.0", "fixed": "2.1"}]), 422, "validation_failed")
    expect_status(s4_amend(ctx, "H1", 0, ranges=[
        {"introduced": "2.0.0", "fixed": "2.1.0"}]), 200)
    expect_status(s2_advisory(ctx, "C1", "crane", "cx",
                              [{"introduced": "1.2", "fixed": "1.3"}],
                              severity=50, day=0), 201)
    expect_error(s4_amend(ctx, "C1", 0, ranges=[
        {"introduced": "a1", "fixed": "1.3"}]), 422, "validation_failed")
    expect_error(s4_amend(ctx, "C1", 0, ranges=[5]), 422, "validation_failed")
    expect_error(s4_amend(ctx, "C1", 0, ranges=[
        {"introduced": "1.2-0", "fixed": "1.3-0"}]), 200) if False else None
    expect_status(s4_amend(ctx, "C1", 0, ranges=[
        {"introduced": "1.02", "fixed": "1.3"}]), 200,
        "crane same-version/leading-zero bounds valid; replace ranges")
    expect_error(s4_amend(ctx, "C1", 0, ranges="x"), 422, "validation_failed")
    # ranges-only amendment keeps severity; sets amended_day; raises day
    r = s4_amend(ctx, "A1", 2, ranges=[{"introduced": "1.0.0", "fixed": "1.3.0"}],
                 key="amend-k1")
    adv = expect_ok(r, 200, "amend ranges")["advisory"]
    expect_fields(adv, {"advisory_id": "A1", "ranges": [
        {"introduced": "1.0.0", "fixed": "1.3.0"}], "severity": 75,
        "amended_day": 2, "withdrawn_day": None, "published_day": 0})
    expect_equal(ctx.summary()["day"], 2, "amendment raises highest accepted day")
    # replay exact and reuse
    again = s4_amend(ctx, "A1", 2, ranges=[{"introduced": "1.0.0", "fixed": "1.3.0"}],
                     key="amend-k1")
    expect_equal((again.status, again.json()), (r.status, r.json()))
    expect_error(s4_amend(ctx, "A1", 2, severity=80, key="amend-k1"),
                 409, "idempotency_key_reuse")
    # severity-only amendment at day2 changes fix_by immediately, not opened_day
    adv = expect_ok(s4_amend(ctx, "A1", 2, severity=95), 200, "amend severity")["advisory"]
    expect_fields(adv, {"severity": 95, "amended_day": 2,
                        "ranges": [{"introduced": "1.0.0", "fixed": "1.3.0"}]})
    e = _row_map(_exp_rows(ctx))[("d1", "A1")]
    expect_fields(e, {"opened_day": 0, "fix_by": 7, "overdue": False,
                      "accepted_until": None})
    # as_of day1 keeps old severity 75 -> fix_by 30; as_of day2 uses 95 -> fix_by 7
    e1 = _row_map(_exp_rows(ctx, as_of=1))[("d1", "A1")]
    expect_fields(e1, {"fix_by": 30, "overdue": False})
    e2 = _row_map(_exp_rows(ctx, as_of=2))[("d1", "A1")]
    expect_fields(e2, {"fix_by": 7, "overdue": False})
    # advance to day8: overdue true with fix_by7
    expect_status(ctx.release("dummy", "1.0.0", day=8), 201)
    e = _row_map(_exp_rows(ctx))[("d1", "A1")]
    expect_fields(e, {"fix_by": 7, "overdue": True, "opened_day": 0})
    # ranges amendment day9 excludes 1.0.0 -> exposure closes at day9
    expect_status(s4_amend(ctx, "A1", 9, ranges=[
        {"introduced": "1.1.0", "fixed": "1.2.0"}]), 200, "amend ranges closes")
    expect_true(("d1", "A1") not in _row_map(_exp_rows(ctx)), "closed after amendment")
    e8 = _row_map(_exp_rows(ctx, as_of=8))[("d1", "A1")]
    expect_fields(e8, {"opened_day": 0, "fix_by": 7}, "as_of before close still open")
    expect_true(("d1", "A1") not in _row_map(_exp_rows(ctx, as_of=9)),
                "as_of day9 shows closed")
    # amend ranges back day10 -> new exposure opened day10, fix_by uses severity 95
    expect_status(s4_amend(ctx, "A1", 10, ranges=[
        {"introduced": "1.0.0", "fixed": "1.2.0"}]), 200)
    e = _row_map(_exp_rows(ctx))[("d1", "A1")]
    expect_fields(e, {"opened_day": 10, "fix_by": 17, "version": "1.0.0",
                      "overdue": False})
    # severity amendment day11 changes fix_by of open episode on current read
    expect_status(s4_amend(ctx, "A1", 11, severity=50), 200)
    e = _row_map(_exp_rows(ctx))[("d1", "A1")]
    expect_fields(e, {"opened_day": 10, "fix_by": 100},
                  "severity 50 on day read -> opened10 + 90")
    e10 = _row_map(_exp_rows(ctx, as_of=10))[("d1", "A1")]
    expect_fields(e10, {"opened_day": 10, "fix_by": 17},
                  "as_of before severity amendment uses old severity")
    expect_fields(ctx.advisory_get("A1"), {"amended_day": 11, "severity": 50,
                                           "withdrawn_day": None})


@check("s4_withdrawals_api_record_and_effects", "§Amendments/withdrawals")
def withdrawals_api(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all())))
    for v in ("1.0.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A1", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=75, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d2", [(None, "libz", "1.0.0")], day=0), 200)
    cases = [
        ("extra field", lambda: expect_error(
            s4_withdraw(ctx, "A1", 5, extra={"x": 1}), 422, "validation_failed")),
        ("ranges field", lambda: expect_error(
            s4_withdraw(ctx, "A1", 5, extra={"ranges": []}), 422, "validation_failed")),
        ("day -1", lambda: expect_error(
            s4_withdraw(ctx, "A1", -1), 422, "validation_failed")),
        ("day string", lambda: expect_error(
            ctx.post("/advisories/A1/withdrawal", {"day": "5"}, token=ctx.feed),
            422, "validation_failed")),
        ("malformed json", lambda: expect_error(
            ctx.post("/advisories/A1/withdrawal", raw="{", token=ctx.feed),
            422, "validation_failed")),
        ("missing key", lambda: expect_error(
            s4_withdraw(ctx, "A1", 5, key=None), 422, "validation_failed")),
        ("empty key", lambda: expect_error(
            s4_withdraw(ctx, "A1", 5, key=""), 422, "validation_failed")),
        ("scanner 403", lambda: expect_error(
            s4_withdraw(ctx, "A1", 5, token=ctx.scanner), 403, "forbidden")),
        ("ops 403", lambda: expect_error(
            s4_withdraw(ctx, "A1", 5, token=ctx.ops), 403, "forbidden")),
        ("team 403", lambda: expect_error(
            s4_withdraw(ctx, "A1", 5, token=ctx.teams["t1"]), 403, "forbidden")),
        ("unknown advisory before body", lambda: expect_error(
            ctx.post("/advisories/NOPE/withdrawal", {}, token=ctx.feed, key=None),
            404, "not_found")),
    ]
    run_cases(cases)
    first = s4_withdraw(ctx, "A1", 5, key="wd-key-1")
    adv = expect_ok(first, 200, "withdraw A1")["advisory"]
    expect_fields(adv, {"advisory_id": "A1", "withdrawn_day": 5,
                        "amended_day": None, "severity": 75,
                        "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}]})
    expect_equal(ctx.summary()["day"], 5, "withdrawal raises highest accepted day")
    expect_equal(_exp_rows(ctx), [], "withdrawal closes open exposures now")
    e4 = _row_map(_exp_rows(ctx, as_of=4))
    expect_equal(sorted(e4), [("d1", "A1"), ("d2", "A1")],
                 "as_of before withdrawal still exposes")
    expect_equal(_exp_rows(ctx, as_of=5), [], "as_of at withdrawal has no exposure")
    s4 = ctx.get("/summary", token=ctx.ops, params={"as_of": 4})
    expect_fields(s4.json(), {"day": 4, "open_exposures": 2})
    # repeat exact replay via key, and second withdrawal with new key -> 409 withdrawn
    again = s4_withdraw(ctx, "A1", 5, key="wd-key-1")
    expect_equal((again.status, again.json()), (first.status, first.json()))
    expect_error(s4_withdraw(ctx, "A1", 5), 409, "withdrawn")
    expect_error(s4_withdraw(ctx, "A1", 6), 409, "withdrawn")
    expect_error(s4_amend(ctx, "A1", 6, severity=80), 409, "withdrawn")
    expect_error(s4_flag(ctx, "A1", 6), 409, "withdrawn")
    expect_error(s4_flag(ctx, "A1", 6, since=0), 409, "withdrawn")
    # stale_time before withdrawn state; missing key/body invalid before state
    expect_error(s4_amend(ctx, "A1", 4, severity=80), 409, "stale_time")
    expect_error(s4_withdraw(ctx, "A1", 4), 409, "stale_time")
    expect_error(s4_flag(ctx, "A1", 4), 409, "stale_time")
    expect_error(s4_amend(ctx, "A1", 6, severity=200), 422, "validation_failed")
    expect_error(s4_amend(ctx, "A1", 6, severity=80, key=None),
                 422, "validation_failed")
    # scans after withdrawal do not open exposures; as_of6 none
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=6), 200)
    expect_equal(_exp_rows(ctx, as_of=6), [], "withdrawn advisory never exposes")
    # withdrawn checked before already_exploited: flag then withdraw then flag
    _reset(ctx, _deps(("d1", "t1", 3, _all())))
    expect_status(ctx.release("libz", "1.0.0", day=0), 201)
    expect_status(s2_advisory(ctx, "A2", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    expect_status(s4_flag(ctx, "A2", 1), 200)
    expect_status(s4_withdraw(ctx, "A2", 2), 200)
    expect_error(s4_flag(ctx, "A2", 3), 409, "withdrawn",
                 "withdrawn before already_exploited")
    expect_error(s4_flag(ctx, "A2", 3, since=0), 409, "withdrawn",
                 "withdrawn before before_publication")
    expect_fields(ctx.advisory_get("A2"), {"exploited_day": 1, "withdrawn_day": 2})


# ============================================================ exploit since

@check("s4_exploits_since_validation_order_and_effects", "§Exploits found late")
def exploits_since(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all())))
    expect_status(ctx.release("libz", "1.0.0", day=0), 201)
    # advisory published day3
    expect_status(ctx.release("dummy", "1.0.0", day=3), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=3), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=3), 200)
    e = _row_map(_exp_rows(ctx))[("d1", "A")]
    expect_fields(e, {"opened_day": 3, "fix_by": 93, "exploited": False,
                      "accepted_until": None})
    bad = [
        ("since -1", {"day": 10, "since": -1}),
        ("since > day", {"day": 10, "since": 11}),
        ("since float", {"day": 10, "since": 5.0}),
        ("since string", {"day": 10, "since": "5"}),
        ("since bool", {"day": 10, "since": True}),
        ("since null", {"day": 10, "since": None}),
        ("extra field", {"day": 10, "since": 5, "x": 1}),
        ("missing day", {"since": 5}),
        ("day -1", {"day": -1}),
        ("malformed json", "{"), ("body list", "[]"),
    ]
    cases = []
    for label, payload in bad:
        if isinstance(payload, str):
            cases.append((label, lambda payload=payload: expect_error(
                ctx.post("/advisories/A/exploited", raw=payload, token=ctx.feed),
                422, "validation_failed", label)))
        else:
            cases.append((label, lambda payload=payload: expect_error(
                ctx.post("/advisories/A/exploited", payload, token=ctx.feed),
                422, "validation_failed", label)))
    cases.append(("missing key", lambda: expect_error(
        ctx.post("/advisories/A/exploited", {"day": 10}, token=ctx.feed, key=None),
        422, "validation_failed")))
    cases.append(("scanner 403", lambda: expect_error(
        s4_flag(ctx, "A", 10, token=ctx.scanner), 403, "forbidden")))
    cases.append(("unknown advisory 404", lambda: expect_error(
        s4_flag(ctx, "NOPE", 10, key=None), 404, "not_found")))
    # since before publication -> 409 before_publication
    cases.append(("since before publication", lambda: expect_error(
        s4_flag(ctx, "A", 10, since=2), 409, "before_publication")))
    run_cases(cases)
    # day still 3; flag at day10 with since5 succeeds
    first = s4_flag(ctx, "A", 10, since=5, key="since-key")
    adv = expect_ok(first, 200, "flag since")["advisory"]
    expect_fields(adv, {"advisory_id": "A", "exploited_day": 5,
                        "published_day": 3, "amended_day": None,
                        "withdrawn_day": None})
    expect_equal(ctx.summary()["day"], 10, "flag day raises highest accepted day")
    expect_fields(ctx.advisory_get("A"), {"exploited_day": 5})
    again = s4_flag(ctx, "A", 10, since=5, key="since-key")
    expect_equal((again.status, again.json()), (first.status, first.json()))
    expect_error(s4_flag(ctx, "A", 10, since=5), 409, "already_exploited")
    # already_exploited checked before before_publication
    expect_error(s4_flag(ctx, "A", 11, since=0), 409, "already_exploited",
                 "already_exploited before before_publication")
    expect_error(s4_flag(ctx, "A", 9), 409, "stale_time")
    # retroactive as_of weights: exploited iff exploited_day <= as_of
    for day, exploited, mult in ((2, False, 1), (3, False, 1), (4, False, 1),
                                 (5, True, 10), (7, True, 10), (10, True, 10)):
        if day < 3:
            # as_of before publication has no exposure
            expect_equal(_exp_rows(ctx, as_of=day), [],
                         f"as_of {day} before publication empty")
            continue
        row = _row_map(_exp_rows(ctx, as_of=day))[("d1", "A")]
        expect_fields(row, {"opened_day": 3, "exploited": exploited,
                            "fix_by": 93},
                      f"as_of {day} exploited from since")
    s5 = ctx.get("/summary", token=ctx.ops, params={"as_of": 5}).json()
    expect_fields(s5, {"day": 5, "exploited_open": 1, "risk": 3 * 50 * 10})
    s4 = ctx.get("/summary", token=ctx.ops, params={"as_of": 4}).json()
    expect_fields(s4, {"day": 4, "exploited_open": 0, "risk": 3 * 50})
    # known hides late flag accepted day10
    k5 = ctx.get("/exposures", token=ctx.ops,
                 params={"as_of": 5, "known": 9, "limit": 500})
    expect_status(k5, 200)
    expect_fields(_row_map(k5.json()["exposures"])[("d1", "A")],
                  {"exploited": False},
                  "known9 hides flag accepted day10")
    sk9 = ctx.get("/summary", token=ctx.ops, params={"as_of": 5, "known": 9})
    expect_status(sk9, 200)
    expect_fields(sk9.json(), {"day": 5, "exploited_open": 0, "risk": 3 * 50})
    k10 = ctx.get("/exposures", token=ctx.ops,
                  params={"as_of": 5, "known": 10, "limit": 500})
    expect_fields(_row_map(k10.json()["exposures"])[("d1", "A")],
                  {"exploited": True}, "known10 includes flag")
    # second fresh advisory: since == published allowed, and before_publication on new one
    _reset(ctx, _deps(("d1", "t1", 3, _all())))
    expect_status(ctx.release("libz", "1.0.0", day=0), 201)
    expect_status(s2_advisory(ctx, "B", None, "libz",
                              [{"introduced": None, "fixed": None}],
                              severity=20, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    expect_status(s4_flag(ctx, "B", 0, since=0), 200, "since 0 at published day0")
    expect_fields(ctx.advisory_get("B"), {"exploited_day": 0})


# ============================================================ late scans

@check("s4_late_scans_window_and_other_endpoints", "§Late scans window")
def late_scan_window(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all())))
    for v in ("1.0.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=2), 200)
    expect_status(ctx.release("dummy", "1.0.0", day=20), 201)  # highest = 20
    # window edges around highest 20
    expect_error(s2_scan(ctx, "d1", [(None, "libz", "1.2.0")], day=5), 409,
                 "stale_time", "scan 15 days below highest refused")
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.2.0")], day=6), 200,
                  "scan 14 days below highest accepted")
    expect_equal(ctx.deployment("d1")["last_scan_day"], 6,
                 "late scan raises last_scan_day")
    expect_equal(ctx.summary()["day"], 20, "late scan does not change highest day")
    # 15 days below new? highest still 20
    expect_error(s2_scan(ctx, "d1", [], day=5), 409, "stale_time")
    expect_status(s2_scan(ctx, "d1", [], day=20), 200)
    expect_status(s2_scan(ctx, "d1", [], day=21), 200, "future scan raises highest day")
    expect_equal(ctx.summary()["day"], 21)
    expect_status(s2_scan(ctx, "d1", [], day=7), 200, "21-7=14 accepted")
    expect_error(s2_scan(ctx, "d1", [], day=6), 409, "stale_time", "21-6=15 refused")
    # body/key/path order with bad day
    expect_error(s2_scan(ctx, "d1", [("plain", "libz", "bad")], day=0),
                 422, "validation_failed", "body invalid before stale scan")
    expect_error(ctx.api.post("/deployments/d1/scans", {"day": 0, "packages": []},
                              token=ctx.scanner, key=None),
                 422, "validation_failed", "missing key before stale scan")
    expect_error(ctx.api.post("/deployments/NOPE/scans", {"day": 0, "packages": []},
                              token=ctx.scanner, key=None),
                 404, "not_found", "unknown deployment path before stale scan")
    expect_error(ctx.api.post("/deployments/d1/scans", {"day": 0, "packages": []},
                              token=ctx.ops), 403, "forbidden")
    # every other request keeps strict day rule (day 6 < highest 21)
    expect_error(ctx.release("dummy", "2.0.0", day=6), 409, "stale_time")
    expect_error(s2_advisory(ctx, "B", None, "libz",
                             [{"introduced": None, "fixed": None}], day=6),
                 409, "stale_time")
    expect_error(ctx.change("d1", 6, criticality=4), 409, "stale_time")
    expect_error(ctx.plan(6, 1), 409, "stale_time")
    expect_error(s2_yank(ctx, None, "libz", "1.0.0", 6), 409, "stale_time")
    expect_error(s2_freeze(ctx, "d1", 6, 7, 6), 409, "stale_time")
    expect_error(s4_accept(ctx, "d1", "A", 30, 6), 409, "stale_time")
    expect_error(s4_amend(ctx, "A", 6, severity=60), 409, "stale_time")
    expect_error(s4_withdraw(ctx, "A", 6), 409, "stale_time")
    expect_error(ctx.rotate({"role": "feed", "token": "late-f"}, 6), 409,
                 "stale_time")


@check("s4_late_scans_rebuild_history_and_current", "§Late scans rebuild")
def late_scan_rebuild(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all())))
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=75, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=2), 200)
    expect_status(ctx.release("dummy", "1.0.0", day=10), 201)  # highest 10
    # regular scan day8 fixed version -> closes exposure from day8
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.2.0")], day=8), 200)
    expect_equal(_exp_rows(ctx), [], "fixed at day8 closes now")
    dep = ctx.deployment("d1")
    expect_fields(dep, {"packages": [{"ecosystem": "plain", "package": "libz",
                                      "version": "1.2.0"}], "last_scan_day": 8})
    # late scan day5 in-range version -> inserts between day2 and day8
    r_late = s2_scan(ctx, "d1", [(None, "libz", "1.1.0")], day=5)
    dep_resp = expect_ok(r_late, 200, "late scan day5")["deployment"]
    expect_fields(dep_resp, {
        "packages": [{"ecosystem": "plain", "package": "libz", "version": "1.2.0"}],
        "last_scan_day": 8}, "late-scan response is current deployment record")
    expect_equal(_exp_rows(ctx), [], "day8 still fixed now")
    expect_fields(_row_map(_exp_rows(ctx, as_of=7))[("d1", "A")],
                  {"version": "1.1.0", "opened_day": 2, "fix_by": 32},
                  "as_of7 reflects late scan version with original opened_day")
    expect_fields(_row_map(_exp_rows(ctx, as_of=2))[("d1", "A")],
                  {"version": "1.0.0", "opened_day": 2})
    expect_fields(ctx.deployment("d1", token=ctx.ops), {"last_scan_day": 8})
    d5 = ctx.get("/deployments/d1", token=ctx.ops, params={"as_of": 5})
    expect_fields(d5.json()["deployment"], {
        "packages": [{"ecosystem": "plain", "package": "libz", "version": "1.1.0"}],
        "last_scan_day": 5}, "deployment as_of 5 uses late scan day5")
    d7 = ctx.get("/deployments/d1", token=ctx.ops, params={"as_of": 7})
    expect_fields(d7.json()["deployment"], {
        "packages": [{"ecosystem": "plain", "package": "libz", "version": "1.1.0"}],
        "last_scan_day": 5})
    # late scan day4 fixed version -> splits episode: open day2, close day4, reopen day5
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.2.0")], day=4), 200)
    expect_true(("d1", "A") not in _row_map(_exp_rows(ctx, as_of=4)),
                "as_of4 closed by late fixed scan")
    expect_fields(_row_map(_exp_rows(ctx, as_of=3))[("d1", "A")],
                  {"opened_day": 2, "version": "1.0.0"},
                  "as_of3 before late fixed scan still open")
    e5 = _row_map(_exp_rows(ctx, as_of=5))[("d1", "A")]
    expect_fields(e5, {"opened_day": 5, "version": "1.1.0", "fix_by": 35},
                  "day5 reopens new episode with new opened_day/fix_by")
    e7 = _row_map(_exp_rows(ctx, as_of=7))[("d1", "A")]
    expect_fields(e7, {"opened_day": 5, "version": "1.1.0"},
                  "continuous in-range version changes keep opened_day")
    expect_equal(_exp_rows(ctx, as_of=8), [], "day8 closes")
    # late scan day9 after close day8 -> reopens now at day9
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.1.0")], day=9), 200)
    now = _row_map(_exp_rows(ctx))[("d1", "A")]
    expect_fields(now, {"opened_day": 9, "version": "1.1.0", "fix_by": 39},
                  "late scan after close reopens current exposure opened day9")
    expect_fields(ctx.deployment("d1"), {
        "packages": [{"ecosystem": "plain", "package": "libz", "version": "1.1.0"}],
        "last_scan_day": 9}, "current running from highest-day scan")
    # another scan same day10 (highest) old/new nested in-range keeps opened day9
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=10), 200)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.1.0")], day=10), 200)
    now = _row_map(_exp_rows(ctx))[("d1", "A")]
    expect_fields(now, {"opened_day": 9, "version": "1.1.0"},
                  "same-day scans stay within range; final version at day end")
    expect_fields(ctx.deployment("d1"), {"last_scan_day": 10})


# ============================================================ same-day moments

@check("s4_same_day_acceptance_order", "§Exposures over time / moments")
def same_day_moments(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 3, _all()),
                      ("d3", "t1", 3, _all()), ("d4", "t2", 3, _all()),
                      ("d5", "t1", 3, _all()), ("d6", "t2", 3, _all()),
                      ("d7", "t1", 3, _all()), ("d8", "t2", 3, _all())))
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_advisory(ctx, "B", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.1.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_advisory(ctx, "D", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.1.0"}],
                              severity=50, day=0), 201)
    # d1: exposure; day5 acceptance then scan closes same day; acceptance persists
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    # d2: exposure; day5 scan closes then acceptance -> 409 not_exposed
    expect_status(s2_scan(ctx, "d2", [(None, "libz", "1.0.0")], day=0), 200)
    # d3: runs 1.1.0; B fixed at 1.1.0 excludes -> no B exposure; amendment opens B
    expect_status(s2_scan(ctx, "d3", [(None, "libz", "1.1.0")], day=0), 200)
    # d4 same
    expect_status(s2_scan(ctx, "d4", [(None, "libz", "1.1.0")], day=0), 200)
    # d5,d6: exposure at day0 for withdrawal ordering
    expect_status(s2_scan(ctx, "d5", [(None, "libz", "1.0.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d6", [(None, "libz", "1.0.0")], day=0), 200)
    # d7,d8: run fixed 1.2.0 -> no exposure; late scan same day opens/acceptance order
    expect_status(s2_scan(ctx, "d7", [(None, "libz", "1.2.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d8", [(None, "libz", "1.2.0")], day=0), 200)
    expect_status(ctx.release("dummy", "1.0.0", day=5), 201)  # highest 5
    # d1: acceptance then scan closure same day
    expect_status(s4_accept(ctx, "d1", "A", 10, 5), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.2.0")], day=5), 200)
    expect_fields(ctx.deployment("d1"), {"last_scan_day": 5})
    # d2: scan closure then acceptance same day5 -> 409 not_exposed
    expect_status(s2_scan(ctx, "d2", [(None, "libz", "1.2.0")], day=5), 200)
    expect_error(s4_accept(ctx, "d2", "A", 10, 5), 409, "not_exposed")
    # d3: amend B ranges day5 to include 1.1.0, then accept day5 -> 201
    expect_status(s4_amend(ctx, "B", 5, ranges=[
        {"introduced": "1.0.0", "fixed": "1.2.0"}]), 200)
    expect_status(s4_accept(ctx, "d3", "B", 10, 5), 201)
    # d4: acceptance before amendment of D -> 409 not_exposed, then amend D -> 201
    expect_error(s4_accept(ctx, "d4", "D", 10, 5), 409, "not_exposed")
    expect_status(s4_amend(ctx, "D", 5, ranges=[
        {"introduced": "1.0.0", "fixed": "1.2.0"}]), 200)
    expect_status(s4_accept(ctx, "d4", "D", 10, 5), 201)  # now open, accepted
    # reopen d1 day6 within acceptance window -> accepted_until 10
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=6), 200)
    e = _row_map(_exp_rows(ctx))[("d1", "A")]
    expect_fields(e, {"opened_day": 6, "accepted_until": 10, "overdue": False})
    # day6 withdrawal vs acceptance ordering
    expect_status(ctx.release("dummy2", "1.0.0", day=6), 201)
    expect_status(s4_withdraw(ctx, "A", 6), 200)
    expect_error(s4_accept(ctx, "d5", "A", 10, 6), 409, "not_exposed",
                 "withdrawal before acceptance same day")
    # fresh advisory C for opposite order
    expect_status(s2_advisory(ctx, "C", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=6), 201)
    # d6/C: d6 still running 1.0.0 from day0 -> open C from day6
    expect_status(s4_accept(ctx, "d6", "C", 10, 6), 201)
    expect_status(s4_withdraw(ctx, "C", 6), 200)
    expect_equal(_row_map(_exp_rows(ctx)) .get(("d6", "C")), None,
                 "withdrawal closes after acceptance same day")
    # day8: new advisory E; acceptance before scan -> not_exposed; scan then accept 201
    expect_status(ctx.release("dummy3", "1.0.0", day=8), 201)
    expect_status(s2_advisory(ctx, "E", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=8), 201)
    expect_error(s4_accept(ctx, "d8", "E", 12, 8), 409, "not_exposed",
                 "no exposure before scan same day")
    expect_status(s2_scan(ctx, "d8", [(None, "libz", "1.0.0")], day=8), 200)
    expect_status(s4_accept(ctx, "d8", "E", 12, 8), 201,
                  "scan earlier same day opened exposure")
    expect_status(s2_scan(ctx, "d7", [(None, "libz", "1.0.0")], day=8), 200)
    expect_status(s4_accept(ctx, "d7", "E", 12, 8), 201,
                  "late scan same day opens exposure for acceptance")
    expect_fields(_row_map(_exp_rows(ctx))[("d7", "E")],
                  {"opened_day": 8, "accepted_until": 12})


# ============================================================ known / as_of prefix

@check("s4_known_prefix_snapshots_validation_and_filters", "§Reading what was known")
def known_prefix(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all()),
                      ("d3", "t1", 1, _all()), ("d4", "t1", 2, _all())))
    snaps = {}

    def capture(day):
        snap = {}
        for a in range(day + 1):
            e = ctx.get("/exposures", token=ctx.ops,
                        params={"as_of": a, "limit": 500})
            expect_status(e, 200, f"snapshot exposures day{day} as_of{a}")
            s = ctx.get("/summary", token=ctx.ops, params={"as_of": a})
            expect_status(s, 200, f"snapshot summary day{day} as_of{a}")
            snap[a] = (e.json(), s.json())
        snaps[day] = snap

    for v in ("1.0.0", "1.1.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    for aid, ranges, sev in [
        ("A", [{"introduced": "1.0.0", "fixed": "1.2.0"}], 75),
        ("B", [{"introduced": "1.0.0", "fixed": "1.2.0"}], 50),
        ("C", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 60),
    ]:
        expect_status(s2_advisory(ctx, aid, None, "libz", ranges, severity=sev,
                                  day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d2", [(None, "libz", "1.0.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d3", [(None, "libz", "1.2.0")], day=0), 200)
    capture(0)
    expect_status(ctx.release("dummy", "1.0.0", day=1), 201)
    capture(1)
    expect_status(s4_flag(ctx, "A", 2, since=0), 200)  # late exploit since0
    capture(2)
    expect_status(s4_accept(ctx, "d1", "A", 8, 3), 201)  # d1/A accepted day3..8
    expect_status(ctx.change("d1", 3, criticality=5), 200)
    capture(3)
    expect_status(s4_amend(ctx, "A", 4, ranges=[
        {"introduced": "1.1.0", "fixed": "1.2.0"}], severity=95), 200)
    capture(4)
    expect_status(s4_withdraw(ctx, "B", 5), 200)
    capture(5)
    expect_status(s4_accept(ctx, "d2", "C", 9, 6), 201)
    capture(6)
    expect_status(ctx.release("dummy", "2.0.0", day=7), 201)
    capture(7)
    expect_status(ctx.release("dummy", "3.0.0", day=8), 201)
    capture(8)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.1.0")], day=9), 200)
    capture(9)
    # day10: normal request raises highest to 10, then late scan with day3 (accepted day10)
    expect_status(ctx.release("dummy", "4.0.0", day=10), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.2.0")], day=3), 200)
    capture(10)
    expect_status(s4_amend(ctx, "C", 11, severity=95), 200)
    capture(11)
    expect_status(s4_withdraw(ctx, "C", 12), 200)
    capture(12)
    highest = 12
    expect_equal(ctx.summary()["day"], highest)

    cases = []
    # known=K prefix for every K/as_of<=K matches snapshots taken at end of K
    for k in range(highest + 1):
        def check_known(k=k):
            for a in range(k + 1):
                want_e, want_s = snaps[k][a]
                r = ctx.get("/exposures", token=ctx.ops,
                            params={"as_of": a, "known": k, "limit": 500})
                expect_status(r, 200, f"known{k} as_of{a} exposures")
                expect_equal(r.json(), want_e, f"known{k} as_of{a} exposures")
                r = ctx.get("/summary", token=ctx.ops,
                            params={"as_of": a, "known": k})
                expect_status(r, 200, f"known{k} as_of{a} summary")
                expect_equal(r.json(), want_s, f"known{k} as_of{a} summary")
        cases.append((f"known {k} prefix all as_of", check_known))

    # key semantic spot checks: known hides late flag, later amendment/withdrawal,
    # acceptance, and late scan accepted day10
    def spot_checks():
        # flag A accepted day2 since0 hidden by known1 as_of0/1
        e1 = _row_map(ctx.get("/exposures", token=ctx.ops,
                              params={"as_of": 0, "known": 1, "limit": 500}
                              ).json()["exposures"])
        expect_fields(e1[("d1", "A")], {"exploited": False})
        e2 = _row_map(ctx.get("/exposures", token=ctx.ops,
                              params={"as_of": 0, "known": 2, "limit": 500}
                              ).json()["exposures"])
        expect_fields(e2[("d1", "A")], {"exploited": True})
        # known3 as_of3 d1/A accepted_until 8 and criticality5
        e3a = _row_map(ctx.get("/exposures", token=ctx.ops,
                               params={"as_of": 3, "known": 3, "limit": 500}
                               ).json()["exposures"])
        expect_fields(e3a[("d1", "A")], {"accepted_until": 8, "overdue": False},
                      "known3 includes acceptance day3 from=3 until=8")
        s3 = ctx.get("/summary", token=ctx.ops,
                     params={"as_of": 3, "known": 3}).json()
        expect_fields(s3, {"day": 3, "open_exposures": 7, "risk": 4910,
                           "exploited_open": 2})
        # known4 as_of4: ranges amendment day4 included -> d1/A closed; B open
        e4 = _row_map(ctx.get("/exposures", token=ctx.ops,
                              params={"as_of": 4, "known": 4, "limit": 500}
                              ).json()["exposures"])
        expect_true(("d1", "A") not in e4, "known4 amendment closed d1/A at 4")
        expect_true(("d1", "B") in e4, "B open at known4 as_of4")
        # known5 as_of4: withdrawal day5 is in prefix but as_of4 < 5 -> B open;
        # known5 as_of5 -> B closed
        e5_4 = _row_map(ctx.get("/exposures", token=ctx.ops,
                                params={"as_of": 4, "known": 5, "limit": 500}
                                ).json()["exposures"])
        e5_5 = _row_map(ctx.get("/exposures", token=ctx.ops,
                                params={"as_of": 5, "known": 5, "limit": 500}
                                ).json()["exposures"])
        expect_true(("d1", "B") in e5_4,
                    "known5 as_of4 before withdrawal day5 still shows B")
        expect_true(("d1", "B") not in e5_5, "known5 as_of5 withdrawal closes B")
        # known2 as_of2 vs known2 prefix hides day3 acceptance/change (as_of2)
        s2k2 = ctx.get("/summary", token=ctx.ops,
                       params={"as_of": 2, "known": 2}).json()
        expect_fields(s2k2, {"day": 2, "open_exposures": 7})
        # known9 hides late scan day3 accepted day10; at as_of3 d1 version 1.0.0
        k9 = _row_map(ctx.get("/exposures", token=ctx.ops,
                              params={"as_of": 3, "known": 9, "limit": 500}
                              ).json()["exposures"])
        k10 = _row_map(ctx.get("/exposures", token=ctx.ops,
                               params={"as_of": 3, "known": 10, "limit": 500}
                               ).json()["exposures"])
        expect_fields(k9[("d1", "C")], {"version": "1.0.0"},
                      "known9 hides late scan accepted day10")
        expect_fields(k10[("d1", "C")], {"version": "1.2.0"},
                      "known10 includes late scan day3")
        expect_true(("d1", "A") not in k10,
                    "known10: late scan day3 fixed version excludes A at case of day3")
        # known > as_of uses severity at as_of, not severity at known:
        # A amended severity 75->95 on day4; known6 as_of3 must use 75 -> fix_by 30
        e6_3 = _row_map(ctx.get("/exposures", token=ctx.ops,
                                params={"as_of": 3, "known": 6, "limit": 500}
                                ).json()["exposures"])
        expect_fields(e6_3[("d1", "A")], {"fix_by": 30},
                      "known6 as_of3 uses severity 75 in force at as_of3")
        e6_4 = _row_map(ctx.get("/exposures", token=ctx.ops,
                                params={"as_of": 4, "known": 6, "limit": 500}
                                ).json()["exposures"])
        expect_true(("d1", "A") not in e6_4,
                    "known6 as_of4 includes ranges amendment day4 closing A")
        # deployment as_of as known now (not affected by known): late scan visible
        dep = ctx.get("/deployments/d1", token=ctx.ops, params={"as_of": 3}).json()
        expect_fields(dep["deployment"], {
            "packages": [{"ecosystem": "plain", "package": "libz",
                          "version": "1.2.0"}],
            "last_scan_day": 3}, "deployment as_of as known now includes late scan")
        # deployment GET ignores known/unknown query params; repeated as_of 422
        dep_known = ctx.get("/deployments/d1", token=ctx.ops,
                            params={"as_of": 3, "known": 0, "foo": "bar"})
        expect_status(dep_known, 200, "deployment ignores known/unknown params")
        expect_equal(dep_known.json()["deployment"], dep["deployment"])
        expect_error(ctx.api.get("/deployments/d1", token=ctx.ops,
                                 params=[("as_of", "3"), ("as_of", "4")]),
                     422, "validation_failed", "deployment repeated as_of")
    cases.append(("known spot checks", spot_checks))

    # validation and ordering
    def validation():
        for path in ("/exposures", "/summary"):
            expect_error(ctx.get(path, token=ctx.ops, params={"known": 5}),
                         422, "validation_failed", f"{path} known without as_of")
            for params, label in [
                ({"as_of": 5, "known": 4}, "known < as_of"),
                ({"as_of": 5, "known": 13}, "known > highest"),
                ({"as_of": 5, "known": "-1"}, "known negative"),
                ({"as_of": 5, "known": "abc"}, "known non-int"),
                ({"as_of": 5, "known": "5.0"}, "known float"),
                ({"as_of": 5, "known": ""}, "known empty"),
                ({"as_of": 5, "known": "+5"}, "known plus"),
                ({"as_of": 5, "known": "5 "}, "known space"),
                ({"as_of": 13, "known": 13}, "as_of > highest"),
            ]:
                expect_error(ctx.get(path, token=ctx.ops, params=params),
                             422, "validation_failed", f"{path} {label}")
            expect_error(ctx.api.get(path, token=ctx.ops,
                                     params=[("as_of", "5"), ("known", "5"),
                                             ("known", "6")]),
                         422, "validation_failed", f"{path} repeated known")
            for params in ({"as_of": 0, "known": 0}, {"as_of": 5, "known": 5},
                           {"as_of": 5, "known": 12},
                           {"as_of": 12, "known": 12}):
                expect_status(ctx.get(path, token=ctx.ops, params=params), 200)
        expect_error(ctx.get("/exposures", token=ctx.ops,
                             params={"as_of": 5, "known": 6,
                                     "ecosystem": "rust"}),
                     422, "validation_failed", "bad ecosystem with known")
        # known syntax before deployment_id state
        expect_error(ctx.get("/exposures", token=ctx.ops,
                             params={"as_of": 5, "known": 4,
                                     "deployment_id": "NOPE"}),
                     422, "validation_failed")
        expect_error(ctx.get("/exposures", token=ctx.ops,
                             params={"as_of": 5, "known": 5,
                                     "deployment_id": "NOPE"}),
                     404, "not_found")
        # filters with known
        k = 10
        a = 5
        want_e, want_s = snaps[k][a]
        for eco in ("plain", "wren"):
            r = ctx.get("/exposures", token=ctx.ops, params={
                "as_of": a, "known": k, "ecosystem": eco, "limit": 500})
            expect_status(r, 200)
            expect_equal(r.json()["exposures"],
                         [e for e in want_e["exposures"] if e["ecosystem"] == eco],
                         f"known filters ecosystem {eco}")
        for dep in ("d1", "d2", "d3", "d4"):
            r = ctx.get("/exposures", token=ctx.ops, params={
                "as_of": a, "known": k, "deployment_id": dep, "limit": 500})
            expect_status(r, 200)
            expect_equal(r.json()["exposures"],
                         [e for e in want_e["exposures"]
                          if e["deployment_id"] == dep])
        # pagination with known/as_of limit 2
        got, after = [], None
        while True:
            params = {"as_of": a, "known": k, "limit": 2}
            if after:
                params["after"] = after
            r = ctx.get("/exposures", token=ctx.ops, params=params)
            expect_status(r, 200)
            page = r.json()["exposures"]
            got.extend(page)
            if not r.json()["has_more"]:
                break
            after = f"{page[-1]['deployment_id']}/{page[-1]['advisory_id']}"
        expect_equal(got, want_e["exposures"], "known pagination walk")
        # team scoping with known
        for tok, owned in ((ctx.teams["t1"], {"d1", "d3", "d4"}),
                           (ctx.teams["t2"], {"d2"})):
            r = ctx.get("/exposures", token=tok, params={
                "as_of": a, "known": k, "limit": 500})
            expect_status(r, 200)
            expect_equal(r.json()["exposures"],
                         [e for e in want_e["exposures"]
                          if e["deployment_id"] in owned])
        expect_error(ctx.get("/exposures", token=ctx.teams["t1"], params={
            "as_of": a, "known": k, "deployment_id": "d2"}), 404, "not_found")
    cases.append(("validation/filters", validation))
    run_cases(cases)


# ============================================================ acceptances

@check("s4_acceptances_api_idempotency_and_effects", "§Accepted risk")
def acceptances_api(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all()),
                      ("d3", "t1", 3, _all())))
    for v in ("1.0.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=95, day=0), 201)
    expect_status(s2_advisory(ctx, "B", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_advisory(ctx, "W", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=20, day=0), 201)
    expect_status(s4_withdraw(ctx, "W", 0), 200)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d2", [(None, "libz", "1.0.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d3", [(None, "libz", "1.2.0")], day=0), 200)
    # validation/auth/state
    bad_bodies = [
        ("empty", {}),
        ("missing deployment", {"advisory_id": "A", "until": 10, "day": 5}),
        ("missing advisory", {"deployment_id": "d1", "until": 10, "day": 5}),
        ("missing until", {"deployment_id": "d1", "advisory_id": "A", "day": 5}),
        ("missing day", {"deployment_id": "d1", "advisory_id": "A", "until": 10}),
        ("extra field", {"deployment_id": "d1", "advisory_id": "A", "until": 10,
                         "day": 5, "x": 1}),
        ("until < day", {"deployment_id": "d1", "advisory_id": "A", "until": 4,
                         "day": 5}),
        ("until string", {"deployment_id": "d1", "advisory_id": "A",
                          "until": "10", "day": 5}),
        ("until float", {"deployment_id": "d1", "advisory_id": "A",
                         "until": 10.0, "day": 5}),
        ("until bool", {"deployment_id": "d1", "advisory_id": "A",
                        "until": True, "day": 5}),
        ("day -1", {"deployment_id": "d1", "advisory_id": "A", "until": 10,
                    "day": -1}),
        ("day string", {"deployment_id": "d1", "advisory_id": "A",
                        "until": 10, "day": "5"}),
        ("bad deployment id", {"deployment_id": "bad id", "advisory_id": "A",
                               "until": 10, "day": 5}),
        ("bad advisory id", {"deployment_id": "d1", "advisory_id": "bad id",
                             "until": 10, "day": 5}),
        ("body carries from", {"deployment_id": "d1", "advisory_id": "A",
                               "from": 5, "until": 10, "day": 5}),
    ]
    cases = []
    for label, body in bad_bodies:
        cases.append((label, lambda body=body, label=label: expect_error(
            ctx.post("/acceptances", body, token=ctx.ops), 422,
            "validation_failed", label)))
    cases += [
        ("malformed json", lambda: expect_error(
            ctx.post("/acceptances", raw="{", token=ctx.ops), 422,
            "validation_failed")),
        ("missing key", lambda: expect_error(
            ctx.api.post("/acceptances", {"deployment_id": "d1",
                                          "advisory_id": "A", "until": 10,
                                          "day": 5}, token=ctx.ops, key=None),
            422, "validation_failed")),
        ("feed 403", lambda: expect_error(
            s4_accept(ctx, "d1", "A", 10, 5, token=ctx.feed), 403, "forbidden")),
        ("scanner 403", lambda: expect_error(
            s4_accept(ctx, "d1", "A", 10, 5, token=ctx.scanner), 403, "forbidden")),
        ("team foreign 404", lambda: expect_error(
            s4_accept(ctx, "d2", "A", 10, 5, token=ctx.teams["t1"]),
            404, "not_found")),
        ("team unknown dep 404", lambda: expect_error(
            s4_accept(ctx, "NOPE", "A", 10, 5, token=ctx.teams["t1"]),
            404, "not_found")),
        ("ops unknown dep 404", lambda: expect_error(
            s4_accept(ctx, "NOPE", "A", 10, 5), 404, "not_found")),
        ("unknown advisory not_exposed", lambda: expect_error(
            s4_accept(ctx, "d1", "NOPE", 10, 5), 409, "not_exposed")),
        ("withdrawn advisory not_exposed", lambda: expect_error(
            s4_accept(ctx, "d1", "W", 10, 5), 409, "not_exposed")),
        ("no open exposure d3", lambda: expect_error(
            s4_accept(ctx, "d3", "A", 10, 5), 409, "not_exposed")),
        ("body before key/stale", lambda: expect_error(
            ctx.post("/acceptances", {}, token=ctx.ops, key=None),
            422, "validation_failed")),
    ]
    run_cases(cases)
    # team own accept 201; response shape; raises day; idempotency
    first = s4_accept(ctx, "d1", "A", 10, 5, token=ctx.teams["t1"],
                      key="acc-k1")
    acc = expect_ok(first, 201, "accept d1/A")["acceptance"]
    expect_fields(acc, {"deployment_id": "d1", "advisory_id": "A",
                        "from": 5, "until": 10})
    expect_equal(ctx.summary()["day"], 5, "acceptance raises highest accepted day")
    again = s4_accept(ctx, "d1", "A", 10, 5, token=ctx.teams["t1"], key="acc-k1")
    expect_equal((again.status, again.json()), (first.status, first.json()))
    expect_error(s4_accept(ctx, "d1", "A", 11, 5, token=ctx.teams["t1"], key="acc-k1"),
                 409, "idempotency_key_reuse")
    # stale_time before state checks
    expect_error(s4_accept(ctx, "NOPE", "NOPE", 10, 4), 409, "stale_time")
    expect_error(s4_accept(ctx, "d1", "A", 10, 4), 409, "stale_time")
    expect_error(s4_accept(ctx, "NOPE", "A", 10, 5), 404, "not_found")
    # ops accept d2/A until 20; overlapping d1/A until 15 day6
    expect_status(s4_accept(ctx, "d2", "A", 20, 5), 201)
    expect_status(s4_accept(ctx, "d1", "A", 15, 6, token=ctx.teams["t1"]), 201)
    # current day6: d1/A accepted_until 15 (max of 10 and 15); d2/A 20
    rows = _row_map(_exp_rows(ctx))
    expect_fields(rows[("d1", "A")], {"accepted_until": 15, "overdue": False,
                                      "fix_by": 7})
    expect_fields(rows[("d2", "A")], {"accepted_until": 20, "overdue": False,
                                      "fix_by": 7})
    expect_fields(rows[("d1", "B")], {"accepted_until": None, "overdue": False})
    # advance day8: without acceptance d1/d2 A would be overdue (fix_by7); accepted
    expect_status(ctx.release("dummy", "1.0.0", day=8), 201)
    rows = _row_map(_exp_rows(ctx))
    expect_fields(rows[("d1", "A")], {"accepted_until": 15, "overdue": False})
    expect_fields(rows[("d2", "A")], {"accepted_until": 20, "overdue": False})
    # expected summary at day8: accepted A weight 0; d1 B crit3*50=150;
    # d2 B crit5*50=250; risk 400, open 4, overdue 0, exploited 0
    expect_fields(ctx.summary(), {"day": 8, "open_exposures": 4, "overdue": 0,
                                  "exploited_open": 0, "risk": 400})
    # as_of coverage boundaries: as_of4 A unaccepted overdue true (fix_by7? 4<=7 no);
    # as_of8 accepted; as_of16 d1/A acceptance expired (until15) -> overdue true weight x5;
    # advance day16 via release dummy2 day16
    expect_status(ctx.release("dummy2", "1.0.0", day=16), 201)
    rows16 = _row_map(_exp_rows(ctx))
    expect_fields(rows16[("d1", "A")], {"accepted_until": None, "overdue": True})
    expect_fields(rows16[("d2", "A")], {"accepted_until": 20, "overdue": False})
    # as_of8 known now: acceptance covering8 still accepted in history
    row8 = _row_map(_exp_rows(ctx, as_of=8))
    expect_fields(row8[("d1", "A")], {"accepted_until": 15, "overdue": False})
    row16 = _row_map(_exp_rows(ctx, as_of=16))
    expect_fields(row16[("d1", "A")], {"accepted_until": None, "overdue": True})
    expect_status(ctx.release("dummy20", "1.0.0", day=20), 201)
    row20 = _row_map(_exp_rows(ctx, as_of=20))
    expect_fields(row20[("d1", "A")], {"accepted_until": None, "overdue": True})
    expect_fields(row20[("d2", "A")], {"accepted_until": 20, "overdue": False})
    # as_of21 d2 acceptance expired too
    expect_status(ctx.release("dummy3", "1.0.0", day=21), 201)
    row21 = _row_map(_exp_rows(ctx, as_of=21))
    expect_fields(row21[("d2", "A")], {"accepted_until": None, "overdue": True})
    # acceptance survives close/reopen within window
    _reset(ctx, _deps(("d1", "t1", 3, _all())))
    for v in ("1.0.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    expect_status(s4_accept(ctx, "d1", "A", 10, 5), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.2.0")], day=6), 200)
    expect_equal(_exp_rows(ctx), [], "closed at day6")
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=7), 200)
    e = _row_map(_exp_rows(ctx))[("d1", "A")]
    expect_fields(e, {"opened_day": 7, "accepted_until": 10, "overdue": False},
                  "reopened exposure within acceptance window is accepted")
    # acceptance for closed exposure refused
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.2.0")], day=8), 200)
    expect_error(s4_accept(ctx, "d1", "A", 12, 8), 409, "not_exposed")


@check("s4_acceptance_exploited_and_rule4_exclusion", "§Accepted risk/§Plans")
def acceptances_rules(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 3, _all())))
    for v in ("1.0.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=95, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    expect_status(s2_scan(ctx, "d2", [(None, "libz", "1.0.0")], day=0), 200)
    expect_status(s4_flag(ctx, "A", 0, since=0), 200)
    expect_status(ctx.release("dummy", "1.0.0", day=5), 201)
    expect_status(s4_accept(ctx, "d1", "A", 10, 5), 201)
    rows = _row_map(_exp_rows(ctx))
    expect_fields(rows[("d1", "A")], {"accepted_until": 10, "exploited": True,
                                      "overdue": False})
    expect_fields(rows[("d2", "A")], {"accepted_until": None, "exploited": True})
    # day5: fix_by7 not overdue; risk d1/A 0; d2/A crit3*95*10 = 2850
    expect_fields(ctx.summary(), {"day": 5, "open_exposures": 2, "overdue": 0,
                                  "exploited_open": 2, "risk": 2850})
    # day8: d2/A overdue x5 (fix_by7) & exploited x10 =14250; d1/A accepted 0
    expect_status(ctx.release("dummy2", "1.0.0", day=8), 201)
    rows = _row_map(_exp_rows(ctx))
    expect_fields(rows[("d1", "A")], {"overdue": False, "accepted_until": 10})
    expect_fields(rows[("d2", "A")], {"overdue": True})
    expect_fields(ctx.summary(), {"day": 8, "open_exposures": 2, "overdue": 1,
                                  "exploited_open": 2, "risk": 14250})
    # plan day8 (after acceptance from day5 until10): d1/A accepted on plan day8,
    # left off rule-4 list; d2/A unaccepted -> plan must upgrade d2 (slots 1)
    plan = ctx.ok_plan(8, 1)
    ups = plan["upgrades"]
    expect_true(any(u["deployment_id"] == "d2" and u["version"] == "1.2.0"
                    for u in ups),
                f"rule 4 still closes unaccepted d2 exposure: {ups}")
    expect_true(all(u["deployment_id"] == "d2" for u in ups),
                f"accepted d1 exposure left off ranking list: {ups}")
    # rule4 closure check with accepted d1 excluded: cost1=slots anyway; check
    rels = {("plain", "libz"): [
        {"version": "1.0.0", "requires": []}, {"version": "1.2.0", "requires": []}]}
    advs = {"A": {"ecosystem": "plain", "package": "libz",
                  "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}]}}
    run = {"d1": {("plain", "libz"): "1.0.0"}, "d2": {("plain", "libz"): "1.0.0"}}
    # day11: acceptance expired at10; both exposures unaccepted -> slots2 needs both
    expect_status(ctx.release("dummy3", "1.0.0", day=11), 201)
    plan11 = ctx.ok_plan(11, 2)
    got11 = sorted((u["deployment_id"], u["version"]) for u in plan11["upgrades"])
    expect_equal(got11, [("d1", "1.2.0"), ("d2", "1.2.0")],
                 "after acceptance expires both exposures closable/required")
    # slots1 day12: rule4 cost<1? plan cost must be 1; at least one upgraded
    # day12 plan slots0 cannot close (cost0 <0 false) allowed empty
    expect_equal(ctx.ok_plan(12, 0)["upgrades"], [],
                 "slots=0 plan empty even with unaccepted exposures")


# ============================================================ failed upgrades

@check("s4_failed_upgrade_keeps_old_running_until_scan", "§Upgrades that fail")
def failed_upgrades(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all())))
    for v in ("1.0.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    plan = ctx.ok_plan(0, 1)
    expect_equal([(u["package"], u["version"]) for u in plan["upgrades"]],
                 [("libz", "1.2.0")])
    # team fails to carry out: no scan; plan changed nothing
    expect_fields(ctx.deployment("d1"), {
        "packages": [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}],
        "last_scan_day": 0})
    expect_fields(_row_map(_exp_rows(ctx))[("d1", "A")], {"opened_day": 0,
                                                          "version": "1.0.0"})
    # plan day1 still sees open exposure and includes upgrade
    plan1 = ctx.ok_plan(1, 1)
    expect_equal([(u["deployment_id"], u["version"]) for u in plan1["upgrades"]],
                 [("d1", "1.2.0")])
    # scanner day2 reports still 1.0.0 (failed upgrade, no change)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=2), 200)
    expect_fields(_row_map(_exp_rows(ctx))[("d1", "A")], {"opened_day": 0,
                                                          "fix_by": 90})
    expect_fields(ctx.deployment("d1"), {"last_scan_day": 2,
                                         "packages": [{"ecosystem": "plain",
                                                       "package": "libz",
                                                       "version": "1.0.0"}]})
    # only scanner reporting 1.2.0 closes
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.2.0")], day=3), 200)
    expect_equal(_exp_rows(ctx), [])


# ============================================================ legacy import / export / restart

@check("s4_import_stage3_fixture_floor_replay_and_known", "§Upgrades stage-3 import")
def import_stage3(ctx: Ctx):
    doc = json.loads((FIX / "stage3_export.json").read_text())
    exp = json.loads((FIX / "stage3_expectations.json").read_text())
    ctx.reset()
    expect_status(ctx.release("libz", "9.0.0", day=0), 201)
    tampered = {**doc, "sha256": "0" * 64}
    drop = "data" if "data" in doc else sorted(doc)[0]
    truncated = {k: v for k, v in doc.items() if k != drop}
    for label, bad in (("tampered", tampered), ("truncated", truncated)):
        r = ctx.api.post("/_test/import", bad, token=None, key=None, limit=10.0,
                         timeout=20.0)
        expect_error(r, 422, "validation_failed", f"stage-3 import {label}")
        expect_fields(ctx.summary(), {"day": 0, "open_exposures": 0},
                      f"atomic after {label}")
        expect_error(ctx.release("libz", "9.0.0", day=0), 409, "already_released")
    r = ctx.api.post("/_test/import", doc, token=None, key=None, limit=10.0,
                     timeout=20.0)
    expect_status(r, 204, "stage-3 export import")
    active = exp["active_tokens"]
    ctx.feed, ctx.scanner, ctx.ops = active["feed"], active["scanner"], active["ops"]
    ctx.teams = {"t1": active["t1"], "t2": active["t2"]}
    expect_fields(ctx.summary(), exp["summary"], "summary after stage-3 import")
    want_rows = exp["exposures"]["exposures"] if isinstance(exp["exposures"], dict) \
        else exp["exposures"]
    rows = ctx.exposures(limit=500)["exposures"]
    expect_equal(len(rows), len(want_rows))
    for got, want in zip(rows, want_rows):
        expect_fields(got, {**want, "accepted_until": None},
                      "exposure after stage-3 import")
    for dep, want in exp["deployments"].items():
        expect_fields(ctx.deployment(dep), want, f"deployment {dep} restored")
    for aid, want in exp["advisories"].items():
        expect_fields(ctx.advisory_get(aid), {**want, "amended_day": None,
                                               "withdrawn_day": None},
                      f"advisory {aid} restored")
    # old tokens revoked; rotated work
    expect_error(ctx.get("/summary", token=exp["old_tokens"]["feed"]), 401,
                 "unauthenticated")
    expect_error(ctx.get("/deployments/d1", token=exp["old_tokens"]["t1"]), 401,
                 "unauthenticated")
    # cached old responses replay exact old shape
    for r in exp["replays"]:
        resp = ctx.api.post(r["path"], r["body"], token=r["caller_token"], key=r["key"])
        expect_equal((resp.status, resp.json()), (r["status"], r["json"]),
                     f"stage-3 cached replay {r['key']}")
    # Stage-3 legacy: known floor 5 and scan floor 5; as_of floor 0 (history restored)
    for path in ("/summary", "/exposures"):
        expect_error(ctx.get(path, token=ctx.ops,
                             params={"as_of": 5, "known": 4}),
                     422, "validation_failed", "known below stage-3 floor")
        expect_status(ctx.get(path, token=ctx.ops,
                              params={"as_of": 5, "known": 5}), 200)
        expect_status(ctx.get(path, token=ctx.ops,
                              params={"as_of": 4, "known": 5}), 200,
                      "known floor 5 may exceed as_of 4")
        expect_error(ctx.get(path, token=ctx.ops, params={"known": 5}),
                     422, "validation_failed")
        expect_error(ctx.get(path, token=ctx.ops,
                             params={"as_of": 5, "known": 6}),
                     422, "validation_failed")
    s4 = ctx.get("/summary", token=ctx.ops, params={"as_of": 4})
    expect_status(s4, 200, "stage-3 as_of floor is 0")
    expect_fields(s4.json(), {"day": 4, "open_exposures": 2,
                              "exploited_open": 1})
    s4k = ctx.get("/summary", token=ctx.ops, params={"as_of": 4, "known": 5})
    expect_status(s4k, 200)
    expect_fields(s4k.json(), {"day": 4, "open_exposures": 2})
    # legacy scan floor: scan day4 (< highest recorded day5) stale even within 14
    expect_error(s2_scan(ctx, "d1", [], day=4), 409, "stale_time",
                 "legacy scan before recorded highest day")
    d1_run = [("wren", "libz", "1.0.0"), ("wren", "app", "2.0.0")]
    expect_status(s2_scan(ctx, "d1", d1_run, day=5), 200,
                  "scan at legacy floor accepted")
    expect_status(s2_scan(ctx, "d3", [], day=6), 200, "scan day6 accepted")
    # plan day7 before advancing: freeze d2 day7..8 excludes d2; yank plain libz1.2.0
    plan = expect_ok(ctx.plan(7, 5), 201)["plan"]
    ups = plan["upgrades"]
    expect_true(len(ups) >= 1, "d1 has an upgrade on day7")
    expect_true(all(u["deployment_id"] == "d1" for u in ups),
                f"imported freeze excludes d2 on day7: {ups}")
    expect_true(all(not (u["ecosystem"] == "plain" and u["version"] == "1.2.0")
                    for u in ups), f"imported yank excludes plain libz 1.2.0: {ups}")
    expect_equal(sorted((u["ecosystem"], u["package"], u["version"]) for u in ups),
                 [("wren", "libz", "1.4.0")],
                 "plan closes d1 wren libz with app requirement satisfied")
    # advance to 10 and check floor persists for scan<5 and known/as_of
    expect_status(ctx.release("after", "1.0.0", day=10), 201)
    expect_error(s2_scan(ctx, "d1", [], day=4), 409, "stale_time",
                 "legacy scan floor persists as days advance")
    expect_status(s2_scan(ctx, "d3", [], day=6), 200, "late scan >= floor within 14")
    # known >= as_of and >= legacy floor
    expect_status(ctx.get("/summary", token=ctx.ops,
                          params={"as_of": 5, "known": 10}), 200)
    expect_error(ctx.get("/summary", token=ctx.ops,
                         params={"as_of": 5, "known": 4}), 422, "validation_failed")
    expect_status(ctx.get("/summary", token=ctx.ops,
                          params={"as_of": 4, "known": 10}), 200,
                  "stage-3 as_of floor 0 persists with known floor 5")
    # stage-4 re-export carries floors/history; import into reset keeps them
    doc4 = ctx.get("/_test/export", token=None).json()
    ctx.reset()
    r = ctx.api.post("/_test/import", doc4, token=None, key=None, limit=10.0,
                     timeout=20.0)
    expect_status(r, 204, "stage-4 re-import")
    ctx.feed, ctx.scanner, ctx.ops = active["feed"], active["scanner"], active["ops"]
    ctx.teams = {"t1": active["t1"], "t2": active["t2"]}
    expect_error(s2_scan(ctx, "d1", [], day=4), 409, "stale_time",
                 "legacy scan floor restored through stage-4 export")
    expect_status(ctx.get("/summary", token=ctx.ops,
                          params={"as_of": 4, "known": 10}), 200,
                  "stage-3 as_of floor 0 restored")
    expect_error(ctx.get("/summary", token=ctx.ops,
                         params={"as_of": 5, "known": 4}), 422,
                 "validation_failed", "known floor restored")
    expect_status(ctx.get("/summary", token=ctx.ops,
                          params={"as_of": 5, "known": 10}), 200)
    expect_equal(ctx.summary()["day"], 10, "highest day restored")
    # advance far past H+14: scan accepted iff day >= max(scan_floor=5, highest-14)
    expect_status(ctx.release("far", "1.0.0", day=30), 201)
    expect_error(s2_scan(ctx, "d3", [], day=15), 409, "stale_time",
                 "30-15=15 beyond late window despite floor 5")
    expect_status(s2_scan(ctx, "d3", [], day=16), 200,
                  "30-16=14 within late window and >= floor")
    expect_error(s2_scan(ctx, "d3", [], day=4), 409, "stale_time")
    expect_error(s2_scan(ctx, "d3", [], day=5), 409, "stale_time",
                 "floor 5 accepted by floor but 30-5=25 beyond late window")
    expect_equal(ctx.summary()["day"], 30,
                 "late accepted scan at floor/window does not raise highest")
    ctx.ok_release("far2", "1.0.0", day=30)
    # old-shape replays still exact after stage-4 re-export/import
    for r in exp["replays"]:
        resp = ctx.api.post(r["path"], r["body"], token=r["caller_token"], key=r["key"])
        expect_equal((resp.status, resp.json()), (r["status"], r["json"]),
                     f"stage-3 replay after re-export {r['key']}")
    expect_equal(ctx.summary()["day"], 30,
                 "highest day after far release is 30")
    # reset clears floors
    ctx.reset()
    expect_status(ctx.get("/summary", token=ctx.ops,
                          params={"as_of": 0, "known": 0}), 200)
    expect_error(ctx.get("/summary", token=ctx.ops,
                         params={"as_of": 1, "known": 1}), 422,
                 "validation_failed", "reset clears floor")


@check("s4_export_import_roundtrip_known_history", "§Upgrades/§13 stage-4 state")
def s4_roundtrip(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all())))
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=75, day=0), 201)
    expect_status(s2_advisory(ctx, "B", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=1), 200)
    expect_status(s2_scan(ctx, "d2", [(None, "libz", "1.0.0")], day=2), 200)
    snaps = {}
    # day3 flag A since0; amendment day4; acceptance day5; withdrawal B day6;
    # late scan accepted day8 with day3; change day8
    expect_status(s4_flag(ctx, "A", 3, since=0), 200)
    snaps["k3_a1"] = (
        ctx.get("/exposures", token=ctx.ops,
                params={"as_of": 1, "known": 3, "limit": 500}).json(),
        ctx.get("/summary", token=ctx.ops,
                params={"as_of": 1, "known": 3}).json())
    expect_status(s4_amend(ctx, "A", 4, severity=95), 200)
    expect_status(s4_accept(ctx, "d1", "A", 9, 5), 201)
    expect_status(s4_withdraw(ctx, "B", 6), 200)
    k = "s4-key-rel"
    rbody = {"package": "libq", "version": "1.0.0", "day": 6}
    first = ctx.api.post("/releases", rbody, token=ctx.feed, key=k)
    expect_status(first, 201)
    kref = "s4-key-ref"
    dbody = {"package": "libz", "version": "1.0.0", "day": 7}
    firstref = ctx.api.post("/releases", dbody, token=ctx.feed, key=kref)
    expect_error(firstref, 409, "already_released")
    expect_status(ctx.release("dummy", "1.0.0", day=8), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.1.0")], day=3), 200)
    expect_status(ctx.plan(8, 1), 201)
    snaps["k8_a3"] = (
        ctx.get("/exposures", token=ctx.ops,
                params={"as_of": 3, "known": 8, "limit": 500}).json(),
        ctx.get("/summary", token=ctx.ops,
                params={"as_of": 3, "known": 8}).json())
    snaps["now"] = (ctx.exposures(limit=500), ctx.summary())
    saved_deps = {d: ctx.deployment(d) for d in ("d1", "d2")}
    saved_adv = {a: ctx.advisory_get(a) for a in ("A", "B")}
    doc = ctx.get("/_test/export", token=None).json()
    alt = make_reset([{"team_id": "z1", "token": "z-tok"}],
                     [{"deployment_id": "zd", "team_id": "z1", "criticality": 2,
                       "windows": [0]}], feed="z-f", scanner="z-s", ops="z-o")
    ctx.reset(alt)
    ctx.ok_release("ghost", "9.9.9", day=0)
    # tamper before valid import
    bad = {**doc, "sha256": "0" * 64}
    expect_error(ctx.api.post("/_test/import", bad, token=None, key=None,
                              limit=10.0, timeout=20.0), 422,
                 "validation_failed", "tampered stage-4 doc")
    expect_fields(ctx.summary(), {"day": 0, "open_exposures": 0})
    r = ctx.api.post("/_test/import", doc, token=None, key=None, limit=10.0,
                     timeout=20.0)
    expect_status(r, 204, "stage-4 import")
    ctx.feed, ctx.scanner, ctx.ops = FEED, SCANNER, OPS
    ctx.teams = dict(TEAM_TOKENS)
    expect_equal(ctx.exposures(limit=500), snaps["now"][0], "current exposures restored")
    expect_fields(ctx.summary(), snaps["now"][1], "current summary restored")
    for dep, want in saved_deps.items():
        expect_fields(ctx.deployment(dep), want, f"deployment {dep} restored")
    for aid, want in saved_adv.items():
        expect_fields(ctx.advisory_get(aid), want, f"advisory {aid} restored")
    for key, (want_e, want_s) in snaps.items():
        if key == "now":
            continue
        known, a = (3, 1) if key == "k3_a1" else (8, 3)
        r = ctx.get("/exposures", token=ctx.ops,
                    params={"as_of": a, "known": known, "limit": 500})
        expect_status(r, 200)
        expect_equal(r.json(), want_e, f"{key} known exposures restored")
        r = ctx.get("/summary", token=ctx.ops,
                    params={"as_of": a, "known": known})
        expect_status(r, 200)
        expect_equal(r.json(), want_s, f"{key} known summary restored")
    # current as_of views restored
    for a in (1, 3, 6, 8):
        r = ctx.get("/exposures", token=ctx.ops,
                    params={"as_of": a, "limit": 500})
        expect_status(r, 200)
        r2 = ctx.get("/summary", token=ctx.ops, params={"as_of": a})
        expect_status(r2, 200)
    # cached replay/refusal exact after import
    again = ctx.api.post("/releases", rbody, token=ctx.feed, key=k)
    expect_equal((again.status, again.json()), (first.status, first.json()))
    againref = ctx.api.post("/releases", dbody, token=ctx.feed, key=kref)
    expect_equal((againref.status, againref.json()),
                 (firstref.status, firstref.json()))
    expect_error(ctx.api.post("/releases", {"package": "libz", "version": "9.0.0",
                                            "day": 8}, token=ctx.feed, key=k),
                 409, "idempotency_key_reuse")
    expect_error(ctx.plan(8, 1), 409, "already_planned")
    # continuing features after import: amendment/withdrawal/acceptance
    expect_error(s4_amend(ctx, "B", 8, severity=80), 409, "withdrawn")
    expect_error(s4_flag(ctx, "A", 8, since=0), 409, "already_exploited")
    expect_status(s4_accept(ctx, "d2", "A", 12, 8), 201)
    expect_fields(_row_map(_exp_rows(ctx))[("d2", "A")],
                  {"accepted_until": 12, "overdue": False})


@check("s4_restart_preserves_stage4_state_history", "§2 durability stage-4")
def s4_restart(ctx: Ctx):
    if not ctx.restart_cmd:
        raise CheckFailure("restart check requires --container or --restart-cmd")
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 5, _all())))
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=75, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=1), 200)
    expect_status(s4_flag(ctx, "A", 2, since=0), 200)
    snaps = {}
    snaps["k2_a1"] = (
        ctx.get("/exposures", token=ctx.ops,
                params={"as_of": 1, "known": 2, "limit": 500}).json(),
        ctx.get("/summary", token=ctx.ops,
                params={"as_of": 1, "known": 2}).json())
    expect_status(s4_amend(ctx, "A", 3, severity=95), 200)
    expect_status(s4_accept(ctx, "d1", "A", 8, 4), 201)
    expect_status(ctx.release("dummy", "1.0.0", day=6), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.1.0")], day=2), 200)
    snaps["k6_a2"] = (
        ctx.get("/exposures", token=ctx.ops,
                params={"as_of": 2, "known": 6, "limit": 500}).json(),
        ctx.get("/summary", token=ctx.ops,
                params={"as_of": 2, "known": 6}).json())
    key = "s4-restart-key"
    first = s4_accept(ctx, "d1", "A", 10, 6, key=key)
    expect_status(first, 201)
    saved_now = (ctx.exposures(limit=500), ctx.summary(),
                 {d: ctx.deployment(d) for d in ("d1", "d2")},
                 ctx.advisory_get("A"))
    ctx.restart()
    expect_equal(ctx.exposures(limit=500), saved_now[0], "exposures after restart")
    expect_fields(ctx.summary(), saved_now[1], "summary after restart")
    for d, want in saved_now[2].items():
        expect_fields(ctx.deployment(d), want)
    expect_fields(ctx.advisory_get("A"), saved_now[3])
    for key2, (want_e, want_s) in snaps.items():
        known, a = (2, 1) if key2 == "k2_a1" else (6, 2)
        r = ctx.get("/exposures", token=ctx.ops,
                    params={"as_of": a, "known": known, "limit": 500})
        expect_status(r, 200)
        expect_equal(r.json(), want_e, f"{key2} known exposures after restart")
        r = ctx.get("/summary", token=ctx.ops,
                    params={"as_of": a, "known": known})
        expect_status(r, 200)
        expect_equal(r.json(), want_s, f"{key2} known summary after restart")
    again = s4_accept(ctx, "d1", "A", 10, 6, key=key)
    expect_equal((again.status, again.json()), (first.status, first.json()),
                 "acceptance replay after restart")
    # late scan still works after restart (highest 6, day>= -8)
    expect_status(s2_scan(ctx, "d2", [(None, "libz", "1.0.0")], day=1), 200)
    expect_fields(_row_map(_exp_rows(ctx))[("d2", "A")],
                  {"opened_day": 1}, "late scan after restart")


@check("s4_dashboard_http_surface", "§Dashboard HTTP stage-4")
def dashboard_http(ctx: Ctx):
    _reset(ctx)
    r = ctx.get("/dashboard", token=None)
    expect_status(r, 200, "GET /dashboard")
    expect_true("text/html" in r.headers.get("content-type", "").lower()
                or "<html" in r.text.lower(), "dashboard served as HTML")
    expect_error(ctx.get("/dashboard/", token=None), 404, "not_found")


@check("s4_known_refused_high_day_and_acceptance_cut", "§Reading what was known prefix")
def known_cut_boundary(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all())))
    for v in ("1.0.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    expect_true(("d1", "A") in _row_map(_exp_rows(ctx)), "exposure open at day0")
    # refused request with high day 50 must not raise highest day nor cut known=0
    expect_error(ctx.release("libz", "1.0.0", day=50), 409, "already_released")
    expect_equal(ctx.summary()["day"], 0, "refused day50 does not raise highest")
    # late scan day0 accepted after refused request: included in known=0 prefix
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.2.0")], day=0), 200)
    e_k0 = _row_map(ctx.get("/exposures", token=ctx.ops,
                            params={"as_of": 0, "known": 0, "limit": 500}
                            ).json()["exposures"])
    expect_true(("d1", "A") not in e_k0,
                "known0 includes late scan accepted before any accepted day>0 request")
    expect_true(("d1", "A") not in _row_map(_exp_rows(ctx, as_of=0)),
                "current as_of0 closed by late scan")
    # accepted request day1 cuts the known=0 prefix; later late scan day0 hidden
    expect_status(ctx.release("newpkg", "1.0.0", day=1), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    e_k0b = _row_map(ctx.get("/exposures", token=ctx.ops,
                             params={"as_of": 0, "known": 0, "limit": 500}
                             ).json()["exposures"])
    expect_true(("d1", "A") not in e_k0b,
                "known0 prefix frozen before day1; later late scan hidden")
    # current as_of0 sees the second late scan (latest accepted moment day0)
    e_now0 = _row_map(_exp_rows(ctx, as_of=0))
    expect_true(("d1", "A") in e_now0,
                "current as_of0 includes late scan accepted on day1")
    # known1 includes both late scans (no accepted day>1 yet) -> open at as_of0
    e_k1 = _row_map(ctx.get("/exposures", token=ctx.ops,
                            params={"as_of": 0, "known": 1, "limit": 500}
                            ).json()["exposures"])
    expect_true(("d1", "A") in e_k1, "known1 includes late scans accepted so far")


@check("s4_legacy_floors_stage1_stage2_known_scan", "§Upgrades legacy floors")
def legacy_floors_s12(ctx: Ctx):
    for fixture, prefix in (("stage2", "s2"), ("stage1", "s1")):
        doc = json.loads((FIX / f"{fixture}_export.json").read_text())
        exp = json.loads((FIX / f"{fixture}_expectations.json").read_text())
        ctx.reset()
        r = ctx.api.post("/_test/import", doc, token=None, key=None, limit=10.0,
                         timeout=20.0)
        expect_status(r, 204, f"{fixture} import")
        active = exp["active_tokens"]
        ctx.feed, ctx.scanner, ctx.ops = active["feed"], active["scanner"], active["ops"]
        ctx.teams = {"t1": active["t1"], "t2": active["t2"]}
        # stage-1/2 legacy: as_of floor H=5, known floor H=5, scan floor H=5
        for path in ("/summary", "/exposures"):
            expect_error(ctx.get(path, token=ctx.ops, params={"as_of": 4}),
                         422, "validation_failed", f"{fixture} as_of floor")
            expect_error(ctx.get(path, token=ctx.ops,
                                 params={"as_of": 5, "known": 4}),
                         422, "validation_failed", f"{fixture} known floor")
            expect_error(ctx.get(path, token=ctx.ops,
                                 params={"as_of": 4, "known": 5}),
                         422, "validation_failed", f"{fixture} as_of<floor")
            expect_status(ctx.get(path, token=ctx.ops,
                                  params={"as_of": 5, "known": 5}), 200)
            expect_error(ctx.get(path, token=ctx.ops, params={"known": 5}),
                         422, "validation_failed")
        expect_error(s2_scan(ctx, "d1", [], day=4), 409, "stale_time",
                     f"{fixture} legacy scan before floor")
        expect_status(s2_scan(ctx, "d1", [], day=5), 200,
                      f"{fixture} scan at floor accepted")
        # advance to day6; floors persist
        expect_status(ctx.release("newx", "1.0.0", day=6), 201)
        expect_error(s2_scan(ctx, "d1", [], day=4), 409, "stale_time")
        expect_error(ctx.get("/summary", token=ctx.ops,
                             params={"as_of": 4, "known": 6}),
                     422, "validation_failed")
        expect_error(ctx.get("/summary", token=ctx.ops,
                             params={"as_of": 5, "known": 4}),
                     422, "validation_failed")
        expect_status(ctx.get("/summary", token=ctx.ops,
                              params={"as_of": 5, "known": 6}), 200)
        # new advisory read carries stage-4 fields
        if fixture == "stage1":
            expect_fields(ctx.advisory_get("A1"), {"amended_day": None,
                                                    "withdrawn_day": None})
        else:
            expect_fields(ctx.advisory_get("A1"), {"amended_day": None,
                                                    "withdrawn_day": None})


@check("s4_new_route_auth_and_idempotency", "§Amendments/§Accepted risk/§12")
def new_route_idempotency(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 3, _all())))
    for v in ("1.0.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    # missing/unknown token -> 401 on new routes
    for label, method, path, body in [
        ("amend", "POST", "/advisories/A/amendments", {"day": 0, "severity": 60}),
        ("withdraw", "POST", "/advisories/A/withdrawal", {"day": 0}),
        ("accept", "POST", "/acceptances", {"deployment_id": "d1",
                                            "advisory_id": "A", "until": 1,
                                            "day": 0}),
    ]:
        expect_error(ctx.api.post(path, body, token=None, key=None),
                     401, "unauthenticated", f"{label} missing token")
        expect_error(ctx.api.post(path, body, token="bogus", key=None),
                     401, "unauthenticated", f"{label} unknown token")
    # refusal caching: stale amendment and stale withdrawal under keys
    expect_status(ctx.release("dummy", "1.0.0", day=5), 201)
    kam = "amend-stale-key"
    abody = {"day": 4, "severity": 60}
    a1 = ctx.api.post("/advisories/A/amendments", abody, token=ctx.feed, key=kam)
    expect_error(a1, 409, "stale_time")
    a2 = ctx.api.post("/advisories/A/amendments", abody, token=ctx.feed, key=kam)
    expect_error(a2, 409, "stale_time")
    expect_equal(a2.json(), a1.json())
    expect_error(ctx.api.post("/advisories/A/amendments",
                              {"day": 5, "severity": 60}, token=ctx.feed, key=kam),
                 409, "idempotency_key_reuse")
    kwd = "withdraw-stale-key"
    wbody = {"day": 4}
    w1 = ctx.api.post("/advisories/A/withdrawal", wbody, token=ctx.feed, key=kwd)
    expect_error(w1, 409, "stale_time")
    w2 = ctx.api.post("/advisories/A/withdrawal", wbody, token=ctx.feed, key=kwd)
    expect_error(w2, 409, "stale_time")
    expect_equal(w2.json(), w1.json())
    # not_exposed refusal cached under key
    ka = "accept-notexposed-key"
    ab = {"deployment_id": "d2", "advisory_id": "A", "until": 10, "day": 5}
    x1 = ctx.api.post("/acceptances", ab, token=ctx.ops, key=ka)
    expect_error(x1, 409, "not_exposed")
    x2 = ctx.api.post("/acceptances", ab, token=ctx.ops, key=ka)
    expect_error(x2, 409, "not_exposed")
    expect_equal(x2.json(), x1.json())
    expect_error(ctx.api.post("/acceptances", {**ab, "until": 11},
                              token=ctx.ops, key=ka), 409, "idempotency_key_reuse")
    # amendment success replay after later withdrawal returns original response
    ksucc = "amend-succ-key"
    sbody = {"day": 5, "severity": 70}
    r1 = ctx.api.post("/advisories/A/amendments", sbody, token=ctx.feed, key=ksucc)
    expect_status(r1, 200)
    expect_status(s4_withdraw(ctx, "A", 6), 200)
    r2 = ctx.api.post("/advisories/A/amendments", sbody, token=ctx.feed, key=ksucc)
    expect_equal((r2.status, r2.json()), (r1.status, r1.json()),
                 "amendment replay returns original even after withdrawal")
    # keys scoped to caller and survive token rotation (feed)
    old_feed = ctx.feed
    ctx.ok_rotate({"role": "feed", "token": "s4-feed-rot"}, 6)
    expect_error(ctx.api.post("/advisories/A/amendments", sbody, token=old_feed,
                              key=ksucc), 401, "unauthenticated")
    r3 = ctx.api.post("/advisories/A/amendments", sbody, token=ctx.feed, key=ksucc)
    expect_equal((r3.status, r3.json()), (r1.status, r1.json()),
                 "feed key survives token rotation")
    # ops and feed same key string independent; new key works after rotation
    ks = s4_amend(ctx, "A", 6, severity=80, key="shared-key-new")
    # A withdrawn at day6 -> stale? day6 == highest6, state withdrawn -> 409 withdrawn
    expect_error(ks, 409, "withdrawn")
    # withdraw replay after day advances
    kws = "withdraw-succ-key"
    expect_status(ctx.release("newp", "1.0.0", day=7), 201)
    # A already withdrawn at6 cannot withdraw again; test success replay on fresh advisory B
    expect_status(s2_advisory(ctx, "B", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=7), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=7), 200)
    wfirst = s4_withdraw(ctx, "B", 7, key=kws)
    expect_status(wfirst, 200)
    expect_status(ctx.release("newp2", "1.0.0", day=9), 201)
    wagain = s4_withdraw(ctx, "B", 7, key=kws)
    expect_equal((wagain.status, wagain.json()),
                 (wfirst.status, wfirst.json()),
                 "withdrawal replay after day advance")
    # concurrent same-key acceptance executes once, all 201 identical
    from concurrent.futures import ThreadPoolExecutor
    from common import Api
    expect_status(ctx.release("newp3", "1.0.0", day=10), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=10), 200)
    # need A open: A withdrawn6; use B withdrawn7; create fresh C
    expect_status(s2_advisory(ctx, "C", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=10), 201)
    barrier = __import__("threading").Barrier(8)
    def worker(i):
        api = Api(ctx.base_url)
        try:
            barrier.wait(timeout=10)
            r = api.post("/acceptances", {"deployment_id": "d1", "advisory_id": "C",
                                          "until": 20, "day": 10}, token=ctx.ops,
                         key="conc-acc-key", limit=5.0, timeout=10.0)
            return (r.status, r.text)
        finally:
            api.close()
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(8)))
    expect_equal({s for s, _ in results}, {201},
                 f"concurrent same-key acceptances all 201: {results}")
    expect_equal(len({t for _, t in results}), 1,
                 "concurrent same-key acceptances identical body")


@check("s4_late_scan_with_advisory_timeline", "§Exposures over time/late scans")
def late_scan_advisory_timeline(ctx: Ctx):
    _reset(ctx, _deps(("d1", "t1", 3, _all()), ("d2", "t2", 3, _all())))
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(ctx.release("dummy", "1.0.0", day=5), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=75, day=5), 201)  # published day5
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=5), 200)
    # late scan day2 (before publication) with vulnerable version accepted day10:
    # opens at publication day5, not day2
    expect_status(ctx.release("dummy2", "1.0.0", day=10), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.1.0")], day=2), 200)
    e = _row_map(_exp_rows(ctx))[("d1", "A")]
    expect_fields(e, {"opened_day": 5, "version": "1.0.0"},
                  "publication day5 after day5 scan1.0; late scan day2 accepted later")
    # Wait: scan day5 1.0 accepted day5 earlier than late scan day2 accepted day10;
    # ordering by day: day2 1.1 accepted later (day2) comes before day5 1.0.
    # At publication day5, latest scan up to day5 is day5 1.0? moments up to day5:
    # late scan day2 (accepted day10) has day2 <= day5 and sorts before day5 scan1.0;
    # last moment <=5 is scan day5 1.0 -> version1.0.0, opened5. as_of4: publication
    # day5 not yet -> no exposure. Check as_of4 none, as_of5 opened5 version1.0.0.
    expect_equal(_exp_rows(ctx, as_of=4), [], "no exposure before publication")
    e5 = _row_map(_exp_rows(ctx, as_of=5))[("d1", "A")]
    expect_fields(e5, {"opened_day": 5, "version": "1.0.0"})
    # via-changing late scan: add requires app package; scan d2 with app+libz
    expect_status(s3_release(ctx, None, "app", "1.0.0", day=10,
                             requires=[req("libz", None, None)]), 201)
    expect_status(s2_advisory(ctx, "P", None, "libz",
                              [{"introduced": None, "fixed": None}],
                              severity=50, day=10), 201)
    expect_status(s2_scan(ctx, "d2", [(None, "libz", "1.0.0")], day=10), 200)
    # d2 has no exposure for A? A published5 range [1.0,1.2) includes1.0 -> d2 existed
    # scan day10 after publication => d2/A and d2/P open via ["libz"]
    expect_fields(_row_map(_exp_rows(ctx))[("d2", "A")], {"via": ["libz"]})
    # late scan day6 with app1.0+libz1.0 -> at day6..10 app requires libz -> via ["app"]
    expect_status(s2_scan(ctx, "d2", [(None, "app", "1.0.0"),
                                      (None, "libz", "1.0.0")], day=6), 200)
    # as_of7 shows via ["app"]; current day10 scan libz only latest scan day10 -> via ["libz"]
    expect_fields(_row_map(_exp_rows(ctx, as_of=7))[("d2", "A")],
                  {"via": ["app"]}, "late scan changes via at as_of7")
    expect_fields(_row_map(_exp_rows(ctx))[("d2", "A")],
                  {"via": ["libz"]}, "current running from latest day10 scan")
    # late scan before withdrawal creates closed historical episode;
    # late scan after withdrawal creates nothing
    expect_status(s4_withdraw(ctx, "P", 10), 200)
    e6 = _row_map(_exp_rows(ctx, as_of=6))
    expect_true(("d2", "P") not in e6,
                "P published day10 does not exist at as_of6")
    e10p = _row_map(_exp_rows(ctx, as_of=10))
    expect_true(("d2", "P") not in e10p,
                "P withdrawn same day10 exposes nothing at end day10")
    expect_equal([k for k in _row_map(_exp_rows(ctx)) if k[1] == "P"], [],
                 "current P withdrawn closes at day10")
    # A amendment history + late scan: amend A ranges day11 to exclude 1.0
    expect_status(ctx.release("dummy3", "1.0.0", day=11), 201)
    expect_status(s4_amend(ctx, "A", 11, ranges=[
        {"introduced": "1.1.0", "fixed": "1.2.0"}]), 200)
    # d1 running from scans <=11: day5 1.0 (as_of11 no late day2 1.1? late scan day2
    # accepted day10 sorts by day; at end day11 moments day5 1.0 -> outside new ranges)
    expect_true(("d1", "A") not in _row_map(_exp_rows(ctx)),
                "amended ranges day11 exclude running 1.0")
    e10 = _row_map(_exp_rows(ctx, as_of=10))[("d1", "A")]
    expect_fields(e10, {"version": "1.0.0", "opened_day": 5},
                  "as_of10 before amendment still open")
    # late scan day6 1.1 accepted day12 (within14) -> under amendment day11 ranges
    # [1.1,1.2), running1.1 from day6 until day5? order day2 1.1, day5 1.0, day6 1.1;
    # at day11 end running1.1 inside amended ranges -> new exposure opened11 (prior
    # closed at amendment moment day11? running at day11 was scan day5 1.0, outside new
    # ranges closes; then no later scan <=11, so none at as_of11; late scan day6 puts
    # running1.1 from day6, so at day11 amendment keeps it open from day5/6?)
    expect_status(ctx.release("dummy4", "1.0.0", day=12), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.1.0")], day=6), 200)
    # Build clean check of rebuilt amended history: as_of7 sees day6 scan1.1 inside
    # old ranges [1.0,1.2) and new ranges [1.1,1.2) -> opened_day5? old episode opened5
    # version at day7 1.1; day11 amendment ranges still contains1.1 -> stays open.
    e7 = _row_map(_exp_rows(ctx, as_of=7))[("d1", "A")]
    expect_fields(e7, {"version": "1.1.0", "opened_day": 5})
    e12 = _row_map(_exp_rows(ctx, as_of=12))[("d1", "A")]
    expect_fields(e12, {"version": "1.1.0", "opened_day": 5},
                  "late scan in-range under amended ranges keeps episode")
    # withdrawal of A day13 creates closed historical: as_of12 open, current none
    expect_status(ctx.release("dummy5", "1.0.0", day=13), 201)
    expect_status(s4_withdraw(ctx, "A", 13), 200)
    expect_equal(_exp_rows(ctx), [], "current none after withdrawal")
    expect_true(("d1", "A") in _row_map(_exp_rows(ctx, as_of=12)),
                "as_of before withdrawal still open")
    expect_equal(_exp_rows(ctx, as_of=13), [], "as_of at withdrawal closed")


@check("s4_known_cuts_plan_token_yank_freeze", "§Reading what was known cuts")
def known_cuts(ctx: Ctx):
    def run_cut(kind):
        _reset(ctx, _deps(("d1", "t1", 3, _all())))
        for v in ("1.0.0", "1.2.0"):
            expect_status(ctx.release("libz", v, day=0), 201)
        expect_status(s2_advisory(ctx, "A", None, "libz",
                                  [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                                  severity=50, day=0), 201)
        expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
        if kind == "plan":
            expect_status(ctx.plan(1, 0), 201)
        elif kind == "token":
            expect_status(ctx.rotate({"role": "feed", "token": "cut-feed"}, 1), 200)
        elif kind == "yank":
            expect_status(s2_yank(ctx, None, "libz", "1.2.0", 1), 200)
        else:
            expect_status(s2_freeze(ctx, "d1", 10, 12, 1), 201)
        # late scan day0 accepted on day1 after the accepted day1 cut
        expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.2.0")], day=0), 200)
        expect_equal(_exp_rows(ctx, as_of=0), [],
                     f"{kind}: current as_of0 closed by late scan")
        e_k0 = _row_map(ctx.get("/exposures", token=ctx.ops,
                                params={"as_of": 0, "known": 0, "limit": 500}
                                ).json()["exposures"])
        expect_true(("d1", "A") in e_k0,
                    f"{kind} accepted day1 cuts known0; late scan hidden")
    run_cases([(k, lambda k=k: run_cut(k)) for k in ("plan", "token", "yank", "freeze")])


@check("s4_acceptance_plan_corners", "§Accepted risk/§Plans corners")
def acceptance_plan_corners(ctx: Ctx):
    # until == day valid; only accepted exposure -> empty plan with free slots
    _reset(ctx, _deps(("d1", "t1", 3, _all())))
    for v in ("1.0.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    acc = expect_ok(s4_accept(ctx, "d1", "A", 5, 5), 201)
    expect_fields(acc, {"acceptance": {"deployment_id": "d1",
                                       "advisory_id": "A", "from": 5,
                                       "until": 5}})
    e = _row_map(_exp_rows(ctx))[("d1", "A")]
    expect_fields(e, {"accepted_until": 5, "overdue": False})
    # plan day5 (until==plan_day) with free slots: all open exposures accepted -> empty
    plan = ctx.ok_plan(5, 10)
    expect_equal(plan["upgrades"], [],
                 "accepted-on-plan-day exposure excluded from ranking/rule 4")
    # advance day6 (acceptance expired): plan day6 must upgrade
    expect_status(ctx.release("dummy", "1.0.0", day=6), 201)
    plan6 = ctx.ok_plan(6, 10)
    expect_equal([(u["deployment_id"], u["version"]) for u in plan6["upgrades"]],
                 [("d1", "1.2.0")], "expired acceptance no longer excludes")
    # plan-before-acceptance same day stored unchanged
    _reset(ctx, _deps(("d1", "t1", 3, _all())))
    for v in ("1.0.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    kp = "plan-before-accept"
    p1 = ctx.api.post("/plans", {"day": 1, "slots": 1}, token=ctx.ops, key=kp)
    expect_status(p1, 201)
    expect_equal(len(p1.json()["plan"]["upgrades"]), 1)
    expect_status(s4_accept(ctx, "d1", "A", 10, 1), 201)
    p2 = ctx.api.post("/plans", {"day": 1, "slots": 1}, token=ctx.ops, key=kp)
    expect_equal((p2.status, p2.json()), (p1.status, p1.json()),
                 "plan stored response unchanged by later acceptance")
    # plan day>highest accepted with until between: accept from1 until10; plan day8
    # covers accepted; plan day11 expired
    plan8 = ctx.ok_plan(8, 2)
    expect_equal(plan8["upgrades"], [], "plan day8 covered by acceptance until10")
    expect_status(ctx.release("dummy2", "1.0.0", day=11), 201)
    plan11 = ctx.ok_plan(11, 2)
    expect_equal(len(plan11["upgrades"]), 1, "plan day11 after until upgraded")


@check("s4_export_concurrent_with_stage4_writes", "§1/§13 concurrent export")
def export_concurrent_stage4(ctx: Ctx):
    import threading
    from common import Api
    _reset(ctx, _deps(("d1", "t1", 3, _all())))
    for v in ("1.0.0", "1.2.0"):
        expect_status(ctx.release("libz", v, day=0), 201)
    expect_status(s2_advisory(ctx, "A", None, "libz",
                              [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                              severity=50, day=0), 201)
    expect_status(s2_scan(ctx, "d1", [(None, "libz", "1.0.0")], day=0), 200)
    stop = threading.Event()
    stats = {"amend": 0, "accept": 0, "err": 0}
    docs = []
    lock = threading.Lock()

    def writer_amend():
        a = Api(ctx.base_url)
        try:
            n = 0
            while not stop.is_set():
                r = a.post("/advisories/A/amendments",
                           {"day": 0, "severity": 50 + (n % 40)},
                           token=ctx.feed, key=f"ca-am-{n}", limit=5.0, timeout=10.0)
                if r.status == 200:
                    stats["amend"] += 1
                else:
                    stats["err"] += 1
                n += 1
        finally:
            a.close()

    def writer_accept():
        a = Api(ctx.base_url)
        try:
            n = 0
            while not stop.is_set():
                r = a.post("/acceptances", {"deployment_id": "d1",
                                            "advisory_id": "A", "until": 1000 + n,
                                            "day": 0}, token=ctx.ops,
                           key=f"ca-acc-{n}", limit=5.0, timeout=10.0)
                if r.status == 201:
                    stats["accept"] += 1
                else:
                    stats["err"] += 1
                n += 1
        finally:
            a.close()

    def exporter():
        a = Api(ctx.base_url)
        local = []
        try:
            for _ in range(25):
                r = a.get("/_test/export", token=None, limit=10.0, timeout=15.0)
                local.append((r.status, r.text))
        finally:
            a.close()
        with lock:
            docs.extend(local)

    wt = [threading.Thread(target=writer_amend, daemon=True),
          threading.Thread(target=writer_accept, daemon=True)]
    for t in wt:
        t.start()
    import time as _t
    _t.sleep(0.05)
    et = [threading.Thread(target=exporter) for _ in range(4)]
    for t in et:
        t.start()
    for t in et:
        t.join(timeout=60)
    stop.set()
    for t in wt:
        t.join(timeout=10)
    expect_true(stats["amend"] > 0 and stats["accept"] > 0,
                f"writers made accepted progress: {stats}")
    failures = []
    for idx, (status, text) in enumerate(docs):
        if status != 200:
            failures.append((idx, status, text[:100]))
            continue
        r = ctx.api.post("/_test/import", None, token=None, key=None, raw=text,
                         limit=10.0, timeout=20.0)
        if r.status != 204:
            failures.append((idx, r.status, r.text[:140]))
    expect_true(len(docs) == 100, f"collected {len(docs)} exports")
    expect_true(not failures,
                f"{len(failures)}/{len(docs)} exports failed import: {failures[:4]}")
