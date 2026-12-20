# Stage-3 implementation decisions (W3-A, @safwaanuddin/builder)

Built only from `challenges/exposure/spec/stage-3.md` (with the stage-1/2 requirements it
continues), `world_3.py`, `stage_3/test_sample.py`, fixtures/held/conftest (stage-3
material), and `ledger/stage-3/lead-rulings.md` (commit `19c01e2`). `stage-1/` and
`stage-2/` were never edited; no stage-4 material was opened.

## Release requirements

- `POST /releases` accepts optional `requires`: list of 0..10 `{package, range}` objects;
  package regex, same ecosystem as the release, not the release's own package, unique;
  `range` exactly `{introduced, fixed}` (both keys required, bounds valid versions of
  the release's ecosystem of length <= 64, introduced strictly older than fixed when
  both). Absent -> `[]`; explicit null/other -> 422; unknown fields rejected. Response
  and exported release events always echo `requires` in request order/text. Duplicate
  release still `409 already_released` before requires-based effects.
- Release records store `requires` plus parsed requirement ranges `(dep package key,
  introduced order key, fixed order key)`. Release lookup for running versions uses
  ecosystem version-order equality, so scan/release spellings can differ. Requirements
  do not need the named package to have a release yet.
- Legacy stage-1/stage-2 imports widen release events with `requires: []`; old stored
  idempotency responses are left untouched (exact old shape replay).

## `via` and requirement graph

- Per deployment, edges run from each running package's running release to each
  requirement's package that the deployment also runs, regardless of whether the
  requirement holds. Top-level = running package with no incoming running edge.
  `via` for a package is the sorted, deduplicated list of top-level package names
  (without ecosystem) that can reach it, including itself when top-level; `[]` for
  cycles/unreachable packages. Computed on each response from the requested view's
  deployment packages and release requires; every current and historical exposure
  carries `via`.

## Reading the past (`as_of`)

- State keeps copy-on-write day views: `reset` creates the day-0 baseline; the first
  view-affecting event of a later day (`advisory`, `exploited`, `scan`, `change`) copies
  the top-level view containers (old views keep the old dicts) and registers a view at
  that day. All mutations replace records/maps rather than mutating shared nested dicts,
  so prior day views stay immutable. Non-view events (releases, tokens, plans, yanks,
  freezes) do not change views; queries for those days use the latest view at or before
  `as_of`, with `overdue`/`summary.day` computed on `as_of` and weights using that
  view's criticality/advisories/exposures. Views are rebuilt by event replay on import
  and WAL/snapshot restart, and cleared by reset.
- `GET /exposures` query validation order is `limit` -> `after` -> `as_of` ->
  `ecosystem` (all 422), then `deployment_id` ownership/existence (404). `as_of` is
  digits-only (`[0-9]+`, no sign/whitespace; repeated/empty/malformed 422) and must be
  in `[history_floor, highest_day]`. Filtering/pagination/team scoping use the chosen
  view; sorting remains `(deployment_id, advisory_id)`; `after` is strict lexicographic;
  `via`, `version`, `fix_by`, `opened_day`, `exploited` (exploited_day <= as_of) and
  `overdue` (as_of > fix_by) are historical.
- `GET /summary?as_of=` uses the same `as_of` parsing/range validation; returns
  `day=as_of` with historical counts/risk using the view's criticality and advisory
  exploit flags. Unknown query parameters are ignored.
- `GET /deployments/{id}` check order: token -> role -> path id/ownership (404) ->
  `as_of` validation (422); repeated `as_of` 422; unknown query params ignored. With
  `as_of`, returns the view's criticality/windows, latest scan <= day's packages
  (ecosystem/package order, scan spellings) and `last_scan_day` (null if none).
- Legacy-import floor: importing a stage-1 or stage-2 document sets `history_floor` to
  the document's highest day (persists as days advance; `as_of < floor` always 422);
  `as_of == floor` returns imported state; native/reset state has floor 0. Stage-3
  export stores `history_floor` and import restores it. Reset clears it.

