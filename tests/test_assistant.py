"""Behavior checks for the optional paired-tab workflow. No external service or GPU."""

import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
import pytest

from pickasso import assistant_masks as masks
from pickasso.assistant import Assistant
from pickasso.assistant_bridge import Bridge
from pickasso.assistant_draft import threshold_mask
from pickasso.jobs import TERMINAL, Jobs
from pickasso.server import make_handler
from pickasso.workspace import Workspace


@pytest.fixture
def demo(tmp_path):
    ws = Workspace(tmp_path)
    p = masks.practice(ws)
    jobs = Jobs(ws)
    make_handler(ws, jobs)
    engine = Assistant(ws, jobs, p["id"])
    view = {
        "project": p["id"],
        "revision": p["revision"],
        "axis": "z",
        "xyz": [50, 60, 7],
        "layout": "single",
        "frame": "F",
        "overlay": True,
        "selection": 0,
        "proposal": None,
    }

    def ask(tool, **args):
        args.setdefault("frame", "F")
        result = engine.run(tool, args, view)
        if "proposal" in result:
            view["proposal"] = result["proposal"]["id"]
            view["displayed_review"] = result.get("review")
        if result.get("receipt"):
            view["revision"] = result["receipt"]["revision"]
        return result

    try:
        yield SimpleNamespace(ask=ask, ws=ws, pid=p["id"], jobs=jobs, session=engine, view=view)
    finally:
        jobs.close()
        ws.close()


def proposal(d):
    return d.ask("propose_mask", target="ring", box=[22, 28, 84, 89])["proposal"]["id"]


def wait(d, job):
    for _ in range(240):
        report = d.ask("job_status", job=job)
        if report["status"] in TERMINAL:
            return report
        time.sleep(0.05)
    pytest.fail("Worker did not finish")


def test_writable_state_isolated_and_reversible(demo):
    d = demo
    original = d.ws.mask(d.pid).copy()
    source = d.ws.volume(d.pid).copy()
    first = proposal(d)
    assert np.array_equal(d.session.current.mask, masks.phantom()[1][7])
    d.ask("refine_mask", proposal=first, operation="widen")
    d.ask("refine_mask", proposal=d.view["proposal"], operation="back")
    assert d.session.current.id == first
    summary = d.ask("review_result", new_material="Trial")
    token = summary["review"]
    assert summary["summary"]["added"] == 543
    assert np.array_equal(original, d.ws.mask(d.pid))
    assert d.ws.selections.status(d.pid)["revision"] == 0
    with pytest.raises(ValueError, match="Preview only"):
        d.ask("apply_reviewed", review=token, request_id="one")
    d.session.editable = True
    d.view["displayed_review"] = None
    with pytest.raises(ValueError, match="Preview or revision"):
        d.ask("apply_reviewed", review=token, request_id="one")
    d.view["displayed_review"] = token
    d.ask("apply_reviewed", review=token, request_id="one")
    assert np.sum(d.ws.mask(d.pid) == 3) == 543
    assert d.ask("get_context", receipt="one")["receipt"]["status"] == "complete"
    with pytest.raises(ValueError, match="already recorded"):
        d.ask("apply_reviewed", review=token, request_id="one")
    d.ask("undo_application", application="one", request_id="two")
    assert np.array_equal(original, d.ws.mask(d.pid))
    assert np.array_equal(source, d.ws.volume(d.pid))
    assert len(d.ws.project(d.pid)["labels"]) == 2
    assert Assistant(d.ws, d.jobs, d.pid).receipt("one")["status"] == "complete"


def test_protected_pixels_and_stale_review(demo):
    d = demo
    d.session.editable = True
    d.ask("propose_mask", target="square", method="label", label_id=2)
    blocked = d.ask("review_result", new_material="Copy")
    assert "review" not in blocked and blocked["summary"]["locked"] == 72
    with pytest.raises(ValueError, match="unlocked"):
        d.ask("review_result", material_id=2)
    proposal(d)
    token = d.ask("review_result", material_id=1)["review"]
    d.ws.update(d.pid, {"notes": "manual"})
    with pytest.raises(ValueError, match="Working labels changed"):
        d.ask("apply_reviewed", review=token, request_id="stale")
    assert d.session.receipt("stale") is None


def test_rollback_guards(demo, monkeypatch):
    d = demo
    d.session.editable = True
    proposal(d)
    token = d.ask("review_result", material_id=1)["review"]
    with monkeypatch.context() as m:
        m.setattr("pickasso.assistant.shutil.disk_usage", lambda _: SimpleNamespace(free=1))
        with pytest.raises(ValueError, match="free space"):
            d.ask("apply_reviewed", review=token, request_id="disk")
    d.ask("apply_reviewed", review=token, request_id="saved")
    d.view["revision"] = d.ws.update(d.pid, {"notes": "manual"})["revision"]
    with pytest.raises(ValueError, match="latest change"):
        d.ask("undo_application", application="saved", request_id="undo")


