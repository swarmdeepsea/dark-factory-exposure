# Stage-1 implementation decisions (W1-A, @safwaanuddin/builder)

Built only from `challenges/exposure/spec/stage-1.md`, the shipped stage-1 sample,
`world_1.py`/`fixtures.py`/`held.py`/`conftest.py` (stage-1 material), and the lead
rulings in `ledger/stage-1/lead-rulings.md` (commit `7aa9e43`). No later-stage spec or
test material was opened.

## Architecture

- **Language/runtime:** Python 3.12, standard library only (`http.server.ThreadingHTTPServer`,
  `json`, `threading`, `hashlib`, `bisect`). No third-party packages, so runtime needs no
  network. Base image `python:3.12-alpine`.
- **Linearizability:** one re-entrant state lock serialises every request's validation,
  state lookup and mutation. Request bodies are read and parsed after the lock is acquired
  so multi-failure precedence matches §4 exactly. 50 in-flight requests are handled by
  thread-per-connection with `request_queue_size=512` and keep-alive.
- **Persistence:** every accepted mutation and stored idempotency refusal is represented as
  one event dict, applied to in-memory state, appended to an in-memory batch, and written
  as a JSON line to `data/wal.jsonl`. A background writer group-commits pending events with
  `flush` + `os.fsync` before any HTTP response depending on them is sent (mutations wait
  for their sequence number; reads and idempotency replays wait for the latest sequence
  they observed). `POST /_test/reset` and `POST /_test/import` write an atomic snapshot
  (`tmp` + fsync + `os.replace` + directory fsync) under a new generation, truncate the
  WAL, and only then return `204`. Startup loads the snapshot, replays matching-generation
  WAL records through the same event applicator, writes a fresh snapshot and starts with
  an empty WAL. A partial trailing WAL line from a SIGKILL is ignored; generation
  numbers make an old WAL harmless if a crash lands between snapshot rename and WAL
  truncation.
- **Events and export:** state is event-sourced since the last reset. `GET /_test/export`
  returns `{"format":"exposure-stage-1-export","version":1,"payload":{"events":[...],
  "highest_day":N},"sha256":<sha256 of canonical {format,version,payload}>}`. Import
  verifies the exact shape, format/version, checksum, every event's schema and state
  consistency, and that replayed `highest_day` matches, all into a temporary state before
  atomically replacing live state; any failure is `422 validation_failed` and changes
  nothing. Closed exposures are derivable from the scan/advisory events, and every
  release, advisory, scan, change, token rotation, plan and stored §12 response is in the
  event list.
- **Idempotency:** stored under `(caller_identity, key)`, where caller identity is
  `feed`, `scanner`, `ops` or `team:<team_id>` (not the token). Record fields: caller,
  key, normalised path, canonical JSON body string (`sort_keys=True`, compact
  separators), stored status and response object. Lookup happens after body validation
  and key-header validation, before `stale_time`; a matching path+body replays the stored
  status/body and waits for that record's WAL durability; a mismatch returns
  `409 idempotency_key_reuse`. Once body+key pass, every later response including
  `409 stale_time`, `404` unknown team, `409 token_taken`, `already_*`, `unknown_release`
  and `already_planned` is stored. Pre-key failures (401/403/path-404/body-422/missing or
  invalid key) are not stored. Duplicate `Idempotency-Key` headers are rejected `422`.
    - Known subtlety: a request whose body matches a stored key still validates its body
    first, per the ruling that key checks run "together with body validation, before
    repeated-key".

## Ambiguity readings (all consistent with lead rulings 1–8)

- **`POST /tokens` target/response:** `role` must be exactly `"feed"` or `"scanner"`;
  `team_id` must match the id regex and be an existing team. Both/neither/any extra field
  or role `"ops"` → `422`. Response never repeats the token:
  team → `{"token":{"team_id":id,"day":d}}`, role → `{"token":{"role":role,"day":d}}`.
  State order after stale_time: unknown team `404` then `token_taken` `409`. A token is
  taken if it is in `used_tokens` or equals any current team id, deployment id or
  advisory id.
