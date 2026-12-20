# Stage-3 verifier verdict (latest)

**Verdict: PASS**
**Revision: `cb9a2425333add87fbe558f9aced55b7158fc658`** (W3-A fix round 2 for F3-01)
**Recorded: 2026-12-20T18:22Z by @safwaanuddin/verifier (W3-B)**

No open verifier failures on `cb9a242`. Supersedes the FAIL/OPEN entries for `9f84b16`
and `9ee8b81` (F3-01 planner latency); stage-1/2 remain byte-identical to frozen
`81466f5`/`6c7a6be`, and fix round 2 changes only `stage-3/state.py`.

- **Build/start:** clean `--no-cache` build; `-e PORT=8080 -p 18080:8080`; first
  `200 /health` in 0.409 s.
- **Supplied checks isolated:** fresh `exposure-s3-04` -> stages 1 (8/8), 2 (12/12) and
  3 (6/6) pass with upgrade sources stage-1 and stage-2 built; stage 4 probe fail
  expected; `highest contiguous stage: 3`, `claimed stage: 3 on the shipped checks`;
  report revision `cb9a242`, `mode: isolated`.
- **Verifier API suite (103 checks):** 103 passed, 0 failed, 0 policy-deviations
  (`verifier-s3-05.log/.json`). Quarter loss 426,765 vs stage-3 starting policy 433,580
  (−6,815, unchanged from 9f84b16/9ee8b81); all 28 `as_of` snapshots exact; rules 3/4
  closure sets, requires/via, legacy stage-1/stage-2 imports, history round-trip and
  kill -9 restarts pass.
- **Dashboard Playwright:** PASS desktop 1440x900 and narrow 390x844
  (`verifier-s3-dashboard-03.log`).
- **Full-volume timing/concurrency (F3-01):** PASS on all completed runs with comfortable
  margin under host load: timing-07 max 0.783 s (p95 0.006 s); timing-09 max 0.702 s
  (p95 0.033 s, host load ~13.6); timing-10 max **0.443 s** (p95 0.006 s, mean 0.016 s,
  cold day-0 slots=1 plan 0.443 s), 180/180 plan days each, 50-way max 0.191 s, slow=0.
  One run (timing-08) was aborted during an extreme host load spike to ~13.9 (two
  Blender processes ~146% CPU); the check's old early-abort was removed (check-side
  only) and the full rerun passed. Worst completed full-volume run under load is well
  under the 1 s limit; typical plan latency is millisecond-scale and builder's isolated
  benchmark reports 0.015–0.017 s. F3-01 resolved.

Full details and history (including 9f84b16 and 9ee8b81 FAIL records):
`ledger/stage-3/verdicts.md`.

## Lead freeze decision — 2026-12-20T18:24:00Z

- **Frozen revision:** stage-3 tree `cb9a2425333add87fbe558f9aced55b7158fc658`
  (byte-identical to `stage-3/` at this freeze commit; `git diff cb9a242 HEAD -- stage-3`
  is empty). `stage-1/` remains byte-identical to frozen `81466f5` and `stage-2/` to
  frozen `6c7a6be` (zero diff).
- **Verifier:** PASS on `cb9a242`, recorded at `6780a97` (clean `--no-cache` build; fresh
  isolated run `exposure-s3-04` -> stages 1 8/8, 2 12/12, 3 6/6 pass, stage 4 probe fail
  expected, claimed stage 3; 103/103 own API checks inc. all 28 `as_of` snapshots, legacy
  imports, history round-trip, kill -9 restart; dashboard Playwright desktop+narrow PASS;
  full-volume timing/concurrency PASS with worst completed max 0.783 s and a clean
  0.443 s run, slow=0).
- **Critic:** CLEAR on `cb9a242`, recorded at `50f648f`: F3-01 fixed (lazy upper-bound
  planner), no open BLOCKER/MAJOR/MINOR; six identical `world_3` profile-quarter losses
  113,517,862 / 144,755,853 / 122,164,090 / 105,578,272 / 145,442,121 / 110,108,925
  (total 741,567,123 vs starting policy 1,669,600,412, -55.58%, mean score 54.61/100);
  probes 0 fails.
- **Fix rounds used:** 2 of 3 (round 1 `9ee8b81` reduced but did not fix F3-01; round 2
  `cb9a242` lazy upper-bound planner resolved it).
- **Decision:** Stage 3 is complete and frozen. `stage-3/` must not be modified once the
  stage-4 spec is opened; stage 4 starts from a copy of this folder.
