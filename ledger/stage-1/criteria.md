# Work unit: stage-1 (Exposure — what runs, what is exposed, what to patch)

Opened: 2026-12-20T16:39:00Z

Acceptance criteria, taken only from the dispatch (`band-message e550b3fa`) and
`/Users/safwaan/dark-factory/starfield-buildathon-2026/challenges/exposure/spec/stage-1.md`:

## Delivery and factory requirements

1. `stage-1/` in `/Users/safwaan/dark-factory/band-work/result` holds a complete, buildable
   service on its own: source, its own `Dockerfile`, and a `RUN.md` with a command that builds
   and starts it without manual setup. No `.git` directory inside the stage folder.
2. The image is started with `-e PORT=<port>` and a port mapping; the service listens on that
   port (bound so a mapped port is reachable), is ready (`GET /health` returns `200`) within
   60 s, and serves within the resource limits: 2 vCPU, 3 GiB memory, 1 s per request
   (10 s for `POST /_test/reset` and `POST /_test/import`).
3. Runtime networking has no outbound access; all dependencies are installed at image build.
   The service handles data volume up to 20 teams, 300 deployments, 100 packages, 3,000
   releases, 600 advisories, 30 packages per deployment and 180 days, and up to 50 concurrent
   requests in flight.
4. State survives a restart of the container, including one that gives the process no chance
   to shut down: every response the service has sent stays true after it. Disk persists across
   restarts.
5. Stage-1 is built only from the stage-1 spec; no later-stage spec or material is opened or
   implemented before stage-1 is frozen, and `stage-1/` is never changed once the stage-2 spec
   is opened.
6. Final check of the stage is run (one check at a time) with
   `.venv/bin/python -m harness run --track exposure --repo /Users/safwaan/dark-factory/band-work/result --stage 1 --out /Users/safwaan/dark-factory/band-work/checks/exposure-s1-<NN> --mode isolated`
   into a new `--out` folder and reports `claimed stage: 1` on the shipped checks.
7. `@verifier` reports PASS on the committed revision and `@critic` answers CLEAR or every open
   BLOCKER is fixed (fix rounds capped at 3); verdict is recorded in
   `ledger/stage-1/verdict.md`, the revision frozen, and `ledger/run-log.md` kept current.

## Stage-1 spec requirements

### §1 Scope — rules that hold for all operations, including concurrent requests and retries

8. What a deployment runs is what its latest scan reported. Nothing else changes it.
9. A deployment is exposed to an advisory exactly while it runs the advisory's package at a
   version inside one of the advisory's ranges.
10. A plan upgrades only deployments whose windows include the plan's day, only packages the
    deployment runs, and only to a released version newer than the one it runs. A plan makes at
    most `slots` upgrades and at most one per deployment and package.
11. A plan makes fewer than `slots` upgrades only when no further upgrade allowed by rule 10
    would close an open exposure.
12. An exposure's fix-by day is set when the exposure opens and never changes.
13. Days are integers and all arithmetic is exact; days come from requests, never the clock.

### §2 Delivery and §3 Days, versions, ranges, names

14. Days: every request that changes state carries `day`, an integer 0 or more. A request
    whose `day` is lower than the highest `day` the service has accepted is refused with
    `409 stale_time`, changing nothing. The highest accepted `day` rises only with a `200` or
    `201` response. Day `d` is in a deployment's windows when `d mod 7` is one of its
    `windows`.
15. Versions are `MAJOR.MINOR.PATCH`, three non-negative integers of at most 9 digits each
    separated by dots, no leading zero (`0` allowed), nothing else; they compare numerically
    component by component (`1.10.0` newer than `1.9.0`). Any other text where a version is
    expected is `422 validation_failed`.
16. Ranges are `{"introduced": <version or null>, "fixed": <version or null>}`. A version `v`
    is inside when `introduced` is null or `v >= introduced`, and `fixed` is null or
    `v < fixed`. When both are versions, `introduced` is older than `fixed`.
