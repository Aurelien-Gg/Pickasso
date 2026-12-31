"""Native-grid image tools for Pickasso's optional conversational interface."""

import base64
import io
import math

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage as ndi

from .processing import _integer, plane
from .workspace import _label


def phantom():
    z, y, x = np.indices((21, 112, 168))
    r = np.hypot(x - 48 - z * 0.65, y - 63 + z * 0.32)
    ring = (abs(r - (22 - 0.045 * (z - 10) ** 2)) <= 2) & (z > 1) & (z < 19)
    other = np.abs(np.hypot(x - 107, y - 58) - 19) <= 2
    data = np.random.default_rng(29).normal(130, 9, z.shape)
    data -= ring * np.where(z == 14, 23, 83) + other * 83
    data[:, 82:91, 137:145] = 242
    data[:, 20:24, 14:34] -= 55
    return data.astype(np.float32), ring, other


def practice(workspace):
    source, _, _ = phantom()
    labels = [_label(1, "Practice"), {**_label(2, "Protected"), "locked": True}]
    mask = np.zeros_like(source, dtype=np.uint16)
    mask[:, 82:91, 137:145] = 2
    with workspace.lock:
        return workspace._new_project(
            source,
            {"voxel_size": [1.0, 1.0, 2.5], "origin": [0.0, 0.0, 0.0], "geometry_assumed": False},
            "synthetic://pickasso-rings",
            "Ring study · synthetic",
            {
                "synthetic": True,
                "labels": labels,
                "notes": "Synthetic practice. Start on slice 8, left ring wall.",
            },
            mask,
        )


def region(shape, box):
    h, w = shape
    if box is None:
        box = [0, 0, w - 1, h - 1]
    if len(box) != 4:
        raise ValueError("Expected an inclusive box [u0,v0,u1,v1]")
    x, y, r, b = [_integer(v, "box coordinate", 0, bound - 1) for v, bound in zip(box, (w, h, w, h))]
    if x > r or y > b:
        raise ValueError("Box is inverted")
    return (slice(y, b + 1), slice(x, r + 1)), [x, y, r, b]


def png(image):
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def paint(mask, other=None, outline=False):
    rgba = np.zeros((*mask.shape, 4), dtype=np.uint8)
    rgba[mask] = (46, 224, 210, 175)
    if other is not None:
        rgba[mask & ~other] = (130, 255, 92, 225)
        rgba[other & ~mask] = (255, 90, 121, 225)
    if outline:
        rgba[ndi.binary_erosion(mask)] = 0
    return Image.fromarray(rgba)


def inspect(source, view, args, proposal, other):
    axis = view["axis"]
    index = view["xyz"]["xyz".index(axis)]
    depth = source.shape["zyx".index(axis)]
    images, tiles = [], []
    for i in [index, index - 1, index + 1] if args.get("neighbours") else [index]:
        if not 0 <= i < depth:
            continue
        raw = plane(source, axis, i)
        crop, box = region(raw.shape, args.get("box"))
        data = np.asarray(raw[crop], dtype=float)
        if axis == "z":
            data = data[::-1]
        finite = data[np.isfinite(data)]
        if not finite.size:
            raise ValueError("No finite intensities in crop")
        lo, hi = np.percentile(finite, [1, 99])
        if hi <= lo:
            lo, hi = finite.min(), finite.max()
        gray = np.clip((data - lo) * (255 / max(hi - lo, 1e-20)), 0, 255)
        img = Image.fromarray(np.nan_to_num(gray).astype(np.uint8))
        img.thumbnail((896, 896))
        images.append(png(img))
        tile = {
            "axis": axis,
            "slice_number": i + 1,
            "box": box,
            "size": img.size,
            "origin_uv": [box[0], box[3] if axis == "z" else box[1]],
            "voxel_step": [
                data.shape[1] / img.width,
                (-1 if axis == "z" else 1) * data.shape[0] / img.height,
            ],
            "display_range": [float(lo), float(hi)],
            "mean": float(finite.mean()),
            "images": ["source"],
        }
        if proposal is not None:
            mask = proposal.plane(axis, i)[crop]
            before = other.plane(axis, i)[crop] if other else None
            overlay = paint(mask, before)
            if axis == "z":
                overlay = overlay.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            images.append(png(Image.alpha_composite(img.convert("RGBA"), overlay.resize(img.size))))
            tile.update(mask_pixels=int(mask.sum()), images=["source", "proposal"])
        tiles.append(tile)
    return {
        "tiles": tiles,
        "_images": images,
        "legend": "Native source planes, independent contrast, no averaging. Teal proposal, lime added, pink removed. Native uv = origin + (pixel+0.5)*step - sign(step)*0.5.",
    }


