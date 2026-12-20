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
    validate_acceptance,
    validate_advisory,
    validate_amendment,
    validate_change,
    validate_exploited,
    validate_freeze,
    validate_plan,
    validate_release,
    validate_reset,
    validate_scan,
    validate_tokens,
    validate_withdrawal,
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
        # ---- stage-4 moment history / timelines ----
        self.scans: dict[str, list] = {}
        self.dep_keys: dict[str, set] = {}
        self.advisory_revisions: dict[str, list] = {}
        self.advisory_withdrawal: dict[str, tuple] = {}
        self.exploited_history: dict[str, tuple] = {}
        self.acceptances: dict[tuple, list] = {}
        self.settings_history: dict[str, list] = {}
        self._live: dict[str, dict] = {}
        self._timeline_dirty: set[str] = set()
        self._rows_cache: dict[int, list] = {}
        self._summary_asof_cache: dict[int, dict] = {}
        self._tops_cache: dict = {}
        self._severity_cache: dict = {}
        self._prefix_cache: dict[int, "State"] = {}
        self.scan_floor: int = 0
        self.known_floor: int = 0
        self._base_plan_key: int = -1
        self._base_plan_view_obj: View | None = None
        self._plan_view_cache: dict = {}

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
        self.open_exposures = {}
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
        self.scan_floor = 0
        self.known_floor = 0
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
        self.scans = {}
        self.dep_keys = {}
        self.advisory_revisions = {}
        self.advisory_withdrawal = {}
        self.exploited_history = {}
        self.acceptances = {}
        self.settings_history = {
            dep_id: [(0, 0, dep["criticality"], list(dep["windows"]))]
            for dep_id, dep in self.deployments.items()}
        self._live = {}
        self._timeline_dirty = set()
        self._rows_cache = {}
        self._summary_asof_cache = {}
        self._tops_cache = {}
        self._severity_cache = {}
        self._prefix_cache = {}
        self._view_revision += 1
        self._base_plan_key = -1
        self._base_plan_view_obj = None
        self._plan_view_cache = {}
        self.views = {}
        self.view_days = []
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

    # ---- stage-4 moment timelines and reads ----------------------------------------

    @staticmethod
    def _new_live() -> dict:
        return {"running": {}, "via": {}, "held": {}, "made": []}

    def _tops_for_running(self, running: dict) -> dict:
        key_sig = tuple(sorted(running.items()))
        cached = self._tops_cache.get(key_sig)
        if cached is not None:
            return cached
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
        via = {key: sorted(names) for key, names in via_sets.items()}
        if len(self._tops_cache) > 5000:
            self._tops_cache.clear()
        self._tops_cache[key_sig] = via
        return via

    def _covering(self, advisory_id: str, at: tuple):
        withdrawal = self.advisory_withdrawal.get(advisory_id)
        if withdrawal is not None and withdrawal <= at:
            return None
        for rev in reversed(self.advisory_revisions.get(advisory_id, ())):
            if (rev[0], rev[1]) <= at:
                return rev[3], rev[4]
        return None

    def _moment_live(self, live: dict, day: int, seq: int, running: dict | None = None,
                     advisory_id: str | None = None) -> None:
        if running is not None:
            live["running"] = running
            live["via"] = self._tops_for_running(running)
            check = set(live["held"])
            for key in running:
                check.update(self.advisories_by_package.get(key, ()))
        else:
            check = {advisory_id}
        for changed in sorted(check):
            adv = self.advisories.get(changed)
            if adv is None:
                continue
            key = (adv["ecosystem"], adv["package"])
            version = live["running"].get(key)
            then = self._covering(changed, (day, seq))
            record = live["held"].get(changed)
            if version is None or then is None or not inside_parsed(
                    order_key(key[0], version), then[0]):
                if record is not None:
                    record["closed"] = day
                    del live["held"][changed]
                continue
            if record is None:
                record = {"advisory_id": changed, "key": key, "opened_day": day,
                          "closed": None, "changes": []}
                live["held"][changed] = record
                live["made"].append(record)
            via = live["via"].get(key, [])
            change = [day, version, via]
            changes = record["changes"]
            if changes and changes[-1][0] == day:
                changes.pop()
            if not changes or changes[-1][1:] != change[1:]:
                changes.append(change)

    def _rebuild_live(self, deployment_id: str) -> dict:
        live = self._new_live()
        moments = []
        ran_keys = set()
        for scan_day, scan_seq, packages in self.scans.get(deployment_id, ()):
            moments.append((scan_day, scan_seq, 0, packages, None))
            ran_keys.update(packages.keys())
        for key in ran_keys:
            for advisory_id in self.advisories_by_package.get(key, ()):
                for rev in self.advisory_revisions.get(advisory_id, ()):
                    moments.append((rev[0], rev[1], 1, None, advisory_id))
                withdrawal = self.advisory_withdrawal.get(advisory_id)
                if withdrawal is not None:
                    moments.append((withdrawal[0], withdrawal[1], 1, None, advisory_id))
        moments.sort(key=lambda m: (m[0], m[1]))
        started = False
        for mday, mseq, kind, packages, advisory_id in moments:
            if kind == 0:
                started = True
                self._moment_live(live, mday, mseq, running=dict(packages))
            elif started:
                self._moment_live(live, mday, mseq, advisory_id=advisory_id)
        return live

    def _ensure_live(self, deployment_id: str) -> dict:
        if deployment_id in self._timeline_dirty:
            live = self._rebuild_live(deployment_id)
            self._live[deployment_id] = live
            self._timeline_dirty.discard(deployment_id)
            return live
        live = self._live.get(deployment_id)
        if live is None:
            if self.scans.get(deployment_id):
                live = self._rebuild_live(deployment_id)
            else:
                live = self._new_live()
            self._live[deployment_id] = live
        return live

    def _invalidate_rows(self) -> None:
        self._rows_cache = {}
        self._summary_asof_cache = {}
        self._severity_cache = {}

    def _setting_at(self, deployment_id: str, day: int):
        history = self.settings_history.get(deployment_id)
        if not history:
            dep = self.deployments.get(deployment_id)
            if dep is None:
                return 1, []
            return dep["criticality"], list(dep["windows"])
        for when, _seq, criticality, windows in reversed(history):
            if when <= day:
                return criticality, list(windows)
        return history[0][2], list(history[0][3])

    def _severity_on(self, advisory_id: str, day: int) -> int:
        key = (advisory_id, day)
        cached = self._severity_cache.get(key)
        if cached is not None:
            return cached
        severity = None
        for rev in reversed(self.advisory_revisions.get(advisory_id, ())):
            if rev[0] <= day:
                severity = rev[4]
                break
        if severity is None:
            adv = self.advisories.get(advisory_id)
            severity = adv["severity"] if adv is not None else 0
        if len(self._severity_cache) > 50000:
            self._severity_cache.clear()
        self._severity_cache[key] = severity
        return severity

    def _accepted_until(self, deployment_id: str, advisory_id: str, day: int):
        entries = self.acceptances.get((deployment_id, advisory_id))
        if not entries:
            return None
        best = None
        for acceptance in entries:
            if acceptance["from"] <= day <= acceptance["until"]:
                if best is None or acceptance["until"] > best:
                    best = acceptance["until"]
        return best

    def _scan_latest(self, deployment_id: str, day: int | None = None):
        best = None
        best_key = None
        last_day = None
        for scan_day, scan_seq, packages in self.scans.get(deployment_id, ()):
            if day is not None and scan_day > day:
                continue
            if last_day is None or scan_day > last_day:
                last_day = scan_day
            key = (scan_day, scan_seq)
            if best_key is None or key > best_key:
                best_key = key
                best = packages
        return ({} if best is None else best), last_day

    def _row_for_record(self, deployment_id: str, record: dict, day: int):
        opened = record["opened_day"]
        if opened > day:
            return None
        closed = record["closed"]
        if closed is not None and closed <= day:
            return None
        change = None
        for item in reversed(record["changes"]):
            if item[0] <= day:
                change = item
                break
        if change is None:
            return None
        advisory_id = record["advisory_id"]
        adv = self.advisories[advisory_id]
        severity = self._severity_on(advisory_id, day)
        fix = fix_by(opened, severity)
        accepted_until = self._accepted_until(deployment_id, advisory_id, day)
        exploited_day = adv["exploited_day"]
        exploited = exploited_day is not None and exploited_day <= day
        ecosystem, package = record["key"]
        return {
            "deployment_id": deployment_id,
            "advisory_id": advisory_id,
            "ecosystem": ecosystem,
            "package": package,
            "version": change[1],
            "via": list(change[2]),
            "opened_day": opened,
            "fix_by": fix,
            "exploited": exploited,
            "overdue": day > fix and accepted_until is None,
            "accepted_until": accepted_until,
            "_severity": severity,
        }

    def rows_for_dep_at(self, deployment_id: str, day: int) -> list[dict]:
        live = self._ensure_live(deployment_id)
        rows = []
        for record in live["made"]:
            row = self._row_for_record(deployment_id, record, day)
            if row is not None:
                rows.append(row)
        rows.sort(key=lambda row: row["advisory_id"])
        return rows

    def rows_at(self, day: int) -> list[dict]:
        cached = self._rows_cache.get(day)
        if cached is not None:
            return cached
        rows = []
        for deployment_id in sorted(self.deployments):
            rows.extend(self.rows_for_dep_at(deployment_id, day))
        if len(self._rows_cache) >= 12:
            self._rows_cache.clear()
        self._rows_cache[day] = rows
        return rows

    @staticmethod
    def public_exposure(row: dict) -> dict:
        return {key: (list(value) if key == "via" else value)
                for key, value in row.items() if not key.startswith("_")}

    def resolve_read(self, as_of: int | None, known: int | None):
        if known is None:
            return self, (self.highest_day if as_of is None else as_of)
        cutoff = self._known_cutoff(known)
        if cutoff >= len(self.events):
            source = self
        else:
            source = self._known_prefix(cutoff, as_of)
        return source, as_of

    @staticmethod
    def _event_day(ev: dict):
        kind = ev.get("t")
        if kind == "release":
            return ev["release"]["day"]
        if kind == "advisory":
            return ev["advisory"]["published_day"]
        if kind in ("amendment", "withdrawal", "exploited", "scan", "change", "token"):
            return ev.get("day")
        if kind == "acceptance":
            return ev["acceptance"]["day"]
        if kind == "yank":
            return ev["yank"]["day"]
        if kind == "freeze":
            return ev["freeze"]["day"]
        if kind == "plan":
            return ev["plan"]["day"]
        return None

    def _known_cutoff(self, known: int) -> int:
        events = self.events
        for index in range(1, len(events)):
            ev = events[index]
            if not isinstance(ev, dict) or ev.get("t") == "refusal":
                continue
            day = self._event_day(ev)
            if day is not None and day > known:
                return index
        return len(events)

    def _known_prefix(self, cutoff: int, read_day: int) -> "State":
        cache_slot = (cutoff, read_day)
        cached = self._prefix_cache.get(cache_slot)
        if cached is not None:
            return cached
        source = State.__new__(State)
        source.teams = self.teams
        source.deployments = self.deployments
        source.releases = self.releases
        source.active_tokens = self.active_tokens
        source.used_tokens = self.used_tokens
        source.idem = {}
        source.idem_seq = {}
        source.plans = {}
        source.freezes = self.freezes
        revisions = {}
        published = set()
        for advisory_id, entries in self.advisory_revisions.items():
            kept = [entry for entry in entries
                    if entry[1] < cutoff and entry[0] <= read_day]
            if kept:
                revisions[advisory_id] = kept
                published.add(advisory_id)
        source.advisory_revisions = revisions
        source.advisory_withdrawal = {
            advisory_id: mark for advisory_id, mark in self.advisory_withdrawal.items()
            if mark[1] < cutoff and mark[0] <= read_day}
        advisories = {}
        for advisory_id in published:
            adv = dict(self.advisories[advisory_id])
            exploit = self.exploited_history.get(advisory_id)
            adv["exploited_day"] = exploit[1] if exploit is not None and exploit[0] < cutoff \
                else None
            advisories[advisory_id] = adv
        source.advisories = advisories
        source.advisories_by_package = {
            key: [aid for aid in ids if aid in published]
            for key, ids in self.advisories_by_package.items()}
        source.scans = {
            deployment_id: [entry for entry in entries
                            if entry[1] < cutoff and entry[0] <= read_day]
            for deployment_id, entries in self.scans.items()}
        source.dep_keys = {}
        source.acceptances = {}
        for pair, entries in self.acceptances.items():
            kept = [entry for entry in entries
                    if entry["seq"] < cutoff and entry["from"] <= read_day]
            if kept:
                source.acceptances[pair] = kept
        source.settings_history = {
            deployment_id: [entry for entry in entries
                            if entry[1] < cutoff and entry[0] <= read_day]
            for deployment_id, entries in self.settings_history.items()}
        source.exploited_history = {
            advisory_id: mark for advisory_id, mark in self.exploited_history.items()
            if mark[0] < cutoff}
        source.highest_day = 0
        source.history_floor = 0
        source.scan_floor = 0
        source.known_floor = 0
        source.events = []
        affected = set(self._timeline_dirty)
        for deployment_id, entries in self.scans.items():
            for entry in entries:
                if entry[1] >= cutoff and entry[0] <= read_day:
                    affected.add(deployment_id)
                    break
        late_packages = set()
        for advisory_id, entries in self.advisory_revisions.items():
            for entry in entries:
                if entry[1] >= cutoff and entry[0] <= read_day:
                    adv = self.advisories[advisory_id]
                    late_packages.add((adv["ecosystem"], adv["package"]))
                    break
        for advisory_id, mark in self.advisory_withdrawal.items():
            if mark[1] >= cutoff and mark[0] <= read_day:
                adv = self.advisories[advisory_id]
                late_packages.add((adv["ecosystem"], adv["package"]))
        if late_packages:
            for deployment_id, keys in self.dep_keys.items():
                if keys & late_packages:
                    affected.add(deployment_id)
        source._live = {deployment_id: live for deployment_id, live in self._live.items()
                        if deployment_id not in affected}
        source._timeline_dirty = affected
        source._rows_cache = {}
        source._summary_asof_cache = {}
        source._summary_cache = None
        source._tops_cache = {}
        source._severity_cache = {}
        source._prefix_cache = {}
        source._view_revision = 0
        source._adv_info_rev = -1
        source._adv_info = {}
        source._version_cache = self._version_cache
        if len(self._prefix_cache) >= 16:
            self._prefix_cache.clear()
        self._prefix_cache[cache_slot] = source
        return source

    def has_open_exposure(self, deployment_id: str, advisory_id: str, day: int) -> bool:
        adv = self.advisories.get(advisory_id)
        if adv is None or adv["withdrawn_day"] is not None:
            return False
        dep = self.deployments.get(deployment_id)
        if dep is None or adv["published_day"] > day:
            return False
        version = dep["packages"].get((adv["ecosystem"], adv["package"]))
        if version is None:
            return False
        return inside_parsed(order_key(adv["ecosystem"], version), adv["_parsed"])

    def _base_plan_view(self) -> View:
        if self._base_plan_key == self._view_revision and \
                self._base_plan_view_obj is not None:
            return self._base_plan_view_obj
        deployments = self.deployments
        active = {}
        by_package = {}
        for advisory_id, adv in self.advisories.items():
            if adv["withdrawn_day"] is None:
                active[advisory_id] = adv
                by_package.setdefault((adv["ecosystem"], adv["package"]), []).append(advisory_id)
        open_exposures = {}
        for deployment_id in deployments:
            live = self._ensure_live(deployment_id)
            out = {}
            for advisory_id, record in live["held"].items():
                adv = active.get(advisory_id)
                if adv is None:
                    continue
                change = record["changes"][-1]
                ecosystem, package = record["key"]
                opened = record["opened_day"]
                out[advisory_id] = {
                    "deployment_id": deployment_id,
                    "advisory_id": advisory_id,
                    "ecosystem": ecosystem,
                    "package": package,
                    "version": change[1],
                    "opened_day": opened,
                    "fix_by": fix_by(opened, adv["severity"]),
                }
            open_exposures[deployment_id] = out
        view = View(deployments, open_exposures, active, by_package)
        self._base_plan_key = self._view_revision
        self._base_plan_view_obj = view
        self._plan_view_cache = {}
        return view

    def _filtered_plan_view(self, base: View, day: int, profile_key: int) -> View:
        if not self.acceptances:
            return base
        cache_key = (self._view_revision, profile_key)
        cached = self._plan_view_cache.get(cache_key)
        if cached is not None:
            return cached
        accepted_pairs = set()
        for pair, entries in self.acceptances.items():
            for acceptance in entries:
                if acceptance["from"] <= day <= acceptance["until"]:
                    accepted_pairs.add(pair)
                    break
        if not accepted_pairs:
            view = base
        else:
            filtered = {}
            for deployment_id, exposures in base.open_exposures.items():
                out = {}
                for advisory_id, exposure in exposures.items():
                    if (deployment_id, advisory_id) in accepted_pairs:
                        continue
                    out[advisory_id] = exposure
                filtered[deployment_id] = out
            view = View(base.deployments, filtered, base.advisories,
                        base.advisories_by_package)
        if len(self._plan_view_cache) >= 24:
            self._plan_view_cache.clear()
        self._plan_view_cache[cache_key] = view
        return view

    def _plan_view(self, day: int) -> View:
        base = self._base_plan_view()
        accepted_pairs = set()
        for pair, entries in self.acceptances.items():
            for acceptance in entries:
                if acceptance["from"] <= day <= acceptance["until"]:
                    accepted_pairs.add(pair)
                    break
        if not accepted_pairs:
            return base
        filtered = {}
        for deployment_id, exposures in base.open_exposures.items():
            out = {advisory_id: exposure for advisory_id, exposure in exposures.items()
                   if (deployment_id, advisory_id) not in accepted_pairs}
            filtered[deployment_id] = out
        return View(base.deployments, filtered, base.advisories,
                    base.advisories_by_package)

    def _current_view(self) -> View:
        return self._plan_view(self.highest_day)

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
            "amended_day": adv["amended_day"],
            "withdrawn_day": adv["withdrawn_day"],
        }

    def advisory_projection(self, advisory_id: str, changes: dict) -> dict:
        public = self.advisory_public(advisory_id)
        public.update(changes)
        if "ranges" in changes:
            public["ranges"] = [{"introduced": r["introduced"], "fixed": r["fixed"]}
                                for r in changes["ranges"]]
        return public

    def deployment_public(self, deployment_id: str, as_of: int | None = None) -> dict:
        dep = self.deployments[deployment_id]
        if as_of is None:
            criticality = dep["criticality"]
            windows = list(dep["windows"])
            packages = dep["packages"]
            last_scan_day = dep["last_scan_day"]
        else:
            criticality, windows = self._setting_at(deployment_id, as_of)
            packages, last_scan_day = self._scan_latest(deployment_id, as_of)
        return {
            "deployment_id": dep["deployment_id"],
            "team_id": dep["team_id"],
            "criticality": criticality,
            "windows": list(windows),
            "packages": [
                {"ecosystem": ecosystem, "package": package,
                 "version": packages[(ecosystem, package)]}
                for ecosystem, package in sorted(packages)
            ],
            "last_scan_day": last_scan_day,
        }

    def summary(self, as_of: int | None = None, known: int | None = None) -> dict:
        if known is None and as_of is None and self._summary_cache is not None:
            return dict(self._summary_cache)
        source, day = self.resolve_read(as_of, known)
        if as_of is not None:
            cached = source._summary_asof_cache.get(as_of)
            if cached is not None:
                return dict(cached)
        open_count = overdue = exploited_open = risk = 0
        crit_cache = {}
        for dep_id in sorted(source.deployments):
            live = source._ensure_live(dep_id)
            crit = None
            for record in live["made"]:
                opened = record["opened_day"]
                if opened > day:
                    continue
                closed = record["closed"]
                if closed is not None and closed <= day:
                    continue
                change = None
                for item in reversed(record["changes"]):
                    if item[0] <= day:
                        change = item
                        break
                if change is None:
                    continue
                advisory_id = record["advisory_id"]
                adv = source.advisories[advisory_id]
                severity = source._severity_on(advisory_id, day)
                fix = fix_by(opened, severity)
                accepted_until = source._accepted_until(dep_id, advisory_id, day)
                exploited_day = adv["exploited_day"]
                exploited = exploited_day is not None and exploited_day <= day
                open_count += 1
                if day > fix and accepted_until is None:
                    overdue += 1
                if exploited:
                    exploited_open += 1
                if accepted_until is not None:
                    continue
                if crit is None:
                    crit = crit_cache.get(dep_id)
                    if crit is None:
                        crit = source._setting_at(dep_id, day)[0]
                        crit_cache[dep_id] = crit
                factor = (10 if exploited else 1) * (5 if day > fix else 1)
                risk += crit * severity * factor
        result = {"day": day, "open_exposures": open_count, "overdue": overdue,
                  "exploited_open": exploited_open, "risk": risk}
        if as_of is None and known is None:
            self._summary_cache = result
        else:
            source._summary_asof_cache[as_of] = result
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
            span_key = (version_cache_key, adv["advisory_id"], adv.get("_rev", 0))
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
        eligible = [dep_id for dep_id, dep in self.deployments.items()
                    if (day % 7) in dep["windows"] and not self.is_frozen(dep_id, day)]
        if not eligible:
            return []
        base_view = self._base_plan_view()
        # ---- per-deployment weight/bundle preparation (one pass over exposures) ----
        # All exposure weights are constant between consecutive late/exploit/
        # acceptance threshold days, so prepared per-deployment exposure views are
        # shared across plan days with the same view revision and weight profile.
        if self._profile_rev != self._view_revision:
            thresholds = set()
            for exposures in base_view.open_exposures.values():
                for exposure in exposures.values():
                    thresholds.add(exposure["fix_by"] + 1)
            for adv in base_view.advisories.values():
                exploited = adv["exploited_day"]
                if exploited is not None:
                    thresholds.add(exploited)
            for entries in self.acceptances.values():
                for acceptance in entries:
                    thresholds.add(acceptance["from"])
                    thresholds.add(acceptance["until"] + 1)
            self._profile_thresholds = sorted(thresholds)
            self._profile_rev = self._view_revision
        profile_key = bisect_right(self._profile_thresholds, day)
        view = self._filtered_plan_view(base_view, day, profile_key)
        open_by_dep = view.open_exposures
        ctx = PlanContext(self, view)
        _missing = object()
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
                    if self._accepted_until(dep_id, advisory_id, day) is not None:
                        continue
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
                           tuple(sorted((adv["advisory_id"], weight, adv.get("_rev", 0))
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
        seq = len(self.events)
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
                        "likelihood", "published_day", "exploited_day", "amended_day",
                        "withdrawn_day"}:
                    raise ReplayError("advisory event has wrong fields")
                if raw["exploited_day"] is not None or raw["amended_day"] is not None or \
                        raw["withdrawn_day"] is not None:
                    raise ReplayError("new advisory has revision history")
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
                    "exploited_day": None, "amended_day": None, "withdrawn_day": None,
                }
                if public != raw:
                    raise ReplayError("advisory event is not canonical")
                advisory_id = public["advisory_id"]
                if advisory_id in self.advisories:
                    raise ReplayError("duplicate advisory in event stream")
                self._register_idem(ev["idem"])
                self._store_advisory(public, revision=seq)
                package_key = (public["ecosystem"], public["package"])
                parsed = parse_ranges(public["ecosystem"], public["ranges"])
                ranges_public = [{"introduced": r["introduced"], "fixed": r["fixed"]}
                                 for r in public["ranges"]]
                self.advisory_revisions[advisory_id] = [
                    (public["published_day"], seq, ranges_public, parsed,
                     public["severity"])]
                for dep_id, live in list(self._live.items()):
                    if dep_id in self._timeline_dirty:
                        continue
                    if package_key in live["running"]:
                        self._moment_live(live, public["published_day"], seq,
                                          advisory_id=advisory_id)
                self.highest_day = max(self.highest_day, public["published_day"])
                self._invalidate_rows()

            elif kind == "amendment":
                allowed = {"t", "advisory_id", "day", "idem", "ranges", "severity"}
                self._event_keys(ev, allowed, {"t", "advisory_id", "day", "idem"})
                advisory_id = ev["advisory_id"]
                if not is_str(advisory_id) or advisory_id not in self.advisories:
                    raise ReplayError("amendment event names an unknown advisory")
                day = ev["day"]
                body = {"day": day}
                if "ranges" in ev:
                    body["ranges"] = ev["ranges"]
                if "severity" in ev:
                    body["severity"] = ev["severity"]
                adv = self.advisories[advisory_id]
                if adv["withdrawn_day"] is not None:
                    raise ReplayError("amendment of a withdrawn advisory in event stream")
                checked = validate_amendment(body, adv["ecosystem"])
                expected_keys = {"t", "advisory_id", "idem", "day"}
                if "ranges" in checked:
                    expected_keys.add("ranges")
                if "severity" in checked:
                    expected_keys.add("severity")
                if set(ev.keys()) != expected_keys or \
                        checked.get("ranges", ev.get("ranges")) != ev.get("ranges") or \
                        checked.get("severity", ev.get("severity")) != ev.get("severity"):
                    raise ReplayError("amendment event is not canonical")
                self._register_idem(ev["idem"])
                new_ranges = ([{"introduced": r["introduced"], "fixed": r["fixed"]}
                               for r in checked["ranges"]] if "ranges" in checked else
                              [{"introduced": r["introduced"], "fixed": r["fixed"]}
                               for r in adv["ranges"]])
                new_severity = checked.get("severity", adv["severity"])
                parsed = parse_ranges(adv["ecosystem"], new_ranges)
                updated = dict(adv)
                updated["ranges"] = new_ranges
                updated["severity"] = new_severity
                updated["amended_day"] = day
                updated["_parsed"] = parsed
                updated["_rev"] = seq
                self.advisories[advisory_id] = updated
                self.advisory_revisions.setdefault(advisory_id, []).append(
                    (day, seq,
                     [{"introduced": r["introduced"], "fixed": r["fixed"]}
                      for r in new_ranges], parsed, new_severity))
                package_key = (updated["ecosystem"], updated["package"])
                for dep_id, live in list(self._live.items()):
                    if dep_id in self._timeline_dirty:
                        continue
                    if package_key in live["running"]:
                        self._moment_live(live, day, seq, advisory_id=advisory_id)
                self.highest_day = max(self.highest_day, day)
                self._invalidate_rows()

            elif kind == "withdrawal":
                self._event_keys(ev, {"t", "advisory_id", "day", "idem"})
                advisory_id = ev["advisory_id"]
                if not is_str(advisory_id) or advisory_id not in self.advisories:
                    raise ReplayError("withdrawal event names an unknown advisory")
                checked = validate_withdrawal({"day": ev["day"]})
                if checked != {"day": ev["day"]}:
                    raise ReplayError("withdrawal event is not canonical")
                adv = self.advisories[advisory_id]
                if adv["withdrawn_day"] is not None:
                    raise ReplayError("withdrawal of an already withdrawn advisory")
                self._register_idem(ev["idem"])
                updated = dict(adv)
                updated["withdrawn_day"] = checked["day"]
                self.advisories[advisory_id] = updated
                self.advisory_withdrawal[advisory_id] = (checked["day"], seq)
                package_key = (updated["ecosystem"], updated["package"])
                for dep_id, live in list(self._live.items()):
                    if dep_id in self._timeline_dirty:
                        continue
                    if package_key in live["running"]:
                        self._moment_live(live, checked["day"], seq,
                                          advisory_id=advisory_id)
                self.highest_day = max(self.highest_day, checked["day"])
                self._invalidate_rows()

            elif kind == "exploited":
                self._event_keys(ev, {"t", "advisory_id", "day", "since", "idem"})
                advisory_id, day, since = ev["advisory_id"], ev["day"], ev["since"]
                if not is_str(advisory_id) or advisory_id not in self.advisories:
                    raise ReplayError("exploited event names an unknown advisory")
                checked = validate_exploited({"day": day, "since": since})
                if checked != {"day": day, "since": since}:
                    raise ReplayError("exploited event is not canonical")
                adv = self.advisories[advisory_id]
                if adv["withdrawn_day"] is not None:
                    raise ReplayError("flag of a withdrawn advisory in event stream")
                if adv["exploited_day"] is not None:
                    raise ReplayError("advisory already exploited in event stream")
                if since < adv["published_day"]:
                    raise ReplayError("exploit since before publication in event stream")
                self._register_idem(ev["idem"])
                updated = dict(adv)
                updated["exploited_day"] = since
                self.advisories[advisory_id] = updated
                self.exploited_history[advisory_id] = (seq, since)
                self.highest_day = max(self.highest_day, day)
                self._invalidate_rows()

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
                previous_highest = self.highest_day
                day = checked["day"]
                new_packages = {(item["ecosystem"], item["package"]): item["version"]
                                for item in checked["packages"]}
                self.scans.setdefault(deployment_id, []).append(
                    (day, seq, new_packages))
                self.dep_keys.setdefault(deployment_id, set()).update(new_packages.keys())
                dep = self.deployments[deployment_id]
                previous_last = dep["last_scan_day"]
                if previous_last is None or day >= previous_last:
                    updated = dict(dep)
                    updated["packages"] = new_packages
                    updated["last_scan_day"] = day if previous_last is None or \
                        day > previous_last else previous_last
                    self.deployments[deployment_id] = updated
                if day < previous_highest:
                    self._timeline_dirty.add(deployment_id)
                    self._live.pop(deployment_id, None)
                elif deployment_id not in self._timeline_dirty:
                    live = self._live.get(deployment_id)
                    if live is None:
                        live = self._new_live()
                        self._live[deployment_id] = live
                    self._moment_live(live, day, seq, running=new_packages)
                self.highest_day = max(previous_highest, day)
                self._invalidate_rows()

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
                updated = dict(self.deployments[deployment_id])
                if "criticality" in checked:
                    updated["criticality"] = checked["criticality"]
                if "windows" in checked:
                    updated["windows"] = list(checked["windows"])
                self.deployments[deployment_id] = updated
                self.settings_history.setdefault(deployment_id, []).append(
                    (checked["day"], seq, updated["criticality"], list(updated["windows"])))
                self.highest_day = max(self.highest_day, checked["day"])

            elif kind == "acceptance":
                self._event_keys(ev, {"t", "acceptance", "idem"})
                raw = ev["acceptance"]
                if not isinstance(raw, dict) or set(raw.keys()) != {
                        "deployment_id", "advisory_id", "day", "until"}:
                    raise ReplayError("acceptance event has wrong fields")
                checked = validate_acceptance(raw)
                if checked != raw:
                    raise ReplayError("acceptance event is not canonical")
                deployment_id = checked["deployment_id"]
                advisory_id = checked["advisory_id"]
                day = checked["day"]
                if deployment_id not in self.deployments:
                    raise ReplayError("acceptance event names an unknown deployment")
                if advisory_id not in self.advisories:
                    raise ReplayError("acceptance event names an unknown advisory")
                adv = self.advisories[advisory_id]
                if adv["withdrawn_day"] is not None or \
                        not self.has_open_exposure(deployment_id, advisory_id, day):
                    raise ReplayError("acceptance event has no open exposure")
                self._register_idem(ev["idem"])
                self.acceptances.setdefault((deployment_id, advisory_id), []).append(
                    {"from": day, "until": checked["until"], "seq": seq})
                self.highest_day = max(self.highest_day, day)
                self._invalidate_rows()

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
        if kind in ("advisory", "amendment", "withdrawal", "exploited", "scan",
                    "change", "acceptance"):
            self._view_revision += 1
        if kind in ("advisory", "amendment", "withdrawal", "exploited", "scan",
                    "acceptance"):
            self._invalidate_rows()
        if kind in ("advisory", "amendment", "withdrawal", "scan"):
            self._prefix_cache = {}
        elif kind == "change":
            self._summary_asof_cache = {}

    # ---- mutation primitives used by _apply ---------------------------------------

    def token_unavailable(self, token: str) -> bool:
        return (token in self.used_tokens or token in self.teams
                or token in self.deployments or token in self.advisories)

    def _store_advisory(self, public: dict, revision: int = 0) -> None:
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
            "amended_day": public.get("amended_day"),
            "withdrawn_day": public.get("withdrawn_day"),
            "_rev": revision,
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
