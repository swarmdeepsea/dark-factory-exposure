# Stage-2 verifier verdict (latest)

**Verdict: PASS**
**Revision: `6c7a6bee7691123f9356029a7875d1dfd77e0df6`** (W2-A stage-2 implementation)
**Recorded: 2026-12-20T17:14Z by @safwaanuddin/verifier (W2-B)**

No requirement failure was found on `6c7a6be`. `stage-1/` is untouched (zero diff against
frozen `81466f5`); `stage-2/` builds cleanly, starts in 0.552 s to `200 /health` with
`-e PORT=8080 -p 18080:8080`, and passes the supplied isolated checks, the verifier API
suite, real-browser dashboard checks and timing/volume/concurrency.

- **Supplied checks, isolated mode** (fresh folder, stage-1 preserved):
  `exposure-s2-02` -> `stage 1: pass` (8/8), `stage 2: pass` (12/12, upgrade source
  built from `stage-1`), `stage 3: fail` probe expected; `highest contiguous stage: 2`,
  `claimed stage: 2 on the shipped checks`; report revision `6c7a6bee...`, `mode:
  isolated`, `state: completed`. Evidence:
  `band-work/checks/exposure-s2-02/report.json`, `stage-1.log`, `stage-2.log`.
- **Verifier API suite (commit `dc5dd4f`, 91 checks):** 91 passed, 0 failed,
  0 policy-deviations, 0 skipped. Includes all 69 stage-1 regressions adapted for the
  ecosystem field plus stage-2 ecosystems/validation/records, 4 version grammars/orders/
  equality/64-char/record spellings, ecosystem exposure filter, shared-slot rules 3/4,
  yanks, freezes, real frozen stage-1 export import (tamper atomic, plain mapping, exact
  old-shape replay, quarter continuation), stage-2 export/import round-trip, stage-2
  kill -9 restart, concurrent-export regression. Quarter: service loss **71,260** vs
  stage-2 starting policy **93,520** (difference −22,260); closing/order policy checks
  pass. Evidence: `band-work/checks/verifier-s2-03.json`, `.log`.
- **Dashboard browser checks:** PASS at desktop 1440x900 and narrow 390x844 (real
  Chromium): same-origin-only requests, no auth, pre-open summary/exposure hidden,
  invalid/non-ops error with fleet hidden, five summary integers, first-50 ordered rows
  with package/version/due/state, special-character testids (`d.1:a-b_c/A.1:x-y_z`),
  all 5 ecosystem options/filters, refresh keeping token+filter and showing server
  mutation, failed refresh hiding fleet then recovery clearing error, opening with
  preselected ecosystem, controls inside narrow viewport, no uncaught page errors.
  Evidence: `band-work/checks/verifier-s2-dashboard-01.log`, screenshots in
  `band-work/checks/dashboard-s2-01/`.
- **Timing / volume / concurrency:** PASS. Full volume across all four ecosystems and
  shared slots (20 teams, 300 deployments, 100 packages, 3,000 releases, 600 advisories,
  300 scans x 30 packages = 54,000 exposures, 180 plan days, plus yank and freeze):
  4,089 requests, max **0.294 s**, p95 0.001 s, 0 slow/errors; export 0.33 MB; import
  at volume 204; 50 concurrent scans/reads/same-day plans max 0.029 s / 0.026 s /
  0.029 s (plans 1x201 + 49x409). Evidence:
  `band-work/checks/verifier-s2-timing-01.log`.

Full history and details: `ledger/stage-2/verdicts.md`. No product code edited by the
verifier.

## Lead freeze decision — 2026-12-20T17:15:00Z

- **Frozen revision:** stage-2 tree `6c7a6bee7691123f9356029a7875d1dfd77e0df6`
  (byte-identical to `stage-2/` at this freeze commit; `git diff 6c7a6be HEAD -- stage-2`
  is empty). `stage-1/` remains byte-identical to frozen `81466f5` (zero diff).
- **Verifier:** PASS on `6c7a6be`, recorded at `90e244b` (91/91 own checks, real-browser
  dashboard checks desktop 1440x900 and narrow 390x844, timing/volume/concurrency PASS,
  clean build; supplied harness isolated run `exposure-s2-02` -> stage 1 pass 8/8,
  stage 2 pass 12/12, stage 3 probe fail expected, claimed stage 2, highest contiguous 2).
- **Critic:** CLEAR on `6c7a6be`, recorded at `9a59b1c`: no open BLOCKER or MAJOR; 10-seed
  quarter loss 224,597,710 vs stage-2 starting policy 557,222,403 (-59.69%, mean score
  59.88/100, matches independent reference exactly, slowest request 0.128 s); dashboard
  review passed at 1440x900 and 390x844 with 3 optional MINOR polish notes (U2-01 raw
  error wording, U2-02 "50 exposures shown" hint, U2-03 favicon 404 noise) recorded and
  left unfixed.
- **Fix rounds used:** 0 of 3.
- **Decision:** Stage 2 is complete and frozen. `stage-2/` must not be modified once the
  stage-3 spec is opened; stage 3 starts from a copy of this folder.
