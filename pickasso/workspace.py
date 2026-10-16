"""Persistent local volumes, annotations and portable scientific exports.

Array order is Z,Y,X; coordinates and geometry are X,Y,Z, in nanometres.
Source files are never changed. Imports are normalized into memory-mapped NPY
files so compressed TIFFs and nonstandard MRC axis order behave consistently.
"""
from __future__ import annotations

import copy
import csv
import json
import math
import os
from pathlib import Path
import re
import shutil
import threading
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from contextlib import contextmanager

import numpy as np
import mrcfile
import tifffile

from .cache import SourceCache, DEFAULT_BUDGET

VERSION = "1.0.0"
COLORS = ["#a78bfa", "#22d3ee", "#fbbf24", "#f472b6", "#34d399", "#fb923c", "#60a5fa"]
MAX_HISTORY = 12
MAX_HISTORY_BYTES = 2 * 1024 ** 3


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _json_write(path, value):
    path = Path(path)
    temp = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    try:
        with temp.open("w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _close(array):
    """Release OS file handles before replace on Windows."""
    if isinstance(array, np.memmap):
        array.flush()
        mapping = getattr(array, "_mmap", None)
        if mapping is not None:
            mapping.close()


def _triplet(value, name, positive=False):
    if not isinstance(value, (list, tuple, np.ndarray)) or len(value) != 3:
        raise ValueError(f"{name} must contain three X, Y, Z numbers")
    result = []
    for item in value:
        if isinstance(item, (bool, np.bool_)):
            raise ValueError(f"{name} must contain numbers")
        try:
            number = float(item)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} must contain numbers") from exc
        if not math.isfinite(number) or (positive and number <= 0):
            raise ValueError(f"{name} must contain finite {'positive ' if positive else ''}numbers")
        result.append(number)
    return result


def _text(value, name, maximum=120, empty=False):
    if not isinstance(value, str) or (not empty and not value.strip()) or len(value) > maximum:
        raise ValueError(f"{name} must be {'nonempty ' if not empty else ''}text of at most {maximum} characters")
    return value.strip() if not empty else value


def _integer(value, name, low=0, high=65535):
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{name} must be an integer")
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if number != value or not low <= number <= high:
        raise ValueError(f"{name} must be an integer between {low} and {high}")
    return number


def _label(number, name=None):
    return {"id": number, "name": name or f"Label {number}", "color": COLORS[(number - 1) % len(COLORS)],
            "visible": True, "visible2d": True, "visible3d": True, "opacity3d": 1.0, "locked": False}


def _validate_labels(labels):
    if not isinstance(labels, list) or not 1 <= len(labels) <= 1024:
        raise ValueError("Provide between 1 and 1024 labels")
    result, seen = [], set()
    for label in labels:
        if not isinstance(label, dict):
            raise ValueError("Each label must be an object")
        number = _integer(label.get("id"), "Label ID", 1)
        if number in seen:
            raise ValueError("Label IDs must be unique")
        seen.add(number)
        color = label.get("color", COLORS[(number - 1) % len(COLORS)])
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise ValueError("Label color must use #RRGGBB format")
        visible, locked = label.get("visible", True), label.get("locked", False)
        visible2d, visible3d = label.get("visible2d", visible), label.get("visible3d", visible)
        if any(type(value) is not bool for value in (visible, visible2d, visible3d, locked)):
            raise ValueError("Label visible and locked must be booleans")
        opacity = label.get("opacity3d", 1.0)
        if isinstance(opacity, bool) or not isinstance(opacity, (int, float)) or not math.isfinite(opacity) or not 0 <= opacity <= 1:
            raise ValueError("Material 3D opacity must be a finite number between 0 and 1")
        result.append({"id": number, "name": _text(label.get("name"), "Label name", 80), "color": color.lower(),
                       "visible": visible2d, "visible2d": visible2d, "visible3d": visible3d,
                       "opacity3d": float(opacity), "locked": locked})
    return result


def _validate_picks(picks, labels, shape):
    if not isinstance(picks, list) or len(picks) > 200000:
        raise ValueError("Picks must be a list of at most 200000 points")
    result, seen = [], set()
    classes = {item["id"] for item in labels} | {0}
    limits = shape[::-1]
    for item in picks:
        if not isinstance(item, dict):
            raise ValueError("Each pick must be an object")
        pid = item.get("id", uuid.uuid4().hex)
        if not isinstance(pid, (str, int)) or isinstance(pid, bool):
            raise ValueError("Pick ID must be text or an integer")
        if len(str(pid)) > 120 or str(pid) in seen:
            raise ValueError("Pick IDs must be unique and at most 120 characters")
        seen.add(str(pid))
        xyz = _triplet([item.get(key) for key in "xyz"], "Pick coordinates")
        if any(number < 0 or number >= limit for number, limit in zip(xyz, limits)):
            raise ValueError("Pick coordinates must lie inside the volume")
        class_id = _integer(item.get("class_id", 0), "Pick class")
        if class_id not in classes:
            raise ValueError("Pick class must reference an existing label")
        try:
            score = float(item.get("score", 1))
        except (TypeError, ValueError) as exc:
            raise ValueError("Pick score must be finite") from exc
        if not math.isfinite(score):
            raise ValueError("Pick score must be finite")
        pick = {"id": pid, "x": xyz[0], "y": xyz[1], "z": xyz[2], "class_id": class_id, "score": score}
        if "method" in item:
            pick["method"] = _text(item["method"], "Picking method", 80)
        if "size" in item:
            pick["size"] = _integer(item["size"], "Pick component size", 0, int(np.prod(shape)))
        result.append(pick)
    return result


