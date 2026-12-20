"""Stage-2 verifier checks: independent seeded 28-day quarter across ecosystems,
shared slots, yanks and freezes; model-checks state and rules 3/4 (slot-aware),
compares loss with the stage-2 starting policy, and reports policy-order/closing
deviations separately.
"""
from __future__ import annotations

import copy
import functools
import random

import versions_s2 as V
from common import (SCANNER, CheckFailure, Ctx, expect_equal, expect_fields,
                    expect_status, expect_true, make_reset)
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


def offset(severity: int) -> int:
    return 7 if severity >= 90 else 30 if severity >= 70 else 90 if severity >= 40 else 180


def exp_weight(crit: int, severity: int, exploited_day: int | None, fix_by: int,
               day: int) -> int:
    w = crit * severity
    if exploited_day is not None and exploited_day <= day:
        w *= 10
    if day > fix_by:
        w *= 5
    return w


class Model2:
    def __init__(self, reset: dict):
        self.settings = {d["deployment_id"]: {"criticality": d["criticality"],
                                              "windows": list(d["windows"])}
                         for d in reset["deployments"]}
        self.dep_order = [d["deployment_id"] for d in reset["deployments"]]
        self.reported: dict[str, dict[tuple[str, str], str] | None] = {
            d: None for d in self.dep_order}
        self.scanned: dict[str, int | None] = {d: None for d in self.dep_order}
        self.open: dict[str, dict[str, dict]] = {d: {} for d in self.dep_order}
        self.releases: dict[tuple[str, str], list[str]] = {}
        self.yanked: set[tuple[str, str, object]] = set()
        self.advisories: dict[str, dict] = {}
        self.freezes: list[tuple[str, int, int]] = []

    # -- state ------------------------------------------------------------
    def add_release(self, eco: str, pkg: str, ver: str) -> None:
        self.releases.setdefault((eco, pkg), []).append(ver)

    def yank(self, eco: str, pkg: str, ver: str) -> None:
        self.yanked.add((eco, pkg, V.key(eco, ver)))

    def freeze(self, dep: str, frm: int, until: int) -> None:
        self.freezes.append((dep, frm, until))

    def frozen(self, dep: str, day: int) -> bool:
        return any(d == dep and a <= day <= b for d, a, b in self.freezes)

    def add_advisory(self, adv: dict, day: int) -> None:
        aid = adv["advisory_id"]
        self.advisories[aid] = {
            "advisory_id": aid, "ecosystem": adv.get("ecosystem", "plain"),
            "package": adv["package"], "ranges": copy.deepcopy(adv["ranges"]),
            "severity": adv["severity"], "likelihood": adv["likelihood"],
            "published_day": day, "exploited_day": None,
        }
        for dep in self.dep_order:
            if self.reported[dep] is None:
                continue
            for a, hit in self.holding(self.reported[dep]).items():
                if a == aid and a not in self.open[dep]:
                    eco, pkg, running = hit
                    self.open[dep][a] = {"ecosystem": eco, "package": pkg,
                                         "version": running, "opened_day": day}

    def flag(self, aid: str, day: int) -> None:
        self.advisories[aid]["exploited_day"] = day

    def change(self, dep: str, **fields) -> None:
        self.settings[dep].update(fields)

    def holding(self, packages: dict[tuple[str, str], str]):
        found = {}
        for (eco, pkg), running in packages.items():
            for aid, adv in self.advisories.items():
                if adv["ecosystem"] == eco and adv["package"] == pkg \
                        and V.inside(eco, running, adv["ranges"]):
                    found[aid] = (eco, pkg, running)
        return found

    def scan(self, dep: str, packages: dict[tuple[str, str], str], day: int) -> None:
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

    def exposures(self, highest: int) -> list[dict]:
        rows = []
        for dep in sorted(self.open):
            for aid in sorted(self.open[dep]):
                rec = self.open[dep][aid]
                adv = self.advisories[aid]
                fb = rec["opened_day"] + offset(adv["severity"])
                rows.append({
                    "deployment_id": dep, "advisory_id": aid,
                    "ecosystem": rec["ecosystem"], "package": rec["package"],
                    "version": rec["version"], "opened_day": rec["opened_day"],
                    "fix_by": fb, "exploited": adv["exploited_day"] is not None,
                    "overdue": highest > fb,
                })
        return rows

    def summary(self, highest: int) -> dict:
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

    def _ew(self, dep: str, aid: str, rec: dict, day: int) -> int:
        adv = self.advisories[aid]
        fb = rec["opened_day"] + offset(adv["severity"])
        return exp_weight(self.settings[dep]["criticality"], adv["severity"],
                          adv["exploited_day"], fb, day)

    # -- plan helpers -----------------------------------------------------
    def non_yanked_newer_closers(self, eco, pkg, running, adv) -> list[str]:
        out = []
        for rel in self.releases.get((eco, pkg), []):
            if V.compare(eco, rel, running) <= 0:
                continue
            if (eco, pkg, V.key(eco, rel)) in self.yanked:
                continue
            if V.inside(eco, rel, adv["ranges"]):
                continue
            out.append(rel)
        out.sort(key=V.sort_key(eco))
        return out

    def slot_cost(self, upgrades: list[dict]) -> int:
        plain = 0
        groups = set()
        for u in upgrades:
            if u["ecosystem"] == "plain":
                plain += 1
            else:
                groups.add((u["ecosystem"], u["package"],
                            V.key(u["ecosystem"], u["version"])))
        return plain + len(groups)

    def check_plan(self, day: int, slots: int, plan: dict, reported: dict) -> list[dict]:
        expect_fields(plan, {"day": day, "slots": slots}, f"day {day} plan echo")
        upgrades = plan.get("upgrades")
        expect_true(isinstance(upgrades, list), f"day {day} upgrades list")
        seen = set()
        for u in upgrades:
            expect_true(isinstance(u, dict), f"day {day} upgrade object {u!r}")
            for f in ("deployment_id", "ecosystem", "package", "version"):
                expect_true(isinstance(u.get(f), str),
                            f"day {day} upgrade field {f}: {u!r}")
            dep, eco, pkg, ver = (u["deployment_id"], u["ecosystem"], u["package"],
                                  u["version"])
            expect_true(eco in V.ECOSYSTEMS, f"day {day} upgrade ecosystem {u!r}")
            expect_true(dep in self.settings, f"day {day} unknown deployment {dep}")
            win = self.settings[dep]["windows"]
            expect_true(day % 7 in win,
                        f"day {day} upgrade {u} outside windows {win}")
            expect_true(not self.frozen(dep, day),
                        f"day {day} upgrade {u} for frozen deployment")
            expect_true((eco, pkg) in reported[dep],
                        f"day {day} upgrade {u} for package not run")
            running = reported[dep][(eco, pkg)]
            matches = [r for r in self.releases.get((eco, pkg), [])
                       if V.same(eco, r, ver)]
            expect_true(bool(matches),
                        f"day {day} upgrade {u} version not released")
            expect_true(V.compare(eco, ver, running) > 0,
                        f"day {day} upgrade {u} not newer than {running}")
            expect_true((eco, pkg, V.key(eco, ver)) not in self.yanked,
                        f"day {day} upgrade {u} targets yanked release")
            pair = (dep, eco, pkg)
            expect_true(pair not in seen, f"day {day} duplicate upgrade {pair}")
            seen.add(pair)
        cost = self.slot_cost(upgrades)
        expect_true(cost <= slots,
                    f"day {day}: slot cost {cost} > slots {slots} "
                    f"({len(upgrades)} upgrades)")
        if cost < slots:
            for dep in sorted(self.open):
                if day % 7 not in self.settings[dep]["windows"] \
                        or self.frozen(dep, day):
                    continue
                for aid, rec in self.open[dep].items():
                    pair = (dep, rec["ecosystem"], rec["package"])
                    if pair in seen:
                        continue
                    running = reported[dep][(rec["ecosystem"], rec["package"])]
                    if self.non_yanked_newer_closers(rec["ecosystem"],
                                                     rec["package"], running,
                                                     self.advisories[aid]):
                        raise CheckFailure(
                            f"day {day}: plan uses {cost} of {slots} slots while "
                            f"upgrading {dep} {rec['ecosystem']} {rec['package']} "
                            f"would close {aid}")
        return upgrades

    def policy_mismatches(self, day: int, upgrades: list[dict],
                          reported: dict) -> list[str]:
        """Lead ruling 3/4 policy only: every upgrade closes an open exposure, and
        upgrades are ordered by slot-group weight closed desc, then deployment_id,
        ecosystem, package asc."""
        out = []
        weights = {}
        for u in upgrades:
            dep, eco, pkg, ver = (u["deployment_id"], u["ecosystem"], u["package"],
                                  u["version"])
            w = 0
            for aid, rec in self.open[dep].items():
                if rec["ecosystem"] == eco and rec["package"] == pkg \
                        and not V.inside(eco, ver, self.advisories[aid]["ranges"]):
                    w += self._ew(dep, aid, rec, day)
            weights[id(u)] = w
            if w == 0:
                out.append(f"day {day}: non-closing upgrade {u}")
        group_total = {}
        for u in upgrades:
            if u["ecosystem"] == "plain":
                key = ("plain", id(u))
            else:
                key = ("group", u["ecosystem"], u["package"],
                       V.key(u["ecosystem"], u["version"]))
            group_total[key] = group_total.get(key, 0) + weights[id(u)]
        keyed = []
        for u in upgrades:
            if u["ecosystem"] == "plain":
                gkey = ("plain", id(u))
            else:
                gkey = ("group", u["ecosystem"], u["package"],
                        V.key(u["ecosystem"], u["version"]))
            keyed.append((-group_total[gkey], u["deployment_id"], u["ecosystem"],
                          u["package"], u))
        ordered = [k[-1] for k in sorted(keyed, key=lambda x: x[:-1])]
        if ordered != upgrades:
            got = [(u["deployment_id"], u["ecosystem"], u["package"])
                   for u in upgrades]
            want = [(u["deployment_id"], u["ecosystem"], u["package"])
                    for u in ordered]
            out.append(f"day {day}: plan order {got} != ruling order {want}")
        return out

    def starting_plan(self, day: int, slots: int,
                      reported: dict[str, dict[tuple[str, str], str]]) -> list[dict]:
        ranked = []
        for dep in sorted(self.open):
            if day % 7 not in self.settings[dep]["windows"] or self.frozen(dep, day):
                continue
            for aid, rec in self.open[dep].items():
                running = rec["version"]
                closers = self.non_yanked_newer_closers(
                    rec["ecosystem"], rec["package"], running, self.advisories[aid])
                if not closers:
                    continue
                ranked.append((-self._ew(dep, aid, rec, day), dep, aid,
                               rec["ecosystem"], rec["package"], running, closers))
        ranked.sort(key=lambda x: (x[0], x[1], x[2]))
        plan: list[dict] = []
        plain_count = 0
        groups: set = set()
        pairs: set = set()
        for _, dep, aid, eco, pkg, running, closers in ranked:
            if (dep, eco, pkg) in pairs:
                continue
            for cand in closers:
                if eco == "plain":
                    new_cost = plain_count + 1 + len(groups)
                else:
                    gkey = (eco, pkg, V.key(eco, cand))
                    new_cost = plain_count + len(groups) + (0 if gkey in groups else 1)
                if new_cost > slots:
                    continue
                plan.append({"deployment_id": dep, "ecosystem": eco,
                             "package": pkg, "version": cand})
                pairs.add((dep, eco, pkg))
                if eco == "plain":
                    plain_count += 1
                else:
                    groups.add((eco, pkg, V.key(eco, cand)))
                break
        return plan


