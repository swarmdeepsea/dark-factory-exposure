# Stage-3 verifier verdict (latest)

**Verdict: FAIL — pending fix round 1 (F3-01 planner latency at full volume)**
**Revision: `9f84b1682ab71e723497d12f1fe90bd8df64df00`** (W3-A initial stage-3 build)
**Recorded: 2026-12-20T17:40Z by @safwaanuddin/verifier (W3-B)**

Correctness on `9f84b16` is clean: supplied isolated run `exposure-s3-02` passed stages
1–3 (`claimed stage: 3`); verifier API suite 103/103 passed (quarter loss 426,765 vs
stage-3 starting policy 433,580, 0 policy deviations); dashboard browser checks PASS at
1440x900 and 390x844; stage-1 and stage-2 diffs vs frozen trees empty.

**Open failure — F3-01 (BLOCKER), §2 per-request 1 s limit / stage-3 planner
performance at full data volume.** In the first full-volume timing run
(`band-work/checks/verifier-s3-timing-01.log`), two `POST /plans` requests exceeded 1 s:
`plan day 76 (slots 1): 1.136s > 1.0s` and `plan day 124 (slots 1): 1.876s > 1.0s`
(4,095 requests, max 1.876 s, slow=2; 180/180 plan days completed; concurrency max
0.063 s). Two subsequent full-volume reruns on the same revision passed with thin
margin: `verifier-s3-timing-02.log` max 0.781 s, slow=0; `verifier-s3-timing-03.log`
max 0.792 s, slow=0. The violation was observed once and is sensitive to host load, but
the measured worst cases are close enough to the 1 s limit to fail the requirement in
that run.

Builder is optimizing the planner in fix round 1; this verdict will be updated after
re-running clean build, supplied isolated checks (fresh `exposure-s3-NN`), 103 API checks,
quarter checks, dashboard, and full-volume timing/concurrency on the fix commit.

Full details: `ledger/stage-3/verdicts.md`.
