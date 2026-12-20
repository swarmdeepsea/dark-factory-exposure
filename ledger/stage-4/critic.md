# Stage-4 critic ledger (W4-C)

Stage-4 baseline `8f41fb1` (copy of frozen stage-3 `cb9a242`); stages 1-3 frozen at
`81466f5`, `6c7a6be`, `cb9a242`. Critic never edits product code.

## Early gap list: stated stage-4 behaviours not exercised by shipped/verifier checks

Written before the first stage-4 build handoff (2026-12-20), from a line-by-line read of
`stage-4.md` plus stage-1/2/3 requirements, `world_4.py`, and the shipped checks:

- Shipped stage-4 checks are only `test/stage_4/test_sample.py` (6 tests): one ranges
  amendment; one withdrawal + flag-withdrawn; one late scan (allowed 14 / stale 15) with
  as_of 5/6; one team acceptance (from/until, accepted_until, summary risk now/as_of 4);
  one late flag `since`; and `test_a_small_quarter_with_revisions_adds_up` (seed 5,
  24 deployments/3 teams/14 packages/50 advisories/28 days, default standard profile,
  `World.play` + `audit(days="all")` incl. `known` snapshots and daily as_of/deployments).
- At the time of writing the verifier has **no stage-4 checks**; stage-3 verifier checks
  only exercise stages 1-3. So every item below needs a verifier check or an explicit
  critic probe. (`world_4.make_quarter` profiles `shared`, `staggered`, `interrupted` and
  any loss comparison are absent from shipped checks.)

### Amendments and withdrawals

- **G4-01 Amendment schema/validation:** missing both `ranges` and `severity`; ranges-only;
  severity-only; extra fields; missing/wrong-type/negative/bool `day`; severity
  bool/float/<0/>100; `ranges` empty/11 entries/missing `introduced`/`fixed`/extra key/
  `introduced >= fixed`/bad versions per advisory ecosystem (plain/wren/heron/crane,
  leading zeros, >64 chars, same-version spellings); all `422 validation_failed` with no
  state change.
- **G4-02 Amendment/withdrawal auth, validation order and stale rule:** 401 missing/unknown
  token; 403 scanner/team/ops; unknown advisory path 404 before body; body 422 before missing
  Idempotency-Key 422; duplicate/invalid key header; repeat key before `stale_time`/state;
  amendment or withdrawal with day < highest accepted is `409 stale_time` (the 14-day
  relaxation is scans only, even inside 14 days); `stale_time` before state checks.
- **G4-03 Withdrawn conflicts and priority:** amending, withdrawing again, or flagging a
  withdrawn advisory is `409 withdrawn`; withdrawn check vs `stale_time`, body errors,
  key replay and exploited's `already_exploited`/`before_publication` (ambiguity A4-03);
  withdrawal preserves `amended_day`, `exploited_day`, current `ranges`/`severity`; GET
  still returns the record with `withdrawn_day`.
- **G4-04 Withdrawal schema/response:** body takes `day` only (extra `ranges`/`severity` or
  other fields 422); missing/bad day 422; response carries current fields and
  `withdrawn_day`; future-day withdrawal and same-day order with amendments/scans/flags.
- **G4-05 Amendment partial replacement semantics:** severity-only keeps ranges; ranges-only
  keeps severity; ranges replace outright (not union); multiple amendments keep last values
  and `amended_day` = day of last amendment; same-day amendments by acceptance order; extra
  fields such as `likelihood`, `package`, `advisory_id` rejected; create/GET/amend/withdraw/
  exploit responses always carry `amended_day` and `withdrawn_day` (null when unset); shipped
  sample does not check create response or severity-only/ranges-only combinations.
- **G4-06 Idempotency on new routes:** replay amendment/withdrawal with same key after day
  advanced, after withdrawal, or after higher accepted day returns exact first status/body
  (not `stale_time`/`withdrawn`); same key different body/path `409 idempotency_key_reuse`;
  refusal caching (`stale_time`, `withdrawn`); caller-scoped across token rotation; early
  auth/path/body/header failures not cached; 200 raises highest accepted day, refusals do
  not.
- **G4-07 Range amendment episode history:** amendment narrowing closes on its day;
  expanding opens a new exposure with `opened_day` = amendment day; still-covered package
  keeps the same record/`opened_day`; multiple close/reopen episodes; as_of before/on/after
  each amendment; withdrawn advisory never reopens; amendment does not change version/via.
- **G4-08 Mid-timeline replacements:** as_of on a day between two amendments sees the ranges
  and severity in force then, not the latest; ranges replacement vs severity replacement
  separately.

### Exploits found late

