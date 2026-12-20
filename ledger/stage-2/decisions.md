# Stage-2 implementation decisions (W2-A, @safwaanuddin/builder)

Built only from `challenges/exposure/spec/stage-2.md` (together with the stage-1 spec
it continues), the stage-2 sample/world_2.py/held.py/fixtures.py/conftest.py, and
`ledger/stage-2/lead-rulings.md` (commit `ed4d66b`). `stage-1/` was never edited and
no stage-3/stage-4 material was opened.

## Architecture carried forward and widened

- **Runtime:** Python 3.12 standard library only, threaded HTTP server with one state
  lock; no runtime network. `versions.py` is new; Dockerfile copies it and `dashboard.py`.
- **Packages:** identity is `(ecosystem, package)` everywhere: releases are stored per
  package key and version order-key; advisories reference `(ecosystem, package)`;
  deployment packages are a dict keyed `(ecosystem, package)`; exposures carry
  `ecosystem` and `package`; plans emit upgrades with `ecosystem`. Every package-naming
  response includes `ecosystem` (including `"plain"`). Deployment `packages` and scan
  response packages are sorted by raw `(ecosystem, package)` string order.
- **Versions:** `versions.order_key(ecosystem, text)` implements plain/wren/heron/crane
  exactly as written (ASCII, length <= 64) and mirrors `world_2.order` key-for-key
  (verified on curated edge cases and generated quarter versions). Equality is key
  equality, so different spellings are the same version for releases, scan checks,
  range containment, plan targets, yank lookup and exposure matching. Records preserve
  request spelling: releases/advisories/ranges echo request text, deployment packages
  and exposure versions keep latest scan text, plan targets and yank responses use the
  stored release spelling.
- **Yanks / freezes:** both are idempotent POST endpoints in §4 check order:
  token -> role -> body -> Idempotency-Key -> stored repeat/reuse -> stale_time ->
  state (`unknown_release` then `already_yanked`; unknown/foreign deployment `404` for
  freezes). Yank sets `yanked=True` on the release record and never removes it (scans
  may still report it); the planner filters yanked releases from candidate targets.
  Freeze stores `[from, until]` intervals per deployment (inclusive, future-dated,
  overlapping allowed) and never alters the deployment record; planner eligibility
  requires both `day % 7 in windows` and not frozen on `day`.
- **Plans:** implemented the slot-aware improved policy matching lead ruling 4 and the
  critic's combined recommended policy (verified identical quarter losses on
  world_2.make_quarter seeds 1..5):
    * Every eligible deployment (`windowed`, not frozen) contributes its open exposures
      grouped by `(ecosystem, package)`.
    * For each package and each released non-yanked version newer than that
      deployment's running version, merged range interval difference arrays compute the
      total open weight closed on the plan day (and whether at least one exposure is
      closed) across all deployments, with running version comparison in ecosystem
      order.
    * `plain`: one one-slot action per `(deployment, package)`, choosing the version
      closing the greatest weight (ties newest).
    * Non-plain: one action per `(ecosystem, package, version order key)` whose value is
      the sum of closed weights over every eligible deployment where that version closes
      at least one exposure; selecting the action covers all those deployments in one
      shared slot (members already covered by an earlier selected action are excluded
      and the group weight recomputed).
    * Actions are ranked by closed weight desc, then lowest member `deployment_id`,
      `ecosystem`, `package`, and newest version; the top `slots` actions are selected.
      This guarantees slot cost <= slots, at most one upgrade per `(deployment, package)`,
      and (if cost < slots) coverage of every closable pair required by rule 4, including
      zero-weight closable exposures; no non-closing upgrades are ever emitted.
    * Upgrades are emitted in lead-ruling-4 order: group weight closed desc, then
      `deployment_id`, `ecosystem`, `package` asc (deterministic).
- **Persistence/WAL:** same fsynced group-committed WAL and atomic snapshot design as
  stage-1, carried into stage-2; new `yank`/`freeze` events replay through the same
  `State._apply`. Snapshots and restarts preserve releases (with yanked flags),
  freezes, ecosystems, token history, idempotency records and highest day.

## Stage-1 import and stage-2 export/import

