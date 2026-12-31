"""Durable, sequential orchestration for local segmentation subprocesses.

Worker output is a separate artifact until a user explicitly applies it. This
module handles lifecycle and validation only; model code runs in its own Python
environment and reports actual progress through a small JSON file.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid

import numpy as np

TERMINAL = {"completed", "failed", "cancelled", "interrupted"}
APPLICATION_ROOT = Path(__file__).resolve().parent.parent
MAX_QUEUED = 32


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _atomic_json(path, value):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _number(value, name, low, high, integer=False):
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a number") from None
    if not math.isfinite(parsed) or not low <= parsed <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    if integer and parsed != int(parsed):
        raise ValueError(f"{name} must be an integer")
    return int(parsed) if integer else parsed


def validate_settings(settings, shape):
    if not isinstance(settings, dict):
        raise ValueError("Job settings must be an object")
    depth = shape[0]
    values = {"p_low": 2, "p_high": 98, "block": 64, "handoff": -0.75,
              "threshold": 0, "start": "middle", "direction": "center-out",
              "repair_start": True, "crop_borders": True, "first": 0,
              "last": depth - 1, "grid": 16, "ram_gib": 8, "seed_label": None}
    unknown = set(settings) - set(values)
    if unknown:
        raise ValueError("Unknown job settings: " + ", ".join(sorted(unknown)))
    values.update(settings)
    for key, low, high, integer in (
        ("p_low", 0, 100, False), ("p_high", 0, 100, False),
        ("block", 2, 512, True), ("handoff", -10, 10, False),
        ("threshold", -100, 100, False), ("first", 0, depth - 1, True),
        ("last", 0, depth - 1, True), ("grid", 1, 128, True),
        ("ram_gib", 0.25, 1024, False),
    ):
        values[key] = _number(values[key], key, low, high, integer)
    if values["p_low"] >= values["p_high"]:
        raise ValueError("Lower percentile must be less than upper percentile")
    if values["first"] > values["last"]:
        raise ValueError("First slice must not exceed last slice")
    if values["start"] != "middle":
        values["start"] = _number(values["start"], "start", values["first"], values["last"], True)
    if values["direction"] not in ("center-out", "forward", "backward"):
        raise ValueError("Direction must be center-out, forward, or backward")
    if values["seed_label"] is not None:
        values["seed_label"] = _number(values["seed_label"], "seed_label", 1, 65535, True)
        if values["direction"] != "center-out":
            raise ValueError("A user seed requires center-out processing from the selected start slice")
    for key in ("repair_start", "crop_borders"):
        if type(values[key]) is not bool:
            raise ValueError(f"{key} must be true or false")
    return values


def _default_python():
    cached = Path.home() / ".cache" / "jev-cell" / "etsam-env" / "bin" / "python"
    if cached.is_file():
        return cached
    if os.name == "nt":
        sibling = APPLICATION_ROOT.parent / "JEV_cell_segmentation" / ".venv-windows" / "Scripts" / "python.exe"
        if sibling.is_file():
            return sibling
    return Path(sys.executable)


def _process_identity(pid):
    """Identify a process lifetime, so recovery never kills a reused PID."""
    try:
        if sys.platform.startswith("linux"):
            # Commas/spaces are permitted in a process name; fields follow ')'.
            return "linux:" + Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x1000, False, pid)
            if not handle:
                return None
            try:
                created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
                if kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                          ctypes.byref(kernel_time), ctypes.byref(user_time)):
                    return f"windows:{created.dwHighDateTime}:{created.dwLowDateTime}"
            finally:
                kernel.CloseHandle(handle)
    except (OSError, ValueError, IndexError):
        pass
    return None


def _terminate(process):
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
    except ProcessLookupError:
        process.wait(timeout=2)


class Jobs:
    def __init__(self, workspace, worker_python=None, etsam_repo=None):
        self.workspace = workspace
        self.root = Path(workspace.root) / "jobs"
        self.root.mkdir(exist_ok=True)
        self.worker_python = Path(worker_python).expanduser().absolute() if worker_python else _default_python()
        self.repo = Path(etsam_repo).expanduser().absolute() if etsam_repo else Path.home() / ".cache" / "jev-cell" / "ETSAM"
        self._condition = threading.Condition(threading.RLock())
        self._records = {}
        self._queue = []
        self._process = None
        self._active = None
        self._closed = False
        self._preview_lock = threading.Lock()
        self._preview_scores = None
        self._load()
        self._thread = threading.Thread(target=self._run, name="pickasso-jobs", daemon=True)
        self._thread.start()

    def _directory(self, identity):
        if not isinstance(identity, str) or not re.fullmatch(r"[a-f0-9]{32}", identity):
            raise ValueError("Invalid job ID")
        return self.root / identity

    def _save(self, record):
        _atomic_json(self._directory(record["id"]) / "job.json", record)

    def _load(self):
        for folder in sorted(self.root.iterdir()):
            if not folder.is_dir() or not re.fullmatch(r"[a-f0-9]{32}", folder.name):
                continue
            path = folder / "job.json"
            if not path.is_file():
                continue
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(record, dict) or record.get("id") != folder.name:
                    raise ValueError("Invalid job record")
            except (ValueError, OSError):
                record = {"id": folder.name, "project_id": "", "project_name": "Unavailable dataset",
                          "status": "failed", "created": _now(), "updated": _now(),
                          "progress": 0, "settings": {}, "applied": False,
                          "error": "The saved job record is unreadable. Its files were preserved.",
                          "message": "Job recovery failed"}
                self._records[folder.name] = record
                continue
            if record.get("status") not in TERMINAL:
                # Only act on the exact saved process lifetime. A bare PID from
                # a stale record is never authority to terminate a process.
                pid, identity = record.get("pid"), record.get("process_identity")
                if pid and identity and _process_identity(pid) == identity:
                    try:
                        if os.name == "nt":
                            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
                        elif os.getpgid(pid) == pid:
                            os.killpg(pid, signal.SIGKILL)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                record.update(status="interrupted", finished=_now(), updated=_now(),
                              message="Application restarted before this job finished",
                              error="This job was interrupted. Retry to start a new run.")
                self._save(record)
            if record.pop("applying", False):
                record.update(message="Result application was interrupted; review labels before applying again")
                self._save(record)
            self._records[folder.name] = record

    def capabilities(self):
        interpreter = self.worker_python.is_file()
        repository = self.repo.is_dir()
        cross_windows = os.name != "nt" and self.worker_python.suffix.lower() == ".exe"
        available = interpreter and repository and not cross_windows
        if cross_windows:
            message = "Use a Linux worker Python here, or start Pickasso on Windows to use a Windows interpreter."
        elif available:
            message = "Worker paths are available. A job checks dependencies, checkpoints, and GPU availability when it starts."
        else:
            missing = []
            if not interpreter:
                missing.append("worker Python")
            if not repository:
                missing.append("ETSAM source checkout")
            message = "Configure " + " and ".join(missing) + " to enable model jobs."
        return {"etsam": available, "worker_python": str(self.worker_python),
                "repo": str(self.repo), "message": message}

    @staticmethod
    def _tail(path, limit=12_000):
        try:
            with path.open("rb") as stream:
                stream.seek(0, os.SEEK_END)
                stream.seek(max(0, stream.tell() - limit))
                return stream.read(limit).decode("utf-8", errors="replace")
        except OSError:
            return ""

    def _public(self, record):
        result = {key: copy.deepcopy(value) for key, value in record.items() if not key.startswith("_")}
        result["log_tail"] = self._tail(self._directory(record["id"]) / "worker.log")
        result["result_pending"] = record.get("status") == "completed" and not record.get("applied", False)
        result["scores_available"] = record.get("status") == "completed" and (self._directory(record["id"]) / "scores.npy").is_file()
        if record.get("_assistant"):
            result.update(assistant=True, result_pending=False, scores_available=False)
        return result

    def list(self):
        with self._condition:
            records = sorted(self._records.values(), key=lambda item: item.get("created", ""), reverse=True)
            return [self._public(record) for record in records]

    def submit(self, project_id, settings, *, assistant=None):
        # Maintain workspace→jobs lock ordering, also used by explicit apply.
        with self.workspace.lock:
            project = self.workspace.project(project_id)
            settings = validate_settings(settings, project["shape"])
            source = Path(self.workspace.volume(project_id).filename).resolve()
            seed = None
            if assistant is not None:
                if (settings["seed_label"] is not None or settings["direction"] != "center-out"
                        or settings["start"] == "middle" or assistant["engine"] not in ("track", "etsam")):
                    raise ValueError("Assistant jobs require an explicit centre and an immutable draft")
                if assistant["revision"] != project["revision"]:
                    raise ValueError("Project changed before submission")
                seed = np.asarray(assistant["mask"], dtype=np.uint8)
                if tuple(seed.shape) != tuple(project["shape"][1:]) or np.any(seed > 1):
                    raise ValueError("Seed geometry or values are invalid")
                if not seed.any() and not assistant.get("parent"):
                    raise ValueError("Choose a nonempty mask to propagate")
                settings.update(crop_borders=False, repair_start=False)
                if shutil.disk_usage(self.root).free < math.prod(project["shape"])*8 + 32*1024**2:
                    raise ValueError("Insufficient space for scores, output and scratch")
            if settings["seed_label"] is not None:
                if settings["seed_label"] not in {label["id"] for label in project["labels"]}:
                    raise ValueError("The selected seed class does not exist")
                start = (settings["first"] + settings["last"]) // 2 if settings["start"] == "middle" else settings["start"]
                seed = (self.workspace.mask(project_id)[start] == settings["seed_label"]).astype(np.uint8)
                if not seed.any():
                    raise ValueError("The seed class is empty on the start slice. Draw or import a label there first.")
        capabilities = self.capabilities()
        if not capabilities["etsam"] and (not assistant or assistant["engine"] == "etsam"):
            raise ValueError(capabilities["message"])
        with self._condition:
            if self._closed:
                raise ValueError("The job queue is closed")
            if sum(record["status"] in ("queued", "running") for record in self._records.values()) >= MAX_QUEUED:
                raise ValueError(f"At most {MAX_QUEUED} jobs may be queued at once")
            identity = uuid.uuid4().hex
            folder = self._directory(identity)
            folder.mkdir()
            if seed is not None:
                np.save(folder / "seed.npy", seed, allow_pickle=False)
            created = _now()
            record = {"id": identity, "project_id": project_id, "project_name": project["name"],
                      "kind": "etsam", "settings": settings, "status": "queued", "progress": 0,
                      "message": "Waiting for the worker", "error": None, "created": created,
                      "updated": created, "started": None, "finished": None, "applied": False,
                      "cancel_requested": False, "source_revision": project["revision"],
                      "shape": project["shape"], "_source": str(source),
                      "worker_python": str(self.worker_python), "repo": str(self.repo)}
            if seed is not None:
                record["_seed"] = str(folder / "seed.npy")
            if assistant:
                info = {k:v for k,v in assistant.items() if k!="mask"}
                info["anchors"] = [settings["start"]]
                info["coverage"] = [settings["first"],settings["last"]]
                if info.get("parent"):
                    parent = self._record(info["parent"])
                    if parent["status"]!="completed" or parent["project_id"]!=project_id or not parent.get("_assistant"):
                        raise ValueError("Invalid correction parent")
                    old = parent["_assistant"]
                    info["coverage"] = old["coverage"]
                    if not info["coverage"][0] <= settings["first"] <= settings["last"] <= info["coverage"][1]:
                        raise ValueError("Correction outside parent coverage")
                    for index in old["anchors"]:
                        if index == settings["start"]:
                            continue
                        info["anchors"].append(index)
                        shutil.copyfile(self._directory(info["parent"]) / f"anchor-{index}.npy", folder / f"anchor-{index}.npy")
                shutil.copyfile(folder / "seed.npy", folder / f"anchor-{settings['start']}.npy")
                record.update(_assistant=info,kind=info["engine"])
            self._save(record)
            self._records[identity] = record
            self._queue.append(identity)
            self._condition.notify_all()
            return self._public(record)

    def _record(self, identity):
        self._directory(identity)
        if identity not in self._records:
            raise KeyError("Job not found")
        return self._records[identity]

    def cancel(self, identity):
        with self._condition:
            record = self._record(identity)
            if record["status"] in TERMINAL:
                return self._public(record)
            record.update(cancel_requested=True, updated=_now())
            if record["status"] == "queued":
                record.update(status="cancelled", finished=_now(), message="Cancelled before starting")
            else:
                record["message"] = "Stopping worker and its child processes…"
            self._save(record)
            self._condition.notify_all()
            return self._public(record)

    def retry(self, identity):
        with self._condition:
            record = self._record(identity)
            if record["status"] not in {"failed", "cancelled", "interrupted"}:
                raise ValueError("Only failed, cancelled, or interrupted jobs can be retried")
            project_id, settings = record["project_id"], copy.deepcopy(record["settings"])
            info = copy.deepcopy(record.get("_assistant"))
            if info:
                info["mask"] = np.load(self._directory(identity)/"seed.npy", allow_pickle=False)
        retried = self.submit(project_id, settings, assistant=info)
        with self._condition:
            new = self._records[retried["id"]]
            new["retry_of"] = identity
            self._save(new)
            return self._public(new)

    def _command(self, request_path):
        return [str(self.worker_python), "-u", str(APPLICATION_ROOT / "pickasso" / "etsam_worker.py"),
                str(request_path)]

    def _progress(self, record):
        path = self._directory(record["id"]) / "progress.json"
        try:
            if path.stat().st_size > 64_000:
                return
            value = json.loads(path.read_text(encoding="utf-8"))
            progress = _number(value.get("progress", record["progress"]), "progress", 0, 1)
            message = str(value.get("message", record["message"]))[:1000]
            if progress != record["progress"] or message != record["message"]:
                record.update(progress=progress, message=message, updated=_now())
                self._save(record)
        except (OSError, ValueError, AttributeError, TypeError):
            # A worker may be between writes; the previous valid progress stays.
            pass

    def _result(self, record):
        path = self._directory(record["id"]) / "result.npy"
        if not path.is_file() or path.resolve().parent != self._directory(record["id"]).resolve():
            raise ValueError("Worker finished without a valid result file")
        try:
            result = np.load(path, mmap_mode="r", allow_pickle=False)
        except (OSError, ValueError) as error:
            raise ValueError("Worker result could not be read") from error
        if tuple(result.shape) != tuple(record["shape"]) or result.dtype not in (np.dtype("uint8"), np.dtype("bool")):
            if getattr(result, "_mmap", None):
                result._mmap.close()
            raise ValueError("Worker result must be a binary uint8 volume matching the source shape")
        for current in result:
            if not np.all((current == 0) | (current == 1)):
                result._mmap.close()
                raise ValueError("Worker result contains non-binary values")
        return result

    def _execute(self, identity):
        folder = self._directory(identity)
        with self._condition:
            record = self._records[identity]
            if record["status"] != "queued" or self._closed:
                return
            request = {"source": record["_source"], "output": str(folder / "result.npy"),
                       "settings": record["settings"], "progress": str(folder / "progress.json"),
                       "repo": str(self.repo), "parent_pid": os.getpid()}
            if record.get("_seed"):
                request["seed"] = record["_seed"]
            if record.get("_assistant"):
                request["assistant"] = record["_assistant"]
            _atomic_json(folder / "request.json", request)
            record.update(status="running", started=_now(), updated=_now(), message="Starting worker")
            self._save(record)
            self._active = identity
        process = None
        try:
            with (folder / "worker.log").open("wb") as log:
                options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
                with self._condition:
                    if self._closed or record["cancel_requested"]:
                        return
                    if record.get("_assistant"):
                        interpreter = sys.executable if record["kind"]=="track" else str(self.worker_python)
                        command = [interpreter, "-u", str(APPLICATION_ROOT/"pickasso"/"assistant_worker.py"), str(folder/"request.json")]
                    else:
                        command = self._command(folder / "request.json")
                    process = subprocess.Popen(command, cwd=str(APPLICATION_ROOT),
                                               stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                               env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
                                               **options)
                    self._process = process
                    record.update(pid=process.pid, process_identity=_process_identity(process.pid))
                    self._save(record)
                while process.poll() is None:
                    if (folder / "worker.log").stat().st_size > 64 * 1024**2:
                        raise ValueError("Worker log exceeded 64 MiB; stopped the job to protect disk space")
                    with self._condition:
                        stop = self._closed or record["cancel_requested"]
                        if not stop:
                            self._progress(record)
                    if stop:
                        _terminate(process)
                        break
                    # Condition wait wakes cancellation promptly without busy polling.
                    with self._condition:
                        self._condition.wait(timeout=0.2)
            with self._condition:
                if record["cancel_requested"]:
                    record.update(status="cancelled", message="Worker cancelled", error=None)
                elif self._closed:
                    record.update(status="interrupted", message="Worker stopped when application closed",
                                  error="Retry this job to start a new run.")
                elif process.returncode:
                    tail = self._tail(folder / "worker.log", 4000).strip()
                    record.update(status="failed", message="Worker failed",
                                  error=f"Worker exited with code {process.returncode}" + (f":\n{tail}" if tail else ""))
                else:
                    result = self._result(record)
                    result._mmap.close()
                    self._progress(record)
                    record.update(status="completed", progress=1,
                                  message="Result ready. Apply it to a label when you are ready.", error=None)
        except Exception as error:
            with self._condition:
                record.update(status="failed", message="Job failed", error=str(error) or type(error).__name__)
        finally:
            if process is not None and process.poll() is None:
                _terminate(process)
            with self._condition:
                if record["status"] == "running":
                    record.update(status="cancelled" if record["cancel_requested"] else "interrupted",
                                  message="Job stopped before the worker started")
                record.update(finished=_now(), updated=_now())
                self._process = None
                self._active = None
                self._save(record)
                self._condition.notify_all()

    def _run(self):
        while True:
            with self._condition:
                while not self._queue and not self._closed:
                    self._condition.wait()
                if self._closed:
                    return
                identity = self._queue.pop(0)
            try:
                self._execute(identity)
            except Exception as error:
                # A failed record must not strand later queued jobs.
                with self._condition:
                    record = self._records[identity]
                    record.update(status="failed", finished=_now(), updated=_now(),
                                  message="Queue operation failed", error=str(error))
                    try:
                        self._save(record)
                    except OSError:
                        pass

    def _scores(self, record):
        path = self._directory(record["id"]) / "scores.npy"
        if not path.is_file() or path.resolve().parent != self._directory(record["id"]).resolve():
            raise ValueError("This job has no saved scores for threshold adjustment")
        scores = np.load(path, mmap_mode="r", allow_pickle=False)
        if tuple(scores.shape) != tuple(record["shape"]) or not np.issubdtype(scores.dtype, np.floating):
            scores._mmap.close()
            raise ValueError("Saved scores must be a floating-point volume matching the source shape")
        return scores

    def preview(self, identity, params):
        """Threshold saved scores for review without changing labels or rerunning."""
        import io
        from PIL import Image, ImageColor
        from .processing import plane

        with self.workspace.lock, self._condition:
            record = self._record(identity)
            if record["status"] != "completed":
                raise ValueError("Only completed jobs can be previewed")
            threshold = float(params.get("threshold", record["settings"]["threshold"]))
            if not math.isfinite(threshold):
                raise ValueError("Threshold must be finite")
            project = self.workspace.project(record["project_id"])
            label_id = _number(params.get("label_id", project["labels"][0]["id"]), "label_id", 1, 65535, True)
            label = next((entry for entry in project["labels"] if entry["id"] == label_id), None)
            if label is None:
                raise ValueError("Choose an existing label")
            scores = self._scores(record)
            try:
                raw = plane(scores, params.get("axis", "z"), params.get("index", 0))
                bound = _number(params.get("max_size", 1536), "max_size", 1, 4096, True)
                stride = max(1, math.ceil(max(raw.shape) / bound))
                sampled = raw[::stride, ::stride]
                # The worker writes this sentinel outside the processed range/crop.
                selected = np.isfinite(sampled) & (sampled != -1e6) & (sampled > np.float64(threshold))
                rgba = np.zeros((*selected.shape, 4), np.uint8)
                rgba[selected] = (*ImageColor.getrgb(label["color"])[:3], 255)
                rendered = Image.fromarray(rgba)
                factor = min(1.0, bound / max(raw.shape))
                size = (max(1, round(raw.shape[1] * factor)), max(1, round(raw.shape[0] * factor)))
                if rendered.size != size:
                    rendered = rendered.resize(size, Image.Resampling.NEAREST)
                buffer = io.BytesIO()
                rendered.save(buffer, format="PNG")
                return buffer.getvalue()
            finally:
                scores._mmap.close()

    def preview_frame(self, identity, params):
        """Exact, compact threshold mask for resident browser review, no edits."""
        from .label_frames import encode_label_frame
        from .processing import _selection, plane

        with self.workspace.lock, self._condition:
            record = copy.deepcopy(self._record(identity))
            if record["status"] != "completed":
                raise ValueError("Only completed jobs can be previewed")
            threshold = float(params.get("threshold", record["settings"]["threshold"]))
            if not math.isfinite(threshold):
                raise ValueError("Threshold must be finite")
            axis, _, index = _selection(record["shape"], params)
        # Scores are immutable. Do not block navigation/edits while reading or
        # compressing this plane. No full score volume is copied into RAM.
        scores = self._scores(record)
        try:
            raw = plane(scores, axis, index)
            if raw.size > np.iinfo(np.uint32).max:
                raise ValueError("This score plane exceeds the browser's addressable pixel count")
            selected = np.isfinite(raw) & (raw != -1e6) & (raw > np.float64(threshold))
            pixels = selected.astype("<u2")
        finally:
            scores._mmap.close()
        payload, metadata = encode_label_frame(pixels, axis, index)
        metadata.update(job_id=identity, threshold=threshold)
        return payload, metadata

    def preview_mesh(self, identity, params):
        """Read-only score surface; cache block maxima for interactive thresholds.

        Every valid score contributes, including thin structures. Only one
        reduced score grid is retained (at most 256**3 values); no full-volume
        threshold mask or undo snapshot is allocated. Heavy work runs outside
        the workspace/job locks so slices and job status remain accessible.
        """
        from .processing import _mesh_surfaces

        maximum = _number(params.get("max_size", 256), "surface detail", 8, 256, True)
        with self.workspace.lock, self._condition:
            record = copy.deepcopy(self._record(identity))
            if record["status"] != "completed":
                raise ValueError("Only completed jobs can be previewed")
            threshold = float(params.get("threshold", record["settings"]["threshold"]))
            if not math.isfinite(threshold):
                raise ValueError("Threshold must be finite")
            project = copy.deepcopy(self.workspace.project(record["project_id"]))
            label_id = _number(params.get("label_id", project["labels"][0]["id"]), "label_id", 1, 65535, True)
            label = next((entry for entry in project["labels"] if entry["id"] == label_id), None)
            if label is None:
                raise ValueError("Choose an existing label")
            project["labels"] = [label]
            shape = tuple(record["shape"])
            step = max(1, math.ceil(max(shape) / maximum))
            path = self._directory(identity) / "scores.npy"
            stamp = path.stat()
            key = (identity, stamp.st_mtime_ns, stamp.st_size, step)

        with self._preview_lock:
            if self._preview_scores is None or self._preview_scores[0] != key:
                self._preview_scores = None
                scores = self._scores(record)
                try:
                    reduced = np.full(tuple(math.ceil(n / step) for n in shape), -np.inf, dtype=scores.dtype)
                    rows, columns = np.arange(0, shape[1], step), np.arange(0, shape[2], step)
                    for z in range(shape[0]):
                        values = np.array(scores[z])
                        values[~np.isfinite(values) | (values == -1e6)] = -np.inf
                        pooled = np.maximum.reduceat(np.maximum.reduceat(values, rows, axis=0), columns, axis=1)
                        np.maximum(reduced[z // step], pooled, out=reduced[z // step])
                    self._preview_scores = (key, reduced)
                finally:
                    scores._mmap.close()
            reduced = self._preview_scores[1]

            def occupancy(_label_id, mesh_step):
                occupied = np.isfinite(reduced) & (reduced > np.float64(threshold))
                factor = mesh_step // step
                if factor > 1:
                    for axis in range(3):
                        occupied = np.logical_or.reduceat(occupied, np.arange(0, occupied.shape[axis], factor), axis=axis)
                return occupied

            result = _mesh_surfaces(project, shape, occupancy, maximum, min_step=step)
            result.update(job_id=identity, threshold=threshold, preview=True)
            return result

    def apply(self, identity, label_id, threshold=None, replace=False):
        with self.workspace.lock, self._condition:
            record = self._record(identity)
            if record.get("_assistant"):
                raise ValueError("Review and apply assistant jobs through the connected tab")
            if record["status"] != "completed":
                raise ValueError("Only a successfully completed result can be applied")
            if not isinstance(replace, bool):
                raise ValueError("Replace must be true or false")
            if replace and threshold is None:
                raise ValueError("Choose a saved-score threshold before replacing a label")
            if record.get("applied") and not replace:
                raise ValueError("This result has already been applied")
            project = self.workspace.project(record["project_id"])
            label_id = _number(label_id, "label_id", 1, 65535, True)
            label = next((item for item in project["labels"] if item["id"] == label_id), None)
            if label is None:
                raise ValueError("Choose an existing label for this result")
            if label.get("locked", False):
                raise ValueError("Unlock the target label before applying this result")
            if threshold is not None:
                threshold = float(threshold)
                if not math.isfinite(threshold):
                    raise ValueError("Threshold must be finite")
            result = self._scores(record) if threshold is not None else self._result(record)
            destination = self._directory(identity) / "merge.npy"
            merged = None
            try:
                record.update(applying=True, updated=_now())
                self._save(record)
                current = self.workspace.mask(record["project_id"])
                merged = np.lib.format.open_memmap(destination, mode="w+", dtype=np.uint16, shape=current.shape)
                locked_ids = [item["id"] for item in project["labels"] if item.get("locked", False)]
                for z in range(current.shape[0]):
                    merged[z] = current[z]
                    if replace:
                        merged[z][merged[z] == label_id] = 0
                    selected = (np.isfinite(result[z]) & (result[z] != -1e6) & (result[z] > np.float64(threshold))) if threshold is not None else result[z].astype(bool)
                    if locked_ids:
                        selected &= ~np.isin(current[z], locked_ids)
                    merged[z][selected] = label_id
                merged.flush()
                settings = record["settings"]
                description = (f"ETSAM {'replace' if replace else 'apply'} {identity} → {label['name']} · {settings['direction']} · "
                    f"percentiles {settings['p_low']}–{settings['p_high']} · block {settings['block']} · "
                    f"handoff {settings['handoff']:g} · output threshold {threshold if threshold is not None else settings['threshold']:g}")
                updated = self.workspace.commit_mask(record["project_id"], merged, description)
                record.update(applied=True, applied_at=_now(), applied_label=label_id,
                              applied_threshold=threshold if threshold is not None else settings['threshold'],
                              applied_revision=updated["revision"], updated=_now(),
                              message=f"Result applied to {label['name']}")
                record.setdefault("applications", []).append({"time": record["applied_at"],
                    "label_id": label_id, "threshold": record["applied_threshold"],
                    "replace": replace, "revision": updated["revision"]})
                return updated
            finally:
                result._mmap.close()
                if merged is not None:
                    merged._mmap.close()
                destination.unlink(missing_ok=True)
                record.pop("applying", None)
                self._save(record)

    def close(self):
        with self._condition:
            if self._closed:
                return
            self._closed = True
            for record in self._records.values():
                if record["status"] == "queued":
                    record.update(status="interrupted", message="Application closed before this job started",
                                  finished=_now(), updated=_now(), error="Retry this job to start a new run.")
                    self._save(record)
            self._condition.notify_all()
        self._thread.join(timeout=20)
        if self._thread.is_alive():
            raise RuntimeError("The worker could not be stopped cleanly")
