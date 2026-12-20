"""Shared helpers for the Stage-1 Exposure verifier checks.

Independent of the shipped harness. Standard library + httpx (from the working folder's
.venv). No product code is imported.
"""
from __future__ import annotations

import copy
import json
import time
import uuid
from typing import Any

import httpx


class CheckFailure(AssertionError):
    """A requirement in stage-1.md was not met."""


# --------------------------------------------------------------------------- HTTP

def describe(resp: "Response") -> str:
    body = resp.text if resp.text is not None else ""
    if len(body) > 500:
        body = body[:500] + "..."
    return f"{resp.method} {resp.path} -> {resp.status} {body!r} ({resp.elapsed * 1000:.1f} ms)"


class Response:
    def __init__(self, method: str, path: str, status: int, text: str, elapsed: float,
                 headers: dict | None = None):
        self.method = method
        self.path = path
        self.status = status
        self.text = text
        self.elapsed = elapsed
        self.headers = headers or {}

    def json(self) -> Any:
        try:
            return json.loads(self.text)
        except Exception as exc:  # noqa: BLE001
            raise CheckFailure(
                f"{self.method} {self.path} -> {self.status}: body is not JSON: "
                f"{self.text[:300]!r} ({exc})") from None

    def __repr__(self) -> str:
        return describe(self)


class Api:
    """Tiny HTTP client bound to one service base URL."""

    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")
        self.client = httpx.Client(base_url=self.base_url, timeout=30.0)
        self._seq = 0

    def close(self) -> None:
        self.client.close()

    def new_key(self) -> str:
        self._seq += 1
        return f"vk-{uuid.uuid4().hex[:16]}-{self._seq}"

    def request(self, method: str, path: str, *, token: str | None = None,
                body: Any = None, raw: bytes | str | None = None,
                key: str | None = "__auto__", params: dict | None = None,
                headers: dict | None = None, limit: float = 1.0,
                timeout: float = 10.0) -> Response:
        hdrs = dict(headers or {})
        if token is not None:
            hdrs.setdefault("Authorization", f"Bearer {token}")
        if key == "__auto__":
            key = self.new_key()
        if key is not None:
            hdrs.setdefault("Idempotency-Key", key)
        content = raw
        if body is not None:
            content = json.dumps(body)
        if content is not None:
            hdrs.setdefault("Content-Type", "application/json")
        started = time.perf_counter()
        try:
            resp = self.client.request(method, path, headers=hdrs, content=content,
                                       params=params, timeout=timeout)
            elapsed = time.perf_counter() - started
            out = Response(method, path, resp.status_code, resp.text, elapsed,
                           dict(resp.headers))
        except httpx.TimeoutException as exc:
            elapsed = time.perf_counter() - started
            raise CheckFailure(
                f"{method} {path} timed out after {elapsed:.2f}s (limit {limit}s): {exc}"
            ) from None
        except httpx.HTTPError as exc:
            raise CheckFailure(f"{method} {path} transport error: {exc}") from None
        if elapsed > limit + 1e-6:
            raise CheckFailure(
                f"{method} {path} took {elapsed:.3f}s, over the {limit}s per-request limit. "
                f"{describe(out)}")
        return out

    # Convenience wrappers ---------------------------------------------------
    def get(self, path: str, *, token: str | None = None, params: dict | None = None,
            limit: float = 1.0, headers: dict | None = None,
            timeout: float = 10.0) -> Response:
        return self.request("GET", path, token=token, params=params, limit=limit,
                            headers=headers, timeout=timeout, key=None)

    def post(self, path: str, body: Any = None, *, token: str | None = None,
             key: str | None = "__auto__", raw: bytes | str | None = None,
             limit: float = 1.0, headers: dict | None = None,
             timeout: float = 10.0) -> Response:
        return self.request("POST", path, token=token, body=body, raw=raw, key=key,
                            limit=limit, headers=headers, timeout=timeout)


