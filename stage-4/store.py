"""Durable state storage for stage 3: atomic snapshots, group-committed WAL, and
versioned export/import accepting stage-3 (v3), stage-2 (v2) and frozen stage-1 (v1)
documents.

Stage-1 and stage-2 imports map legacy releases to `requires: []`, keep old
completed idempotency responses verbatim, and set history_floor to the highest
day recorded in the imported document.
"""
from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import hmac
import json
import os
import pathlib
import threading
import traceback

from state import ReplayError, State, replay_events, upgrade_legacy_events
from validation import ApiError, is_int, validation_error

FORMAT_STAGE1 = "exposure-stage-1-export"
FORMAT_STAGE2 = "exposure-stage-2-export"
FORMAT_STAGE3 = "exposure-stage-3-export"
FORMAT_STAGE4 = "exposure-stage-4-export"
STAGE1_VERSION = 1
STAGE2_VERSION = 2
STAGE3_VERSION = 3
STAGE4_VERSION = 4
ENCODING = "gzip+base64"


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _envelope_hash(fmt: str, payload: dict) -> str:
    canonical = canonical_json({"format": fmt, "version": STAGE1_VERSION, "payload": payload})
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _compact_events(events: list[dict]) -> list[dict]:
    """Drop idempotency responses that are exactly the event's plan object; import
    expands them back. Large shared-slot plans otherwise appear twice in an export."""
    out = []
    for ev in events:
        if ev.get("t") == "plan" and isinstance(ev.get("idem"), dict) and \
                ev["idem"].get("response") == {"plan": ev.get("plan")}:
            idem = {k: v for k, v in ev["idem"].items() if k != "response"}
            out.append({"t": "plan", "plan": ev["plan"], "idem": idem,
                        "_response_is_plan": True})
        else:
            out.append(ev)
    return out


def _expand_events(events: list[dict]) -> list[dict]:
    out = []
    for ev in events:
        if isinstance(ev, dict) and "_response_is_plan" in ev:
            if ev.get("_response_is_plan") is not True or ev.get("t") != "plan" or \
                    set(ev.keys()) != {"t", "plan", "idem", "_response_is_plan"}:
                raise ReplayError("malformed compact plan event")
            idem = ev["idem"]
            if not isinstance(idem, dict) or set(idem.keys()) != {
                    "caller", "key", "path", "body", "status"}:
                raise ReplayError("malformed compact plan idempotency record")
            out.append({"t": "plan", "plan": ev["plan"],
                        "idem": {**idem, "response": {"plan": ev["plan"]}}})
        else:
            out.append(ev)
    return out


def _with_empty_requires(events: list[dict]) -> list[dict]:
    """Widen pre-stage-3 release events with requires: [] (old idem responses untouched)."""
    out = []
    for ev in events:
        if isinstance(ev, dict) and ev.get("t") == "release":
            if set(ev.keys()) != {"t", "release", "idem"} or \
                    not isinstance(ev["release"], dict):
                raise ReplayError("legacy release event has wrong fields")
            raw = ev["release"]
            if set(raw.keys()) == {"ecosystem", "package", "version", "day"}:
                rel = {**raw, "requires": []}
            elif set(raw.keys()) == {"package", "version", "day"}:
                rel = {"ecosystem": "plain", **raw, "requires": []}
            else:
                raise ReplayError("legacy release payload has wrong fields")
            out.append({"t": "release", "release": rel, "idem": ev["idem"]})
        else:
            out.append(ev)
    return out


