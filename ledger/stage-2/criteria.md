# Work unit: stage-2 (Exposure — ecosystems and the dashboard)

Opened: 2026-12-20T16:56:50Z

Acceptance criteria, taken only from the dispatch (`band-message e550b3fa`) and
`/Users/safwaan/dark-factory/starfield-buildathon-2026/challenges/exposure/spec/stage-2.md`
(the stage-1 requirements continue to apply; § references below are to stage-1.md):

## Delivery and factory requirements

1. `stage-2/` in `/Users/safwaan/dark-factory/band-work/result` is a complete, buildable
   service on its own (source, own `Dockerfile`, `RUN.md`), started from the frozen
   `stage-1/` code (baseline commit `4ece4a5`) and widened to the stage-2 spec. No `.git`
   inside the folder.
2. `stage-1/` stays byte-identical to its frozen revision (`81466f5`). No later-stage spec
   or material is opened or implemented before stage-2 is frozen; `stage-2/` is never
   changed once the stage-3 spec is opened.
3. Final check run one at a time with
   `.venv/bin/python -m harness run --track exposure --repo /Users/safwaan/dark-factory/band-work/result --stage 2 --out /Users/safwaan/dark-factory/band-work/checks/exposure-s2-<NN> --mode isolated`
   into a new `--out` folder, reporting `claimed stage: 2` (stages 1 and 2 pass; stage-3
   probe fails; stage-1 and stage-2 folders build; upgrade source stage-1 available).
4. `@verifier` PASS on committed revision and `@critic` CLEAR (or all BLOCKERs fixed,
   MAJORs fixed or ledger-recorded); ledger files updated; stage frozen in
   `ledger/stage-2/verdict.md` and `ledger/run-log.md`.

## Stage-2 spec requirements

### Ecosystems

5. Every package belongs to an ecosystem: `plain`, `wren`, `heron` or `crane`. Package
   identity is `(ecosystem, name)`. A release, advisory, scan package entry and yank may
   carry `ecosystem`; absent means `plain`; any other value is `422 validation_failed`.
6. Every record naming a package carries `ecosystem` beside `package`: releases,
   advisories, deployment `packages`, exposures, plan `upgrades`. A deployment's
   `packages` are ordered by ecosystem name then package name (raw string order).
7. `GET /exposures` accepts optional `ecosystem` query parameter: only exposures of
   packages in that ecosystem; any other value (outside the four) is
   `422 validation_failed`. Existing filters/order/pagination/team scoping still apply.

### Versions

8. Each ecosystem has its own version text and order; version text not valid for the
   package's ecosystem, or longer than 64 characters, is `422 validation_failed`
   (releases, range bounds in the advisory's ecosystem, scans, yanks).
9. Two versions are the same version when neither is older than the other, even when
   written differently. Every comparison and every "released version" rule uses this
   order/equality: duplicate releases (`409 already_released`), scan `unknown_release`,
   range containment, plan targets, yank lookup, upgrade versions, exposure matching.
10. Records keep the version text as the request wrote it: release as released, ranges as
    published, deployment `packages` and exposure `version` as the latest scan wrote them,
    upgrade as the plan wrote it (and per the starting policy, naming the release as it
    was released). Yank response names the release as it was released.
11. `plain`: `MAJOR.MINOR.PATCH`, three numbers (0..999,999,999, no leading zeros) compared
    component by component.
12. `wren`: `MAJOR.MINOR.PATCH` optionally `-<pre-release>` and/or `+<build>`, identifiers
    `[0-9A-Za-z-]+` dot-separated; numeric pre-release identifiers are numbers (no leading
    zero); compare main then no-pre-release newer than pre-release; pre-release identifiers
    left-to-right (numeric as numbers, alphanumeric as strings, numeric newer than
    alphanumeric; shorter prefix is older); build metadata ignored.
13. `heron`: optional `EPOCH!` then 1–5 dot-separated numbers then optional suffix
    `aN`/`bN`/`rcN` or `.postN`/`.devN`; epoch defaults 0; compare epoch, release
    component-wise with missing components as zero, suffix order `.dev` < `a` < `b` < `rc`
    < none < `.post`, then suffix number.
14. `crane`: optional `EPOCH:` then upstream (starts with digit; chars `[0-9A-Za-z.+~]`) then
    optional `-revision` (`[0-9A-Za-z.+~]+`), digit runs at most 9 digits (leading zeros
    allowed); revision defaults `0`; compare epoch, upstream, revision by alternating
    non-digit/digit runs: digit runs numerically (empty = 0), non-digit runs char by char
    with `~` < end-of-run < letters (string order) < `.` < `+`.

### Plans (shared slots)

15. A plan's upgrades of one `wren`/`heron`/`crane` package to the same version (same
    ecosystem, package, version by ecosystem order, however written) take one slot
    together across any number of deployments. Each `plain` upgrade takes a slot of its
    own. Rules 3 and 4 count slots, not upgrades. At most one upgrade per deployment and
    package; only windowed, non-frozen deployments; only packages they run; only released,
    non-yanked versions newer than running.

