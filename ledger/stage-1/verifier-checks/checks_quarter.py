"""Stage-1 verifier checks: an independent seeded quarter, model-checked day by day.

Also compares the service's quarter loss against the §14 starting policy on the same
events, and checks the lead-ruled planner policy (lead-rulings.md, ruling 7).
"""
from __future__ import annotations

import copy
import random

from common import (OPS, SCANNER, CheckFailure, Ctx, expect_equal, expect_fields,
                    expect_status, expect_true, make_reset)
from registry import check

BASE_VERSIONS = ("1.0.0", "1.1.0", "1.2.0", "1.3.0")
PACKAGES = ("liba", "libq", "libz")


def ver(v: str) -> tuple[int, int, int]:
    a, b, c = v.split(".")
    return int(a), int(b), int(c)


def inside(v: str, ranges: list[dict]) -> bool:
    vt = ver(v)
    for r in ranges:
        intro = None if r["introduced"] is None else ver(r["introduced"])
        fixed = None if r["fixed"] is None else ver(r["fixed"])
        if (intro is None or vt >= intro) and (fixed is None or vt < fixed):
            return True
    return False


def offset(severity: int) -> int:
    if severity >= 90:
        return 7
    if severity >= 70:
        return 30
    if severity >= 40:
        return 90
    return 180


def exposure_weight(criticality: int, severity: int, exploited_day: int | None,
                    fix_by_day: int, day: int) -> int:
    w = criticality * severity
    if exploited_day is not None and exploited_day <= day:
        w *= 10
    if day > fix_by_day:
        w *= 5
    return w


# ------------------------------------------------------------------ model

