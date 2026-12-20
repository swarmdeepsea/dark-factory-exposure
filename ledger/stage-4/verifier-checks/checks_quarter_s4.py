"""Stage-4 verifier checks: independent seeded 28-day quarter with requirements,
via, slot-aware rule 3 (requirements) / rule 4 (closure sets), as_of snapshots,
stage-3 starting-policy loss baseline, and separate policy checks.
"""
from __future__ import annotations

import copy
import itertools
import random

import versions_s2 as V
from common import CheckFailure, Ctx, expect_equal, expect_error, expect_fields, \
    expect_status, expect_true, make_reset
from checks_s3 import (candidate_upgrades_for, compute_via, find_release, req,
                       rule3_errors, slot_cost)
from registry import check

PACKAGES = [("plain", "libz"), ("wren", "libz"), ("wren", "libq"),
            ("heron", "libz"), ("heron", "libq"), ("crane", "libz")]
BASE_VERSIONS = {
    ("plain", "libz"): ["1.0.0", "1.1.0", "1.2.0", "1.3.0"],
    ("wren", "libz"): ["1.0.0-rc.1", "1.0.0", "1.1.0", "1.2.0"],
    ("wren", "libq"): ["1.0.0", "1.1.0", "1.2.0"],
    ("heron", "libz"): ["1.0", "1.1", "2.0rc1", "2.0", "2.1"],
    ("heron", "libq"): ["1.0", "1.1", "1.2"],
    ("crane", "libz"): ["1.0", "1.1", "1.2-1", "1.2-2", "2.0~rc1", "2.0"],
}
EXTRA_RELEASES = {
    10: [("wren", "libz", "2.0.0-rc.1")],
    12: [("heron", "libz", "1!0.5")],
    14: [("wren", "libz", "2.0.0")],
    16: [("crane", "libz", "2.1")],
    18: [("plain", "libz", "1.4.0")],
    20: [("heron", "libq", "1.3")],
}
RANGE_POOL = {
    "plain": [
        [{"introduced": "1.0.0", "fixed": "1.2.0"}],
        [{"introduced": "1.1.0", "fixed": "1.3.0"}],
        [{"introduced": "1.0.0", "fixed": None}],
        [{"introduced": None, "fixed": "1.2.0"}],
        [{"introduced": "1.0.0", "fixed": "1.1.0"},
         {"introduced": "1.2.0", "fixed": "1.3.0"}],
    ],
    "wren": [
        [{"introduced": "1.0.0-rc.1", "fixed": "1.0.0"}],
        [{"introduced": "1.0.0", "fixed": "1.2.0"}],
        [{"introduced": "1.1.0", "fixed": "2.0.0"}],
        [{"introduced": "1.0.0", "fixed": None}],
        [{"introduced": None, "fixed": "1.1.0"}],
    ],
    "heron": [
        [{"introduced": "1.0", "fixed": "2.0"}],
        [{"introduced": "1.1", "fixed": "2.1"}],
        [{"introduced": "2.0rc1", "fixed": "2.0"}],
        [{"introduced": "1.0", "fixed": None}],
        [{"introduced": None, "fixed": "2.0"}],
    ],
    "crane": [
        [{"introduced": "1.0", "fixed": "1.2-2"}],
        [{"introduced": "1.0", "fixed": "2.0"}],
        [{"introduced": "1.1", "fixed": "2.0~rc1"}],
        [{"introduced": "1.0", "fixed": None}],
        [{"introduced": None, "fixed": "1.2-1"}],
    ],
}


def reqs_for(eco: str, pkg: str, ver: str) -> list[dict]:
    if pkg == "libq" and eco == "wren":
        return [req("libz", None, None)]
    if pkg == "libq" and eco == "heron":
        return [req("libz", None, None)]
    return []


def offset(severity: int) -> int:
    return 7 if severity >= 90 else 30 if severity >= 70 else 90 if severity >= 40 else 180


def exp_weight(crit, severity, exploited_day, fix_by, day):
    w = crit * severity
    if exploited_day is not None and exploited_day <= day:
        w *= 10
    if day > fix_by:
        w *= 5
    return w