17. Package names match `^[a-z0-9][a-z0-9-]{0,63}$`; ids (`team_id`, `deployment_id`,
    `advisory_id`) match `^[A-Za-z0-9_.:-]{1,64}$`. Names/ids order by string comparison,
    character by character.

### §4 Runtime contract and error handling

18. `GET /health` returns `200` once ready.
19. Errors are `{"error": {"code": "<code>", "message": "<text>"}}` with the status given.
    Malformed body, missing field, wrong type or out-of-range value is `422 validation_failed`.
    Any field not named for its object/body is `422 validation_failed`. Unknown id in a path
    is `404 not_found`.
20. Request checks run in this order and the first failure is the response: token, what the
    caller may do, ids in the path, body, a repeated key (§12), `stale_time` (§3), then the
    state the request needs.
21. `POST /_test/reset` replaces all state with the given body and returns `204`; an invalid
    body is `422 validation_failed` and changes nothing. Body: `teams` (`team_id`, `token`),
    `deployments` (`deployment_id`, `team_id`, `criticality` 1..5, `windows` non-empty list of
    distinct integers 0..6), `feed_token`, `scanner_token`, `ops_token`. Ids and tokens are
    unique non-empty strings; every deployment's `team_id` is a listed team. After reset the
    highest accepted day is 0 with no releases, advisories, scans or plans.

### §5 Callers

22. Every endpoint except `/health` and `/_test/` requires `Authorization: Bearer <token>`.
    Missing/unknown token is `401 unauthenticated`; known token not allowed is
    `403 forbidden`. Another team's deployment is `404 not_found` to a team, not `403`.
23. Permissions: feed publishes releases/advisories and flags exploited; scanner reports
    scans; team reads its own deployments and their exposures; ops asks for plans, changes
    deployments, gives new tokens, reads every deployment, exposure and advisory, and the
    summary.
24. `POST /tokens` (ops): body names exactly one of `role`, `feed` or `scanner`, and `team_id`,
    plus `day`; anything else is `422 validation_failed`. Unknown team is `404 not_found`.
    Returns `200 {"token": {"team_id": "t1", "day": 12}}` and does not repeat the token. Any
    token any caller holds or has held is `409 token_taken`. The old token becomes unknown
    and the new one acts as that caller. Keys are scoped to the caller, not the token.

### §6 Releases and §7 Advisories

25. `POST /releases` (feed): body `package`, `version`, `day`; returns
    `201 {"release": {"package": ..., "version": ..., "day": ...}}`. A package exists once it
    has a release; releasing an already-released package+version is `409 already_released`.
26. `POST /advisories` (feed): body `advisory_id`, `package`, `ranges` (1 to 10), `severity`
    integer 0..100, `likelihood` integer 0..1000, `day`. The package need not have a release.
    Known `advisory_id` is `409 already_exists`. Returns `201` with the advisory including
    `published_day` and `exploited_day: null`.
27. `POST /advisories/{advisory_id}/exploited` (feed): body `day`; returns `200` with the
    advisory including `exploited_day`; already flagged is `409 already_exploited`.
    `GET /advisories/{advisory_id}` (ops) returns `{"advisory": {...}}`; unknown id `404`.

### §8 Deployments and scans

28. `POST /deployments/{deployment_id}/scans` (scanner): body `day`, `packages` (list of
    `{package, version}`) that replaces everything the deployment runs; empty list means it
    runs nothing. A package listed twice is `422 validation_failed`; an unreleased
    package+version is `409 unknown_release`. Returns `200 {"deployment": {...}}`.
29. `GET /deployments/{deployment_id}` (own team, ops) returns `{"deployment": {"deployment_id",
    "team_id", "criticality", "windows", "packages": [... in package order],
    "last_scan_day": <int or null>}}`.
30. `POST /deployments/{deployment_id}/changes` (ops): body carries `day` and at least one of
    `criticality` and `windows` (each as in §4). From the change's `day` on the deployment has
    the new values in its record, its weights (§11), and plans asked after the change (§10);
    a change does not move the fix-by day of an already-open exposure. Returns
    `200 {"deployment": {...}}`.