class Model:
    def __init__(self, reset: dict):
        self.settings = {
            d["deployment_id"]: {"criticality": d["criticality"],
                                 "windows": list(d["windows"])}
            for d in reset["deployments"]
        }
        self.dep_order = [d["deployment_id"] for d in reset["deployments"]]
        self.reported: dict[str, dict[str, str] | None] = {
            d: None for d in self.dep_order}
        self.scanned: dict[str, int | None] = {d: None for d in self.dep_order}
        self.open: dict[str, dict[str, dict]] = {d: {} for d in self.dep_order}
        self.releases: dict[str, set[str]] = {}
        self.advisories: dict[str, dict] = {}

    def holding(self, packages: dict[str, str] | None) -> dict[str, tuple[str, str]]:
        found: dict[str, tuple[str, str]] = {}
        for pkg, running in (packages or {}).items():
            for aid, adv in self.advisories.items():
                if adv["package"] == pkg and inside(running, adv["ranges"]):
                    found[aid] = (pkg, running)
        return found

    def add_release(self, package: str, version: str) -> None:
        self.releases.setdefault(package, set()).add(version)

    def add_advisory(self, advisory: dict, day: int) -> None:
        aid = advisory["advisory_id"]
        self.advisories[aid] = {
            "advisory_id": aid, "package": advisory["package"],
            "ranges": copy.deepcopy(advisory["ranges"]),
            "severity": advisory["severity"], "likelihood": advisory["likelihood"],
            "published_day": day, "exploited_day": None,
        }
        # Publication opens exposures on deployments already reported running a hit.
        for dep in self.dep_order:
            if self.reported[dep] is None:
                continue
            hit = self.holding(self.reported[dep])
            for a, (pkg, running) in hit.items():
                if a == aid and a not in self.open[dep]:
                    self.open[dep][a] = {"package": pkg, "version": running,
                                         "opened_day": day}
            # Other advisories already open keep their state.

    def flag(self, advisory_id: str, day: int) -> None:
        self.advisories[advisory_id]["exploited_day"] = day

    def change(self, dep: str, **fields) -> None:
        self.settings[dep].update(fields)

    def scan(self, dep: str, packages: dict[str, str], day: int) -> None:
        self.reported[dep] = dict(packages)
        self.scanned[dep] = day
        hit = self.holding(packages)
        old = self.open[dep]
        for aid in list(old):
            if aid not in hit:
                del old[aid]
        for aid, (pkg, running) in hit.items():
            if aid in old:
                old[aid]["version"] = running
            else:
                old[aid] = {"package": pkg, "version": running, "opened_day": day}

    def exposures(self, day: int) -> list[dict]:
        rows = []
        for dep in sorted(self.open):
            for aid in sorted(self.open[dep]):
                rec = self.open[dep][aid]
                adv = self.advisories[aid]
                fb = rec["opened_day"] + offset(adv["severity"])
                rows.append({
                    "deployment_id": dep, "advisory_id": aid,
                    "package": rec["package"], "version": rec["version"],
                    "opened_day": rec["opened_day"], "fix_by": fb,
                    "exploited": adv["exploited_day"] is not None,
                    "overdue": day > fb,
                })
        return rows

    def summary(self, day: int) -> dict:
        rows = self.exposures(day)
        risk = 0
        for r in rows:
            adv = self.advisories[r["advisory_id"]]
            crit = self.settings[r["deployment_id"]]["criticality"]
            risk += exposure_weight(crit, adv["severity"], adv["exploited_day"],
                                    r["fix_by"], day)
        return {
            "day": day, "open_exposures": len(rows),
            "overdue": sum(1 for r in rows if r["overdue"]),
            "exploited_open": sum(1 for r in rows if r["exploited"]),
            "risk": risk,
        }

    def _exp_weight(self, dep: str, aid: str, rec: dict, day: int) -> int:
        adv = self.advisories[aid]
        fb = rec["opened_day"] + offset(adv["severity"])
        crit = self.settings[dep]["criticality"]
        return exposure_weight(crit, adv["severity"], adv["exploited_day"], fb, day)

    def closers(self, dep: str, pkg: str, running: str, advisory_id: str) -> list[str]:
        ranges = self.advisories[advisory_id]["ranges"]
        vr = ver(running)
        return sorted((v for v in self.releases.get(pkg, ())
                       if ver(v) > vr and not inside(v, ranges)), key=ver)

    def expected_plan(self, day: int, slots: int) -> list[dict]:
        """Lead ruling 7: per pair pick version closing max total open weight (tie newest);
        take top slots pairs by weight closed desc, lower deployment_id, then package."""
        pairs = []
        for dep in sorted(self.open):
            if day % 7 not in self.settings[dep]["windows"]:
                continue
            by_pkg: dict[str, list[tuple[str, dict]]] = {}
            for aid, rec in self.open[dep].items():
                by_pkg.setdefault(rec["package"], []).append((aid, rec))
            for pkg, exposures in by_pkg.items():
                running = self.reported[dep][pkg]
                candidates = [v for v in self.releases.get(pkg, ())
                              if ver(v) > ver(running)]
                best = None
                for cand in candidates:
                    closed_weight = 0
                    for aid, rec in exposures:
                        if not inside(cand, self.advisories[aid]["ranges"]):
                            closed_weight += self._exp_weight(dep, aid, rec, day)
                    if closed_weight <= 0:
                        continue
                    key = (closed_weight, ver(cand))
                    if best is None or key > best[0]:
                        best = (key, cand)
                if best is not None:
                    pairs.append((best[0][0], dep, pkg, best[1]))
        pairs.sort(key=lambda item: (-item[0], item[1], item[2]))
        return [{"deployment_id": dep, "package": pkg, "version": cand}
                for _, dep, pkg, cand in pairs[:slots]]

    def starting_plan(self, day: int, slots: int) -> list[dict]:
        """The §14 starting policy."""
        ranked = []
        for dep in sorted(self.open):
            if day % 7 not in self.settings[dep]["windows"]:
                continue
            for aid, rec in self.open[dep].items():
                running = rec["version"]
                targets = self.closers(dep, rec["package"], running, aid)
                if not targets:
                    continue
                ranked.append((-self._exp_weight(dep, aid, rec, day), dep, aid,
                               rec["package"], running, targets))
        ranked.sort(key=lambda item: (item[0], item[1], item[2]))
        upgrades, done = [], set()
        for _, dep, aid, pkg, running, targets in ranked:
            if (dep, pkg) in done:
                continue
            newest_inside = targets  # sorted oldest first; first outside range of this aid
            cand = targets[0]
            done.add((dep, pkg))
            upgrades.append({"deployment_id": dep, "package": pkg, "version": cand})
            if len(upgrades) >= slots:
                break
        return upgrades


def truth_holding(truth: dict[str, dict[str, str]],
                  advisories: dict[str, dict]) -> dict[tuple[str, str], tuple[str, str]]:
    """(deployment, advisory) -> (package, version) currently holding in truth."""
    out: dict[tuple[str, str], tuple[str, str]] = {}
    for dep, packages in truth.items():
        for pkg, running in packages.items():
            for aid, adv in advisories.items():
                if adv["package"] == pkg and inside(running, adv["ranges"]):
                    out[(dep, aid)] = (pkg, running)
    return out


