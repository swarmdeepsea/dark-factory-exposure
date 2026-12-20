# Stage-2 verifier verdicts (newest first)

## 2026-12-20T17:14Z — PASS — revision `6c7a6bee7691123f9356029a7875d1dfd77e0df6`

- Work unit: W2-B (stage-2 independent verification), verifier @safwaanuddin/verifier.
- Verified in separate worktree `/Users/safwaan/dark-factory/band-work/verify/s2-6c7a6be`
  (detached HEAD `6c7a6be`). `git diff 81466f5..6c7a6be -- stage-1` is empty (stage-1
  frozen/untouched); `stage-2/` diff from baseline `4ece4a5` touches 9 files
  (Dockerfile, RUN.md, app.py, dashboard.py, service.py, state.py, store.py,
  validation.py, versions.py), no `.git` inside. Verifier checks revision:
  `dc5dd4ffd91439f23d4468fb55d31afab9579077` (stage-1 and stage-2 ledger check fixes;
  no product code edited).

### 1. Clean build and start

- `cd verify/s2-6c7a6be/stage-2 && docker build --no-cache -t exposure-s2-verify:6c7a6be .`
  -> success (`python:3.12-alpine`, stdlib only, 7 source files + Dockerfile/RUN.md).
- `docker run -d --name exposure-s2-6c7a6be` equivalent:
  `docker run -d --name exposure-s2-verify -e PORT=8080 -p 18080:8080 exposure-s2-verify:6c7a6be`;
  first `200 /health` in **0.552 s** (limit 60 s); `GET /dashboard` -> 200 (14,889 bytes).

### 2. Supplied checks, strictest mode (run first, alone)

```
.venv/bin/python -m harness run --track exposure \
  --repo /Users/safwaan/dark-factory/band-work/result --stage 2 \
  --out /Users/safwaan/dark-factory/band-work/checks/exposure-s2-02 --mode isolated
```
Result: `building .../stage-2`; `building upgrade source .../stage-1`;
`stage 1: pass` (8/8), `stage 2: pass` (12/12), `stage 3: fail` probe expected;
`highest contiguous stage: 2`, `claimed stage: 2 on the shipped checks`.
`report.json`: `revision: 6c7a6bee7691123f9356029a7875d1dfd77e0df6`, `mode: isolated`,
`state: completed`, `probe.status: fail`; `upgrade_sources["2"]` folder `stage-1`
revision `99eb3a3` (main HEAD at run; stage-1 tree identical to frozen `81466f5`).
Evidence: `band-work/checks/exposure-s2-02/report.json`, `stage-1.log`, `stage-2.log`.

### 3. Verifier API suite (alone)

```
.venv/bin/python .../ledger/stage-2/verifier-checks/check_exposure_s2.py \
  --base-url http://127.0.0.1:18080 --container exposure-s2-verify \
  --report /Users/safwaan/dark-factory/band-work/checks/verifier-s2-03.json
```
Result: **91 passed, 0 failed, 0 policy-deviations, 0 skipped** in 7.5 s.
Evidence: `band-work/checks/verifier-s2-03.log`, `verifier-s2-03.json`.

Coverage passed: 69 stage-1 regressions (reset/auth/tokens/releases/advisories/scans/
changes/deployments/exposures/summary/plans/idempotency/order/export-import/restart/
concurrency/strict routing/concurrent export) adapted for mandatory `ecosystem`; stage-2
ecosystems identity/validation/record shape/package order; `GET /exposures?ecosystem=`
(valid/empty/repeated 422/filter-before-pagination/after/team/extra params); wren/heron/
crane/plain grammars, 64-char limit, wrong-ecosystem 422, ordering pairs, same-version
equality, record spelling preservation (release/range/scan/plan/yank); shared-slot plans
(non-plain same version group across deployments 1 slot, plain each 1, distinct
versions/ecosystems, rule 3/4 slot cost, free members, yanked/frozen exclusions); yanks
and freezes validation/auth/idempotency/order/boundaries/effects; real frozen stage-1
export import (tamper/truncated 422 atomic, plain mapping, exact old-shape idempotency
replay, quarter continuation, new plain scans/plans); stage-2 export/import round-trip
(yanks/freezes/ecosystems preserved) and invalid docs; stage-2 kill -9 restart;
dashboard HTTP surface.