- **G4-09 `since` validation and errors:** integer 0..flag `day` inclusive; bool/float/
  string/null/negative/>day 422; `since == day` valid; absent -> day; `since < published_day`
  is `409 before_publication` (e.g. published day 3, since 2; since 0 when published >0);
  `since == published_day` valid; extra fields 422; unknown advisory 404 before body;
  withdrawn `409 withdrawn`; already flagged `409 already_exploited`; error priority between
  these three and stale_time (A4-03); flag-without-since stage-1 behaviour preserved.
- **G4-10 Late flag temporal effect:** response/GET `exploited_day = since`; highest accepted
  day rises to the flag's request day, not `since`; on now-known as_of/current reads
  `exploited` is false before `since` and true from `since` (even when flag accepted later),
  risk x10 from `since`, `exploited_open` counts flagged open exposures; with `known` before
  flag acceptance the flag is hidden; flag on advisory with no exposures still valid; response
  carries new advisory fields; idempotency/refusal caching for before_publication etc.
- **G4-11 Late flag plus known/acceptances/overdue:** historical day between `since` and flag
  acceptance shows exploited true now but hidden under `known` before acceptance; risk uses
  `exploited_day <= day read` alongside severity on day read and accepted weight 0.

### Exposures over time

- **G4-12 Same-day and intra-day moment order:** requests order by `(day, acceptance order)`;
  same-day scan-then-amendment vs amendment-then-scan; same-day publication/amendment/scan;
  two same-day scans accepted in different order; exposure opened and closed same day is not
  listed at end-of-day; close/reopen same day yields the new episode; published same day as
  flag/withdrawal.
- **G4-13 Advisory at a moment:** covers nothing before publication (even for a late scan
  dated earlier: opens at publication day); withdrawal closes at its moment; amendment applies
  from its moment; late scan dated before withdrawal creates a historical episode open on
  as_of days before withdrawal, closed on/after withdrawal day, absent now; late scan dated
  after withdrawal creates nothing; late scan before/after amendment changing ranges.
- **G4-14 Rule 5 dynamic `fix_by`:** `fix_by = opened_day + band(severity on day read)`, where
  day read is highest accepted day or `as_of`; severity amendment changes fix_by retroactively
  for already-open exposures (e.g. 50 -> 85 changes +90 to +7, and reverse); overdue flips
  with day read and severity; boundaries 89/90, 69/70, 39/40; current vs as_of before/after
  amendment; severity changes weight/risk on day read; shipped small quarter only partly
  exercises; explicit probes needed.
- **G4-15 Version and `via` over time:** exposure `version` and `via` are what held at day
  read; late scan changing the held package or another package's requires changes `version`/
  `via` on earlier as_of days; same-version lookups and cycles -> `via` []; scans with
  unchanged packages; late scan changing top-levels while exposure remains open.
- **G4-16 Late-scan timeline edge cases:** multiple out-of-order late scans of one
  deployment; a late scan changes running only until the next later scan (even though
  accepted later); late scan day greater than deployment's previous scan day but <= highest
  accepted day (another deployment raised day) becomes the deployment's latest scan without
  stale; late scan with identical packages; same-day scans by acceptance order; scan day
  exactly highest-14 accepted and highest-15 stale (sample covers one instance only);
  late scan day 0; stale/invalid/unknown-release scans change nothing; scan above highest
  accepted day accepted and raises day.
- **G4-17 Deployment reads after late scans:** current `GET /deployments/{id}` running =
  last scan by `(day, acceptance order)`, `last_scan_day` = highest day among the
  deployment's scans; late lower-day scan does not change current running if a later scan
  exists; as_of deployment reads rewrite the covered days and last_scan_day; scan response
  body for a late lower-day scan is unspecified (A4-02).
- **G4-18 `accepted_until` always present:** every exposure row carries `accepted_until`
  (`null` when no acceptance covers the read day) on current, as_of and known reads, all
  filters/team scopes, export/import; shipped sample only reads one covered row.
- **G4-19 Exploited/overdue historical fields:** `exploited` per day read and known prefix;
  `overdue = day read > fix_by and not accepted on day read`; both recomputed for as_of and
  known from the prefix.
- **G4-20 Rebuild preserves current view:** accepting a late scan rewrites historical
  episodes but current open set/running remains the end-of-timeline state; stored plans and
  idempotent answers unchanged; replays unaffected.

### Late scans and §3 rule

- **G4-21 Only scans may be late:** release, advisory, exploited (with/without since),
  amendment, withdrawal, acceptance, change, token, yank, freeze and plan with `day < highest
  accepted` still `409 stale_time` even within 14 days; repeat key still recognised before
  stale; refusals do not raise accepted day; plan for a stale day refused.

### Reading what was known (`as_of` + `known`)

