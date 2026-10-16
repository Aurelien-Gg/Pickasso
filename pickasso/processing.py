"""Generic, local volume display, label editing, geometry, and point selection.

Arrays are ZYX; public positions and physical geometry are XYZ. Nothing in this
module modifies source intensity data. All label changes pass through Workspace
history, including slice edits that use its memory-efficient patch API.
"""

from __future__ import annotations

import io
import errno
import heapq
import math
import os
from pathlib import Path
import shutil
import struct
import tempfile
import uuid
import zlib
from collections.abc import Mapping
from contextlib import contextmanager
from functools import wraps

import numpy as np
from PIL import Image, ImageColor, ImageDraw
from scipy import ndimage as ndi
from skimage.measure import marching_cubes

AXES = {"z": 0, "y": 1, "x": 2}
# Work in bounded slabs; a single plane and morphology halos may be larger.
# This controls the working set, never which volume sizes users may process.
CHUNK_VOXELS = 2**20
MAX_PICKS = 10_000
MAX_TOTAL_PICKS = 100_000
MAX_MESH_FACES = 400_000


def _number(value, name, minimum=None, maximum=None):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a finite number") from None
    if not math.isfinite(result):
        raise ValueError(f"{name} must be a finite number")
    if minimum is not None and result < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    if maximum is not None and result > maximum:
        raise ValueError(f"{name} must be at most {maximum}")
    return result


def _integer(value, name, minimum=None, maximum=None):
    number = _number(value, name, minimum, maximum)
    if number != int(number):
        raise ValueError(f"{name} must be an integer")
    return int(number)


def _boolean(value):
    if isinstance(value, str):
        return value.lower() in {"true", "1", "yes", "on"}
    return bool(value)


def _axis(axis):
    if not isinstance(axis, str) or axis not in AXES:
        raise ValueError("axis must be x, y, or z")
    return AXES[axis]


def plane(array, axis, index):
    """Return a writable view, with horizontal/vertical dimensions XY, XZ, YZ."""
    if array.ndim != 3:
        raise ValueError("Volume must have three dimensions in Z,Y,X order")
    dimension = _axis(axis)
    index = _integer(index, "slice index", 0, array.shape[dimension] - 1)
    selection = [slice(None)] * 3
    selection[dimension] = index
    return array[tuple(selection)]


