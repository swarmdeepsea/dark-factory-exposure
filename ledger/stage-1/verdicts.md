# Stage-1 verifier verdicts (newest first)

## 2026-12-20T16:55Z — PASS — revision `81466f59ccf940cd6cf2467498b1b66a9f175a14` (fix round 1)

- Work unit: W1-B. Verifier @safwaanuddin/verifier. Parent: `b538548`.
- Independent worktree: `/Users/safwaan/dark-factory/band-work/verify/s1-81466f5`
  (detached HEAD `81466f5`). `git diff b538548..81466f5 -- stage-1` is only
  `stage-1/app.py` (F-02) and `stage-1/store.py` (F-01); result `main` had no stage-1
  diff from `81466f5` at run time (`d5ee49e` for the isolated run; later ledger-only
  commits). No product code edited.
- Verifier checks revision: `d5ee49e67cb3e8d00b5f083f570db7d140acd5e1` (69 checks;
  adds `export_concurrent_with_writes_self_consistent` and
  `strict_path_trailing_slash_404`).

### Build and start

- `docker build --no-cache -t exposure-s1-81466f5` equivalent:
  `docker build --no-cache -t exposure-s1-verify:81466f5 .` from worktree `stage-1/`
  -> success.
- `docker run -d --name exposure-s1-verify -e PORT=8080 -p 18080:8080 exposure-s1-verify:81466f5`;
  first `200 /health` in **0.404 s** (limit 60 s).

### Supplied checks, isolated mode (fresh folder, alone)

```
.venv/bin/python -m harness run --track exposure \
  --repo /Users/safwaan/dark-factory/band-work/result --stage 1 \
  --out /Users/safwaan/dark-factory/band-work/checks/exposure-s1-03 --mode isolated
```
Result: `stage 1: pass` (8/8), `stage 2: fail` probe expected, `highest contiguous
stage: 1`, `claimed stage: 1 on the shipped checks`. `report.json`: `mode: isolated`,
`state: completed`, `revision: d5ee49e67cb3e8d00b5f083f570db7d140acd5e1` (main HEAD at
run; `git diff --stat 81466f5..HEAD -- stage-1` empty). Evidence:
`band-work/checks/exposure-s1-03/report.json`, `stage-1.log`.

### Verifier acceptance suite (alone)

```
.venv/bin/python .../ledger/stage-1/verifier-checks/check_exposure_s1.py \
  --base-url http://127.0.0.1:18080 --container exposure-s1-verify \
  --report /Users/safwaan/dark-factory/band-work/checks/verifier-s1-08.json
```
Result: **69 passed, 0 failed, 0 policy-deviations, 0 skipped** in 8.8 s. New checks:
- `export_concurrent_with_writes_self_consistent` PASS: 100 exports collected while 2
  writer threads made 196 accepted releases; importing every collected export returned
  204 (0 failures).
- `strict_path_trailing_slash_404` PASS: `/summary/`, `/exposures/`, `/health/`,
  `/deployments/d1/`, `/advisories/A1/`, `POST /releases/` all `404 not_found`.
- Quarter: service loss=50535 vs starting-policy loss=68970 (difference −18435); hard
  spec rules 3/4, state consistency and loss <= baseline pass; policy check passes.
- Previous 67 checks all pass unchanged (including kill -9 restarts, export/import,
  idempotency, 50-way concurrency, check ordering).
Evidence: `band-work/checks/verifier-s1-08.json`, `verifier-s1-08.log`.

### Timing / volume / concurrency (alone)

```
.venv/bin/python .../ledger/stage-1/verifier-checks/timing_check.py \
  --base-url http://127.0.0.1:18080
```
Result: **TIMING CHECK: PASS**. Reset 0.013 s (20 teams/300 deployments); 3,000
releases + 600 advisories + 300 scans x 30 packages (54,000 exposures) + 180 plan days:
4,088 requests, max **0.342 s**, p95 0.008 s, mean 0.004 s, 0 slow/errors; export
4.49 MB; import at volume 204; 50 concurrent scans max 0.030 s, reads max 0.022 s,
distinct releases max 0.036 s (50/50 201). Evidence:
`band-work/checks/verifier-s1-timing-02.log`.