- **G4-22 `known` validation/order:** `known` without `as_of` 422; non-int/blank/duplicate/
  bool/float/negative/>highest/<as_of 422; `known == as_of` and `known == highest` valid;
  order limit -> after -> as_of -> known -> ecosystem -> deployment 404 (known error before
  ecosystem/deployment; as_of error before known); accepted on both `/exposures` and
  `/summary`; team and ops; unknown query parameter/`known` on `/deployments/{id}` (A4-05).
- **G4-23 Prefix boundary is acceptance order, not day filter:** as if only requests accepted
  before the first accepted (200/201) request with `day > known`; includes same-day requests
  and late scans accepted before that boundary; hides later amendments, withdrawals, flags,
  acceptances and late scans (even with day <= known) accepted after it; refused requests do
  not cut the prefix; any accepted request with day > known (including plan/token/release/
  advisory/change/yank/freeze) cuts; `known == highest` with no later-day request includes
  same-day/late requests accepted so far (A4-04); late scan dated day <= known accepted
  before vs after next-day request.
- **G4-24 Known view exactness:** day `as_of` as known at end of `known`: open set, version/
  `via` at as_of from prefix, `exploited` per flag in prefix with `since <= as_of`,
  `fix_by` using severity at end of `as_of` in prefix (not severity at `known` when
  `known > as_of`, A4-09), criticality/windows/risk weights at as_of in prefix,
  acceptances in prefix covering as_of (`accepted_until`, overdue false, weight 0),
  summary `day = as_of`, counts and risk; events with day between as_of and known do not
  change the as_of read; known==highest equals default current as_of when no later-day
  request.
- **G4-25 Known query composition:** ecosystem filter, deployment_id filter (own/foreign
  404), limit/after pagination/has_more, team scoping, summary ops-only, empty results and
  ordering preserved under known/as_of.

### Accepted risk

- **G4-26 Acceptance schema/auth/order:** team (own) and ops allowed; feed/scanner 403;
  missing/unknown token 401; body missing/extra fields, wrong types, malformed deployment_id
  or advisory_id 422; `until` < `day` 422; `day` stale 409; unknown deployment or foreign
  deployment to team 404; unknown valid advisory id or withdrawn/closed/never-exposed
  advisory `409 not_exposed` (not 404); body 422 before missing key; stale_time before
  deployment 404/not_exposed; trailing-slash/unknown route 404.
- **G4-27 Acceptance idempotency and repeats:** missing/invalid/duplicate Idempotency-Key
  422; repeat same key/body/path replays original 201 or refusal (even after expiry/day
  advances/state changes); same key different body/path 409 reuse; caller-scoped across
  token rotation; concurrent same-key retries; multiple acceptances for same pair with
  different keys allowed (201 each); 201 raises highest accepted day, refusals do not.
- **G4-28 Acceptance timing/coverage:** response `from = day`, `until`; `until == day` valid;
  no backdating (`from` field in body 422); covers day read iff `from <= day <= until`
  inclusive; `accepted_until` = highest `until` among coverings, `null` when none/expired/
  future; as_of before from not covered, at from/until covered, after until expired;
  overlapping acceptances max until; acceptance on day > highest accepted allowed when
  exposure open now, raises highest accepted day; acceptance accepted after known boundary
  hidden; closed/reopened exposure of same pair within an existing acceptance's window is
  accepted on covering days (pair+day, not exposure identity); acceptances independent per
  advisory for two advisories on one package.
- **G4-29 Accepted effects on reads/summary:** accepted on day read -> `overdue` false even
  when day > fix_by and weight 0; open_exposures and exploited_open still count accepted
  exposures; risk 0 contribution; after until expires overdue/weight resume; historical/as_of
  and known recompute from acceptance coverage in prefix.
- **G4-30 Plans with accepted risk:** open exposures accepted on plan day omitted from
  ranking and from rule 4 (plan empty/uses fewer slots rather than closing accepted one);
  non-accepted exposures still ranked/closed; acceptance expires before plan day -> counts;
  acceptance covers plan day inclusive -> excluded; same-day acceptance-before-plan excludes,
  plan-before-acceptance does not retroactively change stored plan; weights/fix_by/overdue
  computed with severity/acceptance on plan day; rule 3 still holds; accepted exposure sharing
  package with non-accepted one; plan day > highest accepted with acceptance until between.
- **G4-31 Acceptance refusal/open-exposure check timing:** open exposure tested against the
  current timeline (incl. late scans/amendments/withdrawals) after stale/key checks; unknown
  advisory id valid format -> 409 not_exposed; A4-06.

### Upgrades that fail