def _widen_stage4_events(events: list[dict]) -> list[dict]:
    """Widen stage-1/2/3 events with stage-4 advisory revision fields and exploit since,
    leaving stored idempotency responses untouched."""
    out = []
    for ev in events:
        if not isinstance(ev, dict):
            raise ReplayError("legacy event must be an object")
        kind = ev.get("t")
        if kind == "advisory":
            raw = ev.get("advisory")
            if not isinstance(raw, dict):
                raise ReplayError("legacy advisory event has wrong payload")
            keys = set(raw.keys())
            old = {"advisory_id", "ecosystem", "package", "ranges", "severity",
                   "likelihood", "published_day", "exploited_day"}
            new = old | {"amended_day", "withdrawn_day"}
            if keys == old:
                ev = {**ev, "advisory": {**raw, "amended_day": None,
                                         "withdrawn_day": None}}
            elif keys != new:
                raise ReplayError("legacy advisory event has wrong fields")
        elif kind == "exploited":
            if set(ev.keys()) == {"t", "advisory_id", "day", "idem"}:
                ev = {**ev, "since": ev["day"]}
        out.append(ev)
    return out


def build_export_document(state: State) -> dict:
    """Serialize an immutable stage-4 export document while the caller holds the state
    lock. The compressed payload carries the full acceptance-ordered event log and
    legacy/import floors; returned values are immutable strings safe to serialize
    after the lock is released."""
    payload = {"events": _compact_events(state.events),
               "highest_day": state.highest_day,
               "history_floor": state.history_floor,
               "scan_floor": state.scan_floor,
               "known_floor": state.known_floor}
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=1)
    digest = hashlib.sha256(compressed).hexdigest()
    return {"format": FORMAT_STAGE4, "version": STAGE4_VERSION, "encoding": ENCODING,
            "data": base64.b64encode(compressed).decode("ascii"), "sha256": digest}


def _decode_stage2_or_3(document: dict, version: int, allowed_keys: set[str],
                        required_keys: set[str]):
    if set(document.keys()) != {"format", "version", "encoding", "data", "sha256"}:
        raise validation_error("malformed export document")
    if type(document["version"]) is not int or document["version"] != version:
        raise validation_error("unsupported export document")
    if document["encoding"] != ENCODING:
        raise validation_error("unsupported export encoding")
    data = document["data"]
    digest = document["sha256"]
    if not isinstance(data, str) or not isinstance(digest, str) or len(digest) != 64:
        raise validation_error("malformed export document")
    try:
        compressed = base64.b64decode(data.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError):
        raise validation_error("malformed export data") from None
    if not hmac.compare_digest(digest, hashlib.sha256(compressed).hexdigest()):
        raise validation_error("export checksum mismatch")
    try:
        raw = gzip.decompress(compressed)
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, EOFError, UnicodeDecodeError, ValueError):
        raise validation_error("malformed export payload") from None
    if not isinstance(payload, dict) or set(payload.keys()) != allowed_keys:
        raise validation_error("malformed export payload")
    required = required_keys
    if any(key not in payload for key in required):
        raise validation_error("malformed export payload")
    if not is_int(payload["highest_day"]) or payload["highest_day"] < 0:
        raise validation_error("malformed highest_day")
    if not isinstance(payload["events"], list):
        raise validation_error("malformed events")
    return payload


