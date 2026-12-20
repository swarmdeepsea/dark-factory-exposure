"""Domain state and deterministic event application for Exposure stage 2.

Packages are identified by (ecosystem, package); versions compare in their
ecosystem's order; yanks, freezes and shared-slot plans are tracked.  Every
accepted request is one event; persistence and export/import replay events.
"""
from __future__ import annotations

import functools
from bisect import bisect_left, bisect_right

from validation import (
    ApiError,
    PACKAGE_RE,
    ID_RE,
    is_int,
    is_str,
    validate_advisory,
    validate_change,
    validate_freeze,
    validate_plan,
    validate_release,
    validate_reset,
    validate_scan,
    validate_tokens,
    validate_yank,
)
from versions import ECOSYSTEM_SET, order_key

BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))


class ReplayError(Exception):
    """The event stream (import document, snapshot or WAL) is not one we produced."""


def fix_by(opened_day: int, severity: int) -> int:
    for floor, days in BANDS:
        if severity >= floor:
            return opened_day + days
    return opened_day + 180


def parse_ranges(ecosystem: str, ranges: list[dict]):
    out = []
    for item in ranges:
        introduced = item["introduced"]
        fixed = item["fixed"]
        out.append((order_key(ecosystem, introduced) if introduced is not None else None,
                    order_key(ecosystem, fixed) if fixed is not None else None))
    return out


def inside_parsed(version_key, parsed) -> bool:
    for introduced, fixed in parsed:
        if (introduced is None or version_key >= introduced) and \
                (fixed is None or version_key < fixed):
            return True
    return False


