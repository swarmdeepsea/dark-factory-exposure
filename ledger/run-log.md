# Run log — Exposure track

Result repository: /Users/safwaan/dark-factory/band-work/result
Working folder: /Users/safwaan/dark-factory/starfield-buildathon-2026
Seats: @safwaanuddin/builder, @safwaanuddin/verifier, @safwaanuddin/critic (coordinated by @safwaanuddin/lead)

| Work unit | Started (UTC) | Frozen (UTC) | Fix rounds | Notes |
|---|---|---|---|---|
| stage-1 | 2026-12-20T16:39:00Z | — | 0 | criteria committed before work; W1-A/W1-B/W1-C dispatched; critic gap list G-01..G-38 posted early; lead rulings committed in ledger/stage-1/lead-rulings.md |

## Notes

- 2026-12-20T16:43Z: @critic posted stage-1 gap list G-01..G-38 before the first build handoff and recorded 10 ambiguities. Lead rulings recorded in `ledger/stage-1/lead-rulings.md`.
- 2026-12-20T16:51Z: @builder handed off W1-A revision `b538548cd17c2615458933bd2350e6ee42337b92` (stage-1/ 7 files + ledger/stage-1/decisions.md); builder self-check host run `exposure-s1-01` claimed stage 1. Verifier and critic notified.

## Defects caught

| Stage | Defect | Caught by | Fix round | Resolution |
|---|---|---|---|---|
| stage-1 | F-01 [BLOCKER] `GET /_test/export` race under concurrent writes: checksum computed under lock, payload serialized outside it; 8/128 exported docs failed re-import (breaks §1 concurrency, §13 state transfer) | @critic | 1 of 3 | Fixed in `81466f5` (deep-copy events under lock); critic recheck 0 mismatches across 3 runs; verifier recheck pending on 81466f5 |
| stage-1 | F-02 [MINOR] `GET /summary/` returned 200 because `app.py` stripped trailing `/`; ruling 8 requires unknown path -> 404 `not_found` | @critic | 1 of 3 | Fixed in `81466f5` (strict routing); critic recheck verified 404; verifier recheck pending on 81466f5 |
