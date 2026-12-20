"""Domain state and deterministic event application for Exposure stage 3.

Stage 2's ecosystems/version/yank/freeze/shared-slot model plus release
requirements, requirement graphs (`via`) and copy-on-write per-day views for
as-of reads of exposures, summaries and deployments.
"""
from __future__ import annotations

import functools
import heapq
from bisect import bisect_left, bisect_right
from operator import itemgetter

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


def requirement_holds(ecosystem: str, version_text, introduced, fixed) -> bool:
    if version_text is None:
        return False
    key = order_key(ecosystem, version_text)
    return ((introduced is None or key >= introduced)
            and (fixed is None or key < fixed))


class View:
    """Read-only snapshot of the view-related containers at the end of one day."""

    __slots__ = ("deployments", "open_exposures", "advisories",
                 "advisories_by_package")

    def __init__(self, deployments, open_exposures, advisories, advisories_by_package):
        self.deployments = deployments
        self.open_exposures = open_exposures
        self.advisories = advisories
        self.advisories_by_package = advisories_by_package


class PlanContext:
    """Per-plan cached deployment requirement/release information for fast searches."""

    __slots__ = ("state", "view", "dep_cache", "newer_cache", "feasible_cache",
                 "reverse_cache", "forward_cache")

    def __init__(self, state, view):
        self.state = state
        self.view = view
        self.dep_cache = {}
        self.newer_cache = {}
        self.feasible_cache = {}
        self.reverse_cache = {}
        self.forward_cache = {}

    def dep_info(self, deployment_id: str):
        cached = self.dep_cache.get(deployment_id)
        if cached is not None:
            return cached
        dep = self.view.deployments.get(deployment_id)
        running = {}
        reverse = {}
        if dep is not None:
            for pkg, text in dep["packages"].items():
                version_key = order_key(pkg[0], text)
                running[pkg] = (text, version_key)
                record = self.state.releases.get(pkg, {}).get(version_key)
                if record is not None:
                    for dep_key, introduced, fixed in record.get("_req_parsed", ()):
                        reverse.setdefault(dep_key, []).append((pkg, introduced, fixed))
        cached = (running, reverse)
        self.dep_cache[deployment_id] = cached
        return cached

    def release_feasible(self, deployment_id: str, pkg: tuple[str, str],
                         version_key) -> bool:
        """A release requiring a package the deployment does not run can never be
        part of a rule-3-valid upgrade set (absent packages cannot be upgraded)."""
        cache_key = (deployment_id, pkg, version_key)
        cached = self.feasible_cache.get(cache_key)
        if cached is not None:
            return cached
        running, _reverse = self.dep_info(deployment_id)
        record = self.state.releases.get(pkg, {}).get(version_key)
        result = record is not None
        if result:
            for dep_key, _intro, _fixed in record.get("_req_parsed", ()):
                if dep_key not in running:
                    result = False
                    break
        self.feasible_cache[cache_key] = result
        return result

    def newer_list(self, pkg: tuple[str, str], running_text: str):
        cache_key = (pkg, running_text)
        cached = self.newer_cache.get(cache_key)
        if cached is None:
            running_key = order_key(pkg[0], running_text)
            keys, records = self.state.version_lists(pkg)
            cached = [(version_key, record["version"])
                      for version_key, record in zip(keys, records)
                      if not record["yanked"] and version_key > running_key]
            self.newer_cache[cache_key] = cached
        return cached

    def reverse_map(self, deployment_id: str):
        cached = self.reverse_cache.get(deployment_id)
        if cached is not None:
            return cached
        running, _reverse = self.dep_info(deployment_id)
        rev = {}
        for holder, (_text, version_key) in running.items():
            record = self.state.releases.get(holder, {}).get(version_key)
            if record is not None:
                for dep_key, _introduced, _fixed in record.get("_req_parsed", ()):
                    if dep_key in running:
                        rev.setdefault(dep_key, []).append(holder)
        self.reverse_cache[deployment_id] = rev
        return rev

    def forward_edges(self, deployment_id: str, package_key):
        key = (deployment_id, package_key)
        cached = self.forward_cache.get(key)
        if cached is not None:
            return cached
        running, _reverse = self.dep_info(deployment_id)
        base = running.get(package_key)
        out = []
        if base is not None:
            seen = set()
            for version_key, _text in self.newer_list(package_key, base[0]):
                record = self.state.releases.get(package_key, {}).get(version_key)
                if record is None:
                    continue
                for dep_key, introduced, fixed in record.get("_req_parsed", ()):
                    if dep_key in seen:
                        continue
                    dep_base = running.get(dep_key)
                    if dep_base is None:
                        continue
                    dep_key_v = dep_base[1]
                    if ((introduced is not None and dep_key_v < introduced) or
                            (fixed is not None and dep_key_v >= fixed)):
                        seen.add(dep_key)
                        out.append(dep_key)
        cached = tuple(out)
        self.forward_cache[key] = cached
        return cached

    def rule3_problem(self, deployment_id: str, moved: dict):
        """moved: package key -> (version key, version text), including existing plan
        upgrades for the deployment plus proposed upgrades. Returns the first broken
        requirement (holder package key, required package key, introduced, fixed) or
        None."""
        running, reverse = self.dep_info(deployment_id)
        # 1) every requirement of a moved package's new release
        for pkg, (version_key, _text) in moved.items():
            record = self.state.releases.get(pkg, {}).get(version_key)
            if record is None:
                continue
            for dep_key, introduced, fixed in record.get("_req_parsed", ()):
                if dep_key in moved:
                    dep_key_v = moved[dep_key][0]
                else:
                    base = running.get(dep_key)
                    dep_key_v = base[1] if base is not None else None
                if dep_key_v is None or \
                        (introduced is not None and dep_key_v < introduced) or \
                        (fixed is not None and dep_key_v >= fixed):
                    return pkg, dep_key, introduced, fixed
        # 2) requirements of unmoved running holders on a moved package
        for dep_key, (version_key, _text) in moved.items():
            for holder, introduced, fixed in reverse.get(dep_key, ()):
                if holder in moved:
                    continue
                if ((introduced is not None and version_key < introduced) or
                        (fixed is not None and version_key >= fixed)):
                    return holder, dep_key, introduced, fixed
        return None