### §9 Exposures

31. An exposure is one deployment exposed to one advisory; it opens on the day exposure starts
    (through a scan or advisory publication) and closes on the day it stops holding. A closed
    exposure that holds again is a new exposure.
32. Exposure object: `deployment_id`, `advisory_id`, `package`, `version` (version the
    deployment runs), `opened_day`, `fix_by` = opened_day + 7 (severity >= 90), + 30 (70..89),
    + 90 (40..69), + 180 (< 40), `exploited` (true once advisory has `exploited_day`),
    `overdue` (true when highest accepted day > fix_by).
33. `GET /exposures` returns `{"exposures": [...], "has_more": bool}`: open exposures in
    `deployment_id` order then `advisory_id`; a team sees only its own, ops sees all. Optional
    query params: `deployment_id` (only that deployment's; unknown or another team's is
    `404 not_found`), `limit` (1..500, default 100, else `422`), `after`
    (`<deployment_id>/<advisory_id>`, continue with exposures sorting after it; not two ids
    joined by `/` is `422`).

### §10 Plans

34. `POST /plans` (ops): body `day`, `slots` integer 0..1000. Returns
    `201 {"plan": {"day", "slots", "upgrades": [{"deployment_id", "package", "version"}]}}`.
    Follows rules 10 and 11. One plan per day: a day that already has a plan is
    `409 already_planned`. An upgrade closes an exposure when the advisory's ranges do not
    contain the upgrade's version. A plan changes nothing a deployment runs.

### §11 Risk and the quarter's loss

35. An open exposure's weight on day `d` is `criticality × severity × (10 if exploited_day <= d
    else 1) × (5 if d > fix_by else 1)` with the deployment's criticality on day `d`.
36. `GET /summary` (ops) returns the fleet as of the highest accepted day:
    `{"day", "open_exposures", "overdue", "exploited_open", "risk"}`, where `exploited_open`
    counts open exposures whose `exploited` is true and `risk` is the sum of weights of open
    exposures on that day.
37. Quarter's loss is the sum over its days of the weights of exposures that hold once that
    day's plan has been carried out. The service's planner should not do worse than the §14
    starting policy and should aim to lower the quarter loss (it is the Exposure score).

### §12 Retries

38. `POST /releases`, `POST /advisories`, `POST /advisories/{id}/exploited`,
    `POST /deployments/{id}/scans`, `POST /deployments/{id}/changes`, `POST /tokens` and
    `POST /plans` require an `Idempotency-Key` header of 1..200 characters; missing or invalid
    is `422 validation_failed`.
39. Keys are scoped to the caller, not to its token (a caller keeps keys after a new token).
40. Repeating a request with the same key and same body (same path) returns the first response
    again, status and body, changing nothing — including a first response that was a refusal.
    Same key with a different body or a different path is `409 idempotency_key_reuse`. A
    repeat is recognised before the `stale_time` check; repeats work after container restart.

### §13 State transfer

41. `GET /_test/export` returns a JSON document from which `POST /_test/import` restores the
    service: teams, deployments, tokens of the reset, every release, advisory, scan, change,
    new token, exposure and plan, the highest accepted day, and the completed responses of §12.
    Successful import returns `204`; after import the service behaves as the exporting one
    would have. Importing a document the service did not produce is `422 validation_failed`
    and changes nothing.

### §14 Starting policy

42. The §14 starting policy is a baseline, not a requirement: rank open exposures on
    windowed deployments by weight on that day (ties: lower `deployment_id`, then lower
    `advisory_id`), add the oldest released version newer than running outside every range of
    that advisory if the plan has no upgrade yet for that deployment+package, stop at `slots`
    or when the list ends. Any policy that obeys rules 8–13 and improves quarter loss is
    acceptable; a policy that breaks a rule breaks the quarter.
