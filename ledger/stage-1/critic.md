# Critic — stage-1 (W1-C): gap analysis, metric, verdicts

Opened: 2026-12-20T16:41Z (local 22:11)
Spec: `/Users/safwaan/dark-factory/starfield-buildathon-2026/challenges/exposure/spec/stage-1.md`
Status: gap list posted early (before first build handoff); build not yet delivered at time of writing.

Severity legend for *gap* findings: **BLOCKER** = a stated behaviour with zero
shipped-check coverage that breaks a requirement if implemented wrong; **MAJOR** = significant
behaviour affecting correctness, metric or scale; **MINOR** = edge/ambiguity.

## What the shipped checks actually exercise (inventory)

`challenges/exposure/test/stage_1/test_sample.py` (8 tests) plus `world_1.World` in
`test_a_small_quarter_adds_up`:

- `GET /health` -> 200.
- Valid `POST /_test/reset` via the 2-team/3-deployment fleet fixture (windows [0], [0,3],
  [all], criticality 3,5,1, fixed tokens).
- Valid happy-path `POST /releases` (simple versions, day 0 only), `POST /advisories`
  (A1 single closed range, A2 single `[null, fixed)` range, severity 75/80/95), `POST
  /advisories/{id}/exploited` (200 status only in the small quarter), `POST
  /deployments/{id}/scans` (non-empty valid scans, d1/d2/d3, day 0 and one day-6 change),
  `POST /deployments/{id}/changes` (criticality-only, day 2, response criticality field only),
  `POST /tokens` (feed rotation only; new token works; response body not asserted), `POST
  /plans` (slots=1 every day; 201 echo day/slots/upgrades).
- `GET /exposures` as ops only, always `limit=500`, always `has_more=false`, small row counts
  (<= a few); fields and sort order checked; `after` never sent; team scoping never checked;
  pagination with `has_more=true` never reached. `deployment_id` filter never used.
- `GET /deployments/{id}` as ops (fields via `audit` on the small fleet incl. packages order
  and `last_scan_day`), and as own team (status 200) vs other team (status 404 only; error
  body/code not asserted).
- `GET /advisories/{id}` as ops (fields via `audit`); `GET /summary` as ops (test 4: day,
  exploited_open, base and x10 risk; small quarter audit: all five fields at end).
- Valid `Idempotency-Key` on every POST (fresh UUID); no missing/invalid key, no repeat, no
  reuse, no scoping case is exercised (`World.replay_last` is never called at stage 1).
- Rule 3 and rule 4 checked by `World.plan` during the two-week small quarter with `slots=1`;
  range/close/open checks against a handful of exposures; `audit` at the end.
- **Never exercised by shipped stage-1 checks:** every 401/403 and every error envelope/code;
  every 422 validation failure; stale_time; every 409 except none; token rotation old-token
  rejection/token_taken/team+scanner rotation; empty scans, duplicate packages,
  unknown_release, removals; windows changes; exposure fix_by bands +90/+180, overdue true,
  x5 weight; advisory null-null/fixed-null/multi-ranges/boundaries; version numeric compare
  and malformed versions; names/ids regex and string ordering edge cases; `/_test/export`,
  `/_test/import`; restart durability; concurrency; data-volume performance; isolated-mode
  no-outbound; RUN.md command; quarter-loss scoring.

**Verifier checks (as of 22:13 local):** `ledger/stage-1/verifier-checks/` has appeared
while this was being written. Currently on disk: `check_exposure_s1.py`, `common.py`,
`registry.py`, and `checks_api.py` (17 checks: health; reset valid/invalid/highest-day/token
replacement; auth missing/unknown 401; role matrix 403/404; tokens rotation/taken/validation;
releases valid/invalid/duplicate/idempotency-header; advisories valid/invalid/duplicate/flag
and basic `/_test/export`+`import` roundtrip inside the auth check). `check_exposure_s1.py`
also imports `checks_fleet`, `checks_resilience`, `checks_quarter`, which are NOT on disk
yet. Gaps below are unexercised by the shipped checks and by the verifier checks currently
on disk; I will reconcile this section once the remaining verifier modules land. Even
covering `checks_api.py`, the main uncovered areas are: scans/changes/deployment GET/
exposures lifecycle/fix_by bands/overdue/summary risk factors; GET /exposures filters,
pagination, team scoping; plans rules/slots/already_planned/metric; idempotency replay/reuse/
scoping/persistence; export/import completeness and tamper rejection; crash durability;
concurrency and scale; check-order precedence across roles/paths; hidden `/_test` auth
tolerance; query-param validation.

## Gap list

### §3, §4 — validation, errors, versions, ranges, names, check order

- **G-01 [BLOCKER] Strict body/object schema validation.** Malformed JSON, non-object JSON
  (array/string/null/number), empty body, missing required fields, wrong types (string/float/
  bool/null where integer expected), and unknown/extra fields at every level (top-level,
  `teams[]`, `deployments[]`, `ranges[]`, scan `packages[]`, plan/change/token bodies) must
  all be `422 validation_failed`, atomic (no state, highest day unchanged). Zero shipped
  coverage.
- **G-02 [BLOCKER] Bounds.** `criticality` 1..5; `windows` non-empty, distinct ints 0..6
  (0/6 valid, -1/7 duplicate/empty invalid); `severity` 0..100; `likelihood` 0..1000;
  `ranges` 1..10 items; `slots` 0..1000; `day` integer >= 0 (bool/float/string/negative
  rejected); `limit` 1..500. No boundary tests shipped.
