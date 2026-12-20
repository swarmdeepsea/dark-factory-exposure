# Work unit: stage-4 (Exposure — revisions, late scans and accepted risk)

Opened: 2026-12-20T18:24:23Z

Acceptance criteria, taken only from the dispatch (`band-message e550b3fa`) and
`/Users/safwaan/dark-factory/starfield-buildathon-2026/challenges/exposure/spec/stage-4.md`
(stage-1, stage-2 and stage-3 requirements continue to apply):

## Delivery and factory requirements

1. `stage-4/` in `/Users/safwaan/dark-factory/band-work/result` is a complete, buildable
   service on its own (source, own `Dockerfile`, `RUN.md`), starting from the frozen
   `stage-3/` code (baseline commit `8f41fb1`) and widened to the stage-4 spec. No `.git`
   inside the folder.
2. `stage-1/` remains byte-identical to frozen `81466f5`, `stage-2/` to frozen `6c7a6be`
   and `stage-3/` to frozen `cb9a242`. No stage folder changes after its freeze.
3. Final check run one at a time with
   `.venv/bin/python -m harness run --track exposure --repo /Users/safwaan/dark-factory/band-work/result --stage 4 --out /Users/safwaan/dark-factory/band-work/checks/exposure-s4-<NN> --mode isolated`
   into a new `--out` folder, reporting `claimed stage: 4` (stages 1–4 pass, no overshoot,
   stages 1–3 build and serve as upgrade sources).
4. `@verifier` PASS on committed revision and `@critic` CLEAR (or all BLOCKERs fixed,
   MAJORs fixed or ledger-recorded); ledger updated; stage frozen in
   `ledger/stage-4/verdict.md` and `ledger/run-log.md`; final report posted.

## Stage-4 spec requirements

### Amendments and withdrawals

5. `POST /advisories/{advisory_id}/amendments` (feed): body carries `day` and at least one
   of `ranges` (1–10 ranges, each `{introduced, fixed}` with bounds valid in the advisory's
   ecosystem and `introduced < fixed` when both) and `severity` (integer 0–100), each as
   §7; extra fields or missing/empty/out-of-range values are `422 validation_failed`.
   Idempotency-Key required as §12. From then on (at the request's moment in the
   `(day, acceptance order)` timeline) the advisory has the new values. Returns `200
   {"advisory": {...}}` with the advisory's current `ranges` and `severity`.
6. `POST /advisories/{advisory_id}/withdrawal` (feed): body `day` only; Idempotency-Key
   required. Returns `200 {"advisory": {...}}`. From then on the advisory exposes nothing.
7. Advisory records (create response, GET, amendment/withdrawal/exploited responses,
   exports) show current `ranges`/`severity` and always carry `amended_day` (day of last
   amendment, or `null`) and `withdrawn_day` (or `null`), plus existing fields
   (`published_day`, `exploited_day`, `likelihood`, etc.).
8. Amending, withdrawing or flagging a withdrawn advisory is `409 withdrawn`; unknown
   advisory id in path is `404 not_found`; request-check order per §4 (token, role, path
   ids, body, key, repeated key, `stale_time`, state).

### Exploits found late

9. `POST /advisories/{advisory_id}/exploited` (feed) may carry `since`: an integer from 0
   to the flag's `day` (anything else including wrong type/out of range is `422
   validation_failed`). `since` earlier than the advisory's `published_day` is `409
   before_publication`. The advisory's `exploited_day` becomes `since` (or the flag's
   `day` when omitted); `200` with the advisory. A withdrawn advisory is `409 withdrawn`;
   an already flagged advisory is `409 already_exploited` (withdrawn checked before
   already_exploited before before_publication). Raises accepted day to the flag's `day`.

### Exposures over time

10. Requests are ordered by `day`, and same-day requests by acceptance order. At any
    moment: a deployment runs what its last scan up to that moment reported; an advisory
    has the ranges/severity of its last amendment up to that moment (or publication
    values) and covers nothing before publication or after withdrawal; an exposure runs
    from the moment rule 2 starts to hold until the moment it stops, its `opened_day`
    being the day of its first moment.
11. Rule 5: `fix_by = opened_day + days for the advisory's severity on the day read`
    (highest accepted day, or `as_of`): >=90 +7, 70–89 +30, 40–69 +90, <40 +180. An
    amendment that changes severity changes `fix_by` and therefore overdue/weight on the
    day read.
12. Open exposures are those holding now (and at the day read for `as_of`/`known`).
    Reading the past shows each day as it is known now, including what a late scan
    received afterwards says about it: exposure episodes, `opened_day`, `version`, `via`,
    closed/reopened records and advisory coverage at each moment are recomputed exactly.

### Late scans

