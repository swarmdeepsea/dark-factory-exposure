"""Request routing, check ordering and mutations for Exposure stage 2."""
from __future__ import annotations

import json
from urllib.parse import parse_qs, unquote

from dashboard import DASHBOARD_HTML
from state import State
from store import Store, build_export_document, canonical_json, parse_export_document
from validation import (
    ApiError,
    is_str,
    validate_acceptance,
    validate_advisory,
    validate_amendment,
    validate_after,
    validate_as_of,
    validate_change,
    validate_ecosystem_query,
    validate_exploited,
    validate_freeze,
    validate_known,
    validate_limit,
    validate_plan,
    validate_release,
    validate_reset,
    validate_scan,
    validate_tokens,
    validate_withdrawal,
    validate_yank,
    validation_error,
)
from versions import order_key


class HtmlResponse:
    """A raw HTML response body."""

    __slots__ = ("text",)

    def __init__(self, text: str):
        self.text = text


PUBLIC_ROUTES = {"health", "export", "reset", "import", "dashboard"}

IDEM_VALIDATORS = {
    "tokens": validate_tokens,
    "releases": validate_release,
    "advisories_create": validate_advisory,
    "advisory_exploited": validate_exploited,
    "scan": validate_scan,
    "change": validate_change,
    "plans_create": validate_plan,
    "yanks": validate_yank,
    "freezes": validate_freeze,
}

PERMISSIONS = {
    "tokens": {"ops"},
    "releases": {"feed"},
    "advisories_create": {"feed"},
    "advisory_exploited": {"feed"},
    "advisory_amend": {"feed"},
    "advisory_withdraw": {"feed"},
    "acceptances_create": {"ops", "team"},
    "advisory_get": {"ops"},
    "scan": {"scanner"},
    "change": {"ops"},
    "plans_create": {"ops"},
    "yanks": {"feed"},
    "freezes": {"ops", "team"},
    "deployment_get": {"ops", "team"},
    "exposures_list": {"ops", "team"},
    "summary": {"ops"},
}


def match_route(method: str, path: str):
    """Return (route, params) for a path, or (None, {}) for unknown routes."""
    parts = [unquote(segment) for segment in path.split("/")[1:]]
    if method == "GET":
        if path == "/health":
            return "health", {}
        if path == "/dashboard":
            return "dashboard", {}
        if path == "/_test/export":
            return "export", {}
        if path == "/exposures":
            return "exposures_list", {}
        if path == "/summary":
            return "summary", {}
        if len(parts) == 2 and parts[0] == "advisories":
            return "advisory_get", {"advisory_id": parts[1]}
        if len(parts) == 2 and parts[0] == "deployments":
            return "deployment_get", {"deployment_id": parts[1]}
    elif method == "POST":
        if path == "/_test/reset":
            return "reset", {}
        if path == "/_test/import":
            return "import", {}
        if path == "/tokens":
            return "tokens", {}
        if path == "/releases":
            return "releases", {}
        if path == "/advisories":
            return "advisories_create", {}
        if path == "/plans":
            return "plans_create", {}
        if path == "/yanks":
            return "yanks", {}
        if path == "/freezes":
            return "freezes", {}
        if path == "/acceptances":
            return "acceptances_create", {}
        if len(parts) == 3 and parts[0] == "advisories" and parts[2] == "exploited":
            return "advisory_exploited", {"advisory_id": parts[1]}
        if len(parts) == 3 and parts[0] == "advisories" and parts[2] == "amendments":
            return "advisory_amend", {"advisory_id": parts[1]}
        if len(parts) == 3 and parts[0] == "advisories" and parts[2] == "withdrawal":
            return "advisory_withdraw", {"advisory_id": parts[1]}
        if len(parts) == 3 and parts[0] == "deployments" and parts[2] == "scans":
            return "scan", {"deployment_id": parts[1]}
        if len(parts) == 3 and parts[0] == "deployments" and parts[2] == "changes":
            return "change", {"deployment_id": parts[1]}
    return None, {}