- **G-03 [BLOCKER] Error envelope and codes.** Every error is
  `{"error":{"code":"<code>","message":"<text>"}}` with the exact code:
  `validation_failed` 422, `unauthenticated` 401, `forbidden` 403, `not_found` 404,
  `token_taken` 409, `already_released` 409, `already_exists` 409, `already_exploited` 409,
  `unknown_release` 409, `stale_time` 409, `already_planned` 409, `idempotency_key_reuse`
  409. Shipped checks assert status only (one 404), never the envelope or code.
- **G-04 [BLOCKER] Check precedence with multiple simultaneous failures.** Order: token ->
  permission -> path ids -> body -> repeated key (§12) -> `stale_time` -> state. Probe:
  no token + bad body -> 401; forbidden caller + unknown path id + bad body -> 403; unknown
  path id + bad body -> 404; bad body + stale day -> 422; missing/invalid idempotency key +
  stale day -> 422; repeated key + stale day -> replay/reuse before `stale_time`; valid body
  + stale day + unknown release/team -> 409 `stale_time` before state error; `/tokens`
  unknown team (state) vs bad body (422) -> 422 first. No precedence test shipped.
- **G-05 [MAJOR] Unknown routes/methods and malformed path ids.** Path ids failing the id
  regex, URL-encoded slash, trailing slash, wrong HTTP method: must never 5xx; unknown path
  id is 404 `not_found`. Not specified beyond that — keep JSON error envelope, no 500.
- **G-06 [BLOCKER] Version grammar and numeric comparison.** `MAJOR.MINOR.PATCH`, each
  0..999999999, no leading zero (0 allowed), exactly 3 components, nothing else. Numeric
  compare: `1.10.0 > 1.9.0`, `2.0.0 > 1.99.99`, 9-digit components accepted, 10-digit
  rejected, `01.0.0`/`1.00.0`/`1.2`/`1.2.3.4`/`v1.2.3`/whitespace/non-string -> 422 wherever
  a version is expected (release, advisory `introduced`/`fixed`, scan package version).
  Shipped only uses simple versions.
- **G-07 [BLOCKER] Range semantics and validation.** Each range has both named fields
  `introduced`, `fixed` (version or null; missing/extra -> 422). When both versions,
  `introduced` must be strictly older than `fixed` (equal/reversed -> 422). Both-null range
  matches every version; introduced-null matches `< fixed`; fixed-null matches `>= introduced`.
  Membership is `introduced <= v < fixed` — exact equality at `introduced` is inside, equality
  at `fixed` is outside. Multiple (2..10) and overlapping ranges allowed; response preserves
  supplied order/values. Shipped only single closed range and single `[null, fixed)`.
- **G-08 [MAJOR] Package names, ids, and character-by-character ordering.** Package regex
  `^[a-z0-9][a-z0-9-]{0,63}$` (reject uppercase, underscore, leading hyphen, 65 chars, empty;
  accept 1 and 64 chars, digits, hyphens). Id regex `^[A-Za-z0-9_.:-]{1,64}$` for
  `team_id`, `deployment_id`, `advisory_id` in bodies and path (`after` segments too).
  Ordering is raw string order: `"d10" < "d2"`, uppercase before lowercase, punctuation
  (`.`, `:`, `-`, `_`) by code point, prefix shorter first — applies to packages in scan
  responses/GET deployment and to exposure sort/pagination. Shipped ids are simple ascending.

### §3 — days and stale_time

- **G-09 [BLOCKER] `stale_time`.** Any state-changing request whose `day` is lower than the
  highest accepted day -> 409 `stale_time`, changing nothing (no release/advisory/flag/scan/
  change/token/plan, no exposure change, no idempotency record? see G-31). Equal day allowed;
  higher day accepted only when response is 200 or 201 (every 4xx leaves highest day
  unchanged). Applies to all 7 day-bearing endpoints. Reset sets highest day to 0; import
  restores it; service never reads its clock. Shipped days are non-decreasing, so stale_time
  is never triggered.
- **G-10 [MAJOR] Windows `d mod 7`.** Plans only upgrade deployments whose windows include
  `day mod 7`; test windows `[6]`, `[1,4]`, `[0..6]`, days > 7 (e.g. day 7/13/14), and
  windows changed by `POST /deployments/{id}/changes` (effective on the change's day for
  same-day and later plans). Shipped small quarter touches `[0]`/`[0,3]`/all over 0..13 with
  no changes; changed windows never exercised.

### §5 — callers, auth, tokens

- **G-11 [BLOCKER] Authorization matrix.** Every endpoint x caller: missing Authorization,
  non-Bearer/empty/malformed header, unknown token -> 401 `unauthenticated`; known token of
  wrong role -> 403 `forbidden`; team reading another team's deployment -> 404 `not_found`
  (not 403); team sees only own deployments/exposures; ops may read all deployments,
  exposures, advisories, summary; feed only releases/advisories/flag; scanner only scans;
  team only reads own deployment/exposures; `GET /summary` and `POST /plans` and `POST
  /tokens` and `POST .../changes` ops-only; `GET /advisories/{id}` ops-only; `/health` and
  `/_test/*` require no auth (and should tolerate a bogus Authorization header). Shipped
  tests only own-team 200, other-team 404 status, and feed release; no 401/403/envelope.
