# Stage-4 implementation decisions (W4-A, @safwaanuddin/builder)

Built from `challenges/exposure/spec/stage-4.md`, the stage-1/2/3 requirements it
continues, `world_4.py`, `fixtures.py`, `held.py`, `conftest.py`,
`stage_4/test_sample.py`, `ledger/stage-4/criteria.md`, and the stage-3 lead rulings
(where stage 4 does not replace them), on top of the frozen stage-3 tree copied at
`8f41fb1`. `stage-1/`, `stage-2/` and `stage-3/` were never edited.

## Moments, timelines and exposures

- Every accepted event is stored in the event log in acceptance order; its event-log
  index is its sequence number. A moment is `(day, sequence)` and moments sort by that
  pair, matching the simulator's global request sequence within each day.
- Per deployment we keep raw scans `(day, seq, packages)`, and per advisory raw
  revisions `(day, seq, ranges, parsed_ranges, severity)` plus an optional withdrawal
  `(day, seq)`, exploit history `(seq, since)`, and acceptance entries
  `(from, until, seq)`. Deployment settings history keeps
  `(day, seq, criticality, windows)`.
- Live exposure timelines (World-4 `live`: running packages, `via`, held open records,
  and the list of every opened episode with `opened_day`, `closed` day and per-day
  version/`via` changes) are maintained incrementally for chronological events. A
  scan whose `day` is lower than the current highest accepted day marks that
  deployment's timeline dirty and removes its cached live state; the timeline is
  rebuilt lazily from all its scans and the advisory revisions/withdrawals for every
  package key it has ever scanned, sorted by `(day, seq)`, exactly as `world_4`
  rebuilds it. Advisory publication/amendment/withdrawal updates live timelines at
  their own `(day, seq)` moment when the deployment currently runs the advisory's
  package.
- Reading a day (`as_of` or current highest accepted day) lists episodes with
  `opened_day <= day` and (`closed` is null or `closed > day`), using the last
  version/`via` change with change-day `<= day`. The advisory's severity on the read
  day is the last revision with revision-day `<= read_day`; `fix_by` is
  `opened_day + band days` for that severity (rule 5 as restated). `exploited` is
  `exploited_day <= read_day`, using the flag's `since` value. Withdrawing or
  narrowing ranges closes an open episode at the moment's day; amending/reopening
  starts a new episode with its own `opened_day`.
- `via` is computed at each scan moment from the running packages' release
  requirement graphs and stored with each version/via change, reproducing `tops`.
- A scan is accepted when `day >= max(highest_day - 14, scan_floor)`; other requests
  keep the stage-1 rule `day >= highest_day`. After a legacy (stage-1/2/3) import the
  legacy scan floor is the document's highest day, so any earlier scan is
  `409 stale_time` even within 14 days. A late scan lower than the deployment's
  latest scan by `(day, seq)` does not change its current running packages or
  `last_scan_day`; it only rewrites history. Scan responses project the deployment
  after the scan (latest scan up to now, highest scan day).

## Amendments, withdrawals and exploit flags