def truth_exposures(truth: dict[str, dict[tuple[str, str], str]],
                    advisories: dict[str, dict]):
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
    for (dep, aid), _v in held.items():
        adv = advisories[aid]
        fb = new_began[(dep, aid)] + offset(adv["severity"])
        risk += exp_weight(settings[dep]["criticality"], adv["severity"],
                           adv["exploited_day"], fb, day)
    return risk, new_began


# ------------------------------------------------------------------ quarter

def build_quarter(seed: int = 20261220, days: int = 28) -> dict:
    rng = random.Random(seed)
    team_ids = ["t1", "t2", "t3"]
    teams = [{"team_id": t, "token": f"q2-token-{t}"} for t in team_ids]
    deployments = []
    for i in range(1, 11):
        windows = sorted(rng.sample(range(7), rng.randint(1, 4)))
        deployments.append({
            "deployment_id": f"d{i:02d}", "team_id": team_ids[(i - 1) % 3],
            "criticality": rng.randint(1, 5), "windows": windows})
    reset = make_reset(teams, deployments, feed="q2-feed-token",
                       scanner="q2-scanner-token", ops="q2-ops-token")
    initial = {}
    for d in deployments:
        dep = d["deployment_id"]
        chosen = rng.sample(PACKAGES, rng.randint(2, 3))
        initial[dep] = {}
        for eco, pkg in chosen:
            pool = BASE_VERSIONS[(eco, pkg)]
            initial[dep][(eco, pkg)] = rng.choice(pool[:-1])
    ev = [{"releases": [], "advisories": [], "exploited": [], "changes": [],
           "tokens": [], "deploys": [], "yanks": [], "freezes": [], "slots": 2}
          for _ in range(days)]
    # day 0 base releases for every package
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
        # keep ranges within the package's version family (libq has no 2.0 versions)
        if pkg == "libq":
            if eco == "wren":
                ranges = [[{"introduced": "1.0.0", "fixed": "1.2.0"}],
                          [{"introduced": "1.0.0", "fixed": None}]][i % 2]
            elif eco == "heron":
                ranges = [[{"introduced": "1.0", "fixed": "1.2"}],
                          [{"introduced": "1.0", "fixed": None}]][i % 2]
        adv = {"advisory_id": f"ADV2-{i:02d}", "ecosystem": eco, "package": pkg,
               "ranges": ranges, "severity": sev[i], "likelihood": rng.randint(0, 1000),
               "day": day}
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
    ev[5]["tokens"].append({"role": "feed", "token": "q2-feed-2"})
    ev[11]["tokens"].append({"role": "scanner", "token": "q2-scanner-2"})
    ev[16]["tokens"].append({"team_id": "t1", "token": "q2-token-t1-2"})
    # yanks of released baseline versions
    for day, eco, pkg, ver in [(8, "wren", "libz", "1.2.0"),
                               (12, "heron", "libz", "2.0"),
                               (18, "crane", "libz", "1.2-2"),
                               (21, "plain", "libz", "1.2.0")]:
        ev[day]["yanks"].append({"ecosystem": eco, "package": pkg, "version": ver,
                                 "day": day})
    # freezes: (day, dep, from, until)
    for day, dep, frm, until in [(2, "d03", 2, 4), (9, "d05", 10, 12),
                                 (15, "d02", 15, 15), (22, "d07", 22, 24)]:
        ev[day]["freezes"].append({"deployment_id": dep, "from": frm,
                                   "until": until, "day": day})

    def released_by(day: int) -> dict[tuple[str, str], list[str]]:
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
            v = rng.choice(rel[(eco, pkg)])
            ev[day]["deploys"].append({"deployment_id": dep,
                                       "packages": {(eco, pkg): v}})
        else:
            ev[day]["deploys"].append({"deployment_id": dep,
                                       "packages": {(eco, pkg): None}})
    slots_cycle = [2, 3, 1, 4]
    for day in range(days):
        ev[day]["slots"] = slots_cycle[day % len(slots_cycle)]
    return {"reset": reset, "initial": initial, "days": ev}


