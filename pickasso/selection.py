"""Independent, reversible voxel selections stored as immutable uint8 planes.

An atomic manifest publishes completed selections. Unchanged planes are shared
between history states, keeping ordinary painting independent of volume size.
Only explicit assignment changes the project's annotation volume.
"""
from __future__ import annotations

import copy
import io
import json
import os
from pathlib import Path
import threading
import uuid
from contextlib import contextmanager

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage as ndi

from . import processing as p

HISTORY_LIMIT = 8
HISTORY_BYTES = 4 * 1024**3


def _check(task):
    if task is not None:
        task.check_cancel()


def _progress(task, fraction, message):
    if task is not None:
        task.progress(fraction, message)


def _write_json(path, value):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _domain(shape, data):
    axis, dimension, index = p._selection(shape, data)
    scope = data.get("scope", "slice")
    if scope not in {"slice", "slices", "volume"}:
        raise ValueError("Selection scope must be slice, slices, or volume")
    first = index if scope == "slice" else p._integer(data.get("first", 0), "first slice", 0, shape[dimension] - 1)
    last = index if scope == "slice" else p._integer(data.get("last", shape[dimension] - 1), "last slice", 0, shape[dimension] - 1)
    if last < first:
        raise ValueError("Last slice must not precede first slice")
    region = [slice(None)] * 3
    region[dimension] = slice(first, last + 1)
    return {"axis": axis, "dimension": dimension, "index": index, "scope": scope,
            "first": first, "last": last, "region": tuple(region)}


def _structure(dimensions, data):
    value = p._integer(data.get("connectivity", 4 if dimensions == 2 else 6), "connectivity")
    mapping = {2: {4: 1, 8: 2}, 3: {6: 1, 18: 2, 26: 3}}
    if value not in mapping[dimensions]:
        raise ValueError("Connectivity must be 4/8 in 2D or 6/18/26 in 3D")
    return ndi.generate_binary_structure(dimensions, mapping[dimensions][value])