- **G-12 [BLOCKER] `POST /tokens`.** Body is exactly `{role: "feed"|"scanner", token, day}`
  OR `{team_id, token, day}`: both `role` and `team_id`, neither, `role` other than
  feed/scanner (e.g. `"ops"`), extra/missing fields -> 422. Unknown `team_id` (body, state)
  -> 404 `not_found`. `token` non-empty string. `token_taken` 409 if the new token is or was
  ever held by ANY caller in current state: initial reset tokens, rotated-away tokens,
  ops/feed/scanner/other team tokens (not just currently active). Success 200
  `{"token":{"team_id":"t1","day":12}}` for a team (never repeats the token value anywhere
  in the body); feed/scanner response shape must be decided and recorded (see Ambiguities).
  Old token immediately unknown -> 401; new token acts as same caller; old token rejected
  even on idempotent retries; idempotency keys stay scoped to the caller after rotation.
  Shipped covers only feed happy path status + new token works.
- **G-13 [MAJOR] Token history across reset/export/import.** Decide whether tokens held
  before a reset count as "has held" after reset (likely no: reset replaces all state) and
  make export/import preserve current tokens plus historical tokens needed for
  `token_taken` and old-token 401.

### §6, §7 — releases and advisories

- **G-14 [BLOCKER] Releases.** Duplicate `(package, version)` -> 409 `already_released`,
  state and highest day unchanged; same version for another package ok; another version same
  package ok; a version *older* than existing releases may be released later and is ordered
  by version (not release time); response `201 {"release":{"package","version","day"}}`;
  invalid names/version/day/extra fields -> 422. Shipped only 201 happy path.
- **G-15 [BLOCKER] Advisories.** Duplicate `advisory_id` -> 409 `already_exists` (even
  different body) atomic; advisory for a package with no releases accepted; validation of
  package/ranges/severity/likelihood/extra fields; `published_day` = request `day`;
  `exploited_day` starts null; response echoes ranges. `GET /advisories/{id}` ops-only
  fields including `published_day`/`exploited_day`; unknown id -> 404. `POST
  /advisories/{id}/exploited`: body `{day}` only; unknown advisory -> 404 before body/state;
  already flagged -> 409 `already_exploited`; success 200 full advisory object with
  `exploited_day` = request day; flag raises highest accepted day and sets `exploited` on
  open exposures and on exposures opened later; does not change `fix_by` or ranges. Shipped
  covers create/GET happy fields for two advisories and one flag's summary effect only; no
  duplicates, flag response body, already_exploited, unknown, bounds, or null-null ranges.

### §8 — deployments, scans, changes

- **G-16 [BLOCKER] Scan replacement + validation.** `packages` replaces all running packages
  (empty list means runs nothing and closes all exposures; removing a package closes its
  exposures; adding packages only opens exposures if an advisory matches). Rescanning the
  same packages must not reset `opened_day`/`fix_by` or duplicate exposures; rescanning a
  different still-vulnerable version keeps the same exposure, updates its `version`, keeps
  `opened_day`/`fix_by`; rescanning to safe then back to vulnerable opens a NEW exposure
  (new `opened_day`/`fix_by`). Duplicate package in list -> 422 `validation_failed`;
  unreleased package+version (incl. never-released package) -> 409 `unknown_release` and
  atomic (no exposure/last_scan_day/highest-day change); invalid package/version -> 422
  before state 409; unknown deployment path -> 404 before body; packages in responses are in
  package order; `last_scan_day` null before first scan, updated per success; response 200
  `{"deployment":{...}}` full fields; scanner-only. Shipped scans only valid non-empty
  lists; no empty/removal/repeat/duplicate/unreleased/response-body checks.
- **G-17 [BLOCKER] `GET /deployments/{id}`.** Full fields `{deployment_id, team_id,
  criticality, windows, packages (package order), last_scan_day}`; before any scan
  `packages: []`, `last_scan_day: null`; after changes reflects latest values; own team sees
  fields; other team/unknown -> 404 with envelope; feed/scanner -> 403; ops all. Shipped
  checks ops fields only in small quarter; team only status 200/404.
- **G-18 [BLOCKER] `POST /deployments/{id}/changes`.** Body `day` plus at least one of
  `criticality`, `windows` (neither -> 422; extra fields -> 422; bounds -> 422); either one
  alone or both. Effective from change's day on: record, summary weights (new criticality),
  and plans asked after the change (new windows and criticality/weight) use new values;
  same-day change before plan affects that day's plan; multiple changes last wins; does not
  change running packages; does not move `fix_by` of already-open exposures; 200 full
  `{"deployment":{...}}`; ops-only; stale day refused. Shipped only criticality-only day 2,
  response criticality field.
- **G-19 [MAJOR] Rule 1 (only scans change what runs).** After `POST /plans` or changes or
  advisory publication, `GET /deployments/{id}` must still show pre-plan packages until the
  next scan; only exposure state changes. Shipped test 3 checks exposures after plan only.

### §9 — exposures