class ModelS3:
    def __init__(self, reset: dict):
        self.settings = {d["deployment_id"]: {"criticality": d["criticality"],
                                              "windows": list(d["windows"])}
                         for d in reset["deployments"]}
        self.dep_order = [d["deployment_id"] for d in reset["deployments"]]
        self.reported: dict[str, dict[tuple[str, str], str] | None] = {
            d: None for d in self.dep_order}
        self.scanned: dict[str, int | None] = {d: None for d in self.dep_order}
        self.open: dict[str, dict[str, dict]] = {d: {} for d in self.dep_order}
        self.releases: dict[tuple[str, str], list[dict]] = {}
        self.yanked: set = set()
        self.advisories: dict[str, dict] = {}
        self.freezes: list[tuple[str, int, int]] = []

    def add_release(self, eco, pkg, ver):
        self.releases.setdefault((eco, pkg), []).append(
            {"version": ver, "requires": reqs_for(eco, pkg, ver)})

    def yank(self, eco, pkg, ver):
        self.yanked.add((eco, pkg, V.key(eco, ver)))

    def freeze(self, dep, frm, until):
        self.freezes.append((dep, frm, until))

    def frozen(self, dep, day):
        return any(d == dep and a <= day <= b for d, a, b in self.freezes)

    def add_advisory(self, adv, day):
        aid = adv["advisory_id"]
        self.advisories[aid] = {
            "advisory_id": aid, "ecosystem": adv.get("ecosystem", "plain"),
            "package": adv["package"], "ranges": copy.deepcopy(adv["ranges"]),
            "severity": adv["severity"], "likelihood": adv["likelihood"],
            "published_day": day, "exploited_day": None}
        for dep in self.dep_order:
            if self.reported[dep] is None:
                continue
            for a, hit in self.holding(self.reported[dep]).items():
                if a == aid and a not in self.open[dep]:
                    eco, pkg, running = hit
                    self.open[dep][a] = {"ecosystem": eco, "package": pkg,
                                         "version": running, "opened_day": day}

    def flag(self, aid, day):
        self.advisories[aid]["exploited_day"] = day

    def change(self, dep, **fields):
        self.settings[dep].update(fields)

    def holding(self, packages):
        found = {}
        for (eco, pkg), running in packages.items():
            for aid, adv in self.advisories.items():
                if adv["ecosystem"] == eco and adv["package"] == pkg \
                        and V.inside(eco, running, adv["ranges"]):
                    found[aid] = (eco, pkg, running)
        return found

    def scan(self, dep, packages, day):
        self.reported[dep] = dict(packages)
        self.scanned[dep] = day
        hit = self.holding(packages)
        old = self.open[dep]
        for aid in list(old):
            if aid not in hit:
                del old[aid]
        for aid, (eco, pkg, running) in hit.items():
            if aid in old:
                old[aid]["version"] = running
            else:
                old[aid] = {"ecosystem": eco, "package": pkg, "version": running,
                            "opened_day": day}

    def via_for(self, dep):
        reported = self.reported[dep] or {}
        return compute_via(reported, self.releases)

    def exposures(self, highest):
        rows = []
        for dep in sorted(self.open):
            via = self.via_for(dep)
            for aid in sorted(self.open[dep]):
                rec = self.open[dep][aid]
                adv = self.advisories[aid]
                fb = rec["opened_day"] + offset(adv["severity"])
                rows.append({
                    "deployment_id": dep, "advisory_id": aid,
                    "ecosystem": rec["ecosystem"], "package": rec["package"],
                    "version": rec["version"],
                    "via": via.get((rec["ecosystem"], rec["package"]), []),
                    "opened_day": rec["opened_day"], "fix_by": fb,
                    "exploited": adv["exploited_day"] is not None,
                    "overdue": highest > fb, "accepted_until": None})
        return rows

    def summary(self, highest):
        rows = self.exposures(highest)
        risk = 0
        for r in rows:
            adv = self.advisories[r["advisory_id"]]
            risk += exp_weight(self.settings[r["deployment_id"]]["criticality"],
                               adv["severity"], adv["exploited_day"], r["fix_by"],
                               highest)
        return {"day": highest, "open_exposures": len(rows),
                "overdue": sum(1 for r in rows if r["overdue"]),
                "exploited_open": sum(1 for r in rows if r["exploited"]),
                "risk": risk}

    def _ew(self, dep, aid, rec, day):
        adv = self.advisories[aid]
        fb = rec["opened_day"] + offset(adv["severity"])
        return exp_weight(self.settings[dep]["criticality"], adv["severity"],
                          adv["exploited_day"], fb, day)

    def check_plan_hard(self, day, slots, plan, reported, windows):
        expect_fields(plan, {"day": day, "slots": slots}, f"day {day} plan echo")
        ups = plan.get("upgrades")
        expect_true(isinstance(ups, list), f"day {day} upgrades list")
        frozen = lambda d, dy: self.frozen(d, dy)
        errs = rule3_errors(ups, day, slots, reported, windows, frozen,
                            self.releases, self.yanked)
        expect_true(not errs, f"day {day} rule 3: {errs[:3]}")
        cost = slot_cost(ups, self.releases)
        expect_true(cost <= slots, f"day {day}: cost {cost} > slots {slots}")
        if cost < slots:
            planned = {(u["deployment_id"], u["ecosystem"], u["package"])
                       for u in ups}
            for dep in sorted(self.open):
                if day % 7 not in windows[dep] or self.frozen(dep, day):
                    continue
                for aid, rec in self.open[dep].items():
                    eco, pkg = rec["ecosystem"], rec["package"]
                    if (dep, eco, pkg) in planned:
                        continue
                    adv = self.advisories[aid]
                    if not V.inside(eco, rec["version"], adv["ranges"]):
                        continue
                    sets = self.closing_sets(dep, aid, adv, ups, day, slots,
                                             reported, windows, 1)
                    if sets:
                        raise CheckFailure(
                            f"day {day}: cost {cost} < slots {slots} while set "
                            f"{sets[0]} closes {aid} on {dep}")
        return ups, cost

    def closing_sets(self, dep, aid, adv, plan_ups, day, slots, reported,
                     windows, max_sets):
        """All minimal-size closing sets for dep/exposure allowed with plan."""
        if day % 7 not in windows[dep] or self.frozen(dep, day):
            return []
        eco, pkg = adv["ecosystem"], adv["package"]
        planned = {(u["ecosystem"], u["package"]) for u in plan_ups
                   if u["deployment_id"] == dep}
        if (eco, pkg) in planned:
            return []
        if not V.inside(eco, reported[dep][(eco, pkg)], adv["ranges"]):
            return []
        cands = candidate_upgrades_for(dep, plan_ups, reported, self.releases,
                                       self.yanked)
        closing = [v for v in cands.get((eco, pkg), [])
                   if not V.inside(eco, v, adv["ranges"])]
        if not closing:
            return []
        # candidate options per package; include only closing versions for exposure pkg
        keys = [(eco, pkg)] + sorted(k for k in cands if k != (eco, pkg))
        options = [closing] + [cands[k] for k in keys[1:]]
        by_size: dict[int, list] = {}
        for choice in itertools.product(*[range(len(o) + 1) for o in options]):
            if choice[0] == 0:
                continue
            chosen = [(keys[i], options[i][choice[i] - 1])
                      for i in range(len(keys)) if choice[i] > 0]
            by_size.setdefault(len(chosen), []).append(chosen)
        found = []
        for size in sorted(by_size):
            for chosen in by_size[size]:
                add = [{"deployment_id": dep, "ecosystem": k[0], "package": k[1],
                        "version": v} for k, v in chosen]
                combined = list(plan_ups) + add
                if slot_cost(combined, self.releases) > slots:
                    continue
                if rule3_errors(combined, day, slots, reported, windows,
                                lambda d, dy: self.frozen(d, dy), self.releases,
                                self.yanked):
                    continue
                found.append(add)
            if found:
                def set_key(S):
                    items = []
                    for u in S:
                        eco, pkg = u["ecosystem"], u["package"]
                        vers = sorted({r["version"] for r in self.releases[(eco, pkg)]},
                                      key=V.sort_key(eco))
                        items.append((u["package"], eco, vers.index(u["version"])))
                    return tuple(sorted(items))

                found.sort(key=set_key)
                return found[:max_sets] if max_sets else found
        return []

    def starting_plan(self, day, slots, reported, windows):
        ranked = []
        for dep in sorted(self.open):
            if day % 7 not in windows[dep] or self.frozen(dep, day):
                continue
            for aid, rec in self.open[dep].items():
                eco, pkg = rec["ecosystem"], rec["package"]
                adv = self.advisories[aid]
                closers = []
                for rel in self.releases.get((eco, pkg), []):
                    if V.compare(eco, rel["version"], rec["version"]) <= 0:
                        continue
                    if (eco, pkg, V.key(eco, rel["version"])) in self.yanked:
                        continue
                    if V.inside(eco, rel["version"], adv["ranges"]):
                        continue
                    closers.append(rel["version"])
                if not closers:
                    continue
                closers = sorted(set(closers), key=V.sort_key(eco))
                ranked.append((-self._ew(dep, aid, rec, day), dep, aid, eco, pkg,
                               rec["version"], closers))
        ranked.sort(key=lambda x: (x[0], x[1], x[2]))
        plan: list[dict] = []
        frozen = lambda d, dy: self.frozen(d, dy)
        while True:
            added = False
            for _, dep, aid, eco, pkg, running, closers in ranked:
                if any(u["deployment_id"] == dep and u["ecosystem"] == eco
                       and u["package"] == pkg for u in plan):
                    continue
                for cand in closers:
                    trial = plan + [{"deployment_id": dep, "ecosystem": eco,
                                     "package": pkg, "version": cand}]
                    if slot_cost(trial, self.releases) > slots:
                        continue
                    if rule3_errors(trial, day, slots, reported, windows, frozen,
                                    self.releases, self.yanked):
                        continue
                    plan = trial
                    added = True
                    break
                if added:
                    break
            if added:
                continue
            chosen = None
            for _, dep, aid, eco, pkg, running, closers in ranked:
                if any(u["deployment_id"] == dep and u["ecosystem"] == eco
                       and u["package"] == pkg for u in plan):
                    continue
                sets = self.closing_sets(dep, aid, self.advisories[aid], plan, day,
                                         slots, reported, windows, 0)
                if sets:
                    chosen = sets[0]
                    break
            if chosen is None:
                break
            plan = plan + chosen
        return plan

    def policy_mismatches(self, day, ups, reported, windows):
        out = []
        weights, closes = {}, {}
        for u in ups:
            dep, eco, pkg, ver = (u["deployment_id"], u["ecosystem"], u["package"],
                                  u["version"])
            rel = find_release(self.releases, eco, pkg, ver)
            w, c = 0, False
            for aid, rec in self.open[dep].items():
                if rec["ecosystem"] == eco and rec["package"] == pkg \
                        and rel and not V.inside(eco, rel["version"],
                                                 self.advisories[aid]["ranges"]):
                    c = True
                    w += self._ew(dep, aid, rec, day)
            weights[id(u)], closes[id(u)] = w, c
        group_total = {}
        for u in ups:
            key = ("plain", id(u)) if u["ecosystem"] == "plain" else (
                "g", u["ecosystem"], u["package"], V.key(u["ecosystem"], u["version"]))
            group_total[key] = group_total.get(key, 0) + weights[id(u)]
        keyed = []
        for u in ups:
            key = ("plain", id(u)) if u["ecosystem"] == "plain" else (
                "g", u["ecosystem"], u["package"], V.key(u["ecosystem"], u["version"]))
            if not closes[id(u)]:
                without = [x for x in ups if x is not u]
                errs = rule3_errors(without, day, len(ups) + 100, reported,
                                    windows, lambda d, dy: self.frozen(d, dy),
                                    self.releases, self.yanked)
                if not errs:
                    out.append(f"day {day}: gratuitous non-closing upgrade {u}")
            keyed.append((-group_total[key], u["deployment_id"], u["ecosystem"],
                          u["package"], u))
        ordered = [k[-1] for k in sorted(keyed, key=lambda x: x[:-1])]
        if ordered != ups:
            out.append(f"day {day}: plan order differs from ruling 8")
        return out


