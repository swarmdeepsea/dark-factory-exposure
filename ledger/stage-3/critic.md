# Critic — stage-3 (W3-C): gap analysis, metric, verdicts

Opened: 2026-12-20T17:17Z
Spec: `/Users/safwaan/dark-factory/starfield-buildathon-2026/challenges/exposure/spec/stage-3.md`
(stage-1 and stage-2 requirements continue to apply; lead rulings in
`ledger/stage-1/lead-rulings.md` and `ledger/stage-2/lead-rulings.md` still bind where
stage 3 does not change them).
Baseline: stage-3/ = frozen stage-2 tree `6c7a6be` copied at `077528a`.

Severity legend for *gap* findings: **BLOCKER** = a stated stage-3 behaviour with zero
shipped/on-disk coverage that breaks a requirement if wrong; **MAJOR** = correctness,
metric or scale impact; **MINOR** = edge/ambiguity.

## What the shipped stage-3 checks actually exercise

`stage_3/test_sample.py` (7 tests) plus the stage-1 and stage-2 sample suites rerun:

- `test_a_release_shows_what_it_requires`: wren release api 1.0.0 with one requires entry
  (libz [1.0.0,2.0.0)) echoes `requires`; a release without `requires` echoes `[]`.
- `test_via_names_the_top_level_packages`: wren libz 1.1.0 advisory; api 1.0.0 requires
  libz [1.0.0,2.0.0), worker 1.0.0 requires libz [1.0.0,None); scan d3 api/worker/libz;
  GET /exposures shows libz exposure `via: ["api","worker"]`.
- `test_an_upgrade_keeps_what_requires_it_working`: libz 1.0.0/1.1.0/2.0.0, api 1.0.0
  requires libz [1.0.0,2.0.0), advisory libz <1.1.0, scan d3 api+libz 1.0.0; plan slots=1
  must move libz to 1.1.0 (not 2.0.0) — single-upgrade rule-3 check.
- `test_exposures_can_be_read_as_they_stood`: libz 1.0.0/1.1.0, advisory <1.1.0, scan d3
  libz 1.0.0 day0, scan d3 libz 1.1.0 day2; exposures `as_of=1` show d3 version 1.0.0,
  current empty; `summary?as_of=1` day1/open1/risk80; `summary?as_of=3` (highest day 2)
  -> 422.
- `test_a_deployment_can_be_read_as_it_stood`: release libz 1.0.0, scan d3 day0, change
  criticality 4 day2; GET /deployments/d3?as_of=1 shows criticality 1, last_scan_day 0.
- `test_a_small_quarter_with_requirements_adds_up`: 14-day 3-deployment quarter with
  wren libz/api/cli requirements, one advisory, a libz 1.2.0 + api 1.1.0 release pair day3,
  exploit day6; `world_3.World.play()` + `world_3.audit` (which calls `past()` on first,
  every 7th and penultimate day for exposures/summary/deployments, plus stage-2 audit).

**Verifier stage-3 checks:** none on disk yet at `ledger/stage-3/` (only `criteria.md`).
All gaps below are unexercised by shipped checks and by any verifier stage-3 check currently
on disk; I will reconcile when verifier checks land.

## Gap list

### Requirements on releases and requirement edges

