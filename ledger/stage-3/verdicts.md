# Stage-3 verifier verdicts (newest first)

## 2026-12-20T18:04Z — FAIL (F3-01 still open; pending fix round 2) — revision `9ee8b813d2bafdc4cf3417ff34e6fec1e3dacc58`

- W3-A fix round 1 for F3-01, verified in separate worktree
  `/Users/safwaan/dark-factory/band-work/verify/s3-9ee8b81`. `stage-3/state.py` only
  diff from `9f84b16`; stage-1 diff vs frozen `81466f5` empty; stage-2 diff vs frozen
  `6c7a6be` empty. No product code edited by verifier.

### Passed on 9ee8b81

- Clean `--no-cache` build; container `-e PORT=8080 -p 18080:8080`; first `200 /health`
  in 0.917 s.
- Supplied harness isolated, fresh `exposure-s3-03` (s3-01/s3-02 preserved): stage 1
  pass, upgrade source stage-1 built; stage 2 pass, upgrade source stage-2 built;
  stage 3 pass; stage 4 probe fail expected; `highest contiguous stage: 3`,
  `claimed stage: 3 on the shipped checks`.
- Verifier API suite 103/103 passed, 0 failed, 0 policy-deviations in 22.5 s
  (`band-work/checks/verifier-s3-04.log/.json`); quarter loss 426,765 vs stage-3
  starting policy 433,580 (difference −6,815, unchanged from 9f84b16), as_of all 28
  days exact, rules 3/4 requirements/closure sets pass.
- Dashboard Playwright PASS at 1440x900 and 390x844
  (`verifier-s3-dashboard-02.log`, screenshots `dashboard-s3-02/`).

### Open failure — F3-01 [BLOCKER] (§2 1 s request limit; planner latency at full volume)

- `verifier-s3-timing-04.log`: PASS with thin margin — 4,095 volume requests, max
  **0.956 s** (only 44 ms under limit), p95 0.016 s, slow=0; concurrency max 0.074 s.
- `verifier-s3-timing-05.log`: **FAIL** — 4,095 volume requests, max **1.172 s**,
  slow=1: `plan day 0 (slots 1): 1.172s > 1.0s`; top4 all plans: day 0 1.172 s, day 14
  0.738 s, day 16 0.685 s, day 15 0.653 s; concurrency max 0.076 s; export 0.21 MB;
  180/180 plan days completed.
- `verifier-s3-timing-06.log`: PASS with thin margin — max **0.924 s**, p95 0.011 s,
  slow=0; top4 all plans: day 0 0.924 s, day 133 0.798 s, day 144 0.641 s, day 132
  0.547 s; concurrency max 0.083 s.
- Host load during runs ~4.8–5.8 (another application >130% CPU), but the required
  1 s limit was exceeded on a plan request and worst-case plans remain near 1 s rather
  than the <=0.4 s comfortable margin target. Round-2 fix assigned by lead; verdict
  stays FAIL until round 2 is verified on fresh isolated harness, 103 checks + quarter,
  dashboard and at least two full-volume timing runs with comfortable margin.

## 2026-12-20T17:40Z — FAIL (open F3-01, pending fix round 1) — revision `9f84b1682ab71e723497d12f1fe90bd8df64df00`

- Work unit W3-B. Verified in separate worktree `/Users/safwaan/dark-factory/band-work/verify/s3-9f84b16`.
  `git diff 81466f5..9f84b16 -- stage-1` empty; `git diff 6c7a6be..9f84b16 -- stage-2`
  empty; `stage-3/` diff from baseline `077528a` touches Dockerfile, RUN.md, service.py,
  state.py, store.py, validation.py (app.py/dashboard.py/versions.py carried from
  stage-2). No product code edited by verifier.

### Passed on 9f84b16

- Clean `--no-cache` build from worktree `stage-3/`; container `-e PORT=8080 -p
  18080:8080`; first `200 /health` in 0.627 s; `/dashboard` 200.
- Supplied harness isolated, fresh `exposure-s3-02` (s3-01 builder host preserved):
  stage 1 pass, upgrade source stage-1 built; stage 2 pass, upgrade source stage-2 built;
  stage 3 pass; stage 4 probe fail expected; `highest contiguous stage: 3`,
  `claimed stage: 3 on the shipped checks`.
- Verifier API suite (`check_exposure_s3.py`, 103 checks; commit after check-side fixes
  in ledger/stage-3/verifier-checks/): **103 passed, 0 failed, 0 policy-deviations** in
  17.8 s (`band-work/checks/verifier-s3-03.log`, `.json`). Covers 91 stage-1/2
  regressions + requires validation/echo, via/top-level graphs, hard rule 3 joint
  requirement checks and rule 4 closure-set search (spec api/worker/libz example, shared
  slots, yanks, freezes, untouched broken requirements, companions), full as_of history
  snapshots days 0..12 + filters/team/pagination/validation/order, real stage-2 and
  stage-1 export fixtures with legacy floors/re-export/replay, stage-3 history
  export/import, kill -9 restart history/requires. Quarter model checks pass daily state,
  via, slot-aware rule 3/4 and as_of snapshots for all 28 days; service loss 426,765 vs
  stage-3 starting policy 433,580 (difference −6,815).
- Dashboard browser checks: PASS desktop 1440x900 and narrow 390x844
  (`band-work/checks/verifier-s3-dashboard-01.log`, screenshots `dashboard-s3-01/`).
- First-run check-side failures (4 checks + quarter import) were verifier harness bugs
  (plain ecosystem normalization in plan helper, snapshot capture, missing import,
  dashboard assertion arg, quarter release requires payload); fixed in verifier checks
  only before the passing run.

### Open failure — F3-01 [BLOCKER] (§2 1 s request limit, stage-3 planner performance)

- `verifier-s3-timing-01.log`: full-volume stage (3,000 releases with requires, 600
  advisories, 300 scans x 30 packages = 54,000 exposures, 180 plan days slots=1, yank +
  freeze, as_of 0/90/180 validation, export/import, 50 in flight): 4,095 requests, max
  **1.876 s**, p95 0.007 s, slow=2:
  - `plan day 76 (slots 1): 1.136s > 1.0s`
  - `plan day 124 (slots 1): 1.876s > 1.0s`
  180/180 plan days completed; concurrency 50 scans/reads/plans max 0.063 s; export
  0.21 MB; `TIMING CHECK S3: FAIL`.
- Reruns on the same revision/container:
  - `verifier-s3-timing-02.log`: 4,095 requests, max 0.781 s, p95 0.004 s, slow=0;
    concurrency max 0.063 s; `PASS`.
  - `verifier-s3-timing-03.log`: 4,095 requests, max 0.792 s, p95 0.004 s, slow=0;
    concurrency max 0.073 s; `PASS`.
- Host was shared/loaded (load average ~4.1 with another application using >100% CPU),
  so the outlier may be load-sensitive; however a graded host can also be loaded and a
  measured request exceeded the stated 1 s limit. Builder is fixing planner hot paths
  in fix round 1 (F3-01); verdict remains FAIL until the fix revision is verified with
  comfortable margin.

### Not done / limits

- Did not open stage-4 spec/material. Supplied harness run once here in isolated mode
  (`exposure-s3-02`); builder host run `exposure-s3-01` not reused.
- Memory/CPU cgroup limits not enforced in host-mode container; latency measured on
  shared Docker Desktop host.
- Builder must fix only F3-01 cause; stage-1/2 still untouched; verifier will re-run
  isolated, 103 checks, dashboard and timing on the fix commit.
