"""Compare engines on the same synthetic XY anchor. Writes only temporary workspace data."""

import argparse
import json
import tempfile
import time

import numpy as np
from scipy import ndimage as ndi

from pickasso.assistant_masks import phantom, practice, propose
from pickasso.jobs import TERMINAL, Jobs
from pickasso.workspace import Workspace


def metrics(pred, truth, other, seed):
    indices = ~np.isin(np.arange(len(pred)), seed)
    p, t = pred[indices].astype(bool), truth[indices]

    def edge(mask):
        return mask & ~ndi.binary_erosion(mask, structure=np.ones((1, 3, 3)))

    def matched(a, b):
        # One in-plane voxel corresponds to 1 nm in the phantom.
        nearby = ndi.binary_dilation(b, structure=ndi.generate_binary_structure(3, 1)[1:2])
        return round(int((a & nearby).sum()) / max(1, int(a.sum())), 4)

    pe, te = edge(p), edge(t)
    return {
        "boundary_precision_1nm": matched(pe, te),
        "boundary_recall_1nm": matched(te, pe),
        "dice": round(2 * int((p & t).sum()) / int(p.sum() + t.sum()), 4),
        "missing_slices": [int(z) + 1 for z in range(len(pred)) if truth[z].any() and not pred[z].any()],
        "empty_false_positives": int(p[~t.any(axis=(1, 2))].sum()),
        "neighbour_voxels": int((p & other[indices]).sum()),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--gpu", action="store_true")
    args = parser.parse_args()
    src, truth, other = phantom()
    seed, _ = propose(src[7], {"box": [22, 28, 84, 89]})
    results = {"repeat": metrics(np.broadcast_to(seed, truth.shape), truth, other, 7)}
    with tempfile.TemporaryDirectory() as tmp:
        ws = Workspace(tmp)
        p = practice(ws)
        jobs = Jobs(ws)
        try:
            for engine in ["track", "etsam"] if args.gpu else ["track"]:
                record = jobs.submit(
                    p["id"],
                    {"start": 7, "block": 4},
                    assistant={"engine": engine, "mask": seed, "revision": p["revision"]},
                )
                folder = jobs.root / record["id"]
                deadline = time.monotonic() + 360
                while record["status"] not in TERMINAL:
                    if time.monotonic() > deadline:
                        raise TimeoutError()
                    time.sleep(0.25)
                    record = jobs.list()[0]
                assert record["status"] == "completed", record["error"]
                prediction = np.load(folder / "result.npy")
                assert np.array_equal(prediction[7], seed)
                result = metrics(prediction, truth, other, 7)
                stats = json.loads((folder / "review.json").read_text())
                prov = json.loads((folder / "provenance.json").read_text())
                result.update(
                    seconds=round(stats["elapsed_seconds"], 2),
                    peak_vram_bytes=prov.get("peak_vram_bytes"),
                    flagged=[v["slice_number"] for v in stats["warnings"]],
                )
                results[engine] = result
                if engine == "track":
                    correction, _ = propose(src[15], {"box": [22, 28, 84, 89]})
                    rerun = jobs.submit(
                        p["id"],
                        {"start": 15, "first": 14, "last": 20},
                        assistant={
                            "engine": "track",
                            "mask": correction,
                            "revision": p["revision"],
                            "parent": record["id"],
                            "parent_threshold": 0,
                        },
                    )
                    while rerun["status"] not in TERMINAL:
                        if time.monotonic() > deadline:
                            raise TimeoutError()
                        time.sleep(0.2)
                        rerun = next(row for row in jobs.list() if row["id"] == rerun["id"])
                    assert rerun["status"] == "completed", rerun["error"]
                    corrected = np.load(jobs.root / rerun["id"] / "result.npy")
                    assert np.array_equal(corrected[:14], prediction[:14]) and np.array_equal(
                        corrected[15], correction
                    )
                    results["corrected"] = metrics(corrected, truth, other, [7, 15])
                print(json.dumps(results), flush=True)
        finally:
            jobs.close()
            ws.close()


if __name__ == "__main__":
    main()
