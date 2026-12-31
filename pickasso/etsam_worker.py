"""Standalone two-stage ETSAM worker; launched in the model's Python environment.

This is generic volume segmentation. Inputs are read-only, output is a separate
binary NPY artifact, and all model settings and geometry decisions are recorded.
"""
from __future__ import annotations
import gc
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

EXPECTED_COMMIT = "58e8df83c70f4ead81045891a1b34eed2a87a9b4"
CHECKPOINTS = {1: "db2dc46d775a17619e0a657aabaf0636", 2: "170488377f1424be1c431bc7983c21b4"}


def atomic_json(path, value):
    path = Path(path)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")
    os.replace(temp, path)


def crop_bounds(source, first, last):
    """Conservatively remove constant border rows/columns common to sampled slices."""
    import numpy as np
    h, w = source.shape[1:]
    top, bottom, left, right = h, 0, w, 0
    for z in np.unique(np.linspace(first, last, min(last - first + 1, 32), dtype=int)):
        a = np.asarray(source[z], dtype=np.float32)
        if not np.isfinite(a).all():
            raise ValueError(f"Nonfinite intensity values on slice {z + 1}")
        spread = float(np.percentile(a, 98) - np.percentile(a, 2))
        epsilon = max(spread * 1e-5, 1e-8)
        rows = np.flatnonzero(np.std(a, axis=1) > epsilon)
        cols = np.flatnonzero(np.std(a, axis=0) > epsilon)
        if rows.size and cols.size:
            top, bottom = min(top, int(rows[0])), max(bottom, int(rows[-1]) + 1)
            left, right = min(left, int(cols[0])), max(right, int(cols[-1]) + 1)
    if bottom - top < 8 or right - left < 8:
        return [0, h, 0, w]
    return [top, bottom, left, right]


def normalized_frame(source, z, bounds, low=2, high=98):
    import numpy as np
    top, bottom, left, right = bounds
    frame = np.array(source[z, top:bottom, left:right], dtype=np.float32, copy=True)
    if not np.isfinite(frame).all():
        raise ValueError(f"Nonfinite intensity values on slice {z + 1}")
    lo, hi = np.percentile(frame, [low, high])
    if hi <= lo:
        return np.zeros_like(frame)
    return np.clip((frame - lo) / (hi - lo), 0, 1).astype(np.float32)


def pass_orders(first, last, start, direction):
    if direction == "forward":
        return [("Forward", list(range(first, last + 1)))]
    if direction == "backward":
        return [("Backward", list(range(last, first - 1, -1)))]
    return [("Outward +Z", list(range(start, last + 1))),
            ("Outward −Z", list(range(start, first - 1, -1)))]


def monitor_process(parent_pid, ram_gib, stop):
    """Exit on orphaning or sustained RSS/commit overrun; do not leave GPU jobs behind."""
    try:
        import psutil
        process = psutil.Process()
        parent = psutil.Process(parent_pid) if parent_pid else None
    except ImportError:
        process = None
        parent = None
    while not stop.wait(1):
        try:
            if parent_pid and os.name != "nt" and os.getppid() != parent_pid:
                print("Parent process ended; stopping worker", flush=True)
                os._exit(130)
            if parent is not None and not parent.is_running():
                print("Parent process ended; stopping worker", flush=True)
                os._exit(130)
            if process:
                memory = process.memory_info()
                # Windows private/commit is closer to requested process RAM than working set.
                usage = getattr(memory, "private", memory.rss)
            elif sys.platform.startswith("linux"):
                fields = Path("/proc/self/statm").read_text().split()
                usage = int(fields[1]) * os.sysconf("SC_PAGE_SIZE")
            else:
                continue
            if usage > ram_gib * 1024**3:
                print(f"Process memory exceeded {ram_gib:g} GiB. Increase the RAM budget or reduce block size.", flush=True)
                os._exit(137)
        except (OSError, ValueError):
            pass


