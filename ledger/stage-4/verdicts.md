# Stage-4 verifier verdicts (newest first)

## 2026-12-20T18:55Z — PASS — revision `851a8d68e0fbcb409a390c344e294ee48140d070`

- W4-B. Verified in separate worktree `/Users/safwaan/dark-factory/band-work/verify/s4-851a8d6`
  (detached HEAD `851a8d6`, implementation `d2bd688`, supersedes handoff `03a3504` after
  builder A4-01 floor fix). `git diff` vs frozen trees: stage-1 `81466f5` 0, stage-2
  `6c7a6be` 0, stage-3 `cb9a242` 0. `stage-4/` diff from baseline `8f41fb1` touches
  Dockerfile, RUN.md, service.py, state.py, store.py, validation.py; `03a3504..851a8d6`
  changes only `stage-4/store.py` (A4-01: stage-3 legacy as_of floor 0, scan/known
  floors H). No product code edited by verifier.

### Build and supplied checks

- Clean `--no-cache` build from worktree `stage-4/`; container `-e PORT=8080 -p
  18080:8080`; first `200 /health` in **0.398 s**.
- Supplied harness isolated, fresh `exposure-s4-03` (s4-01/s4-02 preserved): stage 1
  pass 8/8, stage 2 pass 12/12 (upgrade source stage-1), stage 3 pass 6/6 (upgrade
  source stage-2), stage 4 pass 6/6 (upgrade source stage-3); `highest contiguous
  stage: 4`, `claimed stage: 4 on the shipped checks`; `report.json`: revision
  `851a8d68e0fbcb409a390c344e294ee48140d070`, `mode: isolated`, `state: completed`,
  `upgrade_sources` 2/3/4. Evidence: `band-work/checks/exposure-s4-03/report.json`,
  `stage-1..4.log`.

### Verifier API suite (124 checks, alone)

`verifier-s4-04.log/.json`: **124 passed, 0 failed, 0 policy-deviations** in 20.5 s.
Covers 103 carried stage-1/2/3 regressions (late-scan stale tests adapted to 14-day
window; new fields tolerated) plus all stage-4 areas: amendments/withdrawals
validation/partial updates/records/idempotency/withdrawn-conflict priority/effects on
episodes and as_of/known>as_of severity at as_of; exploit `since` validation, error
priority, retroactive weights and known hiding; late scans 14/15 boundary, other
endpoints strict, scan-200 response = current deployment record, history rebuild
(open/close/reopen/version/last_scan_day/current/via with requires and advice
timeline); same-day acceptance-order moments; `known` prefix snapshots for every
K/as_of<=K over a 12-day timeline (late scan, amendment, withdrawal, flag, acceptance),
validation/order, filters/team/pagination, refused-high-day vs accepted-day cuts,
plan/token/yank/freeze cuts, deployment GET ignoring known/unknown params + repeated
as_of 422; acceptance API/auth/404/409 not_exposed/idempotency/refusals/concurrent
same-key/coverage/expiry/reopen/overdue false/weight 0/rule-4+ranking exclusion and
plan-stored-unchanged corners; failed upgrades; real stage-3 fixture import (old-shape
replay, new fields on reads, as_of floor 0 + known/scan floor 5, far-past late window
max(H, highest-14), re-export floors, reset); stage-1/2 legacy floors; stage-4
export/import full known/as_of history; kill -9 restart; concurrent export with
amendment+acceptance writers; dashboard HTTP. Quarter model: service loss **426,765**
vs stage-4 starting policy **433,580** (difference −6,815, unchanged), all 28 as_of
days exact, rules 3/4 + policy checks pass.

Check-side fixes during first run (assertion API misuse, same-day test ordering,
invalid known<as_of combinations, summary ecosystem query ignored, as_of=20 before
raising highest day) were verifier harness defects only; final run above is on
`851a8d6` unchanged.

### Dashboard real-browser checks (alone)

`verifier-s4-dashboard-01.log`: **PASS** desktop 1440x900 and narrow 390x844
(screenshots `dashboard-s4-01/`).

### Full-volume timing / concurrency (alone)

`verifier-s4-timing-01.log`: **TIMING CHECK S4: PASS**. Full volume (3,000 releases
with requires, 600 advisories, 300 scans x 30 packages = 54,000 exposures, 180 plan
days slots=1 + cold day 0, yank+freeze, as_of 0/90/180, export/import, 50 in flight)
plus stage-4 features at volume (amendment, withdrawal, acceptance, late scan day170,
known+as_of exposures/summary/deployment reads, accepted-aware plan day180, stage-4
export/import): 4,112 volume requests, max **0.499 s**, p95 0.011 s, mean 0.012 s,
slow=0, errors=0; top4 all plans 0.459–0.499 s; export 0.21 MB; stage-4 import summary
exact; concurrency 50 scans/reads/plans max 0.033/0.026/0.039 s (1x201 + 49x409).
Host load ~9.8–14.3 during run.

### Failures

None on `851a8d6`.

### Not done / limits

- Did not read any post-stage-4 material (none exists in scope). Supplied harness run
  once here in isolated mode (`exposure-s4-03`); builder host run `exposure-s4-01` not
  reused; `exposure-s4-02` was the preliminary isolated run on `03a3504` before the
  A4-01 floor fix (also passed stages 1-4, claimed stage 4).
- Memory/2 vCPU not cgroup-enforced in host-mode container; timing measured on shared
  Docker Desktop host at load 9.8–14.3.
- World_4 multi-profile quarter losses are critic/builder metric; verifier's
  independent quarter loss is unchanged and supplied stage-4 sample passes.
- Duplicate same-name Idempotency-Key header is not exercised (httpx client cannot
  emit duplicates); critic's probe covers it.