- **Reset uniqueness/emptiness:** empty `teams` and `deployments` lists are valid; all
  ids (`team_id`, `deployment_id`) and all tokens (team, feed, scanner, ops) are
  non-empty, pattern-checked for ids, and mutually unique across the whole body. Reset
  clears token history, idempotency records and all domain state, sets highest day 0,
  ignores Authorization and returns `204` with no body.
- **Token history:** reset clears it (old strings become reusable); export/import
  preserves it through the event log.
- **`GET /exposures` query precedence:** duplicate known query parameters are `422`;
  unknown query parameters are ignored. Query syntax (`limit` 1..500 integer, `after`
  exactly two valid ids joined by `/`) is validated first (`422`), then
  `deployment_id` existence/ownership (`404`); 422 wins when both are bad. Filtering and
  ordering use raw string comparison on `(deployment_id, advisory_id)`; `after` is a
  strict `>` on the tuple and need not exist. The page scan stops after `limit+1`
  matching rows, so `has_more` is exact.
- **Exposure lifecycle:** a rescan reporting a different still-vulnerable version updates
  `version` and keeps `opened_day`/`fix_by`; closing deletes the open exposure and a later
  vulnerable scan opens a fresh one with a new `opened_day`/`fix_by`. Advisory
  publication opens exposures on `published_day` for deployments whose latest scan runs
  an in-range version. An exploit flag marks open and future exposures `exploited`.
- **Plans:** implemented lead ruling 7 exactly: for every windowed deployment and each
  package it runs with open exposures, consider every released version strictly newer
  than the running version; choose the version closing the greatest total open weight on
  the plan day (`criticality × severity × 10(exploited_day≤d) × 5(d>fix_by)`), ties to
  the newest version; skip pairs no candidate closes. Rank pairs by weight closed desc,
  then lower `deployment_id`, then lower package name; take up to `slots`. Zero-severity
  (weight 0) closable exposures are still included so rule 4 holds. No non-closing
  upgrades are added. Version interval coverage is computed with merged ranges and
  bisect-based difference arrays, so plans stay fast on large volumes.
- **Plan output order:** upgrades are listed in pair rank order; each upgrade is exactly
  `{"deployment_id","package","version"}`.
- **`/health` and `/_test/*`:** no auth required and Authorization is ignored. Unknown
  routes/methods (including custom verbs via `Handler.__getattr__`), malformed path ids
  and unknown path ids return the JSON `404 not_found` envelope.
- **Request-body details:** JSON bodies must be objects; non-finite numbers and malformed
  UTF-8/JSON are `422`; booleans and floats are not integers; unknown fields are rejected
  at every object level. JSON objects with duplicate keys follow Python's last-value
  parsing (not specified by the spec). Version parsing uses the exact §3 regex with
  `fullmatch` (max 9 digits per part, no leading zeros).
- **Scan/change/reset ordering:** reset deployment order is preserved internally but
  never exposed as an order; scan package lists in responses and events are in raw
  package-name order; windows keep caller-supplied order; deployments' `packages` in
  responses are sorted by package name.
- **Summary:** computed from open exposures at the highest accepted day with the
  deployment's current criticality (all accepted changes are effective from their day
  onward, and no future-dated change can exist after acceptance). Summary is cached per
  state version and invalidated on every non-refusal event.

## Fix round 1 (W1-A, F-01 / F-02)

- **F-01 (BLOCKER, export race):** `build_export_document` now deep-copies `state.events`
  while still under the state lock, so the returned document, its checksum and later
  serialization outside the lock are isolated from concurrent writes. Import validation
  and checksum are unchanged. Regression check:
  `ledger/stage-1/builder-checks/test_concurrent_export.py`.
- **F-02 (MINOR, trailing slash):** `app.py` no longer strips trailing `/`; paths route
  strictly, so `/summary/` and other trailing-slash paths return the JSON
  `404 not_found` envelope per lead ruling 8.

## What I did not do

- Did not implement any stage-2+ feature (no ecosystems, shared-slot upgrades, dashboard,
  requirements, as-of reading, amendments/withdrawals, accepted risk, failures).
- Did not read `stage-2.md`..`stage-4.md`, `world_2.py`..`world_4.py` or later-stage
  tests/verifier check code.
- Did not run the supplied harness more than once (host mode, into
  `band-work/checks/exposure-s1-01`), and did not run it after handoff.
