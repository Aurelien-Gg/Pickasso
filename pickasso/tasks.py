"""Cancellable CPU tasks with persisted status and results kept out of polling."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import copy
import json
from pathlib import Path
import threading
import time
import uuid


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Cancelled(RuntimeError):
    pass


class TaskContext:
    def __init__(self, owner, identity):
        self.owner, self.identity = owner, identity

    def check_cancel(self):
        with self.owner.lock:
            if self.owner.records[self.identity].get("cancel_requested"):
                raise Cancelled("Calculation cancelled")

    def progress(self, fraction=None, message=""):
        self.check_cancel()
        with self.owner.lock:
            record = self.owner.records[self.identity]
            record["progress"] = max(0.0, min(1.0, float(fraction))) if fraction is not None else None
            if message:
                record["message"] = str(message)
            record["updated"] = now()
            self.owner._save(record)


class Tasks:
    result_limit = 16
    record_limit = 200

    def __init__(self, workspace):
        self.root = Path(workspace.root) / "processing-tasks"
        self.root.mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self.records, self.results = {}, {}
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pickasso-processing")
        self.closed = False
        for path in self.root.glob("*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(record, dict):
                    continue
                identity = record.get("id")
                if (not isinstance(identity, str) or len(identity) != 32
                        or any(char not in "0123456789abcdef" for char in identity)
                        or path.stem != identity or not isinstance(record.get("project_id"), str)
                        or not isinstance(record.get("created"), str)
                        or (record.get("finished") is not None and not isinstance(record["finished"], str))
                        or record.get("status") not in {"queued", "running", "completed", "failed", "cancelled", "interrupted"}):
                    continue
                if record["status"] in {"queued", "running"}:
                    record.update(status="interrupted", finished=now(), message="Application stopped before calculation finished")
                    self._save_terminal(record)
                self.records[record["id"]] = record
            except (OSError, ValueError, KeyError, TypeError):
                continue
        self._prune()

    def _save(self, record):
        destination = self.root / (record["id"] + ".json")
        temporary = destination.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps(record, allow_nan=False), encoding="utf-8")
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)

    def _save_terminal(self, record):
        # A failed status write must neither strand an active task nor claim
        # that a successfully committed operation failed. Keep its true state
        # in memory and expose the persistence problem to the caller.
        try:
            self._save(record)
        except (OSError, ValueError) as error:
            record["persistence_error"] = str(error)

    def _prune(self):
        """Keep all active work and a bounded recent terminal history."""
        terminal = sorted((record for record in self.records.values()
                           if record["status"] not in {"queued", "running"}),
                          key=lambda record: record.get("finished") or record["created"], reverse=True)
        for record in terminal[self.record_limit:]:
            identity = record["id"]
            self.records.pop(identity, None)
            self.results.pop(identity, None)
            try:
                (self.root / (identity + ".json")).unlink(missing_ok=True)
            except OSError:
                # Disk cleanup can be retried during the next startup. It must
                # not prevent a terminal result from reaching the interface.
                pass
        while len(self.results) > self.result_limit:
            self.results.pop(next(iter(self.results)))

    def _record(self, identity):
        try:
            return self.records[identity]
        except KeyError:
            raise ValueError("Processing task not found") from None

    def list(self):
        with self.lock:
            return copy.deepcopy(sorted(self.records.values(), key=lambda r:r["created"], reverse=True))

    def status(self, identity, include_result=False):
        with self.lock:
            record = copy.deepcopy(self._record(identity))
            if include_result:
                record["result_available"] = identity in self.results
                if record["result_available"]:
                    record["result"] = copy.deepcopy(self.results[identity])
            return record

    def active(self, project_id):
        with self.lock:
            return any(r["project_id"] == project_id and r["status"] in {"queued", "running"} for r in self.records.values())

    def submit(self, project, operation, callback):
        with self.lock:
            if self.closed:
                raise ValueError("Processing is shutting down")
            if self.active(project["id"]):
                raise ValueError("This dataset already has a calculation in progress")
            identity = uuid.uuid4().hex
            record = {"id":identity, "project_id":project["id"], "project_name":project["name"],
                      "kind":operation, "status":"queued", "progress":0, "message":"Queued",
                      "created":now(), "updated":now(), "started":None, "finished":None,
                      "cancel_requested":False, "elapsed_seconds":0, "error":None}
            self.records[identity] = record
            try:
                self._save(record)
                self.executor.submit(self._run, identity, callback)
            except Exception:
                self.records.pop(identity, None)
                try:
                    (self.root / (identity + ".json")).unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            return copy.deepcopy(record)

    def _run(self, identity, callback):
        context = TaskContext(self, identity)
        started = time.monotonic()
        outcome = {"status": "failed", "error": "Calculation interrupted unexpectedly", "message": "Calculation interrupted unexpectedly"}
        with self.lock:
            record = self.records[identity]
        try:
            with self.lock:
                record.update(status="running", started=now(), message="Preparing calculation", progress=None)
                self._save(record)
            context.check_cancel()
            result = callback(context)
            # The operation owns the final cancellation check before its atomic
            # commit. A cancellation arriving after that commit cannot undo it.
            outcome = {"status": "completed", "progress": 1, "message": "Completed"}
        except Cancelled:
            outcome = {"status": "cancelled", "message": "Cancelled"}
        except Exception as error:
            outcome = {"status": "failed", "error": str(error), "message": str(error) or "Calculation failed"}
        finally:
            with self.lock:
                record.update(outcome)
                if record["status"] == "completed":
                    self.results[identity] = result
                record.update(finished=now(), updated=now(), elapsed_seconds=time.monotonic() - started)
                self._save_terminal(record)
                self._prune()

    def cancel(self, identity):
        with self.lock:
            record = self._record(identity)
            if record["status"] in {"queued", "running"}:
                record["cancel_requested"] = True
                record["message"] = "Cancellation requested"
                self._save(record)
            return copy.deepcopy(record)

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            for record in self.records.values():
                if record["status"] in {"queued", "running"}:
                    record["cancel_requested"] = True
        self.executor.shutdown(wait=True)