def parse_export_document(document) -> State:
    """Validate an export document (stage-4 v4, stage-3 v3, stage-2 v2 or frozen
    stage-1 v1) and rebuild its State. Raises ApiError(422) without touching live
    state on failure."""
    if not isinstance(document, dict):
        raise validation_error("not an export document")
    fmt = document.get("format")
    floors = (0, 0, 0)
    if fmt == FORMAT_STAGE1:
        if set(document.keys()) != {"format", "version", "payload", "sha256"}:
            raise validation_error("malformed export document")
        if type(document["version"]) is not int or document["version"] != STAGE1_VERSION:
            raise validation_error("unsupported export document")
        payload = document["payload"]
        if not isinstance(payload, dict) or set(payload.keys()) != {"events", "highest_day"}:
            raise validation_error("malformed export payload")
        if not is_int(payload["highest_day"]) or payload["highest_day"] < 0:
            raise validation_error("malformed highest_day")
        if not isinstance(payload["events"], list):
            raise validation_error("malformed events")
        digest = document["sha256"]
        if not isinstance(digest, str) or len(digest) != 64:
            raise validation_error("malformed checksum")
        if not hmac.compare_digest(digest, _envelope_hash(fmt, payload)):
            raise validation_error("export checksum mismatch")
        try:
            events = _widen_stage4_events(_with_empty_requires(
                upgrade_legacy_events(payload["events"])))
            state = replay_events(events)
        except (ReplayError, ApiError, ValueError, TypeError, KeyError, IndexError) as exc:
            raise validation_error(f"invalid export document: {exc}") from None
        floor = payload["highest_day"]
        floors = (floor, floor, floor)
    elif fmt == FORMAT_STAGE2:
        payload = _decode_stage2_or_3(document, STAGE2_VERSION,
                                      {"events", "highest_day"}, {"events", "highest_day"})
        try:
            events = _widen_stage4_events(_with_empty_requires(
                _expand_events(payload["events"])))
            state = replay_events(events)
        except (ReplayError, ApiError, ValueError, TypeError, KeyError, IndexError) as exc:
            raise validation_error(f"invalid export document: {exc}") from None
        floor = payload["highest_day"]
        floors = (floor, floor, floor)
    elif fmt == FORMAT_STAGE3:
        payload = _decode_stage2_or_3(document, STAGE3_VERSION,
                                      {"events", "highest_day", "history_floor"},
                                      {"events", "highest_day", "history_floor"})
        if not is_int(payload["history_floor"]) or payload["history_floor"] < 0 or \
                payload["history_floor"] > payload["highest_day"]:
            raise validation_error("malformed history_floor")
        try:
            events = _widen_stage4_events(_expand_events(payload["events"]))
            state = replay_events(events)
        except (ReplayError, ApiError, ValueError, TypeError, KeyError, IndexError) as exc:
            raise validation_error(f"invalid export document: {exc}") from None
        # Lead ruling A4-01: a stage-3 document restores full history (as-of floor 0)
        # and sets both the scan floor and known floor to its highest accepted day.
        floors = (0, payload["highest_day"], payload["highest_day"])
    elif fmt == FORMAT_STAGE4:
        payload = _decode_stage2_or_3(
            document, STAGE4_VERSION,
            {"events", "highest_day", "history_floor", "scan_floor", "known_floor"},
            {"events", "highest_day", "history_floor", "scan_floor", "known_floor"})
        for field in ("history_floor", "scan_floor", "known_floor"):
            value = payload[field]
            if not is_int(value) or value < 0 or value > payload["highest_day"]:
                raise validation_error(f"malformed {field}")
        try:
            events = _expand_events(payload["events"])
            state = replay_events(events)
        except (ReplayError, ApiError, ValueError, TypeError, KeyError, IndexError) as exc:
            raise validation_error(f"invalid export document: {exc}") from None
        floors = (payload["history_floor"], payload["scan_floor"], payload["known_floor"])
    else:
        raise validation_error("unsupported export document")
    if state.highest_day != payload["highest_day"]:
        raise validation_error("export highest_day does not match its events")
    state.history_floor, state.scan_floor, state.known_floor = floors
    return state


