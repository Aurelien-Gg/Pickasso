"""Bounded shared RAM cache of immutable source planes, independent of labels.

The budget counts NumPy payloads retained by this cache, not operating-system
file caching or arrays currently used by a renderer. Explicit full-volume loads
reserve their complete payload before starting so two projects cannot silently
oversubscribe the shared budget. Pausing retains both the frames and reservation.
"""
from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import threading
import time

import numpy as np


DEFAULT_FRAMES = 64
DEFAULT_BUDGET = 1024 ** 3


def _positive_integer(value, name):
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{name} must be a positive integer")
    try:
        integer = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if integer != value or integer < 1:
        raise ValueError(f"{name} must be a positive integer")
    return integer


class SourceCache:
    """Thread-safe shared LRU with asynchronous, resumable full-volume loading."""

    def __init__(self, budget_bytes=DEFAULT_BUDGET, frame_limits=None):
        self._budget = _positive_integer(budget_bytes, "Cache budget")
        self._limits = {identity: _positive_integer(limit, "Cached frames") for identity, limit in dict(frame_limits or {}).items()}
        self._sources = {}
        self._frames = OrderedDict()
        self._bytes = 0
        self._lock = threading.RLock()
        self._threads = set()
        self._closed = False

    def register(self, identity, path):
        with self._lock:
            if self._closed:
                raise ValueError("Source cache is closed")
            if identity in self._sources:
                return
            array = np.load(Path(path), mmap_mode="r", allow_pickle=False)
            if array.ndim != 3:
                array._mmap.close()
                raise ValueError("Source cache requires a 3D volume")
            self._sources[identity] = {
                "array": array, "limit": _positive_integer(self._limits.get(identity, DEFAULT_FRAMES), "Cached frames"),
                "full": False, "status": "idle", "error": "", "generation": 0,
                "stop": threading.Event(), "started": None, "loaded": 0,
            }

    def _source(self, identity):
        if self._closed:
            raise ValueError("Source cache is closed")
        if identity not in self._sources:
            raise KeyError("Source cache not found")
        return self._sources[identity]

    def _reserved(self, excluding=None):
        return sum(int(source["array"].nbytes) for identity, source in self._sources.items()
                   if source["full"] and identity != excluding)

    def _keys(self, identity):
        return [key for key in self._frames if key[0] == identity]

    def _drop(self, key):
        self._bytes -= self._frames.pop(key).nbytes

    def _evict(self, required=0):
        if self._bytes + required <= self._budget:
            return True
        for key in list(self._frames):
            if self._bytes + required <= self._budget:
                break
            if not self._sources[key[0]]["full"]:
                self._drop(key)
        return self._bytes + required <= self._budget

    @staticmethod
    def _read_frame(source, index):
        result = np.array(source["array"][index], copy=True, order="C")
        result.flags.writeable = False
        return result

    def _frame(self, identity, source, index):
        key = (identity, index)
        if key in self._frames:
            self._frames.move_to_end(key)
            return self._frames[key]
        if not source["full"]:
            keys = self._keys(identity)
            while len(keys) >= source["limit"]:
                self._drop(keys.pop(0))
        frame_bytes = int(source["array"][index].nbytes)
        retain = frame_bytes <= self._budget and self._evict(frame_bytes)
        result = self._read_frame(source, index)
        if retain:
            self._frames[key] = result
            self._bytes += result.nbytes
        return result

    def plane(self, identity, axis, index, stride=1):
        with self._lock:
            source = self._source(identity)
            array = source["array"]
            stride = _positive_integer(stride, "Source sampling stride")
            if axis not in ("z", "y", "x"):
                raise ValueError("Axis must be x, y or z")
            dim = {"z": 0, "y": 1, "x": 2}[axis]
            if isinstance(index, (bool, np.bool_)):
                raise ValueError("Slice index must be an integer within the volume")
            try:
                numeric = int(index)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("Slice index must be an integer within the volume") from exc
            if numeric != index or not 0 <= numeric < array.shape[dim]:
                raise ValueError("Slice index must be an integer within the volume")
            if axis == "z":
                if stride == 1 or (identity, numeric) in self._frames:
                    frame = self._frame(identity, source, numeric)
                    return frame[::stride, ::stride] if stride > 1 else frame
                # A display requesting a subsampled large plane must not first
                # allocate the complete plane simply to populate a cache entry.
                result = np.array(array[numeric, ::stride, ::stride], copy=True)
                result.flags.writeable = False
                return result
            # Never return a view backed by a mapping which remove/close could
            # release while a concurrent HTTP renderer is using it.
            if len(self._keys(identity)) == array.shape[0]:
                width = array.shape[2 if axis == "y" else 1]
                result = np.empty(((array.shape[0] + stride - 1) // stride, (width + stride - 1) // stride), dtype=array.dtype)
                for output_z, z in enumerate(range(0, array.shape[0], stride)):
                    frame = self._frames[(identity, z)]
                    result[output_z] = frame[numeric, ::stride] if axis == "y" else frame[::stride, numeric]
            else:
                slices = [slice(None)] * 3
                slices[dim] = numeric
                result = np.array(array[tuple(slices)][::stride, ::stride], copy=True)
            result.flags.writeable = False
            return result

    def status(self, identity):
        with self._lock:
            source = self._source(identity)
            array = source["array"]
            count = len(self._keys(identity))
            total = int(array.shape[0])
            frame_bytes = int(array[0].nbytes)
            elapsed = time.monotonic() - source["started"] if source["started"] is not None else 0
            rate = source["loaded"] / elapsed if elapsed > 0 else 0
            eta = (total - count) / rate if source["status"] == "loading" and rate > 0 else None
            messages = {"idle": "Slices are cached as you browse", "loading": "Loading source volume into RAM",
                        "paused": "Loading paused; loaded slices are retained", "ready": "Entire source volume is in RAM",
                        "error": source["error"]}
            return {"frames": count, "limit_frames": source["limit"], "total_frames": total,
                    "bytes": count * frame_bytes, "budget_bytes": self._budget,
                    "global_bytes": int(self._bytes), "reserved_bytes": self._reserved(),
                    "total_bytes": int(array.nbytes), "status": source["status"],
                    "progress": count / total, "message": messages[source["status"]],
                    "can_load": self._reserved(excluding=identity) + array.nbytes <= self._budget,
                    "full_requested": source["full"], "eta_seconds": eta,
                    "budget_scope": "workspace"}

    def configure(self, identity, frames=None, budget_bytes=None):
        with self._lock:
            source = self._source(identity)
            limit = source["limit"] if frames is None else _positive_integer(frames, "Cached frames")
            budget = self._budget if budget_bytes is None else _positive_integer(budget_bytes, "Cache budget")
            if budget < self._reserved():
                raise ValueError("The shared cache budget is smaller than full-volume reservations. Clear a loaded or paused source first.")
            self._budget = budget
            source["limit"] = limit
            self._limits[identity] = limit
            if not source["full"]:
                keys = self._keys(identity)
                for key in keys[:max(0, len(keys) - limit)]:
                    self._drop(key)
            self._evict()
            return self.status(identity)

    def settings(self):
        with self._lock:
            return {"budget_bytes": self._budget, "frames": dict(self._limits)}

    def load(self, identity):
        with self._lock:
            source = self._source(identity)
            required = self._reserved(excluding=identity) + source["array"].nbytes
            if required > self._budget:
                raise ValueError(f"Full-volume source caches need {required / 1024**2:.1f} MiB; the shared budget is {self._budget / 1024**2:.1f} MiB. Increase the cache budget or clear another full source.")
            if source["status"] in ("loading", "ready"):
                return self.status(identity)
            source["full"] = True
            source["error"] = ""
            if len(self._keys(identity)) == source["array"].shape[0]:
                source["status"] = "ready"
                return self.status(identity)
            source["status"] = "loading"
            source["generation"] += 1
            source["stop"].set()
            source["stop"] = threading.Event()
            source["started"] = time.monotonic()
            source["loaded"] = 0
            thread = threading.Thread(target=self._load, args=(identity, source["generation"], source["stop"]),
                                      name=f"source-cache-{identity[:8]}", daemon=True)
            self._threads.add(thread)
            thread.start()
            return self.status(identity)

    def _load(self, identity, generation, stop):
        try:
            index = 0
            while not stop.is_set():
                with self._lock:
                    source = self._sources.get(identity)
                    if self._closed or source is None or source["generation"] != generation or source["stop"] is not stop:
                        return
                    while index < source["array"].shape[0] and (identity, index) in self._frames:
                        index += 1
                    if index == source["array"].shape[0]:
                        source["status"] = "ready"
                        return
                    self._frame(identity, source, index)
                    source["loaded"] += 1
                    index += 1
                # Give interactive readers and controls a turn between frames.
                stop.wait(.001)
        except Exception as exc:
            with self._lock:
                source = self._sources.get(identity)
                if source is not None and source["generation"] == generation and source["stop"] is stop:
                    source["status"] = "error"
                    source["error"] = str(exc) or "Not enough available RAM to load another slice"
        finally:
            with self._lock:
                self._threads.discard(threading.current_thread())

    def pause(self, identity):
        with self._lock:
            source = self._source(identity)
            if source["status"] == "loading":
                source["generation"] += 1
                source["stop"].set()
                source["status"] = "paused"
            return self.status(identity)

    def clear(self, identity):
        with self._lock:
            source = self._source(identity)
            source["generation"] += 1
            source["stop"].set()
            source["full"] = False
            source["status"] = "idle"
            source["error"] = ""
            source["started"] = None
            for key in self._keys(identity):
                self._drop(key)
            return self.status(identity)

    def remove(self, identity):
        with self._lock:
            self._limits.pop(identity, None)
            if identity not in self._sources:
                return
            self.clear(identity)
            source = self._sources.pop(identity)
            source["array"]._mmap.close()

    def close(self):
        with self._lock:
            if self._closed:
                return
            for identity in list(self._sources):
                self.remove(identity)
            self._closed = True
            threads = list(self._threads)
        for thread in threads:
            thread.join()
