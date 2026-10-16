"""Read-only, paginated connected components of working labels or a snapshot.

Large component maps and the ordering index live on disk. RAM use for returned
geometry is bounded by the page limit; no intensity source volume is opened.
Component IDs are deterministic for a given mask revision and connectivity.
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
from pathlib import Path
import sqlite3
import tempfile

import numpy as np
from scipy import ndimage as ndi

from . import processing as processing
from .display import display_view

CHUNK = 2**20


@contextmanager
def _index(path):
    connection = sqlite3.connect(path)
    try:
        yield connection
    except sqlite3.OperationalError as error:
        if "disk is full" in str(error).lower():
            raise ValueError("Insufficient workspace disk space for the component index. Free disk space and retry.") from error
        raise
    finally:
        # Connection.__exit__ only ends transactions; explicitly close before
        # deleting the temporary directory so Windows can remove the file.
        connection.close()


@contextmanager
def _maps(workspace, mask, label_id, connectivity, bounds):
    cropped = mask[bounds]
    if connectivity == 6:
        with processing._components(workspace, cropped, label_id) as result:
            yield result
        return
    with processing._Scratch(workspace) as scratch:
        binary = scratch.array(cropped.shape, bool)
        output = scratch.array(cropped.shape, np.int64)
        for start, stop in processing._slabs(cropped.shape):
            binary[start:stop] = cropped[start:stop] == label_id
        structure = ndi.generate_binary_structure(3, {18: 2, 26: 3}[connectivity])
        count = ndi.label(binary, structure=structure, output=output)
        yield output, count


def _chunks(array):
    # All component maps are contiguous scratch memmaps. Flattening is a view.
    flat = array.reshape(-1)
    for start in range(0, flat.size, CHUNK):
        yield start, flat[start:start + CHUNK]


def _page_geometry(component_map, component_ids, bounds):
    ids = np.array(sorted(component_ids), dtype=np.int64)
    size = len(ids)
    counts = np.zeros(size, np.int64)
    sums = np.zeros((size, 3), np.float64)
    low = np.full((size, 3), np.iinfo(np.int64).max, np.int64)
    high = np.zeros((size, 3), np.int64)
    occupied = [None] * size
    nz, ny, nx = component_map.shape
    offset = np.array([part.start for part in bounds], dtype=np.int64)
    for start, block in _chunks(component_map):
        linear = np.flatnonzero(np.isin(block, ids))
        if not linear.size:
            continue
        groups = np.searchsorted(ids, block[linear])
        global_linear = linear + start
        coordinates = (global_linear // (ny * nx) + offset[0],
                       (global_linear // nx) % ny + offset[1],
                       global_linear % nx + offset[2])
        counts += np.bincount(groups, minlength=size)
        for axis, values in enumerate(coordinates):
            sums[:, axis] += np.bincount(groups, weights=values, minlength=size)
            np.minimum.at(low[:, axis], groups, values)
            np.maximum.at(high[:, axis], groups, values + 1)
        present, first = np.unique(groups, return_index=True)
        for group, index in zip(present, first):
            if occupied[group] is None:
                occupied[group] = [int(values[index]) for values in coordinates][::-1]
    return {int(component_id): {
        "count": int(counts[index]),
        "bounds": {"min": low[index, ::-1].tolist(), "max": high[index, ::-1].tolist()},
        "centroidXYZ": (sums[index, ::-1] / counts[index]).tolist(),
        "positionXYZ": occupied[index],
    } for index, component_id in enumerate(ids)}


@processing._allocation_errors
def components(workspace, project_id, params=None):
    """List components, ordered by decreasing size, then label and component ID.

    ``centroidXYZ`` and occupied ``positionXYZ`` use zero-based voxel centers.
    ``bounds.max`` is exclusive. Search matches a class name or ``label:id`` key.
    A private disk-backed mask captures one revision before analysis releases
    the workspace lock. ``snapshot_id`` optionally selects frozen labels. Results
    are never persisted, and no source, labels, or undo history are modified.
    """
    params = params or {}
    connectivity = processing._integer(params.get("connectivity", 6), "connectivity")
    if connectivity not in {6, 18, 26}:
        raise ValueError("connectivity must be 6, 18, or 26")
    minimum = processing._integer(params.get("min_size", 1), "minimum component size", 1)
    offset = processing._integer(params.get("offset", 0), "offset", 0)
    limit = processing._integer(params.get("limit", 50), "limit", 1, 500)
    query = str(params.get("query", "")).strip().casefold()
    if len(query) > 200:
        raise ValueError("Component search must be at most 200 characters")
    snapshot_id = params.get("snapshot_id") or None
    with processing._Scratch(workspace) as capture:
        # Hold the lock only while copying the selected label object. The copy
        # is owned by this operation, so atomic edits, snapshot deletion, and
        # project removal cannot invalidate analysis or keep Windows files open.
        with display_view(workspace, project_id, snapshot_id) as view:
            with view.lock:
                project = copy.deepcopy(view.project(project_id))
                classes = project["labels"]
                if params.get("label_id") not in (None, ""):
                    classes = [processing._label(project, params["label_id"])]
                if snapshot_id:
                    project["revision"] = view.snapshot["source_revision"]
                source = view.mask(project_id)
                mask = capture.array(source.shape, np.uint16)
                for start, stop in processing._slabs(source.shape):
                    mask[start:stop] = source[start:stop]
                del source
        mask.flags.writeable = False
        result = _analyze(workspace, project, classes, mask, connectivity, minimum, offset, limit, query)
        if snapshot_id:
            result["snapshot_id"] = snapshot_id
        return result


def _analyze(workspace, project, classes, mask, connectivity, minimum, offset, limit, query):
    """Analyze only captured metadata and an owned mask, without project locks."""
    names = {int(label["id"]): label.get("name", str(label["id"])) for label in classes}
    bounds_by_label = {}
    unfiltered_total = 0
    with tempfile.TemporaryDirectory(prefix=".component-index-", dir=getattr(workspace, "root", None)) as folder:
        with _index(Path(folder) / "index.sqlite") as index:
            index.execute("PRAGMA temp_store=FILE")
            index.execute("PRAGMA cache_size=-8192")
            index.execute("PRAGMA journal_mode=OFF")
            index.execute("PRAGMA synchronous=OFF")
            index.execute("CREATE TABLE components(label_id INTEGER, component_id INTEGER, count INTEGER)")
            for label in classes:
                label_id = int(label["id"])
                bounds = processing._label_bounds(mask, label_id)
                if bounds is None:
                    continue
                bounds_by_label[label_id] = bounds
                with _maps(workspace, mask, label_id, connectivity, bounds) as (component_map, count):
                    unfiltered_total += int(count)
                    with processing._Scratch(workspace) as scratch:
                        counts = scratch.array((count + 1,), np.int64)
                        counts[:] = 0
                        for _, block in _chunks(component_map):
                            ids, local = np.unique(block, return_counts=True)
                            counts[ids] += local
                        name_match = query in names[label_id].casefold()
                        for start in range(1, count + 1, CHUNK):
                            values = counts[start:min(count + 1, start + CHUNK)]
                            selected = np.flatnonzero(values >= minimum)
                            rows = ((label_id, int(i + start), int(values[i])) for i in selected
                                    if not query or name_match or query in f"{label_id}:{i + start}")
                            index.executemany("INSERT INTO components VALUES (?,?,?)", rows)
            total = int(index.execute("SELECT count(*) FROM components").fetchone()[0])
            page = [] if offset >= total else index.execute(
                "SELECT label_id,component_id,count FROM components "
                "ORDER BY count DESC,label_id,component_id LIMIT ? OFFSET ?", (limit, offset)).fetchall()
            selected_by_label = {}
            for label_id, component_id, _ in page:
                selected_by_label.setdefault(label_id, []).append(component_id)
            geometry = {}
            # Recompute only the labels represented on the page. This keeps
            # one class map alive at a time instead of retaining one map
            # for every material, even when their bounding boxes overlap.
            for label_id, component_ids in selected_by_label.items():
                bounds = bounds_by_label[label_id]
                with _maps(workspace, mask, label_id, connectivity, bounds) as (component_map, _):
                    for component_id, record in _page_geometry(component_map, component_ids, bounds).items():
                        geometry[label_id, component_id] = record
            spacing = np.array(project.get("voxel_size", [1, 1, 1]), dtype=np.float64)
            origin = np.array(project.get("origin", [0, 0, 0]), dtype=np.float64)
            records = []
            for label_id, component_id, count in page:
                record = geometry[label_id, component_id]
                records.append({"id": f"{label_id}:{component_id}", "component_id": component_id,
                                "label_id": label_id, "label_name": names[label_id], **record,
                                "physical_volume_nm3": float(count * np.prod(spacing)),
                                "centroid_nm": (origin + np.array(record["centroidXYZ"]) * spacing).tolist()})
            return {"components": records, "total": total, "unfiltered_total": unfiltered_total,
                    "offset": offset, "limit": limit, "revision": project.get("revision", 0),
                    "connectivity": connectivity, "min_size": minimum, "query": query}