### F-01 / F-02 re-confirmation on fixed revision

Same standalone verifier probe that failed on `b538548` (160 exports, concurrent
accepted writes, independent checksum + import every doc) on `81466f5`:
`writes accepted during race: 126`, `collected exports: 160`, `checksum mismatches: 0
of 160`, `import failures: 0 of 160`, `PROBE: PASS`.
`GET /summary/` -> `404 {"error":{"code":"not_found","message":"unknown route"}}`.
Evidence: `band-work/checks/verifier-s1-09-export-race-81466f5.log`, `s1-07-*` (b538548
fail evidence below).

### Failures

None on `81466f5`.

---

## 2026-12-20T16:53Z (corrected 16:54Z) — FAIL — revision `b538548cd17c2615458933bd2350e6ee42337b92`

**This supersedes the PASS first recorded for `b538548` below**, which was made before
the concurrent-export case was added. Verifier independently confirmed critic F-01 and
F-02 on `b538548`; the build was not accepted at this revision.

- **F-01 [BLOCKER] — breaks §1 (rules apply to concurrent requests), §13 (every exported
  document restores the service), §2/§12 self-consistent export.**
  `GET /_test/export` concurrent with writes returned checksum-inconsistent documents
  that `POST /_test/import` refused with `422 validation_failed` ("export checksum
  mismatch").
  - Standalone verifier probe (`band-work/checks/probe_export_race_verifier.py`,
    log `band-work/checks/verifier-s1-06-export-race.log`): built 496,691-byte export
    state, 2 writer threads + 4 exporters; `writes accepted during race: 113`,
    `collected exports: 160`, `checksum mismatches: 13 of 160`, `import failures: 13 of
    160` (`422 validation_failed`, "export checksum mismatch"), `PROBE: FAIL (race
    reproduced)`. Independent checksum recomputation over returned payloads showed
    event counts exceeding the hashed payload (e.g. 715/718/731 events vs digest).
  - Suite regression check `export_concurrent_with_writes_self_consistent` on
    `b538548` (container built from same revision):
    `FAIL ... 10/100 exports from concurrent writes failed to import (writer accepted
    196): [(0, 422, '{"error":{"code":"validation_failed","message":"export checksum mismatch"}}'), ...]`
    (log `band-work/checks/verifier-s1-07-newchecks-b538548.log`).
- **F-02 [MINOR] — lead ruling 8 (unknown paths/methods -> JSON `404 not_found`).**
  `GET /summary/` returned `200 {"day":0,...}` instead of `404 not_found`.
  Suite check `strict_path_trailing_slash_404`:
  `FAIL ... trailing slash path GET /summary/: expected 404 not_found, got 200`.
- Everything else on `b538548` passed (supplied isolated exposure-s1-02: 8/8 stage 1;
  verifier suite 67/67 before the two new checks; timing PASS: volume 4,088 requests max
  0.205 s, 50 in flight max 0.029 s; cross-instance import; kill -9 restarts; quarter
  loss 50,535 vs 68,970). Those results stand as baseline for fix round 1.

### Earlier entry retained for history (SUPERSEDED)

- 2026-12-20T16:53Z — PASS — `b538548` — supplied isolated exposure-s1-02 (8/8 stage 1),
  67-check suite pass, timing PASS (max 0.205 s), quarter loss 50,535 vs 68,970.
  Recorded before F-01/F-02 were discovered and added to the suite; corrected above to
  FAIL on `b538548`. Worktree:
  `/Users/safwaan/dark-factory/band-work/verify/s1-b538548`; logs
  `verifier-s1-04.log`, `verifier-s1-timing-01.log`.