def _selection(shape, params):
    axis = params.get("axis", "z")
    dimension = _axis(axis)
    index = _integer(params.get("index", shape[dimension] // 2), "slice index", 0,
                     shape[dimension] - 1)
    return axis, dimension, index


def _label(project, value):
    label_id = _integer(value, "label_id", 1, 65535)
    for label in project["labels"]:
        if label["id"] == label_id:
            return label
    raise ValueError("Choose an existing label class first")


def _locked(mask, project):
    ids = [entry["id"] for entry in project["labels"] if entry.get("locked", False)]
    return np.isin(mask, ids) if ids else np.zeros(mask.shape, dtype=bool)


def _allocation_errors(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except MemoryError as error:
            raise ValueError("Insufficient available RAM for this operation. Free memory or use a smaller region; "
                             "the operation could not finish. Review the current labels before retrying.") from error
        except OSError as error:
            if error.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
                raise ValueError("Insufficient workspace disk space for processing scratch files. "
                                 "The operation could not finish. Free disk space and review the current labels before retrying.") from error
            raise
    return guarded


def _slabs(shape):
    depth = max(1, CHUNK_VOXELS // math.prod(shape[1:]))
    for start in range(0, shape[0], depth):
        yield start, min(shape[0], start + depth)


class _Scratch:
    """Disk-backed arrays owned by one operation, cleaned on success or failure."""
    def __init__(self, workspace):
        root = getattr(workspace, "root", None)
        self.folder = tempfile.TemporaryDirectory(prefix=".processing-", dir=root)
        self.path = Path(self.folder.name)
        self.arrays = []

    def array(self, shape, dtype):
        dtype = np.dtype(dtype)
        size = math.prod(shape) * dtype.itemsize
        if size > shutil.disk_usage(self.path).free:
            raise OSError(errno.ENOSPC, "Not enough space for processing scratch array")
        path = self.path / f"array-{len(self.arrays)}.bin"
        with path.open("w+b") as stream:
            stream.truncate(size)
            if hasattr(os, "posix_fallocate"):
                try:
                    os.posix_fallocate(stream.fileno(), 0, size)
                except OSError as error:
                    if error.errno not in {errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP}:
                        raise
        array = np.memmap(path, mode="r+", dtype=dtype, shape=shape)
        self.arrays.append(array)
        return array

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        for array in reversed(self.arrays):
            array._mmap.close()
        self.folder.cleanup()


@contextmanager
def _components(workspace, labels, label_id, background=False):
    """Label globally connected components without dense in-memory volumes.

    scipy's line-scanning implementation writes directly to the mapped int64
    output. Its equivalence table still depends on component complexity.
    """
    present = any(np.any(labels[start:stop] != label_id if background else labels[start:stop] == label_id)
                  for start, stop in _slabs(labels.shape))
    if not present:
        yield np.broadcast_to(np.array(0, dtype=np.int64), labels.shape), 0
        return
    with _Scratch(workspace) as scratch:
        binary = scratch.array(labels.shape, bool)
        components = scratch.array(labels.shape, np.int64)
        for start, stop in _slabs(labels.shape):
            if background:
                binary[start:stop] = labels[start:stop] != label_id
            else:
                binary[start:stop] = labels[start:stop] == label_id
        count = ndi.label(binary, output=components)
        yield components, count


def _component_totals(components, count, source=None, positions=False):
    counts = np.zeros(count + 1, np.int64)
    sums = np.zeros((4 if source is not None else 3, count + 1), np.float64) if positions else None
    ny, nx = components.shape[1:]
    for start, stop in _slabs(components.shape):
        block = components[start:stop]
        ids, inverse, local_counts = np.unique(block, return_inverse=True, return_counts=True)
        inverse = inverse.ravel()
        counts[ids] += local_counts
        if positions:
            linear = np.arange(block.size, dtype=np.int64)
            coordinates = (linear // (ny * nx) + start, (linear // nx) % ny, linear % nx)
            for axis, coordinate in enumerate(coordinates):
                sums[axis, ids] += np.bincount(inverse, weights=coordinate, minlength=len(ids))
            if source is not None:
                sums[3, ids] += np.bincount(inverse, weights=np.asarray(source[start:stop], dtype=float).ravel(),
                                            minlength=len(ids))
    return counts, sums


def _label_bounds(labels, label_id):
    low = np.array(labels.shape, dtype=np.int64)
    high = np.zeros(3, dtype=np.int64)
    for start, stop in _slabs(labels.shape):
        present = labels[start:stop] == label_id
        if not np.any(present):
            continue
        for axis in range(3):
            indices = np.flatnonzero(np.any(present, axis=tuple(i for i in range(3) if i != axis)))
            offset = start if axis == 0 else 0
            low[axis] = min(low[axis], int(indices[0]) + offset)
            high[axis] = max(high[axis], int(indices[-1]) + offset + 1)
    if np.any(high <= low):
        return None
    return tuple(slice(int(a), int(b)) for a, b in zip(low, high))


def _source_plane(workspace, project_id, source, axis, index, stride=1):
    if hasattr(workspace, "source_plane"):
        return workspace.source_plane(project_id, axis, index, stride=stride)
    return plane(source, axis, index)[::stride, ::stride]


def _averaged_plane(workspace, project_id, source, axis, dimension, index, params, max_size):
    plane_shape = tuple(size for axis_number, size in enumerate(source.shape) if axis_number != dimension)
    stride = max(1, math.ceil(max(plane_shape) / max_size))
    average = _integer(params.get("average", 1), "average", 1, source.shape[dimension])
    if average == 1:
        # Own the displayed pixels so rendering can continue after releasing the
        # workspace lock, even if the project or its RAM cache is then removed.
        values = np.array(_source_plane(workspace, project_id, source, axis, index, stride),
                          dtype=np.float64, copy=True)
        valid = np.isfinite(values)
        values[~valid] = 0
        return values, valid, stride
    start = max(0, index - (average - 1) // 2)
    stop = min(source.shape[dimension], index + average // 2 + 1)
    total = np.zeros(tuple(math.ceil(size / stride) for size in plane_shape), dtype=np.float64)
    count = np.zeros(total.shape, dtype=np.uint64)
    for current in range(start, stop):
        sample = np.asarray(_source_plane(workspace, project_id, source, axis, current, stride), dtype=np.float64)
        finite = np.isfinite(sample)
        np.add(total, sample, out=total, where=finite)
        count += finite
    values = np.divide(total, count, out=np.zeros_like(total), where=count > 0)
    return values, count, stride


@_allocation_errors
def histogram(workspace, project_id, params):
    """Histogram of sampled raw slice/slab intensities, before display mapping."""
    with workspace.lock:
        source = workspace.volume(project_id)
        axis, dimension, index = _selection(source.shape, params)
        values, valid, stride = _averaged_plane(workspace, project_id, source, axis, dimension, index, params, 1536)
    bins = _integer(params.get("bins", 64), "histogram bins", 1, 512)
    finite = values[valid > 0]
    if not finite.size:
        return {"counts": [0] * bins, "min": 0.0, "max": 1.0, "p2": 0.0, "p98": 1.0,
                "samples": 0, "sampled": stride > 1}
    p2, p98 = np.percentile(finite, [2, 98])
    low, high = float(np.min(finite)), float(np.max(finite))
    if low == high:
        radius = max(abs(low) * 1e-6, 0.5)
        low, high = low - radius, high + radius
    counts, edges = np.histogram(finite, bins=bins, range=(low, high))
    return {"counts": counts.tolist(), "min": float(edges[0]), "max": float(edges[-1]),
            "p2": float(p2), "p98": float(p98), "samples": int(finite.size), "sampled": stride > 1}


@_allocation_errors
def source_frame(workspace, project_id, params):
    """Return a raw, little-endian plane for browser-side contrast and caching."""
    with workspace.lock:
        source = workspace.volume(project_id)
        axis, dimension, index = _selection(source.shape, params)
        plane_shape = tuple(size for i, size in enumerate(source.shape) if i != dimension)
        max_size = (_integer(params["max_size"], "max_size", 1, 4096)
                    if "max_size" in params else max(plane_shape))
        stride = max(1, math.ceil(max(plane_shape) / max_size))
        # Copy before unlocking: project deletion and RAM-cache clearing may
        # release mappings while this response is being prepared or transferred.
        pixels = np.array(_source_plane(workspace, project_id, source, axis, index, stride),
                          dtype=source.dtype.newbyteorder("<"), copy=True, order="C")
    finite = np.asarray(pixels[np.isfinite(pixels)], dtype=np.float64)
    p2, p98 = np.percentile(finite, [2, 98]) if finite.size else (0.0, 1.0)
    metadata = {"axis": axis, "index": index, "shape": list(pixels.shape),
                "dtype": pixels.dtype.str, "stride": stride, "samples": int(finite.size),
                "p2": float(p2), "p98": float(p98)}
    return pixels.tobytes(), metadata


def _grayscale_png(pixels):
    """Encode lossless display pixels without filtering or deflate searches.

    Noisy tomogram images gain little from PNG compression. Their localhost
    transfer is cheaper than filtering and compressing each frame while scrolling.
    Sparse label overlays still use Pillow's compressed RGBA encoder below.
    """
    height, width = pixels.shape
    rows = np.empty((height, width + 1), dtype=np.uint8)
    rows[:, 0] = 0  # PNG filter None, one filter byte before each scanline.
    rows[:, 1:] = pixels

    def chunk(kind, payload):
        crc = zlib.crc32(payload, zlib.crc32(kind))
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows.tobytes(), level=0)) + chunk(b"IEND", b""))


def image(workspace, project_id, params, overlay=False):
    """Render a bounded PNG; contrast is in raw units, gamma >1 brightens."""
    with workspace.lock:
        project = workspace.project(project_id)
        volume = workspace.mask(project_id) if overlay else workspace.volume(project_id)
        axis, dimension, index = _selection(volume.shape, params)
        plane_shape = tuple(size for axis_number, size in enumerate(volume.shape) if axis_number != dimension)
        max_size = _integer(params.get("max_size", 1536), "max_size", 1, 4096)
        factor = min(1.0, max_size / max(plane_shape))
        size = (max(1, round(plane_shape[1] * factor)),
                max(1, round(plane_shape[0] * factor)))
        # Sampling before conversion/averaging bounds working memory even when
        # a single imported plane has hundreds of millions of voxels.
        stride = max(1, math.ceil(max(plane_shape) / max_size))
        if overlay:
            raw = np.array(plane(volume, axis, index)[::stride, ::stride], copy=True)
        else:
            values, count, _ = _averaged_plane(workspace, project_id, volume, axis, dimension, index, params, max_size)
    # All inputs are now independent of mutable labels and memory mappings.
    # Mapping, percentiles and encoding must not serialize unrelated HTTP reads.
    if overlay:
        palette = np.zeros((65536, 4), dtype=np.uint8)
        for entry in project["labels"]:
            if entry.get("visible2d", entry.get("visible", True)):
                try:
                    rgb = ImageColor.getrgb(entry["color"])
                except (ValueError, TypeError, KeyError):
                    rgb = (75, 149, 245)
                palette[entry["id"]] = (*rgb[:3], 255)
        output = Image.fromarray(palette[raw])
        if output.size != size:
            output = output.resize(size, Image.Resampling.NEAREST)
        buffer = io.BytesIO()
        output.save(buffer, format="PNG", compress_level=1)
        return buffer.getvalue()
    p_low = _number(params.get("p_low", 2), "lower percentile", 0, 100)
    p_high = _number(params.get("p_high", 98), "upper percentile", 0, 100)
    if p_high <= p_low:
        raise ValueError("Upper percentile must exceed lower percentile")
    if "p_low" in params or "p_high" in params:
        finite_values = values[count > 0]
        low, high = (np.percentile(finite_values, [p_low, p_high])
                     if finite_values.size else (0.0, 1.0))
    else:
        stats = project.get("stats", {})
        low = stats["p2"] if "p2" in stats else float(np.min(values))
        high = stats["p98"] if "p98" in stats else float(np.max(values))
    low = _number(params.get("low", low), "contrast low")
    high = _number(params.get("high", high), "contrast high")
    if high < low:
        raise ValueError("Contrast high must be greater than or equal to low")
    gamma = _number(params.get("gamma", 1), "gamma", 0.05, 20)
    values -= low
    values /= max(high - low, np.finfo(float).eps)
    np.clip(values, 0, 1, out=values)
    if gamma != 1:
        values **= 1 / gamma
    if _boolean(params.get("invert", False)):
        np.subtract(1, values, out=values)
    values[count == 0] = 0
    values *= 255
    np.rint(values, out=values)
    pixels = values.astype(np.uint8)
    if (pixels.shape[1], pixels.shape[0]) != size:
        pixels = np.asarray(Image.fromarray(pixels).resize(size, Image.Resampling.BILINEAR))
    return _grayscale_png(pixels)


def _points(data, minimum=1):
    points = data.get("points", [])
    if not isinstance(points, (list, tuple)) or not minimum <= len(points) <= 10_000:
        raise ValueError(f"Provide {minimum} to 10000 points")
    parsed = []
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ValueError("Points must be [horizontal, vertical] pairs")
        parsed.append((_number(point[0], "point u", -1e7, 1e7),
                       _number(point[1], "point v", -1e7, 1e7)))
    return parsed


def threshold_image(workspace, project_id, params):
    """Preview exact raw-intensity membership without changing labels or history."""
    with workspace.lock:
        project = workspace.project(project_id)
        source = workspace.volume(project_id)
        axis, _, index = _selection(source.shape, params)
        raw = plane(source, axis, index)
        low = _number(params.get("low"), "threshold low")
        high = _number(params.get("high"), "threshold high")
        if high < low:
            raise ValueError("Threshold high must be greater than or equal to low")
        label = _label(project, params.get("label_id", 1))
        max_size = 1536
        stride = max(1, math.ceil(max(raw.shape) / max_size))
        sampled = raw[::stride, ::stride]
        selected = np.isfinite(sampled) & (sampled >= np.float64(low)) & (sampled <= np.float64(high))
        rgba = np.zeros((*sampled.shape, 4), np.uint8)
        rgba[selected] = (*ImageColor.getrgb(label["color"]), 180)
        output = Image.fromarray(rgba)
        scale = min(1., max_size / max(raw.shape))
        output = output.resize((max(1, round(raw.shape[1] * scale)), max(1, round(raw.shape[0] * scale))), Image.Resampling.NEAREST)
        buffer = io.BytesIO()
        output.save(buffer, format="PNG")
        return buffer.getvalue()


def _brush(shape, points, radius):
    """Rasterize round-capped, continuous strokes using exact voxel centres."""
    selected = np.zeros(shape, dtype=bool)
    pairs = list(zip(points, points[1:])) if len(points) > 1 else [(points[0], points[0])]
    for (x0, y0), (x1, y1) in pairs:
        left = max(0, math.floor(min(x0, x1) - radius))
        right = min(shape[1], math.ceil(max(x0, x1) + radius) + 1)
        top = max(0, math.floor(min(y0, y1) - radius))
        bottom = min(shape[0], math.ceil(max(y0, y1) + radius) + 1)
        if left >= right or top >= bottom:
            continue
        yy, xx = np.ogrid[top:bottom, left:right]
        dx, dy = x1 - x0, y1 - y0
        length2 = dx * dx + dy * dy
        if length2:
            along = np.clip(((xx - x0) * dx + (yy - y0) * dy) / length2, 0, 1)
            distance2 = (xx - (x0 + along * dx)) ** 2 + (yy - (y0 + along * dy)) ** 2
        else:
            distance2 = (xx - x0) ** 2 + (yy - y0) ** 2
        selected[top:bottom, left:right] |= distance2 <= radius * radius
    return selected


def _replace_active(target, selected, label_id, locked, replace=False, erase=False):
    if erase:
        target[selected & (target == label_id)] = 0
    else:
        if replace:
            target[(target == label_id) & ~selected] = 0
        target[selected & ~locked] = label_id


def _morphology(selected, data):
    iterations = _integer(data.get("iterations", 1), "iterations", 1, 32)
    operation = data.get("operation", "close")
    structure = ndi.generate_binary_structure(selected.ndim, 1)
    functions = {"close": ndi.binary_closing, "open": ndi.binary_opening,
                 "dilate": ndi.binary_dilation, "erode": ndi.binary_erosion}
    if operation in functions:
        return functions[operation](selected, structure=structure, iterations=iterations)
    if operation == "fill":
        return ndi.binary_fill_holes(selected, structure=structure)
    if operation == "remove_small":
        minimum = _integer(data.get("min_size", 16), "minimum size", 1)
        components, count = ndi.label(selected, structure=structure)
        sizes = np.bincount(components.ravel(), minlength=count + 1)
        keep = sizes >= minimum
        keep[0] = False
        return keep[components]
    raise ValueError("Unknown morphology operation")


def _signed_distance(selected, spacing):
    # Explicit exterior handles labels touching (or filling) a slice boundary.
    padded = np.pad(selected, 1, constant_values=False)
    signed = (ndi.distance_transform_edt(padded, sampling=spacing)
              - ndi.distance_transform_edt(~padded, sampling=spacing))
    return signed[1:-1, 1:-1]


def _edit_volume(workspace, project_id, project, labels, source, data, label, axis, dimension):
    label_id = label["id"]
    kind = data["kind"]
    description = f"{kind.capitalize()} · {label['name']}"
    with _Scratch(workspace) as scratch:
        target = scratch.array(labels.shape, labels.dtype)
        if kind == "interpolate":
            first = _integer(data.get("first"), "first slice", 0, labels.shape[dimension] - 1)
            last = _integer(data.get("last"), "last slice", 0, labels.shape[dimension] - 1)
            if last <= first + 1:
                raise ValueError("Choose two slices with at least one slice between them")
            a, b = plane(labels, axis, first) == label_id, plane(labels, axis, last) == label_id
            if not a.any() or not b.any():
                raise ValueError("Both endpoint slices must contain the active label")
            spacing = list(reversed(project.get("voxel_size", [1, 1, 1])))
            spacing.pop(dimension)
            da, db = _signed_distance(a, spacing), _signed_distance(b, spacing)
            for start, stop in _slabs(labels.shape):
                target[start:stop] = labels[start:stop]
            for current in range(first + 1, last):
                fraction = (current - first) / (last - first)
                selected = ((1 - fraction) * da + fraction * db) > 0
                destination = plane(target, axis, current)
                _replace_active(destination, selected, label_id, _locked(destination, project), replace=True)
            description = f"Interpolate {axis.upper()} {first}–{last} · {label['name']}"
        elif kind == "threshold":
            low = _number(data.get("low", project.get("stats", {}).get("p2", 0)), "threshold low")
            high = _number(data.get("high", project.get("stats", {}).get("p98", 1)), "threshold high")
            if high < low:
                raise ValueError("Threshold high must be greater than or equal to low")
            for start, stop in _slabs(labels.shape):
                values = source[start:stop]
                selected = np.isfinite(values) & (values >= np.float64(low)) & (values <= np.float64(high))
                target[start:stop] = labels[start:stop]
                _replace_active(target[start:stop], selected, label_id,
                                _locked(labels[start:stop], project), replace=True)
        else:
            operation = data.get("operation", "close")
            iterations = _integer(data.get("iterations", 1), "iterations", 1, 32)
            description = f"{operation.replace('_', ' ').capitalize()} · {label['name']}"
            if operation in {"fill", "remove_small"}:
                with _components(workspace, labels, label_id, background=operation == "fill") as (components, count):
                    if operation == "fill":
                        keep = np.ones(count + 1, dtype=bool)
                        # Background touching any external face is outside.
                        for dimension_number in range(3):
                            for endpoint in (0, labels.shape[dimension_number] - 1):
                                face = np.take(components, endpoint, axis=dimension_number)
                                keep[np.unique(face)] = False
                        keep[0] = True
                    else:
                        minimum = _integer(data.get("min_size", 16), "minimum size", 1)
                        sizes, _ = _component_totals(components, count)
                        keep = sizes >= minimum
                        keep[0] = False
                    for start, stop in _slabs(labels.shape):
                        target[start:stop] = labels[start:stop]
                        _replace_active(target[start:stop], keep[components[start:stop]], label_id,
                                        _locked(labels[start:stop], project), replace=True)
            elif operation in {"close", "open", "dilate", "erode"}:
                halo = iterations * (2 if operation in {"close", "open"} else 1)
                for start, stop in _slabs(labels.shape):
                    left, right = max(0, start - halo), min(labels.shape[0], stop + halo)
                    selected = _morphology(labels[left:right] == label_id, data)[start - left:stop - left]
                    target[start:stop] = labels[start:stop]
                    _replace_active(target[start:stop], selected, label_id,
                                    _locked(labels[start:stop], project), replace=True)
            else:
                raise ValueError("Unknown morphology operation")
        if all(np.array_equal(labels[start:stop], target[start:stop]) for start, stop in _slabs(labels.shape)):
            return project
        target.flush()
        return workspace.commit_mask(project_id, target, description)


@_allocation_errors
def edit(workspace, project_id, data):
    """Apply one reversible edit while protecting every locked label."""
    if not isinstance(data, Mapping):
        raise ValueError("Edit settings must be an object")
    with workspace.lock:
        project = workspace.project(project_id)
        labels = workspace.mask(project_id)
        source = workspace.volume(project_id)
        axis, dimension, index = _selection(labels.shape, data)
        label = _label(project, data.get("label_id", 1))
        label_id = label["id"]
        if label.get("locked", False):
            raise ValueError("This label is locked; unlock it before editing")
        kind = data.get("kind", "brush")
        if kind not in {"brush", "erase", "polygon", "threshold", "grow", "morphology", "interpolate"}:
            raise ValueError("Unknown editing tool")
        scope = data.get("scope", "slice")
        if scope not in {"slice", "volume"}:
            raise ValueError("scope must be slice or volume")
        whole_volume = kind == "interpolate" or (scope == "volume" and kind in {"threshold", "morphology"})
        if whole_volume:
            return _edit_volume(workspace, project_id, project, labels, source, data, label, axis, dimension)
        original = plane(labels, axis, index)
        target = np.array(original, copy=True)
        locked = _locked(target, project)
        description = f"{kind.replace('_', ' ').capitalize()} · {label['name']}"

        if kind in {"brush", "erase"}:
            points = _points(data)
            radius = _number(data.get("radius", 8), "brush radius", 0.5, 1024)
            selected = _brush(target.shape, points, radius)
            _replace_active(target, selected, label_id, locked, erase=kind == "erase")
        elif kind == "polygon":
            points = _points(data, 3)
            raster = Image.new("1", (target.shape[1], target.shape[0]))
            ImageDraw.Draw(raster).polygon(points, fill=1)
            _replace_active(target, np.asarray(raster, dtype=bool), label_id, locked)
        elif kind == "threshold":
            low = _number(data.get("low", project.get("stats", {}).get("p2", 0)), "threshold low")
            high = _number(data.get("high", project.get("stats", {}).get("p98", 1)), "threshold high")
            if high < low:
                raise ValueError("Threshold high must be greater than or equal to low")
            values = plane(source, axis, index)
            selected = np.isfinite(values) & (values >= np.float64(low)) & (values <= np.float64(high))
            _replace_active(target, selected, label_id, locked, replace=True)
        elif kind == "grow":
            points = _points({"points": [data.get("point")]})
            u, v = (int(round(value)) for value in points[0])
            if not 0 <= u < target.shape[1] or not 0 <= v < target.shape[0]:
                raise ValueError("Seed point lies outside the slice")
            if locked[v, u]:
                raise ValueError("Seed point belongs to a locked label")
            values = plane(source, axis, index)
            seed = float(values[v, u])
            if not math.isfinite(seed):
                raise ValueError("Seed intensity must be finite")
            tolerance = _number(data.get("tolerance", 0.1), "grow tolerance", 0)
            eligible = (np.isfinite(values) & (values >= np.float64(seed - tolerance))
                        & (values <= np.float64(seed + tolerance)) & ~locked)
            components, _ = ndi.label(eligible)
            selected = components == components[v, u]
            _replace_active(target, selected, label_id, locked)
        elif kind == "morphology":
            selected = _morphology(target == label_id, data)
            _replace_active(target, selected, label_id, locked, replace=True)
            description = f"{data.get('operation', 'close').replace('_', ' ').capitalize()} · {label['name']}"
        if np.array_equal(original, target):
            return project
        if hasattr(workspace, "commit_patch"):
            return workspace.commit_patch(project_id, axis, index, target, description)
        with _Scratch(workspace) as scratch:
            complete = scratch.array(labels.shape, labels.dtype)
            for start, stop in _slabs(labels.shape):
                complete[start:stop] = labels[start:stop]
            plane(complete, axis, index)[:] = target
            return workspace.commit_mask(project_id, complete, description)


def _mesh_occupancy(labels, label_id, step):
    """Pool each label independently; every occupied source voxel contributes.

    Point decimation aliases thin oblique membranes into separate strips. An OR
    over each block retains their continuity without altering the stored labels.
    The temporary source comparison is at most one plane at a time.
    """
    if step == 1:
        return np.asarray(labels) == label_id
    shape = tuple(math.ceil(size / step) for size in labels.shape)
    occupied = np.zeros(shape, dtype=bool)
    rows = np.arange(0, labels.shape[1], step)
    columns = np.arange(0, labels.shape[2], step)
    for z in range(labels.shape[0]):
        selected = labels[z] == label_id
        if not np.any(selected):
            continue
        reduced = np.logical_or.reduceat(selected, rows, axis=0)
        occupied[z // step] |= np.logical_or.reduceat(reduced, columns, axis=1)
    return occupied


def _mesh_coordinates(vertices, shape, step):
    """Map padded coarse samples and their edges to source voxel coordinates.

    Partial blocks at the far edge have their actual width. Mapping both block
    centers and boundaries keeps surfaces inside the source's physical extent.
    """
    coordinates = np.empty(vertices.shape, dtype=np.float64)
    for axis, size in enumerate(shape):
        edges = np.minimum(np.arange(math.ceil(size / step) + 1) * step, size) - .5
        positions = np.empty(2 * len(edges) - 1, dtype=np.float64)
        positions[::2] = edges
        positions[1::2] = (edges[:-1] + edges[1:]) / 2
        coordinates[:, axis] = np.interp(vertices[:, axis], np.arange(len(positions)) / 2 + .5, positions)
    return coordinates


def _mesh_edge_crossings(occupied):
    """Count candidate surface vertices without constructing triangle arrays."""
    count = 0
    for axis in range(3):
        before = [slice(None)] * 3
        after = [slice(None)] * 3
        before[axis], after[axis] = slice(None, -1), slice(1, None)
        count += int(np.count_nonzero(occupied[tuple(before)] != occupied[tuple(after)]))
        count += int(np.count_nonzero(np.take(occupied, 0, axis=axis)))
        count += int(np.count_nonzero(np.take(occupied, -1, axis=axis)))
    return count


def mesh(workspace, project_id, params=None):
    """Extract bounded, occupancy-preserving preview surfaces in physical XYZ."""
    params = params or {}
    max_size = _integer(params.get("max_size", 256), "surface detail", 8, 512)
    with workspace.lock:
        project = workspace.project(project_id)
        labels = workspace.mask(project_id)
        return _mesh_surfaces(project, labels.shape,
                              lambda label_id, step: _mesh_occupancy(labels, label_id, step), max_size)


def _mesh_surfaces(project, shape, occupancy, max_size, min_step=1):
    """Build bounded meshes from an occupancy provider on the source grid."""
    spacing_xyz = np.asarray(project.get("voxel_size", [1, 1, 1]), dtype=float)
    origin_xyz = np.asarray(project.get("origin", [0, 0, 0]), dtype=float)
    step = max(min_step, math.ceil(max(shape) / max_size / min_step) * min_step)
    # Limit the marching-cubes working grid as well as the returned faces.
    # Thin volumes can still use a larger requested axis resolution.
    while math.prod(math.ceil(size / step) for size in shape) > 256 ** 3:
        step += min_step
    visible = [entry for entry in project["labels"] if entry.get("visible3d", entry.get("visible", True))]
    while True:
        meshes = []
        face_count = 0
        for entry in visible:
            occupied = occupancy(entry["id"], step)
            if not np.any(occupied):
                continue
            if len(meshes) == 64:
                raise ValueError("3D preview supports 64 visible labels. Hide some labels to continue.")
            crossings = _mesh_edge_crossings(occupied)
            if face_count + crossings > MAX_MESH_FACES:
                # A closed triangulated voxel surface needs at least as many
                # faces as crossing vertices. Reject obviously oversized
                # candidates before marching cubes allocates their faces.
                face_count += crossings
                break
            binary = np.pad(occupied, 1).astype(np.float32)
            vertices, faces, _, _ = marching_cubes(binary, level=0.5,
                                                   allow_degenerate=False)
            face_count += len(faces)
            if face_count > MAX_MESH_FACES:
                break
            vertices = _mesh_coordinates(vertices, shape, step)[:, ::-1] * spacing_xyz + origin_xyz
            # skimage's default descent faces use its left-hand convention;
            # reversing ZYX→XYZ gives outward right-hand winding for WebGL.
            meshes.append({"label_id": entry["id"], "name": entry["name"],
                           "color": entry["color"],
                           "vertices": np.round(vertices, 6).ravel().tolist(),
                           "faces": faces.ravel().tolist()})
        if face_count <= MAX_MESH_FACES:
            return {"meshes": meshes,
                    "bounds": (np.asarray(shape[::-1]) * spacing_xyz).tolist(),
                    "origin": origin_xyz.tolist(), "step": step,
                    "sampling": "occupancy", "requested_max_size": max_size,
                    "preview_shape": [math.ceil(size / step) for size in shape]}
        # Increase only as much as needed: doubling 4 to 8 unnecessarily
        # discarded half the detail when a preview narrowly exceeded its cap.
        step = max(step + min_step, math.ceil(step * max(1.1, (face_count / MAX_MESH_FACES) ** (1 / 3)) / min_step) * min_step)


def _peak_candidates(workspace, source, labels, label_id, distance, threshold, maximum, restricted):
    """Sort local-max candidates by slab, then merge with global spacing checks."""
    if not restricted:
        low, high = math.inf, -math.inf
        for start, stop in _slabs(source.shape):
            block = source[start:stop]
            finite = block[np.isfinite(block)]
            if finite.size:
                low, high = min(low, float(finite.min())), max(high, float(finite.max()))
            if low < high:
                break
        if low >= high:
            return [], []
    with _Scratch(workspace) as scratch:
        paths = []
        data_min, data_max = math.inf, -math.inf
        for start, stop in _slabs(source.shape):
            left, right = max(0, start - distance), min(source.shape[0], stop + distance)
            values = np.array(source[left:right], dtype=np.float64, copy=True)
            values[~np.isfinite(values)] = -np.inf
            if restricted:
                values[labels[left:right] != label_id] = -np.inf
            center = values[start - left:stop - left]
            finite = center[np.isfinite(center)]
            if finite.size:
                data_min, data_max = min(data_min, float(finite.min())), max(data_max, float(finite.max()))
            maxima = ndi.maximum_filter(values, size=2 * distance + 1, mode="nearest")
            chosen = (center == maxima[start - left:stop - left]) & (center > threshold) & np.isfinite(center)
            coordinates = np.argwhere(chosen)
            if not len(coordinates):
                continue
            scores = center[tuple(coordinates.T)]
            coordinates[:, 0] += start
            order = np.lexsort((coordinates[:, 2], coordinates[:, 1], coordinates[:, 0], -scores))
            candidates = np.column_stack((scores[order], coordinates[order]))
            path = scratch.path / f"peaks-{len(paths)}.npy"
            np.save(path, candidates, allow_pickle=False)
            paths.append(path)
        if not paths or (not restricted and data_min == data_max):
            return [], []
        arrays = []
        try:
            for path in paths:
                arrays.append(np.load(path, mmap_mode="r", allow_pickle=False))
            heap = []
            for index, array in enumerate(arrays):
                score, z, y, x = array[0]
                heapq.heappush(heap, (-float(score), int(z), int(y), int(x), index, 0))
            positions, scores, buckets = [], [], {}
            while heap and len(positions) < maximum:
                negative, z, y, x, array_index, row = heapq.heappop(heap)
                next_row = row + 1
                if next_row < len(arrays[array_index]):
                    score, nz, ny, nx = arrays[array_index][next_row]
                    heapq.heappush(heap, (-float(score), int(nz), int(ny), int(nx), array_index, next_row))
                point = (z, y, x)
                key = (z // distance, y // distance, x // distance)
                neighbors = (entry for dz in (-1, 0, 1) for dy in (-1, 0, 1) for dx in (-1, 0, 1)
                             for entry in buckets.get((key[0] + dz, key[1] + dy, key[2] + dx), ()))
                if any(max(abs(a - b) for a, b in zip(point, other)) < distance for other in neighbors):
                    continue
                positions.append(point)
                scores.append(-negative)
                buckets.setdefault(key, []).append(point)
            return positions, scores
        finally:
            for array in arrays:
                array._mmap.close()


@_allocation_errors
def pick(workspace, project_id, data):
    """Append component centroids or local intensity maxima with label classes."""
    with workspace.lock:
        project = workspace.project(project_id)
        labels = workspace.mask(project_id)
        source = workspace.volume(project_id)
        method = data.get("method", "components")
        label = _label(project, data.get("label_id", data.get("class_id", 1)))
        class_id = _label(project, data.get("class_id", label["id"]))["id"]
        maximum = _integer(data.get("max_count", 1000), "maximum count", 1, MAX_PICKS)
        positions = []
        scores = []
        sizes = []
        if method == "components":
            minimum = _integer(data.get("min_size", 1), "minimum size", 1)
            bounds = _label_bounds(labels, label["id"])
            if bounds is not None:
                with _components(workspace, labels[bounds], label["id"]) as (components, count):
                    component_sizes, sums = _component_totals(components, count, source[bounds], positions=True)
                    ids = heapq.nlargest(maximum, (i for i in range(1, count + 1) if component_sizes[i] >= minimum),
                                        key=lambda i: (int(component_sizes[i]), -i))
                    if ids:
                        sizes = component_sizes[ids]
                        positions = (sums[:3, ids] / sizes).T + np.array([part.start for part in bounds])
                        scores = sums[3, ids] / sizes
        elif method == "peaks":
            distance = _integer(data.get("min_distance", 8), "minimum distance", 1, 1024)
            threshold = _number(data.get("threshold", project.get("stats", {}).get("p98", 0)),
                                "peak threshold")
            positions, scores = _peak_candidates(workspace, source, labels, label["id"], distance, threshold,
                                                maximum, _boolean(data.get("restrict_to_label", False)))
            sizes = [1] * len(positions)
        else:
            raise ValueError("Picking method must be components or peaks")
        picks = list(project.get("picks", []))
        if _boolean(data.get("replace", False)):
            picks = [entry for entry in picks if entry.get("class_id") != class_id]
        existing = {(entry.get("class_id"), round(entry["x"], 5), round(entry["y"], 5),
                     round(entry["z"], 5)) for entry in picks}
        for point, score, size in zip(positions, scores, sizes):
            z, y, x = map(float, point)
            key = (class_id, round(x, 5), round(y, 5), round(z, 5))
            if key in existing:
                continue
            existing.add(key)
            picks.append({"id": uuid.uuid4().hex, "x": x, "y": y, "z": z,
                          "class_id": class_id, "score": float(score) if np.isfinite(score) else 0.0,
                          "method": method, "size": int(size)})
        if len(picks) > MAX_TOTAL_PICKS:
            raise ValueError(f"A project supports at most {MAX_TOTAL_PICKS:,} picks")
        if picks == project.get("picks", []):
            return project
        return workspace.update(project_id, {"picks": picks})


@_allocation_errors
def statistics(workspace, project_id):
    """Count connected components and measure labels using physical voxel size."""
    with workspace.lock:
        project = workspace.project(project_id)
        labels = workspace.mask(project_id)
        counts = np.zeros(65536, dtype=np.int64)
        sums = np.zeros((3, 65536), dtype=np.float64)
        ny, nx = labels.shape[1:]
        for start, stop in _slabs(labels.shape):
            flat = np.asarray(labels[start:stop]).ravel()
            nonzero = np.flatnonzero(flat)
            if not nonzero.size:
                continue
            classes = flat[nonzero]
            counts += np.bincount(classes, minlength=65536)
            sums[0] += np.bincount(classes, weights=nonzero % nx, minlength=65536)
            sums[1] += np.bincount(classes, weights=(nonzero // nx) % ny, minlength=65536)
            sums[2] += np.bincount(classes, weights=nonzero // (nx * ny) + start, minlength=65536)
        spacing = np.asarray(project.get("voxel_size", [1, 1, 1]), dtype=float)
        origin = np.asarray(project.get("origin", [0, 0, 0]), dtype=float)
        voxel_volume = float(np.prod(spacing))
        result = []
        for entry in project["labels"]:
            label_id = entry["id"]
            count = int(counts[label_id])
            centroid = (sums[:, label_id] / count) if count else None
            components = count if count <= 1 else 0
            if count > 1:
                bounds = _label_bounds(labels, label_id)
                with _components(workspace, labels[bounds], label_id) as (_, components):
                    components = int(components)
            result.append({"id": label_id, "name": entry["name"], "count": count,
                           "volume_nm3": count * voxel_volume, "components": components,
                           "centroid": centroid.tolist() if centroid is not None else None,
                           "centroid_nm": (centroid * spacing + origin).tolist()
                           if centroid is not None else None})
        return {"labels": result, "picks": len(project.get("picks", []))}