def _fsync_directory(path: pathlib.Path) -> None:
    try:
        fd = os.open(str(path), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


class Store:
    """Holds the current State, its lock, and durable persistence."""

    def __init__(self, data_dir: str):
        self.data_dir = pathlib.Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.snapshot_path = self.data_dir / "snapshot.json"
        self.wal_path = self.data_dir / "wal.jsonl"
        self.lock = threading.RLock()
        self._cond = threading.Condition()
        self._pending: list[tuple[int, dict]] = []
        self._writing = False
        self._stopping = False
        self._error: Exception | None = None
        self.gen = 0
        self.latest_seq = 0
        self.durable_seq = 0
        self.state = State()
        self._wal = None
        self._load()
        self._thread = threading.Thread(target=self._writer_loop, name="wal-writer",
                                        daemon=True)
        self._thread.start()

    # ---- startup -------------------------------------------------------------------

    def _load(self) -> None:
        state = State()
        gen = 0
        seq = 0
        if self.snapshot_path.is_file():
            raw = json.loads(self.snapshot_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or set(raw.keys()) != {"generation", "seq", "document"}:
                raise RuntimeError("snapshot is malformed")
            gen = raw["generation"]
            seq = raw["seq"]
            if not is_int(gen) or gen < 0 or not is_int(seq) or seq < 0:
                raise RuntimeError("snapshot header is malformed")
            try:
                state = parse_export_document(raw["document"])
            except ApiError as exc:
                raise RuntimeError(f"snapshot document is invalid: {exc.message}") from None
        if self.wal_path.is_file():
            data = self.wal_path.read_bytes()
            for raw_line in data.split(b"\n")[:-1]:
                try:
                    record = json.loads(raw_line.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    break
                if not isinstance(record, dict) or set(record.keys()) != {"g", "seq", "ev"}:
                    break
                if record["g"] != gen or record["seq"] <= seq:
                    continue
                try:
                    state._apply(record["ev"])  # pylint: disable=protected-access
                except ReplayError as exc:
                    print(f"profile: ignoring invalid WAL record: {exc}", flush=True)
                    break
                seq = record["seq"]
        self.gen = gen + 1
        self.latest_seq = seq
        self.durable_seq = seq
        self.state = state
        self._write_snapshot_file(self.gen, self.latest_seq, state)
        self._wal = open(self.wal_path, "w", encoding="utf-8")
        self._wal.flush()
        os.fsync(self._wal.fileno())

    def _write_snapshot_file(self, generation: int, seq: int, state: State) -> None:
        wrapper = {"generation": generation, "seq": seq,
                   "document": build_export_document(state)}
        data = json.dumps(wrapper, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        tmp = self.data_dir / f"snapshot.tmp.{os.getpid()}"
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.snapshot_path)
        _fsync_directory(self.data_dir)

    # ---- live operation ------------------------------------------------------------

    def record(self, event: dict) -> int:
        with self._cond:
            self.latest_seq += 1
            seq = self.latest_seq
            self._pending.append((seq, event))
            self._cond.notify_all()
        return seq

    def wait_durable(self, seq: int) -> None:
        with self._cond:
            while self.durable_seq < seq:
                if self._error is not None:
                    raise RuntimeError("durable write failed") from self._error
                self._cond.wait()

    def install_snapshot(self, new_state: State) -> None:
        document = build_export_document(new_state)
        with self._cond:
            while self._writing:
                self._cond.wait()
            self._pending.clear()
            new_gen = self.gen + 1
            new_seq = self.latest_seq
            wrapper = {"generation": new_gen, "seq": new_seq, "document": document}
            data = json.dumps(wrapper, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
            tmp = self.data_dir / f"snapshot.tmp.{os.getpid()}"
            with open(tmp, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.snapshot_path)
            _fsync_directory(self.data_dir)
            old_wal = self._wal
            self._wal = open(self.wal_path, "w", encoding="utf-8")
            self._wal.flush()
            os.fsync(self._wal.fileno())
            if old_wal is not None:
                old_wal.close()
            self.gen = new_gen
            self.state = new_state
            self.durable_seq = self.latest_seq
            self._cond.notify_all()

    def _writer_loop(self) -> None:
        while True:
            with self._cond:
                while not self._pending and not self._stopping:
                    self._cond.wait()
                if self._stopping and not self._pending:
                    return
                batch = self._pending
                self._pending = []
                generation = self.gen
                self._writing = True
            ok = False
            last = batch[-1][0] if batch else 0
            try:
                payload = "".join(
                    json.dumps({"g": generation, "seq": seq, "ev": event},
                               separators=(",", ":"), ensure_ascii=True) + "\n"
                    for seq, event in batch)
                self._wal.write(payload)
                self._wal.flush()
                os.fsync(self._wal.fileno())
                ok = True
            except Exception as exc:  # pylint: disable=broad-exception-caught
                traceback.print_exc()
                with self._cond:
                    self._error = exc
            finally:
                with self._cond:
                    self._writing = False
                    if ok and last > self.durable_seq:
                        self.durable_seq = last
                    self._cond.notify_all()
