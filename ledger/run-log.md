# Run log — Exposure track

Result repository: /Users/safwaan/dark-factory/band-work/result
Working folder: /Users/safwaan/dark-factory/starfield-buildathon-2026
Seats: @safwaanuddin/builder, @safwaanuddin/verifier, @safwaanuddin/critic (coordinated by @safwaanuddin/lead)

| Work unit | Started (UTC) | Frozen (UTC) | Fix rounds | Notes |
|---|---|---|---|---|
| stage-1 | 2026-12-20T16:39:00Z | 2026-12-20T16:56:10Z | 1 | stage-1 tree `81466f59ccf940cd6cf2467498b1b66a9f175a14` (fix round 1 on top of `b538548`); verifier PASS on 81466f5, isolated check `exposure-s1-03` claimed stage 1 (8/8, stage-2 probe fail, no overshoot), 69/69 own checks, timing/volume PASS; critic CLEAR on 81466f5, quarter loss -51.27% vs §14 baseline; frozen |
| stage-2 | 2026-12-20T16:56:50Z | — | 0 | stage-2 baseline copied from frozen stage-1 (`4ece4a5`); criteria committed; W2-A/W2-B/W2-C to be dispatched |

## Work-unit timing summary

- stage-1: started 16:39:00Z, frozen 16:56:10Z — 17 min 10 s, 1 fix round (of 3).

## Notes

- 2026-12-20T16:43Z: @critic posted stage-1 gap list G-01..G-38 before the first build handoff and recorded 10 ambiguities. Lead rulings recorded in `ledger/stage-1/lead-rulings.md`.
- 2026-12-20T16:51Z: @builder handed off W1-A revision `b538548cd17c2615458933bd2350e6ee42337b92` (stage-1/ 7 files + ledger/stage-1/decisions.md); builder self-check host run `exposure-s1-01` claimed stage 1. Verifier and critic notified.
- 2026-12-20T16:52Z: @critic found F-01 [BLOCKER] export race and F-02 [MINOR] trailing-slash routing; metric measured (10 seeds, build 337,098,498 vs §14 baseline 691,762,609, -51.27%). Fix round 1 assigned.
- 2026-12-20T16:54Z: @builder committed fix round 1 `81466f5`; @critic recheck CLEAR; @verifier completed full verification on `81466f5` with fresh isolated run `exposure-s1-03` (exposure-s1-02 preserved) and corrected b538548 to FAIL.
- 2026-12-20T16:56:10Z: Stage 1 frozen at stage-1 tree `81466f5`; stage-1/ must not change from here on.
- 2026-12-20T16:59Z: Stage 2 opened: baseline copy `4ece4a5`, criteria `42f57b4`; @critic posted stage-2 gap list G2-01..G2-33 (`41d8c31`); lead rulings committed `ed4d66b`; @verifier committed stage-2 checks `9ccd896` before implementation.
- 2026-12-20T17:11Z: @builder handed off W2-A revision `6c7a6bee7691123f9356029a7875d1dfd77e0df6` (stage-2/ 9 files + ledger/stage-2/decisions.md; stage-1 zero diff); builder self-check host run `exposure-s2-01` claimed stage 2; builder world_2 seeds 1..5 loss 120,732,483 (-58.91% vs starting policy). Verifier and critic rechecking.

## Defects caught

| Stage | Defect | Caught by | Fix round | Resolution |
|---|---|---|---|---|
| stage-1 | F-01 [BLOCKER] `GET /_test/export` race under concurrent writes: checksum computed under lock, payload serialized outside it; 8/128 exported docs failed re-import (breaks §1 concurrency, §13 state transfer) | @critic (independently reproduced by @verifier: 13/160) | 1 of 3 | Fixed in `81466f5` (deep-copy events under lock); critic recheck 0 mismatches across 3 runs; verifier recheck 0/160 mismatches, 100/100 concurrent exports importable |
| stage-1 | F-02 [MINOR] `GET /summary/` returned 200 because `app.py` stripped trailing `/`; ruling 8 requires unknown path -> 404 `not_found` | @critic (confirmed by @verifier) | 1 of 3 | Fixed in `81466f5` (strict routing); critic and verifier rechecks verified 404 on trailing-slash paths |