def simulate_starting_loss(quarter: dict) -> int:
    model = Model2(quarter["reset"])
    truth = {d: copy.deepcopy(p) for d, p in quarter["initial"].items()}
    began: dict[tuple[str, str], int] = {}
    loss = 0
    for day, ev in enumerate(quarter["days"]):
        for rel in ev["releases"]:
            model.add_release(rel["ecosystem"], rel["package"], rel["version"])
        for adv in ev["advisories"]:
            model.add_advisory(adv, day)
        for aid in ev["exploited"]:
            model.flag(aid, day)
        for ch in ev["changes"]:
            fields = {k: v for k, v in ch.items() if k != "deployment_id"}
            model.change(ch["deployment_id"], **fields)
        for y in ev["yanks"]:
            model.yank(y["ecosystem"], y["package"], y["version"])
        for f in ev["freezes"]:
            model.freeze(f["deployment_id"], f["from"], f["until"])
        for de in ev["deploys"]:
            dep = de["deployment_id"]
            for key, v in de["packages"].items():
                if v is None:
                    truth[dep].pop(key, None)
                else:
                    truth[dep][key] = v
        for dep in sorted(truth):
            if model.reported.get(dep) != truth[dep]:
                model.scan(dep, dict(truth[dep]), day)
        reported = {d: (model.reported[d] or {}) for d in model.reported}
        plan = model.starting_plan(day, ev["slots"], reported)
        for u in plan:
            truth[u["deployment_id"]][(u["ecosystem"], u["package"])] = u["version"]
        risk, began = loss_day(truth, model.advisories, model.settings, began, day)
        loss += risk
    return loss


