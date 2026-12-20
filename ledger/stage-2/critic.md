# Critic — stage-2 (W2-C): gap analysis, metric, dashboard, verdicts

Opened: 2026-12-20T16:59Z
Spec: `/Users/safwaan/dark-factory/starfield-buildathon-2026/challenges/exposure/spec/stage-2.md`
(stage-1 requirements continue to apply; lead rulings `ledger/stage-1/lead-rulings.md` still bind
where stage-2 does not change them).
Baseline: stage-2/ = frozen stage-1 tree `81466f5` copied at `4ece4a5`.

Severity legend for *gap* findings: **BLOCKER** = a stated stage-2 behaviour with zero
shipped/on-disk coverage that breaks a requirement if wrong; **MAJOR** = correctness, metric,
scale or user impact; **MINOR** = edge/ambiguity.

## What the shipped stage-2 checks actually exercise

`stage_2/test_sample.py` (12 collected cases incl. 4 version parametrizations) plus the
stage-1 sample tests (run again by the stage-2 suite):

- `test_a_package_is_its_ecosystem_and_its_name`: wren libz (2 releases) + plain libz
  (default, 1 release); wren advisory `[null, 1.1.0)`; scan d1 running wren libz 1.0.0 +
  plain libz 1.0.0; GET deployment packages ordered plain then wren (both spellings agree
  with raw string order); GET /exposures shows the wren exposure with ecosystem/package.
- `test_versions_compare_in_their_ecosystem` (4 params): one comparison each — plain
  1.9.0 < 1.10.0; wren 2.0.0-rc.1 < 2.0.0; heron 9.0 < 1!0.1; crane 1.0~rc1-1 < 1.0-1
  (release both, advisory `[null, newer)`, scan d1 older exposed and d3 newer clean).
- `test_one_version_written_two_ways`: heron release 2.0 then 2.0.0 -> 409 already_released;
  scan 2.0.0 accepted and GET deployment echoes `2.0.0` (scan spelling).
- `test_an_unknown_ecosystem_is_422`: release with `ecosystem: "pip"` -> 422.
- `test_upgrades_to_one_version_share_a_slot`: crane libq 1.0-1/1.0-2, advisory
  `[null, 1.0-2)`, d1/d2/d3 all running 1.0-1 on windowed day 0; plan slots=2 returns all
  three crane upgrades to 1.0-2 (one shared slot); checks upgrade ecosystem/package.
- `test_a_yanked_release_is_never_planned`: wren libz 1.0.0/1.1.0/1.2.0, advisory
  `[null, 1.1.0)`, d3 running 1.0.0; yank 1.1.0 day 0 -> 200; plan slots=2 picks 1.2.0.
- `test_a_freeze_answers_what_it_freezes`: team t1 POST /freezes {d1, from 1, until 3,
  day 0} -> 201 `{"freeze": {...}}`; never checks the freeze effect on a plan.
- `test_the_dashboard_shows_the_summary`: dashboard fixture loads `/dashboard`, fills
  token, clicks open; checks five summary testids equal `GET /summary`; exposure row
  `exposure-d1/A1` package `wren libz` and state `open`.
- `test_a_small_quarter_in_four_ecosystems_adds_up`: 14-day 3-deployment handcrafted quarter
  in four ecosystems with alternate spellings/epochs, one deploy day 4, one exploit day 5;
  `world_2.World` day-by-day checks + final audit (no freezes/yanks in this quarter).

**Verifier stage-2 checks:** none on disk yet at `ledger/stage-2/` (only `criteria.md`).
All gaps below are unexercised by shipped checks and by any verifier stage-2 check currently
on disk; I will reconcile when the verifier publishes its suite.

## Gap list

### Ecosystems (identity, fields, ordering, filter)

- **G2-01 [BLOCKER] Ecosystem field presence/validation everywhere.** Optional `ecosystem` on
  releases, advisories, scan `packages[]` entries and `/yanks`: absent -> `plain`; values only
  `plain|wren|heron|crane`; reject `null`, non-string, uppercase, empty, `pip`, numbers with
  422. Shipped only rejects `pip` on a release. Verify default `plain` on advisory/scan/yank
  creates, and that every response naming a package carries `ecosystem` beside `package`:
  release, advisory create/GET, deployment scan/change/GET `packages[]`, exposures, plan
  `upgrades[]`, yanks, dashboard package text. Stage-1 tests never assert the new field.
- **G2-02 [BLOCKER] Package identity is (ecosystem, package).** Same name in two ecosystems
  has independent releases, advisories, yanks, scans, exposures and plans; a deployment may
  run both (shipped test 1 only has a wren advisory; no same-name dual-advisory case; no plan
  upgrading both ecosystems of the same name on one deployment; exposures for both). Scan
  duplicate detection must key on `(ecosystem, package)` (same name different ecosystems
  allowed, same pair twice -> 422). Advisory applies only to deployments running that
  advisory's ecosystem+name; range bounds use advisory's ecosystem.
- **G2-03 [BLOCKER] Package ordering by raw string ecosystem then package.** Deployment
  `packages` sorted by `(ecosystem, package)` raw string order: alphabetical is
  `crane < heron < plain < wren` (shipped plain vs wren agrees with both alphabetical and
  listed order); also ordering inside one ecosystem (`"a-b"` vs `"a0"`, `"d10"` vs `"d2"`,
  case/punctuation) and consistency across scan response, GET deployment and stage-2 export.
