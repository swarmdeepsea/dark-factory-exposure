# Run log — Exposure track

Result repository: /Users/safwaan/dark-factory/band-work/result
Working folder: /Users/safwaan/dark-factory/starfield-buildathon-2026
Seats: @safwaanuddin/builder, @safwaanuddin/verifier, @safwaanuddin/critic (coordinated by @safwaanuddin/lead)

| Work unit | Started (UTC) | Frozen (UTC) | Fix rounds | Notes |
|---|---|---|---|---|
| stage-1 | 2026-12-20T16:39:00Z | 2026-12-20T16:56:10Z | 1 | stage-1 tree `81466f59ccf940cd6cf2467498b1b66a9f175a14` (fix round 1 on top of `b538548`); verifier PASS on 81466f5, isolated check `exposure-s1-03` claimed stage 1 (8/8, stage-2 probe fail, no overshoot), 69/69 own checks, timing/volume PASS; critic CLEAR on 81466f5, quarter loss -51.27% vs §14 baseline; frozen |
| stage-2 | 2026-12-20T16:56:50Z | 2026-12-20T17:15:00Z | 0 | stage-2 tree `6c7a6bee7691123f9356029a7875d1dfd77e0df6`; verifier PASS on 6c7a6be, isolated check `exposure-s2-02` claimed stage 2 (stage 1 8/8, stage 2 12/12, stage 3 probe fail), 91/91 own checks, browser dashboard checks + timing/volume PASS; critic CLEAR on 6c7a6be, quarter loss -59.69% vs stage-2 starting policy; 3 optional MINOR polish notes recorded unfixed; frozen |
| stage-3 | 2026-12-20T17:15:43Z | 2026-12-20T18:24:00Z | 2 | stage-3 tree `cb9a2425333add87fbe558f9aced55b7158fc658` (fix round 2 on top of `9ee8b81` / `9f84b16`); verifier PASS on cb9a242, isolated check `exposure-s3-04` claimed stage 3 (stages 1 8/8, 2 12/12, 3 6/6, stage 4 probe fail), 103/103 own checks, dashboard + timing/concurrency PASS; critic CLEAR on cb9a242, F3-01 fixed, six-quarter loss -55.58% vs starting policy; frozen |
| stage-4 | 2026-12-20T18:24:23Z | 2026-12-20T18:58:00Z | 0 | stage-4 tree `851a8d68e0fbcb409a390c344e294ee48140d070` (implementation `d2bd688` + builder self-audit A4-01 floor fix); verifier PASS on 851a8d6, isolated check `exposure-s4-03` claimed stage 4 (stages 1 8/8, 2 12/12, 3 6/6, 4 6/6), 124/124 own checks, dashboard + timing/concurrency PASS max 0.499 s; critic CLEAR on 851a8d6, metric -44.64% vs starting policy, probes 0 fails; frozen |

## Work-unit timing summary

- stage-1: started 16:39:00Z, frozen 16:56:10Z — 17 min 10 s, 1 fix round (of 3).
- stage-2: started 16:56:50Z, frozen 17:15:00Z — 18 min 10 s, 0 fix rounds.
- stage-3: started 17:15:43Z, frozen 18:24:00Z — 1 h 8 min 17 s, 2 fix rounds (of 3).
- stage-4: started 18:24:23Z, frozen 18:58:00Z — 33 min 37 s, 0 review fix rounds (1 builder self-audit correction before review).
- Total from stage-1 start to stage-4 freeze: 2 h 18 min 45 s.

## Notes