- **G4-32 Failed-upgrade semantics via API:** plan response never changes running/exposures;
  team failing an upgrade produces no scan and state stays as last reported; partial
  failures produce a scan with only carried upgrades; service must not assume planned
  upgrades happened, must accept subsequent same-day `already_planned`, and must re-plan
  from reported running; `interrupted` profile and per-upgrade failures exist only in
  `world_4.World` (no API surface), so verifier needs direct no-scan/partial-scan checks
  and a stage-4 quarter using `interrupted`; shipped sample only runs one small standard
  quarter.

### Import/export, upgrades, persistence and regression

- **G4-33 Stage-3 export import:** detection/204; restores teams/tokens/rotations, releases
  + `requires`, advisories + exploit flags (no amendments/withdrawals), scans/
  `last_scan_day`, yanks/freezes/changes, plans (`already_planned` for exported day),
  highest accepted day, idempotency records; completed pre-export responses replay exactly
  old shape/bytes (no `amended_day`/`withdrawn_day`/`accepted_until`); subsequent new
  responses include stage-4 fields; quarter continues into amendments/withdrawals/
  acceptances/late scans/known; tampered/wrong-version legacy doc 422 atomic.
- **G4-34 Legacy floors:** after stage-3 import, scan dated before highest day the document
  records -> `409 stale_time` even within 14 days; scans at/above floor allowed; known below
  floor -> `422 validation_failed` checked after as_of; whether stage-1/2 imports also get
  scan/known floors and whether as_of floor changes (A4-01); floors persist as days advance;
  reset clears; floor preserved across stage-4 export/import and re-export.
- **G4-35 Stage-4 export/import roundtrip, atomicity, durability:** roundtrip preserves all
  new state (amendments, withdrawals, exploit `since`, late-scan timelines and acceptance
  ordering, overlapping acceptances, plan exclusions, floors, known boundaries, new-route
  idempotency); current/as_of/known reads identical after import; export concurrent with
  amendment/withdrawal/acceptance/late-scan writes is self-consistent; kill -9 restart
  after new event types/late-scan rebuild preserves state and idempotency; second crash;
  reset clears amendments/withdrawals/acceptances/floors/known state; tampered stage-4 doc
  (bad event types, impossible history, bad advisory/acceptance fields) 422 and unchanged.
- **G4-36 Full-volume performance and concurrency:** 1 s per request at 300 deployments/
  100 packages/3,000 releases/600 advisories/30 packages per deployment/180 days for
  amendments/withdrawals/exploited/acceptances (incl. late scan rebuilds), `/exposures` and
  `/summary` with as_of and known, plans with amendments/acceptances (stage-3 F3-01
  regression), 50 concurrent reads/mixed writes/exports, concurrent same-key retries on new
  routes, reset/import within 10 s; shipped checks only 28 days/24 deployments.
- **G4-37 Regression/delivery:** stage-4 Dockerfile/RUN.md build/start, supplied isolated
  harness stage-4 `claimed stage: 4`, stages 1-3 trees byte-identical, stage-1/2/3 supplied
  tests, dashboard desktop 1440x900 and narrow 390x844 all contract states (new exposure
  fields must not break UI), no page errors/external requests.

### Metric / starting policy

- **G4-38 Quarter loss and starting policy:** identical `world_4.make_quarter(seed,
  profile=...)` quarters across `standard`, `shared`, `staggered`, `interrupted`; stage-4
  reference starts from stage-3 policy with open exposures accepted on plan day removed
  from list and rule 4; build must satisfy world rules and beat/not worse than starting
  policy; shipped checks have only one small standard seed with no loss comparison; verifier
  stage-3 quarter check is stage-3 only. Critic will build `metric_stage4.py` and report
  per seed/profile plus totals and the single highest-value change.

## Ambiguities / lead rulings requested (A4)

- **A4-01 Legacy floors:** for stage-1, stage-2 and stage-3 imports, exact bounds for
  `known`, `as_of`, and scans; whether stage-3 import sets an `as_of` floor at all; which
  "highest day the document records" means (highest accepted day vs max day in any event/
  stored response); whether scan floor applies to stage-1/2 documents; persistence across
  re-export/reset.
- **A4-02 Late-scan response body:** for a scan whose day is below the deployment's existing
  highest scan day, does the 200 `deployment` show the submitted packages with
  `last_scan_day = day`, or the deployment's current latest-scan packages and highest
  `last_scan_day`? (Spec says last_scan_day = highest day among scans; world_4 only checks
  200.)
- **A4-03 Error priority:** on `POST /advisories/{id}/exploited`, priority among
  `withdrawn`, `already_exploited`, `before_publication`, and whether a since < published_day
  check is state after stale_time; on amendments/withdrawals `withdrawn` vs stale_time
  (stage-1 order says stale_time first).