_CACHE: dict = {}


def _paginate(ctx: Ctx, limit: int = 3) -> list[dict]:
    rows, after, pages = [], None, 0
    while True:
        params = {"limit": limit}
        if after:
            params["after"] = after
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
    model = Model2(quarter["reset"])
    truth = {d: copy.deepcopy(p) for d, p in quarter["initial"].items()}
    began: dict[tuple[str, str], int] = {}
    loss_service = 0
    policy_issues: list[str] = []
    highest = 0
    for day, ev in enumerate(quarter["days"]):
        for rel in ev["releases"]:
            r = ctx.post("/releases", {"ecosystem": rel["ecosystem"],
                                       "package": rel["package"],
                                       "version": rel["version"], "day": day},
                         token=ctx.feed)
            expect_status(r, 201, f"day {day} release {rel}")
            expect_fields(r.json(), {"release": {
                "ecosystem": rel["ecosystem"], "package": rel["package"],
                "version": rel["version"], "day": day}})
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
            r = s2_yank_quarter(ctx, y, day)
            expect_status(r, 200, f"day {day} yank {y}")
            expect_fields(r.json(), {"yank": {
                "ecosystem": y["ecosystem"], "package": y["package"],
                "version": y["version"], "day": day}}, f"day {day} yank response")
            model.yank(y["ecosystem"], y["package"], y["version"])
        for f in ev["freezes"]:
            r = ctx.post("/freezes", {"deployment_id": f["deployment_id"],
                                      "from": f["from"], "until": f["until"],
                                      "day": day}, token=ctx.ops)
            expect_fields(expect_ok_status(r, 201, f"day {day} freeze {f}").json(),
                          {"freeze": {"deployment_id": f["deployment_id"],
                                      "from": f["from"], "until": f["until"],
                                      "day": day}})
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
                                 {"ecosystem": e, "package": p, "version": pkgs[(e, p)]}
                                 for e, p in sorted(pkgs)]}, token=ctx.scanner)
                expect_status(r, 200, f"day {day} scan {dep}")
                model.scan(dep, dict(pkgs), day)
                scanned_today = True
        if ev["releases"] or ev["advisories"] or ev["exploited"] or ev["changes"] \
                or ev["tokens"] or ev["yanks"] or ev["freezes"] or scanned_today:
            highest = day
        # deployments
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
        expected_rows = model.exposures(highest)
        got_rows = _paginate(ctx, 3)
        try:
            expect_equal(got_rows, expected_rows, f"day {day} exposures")
        except CheckFailure as exc:
            raise CheckFailure(f"day {day}: {exc}") from None
        try:
            expect_fields(ctx.summary(), model.summary(highest),
                          f"day {day} summary")
        except CheckFailure as exc:
            raise CheckFailure(f"day {day}: {exc}") from None
        slots = ev["slots"]
        resp = ctx.plan(day, slots)
        plan = resp.json().get("plan") if resp.status == 201 else None
        expect_true(isinstance(plan, dict),
                    f"day {day}: plan 201 expected, got {resp.status} {resp.text[:150]}")
        highest = day
        reported = {d: (model.reported[d] or {}) for d in model.reported}
        upgrades = model.check_plan(day, slots, plan, reported)
        policy_issues.extend(model.policy_mismatches(day, upgrades, reported))
        for u in upgrades:
            truth[u["deployment_id"]][(u["ecosystem"], u["package"])] = u["version"]
        risk, began = loss_day(truth, model.advisories, model.settings, began, day)
        loss_service += risk
    loss_start = simulate_starting_loss(quarter)
    res = {"loss_service": loss_service, "loss_start": loss_start,
           "policy_issues": policy_issues, "days": len(quarter["days"])}
    _CACHE["result"] = res
    return res