- **Stage-1 import:** `parse_export_document` accepts the exact frozen
  `exposure-stage-1-export` version-1 document/checksum (canonical envelope, payload
  `events`/`highest_day`, sha256). Legacy domain payloads are widened to plain
  (`ecosystem: "plain"` added to release/advisory/scan packages/plan upgrades) before
  canonical replay; nested idempotency responses are left untouched, so a pre-export
  completed response replays with its exact old shape (no retroactive ecosystem field).
  New reads after import show `ecosystem: "plain"`. All restored state (tokens/history,
  releases, advisories, scans, changes, plans, exposures, idempotency, highest day) is
  replayed and validated atomically.
- **Stage-2 export format (version 2, compressed):** `GET /_test/export` returns
  `{"format":"exposure-stage-2-export","version":2,"encoding":"gzip+base64",
  "data":"...","sha256":"<sha256 of gzip bytes>"}`. The decoded payload is
  `{"events":[...],"highest_day":N}`. Idempotency responses that are exactly
  `{"plan": <plan event payload>}` are omitted in export and restored on import (avoids
  duplicating large shared-slot plans); every other completed response, refusal and
  legacy old-shape response is kept verbatim. The document is built and serialized
  completely while holding the state lock (no deep copy; returned fields are immutable
  strings), so concurrent writes cannot make an export self-inconsistent. Import
  validates the exact envelope/encoding/base64/checksum/gzip/JSON, payload shape,
  highest day, fully replays every canonical event (including yank/freeze and plan slot
  cost checks), and builds a temporary state before atomically swapping; any failure is
  `422 validation_failed` changing nothing. Compression keeps full-volume 180-day
  export ~3 MB and ~0.3 s, import ~1.6 s in local full-volume benchmarks.

## Dashboard

- `GET /dashboard` (no auth, ignored Authorization, inline HTML/CSS/JS only; no external
  scripts/styles/fonts/images/links). Token input, Open fleet, Refresh and ecosystem
  select (`""`, plain, wren, heron, crane) are always visible; summary cards and
  exposure rows live in a hidden fleet section/container until a successful read.
- Open reads `/summary` then `/exposures?limit=50[&ecosystem=...]` with
  `Authorization: Bearer <token input>` using the current select value; both must
  succeed before rendering. Refresh re-reads both with the current token input and
  select value. Changing the select while a fleet is shown re-fetches exposures for the
  filter while keeping the summary.
- Any failed read clears/hides all `summary-*` and `exposure-*` elements, empties the
  `exposures` container and shows `dashboard-error` with a non-empty message; a later
  success clears and hides the error. Row testids are exactly
  `exposure-{deployment_id}/{advisory_id}` with children `-package` (`"<eco> <pkg>"`),
  `-version` (stored text), `-due` (decimal `fix_by`), `-state`
  (`exploited` > `overdue` > `open`). `exposures` direct children are only the first 50
  rows in API order. Layout is responsive at narrow widths (390 px tested, no
  horizontal overflow).

## Lead-ruling alignment

- `GET /exposures?ecosystem=`: only the four exact values; empty/other/repeated -> 422;
  query syntax validated before `deployment_id` 404; filtered before pagination;
  dashboard omits the param for `""`.
- Yanks/freezes check order, responses, state effects and `deployment_id` id-regex body
  validation follow ruling 5/9; freeze does not change the deployment record; multiple
  overlapping freezes allowed.
- Dashboard states follow ruling 7; version edge readings follow ruling 8 (matches
  world_2); ecosystem field presence follows ruling 10 except replayed old responses.
- No deviations from `ledger/stage-2/lead-rulings.md`; planner follows ruling 4 ordering
  and the ruling 2 baseline was used as the comparison reference (our build matches the
  critic's combined recommended policy: loss 120,732,483 vs starting-policy 293,795,442
  on seeds 1..5, -58.91%).

## What I did not do

- No stage-3+ features (no requirements/dependencies, top-level packages, as-of reads,
  amendments/withdrawals, accepted risk, failed upgrades).
- Did not read `stage-3.md`, `stage-4.md`, `world_3.py`, `world_4.py` or later tests.
- Did not run the supplied harness more than once (host mode, into
  `band-work/checks/exposure-s2-01`) and not after handoff.