# ------------------------------------------------------------------- assertions

def expect_status(resp: Response, status: int, what: str = "") -> Response:
    if resp.status != status:
        prefix = f"{what}: " if what else ""
        raise CheckFailure(f"{prefix}expected HTTP {status}, got {describe(resp)}")
    return resp


def _error_code(resp: Response) -> str:
    body = resp.json()
    if not isinstance(body, dict) or not isinstance(body.get("error"), dict):
        raise CheckFailure(
            f"error body is not {{'error': {{'code': ..., 'message': ...}}}}: "
            f"{describe(resp)}")
    err = body["error"]
    if not isinstance(err.get("code"), str):
        raise CheckFailure(f"error.code is not a string: {describe(resp)}")
    if not isinstance(err.get("message"), str):
        raise CheckFailure(f"error.message is not a string: {describe(resp)}")
    return err["code"]


def expect_error(resp: Response, status: int, code: str, what: str = "") -> Response:
    actual = _error_code(resp) if resp.status >= 400 else None
    if resp.status != status or actual != code:
        prefix = f"{what}: " if what else ""
        raise CheckFailure(
            f"{prefix}expected {status} {code}, got {resp.status} {actual}. {describe(resp)}")
    return resp


def expect_ok(resp: Response, status: int, what: str = "") -> Any:
    expect_status(resp, status, what)
    return resp.json()


def named(got: Any, want: Any, path: str = "$") -> Any:
    """Compare the parts of `got` that `want` names, at every depth.

    Dicts may carry extra keys in `got`; lists must have exactly the same length."""
    if isinstance(want, dict):
        if not isinstance(got, dict):
            raise CheckFailure(f"{path}: expected object with {sorted(want)}, got {got!r}")
        out = {}
        for k, v in want.items():
            if k not in got:
                raise CheckFailure(f"{path}.{k}: missing (got {got!r})")
            out[k] = named(got[k], v, f"{path}.{k}")
        return out
    if isinstance(want, list):
        if not isinstance(got, list):
            raise CheckFailure(f"{path}: expected list of {len(want)}, got {got!r}")
        if len(got) != len(want):
            raise CheckFailure(
                f"{path}: expected list of length {len(want)}, got length {len(got)}: {got!r}")
        return [named(g, w, f"{path}[{i}]") for i, (g, w) in enumerate(zip(got, want))]
    if got != want or type(got) is not type(want):
        # bool vs int distinction: JSON true is not integer 1
        if not (isinstance(got, type(want)) or isinstance(want, type(got))) or got != want:
            raise CheckFailure(f"{path}: expected {want!r}, got {got!r}")
        if isinstance(want, bool) != isinstance(got, bool):
            raise CheckFailure(f"{path}: expected {want!r}, got {got!r}")
    return got


def expect_fields(got: Any, want: Any, what: str = "") -> None:
    try:
        named(got, want)
    except CheckFailure as exc:
        raise CheckFailure(f"{what}: {exc}" if what else str(exc)) from None


def expect_equal(got: Any, want: Any, what: str = "value") -> None:
    if got != want:
        raise CheckFailure(f"{what}: expected {want!r}, got {got!r}")


def expect_true(cond: bool, what: str) -> None:
    if not cond:
        raise CheckFailure(what)


def run_cases(cases: list[tuple[str, Any]]) -> None:
    """Run named sub-cases, collecting every CheckFailure instead of stopping at the first."""
    errors: list[str] = []
    for name, fn in cases:
        try:
            fn()
        except CheckFailure as exc:
            errors.append(f"[{name}] {exc}")
    if errors:
        raise CheckFailure("\n      ".join(errors))


# ------------------------------------------------------------------ fixtures

FEED = "verify-feed-token"
SCANNER = "verify-scanner-token"
OPS = "verify-ops-token"
TEAM_TOKENS = {"t1": "verify-team-t1-token", "t2": "verify-team-t2-token"}


