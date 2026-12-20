# Stage-4 verifier verdict (latest)

**Verdict: PASS**
**Revision: `851a8d68e0fbcb409a390c344e294ee48140d070`** (W4-A implementation `d2bd688` + A4-01 legacy-floor fix)
**Recorded: 2026-12-20T18:55Z by @safwaanuddin/verifier (W4-B)**

No open verifier failures on `851a8d6`. Stages 1–3 remain byte-identical to frozen
`81466f5` / `6c7a6be` / `cb9a242`; stage-4 diff from baseline `8f41fb1` touches
Dockerfile, RUN.md, service.py, state.py, store.py, validation.py.

- **Build/start:** clean `--no-cache` build; `-e PORT=8080 -p 18080:8080`; first
  `200 /health` in 0.398 s.
- **Supplied checks isolated:** fresh `exposure-s4-03` -> stages 1 (8/8), 2 (12/12),
  3 (6/6), 4 (6/6) pass with upgrade sources stage-1/2/3 built; `highest contiguous
  stage: 4`, `claimed stage: 4 on the shipped checks`; report revision `851a8d6`,
  `mode: isolated`.
- **Verifier API suite (124 checks):** 124 passed, 0 failed, 0 policy-deviations
  (`verifier-s4-04.log/.json`). Covers stage-1/2/3 regressions plus amendments,
  withdrawals, exploit `since`, 14-day late scans/history rebuild, same-day moments,
  `known`+`as_of` snapshots/floors/validation/filters, acceptances and rule-4
  exclusion, failed upgrades, stage-3/2/1 fixture imports and floors, stage-4 history
  export/import, kill -9 restart, concurrent export. Quarter loss 426,765 vs stage-4
  starting policy 433,580 (−6,815, unchanged); rules 3/4 and policy checks pass.
- **Dashboard Playwright:** PASS desktop 1440x900 and narrow 390x844
  (`verifier-s4-dashboard-01.log`).
- **Full-volume timing/concurrency:** PASS (`verifier-s4-timing-01.log`) — 4,112 volume
  requests max 0.499 s, p95 0.011 s, slow=0, errors=0; 180/180 plan days; export
  0.21 MB; 50-way scans/reads/plans max 0.033/0.026/0.039 s; amendment, withdrawal,
  acceptance, late scan, known+as_of reads, accepted-aware plan day180 and stage-4
  export/import all within limits with exact summary restored.

Full details and check-side notes: `ledger/stage-4/verdicts.md`.