def truth_exposures(truth, advisories):
    out = {}
    for dep, packages in truth.items():
        for (eco, pkg), running in packages.items():
            for aid, adv in advisories.items():
                if adv["ecosystem"] == eco and adv["package"] == pkg \
                        and V.inside(eco, running, adv["ranges"]):
                    out[(dep, aid)] = (eco, pkg, running)
    return out


def loss_day(truth, advisories, settings, began, day):
    held = truth_exposures(truth, advisories)
    new_began = {pair: began.get(pair, day) for pair in held}
    risk = 0
    for (dep, aid) in held:
        adv = advisories[aid]
        fb = new_began[(dep, aid)] + offset(adv["severity"])
        risk += exp_weight(settings[dep]["criticality"], adv["severity"],
                           adv["exploited_day"], fb, day)
    return risk, new_began


def build_quarter(seed: int = 20261220, days: int = 28) -> dict:
    rng = random.Random(seed)
    team_ids = ["t1", "t2", "t3"]
    teams = [{"team_id": t, "token": f"q3-token-{t}"} for t in team_ids]
    deployments = []
    for i in range(1, 9):
        deployments.append({
            "deployment_id": f"d{i:02d}", "team_id": team_ids[(i - 1) % 3],
            "criticality": rng.randint(1, 5),
            "windows": sorted(rng.sample(range(7), rng.randint(1, 4)))})
    reset = make_reset(teams, deployments, feed="q3-feed-token",
                       scanner="q3-scanner-token", ops="q3-ops-token")
    initial = {}
    for d in deployments:
        dep = d["deployment_id"]
        chosen = rng.sample(PACKAGES, rng.randint(2, 3))
        initial[dep] = {(e, p): rng.choice(BASE_VERSIONS[(e, p)][:-1])
                        for e, p in chosen}
    ev = [{"releases": [], "advisories": [], "exploited": [], "changes": [],
           "tokens": [], "deploys": [], "yanks": [], "freezes": [], "slots": 2}
          for _ in range(days)]
    for (eco, pkg), versions in BASE_VERSIONS.items():
        for v in versions:
            ev[0]["releases"].append({"ecosystem": eco, "package": pkg,
                                      "version": v, "day": 0})
    for day, items in EXTRA_RELEASES.items():
        for eco, pkg, v in items:
            ev[day]["releases"].append({"ecosystem": eco, "package": pkg,
                                        "version": v, "day": day})
    sev = [95, 85, 75, 55, 30, 80, 60, 20, 90, 70, 45, 35]
    adv_days = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 13]
    advisories = []
    for i, day in enumerate(adv_days):
        eco, pkg = PACKAGES[i % len(PACKAGES)]
        ranges = copy.deepcopy(RANGE_POOL[eco][i % len(RANGE_POOL[eco])])
        if pkg == "libq":
            if eco == "wren":
                ranges = [[{"introduced": "1.0.0", "fixed": "1.2.0"}],
                          [{"introduced": "1.0.0", "fixed": None}]][i % 2]
            elif eco == "heron":
                ranges = [[{"introduced": "1.0", "fixed": "1.2"}],
                          [{"introduced": "1.0", "fixed": None}]][i % 2]
        adv = {"advisory_id": f"ADV3-{i:02d}", "ecosystem": eco, "package": pkg,
               "ranges": ranges, "severity": sev[i],
               "likelihood": rng.randint(0, 1000), "day": day}
        ev[day]["advisories"].append(adv)
        advisories.append(adv)
    for i, adv in enumerate(advisories):
        if i % 2 == 0:
            fday = adv["day"] + 2 + (i % 4)
            if fday < days:
                ev[fday]["exploited"].append(adv["advisory_id"])
    for day in (6, 13, 20, 25):
        d = rng.choice(deployments)
        if rng.random() < 0.5:
            crit = rng.choice([c for c in range(1, 6) if c != d["criticality"]])
            ev[day]["changes"].append({"deployment_id": d["deployment_id"],
                                       "criticality": crit})
        else:
            ev[day]["changes"].append({
                "deployment_id": d["deployment_id"],
                "windows": sorted(rng.sample(range(7), rng.randint(1, 4)))})
    ev[5]["tokens"].append({"role": "feed", "token": "q3-feed-2"})
    ev[11]["tokens"].append({"role": "scanner", "token": "q3-scanner-2"})
    ev[16]["tokens"].append({"team_id": "t1", "token": "q3-token-t1-2"})
    for day, eco, pkg, ver in [(8, "wren", "libz", "1.2.0"),
                               (12, "heron", "libz", "2.0"),
                               (18, "crane", "libz", "1.2-2"),
                               (21, "plain", "libz", "1.2.0")]:
        ev[day]["yanks"].append({"ecosystem": eco, "package": pkg,
                                 "version": ver, "day": day})
    for day, dep, frm, until in [(2, "d03", 2, 4), (9, "d05", 10, 12),
                                 (15, "d02", 15, 15), (22, "d07", 22, 24)]:
        ev[day]["freezes"].append({"deployment_id": dep, "from": frm,
                                   "until": until, "day": day})

    def released_by(day):
        out = {k: list(v) for k, v in BASE_VERSIONS.items()}
        for d, items in EXTRA_RELEASES.items():
            if d <= day:
                for eco, pkg, v in items:
                    out[(eco, pkg)].append(v)
        return out

    for day in (4, 9, 14, 19, 24):
        dep = rng.choice(deployments)["deployment_id"]
        rel = released_by(day)
        eco, pkg = rng.choice(PACKAGES)
        if rng.random() < 0.8:
            ev[day]["deploys"].append({"deployment_id": dep,
                                       "packages": {(eco, pkg): rng.choice(rel[(eco, pkg)])}})
        else:
            ev[day]["deploys"].append({"deployment_id": dep,
                                       "packages": {(eco, pkg): None}})
    slots_cycle = [2, 3, 1, 4]
    for day in range(days):
        ev[day]["slots"] = slots_cycle[day % len(slots_cycle)]
    return {"reset": reset, "initial": initial, "days": ev}