def parse_json_body(raw: bytes | None) -> dict:
    if raw is None:
        raise validation_error("request body is required")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise validation_error("request body must be UTF-8") from None
    if not text.strip():
        raise validation_error("request body is required")

    def reject_constant(_value):
        raise ValueError("non-finite number")

    try:
        parsed = json.loads(text, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise validation_error("malformed JSON body") from None
    if not isinstance(parsed, dict):
        raise validation_error("request body must be a JSON object")
    return parsed


def caller_kind(caller: str) -> str:
    return "team" if caller.startswith("team:") else caller


def error_body(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


def authenticate(state: State, headers) -> str:
    values = headers.get_all("Authorization")
    if not values:
        raise ApiError(401, "unauthenticated", "missing token")
    value = values[0]
    if not is_str(value):
        raise ApiError(401, "unauthenticated", "bad authorization header")
    parts = value.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or parts[1] == "":
        raise ApiError(401, "unauthenticated", "bad authorization header")
    token = parts[1]
    caller = state.active_tokens.get(token)
    if caller is None:
        raise ApiError(401, "unauthenticated", "unknown token")
    return caller


class Service:
    """Handles one request against a Store. Caller must hold store.lock."""

    def handle(self, store: Store, method: str, path: str, query_string: str,
               headers, raw_body: bytes | None):
        route, params = match_route(method, path)
        if route is None:
            raise ApiError(404, "not_found", "unknown route")
        if route == "health":
            return 200, {"status": "ok"}, 0
        if route == "dashboard":
            return 200, HtmlResponse(DASHBOARD_HTML), 0
        if route == "export":
            document = build_export_document(store.state)
            return 200, document, store.latest_seq
        if route == "reset":
            parsed = parse_json_body(raw_body)
            body = validate_reset(parsed)
            new_state = State()
            new_state._apply({"t": "reset", "body": body})  # pylint: disable=protected-access
            store.install_snapshot(new_state)
            return 204, None, 0
        if route == "import":
            parsed = parse_json_body(raw_body)
            new_state = parse_export_document(parsed)
            store.install_snapshot(new_state)
            return 204, None, 0

        state = store.state
        caller = authenticate(state, headers)
        if caller_kind(caller) not in PERMISSIONS.get(route, set()):
            raise ApiError(403, "forbidden", "caller may not make this request")

        # ids in the path (before body validation)
        if route in ("advisory_get", "advisory_exploited", "advisory_amend",
                     "advisory_withdraw"):
            if params["advisory_id"] not in state.advisories:
                raise ApiError(404, "not_found", "unknown advisory")
        if route in ("deployment_get", "scan", "change"):
            dep = state.deployments.get(params["deployment_id"])
            if dep is None or (caller.startswith("team:") and dep["team_id"] != caller[5:]):
                raise ApiError(404, "not_found", "unknown deployment")

        if route == "deployment_get":
            query = parse_qs(query_string, keep_blank_values=True)
            as_of = self._as_of(state, self._single_query(query, "as_of"))
            return 200, {"deployment": state.deployment_public(
                params["deployment_id"], as_of)}, store.latest_seq
        if route == "advisory_get":
            return 200, {"advisory": state.advisory_public(params["advisory_id"])}, \
                store.latest_seq
        if route == "summary":
            query = parse_qs(query_string, keep_blank_values=True)
            as_of = self._as_of(state, self._single_query(query, "as_of"))
            known = self._known(state, as_of, self._single_query(query, "known"))
            return 200, state.summary(as_of, known), store.latest_seq
        if route == "exposures_list":
            body = self._list_exposures(store, state, caller, query_string)
            return 200, body, store.latest_seq

        if route not in IDEM_VALIDATORS and route not in (
                "advisory_amend", "advisory_withdraw", "acceptances_create"):
            raise ApiError(404, "not_found", "unknown route")
        parsed = parse_json_body(raw_body)
        if route == "advisory_amend":
            ecosystem = state.advisories[params["advisory_id"]]["ecosystem"]
            validated = validate_amendment(parsed, ecosystem)
        elif route == "advisory_withdraw":
            validated = validate_withdrawal(parsed)
        elif route == "acceptances_create":
            validated = validate_acceptance(parsed)
        else:
            validated = IDEM_VALIDATORS[route](parsed)

        key_values = headers.get_all("Idempotency-Key")
        if not key_values or len(key_values) != 1:
            raise validation_error("Idempotency-Key header is required")
        key = key_values[0]
        if not is_str(key) or not (1 <= len(key) <= 200):
            raise validation_error("Idempotency-Key must be 1 to 200 characters")
        canonical = canonical_json(parsed)

        slot = (caller, key)
        record = state.idem.get(slot)
        if record is not None:
            if record["path"] == path and record["body"] == canonical:
                needed = state.idem_seq.get(slot, 0)
                return record["status"], record["response"], needed
            raise ApiError(409, "idempotency_key_reuse",
                           "idempotency key was used with a different request")

        day = validated["day"]
        if route == "scan":
            minimum_day = state.scan_floor
            recent = state.highest_day - 14
            if recent > minimum_day:
                minimum_day = recent
            stale = day < minimum_day
        else:
            stale = day < state.highest_day
        if stale:
            return self._refuse(store, state, caller, key, path, canonical, 409,
                                "stale_time", "day is older than the highest accepted day")

        if route == "tokens":
            target = validated["target"]
            token = validated["token"]
            if "team_id" in target and target["team_id"] not in state.teams:
                return self._refuse(store, state, caller, key, path, canonical, 404,
                                    "not_found", "unknown team")
            if state.token_unavailable(token):
                return self._refuse(store, state, caller, key, path, canonical, 409,
                                    "token_taken", "token is already taken")
            if "role" in target:
                response = {"token": {"role": target["role"], "day": day}}
            else:
                response = {"token": {"team_id": target["team_id"], "day": day}}
            event = {"t": "token", "target": target, "token": token, "day": day}
            return self._succeed(store, state, caller, key, path, canonical, 200,
                                 response, event)

        if route == "releases":
            ecosystem, package, version = (validated["ecosystem"], validated["package"],
                                           validated["version"])
            version_key = order_key(ecosystem, version)
            if version_key in state.releases.get((ecosystem, package), {}):
                return self._refuse(store, state, caller, key, path, canonical, 409,
                                    "already_released", "release already exists")
            release = {"ecosystem": ecosystem, "package": package,
                       "version": version, "day": day,
                       "requires": validated["requires"]}
            response = {"release": release}
            event = {"t": "release", "release": release}
            return self._succeed(store, state, caller, key, path, canonical, 201,
                                 response, event)

        if route == "advisories_create":
            advisory_id = validated["advisory_id"]
            if advisory_id in state.advisories:
                return self._refuse(store, state, caller, key, path, canonical, 409,
                                    "already_exists", "advisory already exists")
            public = {
                "advisory_id": advisory_id,
                "ecosystem": validated["ecosystem"],
                "package": validated["package"],
                "ranges": validated["ranges"],
                "severity": validated["severity"],
                "likelihood": validated["likelihood"],
                "published_day": day,
                "exploited_day": None,
                "amended_day": None,
                "withdrawn_day": None,
            }
            response = {"advisory": public}
            event = {"t": "advisory", "advisory": public}
            return self._succeed(store, state, caller, key, path, canonical, 201,
                                 response, event)

        if route == "advisory_amend":
            advisory_id = params["advisory_id"]
            adv = state.advisories[advisory_id]
            if adv["withdrawn_day"] is not None:
                return self._refuse(store, state, caller, key, path, canonical, 409,
                                    "withdrawn", "advisory is withdrawn")
            changes = {"amended_day": day}
            if "ranges" in validated:
                changes["ranges"] = validated["ranges"]
            if "severity" in validated:
                changes["severity"] = validated["severity"]
            response = {"advisory": state.advisory_projection(advisory_id, changes)}
            event = {"t": "amendment", "advisory_id": advisory_id, "day": day}
            if "ranges" in validated:
                event["ranges"] = validated["ranges"]
            if "severity" in validated:
                event["severity"] = validated["severity"]
            return self._succeed(store, state, caller, key, path, canonical, 200,
                                 response, event)

        if route == "advisory_withdraw":
            advisory_id = params["advisory_id"]
            adv = state.advisories[advisory_id]
            if adv["withdrawn_day"] is not None:
                return self._refuse(store, state, caller, key, path, canonical, 409,
                                    "withdrawn", "advisory is withdrawn")
            response = {"advisory": state.advisory_projection(
                advisory_id, {"withdrawn_day": day})}
            event = {"t": "withdrawal", "advisory_id": advisory_id, "day": day}
            return self._succeed(store, state, caller, key, path, canonical, 200,
                                 response, event)

        if route == "advisory_exploited":
            advisory_id = params["advisory_id"]
            adv = state.advisories[advisory_id]
            if adv["withdrawn_day"] is not None:
                return self._refuse(store, state, caller, key, path, canonical, 409,
                                    "withdrawn", "advisory is withdrawn")
            if adv["exploited_day"] is not None:
                return self._refuse(store, state, caller, key, path, canonical, 409,
                                    "already_exploited", "advisory is already flagged")
            effective = validated.get("since", day)
            if effective < adv["published_day"]:
                return self._refuse(store, state, caller, key, path, canonical, 409,
                                    "before_publication",
                                    "exploitation cannot predate publication")
            response = {"advisory": state.advisory_projection(
                advisory_id, {"exploited_day": effective})}
            event = {"t": "exploited", "advisory_id": advisory_id, "day": day,
                     "since": effective}
            return self._succeed(store, state, caller, key, path, canonical, 200,
                                 response, event)

        if route == "acceptances_create":
            deployment_id = validated["deployment_id"]
            advisory_id = validated["advisory_id"]
            dep = state.deployments.get(deployment_id)
            if dep is None or (caller.startswith("team:") and dep["team_id"] != caller[5:]):
                return self._refuse(store, state, caller, key, path, canonical, 404,
                                    "not_found", "unknown deployment")
            if not state.has_open_exposure(deployment_id, advisory_id, day):
                return self._refuse(store, state, caller, key, path, canonical, 409,
                                    "not_exposed", "deployment has no open exposure")
            acceptance = {"deployment_id": deployment_id, "advisory_id": advisory_id,
                          "from": day, "until": validated["until"]}
            response = {"acceptance": acceptance}
            event = {"t": "acceptance", "acceptance": {
                "deployment_id": deployment_id, "advisory_id": advisory_id,
                "day": day, "until": validated["until"]}}
            return self._succeed(store, state, caller, key, path, canonical, 201,
                                 response, event)

        if route == "scan":
            deployment_id = params["deployment_id"]
            for item in validated["packages"]:
                version_key = order_key(item["ecosystem"], item["version"])
                if version_key not in state.releases.get((item["ecosystem"], item["package"]), {}):
                    return self._refuse(store, state, caller, key, path, canonical, 409,
                                        "unknown_release",
                                        "a scanned package version has not been released")
            dep = state.deployments[deployment_id]
            previous_last = dep["last_scan_day"]
            latest_new = previous_last is None or day >= previous_last
            if latest_new:
                response_packages = validated["packages"]
            else:
                existing = state.scans.get(deployment_id, ())
                latest = max(existing, key=lambda entry: (entry[0], entry[1])) \
                    if existing else None
                packages_dict = latest[2] if latest is not None else {}
                response_packages = [
                    {"ecosystem": ecosystem, "package": package,
                     "version": packages_dict[(ecosystem, package)]}
                    for ecosystem, package in sorted(packages_dict)]
            last_scan_day = day if previous_last is None else max(previous_last, day)
            projected = {
                "deployment_id": deployment_id,
                "team_id": dep["team_id"],
                "criticality": dep["criticality"],
                "windows": list(dep["windows"]),
                "packages": response_packages,
                "last_scan_day": last_scan_day,
            }
            response = {"deployment": projected}
            event = {"t": "scan", "deployment_id": deployment_id, "day": day,
                     "packages": validated["packages"]}
            return self._succeed(store, state, caller, key, path, canonical, 200,
                                 response, event)

        if route == "change":
            deployment_id = params["deployment_id"]
            dep = state.deployments[deployment_id]
            projected = {
                "deployment_id": deployment_id,
                "team_id": dep["team_id"],
                "criticality": validated.get("criticality", dep["criticality"]),
                "windows": list(validated.get("windows", dep["windows"])),
                "packages": [
                    {"ecosystem": ecosystem, "package": package,
                     "version": dep["packages"][(ecosystem, package)]}
                    for ecosystem, package in sorted(dep["packages"])
                ],
                "last_scan_day": dep["last_scan_day"],
            }
            response = {"deployment": projected}
            event = {"t": "change", "deployment_id": deployment_id, "day": day}
            if "criticality" in validated:
                event["criticality"] = validated["criticality"]
            if "windows" in validated:
                event["windows"] = list(validated["windows"])
            return self._succeed(store, state, caller, key, path, canonical, 200,
                                 response, event)

        if route == "yanks":
            ecosystem, package, version = (validated["ecosystem"], validated["package"],
                                           validated["version"])
            version_key = order_key(ecosystem, version)
            record = state.releases.get((ecosystem, package), {}).get(version_key)
            if record is None:
                return self._refuse(store, state, caller, key, path, canonical, 409,
                                    "unknown_release", "release has not been released")
            if record["yanked"]:
                return self._refuse(store, state, caller, key, path, canonical, 409,
                                    "already_yanked", "release is already yanked")
            yank = {"ecosystem": ecosystem, "package": package,
                    "version": record["version"], "day": day}
            response = {"yank": yank}
            event = {"t": "yank", "yank": yank}
            return self._succeed(store, state, caller, key, path, canonical, 200,
                                 response, event)

        if route == "freezes":
            deployment_id = validated["deployment_id"]
            dep = state.deployments.get(deployment_id)
            if dep is None or (caller.startswith("team:") and dep["team_id"] != caller[5:]):
                return self._refuse(store, state, caller, key, path, canonical, 404,
                                    "not_found", "unknown deployment")
            freeze = {"deployment_id": deployment_id, "from": validated["from"],
                      "until": validated["until"], "day": day}
            response = {"freeze": freeze}
            event = {"t": "freeze", "freeze": freeze}
            return self._succeed(store, state, caller, key, path, canonical, 201,
                                 response, event)

        if route == "plans_create":
            if day in state.plans:
                return self._refuse(store, state, caller, key, path, canonical, 409,
                                    "already_planned", "this day already has a plan")
            upgrades = state.compute_plan(day, validated["slots"])
            plan = {"day": day, "slots": validated["slots"], "upgrades": upgrades}
            response = {"plan": plan}
            event = {"t": "plan", "plan": plan}
            return self._succeed(store, state, caller, key, path, canonical, 201,
                                 response, event)

        raise ApiError(404, "not_found", "unknown route")

    # ---- helpers -------------------------------------------------------------------

    @staticmethod
    def _succeed(store, state, caller, key, path, canonical, status, response, event):
        event["idem"] = {
            "caller": caller, "key": key, "path": path, "body": canonical,
            "status": status, "response": response,
        }
        state._apply(event)  # pylint: disable=protected-access
        seq = store.record(event)
        state.idem_seq[(caller, key)] = seq
        return status, response, seq

    @staticmethod
    def _refuse(store, state, caller, key, path, canonical, status, code, message):
        response = error_body(code, message)
        event = {"t": "refusal", "idem": {
            "caller": caller, "key": key, "path": path, "body": canonical,
            "status": status, "response": response,
        }}
        state._apply(event)  # pylint: disable=protected-access
        seq = store.record(event)
        state.idem_seq[(caller, key)] = seq
        return status, response, seq

    @staticmethod
    def _single_query(query: dict, name: str):
        values = query.get(name)
        if values is None:
            return None
        if len(values) != 1:
            raise validation_error(f"{name} must appear once")
        return values[0]

    @staticmethod
    def _as_of(state: State, raw):
        as_of = validate_as_of(raw)
        if as_of is None:
            return None
        if as_of > state.highest_day or as_of < state.history_floor:
            raise validation_error("as_of must be a day from 0 to the highest accepted day")
        return as_of

    @staticmethod
    def _known(state: State, as_of, raw):
        if raw is None:
            return None
        known = validate_known(raw)
        if as_of is None:
            raise validation_error("known requires as_of")
        if known < as_of or known > state.highest_day or known < state.known_floor:
            raise validation_error("known must be a day from as_of to the highest accepted day")
        return known

    def _list_exposures(self, store, state, caller, query_string) -> dict:
        query = parse_qs(query_string, keep_blank_values=True)
        limit = validate_limit(self._single_query(query, "limit"))
        after = validate_after(self._single_query(query, "after"))
        as_of = self._as_of(state, self._single_query(query, "as_of"))
        known = self._known(state, as_of, self._single_query(query, "known"))
        ecosystem_filter = validate_ecosystem_query(
            self._single_query(query, "ecosystem"))
        deployment_raw = self._single_query(query, "deployment_id")
        kind = caller_kind(caller)
        team_id = caller[5:] if kind == "team" else None
        if deployment_raw is not None:
            dep = state.deployments.get(deployment_raw)
            if dep is None or (kind == "team" and dep["team_id"] != team_id):
                raise ApiError(404, "not_found", "unknown deployment")
            dep_ids = {deployment_raw}
        elif kind == "ops":
            dep_ids = set(state.deployments)
        else:
            dep_ids = {dep_id for dep_id, dep in state.deployments.items()
                       if dep["team_id"] == team_id}
        source, read_day = state.resolve_read(as_of, known)
        after_key = after if after is not None else None
        page = []
        has_more = False
        for dep_id in sorted(dep_ids):
            if after_key is not None and dep_id < after_key[0]:
                continue
            for row in source.rows_for_dep_at(dep_id, read_day):
                if ecosystem_filter is not None and row["ecosystem"] != ecosystem_filter:
                    continue
                if after_key is not None and (dep_id, row["advisory_id"]) <= after_key:
                    continue
                if len(page) >= limit:
                    has_more = True
                    break
                page.append(state.public_exposure(row))
            if has_more:
                break
        return {"exposures": page, "has_more": has_more}