def expect_ok_status(resp, status, what):
    from common import expect_status
    return expect_status(resp, status, what)


def s2_yank_quarter(ctx: Ctx, y: dict, day: int):
    return ctx.post("/yanks", {"ecosystem": y["ecosystem"], "package": y["package"],
                               "version": y["version"], "day": day}, token=ctx.feed)


@check("quarter_s2_model_consistency", "§1/§Ecosystems/§Plans/§Yanks/§Freezes/§11")
def quarter_s2_consistency(ctx: Ctx):
    res = _run(ctx)
    print(f"      [quarter-s2] {res['days']} days; service loss={res['loss_service']} "
          f"starting-policy loss={res['loss_start']}")


@check("quarter_s2_loss_not_worse_than_starting_policy",
       "§11/stage-2 starting policy baseline")
def quarter_s2_loss(ctx: Ctx):
    res = _run(ctx)
    print(f"      [quarter-s2] service loss={res['loss_service']} "
          f"starting-policy loss={res['loss_start']} "
          f"(difference {res['loss_service'] - res['loss_start']})")
    expect_true(res["loss_service"] <= res["loss_start"],
                f"service quarter loss {res['loss_service']} worse than stage-2 starting "
                f"policy loss {res['loss_start']} "
                f"(difference +{res['loss_service'] - res['loss_start']})")


@check("quarter_s2_policy_closing_and_order", "§Plans/ruling 3-4 planner policy",
       kind="policy")
def quarter_s2_policy(ctx: Ctx):
    res = _run(ctx)
    issues = res["policy_issues"]
    if issues:
        raise CheckFailure(
            f"{len(issues)} planner-policy deviation(s); first 5:\\n      "
            + "\\n      ".join(issues[:5]))