- 2026-12-20T16:43Z: @critic posted stage-1 gap list G-01..G-38 before the first build handoff and recorded 10 ambiguities. Lead rulings recorded in `ledger/stage-1/lead-rulings.md`.
- 2026-12-20T16:51Z: @builder handed off W1-A revision `b538548cd17c2615458933bd2350e6ee42337b92` (stage-1/ 7 files + ledger/stage-1/decisions.md); builder self-check host run `exposure-s1-01` claimed stage 1. Verifier and critic notified.
- 2026-12-20T16:52Z: @critic found F-01 [BLOCKER] export race and F-02 [MINOR] trailing-slash routing; metric measured (10 seeds, build 337,098,498 vs §14 baseline 691,762,609, -51.27%). Fix round 1 assigned.
- 2026-12-20T16:54Z: @builder committed fix round 1 `81466f5`; @critic recheck CLEAR; @verifier completed full verification on `81466f5` with fresh isolated run `exposure-s1-03` (exposure-s1-02 preserved) and corrected b538548 to FAIL.
- 2026-12-20T16:56:10Z: Stage 1 frozen at stage-1 tree `81466f5`; stage-1/ must not change from here on.
- 2026-12-20T16:59Z: Stage 2 opened: baseline copy `4ece4a5`, criteria `42f57b4`; @critic posted stage-2 gap list G2-01..G2-33 (`41d8c31`); lead rulings committed `ed4d66b`; @verifier committed stage-2 checks `9ccd896` before implementation.
- 2026-12-20T17:11Z: @builder handed off W2-A revision `6c7a6bee7691123f9356029a7875d1dfd77e0df6` (stage-2/ 9 files + ledger/stage-2/decisions.md; stage-1 zero diff); builder self-check host run `exposure-s2-01` claimed stage 2; builder world_2 seeds 1..5 loss 120,732,483 (-58.91% vs starting policy). Verifier and critic rechecking.
- 2026-12-20T17:14Z: @verifier PASS on 6c7a6be (`90e244b`; isolated `exposure-s2-02` claimed stage 2, 91/91 own checks, dashboard browser checks and timing/volume PASS); @critic CLEAR on 6c7a6be (`9a59b1c`; 10-seed loss 224,597,710 vs 557,222,403 starting policy, -59.69%; dashboard pass with 3 optional MINOR notes).
- 2026-12-20T17:15:00Z: Stage 2 frozen at stage-2 tree `6c7a6be`; stage-2/ must not change from here on.
- 2026-12-20T17:17Z: Stage 3 opened: baseline copy `077528a`, criteria `abeb3be`; @critic posted stage-3 gap list G3-01..G3-18 (`cc6c35a`); lead rulings committed `19c01e2`; @verifier committed stage-3 checks `a6b71cf` before implementation.
- 2026-12-20T17:32Z: @builder handed off W3-A revision `9f84b1682ab71e723497d12f1fe90bd8df64df00` (stage-3/ 9 files + ledger/stage-3/decisions.md; stages 1-2 zero diff); builder self-check host run `exposure-s3-01` claimed stage 3. Verifier and critic rechecking.
- 2026-12-20T17:37Z: @critic review on 9f84b16: clean API/dashboard/metric (-55.58% on six world_3 profile quarters) but F3-01 [BLOCKER] plan latency 1.136 s / 1.876 s at full volume (limit 1 s); fix round 1 assigned to @builder.
- 2026-12-20T17:52Z: fix round 1 `9ee8b81`; @critic recheck F3-01 STILL OPEN (timing-04 0.956 s PASS thin, timing-05 FAIL 1.172 s cold day 0 slots=1); fix round 2 assigned (lazy/upper-bound planner, target <=0.4 s).
- 2026-12-20T18:15Z: fix round 2 `cb9a242` (lazy upper-bound planner); @critic CLEAR (`50f648f`), @verifier PASS (`6780a97`, isolated `exposure-s3-04` claimed stage 3, 103/103 checks, dashboard + timing PASS with clean max 0.443 s run; one timing run aborted under unrelated host load spike, check-side early-abort fixed).
- 2026-12-20T18:24:00Z: Stage 3 frozen at stage-3 tree `cb9a242`; stage-3/ must not change from here on.
- 2026-12-20T18:28Z: Stage 4 opened: baseline copy `8f41fb1`, criteria `d97ac9b`; @critic posted stage-4 gap list G4-01..G4-38 and ambiguities A4-01..A4-12 (`ca1d84c`); lead rulings committed `949981f`; @verifier committed stage-4 checks `c29730a` before implementation.
- 2026-12-20T18:48Z: @builder handed off W4-A revision `03a35044e7475b465a1e89b62af6996c5c8331a4` (implementation `d2bd688`; stage-4/ 9 files + ledger/stage-4/decisions.md; stages 1-3 zero diff); builder self-check host run `exposure-s4-01` claimed stage 4; builder world_4 seed 1-2 profile losses below critic starting-policy references. Verifier and critic rechecking.
- 2026-12-20T18:50Z: @builder self-audit correction `851a8d6` (A4-01 stage-3 legacy import floors) supersedes 03a3504 for recheck.
- 2026-12-20T18:55Z: @verifier PASS on 851a8d6 (`ee6d9df`; isolated fresh `exposure-s4-03` claimed stage 4 with stages 1-4 passing, 124/124 API checks, dashboard desktop+narrow PASS, full-volume timing/concurrency PASS max 0.499 s); @critic CLEAR on 851a8d6 (`0d4d189`; probes 0 fails; metric -44.64% over four world_4 profiles, seeds 1-2; dashboard pass).
- 2026-12-20T18:58:00Z: Stage 4 frozen at stage-4 tree `851a8d6`; all four stage folders final and unchanged from here on.

## Defects caught

| Stage | Defect | Caught by | Fix round | Resolution |
|---|---|---|---|---|
| stage-1 | F-01 [BLOCKER] `GET /_test/export` race under concurrent writes: checksum computed under lock, payload serialized outside it; 8/128 exported docs failed re-import (breaks §1 concurrency, §13 state transfer) | @critic (independently reproduced by @verifier: 13/160) | 1 of 3 | Fixed in `81466f5` (deep-copy events under lock); critic recheck 0 mismatches across 3 runs; verifier recheck 0/160 mismatches, 100/100 concurrent exports importable |
| stage-1 | F-02 [MINOR] `GET /summary/` returned 200 because `app.py` stripped trailing `/`; ruling 8 requires unknown path -> 404 `not_found` | @critic (confirmed by @verifier) | 1 of 3 | Fixed in `81466f5` (strict routing); critic and verifier rechecks verified 404 on trailing-slash paths |
| stage-2 | U2-01..U2-03 [MINOR, optional polish] dashboard raw API error wording; "50 exposures shown" hint vs summary count; favicon 404 console noise | @critic | 0 (not required) | Recorded, left unchanged; no BLOCKER/MAJOR, critic CLEAR |
| stage-3 | F3-01 [BLOCKER] plan latency exceeds 1 s at full volume (`verifier-s3-timing-01.log`: day 76 slots=1 1.136 s, day 124 slots=1 1.876 s; breaks §2 per-request timeout) | @critic | 2 of 3 | Round 1 `9ee8b81` pruned dead branches/cached but still failed on recheck (timing-05 1.172 s cold day 0); round 2 `cb9a242` lazy upper-bound planner; critic CLEAR, verifier timing PASS (clean runs max 0.443 s, 0.702 s, 0.783 s), six-quarter losses identical; resolved |
| stage-4 | A4-01 deviation (pre-review): stage-3 legacy import preserved stage-3 payload `history_floor` as stage-4 `as_of` floor instead of restoring full history (`as_of` floor 0 while `known`/scan floors = highest day) | @builder self-audit | 0 (fixed before review) | Fixed in `851a8d6` (stage-4/store.py); verifier PASS and critic CLEAR on 851a8d6 |
