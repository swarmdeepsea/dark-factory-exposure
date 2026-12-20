"""Domain state and deterministic event application for Exposure stage 1.

All state lives in a `State`.  Every accepted request (and every recorded
refusal that carried an idempotency key) is represented by one event; applying
the event mutates the state, appends it to `state.events`, and registers its
idempotency response.  Persistence and export/import replay these events, so
live handling and recovery share one code path.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right

from validation import (
    ApiError,
    PACKAGE_RE,
    ID_RE,
    PACKAGE_RE as _PKG,
    is_int,
    is_str,
    parse_version,
    validate_advisory,
    validate_change,
    validate_exploited,
    validate_plan,
    validate_release,
    validate_reset,
    validate_scan,
    validate_tokens,
    validation_error,
)

BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))


class ReplayError(Exception):
    """The event stream (import document, snapshot or WAL) is not one we produced."""


def fix_by(opened_day: int, severity: int) -> int:
    for floor, days in BANDS:
        if severity >= floor:
            return opened_day + days
    return opened_day + 180


def parse_ranges(ranges: list[dict]) -> list[tuple[tuple[int, int, int] | None,
                                                   tuple[int, int, int] | None]]:
    out = []
    for item in ranges:
        introduced = item["introduced"]
        fixed = item["fixed"]
        out.append((parse_version(introduced) if introduced is not None else None,
                    parse_version(fixed) if fixed is not None else None))
    return out


def inside_parsed(version_t: tuple[int, int, int], parsed) -> bool:
    for introduced, fixed in parsed:
        if (introduced is None or version_t >= introduced) and \
                (fixed is None or version_t < fixed):
            return True
    return False


class State:
    """All state of one Exposure stage-1 service."""

    def __init__(self):
        self.teams: dict[str, dict] = {}
        self.deployments: dict[str, dict] = {}
        self.active_tokens: dict[str, str] = {}
        self.used_tokens: set[str] = set()
        self.releases: dict[str, dict[str, int]] = {}
        self.advisories: dict[str, dict] = {}
        self.advisories_by_package: dict[str, list[str]] = {}
        self.open_exposures: dict[str, dict[str, dict]] = {}
        self.plans: dict[int, dict] = {}
        self.highest_day: int = 0
        self.idem: dict[tuple[str, str], dict] = {}
        self.idem_seq: dict[tuple[str, str], int] = {}
        self.events: list[dict] = []
        self._version_cache: dict[str, tuple[list[tuple[int, int, int]], list[str]]] = {}
        self._summary_cache: dict | None = None

    # ---- reset / init --------------------------------------------------------------

    def _init_from_reset(self, body: dict) -> None:
        self.teams = {row["team_id"]: {"team_id": row["team_id"], "token": row["token"]}
                      for row in body["teams"]}
        self.deployments = {}
        for row in body["deployments"]:
            self.deployments[row["deployment_id"]] = {
                "deployment_id": row["deployment_id"],
                "team_id": row["team_id"],
                "criticality": row["criticality"],
                "windows": list(row["windows"]),
                "packages": {},
                "last_scan_day": None,
            }
        self.active_tokens = {
            body["feed_token"]: "feed",
            body["scanner_token"]: "scanner",
            body["ops_token"]: "ops",
        }
        self.used_tokens = set(self.active_tokens)
        for row in body["teams"]:
            self.active_tokens[row["token"]] = "team:" + row["team_id"]
            self.used_tokens.add(row["token"])
        self.open_exposures = {dep_id: {} for dep_id in self.deployments}
        self.releases = {}
        self.advisories = {}
        self.advisories_by_package = {}
        self.plans = {}
        self.highest_day = 0
        self.idem = {}
        self.idem_seq = {}
        self._version_cache = {}
        self._summary_cache = None
        self.events = []

    # ---- read helpers --------------------------------------------------------------

    def version_lists(self, package: str) -> tuple[list[tuple[int, int, int]], list[str]]:
        """Forward-sorted (tuples, strings) of every released version of a package."""
        cached = self._version_cache.get(package)
        if cached is None:
            pairs = sorted((parse_version(v), v) for v in self.releases.get(package, {}))
            cached = ([t for t, _ in pairs], [v for _, v in pairs])
            self._version_cache[package] = cached
        return cached

    def advisory_public(self, advisory_id: str) -> dict:
        adv = self.advisories[advisory_id]
        return {
            "advisory_id": adv["advisory_id"],
            "package": adv["package"],
            "ranges": [{"introduced": r["introduced"], "fixed": r["fixed"]}
                       for r in adv["ranges"]],
            "severity": adv["severity"],
            "likelihood": adv["likelihood"],
            "published_day": adv["published_day"],
            "exploited_day": adv["exploited_day"],
        }

    def deployment_public(self, deployment_id: str) -> dict:
        dep = self.deployments[deployment_id]
        return {
            "deployment_id": dep["deployment_id"],
            "team_id": dep["team_id"],
            "criticality": dep["criticality"],
            "windows": list(dep["windows"]),
            "packages": [{"package": name, "version": dep["packages"][name]}
                         for name in sorted(dep["packages"])],
            "last_scan_day": dep["last_scan_day"],
        }

    def exposure_public(self, exposure: dict) -> dict:
        adv = self.advisories[exposure["advisory_id"]]
        return {
            "deployment_id": exposure["deployment_id"],
            "advisory_id": exposure["advisory_id"],
            "package": exposure["package"],
            "version": exposure["version"],
            "opened_day": exposure["opened_day"],
            "fix_by": exposure["fix_by"],
            "exploited": adv["exploited_day"] is not None,
            "overdue": self.highest_day > exposure["fix_by"],
        }

    def summary(self) -> dict:
        if self._summary_cache is not None:
            return dict(self._summary_cache)
        day = self.highest_day
        open_count = overdue = exploited_open = risk = 0
        for dep_id, exposures in self.open_exposures.items():
            criticality = self.deployments[dep_id]["criticality"]
            for advisory_id, exposure in exposures.items():
                adv = self.advisories[advisory_id]
                open_count += 1
                late = day > exposure["fix_by"]
                exploited_flag = adv["exploited_day"] is not None
                if late:
                    overdue += 1
                if exploited_flag:
                    exploited_open += 1
                exploited_factor = 10 if (adv["exploited_day"] is not None
                                          and adv["exploited_day"] <= day) else 1
                late_factor = 5 if late else 1
                risk += criticality * adv["severity"] * exploited_factor * late_factor
        result = {"day": day, "open_exposures": open_count, "overdue": overdue,
                  "exploited_open": exploited_open, "risk": risk}
        self._summary_cache = result
        return dict(result)

    # ---- plans ---------------------------------------------------------------------

    def compute_plan(self, day: int, slots: int) -> list[dict]:
        """Lead ruling 7 policy: per (deployment, package) choose the released newer
        version closing the greatest total open weight (tie: newest), rank pairs by
        weight closed desc, lower deployment_id, lower package, and take the top slots.
        No non-closing upgrades are added."""
        if slots <= 0:
            return []
        pair_candidates = []
        for deployment_id, dep in self.deployments.items():
            if (day % 7) not in dep["windows"]:
                continue
            exposures = self.open_exposures.get(deployment_id)
            if not exposures:
                continue
            criticality = dep["criticality"]
            by_package: dict[str, list[tuple[dict, int]]] = {}
            for advisory_id, exposure in exposures.items():
                adv = self.advisories[advisory_id]
                package = adv["package"]
                if package not in dep["packages"]:
                    continue
                exploited_day = adv["exploited_day"]
                exploited_factor = 10 if (exploited_day is not None
                                          and exploited_day <= day) else 1
                late_factor = 5 if day > exposure["fix_by"] else 1
                weight = criticality * adv["severity"] * exploited_factor * late_factor
                by_package.setdefault(package, []).append((adv, weight))
            for package, weighted_advisories in by_package.items():
                running_t = parse_version(dep["packages"][package])
                tuples, versions = self.version_lists(package)
                start = bisect_right(tuples, running_t)
                count = len(tuples) - start
                if count <= 0:
                    continue
                candidates_t = tuples[start:]
                candidates_v = versions[start:]
                # Difference arrays: start with every open exposure closed by every
                # candidate, then subtract each advisory's covered version intervals.
                diff_weight = [0] * (count + 1)
                diff_covered = [0] * (count + 1)
                total_weight = 0
                for adv, weight in weighted_advisories:
                    total_weight += weight
                    spans = []
                    for introduced, fixed in adv["_parsed"]:
                        lo = 0 if introduced is None else bisect_left(candidates_t, introduced)
                        hi = count if fixed is None else bisect_left(candidates_t, fixed)
                        if lo < hi:
                            spans.append((lo, hi))
                    if not spans:
                        continue
                    spans.sort()
                    merged = []
                    for lo, hi in spans:
                        if merged and lo <= merged[-1][1]:
                            if hi > merged[-1][1]:
                                merged[-1] = (merged[-1][0], hi)
                        else:
                            merged.append((lo, hi))
                    for lo, hi in merged:
                        diff_weight[lo] -= weight
                        diff_weight[hi] += weight
                        diff_covered[lo] -= 1
                        diff_covered[hi] += 1
                running_weight = total_weight
                running_covered = len(weighted_advisories)
                best_weight = None
                best_version = None
                for index in range(count):
                    running_weight += diff_weight[index]
                    running_covered += diff_covered[index]
                    if running_covered > 0:
                        # candidates are in ascending order, so >= breaks ties newest
                        if best_weight is None or running_weight >= best_weight:
                            best_weight = running_weight
                            best_version = candidates_v[index]
                if best_version is not None:
                    pair_candidates.append((-best_weight, deployment_id, package, best_version))
        pair_candidates.sort(key=lambda row: (row[0], row[1], row[2]))
        return [{"deployment_id": deployment_id, "package": package, "version": version}
                for _, deployment_id, package, version in pair_candidates[:slots]]

    # ---- event application ---------------------------------------------------------

    def _register_idem(self, record) -> None:
        if not isinstance(record, dict):
            raise ReplayError("idempotency record must be an object")
        expected = {"caller", "key", "path", "body", "status", "response"}
        if set(record.keys()) != expected:
            raise ReplayError("idempotency record has wrong fields")
        caller = record["caller"]
        if not is_str(caller):
            raise ReplayError("bad idempotency caller")
        if caller not in ("feed", "scanner", "ops"):
            if not caller.startswith("team:"):
                raise ReplayError("bad idempotency caller")
            team_id = caller[5:]
            if team_id not in self.teams:
                raise ReplayError("idempotency caller names an unknown team")
        key = record["key"]
        if not is_str(key) or not (1 <= len(key) <= 200):
            raise ReplayError("bad idempotency key")
        if not is_str(record["path"]) or not record["path"].startswith("/"):
            raise ReplayError("bad idempotency path")
        if not is_str(record["body"]):
            raise ReplayError("bad idempotency body")
        if not is_int(record["status"]) or not (100 <= record["status"] <= 599):
            raise ReplayError("bad idempotency status")
        response = record["response"]
        if response is not None and not isinstance(response, dict):
            raise ReplayError("bad idempotency response")
        slot = (caller, key)
        if slot in self.idem:
            raise ReplayError("duplicate idempotency record")
        self.idem[slot] = {
            "caller": caller,
            "key": key,
            "path": record["path"],
            "body": record["body"],
            "status": record["status"],
            "response": response,
        }

    @staticmethod
    def _event_keys(ev: dict, allowed: set[str], required: set[str] | None = None) -> None:
        if not isinstance(ev, dict) or not is_str(ev.get("t")):
            raise ReplayError("event must be an object with a type")
        required = allowed if required is None else required
        keys = set(ev.keys())
        if keys - allowed or required - keys:
            raise ReplayError("event has unexpected or missing fields")

    def _apply(self, ev: dict) -> None:
        """Validate and apply one event (live or replay). Raises ReplayError on bad events."""
        if not isinstance(ev, dict) or not is_str(ev.get("t")):
            raise ReplayError("event must be an object with a type")
        kind = ev["t"]
        try:
            if kind == "reset":
                self._event_keys(ev, {"t", "body"})
                if self.events:
                    raise ReplayError("reset event must come first")
                body = validate_reset(ev["body"])
                if body != ev["body"]:
                    raise ReplayError("reset body is not canonical")
                self._init_from_reset(body)
                self.events = [ev]
                return

            if not self.events:
                raise ReplayError("event before reset")

            if kind == "release":
                self._event_keys(ev, {"t", "release", "idem"})
                release = validate_release(ev["release"])
                if release != ev["release"]:
                    raise ReplayError("release event is not canonical")
                package, version, day = release["package"], release["version"], release["day"]
                if version in self.releases.get(package, {}):
                    raise ReplayError("duplicate release in event stream")
                self._register_idem(ev["idem"])
                self.releases.setdefault(package, {})[version] = day
                self._version_cache.pop(package, None)
                self.highest_day = max(self.highest_day, day)

            elif kind == "advisory":
                self._event_keys(ev, {"t", "advisory", "idem"})
                raw = ev["advisory"]
                if not isinstance(raw, dict) or set(raw.keys()) != {
                        "advisory_id", "package", "ranges", "severity", "likelihood",
                        "published_day", "exploited_day"}:
                    raise ReplayError("advisory event has wrong fields")
                if raw["exploited_day"] is not None:
                    raise ReplayError("new advisory must not be exploited")
                checked = validate_advisory({
                    "advisory_id": raw["advisory_id"], "package": raw["package"],
                    "ranges": raw["ranges"], "severity": raw["severity"],
                    "likelihood": raw["likelihood"], "day": raw["published_day"]})
                public = {
                    "advisory_id": checked["advisory_id"], "package": checked["package"],
                    "ranges": checked["ranges"], "severity": checked["severity"],
                    "likelihood": checked["likelihood"], "published_day": checked["day"],
                    "exploited_day": None,
                }
                if public != raw:
                    raise ReplayError("advisory event is not canonical")
                advisory_id = public["advisory_id"]
                if advisory_id in self.advisories:
                    raise ReplayError("duplicate advisory in event stream")
                self._register_idem(ev["idem"])
                self._store_advisory(public)
                self._open_advisory_exposures(public)
                self.highest_day = max(self.highest_day, public["published_day"])

            elif kind == "exploited":
                self._event_keys(ev, {"t", "advisory_id", "day", "idem"})
                advisory_id, day = ev["advisory_id"], ev["day"]
                if not is_str(advisory_id) or advisory_id not in self.advisories:
                    raise ReplayError("exploited event names an unknown advisory")
                if not is_int(day) or day < 0:
                    raise ReplayError("exploited event has a bad day")
                if self.advisories[advisory_id]["exploited_day"] is not None:
                    raise ReplayError("advisory already exploited in event stream")
                self._register_idem(ev["idem"])
                self.advisories[advisory_id]["exploited_day"] = day
                self.highest_day = max(self.highest_day, day)

            elif kind == "scan":
                self._event_keys(ev, {"t", "deployment_id", "day", "packages", "idem"})
                deployment_id = ev["deployment_id"]
                if not is_str(deployment_id) or deployment_id not in self.deployments:
                    raise ReplayError("scan event names an unknown deployment")
                checked = validate_scan({"day": ev["day"], "packages": ev["packages"]})
                if checked != {"day": ev["day"], "packages": ev["packages"]}:
                    raise ReplayError("scan event is not canonical")
                for item in checked["packages"]:
                    if item["version"] not in self.releases.get(item["package"], {}):
                        raise ReplayError("scan event names an unreleased package version")
                self._register_idem(ev["idem"])
                self._apply_scan(deployment_id, checked["day"], checked["packages"])
                self.highest_day = max(self.highest_day, checked["day"])

            elif kind == "change":
                allowed = {"t", "deployment_id", "day", "criticality", "windows", "idem"}
                self._event_keys(ev, allowed, {"t", "deployment_id", "day", "idem"})
                deployment_id = ev["deployment_id"]
                if not is_str(deployment_id) or deployment_id not in self.deployments:
                    raise ReplayError("change event names an unknown deployment")
                body = {k: ev[k] for k in ("day", "criticality", "windows") if k in ev}
                checked = validate_change(body)
                if checked != body:
                    raise ReplayError("change event is not canonical")
                self._register_idem(ev["idem"])
                dep = self.deployments[deployment_id]
                if "criticality" in checked:
                    dep["criticality"] = checked["criticality"]
                if "windows" in checked:
                    dep["windows"] = list(checked["windows"])
                self.highest_day = max(self.highest_day, checked["day"])

            elif kind == "token":
                self._event_keys(ev, {"t", "target", "token", "day", "idem"})
                target = ev["target"]
                if not isinstance(target, dict):
                    raise ReplayError("token event has a bad target")
                checked = validate_tokens({"token": ev["token"], "day": ev["day"], **target})
                if checked != {"target": target, "token": ev["token"], "day": ev["day"]}:
                    raise ReplayError("token event is not canonical")
                if "team_id" in checked["target"] and \
                        checked["target"]["team_id"] not in self.teams:
                    raise ReplayError("token event names an unknown team")
                if self.token_unavailable(checked["token"]):
                    raise ReplayError("token event reuses a token")
                self._register_idem(ev["idem"])
                self._rotate_token(checked["target"], checked["token"])
                self.highest_day = max(self.highest_day, checked["day"])

            elif kind == "plan":
                self._event_keys(ev, {"t", "plan", "idem"})
                plan_in = ev["plan"]
                if not isinstance(plan_in, dict) or set(plan_in.keys()) != {
                        "day", "slots", "upgrades"}:
                    raise ReplayError("plan event has wrong fields")
                checked = validate_plan({"day": plan_in["day"], "slots": plan_in["slots"]})
                upgrades = plan_in["upgrades"]
                if not isinstance(upgrades, list):
                    raise ReplayError("plan upgrades must be a list")
                clean_upgrades = []
                for upgrade in upgrades:
                    if not isinstance(upgrade, dict) or set(upgrade.keys()) != {
                            "deployment_id", "package", "version"}:
                        raise ReplayError("plan upgrade has wrong fields")
                    if not is_str(upgrade["deployment_id"]) or \
                            upgrade["deployment_id"] not in self.deployments:
                        raise ReplayError("plan upgrade names an unknown deployment")
                    if not is_str(upgrade["package"]) or not PACKAGE_RE.fullmatch(upgrade["package"]):
                        raise ReplayError("plan upgrade has a bad package")
                    if parse_version(upgrade["version"]) is None if is_str(upgrade["version"]) else True:
                        raise ReplayError("plan upgrade has a bad version")
                    clean_upgrades.append({
                        "deployment_id": upgrade["deployment_id"],
                        "package": upgrade["package"],
                        "version": upgrade["version"],
                    })
                if len(clean_upgrades) > checked["slots"]:
                    raise ReplayError("plan uses more upgrades than slots")
                if checked["day"] in self.plans:
                    raise ReplayError("duplicate plan day in event stream")
                self._register_idem(ev["idem"])
                self.plans[checked["day"]] = {
                    "day": checked["day"], "slots": checked["slots"],
                    "upgrades": clean_upgrades,
                }
                self.highest_day = max(self.highest_day, checked["day"])

            elif kind == "refusal":
                self._event_keys(ev, {"t", "idem"})
                self._register_idem(ev["idem"])
                if ev["idem"]["status"] < 400:
                    raise ReplayError("refusal record must carry an error status")

            else:
                raise ReplayError(f"unknown event type {kind!r}")

        except ApiError as exc:
            raise ReplayError(f"invalid event payload: {exc.code}") from None

        self.events.append(ev)
        if kind != "refusal":
            self._summary_cache = None

    # ---- mutation primitives used by _apply ---------------------------------------

    def token_unavailable(self, token: str) -> bool:
        """A token is taken if held before or if it equals any id (ruling 1/2)."""
        return (token in self.used_tokens or token in self.teams
                or token in self.deployments or token in self.advisories)

    def _store_advisory(self, public: dict) -> None:
        internal = dict(public)
        internal["ranges"] = [{"introduced": r["introduced"], "fixed": r["fixed"]}
                              for r in public["ranges"]]
        internal["_parsed"] = parse_ranges(public["ranges"])
        self.advisories[public["advisory_id"]] = internal
        self.advisories_by_package.setdefault(public["package"], []).append(
            public["advisory_id"])

    def _open_advisory_exposures(self, public: dict) -> None:
        advisory_id = public["advisory_id"]
        package = public["package"]
        adv = self.advisories[advisory_id]
        parsed = adv["_parsed"]
        day = public["published_day"]
        for deployment_id, dep in self.deployments.items():
            version = dep["packages"].get(package)
            if version is None:
                continue
            if inside_parsed(parse_version(version), parsed):
                self.open_exposures.setdefault(deployment_id, {})[advisory_id] = {
                    "deployment_id": deployment_id,
                    "advisory_id": advisory_id,
                    "package": package,
                    "version": version,
                    "opened_day": day,
                    "fix_by": fix_by(day, public["severity"]),
                }

    def _apply_scan(self, deployment_id: str, day: int, packages: list[dict]) -> None:
        dep = self.deployments[deployment_id]
        new_packages = {item["package"]: item["version"] for item in packages}
        exposures = self.open_exposures.setdefault(deployment_id, {})
        for advisory_id in list(exposures.keys()):
            adv = self.advisories[advisory_id]
            package = adv["package"]
            version = new_packages.get(package)
            if version is not None and inside_parsed(parse_version(version), adv["_parsed"]):
                exposures[advisory_id]["version"] = version
            else:
                del exposures[advisory_id]
        for package in sorted(new_packages):
            version = new_packages[package]
            version_t = parse_version(version)
            for advisory_id in self.advisories_by_package.get(package, ()):
                if advisory_id in exposures:
                    continue
                adv = self.advisories[advisory_id]
                if inside_parsed(version_t, adv["_parsed"]):
                    exposures[advisory_id] = {
                        "deployment_id": deployment_id,
                        "advisory_id": advisory_id,
                        "package": package,
                        "version": version,
                        "opened_day": day,
                        "fix_by": fix_by(day, adv["severity"]),
                    }
        dep["packages"] = new_packages
        dep["last_scan_day"] = day

    def _rotate_token(self, target: dict, token: str) -> None:
        if "role" in target:
            caller = target["role"]
        else:
            caller = "team:" + target["team_id"]
        old = None
        for existing, owner in self.active_tokens.items():
            if owner == caller:
                old = existing
                break
        if old is not None:
            del self.active_tokens[old]
        self.active_tokens[token] = caller
        self.used_tokens.add(token)
        if "team_id" in target:
            self.teams[target["team_id"]]["token"] = token


def replay_events(events) -> State:
    """Rebuild a State from an event list, validating every event."""
    if not isinstance(events, list):
        raise ReplayError("events must be a list")
    state = State()
    if events and not (isinstance(events[0], dict) and events[0].get("t") == "reset"):
        raise ReplayError("a non-empty event stream must start with reset")
    for event in events:
        state._apply(event)
    return state
