#!/usr/bin/env python3
"""Stage-4 dashboard real-browser acceptance checks (verifier-owned, Playwright).

Checks GET /dashboard at desktop (1440x900) and narrow (390x844) widths: self-contained
same-origin loading, data-testid contract, summary integers, first-50 ordered rows and
row fields, ecosystem filter values/filtering, error state hiding fleet, success clearing
error, refresh retaining token+filter, and pre-open hidden fleet.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from common import Api, CheckFailure, expect_equal, expect_true  # noqa: E402

ECOSYSTEMS = ["", "plain", "wren", "heron", "crane"]
FEED, SCANNER, OPS = "dash-feed", "dash-scanner", "dash-ops"
T1, T2 = "dash-t1", "dash-t2"


def api_post(api: Api, path, body, token, key="__auto__"):
    r = api.post(path, body, token=token, key=key, limit=10.0, timeout=15.0)
    if r.status not in (200, 201, 204):
        raise CheckFailure(f"setup POST {path} -> {r.status} {r.text[:200]}")
    return r


def setup_state(api: Api) -> None:
    deployments = [{"deployment_id": f"d{i:03d}", "team_id": "t1" if i % 2 else "t2",
                    "criticality": (i % 5) + 1, "windows": [0, 1, 2, 3, 4, 5, 6]}
                   for i in range(1, 31)]
    deployments.append({"deployment_id": "d.1:a-b_c", "team_id": "t1",
                        "criticality": 4, "windows": [0, 1, 2, 3, 4, 5, 6]})
    reset = {"teams": [{"team_id": "t1", "token": T1}, {"team_id": "t2", "token": T2}],
             "deployments": deployments, "feed_token": FEED, "scanner_token": SCANNER,
             "ops_token": OPS}
    api_post(api, "/_test/reset", reset, token=None, key=None)
    # releases
    for eco, pkg, v1, v2 in [
        ("plain", "libz", "1.0.0", "1.2.0"), ("wren", "libz", "1.0.0", "1.2.0"),
        ("heron", "libz", "1.0", "2.0"), ("crane", "libz", "1.0", "2.0"),
        ("plain", "libq", "1.0.0", "2.0.0"),
    ]:
        for v in (v1, v2):
            api_post(api, "/releases", {"ecosystem": eco, "package": pkg, "version": v,
                                        "day": 0}, FEED)
    advisories = [
        ("P-open", "plain", "libz", "1.0.0", "1.2.0", 50),
        ("P-exp", "plain", "libz", "1.0.0", "1.2.0", 90),
        ("P-over", "plain", "libz", "1.0.0", "1.2.0", 95),
        ("W-open", "wren", "libz", "1.0.0", "1.2.0", 50),
        ("W-exp", "wren", "libz", "1.0.0", "1.2.0", 90),
        ("W-over", "wren", "libz", "1.0.0", "1.2.0", 95),
        ("H-open", "heron", "libz", "1.0", "2.0", 80),
        ("H-exp", "heron", "libz", "1.0", "2.0", 95),
        ("C-open", "crane", "libz", "1.0", "2.0", 60),
        ("C-over", "crane", "libz", "1.0", "2.0", 95),
        ("A.1:x-y_z", "plain", "libq", "1.0.0", "2.0.0", 95),
    ]
    for aid, eco, pkg, intro, fixed, sev in advisories:
        api_post(api, "/advisories", {
            "advisory_id": aid, "ecosystem": eco, "package": pkg,
            "ranges": [{"introduced": intro, "fixed": fixed}],
            "severity": sev, "likelihood": 100, "day": 0}, FEED)
    running = [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"},
               {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
               {"ecosystem": "heron", "package": "libz", "version": "1.0"},
               {"ecosystem": "crane", "package": "libz", "version": "1.0"}]
    for i in range(1, 31):
        api_post(api, f"/deployments/d{i:03d}/scans",
                 {"day": 0, "packages": running}, SCANNER)
    api_post(api, "/deployments/d.1:a-b_c/scans", {"day": 0, "packages": [
        {"ecosystem": "plain", "package": "libz", "version": "1.0.0"},
        {"ecosystem": "plain", "package": "libq", "version": "1.0.0"}]}, SCANNER)
    for aid in ("P-exp", "W-exp", "H-exp"):
        api_post(api, f"/advisories/{aid}/exploited", {"day": 5}, FEED)
    # raise highest accepted day to 20 so some exposures are overdue
    api_post(api, "/releases", {"package": "daypkg", "version": "1.0.0", "day": 20},
             FEED)


def expected_rows(api: Api, eco: str) -> list[dict]:
    params = {"limit": 500}
    if eco:
        params["ecosystem"] = eco
    r = api.get("/exposures", token=OPS, params=params, limit=5.0)
    if r.status != 200:
        raise CheckFailure(f"GET /exposures?ecosystem={eco} -> {r.status} {r.text[:200]}")
    return r.json()["exposures"][:50]


def expected_summary(api: Api) -> dict:
    r = api.get("/summary", token=OPS, limit=5.0)
    if r.status != 200:
        raise CheckFailure(f"GET /summary -> {r.status}")
    return r.json()


def expected_row_view(rows: list[dict]) -> list[dict]:
    out = []
    for e in rows:
        state = ("exploited" if e["exploited"]
                 else "overdue" if e["overdue"] else "open")
        out.append({
            "testid": f"exposure-{e['deployment_id']}/{e['advisory_id']}",
            "package": f"{e['ecosystem']} {e['package']}",
            "version": e["version"],
            "due": str(e["fix_by"]),
            "state": state,
        })
    return out


def visible_count(page, selector: str) -> int:
    return page.locator(selector + ":visible").count()


def assert_fleet_hidden(page) -> None:
    sc = visible_count(page, '[data-testid^="summary-"]')
    ec = visible_count(page, '[data-testid^="exposure-"]')
    expect_true(sc == 0, f"{sc} summary-* elements visible while they should be hidden")
    expect_true(ec == 0, f"{ec} exposure-* elements visible while they should be hidden")


def wait_for_summary(page, summary: dict, timeout: int = 6000) -> None:
    page.wait_for_selector('[data-testid="summary-day"]', state="visible", timeout=timeout)
    deadline = time.monotonic() + timeout / 1000
    fields = {"summary-day": summary["day"],
              "summary-open-exposures": summary["open_exposures"],
              "summary-overdue": summary["overdue"],
              "summary-exploited-open": summary["exploited_open"],
              "summary-risk": summary["risk"]}
    while time.monotonic() < deadline:
        bad = []
        for tid, want in fields.items():
            loc = page.locator(f'[data-testid="{tid}"]')
            if loc.count() != 1:
                bad.append(f"{tid} count={loc.count()}")
                continue
            text = loc.first.inner_text().strip()
            if not re.fullmatch(r"[0-9]+", text):
                bad.append(f"{tid} text={text!r} not plain decimal")
            elif int(text) != want:
                bad.append(f"{tid} text={text} != {want}")
        if not bad:
            return
        page.wait_for_timeout(100)
    raise CheckFailure(f"summary fields not updated to {fields}: {bad}")


def wait_for_rows(page, view: list[dict], timeout: int = 6000) -> list[dict]:
    selector = '[data-testid="exposures"]'
    page.wait_for_selector(selector, state="attached", timeout=timeout)
    deadline = time.monotonic() + timeout / 1000
    last = None
    while time.monotonic() < deadline:
        data = page.evaluate(
            """(selector) => {
                const cont = document.querySelector(selector);
                if (!cont) return null;
                const children = Array.from(cont.children);
                return children.map(ch => {
                    const tid = ch.getAttribute('data-testid');
                    const nested = {};
                    for (const suffix of ['-package', '-version', '-due', '-state']) {
                        const el = ch.querySelector(
                            '[data-testid="' + tid + suffix + '"]');
                        nested[suffix] = el ? el.textContent.trim() : null;
                    }
                    return {testid: tid, nested};
                });
            }""", selector)
        last = data
        if data is not None and len(data) == len(view):
            return data
        page.wait_for_timeout(100)
    raise CheckFailure(f"exposures rows not updated: want {len(view)}, last={last!r}")


def compare_rows(data: list[dict], view: list[dict], what: str) -> None:
    if data is None:
        raise CheckFailure(f"{what}: exposures container missing")
    got_ids = [r["testid"] for r in data]
    want_ids = [r["testid"] for r in view]
    if got_ids != want_ids:
        raise CheckFailure(
            f"{what}: row order/count differs\n  got  {got_ids[:12]}\n  want {want_ids[:12]}\n"
            f"  got count={len(got_ids)} want count={len(want_ids)}")
    for got, want in zip(data, view):
        for suffix, field in (("-package", "package"), ("-version", "version"),
                              ("-due", "due"), ("-state", "state")):
            if got["nested"].get(suffix) != want[field]:
                raise CheckFailure(
                    f"{what}: row {want['testid']} {suffix} = "
                    f"{got['nested'].get(suffix)!r}, expected {want[field]!r}")


def check_external_requests(requests: list[str], base_url: str) -> None:
    from urllib.parse import urlparse
    base = urlparse(base_url)
    for url in requests:
        parsed = urlparse(url)
        if parsed.scheme in ("data", "blob", "about"):
            continue
        if parsed.netloc != base.netloc:
            raise CheckFailure(f"dashboard loaded from external host: {url}")


def run_viewport(browser, api: Api, base_url: str, width: int, height: int,
                 shots: Path | None, name: str) -> None:
    context = browser.new_context(viewport={"width": width, "height": height})
    page = context.new_page()
    requests: list[str] = []
    page.on("request", lambda req: requests.append(req.url))
    page_errors: list[str] = []

    def on_page_error(exc):
        page_errors.append(str(exc))

    page.on("pageerror", on_page_error)
    try:
        page.goto(base_url + "/dashboard", wait_until="load")
        page.wait_for_timeout(300)
        # before open: no summary-* or exposure-* visible; error absent/hidden
        assert_fleet_hidden(page)
        expect_true(visible_count(page, '[data-testid="dashboard-error"]') == 0,
                    "dashboard-error visible before any open")
        token = page.locator('[data-testid="dashboard-token"]')
        open_btn = page.locator('[data-testid="dashboard-open"]')
        refresh_btn = page.locator('[data-testid="dashboard-refresh"]')
        select = page.locator('[data-testid="exposures-ecosystem"]')
        for label, loc in (("token", token), ("open", open_btn),
                           ("refresh", refresh_btn), ("ecosystem select", select)):
            expect_true(loc.count() == 1, f"{name}: {label} testid count={loc.count()}")
        opts = select.evaluate("el => Array.from(el.options).map(o => o.value)")
        expect_true(len(opts) == 5 and set(opts) == set(ECOSYSTEMS),
                    f"{name}: ecosystem option values {opts!r} != {ECOSYSTEMS!r}")
        if shots:
            page.screenshot(path=str(shots / f"{name}-initial.png"))
        # invalid token -> error visible, message non-empty, fleet hidden
        token.fill("not-the-ops-token")
        open_btn.click()
        page.wait_for_selector('[data-testid="dashboard-error"]', state="visible",
                               timeout=6000)
        err = page.locator('[data-testid="dashboard-error"]').first
        expect_true(bool(err.inner_text().strip()), f"{name}: error message empty")
        assert_fleet_hidden(page)
        if shots:
            page.screenshot(path=str(shots / f"{name}-error.png"))
        # non-ops team token also refused
        token.fill(T1)
        open_btn.click()
        page.wait_for_timeout(300)
        expect_true(visible_count(page, '[data-testid="dashboard-error"]') >= 1,
                    f"{name}: team token did not show dashboard-error")
        assert_fleet_hidden(page)
        # valid ops token -> fleet shown, error cleared
        token.fill(OPS)
        open_btn.click()
        summary = expected_summary(api)
        wait_for_summary(page, summary)
        expect_true(visible_count(page, '[data-testid="dashboard-error"]') == 0,
                    f"{name}: dashboard-error still visible after success")
        view = expected_row_view(expected_rows(api, ""))
        compare_rows(wait_for_rows(page, view), view, f"{name}: all ecosystems")
        # every state appears in our data
        states = {r["state"] for r in view}
        expect_true({"open", "overdue", "exploited"} <= states,
                    f"{name}: expected open/overdue/exploited rows, got {states}")
        # special-character ids present in the first rows
        expect_true(any("d.1:a-b_c/A.1:x-y_z" in r["testid"] for r in view),
                    f"{name}: special-character testid row missing")
        if shots:
            page.screenshot(path=str(shots / f"{name}-open.png"))
        # filter each ecosystem
        for eco in ECOSYSTEMS:
            select.select_option(value=eco)
            eco_view = expected_row_view(expected_rows(api, eco))
            compare_rows(wait_for_rows(page, eco_view),
                         eco_view, f"{name}: filter {eco or 'all'}")
            wait_for_summary(page, expected_summary(api))
            expect_true(select.input_value() == eco,
                        f"{name}: select changed away from {eco!r}")
            if shots and eco in ("heron", "plain"):
                page.screenshot(path=str(shots / f"{name}-filter-{eco}.png"))
        # refresh keeps token and filter; server mutation is reflected
        select.select_option(value="heron")
        heron_before = expected_row_view(expected_rows(api, "heron"))
        compare_rows(wait_for_rows(page, heron_before), heron_before,
                     f"{name}: heron before refresh")
        # mutate: flag H-open at day 20 (accepted equal day) and advance day to 21
        api_post(api, "/advisories/H-open/exploited", {"day": 20}, FEED)
        api_post(api, "/releases", {"package": "daypkg2", "version": "1.0.0",
                                    "day": 21}, FEED)
        refresh_btn.click()
        summary2 = expected_summary(api)
        wait_for_summary(page, summary2)
        heron_after = expected_row_view(expected_rows(api, "heron"))
        expect_true(heron_after != heron_before, "verifier setup: heron rows unchanged")
        compare_rows(wait_for_rows(page, heron_after), heron_after,
                     f"{name}: heron after refresh")
        expect_true(select.input_value() == "heron",
                    f"{name}: refresh lost ecosystem filter")
        # failed refresh: change token to invalid, click refresh -> error + fleet hidden
        token.fill("wrong-refresh-token")
        refresh_btn.click()
        page.wait_for_selector('[data-testid="dashboard-error"]', state="visible",
                               timeout=6000)
        assert_fleet_hidden(page)
        # later successful refresh clears error and keeps filter
        token.fill(OPS)
        refresh_btn.click()
        wait_for_summary(page, expected_summary(api))
        compare_rows(wait_for_rows(page, heron_after), heron_after,
                     f"{name}: heron after recovered refresh")
        expect_true(visible_count(page, '[data-testid="dashboard-error"]') == 0,
                    f"{name}: error not cleared after recovered refresh")
        # fresh page: opening uses the selection currently in the select
        page.goto(base_url + "/dashboard", wait_until="load")
        page.wait_for_timeout(300)
        assert_fleet_hidden(page)
        page.locator('[data-testid="exposures-ecosystem"]').select_option(value="heron")
        page.locator('[data-testid="dashboard-token"]').fill(OPS)
        page.locator('[data-testid="dashboard-open"]').click()
        wait_for_summary(page, expected_summary(api))
        heron_now = expected_row_view(expected_rows(api, "heron"))
        compare_rows(wait_for_rows(page, heron_now), heron_now,
                     f"{name}: open with preselected heron")
        # controls fit horizontally in the viewport at this width
        for label, sel in (("token", '[data-testid="dashboard-token"]'),
                           ("open", '[data-testid="dashboard-open"]'),
                           ("refresh", '[data-testid="dashboard-refresh"]'),
                           ("select", '[data-testid="exposures-ecosystem"]')):
            loc = page.locator(sel).first
            loc.scroll_into_view_if_needed()
            box = loc.bounding_box()
            expect_true(box is not None and box["width"] > 0 and box["height"] > 0,
                        f"{name}: {label} not rendered")
            expect_true(box["x"] >= -1 and box["x"] + box["width"] <= width + 1,
                        f"{name}: {label} clipped horizontally at {width}px: {box}")
        if shots:
            page.screenshot(path=str(shots / f"{name}-preselected-heron.png"),
                            full_page=True)
        # only same-origin requests
        check_external_requests(requests, base_url)
        # Failed-resource console entries (intentional 401/403 reads, optional favicon
        # 404) are expected; only uncaught page errors / JS exceptions fail the check.
        expect_true(not page_errors,
                    f"{name}: uncaught page errors: {page_errors[:5]}")
    finally:
        context.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--screenshots-dir")
    args = parser.parse_args()
    base_url = args.base_url.rstrip("/")
    api = Api(base_url)
    shots = Path(args.screenshots_dir) if args.screenshots_dir else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    failures = []
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # noqa: BLE001
        print(f"FATAL: playwright unavailable: {exc}")
        return 2
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for name, w, h in (("desktop", 1440, 900), ("narrow", 390, 844)):
                try:
                    setup_state(api)
                    run_viewport(browser, api, base_url, w, h, shots, name)
                    print(f"PASS  dashboard {name} {w}x{h}")
                except Exception as exc:  # noqa: BLE001
                    failures.append(f"{name} {w}x{h}: {exc}")
                    print(f"FAIL  dashboard {name} {w}x{h}: {exc}")
        finally:
            browser.close()
    api.close()
    print("DASHBOARD CHECK:", "PASS" if not failures else "FAIL")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