def test_view_and_scope(demo):
    d = demo
    with pytest.raises(ValueError, match="View changed"):
        d.ask("set_view", frame="OLD")
    d.view["snapshot"] = "frozen"
    with pytest.raises(ValueError, match="snapshot"):
        proposal(d)
    d.view["snapshot"] = None
    d.view["axis"] = "x"
    with pytest.raises(ValueError, match="XY"):
        proposal(d)
    data = d.ask("inspect_region", box=[0, 0, 4, 6], neighbours=True)
    assert len(data["tiles"]) == 3 and data["tiles"][0]["voxel_step"] == [1, 1]
    d.view["axis"] = "z"
    assert d.ask("inspect_region", box=[2, 5, 7, 10])["tiles"][0]["origin_uv"] == [2, 10]
    with pytest.raises(ValueError):
        d.ask("inspect_region", box=[0, -1, 3, 4])
    seed = proposal(d)
    with pytest.raises(ValueError, match="Interval"):
        d.ask("propagate_mask", proposal=seed, engine="track", interval=[9, 20])


def test_partial_propagation_and_correction(demo):
    d = demo
    first = proposal(d)
    job = d.ask("propagate_mask", proposal=first, engine="track", interval=[2, 21])["job"]
    status = wait(d, job)
    assert status["coverage"] == [2, 21] and status["anchors"] == [8]
    assert 15 in [item["slice_number"] for item in status["warnings"]]
    d.ask("review_result", job=job)
    assert d.session.mesh(d.view["proposal"])["meshes"]
    d.view["xyz"][2] = 15
    fixed = d.ask("propose_mask", target="ring", box=[22, 28, 84, 89], correct_result=True)["proposal"]["id"]
    next_job = d.ask("propagate_mask", proposal=fixed, engine="track", interval=[15, 21])["job"]
    assert wait(d, next_job)["anchors"] == [8, 16]
    directory = d.jobs.root / next_job
    before = np.load(d.jobs.root / job / "result.npy")
    after = np.load(directory / "result.npy")
    assert np.array_equal(before[:14], after[:14])
    assert not after[0].any() and after[16].any()
    for z in (7, 15):
        frozen = np.load(directory / f"anchor-{z}.npy")
        for t in [-100, 0, 100]:
            assert np.array_equal(frozen, threshold_mask(np.load(directory / "scores.npy")[z], t))
    with pytest.raises(ValueError, match="connected tab"):
        d.jobs.apply(next_job, 1)
    d.ask("review_result", job=next_job, new_material="Output")
    d.session.editable = True
    d.ask("apply_reviewed", review=d.view["displayed_review"], request_id="apply")
    exported = np.load(d.ws.export(d.pid, "npy"))
    assert np.array_equal(exported == 3, after.astype(bool))


def test_mark_constraints_and_stale_version(demo):
    d = demo
    original = proposal(d)
    d.ask("refine_mask", proposal=original, operation="exclude", box=[40, 30, 65, 50])
    with pytest.raises(ValueError, match="Proposal changed"):
        d.ask("refine_mask", proposal=original, operation="widen")
    d.ask("refine_mask", proposal=d.view["proposal"], operation="widen", radius=4)
    assert not d.session.current.mask[30:51, 40:66].any()
    d.ask(
        "refine_mask", proposal=d.view["proposal"], operation="restore", box=[40, 30, 65, 50], other=original
    )
    assert np.array_equal(d.session.current.mask[30:51, 40:66], d.session.drafts[original].mask[30:51, 40:66])
    d.ask("refine_mask", proposal=d.view["proposal"], operation="include", points=[[11, 11], [12, 12]])
    assert d.session.current.mask[11, 11]


def test_pairing_and_cancellation(demo):
    bridge = Bridge(demo.ws, demo.jobs)
    key = "a" * 64
    request = {"tool": "get_context", "args": {}}
    with pytest.raises(ValueError, match="Open a volume"):
        bridge.command(key, request)
    tab = bridge.browser("open", {"project": demo.pid})
    with pytest.raises(ValueError, match="Another tab"):
        bridge.browser("open", {"project": demo.pid})
    code = bridge.command(key, request)["pairing"]
    assert code == hashlib.sha256(key.encode()).hexdigest()[:8]
    with pytest.raises(ValueError, match="expired"):
        bridge.browser("accept", dict(**tab, code="wrong"))
    bridge.browser("accept", dict(**tab, code=code))
    with pytest.raises(ValueError, match="different adapter"):
        bridge.command("b" * 64, request)
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(bridge.command, key, request)
        msg = bridge.browser("poll", tab)
        bridge.command(key, {"cancel": msg["call"]["uid"]})
        assert "Cancelled" in pending.result(timeout=2)["error"]
        pending = pool.submit(bridge.command, key, request)
        bridge.browser("poll", tab)
        bridge.browser("mode", dict(**tab, paused=True))
        assert "permissions changed" in pending.result(timeout=2)["error"]
    bridge.seen -= 40
    with pytest.raises(ValueError, match="expired"):
        bridge.browser("heartbeat", tab)


def test_invalid_engine_and_cancel(demo):
    d = demo
    seed = proposal(d)
    with pytest.raises(ValueError):
        d.ask("propagate_mask", proposal=seed, engine="other")
    d.jobs.worker_python = d.ws.root / "missing"
    with pytest.raises(ValueError, match="Configure"):
        d.ask("propagate_mask", proposal=seed, engine="etsam")
    job = d.ask("propagate_mask", proposal=seed, engine="track")["job"]
    d.ask("cancel_job", job=job)
    assert wait(d, job)["status"] == "cancelled"
    assert not (d.ws.mask(d.pid) == 1).any()
    assert d.session.current.id == seed
