"""Per-tab commands, separate from selected voxels and working material history."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import shutil
import threading
import time

import numpy as np

from . import assistant_masks as masks
from .assistant_draft import Draft, threshold_mask
from .jobs import _atomic_json, _number
from .workspace import _label


class Assistant:
    def __init__(self, workspace, jobs, project):
        self.workspace, self.jobs, self.pid = workspace, jobs, project
        self.lock = threading.RLock()
        self.editable = False
        self.drafts = {}
        self.current = self.other = self.review = None
        self.owned = set()

    def run(self, tool, args, view, active=lambda: True):
        ws, pid = self.workspace, self.pid
        if view["project"] != pid:
            raise ValueError("Dataset changed. Reconnect.")
        project = ws.project(pid)
        if tool == "get_context" and args.get("receipt") and view["revision"] != project["revision"]:
            return {"receipt": self.receipt(args["receipt"]), "working_revision": project["revision"]}
        if view["revision"] != project["revision"]:
            raise ValueError("Working labels changed. Refresh the project.")
        if tool not in ("get_context", "job_status", "cancel_job") and view["frame"] != args.get("frame"):
            raise ValueError("View changed. Inspect the new frame first.")
        if tool == "get_context":
            data = {k: project[k] for k in ("shape", "voxel_size", "origin", "geometry_assumed")}
            data["materials"] = [
                {k: item[k] for k in ("id", "name", "locked")} for item in project["labels"][:80]
            ]
            data.update(
                editable=self.editable,
                shapes="ZYX, spacing XYZ in nm",
                etsam_configured=bool(self.jobs and self.jobs.capabilities()["etsam"]),
                jobs=self.recent(),
                drafts=[d.info() for d in list(self.drafts.values())[-8:]],
            )
            if args.get("receipt"):
                data["receipt"] = self.receipt(args["receipt"])
            return data
        if tool == "set_view":
            return {}
        if tool == "inspect_region":
            visible = self.current if not view.get("snapshot") and view.get("overlay") else None
            with ws.lock:
                return masks.inspect(ws.volume(pid), view, args, visible, self.other)
        if view.get("snapshot"):
            raise ValueError("Switch from a read-only snapshot to working labels first.")
        return self.edit(tool, args, view, project, active)

    def recent(self):
        if not self.jobs:
            return []
        with self.jobs._condition:
            return [
                {"job": j["id"], "status": j["status"], "engine": j["kind"]}
                for j in reversed(list(self.jobs._records.values()))
                if j["project_id"] == self.pid and (j.get("_assistant") or j["status"] == "completed")
            ][:12]

    def overlay(self, data):
        draft, other = self.current, self.other
        if not draft or draft.id != data["proposal"]:
            raise ValueError("Preview changed")
        axes = data["axis"], data["index"]
        if other and (draft.job is None or other.job is None):
            # A plane correction only has a meaningful difference on its own plane.
            z = draft.z if not draft.job else other.z
            if axes != ("z", z):
                other = None
        result = masks.paint(draft.plane(*axes), other.plane(*axes) if other else None, data.get("outline"))
        result.thumbnail((2048, 2048))
        return {"image": masks.png(result)}

    def edit(self, tool, args, view, project, active):
        if tool == "job_status":
            return self.status(args["job"])
        if tool == "cancel_job":
            if args["job"] not in self.owned:
                raise ValueError("This job was not started in this session.")
            self.jobs.cancel(args["job"])
            return self.status(args["job"])
        if tool in ("apply_reviewed", "undo_application"):
            return self.commit(tool, args, project, view, active)
        z = view["xyz"][2]
        if tool == "review_result":
            if view["layout"] == "3d" and ("new_material" in args or "material_id" in args):
                raise ValueError("Review an XY or linked slice before applying.")
            return self.show_result(args, view, project, active)
        if view["axis"] != "z" or view["layout"] == "3d":
            raise ValueError("Switch to an XY slice before editing.")
        if tool == "propose_mask":
            return self.propose(args, view, project)
        draft = self.current
        if draft is None or args.get("proposal") != draft.id or view.get("proposal") != draft.id:
            raise ValueError("Proposal changed. Inspect the current draft.")
        if draft.revision != project["revision"]:
            raise ValueError("Working labels have changed. Create a fresh proposal.")
        if tool == "refine_mask":
            return self.refine(args, view, project)
        if tool == "propagate_mask":
            if draft.job or draft.z != z:
                raise ValueError("Choose an approved single slice draft on its XY plane.")
            return self.propagate(draft, args, project)
        raise ValueError("Unknown assistant tool")

    def publish(self, draft, view, compare=None, *, images=True):
        if compare is draft:
            compare = None
        data = {"proposal": dict(**draft.info(), compare=compare.id if compare else None)}
        if images:
            with self.workspace.lock:
                data.update(masks.inspect(self.workspace.volume(self.pid), view, {}, draft, compare))
        if compare:
            one, two = (
                item.plane(view["axis"], view["xyz"]["xyz".index(view["axis"])]) for item in (draft, compare)
            )
            data["difference_on_plane"] = {
                "added": int((one & ~two).sum()),
                "removed": int((two & ~one).sum()),
            }
        self.current, self.other, self.review = draft, compare, None
        self.drafts[draft.id] = draft
        while len(self.drafts) > 16 or (
            len(self.drafts) > 2
            and sum(d.mask.nbytes * 2 for d in self.drafts.values() if d.mask is not None) > 128 * 1024**2
        ):
            expired = next(key for key, item in self.drafts.items() if item not in (draft, compare))
            del self.drafts[expired]
        choices = [
            item
            for item in reversed(list(self.drafts.values()))
            if not item.job and item.z == draft.z and item.revision == draft.revision
        ]
        if not draft.job:
            data["alternatives"] = [{"id": d.id, "pixels": int(d.mask.sum())} for d in choices if d != draft][
                :2
            ]
        return data

    def propose(self, args, view, project):
        from .selection import _Planes

        z = view["xyz"][2]
        target = args["target"].strip()
        if not 0 < len(target) <= 250:
            raise ValueError("Describe the target briefly.")
        method = args.get("method", "dark")
        options = {k: v for k, v in args.items() if k != "frame"}
        saved = None
        ws = self.workspace
        with ws.lock:
            if method == "selection":
                selections = ws.selections
                with selections.lock:
                    folder = selections._folder(self.pid)
                    record = selections._read(folder)
                    if view["selection"] != record["revision"]:
                        raise ValueError("Selection changed. Refresh.")
                    saved = _Planes(folder, project["shape"], record["state"]).z(z)
                    options["selection_revision"] = record["revision"]
            if method == "scores":
                job = self.record(args["job"], completed=True)
                values = self.jobs._scores(job)
                try:
                    score = options["threshold"] = _number(args.get("threshold", 0), "threshold", -100, 100)
                    saved = threshold_mask(values[z], score)
                finally:
                    values._mmap.close()
            if method == "label":
                if args.get("label_id") not in {item["id"] for item in project["labels"]}:
                    raise ValueError("Choose an existing material.")
                saved = ws.mask(self.pid)[z] == args["label_id"]
            raw = np.array(ws.volume(self.pid)[z])
        mask, origin = masks.propose(raw, options, saved)
        origin["depth"] = project["shape"][0]
        base = self.current
        if base and (base.revision != project["revision"] or not base.interval[0] <= z <= base.interval[1]):
            base = None
        correction = (base.job or base.correction) if base and args.get("correct_result") else None
        if args.get("correct_result") and not correction:
            raise ValueError("First review the volume you want to correct on this plane.")
        draft = Draft(
            target,
            project["revision"],
            (z, z),
            origin,
            mask,
            np.zeros(mask.shape, np.int8),
            parent=base.id if base else None,
            correction=correction,
            old_threshold=(base.threshold if base.job else base.old_threshold) if base else 0,
        )
        return self.publish(draft, view, base)

    def refine(self, args, view, project):
        base = self.current
        op = args["operation"]
        z = view["xyz"][2]
        if op in ("select", "back", "compare", "restore"):
            key = base.parent if op == "back" else args.get("other")
            other = self.drafts.get(key)
            if not other or other.revision != project["revision"]:
                raise ValueError("That version is no longer available.")
            if op in ("select", "back"):
                if not other.interval[0] <= z <= other.interval[1]:
                    raise ValueError(f"Return to slice {other.z + 1} to select that draft.")
                return self.publish(other, view, base)
            if not other.interval[0] <= z <= other.interval[1]:
                raise ValueError("Choose a version covering this Z plane.")
            if op == "compare":
                return self.publish(base, view, other if self.other != other else None)
        if not base.interval[0] <= z <= base.interval[1]:
            raise ValueError("Go to the draft plane or a processed slice.")
        mask = base.plane("z", z)
        marks = np.zeros(mask.shape, np.int8) if base.job else base.constraints
        spec = dict(base.origin)
        if op == "correct" and base.job:
            spec = {"method": "correction", "depth": len(self.workspace.volume(self.pid))}
        elif op == "threshold":
            if base.job or spec.get("method") not in ("dark", "bright", "grow", "scores"):
                raise ValueError("Use review_result to adjust a volume threshold.")
            spec["threshold"] = args["threshold"]
            if spec["method"] == "scores":
                job = self.record(spec["job"], completed=True)
                scores = self.jobs._scores(job)
                try:
                    saved = threshold_mask(scores[z], _number(spec["threshold"], "threshold", -100, 100))
                finally:
                    scores._mmap.close()
            else:
                saved = None
            with self.workspace.lock:
                mask, spec = masks.propose(self.workspace.volume(self.pid)[z], spec, saved)
            mask[marks != 0] = marks[marks != 0] > 0
        else:
            if op == "end" and not (base.job or base.correction):
                raise ValueError("Mark an endpoint on a propagated volume.")
            mask, marks = masks.refine(mask, args, other.plane("z", z) if op == "restore" else None, marks)
        spec["last_edit"] = {k: v for k, v in args.items() if k != "frame"}
        draft = Draft(
            base.target,
            base.revision,
            (z, z),
            spec,
            mask,
            marks,
            parent=base.id,
            correction=base.job or base.correction,
            old_threshold=base.threshold if base.job else base.old_threshold,
        )
        return self.publish(draft, view, base)

    def record(self, job, completed=False):
        import copy

        if not self.jobs:
            raise ValueError("Jobs unavailable")
        with self.jobs._condition:
            item = copy.deepcopy(self.jobs._record(job))
        if item["project_id"] != self.pid:
            raise ValueError("Job belongs to a different project.")
        if completed and item["status"] != "completed":
            raise ValueError("Only finished results may be reviewed.")
        return item

    def propagate(self, draft, args, project):
        z = draft.z
        first, last = 0, project["shape"][0] - 1
        if first == last:
            raise ValueError("Single-plane volumes support refinement only.")
        if args.get("engine") not in ("track", "etsam"):
            raise ValueError("Choose track or etsam.")
        if not draft.mask.any() and draft.origin.get("last_edit", {}).get("operation") != "end":
            raise ValueError("Empty proposal. Use an explicit end correction instead.")
        if draft.correction:
            parent = self.record(draft.correction, completed=True)["_assistant"]
            first, last = parent["coverage"]
            for k in parent["anchors"]:
                if k < z:
                    first = max(first, k)
                if k > z:
                    last = min(last, k)
            if not draft.mask.any() and not args.get("interval"):
                raise ValueError("Specify an interval to mark background beyond this end.")
        if args.get("interval") is not None:
            lo, hi = args["interval"]
            if not first <= lo - 1 <= z <= hi - 1 <= last:
                raise ValueError(f"Interval must contain slice {z + 1}, within {first + 1}–{last + 1}.")
            first, last = lo - 1, hi - 1
        info = {
            "engine": args["engine"],
            "mask": draft.mask,
            "revision": draft.revision,
            "target": draft.target,
            "parent": draft.correction,
            "parent_threshold": draft.old_threshold,
            "origin": draft.origin,
            "proposal": draft.id,
            "digest": hashlib.sha256(draft.mask.tobytes()).hexdigest(),
        }
        job = self.jobs.submit(
            self.pid, {"first": first, "last": last, "start": z, "block": 8}, assistant=info
        )
        self.owned.add(job["id"])
        self.review = None
        return dict(**self.status(job["id"]), seed=info["digest"], run_interval=[first + 1, last + 1])

    def status(self, job):
        item = self.record(job)
        result = {"job": job, "status": item["status"], "progress": item["progress"], "engine": item["kind"]}
        if item["status"] == "failed":
            result["message"] = "Check Activity for local worker details. Original labels unchanged."
        if item.get("_assistant") and item["status"] == "completed":
            stats = json.loads((self.jobs._directory(job) / "review.json").read_text())
            stats["warning_count"] = len(stats["warnings"])
            stats["warnings"] = stats["warnings"][:20]
            result.update(stats)
        return result

    def show_result(self, args, view, project, active):
        job = args.get("job")
        draft = self.current
        if not job and draft and draft.job:
            job = draft.job
        goto = None
        if job:
            item = self.record(job, completed=True)
            info = item.get("_assistant")
            if not info:
                raise ValueError("Use propose_mask with method scores for a legacy job.")
            if item["source_revision"] != project["revision"]:
                raise ValueError("Labels changed since propagation. Recreate the draft before applying.")
            threshold = _number(
                args.get("threshold", draft.threshold if draft and draft.job == job else 0),
                "score threshold",
                -100,
                100,
            )
            if item["kind"] == "track" and threshold != 0:
                raise ValueError("The local tracker returns binary masks. Choose threshold zero.")
            if not draft or draft.job != job or draft.threshold != threshold:
                draft = Draft(
                    info["target"],
                    project["revision"],
                    tuple(info["coverage"]),
                    {"depth": project["shape"][0], "method": item["kind"]},
                    parent=self.current.id if self.current else None,
                    job=job,
                    scores=self.jobs._directory(job) / "scores.npy",
                    threshold=threshold,
                )
            if args.get("warning") is not None:
                if threshold != 0:
                    raise ValueError("Warning ranks refer to the original result. Review at threshold zero.")
                stats = json.loads((self.jobs._directory(job) / "review.json").read_text())
                rank = _number(args["warning"], "warning", 1, len(stats["warnings"]), True)
                goto = stats["warnings"][rank - 1]["slice_number"]
                view = dict(view, axis="z", xyz=view["xyz"][:2] + [goto - 1])
        if not draft or draft.revision != project["revision"]:
            raise ValueError("Choose a current draft or completed job.")
        if (not draft.job and view["axis"] != "z") or not draft.z <= view["xyz"][2] <= draft.interval[1]:
            goto = draft.z + 1
            view = dict(view, axis="z", xyz=view["xyz"][:2] + [goto - 1])
        data = self.publish(draft, view)
        if job and draft.threshold == 0:
            report = self.status(job)
            data["warnings"] = report["warnings"]
            data["samples"] = report["samples"]
        if goto:
            data["goto"] = goto
        if "new_material" in args or "material_id" in args:
            data.update(self.prepare(draft, project, args, active))
        return data

    def mesh(self, identity):
        draft = self.current
        if not draft or not draft.job or draft.id != identity:
            raise ValueError("Volume preview changed")
        project = self.workspace.project(self.pid)
        result = self.jobs.preview_mesh(
            draft.job, {"label_id": project["labels"][0]["id"], "threshold": draft.threshold, "max_size": 128}
        )
        for mesh in result["meshes"]:
            mesh.update(name="Proposed mask", color="#2ee0d2", label_id=0)
        return result

    def prepare(self, draft, project, args, active):
        if "material_id" in args and "new_material" in args:
            raise ValueError("Choose one destination.")
        definitions = {t["id"]: t for t in project["labels"]}
        create = "new_material" in args
        if create:
            name = args["new_material"].strip()
            if not 0 < len(name) <= 64 or any(
                t["name"].casefold() == name.casefold() for t in definitions.values()
            ):
                raise ValueError("Choose a unique new material name (1–64 characters).")
            if len(definitions) >= 1024:
                raise ValueError("No more material slots.")
            number = next(i for i in range(1, 65536) if i not in definitions)
        else:
            number = args["material_id"]
            if number not in definitions or definitions[number]["locked"]:
                raise ValueError("Choose an existing unlocked material.")
            name = definitions[number]["name"]
        locked = [i for i, t in definitions.items() if t["locked"]]
        ws = self.workspace
        with ws.lock:
            if project["revision"] != ws.project(self.pid)["revision"]:
                raise ValueError("Revision changed before review.")
            summary = draft.summarize(ws.mask(self.pid), number, locked)
        summary.update(name=name, material_id=number, create=create)
        if draft.job:
            folder = self.jobs._directory(draft.job)
            anchors = self.record(draft.job)["_assistant"]["anchors"]
            if not all(
                np.array_equal(
                    draft.plane("z", index), np.load(folder / f"anchor-{index}.npy", allow_pickle=False)
                )
                for index in anchors
            ):
                raise ValueError("Anchor agreement failed. Do not apply.")
            summary["verified_anchors"] = sorted(i + 1 for i in anchors)
        if summary["collisions"] or not summary["added"]:
            return {
                "summary": summary,
                "blocked": "Resolve overlaps with other materials or choose a mask with new voxels.",
            }
        if not active():
            raise ValueError("Review expired")
        token = secrets.token_hex(16)
        self.review = (token, time.monotonic() + 300, draft.id, summary)
        return {"summary": summary, "review": token}

    def receipt_path(self, request_id):
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", request_id):
            raise ValueError("Supply a short unique request_id.")
        digest = hashlib.sha256(request_id.encode()).hexdigest()
        return self.workspace.root / "assistant-receipts" / self.pid / (digest + ".json")

    def receipt(self, request_id):
        path = self.receipt_path(request_id)
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def commit(self, tool, args, project, view, active):
        ws, pid = self.workspace, self.pid
        rid = args["request_id"]
        path = self.receipt_path(rid)
        previous = self.receipt(rid)
        if previous:
            raise ValueError("Request ID already recorded. Use get_context(receipt=...) to check the result.")
        if not self.editable:
            raise ValueError("Preview only. Enable undoable edits in the Codex panel.")
        applying = tool == "apply_reviewed"
        draft = self.current
        if applying:
            if not self.review or args["review"] != self.review[0] or time.monotonic() > self.review[1]:
                raise ValueError("Prepare a new review before applying.")
            if (
                view.get("displayed_review") != args["review"]
                or view["layout"] == "3d"
                or view.get("opacity", 1) <= 0
                or not draft
                or draft.id != self.review[2]
                or view.get("proposal") != draft.id
                or not view["overlay"]
                or draft.revision != project["revision"]
                or not draft.z <= view["xyz"][2] <= draft.interval[1]
            ):
                raise ValueError("Preview or revision changed. Request a fresh review.")
            summary = self.review[3]
        with ws.lock:

            def check():
                if (
                    not active()
                    or not self.editable
                    or ws.project(pid)["revision"] != project["revision"]
                    or ws.tasks.active(pid)
                ):
                    raise ValueError(
                        "Request paused, stale or conflicting with an edit. Check current state."
                    )

            check()
            if shutil.disk_usage(ws.root).free < ws.mask(pid).nbytes * 4 + 32 * 1024**2:
                raise ValueError("Not enough free space to guarantee undo.")
            path.parent.mkdir(parents=True, exist_ok=True)
            receipt = {
                "request_id": rid,
                "status": "pending",
                "source_revision": project["revision"],
                "action": "apply" if applying else "undo",
                "time": time.time(),
            }
            if applying:
                labels = project["labels"].copy()
                number = summary["material_id"]
                if summary["create"]:
                    labels.append(_label(number, summary["name"]))
                with ws._material_copy(pid) as dest:
                    actual = draft.summarize(ws.mask(pid), number, [], dest=dest)
                    if any(actual[k] != summary[k] for k in actual):
                        raise ValueError("Proposal differs from review.")
                    receipt.update(
                        summary=summary,
                        proposal=draft.id,
                        job=draft.job,
                        threshold=draft.threshold,
                        target=draft.target,
                        method=draft.origin.get("method"),
                    )
                    check()
                    _atomic_json(path, receipt)
                    updated = ws.commit_materials(pid, dest, labels, f"Codex add {rid} · {summary['name']}")
                receipt["undo_id"] = ws._meta(pid)["_undo"][-1]
                verified = draft.summarize(ws.mask(pid), number, [], verify=True)
                if verified["checksum"] != summary["checksum"]:
                    raise ValueError("Post-commit verification failed. Check History.")
            else:
                target = self.receipt(args["application"])
                history = ws._meta(pid)["_undo"]
                if (
                    not target
                    or target["action"] != "apply"
                    or target["status"] != "complete"
                    or target["revision"] != project["revision"]
                    or not history
                    or history[-1] != target["undo_id"]
                ):
                    raise ValueError("This application is not the latest change. Check History.")
                receipt["application"] = args["application"]
                _atomic_json(path, receipt)
                updated = ws.undo(pid)
            receipt.update(status="complete", revision=updated["revision"])
            _atomic_json(path, receipt)
            self.current = self.other = self.review = None
            self.drafts.clear()
            return {"receipt": receipt}
