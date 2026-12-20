# Stage-2 verifier checks — runbook

Owner: `@safwaanuddin/verifier` (work item W2-B). Written from `stage-2.md` (with the
continuing stage-1 requirements and `ledger/stage-1/lead-rulings.md`) and
`ledger/stage-2/lead-rulings.md` **before** any stage-2 implementation was inspected.
Never edits product code and never touches `stage-1/`.

Files in this folder:

| File | Purpose |
|---|---|
| `check_exposure_s2.py` | Main API acceptance suite: copies of the 69 stage-1 regression checks (adapted only for the `plain` ecosystem field) plus stage-2 checks. `--container` enables the kill -9 restart checks. |
| `checks_api.py`, `checks_fleet.py`, `checks_resilience.py`, `common.py`, `registry.py` | Stage-1 regression suite carried forward (package comparisons account for stage-2's required `ecosystem` field on plain packages). Includes check ordering, idempotency, export/import round-trip/invalid docs, concurrent export self-consistency, strict trailing-slash routing, 50-way concurrency, restarts. |
| `checks_s2.py` | Stage-2 requirements: ecosystem identity/validation/record shapes/order, `GET /exposures?ecosystem=` filter (incl. repeated/empty/extra params, pagination/after/team), four version grammars/orders/equality (wren, heron, crane, plain) and record text preservation, shared-slot plan rule 3/4 checks, yanks API/validation/idempotency/effects, freezes API/auth/validation/effects, stage-1 export import continuity + exact old-shape replay + tamper atomicity, stage-2 export/import round-trip/invalid, stage-2 restart durability, dashboard HTTP surface. |
| `checks_quarter_s2.py` | Independent seeded 28-day quarter across all four ecosystems with yanks and freezes: day-by-day model checks of deployments, exposures (paginated), summary and slot-aware rules 3/4; hard loss comparison vs the stage-2 starting policy; policy-kind check for non-closing upgrades and ruling-4 upgrade ordering. |
| `dashboard_check_s2.py` | Real-browser Playwright checks at desktop 1440x900 and narrow 390x844: self-contained same-origin loading (request listener), no auth, pre-open hidden summary/exposure, invalid/non-ops token error + fleet hidden, ops open (summary integers, first 50 ordered rows, row package/version/due/state, special-character testids), all five ecosystem options/filters, refresh retaining token+filter and reflecting server mutation, failed refresh hiding fleet and later success clearing error, opening with preselected ecosystem, controls inside narrow viewport, console errors. |
| `timing_check_s2.py` | Full data volume with all four ecosystems and shared slots (100 packages / 3000 releases / 600 advisories / 300 deployments x 30 packages / 54,000 exposures / 180 plan days) plus a yank and freeze, export/import at volume, 1 s / 10 s limits, and 50 in flight (scans, reads, same-day plans). |
| `versions_s2.py` | Verifier's own implementations of the four ecosystem version grammars/orders/equality used by tests and the quarter model. |
| `fixtures/stage1_export.json`, `fixtures/stage1_expectations.json` | Real export captured from the frozen stage-1 build (`81466f5`) and the responses/state expected after importing it into stage 2. |

## How to run against a builder revision (separate worktree)

Never switch the shared checkout and never modify `stage-1/`.

```sh
cd /Users/safwaan/dark-factory/band-work/result
git worktree add /Users/safwaan/dark-factory/band-work/verify/s2-<short-rev> <full-commit>

cd /Users/safwaan/dark-factory/band-work/verify/s2-<short-rev>/stage-2
docker build --no-cache -t exposure-s2-verify:<short-rev> .
docker rm -f exposure-s2-verify >/dev/null 2>&1 || true
docker run -d --name exposure-s2-verify -e PORT=8080 -p 18080:8080 \
  exposure-s2-verify:<short-rev>
curl -sf http://127.0.0.1:18080/health
```

Record clean build output, image hash and time to first `200 /health` (limit 60 s). Then
from `/Users/safwaan/dark-factory/starfield-buildathon-2026`, one heavy check at a time:

```sh
# 1. Supplied checks, strictest mode, INCLUDING stage-1+2 and upgrade source stage-1,
#    into a fresh output folder (exposure-s2-01, -02, ... preserved):
.venv/bin/python -m harness run --track exposure \
  --repo /Users/safwaan/dark-factory/band-work/result --stage 2 \
  --out /Users/safwaan/dark-factory/band-work/checks/exposure-s2-<NN> --mode isolated

# 2. Own API suite (includes stage-1 regressions + kill -9 restarts):
.venv/bin/python /Users/safwaan/dark-factory/band-work/result/ledger/stage-2/verifier-checks/check_exposure_s2.py \
  --base-url http://127.0.0.1:18080 --container exposure-s2-verify \
  --report /Users/safwaan/dark-factory/band-work/checks/verifier-s2-<NN>.json

# 3. Real-browser dashboard checks (desktop + narrow widths; screenshots optional):
.venv/bin/python /Users/safwaan/dark-factory/band-work/result/ledger/stage-2/verifier-checks/dashboard_check_s2.py \
  --base-url http://127.0.0.1:18080 \
  --screenshots-dir /Users/safwaan/dark-factory/band-work/checks/dashboard-s2-<NN>

# 4. Timing / volume / concurrency (heavy; run alone):
.venv/bin/python /Users/safwaan/dark-factory/band-work/result/ledger/stage-2/verifier-checks/timing_check_s2.py \
  --base-url http://127.0.0.1:18080
```

Useful flags: `check_exposure_s2.py --only <regex>` / `--skip-restart`;
`timing_check_s2.py --skip-volume` / `--skip-concurrency`. Exit 0 PASS, 1 FAIL, 2
service unreachable/browser unavailable.

## What is covered beyond the shipped sample

* **Ecosystems**: package identity `(ecosystem, name)` across releases/advisories/scans/
  exposures/plans; absent ecosystem defaults to `plain`; invalid values (`rust`, `PLAIN`,
  `""`, whitespace, number, bool, null) 422 on release/advisory/scan/yank; deployment
  package ordering by ecosystem then package raw string order; every record carries
  `ecosystem` beside `package` including plain; `GET /exposures?ecosystem=` valid/invalid/
  empty/repeated (422) and combined with deployment_id/limit/after/team filters.
* **Versions**: plain preserved; wren pre-release numeric-vs-alphanumeric/prefix/build
  ignored/lone `-` identifier/no-leading-zero numeric pre-ids; heron 1-5 release numbers,
  epoch `0!`==none, trailing-zero equality, single suffix order `.dev<a<b<rc<none<.post`;
  crane epoch colon, digit start, charset, digit runs <=9 with leading zeros,
  `~<end<letters<.<+`, numeric digit-run compare (`-01 == -1`, `1.02 == 1.2`), absent
  revision==0; length 64 accepted, 65 rejected; invalid text/wrong ecosystem 422 in
  releases, advisory range bounds (advisory ecosystem), scans, yanks; range
  introduced strictly older than fixed by ecosystem order; same-version equality for
  duplicate release/scan unknown_release/range containment/yank/plan/exposure; record
  text preservation (release, ranges, scan text, exposure text, release spelling in plan
  upgrade and yank response).
* **Plans**: shared slots for non-plain same ecosystem/package/same version across
  deployments; plain each upgrade one slot; different versions/ecosystems separate;
  rule 3/rule 4 counted in slots (hard), yanked and frozen exclusions, windowed checks,
  released/non-yanked newer targets, at most one per deployment+package.
* **Yanks**: feed-only role, strict body/ecosystem/version validation, idempotency key,
  repeat before stale_time, stale_time before state, unknown_release then already_yanked,
  response echoes release spelling, raises day, excludes yanked from plans, scans may
  report yanked, exposures unchanged.
* **Freezes**: team-own/ops authorization, feed/scanner 403, body validation
  (`deployment_id` id regex, `from>=day`, `until>=from`), key/repeat/stale/404 order,
  echo shape, raises day, frozen days inclusive for any freeze (disjoint/overlapping/
  future/expired tested), plan exclusion whatever windows, record/exposures unchanged,
  no listing endpoint.
* **Stage-1 import & stage-2 state transfer**: real frozen stage-1 export fixture:
  checksum/tamper atomic 422, packages mapped to `plain`, summary/exposures/deployments/
  advisories restored with `ecosystem: plain`, old tokens 401, rotated tokens work, token
  history, plans, highest day, idempotency replays exact old shape (no ecosystem added),
  quarter continues with plain slot semantics; stage-2 export/import round-trip with
  yanks/freezes/ecosystems; concurrent-export regression from stage 1.
* **Dashboard**: Playwright desktop/narrow checks detailed above; no external hosts by
  network listener and HTML scan; data-testid exactness including ids with `.`, `:`, `-`,
  `_`; only summary-*/exposure-* required hidden before open.
* **Regressions, timing, durability, concurrency**: all stage-1 checks adapted; kill -9
  restart twice plus stage-2 state restart; 50 in flight; full volume; per-request 1 s
  and reset/import 10 s.

## Rulings alignment

Checks follow `ledger/stage-2/lead-rulings.md` (commit `ed4d66b`):

1. `ecosystem` query only the four values; empty/repeated/other 422; dashboard `""`
   omits it; filter before pagination; `after` lexicographic `(deployment_id,
   advisory_id)`.
2. Stage-2 starting policy used as the reference/baseline loss (quarter simulation).
3. Rule 4 hard check: when slot cost `< slots`, every closable open exposure on a
   windowed non-frozen deployment whose pair has no upgrade must be covered; at cost ==
   slots zero-cost additions are optional; non-closing upgrades are reported by the
   policy-kind check (`*_policy_*`).
4. Policy-kind checks report deviations from ruling-4 upgrade ordering and non-closing
   upgrades separately from hard rules 3/4/slot conformance, as in stage 1.
5. Yanks/freezes check order as ruled (token -> role -> body -> key -> repeat -> stale ->
   unknown_release/already_yanked or 404).
6. Stage-1 import old responses replay exactly; new reads carry `ecosystem: plain`.
7. Dashboard pre-open hiding limited to `summary-*`/`exposure-*`; select/open uses current
   selection; refresh uses current token+selection; failed read hides fleet and shows
   error; success clears error.
8. Version edge readings implemented in `versions_s2.py` and tested.
9. Freeze `deployment_id` regex 422; valid-format unknown/foreign 404 after body/key/
   stale; multiple/overlapping allowed; no listing endpoint; record unchanged.
10. `ecosystem` present on every package-naming response including plain; scans keep
    scan spelling; plans/yanks use release spelling; stage-1 replay is the only exception.

No conflict with the spec text was identified in these rulings.
