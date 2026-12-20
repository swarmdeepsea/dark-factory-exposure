# Stage-3 verifier checks — runbook

Owner: `@safwaanuddin/verifier` (W3-B). Written from `stage-3.md`, the continuing
stage-1/2 requirements and `ledger/stage-1..3/lead-rulings.md` **before** any stage-3
implementation was inspected. Never edits product code; never touches `stage-1/` or
`stage-2/`.

Files:

| File | Purpose |
|---|---|
| `check_exposure_s3.py` | Main API suite: 91 stage-1/2 regression checks (adapted only where stage 3 adds always-present fields `requires` on releases and `via` on exposures) + 12 stage-3 checks. |
| `checks_api.py`, `checks_fleet.py`, `checks_resilience.py`, `checks_s2.py`, `common.py`, `registry.py`, `versions_s2.py` | Carried-forward stage-1/2 checks (reset/auth/tokens/releases/advisories/scans/changes/deployments/exposures/summary/plans/idempotency/order/export-import/restart/concurrency/ecosystems/versions/shared slots/yanks/freezes/dashboard HTTP). |
| `checks_s3.py` | Stage-3 requirements: release `requires` schema/echo/validation (ecosystem bounds, 0..10, no self/dup, null bounds), via/top-level graphs (chains, diamonds, cycle -> [], multiple tops sorted, broken edges, missing required package, same-version release lookup by wren build/heron trailing zero, rescan graph change), hard rule 3 joint requirement validity and rule 4 closure-set search (spec api/worker/libz example slots 2/3/5, untouched broken requirement allowed, requirement on/ of upgraded package, companion upgrades, shared slots, yanks, freezes), full `as_of` history snapshots day 0..12 for exposures/summary/deployments plus filters/team/pagination/validation/order/overdue/exploited/close-reopen episodes, real stage-2 export fixture import (tamper atomic, ecosystems/state/idempotency/old-shape replay, legacy as_of floor persistence through re-export and reset), stage-1 fixture import with floor and via, stage-3 export/import round-trip with history + requires, kill -9 restart preserving history/requires, dashboard HTTP. |
| `checks_quarter_s3.py` | Independent seeded 28-day multi-ecosystem quarter with requirements (`libq` requires `libz` same ecosystem), yanks, freezes, plans, daily model checks (via, state, slot-aware rule 3 requirements + rule 4 closure sets), `as_of` snapshots for every day, hard loss <= stage-3 starting-policy simulation (lead ruling 1 walk + closure sets), policy-kind check for ruling-8 ordering / gratuitous non-closing upgrades. |
| `dashboard_check_s3.py` | Real-browser Playwright checks at 1440x900 and 390x844 (same contract as stage 2). |
| `timing_check_s3.py` | Full volume across 4 ecosystems with `requires` on closing releases and share-slot plans (3000 releases / 600 advisories / 300x30 scans / 54,000 exposures / 180 plan days + yank + freeze), `as_of` queries at 0/90 + invalid 180 at volume, export/import at volume, 1 s/10 s limits, 50 in flight. |
| `fixtures/stage1_*`, `fixtures/stage2_*` | Real exports captured from frozen stage-1 `81466f5` and frozen stage-2 `6c7a6be` with expected state/replays. |

## How to run against a builder revision (separate worktree)

```sh
cd /Users/safwaan/dark-factory/band-work/result
git worktree add /Users/safwaan/dark-factory/band-work/verify/s3-<short-rev> <full-commit>
cd /Users/safwaan/dark-factory/band-work/verify/s3-<short-rev>/stage-3
docker build --no-cache -t exposure-s3-verify:<short-rev> .
docker rm -f exposure-s3-verify >/dev/null 2>&1 || true
docker run -d --name exposure-s3-verify -e PORT=8080 -p 18080:8080 \
  exposure-s3-verify:<short-rev>
curl -sf http://127.0.0.1:18080/health
```

Then from `/Users/safwaan/dark-factory/starfield-buildathon-2026`, one heavy check at a
time:

```sh
# 1. Supplied checks, strictest mode, fresh folder (stages 1-3 + upgrade sources):
.venv/bin/python -m harness run --track exposure \
  --repo /Users/safwaan/dark-factory/band-work/result --stage 3 \
  --out /Users/safwaan/dark-factory/band-work/checks/exposure-s3-<NN> --mode isolated

# 2. Own API suite (103 checks, includes kill -9 restarts):
.venv/bin/python /Users/safwaan/dark-factory/band-work/result/ledger/stage-3/verifier-checks/check_exposure_s3.py \
  --base-url http://127.0.0.1:18080 --container exposure-s3-verify \
  --report /Users/safwaan/dark-factory/band-work/checks/verifier-s3-<NN>.json

# 3. Real-browser dashboard checks (desktop + narrow):
.venv/bin/python /Users/safwaan/dark-factory/band-work/result/ledger/stage-3/verifier-checks/dashboard_check_s3.py \
  --base-url http://127.0.0.1:18080 \
  --screenshots-dir /Users/safwaan/dark-factory/band-work/checks/dashboard-s3-<NN>

# 4. Timing / volume / concurrency (alone):
.venv/bin/python /Users/safwaan/dark-factory/band-work/result/ledger/stage-3/verifier-checks/timing_check_s3.py \
  --base-url http://127.0.0.1:18080
```

## Rulings alignment (ledger/stage-3/lead-rulings.md, commit `19c01e2`)

1. Starting policy implemented in `checks_quarter_s3.py`: ranked eligible list;
   single oldest rule-3-allowed closure per walk, restarting after any add; when a full
   pass adds nothing, first listed exposure closable by a jointly-allowed set, minimal
   cardinality, lexicographically smallest tuple; stop when none.
2. `GET /exposures` query order limit -> after -> `as_of` -> ecosystem (422), then
   deployment_id 404; base-10 integer no sign/whitespace; repeated/empty 422; deployment
   GET path id 404 before `as_of` validation; unknown query params ignored.
3. Legacy floor = highest day recorded in imported stage-1/2 document; persists across
   later days, stage-3 re-export/import; native/reset floor 0; `as_of==floor` imported
   state; `<floor` always 422.
4. `requires` validation/echo exactly as ruled; duplicate release ignores `requires`.
5. Rule 3 per deployment with moved holders' new requires and unmoved running requires;
   required package missing fails when checked; untouched broken requirements allowed.
6. Rule 4 only when cost `< slots`; searches non-empty single-deployment upgrade sets
   allowed jointly by rule 3 within slot budget (companions may repair requirements),
   zero-weight exposures included; existing plan pairs skipped.
7. `via` edges from running release requires to running required packages regardless of
   holds; top-level indegree zero; sorted deduped names without ecosystem, self when
   top-level, `[]` if unreachable; recomputed on scans; every current/historical
   exposure.
8. Plan order: group weight closed on plan day desc (shared group summed incl
   requirement-only zero-weight companions), then deployment_id, ecosystem, package.
9. Stage-1/2 cached responses replay exact old shape; new reads add `via` (own package
   name for imported no-requires plain state); new stage-3 release records show
   `requires: []`.
10. Plans affect running only via later scans; reset clears history/floor/yanks/freezes/
    idempotency/token history; stage-3 export/import carries history and accepts
    stage-1/2 formats.

Hard PASS/FAIL: rules 3/4 with requirements (joint, slot-aware, closure sets),
`as_of` exactness/validation, `via`/requirements semantics, legacy floors, state
transfer, regressions. Policy-kind checks (`quarter_s3_policy_closing_and_order`,
stage-2 policy checks) report ordering / gratuitous non-closing deviations separately.

No conflict with spec text found in the rulings.
