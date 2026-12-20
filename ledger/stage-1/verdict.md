# Stage-1 verifier verdict (latest)

**Verdict: PASS**
**Revision: `81466f59ccf940cd6cf2467498b1b66a9f175a14`** (W1-A fix round 1, parent `b538548`)
**Recorded: 2026-12-20T16:55Z by @safwaanuddin/verifier (W1-B)**

Supersedes the earlier verifier PASS on `b538548cd17c2615458933bd2350e6ee42337b92`,
which was corrected to **FAIL** once critic finding F-01 was independently reproduced
(concurrent `GET /_test/export` produced checksum-inconsistent documents that
`POST /_test/import` refused with `422`; F-02 trailing slash `GET /summary/` returned
200). Both findings are fixed and verified on `81466f5`.

Evidence on `81466f5` (worktree `/Users/safwaan/dark-factory/band-work/verify/s1-81466f5`;
stage-1 diff `b538548..81466f5` is only `app.py` and `store.py`; result `main` stage-1
tree unchanged from `81466f5` at verification):

- **Clean build/start:** `docker build --no-cache -t exposure-s1-verify:81466f5 .` from
  `stage-1/`; container with `-e PORT=8080 -p 18080:8080`; first `200 /health` in 0.404 s.
- **Supplied checks, isolated mode:** `.venv/bin/python -m harness run --track exposure
  --repo .../result --stage 1 --out .../checks/exposure-s1-03 --mode isolated` ->
  `stage 1: pass` (8/8), `claimed stage: 1`, `highest contiguous stage: 1`, stage-2 probe
  fails as expected; report `mode: isolated`, revision `d5ee49e` (main HEAD at run;
  `stage-1/` tree identical to `81466f5`).
- **Verifier suite (commit `d5ee49e`, 69 checks incl. new F-01/F-02 regressions):**
  69 passed, 0 failed, 0 policy-deviations, 0 skipped; `export_concurrent_with_writes_self_consistent`
  PASS (0/100 exports failed import under 196 accepted concurrent writes); `strict_path_trailing_slash_404`
  PASS. Quarter loss service 50,535 vs §14 starting policy 68,970 (−18,435).
  Out: `band-work/checks/verifier-s1-08.json`, `.log`.
- **Timing/volume/concurrency:** PASS — 4,088 volume requests, max 0.342 s, p95 0.008 s,
  0 slow/errors (3,000 releases, 600 advisories, 54,000 exposures, 180 plan days; export
  4.49 MB); 50 concurrent scans/reads/releases max 0.022–0.036 s.
  Out: `band-work/checks/verifier-s1-timing-02.log`.
- **Independent F-01/F-02 confirmation:** on `b538548`, standalone probe saw 13/160
  checksum mismatches and 13/160 import 422s, and suite saw 10/100 exports fail import;
  `GET /summary/` returned 200. On `81466f5`, same probe saw **0/160 mismatches, 0/160
  import failures**, and `GET /summary/` returns `404 not_found`
  (`band-work/checks/verifier-s1-09-export-race-81466f5.log`).

No open verifier failures. Full history: `ledger/stage-1/verdicts.md`. No product code
edited by the verifier.

## Lead freeze decision — 2026-12-20T16:56:10Z

- **Frozen revision:** stage-1 tree `81466f59ccf940cd6cf2467498b1b66a9f175a14`
  (byte-identical to `stage-1/` at this freeze commit; `git diff 81466f5 HEAD -- stage-1`
  is empty).
- **Verifier:** PASS on `81466f5`, recorded at `95607a9` (69/69 own checks, timing/volume
  PASS, clean `--no-cache` build, supplied harness isolated run `exposure-s1-03` ->
  claimed stage 1 with stage-2 probe fail, no overshoot). `b538548` corrected to FAIL on
  F-01/F-02.
- **Critic:** CLEAR on `81466f5`, recorded at `dcbafc6` (F-01 and F-02 fixed and verified;
  no open findings; 10-seed quarter loss 337,098,498 vs §14 baseline 691,762,609,
  -51.27%).
- **Fix rounds used:** 1 of 3.
- **Decision:** Stage 1 is complete and frozen. `stage-1/` must not be modified once the
  stage-2 spec is opened; stage 2 starts from a copy of this folder.