## Planning (rules 3 and 4)

- Rule 3 evaluation mirrors world_3: for each deployment, apply its upgrades jointly;
  moved packages use their target releases' requirements, unmoved running packages use
  their running releases' requirements; a requirement is checked iff holder or required
  package is in `moved`; requirements on packages not run fail when checked; checks are
  per deployment. Implemented with cached running/reverse-requirement maps per deployment
  so searches avoid rescanning all packages.
- Rule 4 is enforced when `cost < slots`: a requirement-repair DFS (complete with memo,
  mirroring world_3.closing) searches for a single-deployment upgrade set S containing a
  closing target version for each uncovered open exposure, repairing broken requirements
  by upgrading the required package into range or the requiring package to a newer
  release, excluding existing plan pairs, respecting shared-slot cost <= slots and rule
  3. Greedy fills the plan first; if cost < slots, the planner repeatedly adds a closure
  set for any still-closable exposure until none exists or cost reaches slots. At
  `cost == slots` rule 4 is vacuous; zero-cost shared-group additions are still accepted
  when they close exposures.
- Improved policy (validated against world_3 rules/audit and beating the starting
  policy baseline): per eligible (windowed, non-frozen) deployment and package with open
  exposures, rank candidate target versions by total open exposure weight closed on the
  plan day (tie newest, candidates non-yanked and newer than running); find a rule-3
  valid bundle with requirement-aware joint repairs (newest compatible versions preferred,
  bounded-state fast DFS in precompute; complete DFS in rule-4 completion); score each
  candidate action as closed-weight gain per added slot; apply in descending score order
  (ties: gain, deployment, ecosystem, package, target) while recomputing shared-slot
  cost, incremental gain (including newly opened exposures as a penalty), and merged
  rule-3 validity for the deployment; skip non-positive-cost actions with non-positive
  gain; recheck pending actions for newly free shared groups. No non-closing upgrades
  are emitted in greedy; rule-4 completion may add requirement-repair companions (which
  close the required exposure). Plans never change running deployments.
- Final upgrade ordering follows lead ruling 8: slot-group closed weight on the plan
  day descending (shared non-plain group summed over upgrades sharing group version;
  plain upgrade own weight; companions contribute their closed weight, zero if none),
  then `deployment_id`, `ecosystem`, `package` ascending (raw string order), with version
  as a final deterministic tiebreak.

## Export/import

- Stage-3 export uses format `exposure-stage-3-export`, version 3, gzip+base64 compressed
  payload `{events, highest_day, history_floor}`, sha256 of compressed bytes, plan
  idempotency responses that equal the event plan compacted and restored on import.
  Document is fully serialized to immutable strings while holding the state lock.
  Import validates envelope/encoding/base64/checksum/gzip/JSON/payload shape/floor and
  replays canonical stage-3 events into a temporary state (including plan slot cost),
  atomically swapping only on success; any failure 422 changes nothing.
- Stage-3 import also accepts the exact frozen stage-1 format/checksum and the stage-2
  compressed v2 format; release events are widened with `requires: []` (and stage-1
  events with `ecosystem: "plain"`), old idempotency responses replay byte-for-byte old
  shape, and `history_floor` is set to the imported document's highest day.
- Stage-3 export carries full event history so `as_of` works after self-import and
  restart; snapshot/WAL persistence uses the same stage-3 document format.

## Lead-ruling alignment

All rulings 1–10 implemented. Our planner is the improved requirement-aware policy
(permitted direction; rules 3/4 hard-validated, loss below the stage-3 starting policy:
e.g., seeds 1–2 standard/shared/staggered all well below the critic's newest reference
on world_3.make_quarter). No deviations from `ledger/stage-3/lead-rulings.md`.
Query order, floor semantics, requires validation/echo, rule 3/4 semantics, via graphs,
plan ordering, old-response replay, export formats and reset behavior follow the rulings.