- **A4-04 `known == highest accepted day`:** confirm prefix is "all requests accepted so far
  before any request with day > known", so same-day requests and late scans accepted while
  highest stays at known are included; and that any accepted 200/201 request with day > known
  (even plan/token/yank/freeze with no exposure effect) sets the cut.
- **A4-05 `known` on `/deployments/{id}`/unknown query params:** confirm ignored (current
  baseline ignores unknown query params) or 422.
- **A4-06 Acceptance open-exposure check moment:** when `day` > highest accepted, confirm the
  open-exposure test is at the current end-of-timeline state before the acceptance (no
  future events exist), and that 201 raises the highest day.
- **A4-07 Reopened exposure under prior acceptance:** confirm pair+day coverage means a new
  episode of the same deployment/advisory within an existing acceptance's until is accepted.
- **A4-08 Plans and plan-day acceptance:** confirm acceptance covering plan day (from <=
  plan day <= until) excludes it, expired before plan day counts, and rank weight/fix_by use
  severity/exploit/criticality/overdue on plan day.
- **A4-09 `known > as_of` severity:** confirm `fix_by` and weight on as_of use the advisory
  severity at end of `as_of` in the prefix, not severity at end of `known`.
- **A4-10 New advisory fields:** confirm `amended_day`/`withdrawn_day` appear in create,
  amend, withdraw, exploited and GET responses and stage-4 export, while old stage-3 stored
  idempotent responses keep their old shape.
- **A4-11 Flag with `since` on already-exploited advisory:** confirm 409 already_exploited
  leaves `exploited_day` unchanged (no move-earlier update).
- **A4-12 Stage-3 import replay:** confirm only stored POST responses replay old shape;
  new GET/list responses and new POSTs use stage-4 fields; re-export keeps stored old
  responses untouched.

## Reconciliation: lead rulings `949981f` and verifier checks `c29730a`

Lead rulings on A4-01..A4-12 are recorded in `ledger/stage-4/lead-rulings.md` (15 numbered
rulings). All ambiguities above are resolved; the binding points for review are:
legacy floors per document type (stage-3: `known`/scan floor H, `as_of` floor 0, scan
accepted iff `day >= max(H, highest-14)`; stage-1/2: `as_of`/scan/`known` floor H;
stage-4 export preserves floors; reset clears); late-scan response is the current
deployment record; error priority withdrawn -> already_exploited -> before_publication;
`known=K` prefix is all accepted 200/201 requests before the first accepted request with
`day > K` (any endpoint cuts, refused requests do not; `K == highest` includes all so far);
deployment GET ignores unknown params, repeated `as_of` 422; acceptance open-exposure
check is on current end-of-timeline state, then 201 raises day; acceptance coverage is
pair+`[from,until]` including reopened episodes; plan exclusion/weights evaluated on plan
day; `known > as_of` uses severity at `as_of` inside the prefix; stage-4 records always
carry `amended_day`/`withdrawn_day`/`accepted_until`, legacy stored replays keep old shape;
re-flagging an exploited advisory is `already_exploited` with no change; moment ordering
`(day, acceptance order)` includes late scans; acceptance validation/response exact;
amendment/withdrawal details.

Verifier W4-B (`c29730a`) added `checks_s4.py` (19 stage-4 checks), stage-4 quarter checks
(`quarter_s4_*`, custom 28-day model with starting-policy baseline), `timing_check_s4.py`
(full-volume incl. amendment/withdrawal/acceptance/known and full-history export/import),
`dashboard_check_s4.py` (Playwright desktop/narrow), plus updated fleet/resilience checks
(late-scan window in `checks_fleet.py`). These cover most of G4-01..G4-38. Remaining
behaviours still not exercised by shipped/verifier checks — critic probes will target
them, and verifier should add any it can before handoff:

- **R4-01 Ordering/idempotency on the new routes:** missing/unknown token 401 and
  duplicate `Idempotency-Key` header; refusal caching for amendments/withdrawals
  (`withdrawn`, `stale_time`) and acceptances (`not_exposed`, `stale_time`); replay of an
  amendment/withdrawal/acceptance after the highest day advanced or after withdrawal
  returns the original response; caller scope surviving token rotation and concurrent
  same-key retries on new routes; refusals on new routes do not raise highest accepted day.
- **R4-02 Amendment/withdrawal validation breadth:** heron/crane ecosystem range bounds
  and same-version spellings; wrong-type range list/elements, invalid/overlong versions;
  amendment then withdrawal preserves `amended_day`/current ranges/severity; future-day
  withdrawal; multiple same-day amendments in acceptance order.