def simulate_starting_loss(quarter):
    model = ModelS3(quarter["reset"])
    truth = {d: copy.deepcopy(p) for d, p in quarter["initial"].items()}
    began = {}
    windows = {d: model.settings[d]["windows"] for d in model.settings}
    loss = 0
    for day, ev in enumerate(quarter["days"]):
        for rel in ev["releases"]:
            model.add_release(rel["ecosystem"], rel["package"], rel["version"])
        for adv in ev["advisories"]:
            model.add_advisory(adv, day)
        for aid in ev["exploited"]:
            model.flag(aid, day)
        for ch in ev["changes"]:
            model.change(ch["deployment_id"],
                         **{k: v for k, v in ch.items() if k != "deployment_id"})
        for y in ev["yanks"]:
            model.yank(y["ecosystem"], y["package"], y["version"])
        for f in ev["freezes"]:
            model.freeze(f["deployment_id"], f["from"], f["until"])
        for de in ev["deploys"]:
            for k, v in de["packages"].items():
                if v is None:
                    truth[de["deployment_id"]].pop(k, None)
                else:
                    truth[de["deployment_id"]][k] = v
        for dep in sorted(truth):
            if model.reported.get(dep) != truth[dep]:
                model.scan(dep, dict(truth[dep]), day)
        windows = {d: list(model.settings[d]["windows"]) for d in model.settings}
        reported = {d: (model.reported[d] or {}) for d in model.reported}
        plan = model.starting_plan(day, ev["slots"], reported, windows)
        for u in plan:
            truth[u["deployment_id"]][(u["ecosystem"], u["package"])] = u["version"]
        risk, began = loss_day(truth, model.advisories, model.settings, began, day)
        loss += risk
    return loss