- Advisory records always include `amended_day` and `withdrawn_day` (null unless set),
  current `ranges`/`severity`, and existing fields. Amendments accept `day` plus at
  least one of `ranges` (1–10 valid ranges in the advisory's ecosystem) and `severity`
  (0–100); withdrawals accept `day` only; both require an `Idempotency-Key` and return
  `200 {"advisory": {...}}`. New events `amendment` store only the supplied fields;
  `withdrawal` stores `day`; both update the current advisory and append a raw
  revision/withdrawal moment. Amendment updates `amended_day` to its `day`, keeps the
  other current field, and increments the advisory internal revision used to key
  weight/span caches.
- Exploit flags accept optional `since` (integer 0..flag day); omitted means the flag
  day. State checks run after stale-time in order: withdrawn (`409 withdrawn`), already
  flagged (`409 already_exploited`), `since < published_day` (`409 before_publication`).
  The event stores both the flag day (`day`) and effective `exploited_day` (`since`);
  replay reconstructs the same advisory and exploit history. `exploited_day` is
  retroactive for reads of earlier days when the flag is known to the queried
  knowledge state.
- Request check order for all new routes follows §4: token, role, path advisory id
  (`404`), body validation (`422`), key/repeat/reuse (`422`/`409`), `stale_time`
  (`409`), then state errors. Legacy stage-3 idempotency responses keep their old
  stored shape byte-for-byte.

## Reading what was known (`known`)

- `GET /exposures` and `GET /summary` validate query parameters in the order `limit`,
  `after`, `as_of`, `known`, `ecosystem` (422), then deployment ownership/existence
  (404). `known` requires `as_of`, digits-only day syntax, `as_of <= known <=
  highest_day`, and `known >= known_floor` (the legacy import floor); failures are 422
  checked after `as_of`.
- The prefix for a `known` day ends at the first accepted (non-refusal) event whose
  request day is greater than `known`. Refusals never trigger the cutoff; exploit
  request days (not `since`) and scan request days (the scan's `day`) are used.
  `known == highest_day` with no later event simply reads the current state.
- Prefix reads build a lightweight filtered state instead of replaying the log:
  scans, advisory revisions and withdrawals are kept when `seq < cutoff` and
  `day <= read_day`; acceptances when `seq < cutoff` and `from <= read_day`;
  settings when `seq < cutoff` and `day <= read_day`; exploit history when
  `seq < cutoff` (so a late exploit flag's retroactive `since` is hidden or shown by
  acceptance order, independent of its own day). Dependencies whose live timelines
  have no post-cutoff moment with `day <= read_day` share the main live timeline
  objects because `rows_at(read_day)` filters future changes/opens/closes; affected
  deployments are rebuilt from the filtered raw moments. Cached prefix states are
  cleared whenever a timeline-affecting event (scan, advisory, amendment, withdrawal)
  occurs, because shared live objects can then mutate.
- `GET /exposures?known` and `/summary?known` compute the same rows/summary at
  `as_of` from that prefix (including `accepted_until`, acceptance zero weights,
  exploit flags, severity on `as_of`, `via`, and deployment criticality at `as_of`).
  `GET /deployments/{id}?as_of=` always shows the deployment as known now at the end
  of `as_of` (latest scan by `(day, seq)` with scan day `<= as_of`, highest scan day
  `<= as_of`, settings history at `as_of`) and does not use `known`.

## Accepted risk

- `POST /acceptances` allows ops and team callers; a team's foreign deployment and an
  unknown deployment are `404 not_found`; body IDs must match the id grammar (422
  otherwise), `until >= day`, and unknown fields are 422. After stale-time, the
  deployment ownership check runs first, then an advisory is `409 not_exposed` when
  the deployment has no open exposure now (unknown, withdrawn, package not run, or
  current version outside current ranges). Acceptance history is stored per
  `(deployment, advisory)` with `from = request day`, `until`, and sequence; multiple
  overlapping acceptances are allowed.
- `accepted_until` on a row at read day is the highest `until` among the pair's
  acceptances covering `from <= read_day <= until` in the queried knowledge state.
  When non-null, the row's `overdue` is false and its weight is 0 in summary risk.
  Rows carry `accepted_until` on every exposure response. Acceptances accepted with a
  later day do not raise the highest accepted day until their own success; refusals
  change nothing.

## Plans and starting policy

- The stage-3 improved requirement-aware planner is retained with stage-4 changes:
  the plan view excludes withdrawn advisories and every open exposure accepted on the
  plan day; open-exposure `fix_by` is computed with the advisory's severity on the
  plan day; `exploited` uses the current `since`; gain penalties for newly opened
  exposures are waived when that pair is accepted on the plan day; rule-4 ranking
  uses only non-accepted open exposures. Rule-3 joint validity, rule-4 completeness,
  shared-slot cost, and ruling-8 output ordering are unchanged.
- Plan base views and accepted-filtered views are cached per view revision/profile;
  weight profile thresholds include late (`fix_by + 1`), exploit (`exploited_day`),
  and acceptance `from`/`until + 1` boundaries, so prepared weights/views can be
  shared across plan days with the same profile. Planner caches include advisory
  revision tokens so amendments invalidate closed-weight/span caches.
- Upgrades that fail need no service state change: plans never modify running
  packages; the scanner's next report is the only thing that changes deployment state.

## Export, import and legacy floors

- Stage-4 export format is `exposure-stage-4-export`, version 4, gzip+base64 with
  sha256 of compressed bytes and payload `{events, highest_day, history_floor,
  scan_floor, known_floor}`. Events include all stage-4 event types and the full
  acceptance-ordered log; compact plan idempotency responses are expanded on import.
- Stage-4 import accepts v4, stage-3 v3, stage-2 v2 and frozen stage-1 v1. Legacy
  documents widen advisory events with `amended_day: null, withdrawn_day: null` and
  exploit events with `since = day` (idempotency responses untouched), and map old
  releases/scans/plans as before. Per lead ruling A4-01, stage-3 documents restore
  full history (as-of floor 0) and set both `scan_floor` and `known_floor` to the
  document's highest accepted day; stage-1/2 documents set all three floors to their
  highest day. Stage-4 self export/import preserves floors; native/reset floors are
  0. Floors persist as days advance and are cleared by reset. Tampered/corrupt docs
  fail with 422 atomically before installing state.
- Replay validation covers stage-4 state errors (withdrawn revision, duplicate
  exploit/withdrawal, invalid `since`, acceptance without an open exposure, canonical
  fields), while preserving completed old-shape responses verbatim.

## Verification notes

- Direct stage-4 suite (`seats/builder/test_stage4_full.py`) covers validation/error
  order and advisory revision fields, amendment/withdrawal effects on exposures and
  history, late-scan 14-day boundary and timeline rewrite/`via`/`last_scan_day`,
  exploit `since` retroactivity and `known` hiding, excess/overlapping acceptances and
  accepted risk weight/overdue/rule-4 exclusion, export/import roundtrip and tamper
  atomicity, legacy stage-3 import floors and old-shape idempotency replay, and
  concurrent reads; all pass. The stage-3 direct regression suite (with only the
  stage-4 export format assertion adjusted) passes all sections against stage-4.
- `world_4` small quarters across seeds 1–9 and all four profiles play and pass
  `sim.audit(..., days="all")` including every captured `known` snapshot; default
  seed-1 standard/shared/staggered/interrupted and seed-2 standard play and pass the
  default audit, with losses 153,647,821 / 198,437,496 / 173,790,098 / 252,257,399 /
  122,777,760. SIGKILL restart after amendments, late exploit, acceptance and late
  scan reproduces all current, `as_of`, `known`, summary and advisory reads exactly.
- Supplied harness host-mode run into `band-work/checks/exposure-s4-01`: stages 1–4
  all pass (`claimed stage: 4` on the shipped checks); issue 6/6 sample tests passed.
- Full-volume stage-4 benchmark (`bench_stage4_volume.py`: 300 deployments, 100
  packages, 3,000 releases, 600 advisories, 30 packages/deployment, 54,000 initial
  exposures, 180 days; day 1 amendments/withdrawals/exploit `since`/acceptances/late
  scans, periodic revisions/acceptances/late scans, plans every day): slots=1 179
  plans total 1.83 s, slowest 0.051 s (200-day style cold day-0 plan 0.029 s);
  slots=18 total 1.89 s, slowest 0.058 s; `GET /exposures` current/as_of/known first
  pages 0.0014–0.0029 s; `/summary` current/as_of/known 0.019–0.020 s;
  deployment as_of 0.0003 s; export 0.020 s; stage-4 re-import 0.19–0.23 s. Importing
  a frozen stage-3 54k-exposure export takes 0.13 s and plans over 180 days stay
  under 0.02 s after the cold day 0.

## What I did not do

- Did not implement any stage-5 features or read later-stage material.
- Did not read verifier check code or held-quarter reference keys.
- Did not run the supplied harness more than once before handoff (host mode,
  `exposure-s4-01`), and did not run harness checks after handoff.