- **R4-03 Late-scan/revision history interactions:** late scan dated before advisory
  publication (opens at publication day) or before withdrawal (creates historical episode
  closed at withdrawal day; absent now); late scan changing `via` (other package's
  requires) while exposure stays open; repeated identical-package late scan; late scan
  day 0; late scan rebuilding an amended ranges history; late scan below highest accepted
  but within 14 days when the deployment's prior last scan is lower (current vs as_of).
- **R4-04 `known` cut by non-exposure endpoints and query corners:** accepted plan,
  token rotation, yank or freeze with `day > K` cuts the prefix (verifier tests release
  only); default limit 100 with known; team token summary forbidden with known; repeated
  known/as_of plus `after`/limit ordering.
- **R4-05 Acceptance/plan corners:** acceptance with `day > highest accepted` while
  exposure open (201 raises day); `until == day`; `from` in body rejected 422; plan with
  only an accepted exposure and free slots is empty (rule 4 skips accepted); plan
  requested before a same-day acceptance is stored unchanged; plan day > highest accepted
  with acceptance `until` between; acceptance refusal cached after exposure later opens;
  day>highest acceptance open-exposure check; acceptance after stage-3 import.
- **R4-06 Legacy floor interaction:** after advancing far past H on a legacy import,
  scan acceptance is `day >= max(H, highest-14)` (combined floor and late window, not
  tested yet); stage-3 import followed by stage-4 amendment/withdrawal/acceptance and a
  late scan at/above floor.
- **R4-07 Stage-4 export/import concurrency and tamper breadth:** export concurrent with
  amendment/withdrawal/acceptance/late-scan writes (existing concurrent-export check uses
  only pre-stage-4 writes); structurally invalid stage-4 docs (not only wrong hash) 422
  atomic; kill -9 second crash after new stage-4 state; reset clears amendments/
  withdrawals/acceptances/known cuts; stage-4 export/import of accepted_until/exploited
  since/known cuts covered by `s4_roundtrip`/`s4_restart`, but re-export after more
  stage-4 writes not.
- **R4-08 Full-volume timing specifics:** timing_check_s4 covers amendment/withdrawal/
  acceptance/known/export-import/plans; critic will additionally check late-scan rebuild
  latency and post-late-scan exposure reads at volume, plus `GET /exposures` with known
  across filters under load.
- **R4-09 World_4 profiles and metric:** verifier `quarter_s4` uses a custom 28-day model
  (no `world_4.make_quarter`, no `shared`/`staggered`/`interrupted` profiles, no late
  flags/acceptances/late scans in the seeded play). Critic runs `metric_stage4.py` on
  `world_4.make_quarter` seeds 1-2 x standard/shared/staggered/interrupted and will report
  reference vs build losses and the single highest-value change.

## Metric: stage-4 reference starting policy (`metric_stage4.py`)

Reference service `RefService4` in `seats/critic/metric_stage4.py` implements the stage-4
starting policy from the lead rulings (stage-3 starting policy with open exposures accepted
on the plan day removed from ranking and rule 4; weights/fix_by/severity/criticality/
exploited evaluated on plan day). It reproduces `world_4.World` current and `as_of` views
on small quarters (world_3.audit all days, including late scans/amendments/withdrawals)
and plays `world_4.make_quarter(seed, profile)` with all world rule checks active.

Reference starting-policy losses, default size (200 deployments, 8 teams, 60 packages,
400 advisories, 90 days), identical seeded quarters:

| seed | standard | shared | staggered | interrupted | total |
|---|---|---|---|---|---|
| 1 | 264,684,883 | 357,566,545 | 341,455,425 | 377,832,213 | 1,341,539,066 |
| 2 | 188,147,019 | 321,877,347 | 299,740,873 | 346,668,346 | 1,156,433,585 |
| total | 452,831,902 | 679,443,892 | 641,196,298 | 724,500,559 | 2,497,972,651 |

Build losses, measured over HTTP against the committed snapshot `s4-851a8d6`
(`run_http_metric_stage4.py`, same eight seeded quarters, default size, 90 days):

| seed | standard | shared | staggered | interrupted | total |
|---|---|---|---|---|---|
| 1 | 153,647,821 | 198,437,496 | 173,790,098 | 252,257,399 | 778,132,814 |
| 2 | 122,777,760 | 161,770,202 | 135,380,842 | 184,736,836 | 604,665,640 |
| total | 276,425,581 | 360,207,698 | 309,170,940 | 436,994,235 | 1,382,798,454 |
| reference total | 452,831,902 | 679,443,892 | 641,196,298 | 724,500,559 | 2,497,972,651 |
| difference | -176,406,321 (-38.96%) | -319,236,194 (-46.98%) | -332,025,358 (-51.78%) | -287,506,324 (-39.68%) | -1,115,174,197 (-44.64%) |

