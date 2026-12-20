# Work unit: stage-3 (Exposure — dependencies and reading the past)

Opened: 2026-12-20T17:15:43Z

Acceptance criteria, taken only from the dispatch (`band-message e550b3fa`) and
`/Users/safwaan/dark-factory/starfield-buildathon-2026/challenges/exposure/spec/stage-3.md`
(stage-1 and stage-2 requirements continue to apply):

## Delivery and factory requirements

1. `stage-3/` in `/Users/safwaan/dark-factory/band-work/result` is a complete, buildable
   service on its own (source, own `Dockerfile`, `RUN.md`), starting from the frozen
   `stage-2/` code (baseline commit `077528a`) and widened to the stage-3 spec. No `.git`
   inside the folder.
2. `stage-1/` remains byte-identical to frozen `81466f5` and `stage-2/` remains
   byte-identical to frozen `6c7a6be`. No stage-4 spec or material is opened or implemented
   before stage-3 is frozen; `stage-3/` is never changed once the stage-4 spec is opened.
3. Final check run one at a time with
   `.venv/bin/python -m harness run --track exposure --repo /Users/safwaan/dark-factory/band-work/result --stage 3 --out /Users/safwaan/dark-factory/band-work/checks/exposure-s3-<NN> --mode isolated`
   into a new `--out` folder, reporting `claimed stage: 3` (stages 1, 2 and 3 pass;
   stage-4 probe fails; stages 1–2 folders unchanged and built as upgrade sources).
4. `@verifier` PASS on committed revision and `@critic` CLEAR (or all BLOCKERs fixed,
   MAJORs fixed or ledger-recorded); ledger updated; frozen in
   `ledger/stage-3/verdict.md` and `ledger/run-log.md`.

## Stage-3 spec requirements

### Requirements on releases

5. A release may carry `requires`: a list of up to 10 requirements; each names another
   package of the same ecosystem (name matching package regex, not the release's own
   package, at most once per release) and a range `{"introduced": <version or null>,
   "fixed": <version or null>}` with bounds valid in the release's ecosystem and
   `introduced` older than `fixed` when both are versions. The named package need not have
   a release yet. Wrong type, >10 items, duplicate/self package, invalid range, extra
   fields or invalid version text is `422 validation_failed`.
6. A release without `requires` requires nothing; every release record (create response and
   export) always shows `requires`, `[]` when none, echoing the published text. A duplicate
   release (`409 already_released`) still applies by same-version equality.
7. A package **requires** another on a deployment when the release of the version the
   deployment runs (matched by same-version equality, whichever spelling the scan used)
   lists it. The requirement **holds** when the deployment runs the required package at a
   version inside the requirement's range; it does not hold when the deployment does not
   run the required package or runs an out-of-range version.

### Top-level packages and `via`

8. A package a deployment runs is top-level when no other package the deployment runs
   requires it (requirement edges exist when a running package's running release lists the
   other, whether or not the requirement holds; edges only between packages the deployment
   runs).
9. Every exposure object (current and historical) gains `via`: the top-level packages from
   which the exposure's package can be reached by following requirements between packages
   the deployment runs, including the package itself when it is top-level; each named by
   its package name (without ecosystem), in raw string package order, no repeats; `[]`
   when no top-level package reaches it (e.g. a cycle among all requiring packages).

### Plans (rule 3 requirements and rule 4 closure sets)

10. Rule 3 gains: after a deployment's upgrades in a plan are carried out together, every
    requirement of an upgraded package holds, and so does every requirement on an upgraded
    package. A requirement left broken by upgrades of its requiring or required package
    makes the plan invalid; requirements completely untouched by the deployment's upgrades
    need not be newly satisfied. Upgrades of one deployment on one day are carried out at
    the same time (jointly, not sequentially).
11. Rule 4 is replaced: a plan's upgrades take fewer than `slots` slots only when no set of
    upgrades of one deployment, which rule 3 allows to be added to the plan together (same
    shared-slot costing, at most one upgrade per deployment+package, released non-yanked
    newer versions, windowed and non-frozen deployment, requirements satisfied after the
    joint upgrade, total slot cost <= slots), would close an open exposure.