### Yanked releases

16. `POST /yanks` (feed): body `ecosystem` (optional, default plain), `package`, `version`
    (valid version of ecosystem), `day`; `Idempotency-Key` required. Version not released
    (same version, any spelling) is `409 unknown_release`; already yanked is
    `409 already_yanked`. Success `200 {"yank": {"ecosystem", "package", "version": <as
    released>, "day": day}}`. Raises highest accepted day.
17. From the yank on, no plan upgrades to the yanked release (rule 3 allows only released,
    non-yanked versions). A scan may still report a yanked release; existing exposures are
    unaffected.

### Freezes

18. `POST /freezes` (team own deployment, ops): body `deployment_id`, `from`, `until`,
    `day`; `Idempotency-Key` required. `from >= day`, `until >= from`; validation failures
    `422 validation_failed`; unknown deployment or another team's to a team is
    `404 not_found` (not 403); feed/scanner is `403 forbidden`. Success
    `201 {"freeze": {"deployment_id", "from", "until", "day"}}`. Raises highest accepted day.
19. A deployment is frozen on every day from `from` to `until` inclusive of each of its
    freezes; on a frozen day a plan has no upgrade of it, whatever its windows.

### Stage-1 state import and upgrade path

20. `POST /_test/import` also accepts a document exported by the stage-1 service: every
    package in it is in `plain`, and the quarter continues from where the export left it.
    A response completed before the export is repeated exactly as it was (status and body),
    including refusals, and all restored state (day, tokens, releases, advisories, scans,
    changes, plans, exposures, token history, idempotency records) behaves as the exporting
    stage-1 service would have.
21. Stage-2 `GET /_test/export` / `POST /_test/import` remains complete and self-consistent
    (immutable under concurrent writes), rejects foreign/tampered documents with
    `422 validation_failed` changing nothing, preserves all stage-2 state, and round-trips.

### Dashboard

22. `GET /dashboard` needs no token, is served by the service itself, and loads nothing
    from any other host (no external scripts/styles/fonts/images).
23. Exposes `data-testid` elements: `dashboard-token` text input; `dashboard-open` button
    (reads fleet with token and shows it); `dashboard-refresh` button (reads fleet again
    keeping token and ecosystem filter); `dashboard-error` visible with a message when
    token is not ops, with no fleet part shown, absent/hidden otherwise.
24. `summary-day`, `summary-open-exposures`, `summary-overdue`, `summary-exploited-open`,
    `summary-risk` show the five `GET /summary` fields each as a plain decimal integer.
25. `exposures-ecosystem` is a `select` with five options: values `""`, `plain`, `wren`,
    `heron`, `crane`; choosing one shows the matching exposures.
26. `exposures` container's children are the exposure rows: the first 50 exposures of
    `GET /exposures` in the chosen ecosystem, in that order. Each row
    `exposure-{deployment_id}/{advisory_id}` contains: `-package` = `<ecosystem> <package>`,
    `-version` = exposure's version text, `-due` = `fix_by` plain decimal integer,
    `-state` = `exploited` if exploited else `overdue` if overdue else `open`.
27. Before `dashboard-open` succeeds, no `summary-*` or `exposure-*` element is visible.
    Invalid/only-ops token shows `dashboard-error` and no part of the fleet.

### Starting policy and metric

28. Stage-2 §14 starting policy applies with ecosystems, ecosystem version order, shared
    slots as above, non-frozen deployments and non-yanked releases; the upgrade version is
    the oldest that closes the exposure and keeps the plan within `slots` slots, passing
    over exposures no such version closes; the upgrade names the release as released.
29. The service's planner must obey rules 3 and 4 (slot-aware) and should not do worse than
    the stage-2 starting-policy loss on seeded `world_2.make_quarter` quarters (Exposure
    score, weighted stage 2 = 2/10). All stage-1 behaviour, errors, ordering, idempotency,
    persistence, crash durability, concurrency and timing limits continue to hold.