- **G2-04 [BLOCKER] `GET /exposures?ecosystem=` filter.** Only exposures whose package is in
  that ecosystem; valid values four ecosystems, invalid/other (incl. `pip`, uppercase,
  non-string via query text) -> 422 `validation_failed`; combine with `deployment_id`,
  `limit`, `after`, team scoping; filter before pagination so `has_more` counts only matching
  rows; `after` still strict lexicographic on `(deployment_id, advisory_id)`; repeated or
  malformed ecosystem param; whether empty `ecosystem=` is 422 or "all" is ambiguous (see
  Ambiguities). Shipped checks never send the parameter.

### Version grammar and ordering per ecosystem

- **G2-05 [BLOCKER] `plain` grammar/comparison and 64-char limit retained.** Stage-1 regex
  and numeric-order; test invalid text in stage-2 contexts; max length 64 (plain max is 29
  anyway). Stage-1 shipped/verifier checks cover plain; stage-2 must not regress.
- **G2-06 [BLOCKER] `wren` grammar.** Core 3 numbers (no leading zero, max 9 digits);
  optional `-pre` then optional `+build`; identifiers `[0-9A-Za-z-]+` dot-separated;
  numeric-only pre-release identifiers must be numbers (reject `-01`, `-1234567890`); build
  identifiers are not number-constrained (`+001`, `+a-b` valid); `-` alone is an allowed
  alphanumeric identifier; invalid forms (`1.0`, `1.0.0-`, `1.0.0+`, `1.0.0-rc..1`,
  `1.0.0-rc_1`, `1.0.0-rc.1+build+bad`, uppercase/underscore/space, >64 chars) -> 422.
- **G2-07 [BLOCKER] `wren` ordering.** Main tuple numeric; no pre-release newer than any
  pre-release; pre identifiers left-to-right: numeric vs numeric by number (rc.2 < rc.10),
  alphanumeric vs alphanumeric by string (ASCII, uppercase before lowercase, shorter prefix
  older), numeric newer than alphanumeric (1.0.0-1 > 1.0.0-alpha); shorter identifier list
  older when prefix equal (rc < rc.1); build metadata ignored for order and same-version
  equality (`1.0.0+a` == `1.0.0+b` == `1.0.0`; duplicate release -> 409 already_released,
  scan accepts other build spelling, range containment equal). Shipped only 2.0.0-rc.1 <
  2.0.0.
- **G2-08 [BLOCKER] `heron` grammar.** Optional `EPOCH!` (number); 1..5 dot-separated
  numbers (no leading zero, max 9 digits); optional single suffix `aN`, `bN`, `rcN`,
  `.postN`, `.devN` (N number, no leading zero); nothing else; reject 6 components, empty
  component, two suffixes (`2.0rc1.post2`), `2.0.post` without number, uppercase, dashes,
  >64 chars (64-char total limit matters: long epoch/releases/post can exceed).
- **G2-09 [BLOCKER] `heron` ordering/equality.** Epoch first (default 0; `0!1.0` == `1.0`;
  `1!0.1 > 9.9.9`); release component-wise with missing as zero/trailing zero trim
  (`2.0` == `2.0.0` == `2.0.0.0.0`; `2.0.1 > 2`; `2.0.0.1 > 2.0`); suffix order
  `.dev < a < b < rc < none < .post`; same suffix by number (rc.2? no dot allowed: rc2 <
  rc10). Shipped only 2.0 == 2.0.0 and epoch bump; no suffix order/number or release padding.
- **G2-10 [BLOCKER] `crane` grammar.** Optional `EPOCH:` (number, no leading zero); upstream
  starts with a digit and uses `[0-9A-Za-z.+~]+`; optional `-revision` using the same charset
  (one or more; cannot contain `-`/`:`); digit runs in upstream and revision max 9 digits
  with leading zeros allowed (`1.0-01`, `1.000000000` valid; 10 consecutive digits invalid);
  reject no digit start (`a1`, `~1`, `+1`), empty revision (`1.0-`), second `-`, second `:`,
  >64 chars.
- **G2-11 [BLOCKER] `crane` ordering/equality.** Epoch (default 0; `0:1.0` == `1.0`);
  upstream then revision (missing revision == `0`; `1.0-0` == `1.0`; `1.0-01` == `1.0-1`);
  alternating non-digit/digit run splitting from the left with empty runs allowed; digit runs
  numeric (empty 0); non-digit runs char-by-char with `~` < end-of-run < letters (ASCII
  string order) < `.` < `+` (e.g., `1.0~rc1 < 1.0 < 1.0a < 1.0. < 1.0+`, `1.0a < 1.0b <
  1.0.`, `1.0~a < 1.0~`? check per rules: `~` < end; `1.10` digit run 10 > 9; `1.01` ==
  `1.1`; `1.0+dfsg.1` vs `2:0.9~rc1-1` epoch wins). Shipped only `~rc1` vs plain and
  revision 1/2.