_CACHE = {}


def _paginate(ctx, limit=3, as_of=None):
    rows, after, pages = [], None, 0
    while True:
        params = {"limit": limit}
        if after:
            params["after"] = after
        if as_of is not None:
            params["as_of"] = as_of
        r = ctx.get("/exposures", token=ctx.ops, params=params)
        expect_status(r, 200, "GET /exposures quarter")
        body = r.json()
        page = body.get("exposures")
        expect_true(isinstance(page, list), f"exposures page list: {body!r}")
        rows.extend(page)
        if not body.get("has_more"):
            return rows
        expect_true(bool(page), "non-final page non-empty")
        after = f"{page[-1]['deployment_id']}/{page[-1]['advisory_id']}"
        pages += 1
        expect_true(pages <= 200, "pagination terminates")


def _run(ctx: Ctx) -> dict:
    if "result" in _CACHE:
        return _CACHE["result"]
    quarter = build_quarter()
    ctx.reset(quarter["reset"])
    model = ModelS3(quarter["reset"])
    truth = {d: copy.deepcopy(p) for d, p in quarter["initial"].items()}
    began = {}
    loss_service = 0
    policy_issues = []
    snaps = {}
    highest = 0
    windows = {d: list(model.settings[d]["windows"]) for d in model.settings}
    for day, ev in enumerate(quarter["days"]):
        for d in windows:
            windows[d] = list(model.settings[d]["windows"])
        for rel in ev["releases"]:
            reqs = reqs_for(rel["ecosystem"], rel["package"], rel["version"])
            r = ctx.post("/releases", {"ecosystem": rel["ecosystem"],
                                       "package": rel["package"],
                                       "version": rel["version"], "day": day,
                                       "requires": reqs},
                         token=ctx.feed)
            expect_status(r, 201, f"day {day} release {rel}")
            expect_fields(r.json(), {"release": {
                "ecosystem": rel["ecosystem"], "package": rel["package"],
                "version": rel["version"], "day": day,
                "requires": reqs_for(rel["ecosystem"], rel["package"],
                                     rel["version"])}},
                f"day {day} release requires echo")
            model.add_release(rel["ecosystem"], rel["package"], rel["version"])
        for adv in ev["advisories"]:
            body = {**{k: v for k, v in adv.items() if k != "day"}, "day": day}
            r = ctx.post("/advisories", body, token=ctx.feed)
            expect_status(r, 201, f"day {day} advisory {adv['advisory_id']}")
            model.add_advisory(adv, day)
        for aid in ev["exploited"]:
            r = ctx.flag(aid, day)
            expect_status(r, 200, f"day {day} flag {aid}")
            model.flag(aid, day)
        for ch in ev["changes"]:
            dep = ch["deployment_id"]
            fields = {k: v for k, v in ch.items() if k != "deployment_id"}
            r = ctx.change(dep, day, **fields)
            expect_status(r, 200, f"day {day} change {dep}")
            model.change(dep, **fields)
        for tok in ev["tokens"]:
            ctx.ok_rotate(tok, day)
        for y in ev["yanks"]:
            r = ctx.post("/yanks", {"ecosystem": y["ecosystem"],
                                    "package": y["package"],
                                    "version": y["version"], "day": day},
                         token=ctx.feed)
            expect_status(r, 200, f"day {day} yank {y}")
            model.yank(y["ecosystem"], y["package"], y["version"])
        for f in ev["freezes"]:
            r = ctx.post("/freezes", {"deployment_id": f["deployment_id"],
                                      "from": f["from"], "until": f["until"],
                                      "day": day}, token=ctx.ops)
            expect_status(r, 201, f"day {day} freeze {f}")
            model.freeze(f["deployment_id"], f["from"], f["until"])
        for de in ev["deploys"]:
            dep = de["deployment_id"]
            for key, v in de["packages"].items():
                if v is None:
                    truth[dep].pop(key, None)
                else:
                    truth[dep][key] = v
        scanned_today = False
        for dep in sorted(truth):
            if model.reported.get(dep) != truth[dep]:
                pkgs = truth[dep]
                r = ctx.post(f"/deployments/{dep}/scans",
                             {"day": day, "packages": [
                                 {"ecosystem": e, "package": p,
                                  "version": pkgs[(e, p)]}
                                 for e, p in sorted(pkgs)]}, token=ctx.scanner)
                expect_status(r, 200, f"day {day} scan {dep}")
                model.scan(dep, dict(pkgs), day)
                scanned_today = True
        if ev["releases"] or ev["advisories"] or ev["exploited"] or ev["changes"] \
                or ev["tokens"] or ev["yanks"] or ev["freezes"] or scanned_today:
            highest = day
        snap_deps = {}
        for dep in sorted(model.settings):
            got = ctx.deployment(dep)
            pkgs = model.reported[dep] or {}
            want = {"deployment_id": dep,
                    "criticality": model.settings[dep]["criticality"],
                    "windows": model.settings[dep]["windows"],
                    "packages": [{"ecosystem": e, "package": p, "version": pkgs[(e, p)]}
                                 for e, p in sorted(pkgs)],
                    "last_scan_day": model.scanned[dep]}
            try:
                expect_fields(got, want, f"day {day} deployment {dep}")
            except CheckFailure as exc:
                raise CheckFailure(f"day {day}: {exc}") from None
            snap_deps[dep] = got
        expected_rows = model.exposures(highest)
        got_rows = _paginate(ctx, 3)
        try:
            expect_equal(got_rows, expected_rows, f"day {day} exposures")
        except CheckFailure as exc:
            raise CheckFailure(f"day {day}: {exc}") from None
        got_summary = ctx.summary()
        try:
            expect_fields(got_summary, model.summary(highest), f"day {day} summary")
        except CheckFailure as exc:
            raise CheckFailure(f"day {day}: {exc}") from None
        slots = ev["slots"]
        resp = ctx.plan(day, slots)
        plan = resp.json().get("plan") if resp.status == 201 else None
        expect_true(isinstance(plan, dict),
                    f"day {day}: plan 201 expected, got {resp.status} {resp.text[:150]}")
        reported = {d: (model.reported[d] or {}) for d in model.reported}
        windows = {d: list(model.settings[d]["windows"]) for d in model.settings}
        ups, cost = model.check_plan_hard(day, slots, plan, reported, windows)
        policy_issues.extend(model.policy_mismatches(day, ups, reported, windows))
        highest = day
        for u in ups:
            truth[u["deployment_id"]][(u["ecosystem"], u["package"])] = u["version"]
        risk, began = loss_day(truth, model.advisories, model.settings, began, day)
        loss_service += risk
        snaps[day] = {"exposures": model.exposures(day),
                      "summary": model.summary(day), "deps": snap_deps}
    # end of quarter: highest = 27; verify as_of snapshots for every day
    for day in range(len(quarter["days"])):
        got = _paginate(ctx, 3, as_of=day)
        try:
            expect_equal(got, snaps[day]["exposures"], f"as_of {day} exposures")
        except CheckFailure as exc:
            raise CheckFailure(f"as_of {day}: {exc}") from None
        s = ctx.get("/summary", token=ctx.ops, params={"as_of": day})
        expect_status(s, 200, f"summary as_of {day}")
        try:
            expect_equal(s.json(), snaps[day]["summary"], f"as_of {day} summary")
        except CheckFailure as exc:
            raise CheckFailure(f"as_of {day}: {exc}") from None
        for dep, want in snaps[day]["deps"].items():
            r = ctx.get(f"/deployments/{dep}", token=ctx.ops, params={"as_of": day})
            expect_status(r, 200, f"deployment {dep} as_of {day}")
            try:
                expect_equal(r.json()["deployment"], want,
                             f"deployment {dep} as_of {day}")
            except CheckFailure as exc:
                raise CheckFailure(f"as_of {day}: {exc}") from None
    expect_error(ctx.get("/summary", token=ctx.ops,
                         params={"as_of": len(quarter["days"])}),
                 422, "validation_failed", "as_of above highest")
    loss_start = simulate_starting_loss(quarter)
    res = {"loss_service": loss_service, "loss_start": loss_start,
           "policy_issues": policy_issues, "days": len(quarter["days"])}
    _CACHE["result"] = res
    return res


