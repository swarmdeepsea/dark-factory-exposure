# Lead rulings on stage-2 ambiguities

Recorded by @safwaanuddin/lead from the written stage-2 spec (with stage-1 requirements
continuing to apply); stage-1 lead rulings (`ledger/stage-1/lead-rulings.md`) remain in
force where stage 2 does not change them. These bind the builder, verifier and critic.

1. **`GET /exposures?ecosystem=`.** The value must be exactly one of `plain`, `wren`,
   `heron`, `crane`. An empty value (`ecosystem=`) or any other value, and a repeated
   `ecosystem` parameter, is `422 validation_failed`. The dashboard's `""` option means
   "every ecosystem" and omits the query parameter when calling the API. Filtering applies
   before pagination/sorting; `after` remains strict lexicographic on
   `(deployment_id, advisory_id)`; unknown extra query params remain ignored.
2. **Stage-2 starting policy (reference and baseline).** Follow the stage-2 §14 text
   literally: list open exposures on deployments whose windows include the plan day and
   that are not frozen that day, where some released, non-yanked version newer than the
   running one closes the exposure; rank by weight on the plan day descending, then lower
   `deployment_id`, then lower `advisory_id`. Walk the list to the end: skip an exposure
   when the plan already has an upgrade for that `(deployment, package)`; otherwise take
   released, non-yanked versions newer than running in ascending ecosystem version order
   and choose the first one that closes the exposure and leaves the plan within `slots`
   slots (counting shared non-plain groups; joining an existing group of the same
   ecosystem, package and same version costs 0 extra slots; each plain upgrade costs 1;
   each distinct non-plain group version costs 1). If no such version fits, pass over the
   exposure and continue. The upgrade names the release as it was released. The walk is
   over exposures, not capped by upgrade count.
3. **Rule 4 and zero-cost group additions.** Literal rule 4 constrains only plans taking
   fewer than `slots` slots (`cost < slots`). When `cost < slots`, for every open exposure
   on a windowed, non-frozen deployment whose `(deployment, package)` has no upgrade in the
   plan and that has any released, non-yanked closer newer than running, the plan must
   include an upgrade for that pair that closes the exposure (the free-slot budget makes
   any single closer affordable; joining an existing shared group is free). When
   `cost == slots`, omitting a zero-cost addition to an existing shared group does not
   violate rule 4; our improved planner may still add such zero-cost upgrades for closing
   exposures because they reduce loss. Never spend slots on upgrades that close no open
   exposure.
4. **Plan upgrade ordering.** Deterministic: by total weight on the plan day closed by the
   upgrade's slot group (for a shared non-plain group, the sum over all upgrades sharing
   that group version) descending; then `deployment_id`, `ecosystem`, `package` ascending
   (raw string order). Upgrades share a slot group when non-plain and same ecosystem,
   package and same version by ecosystem order, regardless of spelling.
5. **Yanks and freezes check order.** `/yanks`: token -> feed role -> body validation
   (`ecosystem` optional valid, package regex, version valid for the ecosystem, `day`
   integer >= 0; any failure `422 validation_failed`) -> valid `Idempotency-Key` -> stored
   repeat -> `stale_time` -> state: unreleased version (matched by same-version order)
   `409 unknown_release`, then already yanked `409 already_yanked`. Success `200` echoes
   the release's stored version spelling and the request day; it raises the highest
   accepted day. `/freezes`: token -> role (ops, or team calling for its own deployment;
   feed/scanner `403 forbidden`) -> body validation (`deployment_id` string matching the
   id regex, `from`/`until`/`day` integers >= 0 with `from >= day` and `until >= from`,
   no extra fields; else `422`) -> key -> repeat -> `stale_time` -> state: unknown
   deployment or another team's deployment to a team is `404 not_found`. Success `201`
   echoes `deployment_id`, `from`, `until`, `day`; raises the highest accepted day.
6. **Stage-1 export import.** Accept the exact frozen stage-1 export document
   format/checksum (`ledger`, `stage-1/store.py`), mapping every package to `plain`; all
   restored state, tokens, history, plans, exposures and stored idempotency responses
   behave as the exporting stage-1 service would have. Completed responses stored before
   the export are replayed exactly as stored (old shape, no retroactive fields). New reads
   after import carry `"ecosystem": "plain"`. Stage-2 exports use a versioned format that
   validates completely and atomically; tampered, truncated or unknown-format documents
   are `422 validation_failed` changing nothing. Stage-2 self-export/import round-trips.
7. **Dashboard states.** Only `summary-*` and `exposure-*` must be hidden before
   `dashboard-open` succeeds; the token input, open button and ecosystem select may be
   visible, and opening uses the selection currently in the select. `dashboard-refresh`
   re-reads summary and exposures using the token currently in `dashboard-token` and the
   current ecosystem selection (no query param for `""`). On any failed read (invalid or
   non-ops token), show `dashboard-error` with a message and hide/remove all `summary-*`
   and `exposure-*` elements and never display any fleet data; on a later successful read
   clear/hide the error. Row and summary testids must be emitted exactly as specified,
   including ids with `.`, `:`, `-`, `_`; row `-package` text is `<ecosystem> <package>`,
   `-version` is the stored exposure version text, `-due` is the decimal `fix_by`,
   `-state` is exactly `exploited` > `overdue` > `open`. Page is self-contained (inline
   or same-origin assets only) and needs no auth.
8. **Version edge readings.** Follow the ecosystem grammars exactly as written (and
   `world_2.py`): versions are ASCII strings of length <= 64, validated at the body step;
   wren identifiers are `[0-9A-Za-z-]+` (a lone `-` is a valid alphanumeric identifier),
   numeric-only pre-release identifiers must be numbers (no leading zero, <=9 digits),
   build identifiers have no numeric constraint and are ignored for equality/order; heron
   epoch `0!` equals no epoch, release numbers trailing zeros are equal (`2.0 == 2.0.0`),
   single suffix only; crane epoch colon only once, upstream starts with a digit, parts
   use `[0-9A-Za-z.+~]`, digit runs <=9 digits with leading zeros allowed, digit runs
   compare numerically (so `1.0-01 == 1.0-1`, absent revision equals `0`), `~` < end of
   run < letters (ASCII string order) < `.` < `+`. Plain stays as stage 1. Wrong ecosystem
   or invalid text is `422 validation_failed`.
9. **Freeze body.** `deployment_id` in the body is validated as an id string (invalid ->
   `422`); a valid-format unknown or foreign id is `404 not_found` after body, key and
   `stale_time`. Multiple and overlapping freezes are allowed; there is no freeze listing
   endpoint; freezes do not change a deployment's stored record, packages or
   `last_scan_day`.
10. **Ecosystem field presence.** Every response naming a package carries `ecosystem`
    beside `package`, including `"plain"`; ranges keep advisory ecosystem; scans echo the
    spelling sent; plans and yanks echo the stored release spelling for chosen/target
    versions; releases/advisories/ranges echo request text as published. Stage-1 import
    replay of previously completed responses is the only exception (they replay exactly
    as stored).
