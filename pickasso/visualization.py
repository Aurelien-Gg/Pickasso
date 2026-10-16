"""Bounded, explicitly sampled scalar previews for browser volume rendering.

The source stays read-only. Preview voxels cover the same physical cell extent
as the source; ``origin`` is the first preview voxel's center in XYZ nanometres.
"""
from __future__ import annotations

import base64
import math

import numpy as np


def volume(workspace, project_id, params=None):
    """Return at most 192**3 quantized voxels in contiguous ZYX order.

    Sampling is nearest-center, not an antialiased reconstruction. The reported
    scalar range describes finite sampled values, not a full-volume statistic.
    """
    params = params or {}
    try:
        maximum = float(params.get("max_size", 128))
    except (ValueError, TypeError, OverflowError):
        raise ValueError("max_size must be an integer from 8 to 192") from None
    if not math.isfinite(maximum) or not maximum.is_integer() or not 8 <= maximum <= 192:
        raise ValueError("max_size must be an integer from 8 to 192")
    maximum = int(maximum)
    with workspace.lock:
        project = workspace.project(project_id)
        source = workspace.volume(project_id)
        source_shape = tuple(int(n) for n in source.shape)
        factor = max(1.0, max(source_shape) / maximum)
        shape = tuple(min(maximum, max(1, math.ceil(n / factor))) for n in source_shape)
        indices = [np.minimum(n - 1, np.floor((np.arange(m) + .5) * n / m).astype(np.intp))
                   for n, m in zip(source_shape, shape)]
        values = np.empty(shape, dtype=np.float64)
        # Index the mapped source before conversion: no full-resolution plane
        # or volume copy, and no accidental source-cache reservation.
        for target_z, source_z in enumerate(indices[0]):
            values[target_z] = source[source_z][np.ix_(indices[1], indices[2])]
        finite = np.isfinite(values)
        finite_count = int(np.count_nonzero(finite))
        if finite_count:
            low, high = float(values[finite].min()), float(values[finite].max())
        else:
            low, high = 0.0, 1.0
        data = np.zeros(shape, dtype=np.uint8)
        if high > low:
            scale = max(abs(low), abs(high), 1.0)
            normalized = (values[finite] / scale - low / scale) / (high / scale - low / scale)
            data[finite] = np.rint(np.clip(normalized, 0, 1) * 255).astype(np.uint8)
        elif finite_count:
            # A constant volume remains visible; range still reports its exact
            # scalar value so clients can handle contrast without dividing by 0.
            data[finite] = 255
        spacing = [float(v) for v in project.get("voxel_size", [1, 1, 1])]
        origin = [float(v) for v in project.get("origin", [0, 0, 0])]
        ratios = [n / m for n, m in zip(source_shape[::-1], shape[::-1])]
        preview_spacing = [v * ratio for v, ratio in zip(spacing, ratios)]
        preview_origin = [o + (s - old) / 2 for o, s, old in zip(origin, preview_spacing, spacing)]
        return {
            "data": base64.b64encode(data.tobytes()).decode("ascii"),
            "encoding": "base64", "dtype": "uint8", "order": "ZYX",
            "shapeZYX": list(shape), "spacingXYZ": preview_spacing,
            "origin": preview_origin, "sourceOrigin": origin,
            "sourceShape": list(source_shape), "range": [low, high],
            "min": low, "max": high, "finite_samples": finite_count,
            "sampled": shape != source_shape, "method": "nearest-center",
            "bytes": int(data.nbytes),
        }