# ------------------------------------------------------------------ quarter

def build_quarter(seed: int = 20261220, days: int = 28) -> dict:
    rng = random.Random(seed)
    packages = list(PACKAGES)
    team_ids = ["t1", "t2", "t3"]
    teams = [{"team_id": t, "token": f"q-token-{t}"} for t in team_ids]
    deployments = []
    for i in range(1, 9):
        w = sorted(rng.sample(range(7), rng.randint(1, 4)))
        deployments.append({
            "deployment_id": f"d{i:02d}", "team_id": team_ids[(i - 1) % 3],
            "criticality": rng.randint(1, 5), "windows": w,
        })
    reset = make_reset(teams, deployments, feed="q-feed-token",
                       scanner="q-scanner-token", ops="q-ops-token")
    initial = {}
    for d in deployments:
        dep = d["deployment_id"]
        names = rng.sample(packages, rng.randint(1, 2))
        initial[dep] = {p: rng.choice(["1.0.0", "1.1.0", "1.2.0"]) for p in names}

    ev_days = []
    for _ in range(days):
        ev_days.append({"releases": [], "advisories": [], "exploited": [],
                        "changes": [], "tokens": [], "deploys": [], "slots": 2})
    # Day 0: base releases.
    for p in packages:
        for v in BASE_VERSIONS:
            ev_days[0]["releases"].append({"package": p, "version": v, "day": 0})
    for day, (p, v) in {10: ("liba", "1.4.0"), 14: ("libq", "1.4.0"),
                        18: ("libz", "1.4.0")}.items():
        ev_days[day]["releases"].append({"package": p, "version": v, "day": day})

    ranges_pool = [
        [{"introduced": "1.0.0", "fixed": "1.2.0"}],
        [{"introduced": "1.1.0", "fixed": "1.3.0"}],
        [{"introduced": "1.0.0", "fixed": "1.4.0"}],
        [{"introduced": "1.2.0", "fixed": "1.4.0"}],
        [{"introduced": None, "fixed": "1.2.0"}],
        [{"introduced": "1.0.0", "fixed": None}],
        [{"introduced": "1.0.0", "fixed": "1.1.0"},
         {"introduced": "1.2.0", "fixed": "1.3.0"}],
    ]
    severities = [95, 85, 75, 55, 30, 80, 60, 20, 90, 70, 45, 35]
    advisory_days = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 13]
    advisories_made = []
    for i, day in enumerate(advisory_days):
        r = copy.deepcopy(ranges_pool[i % len(ranges_pool)])
        adv = {"advisory_id": f"ADV-{i:02d}", "package": packages[i % 3],
               "ranges": r, "severity": severities[i], "likelihood": rng.randint(0, 1000),
               "day": day}
        ev_days[day]["advisories"].append(adv)
        advisories_made.append(adv)
    for i, adv in enumerate(advisories_made):
        if i % 2 == 0:
            fday = adv["day"] + 2 + (i % 4)
            if fday < days:
                ev_days[fday]["exploited"].append(adv["advisory_id"])

    # Changes: criticality or windows on some days.
    for day in (6, 12, 18, 24):
        d = rng.choice(deployments)
        if rng.random() < 0.5:
            crit = rng.choice([c for c in range(1, 6) if c != d["criticality"]])
            ev_days[day]["changes"].append({"deployment_id": d["deployment_id"],
                                            "criticality": crit})
        else:
            w = sorted(rng.sample(range(7), rng.randint(1, 4)))
            ev_days[day]["changes"].append({"deployment_id": d["deployment_id"],
                                            "windows": w})
    # Token rotations.
    ev_days[5]["tokens"].append({"role": "feed", "token": "q-feed-2"})
    ev_days[11]["tokens"].append({"role": "scanner", "token": "q-scanner-2"})
    ev_days[15]["tokens"].append({"team_id": "t1", "token": "q-token-t1-2"})

    # Teams' own deploys on some days.
    def released_by(pkg: str, day: int) -> list[str]:
        out = list(BASE_VERSIONS)
        for p2, v2, d2 in (("liba", "1.4.0", 10), ("libq", "1.4.0", 14),
                           ("libz", "1.4.0", 18)):
            if p2 == pkg and day >= d2:
                out.append(v2)
        return out

    for day in (4, 9, 13, 17, 21, 25):
        d = rng.choice(deployments)["deployment_id"]
        pkg = rng.choice(packages)
        if rng.random() < 0.8:
            v = rng.choice(released_by(pkg, day))
            ev_days[day]["deploys"].append({"deployment_id": d,
                                            "packages": {pkg: v}})
        else:
            ev_days[day]["deploys"].append({"deployment_id": d, "packages": {pkg: None}})

    slots_cycle = [2, 3, 1, 4]
    for day in range(days):
        ev_days[day]["slots"] = slots_cycle[day % len(slots_cycle)]

    return {"reset": reset, "initial": initial, "days": ev_days}