- **G-20 [BLOCKER] Exposure lifecycle beyond the happy path.** Advisory publication opens
  exposures at publication day for every deployment already running an affected version
  (not scan day); boundary membership (`v == introduced` inside, `v == fixed` outside,
  fixed null, introduced null, both null, multiple/overlapping ranges); multiple advisories
  on the same package (one exposure each; rescan/upgrade must maintain each independently);
  version comparison numeric; closing via empty scan/removal; close-then-reopen new
  exposure; advisory flagged before exposure opens -> `exploited: true` immediately;
  repeated scan while still exposed keeps `opened_day`/`fix_by`. Shipped covers only
  single-range open/close/one exploit update.
- **G-21 [BLOCKER] `fix_by` bands and immutability.** Exact boundaries: severity 90..100 ->
  +7; 70..89 -> +30; 40..69 -> +90; 0..39 -> +180 (test 90, 89, 70, 69, 40, 39, 0, 100).
  Never changes while same exposure remains open (criticality/windows changes, exploit flag,
  rescans to other vulnerable versions); a reopened exposure gets a new `fix_by` from its
  new `opened_day`. Shipped only severities 75/80 (+30) and 95 (+7); +90/+180 and exact
  boundaries untested.
- **G-22 [BLOCKER] `overdue` and x5 weight.** `overdue` true iff highest accepted day >
  `fix_by` (strict: false when day == fix_by, true at fix_by+1); reflected in GET
  /exposures and summary count; weight formula factors: criticality x severity x (10 if
  exploited_day <= day) x (5 if day > fix_by); exploit+overdue together x50; changes to
  criticality update weight from change day; summary risk uses latest criticality and
  current open exposures. Shipped asserts `overdue: false` only; x5 never exercised (small
  quarter exposures with fix_by 10 are closed before day 11 — verify; none overdue).
- **G-23 [BLOCKER] `GET /exposures` scoping, filters, pagination.** Team sees only own
  deployments' exposures (no cross-team leak); ops sees all. `deployment_id` filter: own /
  known-no-exposures / unknown -> 404 for ops and team, other team's -> 404 for team;
  combined with team scope. `limit`: default 100, 1..500 valid, 0/501/negative/non-integer
  -> 422. `after`: exactly `<deployment_id>/<advisory_id>` with two valid ids joined by a
  single `/` (missing/extra slash, empty segment, invalid chars -> 422); strictly-after
  order (deployment_id then advisory_id char-by-char); works when cursor pair is not open /
  not present; combines with `deployment_id` and `limit`. `has_more` true iff further rows
  exist (exact final page -> false, no empty trailing page); combined paging returns every
  row once in order; mixed-case/punctuation ids order correctly. Shipped always ops,
  limit=500, has_more=false, small lists, no filter/after/team leak check.

### §10, §11, §14 — plans, risk, starting policy, metric

- **G-24 [BLOCKER] Plan rules across slots/edge cases.** `slots=0` -> `upgrades: []` (even
  with eligible exposures); `slots` up to 1000; when eligible upgrades > slots, choose at
  most `slots`; rule 4 forces filling remaining slots whenever ANY windowed deployment has
  an open exposure for which a released newer version outside all its advisory's ranges
  exists and the pair is not yet in the plan; at most one upgrade per `(deployment, package)`
  but multiple different packages per deployment allowed; only windowed deployments; only
  packages the latest scan reports (not plan-pending, not removed); target must be a
  released version strictly newer than running (numeric order; older version released later
  is still a candidate); upgrades close an exposure iff target version is outside the
  advisory's ranges; when no closer exists (e.g. fixed null/unreleased fix) fewer than slots
  allowed; multiple advisories on same package: one upgrade satisfies rule 4 for the pair
  but should close as many as possible; response echoes day/slots and upgrades entries
  `{deployment_id, package, version}`; plan never changes running packages. Shipped only
  slots=1 small quarter; no multi-slot, slots=0/large, multi-package per deployment, or
  no-closer/release-order cases.
- **G-25 [BLOCKER] `already_planned`.** First plan for a day succeeds once; second plan for
  the same day with a new key -> 409 `already_planned` even with different slots and no
  state change; same key + same body/path replays the first 201 response; same key +
  different body/path -> 409 `idempotency_key_reuse`; failed requests (422/403/stale) do
  not mark a day planned. Shipped always one plan per day.
- **G-26 [MAJOR] Metric (quarter loss) entirely unmeasured by shipped checks.** Shipped
  small quarter computes loss but never asserts a threshold against §14. Held-quarter
  scoring is `100*(start_loss-loss)/start_loss` clamped to 0..100. The build must at least
  match the §14 starting policy on every quarter and should beat it. Also planner latency
  on large quarters (200 deployments/90 days default; 300/180 largest) must stay <1 s per
  plan request; naive O(exposures x releases) may be tight in Python. Determinism and
  stable tie-breaking recommended.
- **G-27 [MAJOR] Planner target-version & priority improvement (metric).** §14 starting
  policy picks the *oldest* release newer than running outside the *ranked advisory's*
  ranges. When a deployment runs a package exposed to multiple advisories, that target may
  remain inside another open advisory's range: exposure stays open and another slot is
  wasted later. Picking the newest release that closes all open exposures on that
  `(deployment, package)` (or optimizing weight closed per slot, including future risk)
  can reduce quarter loss without breaking rule 3 (any released newer version is allowed)
  or rule 4 (plan still fills slots with closing upgrades). Measure on held-like seeds.

### §11 — summary and risk

