# Lead rulings on stage-3 ambiguities

Recorded by @safwaanuddin/lead from the written stage-3 spec (with stage-1 and stage-2
requirements continuing to apply); stage-1 and stage-2 lead rulings remain in force where
stage 3 does not change them. These bind the builder, verifier and critic.

1. **Stage-3 starting policy (reference/baseline).** Build the ranked list as in stage-2:
   open exposures on deployments whose windows include the plan day and that are not
   frozen that day, where some released, non-yanked version newer than running closes the
   exposure; rank by weight on the plan day descending, then lower `deployment_id`, then
   lower `advisory_id`.
   - Walk the list. Skip an exposure whose `(deployment, package)` already has an upgrade
     in the plan. Otherwise find released, non-yanked versions newer than running in
     ascending ecosystem order; take the oldest that closes the exposure and for which
     adding that single upgrade to the plan keeps plan+upgrade valid under rule 3
     (requirements satisfied for that deployment, shared-slot cost <= `slots`, at most one
     per pair, windowed and non-frozen). If one qualifies, add it and restart the walk
     from the top of the list. If none qualifies, pass over the exposure and continue.
     The walk may add zero-cost members to an existing shared group even when cost already
     equals `slots` (allowed by rule 3).
   - When a complete pass adds nothing, take the first exposure on the list (ranked
     order) whose pair is not already in the plan and for which there exists a set S of
     upgrades of its deployment that rule 3 allows to be added to the plan together
     (each upgrade a released non-yanked newer version of a package the deployment runs,
     at most one per package, union plan+S satisfies rule 3 requirements for that
     deployment, shared-slot cost of plan+S <= `slots`) and that, carried out together
     with the plan, closes that exposure. Add a minimum-cardinality such set; tie-break
     among equal-size sets by the lexicographically smallest sorted tuple of
     `(package, version-by-ecosystem-order)`, preferring the oldest version for a package.
     Restart the walk. Stop when no exposure on the list is closable by a single upgrade
     or an allowed set.
2. **Query validation order.** On `GET /exposures`, validate query syntax in the order
   `limit`, `after`, `as_of`, `ecosystem` (any failure `422 validation_failed`), then the
   `deployment_id` ownership/existence check (`404 not_found`). `as_of` must be a base-10
   integer string with no sign or whitespace, value between the `as_of` floor (ruling 3)
   and the highest accepted day inclusive; empty, malformed, negative, non-integer,
   repeated, or out of range is `422`. On `GET /summary`, validate `as_of` the same way.
   On `GET /deployments/{deployment_id}`: token, role, path id (unknown or another team's
   to a team is `404`), then `as_of` validation (`422`); repeated `as_of` is `422`; unknown
   extra query parameters are ignored.
3. **Legacy-import `as_of` floor.** Importing a stage-1 or stage-2 export sets the `as_of`
   floor to the highest accepted day recorded in that document (the end-of-day baseline of
   the imported state). The floor persists as later days are accepted; `as_of` below the
   floor is always `422 validation_failed`, including after advancing days. Native state
   (after reset, or a stage-3 export of native state) has floor 0. Stage-3 exports store
   the floor and stage-3 imports restore it; reset clears it to 0. `as_of == floor` on a
   legacy import returns the imported state as of that day; `as_of > floor` replays events
   recorded after the import up to that day.
4. **Requirement validation and echo.** `requires` is optional on `POST /releases`; when
   present it must be a list of 0 to 10 objects (null or other types are `422`). Each
   requirement object has exactly keys `package` and `range`; `package` must match the
   package regex, differ from the release's own package, and appear at most once in the
   list; requirements are always in the release's ecosystem and never carry `ecosystem`.
   `range` must be an object with exactly keys `introduced` and `fixed` (both required;
   either or both may be null), each non-null bound a valid version of the release's
   ecosystem of at most 64 characters, and when both are versions `introduced` must be
   older than `fixed` in that ecosystem's order. The response and export always show
   `requires` in request order with the exact published text (`[]` when omitted). A
   duplicate release (`already_released`) ignores any new `requires`.
5. **Rule 3 requirements semantics.** For each deployment, evaluate its upgrades carried
   out together: let `moved` be the set of packages upgraded for that deployment, and use
   each moved package's new release requirements and each unmoved running package's
   running release requirements. A requirement (holder -> required package, range) must
   hold (the deployment runs the required package at a version inside the range) whenever
   the holder is in `moved` or the required package is in `moved`; requirements where
   neither holder nor required package is in `moved` need not hold. A requirement to a
   package the deployment does not run fails whenever it is checked. Requirement checks
   are per deployment; shared slot groups do not couple requirement checks across
   deployments.
6. **Rule 4 closure sets.** Rule 4 applies only when the plan's slot cost is `< slots`; at
   `cost == slots` it is vacuously satisfied. When `cost < slots`, the plan is invalid if
   any open exposure (at plan time) on a windowed, non-frozen deployment whose
   `(deployment, package)` is not already upgraded in the plan can be closed by some
   non-empty set S of upgrades of that deployment allowed by rule 3 to be added to the
   plan together: each is a released, non-yanked version newer than the running version,
   at most one per package, packages the deployment runs, union plan+S satisfies rule 3
   requirements, shared-slot cost of plan+S <= `slots`, and after plan+S the exposure's
   package runs a version outside all ranges of the advisory. S may include multiple
   packages (to repair requirements); existing plan upgrades of that deployment must
   remain valid in the union. Zero-weight closable exposures count.
7. **`via` computation.** For each deployment, edges go from each running package (using
   the release of its running version matched by same-version equality) to every
   requirement's package that the deployment also runs, regardless of whether the
   requirement holds. Top-level packages are running packages with no incoming edge from
   another running package. For each top-level package, traverse edges (including itself)
   and add its package name (without ecosystem) to the `via` set of every reachable
   running package. `via` is the sorted list of those names in raw string order, deduped;
   it is `[]` when no top-level package reaches the package. Every current and historical
   exposure carries `via`, and it is recomputed when scans change what a deployment runs.
   Exposures with `via: []` are still listed.
8. **Plan upgrade ordering (extended).** Keep stage-2 ruling 4: each upgrade's sort weight
   is the total weight on the plan day of the open exposures newly closed by the plan's
   slot group (for a shared non-plain group, summed over all upgrades sharing that group
   version, including requirement-only companion upgrades in that group; requirement-only
   upgrades whose group closes nothing have weight 0). Sort upgrades by that weight
   descending, then `deployment_id`, `ecosystem`, `package` ascending (raw string order).
9. **Stage-2/stage-1 import responses and shapes.** Stored idempotency responses replay
   exactly as stored (old shape, no retrofitted `via` or `requires`). New reads after
   import carry stage-3 shapes: exposures include `via` computed from the imported running
   state (imported releases require nothing, so a top-level package's `via` includes its
   own name), and stage-3 exports show `requires: []` on imported releases.
10. **Miscellaneous.** Plans do not change what runs until the scanner reports a scan
    (`§1` rule 1); `as_of` reflects scans, changes, releases, advisories, exploit flags,
    yanks, freezes, tokens and plans only through the state each request changed at its
    `day`. Reset clears all history, the `as_of` floor, yanks, freezes, idempotency
    records and token history. Stage-3 export/import must carry the full event history
    (for `as_of`) plus all stage-1/2 state, and accept stage-1 and stage-2 export formats
    as above.
