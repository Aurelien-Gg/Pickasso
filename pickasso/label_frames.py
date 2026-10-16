"""Exact, compact label planes for the browser's resident segmentation cache."""
import numpy as np

from .processing import _integer, _selection, plane


def label_frame(workspace, project_id, params):
    """Copy one consistent plane, then encode runs without holding the edit lock.

    RLE stores uint32 exclusive run ends followed by uint16 label IDs. No label
    values are sampled or merged. Noisy planes use ordinary uint16 instead.
    """
    snapshot_id = params.get("snapshot_id") or None
    with workspace.lock:
        project = workspace.project(project_id)
        if not snapshot_id and "revision" in params:
            revision = _integer(params["revision"], "revision", 0)
            if revision != project["revision"]:
                raise ValueError("The labels changed; refresh the label cache.")
        owned = workspace.snapshot_mask(project_id, snapshot_id) if snapshot_id else None
        try:
            mask = owned if owned is not None else workspace.mask(project_id)
            axis, _, index = _selection(mask.shape, params)
            selected = plane(mask, axis, index)
            if selected.size > np.iinfo(np.uint32).max:
                raise ValueError("This label plane exceeds the browser's addressable pixel count; use the bounded overlay preview.")
            pixels = np.array(selected, dtype="<u2", copy=True, order="C")
        finally:
            if owned is not None:
                owned._mmap.close()
        revision = project["revision"]
    return encode_label_frame(pixels, axis, index, revision, snapshot_id)


def encode_label_frame(pixels, axis, index, revision=0, snapshot_id=None):
    """Encode an owned uint16 plane for labels or a read-only result preview."""
    flat = pixels.reshape(-1)
    ends = np.concatenate((np.flatnonzero(flat[1:] != flat[:-1]) + 1, [flat.size]))
    if len(ends) * 6 < pixels.nbytes:
        values = flat[ends - 1].astype("<u2", copy=False)
        payload = ends.astype("<u4").tobytes() + values.tobytes()
        encoding = "rle16"
    else:
        payload, encoding = pixels.tobytes(), "uint16"
    return payload, {"axis": axis, "index": index, "shape": list(pixels.shape),
                     "encoding": encoding, "runs": len(ends) if encoding == "rle16" else 0,
                     "revision": revision, "snapshot_id": snapshot_id}