class State:
    """All state of one Exposure stage-2 service."""

    def __init__(self):
        self.teams: dict[str, dict] = {}
        self.deployments: dict[str, dict] = {}
        self.active_tokens: dict[str, str] = {}
        self.used_tokens: set[str] = set()
        # package key (ecosystem, package) -> version key -> {version, day, yanked}
        self.releases: dict[tuple[str, str], dict] = {}
        self.advisories: dict[str, dict] = {}
        self.advisories_by_package: dict[tuple[str, str], list[str]] = {}
        self.open_exposures: dict[str, dict[str, dict]] = {}
        self.plans: dict[int, dict] = {}
        self.freezes: dict[str, list[dict]] = {}
        self.highest_day: int = 0
        self.idem: dict[tuple[str, str], dict] = {}
        self.idem_seq: dict[tuple[str, str], int] = {}
        self.events: list[dict] = []
        self._version_cache: dict[tuple[str, str], tuple[list, list]] = {}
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
        self.freezes = {}
        self.highest_day = 0
        self.idem = {}
        self.idem_seq = {}
        self._version_cache = {}
        self._summary_cache = None
        self.events = []

    # ---- read helpers --------------------------------------------------------------

    def version_lists(self, package_key: tuple[str, str]):
        """Forward-sorted (version keys, release records) for a package."""
        cached = self._version_cache.get(package_key)
        if cached is None:
            items = sorted(self.releases.get(package_key, {}).items(),
                           key=lambda pair: pair[0])
            cached = ([key for key, _ in items], [record for _, record in items])
            self._version_cache[package_key] = cached
        return cached

    def advisory_public(self, advisory_id: str) -> dict:
        adv = self.advisories[advisory_id]
        return {
            "advisory_id": adv["advisory_id"],
            "ecosystem": adv["ecosystem"],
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
            "packages": [
                {"ecosystem": ecosystem, "package": package,
                 "version": dep["packages"][(ecosystem, package)]}
                for ecosystem, package in sorted(dep["packages"])
            ],
            "last_scan_day": dep["last_scan_day"],
        }

    def exposure_public(self, exposure: dict) -> dict:
        adv = self.advisories[exposure["advisory_id"]]
        return {
            "deployment_id": exposure["deployment_id"],
            "advisory_id": exposure["advisory_id"],
            "ecosystem": exposure["ecosystem"],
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

    def is_frozen(self, deployment_id: str, day: int) -> bool:
        for freeze in self.freezes.get(deployment_id, ()):
            if freeze["from"] <= day <= freeze["until"]:
                return True
        return False

    def _exposure_weight(self, deployment_id: str, exposure: dict, day: int) -> int:
        dep = self.deployments[deployment_id]
        adv = self.advisories[exposure["advisory_id"]]
        exploited_day = adv["exploited_day"]
        exploited_factor = 10 if (exploited_day is not None and exploited_day <= day) else 1
        late_factor = 5 if day > exposure["fix_by"] else 1
        return dep["criticality"] * adv["severity"] * exploited_factor * late_factor

    def _candidate_weights(self, dep: dict, deployment_id: str, package_key: tuple[str, str],
                           weighted_advisories: list, day: int):
        """For each open exposure on package_key, compute closed weights over non-yanked
        releases newer than the running version via merged range difference arrays."""
        ecosystem, package = package_key
        running = dep["packages"].get(package_key)
        if running is None:
            return None
        running_key = order_key(ecosystem, running)
        keys, records = self.version_lists(package_key)
        # drop yanked and non-newer entries into candidate lists
        candidates = [(v_key, record["version"])
                      for v_key, record in zip(keys, records)
                      if not record["yanked"] and v_key > running_key]
        if not candidates:
            return None
        cand_keys = [v_key for v_key, _ in candidates]
        count = len(candidates)
        diff_weight = [0] * (count + 1)
        diff_covered = [0] * (count + 1)
        total_weight = 0
        for adv, weight in weighted_advisories:
            total_weight += weight
            spans = []
            for introduced, fixed in adv["_parsed"]:
                lo = 0 if introduced is None else bisect_left(cand_keys, introduced)
                hi = count if fixed is None else bisect_left(cand_keys, fixed)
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
        out = []
        running_weight = total_weight
        running_covered = len(weighted_advisories)
        for idx in range(count):
            running_weight += diff_weight[idx]
            running_covered += diff_covered[idx]
            if running_covered > 0:
                out.append((cand_keys[idx], candidates[idx][1], running_weight))
        return out

    @staticmethod
    def _option_cmp(a: dict, b: dict) -> int:
        if a["value"] != b["value"]:
            return -1 if a["value"] > b["value"] else 1
        if a["first"] != b["first"]:
            return -1 if a["first"] < b["first"] else 1
        if a["ecosystem"] != b["ecosystem"]:
            return -1 if a["ecosystem"] < b["ecosystem"] else 1
        if a["package"] != b["package"]:
            return -1 if a["package"] < b["package"] else 1
        if a["version_key"] != b["version_key"]:
            return -1 if a["version_key"] > b["version_key"] else 1
        return 0

    def compute_plan(self, day: int, slots: int) -> list[dict]:
        """Slot-aware improved policy: choose slot groups by total open weight closed
        on the plan day (tie newest version, lower first deployment/ecosystem/package),
        take up to `slots` groups under one-upgrade-per-(deployment, package), cover
        every required pair when slots remain (rule 4), and never add non-closing
        upgrades.  Only windowed, non-frozen deployments and released non-yanked
        versions newer than running are considered."""
        if slots <= 0:
            return []
        shared_options: dict[tuple, dict] = {}
        plain_options: list[dict] = []
        for deployment_id, dep in self.deployments.items():
            if (day % 7) not in dep["windows"] or self.is_frozen(deployment_id, day):
                continue
            exposures = self.open_exposures.get(deployment_id)
            if not exposures:
                continue
            by_package: dict[tuple[str, str], list] = {}
            for exposure in exposures.values():
                adv = self.advisories[exposure["advisory_id"]]
                package_key = (adv["ecosystem"], adv["package"])
                if package_key not in dep["packages"]:
                    continue
                weight = self._exposure_weight(deployment_id, exposure, day)
                by_package.setdefault(package_key, []).append((adv, weight))
            for package_key, weighted_advisories in by_package.items():
                ecosystem, package = package_key
                closed = self._candidate_weights(dep, deployment_id, package_key,
                                                 weighted_advisories, day)
                if not closed:
                    continue
                if ecosystem == "plain":
                    best_weight = None
                    best_version = None
                    best_key = None
                    for version_key, version_text, weight in closed:
                        # closed is ascending by version_key; >= breaks ties newest
                        if best_weight is None or weight >= best_weight:
                            best_weight = weight
                            best_version = version_text
                            best_key = version_key
                    plain_options.append({
                        "kind": "plain", "ecosystem": ecosystem, "package": package,
                        "version": best_version, "version_key": best_key,
                        "value": best_weight, "members": [deployment_id],
                        "member_weights": {deployment_id: best_weight},
                        "first": deployment_id,
                    })
                else:
                    for version_key, version_text, weight in closed:
                        key = (ecosystem, package, version_key)
                        option = shared_options.get(key)
                        if option is None:
                            option = {
                                "kind": "shared", "ecosystem": ecosystem,
                                "package": package, "version": version_text,
                                "version_key": version_key, "value": 0,
                                "members": [], "member_weights": {},
                            }
                            shared_options[key] = option
                        option["value"] += weight
                        option["members"].append(deployment_id)
                        option["member_weights"][deployment_id] = weight
        options = plain_options + list(shared_options.values())
        for option in options:
            option["members"].sort()
            option["first"] = option["members"][0]
        options.sort(key=functools.cmp_to_key(self._option_cmp))
        covered: set[tuple[str, str, str]] = set()
        selected = []
        for option in options:
            if len(selected) >= slots:
                break
            ecosystem, package = option["ecosystem"], option["package"]
            uncovered = [dep_id for dep_id in option["members"]
                         if (dep_id, ecosystem, package) not in covered]
            if not uncovered:
                continue
            group_weight = sum(option["member_weights"][dep_id] for dep_id in uncovered)
            for dep_id in uncovered:
                covered.add((dep_id, ecosystem, package))
            selected.append({
                "ecosystem": ecosystem, "package": package,
                "version": option["version"], "members": sorted(uncovered),
                "group_weight": group_weight,
            })
        rows = []
        for group in selected:
            for dep_id in group["members"]:
                rows.append((-group["group_weight"], dep_id, group["ecosystem"],
                             group["package"], group["version"]))
        rows.sort()
        return [{"deployment_id": dep_id, "ecosystem": ecosystem,
                 "package": package, "version": version}
                for _, dep_id, ecosystem, package, version in rows]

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
            "caller": caller, "key": key, "path": record["path"],
            "body": record["body"], "status": record["status"],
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
        """Validate and apply one canonical stage-2 event (live or replay)."""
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
                ecosystem, package, version, day = (release["ecosystem"], release["package"],
                                                    release["version"], release["day"])
                version_key = order_key(ecosystem, version)
                book = self.releases.setdefault((ecosystem, package), {})
                if version_key in book:
                    raise ReplayError("duplicate release in event stream")
                self._register_idem(ev["idem"])
                book[version_key] = {"version": version, "day": day, "yanked": False}
                self._version_cache.pop((ecosystem, package), None)
                self.highest_day = max(self.highest_day, day)

            elif kind == "advisory":
                self._event_keys(ev, {"t", "advisory", "idem"})
                raw = ev["advisory"]
                if not isinstance(raw, dict) or set(raw.keys()) != {
                        "advisory_id", "ecosystem", "package", "ranges", "severity",
                        "likelihood", "published_day", "exploited_day"}:
                    raise ReplayError("advisory event has wrong fields")
                if raw["exploited_day"] is not None:
                    raise ReplayError("new advisory must not be exploited")
                checked = validate_advisory({
                    "advisory_id": raw["advisory_id"], "ecosystem": raw["ecosystem"],
                    "package": raw["package"], "ranges": raw["ranges"],
                    "severity": raw["severity"], "likelihood": raw["likelihood"],
                    "day": raw["published_day"]})
                public = {
                    "advisory_id": checked["advisory_id"],
                    "ecosystem": checked["ecosystem"], "package": checked["package"],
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
                    package_key = (item["ecosystem"], item["package"])
                    version_key = order_key(item["ecosystem"], item["version"])
                    if version_key not in self.releases.get(package_key, {}):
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

            elif kind == "yank":
                self._event_keys(ev, {"t", "yank", "idem"})
                raw = ev["yank"]
                if not isinstance(raw, dict) or set(raw.keys()) != {
                        "ecosystem", "package", "version", "day"}:
                    raise ReplayError("yank event has wrong fields")
                checked = validate_yank(raw)
                if checked != raw:
                    raise ReplayError("yank event is not canonical")
                ecosystem, package = checked["ecosystem"], checked["package"]
                package_key = (ecosystem, package)
                version_key = order_key(ecosystem, checked["version"])
                record = self.releases.get(package_key, {}).get(version_key)
                if record is None or record["version"] != checked["version"]:
                    raise ReplayError("yank event names an unknown release")
                if record["yanked"]:
                    raise ReplayError("yank event repeats a yank")
                self._register_idem(ev["idem"])
                record["yanked"] = True
                self._version_cache.pop(package_key, None)
                self.highest_day = max(self.highest_day, checked["day"])

            elif kind == "freeze":
                self._event_keys(ev, {"t", "freeze", "idem"})
                raw = ev["freeze"]
                if not isinstance(raw, dict) or set(raw.keys()) != {
                        "deployment_id", "from", "until", "day"}:
                    raise ReplayError("freeze event has wrong fields")
                checked = validate_freeze(raw)
                if checked != raw:
                    raise ReplayError("freeze event is not canonical")
                deployment_id = checked["deployment_id"]
                if deployment_id not in self.deployments:
                    raise ReplayError("freeze event names an unknown deployment")
                self._register_idem(ev["idem"])
                self.freezes.setdefault(deployment_id, []).append({
                    "deployment_id": deployment_id, "from": checked["from"],
                    "until": checked["until"], "day": checked["day"],
                })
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
                seen_pairs = set()
                for upgrade in upgrades:
                    if not isinstance(upgrade, dict) or set(upgrade.keys()) != {
                            "deployment_id", "ecosystem", "package", "version"}:
                        raise ReplayError("plan upgrade has wrong fields")
                    if not is_str(upgrade["deployment_id"]) or \
                            upgrade["deployment_id"] not in self.deployments:
                        raise ReplayError("plan upgrade names an unknown deployment")
                    if not is_str(upgrade["ecosystem"]) or \
                            upgrade["ecosystem"] not in ECOSYSTEM_SET:
                        raise ReplayError("plan upgrade has a bad ecosystem")
                    if not is_str(upgrade["package"]) or \
                            not PACKAGE_RE.fullmatch(upgrade["package"]):
                        raise ReplayError("plan upgrade has a bad package")
                    version_key = order_key(upgrade["ecosystem"], upgrade["version"]) \
                        if is_str(upgrade["version"]) else None
                    if version_key is None:
                        raise ReplayError("plan upgrade has a bad version")
                    package_key = (upgrade["ecosystem"], upgrade["package"])
                    release_record = self.releases.get(package_key, {}).get(version_key)
                    if release_record is None:
                        raise ReplayError("plan upgrade names an unreleased version")
                    if release_record["yanked"]:
                        raise ReplayError("plan upgrade names a yanked version")
                    pair = (upgrade["deployment_id"], upgrade["ecosystem"],
                            upgrade["package"])
                    if pair in seen_pairs:
                        raise ReplayError("plan upgrades one pair twice")
                    seen_pairs.add(pair)
                    clean_upgrades.append({
                        "deployment_id": upgrade["deployment_id"],
                        "ecosystem": upgrade["ecosystem"],
                        "package": upgrade["package"],
                        "version": upgrade["version"],
                    })
                # Slot cost check (shared non-plain groups)
                groups = set()
                plain_count = 0
                for upgrade in clean_upgrades:
                    if upgrade["ecosystem"] == "plain":
                        plain_count += 1
                    else:
                        groups.add((upgrade["ecosystem"], upgrade["package"],
                                    order_key(upgrade["ecosystem"], upgrade["version"])))
                if plain_count + len(groups) > checked["slots"]:
                    raise ReplayError("plan uses more slots than allowed")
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
        return (token in self.used_tokens or token in self.teams
                or token in self.deployments or token in self.advisories)

    def _store_advisory(self, public: dict) -> None:
        internal = {
            "advisory_id": public["advisory_id"],
            "ecosystem": public["ecosystem"],
            "package": public["package"],
            "ranges": [{"introduced": r["introduced"], "fixed": r["fixed"]}
                       for r in public["ranges"]],
            "severity": public["severity"],
            "likelihood": public["likelihood"],
            "published_day": public["published_day"],
            "exploited_day": public["exploited_day"],
        }
        internal["_parsed"] = parse_ranges(public["ecosystem"], public["ranges"])
        self.advisories[public["advisory_id"]] = internal
        package_key = (public["ecosystem"], public["package"])
        self.advisories_by_package.setdefault(package_key, []).append(public["advisory_id"])

    def _open_advisory_exposures(self, public: dict) -> None:
        advisory_id = public["advisory_id"]
        ecosystem = public["ecosystem"]
        package = public["package"]
        adv = self.advisories[advisory_id]
        parsed = adv["_parsed"]
        day = public["published_day"]
        package_key = (ecosystem, package)
        for deployment_id, dep in self.deployments.items():
            version = dep["packages"].get(package_key)
            if version is None:
                continue
            if inside_parsed(order_key(ecosystem, version), parsed):
                self.open_exposures.setdefault(deployment_id, {})[advisory_id] = {
                    "deployment_id": deployment_id,
                    "advisory_id": advisory_id,
                    "ecosystem": ecosystem,
                    "package": package,
                    "version": version,
                    "opened_day": day,
                    "fix_by": fix_by(day, public["severity"]),
                }

    def _apply_scan(self, deployment_id: str, day: int, packages: list[dict]) -> None:
        dep = self.deployments[deployment_id]
        new_packages = {(item["ecosystem"], item["package"]): item["version"]
                        for item in packages}
        exposures = self.open_exposures.setdefault(deployment_id, {})
        for advisory_id in list(exposures.keys()):
            adv = self.advisories[advisory_id]
            package_key = (adv["ecosystem"], adv["package"])
            version = new_packages.get(package_key)
            if version is not None and inside_parsed(
                    order_key(adv["ecosystem"], version), adv["_parsed"]):
                exposures[advisory_id]["version"] = version
            else:
                del exposures[advisory_id]
        for ecosystem, package in sorted(new_packages):
            version = new_packages[(ecosystem, package)]
            version_key = order_key(ecosystem, version)
            for advisory_id in self.advisories_by_package.get((ecosystem, package), ()):
                if advisory_id in exposures:
                    continue
                adv = self.advisories[advisory_id]
                if inside_parsed(version_key, adv["_parsed"]):
                    exposures[advisory_id] = {
                        "deployment_id": deployment_id,
                        "advisory_id": advisory_id,
                        "ecosystem": ecosystem,
                        "package": package,
                        "version": version,
                        "opened_day": day,
                        "fix_by": fix_by(day, adv["severity"]),
                    }
        dep["packages"] = new_packages
        dep["last_scan_day"] = day

    def _rotate_token(self, target: dict, token: str) -> None:
        caller = target["role"] if "role" in target else "team:" + target["team_id"]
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
    """Rebuild a State from canonical stage-2 events, validating every event."""
    if not isinstance(events, list):
        raise ReplayError("events must be a list")
    state = State()
    if events and not (isinstance(events[0], dict) and events[0].get("t") == "reset"):
        raise ReplayError("a non-empty event stream must start with reset")
    for event in events:
        state._apply(event)
    return state


def upgrade_legacy_events(events) -> list[dict]:
    """Map a frozen stage-1 event list into canonical stage-2 events (all plain).

    Only the domain payloads are widened; nested idempotency responses are kept
    byte-for-byte as stored so completed stage-1 responses replay unchanged.
    """
    if not isinstance(events, list):
        raise ReplayError("events must be a list")
    upgraded = []
    for ev in events:
        if not isinstance(ev, dict) or not is_str(ev.get("t")):
            raise ReplayError("legacy event must be an object with a type")
        kind = ev["t"]
        if kind == "reset":
            upgraded.append(ev)
        elif kind == "release":
            if set(ev.keys()) != {"t", "release", "idem"} or not isinstance(ev["release"], dict):
                raise ReplayError("legacy release event has wrong fields")
            raw = ev["release"]
            if set(raw.keys()) != {"package", "version", "day"}:
                raise ReplayError("legacy release payload has wrong fields")
            upgraded.append({"t": "release", "idem": ev["idem"], "release": {
                "ecosystem": "plain", "package": raw["package"],
                "version": raw["version"], "day": raw["day"]}})
        elif kind == "advisory":
            if set(ev.keys()) != {"t", "advisory", "idem"} or not isinstance(ev["advisory"], dict):
                raise ReplayError("legacy advisory event has wrong fields")
            raw = ev["advisory"]
            if set(raw.keys()) != {"advisory_id", "package", "ranges", "severity",
                                   "likelihood", "published_day", "exploited_day"}:
                raise ReplayError("legacy advisory payload has wrong fields")
            upgraded.append({"t": "advisory", "idem": ev["idem"], "advisory": {
                "advisory_id": raw["advisory_id"], "ecosystem": "plain",
                "package": raw["package"], "ranges": raw["ranges"],
                "severity": raw["severity"], "likelihood": raw["likelihood"],
                "published_day": raw["published_day"],
                "exploited_day": raw["exploited_day"]}})
        elif kind == "scan":
            if set(ev.keys()) != {"t", "deployment_id", "day", "packages", "idem"}:
                raise ReplayError("legacy scan event has wrong fields")
            packages = ev["packages"]
            if not isinstance(packages, list):
                raise ReplayError("legacy scan packages must be a list")
            widened = []
            for item in packages:
                if not isinstance(item, dict) or set(item.keys()) != {"package", "version"}:
                    raise ReplayError("legacy scan package has wrong fields")
                widened.append({"ecosystem": "plain", "package": item["package"],
                                "version": item["version"]})
            upgraded.append({"t": "scan", "deployment_id": ev["deployment_id"],
                             "day": ev["day"], "packages": widened, "idem": ev["idem"]})
        elif kind == "plan":
            if set(ev.keys()) != {"t", "plan", "idem"} or not isinstance(ev["plan"], dict):
                raise ReplayError("legacy plan event has wrong fields")
            plan = ev["plan"]
            if set(plan.keys()) != {"day", "slots", "upgrades"} or \
                    not isinstance(plan["upgrades"], list):
                raise ReplayError("legacy plan payload has wrong fields")
            widened = []
            for upgrade in plan["upgrades"]:
                if not isinstance(upgrade, dict) or set(upgrade.keys()) != {
                        "deployment_id", "package", "version"}:
                    raise ReplayError("legacy plan upgrade has wrong fields")
                widened.append({"deployment_id": upgrade["deployment_id"],
                                "ecosystem": "plain", "package": upgrade["package"],
                                "version": upgrade["version"]})
            upgraded.append({"t": "plan", "idem": ev["idem"], "plan": {
                "day": plan["day"], "slots": plan["slots"], "upgrades": widened}})
        elif kind in ("exploited", "change", "token", "refusal"):
            upgraded.append(ev)
        else:
            raise ReplayError(f"legacy event type {kind!r} is not from a stage-1 service")
    return upgraded
