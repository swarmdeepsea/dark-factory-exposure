"""Durable state storage: atomic snapshots plus a group-committed write-ahead log.

Every accepted mutation (including recorded refusal responses) is appended to a
WAL and fsynced before its HTTP response is sent.  On startup the snapshot is
loaded, matching WAL records are replayed through the same event applicator,
and a fresh snapshot is written.  A reset or import replaces the snapshot
atomically under a new generation; stale WAL records from an older generation
are ignored on load.
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import pathlib
import threading
import traceback

from state import ReplayError, State, replay_events
from validation import ApiError, is_int, validation_error

FORMAT = "exposure-stage-1-export"
VERSION = 1


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _sha256(value) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def build_export_document(state: State) -> dict:
    # Fully isolate the document from live state: the caller serialises the
    # returned document after releasing the state lock, while concurrent
    # requests may append to state.events or replace state.  The deep copy
    # keeps the document exactly what was hashed.
    payload = {"events": copy.deepcopy(state.events), "highest_day": state.highest_day}
    digest = _sha256({"format": FORMAT, "version": VERSION, "payload": payload})
    return {"format": FORMAT, "version": VERSION, "payload": payload, "sha256": digest}


def parse_export_document(document) -> State:
    """Validate an export document and rebuild its State. Raises ApiError(422)."""
    if not isinstance(document, dict) or \
            set(document.keys()) != {"format", "version", "payload", "sha256"}:
        raise validation_error("not an export document")
    if document["format"] != FORMAT or document["version"] != VERSION or \
            type(document["version"]) is not int:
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
    expected = _sha256({"format": FORMAT, "version": VERSION, "payload": payload})
    if not hmac.compare_digest(digest, expected):
        raise validation_error("export checksum mismatch")
    try:
        state = replay_events(payload["events"])
    except (ReplayError, ApiError, ValueError, TypeError, KeyError) as exc:
        raise validation_error(f"invalid export document: {exc}") from None
    if state.highest_day != payload["highest_day"]:
        raise validation_error("export highest_day does not match its events")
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
                    state._apply(record["ev"])
                except ReplayError as exc:
                    print(f"profile: ignoring invalid WAL record: {exc}", flush=True)
                    break
                seq = record["seq"]
        # Persist a clean baseline: one snapshot at a fresh generation and an empty WAL.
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
        """Append an event to the pending WAL batch. Caller holds self.lock."""
        with self._cond:
            self.latest_seq += 1
            seq = self.latest_seq
            self._pending.append((seq, event))
            self._cond.notify_all()
        return seq

    def wait_durable(self, seq: int) -> None:
        """Block until every event up to `seq` is fsynced."""
        with self._cond:
            while self.durable_seq < seq:
                if self._error is not None:
                    raise RuntimeError("durable write failed") from self._error
                self._cond.wait()

    def install_snapshot(self, new_state: State) -> None:
        """Replace all state with `new_state` and persist it atomically.

        Caller holds self.lock, so no other request can read or mutate state.
        """
        document = build_export_document(new_state)
        wrapper = None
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