class _Planes:
    def __init__(self, folder, shape, state):
        self.folder, self.shape, self.state = folder, tuple(shape), state

    def z(self, index, stride=1):
        name = self.state["planes"].get(str(index))
        if not name:
            return np.zeros(tuple((n + stride - 1) // stride for n in self.shape[1:]), dtype=np.uint8)
        value = np.load(self.folder / "planes" / name, mmap_mode="r", allow_pickle=False)
        try:
            return np.array(value[::stride, ::stride], copy=True)
        finally:
            value._mmap.close()

    def plane(self, axis, index, stride=1):
        if axis == "z":
            return self.z(index, stride)
        width = self.shape[2] if axis == "y" else self.shape[1]
        output = np.zeros(((self.shape[0] + stride - 1) // stride, (width + stride - 1) // stride), np.uint8)
        for row, z in enumerate(range(0, self.shape[0], stride)):
            name = self.state["planes"].get(str(z))
            if name:
                value = np.load(self.folder / "planes" / name, mmap_mode="r", allow_pickle=False)
                try:
                    output[row] = value[index, ::stride] if axis == "y" else value[::stride, index]
                finally:
                    value._mmap.close()
        return output

    def volume(self, scratch, task=None):
        output = scratch.array(self.shape, np.uint8)
        for z in range(self.shape[0]):
            _check(task)
            output[z] = self.z(z)
        return output


class SelectionStore:
    def __init__(self, workspace):
        self.workspace = workspace
        self.lock = threading.RLock()
        self.leases = {}

    def _folder(self, project_id):
        # Workspace validates the ID and ownership before callers reach here.
        folder = Path(self.workspace.root) / "projects" / project_id / "selection"
        folder.mkdir(exist_ok=True)
        (folder / "planes").mkdir(exist_ok=True)
        return folder

    @staticmethod
    def _empty():
        return {"planes": {}, "plane_stats": {}, "scope": "slice", "axis": "z", "index": 0, "first": 0, "last": 0}

    def _read(self, folder):
        path = folder / "selection.json"
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        return {"revision": 0, "state": self._empty(), "undo": [], "redo": []}

    @staticmethod
    def _summary(state):
        stats = state["plane_stats"]
        count = sum(item[0] for item in stats.values())
        if not count:
            return 0, None
        return int(count), [[min(v[1] for v in stats.values()), min(v[2] for v in stats.values()), min(map(int, stats))],
                            [max(v[3] for v in stats.values()), max(v[4] for v in stats.values()), max(map(int, stats))]]

    def _status(self, folder, project, record, axis, index):
        count, bounds = self._summary(record["state"])
        if axis == "z":
            in_plane = record["state"]["plane_stats"].get(str(index), [0])[0]
        else:
            in_plane = int(np.count_nonzero(_Planes(folder, project["shape"], record["state"]).plane(axis, index)))
        domain = {key: record["state"][key] for key in ("scope", "first", "last")}
        return {"revision": record["revision"], "selection_revision": record["revision"],
                "project_revision": project["revision"], "count": count, "bounds": bounds,
                "in_plane_count": int(in_plane), "axis": axis, "index": index,
                "selection_axis": record["state"]["axis"],
                "can_undo": bool(record["undo"]), "can_redo": bool(record["redo"]), **domain}

    def status(self, project_id, axis="z", index=None):
        with self.workspace.lock, self.lock:
            project = self.workspace.project(project_id)
            params = {"axis": axis}
            if index is not None:
                params["index"] = index
            axis, _, index = p._selection(project["shape"], params)
            folder = self._folder(project_id)
            return self._status(folder, project, self._read(folder), axis, index)

    def overlay(self, project_id, params):
        with self.workspace.lock, self.lock:
            project = self.workspace.project(project_id)
            axis, dimension, index = p._selection(project["shape"], params)
            shape = [size for i, size in enumerate(project["shape"]) if i != dimension]
            maximum = p._integer(params.get("max_size", 1536), "max_size", 1, 4096)
            stride = max(1, int(np.ceil(max(shape) / maximum)))
            folder = self._folder(project_id)
            selected = _Planes(folder, project["shape"], self._read(folder)["state"]).plane(axis, index, stride)
            rgba = np.zeros((*selected.shape, 4), dtype=np.uint8)
            rgba[selected != 0] = (255, 207, 64, 185)
            image = Image.fromarray(rgba)
            factor = min(1, maximum / max(shape))
            image = image.resize((max(1, round(shape[1] * factor)), max(1, round(shape[0] * factor))), Image.Resampling.NEAREST)
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            return buffer.getvalue()

    @contextmanager
    def _operation(self, project_id, data, task):
        token, source = uuid.uuid4().hex, None
        with p._Scratch(self.workspace) as scratch:
            try:
                with self.workspace.lock, self.lock:
                    _check(task)
                    project = self.workspace.project(project_id)
                    domain = _domain(project["shape"], data)
                    folder = self._folder(project_id)
                    record = self._read(folder)
                    self.leases[token] = (project_id, set(record["state"]["planes"].values()))
                    mask = self.workspace.mask(project_id)
                    if domain["scope"] == "slice":
                        labels = np.array(p.plane(mask, domain["axis"], domain["index"]), copy=True)
                    else:
                        _progress(task, None, "Capturing a consistent label snapshot")
                        labels = scratch.array(mask.shape, mask.dtype)
                        for start, stop in p._slabs(mask.shape):
                            _check(task)
                            labels[start:stop] = mask[start:stop]
                    original = self.workspace.volume(project_id)
                    source = np.load(original.filename, mmap_mode="r", allow_pickle=False)
                yield {"project": project, "domain": domain, "folder": folder, "record": record,
                       "selection": _Planes(folder, project["shape"], record["state"]),
                       "labels": labels, "source": source, "scratch": scratch, "task": task}
            finally:
                if source is not None:
                    source._mmap.close()
                with self.lock:
                    self.leases.pop(token, None)
                    if "folder" in locals():
                        self._collect(project_id, folder, self._read(folder))

    def _validate_live(self, context):
        project = self.workspace.project(context["project"]["id"])
        record = self._read(context["folder"])
        if project["revision"] != context["project"]["revision"]:
            raise ValueError("The project changed during this calculation. Refresh and try again.")
        if record["revision"] != context["record"]["revision"]:
            raise ValueError("The selection changed during this calculation. Refresh and try again.")
        return project, record

    def _collect(self, project_id, folder, record):
        retained = set()
        for state in [record["state"], *record["undo"], *record["redo"]]:
            retained.update(state["planes"].values())
        for identity, names in self.leases.values():
            if identity == project_id:
                retained.update(names)
        for path in (folder / "planes").glob("*.npy"):
            if path.name not in retained:
                path.unlink(missing_ok=True)

    def _publish(self, context, changes):
        """Stage changed immutable Z planes, then atomically publish one manifest."""
        state = copy.deepcopy(context["record"]["state"])
        staged = []
        changed = False
        for z, value in changes:
            _check(context["task"])
            value = np.asarray(value, dtype=np.uint8)
            value = (value != 0).astype(np.uint8)
            if np.array_equal(value, context["selection"].z(z)):
                continue
            changed = True
            if value.any():
                rows = np.flatnonzero(value.any(axis=1))
                columns = np.flatnonzero(value.any(axis=0))
                name = uuid.uuid4().hex + ".npy"
                path = context["scratch"].path / name
                np.save(path, value, allow_pickle=False)
                staged.append((path, context["folder"] / "planes" / name))
                state["planes"][str(z)] = name
                state["plane_stats"][str(z)] = [int(np.count_nonzero(value)), int(columns[0]), int(rows[0]), int(columns[-1]), int(rows[-1])]
            else:
                state["planes"].pop(str(z), None)
                state["plane_stats"].pop(str(z), None)
        domain = context["domain"]
        state.update({key: domain[key] for key in ("scope", "axis", "index", "first", "last")})
        with self.workspace.lock, self.lock:
            project, record = self._validate_live(context)
            _check(context["task"])
            if not changed:
                return self._status(context["folder"], project, record, domain["axis"], domain["index"])
            for path, destination in staged:
                os.replace(path, destination)
            undo = (record["undo"] + [record["state"]])[-HISTORY_LIMIT:]
            updated = {"revision": record["revision"] + 1, "state": state, "undo": undo, "redo": []}
            def used_bytes():
                names = set(state["planes"].values())
                for old in updated["undo"]:
                    names.update(old["planes"].values())
                return sum((context["folder"] / "planes" / name).stat().st_size for name in names)
            while updated["undo"] and used_bytes() > HISTORY_BYTES:
                updated["undo"].pop(0)
            _write_json(context["folder"] / "selection.json", updated)
            return self._status(context["folder"], project, updated, domain["axis"], domain["index"])

    @staticmethod
    def _combine(existing, candidate, mode):
        if mode == "replace":
            return candidate
        if mode == "add":
            return (existing != 0) | (candidate != 0)
        if mode == "subtract":
            return (existing != 0) & ~(candidate != 0)
        if mode == "intersect":
            return (existing != 0) & (candidate != 0)
        raise ValueError("Selection combination must be replace, add, subtract, or intersect")

    def _changed_planes(self, context, plane_values):
        """Map edits on any orthogonal axis back to immutable Z storage."""
        axis = context["domain"]["axis"]
        if axis == "z":
            yield from plane_values
            return
        if context["domain"]["scope"] == "slice":
            # An orthogonal stroke touches one row/column of each Z tile.
            # Keep only that edited plane and one tile in RAM; no dense
            # selection volume is needed for ordinary painting.
            index, value = next(iter(plane_values))
            for z in range(context["project"]["shape"][0]):
                _check(context["task"])
                output = context["selection"].z(z)
                if axis == "y":
                    output[index, :] = value[z]
                else:
                    output[:, index] = value[z]
                yield z, output
            return
        output = context["selection"].volume(context["scratch"], context["task"])
        for index, value in plane_values:
            p.plane(output, axis, index)[:] = value
        for z in range(output.shape[0]):
            yield z, output[z]

    def _travel(self, project_id, data):
        with self.workspace.lock, self.lock:
            project = self.workspace.project(project_id)
            axis, _, index = p._selection(project["shape"], data)
            folder = self._folder(project_id)
            record = self._read(folder)
            source, target = ("undo", "redo") if data["kind"] == "undo" else ("redo", "undo")
            if record[source]:
                record[target].append(record["state"])
                record["state"] = record[source].pop()
                record["revision"] += 1
                _write_json(folder / "selection.json", record)
                self._collect(project_id, folder, record)
            return self._status(folder, project, record, axis, index)

    @staticmethod
    def _seed(shape, data, domain, volume=False):
        u, v = p._points({"points": [data.get("point")]})[0]
        u, v = int(round(u)), int(round(v))
        if volume:
            xyz = {"z": (domain["index"], v, u), "y": (v, domain["index"], u), "x": (v, u, domain["index"])}[domain["axis"]]
            point = list(xyz)
            point[domain["dimension"]] -= domain["first"]
            point = tuple(point)
        else:
            point = (v, u)
        if any(value < 0 or value >= length for value, length in zip(point, shape)):
            raise ValueError("Seed point lies outside the operation scope")
        return point

    def _candidate(self, context, data, labels, source, existing, index=None, volume=False):
        kind = data.get("kind", "brush")
        if volume:
            return self._candidate_volume(context, data, labels, source, existing)
        allowed = ~p._locked(labels, context["project"])
        shape = labels.shape
        if kind in {"clear", "all", "invert"}:
            return np.zeros(shape, bool) if kind == "clear" else allowed if kind == "all" else (~(existing != 0) & allowed)
        if kind == "label":
            ids = data.get("label_ids", [data.get("label_id", 1)])
            if not isinstance(ids, list) or not ids:
                raise ValueError("Choose at least one label")
            known = {label["id"] for label in context["project"]["labels"]} | {0}
            ids = [p._integer(value, "label ID", 0, 65535) for value in ids]
            if not set(ids) <= known:
                raise ValueError("Selection refers to an unknown label")
            return np.isin(labels, ids)
        if kind == "threshold":
            low = p._number(data.get("low"), "threshold low")
            high = p._number(data.get("high"), "threshold high")
            if high < low:
                raise ValueError("Threshold high must not be less than low")
            return np.isfinite(source) & (source >= np.float64(low)) & (source <= np.float64(high)) & allowed
        if kind in {"component", "grow"}:
            point = self._seed(shape, data, context["domain"], volume)
            if kind == "component":
                label = int(labels[point])
                if label == 0:
                    if context["domain"]["scope"] == "slices" and index != context["domain"]["index"]:
                        return np.zeros(shape, bool)
                    raise ValueError("Click a labeled segment to select it")
                eligible = labels == label
            else:
                if not allowed[point]:
                    raise ValueError("The grow seed belongs to a locked label")
                seed = float(source[point])
                if not np.isfinite(seed):
                    raise ValueError("Grow seed intensity must be finite")
                tolerance = p._number(data.get("tolerance", 0.1), "grow tolerance", 0)
                low = p._number(data.get("low", seed - tolerance), "grow minimum")
                high = p._number(data.get("high", seed + tolerance), "grow maximum")
                if high < low or not low <= seed <= high:
                    raise ValueError("Grow range must include the seed intensity")
                eligible = np.isfinite(source) & (source >= np.float64(low)) & (source <= np.float64(high)) & allowed
            seeds = np.zeros(shape, bool)
            seeds[point] = True
            _progress(context["task"], None, "Finding connected voxels")
            result = ndi.binary_propagation(seeds, structure=_structure(len(shape), data), mask=eligible)
            _check(context["task"])
            return result
        if kind == "copy-neighbor":
            if volume:
                raise ValueError("Copy neighboring selection on a slice")
            dimension = context["domain"]["dimension"]
            neighbor = p._integer(data.get("from_index", index + p._integer(data.get("offset", -1), "offset", -1, 1)),
                                  "neighbor slice", 0, context["project"]["shape"][dimension] - 1)
            return context["selection"].plane(context["domain"]["axis"], neighbor).astype(bool) & allowed
        if volume:
            raise ValueError("Use current slice or all slices for brush, lasso, polygon, or rectangle selections")
        if kind in {"brush", "erase"}:
            return p._brush(shape, p._points(data), p._number(data.get("radius", 8), "brush radius", 0.5, 1024)) & allowed
        if kind in {"polygon", "lasso", "rectangle"}:
            points = p._points(data, 2 if kind == "rectangle" else 3)
            raster = Image.new("1", (shape[1], shape[0]))
            draw = ImageDraw.Draw(raster)
            if kind == "rectangle":
                (x0, y0), (x1, y1) = points[0], points[-1]
                draw.rectangle((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)), fill=1)
            else:
                draw.polygon(points, fill=1)
            return np.asarray(raster, dtype=bool) & allowed
        raise ValueError("Unknown selection tool")

    def _candidate_volume(self, context, data, labels, source, existing):
        kind, scratch, task = data.get("kind", "brush"), context["scratch"], context["task"]
        result = scratch.array(labels.shape, bool)
        if kind in {"component", "grow"}:
            point = self._seed(labels.shape, data, context["domain"], True)
            if kind == "component":
                label_id = int(labels[point])
                if not label_id:
                    raise ValueError("Click a labeled segment to select it")
            else:
                seed = float(source[point])
                if not np.isfinite(seed):
                    raise ValueError("Grow seed intensity must be finite")
                if int(labels[point]) in {label["id"] for label in context["project"]["labels"] if label.get("locked")}:
                    raise ValueError("The grow seed belongs to a locked label")
                tolerance = p._number(data.get("tolerance", 0.1), "grow tolerance", 0)
                low = p._number(data.get("low", seed - tolerance), "grow minimum")
                high = p._number(data.get("high", seed + tolerance), "grow maximum")
                if not low <= seed <= high:
                    raise ValueError("Grow range must include the seed intensity")
            eligible = scratch.array(labels.shape, bool)
            seeds = scratch.array(labels.shape, bool)
            for start, stop in p._slabs(labels.shape):
                _check(task)
                seeds[start:stop] = False
                if kind == "component":
                    eligible[start:stop] = labels[start:stop] == label_id
                else:
                    values = source[start:stop]
                    eligible[start:stop] = (np.isfinite(values) & (values >= np.float64(low)) & (values <= np.float64(high))
                                           & ~p._locked(labels[start:stop], context["project"]))
            seeds[point] = True
            _progress(task, None, "Finding connected voxels")
            ndi.binary_propagation(seeds, structure=_structure(3, data), mask=eligible, output=result)
            _check(task)
            return result
        if kind in {"brush", "erase", "polygon", "lasso", "rectangle"}:
            domain = context["domain"]
            radius = p._number(data.get("radius", 8), "brush radius", 0.5, 1024)
            for index in range(domain["first"], domain["last"] + 1):
                _check(task)
                target = p.plane(result, domain["axis"], index - domain["first"])
                label_plane = p.plane(labels, domain["axis"], index - domain["first"])
                if kind in {"brush", "erase"}:
                    distance = abs(index - domain["index"])
                    if distance > radius:
                        target[:] = False
                    else:
                        target[:] = p._brush(target.shape, p._points(data), float(np.sqrt(radius * radius - distance * distance))) & ~p._locked(label_plane, context["project"])
                else:
                    target[:] = self._candidate(context, data, label_plane, None, target, index=index)
            return result
        if kind == "copy-neighbor":
            raise ValueError("Copy neighboring selection uses a slice scope")
        for start, stop in p._slabs(labels.shape):
            _check(task)
            # These tools are pointwise; reuse validated 2D semantics on slabs.
            result[start:stop] = self._candidate(context, data, labels[start:stop], source[start:stop], existing[start:stop])
            _progress(task, stop / labels.shape[0], "Building volume selection")
        return result

    @p._allocation_errors
    def edit(self, project_id, data, task=None):
        if not isinstance(data, dict):
            raise ValueError("Selection settings must be an object")
        if data.get("kind") in {"undo", "redo"}:
            _check(task)
            return self._travel(project_id, data)
        with self._operation(project_id, data, task) as context:
            domain = context["domain"]
            mode = "subtract" if data.get("kind") == "erase" else data.get("combine", "replace")
            if data.get("kind") in {"clear", "all", "invert"}:
                mode = "replace"
            if domain["scope"] == "volume":
                full = context["selection"].volume(context["scratch"], task)
                region = domain["region"]
                candidate = self._candidate(context, data, context["labels"][region], context["source"][region], full[region], volume=True)
                destination = full[region]
                for start, stop in p._slabs(destination.shape):
                    _check(task)
                    destination[start:stop] = self._combine(destination[start:stop], candidate[start:stop], mode)
                return self._publish(context, ((z, full[z]) for z in range(full.shape[0])))
            def planes():
                for index in range(domain["first"], domain["last"] + 1):
                    _check(task)
                    labels = context["labels"] if domain["scope"] == "slice" else p.plane(context["labels"], domain["axis"], index)
                    existing = context["selection"].plane(domain["axis"], index)
                    candidate = self._candidate(context, data, labels, p.plane(context["source"], domain["axis"], index), existing, index)
                    yield index, self._combine(existing, candidate, mode)
                    _progress(task, (index - domain["first"] + 1) / (domain["last"] - domain["first"] + 1), "Building selection")
            return self._publish(context, self._changed_planes(context, planes()))

    def _refine_array(self, selected, labels, project, data, scratch, task):
        volume = selected.ndim == 3
        allocate = lambda dtype=bool: scratch.array(selected.shape, dtype) if volume else np.empty(selected.shape, dtype=dtype)
        allowed, binary = allocate(), allocate()
        chunks = list(p._slabs(selected.shape)) if volume else [(0, selected.shape[0])]
        for start, stop in chunks:
            _check(task)
            allowed[start:stop] = ~p._locked(labels[start:stop], project)
            binary[start:stop] = (selected[start:stop] != 0) & allowed[start:stop]
        structure = _structure(binary.ndim, data)
        iterations = p._integer(data.get("iterations", 1), "iterations", 1, 64)
        operation = data.get("operation", "close")
        result = allocate()
        _progress(task, None, "Refining selection")
        if operation == "dilate":
            ndi.binary_dilation(binary, structure, iterations=iterations, mask=allowed, output=result)
        elif operation == "erode":
            ndi.binary_erosion(binary, structure, iterations=iterations, output=result)
        elif operation in {"close", "open"}:
            intermediate = allocate()
            if operation == "close":
                ndi.binary_dilation(binary, structure, iterations=iterations, mask=allowed, output=intermediate)
                _check(task)
                ndi.binary_erosion(intermediate, structure, iterations=iterations, output=result)
            else:
                ndi.binary_erosion(binary, structure, iterations=iterations, output=intermediate)
                _check(task)
                ndi.binary_dilation(intermediate, structure, iterations=iterations, mask=allowed, output=result)
        elif operation == "fill":
            ndi.binary_fill_holes(binary, structure=structure, output=result)
        elif operation in {"remove_small", "keep_largest"}:
            components = allocate(np.int64)
            count = ndi.label(binary, structure=structure, output=components)
            sizes = np.zeros(count + 1, np.int64)
            for start, stop in chunks:
                _check(task)
                ids, counts = np.unique(components[start:stop], return_counts=True)
                sizes[ids] += counts
            if operation == "remove_small":
                keep = sizes >= p._integer(data.get("min_size", 32), "minimum component size", 1)
            else:
                keep = np.zeros(count + 1, bool)
                amount = p._integer(data.get("count", 1), "components to keep", 1)
                ids = np.arange(1, count + 1)
                ids = ids[np.lexsort((ids, -sizes[ids]))[:amount]]
                keep[ids] = True
            keep[0] = False
            for start, stop in chunks:
                _check(task)
                result[start:stop] = keep[components[start:stop]]
        elif operation == "smooth":
            intermediate = allocate() if iterations > 1 else None
            source = binary
            for iteration in range(iterations):
                _check(task)
                output = result if iteration % 2 == 0 else intermediate
                ndi.median_filter(source, size=3, mode="constant", cval=0, output=output)
                for start, stop in chunks:
                    output[start:stop] &= allowed[start:stop]
                source = output
            result = source
        else:
            raise ValueError("Unknown selection refinement")
        for start, stop in chunks:
            _check(task)
            result[start:stop] &= allowed[start:stop]
        return result

    @p._allocation_errors
    def refine(self, project_id, data, task=None):
        if data.get("operation") == "interpolate":
            data = {**data, "scope": "slices"}
        with self._operation(project_id, data, task) as context:
            domain = context["domain"]
            if data.get("operation") == "interpolate":
                first, last, axis = domain["first"], domain["last"], domain["axis"]
                if last <= first + 1:
                    raise ValueError("Choose endpoint slices with at least one slice between them")
                a, b = context["selection"].plane(axis, first) != 0, context["selection"].plane(axis, last) != 0
                if not a.any() or not b.any():
                    raise ValueError("Both endpoint slices must have a selection")
                spacing = list(reversed(context["project"]["voxel_size"]))
                spacing.pop(domain["dimension"])
                da, db = p._signed_distance(a, spacing), p._signed_distance(b, spacing)
                def interpolated():
                    for index in range(first + 1, last):
                        _check(task)
                        fraction = (index - first) / (last - first)
                        labels = p.plane(context["labels"], axis, index)
                        yield index, (((1 - fraction) * da + fraction * db) > 0) & ~p._locked(labels, context["project"])
                return self._publish(context, self._changed_planes(context, interpolated()))
            if domain["scope"] == "volume":
                selected = context["selection"].volume(context["scratch"], task)
                region = domain["region"]
                selected[region] = self._refine_array(selected[region], context["labels"][region], context["project"],
                                                       data, context["scratch"], task)
                return self._publish(context, ((z, selected[z]) for z in range(selected.shape[0])))
            def planes():
                for index in range(domain["first"], domain["last"] + 1):
                    _check(task)
                    labels = context["labels"] if domain["scope"] == "slice" else p.plane(context["labels"], domain["axis"], index)
                    selected = context["selection"].plane(domain["axis"], index)
                    yield index, self._refine_array(selected, labels, context["project"], data, context["scratch"], task)
                    _progress(task, (index - domain["first"] + 1) / (domain["last"] - domain["first"] + 1), "Refining slices independently")
            return self._publish(context, self._changed_planes(context, planes()))

    @p._allocation_errors
    def apply(self, project_id, data, task=None):
        if "scope" not in data or "expected_revision" not in data or "selection_revision" not in data:
            raise ValueError("Assignment requires an explicit scope, expected_revision, and selection_revision")
        mode = data.get("mode", "add")
        if mode not in {"add", "subtract", "replace"}:
            raise ValueError("Assignment mode must be add, subtract, or replace")
        with self._operation(project_id, data, task) as context:
            if p._integer(data["expected_revision"], "expected revision", 0) != context["project"]["revision"]:
                raise ValueError("The project changed. Refresh before assigning the selection.")
            if p._integer(data["selection_revision"], "selection revision", 0) != context["record"]["revision"]:
                raise ValueError("The selection changed. Refresh before assigning it.")
            label = p._label(context["project"], data.get("label_id"))
            if label.get("locked"):
                raise ValueError("Unlock the target label before assigning a selection")
            domain, changed = context["domain"], False
            target = context["labels"]
            for index in range(domain["first"], domain["last"] + 1):
                _check(task)
                destination = target if domain["scope"] == "slice" else p.plane(target, domain["axis"], index)
                selected = context["selection"].plane(domain["axis"], index) != 0
                output = np.array(destination, copy=True)
                p._replace_active(output, selected, label["id"], p._locked(destination, context["project"]),
                                  replace=mode == "replace", erase=mode == "subtract")
                changed |= not np.array_equal(output, destination)
                destination[:] = output
                _progress(task, (index - domain["first"] + 1) / (domain["last"] - domain["first"] + 1), "Preparing label assignment")
            with self.workspace.lock, self.lock:
                project, _ = self._validate_live(context)
                _check(task)
                if not changed:
                    return project
                description = f"{mode.capitalize()} selection · {label['name']}"
                if domain["scope"] == "slice":
                    return self.workspace.commit_patch(project_id, domain["axis"], domain["index"], target, description)
                return self.workspace.commit_mask(project_id, target, description)
