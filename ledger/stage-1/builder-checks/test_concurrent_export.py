"""Regression checks for W1-A fix round 1: concurrent /_test/export self-consistency
and strict trailing-slash path matching (findings F-01, F-02).

Run with the working folder virtualenv from the result repository root:

    /Users/safwaan/dark-factory/starfield-buildathon-2026/.venv/bin/python \
        ledger/stage-1/builder-checks/test_concurrent_export.py
"""
from __future__ import annotations

import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

import httpx

STAGE_DIR = pathlib.Path(__file__).resolve().parents[3] / "stage-1"
PY = sys.executable


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class Service:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.proc = None
        self.base = None

    def start(self):
        port = free_port()
        env = dict(os.environ, PORT=str(port), DATA_DIR=self.data_dir)
        self.proc = subprocess.Popen([PY, "-u", str(STAGE_DIR / "app.py")], env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        self.base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                if httpx.get(self.base + "/health", timeout=0.5).status_code == 200:
                    return self
            except httpx.HTTPError:
                pass
            time.sleep(0.05)
        raise RuntimeError("service did not start")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None


def main() -> None:
    data_a = tempfile.mkdtemp(prefix="exp-export-a-")
    data_b = tempfile.mkdtemp(prefix="exp-export-b-")
    srv_a = Service(data_a).start()
    srv_b = Service(data_b).start()
    try:
        reset = {
            "teams": [{"team_id": "t1", "token": "team-token-t1"}],
            "deployments": [{"deployment_id": "d1", "team_id": "t1",
                             "criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6]}],
            "feed_token": "feed-token", "scanner_token": "scanner-token",
            "ops_token": "ops-token",
        }
        r = httpx.post(srv_a.base + "/_test/reset", json=reset, timeout=10)
        assert r.status_code == 204, r.text
        for version in ("1.0.0", "1.1.0"):
            r = httpx.post(srv_a.base + "/releases", json={
                "package": "libz", "version": version, "day": 0},
                headers={"Authorization": "Bearer feed-token",
                         "Idempotency-Key": f"seed-{version}"}, timeout=5)
            assert r.status_code == 201, r.text

        stop = threading.Event()
        errors = []

        def writer():
            client = httpx.Client(base_url=srv_a.base, timeout=5.0)
            try:
                i = 0
                while not stop.is_set():
                    i += 1
                    resp = client.post("/releases", json={
                        "package": "race", "version": f"1.{i}.0", "day": 0},
                        headers={"Authorization": "Bearer feed-token",
                                 "Idempotency-Key": f"w-{i}"})
                    if resp.status_code != 201:
                        errors.append(resp.text)
                        return
            except Exception as exc:  # noqa
                errors.append(str(exc))
            finally:
                client.close()

        threads = [threading.Thread(target=writer) for _ in range(4)]
        for t in threads:
            t.start()
        docs = []
        client = httpx.Client(base_url=srv_a.base, timeout=10.0)
        try:
            for _ in range(160):
                resp = client.get("/_test/export")
                assert resp.status_code == 200
                docs.append(resp.json())
        finally:
            client.close()
        stop.set()
        for t in threads:
            t.join()
        assert not errors, errors[:3]

        # Every exported document must be self-consistent and importable.
        importer = httpx.Client(base_url=srv_b.base, timeout=10.0)
        try:
            for index, doc in enumerate(docs):
                r = importer.post("/_test/import", json=doc)
                assert r.status_code == 204, (index, r.status_code, r.text[:200])
        finally:
            importer.close()
        print(f"concurrent exports: {len(docs)}/{len(docs)} self-consistent and importable")

        # F-02: strict trailing-slash path matching -> JSON 404 not_found.
        for path in ("/summary/", "/exposures/", "/deployments/d1/", "/_test/export/"):
            r = httpx.get(srv_a.base + path, headers={"Authorization": "Bearer ops-token"})
            assert r.status_code == 404, (path, r.status_code)
            assert r.json() == {"error": {"code": "not_found",
                                          "message": r.json()["error"]["message"]}}, r.text
        r = httpx.get(srv_a.base + "/health/")
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
        print("trailing-slash paths: 404 not_found envelope")
        print("PASS")
    finally:
        srv_a.stop()
        srv_b.stop()
        shutil.rmtree(data_a, ignore_errors=True)
        shutil.rmtree(data_b, ignore_errors=True)


if __name__ == "__main__":
    main()