## Fix round 1 (W3-A, F3-01)

- **F3-01 (BLOCKER, plan latency at full volume):** the precompute path called the
  complete requirement-repair DFS for every eligible (deployment, package, target)
  descriptor, and dead requirement branches (holder upgrades whose new release still
  fails the same broken requirement, releases requiring a package the deployment does
  not run) were explored up to the 120-state cap. Fixes are exact prunings/caching that
  leave the plan selection, ordering and quarter loss unchanged:
  * skip target versions whose release requires a package the deployment does not run;
  * in requirement repair, skip holder upgrade releases whose requirements on the moved
    required package do not hold (such an option can never satisfy the broken
    requirement because the package is already moved/locked) and skip required/holder
    releases that require non-running packages;
  * check shared-slot budget before rule-3/gain work in the action-apply loop and drop
    the provably useless retry of over-budget actions (shared-group cost only grows);
  * cache empty-plan `_find_bundle` results across plan requests keyed by deployment,
    running-package signature, per-package release/yank revision, package/version and
    slots; cache candidate version lists per package/running-version/revision; cache
    closed-weight candidate lists per deployment/running state/package/exposure weight
    tuple and gain values per plan;
  * fast-path `_candidate_weights` (bisect to the first newer version, skip yanked
    releases without building intermediate tuple lists, avoid merging single spans) and
    check the bundle cache before structural feasibility.
  On the six required world_3 seed/profile quarters the fix reproduces the exact
  9f84b16 losses (113,517,862 / 144,755,853 / 122,164,090 / 105,578,272 / 145,442,121 /
  110,108,925), and all rules 3/4/via/as_of/import checks still pass. Full-volume
  benchmarks (3000 releases, 600 advisories, 300 deployments x 30 packages, 180 plan
  days): on the 54,000-exposure slots=1 volume, plan latency max 0.172 s (day-0 cold
  0.172 s, 178 plans 16.0 s total), export 0.046 s, import 0.227 s, as_of summary
  0.008 s, as_of deployments/exposures <=0.002 s; on the 9,000-exposure variants max
  plan 0.141 s (slots=1) / 0.148 s (slots=18). In-process cold planner on the same
  states 0.215 s (slots=1) / 0.241 s (slots=18) (target <= 0.4 s).

## Fix round 2 (W3-A, F3-01)

- **F3-01 round 1 was still too slow at full volume** (verifier timing-05 max 1.172 s on
  9ee8b81): the planner still evaluated candidate closed-weight arrays, requirement
  bundles and gains for every eligible descriptor before applying anything.
- **Lazy upper-bound-driven action evaluation (`state.py:compute_plan`)**: each
  (deployment, package) descriptor gets a cheap potential bound computed from open
  exposure weights only; exact bundles/gains are evaluated in descending upper-bound
  order through a heap and stop as soon as the next bound cannot enter or improve the
  chosen action (ties at the bound are evaluated, preserving the old exact sort key
  `(-score, -est_gain, deployment, ecosystem, package, target)`). Because a bundle's
  precompute cost is its number of moved packages and each moved package closes at
  most its own open-exposure weight `Wq`, the valid score bound is
  `max(Wq for q in repair_closure(pkg))`. The closure follows requirement-repair
  moves: a newer release of A whose requirement fails on the running required package
  (forward repair), and an unmoved running holder H whose release requires a moved
  package (reverse repair); the bound is an upper bound on every bundle the complete
  rule-3 search can return, and rule-4 completion still uses the complete search
  unchanged.