class State:
    """All state of one Exposure stage-3 service."""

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
        self.views: dict[int, View] = {}
        self.view_days: list[int] = []
        self.view_day: int = 0
        self.history_floor: int = 0
        self._bundle_cache: dict = {}
        self._weights_cache: dict = {}
        self._candidate_version_cache: dict = {}
        self._pkg_revision: dict = {}
        self._closure_cache: dict = {}
        self._span_cache: dict = {}
        self._view_revision: int = 0
        self._plan_prep_cache: dict = {}
        self._profile_rev: int = -1
        self._profile_thresholds: list = []
        self._adv_info_rev: int = -1
        self._adv_info: dict = {}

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
        self.history_floor = 0
        self._bundle_cache = {}
        self._weights_cache = {}
        self._candidate_version_cache = {}
        self._pkg_revision = {}
        self._closure_cache = {}
        self._span_cache = {}
        self._plan_prep_cache = {}
        self._profile_rev = -1
        self._profile_thresholds = []
        self._adv_info_rev = -1
        self._adv_info = {}
        self._view_revision += 1
        self.views = {0: View(self.deployments, self.open_exposures,
                              self.advisories, self.advisories_by_package)}
        self.view_days = [0]
        self.view_day = 0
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

    def _ensure_view(self, day: int) -> None:
        """Make `day` the current copy-on-write view day, freezing earlier days."""
        if day < self.view_day:
            raise ReplayError("view event day moves backwards")
        if day > self.view_day:
            self.deployments = dict(self.deployments)
            self.open_exposures = dict(self.open_exposures)
            self.advisories = dict(self.advisories)
            self.advisories_by_package = dict(self.advisories_by_package)
            self.view_day = day
            self.views[day] = View(self.deployments, self.open_exposures,
                                   self.advisories, self.advisories_by_package)
            self.view_days.append(day)

    def view_at(self, day: int) -> View:
        index = bisect_right(self.view_days, day) - 1
        if index < 0:
            return View(self.deployments, self.open_exposures,
                        self.advisories, self.advisories_by_package)
        return self.views[self.view_days[index]]

    def _current_view(self) -> View:
        if not self.view_days:
            return View(self.deployments, self.open_exposures,
                        self.advisories, self.advisories_by_package)
        return self.views[self.view_days[-1]]

    def release_requires_parsed(self, package_key: tuple[str, str], version_text: str):
        """Parsed requirements of the release matching version_text by same-version order."""
        ecosystem = package_key[0]
        record = self.releases.get(package_key, {}).get(order_key(ecosystem, version_text))
        if record is None:
            return []
        return record.get("_req_parsed", [])

    def tops_for(self, view: View, deployment_id: str) -> dict:
        """package key -> sorted top-level package names reaching it (world_3.tops)."""
        dep = view.deployments.get(deployment_id)
        running = dep["packages"] if dep is not None else {}
        edges = {}
        for key, version in running.items():
            edges[key] = [dep_key for dep_key, _, _ in
                          self.release_requires_parsed(key, version)
                          if dep_key in running]
        required = set()
        for found in edges.values():
            required.update(found)
        via_sets = {key: set() for key in running}
        for top in sorted(set(running) - required):
            name = top[1]
            seen = set()
            stack = [top]
            while stack:
                key = stack.pop()
                if key not in seen:
                    seen.add(key)
                    via_sets[key].add(name)
                    stack.extend(edges[key])
        return {key: sorted(names) for key, names in via_sets.items()}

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

    def deployment_public(self, deployment_id: str, view: View | None = None) -> dict:
        dep = (view.deployments if view is not None else self.deployments)[deployment_id]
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

    def exposure_public(self, exposure: dict, view: View | None = None,
                        as_of: int | None = None, via: list | None = None) -> dict:
        source = view if view is not None else self._current_view()
        adv = source.advisories[exposure["advisory_id"]]
        day = as_of if as_of is not None else self.highest_day
        exploited_day = adv["exploited_day"]
        exploited = exploited_day is not None and exploited_day <= day
        if via is None:
            via = self.tops_for(source, exposure["deployment_id"]).get(
                (exposure["ecosystem"], exposure["package"]), [])
        return {
            "deployment_id": exposure["deployment_id"],
            "advisory_id": exposure["advisory_id"],
            "ecosystem": exposure["ecosystem"],
            "package": exposure["package"],
            "version": exposure["version"],
            "via": list(via),
            "opened_day": exposure["opened_day"],
            "fix_by": exposure["fix_by"],
            "exploited": exploited,
            "overdue": day > exposure["fix_by"],
        }

    def summary(self, as_of: int | None = None) -> dict:
        if as_of is None and self._summary_cache is not None:
            return dict(self._summary_cache)
        if as_of is None:
            source = self._current_view()
            day = self.highest_day
        else:
            source = self.view_at(as_of)
            day = as_of
        open_count = overdue = exploited_open = risk = 0
        for dep_id, exposures in source.open_exposures.items():
            criticality = source.deployments[dep_id]["criticality"]
            for advisory_id, exposure in exposures.items():
                adv = source.advisories[advisory_id]
                open_count += 1
                late = day > exposure["fix_by"]
                exploited_day = adv["exploited_day"]
                exploited_flag = exploited_day is not None and exploited_day <= day
                if late:
                    overdue += 1
                if exploited_flag:
                    exploited_open += 1
                exploited_factor = 10 if exploited_flag else 1
                late_factor = 5 if late else 1
                risk += criticality * adv["severity"] * exploited_factor * late_factor
        result = {"day": day, "open_exposures": open_count, "overdue": overdue,
                  "exploited_open": exploited_open, "risk": risk}
        if as_of is None:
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
        ecosystem = package_key[0]
        running = dep["packages"].get(package_key)
        if running is None:
            return None
        running_key = order_key(ecosystem, running)
        version_cache_key = (package_key, running_key,
                             self._pkg_revision.get(package_key, 0))
        cached_versions = self._candidate_version_cache.get(version_cache_key)
        if cached_versions is None:
            keys, records = self.version_lists(package_key)
            start = bisect_right(keys, running_key)
            if start >= len(keys):
                self._candidate_version_cache[version_cache_key] = ([], [])
                return None
            cand_keys = []
            cand_texts = []
            for index in range(start, len(keys)):
                record = records[index]
                if not record["yanked"]:
                    cand_keys.append(keys[index])
                    cand_texts.append(record["version"])
            cached_versions = (cand_keys, cand_texts)
            if len(self._candidate_version_cache) > 5000:
                self._candidate_version_cache.clear()
            self._candidate_version_cache[version_cache_key] = cached_versions
        cand_keys, cand_texts = cached_versions
        count = len(cand_keys)
        if count == 0:
            return None
        diff_weight = [0] * (count + 1)
        diff_covered = [0] * (count + 1)
        total_weight = 0
        for adv, weight in weighted_advisories:
            total_weight += weight
            span_key = (version_cache_key, adv["advisory_id"])
            spans = self._span_cache.get(span_key)
            if spans is None:
                parsed = adv["_parsed"]
                if len(parsed) == 1:
                    introduced, fixed = parsed[0]
                    lo = 0 if introduced is None else bisect_left(cand_keys, introduced)
                    hi = count if fixed is None else bisect_left(cand_keys, fixed)
                    spans = ((lo, hi),) if lo < hi else ()
                else:
                    found = []
                    for introduced, fixed in parsed:
                        lo = 0 if introduced is None else bisect_left(cand_keys, introduced)
                        hi = count if fixed is None else bisect_left(cand_keys, fixed)
                        if lo < hi:
                            found.append((lo, hi))
                    if len(found) > 1:
                        found.sort()
                        merged = []
                        for lo, hi in found:
                            if merged and lo <= merged[-1][1]:
                                if hi > merged[-1][1]:
                                    merged[-1] = (merged[-1][0], hi)
                            else:
                                merged.append((lo, hi))
                        found = merged
                    spans = tuple(found)
                if len(self._span_cache) > 20000:
                    self._span_cache.clear()
                self._span_cache[span_key] = spans
            for lo, hi in spans:
                diff_weight[lo] -= weight
                diff_weight[hi] += weight
                diff_covered[lo] -= 1
                diff_covered[hi] += 1
        out = []
        running_weight = total_weight
        running_covered = len(weighted_advisories)
        for index in range(count):
            running_weight += diff_weight[index]
            running_covered += diff_covered[index]
            if running_covered > 0:
                out.append((cand_keys[index], cand_texts[index], running_weight))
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

    def _find_bundle(self, deployment_id: str, initial_chosen: dict,
                     existing_for_dep: dict, plan_groups: set, plain_count: int,
                     cost_cur: int, slots: int, ctx: PlanContext,
                     newest_first: bool = True, max_states: int | None = None):
        """Find a rule-3-valid set of upgrades for one deployment containing
        `initial_chosen` (package key -> (version key, version text)), disjoint from
        `existing_for_dep`, within the remaining slot budget. Returns the chosen dict
        or None. Complete DFS with memo unless `max_states` is given (fast mode)."""
        dep = ctx.view.deployments[deployment_id]
        running = dep["packages"]
        existing_moved = {pkg: (rec["version_key"], rec["version"])
                          for pkg, rec in existing_for_dep.items()}

        def added_cost(chosen):
            extra = 0
            local_groups = set()
            for pkg, (vk, _text) in chosen.items():
                if pkg in existing_for_dep:
                    continue
                if pkg[0] == "plain":
                    extra += 1
                else:
                    group = (pkg[0], pkg[1], vk)
                    if group not in plan_groups and group not in local_groups:
                        local_groups.add(group)
                        extra += 1
            return extra

        def newer_for(pkg):
            if pkg in existing_for_dep:
                return []
            version = running.get(pkg)
            if version is None:
                return []
            cached = ctx.newer_list(pkg, version)
            return list(reversed(cached)) if newest_first else cached

        seen = set()

        def search(chosen):
            if max_states is not None and len(seen) >= max_states:
                return None
            state_key = frozenset((pkg, vk) for pkg, (vk, _text) in chosen.items())
            if state_key in seen:
                return None
            seen.add(state_key)
            if cost_cur + added_cost(chosen) > slots:
                return None
            moved = dict(existing_moved)
            for pkg, (vk, text) in chosen.items():
                moved[pkg] = (vk, text)
            problem = ctx.rule3_problem(deployment_id, moved)
            if problem is None:
                return chosen
            holder, dep_key, introduced, fixed = problem
            options = []
            if dep_key not in chosen and dep_key not in existing_for_dep:
                for vk, text in newer_for(dep_key):
                    if ((introduced is None or vk >= introduced) and
                            (fixed is None or vk < fixed) and
                            ctx.release_feasible(deployment_id, dep_key, vk)):
                        options.append((dep_key, (vk, text)))
            if holder not in chosen and holder not in existing_for_dep:
                dep_entry = moved.get(dep_key)
                dep_vk = dep_entry[0] if dep_entry is not None else None
                for vk, text in newer_for(holder):
                    if not ctx.release_feasible(deployment_id, holder, vk):
                        continue
                    record = self.releases.get(holder, {}).get(vk)
                    if record is not None:
                        bad = False
                        for req_dep, r_intro, r_fixed in record.get("_req_parsed", ()):
                            if req_dep == dep_key and (
                                    dep_vk is None or
                                    (r_intro is not None and dep_vk < r_intro) or
                                    (r_fixed is not None and dep_vk >= r_fixed)):
                                bad = True
                                break
                        if bad:
                            continue
                    options.append((holder, (vk, text)))
            for pkg, target in options:
                found = search({**chosen, pkg: target})
                if found is not None:
                    return found
            return None

        return search(dict(initial_chosen))

    def compute_plan(self, day: int, slots: int) -> list[dict]:
        """Stage-3 requirement-aware shared-slot greedy planner.

        Descriptors are evaluated lazily: each (deployment, package) gets a cheap
        closed-weight upper bound over its requirement-repair closure, and exact
        requirement bundles/gains are computed only while the remaining upper bounds
        can still enter or improve the plan.  Bundles are tried in descending closed
        weight (tie newest) and actions applied greedily with shared-slot costing /
        revalidation; rule 4 completes when cost < slots.  Output is ordered by
        slot-group closed weight on the plan day desc, then deployment_id, ecosystem,
        package (lead ruling 8)."""
        if slots <= 0:
            return []
        view = self._current_view()
        eligible = [dep_id for dep_id, dep in view.deployments.items()
                    if (day % 7) in dep["windows"] and not self.is_frozen(dep_id, day)]
        if not eligible:
            return []
        open_by_dep = view.open_exposures
        ctx = PlanContext(self, view)
        _missing = object()

        # ---- per-deployment weight/bundle preparation (one pass over exposures) ----
        # All exposure weights are constant between consecutive late/exploit
        # threshold days, so prepared per-deployment exposure views are shared
        # across plan days with the same view revision and weight profile.
        if self._profile_rev != self._view_revision:
            thresholds = set()
            for exposures in open_by_dep.values():
                for exposure in exposures.values():
                    thresholds.add(exposure["fix_by"] + 1)
            for adv in view.advisories.values():
                exploited = adv["exploited_day"]
                if exploited is not None:
                    thresholds.add(exploited)
            self._profile_thresholds = sorted(thresholds)
            self._profile_rev = self._view_revision
        profile_key = bisect_right(self._profile_thresholds, day)
        if self._adv_info_rev != self._view_revision:
            adv_info = {}
            for aid, adv in view.advisories.items():
                adv_info[aid] = ((adv["ecosystem"], adv["package"]),
                                 adv["severity"], adv["exploited_day"])
            self._adv_info = adv_info
            self._adv_info_rev = self._view_revision
        adv_info = self._adv_info
        prep_cache = self._plan_prep_cache
        prepared = {}
        for dep_id in eligible:
            dep = view.deployments[dep_id]
            open_exp = open_by_dep.get(dep_id)
            if not open_exp:
                continue
            cache_key = (self._view_revision, profile_key, dep_id)
            base_prep = prep_cache.get(cache_key)
            if base_prep is None:
                crit = dep["criticality"]
                dep_pkgs = dep["packages"]
                pkg_total = {}
                for advisory_id, exposure in open_exp.items():
                    pkg, severity, exploited = adv_info[advisory_id]
                    if pkg not in dep_pkgs:
                        continue
                    factor = 10 if (exploited is not None and exploited <= day) else 1
                    if day > exposure["fix_by"]:
                        factor *= 5
                    pkg_total[pkg] = pkg_total.get(pkg, 0) + crit * severity * factor
                base_prep = {
                    "by_package": {},
                    "pkg_total": pkg_total,
                    "run_sig": tuple(sorted(dep_pkgs.items())),
                }
                if len(prep_cache) > 30000:
                    prep_cache.clear()
                prep_cache[cache_key] = base_prep
            dep_pkgs = dep["packages"]
            prepared[dep_id] = {
                "by_package": base_prep["by_package"],
                "pkg_total": base_prep["pkg_total"],
                "run_sig": base_prep["run_sig"],
                "req_sig": tuple((key, self._pkg_revision.get(key, 0))
                                 for key in sorted(dep_pkgs)),
            }

        def weighted_for(dep_id: str, pkg):
            prep = prepared[dep_id]
            weighted = prep["by_package"].get(pkg)
            if weighted is not None:
                return weighted
            dep = view.deployments[dep_id]
            crit = dep["criticality"]
            open_exp = open_by_dep.get(dep_id, {})
            weighted = []
            for advisory_id in view.advisories_by_package.get(pkg, ()):
                exposure = open_exp.get(advisory_id)
                if exposure is None:
                    continue
                adv = view.advisories[advisory_id]
                exploited = adv["exploited_day"]
                factor = 10 if (exploited is not None and exploited <= day) else 1
                if day > exposure["fix_by"]:
                    factor *= 5
                weighted.append((adv, crit * adv["severity"] * factor))
            prep["by_package"][pkg] = weighted
            return weighted

        def closure_for(dep_id: str, pkg, running_sig, req_sig):
            """Upper-bound package closure for bundles begun by moving `pkg`.

            Any package moved by requirement repair is reachable from the initial
            package through either (a) a requirement of a newer release that does
            not hold on the running version (forward repair) or (b) a running
            requirement of an unmoved holder on a moved package (reverse repair).
            """
            cache_key = (running_sig, req_sig, pkg)
            cached = self._closure_cache.get(cache_key)
            if cached is not None:
                return cached
            reverse = ctx.reverse_map(dep_id)
            seen = {pkg}
            stack = [pkg]
            result = []
            while stack:
                current = stack.pop()
                result.append(current)
                for dep_key in ctx.forward_edges(dep_id, current):
                    if dep_key not in seen:
                        seen.add(dep_key)
                        stack.append(dep_key)
                for holder in reverse.get(current, ()):
                    if holder not in seen:
                        seen.add(holder)
                        stack.append(holder)
            cached = tuple(result)
            if len(self._closure_cache) > 20000:
                self._closure_cache.clear()
            self._closure_cache[cache_key] = cached
            return cached

        # ---- lazy action evaluation -------------------------------------------------
        single_gain_cache = {}

        def single_gain(dep_id: str, pkg, version_key) -> int:
            key = (dep_id, pkg, version_key)
            cached = single_gain_cache.get(key, _missing)
            if cached is not _missing:
                return cached
            dep = view.deployments[dep_id]
            if pkg not in dep["packages"]:
                single_gain_cache[key] = 0
                return 0
            open_exp = open_by_dep.get(dep_id, {})
            crit = dep["criticality"]
            total = 0
            for advisory_id in view.advisories_by_package.get(pkg, ()):
                adv = view.advisories[advisory_id]
                old = open_exp.get(advisory_id)
                old_holds = old is not None
                new_holds = False
                for introduced, fixed in adv["_parsed"]:
                    if (introduced is None or version_key >= introduced) and \
                            (fixed is None or version_key < fixed):
                        new_holds = True
                        break
                if old_holds:
                    if not new_holds:
                        exploited = adv["exploited_day"]
                        factor = 10 if (exploited is not None and exploited <= day) else 1
                        if day > old["fix_by"]:
                            factor *= 5
                        total += crit * adv["severity"] * factor
                elif new_holds:
                    exploited = adv["exploited_day"]
                    factor = 10 if (exploited is not None and exploited <= day) else 1
                    total -= crit * adv["severity"] * factor
            single_gain_cache[key] = total
            return total

        def gain_keys(dep_id: str, moved_keys: dict) -> int:
            total = 0
            for pkg, (version_key, _text) in moved_keys.items():
                total += single_gain(dep_id, pkg, version_key)
            return total

        empty_existing = {}

        def evaluate(dep_id: str, pkg):
            dep = view.deployments[dep_id]
            prep = prepared[dep_id]
            if pkg not in prep["pkg_total"]:
                return None
            weighted = weighted_for(dep_id, pkg)
            if not weighted:
                return None
            weights_key = (pkg, dep["packages"].get(pkg),
                           self._pkg_revision.get(pkg, 0),
                           tuple(sorted((adv["advisory_id"], weight)
                                        for adv, weight in weighted)))
            closed = self._weights_cache.get(weights_key, _missing)
            if closed is _missing:
                closed = self._candidate_weights(dep, dep_id, pkg, weighted, day)
                if closed is not None:
                    if len(self._weights_cache) > 60000:
                        self._weights_cache.clear()
                    self._weights_cache[weights_key] = closed
            if not closed:
                return None
            candidates = sorted(closed, key=itemgetter(2, 0), reverse=True)
            bundle = None
            target_text = None
            running_sig = prep["run_sig"]
            req_sig = prep["req_sig"]
            for version_key, version_text, _weight in candidates:
                cache_key = (running_sig, req_sig, pkg, version_key, slots)
                found = self._bundle_cache.get(cache_key, _missing)
                if found is _missing:
                    if not ctx.release_feasible(dep_id, pkg, version_key):
                        found = None
                    else:
                        found = self._find_bundle(
                            dep_id, {pkg: (version_key, version_text)}, empty_existing,
                            set(), 0, 0, slots, ctx, newest_first=True, max_states=120)
                    if len(self._bundle_cache) > 60000:
                        self._bundle_cache.clear()
                    self._bundle_cache[cache_key] = found
                if found is not None:
                    bundle = found
                    target_text = version_text
                    break
            if bundle is None:
                return None
            est_gain = gain_keys(dep_id, bundle)
            est_cost = 0
            seen_groups = set()
            for p, (vk, _text) in bundle.items():
                if p[0] == "plain":
                    est_cost += 1
                else:
                    group = (p[0], p[1], vk)
                    if group not in seen_groups:
                        seen_groups.add(group)
                        est_cost += 1
            score = est_gain / max(1, est_cost)
            return {
                "dep_id": dep_id, "pkg": pkg, "bundle": bundle,
                "est_gain": est_gain, "est_cost": est_cost, "score": score,
                "target_text": target_text,
            }

        desc_heap = []
        for dep_id in eligible:
            prep = prepared.get(dep_id)
            if prep is None:
                continue
            pkg_total = prep["pkg_total"]
            running_sig = prep["run_sig"]
            req_sig = prep["req_sig"]
            for pkg in prep["pkg_total"]:
                # A bundle's precompute cost is its number of moved packages, and
                # each moved package contributes at most its open weight Wq, so
                # score = gain / cost <= max(Wq over the repair closure).
                upper = 0
                for member in closure_for(dep_id, pkg, running_sig, req_sig):
                    member_weight = pkg_total.get(member, 0)
                    if member_weight > upper:
                        upper = member_weight
                desc_heap.append((-upper, dep_id, pkg))
        heapq.heapify(desc_heap)

        action_heap = []
        action_seq = 0

        def lazy_next():
            nonlocal action_seq
            while True:
                if action_heap:
                    best_score = -action_heap[0][0][0]
                    if not desc_heap or -desc_heap[0][0] < best_score:
                        return heapq.heappop(action_heap)[2]
                if desc_heap:
                    _neg_upper, dep_id, pkg = heapq.heappop(desc_heap)
                    action = evaluate(dep_id, pkg)
                    if action is not None:
                        action_seq += 1
                        key = (-action["score"], -action["est_gain"],
                               action["dep_id"], action["pkg"][0],
                               action["pkg"][1], action["target_text"])
                        heapq.heappush(action_heap, (key, action_seq, action))
                    continue
                if action_heap:
                    return heapq.heappop(action_heap)[2]
                return None

        # ---- apply actions greedily -------------------------------------------------
        plan_by_dep = {}
        plan_groups = set()
        plain_count = 0
        cost_cur = 0

        def added_cost_for(dep_id, additions):
            existing = plan_by_dep.get(dep_id, {})
            extra = 0
            local_groups = set()
            for pkg, (vk, _text) in additions.items():
                if pkg in existing:
                    continue
                if pkg[0] == "plain":
                    extra += 1
                else:
                    group = (pkg[0], pkg[1], vk)
                    if group not in plan_groups and group not in local_groups:
                        local_groups.add(group)
                        extra += 1
            return extra, local_groups

        def attempt(action):
            nonlocal plain_count, cost_cur
            dep_id = action["dep_id"]
            existing = plan_by_dep.get(dep_id, {})
            if action["pkg"] in existing:
                return "skip"
            additions = {}
            for pkg, (vk, text) in action["bundle"].items():
                if pkg in existing:
                    if existing[pkg]["version_key"] != vk:
                        return "skip"
                    continue
                additions[pkg] = (vk, text)
            if not additions:
                return "skip"
            extra, local_groups = added_cost_for(dep_id, additions)
            if cost_cur + extra > slots:
                return "skip"
            moved_keys = {pkg: (rec["version_key"], rec["version"])
                          for pkg, rec in existing.items()}
            existing_keys = dict(moved_keys)
            for pkg, (vk, text) in additions.items():
                moved_keys[pkg] = (vk, text)
            if ctx.rule3_problem(dep_id, moved_keys) is not None:
                return "skip"
            delta_gain = gain_keys(dep_id, moved_keys) - gain_keys(dep_id, existing_keys)
            if (extra > 0 and delta_gain <= 0) or (extra == 0 and delta_gain < 0):
                return "skip"
            book = plan_by_dep.setdefault(dep_id, {})
            for pkg, (vk, text) in additions.items():
                book[pkg] = {"ecosystem": pkg[0], "package": pkg[1],
                             "version": text, "version_key": vk}
                if pkg[0] == "plain":
                    plain_count += 1
                else:
                    plan_groups.add((pkg[0], pkg[1], vk))
            cost_cur = plain_count + len(plan_groups)
            return "applied"

        pruned_for_full_budget = False
        while True:
            action = lazy_next()
            if action is None:
                break
            attempt(action)
            if cost_cur >= slots:
                if not plan_groups:
                    # Any remaining action needs a new plain slot or non-plain group.
                    break
                if not pruned_for_full_budget:
                    allowed_pkgs = {(eco, pkg) for eco, pkg, _vk in plan_groups}
                    desc_heap[:] = [entry for entry in desc_heap
                                    if entry[2] in allowed_pkgs]
                    heapq.heapify(desc_heap)
                    action_heap[:] = [entry for entry in action_heap
                                      if entry[2]["pkg"] in allowed_pkgs]
                    heapq.heapify(action_heap)
                    pruned_for_full_budget = True

        # ---- rule 4 completion when cost < slots -----------------------------------
        if cost_cur < slots:
            ranked = []
            for dep_id in eligible:
                prep = prepared.get(dep_id)
                if prep is None:
                    continue
                open_exp = open_by_dep.get(dep_id, {})
                dep = view.deployments[dep_id]
                crit = dep["criticality"]
                for advisory_id, exposure in open_exp.items():
                    adv = view.advisories[advisory_id]
                    pkg = (adv["ecosystem"], adv["package"])
                    if pkg not in prep["pkg_total"]:
                        continue
                    exploited = adv["exploited_day"]
                    factor = 10 if (exploited is not None and exploited <= day) else 1
                    if day > exposure["fix_by"]:
                        factor *= 5
                    weight = crit * adv["severity"] * factor
                    ranked.append((-weight, dep_id, advisory_id, pkg))
            ranked.sort()
            while cost_cur < slots:
                added_any = False
                for _negw, dep_id, advisory_id, pkg in ranked:
                    existing = plan_by_dep.get(dep_id, {})
                    if pkg in existing:
                        continue
                    dep = view.deployments[dep_id]
                    running_version = dep["packages"].get(pkg)
                    if running_version is None:
                        continue
                    adv = view.advisories[advisory_id]
                    keys, records = self.version_lists(pkg)
                    running_key = order_key(pkg[0], running_version)
                    closers = [(vk, rec) for vk, rec in zip(keys, records)
                               if not rec["yanked"] and vk > running_key
                               and not inside_parsed(vk, adv["_parsed"])]
                    if not closers:
                        continue
                    closers.reverse()  # prefer newest target
                    bundle = None
                    for vk, rec in closers:
                        bundle = self._find_bundle(
                            dep_id, {pkg: (vk, rec["version"])}, existing,
                            plan_groups, plain_count, cost_cur, slots, ctx,
                            newest_first=True)
                        if bundle is not None:
                            break
                    if bundle is None:
                        continue
                    # apply directly (search already checked rule 3 and slot cost)
                    additions = {}
                    conflict = False
                    for p, (vk, text) in bundle.items():
                        if p in existing:
                            if existing[p]["version_key"] != vk:
                                conflict = True
                                break
                            continue
                        additions[p] = (vk, text)
                    if conflict or not additions:
                        continue
                    book = plan_by_dep.setdefault(dep_id, {})
                    for p, (vk, text) in additions.items():
                        book[p] = {"ecosystem": p[0], "package": p[1],
                                   "version": text, "version_key": vk}
                        if p[0] == "plain":
                            plain_count += 1
                        else:
                            plan_groups.add((p[0], p[1], vk))
                    cost_cur = plain_count + len(plan_groups)
                    added_any = True
                    break
                if not added_any:
                    break

        # ---- output in lead-ruling-8 order -----------------------------------------
        shared_group_weights = {}
        rows = []
        for dep_id, book in plan_by_dep.items():
            for pkg, rec in book.items():
                version_key = rec["version_key"]
                closed_weight = 0
                for adv, weight in weighted_for(dep_id, pkg):
                    if not inside_parsed(version_key, adv["_parsed"]):
                        closed_weight += weight
                if pkg[0] == "plain":
                    group_weight = closed_weight
                    group_key = None
                else:
                    group_key = (pkg[0], pkg[1], version_key)
                    shared_group_weights[group_key] = \
                        shared_group_weights.get(group_key, 0) + closed_weight
                    group_weight = 0
                rows.append({"deployment_id": dep_id, "ecosystem": pkg[0],
                             "package": pkg[1], "version": rec["version"],
                             "_plain": pkg[0] == "plain", "_group": group_key,
                             "_gw": group_weight})
        for row in rows:
            if not row["_plain"]:
                row["_gw"] = shared_group_weights[row["_group"]]
        rows.sort(key=lambda r: (-r["_gw"], r["deployment_id"], r["ecosystem"],
                                 r["package"], r["version"]))
        return [{"deployment_id": row["deployment_id"],
                 "ecosystem": row["ecosystem"], "package": row["package"],
                 "version": row["version"]} for row in rows]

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
                requires_public = []
                requires_parsed = []
                for requirement in release["requires"]:
                    rng = requirement["range"]
                    introduced = rng["introduced"]
                    fixed = rng["fixed"]
                    requires_public.append({
                        "package": requirement["package"],
                        "range": {"introduced": introduced, "fixed": fixed},
                    })
                    requires_parsed.append((
                        (ecosystem, requirement["package"]),
                        order_key(ecosystem, introduced) if introduced is not None else None,
                        order_key(ecosystem, fixed) if fixed is not None else None,
                    ))
                book[version_key] = {"version": version, "day": day, "yanked": False,
                                     "requires": requires_public,
                                     "_req_parsed": requires_parsed}
                self._version_cache.pop((ecosystem, package), None)
                pkg_key = (ecosystem, package)
                self._pkg_revision[pkg_key] = self._pkg_revision.get(pkg_key, 0) + 1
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
                self._ensure_view(public["published_day"])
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
                self._ensure_view(day)
                updated = dict(self.advisories[advisory_id])
                updated["exploited_day"] = day
                self.advisories[advisory_id] = updated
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
                self._ensure_view(checked["day"])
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
                self._ensure_view(checked["day"])
                updated = dict(self.deployments[deployment_id])
                if "criticality" in checked:
                    updated["criticality"] = checked["criticality"]
                if "windows" in checked:
                    updated["windows"] = list(checked["windows"])
                self.deployments[deployment_id] = updated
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
                self._pkg_revision[package_key] = self._pkg_revision.get(package_key, 0) + 1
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
        if kind in ("advisory", "exploited", "scan", "change"):
            self._view_revision += 1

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
        existing = self.advisories_by_package.get(package_key, [])
        self.advisories_by_package[package_key] = [*existing, public["advisory_id"]]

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
                updated_map = dict(self.open_exposures.get(deployment_id, {}))
                updated_map[advisory_id] = {
                    "deployment_id": deployment_id,
                    "advisory_id": advisory_id,
                    "ecosystem": ecosystem,
                    "package": package,
                    "version": version,
                    "opened_day": day,
                    "fix_by": fix_by(day, public["severity"]),
                }
                self.open_exposures[deployment_id] = updated_map

    def _apply_scan(self, deployment_id: str, day: int, packages: list[dict]) -> None:
        dep = self.deployments[deployment_id]
        new_packages = {(item["ecosystem"], item["package"]): item["version"]
                        for item in packages}
        old_map = self.open_exposures.get(deployment_id, {})
        exposures = dict(old_map)
        for advisory_id in list(exposures.keys()):
            adv = self.advisories[advisory_id]
            package_key = (adv["ecosystem"], adv["package"])
            version = new_packages.get(package_key)
            if version is not None and inside_parsed(
                    order_key(adv["ecosystem"], version), adv["_parsed"]):
                exposures[advisory_id] = {**exposures[advisory_id], "version": version}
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
        self.open_exposures[deployment_id] = exposures
        self.deployments[deployment_id] = {**dep, "packages": new_packages,
                                           "last_scan_day": day}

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