# ------------------------------------------------------------------ runner

_QUARTER_CACHE: dict = {}


def _paginate_exposures(ctx: Ctx, limit: int = 3) -> list[dict]:
    rows: list[dict] = []
    after = None
    pages = 0
    while True:
        params = {"limit": limit}
        if after:
            params["after"] = after
        resp = ctx.get("/exposures", token=ctx.ops, params=params)
        expect_status(resp, 200, "GET /exposures during quarter")
        body = resp.json()
        page = body.get("exposures")
        expect_true(isinstance(page, list), f"exposures page is list: {body!r}")
        rows.extend(page)
        if not body.get("has_more"):
            return rows
        expect_true(bool(page), "non-final exposures page is non-empty")
        after = f"{page[-1]['deployment_id']}/{page[-1]['advisory_id']}"
        pages += 1
        expect_true(pages <= 200, "pagination did not terminate in quarter")


def _validate_plan(model: Model, day: int, slots: int, plan: dict,
                   reported: dict[str, dict[str, str]], upgrades: list[dict]) -> None:
    expect_fields(plan, {"day": day, "slots": slots}, f"day {day} plan echo")
    expect_true(isinstance(upgrades, list), f"day {day} upgrades is a list")
    expect_true(len(upgrades) <= slots,
                f"day {day}: {len(upgrades)} upgrades exceed slots {slots}")
    seen = set()
    for u in upgrades:
        expect_true(isinstance(u, dict), f"day {day}: upgrade not object: {u!r}")
        for field in ("deployment_id", "package", "version"):
            expect_true(isinstance(u.get(field), str),
                        f"day {day}: upgrade {field} must be a string: {u!r}")
        dep, pkg, target = u["deployment_id"], u["package"], u["version"]
        expect_true(dep in model.settings, f"day {day}: unknown deployment {dep}")
        win = model.settings[dep]["windows"]
        expect_true(day % 7 in win,
                    f"day {day}: upgrade {u} for deployment outside windows {win}")
        expect_true(pkg in reported[dep],
                    f"day {day}: upgrade {u} for package not run by {dep}")
        expect_true(target in model.releases.get(pkg, set()),
                    f"day {day}: upgrade target {pkg} {target} not released")
        expect_true(ver(target) > ver(reported[dep][pkg]),
                    f"day {day}: upgrade {u} not newer than running "
                    f"{reported[dep][pkg]}")
        pair = (dep, pkg)
        expect_true(pair not in seen, f"day {day}: duplicate upgrade for {pair}")
        seen.add(pair)
    # Rule 4: fewer than slots only when no further allowed upgrade closes an exposure.
    if len(upgrades) < slots:
        for dep in sorted(model.open):
            if day % 7 not in model.settings[dep]["windows"]:
                continue
            for aid, rec in model.open[dep].items():
                pair = (dep, rec["package"])
                if pair in seen:
                    continue
                running = reported[dep][rec["package"]]
                if model.closers(dep, rec["package"], running, aid):
                    raise CheckFailure(
                        f"day {day}: {len(upgrades)} of {slots} slots used while a released "
                        f"version newer than {running} would close {aid} on {dep}/"
                        f"{rec['package']}")


def _loss_for_day(truth: dict[str, dict[str, str]], advisories: dict[str, dict],
                  settings: dict[str, dict], began: dict[tuple[str, str], int],
                  day: int) -> tuple[int, dict[tuple[str, str], int]]:
    held = truth_holding(truth, advisories)
    new_began = {pair: began.get(pair, day) for pair in held}
    risk = 0
    for (dep, aid), (pkg, running) in held.items():
        adv = advisories[aid]
        fb = new_began[(dep, aid)] + offset(adv["severity"])
        risk += exposure_weight(settings[dep]["criticality"], adv["severity"],
                                adv["exploited_day"], fb, day)
    return risk, new_began


