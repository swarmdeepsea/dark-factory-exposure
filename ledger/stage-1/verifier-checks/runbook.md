# Stage-1 verifier checks — runbook

Owner: `@safwaanuddin/verifier` (work item W1-B). These checks are independent of the shipped
harness and were written from `stage-1.md` §§1–14 **before** any implementation was seen.
They never edit product code.

Files in this folder:

| File | Purpose |
|---|---|
| `check_exposure_s1.py` | Main acceptance suite (API, validation, auth, ordering, idempotency, state transfer, restart, concurrency). One fresh `POST /_test/reset` per check. |
| `checks_api.py` | Health/reset, auth and permissions, tokens, releases, advisories. |
| `checks_fleet.py` | Deployments, scans, changes, exposures, GET /exposures listing, summary, plans. |
| `checks_resilience.py` | Idempotency, request-check ordering, export/import, kill -9 restart, concurrency, unknown routes. |
| `checks_quarter.py` | Independent seeded 28-day quarter: model-checks every day (deployments, exposures, summary, plan rules), compares quarter loss against the §14 starting policy, and checks the lead-ruled planner policy. |
| `timing_check.py` | Per-request latency limits, full data-volume state (20 teams, 300 deployments, 100 packages, 3000 releases, 600 advisories, 30 packages/deployment, 180 plan days), export/import timing, and 50 requests in flight. |
| `common.py`, `registry.py` | Shared HTTP client/assertions and check registry. |

The checks need the working folder's `.venv` Python (it has `httpx`). Nothing is imported from
the shipped harness or from the service.

## How to run against a builder revision (separate worktree)

Never switch the shared checkout. Create a verifier worktree at the revision under test:

```sh
cd /Users/safwaan/dark-factory/band-work/result
git worktree add /Users/safwaan/dark-factory/band-work/verify/s1-<short-rev> <full-commit>
```

Build and start the image from that worktree exactly as `stage-1/RUN.md` says (clean build; no
cached image), for example:

```sh
cd /Users/safwaan/dark-factory/band-work/verify/s1-<short-rev>/stage-1
docker build -t exposure-s1-verify:<short-rev> .
docker rm -f exposure-s1-verify >/dev/null 2>&1 || true
docker run -d --name exposure-s1-verify -e PORT=8080 -p 18080:8080 exposure-s1-verify:<short-rev>
curl -sf http://127.0.0.1:18080/health
```

Record the build output, container start time to first `200 /health` (limit 60 s), and the
image hash. The service must run with no outbound network; the isolated harness run below
enforces that too.

From `/Users/safwaan/dark-factory/starfield-buildathon-2026`:

```sh
# 1. Own acceptance suite (restart checks use docker kill + docker start on --container)
.venv/bin/python /Users/safwaan/dark-factory/band-work/result/ledger/stage-1/verifier-checks/check_exposure_s1.py \
  --base-url http://127.0.0.1:18080 \
  --container exposure-s1-verify \
  --report /Users/safwaan/dark-factory/band-work/checks/verifier-s1-<NN>.json

# 2. Timing / volume / concurrency check (heavy; run on its own, one check at a time)
.venv/bin/python /Users/safwaan/dark-factory/band-work/result/ledger/stage-1/verifier-checks/timing_check.py \
  --base-url http://127.0.0.1:18080

# 3. Supplied checks, strictest mode, fresh --out folder under checks/exposure-s1-NN
.venv/bin/python -m harness run --track exposure \
  --repo /Users/safwaan/dark-factory/band-work/result --stage 1 \
  --out /Users/safwaan/dark-factory/band-work/checks/exposure-s1-<NN> \
  --mode isolated
```

Run one heavy check at a time. `check_exposure_s1.py` takes a few minutes and momentarily
restarts the container in the restart checks; `timing_check.py` builds the full-volume state
and runs 180 plan days (several minutes when the service is fast; aborts early on the first
latency violation). Both write only under `band-work/checks/` and never touch product code.

Useful flags: `--only <regex>` to run selected check ids, `--skip-restart`, `--skip-volume`,
`--skip-concurrency`. `--restart-cmd "..."` can replace `--container` with a custom hard
restart command. Exit code 0 = PASS, 1 = FAIL, 2 = service unreachable.

## What is checked

* **§1 rules**: latest scan only changes what runs; exposure membership; plan rule 3
  (windows, running package, released newer version, ≤ slots, one per deployment+package) and
  rule 4 (no unused slot while a further allowed upgrade would close an open exposure); fix_by
  immutability; exact integer arithmetic.