def default_deployments() -> list[dict]:
    return [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [0, 3]},
        {"deployment_id": "d3", "team_id": "t1", "criticality": 1,
         "windows": [0, 1, 2, 3, 4, 5, 6]},
    ]


def default_reset() -> dict:
    return {
        "teams": [
            {"team_id": "t1", "token": TEAM_TOKENS["t1"]},
            {"team_id": "t2", "token": TEAM_TOKENS["t2"]},
        ],
        "deployments": default_deployments(),
        "feed_token": FEED,
        "scanner_token": SCANNER,
        "ops_token": OPS,
    }


def make_reset(teams: list[dict], deployments: list[dict], feed: str = FEED,
               scanner: str = SCANNER, ops: str = OPS) -> dict:
    return {"teams": copy.deepcopy(teams), "deployments": copy.deepcopy(deployments),
            "feed_token": feed, "scanner_token": scanner, "ops_token": ops}


# ------------------------------------------------------------------ contexts

class Ctx:
    """Per-check context. Tokens are refreshed from every successful reset."""

    def __init__(self, api: Api, base_url: str, restart_cmd: str | None = None):
        self.api = api
        self.base_url = base_url
        self.restart_cmd = restart_cmd
        self.feed = FEED
        self.scanner = SCANNER
        self.ops = OPS
        self.teams: dict[str, str] = dict(TEAM_TOKENS)
        self.body = default_reset()

    # -- reset ---------------------------------------------------------------
    def reset(self, body: dict | None = None) -> dict:
        body = copy.deepcopy(body if body is not None else default_reset())
        resp = self.api.post("/_test/reset", body, token=None, key=None,
                             limit=10.0, timeout=15.0)
        expect_status(resp, 204, "POST /_test/reset")
        self.body = body
        self.feed = body["feed_token"]
        self.scanner = body["scanner_token"]
        self.ops = body["ops_token"]
        self.teams = {t["team_id"]: t["token"] for t in body["teams"]}
        return body

    # -- wrappers ------------------------------------------------------------
    def get(self, path: str, token: str | None = None, params: dict | None = None,
            **kw) -> Response:
        return self.api.get(path, token=token, params=params, **kw)

    def post(self, path: str, body: Any = None, token: str | None = None, *,
             key: str | None = "__auto__", **kw) -> Response:
        return self.api.post(path, body, token=token, key=key, **kw)

    # -- common setup steps ---------------------------------------------------
    def release(self, package: str, version: str, day: int = 0,
                token: str | None = None) -> Response:
        return self.post("/releases", {"package": package, "version": version, "day": day},
                         token=token if token is not None else self.feed)

    def ok_release(self, package: str, version: str, day: int = 0) -> dict:
        resp = self.release(package, version, day)
        expect_status(resp, 201, f"release {package} {version} day {day}")
        return resp.json()["release"]

    def advisory(self, advisory_id: str, package: str, ranges: list[dict], *,
                 severity: int = 50, likelihood: int = 100, day: int = 0,
                 token: str | None = None) -> Response:
        return self.post("/advisories", {
            "advisory_id": advisory_id, "package": package, "ranges": ranges,
            "severity": severity, "likelihood": likelihood, "day": day,
        }, token=token if token is not None else self.feed)

    def ok_advisory(self, advisory_id: str, package: str, ranges: list[dict], *,
                    severity: int = 50, likelihood: int = 100, day: int = 0) -> dict:
        resp = self.advisory(advisory_id, package, ranges, severity=severity,
                             likelihood=likelihood, day=day)
        expect_status(resp, 201, f"advisory {advisory_id}")
        return resp.json()["advisory"]

    def flag(self, advisory_id: str, day: int,
             token: str | None = None) -> Response:
        return self.post(f"/advisories/{advisory_id}/exploited", {"day": day},
                         token=token if token is not None else self.feed)

    def scan(self, deployment_id: str, packages: dict[str, str] | list[tuple[str, str]],
             day: int = 0, token: str | None = None) -> Response:
        if isinstance(packages, dict):
            items = [{"package": p, "version": v} for p, v in sorted(packages.items())]
        else:
            items = [{"package": p, "version": v} for p, v in packages]
        return self.post(f"/deployments/{deployment_id}/scans",
                         {"day": day, "packages": items},
                         token=token if token is not None else self.scanner)

    def ok_scan(self, deployment_id: str, packages: dict[str, str] | list[tuple[str, str]],
                day: int = 0) -> dict:
        resp = self.scan(deployment_id, packages, day)
        expect_status(resp, 200, f"scan {deployment_id} day {day}")
        return resp.json()["deployment"]

    def change(self, deployment_id: str, day: int, **fields) -> Response:
        return self.post(f"/deployments/{deployment_id}/changes", {"day": day, **fields},
                         token=self.ops)

    def ok_change(self, deployment_id: str, day: int, **fields) -> dict:
        resp = self.change(deployment_id, day, **fields)
        expect_status(resp, 200, f"change {deployment_id} day {day}")
        return resp.json()["deployment"]

    def rotate(self, body: dict, day: int, token: str | None = None) -> Response:
        return self.post("/tokens", {**body, "day": day},
                         token=token if token is not None else self.ops)

    def ok_rotate(self, body: dict, day: int) -> dict:
        before = (self.feed, self.scanner, self.ops, dict(self.teams))
        resp = self.rotate(body, day)
        expect_status(resp, 200, f"rotate {body} day {day}")
        data = resp.json()
        if "role" in body:
            if body["role"] == "feed":
                self.feed = body["token"]
            elif body["role"] == "scanner":
                self.scanner = body["token"]
        else:
            self.teams[body["team_id"]] = body["token"]
        del before
        return data

    def plan(self, day: int, slots: int, token: str | None = None) -> Response:
        return self.post("/plans", {"day": day, "slots": slots},
                         token=token if token is not None else self.ops)

    def ok_plan(self, day: int, slots: int) -> dict:
        resp = self.plan(day, slots)
        expect_status(resp, 201, f"plan day {day} slots {slots}")
        return resp.json()["plan"]

    def deployment(self, deployment_id: str, token: str | None = None) -> dict:
        resp = self.get(f"/deployments/{deployment_id}", token=token or self.ops)
        expect_status(resp, 200, f"GET deployment {deployment_id}")
        return resp.json()["deployment"]

    def exposures(self, token: str | None = None, **params) -> dict:
        resp = self.get("/exposures", token=token or self.ops, params=params or None)
        expect_status(resp, 200, f"GET /exposures {params or ''}")
        return resp.json()

    def summary(self, token: str | None = None) -> dict:
        resp = self.get("/summary", token=token or self.ops)
        expect_status(resp, 200, "GET /summary")
        return resp.json()

    def advisory_get(self, advisory_id: str) -> dict:
        resp = self.get(f"/advisories/{advisory_id}", token=self.ops)
        expect_status(resp, 200, f"GET advisory {advisory_id}")
        return resp.json()["advisory"]

    # -- restart (requires --container / --restart-cmd) ------------------------
    def restart(self) -> float:
        if not self.restart_cmd:
            raise CheckFailure("restart check needs --container or --restart-cmd")
        import subprocess
        started = time.perf_counter()
        proc = subprocess.run(self.restart_cmd, shell=True, capture_output=True, text=True,
                              timeout=120)
        if proc.returncode != 0:
            raise CheckFailure(
                f"restart command failed ({proc.returncode}): {proc.stdout} {proc.stderr}")
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            try:
                resp = self.api.get("/health", token=None, limit=60.0, timeout=5.0)
                if resp.status == 200:
                    return time.perf_counter() - started
            except CheckFailure:
                pass
            time.sleep(0.1)
        raise CheckFailure("service did not return 200 from /health within 60 s of restart")