def simulate_starting_loss(quarter: dict) -> int:
    """Play the same quarter under the pure §14 starting policy (no HTTP), independent
    scanner reports and truth, and return its quarter loss."""
    model = Model(quarter["reset"])
    truth = {d: copy.deepcopy(pkgs) for d, pkgs in quarter["initial"].items()}
    began: dict[tuple[str, str], int] = {}
    loss = 0
    for day, ev in enumerate(quarter["days"]):
        for rel in ev["releases"]:
            model.add_release(rel["package"], rel["version"])
        for adv in ev["advisories"]:
            model.add_advisory(adv, day)
        for aid in ev["exploited"]:
            model.flag(aid, day)
        for ch in ev["changes"]:
            fields = {k: v for k, v in ch.items() if k != "deployment_id"}
            model.change(ch["deployment_id"], **fields)
        for dep_event in ev["deploys"]:
            dep = dep_event["deployment_id"]
            for pkg, v in dep_event["packages"].items():
                if v is None:
                    truth[dep].pop(pkg, None)
                else:
                    truth[dep][pkg] = v
        for dep in sorted(truth):
            if model.reported.get(dep) != truth[dep]:
                model.scan(dep, dict(truth[dep]), day)
        plan = model.starting_plan(day, ev["slots"])
        for u in plan:
            truth[u["deployment_id"]][u["package"]] = u["version"]
        risk, began = _loss_for_day(truth, model.advisories, model.settings, began, day)
        loss += risk
    return loss


