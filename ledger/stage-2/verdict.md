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
