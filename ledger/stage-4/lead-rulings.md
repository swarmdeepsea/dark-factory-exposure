# Lead rulings on stage-4 ambiguities

Recorded by @safwaanuddin/lead from the written stage-4 spec (with stage-1, stage-2 and
stage-3 requirements continuing to apply); earlier lead rulings remain in force where
stage 4 does not change them. These bind the builder, verifier and critic.

1. **A4-01 Legacy-import floors (stage-1, stage-2 and stage-3 documents).** Let `H` be the
   highest accepted day recorded in the imported document (the document's highest day;
   no accepted event can have a later day).
   - **Stage-3 document into stage-4:** `known` floor = `H` (`known` must satisfy
     `known >= H`, `known >= as_of`, `known <= highest accepted`, else `422`); scan floor
     = `H` (a scan with `day < H` is `409 stale_time` even if within 14 days of the
     highest accepted day and even if `H` itself was lower than highest accepted at
     import; the normal `day >= highest_accepted - 14` rule also applies, so a scan is
     accepted iff `day >= max(scan_floor, highest_accepted - 14)`). `as_of` has floor 0
     for a stage-3 document (its full history 0..H is restored), so any `as_of` in
     `0..highest accepted` is valid, and `known` (>= H) may exceed `as_of`.
   - **Stage-1 or stage-2 document into stage-4:** `as_of` floor = `H`, scan floor = `H`
     and `known` floor = `H` (all three persist as the highest accepted day advances).
   - **Stage-4 self export/import:** preserves any stored floors exactly. Native state
     after reset has `as_of`, `known` and scan floors 0. Reset clears all floors to 0.
     Floors are persisted in stage-4 exports. Validation order: `as_of` (422), then
     `known` (422), then query state (`deployment_id` 404); for scans, body validation
     (422) before the stale check (409).
2. **A4-02 Late-scan response body.** `POST /deployments/{id}/scans` returns the
   deployment record as of now, identical in shape and values to
   `GET /deployments/{id}` without `as_of` after accepting the scan: current
   criticality/windows, `packages` from the chronologically latest scan by
   `(day, acceptance order)` up to now, and `last_scan_day` = highest `day` among the
   deployment's scans. A late scan whose day is below the deployment's existing highest
   scan day therefore leaves the response's `packages` and `last_scan_day` as the later
   scan's values (while still rebuilding the exposure timeline for the days it covers).
3. **A4-03 Error priority.** All requests follow §4 order: token, role, path ids
   (`404 not_found`), body (`422`), idempotency key (`422`), repeated key, `stale_time`
   (`409`), then state. For non-scan requests `stale_time` is `day < highest accepted`;
   for scans it is the stage-4 late-scan rule. `withdrawn` is a state check, so a
   withdrawn advisory with a stale day answers `409 stale_time`. On
   `POST /advisories/{id}/exploited` state checks after `stale_time` are, in order:
   `409 withdrawn`, then `409 already_exploited`, then `409 before_publication`
   (`since < published_day`).
4. **A4-04 `known` prefix boundary.** For `known = K`, the view is built from the prefix
   of accepted (200/201) requests strictly before the first accepted request whose
   request `day` is greater than `K` (that request and every later one are excluded);
   refused requests are not in the log and do not cut. Any accepted 200/201 request with
   `day > K` cuts, whatever its endpoint (including plans, tokens, yanks, freezes,
   changes). Requests with `day <= K` accepted before that cut are included even if late
   scans or same-day requests. When `K` equals the highest accepted day, every accepted
   request so far is included. For stage-4 self-import the restored request log keeps its
   acceptance order; for legacy imports the imported history precedes post-import
   requests and `known` floor applies.
5. **A4-05 `known` on deployments and unknown query parameters.** `GET /deployments/{id}`
   takes only `as_of`; a `known` or other unknown query parameter there is ignored (as
   unknown query parameters are elsewhere). Repeated `as_of` there is `422`.
6. **A4-06 Acceptance open-exposure check.** `POST /acceptances` checks that the
   deployment currently has an open exposure to the advisory using the current
   end-of-timeline state (all accepted requests so far; the acceptance itself does not
   alter exposure holding). This holds when the acceptance's `day` is greater than the
   current highest accepted day, and the 201 then raises the highest accepted day to its
   `day`. State order after `stale_time`: unknown or foreign deployment `404 not_found`,
   then no current open exposure to that advisory (unknown, withdrawn, closed, wrong
   pair) `409 not_exposed`.