def choose_component(candidate, point, all_matching):
    labels, count = ndi.label(candidate, structure=np.ones((3, 3)))
    if not count:
        raise ValueError("No component matched. Adjust the region or threshold.")
    if all_matching:
        return candidate
    if point is None:
        chosen = np.argmax(np.bincount(labels.ravel())[1:]) + 1
    else:
        x, y = point
        chosen = labels[y, x]
        if not chosen:
            # Permit a small error in pointing at a line. Never silently jump across the plane.
            ys, xs = np.nonzero(candidate)
            distance = (xs - x) ** 2 + (ys - y) ** 2
            near = distance.argmin()
            if distance[near] > 36:
                raise ValueError("Point misses the feature. Mark a point on it or use a tighter box.")
            chosen = labels[ys[near], xs[near]]
    return labels == chosen


def propose(raw, args, saved=None):
    from skimage.filters import threshold_otsu

    crop, box = region(raw.shape, args.get("box"))
    method = args.get("method", "dark")
    point = args.get("point")
    if point is not None:
        if len(point) != 2:
            raise ValueError("Expected XY point")
        x, y = [_integer(n, "point", lo, hi) for n, lo, hi in zip(point, box[:2], box[2:])]
        point = (x - box[0], y - box[1])
    data = np.array(raw[crop], dtype=np.float64)
    value = args.get("threshold")
    if value is not None and not math.isfinite(value):
        raise ValueError("Threshold must be finite")
    if saved is not None:
        candidate = saved[crop].astype(bool)
    else:
        if not np.isfinite(data).all():
            raise ValueError("Choose an area with finite intensities.")
        smooth = ndi.gaussian_filter(data, 0.7)
        if method == "grow":
            if point is None:
                raise ValueError("Growth requires a point.")
            if value is None:
                value = float(np.std(smooth) * 0.5)
            if value < 0:
                raise ValueError("Tolerance must be positive")
            candidate = abs(smooth - smooth[point[1], point[0]]) <= value
        elif method in ("dark", "bright"):
            if value is None:
                value = float(threshold_otsu(smooth))
            candidate = smooth < value if method == "dark" else smooth > value
        else:
            raise ValueError("Unknown proposal method or missing input")
    output = np.zeros(raw.shape, bool)
    output[crop] = choose_component(candidate, point, args.get("all_matching", False))
    return output, {**args, "box": box, "threshold": value}


def refine(mask, args, other, constraints):
    crop, _ = region(mask.shape, args.get("box"))
    op = args["operation"]
    radius = _integer(args.get("radius", 1), "radius", 1, 80)
    updated = mask.copy()
    marks = constraints.copy()
    if op in ("include", "exclude"):
        points = args.get("points")
        if points:
            if len(points) > 4096:
                raise ValueError("Too many points")
            line = Image.new("1", mask.shape[::-1])
            draw = ImageDraw.Draw(line)
            coords = [
                (_integer(x, "x", 0, mask.shape[1] - 1), _integer(y, "y", 0, mask.shape[0] - 1))
                for x, y in points
            ]
            draw.line(coords, fill=1, width=2 * radius + 1, joint="curve")
            for x, y in coords:
                draw.ellipse([x - radius, y - radius, x + radius, y + radius], fill=1)
            marks[crop][np.asarray(line)[crop]] = 1 if op == "include" else -1
        elif args.get("box"):
            marks[crop] = 1 if op == "include" else -1
        else:
            raise ValueError("Specify a stroke or an explicit box.")
    elif op == "restore" and other is not None:
        updated[crop] = other[crop]
        marks[crop] = np.where(other[crop], 1, -1)
    elif op == "widen":
        updated[crop] = ndi.binary_dilation(mask, iterations=radius)[crop]
    elif op == "tighten":
        updated[crop] = ndi.binary_erosion(mask, iterations=radius)[crop]
    elif op == "fill":
        updated[crop] = ndi.binary_fill_holes(mask)[crop]
    elif op == "end":
        updated[:] = False
        marks[:] = -1
    else:
        raise ValueError("Unknown operation or missing reference")
    updated[marks != 0] = marks[marks != 0] > 0
    return updated, marks