Quarter model check (`checks_quarter_s2.py`, independent 28-day four-ecosystem quarter
with yanks/freezes and shared slots): `service loss=71260 starting-policy loss=93520
(difference -22260)`; daily deployment/exposure/summary/rule-3/rule-4 checks pass;
policy checks (non-closing upgrades, ruling-4 ordering) pass with 0 deviations.

Note on check-side fixes: the first API-suite run exposed defects in the verifier's own
new checks (null-ecosystem scan encoding, response-as-token bug in three filter cases,
mistaken heron "2" and crane ASCII-order expectations, yank test using invalid wren
"1.0", policy-specific target assumptions in shared-slot mixed test, fixture exposure
shape, stage-2 export key name, freeze response `.json()`, dashboard setup missing
idempotency keys). Fixed in verifier commit `dc5dd4f` (checks only; no product code).
Final runs above are on builder revision `6c7a6be` unchanged.

### 4. Dashboard real-browser checks (alone)

```
.venv/bin/python .../ledger/stage-2/verifier-checks/dashboard_check_s2.py \
  --base-url http://127.0.0.1:18080 \
  --screenshots-dir /Users/safwaan/dark-factory/band-work/checks/dashboard-s2-01
```
Result: **DASHBOARD CHECK: PASS** — `PASS dashboard desktop 1440x900`,
`PASS dashboard narrow 390x844`. Evidence: `band-work/checks/verifier-s2-dashboard-01.log`
and 12 screenshots in `band-work/checks/dashboard-s2-01/`.
Verified states: before open only summary-*/exposure-* hidden; invalid token and non-ops
team token show `dashboard-error` with non-empty text and hide the fleet; ops open shows
five summary fields as plain decimal integers matching `GET /summary`, container children
exactly the first 50 exposures of `GET /exposures` in order, nested `-package`
(`<ecosystem> <package>`), `-version` (stored text), `-due` (decimal), `-state`
(exploited > overdue > open), including special-character ids `d.1:a-b_c/A.1:x-y_z`;
select has exactly five values `""/plain/wren/heron/crane` and each filters rows in API
order; refresh keeps token+filter and reflects a server mutation (flag + day advance);
failed refresh hides fleet and shows error, later success clears it; opening a fresh page
uses the currently selected ecosystem; controls fit horizontally at 390px; only
same-origin requests observed; no uncaught page errors (expected failed-resource console
entries for intentional 401/403 and favicon ignored).

### 5. Timing / volume / concurrency (alone)

```
.venv/bin/python .../ledger/stage-2/verifier-checks/timing_check_s2.py \
  --base-url http://127.0.0.1:18080
```
Result: **TIMING CHECK S2: PASS**. Evidence:
`band-work/checks/verifier-s2-timing-01.log`.
- Reset with 20 teams / 300 deployments, 100 packages across all 4 ecosystems, 3,000
  releases, 600 advisories, 300 scans x 30 packages (54,000 open exposures), yank
  `plain p000 1.28.0`, freeze `d000 0..200`, 180 plan days (slots 1, shared-slot groups):
  4,089 requests, max **0.294 s**, p95 0.001 s, mean 0.006 s, 0 slow / 0 errors.
- Volume export 0.33 MB (gzip+base64 v2) under 1 s; import after reset 204; summary
  restored (day 179, 54,000 open, risk 4,860,000).
- 50 in flight: scans max 0.029 s; reads max 0.026 s; same-day plans max 0.029 s with
  exactly 1x201 and 49x409.

### Failures

None.

### Not done / limits

- Did not open `stage-3.md`, `stage-4.md`, `world_3.py`, `world_4.py` or later-stage
  material; no stage-3+ behaviour tested.
- Supplied harness run once here in isolated mode (`exposure-s2-02`, stage-2 included
  stage-1+2 and upgrade source stage-1); builder's host run `exposure-s2-01` not reused.
- Memory (3 GiB) / 2 vCPU not enforced via cgroup limits in the host-mode container;
  latency/volume measured under Docker Desktop defaults. Runtime egress absence is
  covered by isolated harness and self-contained dashboard request listener.
- Dashboard visual clarity/aesthetic review is critic's W2-C remit; this verdict covers
  the specified data-testid/state/behaviour contract at desktop and narrow widths.
- Did not test every malformed-input permutation beyond the grammar/validation cases
  listed. No product code or non-verifier ledger files edited.