7. **A4-07 Reopened exposures and acceptances.** Acceptances are keyed by
   `(deployment_id, advisory_id)` with inclusive day interval `[from, until]`
   (`from` = acceptance request `day`). Any exposure episode of that pair on a covered
   day is accepted (including a reopened episode within the interval); acceptances do
   not need to predate the episode's opening as long as `from <= day <= until`.
8. **A4-08 Plans and plan-day acceptance.** An exposure is excluded from the stage-4
   starting-policy ranking list and from rule 4, and its weight is 0 / not overdue,
   exactly when an acceptance of its pair covers the plan day (`from <= plan day <=
   until`). Expired acceptances (`until < plan day`) do not cover; future ones
   (`from > plan day`) do not. Ranking weight, `fix_by`, overdue, exploited, severity
   and criticality are evaluated on the plan day (with the advisory's severity on that
   day and exploit `since`/day <= plan day). A plan is stored as sent and later
   acceptances do not change the stored plan response.
9. **A4-09 `known > as_of` severity.** In a `known` view (and any `as_of` read), `fix_by`
   and weights for day `as_of` use the advisory's severity on day `as_of` within the
   known prefix (last amendment in the prefix with amendment day <= `as_of`), never the
   severity at `known`. More generally every day-indexed value is evaluated as of
   `as_of` from the prefix's state.
10. **A4-10 New record fields.** Stage-4 advisory records (create, GET, amendment,
    withdrawal, exploited responses and stage-4 exports) always carry `amended_day` and
    `withdrawn_day` (null when none), including advisories imported from legacy
    documents. Every stage-4 exposure record (current, `as_of`, `known`, stage-4 exports)
    always carries `accepted_until` (null when no acceptance covers the day read).
    Stored idempotency responses imported from legacy documents keep their old shape.
11. **A4-11 Re-flagging an exploited advisory.** A flag (with or without `since`) on an
    already exploited, non-withdrawn advisory is `409 already_exploited` and leaves
    `exploited_day` unchanged.
12. **A4-12 Legacy replay vs new shapes.** After a legacy import only stored completed
    POST responses replay exactly as stored (old shape); new GET/list responses and new
    POSTs use stage-4 shapes/fields (`accepted_until`, `amended_day`, `withdrawn_day`),
    and stored old responses are re-exported untouched.
13. **Moment ordering and late scans.** All exposure-episode computation orders events
    by `(request day, acceptance order)`, as world_4 does: scans use their own `day` and
    acceptance sequence; advisory publication, amendments and withdrawals use their day
    and the sequence of the request that created them. A late scan accepted later on the
    same day sorts after earlier same-day events; a late scan sees events with smaller
    `(day, seq)` and nothing later. Exposure `version`/`via` at day read are the last
    moment on or before that day; `opened_day` is the day of the episode's first moment;
    episodes closed during day `d` are not open at end of day `d`, and reopening creates
    a new episode. Current running packages come from the latest scan by `(day,
    acceptance order)`; `last_scan_day` is the highest scan day. Scan acceptance:
    `409 stale_time` when `day < max(scan_floor, highest_accepted - 14)`; a scan with
    `day > highest_accepted` is accepted and raises the highest accepted day.
14. **Accepted-risk validation/response.** `POST /acceptances` body has exactly
    `deployment_id`, `advisory_id`, `until`, `day`; ids must match the id regex and be
    strings, `day` and `until` integers >= 0 with `until >= day` (else `422`). Success
    `201 {"acceptance": {"deployment_id", "advisory_id", "from": day, "until": until}}`
    (no token/extra fields; `from` is the request day). Acceptances raise the highest
    accepted day on 201 only, require an `Idempotency-Key`, and follow §12 replay/reuse
    rules and caller scoping. `accepted_until` is the maximum `until` of acceptances for
    the pair covering the day read (prefix-filtered for `known`), else null; accepted
    exposures are not overdue, weigh 0 (still counted in `open_exposures` and
    `exploited_open`), and rule 4 does not count them on an accepted plan day.
15. **Amendments/withdrawals details.** Amendments body has `day` plus at least one of
    `ranges`/`severity` (no other fields); ranges replace the old list, severity replaces
    the old value, the omitted field is unchanged; `amended_day` is the day of the last
    amendment; withdrawal body has `day` only and preserves current ranges/severity and
    `amended_day`/`exploited_day`, setting `withdrawn_day`. Withdrawn advisories expose
    nothing from the withdrawal moment on and never reopen. Exploit `since` changes
    `exploited_day` to `since` and weights/exploited flags for day reads `>= since`;
    the flag raises the highest accepted day to the flag's `day`.