def _validate_measurements(items, shape):
    if not isinstance(items, list) or len(items) > 10000:
        raise ValueError("Measurements must be a list of at most 10000 entries")
    # Preserve tool-specific metadata while refusing unserializable/nonfinite values.
    try:
        encoded = json.dumps(items, allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise ValueError("Measurements must contain finite JSON values") from exc
    if len(encoded) > 10_000_000 or any(not isinstance(item, dict) for item in items):
        raise ValueError("Measurements must contain small JSON objects")
    for item in items:
        if "points" in item:
            if not isinstance(item["points"], list) or len(item["points"]) > 10000:
                raise ValueError("Measurement points must be a list")
            for point in item["points"]:
                xyz = _triplet(point, "Measurement coordinates")
                if any(v < 0 or v >= size for v, size in zip(xyz, shape[::-1])):
                    raise ValueError("Measurement coordinates must lie inside the volume")
    return json.loads(encoded)


def _plane(array, axis, index):
    if axis not in ("x", "y", "z"):
        raise ValueError("Axis must be x, y or z")
    dim = {"z": 0, "y": 1, "x": 2}[axis]
    index = _integer(index, "Slice index", 0, array.shape[dim] - 1)
    slices = [slice(None)] * 3
    slices[dim] = index
    return array[tuple(slices)]


def _copy_array(path, array, dtype=None):
    target = np.lib.format.open_memmap(path, mode="w+", dtype=dtype or array.dtype, shape=array.shape)
    try:
        # Bounded temporary working set even for very large source volumes.
        for z in range(array.shape[0]):
            target[z] = array[z]
        target.flush()
    finally:
        _close(target)


def _mask_array(array, shape):
    array = np.asanyarray(array)
    if tuple(array.shape) != tuple(shape):
        raise ValueError(f"Mask shape {tuple(array.shape)} does not match expected {tuple(shape)}")
    if array.dtype.kind not in "biuf":
        raise ValueError("Mask must contain integer label values")
    for z in range(array.shape[0]):
        chunk = array[z]
        if not np.all(np.isfinite(chunk)) or np.any(chunk < 0) or np.any(chunk > 65535) or (array.dtype.kind == "f" and np.any(chunk != np.floor(chunk))):
            raise ValueError("Mask labels must be integers between 0 and 65535")
    return array


def _ids(array):
    present = set()
    for z in range(array.shape[0]):
        present.update(int(n) for n in np.unique(array[z]))
    return present - {0}


def _stats(array):
    # Deterministic uniform subsampling, maximum one million samples.
    strides = [max(1, int(math.ceil((array.size / 1_000_000) ** (1 / 3))))] * 3
    while math.prod(math.ceil(size / stride) for size, stride in zip(array.shape, strides)) > 1_000_000:
        axis = max(range(3), key=lambda i: array.shape[i] / strides[i])
        strides[axis] += 1
    sample = np.asarray(array[::strides[0], ::strides[1], ::strides[2]]).ravel()
    sample = sample[np.isfinite(sample)]
    if not sample.size:
        raise ValueError("Volume contains no finite image values")
    low, high = np.percentile(sample, [2, 98])
    return {"min": float(sample.min()), "max": float(sample.max()), "p2": float(low), "p98": float(high), "sampled": any(stride > 1 for stride in strides)}


@contextmanager
def _read_image(path):
    path = Path(path)
    suffix = path.suffix.lower()
    array, handle = None, None
    geometry = {"voxel_size": [1.0, 1.0, 1.0], "origin": [0.0, 0.0, 0.0], "geometry_assumed": True}
    try:
        if suffix in (".mrc", ".rec", ".map", ".mrcs"):
            handle = mrcfile.mmap(path, mode="r", permissive=False)
            array = handle.data
            mapping = [int(handle.header.maps), int(handle.header.mapr), int(handle.header.mapc)]
            if sorted(mapping) != [1, 2, 3]:
                raise ValueError("MRC axis mapping must contain X, Y and Z exactly once")
            if array.ndim == 2:
                array = array[np.newaxis]
            if array.ndim == 3:
                array = array.transpose([mapping.index(3), mapping.index(2), mapping.index(1)])
            spacing = [float(handle.voxel_size[key]) / 10 for key in "xyz"]
            geometry["geometry_assumed"] = not all(math.isfinite(n) and n > 0 for n in spacing)
            if not geometry["geometry_assumed"]:
                geometry["voxel_size"] = spacing
            origin = [float(handle.header.origin[key]) / 10 for key in "xyz"]
            if not all(math.isfinite(n) for n in origin):
                raise ValueError("MRC origin must contain finite numbers")
            # MRC origin takes precedence over legacy start indices. They are
            # alternative origin conventions in common microscopy exporters.
            if all(value == 0 for value in origin):
                starts = [int(handle.header.nzstart), int(handle.header.nystart), int(handle.header.nxstart)]
                origin = [starts[mapping.index(i + 1)] * geometry["voxel_size"][i] for i in range(3)]
            geometry["origin"] = origin
        elif suffix == ".npy":
            array = np.load(path, mmap_mode="r", allow_pickle=False)
        elif suffix in (".tif", ".tiff"):
            with tifffile.TiffFile(path) as tif:
                if not tif.series:
                    raise ValueError("TIFF contains no image series")
                series = tif.series[0]
                if any(axis in series.axes and series.shape[series.axes.index(axis)] > 1 for axis in "SC"):
                    raise ValueError("Import a grayscale TIFF volume; color/channel stacks need an explicit channel selection")
                try:
                    array = tifffile.memmap(path, series=0, mode="r")
                except (ValueError, TypeError):
                    # tifffile writes compressed pages to a temporary memmap,
                    # avoiding a full-volume resident array.
                    array = series.asarray(out="memmap")
                # TIFF resolution alone does not establish a Z spacing. OME
                # physical geometry is used when all three values are present.
                if tif.ome_metadata:
                    import xml.etree.ElementTree as ET
                    try:
                        pixels = next(e for e in ET.fromstring(tif.ome_metadata).iter() if e.tag.rsplit("}", 1)[-1] == "Pixels")
                        factors = {"nm": 1, "µm": 1000, "um": 1000, "mm": 1e6, "m": 1e9, "Å": .1}
                        values = [float(pixels.attrib[f"PhysicalSize{key}"]) * factors[pixels.attrib.get(f"PhysicalSize{key}Unit", "µm")] for key in "XYZ"]
                        geometry["voxel_size"] = _triplet(values, "TIFF voxel size", True)
                        geometry["geometry_assumed"] = False
                    except (KeyError, StopIteration, ET.ParseError, ValueError):
                        pass
        else:
            raise ValueError("Supported volumes: MRC, REC, MAP, TIFF, NPY and .pickasso projects")
        if array is None or array.dtype.kind not in "biuf":
            raise ValueError("Volume must be a real numeric grayscale array")
        if array.ndim == 2:
            array = array[np.newaxis]
        if array.ndim != 3 or not all(size > 0 for size in array.shape):
            raise ValueError("Volume must have a nonempty 2D or 3D grayscale shape")
        yield array, geometry
    finally:
        if handle is not None:
            handle.close()
        elif array is not None:
            _close(array)


class Workspace:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.projects_dir = self.root / "projects"
        self.exports_dir = self.root / "exports"
        self.projects_dir.mkdir(exist_ok=True)
        self.exports_dir.mkdir(exist_ok=True)
        self.lock = threading.RLock()
        self._volumes = {}
        self._masks = {}
        try:
            cache_settings = json.loads((self.root / "source-cache.json").read_text(encoding="utf-8"))
            self._source_cache = SourceCache(cache_settings.get("budget_bytes", DEFAULT_BUDGET), cache_settings.get("frames", {}))
        except (OSError, ValueError, TypeError, AttributeError):
            self._source_cache = SourceCache()
        for directory in self.projects_dir.iterdir():
            if directory.is_dir() and not directory.name.startswith("."):
                self._recover(directory)
                for stale in (directory / "label-snapshots").glob(".*"):
                    if stale.is_dir() and stale.name.startswith((".saving-", ".deleting-")):
                        shutil.rmtree(stale, ignore_errors=True)

    def _directory(self, project_id):
        if not isinstance(project_id, str) or not re.fullmatch(r"[a-f0-9]{32}", project_id):
            raise ValueError("Invalid project ID")
        directory = self.projects_dir / project_id
        if not (directory / "project.json").is_file():
            raise KeyError("Project not found")
        return directory

    def _meta(self, project_id):
        directory = self._directory(project_id)
        self._recover(directory)
        meta = json.loads((directory / "project.json").read_text(encoding="utf-8"))
        meta["labels"] = _validate_labels(meta["labels"])
        return meta

    @staticmethod
    def _public(meta):
        result = {key: copy.deepcopy(value) for key, value in meta.items() if not key.startswith("_")}
        result["labels"] = _validate_labels(result["labels"])
        result["can_undo"] = bool(meta.get("_undo"))
        result["can_redo"] = bool(meta.get("_redo"))
        return result

    def state(self):
        with self.lock:
            projects = [self.project(path.name) for path in self.projects_dir.iterdir() if not path.name.startswith(".") and (path / "project.json").is_file()]
            projects.sort(key=lambda value: value["updated"], reverse=True)
            return {"projects": projects, "version": VERSION}

    def project(self, project_id):
        with self.lock:
            return self._public(self._meta(project_id))

    def volume(self, project_id):
        with self.lock:
            directory = self._directory(project_id)
            if project_id not in self._volumes:
                self._volumes[project_id] = np.load(directory / "volume.npy", mmap_mode="r", allow_pickle=False)
            return self._volumes[project_id]

    def _cached_source(self, project_id):
        directory = self._directory(project_id)
        self._source_cache.register(project_id, directory / "volume.npy")
        return self._source_cache

    def source_plane(self, project_id, axis, index, stride=1):
        """Return an immutable plane independent of mask/metadata revisions."""
        with self.lock:
            return self._cached_source(project_id).plane(project_id, axis, index, stride)

    def cache_status(self, project_id):
        with self.lock:
            return self._cached_source(project_id).status(project_id)

    def cache_control(self, project_id, data):
        with self.lock:
            cache = self._cached_source(project_id)
            action = data.get("action")
            if action == "configure":
                budget = data.get("budget_mib")
                if budget is not None:
                    budget = _integer(budget, "Cache budget in MiB", 1, (2**63 - 1) // 1024**2) * 1024**2
                result = cache.configure(project_id, frames=data.get("frames"), budget_bytes=budget)
                _json_write(self.root / "source-cache.json", cache.settings())
                return result
            if action in ("load", "pause", "clear"):
                return getattr(cache, action)(project_id)
            raise ValueError("Cache action must be configure, load, pause or clear")

    def mask(self, project_id):
        with self.lock:
            directory = self._directory(project_id)
            self._recover(directory)
            if project_id not in self._masks:
                self._masks[project_id] = np.load(directory / "mask.npy", mmap_mode="r+", allow_pickle=False)
            return self._masks[project_id]

    def _new_project(self, array, geometry, source, name, extra=None, initial_mask=None, label_snapshot_source=None):
        project_id = uuid.uuid4().hex
        directory = self.projects_dir / (".import-" + project_id)
        directory.mkdir()
        try:
            _copy_array(directory / "volume.npy", array)
            if initial_mask is None:
                mask = np.lib.format.open_memmap(directory / "mask.npy", mode="w+", dtype=np.uint16, shape=array.shape)
                mask[:] = 0
                _close(mask)
            else:
                _copy_array(directory / "mask.npy", _mask_array(initial_mask, array.shape), np.uint16)
            now = _now()
            meta = {"id": project_id, "name": _text(name, "Project name"), "shape": list(array.shape), **geometry,
                    "source": str(source), "dtype": str(array.dtype), "labels": [_label(1)], "picks": [], "measurements": [],
                    "notes": "", "history": [{"description": "Imported volume", "time": now}], "revision": 1,
                    "stats": _stats(array), "created": now, "updated": now, "_undo": [], "_redo": []}
            if extra:
                meta.update(extra)
            meta["labels"] = _validate_labels(meta["labels"])
            meta["picks"] = _validate_picks(meta["picks"], meta["labels"], meta["shape"])
            meta["measurements"] = _validate_measurements(meta["measurements"], meta["shape"])
            if initial_mask is not None and not _ids(initial_mask) <= {label["id"] for label in meta["labels"]}:
                raise ValueError("Project mask refers to missing labels")
            _json_write(directory / "project.json", meta)
            (directory / "snapshots").mkdir()
            if label_snapshot_source is not None:
                os.replace(label_snapshot_source, directory / "label-snapshots")
            os.replace(directory, self.projects_dir / project_id)
            return self._public(meta)
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            raise

    def import_volume(self, path, name=None, voxel_size=None, *, source_description=None):
        with self.lock:
            path = self._source_path(path)
            if path.suffix.lower() == ".pickasso":
                return self._import_project(path, name, voxel_size, source_description)
            with _read_image(path) as (array, geometry):
                if voxel_size is not None:
                    geometry["voxel_size"] = _triplet(voxel_size, "Voxel size", True)
                    geometry["geometry_assumed"] = False
                return self._new_project(array, geometry, source_description or path, name or path.stem)

    @staticmethod
    def _source_path(path):
        if not isinstance(path, (str, Path)) or not str(path).strip():
            raise ValueError("Provide a source file path")
        text = str(path).strip().strip('"')
        if os.name != "nt" and re.match(r"^[A-Za-z]:[\\/]", text):
            text = "/mnt/" + text[0].lower() + "/" + text[3:].replace("\\", "/")
        if os.name == "nt" and re.match(r"^/mnt/[a-zA-Z]/", text):
            text = text[5].upper() + ":\\" + text[7:].replace("/", "\\")
        result = Path(text).expanduser().resolve()
        if not result.is_file():
            raise ValueError(f"Source file not found: {result}")
        return result

    def demo(self):
        with self.lock:
            z, y, x = np.mgrid[:48, :160, :192]
            rng = np.random.default_rng(19)
            data = rng.normal(145, 11, z.shape).astype(np.float32)
            mask = np.zeros(z.shape, np.uint16)
            objects = [(52, 62, 21, 31, 1), (129, 99, 28, 26, 2), (132, 43, 16, 16, 3)]
            picks = []
            for cx, cy, cz, radius, label_id in objects:
                radius_field = np.sqrt(((x - cx) / radius) ** 2 + ((y - cy) / (radius * .82)) ** 2 + ((z - cz) / (radius * .55)) ** 2)
                shell = (radius_field > .85) & (radius_field < 1.04)
                mask[shell] = label_id
                data -= (52 * np.exp(-((radius_field - .95) / .065) ** 2)).astype(np.float32)
                data -= (radius_field < .84) * 8
                for angle in np.linspace(0, 2 * np.pi, 8, endpoint=False):
                    picks.append({"id": uuid.uuid4().hex, "x": cx + .94 * radius * math.cos(angle), "y": cy + .94 * radius * .82 * math.sin(angle), "z": float(cz), "class_id": label_id, "score": 1.0})
            for _ in range(60):
                cx, cy, cz = rng.uniform([5, 5, 2], [187, 155, 46])
                data -= (28 * np.exp(-((x-cx)**2+(y-cy)**2+(z-cz)**2)/7)).astype(np.float32)
            labels = [_label(1, "Shell A"), _label(2, "Shell B"), _label(3, "Shell C")]
            geometry = {"voxel_size": [2.0, 2.0, 3.0], "origin": [0.0, 0.0, 0.0], "geometry_assumed": False}
            return self._new_project(data, geometry, "synthetic://pickasso-phantom-v1", "Synthetic microscopy phantom", {"synthetic": True, "labels": labels, "picks": picks, "notes": "Deterministic synthetic image for exploring Pickasso. These are simulated structures, not experimental results."}, mask)

    def _snapshot(self, project_id, meta, kind="metadata", axis=None, index=None):
        directory = self._directory(project_id) / "snapshots"
        directory.mkdir(exist_ok=True)
        sid = uuid.uuid4().hex
        target = directory / sid
        target.mkdir()
        try:
            _json_write(target / "metadata.json", {key: value for key, value in meta.items() if key not in ("_undo", "_redo")})
            _json_write(target / "info.json", {"kind": kind, "axis": axis, "index": index})
            if kind == "mask":
                self.mask(project_id).flush()
                shutil.copyfile(self._directory(project_id) / "mask.npy", target / "data.npy")
            elif kind == "patch":
                np.save(target / "data.npy", np.array(_plane(self.mask(project_id), axis, index)), allow_pickle=False)
            return sid
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise

    def _transaction(self, project_id, meta, kind="metadata", array=None, axis=None, index=None):
        directory = self._directory(project_id)
        pending = directory / (".pending-" + uuid.uuid4().hex)
        pending.mkdir()
        try:
            _json_write(pending / "metadata.json", meta)
            _json_write(pending / "info.json", {"kind": kind, "axis": axis, "index": index})
            if kind == "mask":
                _copy_array(pending / "data.npy", array, np.uint16)
            elif kind == "patch":
                np.save(pending / "data.npy", np.asarray(array, dtype=np.uint16), allow_pickle=False)
            os.replace(pending, directory / ".transaction")
            self._recover(directory)
            self._collect_snapshots(project_id, meta)
        finally:
            shutil.rmtree(pending, ignore_errors=True)

    def _recover(self, directory):
        pending = directory / ".transaction"
        if not pending.is_dir():
            return
        info = json.loads((pending / "info.json").read_text(encoding="utf-8"))
        kind = info["kind"]
        if kind == "mask" and (pending / "data.npy").exists():
            _close(self._masks.pop(directory.name, None))
            os.replace(pending / "data.npy", directory / "mask.npy")
        elif kind == "patch":
            mask = self._masks.get(directory.name)
            own_handle = mask is None
            if own_handle:
                mask = np.load(directory / "mask.npy", mmap_mode="r+", allow_pickle=False)
            try:
                _plane(mask, info["axis"], info["index"])[...] = np.load(pending / "data.npy", allow_pickle=False)
                mask.flush()
            finally:
                if own_handle:
                    _close(mask)
        # Atomic JSON is the transaction's commit point. Re-applying a patch
        # after interruption is safe and repairs a partially written plane.
        if (pending / "metadata.json").exists():
            os.replace(pending / "metadata.json", directory / "project.json")
        shutil.rmtree(pending)

    def _collect_snapshots(self, project_id, meta):
        directory = self._directory(project_id) / "snapshots"
        retained = set(meta.get("_undo", []) + meta.get("_redo", []))
        for path in directory.iterdir():
            if path.name not in retained:
                shutil.rmtree(path, ignore_errors=True)

    def _advance(self, old, new, description, undo, redo):
        result = copy.deepcopy(new)
        result["revision"] = old["revision"] + 1
        result["updated"] = _now()
        result["history"] = (old.get("history", []) + [{"description": str(description)[:300], "time": result["updated"]}])[-100:]
        result["_undo"] = undo[-MAX_HISTORY:]
        result["_redo"] = redo[-MAX_HISTORY:]
        return result

    def _bound_snapshots(self, project_id, meta):
        root = self._directory(project_id) / "snapshots"
        for key in ("_undo", "_redo"):
            total, keep = 0, []
            for sid in reversed(meta[key]):
                size = sum(p.stat().st_size for p in (root / sid).iterdir() if p.is_file())
                # Always retain the latest operation, including very large masks.
                if keep and total + size > MAX_HISTORY_BYTES:
                    break
                keep.append(sid)
                total += size
            meta[key] = list(reversed(keep))

    def update(self, project_id, data):
        with self.lock:
            if not isinstance(data, dict) or not data or set(data) - {"name", "notes", "voxel_size", "labels", "picks", "measurements"}:
                raise ValueError("Update accepts name, notes, voxel_size, labels, picks and measurements")
            meta = self._meta(project_id)
            new = copy.deepcopy(meta)
            if "name" in data:
                new["name"] = _text(data["name"], "Project name")
            if "notes" in data:
                new["notes"] = _text(data["notes"], "Notes", 20000, empty=True)
            if "voxel_size" in data:
                new["voxel_size"] = _triplet(data["voxel_size"], "Voxel size", True)
                new["geometry_assumed"] = False
            if "labels" in data:
                incoming = copy.deepcopy(data["labels"])
                if isinstance(incoming, list):
                    previous = {label["id"]: label for label in meta["labels"]}
                    for item in incoming:
                        if not isinstance(item, dict):
                            continue
                        old = previous.get(item.get("id"))
                        if old and "visible" in item and item["visible"] != old["visible"]:
                            for key in ("visible2d", "visible3d"):
                                if key not in item or item[key] == old[key]:
                                    item[key] = item["visible"]
                new["labels"] = _validate_labels(incoming)
                removed = {label["id"] for label in meta["labels"]} - {label["id"] for label in new["labels"]}
                if removed and removed & _ids(self.mask(project_id)):
                    raise ValueError("Clear a label's segmented voxels before deleting it")
            new["picks"] = _validate_picks(data.get("picks", new["picks"]), new["labels"], new["shape"])
            if "measurements" in data:
                new["measurements"] = _validate_measurements(data["measurements"], new["shape"])
            if new == meta:
                return self._public(meta)
            sid = self._snapshot(project_id, meta)
            new = self._advance(meta, new, "Updated " + ", ".join(data), meta["_undo"] + [sid], [])
            self._bound_snapshots(project_id, new)
            self._transaction(project_id, new)
            return self._public(new)

    def commit_mask(self, project_id, new_mask, description):
        with self.lock:
            meta = self._meta(project_id)
            array = _mask_array(new_mask, meta["shape"])
            if not _ids(array) <= {label["id"] for label in meta["labels"]}:
                raise ValueError("Mask refers to an unknown label; import a mask to create its labels")
            return self._commit_change(project_id, meta, meta, "mask", array, description)

    def commit_materials(self, project_id, new_mask, new_labels, description, *, new_picks=None):
        """Commit one atomic mask/material edit, preserving locked materials."""
        with self.lock:
            old = self._meta(project_id)
            new = copy.deepcopy(old)
            new["labels"] = _validate_labels(new_labels)
            array = _mask_array(new_mask, old["shape"])
            definitions = {label["id"]: label for label in new["labels"]}
            if not _ids(array) <= definitions.keys():
                raise ValueError("Mask refers to an unknown material")
            current = self.mask(project_id)
            locked = [label for label in old["labels"] if label["locked"]]
            for label in locked:
                if definitions.get(label["id"]) != label:
                    raise ValueError("This operation would change a locked material. Unlock it first.")
            locked_ids = [label["id"] for label in locked]
            changed = False
            for z in range(array.shape[0]):
                if locked_ids:
                    protected = np.isin(current[z], locked_ids) | np.isin(array[z], locked_ids)
                    if np.any(current[z][protected] != array[z][protected]):
                        raise ValueError("This operation would change a locked material. Unlock it first.")
                changed = changed or not np.array_equal(current[z], array[z])
            new["picks"] = _validate_picks(old["picks"] if new_picks is None else new_picks, new["labels"], new["shape"])
            if not changed and new == old:
                return self._public(old)
            return self._commit_change(project_id, old, new, "mask" if changed else "metadata", array if changed else None, description)

    @contextmanager
    def _material_copy(self, project_id):
        """Operation-owned mapped working copy, bounded to one copied Z plane."""
        with tempfile.TemporaryDirectory(prefix=".materials-", dir=self.root) as folder:
            path = Path(folder) / "mask.npy"
            _copy_array(path, self.mask(project_id), np.uint16)
            target = np.load(path, mmap_mode="r+", allow_pickle=False)
            try:
                yield target
            finally:
                _close(target)

    def merge_materials(self, project_id, source_ids, target_id):
        with self.lock:
            meta = self._meta(project_id)
            target_id = _integer(target_id, "Target material", 1)
            if not isinstance(source_ids, list) or not source_ids:
                raise ValueError("Choose at least one source material")
            sources = {_integer(value, "Source material", 1) for value in source_ids} - {target_id}
            if not sources:
                raise ValueError("Choose a source material different from the target")
            definitions = {label["id"]: label for label in meta["labels"]}
            if not sources | {target_id} <= definitions.keys():
                raise ValueError("Choose existing source and target materials")
            if any(definitions[number]["locked"] for number in sources | {target_id}):
                raise ValueError("Unlock the source and target materials before merging")
            labels = [label for label in meta["labels"] if label["id"] not in sources]
            picks = copy.deepcopy(meta["picks"])
            for pick in picks:
                if pick["class_id"] in sources:
                    pick["class_id"] = target_id
            with self._material_copy(project_id) as target:
                for z in range(target.shape[0]):
                    target[z][np.isin(target[z], list(sources))] = target_id
                return self.commit_materials(project_id, target, labels,
                    f"Merged {len(sources)} material(s) into {definitions[target_id]['name']}", new_picks=picks)

    def clear_material(self, project_id, label_id, scope="volume", axis="z", index=None, first=None, last=None):
        with self.lock:
            meta = self._meta(project_id)
            label_id = _integer(label_id, "Material", 1)
            label = next((label for label in meta["labels"] if label["id"] == label_id), None)
            if label is None:
                raise ValueError("Choose an existing material")
            if label["locked"]:
                raise ValueError("Unlock the material before clearing it")
            if scope not in ("slice", "range", "volume"):
                raise ValueError("Scope must be slice, range or volume")
            if axis not in ("x", "y", "z"):
                raise ValueError("Axis must be x, y or z")
            dim = {"z": 0, "y": 1, "x": 2}[axis]
            size = meta["shape"][dim]
            if scope == "slice":
                index = _integer(index, "Slice index", 0, size - 1)
                result = np.array(_plane(self.mask(project_id), axis, index), copy=True)
                result[result == label_id] = 0
                return self.commit_patch(project_id, axis, index, result, f"Cleared {label['name']} · {axis.upper()} {index + 1}")
            if scope == "range":
                first = _integer(first, "First slice", 0, size - 1)
                last = _integer(last, "Last slice", first, size - 1)
            else:
                first, last = 0, size - 1
            with self._material_copy(project_id) as target:
                for z in range(target.shape[0]):
                    selection = [slice(None), slice(None)]
                    if axis == "z":
                        if not first <= z <= last:
                            continue
                    else:
                        selection[0 if axis == "y" else 1] = slice(first, last + 1)
                    chunk = target[z][tuple(selection)]
                    chunk[chunk == label_id] = 0
                return self.commit_materials(project_id, target, meta["labels"], f"Cleared {label['name']} · {scope}")

    def locate_material(self, project_id, label_id):
        with self.lock:
            meta = self._meta(project_id)
            label_id = _integer(label_id, "Material", 1)
            if label_id not in {label["id"] for label in meta["labels"]}:
                raise ValueError("Choose an existing material")
            mask = self.mask(project_id)
            count, total = 0, np.zeros(3, np.float64)
            low, high = np.asarray(mask.shape[::-1], np.int64), np.zeros(3, np.int64)
            for z in range(mask.shape[0]):
                yy, xx = np.nonzero(mask[z] == label_id)
                number = len(xx)
                if not number:
                    continue
                count += number
                total += (xx.sum(dtype=np.float64), yy.sum(dtype=np.float64), z * number)
                low = np.minimum(low, [xx.min(), yy.min(), z])
                high = np.maximum(high, [xx.max() + 1, yy.max() + 1, z + 1])
            if not count:
                return {"label_id": label_id, "count": 0, "bounds": None, "centroid": None, "position": None}
            centroid = total / count
            best, position = math.inf, None
            for z in range(int(low[2]), int(high[2])):
                if (z - centroid[2]) ** 2 > best:
                    continue
                yy, xx = np.nonzero(mask[z] == label_id)
                if not len(xx):
                    continue
                distance = (xx - centroid[0]) ** 2 + (yy - centroid[1]) ** 2 + (z - centroid[2]) ** 2
                nearest = int(np.argmin(distance))
                if distance[nearest] < best:
                    best = float(distance[nearest])
                    position = [int(xx[nearest]), int(yy[nearest]), z]
            return {"label_id": label_id, "count": count, "bounds": {"min": low.tolist(), "max": high.tolist()},
                    "centroid": centroid.tolist(), "position": position}

    def _label_snapshot_directory(self, project_id, snapshot_id):
        if not isinstance(snapshot_id, str) or not re.fullmatch(r"[a-f0-9]{32}", snapshot_id):
            raise ValueError("Invalid label snapshot ID")
        path = self._directory(project_id) / "label-snapshots" / snapshot_id
        if not (path / "snapshot.json").is_file():
            raise KeyError("Label snapshot not found")
        return path

    def save_label_snapshot(self, project_id, name):
        with self.lock:
            meta = self._meta(project_id)
            name = _text(name, "Snapshot name")
            identity = uuid.uuid4().hex
            root = self._directory(project_id) / "label-snapshots"
            root.mkdir(exist_ok=True)
            pending = root / (".saving-" + identity)
            pending.mkdir()
            descriptor = {"id": identity, "name": name, "created": _now(), "source_revision": meta["revision"],
                          **{key: copy.deepcopy(meta[key]) for key in ("labels", "shape", "voxel_size", "origin", "geometry_assumed")}}
            try:
                _copy_array(pending / "mask.npy", self.mask(project_id), np.uint16)
                frozen = {key: copy.deepcopy(value) for key, value in meta.items() if not key.startswith("_")}
                _json_write(pending / "metadata.json", frozen)
                _json_write(pending / "snapshot.json", descriptor)
                os.replace(pending, root / identity)
                return descriptor
            finally:
                shutil.rmtree(pending, ignore_errors=True)

    def label_snapshots(self, project_id):
        with self.lock:
            root = self._directory(project_id) / "label-snapshots"
            items = [self.label_snapshot(project_id, path.name) for path in root.glob("*")
                     if re.fullmatch(r"[a-f0-9]{32}", path.name) and (path / "snapshot.json").is_file()]
            return sorted(items, key=lambda item: (item["created"], item["id"]), reverse=True)

    def label_snapshot(self, project_id, snapshot_id):
        with self.lock:
            path = self._label_snapshot_directory(project_id, snapshot_id)
            descriptor = json.loads((path / "snapshot.json").read_text(encoding="utf-8"))
            descriptor["labels"] = _validate_labels(descriptor["labels"])
            return descriptor

    def snapshot_mask(self, project_id, snapshot_id):
        """Return a NEW read-only mapping; caller closes it after using the lock."""
        with self.lock:
            path = self._label_snapshot_directory(project_id, snapshot_id)
            array = np.load(path / "mask.npy", mmap_mode="r", allow_pickle=False)
            if tuple(array.shape) != tuple(self._meta(project_id)["shape"]) or array.dtype != np.dtype(np.uint16):
                _close(array)
                raise ValueError("Label snapshot must be a uint16 volume matching its source")
            return array

    def display_mask(self, project_id, snapshot_id=None):
        """New read-only display mapping, owned and closed by the caller."""
        with self.lock:
            if snapshot_id is not None:
                return self.snapshot_mask(project_id, snapshot_id)
            self._meta(project_id)
            return np.load(self._directory(project_id) / "mask.npy", mmap_mode="r", allow_pickle=False)

    def restore_label_snapshot(self, project_id, snapshot_id):
        with self.lock:
            snapshot = self.label_snapshot(project_id, snapshot_id)
            meta = self._meta(project_id)
            classes = {label["id"] for label in snapshot["labels"]} | {0}
            if any(pick["class_id"] not in classes for pick in meta["picks"]):
                raise ValueError("Current picks use materials absent from this snapshot. Reclassify those picks before restoring.")
            array = self.snapshot_mask(project_id, snapshot_id)
            try:
                return self.commit_materials(project_id, array, snapshot["labels"], f"Restored label snapshot: {snapshot['name']}")
            finally:
                _close(array)

    def remove_label_snapshot(self, project_id, snapshot_id):
        with self.lock:
            path = self._label_snapshot_directory(project_id, snapshot_id)
            deleted = path.with_name(".deleting-" + snapshot_id)
            os.replace(path, deleted)
            shutil.rmtree(deleted)
            return {"ok": True}

    def commit_patch(self, project_id, axis, index, new_plane, description):
        with self.lock:
            meta = self._meta(project_id)
            target = _plane(self.mask(project_id), axis, index)
            array = _mask_array(np.asanyarray(new_plane)[None], (1, *target.shape))[0]
            if not set(int(i) for i in np.unique(array)) <= ({0} | {label["id"] for label in meta["labels"]}):
                raise ValueError("Patch refers to an unknown label")
            if np.array_equal(array, target):
                return self._public(meta)
            return self._commit_change(project_id, meta, meta, "patch", array, description, axis, index)

    def _commit_change(self, project_id, old, new, kind, array, description, axis=None, index=None):
        sid = self._snapshot(project_id, old, kind, axis, index)
        new = self._advance(old, new, description, old["_undo"] + [sid], [])
        self._bound_snapshots(project_id, new)
        self._transaction(project_id, new, kind, array, axis, index)
        return self._public(new)

    def _travel(self, project_id, direction):
        with self.lock:
            meta = self._meta(project_id)
            source, destination = ("_undo", "_redo") if direction == "Undo" else ("_redo", "_undo")
            if not meta[source]:
                raise ValueError(f"Nothing to {direction.lower()}")
            sid = meta[source][-1]
            snapshot = self._directory(project_id) / "snapshots" / sid
            restored = json.loads((snapshot / "metadata.json").read_text(encoding="utf-8"))
            info = json.loads((snapshot / "info.json").read_text(encoding="utf-8"))
            current = self._snapshot(project_id, meta, **info)
            stacks = {source: meta[source][:-1], destination: meta[destination] + [current]}
            new = self._advance(meta, restored, direction, stacks["_undo"], stacks["_redo"])
            self._bound_snapshots(project_id, new)
            array = np.load(snapshot / "data.npy", mmap_mode="r", allow_pickle=False) if info["kind"] != "metadata" else None
            try:
                self._transaction(project_id, new, array=array, **info)
            finally:
                _close(array)
            # Windows cannot unlink a memory-mapped snapshot until its reader
            # closes. Repeat collection now to avoid retaining obsolete masks.
            self._collect_snapshots(project_id, new)
            return self._public(new)

    def undo(self, project_id):
        return self._travel(project_id, "Undo")

    def redo(self, project_id):
        return self._travel(project_id, "Redo")

    def import_mask(self, project_id, path):
        with self.lock:
            path = self._source_path(path)
            meta = self._meta(project_id)
            with _read_image(path) as (array, geometry):
                _mask_array(array, meta["shape"])
                locked_ids = [label["id"] for label in meta["labels"] if label["locked"]]
                if locked_ids:
                    current = self.mask(project_id)
                    for z in range(array.shape[0]):
                        protected = np.isin(current[z], locked_ids) | np.isin(array[z], locked_ids)
                        if np.any(current[z][protected] != array[z][protected]):
                            raise ValueError("Mask import would change a locked class. Unlock it before replacing this label volume.")
                if path.suffix.lower() in (".mrc", ".rec", ".map", ".mrcs") and not geometry["geometry_assumed"]:
                    if not np.allclose(geometry["voxel_size"], meta["voxel_size"], rtol=1e-5, atol=1e-5) or not np.allclose(geometry["origin"], meta["origin"], rtol=1e-5, atol=1e-5):
                        raise ValueError("Mask MRC spacing/origin differs from the source volume")
                new = copy.deepcopy(meta)
                known = {label["id"] for label in new["labels"]}
                missing = sorted(_ids(array) - known)
                new["labels"] = _validate_labels(new["labels"] + [_label(number) for number in missing])
                return self._commit_change(project_id, meta, new, "mask", array, f"Imported mask: {path.name}")

    def export(self, project_id, format, options=None):
        with self.lock:
            options = options or {}
            if not isinstance(options, dict):
                raise ValueError("Export options must be an object")
            meta = self.project(project_id)
            snapshot_id = options.get("snapshot_id")
            mask_path = self._directory(project_id) / "mask.npy"
            if snapshot_id is not None:
                if format in ("csv", "star"):
                    raise ValueError("Label snapshots export labels or metadata. Choose working data to export current picks.")
                snapshot_path = self._label_snapshot_directory(project_id, snapshot_id)
                descriptor = self.label_snapshot(project_id, snapshot_id)
                meta = json.loads((snapshot_path / "metadata.json").read_text(encoding="utf-8"))
                meta.update(name=descriptor["name"], label_snapshot=descriptor, can_undo=False, can_redo=False)
                meta["labels"] = _validate_labels(meta["labels"])
                mask_path = snapshot_path / "mask.npy"
            suffixes = {"mrc": ".mrc", "tiff": ".tif", "npy": ".npy", "csv": ".csv", "star": ".star", "json": ".json", "project": ".pickasso"}
            if format not in suffixes:
                raise ValueError("Unsupported export format")
            stem = re.sub(r"[^a-zA-Z0-9_.-]+", "-", meta["name"]).strip(".-")[:70] or "pickasso"
            target = self.exports_dir / (stem + "-" + uuid.uuid4().hex[:10] + suffixes[format])
            temporary = target.with_name("." + target.name + ".tmp")
            mask = self.snapshot_mask(project_id, snapshot_id) if snapshot_id is not None else self.mask(project_id)
            try:
                if format == "npy":
                    with temporary.open("wb") as stream:
                        np.save(stream, mask, allow_pickle=False)
                elif format == "tiff":
                    tifffile.imwrite(temporary, mask, photometric="minisblack", metadata={"axes": "ZYX", "PhysicalSizeX": meta["voxel_size"][0], "PhysicalSizeXUnit": "nm", "PhysicalSizeY": meta["voxel_size"][1], "PhysicalSizeYUnit": "nm", "PhysicalSizeZ": meta["voxel_size"][2], "PhysicalSizeZUnit": "nm"}, ome=True, bigtiff=mask.nbytes > 3_500_000_000)
                elif format == "mrc":
                    with mrcfile.new_mmap(temporary, shape=mask.shape, mrc_mode=6, overwrite=True) as output:
                        for z in range(mask.shape[0]):
                            output.data[z] = mask[z]
                        output.voxel_size = tuple(n * 10 for n in meta["voxel_size"])
                        output.header.origin = tuple(n * 10 for n in meta["origin"])
                        output.update_header_stats()
                elif format in ("csv", "star"):
                    labels = {item["id"]: item["name"] for item in meta["labels"]}
                    with temporary.open("w", newline="", encoding="utf-8") as stream:
                        if format == "csv":
                            writer = csv.writer(stream)
                            writer.writerow(["id", "x", "y", "z", "x_nm", "y_nm", "z_nm", "class_id", "class_name", "score"])
                            for pick in meta["picks"]:
                                xyz = [pick[key] for key in "xyz"]
                                physical = [o + c * v for o, c, v in zip(meta["origin"], xyz, meta["voxel_size"])]
                                writer.writerow([pick["id"], *xyz, *physical, pick["class_id"], labels.get(pick["class_id"], "Unclassified"), pick["score"]])
                        else:
                            base = _integer(options.get("coordinate_base", 0), "Coordinate base", 0, 1)
                            stream.write(f"# Pickasso: {base}-based XYZ voxel coordinates; spacing (nm) {meta['voxel_size']}\n# This is a coordinate table, not a RELION 5 tomography optimisation set.\ndata_particles\n\nloop_\n_rlnCoordinateX #1\n_rlnCoordinateY #2\n_rlnCoordinateZ #3\n_rlnClassNumber #4\n_rlnAutopickFigureOfMerit #5\n")
                            for pick in meta["picks"]:
                                stream.write(" ".join(format_number(pick[key] + base) for key in "xyz") + f" {pick['class_id']} {format_number(pick['score'])}\n")
                elif format == "json":
                    _json_write(temporary, meta)
                elif format == "project":
                    mask.flush()
                    snapshots = self.label_snapshots(project_id)
                    manifest = {"format": "pickasso", "version": 1}
                    if snapshots:
                        manifest["label_snapshots"] = [item["id"] for item in snapshots]
                    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
                        archive.writestr("manifest.json", json.dumps(manifest))
                        archive.writestr("metadata.json", json.dumps(meta, ensure_ascii=False, allow_nan=False))
                        archive.write(self._directory(project_id) / "volume.npy", "volume.npy")
                        archive.write(mask_path, "mask.npy")
                        for item in snapshots:
                            folder = self._label_snapshot_directory(project_id, item["id"])
                            for filename in ("snapshot.json", "metadata.json", "mask.npy"):
                                archive.write(folder / filename, f"label-snapshots/{item['id']}/{filename}")
                os.replace(temporary, target)
                return target
            finally:
                if snapshot_id is not None:
                    _close(mask)
                temporary.unlink(missing_ok=True)

    def _import_project(self, path, name, voxel_size, source_description=None):
        temporary = self.projects_dir / (".archive-" + uuid.uuid4().hex)
        temporary.mkdir()
        volume = mask = None
        try:
            with zipfile.ZipFile(path) as archive:
                required = {"manifest.json", "metadata.json", "volume.npy", "mask.npy"}
                if len(archive.namelist()) != len(set(archive.namelist())):
                    raise ValueError("Project archive contains duplicate entries")
                if not required <= set(archive.namelist()):
                    raise ValueError("This is not a complete Pickasso project archive")
                if any(archive.getinfo(n).file_size > 10_000_000 for n in ("manifest.json", "metadata.json")):
                    raise ValueError("Project metadata is too large")
                manifest = json.loads(archive.read("manifest.json"))
                if manifest.get("format") != "pickasso" or manifest.get("version") != 1:
                    raise ValueError("Unsupported Pickasso archive version")
                snapshot_ids = manifest.get("label_snapshots", [])
                if not isinstance(snapshot_ids, list) or any(not isinstance(identity, str) or not re.fullmatch(r"[a-f0-9]{32}", identity) for identity in snapshot_ids) or len(snapshot_ids) != len(set(snapshot_ids)):
                    raise ValueError("Invalid label snapshot manifest")
                snapshot_members = [f"label-snapshots/{identity}/{filename}" for identity in snapshot_ids
                                    for filename in ("snapshot.json", "metadata.json", "mask.npy")]
                if not set(snapshot_members) <= set(archive.namelist()):
                    raise ValueError("Project archive is missing a label snapshot file")
                if any(archive.getinfo(member).file_size > 10_000_000 for member in snapshot_members if member.endswith(".json")):
                    raise ValueError("Snapshot metadata is too large")
                meta = json.loads(archive.read("metadata.json"))
                required_space = (2 * sum(archive.getinfo(n).file_size for n in ("volume.npy", "mask.npy"))
                                  + sum(archive.getinfo(n).file_size for n in snapshot_members))
                if required_space > shutil.disk_usage(self.root).free:
                    raise ValueError("Not enough disk space to import this project")
                for member in ("volume.npy", "mask.npy", *snapshot_members):
                    (temporary / member).parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(member) as source, (temporary / member).open("wb") as target:
                        shutil.copyfileobj(source, target, 1024 * 1024)
            volume = np.load(temporary / "volume.npy", mmap_mode="r", allow_pickle=False)
            mask = np.load(temporary / "mask.npy", mmap_mode="r", allow_pickle=False)
            if volume.ndim != 3 or volume.dtype.kind not in "biuf" or not all(n > 0 for n in volume.shape):
                raise ValueError("Archive volume must contain a nonempty 3D numeric image")
            _mask_array(mask, volume.shape)
            for identity in snapshot_ids:
                self._validate_imported_label_snapshot(temporary / "label-snapshots" / identity, volume.shape)
            geometry = {"voxel_size": _triplet(voxel_size or meta.get("voxel_size"), "Voxel size", True), "origin": _triplet(meta.get("origin", [0, 0, 0]), "Origin"), "geometry_assumed": False}
            extra = {"labels": _validate_labels(meta.get("labels")), "picks": meta.get("picks", []), "measurements": meta.get("measurements", []), "notes": _text(meta.get("notes", ""), "Notes", 20000, empty=True), "synthetic": bool(meta.get("synthetic", False)), "imported_from": str(path), "original_source": meta.get("original_source", meta.get("source", ""))}
            return self._new_project(volume, geometry, source_description or path, name or meta.get("name", path.stem), extra, mask,
                                     temporary / "label-snapshots" if snapshot_ids else None)
        except (zipfile.BadZipFile, KeyError, json.JSONDecodeError) as exc:
            raise ValueError(f"Invalid Pickasso project archive: {exc}") from exc
        finally:
            _close(volume)
            _close(mask)
            shutil.rmtree(temporary, ignore_errors=True)

    @staticmethod
    def _validate_imported_label_snapshot(directory, shape):
        descriptor = json.loads((directory / "snapshot.json").read_text(encoding="utf-8"))
        meta = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
        if not isinstance(descriptor, dict) or not isinstance(meta, dict) or descriptor.get("id") != directory.name:
            raise ValueError("Invalid label snapshot metadata")
        _text(descriptor.get("name"), "Snapshot name")
        _text(descriptor.get("created"), "Snapshot creation time", 80)
        _integer(descriptor.get("source_revision"), "Snapshot source revision", 1, 2**63 - 1)
        labels = _validate_labels(descriptor.get("labels"))
        if labels != _validate_labels(meta.get("labels")):
            raise ValueError("Snapshot material definitions disagree")
        for record in (descriptor, meta):
            if record.get("shape") != list(shape):
                raise ValueError("Snapshot shape differs from its source image")
            _triplet(record.get("voxel_size"), "Snapshot voxel size", True)
            _triplet(record.get("origin"), "Snapshot origin")
        if any(descriptor[key] != meta[key] for key in ("voxel_size", "origin")):
            raise ValueError("Snapshot geometry metadata disagrees")
        _validate_picks(meta.get("picks", []), labels, shape)
        _validate_measurements(meta.get("measurements", []), shape)
        array = np.load(directory / "mask.npy", mmap_mode="r", allow_pickle=False)
        try:
            if array.dtype != np.dtype(np.uint16):
                raise ValueError("Snapshot labels must be uint16")
            _mask_array(array, shape)
            if not _ids(array) <= {label["id"] for label in labels}:
                raise ValueError("Snapshot mask refers to an unknown material")
        finally:
            _close(array)

    def remove(self, project_id):
        with self.lock:
            directory = self._directory(project_id)
            self._source_cache.remove(project_id)
            _close(self._volumes.pop(project_id, None))
            _close(self._masks.pop(project_id, None))
            shutil.rmtree(directory)
            if (self.root / "source-cache.json").exists():
                _json_write(self.root / "source-cache.json", self._source_cache.settings())

    def close(self):
        # A cooperative task may need this lock for its final cancellation check
        # or atomic commit. Join workers before taking the lock, never inside it.
        tasks = getattr(self, "tasks", None)
        if tasks is not None:
            tasks.close()
        with self.lock:
            self._source_cache.close()
            for array in [*self._volumes.values(), *self._masks.values()]:
                _close(array)
            self._volumes.clear()
            self._masks.clear()


def format_number(value):
    return format(float(value), ".9g")