Every quarter is lower than the starting-policy reference (seed 1: -41.98%;
seed 2: -47.71%); the build's world_4 rule checks pass on all eight (7647/6927/7997/
7089/8053/7104/7791/6877 HTTP calls, slowest request 0.084–0.179 s).

**Single highest-value change:** requirement-aware newest-compatible joint-upgrade
bundles with shared-slot group scoring (choose the newest non-yanked target outside all
current ranges; repair rule-3 requirements with newest compatible versions; score
closed weight per slot; complete rule 4 when cost < slots), with stage-4 plan-day
weighting using current severity/exploit `since`/acceptance coverage. This is the main
reason the build beats the starting policy by 44.64%; stage-3's measured newest
reference was -16.55% on six quarters and the stage-4 small-quarter newest reference
343,229 vs start 375,670 (-8.6%). The build planner already implements this; keep it,
and ensure weight profiles include fix_by+1/exploited_day/acceptance boundaries and
advisory revision tokens so amendments invalidate cached closed weights.

## Build recheck on W4-A `03a35044e7475b465a1e89b62af6996c5c8331a4` (implementation `d2bd688`)

- **Scope/delivery:** `stage-1` diff vs `81466f5`, `stage-2` vs `6c7a6be`, `stage-3` vs
  `cb9a242` all empty. `stage-4/` changed from baseline: `service.py`, `validation.py`,
  `store.py`, `state.py`, `Dockerfile`, `RUN.md`; dashboard HTML unchanged. Snapshot
  taken at `seats/critic/snapshots/s4-03a3504/stage-4`.
- **Static review (no blocker found):**
  - Check order/routing: new routes added to `PERMISSIONS`/`IDEM_VALIDATORS`/path-id
    prechecks; amendments validate ranges in advisory ecosystem; acceptances check
    deployment 404 before `has_open_exposure` 409; scan stale uses
    `max(scan_floor, highest_day - 14)`; other requests strict `day >= highest_day`;
    summary/exposures validation order `limit -> after -> as_of -> known -> ecosystem ->
    deployment 404`.
  - Timelines: `_moment_live`/`_rebuild_live` mirror `world_4` moments `(day, seq)` and
    same-day change replacement; late scans mark dirty and rebuild from filtered raw
    scans/revisions/withdrawals; current packages/last_scan_day follow latest scan by
    `(day, seq)` and highest scan day; scan 200 response projects current deployment
    (ruling A4-02).
  - `known`: `_known_cutoff` is the first non-refusal accepted event with request day >
    known; prefix state filters scans/revisions/withdrawals/acceptances/settings by
    `seq < cutoff` and `day <= read_day`; affected deployments rebuild, unaffected live
    timelines are shared safely because future `day > read_day` moments are filtered;
    exploit history is prefix-filtered by acceptance sequence; prefix caches cleared on
    timeline events and cutoff-key changes cover settings/exploit/acceptance visibility.
  - Planner: acceptance-filtered plan view excludes accepted pairs from ranking and
    rule 4; profile thresholds include fix_by+1, exploited_day, acceptance from/until+1;
    weights use plan-day severity/exploit/overdue/criticality; lazy upper-bound heap
    still bounds score by max open weight over repair closure; caches keyed on
    view revision/pkg revisions/accepted profile.
  - Store: stage-4 format carries all events/floors; stage-1/2 set all three floors to
    highest day; stage-3 sets scan/known floor to highest day; stored legacy idempotency
    responses untouched. Candidate check pending on a stage-3 export that itself has a
    non-zero `history_floor` (from a nested stage-2 import) vs ruling A4-01's "as_of floor
    0 for a stage-3 document" — builder preserves payload `history_floor` (line in
    `store.py` stage-3 branch); verify whether the ruling intends 0 in the nested case.
- **Independent probes (`seats/critic/probe_stage4.py` on snapshot `s4-03a3504`): 0
  fails.** Covers: missing-token 401 new routes, duplicate Idempotency-Key header 422,
  heron/crane amendment bounds and malformed ranges, same-day amendments, future
  withdrawal, amendment-then-withdrawal fields, withdrawn/stale/not_exposed refusal
  caching and replay after day advance+withdrawal, team key scope across rotation, ops
  separate caller scope, concurrent same-key acceptances, future-day acceptance, until==day,
  expired accepted_until, plan with only accepted exposures empty, plan-before/after
  same-day acceptance, plan day past/at acceptance until, late scan before publication,
  late scan before withdrawal, via-changing late scan, late scan rebuilding amended-ranges
  history, known cut by plan with later day0 late scan hidden/visible by known/current,
  team summary known 403, real stage-3 export import old-shape replay/new fields, floors
  and combined `max(floor 5, highest-14)` after advancing to day 30, stage-4 amendment +
  acceptance after import.