- **G-28 [BLOCKER] Summary edge cases.** Fresh reset: `{day: 0, open_exposures: 0,
  overdue: 0, exploited_open: 0, risk: 0}`. Refused requests never change `day`; `day` is
  highest accepted day. `open_exposures` counts exposures (each deployment+advisory pair);
  `exploited_open` counts open exposures whose advisory is flagged; `overdue` counts open
  exposures with day > fix_by; `risk` sums weights on highest accepted day with current
  criticality and exploited flag; flags with no open exposures contribute 0; severity 0
  contributes 0; combined exploited+overdue x50; criticality change updates risk same day;
  ops-only (other callers 403, no token 401). Shipped checks base and x10 in test 4 and all
  fields once at the end of the small quarter; change/overdue combinations untested.

### §12 — retries / idempotency

- **G-29 [BLOCKER] `Idempotency-Key` presence and shape.** Required on POST /releases,
  /advisories, /advisories/{id}/exploited, /deployments/{id}/scans, /deployments/{id}/changes,
  /tokens, /plans. Missing header, empty value, >200 chars -> 422 `validation_failed` (no
  state change). Checked at the repeated-key stage (after body, before stale_time); ignored
  on GET and /_test endpoints. Shipped always sends a fresh valid UUID key.
- **G-30 [BLOCKER] Replay/reuse semantics, caller scoping, concurrency.** Same caller + key
  + path + body -> exact first response again (status and body), including a first refusal
  recorded at/after the key step (e.g. 409 stale_time / already_released / already_planned /
  token_taken / unknown_release, 404 unknown team on /tokens) and changing nothing: replaying
  an old scan must not revert packages/last_scan_day/exposures; replaying token rotation must
  not re-rotate/invalidate current token; replaying exploited must not 409; replaying plan
  must not create a second plan; replaying release/advisory must not duplicate. Same key with
  different body or different path -> 409 `idempotency_key_reuse` (checked before stale_time).
  Repeats recognised before stale_time: earlier-day request repeated after higher day
  accepted returns original response. Keys scoped to caller, not token: survive token
  rotation (replay with new token works; old token 401); same key string across different
  callers/teams is independent; reset clears keys (decide); concurrent identical requests
  execute once, others get replay/reuse, no double side effects. Shipped never repeats a key.
- **G-31 [MAJOR] Which failures are cached and body-equality rule.** By the §4 order,
  401/403/path-404/body-422 happen before the key step, so they are not recorded and a later
  corrected request with the same key must not be `idempotency_key_reuse`; refusals at
  stale_time/state are recorded. Decide body comparison (canonical JSON equality vs raw
  bytes) and record in decisions.md; same JSON semantics with different key order/whitespace
  is the likely hidden probe. Idempotency records must survive restart and export/import.

### §2, §13 — state transfer, durability, concurrency, delivery

- **G-32 [BLOCKER] `/_test/export` and `/_test/import` round trip.** Export: no auth, 200
  JSON, does not mutate/advance day. Must carry teams, deployments, reset tokens, current and
  historical tokens (old tokens stay 401; token_taken history), releases, advisories
  (ranges/published_day/exploited_day), scans (current packages + last_scan_day + enough
  history), changes (current criticality/windows), every plan (day planned + contents),
  open exposures (version/opened_day/fix_by) and closed-exposure history needed for reopen,
  highest accepted day, and completed §12 responses keyed by caller/key/path/body. Import:
  no auth, 204 (10 s), replaces ALL current state (import into non-empty service yields
  exporting state), then behavior is identical to exporter: continue the same quarter and
  compare; replay old idempotency keys; plans for exported days 409 already_planned; next
  day plans/weights use restored criticality/windows/exposures; stale_time uses restored
  highest day; token rotation states preserved. Invalid/forged/tampered/foreign documents
  (`{}`, malformed JSON, wrong schema, mutated export, arbitrary JSON) -> 422
  `validation_failed` and changes nothing (consider an integrity checksum/magic + strict
  validation, validate fully before swapping). Shipped stage-1 sample never calls either.
- **G-33 [BLOCKER] Crash durability.** Kill -9 the container right after each kind of
  successful response; after restart every acknowledged response stays true (reset fleet,
  releases, advisories/flags, current scans & last_scan_day, changes, token rotations incl.
  old-token 401 and token_taken history, plans/already_planned, exposures/fix_by/opened_day,
  highest accepted day, idempotency replays). Writes must be durable before responding
  (fsync/transaction synchronous commit), volume persists across restart, /health 200 within
  60 s, no reliance on graceful shutdown. Shipped never restarts (restart fixture unused).
- **G-34 [MAJOR] Concurrency and scale.** Up to 50 in-flight requests: no lost updates or
  torn reads across concurrent scans/releases/advisories/flags/changes/token rotations/plans
  /reads/retries (linearizable state; e.g., exactly one 201 for concurrent same-day plans,
  others 409 already_planned or replay); consistent GET /exposures, /summary,
  /deployments under writes. Per-request <1 s except reset/import <10 s; data volume 20
  teams / 300 deployments / 100 packages / 3,000 releases / 600 advisories / 30 packages
  per deployment / 180 days; full make_quarter default (200 dep, 90 days, 60 pkg, 400 adv)
  within timeouts; 2 vCPU, 3 GiB. Shipped is sequential tiny fleet only.