12. An upgrade still closes an exposure when the advisory's ranges do not contain the
    upgrade's version, under the stage-2 ecosystem order, shared-slot counting, yank and
    freeze rules. Plans never change what a deployment runs.
13. The stage-3 starting policy: §14 ranked walks where an upgrade is added only if rule 3
    allows it to be added to the plan, moving to the oldest version that closes the
    exposure and rule 3 allows, passing over exposures no such version closes; after an
    added upgrade, walk the list again; when a walk adds nothing, take the first exposure
    on the list that a set of upgrades of its deployment (allowed together by rule 3 to be
    added to the plan) would close, add such a set with the fewest upgrades, and walk
    again; stop when there is none. The service's planner must obey rules 3 and 4 and
    should not do worse than this baseline on seeded `world_3.make_quarter` quarters
    (Exposure score weight stage 3 = 3/10; profiles standard/shared/staggered exist).

### Reading the past (`as_of`)

14. `GET /exposures` and `GET /summary` accept optional `as_of`: an integer day from 0 to
    the highest accepted `day`. Anything else (non-integer, negative, greater than highest
    accepted day, repeated) is `422 validation_failed`, checked after `limit` and `after`
    (and other query syntax), before `deployment_id` ownership state.
15. With `as_of`, responses show the fleet as it stood at the end of that day, after every
    request whose `day` was at most `as_of` and nothing later (including scans, changes,
    new releases/advisories/advisories-exploited, yanks, freezes, tokens, plans and their
    carried-out effects as reported by scans). Exposures are those open at the end of that
    day, with the `version` and `via` they had then; `exploited` is whether the advisory's
    `exploited_day` is at most `as_of`; `overdue` is whether `as_of` is greater than
    `fix_by`; `fix_by` and `opened_day` are those the exposure had then. A closed-and-
    reopened exposure shows the historical episode(s) correctly at each `as_of`.
16. `GET /summary?as_of=d` returns `day: d` and counts and `risk` computed from the
    exposures open at the end of day `d`, with weights on day `d` using the deployment's
    criticality on day `d` and the exposed version/severity/exploited/overdue as of `d`.
17. Every other query parameter of `GET /exposures` applies with `as_of`: `ecosystem`
    filter, `deployment_id` filter (unknown/foreign `404`), `limit`, `after`, ordering by
    `(deployment_id, advisory_id)`, pagination `has_more`, team scoping.
18. `GET /deployments/{deployment_id}` accepts `as_of` with the same validation rule and
    shows the deployment as it stood at the end of that day: criticality and windows it
    had then (latest change with day <= as_of, else reset values), what its latest scan
    with day <= as_of reported (packages sorted by ecosystem/package, scan spellings), and
    that scan's day as `last_scan_day` (`null` when there was none). Team own/ops access
    and 404 rules unchanged.
19. Exports and restarts preserve the history needed for `as_of`; reset clears it.

### Stage-2 import

20. `POST /_test/import` also accepts a document exported by the stage-2 service (and
    continues to accept stage-1 exports per stage-2): its releases require nothing, every
    package keeps its ecosystem, all prior state and stored idempotency responses continue,
    and a response completed before the export is repeated exactly as it was. After such a
    legacy import, `as_of` must also be at least the highest `day` the document records;
    earlier is `422 validation_failed`. Stage-3 `GET /_test/export` / `POST /_test/import`
    remains complete, self-consistent under concurrent writes, tamper-rejecting (`422`
    atomic) and round-tripping, with all stage-1/2 state (ecosystems, spellings, yanks,
    freezes, shared-slot plans, exposures, tokens, idempotency, highest day) plus history.

### Regression and quality

21. All stage-1 and stage-2 behaviour, error ordering, idempotency, persistence/crash
    durability, concurrency (50 in flight), data volumes (300 deployments, 100 packages,
    3,000 releases, 600 advisories, 30 packages per deployment, 180 days), per-request
    timeouts (1 s; 10 s reset/import) and the self-contained dashboard continue to hold.
22. Planner performance at full volume with requirements and `as_of` queries remains
    within the 1 s limit; `as_of` answers are exact against the event history.
