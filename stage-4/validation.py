"""Validation helpers for the Exposure stage-2 HTTP API.

Stage-1 validation plus ecosystems, per-ecosystem version grammars, yanks and
freezes. Every validator raises ApiError(422, "validation_failed", ...) on bad input.
"""
from __future__ import annotations

import re

from versions import ECOSYSTEM_SET, order_key

PACKAGE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


class ApiError(Exception):
    """An error with an HTTP status and a stable error code."""

    def __init__(self, status: int, code: str, message: str = ""):
        super().__init__(message or code)
        self.status = status
        self.code = code
        self.message = message or code

    def body(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


def validation_error(message: str) -> ApiError:
    return ApiError(422, "validation_failed", message)


def is_int(value) -> bool:
    return type(value) is int


def is_str(value) -> bool:
    return type(value) is str


def require_version(ecosystem: str, value, field: str = "version") -> str:
    if not is_str(value):
        raise validation_error(f"{field} must be a string")
    try:
        order_key(ecosystem, value)
    except ValueError:
        raise validation_error(f"{field} is not a valid {ecosystem} version") from None
    return value


def version_key(ecosystem: str, value) -> tuple:
    require_version(ecosystem, value)
    return order_key(ecosystem, value)


def require_int(value, low: int | None, high: int | None, field: str) -> int:
    if not is_int(value):
        raise validation_error(f"{field} must be an integer")
    if low is not None and value < low:
        raise validation_error(f"{field} is below its minimum")
    if high is not None and value > high:
        raise validation_error(f"{field} is above its maximum")
    return value


def require_str(value, field: str, pattern: re.Pattern | None = None,
                nonempty: bool = True) -> str:
    if not is_str(value):
        raise validation_error(f"{field} must be a string")
    if nonempty and value == "":
        raise validation_error(f"{field} must not be empty")
    if pattern is not None and not pattern.fullmatch(value):
        raise validation_error(f"{field} has an invalid format")
    return value


def require_object(value, allowed: set[str], required: set[str], what: str = "body") -> dict:
    if not isinstance(value, dict):
        raise validation_error(f"{what} must be a JSON object")
    keys = set(value.keys())
    if not all(is_str(k) for k in value.keys()):
        raise validation_error(f"{what} has a non-string field")
    unknown = keys - allowed
    if unknown:
        raise validation_error(f"{what} has an unknown field: {sorted(unknown)[0]}")
    missing = required - keys
    if missing:
        raise validation_error(f"{what} is missing a field: {sorted(missing)[0]}")
    return value


def ecosystem_of(obj: dict, what: str = "body") -> str:
    if "ecosystem" not in obj:
        return "plain"
    value = obj["ecosystem"]
    if not is_str(value) or value not in ECOSYSTEM_SET:
        raise validation_error(f"{what} has an invalid ecosystem")
    return value


def require_windows(value, field: str = "windows") -> list[int]:
    if not isinstance(value, list) or not value:
        raise validation_error(f"{field} must be a non-empty list")
    seen = set()
    for item in value:
        if not is_int(item) or item < 0 or item > 6:
            raise validation_error(f"{field} entries must be integers from 0 to 6")
        if item in seen:
            raise validation_error(f"{field} entries must be distinct")
        seen.add(item)
    return list(value)


def require_range(value, ecosystem: str, what: str = "range") -> dict:
    obj = require_object(value, {"introduced", "fixed"}, {"introduced", "fixed"}, what)
    out = {}
    keys = {}
    for field in ("introduced", "fixed"):
        item = obj[field]
        if item is None:
            out[field] = None
            keys[field] = None
        else:
            require_version(ecosystem, item, field)
            keys[field] = order_key(ecosystem, item)
            out[field] = item
    if keys["introduced"] is not None and keys["fixed"] is not None:
        if not keys["introduced"] < keys["fixed"]:
            raise validation_error("introduced must be older than fixed")
    return out


def validate_reset(body) -> dict:
    """Validate and canonicalise a /_test/reset body (stage-1 §4)."""
    obj = require_object(
        body,
        {"teams", "deployments", "feed_token", "scanner_token", "ops_token"},
        {"teams", "deployments", "feed_token", "scanner_token", "ops_token"},
        "reset body")
    teams_in = obj["teams"]
    deployments_in = obj["deployments"]
    if not isinstance(teams_in, list):
        raise validation_error("teams must be a list")
    if not isinstance(deployments_in, list):
        raise validation_error("deployments must be a list")

    team_ids: set[str] = set()
    tokens: set[str] = set()
    ids_seen: set[str] = set()
    teams = []
    for index, team in enumerate(teams_in):
        item = require_object(team, {"team_id", "token"}, {"team_id", "token"},
                              f"teams[{index}]")
        team_id = require_str(item["team_id"], "team_id", ID_RE)
        token = require_str(item["token"], "token")
        if team_id in ids_seen:
            raise validation_error("duplicate id")
        if token in tokens:
            raise validation_error("duplicate token")
        team_ids.add(team_id)
        ids_seen.add(team_id)
        tokens.add(token)
        teams.append({"team_id": team_id, "token": token})

    role_tokens = {}
    for field in ("feed_token", "scanner_token", "ops_token"):
        token = require_str(obj[field], field)
        if token in tokens:
            raise validation_error("duplicate token")
        tokens.add(token)
        role_tokens[field] = token

    deployments = []
    for index, deployment in enumerate(deployments_in):
        item = require_object(
            deployment,
            {"deployment_id", "team_id", "criticality", "windows"},
            {"deployment_id", "team_id", "criticality", "windows"},
            f"deployments[{index}]")
        deployment_id = require_str(item["deployment_id"], "deployment_id", ID_RE)
        team_id = require_str(item["team_id"], "team_id", ID_RE)
        criticality = require_int(item["criticality"], 1, 5, "criticality")
        windows = require_windows(item["windows"])
        if deployment_id in ids_seen:
            raise validation_error("duplicate id")
        if team_id not in team_ids:
            raise validation_error("deployment references an unknown team")
        ids_seen.add(deployment_id)
        deployments.append({
            "deployment_id": deployment_id,
            "team_id": team_id,
            "criticality": criticality,
            "windows": windows,
        })

    if ids_seen & tokens:
        raise validation_error("an id and a token are the same string")

    return {
        "teams": teams,
        "deployments": deployments,
        "feed_token": role_tokens["feed_token"],
        "scanner_token": role_tokens["scanner_token"],
        "ops_token": role_tokens["ops_token"],
    }


def validate_tokens(body) -> dict:
    obj = require_object(body, {"team_id", "role", "token", "day"}, {"token", "day"})
    token = require_str(obj["token"], "token")
    day = require_int(obj["day"], 0, None, "day")
    has_role = "role" in obj
    has_team = "team_id" in obj
    if has_role == has_team:
        raise validation_error("name exactly one of role or team_id")
    if has_role:
        role = obj["role"]
        if not is_str(role) or role not in ("feed", "scanner"):
            raise validation_error("role must be feed or scanner")
        target = {"role": role}
    else:
        team_id = require_str(obj["team_id"], "team_id", ID_RE)
        target = {"team_id": team_id}
    return {"target": target, "token": token, "day": day}


def validate_release(body) -> dict:
    obj = require_object(body, {"ecosystem", "package", "version", "day", "requires"},
                         {"package", "version", "day"})
    ecosystem = ecosystem_of(obj)
    package = require_str(obj["package"], "package", PACKAGE_RE)
    require_version(ecosystem, obj["version"], "version")
    day = require_int(obj["day"], 0, None, "day")
    requires_in = obj.get("requires", [])
    if not isinstance(requires_in, list) or len(requires_in) > 10:
        raise validation_error("requires must be a list of at most 10 requirements")
    seen = set()
    requires = []
    for index, entry in enumerate(requires_in):
        item = require_object(entry, {"package", "range"}, {"package", "range"},
                              f"requires[{index}]")
        required = require_str(item["package"], "package", PACKAGE_RE)
        if required == package:
            raise validation_error("a requirement must name another package")
        if required in seen:
            raise validation_error("a requirement names a package twice")
        seen.add(required)
        rng = require_range(item["range"], ecosystem, f"requires[{index}].range")
        requires.append({"package": required, "range": rng})
    return {"ecosystem": ecosystem, "package": package, "version": obj["version"],
            "day": day, "requires": requires}


def validate_advisory(body) -> dict:
    obj = require_object(
        body,
        {"advisory_id", "ecosystem", "package", "ranges", "severity", "likelihood", "day"},
        {"advisory_id", "package", "ranges", "severity", "likelihood", "day"})
    ecosystem = ecosystem_of(obj)
    advisory_id = require_str(obj["advisory_id"], "advisory_id", ID_RE)
    package = require_str(obj["package"], "package", PACKAGE_RE)
    ranges_in = obj["ranges"]
    if not isinstance(ranges_in, list) or not (1 <= len(ranges_in) <= 10):
        raise validation_error("ranges must hold 1 to 10 ranges")
    ranges = [require_range(item, ecosystem, f"ranges[{i}]")
              for i, item in enumerate(ranges_in)]
    severity = require_int(obj["severity"], 0, 100, "severity")
    likelihood = require_int(obj["likelihood"], 0, 1000, "likelihood")
    day = require_int(obj["day"], 0, None, "day")
    return {"advisory_id": advisory_id, "ecosystem": ecosystem, "package": package,
            "ranges": ranges, "severity": severity, "likelihood": likelihood, "day": day}


def validate_exploited(body) -> dict:
    obj = require_object(body, {"day", "since"}, {"day"})
    day = require_int(obj["day"], 0, None, "day")
    out = {"day": day}
    if "since" in obj:
        out["since"] = require_int(obj["since"], 0, day, "since")
    return out


def validate_amendment(body, ecosystem: str) -> dict:
    obj = require_object(body, {"day", "ranges", "severity"}, {"day"})
    day = require_int(obj["day"], 0, None, "day")
    out = {"day": day}
    if "ranges" in obj:
        ranges_in = obj["ranges"]
        if not isinstance(ranges_in, list) or not (1 <= len(ranges_in) <= 10):
            raise validation_error("ranges must hold 1 to 10 ranges")
        out["ranges"] = [require_range(item, ecosystem, f"ranges[{i}]")
                         for i, item in enumerate(ranges_in)]
    if "severity" in obj:
        out["severity"] = require_int(obj["severity"], 0, 100, "severity")
    if "ranges" not in out and "severity" not in out:
        raise validation_error("an amendment names ranges or severity")
    return out


def validate_withdrawal(body) -> dict:
    obj = require_object(body, {"day"}, {"day"})
    return {"day": require_int(obj["day"], 0, None, "day")}


def validate_acceptance(body) -> dict:
    obj = require_object(
        body, {"deployment_id", "advisory_id", "until", "day"},
        {"deployment_id", "advisory_id", "until", "day"})
    deployment_id = require_str(obj["deployment_id"], "deployment_id", ID_RE)
    advisory_id = require_str(obj["advisory_id"], "advisory_id", ID_RE)
    day = require_int(obj["day"], 0, None, "day")
    until = require_int(obj["until"], 0, None, "until")
    if until < day:
        raise validation_error("until must be at least day")
    return {"deployment_id": deployment_id, "advisory_id": advisory_id,
            "day": day, "until": until}


def validate_scan(body) -> dict:
    obj = require_object(body, {"day", "packages"}, {"day", "packages"})
    day = require_int(obj["day"], 0, None, "day")
    packages_in = obj["packages"]
    if not isinstance(packages_in, list):
        raise validation_error("packages must be a list")
    seen = set()
    packages = []
    for index, entry in enumerate(packages_in):
        item = require_object(entry, {"ecosystem", "package", "version"},
                              {"package", "version"}, f"packages[{index}]")
        ecosystem = ecosystem_of(item, f"packages[{index}]")
        package = require_str(item["package"], "package", PACKAGE_RE)
        require_version(ecosystem, item["version"], "version")
        identity = (ecosystem, package)
        if identity in seen:
            raise validation_error("a package is listed twice")
        seen.add(identity)
        packages.append({"ecosystem": ecosystem, "package": package,
                         "version": item["version"]})
    packages.sort(key=lambda row: (row["ecosystem"], row["package"]))
    return {"day": day, "packages": packages}


def validate_change(body) -> dict:
    obj = require_object(body, {"day", "criticality", "windows"}, {"day"})
    day = require_int(obj["day"], 0, None, "day")
    out: dict = {"day": day}
    if "criticality" in obj:
        out["criticality"] = require_int(obj["criticality"], 1, 5, "criticality")
    if "windows" in obj:
        out["windows"] = require_windows(obj["windows"])
    if "criticality" not in out and "windows" not in out:
        raise validation_error("a change names criticality or windows")
    return out


def validate_plan(body) -> dict:
    obj = require_object(body, {"day", "slots"}, {"day", "slots"})
    day = require_int(obj["day"], 0, None, "day")
    slots = require_int(obj["slots"], 0, 1000, "slots")
    return {"day": day, "slots": slots}


def validate_yank(body) -> dict:
    obj = require_object(body, {"ecosystem", "package", "version", "day"},
                         {"package", "version", "day"})
    ecosystem = ecosystem_of(obj)
    package = require_str(obj["package"], "package", PACKAGE_RE)
    require_version(ecosystem, obj["version"], "version")
    day = require_int(obj["day"], 0, None, "day")
    return {"ecosystem": ecosystem, "package": package, "version": obj["version"],
            "day": day}


def validate_freeze(body) -> dict:
    obj = require_object(body, {"deployment_id", "from", "until", "day"},
                         {"deployment_id", "from", "until", "day"})
    deployment_id = require_str(obj["deployment_id"], "deployment_id", ID_RE)
    day = require_int(obj["day"], 0, None, "day")
    start = require_int(obj["from"], 0, None, "from")
    until = require_int(obj["until"], 0, None, "until")
    if start < day:
        raise validation_error("from must be at least day")
    if until < start:
        raise validation_error("until must be at least from")
    return {"deployment_id": deployment_id, "from": start, "until": until, "day": day}


def validate_after(value):
    if value is None:
        return None
    if not is_str(value):
        raise validation_error("after must be two ids joined by /")
    parts = value.split("/")
    if len(parts) != 2:
        raise validation_error("after must be two ids joined by /")
    if not ID_RE.fullmatch(parts[0]) or not ID_RE.fullmatch(parts[1]):
        raise validation_error("after must be two ids joined by /")
    return parts[0], parts[1]


def validate_limit(value) -> int:
    if value is None:
        return 100
    if not is_str(value) or not re.fullmatch(r"[0-9]{1,4}", value):
        raise validation_error("limit must be an integer from 1 to 500")
    number = int(value)
    if number < 1 or number > 500:
        raise validation_error("limit must be an integer from 1 to 500")
    return number


def validate_ecosystem_query(value):
    if value is None:
        return None
    if not is_str(value) or value not in ECOSYSTEM_SET:
        raise validation_error("ecosystem must be one of plain, wren, heron, crane")
    return value


def validate_as_of(value):
    """Parse an as_of query value; range checks against state happen in the service."""
    if value is None:
        return None
    if not is_str(value) or not re.fullmatch(r"[0-9]+", value):
        raise validation_error("as_of must be a day from 0 to the highest accepted day")
    return int(value)


def validate_known(value):
    """Parse a known query value; range/pair checks against state happen in the service."""
    if value is None:
        return None
    if not is_str(value) or not re.fullmatch(r"[0-9]+", value):
        raise validation_error("known must be a day from as_of to the highest accepted day")
    return int(value)