- **G-35 [MAJOR] Delivery and runtime isolation.** Dockerfile builds a self-contained image
  (all dependencies installed at build; runtime no egress); listens on `0.0.0.0:$PORT`
  (mapped port reachable); fresh container healthy <60 s; RUN.md command works verbatim
  with no manual setup; stage-1/ contains source + Dockerfile + RUN.md only; state directory
  inside container/volume persists across restarts. Shipped covers Dockerfile build + host
  start only; isolated no-outbound only final check; RUN.md never executed by shipped checks.

### Reset and response surface

- **G-36 [BLOCKER] `POST /_test/reset` full semantics.** Valid body replaces ALL state:
  highest accepted day becomes 0 (day 0 accepted again even after a high-day history);
  clears prior releases, advisories, scans, changes, plans, exposures, idempotency records,
  token history; prior tokens rejected; new teams/deployments/tokens active per body; 204
  no body; no auth. Invalid body -> 422 `validation_failed` and changes NOTHING atomically
  (wrong types, extra fields, empty/duplicate ids or tokens, criticality out of 1..5,
  windows empty/duplicate/out of 0..6, unknown deployment team_id, missing token fields,
  malformed JSON). Shipped resets fresh between tests but never tests clearing old state or
  rejected reset atomicity.
- **G-37 [MINOR] Response shapes and statuses.** Full `{"deployment":{...}}` for scans,
  changes, GET; plan echoes day/slots/upgrades; release/advisory/token responses; flag
  response full advisory; packages in package order; POST /tokens response never contains
  the token value; JSON Content-Type; 201 for releases/advisories/plans; 200 for
  flag/scans/changes/tokens/summary/exposures/deployments/advisory; 204 bodyless for
  reset/import. Shipped asserts only a subset of statuses, never most response bodies.
- **G-38 [MINOR] Retries crossing token rotation.** A request made with old token and key,
  then retried with new token same key/body -> first response replayed; retried with old
  token -> 401 (token check precedes key); retry with new token and different body -> 409
  reuse. Untested.

## Ambiguities to record in `ledger/stage-1/decisions.md` (builder)

1. `POST /tokens` response for `role` feed/scanner: exact `{"token": {...}}` fields (only team
   example given: `{"team_id": "t1", "day": 12}`); whether `role: "ops"` is 422 or another
   code; order of unknown-team 404 vs `token_taken` 409 when both apply; whether a new token
   may equal an id string.
2. Reset: are empty `teams`/`deployments` lists valid? Is uniqueness among all ids across
   both namespaces and all tokens across team+role tokens (or per namespace)? Can a token
   equal an id?
3. Whether tokens held before a `POST /_test/reset` remain "held" for `token_taken` after
   reset (recommend no) and how reset clears idempotency records (recommend clear all).
4. Idempotency "same body": canonical/semantic JSON equality vs exact bytes (recommend
   canonical JSON, hash path+canonical body); whether refusals from token/permission/path-id/
   body steps are stored (recommend no per §4 order); whether an `Idempotency-Key` on GET or
   `/_test/*` is ignored.
5. Query-param validation precedence on `GET /exposures`: malformed `limit`/`after` (422) vs
   unknown/foreign `deployment_id` (404) when both present; unknown extra query params
   (recommend ignore or 422 — pick and document).
6. Exposure `version` when a rescan reports another still-vulnerable version (recommend
   update `version`, keep `opened_day`/`fix_by`; matches `world_1.World.told`); reopened
   exposure after close.
7. `after` cursor when combined with `deployment_id` filter and when the cursor pair is not
   present (strict lexicographic `(deployment_id, advisory_id) > after`).
8. Plan upgrades ordering (spec does not require order; recommend §14 rank order) and
   whether a valid plan may include non-closing upgrades under rule 3 when slots remain
   (rule 3 allows any released newer version; rule 4 only forces closing upgrades). Metric
   recommends never wasting slots on non-closing upgrades unless they enable future closures
   (they cannot be planned later without new scans; a non-closing newer version could reduce
   future exposure risk — evaluate).
9. Whether `GET /health` must ignore auth headers; response body unspecified.
10. Duplicate `deployments`/`teams` ordering in reset (not ordered) and whether package list
    order in scan request matters (response/GET is package order).

## Verifier coverage reconciliation (22:18 local)

Verifier now has on disk `checks_api.py`, `checks_fleet.py`, `checks_resilience.py`,
`checks_quarter.py`, `timing_check.py`, `runbook.md`. Mapping against the gap list:

- Covered by verifier checks now: G-01..G-04, G-05, G-06, G-07, G-08, G-09, G-10, G-11,
  G-12, G-14, G-15, G-16, G-17, G-18, G-19, G-20, G-21, G-22, G-23, G-24, G-25, G-28,
  G-29, G-30, G-31, G-32, G-33, G-34 (incl. timing_check full volume + concurrency),
  G-36, G-37, G-38; plus quarter model/policy/loss-vs-starting on a 28-day seeded quarter
  (G-26 partly).