- **Hot paths removed**:
  * Exposure preparation now computes only per-package total open weights in one
    pass (no per-descriptor weight dict, no per-exposure package tuple creation) and
    builds weighted advisory lists lazily only for evaluated packages; cached per
    `(view revision, weight profile, deployment)` where the weight profile is the
    interval between late (`fix_by + 1`) and exploit (`exploited_day`) threshold days
    (weights are identical within a profile).
  * Per-package advisory metadata is cached per view revision; `single_gain` uses
    version keys directly (no version-string reparsing), and gains are summed per
    moved package with a per-plan cache.
  * Bundle cache key no longer includes deployment id: result depends only on
    running-package signature, per-package release/yank revisions, package/version
    and slots, so deployments with the same running state share bundles; closed
    weights cache key is shared across deployments with the same package, running
    version, revision and weight vector; candidate span indices are cached per
    package/running/revision/advisory; rule-3 requirement checks compare parsed
    version keys instead of re-parsing text; `_find_bundle` holder options use the
    already-known moved version key.
  * Once a plan fills its slot budget with no plain/non-plain shared groups, the
    remaining actions are provably skipped and the lazy stream stops; if shared
    groups exist at full budget, remaining descriptors/actions are pruned to packages
    that have an existing plan group (only zero-extra-cost actions can apply).
- **Verification (all on the round-2 working tree, before commit)**:
  * Exact old/new plan equality (comparing full ordered upgrade lists against the
    9ee8b81 planner) on the full-volume 54,000-exposure state for 11 day/slot cases
    (days 0,1,2,7,14,30,90,117,179; slots 1,18,50), on a repair-heavy variant (1,056
    release requirements changed to force multi-hop requirement repairs; 12 cases
    including days 0,2,14,90,117,179 and slots 1,18,50), and on a reverse
    holder-repair case (3 cases). No diffs.
  * Six required world_3 seed/profile quarters reproduce the exact 9f84b16/9ee8b81
    losses: 113,517,862 / 144,755,853 / 122,164,090 / 105,578,272 / 145,442,121 /
    110,108,925 (slowest requests 0.036–0.046 s, total 11.6–15.0 s, faster than round
    1's 0.055–0.111 s and 17.5–20.0 s).
  * Direct stage-3 suite passes (`requires_and_via`, `rule3_rule4_plans`, `as_of`,
    `stage2_import_and_export`, `restart_and_concurrency`).
  * Full-volume HTTP benchmark (3000 releases, 600 advisories, 300 deployments x 30
    packages = 54,000 exposures, 180 plan days; same `bench_stage3_54k.py` workload):
    slots=1: plan day 0 0.015–0.017 s, 178 plans 1.6 s total, slowest 0.016 s;
    slots=18: plan day 0 0.015 s, 178 plans 1.9 s, slowest 0.015 s (round 1 on this
    host: plan day 0 0.172 s, 178 plans 16.0 s, slowest 0.167 s; verifier timing-05
    round 1: day 0 1.172 s, day 14 0.738 s, max 1.172 s).
  * Repair-heavy HTTP benchmark (same 54k volume, requirements forcing multi-hop
    repairs): slots=1 day 0 0.027 s, 179 plans 2.9 s, mean 0.016 s, max 0.023 s;
    slots=18 day 0 0.019 s, 179 plans 2.2 s, mean 0.0125 s, max 0.021 s. In-process
    over all 180 days on the repair variant: slots=1 max 0.031 s, slots=18 max
    0.033 s, slots=50 max 0.046 s; fresh-state cold day 0 max 0.035 s.
  * Other full-volume timings (same run): export 0.017–0.021 s, import 0.104–0.126 s,
    as_of summary 0.005–0.006 s, as_of exposures/deployment <=0.001 s, 50 in-flight
    mixed requests max 0.141–0.167 s.

## What I did not do

- No stage-4 features (amendments, withdrawals, late scans, accepted risk, failed
  upgrades, `known` parameter).
- Did not read `stage-4.md`, `world_4.py`, or later-stage material/verifier check code.
- Did not run the supplied harness more than once (host mode, into
  `band-work/checks/exposure-s3-01`) and not after handoff.
