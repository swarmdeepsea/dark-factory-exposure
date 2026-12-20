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

## What I did not do

- No stage-4 features (amendments, withdrawals, late scans, accepted risk, failed
  upgrades, `known` parameter).
- Did not read `stage-4.md`, `world_4.py`, or later-stage material/verifier check code.
- Did not run the supplied harness more than once (host mode, into
  `band-work/checks/exposure-s3-01`) and not after handoff.