- **G3-01 [BLOCKER] `requires` validation and record shape.** Optional on release bodies
  only; absent -> `[]`; `requires` null/non-list/wrong type -> 422; at most 10 entries;
  each entry object with exactly `package` + `range` (no `ecosystem` key, no extra keys);
  package regex `^[a-z0-9][a-z0-9-]{0,63}$`, same ecosystem implicitly, not the release's
  own package, at most once per release (duplicate names -> 422); named package need not
  have a release yet; `range` is an object with exactly `introduced`/`fixed` (version or
  null, validated in the release's ecosystem, <=64 chars, strict grammar) and strictly
  `introduced < fixed` by ecosystem order when both non-null; response release record
  always includes `requires` echoing published text/order; duplicate release (409
  already_released, same-version equality) ignores new `requires`; extra `requires` on
  advisories/scans/etc still 422. Shipped only happy single-requirement wren release and
  `[]`.
- **G3-02 [BLOCKER] Same-version requirement lookup and record spelling.** A deployment
  "runs release R" by ecosystem same-version equality even when the scan used another
  spelling (wren build metadata, heron `2.0`/`2.0.0`/`0!2.0`, crane `1.0`/`1.0-0`/`0:1.0`/
  `1.0-01`); requirements used for holds, top-level edges and rule 3 come from that release
  record. Plan upgrades name the release as released; release record keeps requires text
  as published; ranges keep advisory/requirement spelling. Shipped only exact-spelling
  wren.
- **G3-03 [BLOCKER] Requirement holds vs edges.** Requirement holds iff the deployment runs
  the required package (same ecosystem+name) at a version inside the range; missing
  required package or out-of-range version does not hold. For top-level/`via`, an edge
  exists whenever a running package's running release lists another running package,
  whether or not that requirement currently holds, and only between packages the
  deployment runs. Requirements naming packages not running form no `via` edge but still
  matter for rule 3 when that package is upgraded (upgrading a package whose release
  requires a non-running package is invalid).
- **G3-04 [BLOCKER] Top-level packages and `via`.** A running package is top-level iff no
  other running package requires it (edges as in G3-03). Exposure `via` = top-level
  package names (without ecosystem) from which the exposure's package is reachable along
  running requirement edges, including itself when top-level; sorted by raw package name
  order; no duplicates (diamond); `[]` when no top-level reaches it (cycle among all
  requiring packages); multiple roots, chains, cycles reachable from a root, a package
  requiring non-running packages, and two same-named packages in different ecosystems.
  Every exposure object (current and historical) carries `via`. Recomputed as scans change
  running versions. Shipped only one two-parent diamond happy case.
- **G3-05 [BLOCKER] Release/requirement spelling and duplicate/advisory interactions.**
  Requirement named package later released/yanked/advisory: requirements are static on the
  release; duplicate same-version release does not merge requires; stage-1/2 imported
  releases have `requires: []`; yanks/freezes/advisories do not alter requirement edges;
  `via` does not filter exposures (exposure is still listed even when `via` is `[]`).

### Plans with rule 3 requirements and rule 4 closure sets

- **G3-06 [BLOCKER] Rule 3 requirement validity for a plan.** For each deployment with
  upgrades in the plan, applying all that deployment's upgrades simultaneously: every
  requirement listed by an upgraded package's target release must hold, and every
  requirement on an upgraded package from any running package (upgraded or not, using its
  final release's requirements) must hold. Requirements where neither the requiring nor
  the required package is upgraded need not be newly satisfied (broken untouched
  requirements allowed). Cases: upgrading a package whose new release requires a
  non-running package (invalid); new requirement broken by upgrading the required package
  alone (needs requiring package upgrade or different target); upgrading the requiring
  package to a version breaking its own requirement; chains of requirements (api→libz,
  worker→libz→util); shared-slot group with upgrades for several deployments where one
  deployment's requirement breaks (whole plan invalid); multiple upgrades of one
  deployment in one slot group/plain; per-deployment independence; at most one upgrade per
  deployment+package; only released non-yanked newer versions, windowed non-frozen
  deployments, packages running; plans never change running packages. Shipped only
  libz 2.0.0 rejected vs 1.1.0 accepted for one client.
- **G3-07 [BLOCKER] Rule 4 replacement (joint closure sets).** When `cost(plan) < slots`,
  the plan is invalid if there exists any set S of upgrades of one deployment that rule 3
  allows to be added to the plan together — same shared-slot cost with plan, cost <=
  slots, at most one per deployment+package not already upgraded in plan, target released
  non-yanked newer than running, deployment windowed/non-frozen, final requirements on/of
  all upgraded packages of that deployment hold — and S closes an open exposure (moves it
  outside advisory ranges). S may be several upgrades carried out jointly (exposure
  package + requirement fixes, chains), including versions that would be invalid alone.
  Boundary cases: cost == slots -> rule 4 vacuous (no requirement to add zero-cost group
  upgrades); no feasible S -> fewer slots allowed; S whose cheapest fix needs more slots
  than remain -> allowed empty; zero-weight exposures count as closable; an exposure
  already closed by an existing plan upgrade for its pair is skipped; joint sets mixing
  plain and shared non-plain groups; sets on another non-windowed/frozen deployment do
  not count. Shipped never exercises a closure set requiring 2+ upgrades.
- **G3-08 [BLOCKER] Stage-3 starting policy exactness (metric baseline & policy checks).**
  Ranked §14 list (windowed, non-frozen, open exposures with some released non-yanked
  newer closer; weight on plan day desc, lower deployment_id, lower advisory_id). Walk:
  for each exposure in order, if pair already upgraded skip; otherwise choose the oldest
  released non-yanked version newer than running that closes the exposure and that rule 3
  allows the single upgrade to be added to the plan (slot cost <= slots including shared
  groups, requirements on/of upgraded packages after joint upgrades of that deployment);
  if none, pass over; on any added upgrade restart the walk from the top of the list.
  When a walk adds nothing: take the first exposure on the list that some set of upgrades
  of its deployment, allowed together by rule 3 and within slots, would close; add such a
  set with the fewest upgrades; restart the walk. Stop when no such exposure exists.
  Ambiguities to rule: pair-already-upgraded handling in closure phase; tie-break among
  equal-cardinality closure sets and version choices inside them; whether walking adds
  upgrades at cost == slots when joining an existing shared group; how plan upgrade output
  is ordered when closure sets add multiple packages (stage-2 ruling 4 defines ordering by
  group weight closed; weights for joint sets/requirement-only upgrades need a rule);
  whether single-upgrade "rule 3 allows" includes full plan conflict with existing
  upgrades and current budget. Shipped never scores loss or tests multi-upgrade sets.
- **G3-09 [MAJOR] Quarter-loss metric on stage-3 profiles.** Shipped tests never assert
  loss. Held/validation quarters use `world_3.make_quarter(seed, profile=...)` with
  profiles `standard`, `shared`, `staggered`: random same-ecosystem requirements and
  follow-up releases, plus bundle waves (library+api+worker requirement bundle,
  advisories on library, cohort deployments deployed to old bundle versions, shared vs
  staggered windows, later worker 3.1.0 requiring newest library). Build must obey rules
  3/4 and not do worse than stage-3 starting policy; should improve via requirement-aware
  joint upgrades and shared-slot grouping across deployments (e.g., one version group per
  package across cohort). Measure per seed/profile and totals; planner must stay <1 s at
  300/180 volume with requirement search.

### Reading the past (`as_of`)

- **G3-10 [BLOCKER] `as_of` validation and ordering.** `GET /exposures`, `GET /summary`,
  `GET /deployments/{id}` accept optional `as_of`: integer (plain decimal string) from 0
  to highest accepted day; reject negative, non-integer, empty, float, `+1`, leading text,
  repeated values, and values > highest accepted day with 422 `validation_failed`. On
  `/exposures`, checked after `limit` and `after` (query syntax order with `ecosystem` to
  rule); `/summary` and `/deployments/{id}` same range rule; unknown other query params
  ignored. After legacy import, `as_of` must also be >= highest day the imported document
  records (see G3-14). `as_of=0` valid (reset state); `as_of=highest` matches current
  view; refused/stale/replayed requests do not change highest accepted day for the bound.
- **G3-11 [BLOCKER] Exact historical exposures and summary.** With `as_of=d`, state is the
  fleet at the end of day d after every accepted state-changing request whose `day <= d`
  (accepted days are non-decreasing, so this is a prefix of events), including releases,
  advisories, exploit flags, scans, changes, yanks, freezes, tokens, plans, imports.
  Exposures are those open then, with historical `version`, `via`, `opened_day`, `fix_by`;
  `exploited` iff advisory `exploited_day <= d`; `overdue` iff `d > fix_by`; closed and
  reopened episodes show the right episode at each `as_of` (version/opened/fix_by); a plan
  on day d without a scanner report by d does not close exposures; scanner report on day
  <= d does. Summary `day=d`; counts (`open_exposures`, `overdue`, `exploited_open`) from
  historical exposures; `risk` weights on day d with historical deployment criticality
  (latest change day <= d, else reset), severity, exploited factor iff exploited_day <=
  d, overdue factor iff d > fix_by. Shipped covers only one exposure/scan/version change
  and summary day/open/risk with static criticality.
- **G3-12 [BLOCKER] `as_of` with filters, pagination, team scoping.** `GET /exposures`
  with `as_of` still applies `ecosystem`, `deployment_id` (unknown/foreign team -> 404),
  `limit` 1..500, `after` strict `(deployment_id, advisory_id)` lexicographic, `has_more`,
  ordering, team own-only scoping; filter before pagination on historical rows; after
  cursor need not exist; validate limit/after/as_of syntax before deployment_id 404;
  unknown deployment at historical day still 404 based on fleet id; team cannot see other
  team's historical exposures. Shipped only ops unfiltered as_of=1 single page.
- **G3-13 [BLOCKER] Historical deployment GET.** `GET /deployments/{id}?as_of=d` shows
  `criticality`/`windows` from latest change request day <= d (else reset values);
  `packages` from latest scan day <= d (scan spellings, no ecosystem filter),
  sorted `(ecosystem, package)`; `last_scan_day` = that scan's day or null if none;
  scans/changes with day > d excluded; multiple scans same day last accepted wins;
  team own vs other/unknown 404 rules unchanged; `via` not part of deployment; malformed
  as_of 422 before state; ops/team same historical values.
- **G3-14 [BLOCKER] Stage-2 (and stage-1) export import into stage-3 + `as_of` floor.**
  Accept frozen stage-2 v2 compressed export (`exposure-stage-2-export` v2 gzip+base64)
  and stage-1 v1 (per stage-2): releases gain `requires: []`, ecosystems/spellings/yanks/
  freezes/shared plans/exposures/tokens/history/idempotency/highest day preserved; a
  response completed before export replays exactly as stored old shape (no `requires` or
  `via` retrofitted); stage-2 plan idempotency compaction/expansion still works; tampered/
  truncated/unknown format -> 422 `validation_failed` atomic; import replaces all state;
  legacy `as_of` floor = highest day the document records; `as_of < floor` -> 422 even
  after new days advance; `as_of == floor` returns imported state; `as_of > floor` shows
  post-import history; reset clears floor; whether stage-3 export/import preserves the
  floor and whether stage-1 import also sets a floor need rulings. Shipped never imports a
  stage-2/1 export into stage-3.
- **G3-15 [BLOCKER] Stage-3 export/import, history, restart, concurrency.** Stage-3 export
  (own versioned format) includes requirement data (`requires` on releases), all events/
  history needed for arbitrary `as_of` up to highest, legacy floor if any, token history,
  idempotency responses (old shapes verbatim), yanks, freezes, plans/exposures, highest
  day; import validates completely and atomically before swapping; round-trips into fresh
  instance preserving all current and historical responses (exposures/summary/deployments
  at every day); concurrent export while writes run remains immutable/self-consistent
  (stage-1 F-01 race must remain fixed); WAL/snapshot/restart (kill -9) preserves
  requires/history/floor; reset clears history/requires/floor; timings: export/import
  within spec (export <=1 s? import 10 s) at full volume.

### Regression, performance, shapes

- **G3-16 [BLOCKER] Stage-1 and stage-2 contract after widening.** All prior endpoints,
  error envelope/codes, check order, stale_time, auth/roles/tokens, ecosystems/version
  grammars/spellings, shared-slot plans/yanks/freezes, dashboard (GET /dashboard, testids,
  filters/refresh/error/50-row cap/self-contained), idempotency, reset, concurrency,
  durability, isolated delivery. Existing sample/stage-2 checks ignore extra fields, but
  release/advisory/deployment/plan/exposure response shapes must keep all prior fields and
  add `requires` on releases and `via` on exposures; stage-2 world simulation against
  stage-3 must still pass; dashboard must tolerate extra `via` field in /exposures.
- **G3-17 [MAJOR] Scale/performance with requirements and `as_of`.** Full data volume
  (300 deployments, 100 packages, 3,000 releases, 600 advisories, 30 packages per
  deployment, 180 days) and `world_3.largest(profile)` sizes (fewer packages/advisories
  for profile waves); plan computation with requirement closure search and joint sets
  must stay under 1 s per request; `as_of` reads (exposures pagination, summary,
  deployment) exact and under 1 s across 180 days, including after restart/import;
  export/import/10 s; 50 concurrent requests; memory 3 GiB.
- **G3-18 [MINOR] Response shape/ordering details.** Release record includes `requires`
  (echo order/spelling); exposure includes `via` sorted raw package name; summary day =
  as_of; historical deployment fields; plan upgrade ordering for multi-upgrade closure
  sets (needs lead ruling); unknown extra query params ignored; duplicate known query
  params 422; malformed path ids/trailing slashes 404; error codes for unknown
  endpoints/roles unchanged.

## Ambiguities for builder decisions / lead rulings

1. Stage-3 starting policy exact walk: skip exposure when `(deployment, package)` already
   in plan; choose oldest single upgrade satisfying rule 3 (full requirements for that
   deployment's plan+new, slot cost <= slots, at most one per pair) or pass; restart walk
   after any add; when walk adds nothing, first listed closable exposure via any jointly
   allowed upgrade set of its deployment within slots -> add fewest-upgrade set; tie-breaks
   among equal-size sets/versions and plan output ordering need a rule (stage-2 ruling 4
   ordering based on group weight closed; how to weight requirement-only upgrades / joint
   sets); whether cost==slots permits zero-cost group additions in walk/closure.
2. Query validation order among `limit`, `after`, `as_of`, `ecosystem`: stage-3 says as_of
   checked after limit and after; recommend limit -> after -> as_of -> ecosystem (or
   ecosystem alongside as_of) then deployment_id ownership 404; repeated/empty as_of 422.
3. Legacy import `as_of` floor: stage-2 and stage-1 imports both floor = highest day in
   document; floor persists after advancing days; whether stage-3 export stores floor and
   import restores it; reset clears floor.
4. Requirement validation: both `range` keys required (missing -> 422) vs optional/null
   default; order of `requires` entries echoed as supplied; `requires: null` invalid;
   requirements never show `ecosystem`.
5. Rule 3 "requirements on an upgraded package": only running packages' requirements;
   broken requirements untouched by upgrades allowed; self/duplicate package rules already
   forbid at release; requirement to non-running package makes upgrading holder invalid
   (holds false).
6. Rule 4 closure sets: sets may include multiple packages of one deployment; existing
   plan upgrades of that deployment must remain valid; set cost counted against total
   slots; an exposure pair already in plan is skipped; joint upgrade set may share slot
   groups with plan/deployments; exact fewest-upgrades preference in starting policy.
7. `via` naming across same package names in different ecosystems (requirements are
   same-ecosystem, so cross-ecosystem reach impossible; still dedupe by name); edges from
   broken requirements included; exposure with no top-level roots has `via: []` and is
   still listed.
8. Plan upgrade ordering for multi-upgrade closure sets and mixed requirement-only
   upgrades; lead ruling expected.
9. Stage-2 import release response retrofits: stored responses replay old shape; new GET
   exposures include `via`, exports include `requires: []`.
10. as_of on deployment GET unknown query params / repeated as_of behavior; summary/exposures
    `as_of` bound after legacy floor and after reset; plans' deferred effect only via
    scanner scans.

## Lead rulings + verifier coverage reconciliation (17:02Z)

Lead stage-3 rulings are committed in `ledger/stage-3/lead-rulings.md` (`19c01e2`):
1 starting policy exact walk/closures/tie-break (min cardinality, then lexicographically
smallest sorted `(package, version-order)` tuple preferring oldest); 2 query validation
order `limit`, `after`, `as_of`, `ecosystem`, then deployment ownership; 3 legacy `as_of`
floor persists through later days, stored/restored by stage-3 exports, reset to 0;
4 `requires` validation/echo; 5 rule-3 moved-holder/required semantics per deployment;
6 rule-4 closure sets only when cost < slots; 7 `via` graph algorithm; 8 plan upgrade
ordering (group weight closed desc incl. requirement companions, then deployment_id,
ecosystem, package); 9 legacy import response/shape rules; 10 misc plan/as_of/reset/export
history.

Verifier stage-3 suite is on disk (`a6b71cf`): `checks_s3.py` (12 checks covering
requires validation/echo, via graphs incl. cycles/missing required/same-version lookup,
rule 3/4 spec example, joint+untouched requirements, shared slots/yanks/freezes, as_of
history snapshots+filters, stage-2 import floor, stage-1 import floor+replay, export/
import roundtrip with history/requires, restart requires/via/history, dashboard surface),
`checks_quarter_s3.py` (28-day seeded 4-ecosystem quarter with requirements, yanks,
freezes, tokens, deploys, as_of snapshots and starting-policy loss/policy/order checks),
`timing_check_s3.py`, `dashboard_check_s3.py`, plus carried stage-1/2 checks.

Still not exercised by shipped or on-disk verifier checks (critic focus):
- **R3-01 [MAJOR] Quarter loss on `world_3.make_quarter` profiles:** verifier's quarter
  is a 28-day custom 10-deployment/6-package quarter with a fixed two-requirement pattern.
  Held scoring uses `world_3.make_quarter(seed, profile=standard|shared|staggered)` with
  random same-ecosystem requirement graphs and bundle waves. Critic metric below covers
  profiles on full 200-dep/90-day quarters; build numbers appended after handoff.
- **R3-02 [MINOR] Stage-3 dashboard regression:** verifier carries dashboard_check_s3
  (stage-2 contract); critic should re-run the desktop/narrow first-time-user review on
  the stage-3 build because exposures now include `via` and releases require nothing new.
- **R3-03 [MINOR] Closure-set minimality/search on larger requirement graphs:** verifier
  closure-set checks use small package sets (exhaustive product enumeration). Critic's
  metric runs build plans through `world_3.World` conflict/closing on full generated
  profiles, exercising larger requirement graphs; also watch planner latency at volume.
- **R3-04 [MINOR] Delivery/RUN.md/isolated no-egress:** harness final isolated run +
  manual RUN.md check as before.
- Note: lead ruling 8 plan-order weight for multi-upgrade closure sets attributes weight by
  slot group including requirement-only companions; verifier policy check enforces it; our
  reference planner does not need order for loss, but builder must order upgrades as ruled.

## Metric reference — stage-3 starting policy vs requirement-aware newest joint upgrades

Tool: `/Users/safwaan/dark-factory/seats/critic/metric_stage3.py` (in-process reference
service validated through `world_3.World` rule 3/4 conflict/closing checks and daily
via/exposure comparisons; never product code). Quarters: identical
`world_3.make_quarter(seed, profile=...)` defaults (200 deployments, 8 teams, 60 packages,
400 advisories, 90 days) for profiles `standard`, `shared`, `staggered`, seeds 1 and 2.
`start` implements lead ruling 1 literally (ranked walk, oldest rule-3-allowed single
upgrade, restart, minimum-cardinality closure set, tie-break lexicographically smallest
sorted `(package, ecosystem, version-order)` tuple). `newest` is the single proposed
change: same walk/closure structure but prefers the newest released, non-yanked version
that closes the exposure and can be carried out jointly with requirement repairs (newest
compatible dependency upgrades too), using the same shared-slot costing and rule 3/4
checks.

| seed | profile | starting policy | newest joint-upgrade policy | reduction |
|---:|---|---:|---:|---:|
| 1 | standard | 224,254,905 | 171,447,567 | 23.55% |
| 1 | shared | 321,947,473 | 273,118,822 | 15.17% |
| 1 | staggered | 315,087,379 | 266,256,135 | 15.50% |
| 2 | standard | 190,237,627 | 146,820,589 | 22.82% |
| 2 | shared | 316,175,777 | 271,075,830 | 14.26% |
| 2 | staggered | 301,897,251 | 264,520,136 | 12.38% |
| — | **standard total** | **414,492,532** | **318,268,156** | **23.21%** |
| — | **shared total** | **638,123,250** | **544,194,652** | **14.72%** |
| — | **staggered total** | **616,984,630** | **530,776,271** | **13.97%** |
| — | **all six** | **1,669,600,412** | **1,393,239,079** | **16.55%** |

- Mean held-score formula `100*(start-loss)/start` over these six quarters = **17.28/100**.
- **Single highest-value change proposed:** requirement-aware joint upgrades targeting
  the newest compatible releases — when an upgrade breaks (or has) requirements, include
  the needed companion upgrades in the same joint set, preferring the newest released,
  non-yanked target and dependency versions that satisfy rule 3, instead of the starting
  policy's oldest compatible version. This respects shared-slot costing, rule 3
  requirements, rule 4 closure sets, yanks and freezes (all plans passed `world_3.World`
  checks). Bundle-wave profiles (`shared`/`staggered`) show 12–15% loss reduction;
  standard 23%; all six 16.55%.
- Build losses on the same quarters will be appended once the stage-3 build is committed.
- Note: `newest` currently chooses the first feasible newest target with a minimal
  requirement repair; a planner may additionally group same-version joint sets across
  deployments for shared slots (the starting policy already shares identical groups when
  the same versions are chosen).
