# Stage-4 verifier checks — runbook

Owner: `@safwaanuddin/verifier` (W4-B). Written from `stage-4.md`, the continuing
stage-1..3 requirements and `ledger/stage-1..4/lead-rulings.md` **before** any stage-4
implementation was inspected. Never edits product code; never touches `stage-1/`,
`stage-2/` or `stage-3/`.

Files:

| File | Purpose |
|---|---|
| `check_exposure_s4.py` | Main API suite: 103 carried-forward stage-1/2/3 checks adapted for late-scan windows and new always-present fields (`amended_day`/`withdrawn_day` on advisories, `accepted_until` on exposures), plus stage-4 checks. |
| `checks_api.py`, `checks_fleet.py`, `checks_resilience.py`, `checks_s2.py`, `checks_s3.py`, `common.py`, `registry.py`, `versions_s2.py` | Carried-forward stage-1/2/3 regression checks (late-scan stale tests adjusted to the 14-day window). |
| `checks_s4.py` | Stage-4 requirements: amendments/withdrawals validation, records, idempotency, withdrawn-conflict priority, partial-update semantics, range/severity effects on episodes and `fix_by`; exploit `since` validation/order/retroactive as_of/known weights; late-scan 14/15 window, other endpoints keep strict day, rebuild history/current/`last_scan_day`, late-scan 200 response = current deployment; same-day acceptance-order moments (scan/acceptance/amendment/withdrawal); `known`+`as_of` prefix snapshots every known K/as_of<=K over a 12-day timeline with late scan/amendment/withdrawal/flag/acceptance, validation/order/filters/team/pagination/ignored known on deployment GET, refused high-day does not cut vs accepted day cut, severity-at-as_of not at-known; acceptances API/idempotency/404/409 `not_exposed`/`accepted_until`/overdue false/weight 0/expiry/reopen and rule-4 exclusion on plan day; failed upgrades via no-scan/unchanged scan; real stage-3 export fixture import (old-shape replay, stage-4 new fields on reads, stage-3 as_of floor 0 + known/scan floor 5, re-export floors, reset); stage-1/2 legacy floors; stage-4 export/import of full known/as_of history; kill -9 restart history/state; dashboard HTTP. |
| `checks_quarter_s4.py` | Independent seeded 28-day quarter model (stage-3 requirements/yanks/freezes/as_of + `accepted_until: null`), daily model checks, hard loss <= stage-4 starting-policy baseline, separate policy checks. |
| `dashboard_check_s4.py` | Real-browser Playwright checks at 1440x900 and 390x844. |
| `timing_check_s4.py` | Full-volume stage (3,000 releases with requires / 600 advisories / 300x30 scans = 54,000 exposures / 180 plan days slots=1 + cold day 0 / yank+freeze / as_of 0/90/180 / export+import / 50 in flight) plus stage-4 feature latency at volume: amendment, withdrawal, acceptance, known+as_of exposures/summary/deployments, known validation, accepted-aware plan day 180, stage-4 export/import round-trip. |
| `fixtures/stage1_*`, `stage2_*`, `stage3_*` | Real exports captured from frozen stage-1 `81466f5`, stage-2 `6c7a6be`, stage-3 `cb9a242` with expected state/replays. |

## How to run against a builder revision (separate worktree)

```sh
cd /Users/safwaan/dark-factory/band-work/result
git worktree add /Users/safwaan/dark-factory/band-work/verify/s4-<short-rev> <full-commit>
cd /Users/safwaan/dark-factory/band-work/verify/s4-<short-rev>/stage-4
docker build --no-cache -t exposure-s4-verify:<short-rev> .
docker rm -f exposure-s4-verify >/dev/null 2>&1 || true
docker run -d --name exposure-s4-verify -e PORT=8080 -p 18080:8080 \
  exposure-s4-verify:<short-rev>
curl -sf http://127.0.0.1:18080/health
```

Then from `/Users/safwaan/dark-factory/starfield-buildathon-2026`, one heavy check at a
time:

```sh
# 1. Supplied checks, strictest mode, fresh folder (stages 1-4 + upgrade sources):
.venv/bin/python -m harness run --track exposure \
  --repo /Users/safwaan/dark-factory/band-work/result --stage 4 \
  --out /Users/safwaan/dark-factory/band-work/checks/exposure-s4-<NN> --mode isolated

# 2. Own API suite (includes kill -9 restarts):
.venv/bin/python /Users/safwaan/dark-factory/band-work/result/ledger/stage-4/verifier-checks/check_exposure_s4.py \
  --base-url http://127.0.0.1:18080 --container exposure-s4-verify \
  --report /Users/safwaan/dark-factory/band-work/checks/verifier-s4-<NN>.json

# 3. Real-browser dashboard checks (desktop + narrow):
.venv/bin/python /Users/safwaan/dark-factory/band-work/result/ledger/stage-4/verifier-checks/dashboard_check_s4.py \
  --base-url http://127.0.0.1:18080 \
  --screenshots-dir /Users/safwaan/dark-factory/band-work/checks/dashboard-s4-<NN>

# 4. Timing / volume / concurrency (alone):
.venv/bin/python /Users/safwaan/dark-factory/band-work/result/ledger/stage-4/verifier-checks/timing_check_s4.py \
  --base-url http://127.0.0.1:18080
```

## Rulings alignment (ledger/stage-4/lead-rulings.md, commit `949981f`)

- **A4-01 legacy floors:** stage-3 doc — known floor H, scan floor H, as_of floor 0
  (known>=H may exceed as_of); stage-1/2 docs — as_of/known/scan floors H; stage-4
  self export/import preserves floors; native/reset floors 0; scan body 422 before
  stale 409.
- **A4-02:** late-scan 200 body equals current deployment record (latest by
  `(day, acceptance order)`, `last_scan_day` highest scan day).
- **A4-03:** check order token -> role -> path 404 -> body -> key -> repeat ->
  stale_time -> state; withdrawn is state; exploited state order withdrawn,
  already_exploited, before_publication.
- **A4-04:** known prefix = accepted 200/201 requests strictly before first accepted
  request with day > K; refused requests never cut; any endpoint with day > K cuts.
- **A4-05:** deployment GET ignores known/unknown query params; repeated `as_of` 422.
- **A4-06/07/08/14:** acceptance open-exposure check on current state before
  acceptance; day>highest allowed raises day; pair keyed; reopened episode within
  acceptance window accepted; plan day excludes accepted exposures from ranking and
  rule 4 when `from<=plan_day<=until`; stored plans unaffected.
- **A4-09:** known>as_of fix_by/weights use advisory severity at end of as_of (not at
  known).
- **A4-10/11/12:** stage-4 advisory records always carry amended_day/withdrawn_day
  (new reads incl. imported legacy); exposures always carry accepted_until; old
  stored responses replay/re-export old shape; flag on already-exploited non-withdrawn
  keeps exploited_day.
- **Moments:** `(request day, acceptance order)` for all events; scans use
  `(scan.day, acceptance seq)`; exposures recomputed from moments.
- **Amendments/withdrawals/acceptances:** partial updates, ranges replace, amended_day
  last amendment, withdrawal preserves other fields, withdrawn never reopens, since sets
  exploited_day and weights for reads >= since, acceptance body/response exact.

Rules 3/4/requirement closure sets, acceptance exclusion, known/as_of exactness and
timing are hard PASS/FAIL; planner-policy choices remain separate `kind="policy"`
checks. No conflict with spec text found in the rulings.