* **§2/§3**: start/health, per-request 1 s limit (10 s reset/import), 50 concurrent requests,
  full data volume, kill -9 restart durability (state, tokens, history, idempotency cache),
  days (stale_time, highest day rises only on 200/201, reset to 0, windows `d mod 7`),
  versions (grammar, 9-digit components, numeric comparison `1.10.0 > 1.9.0`), ranges
  (null boundaries, `v == introduced` in, `v == fixed` out, `introduced < fixed`), names/ids
  regexes and character-by-character ordering.
* **§4–§7**: error envelope and codes; check order token → role → path ids → body → key →
  stale_time → state; reset (valid/invalid/atomic/ignores auth/empty lists/global id+tokens
  uniqueness); auth 401/403/404 matrix; tokens (role/team forms, response never echoes token,
  revocation, `token_taken` for current and previously held tokens, keys survive rotation);
  releases; advisories, ranges, exploit flag, GET advisory.
* **§8–§11**: scan replace/empty/duplicates/unknown_release/history; deployment record and
  package order; changes (validation, same-day effect on record/weights/plans, fix_by
  unchanged); exposure lifecycle (open by scan or publication, close/reopen, version tracking,
  fix_by bands, exploited, overdue strict `>`), GET /exposures ordering, team scoping,
  `deployment_id`/`limit`/`after` filters and pagination, default limit 100; summary counts and
  risk multipliers (exploited ×10, overdue ×5, criticality changes); plans (validation, one per
  day, no state change before scan, slots 0..1000, closing versions, lead-ruled ordering).
* **§12**: key required on the seven POSTs, length 1..200; replay exact status+body including
  refusals; canonical JSON body equality; same key different body/path 409 before stale_time;
  keys scoped to caller, survive rotation, cleared by reset, persisted across restart and
  export/import; early auth/role/path/body failures not stored; concurrent same-key executes
  once.
* **§13**: export/import round-trip of everything (tokens, history, highest day, plans,
  exposures, scan/change records, idempotency responses), import replaces all state, invalid
  documents 422 and change nothing.
* **§14 / metric**: separate checks for the lead-ruled planner policy
  (`quarter_policy_matches_lead_ruling`, `plans_order_and_policy_per_lead_ruling` — reported
  as `POLICY-DEVIATION` findings for lead/critic, not automatic spec FAILs), spec-level
  quarter consistency (`quarter_model_consistency` — rules 3/4 and state, hard FAIL), and
  loss ≤ §14 starting policy on the same seeded quarter
  (`quarter_loss_not_worse_than_starting_policy`, hard FAIL), per lead refinement.

## Interpretation alignments (lead-rulings.md, commit 7aa9e43)

The checks use the lead's rulings where the spec left room, so a ruling mismatch is reported
separately where practical:

1. `POST /tokens`: role responses are `{"token": {"role", "day"}}`, team responses
   `{"token": {"team_id", "day"}}`, never echoing the token; unknown team 404 before
   token_taken 409.
2. Reset: empty `teams`/`deployments` valid; all ids and tokens mutually unique across the
   reset body; reset ignores `Authorization`; clears token history and idempotency records.
3. Export/import preserves token history, highest day, plans and idempotency responses.
4. Idempotency: canonical JSON body equality; requests failing token/role/path/body validation
   are not stored; later refusals (stale_time, already_*, unknown_release, token_taken,
   already_planned) are stored and replayed.
5. `GET /exposures`: query syntax 422 wins over unknown `deployment_id` 404; unknown extra
   query parameters ignored; `after` is strictly lexicographic `(deployment_id, advisory_id)`
   and need not exist.
6. Rescan while still vulnerable updates exposure `version`, keeps `opened_day`/`fix_by`;
   reopening is a new exposure; flagging an advisory marks current and future exposures
   exploited.
7. Planner: per `(deployment, package)` choose the released newer version closing the maximum
   total open weight (tie: newest); take top `slots` pairs by weight closed desc, then lower
   `deployment_id`, then package; no non-closing upgrades.
8. `/health` ignores auth; unknown route/method and malformed path ids return JSON
   `404 not_found`; `/_test/*` need no auth; scan package order is raw string order.

A couple of checks deliberately go a little beyond the shipped sample tests where the spec
text is explicit (for example: `fix_by` severity band boundaries, overdue strictness,
exploited×overdue weight, `after` cursor validation, idempotency refusals, token history,
kill -9 restart durability, and volume/concurrency latency).