def run(request):
    import numpy as np
    s = request["settings"]
    started = time.monotonic()
    progress_path = request["progress"]
    def report(message, value=0):
        print(message, flush=True)
        atomic_json(progress_path, {"message": message, "progress": min(.999, max(0., value))})
    report("Checking ETSAM installation and CUDA…")
    repo = Path(request["repo"]).resolve()
    revision = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    if revision != EXPECTED_COMMIT:
        raise ValueError("This adapter requires ETSAM revision " + EXPECTED_COMMIT + "; found " + revision)
    if subprocess.run(["git", "-C", str(repo), "diff", "--quiet", "HEAD"]).returncode:
        raise ValueError("The ETSAM source has tracked modifications. Use a clean pinned checkout.")
    for stage, expected in CHECKPOINTS.items():
        digest = hashlib.md5()
        with (repo / "checkpoints" / f"etsam_stage{stage}_v1.pt").open("rb") as f:
            for chunk in iter(lambda: f.read(1024**2), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise ValueError(f"Stage {stage} checkpoint verification failed")
    sys.path.insert(0, str(repo))
    import torch
    from sam2.build_sam import build_sam2_video_predictor
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is not available in the selected worker Python. Configure a CUDA-capable ETSAM environment.")
    torch.set_num_threads(min(4, os.cpu_count() or 1))
    source = np.load(request["source"], mmap_mode="r", allow_pickle=False)
    first, last = int(s["first"]), int(s["last"])
    start = (first + last) // 2 if s["start"] == "middle" else int(s["start"])
    bounds = crop_bounds(source, first, last) if s["crop_borders"] else [0, source.shape[1], 0, source.shape[2]]
    top, bottom, left, right = bounds
    height, width = bottom - top, right - left
    # Estimate simultaneous normalized frames, scores and resized RGB frames.
    # Runtime monitoring remains active because model allocations vary by version.
    bytes_per_frame = height * width * 4 * 7 + 1024 * 1024 * 3 * 4
    budget = max(0, s["ram_gib"] * 1024**3 - 2.5 * 1024**3)
    safe_block = int(budget // max(bytes_per_frame, 1))
    if safe_block < 2:
        raise ValueError("RAM budget is too small for model initialization and two frames. Increase the RAM budget above 3 GiB.")
    block_size = max(2, min(int(s["block"]), safe_block))
    report(f"Using blocks of {block_size}; crop Y[{top}:{bottom}] X[{left}:{right}]", .01)
    stop = threading.Event()
    threading.Thread(target=monitor_process, args=(request.get("parent_pid"), s["ram_gib"], stop), daemon=True).start()
    predictors = {}
    for stage in (1, 2):
        report(f"Loading stage {stage} model…", .01 + stage * .01)
        predictor = build_sam2_video_predictor(config_file="configs/sam2.1/sam2.1_hiera_b+.yaml", ckpt_path=None,
            device="cpu", apply_postprocessing=False, hydra_overrides_extra=["++model.non_overlap_masks=false"], vos_optimized=False)
        weights = torch.load(repo / "checkpoints" / f"etsam_stage{stage}_v1.pt", map_location="cpu", weights_only=True, mmap=True)["model"]
        predictor.load_state_dict(weights, strict=True)
        del weights
        predictors[stage] = predictor.to("cuda")
    score_path = Path(request["output"]).with_name("scores.npy")
    scores = np.lib.format.open_memmap(score_path, mode="w+", dtype=np.float32, shape=source.shape)
    # Whole-volume disk allocation is streamed; only selected range is populated.
    for z in range(source.shape[0]): scores[z] = -1e6
    orders = pass_orders(first, last, start, s["direction"])
    total = sum(len(order) for _, order in orders)
    done = 0
    grid = np.zeros((height, width), dtype=np.uint8)
    grid[::s["grid"], ::s["grid"]] = 1
    user_seed = None
    if request.get("seed"):
        seed = np.load(request["seed"], allow_pickle=False)
        if seed.shape != source.shape[1:]:
            raise ValueError("Seed geometry differs from the source slice")
        user_seed = (seed[top:bottom, left:right] != 0).astype(np.uint8)
        if not user_seed.any():
            raise ValueError("The user seed is empty after border cropping")

    def predict(video, stage, prompt, decode_prompt=False):
        predictor = predictors[stage]
        result = np.empty(video.shape, dtype=np.float32)
        seen = set()
        with torch.inference_mode(), torch.autocast(device_type="cuda", dtype=torch.bfloat16):
            state = predictor.init_state(video_path=video, offload_video_to_cpu=True, offload_state_to_cpu=True,
                async_loading_frames=False, convert_to_image=False, repeat_channels=True)
            predictor.use_mask_input_as_output_without_sam = not decode_prompt
            predictor.add_new_mask(state, frame_idx=0, obj_id=1, mask=prompt)
            predictor.use_mask_input_as_output_without_sam = True
            for frame, objects, logits in predictor.propagate_in_video(state, start_frame_idx=0):
                if objects != [1] or frame in seen:
                    raise RuntimeError("Unexpected ETSAM frame or object mapping")
                result[frame] = logits[0, 0].float().cpu().numpy()
                seen.add(frame)
        if len(seen) != len(video) or not np.isfinite(result).all():
            raise RuntimeError("ETSAM returned incomplete or nonfinite scores")
        del state
        return result

    def process_order(name, order, initial=None, repair=False):
        nonlocal done
        carry1 = initial
        carry2 = initial
        previous = None
        for offset in range(0, len(order), block_size):
            core = order[offset:offset + block_size]
            indices = ([previous] if previous is not None else []) + core
            context = int(previous is not None)
            video = np.stack([normalized_frame(source, z, bounds, s["p_low"], s["p_high"]) for z in indices])
            report(f"{name}: slices {min(core) + 1}–{max(core) + 1} · stage 1", .04 + .90 * done / max(total, 1))
            stage1 = predict(video, 1, carry1 if carry1 is not None else grid,
                decode_prompt=carry1 is None or (initial is not None and offset == 0 and not request.get("assistant")))
            guidance = np.clip(stage1, -5, 5)
            lo, hi = float(guidance.min()), float(guidance.max())
            if hi > lo: guidance = (guidance - lo) / (hi - lo)
            else: guidance[:] = 0
            report(f"{name}: slices {min(core) + 1}–{max(core) + 1} · stage 2", .04 + .90 * (done + .5 * len(core)) / max(total, 1))
            prompt2 = carry2 if carry2 is not None else (stage1[0] > s["handoff"]).astype(np.uint8)
            stage2 = predict(video + guidance, 2, prompt2)
            # The stage2 prompt frame is passthrough, not an independent prediction.
            if not context: stage2[0] = stage1[0]
            for i, z in enumerate(core):
                if name == "Outward −Z" and z == start:
                    continue
                scores[z, top:bottom, left:right] = stage2[i + context]
            carry1 = (stage1[-1] > s["handoff"]).astype(np.uint8)
            carry2 = (stage2[-1] > s["handoff"]).astype(np.uint8)
            previous = core[-1]
            if not repair: done += len(core)
            del video, stage1, stage2, guidance
            gc.collect()

    for name, order in orders:
        if order: process_order(name, order, initial=user_seed)
    repair_note = "disabled: user seed" if user_seed is not None else "disabled"
    if s["repair_start"] and s["direction"] == "center-out" and user_seed is None:
        distance = min(4, last - start)
        if distance < 1:
            distance = -min(4, start - first)
        if distance:
            seed_z = start + distance
            seed = (scores[seed_z, top:bottom, left:right] > s["handoff"]).astype(np.uint8)
            if seed.any():
                # Only replace the initial slice; intermediate repair scores are disposable.
                indices = list(range(seed_z, start + (-1 if distance > 0 else 1), -1 if distance > 0 else 1))
                video = np.stack([normalized_frame(source, z, bounds, s["p_low"], s["p_high"]) for z in indices])
                report("Repairing the start slice from a propagated neighbor…", .95)
                r1 = predict(video, 1, seed)
                guidance = np.clip(r1, -5, 5)
                lo, hi = guidance.min(), guidance.max()
                guidance = (guidance - lo) / (hi - lo) if hi > lo else np.zeros_like(guidance)
                r2 = predict(video + guidance, 2, seed)
                scores[start, top:bottom, left:right] = r2[-1]
                repair_note = f"repaired from slice {seed_z}"
                del video, r1, r2, guidance
            else:
                repair_note = "skipped: neighboring prediction was empty"
        else:
            repair_note = "skipped: only one selected slice"
    if user_seed is not None and request.get("assistant"):
        scores[start] = np.where(user_seed, 1e5, -1e5)
    scores.flush()
    output = np.lib.format.open_memmap(request["output"], mode="w+", dtype=np.uint8, shape=source.shape)
    report("Writing the completed label volume…", .98)
    selected_count = 0
    for z in range(source.shape[0]):
        output[z] = scores[z] > s["threshold"]
        selected_count += int(output[z].sum())
    output.flush()
    stop.set()
    atomic_json(Path(request["output"]).with_name("provenance.json"), {
        "engine": "ETSAM two-stage", "repo_commit": revision, "checkpoint_md5": CHECKPOINTS,
        "settings": s, "effective_block": block_size, "crop_yxyx": bounds,
        "start_slice": start, "start_repair": repair_note,
        "seed": {"class_id": s.get("seed_label"), "path": request["seed"]} if user_seed is not None else "automatic grid; no user seed",
        "peak_vram_bytes": torch.cuda.max_memory_allocated(), "torch": torch.__version__, "cuda": torch.version.cuda, "device": torch.cuda.get_device_name(),
        "elapsed_seconds": time.monotonic() - started, "selected_voxels": selected_count,
        "memory_policy": "conservative block estimate and 1-second process memory monitoring; not an OS hard cap",
        "geometry": "output in full source ZYX grid; cropped border voxels remain zero",
        "score_path": str(score_path),
    })
    report(f"Completed · {selected_count:,} labeled voxels · {time.monotonic() - started:.1f}s", 1)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: etsam_worker.py request.json")
    run(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
