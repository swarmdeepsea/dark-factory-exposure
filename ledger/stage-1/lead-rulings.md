# Lead rulings on stage-1 ambiguities

Recorded by @safwaanuddin/lead from the written stage-1 spec and the critic's ambiguity list
(`ledger/stage-1/critic.md`, 2026-12-20). These bind the builder's implementation, the
verifier's checks and the critic's review for stage 1.

1. **POST /tokens body and response.** Required fields: `token` (non-empty string), `day`
   (integer >= 0), and exactly one caller selector: either `role` with value `"feed"` or
   `"scanner"` (any other value, including `"ops"`, is `422 validation_failed`), or
   `team_id` (string matching the id regex; unknown team is `404 not_found`). Both `role`
   and `team_id`, neither, or any extra field is `422 validation_failed`. Success `200`:
   team -> `{"token": {"team_id": "<id>", "day": <day>}}`, role ->
   `{"token": {"role": "feed"|"scanner", "day": <day>}}`; never echo the token. State
   checks after `stale_time`: unknown team (`404 not_found`) first, then token already
   held or held before (`409 token_taken`). A new token that equals any id is also
   `token_taken` (see ruling 2).
2. **Reset validation.** Root keys exactly `teams`, `deployments`, `feed_token`,
   `scanner_token`, `ops_token`. Empty `teams` or `deployments` lists are valid. All ids
   (`team_id`, `deployment_id`) and all tokens (team tokens, feed, scanner, ops) must be
   non-empty strings and mutually unique across the whole reset body; any duplicate,
   empty, wrong type, extra field, invalid criticality/window or deployment whose
   `team_id` is not listed is `422 validation_failed`, changing nothing. Reset clears
   everything: teams, deployments, tokens, releases, advisories, scans, changes, plans,
   exposures, idempotency records, token history; highest accepted day becomes 0. Old
   tokens are `401 unauthenticated` after reset and the same strings may be used again.
   Reset ignores any `Authorization` header and returns `204` with an empty body.
3. **Token history and import.** Reset clears token history; export/import preserves the
   exporting service's token history (all tokens ever held since the last reset remain
   `token_taken`), highest accepted day, plans and idempotency records so the importing
   service behaves as the exporting one would have.
4. **Idempotency.** Applies to the 7 POST endpoints named in §12; ignored elsewhere
   (GET, `/_test/*`, `/health`). Header value must be a string of 1..200 characters
   (missing, empty or >200 is `422 validation_failed`), checked after auth, role and
   path-id checks and together with body validation, before repeated-key, `stale_time`
   and state checks. Requests failing token/role/path-id/body validation are not stored.
   Once those pass and the key is valid, the completed response (2xx or any later
   refusal such as `409 stale_time`, `already_*`, `unknown_release`, `token_taken`,
   `already_planned`) is stored under `(caller, key)` with the request path and the
   canonical JSON of the body (semantic equality: parsed JSON with sorted keys, so
   whitespace and key order do not matter; malformed bodies never reach this step).
   Repeating same caller + key + path + same canonical body returns the stored status
   and body and changes nothing. Same caller + key with different path or different
   canonical body is `409 idempotency_key_reuse` (after the repeat check, before
   `stale_time`). Keys are scoped to the caller identity (feed, scanner, ops, or team id)
   and survive token rotation; different callers never collide. A repeat is recognized
   before `stale_time`. Stored responses survive restart and export/import. Concurrent
   requests with the same caller+key execute once.
5. **GET /exposures query precedence.** Validate query syntax first (`limit` integer
   1..500 default 100; `after` exactly two valid ids joined by one `/`; malformed ->
   `422 validation_failed`), then `deployment_id` ownership/existence (`404 not_found`
   when unknown or another team's). When both are bad, `422` wins. Unknown extra query
   parameters are ignored. Sort order is raw string order on `deployment_id`, then
   `advisory_id`; `after` is a strict lexicographic comparison on that pair and the
   cursor pair need not exist. `has_more` is true exactly when another row follows the
   returned page.
6. **Exposure lifecycle on rescan.** A scan reporting a different still-vulnerable
   version for the same advisory updates `version` to the newly reported version and
   keeps `opened_day` and `fix_by`. After an exposure closes, a later scan that holds
   again opens a new exposure with the new opened day, new `fix_by`, and current
   version. Advisories published after a deployment's scan open exposures on the
   publication day; flagged advisories mark current and future exposures `exploited`.
7. **Plan ordering and policy.** Upgrades are returned in deterministic rank order
   (weight closed descending, then lower `deployment_id`, then lower package name).
   Any plan obeying §1 rules 3 and 4 is valid; the service's policy should beat or match
   §14's loss: for each `(deployment, package)` with open exposures on a windowed
   deployment that has a released newer closer, choose the released version newer than
   running that closes the greatest total open weight (tie: newest version), then take
   the top `slots` pairs by weight closed (ties: lower `deployment_id`, then package).
   Do not spend unused slots on upgrades that close no open exposure (they can increase
   future exposure risk and never reduce current loss).
8. **Miscellaneous.** `GET /health` needs no auth and ignores an Authorization header;
   its JSON body is unspecified (`{"status": "ok"}` is fine). Unknown paths/methods
   return a JSON `404 not_found` error envelope (never 5xx). Reset deployment order and
   scan request package order are not significant; responses list `packages` in raw
   package-name order. `POST /_test/reset`, `POST /_test/import`, `GET /_test/export`
   need no auth. Malformed path ids are treated as unknown -> `404 not_found`.