- **Superseding revision `851a8d6`:** builder changed `stage-4/store.py` stage-3 import
  floors to `(0, highest_day, highest_day)` (full history restored, as-of floor 0) per
  ruling A4-01; snapshot `snapshots/s4-851a8d6`; probe suite rerun **0 fails**. The
  nested history-floor concern is resolved. All other findings above apply unchanged
  (diff is only `store.py` 3 lines + decisions).
- **Dashboard regression (`ui-s4-851a8d6/report.json`):** desktop 1440x900 and narrow
  390x844 all contract states pass: pre-open hidden, invalid token error, team token
  error hiding fleet, loaded summary day 20/open 120/overdue 60/exploited 36/risk 437385,
  50 ordered rows across plain/wren/heron/crane, exploited/open/overdue states, ecosystem
  filter wren and refresh preserves token/filter, failed refresh hides fleet and recovers,
  empty filter note, no clipping/overflow, no external requests, no page errors, no
  failed requests. Console shows expected API 401/403 during error flows plus the known
  favicon 404 (same optional MINOR as stage 2). No stage-4 UI regressions.
- **Verifier suite note:** `check_exposure_s4.py` run at `verifier-s4-01.log` showed 121
  pass / 3 fail; verifier was mid-edit of `checks_s4.py` (uncommitted at 00:22) for those
  checks; the failed check scripts reproduced check-side expectation/order issues, while
  the critic probe passed all same behaviours on `s4-851a8d6`. Awaiting verifier's
  committed fix and clean rerun; no build finding from those logs.
- Pending: build metric on the eight quarters; verifier final suite + timing outcome.

## Final verdict on `851a8d68e0fbcb409a390c344e294ee48140d070`

**Verdict: CLEAR — no open BLOCKER, MAJOR or MINOR stage-4 findings.**

- **Revision:** `851a8d6` (implementation `d2bd688` + A4-01 stage-3 legacy import
  floor fix) supersedes handoff `03a3504`. Frozen trees unchanged (diff vs `81466f5`,
  `6c7a6be`, `cb9a242` all empty). Snapshot `snapshots/s4-851a8d6`; diff from
  `03a3504` is only `stage-4/store.py` (`floors = (0, H, H)` for stage-3 documents) and
  `ledger/stage-4/decisions.md`.
- **Static review:** moment timelines/rebuild, same-day acceptance ordering, known
  prefix cutoff/read-day truncation and cache invalidation, acceptance open check and
  pair coverage, rule-4 acceptance exclusion, plan view/profile caching with amendment
  revision keys, lazy upper-bound planner soundness, legacy floors and old-shape replay
  all reviewed with no defect found.
- **Independent probes:** `probe_stage4.py` on `s4-851a8d6`: **0 fails** (new-route
  401/duplicate key/refusal caching/replay/caller scope/concurrency; heron/crane
  amendment bounds and malformed ranges; same-day amendments; future withdrawal;
  amendment-then-withdrawal fields; withdrawn/stale/not_exposed reuse; late scan before
  publication and before withdrawal; via-changing and amended-history late scans; known
  cut by plan with day0 late scan hidden/visible; team summary known 403; real stage-3
  export import old-shape replay, floors 0/H/H, combined max(H, highest-14) after
  advancing to day30, stage-4 amend+accept after import).
- **Metric:** see table above — build total **1,382,798,454** vs starting-policy
  reference **2,497,972,651** (-1,115,174,197, -44.64%), lower on all eight quarters.
- **Dashboard:** critic Playwright review desktop 1440x900 and narrow 390x844 passed all
  contract states (`ui-s4-851a8d6/report.json`); no clipping, external requests, page
  errors or failed requests; only inherited expected error-flow 401/403 console lines
  and favicon 404.
- **Verifier PASS on `851a8d6` (`ee6d9df`):** isolated harness `exposure-s4-03` stages
  1-4 pass, `claimed_stage: 4`; 124/124 API checks (`verifier-s4-04.log`); dashboard
  desktop+narrow PASS; full-volume timing/concurrency PASS (`verifier-s4-timing-01.log`)
  4,112 requests max 0.499 s, p95 0.011 s, slow=0, errors=0, 180/180 plan days,
  50-way max 0.039 s; verifier quarter loss 426,765 vs 433,580. Host load 9.8–14.3.
- **Stage-4 is CLEAR from critic and ready for lead freeze.**

## Next

- Await lead freeze of stage 4; do not open any later stage without dispatch.