- Still not exercised by shipped or on-disk verifier checks (keep on the review list):
  - **R-01 [MAJOR] G-26 remainder:** quarter loss measured only on a 28-day custom quarter
    and one small seeded quarter, not on `world_1.make_quarter(seed)` defaults (200
    deployments / 60 packages / 400 advisories / 90 days) or the largest profile
    (300/100/600/180); the critic's metric run below fills this on the build.
  - **R-02 [MINOR] G-13 remainder:** token string reuse after `POST /_test/reset` (lead
    ruling 2 says strings may be reused after reset) — not explicitly probed; reset check
    only verifies old tokens 401 and new tokens work.
  - **R-03 [MINOR] G-35 remainder:** `RUN.md` command executed verbatim and isolated-mode
    no-outbound startup are not in the verifier Python checks (runbook runs RUN.md steps
    manually + harness isolated; final harness isolated run is the authoritative check).
  - **R-04 [MINOR] G-11/G-37 residue:** `GET /health` with a bogus `Authorization` header
    (ruling 8: ignored) and reset with a bogus `Authorization` header not explicitly probed.
  - **R-05 [MINOR] G-23 residue:** unknown extra query parameters on `GET /exposures`
    ignored (ruling 5) — confirm by probe.
  - **R-06 [MINOR] G-32 residue:** import of a *tampered valid export* (one field mutated)
    if the implementation uses a checksum; verifier checks arbitrary invalid documents and
    possibly mutated docs — verify the actual scope when reviewing `checks_resilience.py`.

## Metric measurement — quarter loss (§11, §14)

Tool: `/Users/safwaan/dark-factory/seats/critic/metric_stage1.py` (critic-owned, not
product code). It plays `world_1.make_quarter(seed)` (defaults: 200 deployments, 8 teams,
60 packages, 400 advisories, 90 days) through `world_1.World` + `world_1.audit`, so every
plan is checked against §1 rules 3/4 and every reported exposure/deployment/summary/
advisory against the world truth. The in-process reference service implements the §14
starting policy exactly.

### Reference starting policy vs candidate planner changes — seeds 1..10

| policy | sum of losses (10 seeds) | change vs §14 start | per-seed change range |
|---|---:|---:|---:|
| §14 starting policy (oldest closer, per-exposure rank) | 691,762,609 | — | — |
| single change: highest-version closer target (keep §14 ranking) | 366,054,544 | **-47.08%** | -38.29% .. -53.94% |
| target highest-version closer + rank `(deployment,package)` by weight closed (lead ruling 7) | 337,098,498 | **-51.27%** | -45.08% .. -59.38% |

Per-seed losses (start / highest-closer / lead-ruling-7):
1: 71,929,400 / 39,944,832 / 39,501,711
2: 71,666,129 / 36,219,414 / 34,399,880
3: 79,355,806 / 43,458,034 / 38,507,265
4: 65,829,032 / 35,499,998 / 34,773,406
5: 69,922,675 / 33,226,714 / 28,399,329
6: 60,184,221 / 31,046,119 / 27,055,807
7: 80,301,721 / 42,779,918 / 38,813,439
8: 59,820,337 / 32,568,384 / 31,507,799
9: 67,801,543 / 31,227,973 / 28,816,734
10: 64,951,745 / 40,083,158 / 35,323,128

**Single highest-value change proposed:** when a plan upgrades a `(deployment, package)`,
choose the **highest-version released version newer than running that closes the ranked
advisory** (newest release, not oldest). It obeys §1 rule 3 (any released newer version is
allowed; the pair still gets at most one upgrade) and rule 4 (it always closes the exposure
that caused the pair to be eligible), and measured **-47.08%** quarter loss across 10 seeds
because newer releases are outside the ranges of future advisories that fix at past
releases. Ruling 7 already adopts this plus weight-closed pair ranking (`group_newest`
above, -51.27%); the remaining tie-break difference (ruling: newest version on equal weight;
my reference candidate also prefers more closures before newest) matters only for zero/
equal-weight ties — the build should follow ruling 7.

- Validation: both candidate policies passed `world_1.World` rule checks and
  `world_1.audit` on every seed above (no rule break, no misreported exposure/summary).
- Repetition: repeated run on seed 1 (small + default) returned identical loss; deterministic.
- **Current build vs reference on identical repeated seeds:** measured on committed
  revision `b538548cd17c2615458933bd2350e6ee42337b92` (Docker image built from
  `git archive b538548 stage-1`, run with `-e PORT` mapping, `world_1.Http` + `World` +
  `audit`) on the same 10 `world_1.make_quarter(seed)` default quarters:

| seed | §14 starting-policy loss | build loss (b538548) | difference | reduction |
|---:|---:|---:|---:|---:|
| 1 | 71,929,400 | 39,501,711 | 32,427,689 | 45.08% |
| 2 | 71,666,129 | 34,399,880 | 37,266,249 | 52.00% |
| 3 | 79,355,806 | 38,507,265 | 40,848,541 | 51.48% |
| 4 | 65,829,032 | 34,773,406 | 31,055,626 | 47.18% |
| 5 | 69,922,675 | 28,399,329 | 41,523,346 | 59.38% |
| 6 | 60,184,221 | 27,055,807 | 33,128,414 | 55.05% |
| 7 | 80,301,721 | 38,813,439 | 41,488,282 | 51.67% |
| 8 | 59,820,337 | 31,507,799 | 28,312,538 | 47.33% |
| 9 | 67,801,543 | 28,816,734 | 38,984,809 | 57.50% |
| 10 | 64,951,745 | 35,323,128 | 29,628,617 | 45.62% |
| **total** | **691,762,609** | **337,098,498** | **354,664,111** | **51.27%** |

  Build loss equals my independent reference `group_newest`/lead-ruling-7 simulation
  exactly on every one of the 10 seeds (cross-check of the planner). Held-score formula
  `100*(start-loss)/start` gives 45.08, 52.00, 51.48, 47.18, 59.38, 55.05, 51.67, 47.33,
  57.50, 45.62 -> mean 51.23/100 on these 10 sample quarters. Repeated deterministic
  runs: reference start/group_newest repeated on seeds 1-2 gave identical losses; build
  on seed 1 gave 39,501,711 in both the earlier run and the committed Docker run.
  Build round-trip also passed `world_1.audit`; slowest request across 10 full quarters
  0.121 s (limit 1 s), ~5,000 calls/quarter.

  **Single highest-value change:** choose the highest-version released newer version that
  closes the exposure (newest release) instead of §14's oldest outside-range version.
  That one change alone measured -47.08% on seeds 1-10; lead ruling 7's combined
  target+weight-closed pair ranking reaches -51.27% and is what build `b538548`
  implements. No further metric change is required to match ruling 7; if we want to push
  further later, the next lever is ranking pairs by weight closed x days until that
  deployment's next maintenance window (window scarcity), not tested as a requirement.

## Findings on revision b538548cd17c2615458933bd2350e6ee42337b92

### F-01 [BLOCKER] `GET /_test/export` document race with concurrent writes (§1 all
operations incl. concurrent requests, §13 state transfer)

- **Repro:** `/Users/safwaan/dark-factory/seats/critic/probe_export_race.py` against the
  committed snapshot extracted at
  `/Users/safwaan/dark-factory/seats/critic/snapshots/s1-b538548/stage-1`:
  8 concurrent `POST /releases` writer threads (unique keys) + 4 concurrent
  `GET /_test/export` readers; recompute
  `sha256(canonical({format,version,payload}))` and compare to `doc["sha256"]`.
  Result: **8 of 128 exports mismatched** (earlier run 9 of 125). On a mismatch the
  exported document is self-inconsistent: `POST /_test/import` of it returns
  `422 validation_failed` ("export checksum mismatch") instead of restoring state.
- **Cause:** `store.build_export_document(state)` returns `payload` holding a reference
  to the live `state.events` list and computes the digest under `store.lock`; then
  `app.Handler._dispatch` releases the lock and `_send` runs `json.dumps(payload)`
  outside the lock. Any event appended by a concurrent request between digest and
  serialization lands in the serialized `payload.events` but not in `sha256`.
- **Fix:** snapshot/serialize the export document while holding `store.lock` (e.g.
  return a pre-serialized bytes/str built under the lock, or deep-copy `state.events`
  and `highest_day` in `build_export_document`), then send the immutable payload.
- **Gap:** shipped checks never export; verifier checks export only sequentially with
  no concurrent mutation, so they miss this.

### F-02 [MINOR] Trailing-slash paths are normalized and accepted (§4 unknown paths /
lead ruling 8)

- `app.py` strips trailing `/` from every path before routing, so `GET /summary/` (and
  `/exposures/`, `/deployments/d1/`, etc.) returns 200/200-equivalent instead of
  `404 not_found`. Repro in `/Users/safwaan/dark-factory/seats/critic/probe_edges_s1.py`
  (`trailing_summary: 200`). Spec/lead ruling do not say trailing slashes are valid
  aliases for unknown paths. Recommend removing the `rstrip("/")` normalization or
  obtaining an explicit lead ruling that trailing slash is tolerated.
- Non-issues verified in the same probe on b538548: `/health` with bogus Authorization
  -> 200; severity-0 (weight-0) closable exposure with slots=1 -> plan includes the
  upgrade (rule 4 holds); empty reset lists -> 204 and zero summary; token string from
  before a reset reusable after reset (ruling 2); tampered export -> 422 checksum
  mismatch; valid export -> import 204.

## Recheck of revision 81466f59ccf940cd6cf2467498b1b66a9f175a14 (fix round 1)

Diff `b538548..81466f5 -- stage-1`: `app.py` removes trailing-slash normalization
(F-02 fix); `store.py` uses `copy.deepcopy(state.events)` in `build_export_document`
(F-01 fix). Planner/state/service/validation untouched, so the 10-seed metric losses
above (total 337,098,498 vs §14 691,762,609, -51.27%) are unchanged.

- **F-01 FIXED (verified):** repeated the concurrent-writer + exporter probe on snapshot
  `seats/critic/snapshots/s1-81466f5/stage-1` three times: 129, 124, 124 exports, **0
  digest mismatches** (previously 8/128 and 9/125). Deep copy is taken under
  `store.lock`, so serialization outside the lock sees an immutable snapshot.
- **F-02 FIXED (verified):** `GET /summary/` -> 404 `not_found` now; `/no-such/` -> 404;
  all normal routes still work (probe_edges_s1.py full cycle: reset/release/advisory/
  scan/plan/tokens/export/import).
- Re-ran `probe_edges_s1.py` on 81466f5: `/health` bogus auth 200; severity-0 closable
  exposure still upgraded under slots=1; empty reset 204/zero summary; token reuse after
  reset 200; tampered export 422; valid export/import 204.
- **Critic verdict on 81466f59ccf940cd6cf2467498b1b66a9f175a14: CLEAR** (no open
  BLOCKER/MAJOR/MINOR findings on stage-1).