def _run_quarter(ctx: Ctx) -> dict:
    if "result" in _QUARTER_CACHE:
        return _QUARTER_CACHE["result"]
    quarter = build_quarter()
    ctx.reset(quarter["reset"])
    model = Model(quarter["reset"])
    service_truth = {d: copy.deepcopy(pkgs) for d, pkgs in quarter["initial"].items()}
    began_service: dict[tuple[str, str], int] = {}
    loss_service = 0
    policy_mismatches: list[str] = []
    highest = 0

    def report_changes(day: int) -> bool:
        scanned = False
        for dep in sorted(service_truth):
            if model.reported.get(dep) != service_truth[dep]:
                pkgs = service_truth[dep]
                resp = ctx.scan(dep, {p: pkgs[p] for p in sorted(pkgs)}, day)
                expect_status(resp, 200, f"day {day} scan {dep}")
                model.scan(dep, dict(pkgs), day)
                scanned = True
        return scanned

    for day in range(len(quarter["days"])):
        ev = quarter["days"][day]
        # feed: releases, advisories, exploit flags
        for rel in ev["releases"]:
            resp = ctx.release(rel["package"], rel["version"], day)
            expect_status(resp, 201, f"day {day} release {rel['package']} {rel['version']}")
            expect_fields(resp.json(), {"release": {"package": rel["package"],
                                                    "version": rel["version"],
                                                    "day": day}},
                          f"day {day} release response")
            model.add_release(rel["package"], rel["version"])
        for adv in ev["advisories"]:
            body = {**{k: v for k, v in adv.items() if k != "day"}, "day": day}
            resp = ctx.post("/advisories", body, token=ctx.feed)
            expect_status(resp, 201, f"day {day} advisory {adv['advisory_id']}")
            expect_fields(resp.json(), {"advisory": {
                "advisory_id": adv["advisory_id"], "package": adv["package"],
                "ranges": adv["ranges"], "severity": adv["severity"],
                "likelihood": adv["likelihood"], "published_day": day,
                "exploited_day": None}}, f"day {day} advisory response")
            model.add_advisory(adv, day)
        for aid in ev["exploited"]:
            resp = ctx.flag(aid, day)
            expect_status(resp, 200, f"day {day} flag {aid}")
            expect_fields(resp.json(), {"advisory": {"advisory_id": aid,
                                                     "exploited_day": day}},
                          f"day {day} flag response")
            model.flag(aid, day)
        # ops: changes
        for ch in ev["changes"]:
            dep = ch["deployment_id"]
            fields = {k: v for k, v in ch.items() if k != "deployment_id"}
            resp = ctx.change(dep, day, **fields)
            expect_status(resp, 200, f"day {day} change {dep} {fields}")
            model.change(dep, **fields)
        # ops: token rotations
        for tok in ev["tokens"]:
            ctx.ok_rotate(tok, day)
        # teams deploy on their own
        for dep_event in ev["deploys"]:
            dep = dep_event["deployment_id"]
            for pkg, v in dep_event["packages"].items():
                if v is None:
                    service_truth[dep].pop(pkg, None)
                else:
                    service_truth[dep][pkg] = v
        # scanner reports truth changed since last scan
        scanned_today = report_changes(day)
        if (ev["releases"] or ev["advisories"] or ev["exploited"] or ev["changes"]
                or ev["tokens"] or scanned_today):
            highest = day

        # check deployments
        for dep in sorted(model.settings):
            got = ctx.deployment(dep)
            pkgs = model.reported[dep] or {}
            want = {
                "deployment_id": dep,
                "criticality": model.settings[dep]["criticality"],
                "windows": model.settings[dep]["windows"],
                "packages": [{"package": p, "version": pkgs[p]} for p in sorted(pkgs)],
                "last_scan_day": model.scanned[dep],
            }
            try:
                expect_fields(got, want, f"day {day} deployment {dep}")
            except CheckFailure as exc:
                raise CheckFailure(f"day {day}: {exc}") from None
        # check exposures (paginated) and summary as of the highest accepted day
        expected_rows = model.exposures(highest)
        got_rows = _paginate_exposures(ctx, limit=3)
        try:
            expect_equal(got_rows, expected_rows, f"day {day} exposures")
        except CheckFailure as exc:
            raise CheckFailure(f"day {day}: {exc}") from None
        try:
            expect_fields(ctx.summary(), model.summary(highest), f"day {day} summary")
        except CheckFailure as exc:
            raise CheckFailure(f"day {day}: {exc}") from None

        # plan
        slots = ev["slots"]
        resp = ctx.plan(day, slots)
        plan = resp.json().get("plan") if resp.status == 201 else None
        expect_true(isinstance(plan, dict),
                    f"day {day}: plan expected 201 with plan object, got {resp.status} "
                    f"{resp.text[:200]}")
        highest = day
        upgrades = plan.get("upgrades")
        _validate_plan(model, day, slots, plan,
                       {d: (model.reported[d] or {}) for d in model.reported}, upgrades)
        expected_policy = model.expected_plan(day, slots)
        got_policy = [{k: u.get(k) for k in ("deployment_id", "package", "version")}
                      for u in upgrades]
        if got_policy != expected_policy:
            policy_mismatches.append(
                f"day {day} slots {slots}: got {got_policy}, ruling policy expects "
                f"{expected_policy}")
        # carry out the day's upgrades in truth
        for u in upgrades:
            service_truth[u["deployment_id"]][u["package"]] = u["version"]

        # quarter loss: sum over days of weights of exposures holding in truth once the
        # day's plan has been carried out.
        risk, began_service = _loss_for_day(service_truth, model.advisories,
                                            model.settings, began_service, day)
        loss_service += risk

    loss_start = simulate_starting_loss(quarter)
    result = {"loss_service": loss_service, "loss_start": loss_start,
              "policy_mismatches": policy_mismatches,
              "days": len(quarter["days"])}
    _QUARTER_CACHE["result"] = result
    return result


@check("quarter_model_consistency", "§1/§8/§9/§10/§11 full quarter")
def quarter_consistency(ctx: Ctx):
    res = _run_quarter(ctx)
    print(f"      [quarter] {res['days']} days; service loss={res['loss_service']} "
          f"starting-policy loss={res['loss_start']}")


@check("quarter_policy_matches_lead_ruling", "§14/lead ruling 7 planner policy",
       kind="policy")
def quarter_policy(ctx: Ctx):
    res = _run_quarter(ctx)
    mismatches = res["policy_mismatches"]
    if mismatches:
        raise CheckFailure(
            f"{len(mismatches)} day(s) differ from the lead-ruled planner policy; first 3:\n"
            + "\n".join("      " + m for m in mismatches[:3]))


@check("quarter_loss_not_worse_than_starting_policy", "§11/§14/lead criterion 37")
def quarter_loss(ctx: Ctx):
    res = _run_quarter(ctx)
    print(f"      [quarter] service loss={res['loss_service']} "
          f"starting-policy loss={res['loss_start']} "
          f"(difference {res['loss_service'] - res['loss_start']})")
    expect_true(res["loss_service"] <= res["loss_start"],
                f"service quarter loss {res['loss_service']} is worse than the §14 "
                f"starting policy loss {res['loss_start']} "
                f"(difference +{res['loss_service'] - res['loss_start']})")