13. A scan's `day` may be up to 14 lower than the highest accepted day (i.e. `day >=
    highest_accepted - 14`); any lower is `409 stale_time`. Other requests keep §3's
    rule. A scan with `day` higher than the highest accepted day is accepted and raises
    the highest accepted day like other 200 responses.
14. A scan with a lower day than another scan of the same deployment changes what that
    deployment runs only until the later scan; scans order by `(day, acceptance order)`.
    `last_scan_day` is the highest `day` among the deployment's scans. A late scan
    rebuilds that deployment's exposure timeline from its first scan moment, moment by
    moment, with advisories as they stood at each moment; current and historical reads
    reflect the rebuilt timeline, while current running packages come from the latest
    scan up to now.

### Reading what was known

15. `GET /exposures` and `GET /summary` accept `known` together with `as_of`: a day from
    `as_of` up to the highest accepted `day`. Anything else, or `known` without `as_of`,
    is `422 validation_failed`, checked after `as_of`. Query validation order remains
    `limit`, `after`, `as_of`, `known`, `ecosystem` (422), then `deployment_id` state
    (404). Repeated/empty/non-integer parameters are 422.
16. With `known`, the response shows day `as_of` as the service knew it at the end of day
    `known`: as if the only requests made were those it accepted before it first accepted
    a request with a `day` greater than `known`. This hides later amendments,
    withdrawals, exploit flags, acceptances, scans (including late scans accepted later),
    releases, advisories and other requests; all exposures/summary fields are computed
    from that prefix's state at day `as_of` (including `via`, `version`, `exploited`,
    `overdue`, weights, acceptance coverage and `accepted_until`).
17. `GET /exposures` and `GET /summary` without `known` show the present/`as_of` as known
    now. All existing filters/pagination/ordering/team scoping apply with `known`.
    `GET /deployments/{deployment_id}?as_of=` shows the deployment as known now at the end
    of that day (criticality/windows, latest scan up to that day, `last_scan_day` or null);
    it does not take `known`.

### Accepted risk

18. `POST /acceptances` (team own deployments, ops): body `deployment_id`, `advisory_id`,
    `until`, `day`; `until` is a day at least `day`; extra/missing/wrong-type fields and
    malformed ids are `422 validation_failed`; feed/scanner `403 forbidden`; unknown or
    foreign deployment `404 not_found` (foreign to a team is 404); an advisory to which
    the deployment has no open exposure, including an unknown or withdrawn one, is `409
    not_exposed`; `Idempotency-Key` required. Success `201 {"acceptance":
    {"deployment_id", "advisory_id", "from": day, "until": until}}`, raising accepted day.
    Multiple/overlapping acceptances allowed.
19. An exposure is accepted on a day when an acceptance of its deployment and advisory
    has `from <= day <= until`. Every exposure record carries `accepted_until`: the
    highest `until` among acceptances covering the day read, or `null`. On an accepted
    day an exposure is not `overdue` and its weight is 0; rule 4 does not count an
    exposure accepted on the plan's day.
20. Plans: stage-3 rules and policy apply with the plan day's accepted exposures left off
    the ranking list (and not counted by rule 4), weights/fix_by computed with the
    advisory's severity on the plan day and acceptance coverage on the plan day.

### Upgrades that fail

21. A team may fail to carry out a planned upgrade: the deployment keeps running what it
    ran before and the scanner reports a change only when there is one. No API change;
    the service's state changes only through scans (rule 1).

### Import, export, history and regression

22. `POST /_test/import` also accepts a document exported by the stage-3 service (and
    continues accepting stage-1/stage-2 documents): its advisories were never amended or
    withdrawn, there are no acceptances, the quarter continues, and completed idempotency
    responses replay exactly as stored (old shape, no retroactive fields). After such a
    legacy import, a scan dated before the highest `day` the document records is `409
    stale_time` (even within 14 days), and `known` must also be at least that day; earlier
    is `422 validation_failed` (checked after `as_of`). Stage-1/stage-2 imports keep the
    stage-3 `as_of` floor at their highest recorded day; all legacy floors persist as days
    advance and are cleared by reset.
23. Stage-4 `GET /_test/export` / `POST /_test/import` is complete, self-consistent under
    concurrent writes, tamper-rejecting (`422` atomic) and round-tripping: it carries all
    prior state plus amendments, withdrawals, exploit `since`, late-scan timelines,
    acceptance history and the acceptance-ordered request log needed to answer arbitrary
    `known` and `as_of` reads exactly; rejecting unknown/corrupt docs changes nothing.
24. All stage-1/2/3 behaviour, error ordering, idempotency, persistence/crash durability
    (kill -9), concurrency (50 in flight), data volumes (300 deployments, 100 packages,
    3,000 releases, 600 advisories, 30 packages per deployment, 180 days), per-request
    timeouts (1 s; 10 s reset/import), planner latency (<= 1 s, with margin, at volume),
    exports/imports within limits, dashboard and state transfer continue to hold.
25. Exposure-cycle, as_of and known answers are exact against the event history across
    late scans, amendments, withdrawals, late exploit flags, acceptances, yanks, freezes
    and plans; planner obeys stage-3 rules 3/4 plus acceptance exclusion and should not
    do worse than the stage-4 starting policy on seeded `world_4.make_quarter` quarters
    (profiles standard/shared/staggered/interrupted; Exposure score weight 4/10).
