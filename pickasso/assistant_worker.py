"""Bounded local propagation, anchor composition and review diagnostics.

Runs in a subprocess so cancellation and queue ownership match ordinary ETSAM jobs.
"""

import gc
import json
import sys
import time
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi

if __package__:
    from . import etsam_worker as etsam
else:
    import etsam_worker as etsam


def overlap(a, b):
    return 2 * np.count_nonzero(a & b) / max(1, np.count_nonzero(a) + np.count_nonzero(b))


def track(source, seed, start, stop):
    """Propagate supported components. Stop at loss of evidence, never search a distant region."""
    if start == stop:
        return
    step = 1 if stop > start else -1
    prev = seed.astype(bool)
    neighbourhood = ndi.binary_dilation(prev, iterations=5) & ~prev
    if not neighbourhood.any() or not prev.any():
        raise ValueError("Tracking needs foreground and surrounding context.")
    frame = ndi.gaussian_filter(np.array(source[start], dtype=float), 0.7)
    inside, outside = np.median(frame[prev]), np.median(frame[neighbourhood])
    if not np.isfinite([inside, outside]).all() or inside == outside:
        raise ValueError("No contrast at the selected feature. Use another anchor.")
    sign = 1 if inside > outside else -1
    level = (inside + outside) * 0.5
    for z in range(start + step, stop + step, step):
        if prev.any():
            frame = ndi.gaussian_filter(np.array(source[z], dtype=np.float32), 0.7)
            possible = (frame - level) * sign > 0
            near = ndi.binary_dilation(prev, iterations=4)
            labels, _ = ndi.label(possible & near, np.ones((3, 3)))
            hits = np.bincount(labels[ndi.binary_dilation(prev)], minlength=int(labels.max()) + 1)
            keep = hits >= 3
            keep[0] = False
            nxt = keep[labels]
            if nxt.sum() < prev.sum() * 0.12 or nxt.sum() > prev.sum() * 2.8:
                nxt[:] = False
            prev = nxt
        yield z, prev


def analyse(output, first, last, anchors, disagreement, block):
    """Relative outliers prioritise review. Scores are not probabilities."""
    rows, changes = [], []
    prev = None
    for z in range(first, last + 1):
        mask = output[z].astype(bool)
        n = int(mask.sum())
        centre = ndi.center_of_mass(mask) if n else None
        components = ndi.label(mask, np.ones((3, 3)))[1]
        reasons, rank = [], 0.0
        if prev is not None:
            old, count, c, k = prev
            if n and count:
                change = 1 - overlap(mask, old)
                changes.append(change)
                if min(n, count) / max(n, count) < 0.6:
                    reasons.append("area jump")
                if np.linalg.norm(np.subtract(centre, c)) > max(3, np.sqrt(count) * 0.3):
                    reasons.append("centroid jump")
                if abs(k - components) >= max(2, k):
                    reasons.append("component count changed")
                if change > 0.35 and block and any(abs(z - a) % block in (0, 1) for a in anchors):
                    reasons.append("near block handoff")
                rank += change
            elif bool(n) != bool(count):
                reasons.append("appearance or loss, check natural end")
                rank += 1
        if n and (mask[[0, -1]].any() or mask[:, [0, -1]].any()):
            reasons.append("touches edge")
        if disagreement.get(z, 0) > 0.3:
            reasons.append("opposing tracks disagree")
            rank += disagreement[z]
        rows.append({"slice_number": z + 1, "pixels": n, "reasons": reasons, "rank": rank})
        prev = mask, n, centre, components
    median = np.median(changes) if changes else 0
    cutoff = max(0.4, min(0.8, median * 2))
    for row in rows:
        if row["rank"] > cutoff and not row["reasons"]:
            row["reasons"].append("low adjacent overlap")
        row["rank"] = round(float(row["rank"] + 0.35 * len(row["reasons"])), 3)
    issues = sorted((r for r in rows if r["reasons"]), key=lambda r: -r["rank"])
    return {
        "warnings": issues,
        "samples": sorted({int(z) + 1 for z in np.linspace(first, last, 7)}),
        "coverage": [first + 1, last + 1],
        "anchors": [a + 1 for a in anchors],
        "voxel_count": sum(row["pixels"] for row in rows),
    }


