"""Read-only views of saved label objects for rendering and inspection."""
from contextlib import contextmanager
import math

from .processing import _integer


class SnapshotView:
    def __init__(self, workspace, project_id, snapshot, mask):
        self.workspace, self.project_id = workspace, project_id
        self.snapshot, self.array = snapshot, mask
        self.lock, self.root = workspace.lock, workspace.root

    def project(self, project_id):
        project = self.workspace.project(project_id)
        project.update({key: self.snapshot[key] for key in
                        ("labels", "shape", "voxel_size", "origin", "geometry_assumed")})
        return project

    def mask(self, project_id):
        return self.array

    def __getattr__(self, name):
        return getattr(self.workspace, name)


@contextmanager
def display_view(workspace, project_id, snapshot_id=None):
    if not snapshot_id:
        yield workspace
        return
    with workspace.lock:
        snapshot = workspace.label_snapshot(project_id, snapshot_id)
        array = workspace.snapshot_mask(project_id, snapshot_id)
        try:
            yield SnapshotView(workspace, project_id, snapshot, array)
        finally:
            array._mmap.close()


def probe(workspace, project_id, params):
    with workspace.lock:
        project = workspace.project(project_id)
        xyz = [_integer(params.get(axis), axis, 0, project["shape"][2-i]-1)
               for i, axis in enumerate("xyz")]
        index = tuple(reversed(xyz))
        value = float(workspace.volume(project_id)[index])
        label_id = int(workspace.mask(project_id)[index])
        label = next((label for label in project["labels"] if label["id"] == label_id), None)
        return {"voxel": xyz, "physical_nm": [o + x * s for o, x, s in
                 zip(project["origin"], xyz, project["voxel_size"])],
                "intensity": value if math.isfinite(value) else None,
                "label_id": label_id, "label_name": label["name"] if label else "Background"}