@check("quarter_s4_model_consistency_and_as_of",
       "§1/§Plans/§Requirements/as_of/§11 full quarter")
def quarter_s4_consistency(ctx: Ctx):
    res = _run(ctx)
    print(f"      [quarter-s4] {res['days']} days; service loss={res['loss_service']} "
          f"starting-policy loss={res['loss_start']}")


@check("quarter_s4_loss_not_worse_than_starting_policy",
       "§11/stage-4 starting policy baseline")
def quarter_s4_loss(ctx: Ctx):
    res = _run(ctx)
    print(f"      [quarter-s4] service loss={res['loss_service']} "
          f"starting-policy loss={res['loss_start']} "
          f"(difference {res['loss_service'] - res['loss_start']})")
    expect_true(res["loss_service"] <= res["loss_start"],
                f"service loss {res['loss_service']} worse than stage-3 starting "
                f"policy {res['loss_start']}")


@check("quarter_s4_policy_closing_and_order", "§Plans/ruling 1,8 planner policy",
       kind="policy")
def quarter_s4_policy(ctx: Ctx):
    res = _run(ctx)
    issues = res["policy_issues"]
    if issues:
        raise CheckFailure(f"{len(issues)} planner-policy deviation(s); first 5:\n      "
                           + "\n      ".join(issues[:5]))