def run(request):
    started = time.monotonic()
    info, s = request["assistant"], request["settings"]
    folder = Path(request["output"]).parent
    path = folder / "scores.npy"
    source = np.load(request["source"], mmap_mode="r", allow_pickle=False)
    start = s["start"]
    seed = np.load(request["seed"], allow_pickle=False).astype(bool)
    first, last = info["coverage"]
    a, b = s["first"], s["last"]
    anchors = sorted(info["anchors"])

    def report(msg, progress):
        etsam.atomic_json(request["progress"], {"message": msg, "progress": progress})

    if info["engine"] == "etsam" and seed.any():
        try:
            etsam.run(request)
        except RuntimeError as exc:
            if "out of memory" not in str(exc).lower() or s["block"] <= 2:
                raise
            s["block"] = max(2, s["block"] // 2)
            report("Retrying with smaller GPU blocks", 0)
        if not (folder / "provenance.json").exists():
            import torch

            gc.collect()
            torch.cuda.empty_cache()
            etsam.run(request)
        scores = np.load(path, mmap_mode="r+", allow_pickle=False)
    else:
        scores = np.lib.format.open_memmap(path, mode="w+", dtype=np.float32, shape=source.shape)
        for z in range(len(scores)):
            scores[z] = -1e6
        if seed.any():
            done = 0
            for stop in (a, b):
                for z, mask in track(source, seed, start, stop):
                    scores[z] = np.where(mask, 1e5, -1e5)
                    done += 1
                    if done % 5 == 1:
                        report(f"Tracking slice {z + 1}", 0.85 * done / max(1, b - a))
        else:
            scores[a : b + 1] = -1e5
        etsam.atomic_json(
            folder / "provenance.json",
            {"engine": "Local adjacent tracking" if seed.any() else "Explicit end", "settings": s},
        )
    report("Checking frozen anchors and continuity", 0.97)
    disagreement = {}
    if info.get("parent"):
        parent = folder.parent / info["parent"]
        original = np.load(parent / "scores.npy", mmap_mode="r", allow_pickle=False)
        for z in range(first, last + 1):
            if z < a or z > b:
                scores[z] = np.where(original[z] > info["parent_threshold"], 1e5, -1e5)
        # Keep the new anchor's prediction and flag disagreements with the opposite track.
        for edge in {a, b}.intersection(anchors) - {start}:
            old = np.load(folder / f"anchor-{edge}.npy", allow_pickle=False).astype(bool)
            if old.any():
                try:
                    for z, mask in track(source, old, edge, start):
                        other = scores[z] > 0
                        if z != start and (mask.any() or other.any()):
                            disagreement[z] = 1 - overlap(mask, other)
                except ValueError:
                    disagreement[edge] = 1.0
    for z in anchors:
        frozen = np.load(folder / f"anchor-{z}.npy", allow_pickle=False)
        scores[z] = np.where(frozen, 1e5, -1e5)
    scores.flush()
    output = np.lib.format.open_memmap(request["output"], mode="w+", dtype=np.uint8, shape=source.shape)
    for z in range(len(output)):
        if first <= z <= last and (not np.isfinite(scores[z]).all() or (scores[z] == -1e6).any()):
            raise ValueError("Incomplete score plane in requested interval")
        output[z] = scores[z] > 0.0
    output.flush()
    summary = analyse(
        output, first, last, anchors, disagreement, s["block"] if info["engine"] == "etsam" else None
    )
    summary.update(elapsed_seconds=time.monotonic() - started, threshold=0)
    etsam.atomic_json(folder / "review.json", summary)
    report("Draft ready for review", 1.0)


if __name__ == "__main__":
    run(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