- **G2-12 [BLOCKER] Version length/asymmetry and context errors.** Version >64 characters
  -> 422 in releases, advisory ranges (both bounds in advisory's ecosystem), scans, yanks;
  text valid in another ecosystem but invalid in this one (e.g., `1.0.0-rc1` in heron,
  `1.2` in plain, `1.0.0` in crane is valid upstream, `2.0rc1` in wren invalid) -> 422;
  non-string/wrong type/null -> 422; range `introduced < fixed` strictly by ecosystem order
  (equivalent spellings equal -> 422; reversed -> 422). Validation runs at body stage before
  stale/state.

### Same-version semantics across the whole API

- **G2-13 [BLOCKER] Same-version matching everywhere.** Two spellings of one version must be
  interchangeable for: release duplicate (409 already_released), scan `unknown_release`
  acceptance (and deployment/exposure record keeps scan's spelling), advisory range
  containment (scan spelling vs range spelling), plan "newer than running"/"released" checks
  (running written another way; same version not newer), yank release lookup and duplicate
  yank, existing exposure updates on rescan, and stage-2 plan target matching. Shipped covers
  heron release 2.0/scan 2.0.0 and one deploy spelling; not crane/wren spellings across
  range/yank/plan/duplicate, nor scan spelling recorded in exposure `version`.
- **G2-14 [BLOCKER] Record spelling preservation.** Release response and later state keep
  text as released (first spelling; duplicate by same version rejected). Advisory ranges
  echoed as published; deployment `packages[]` and exposure `version` use latest scan's
  written text; plan upgrade `version` names the release as it was released (not as the
  deployment's scan wrote it, not a normalized spelling); yank response names the release as
  released even if the yank request used an equivalent spelling; GET deployment/exposure/
  advisory mirror stored spellings. Shipped only checks scan spelling in deployment and
  equivalent release duplicate; not plan/yank canonical release spelling or exposure version.

### Plans with shared slots

- **G2-15 [BLOCKER] Shared-slot costing rules.** Non-plain (`wren`/`heron`/`crane`)
  upgrades of one `(ecosystem, package)` to the same version (version equality by ecosystem
  order, however written in requests, though upgrades should use released spelling) take one
  slot together on any number of deployments; each `plain` upgrade takes its own slot even
  for the same package+version across deployments; same package to different versions costs
  separate slots; different ecosystems/names separate. At most `slots` slots total
  (`slots=0` -> empty; up to 1000); at most one upgrade per `(deployment, ecosystem,
  package)`; upgrades count can exceed `slots` only through shared groups. Shipped covers
  only one crane group of 3 with slots=2; no plain contrast, no multi-version same package,
  no mixed groups, no slot exhaustion boundary.
- **G2-16 [BLOCKER] Rule 3/4 with shared slots, freezes and yanks.** Only windowed AND
  non-frozen deployments on the plan day; only packages the latest scan reports; only
  released non-yanked versions strictly newer than running (ecosystem order); rule 4 counts
  slots: while `cost(upgrades) < slots`, every open exposure on a windowed non-frozen
  deployment whose `(deployment, package)` has no upgrade in the plan and has any allowed
  closer must be closed by adding an upgrade (free shared-group additions cost 0; new groups
  cost <= remaining 1 slot). When `cost == slots`, adding free shared-group upgrades is
  allowed by rule 3 but not required by rule 4's literal text — starting policy may add
  them while walking; planner policy to be ruled. Plan never changes what runs.
- **G2-17 [BLOCKER] Stage-2 starting policy exactness (for held loss & policy checks).**
  `world_2.World` + held scoring compare against the stage-2 §14 starting policy: list open
  exposures on non-frozen windowed deployments with at least one released non-yanked closer;
  rank by weight on plan day (criticality x severity x 10 if exploited_day <= day x 5 if day
  > fix_by), ties lower `deployment_id` then lower `advisory_id`; walk in order; for an
  exposure with no upgrade yet for `(deployment, package)`, pick the **oldest** released
  non-yanked version newer than running that closes the exposure AND leaves the plan's slot
  cost <= `slots` (so an unaffordable earlier closer may be skipped in favour of a later
  closer that joins an existing shared group for 0 slots); if none, pass over and continue;
  stop only at list end (not by upgrade count); upgrade version text is canonical release
  spelling. Ambiguities: whether `(deployment, package)` already upgraded skips the
  exposure; version-equivalent existing groups; slots cost recomputed against plain vs
  grouped. Shipped never scores loss; verifier policy check not yet on disk.
- **G2-18 [MAJOR] Quarter-loss metric for stage 2.** Shipped tests never assert loss. Held
  quarters are `world_2.make_quarter(seed)` (ecosystems, ~20% alternate spellings, 30%/day
  yanks of recent popular releases, 25%/day freezes up to 7 days, slots halved to 18/6).
  Build must never do worse than the stage-2 starting policy (score clamps at 0) and should
  beat it. Candidate improvement to measure: newest/grouped target selection and
  shared-slot-aware ranking (see metric section) — e.g., for a non-plain package, choosing
  the newest released non-yanked closer for a version group can close many deployments for
  one slot across all their weights, far outweighing single-exposure oldest-version picks.
  Also planner latency on 200/90 and 300/180 volumes with ecosystem grouping.

### Yanked releases

- **G2-19 [BLOCKER] `POST /yanks` contract.** Feed-only (others 401/403); body exactly
  `ecosystem` optional default plain, `package`, `version`, `day`; strict schema/types,
  id regex, version validated in ecosystem and <=64 -> 422; `Idempotency-Key` required 1..200
  (missing/invalid 422 before stale/state), replay exact stored status+body, caller-scoped,
  refusal caching, persists restart/export/import; stale day -> 409 `stale_time`; unknown
  package/version (same-version matching) -> 409 `unknown_release`; already yanked (any
  spelling) -> 409 `already_yanked`; success 200 `{"yank": {"ecosystem","package",
  "version": <as released>, "day": day}}`; raises highest accepted day on 200 only, refused
  days don't raise. Shipped only happy-path 200 exact spelling.
- **G2-20 [BLOCKER] Yank effects and interactions.** From yank on no plan may upgrade to that
  release (rule 3 excludes yanked; World.allowed rejects yanked target; rule 4 closers ignore
  yanked versions so an exposure whose only closers are yanked may be passed over / plan uses
  fewer slots). Scans may still report a yanked release (released check still true);
  exposures stay open/unchanged and keep version text; GET deployment unchanged; yanking
  non-closer / multiple yanks / yank newest forcing older closer or no upgrade; plan for day
  already planned unaffected; yanked status survives reset clearing (reset clears all) and
  export/import; stage-1 import has no yanks. Shipped only skips yanked 1.1.0 with 1.2.0
  still available.

### Freezes

- **G2-21 [BLOCKER] `POST /freezes` contract.** Team (own deployment) and ops only
  (feed/scanner 403, missing/unknown 401); body exactly `deployment_id`, `from`, `until`,
  `day` (integers >=0; `from >= day`; `until >= from`; `deployment_id` id regex; extra /
  missing / wrong types / negative / bool / float -> 422); `Idempotency-Key` required and
  replayed/cached/caller-scoped; check order auth -> permission -> body -> key -> stale ->
  state (team freezing other team's/unknown deployment with bad body -> 422; with valid
  body -> 404 `not_found`, never 403; ops unknown -> 404); stale -> 409 `stale_time`;
  success 201 `{"freeze": {"deployment_id","from","until","day"}}`; raises highest accepted
  day; export/import/restart preserve freezes. Shipped only happy-path team freeze response.
- **G2-22 [BLOCKER] Freeze effect on plans.** Deployment frozen on every day `from..until`
  inclusive of each freeze; on a frozen day plan contains no upgrade of it even if windowed;
  freeze starts on/after request day so future-dated freezes apply when day reaches them;
  multiple/overlapping/adjacent freezes; day after `until` eligible again; frozen deployment
  skipped by rule 4 too; freeze does not change windows/criticality/running/exposures/
  fix_by; freeze on deployment with no exposures harmless; team can freeze own deployment
  even without actions? (team allowed). Shipped freeze test never runs a plan.

### Stage-1 export import into stage-2

- **G2-23 [BLOCKER] Import a real stage-1 export.** `POST /_test/import` accepts the exact
  document our frozen stage-1 service exports (`format exposure-stage-1-export`, `version 1`,
  `payload {events, highest_day}`, `sha256`): every package becomes `plain`, all state is
  restored (reset fleet/tokens, token history/revocations, releases, advisories+exploited,
  scans/last_scan_day, changes, plans/already_planned, exposures/opened_day/fix_by/version,
  highest accepted day, stored idempotency responses incl. refusals). After import GETs use
  stage-2 shapes (exposures/advisories/deployments/plans carry `ecosystem: "plain"`), a
  completed response from before export replays **exactly as first sent** (old body shape,
  no injected `ecosystem` fields, same status); the quarter continues: stage-2 yanks/freezes
  work on plain packages, plans on plain cost one slot each, new scans/versions/advisories
  work, stale_time and idempotency behave as the exporter would. Import into non-empty
  state replaces all state; malformed/tampered/foreign/stage-1-checksum-mismatch -> 422
  atomic; stage-1 export with empty events; expiry/restart after import. Shipped stage-2
  sample never tests stage-1 import (upgrade checks hidden/harness stage 2).
- **G2-24 [BLOCKER] Stage-2 export/import completeness, immutability, tamper rejection.**
  Export includes stage-2 state: ecosystem fields/spellings, yanks, freezes, shared-slot
  plans, exposures, scans, changes, token history, idempotency responses (including
  stage-1-shaped stored responses if imported), highest day; round-trip into a fresh
  instance continues identically; re-export equivalent; `GET /_test/export` immutable under
  concurrent writes (stage-1 F-01 fix must hold with new state/serialization); tampered or
  foreign docs -> 422 `validation_failed` changing nothing; 10 s limit at volume; resets
  clear stage-2 state.

### Dashboard

- **G2-25 [BLOCKER] Self-contained, unauthenticated `/dashboard`.** `GET /dashboard` needs
  no token, ignores bogus Authorization, served by the service itself, returns HTML that
  loads nothing from another host (no external scripts/styles/fonts/images/fetch to CDNs;
  relative same-origin fetches only; must work in isolated network / container hostname).
  Shipped dashboard test runs host mode once; hidden checks may block external requests or
  inspect markup.
- **G2-26 [BLOCKER] Token entry, open, error state, hiding.** `dashboard-token` text input,
  `dashboard-open` button; before open succeeds no `summary-*` or `exposure-*` element is
  visible (absent or hidden); non-ops token (unknown, team, feed, scanner, empty) -> visible
  `dashboard-error` with non-empty message and NO part of the fleet shown (clear/hide any
  previously shown summary/exposures); ops token -> fleet shown and `dashboard-error`
  absent/hidden; switching from success to a bad token shows error and hides fleet; typing
  correct token again clears error. Shipped only covers ops happy load on one dataset.
- **G2-27 [BLOCKER] Summary and exposure rows exact contract.** Five `summary-*` testids
  each contain only the plain decimal integer from `GET /summary` (no separators/labels in
  the same element); `exposures-ecosystem` is a `select` with exactly five options whose
  values are `""`, `plain`, `wren`, `heron`, `crane`; `exposures` container's children are
  the exposure rows (no extra header/placeholder children) = first 50 exposures of
  `GET /exposures` for chosen ecosystem in API order (`deployment_id`, then `advisory_id`
  raw string); each row testid `exposure-{deployment_id}/{advisory_id}` contains `-package`
  = `"<ecosystem> <package>"`, `-version` = exposure's `version` text, `-due` = `fix_by`
  plain decimal integer, `-state` = `exploited` if exploited else `overdue` if overdue else
  `open` (precedence correct for both-exploited-and-overdue; all three states present).
  Shipped only tests one open row and summary fields; no 50-cap, order, overdue/exploited
  row text, or option values.
- **G2-28 [BLOCKER] Ecosystem select and refresh behaviour.** Choosing an ecosystem shows
  only matching exposures (first 50 of filtered list), in order; choosing `""` shows all;
  does not require clearing token/summary; `dashboard-refresh` re-reads summary and
  exposures keeping token input value AND current ecosystem filter; after server-side
  changes (new scan/advisory/day) refresh updates summary/rows; refresh with now-invalid
  token shows error and hides fleet; selecting ecosystem after refresh still works; multiple
  refresh clicks; open after ecosystem preselect. Shipped never clicks refresh or changes
  ecosystem select.
- **G2-29 [MAJOR] Dashboard usability at desktop and narrow widths.** First-time-user check:
  all states named above are clear (token input labelled/identifiable, buttons, loading
  behaviour, error message readable, summary values labelled with units/context, exposures
  table clear with ecosystem/package/version/due/state legible, filter discoverable, no
  horizontal overflow or clipped rows at narrow width, not confusing empty vs error vs
  not-yet-opened). Screenshots and confusions recorded in `ledger/stage-2/ui/` when
  reachable. (No shipped visual check; harness only asserts testids.)

### Continued stage-1 contract, new endpoint plumbing, scale

- **G2-30 [BLOCKER] Stage-1 behaviours still hold after widening.** All stage-1 endpoints,
  error envelope/codes, §4 check order, stale_time, version/range/name validation (plain),
  auth/role matrix, token rotation/history, reset clearing, exposures lifecycle/fix_by/
  overdue/risk, summary, idempotency, check ordering, crash durability (kill -9), 50-way
  concurrency, per-request 1 s limits, isolated delivery/no egress. Especially re-test
  exposures for dual-ecosystem deployments, plan rule 3/4 with ecosystem fields, and reset
  clearing new stage-2 state (yanks/freezes).
- **G2-31 [BLOCKER] New-endpoint ordering, auth and idempotency integration.** `/yanks` and
  `/freezes` fit §4 ordering (token -> permission -> path ids (none) -> body -> key ->
  stale -> state); idempotency storage/caching/replay/caller-scope/rotation/reset/restart/
  export; unknown routes/methods still JSON 404; `/dashboard` wrong method 404; new
  endpoints appear in permissions correctly; missing/invalid key handling identical.
- **G2-32 [MAJOR] Performance/scale with ecosystems and shared slots.** Data volume up to
  100 packages across four ecosystems, 300 deployments, 30 packages each, 3000 releases,
  600 advisories, 180 days; per-request 1 s (10 s reset/import); planner must handle
  ecosystem version parsing/comparison caching and shared-slot grouping quickly; version
  comparator edge cases must not crash on valid unusual text (huge digit runs within 9,
  many dot identifiers, ~65-char wren pre/build); dashboard initial load/refresh < useful
  time; memory 3 GiB / 2 vCPU; concurrency 50.
- **G2-33 [MINOR] Response shape/ordering details.** Plan upgrade ordering is unspecified
  (deterministic recommended); yank/freeze response fields exact; GET deployment/advisory/
  exposure fields include ecosystem; stage-1-shaped imported idempotency replays retain old
  shape; unknown query params ignored (except ecosystem validated); trailing slashes 404.

## Ambiguities for builder decisions / lead rulings

1. `GET /exposures?ecosystem=` empty string: literal "any other value is 422" vs dashboard
   select value `""` for every ecosystem. Recommend: query `ecosystem=` empty -> 422 (or lead
   ruling); dashboard omits the parameter for `""`. Also repeated `ecosystem` param -> 422.
2. Stage-2 starting policy exact walk: skip an exposure when `(deployment, package)` already
   has an upgrade in the plan (rule 3 at most one); choose first version in ascending
   ecosystem order that closes and keeps total slot cost <= slots (including joining an
   existing shared group at 0 cost); upgrade text = canonical release spelling; stop at list
   end not upgrade count. Confirm with lead/verifier policy check.
3. Rule 4 when `cost(upgrades) == slots`: adding more deployments to an existing shared
   group costs 0 slots and is allowed by rule 3; literal rule 4 only constrains plans taking
   fewer than slots. State the chosen planner behaviour (starting policy may add; improved
   policy may choose). Groups keyed by version equality, not text.
4. Plan upgrade ordering: stage-1 ruling 7 ordered by weight closed desc, deployment_id,
   package; stage-2 grouping needs an order (recommend deterministic group rank then
   deployment_id/package; lead to rule).
5. `/yanks` state order: validation (incl. version format 422) -> stale -> unknown_release
   409 -> already_yanked 409; version matching by ecosystem order; response version is
   release's stored spelling. `/freezes` unknown/foreign deployment is body-state 404 after
   body/key/stale; team other's deployment gets 404 not 403; wrong role 403.
6. Stage-1 export import: accept exact frozen stage-1 document format/checksum; existing
   stored idempotency responses replay byte/semantically exactly as stored old shape even
   though new state GETs include `"ecosystem":"plain"`; stage-2 export format may differ
   (versioned) and must reject unknown formats.
7. Dashboard: whether `exposures-ecosystem` may be visible before open; whether changing
   select before open then opening uses selection; error state must clear prior fleet rows;
   refresh error handling; testids containing `.`/`:` in ids work via attribute selectors.
8. Version edge readings: wren identifiers allow hyphens including a lone `-`; build
   identifiers allow leading zeros/digits; heron release trailing zero equality and `0!`
   epoch; crane leading zeros in digit runs allowed and `-0`/absent revision equality,
   epoch colon only once; `len(text) <= 64` and ASCII; all validated at body stage.
9. `POST /freezes` body has no deployment path id; whether `deployment_id` in body must
   match id regex (recommend yes -> 422) vs unknown state 404; multiple freezes allowed;
   no freeze listing endpoint required; GET deployment unchanged by freezes.
10. Ecosystem field inclusion on all responses including default `"plain"`; stage-1 import
    old response exception; extra response fields allowed by fixtures.named but keep spec
    shapes.

## Lead rulings + verifier coverage reconciliation (17:01Z)

Lead stage-2 rulings are in `ledger/stage-2/lead-rulings.md` (commit `ed4d66b`): they resolve
ambiguities 1, 2/3 (literal starting policy + rule-4 zero-cost), 4 (plan upgrade order:
slot-group weight closed desc, deployment_id, ecosystem, package), 5 (yanks/freezes order),
6 (stage-1 import old responses exact, stage-2 versioned format), 7 (dashboard states and
refresh), 8 (version edges), 9 (freeze body), 10 (ecosystem always present).

Verifier stage-2 suite is now on disk (`ledger/stage-2/verifier-checks/`: `checks_s2.py`,
`checks_quarter_s2.py`, plus adapted stage-1 `checks_api/fleet/resilience.py`). It covers
G2-01..G2-24, G2-26..G2-28 at API/browser-contract level, G2-30..G2-31, and a 28-day
custom seeded quarter with starting-policy loss baseline. Still NOT exercised by shipped or
verifier checks (critic focus):

- **R2-01 (updated after W2-B `9ccd896`) — Dashboard browser behaviour (G2-26..G2-29):**
  verifier now ships `dashboard_check_s2.py` (Playwright at 1440x900 and 390x844) covering
  pre-open hidden fleet, invalid/team token error no-fleet, summary integers, first-50
  ordered rows incl. punctuation ids, five ecosystem options, filters, refresh preserving
  token+filter, failed refresh + recovery, preselect-before-open, horizontal control fit,
  same-origin requests and console errors. Shipped stage-2 sample only covers one ops
  happy path. Critic still performs an independent first-time-user clarity review at
  desktop and narrow widths with screenshots (below).
- **R2-05 (note to verifier, W2-B `9ccd896`):** `dashboard_check_s2.py` asserts no browser
  console errors. Chromium emits console type=error for expected non-2xx `fetch` responses
  (401 invalid token, 403 team token — required error states) and for the automatic
  `/favicon.ico` 404. WIP snapshot run shows exactly those messages; the check should
  filter expected failed-resource logs instead of failing any console error. Flagged to
  verifier separately.
- **R2-02 [MAJOR] Quarter loss on `world_2.make_quarter` defaults/largest:** verifier's
  quarter is a handcrafted 28-day 10-deployment 6-package quarter. Held scoring uses
  `world_2.make_quarter(seed)` (default 200/8/60/400/90; ecosystems, spellings, yanks,
  freezes, slots 18/6). Critic metric below covers seeds 1..5; will append build numbers.
- **R2-03 [MINOR] Real stage-1 export vs fixture:** verifier imports a checked-in
  `stage1_export.json` fixture; harness stage-2 upgrade path also exports from our live
  frozen stage-1 service. Critic should verify a live stage-1 container export imports into
  the stage-2 build and continues (already planned as part of upgrade probe).
- **R2-04 [MINOR] Dynamic dashboard external requests:** verifier regex only checks
  src/href/url(...) in HTML; a JS fetch to an external host would pass static grep. Critic
  browser review should record all network requests and assert same-origin only.
- **R2-05 [MINOR] Verifier policy checker zero-weight wording:** `policy_mismatches`
  counts an upgrade as non-closing when closed weight is 0 (severity 0 open exposure). Lead
  ruling 3 says never spend slots on upgrades that close no open exposure; a severity-0
  exposure is still an open exposure that the upgrade closes and rule 4 requires it when
  cost<slots. Verifier's fixed quarter severities are >= 20 so it does not trigger there;
  flag if severity-0 policy probes are added.
- **R2-06 [MINOR] Delivery/RUN.md/isolated no-egress:** still only harness final isolated
  run + manual RUN.md check (same as stage 1).

## Metric measurement — stage-2 quarter loss

Tool: `/Users/safwaan/dark-factory/seats/critic/metric_stage2.py` (in-process reference
service validated through `world_2.World` rule checks + `world_2.audit`; never product
code). Quarters: `world_2.make_quarter(seed)` defaults (200 deployments, 8 teams, 60
packages in four ecosystems, 400 advisories, 90 days; yanks/freezes/spellings/slots 18/6).

Reference losses on identical seeds 1..5:

| seed | §14 stage-2 starting policy (ruling 2) | newest closer only | slot-group greedy, oldest target | **slot-group greedy + newest closing target** |
|---:|---:|---:|---:|---:|
| 1 | 86,292,676 | 50,988,743 | 49,246,994 | 46,092,421 |
| 2 | 33,545,621 | 18,885,446 | 16,785,617 | 15,293,024 |
| 3 | 54,541,659 | 25,664,495 | 22,639,908 | 20,301,198 |
| 4 | 59,667,185 | 20,056,963 | 18,128,420 | 16,867,838 |
| 5 | 59,748,301 | 29,471,489 | 25,591,980 | 22,178,002 |
| **total** | **293,795,442** | **145,067,136 (-50.62%)** | **132,392,919 (-54.94%)** | **120,732,483 (-58.91%)** |

Single change most likely to improve quarter loss (shared-slot grouping + weights):
make the planner choose the **newest released, non-yanked version that closes the
exposure** (instead of the starting policy's oldest affordable version), grouped into
shared slots: for each non-plain package one slot group `(ecosystem, package, target
release)` with the target maximizing total open exposure weight closed across all
eligible windowed non-frozen deployments (tie newest), including every eligible deployment
in that group for the same one slot; each plain `(deployment, package)` is its own one-slot
action. Rank actions by total closed weight descending, take while slots remain, include
closable zero-weight actions while cost < slots (rule 4), emit upgrades in lead-ruling-4
order (slot-group weight closed desc, then deployment_id, ecosystem, package asc). This
obeys stage-1 rules 3/4 as modified (released/non-yanked/newer/windowed/non-frozen/one per
deployment+package/cost<=slots) and both component changes contribute: newest target alone
-50.62%, grouping alone -54.94%, combined -58.91% across seeds 1..5 (per-seed -46.6% to
-71.7%). All four reference policies passed `world_2.World` rule checks and `world_2.audit`
on every seed run.

### Committed build `6c7a6bee7691123f9356029a7875d1dfd77e0df6` vs stage-2 starting policy

Measured independently from the committed Docker image (`run_http_metric_stage2.py --docker`
on `seats/critic/snapshots/s2-6c7a6be/stage-2`, `world_2.World` + `audit`) on the identical
`world_2.make_quarter(seed)` default quarters (200 deployments, 8 teams, 60 packages in
four ecosystems, 400 advisories, 90 days, yanks/freezes/spellings/slots 18/6):

| seed | §14 stage-2 starting policy | build 6c7a6be | difference | reduction |
|---:|---:|---:|---:|---:|
| 1 | 86,292,676 | 46,092,421 | 40,200,255 | 46.59% |
| 2 | 33,545,621 | 15,293,024 | 18,252,597 | 54.41% |
| 3 | 54,541,659 | 20,301,198 | 34,240,461 | 62.78% |
| 4 | 59,667,185 | 16,867,838 | 42,799,347 | 71.73% |
| 5 | 59,748,301 | 22,178,002 | 37,570,299 | 62.88% |
| 6 | 34,049,282 | 14,996,112 | 19,053,170 | 55.96% |
| 7 | 57,393,453 | 26,052,685 | 31,340,768 | 54.61% |
| 8 | 53,939,735 | 19,524,039 | 34,415,696 | 63.80% |
| 9 | 52,283,873 | 20,626,202 | 31,657,671 | 60.55% |
| 10 | 65,760,618 | 22,666,189 | 43,094,429 | 65.53% |
| **total** | **557,222,403** | **224,597,710** | **332,624,693** | **59.69%** |

- Build losses equal the independent reference slot-group+newest policy exactly on all 10
  seeds (and reproduce the WIP-run seed 1..5 values exactly); mean held-score formula
  `100*(start-loss)/start` over these 10 sample quarters = **59.88/100**.
- 10 full quarters = ~60k HTTP calls; slowest request 0.128 s (limit 1 s); all passed
  `world_2.World` rule checks and `world_2.audit`.
- **Single highest-value change:** slot-aware group selection with the newest non-yanked
  closing target (shared-slot group greedy, weight closed descending per lead ruling 4);
  -59.69% total vs the stage-2 starting policy, already implemented in `6c7a6be`.

## Review of committed revision 6c7a6bee7691123f9356029a7875d1dfd77e0df6

- **Scope/cleanliness:** `git diff 81466f5..6c7a6be -- stage-1` is empty (stage-1 frozen
  untouched). `stage-2/` contains 9 files (Dockerfile, RUN.md, app.py, dashboard.py,
  service.py, state.py, store.py, validation.py, versions.py), no `.git`, no data dir,
  no `__pycache__` in commit. `ledger/stage-2/decisions.md` records choices.
- **Changes since my WIP snapshot:** only `state.py` (removed dead variable; reject plan
  replay upgrades naming a yanked release) and `store.py` (stage-2 export v2 compressed
  `gzip+base64` document built/serialized under lock; compact plan idempotency responses
  restored on import; strict stage-1 format acceptance). Reviewed both:
  `_compact_events` only omits responses equal to `{"plan": event.plan}` and
  `_expand_events` restores the exact response; frozen stage-1 old-shape plan responses
  are not equal to widened plan payloads and stay verbatim; compressed parse validates
  exact shape/encoding/base64/sha256/gzip/JSON/payload/highest_day/replay atomically.
- **Independent probes on committed snapshot (all PASS):**
  - *Live stage-1 → stage-2 upgrade:* played 6 days of a `world_1.make_quarter` quarter
    against frozen stage-1 service, exported, imported into stage-2 (`204`), continued
    the same quarter to day 15 against stage-2 under `world_1.World` + `audit`; last
    cached plan response replayed exactly before and after a stage-2 compressed
    export/import; GETs carry `ecosystem: "plain"`; plain yank 200 / freeze 201 work.
  - *Compressed export under concurrent writes:* 8 writer threads + 4 exporter threads,
    128 exports; all had exact v2 envelope, valid base64/gzip JSON, matching sha256 of
    compressed bytes, 0 failures; importing the last export returned 204.
  - *Edge probes for verifier first-run failures:* explicit `ecosystem: null` on
    release/advisory/scan/yank -> 422; wren advisory range with `introduced: null` -> 201
    (valid per spec); heron release `"2"` -> 201 (matches `world_2.order`); crane
    `1.2A < 1.2a` matches `world_2` ASCII string order; yank wren `"1.0"` -> 422
    (invalid wren grammar before state); freeze day5 from5 until6 -> 201 and from1 day5
    -> 422. Earlier WIP-shared code paths also verified: zero-weight shared-slot rule-4
    plan, yank alternate-spelling response, yank duplicate/unknown, freeze ownership 404,
    ecosystem filter empty/bad/repeated 422 + unknown query ignored.
  - *Verifier first run 78/91 failures:* all traced to verifier check-side bugs (scan
    helper omitted explicit null ecosystem; wren null range bound wrongly expected
    invalid; heron single-number release wrongly expected invalid; crane uppercase-order
    self-check reversed; mixed shared-slot check forgot a deployment running an older
    version can join a newer same-version group for one slot; yank wren invalid version
    expected 409; freeze test used `from < day`; fixture/helper tuple/response-shape
    bugs). Verifier fixed its checks in `dc5dd4f`; rerun `verifier-s2-03.log`: **91
    passed, 0 failed, 0 policy deviations**; timing S2 PASS; dashboard PASS.
- **No BLOCKER or MAJOR product findings on `6c7a6be`.**

### Dashboard first-time-user review (committed `6c7a6be`)

Tool: `seats/critic/review_dashboard_s2.py` on the committed snapshot, Playwright Chromium
at desktop 1440x900 and narrow 390x844, seeded with 12 deployments / 120 exposures in all
four ecosystems, all three states, >50 rows, and punctuation ids
(`d.1:a-b_c`, `A.1:x-y_z`). Screenshots + JSON:
`/Users/safwaan/dark-factory/seats/critic/ui-s2-6c7a6be/` (`desktop-*.png`,
`narrow-*.png`, `report.json`).

Every state named in the requirements is clear and works at both widths:
- Initial: token input, Open fleet, Refresh, ecosystem select visible; 0 summary/exposure
  elements visible; error hidden.
- Invalid/non-ops token: red `dashboard-error` with a message; 0 summary/exposure visible;
  later success hides error; failed refresh clears fleet; recovery restores.
- Ops load: five summary values match `GET /summary` exactly as plain integers; exposures
  container has exactly the first 50 rows in API order; package (`ecosystem package`),
  stored version, decimal `fix_by`, and state (`exploited` > `overdue` > `open`) match;
  all three states present; punctuation testids exact.
- Ecosystem select: exactly values `""`, `plain`, `wren`, `heron`, `crane`; each filter
  matches `GET /exposures?ecosystem=...` first 50 in order (plain 48, wren 24, heron 24,
  crane 24 rows in the seeded set).
- Refresh keeps token and selected filter, reflects server-side state change; empty fleet
  shows zero summary values and "No open exposures match this filter."
- All network requests same-origin (no external hosts); zero uncaught page errors; no
  horizontal overflow and no clipped summary/exposure elements at 1440 or 390 (->
  `layout.scrollWidth == innerWidth`, `clipped: []`).

Visual review of screenshots: clean, readable layout; summary cards, state badges and
row id line are clear; narrow layout stacks labelled fields with no overflow. Minor
usability observations (optional, none break a requirement):
- **U2-01 [MINOR]** Error text surfaces the raw API phrase (`unknown token` for a bad
  token, `caller may not make this request` for a team token) rather than saying the
  pasted token is not the operations token; the header says "Enter the operations token",
  so it is understandable but could be friendlier. Screenshot:
  `ui-s2-6c7a6be/desktop-error.png`, `narrow-error.png`.
- **U2-02 [MINOR]** The row-count note says "50 exposures shown" while the Open exposures
  card above shows 120; the hint says "Shows the first 50 open exposures…", so this is
  clarified, though "first 50 of 120" would be less ambiguous. Screenshot:
  `ui-s2-6c7a6be/desktop-loaded-viewport.png`.
- **U2-03 [MINOR]** No inline favicon, so browsers request `/favicon.ico` (404 console
  noise only; not user-visible; verifier now ignores favicon/failed-resource console
  entries).

**Critic verdict on `6c7a6bee7691123f9356029a7875d1dfd77e0df6`: CLEAR.** No open BLOCKER
or MAJOR findings; the three MINOR dashboard polish notes above are optional.
