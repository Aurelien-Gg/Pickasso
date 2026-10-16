"""Geometry, durable annotation history and interchange checks on synthetic data."""
import csv
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import mrcfile
import numpy as np
import tifffile

from pickasso.workspace import Workspace, MAX_HISTORY


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = Workspace(self.root / "workspace")
        self.source = self.root / "source.npy"
        self.data = np.arange(5 * 8 * 11, dtype=np.float32).reshape(5, 8, 11)
        np.save(self.source, self.data)
        self.project = self.workspace.import_volume(self.source, voxel_size=[2, 3, 4])
        self.pid = self.project["id"]

    def tearDown(self):
        self.workspace.close()
        self.temp.cleanup()

    def test_import_memmap_and_source_read_only(self):
        volume = self.workspace.volume(self.pid)
        self.assertIsInstance(volume, np.memmap)
        self.assertFalse(volume.flags.writeable)
        np.testing.assert_array_equal(volume, self.data)
        self.assertEqual(self.project["shape"], [5, 8, 11])
        self.assertEqual(self.project["voxel_size"], [2, 3, 4])
        self.workspace.remove(self.pid)
        np.testing.assert_array_equal(np.load(self.source), self.data)

    def test_reopen(self):
        self.workspace.update(self.pid, {"name": "Renamed", "notes": "Persistent notes"})
        self.workspace.close()
        self.workspace = Workspace(self.root / "workspace")
        self.assertEqual(self.workspace.project(self.pid)["name"], "Renamed")
        self.assertTrue(self.workspace.project(self.pid)["can_undo"])
        self.assertEqual(len(self.workspace.state()["projects"]), 1)

    def test_2d_promoted(self):
        path = self.root / "two.npy"
        np.save(path, self.data[0])
        project = self.workspace.import_volume(path)
        self.assertEqual(project["shape"], [1, 8, 11])
        self.assertTrue(project["geometry_assumed"])

    def test_reject_unsafe_array(self):
        for value in (np.array([object()]), np.zeros((1, 2, 3, 4)), np.zeros((0, 2, 3))):
            path = self.root / "bad.npy"
            np.save(path, value)
            with self.assertRaises(ValueError):
                self.workspace.import_volume(path)
        self.assertEqual(len(self.workspace.state()["projects"]), 1)

    def test_mrc_geometry_roundtrip(self):
        path = self.root / "source.mrc"
        with mrcfile.new(path) as output:
            output.set_data(self.data)
            output.voxel_size = (20, 30, 40)
            output.header.origin = (50, -10, 80)
        project = self.workspace.import_volume(path)
        self.assertEqual(project["voxel_size"], [2, 3, 4])
        self.assertEqual(project["origin"], [5, -1, 8])
        mask = np.ones(self.data.shape, np.uint16)
        self.workspace.commit_mask(project["id"], mask, "Test")
        exported = self.workspace.export(project["id"], "mrc")
        with mrcfile.open(exported) as restored:
            np.testing.assert_array_equal(restored.data, mask)
            self.assertAlmostEqual(float(restored.voxel_size.x), 20)
            self.assertAlmostEqual(float(restored.header.origin.y), -10)

    def test_mrc_alternate_axes_and_legacy_origin(self):
        path = self.root / "axes.mrc"
        with mrcfile.new(path) as output:
            output.set_data(self.data.transpose(2, 1, 0).copy())
            output.header.mapc, output.header.mapr, output.header.maps = 3, 2, 1
            # Sampling counts refer to physical axes, not on-disk axes.
            output.header.mx, output.header.my, output.header.mz = 11, 8, 5
            output.voxel_size = (20, 30, 40)
            output.header.nxstart, output.header.nystart, output.header.nzstart = 2, 3, 4
        project = self.workspace.import_volume(path)
        np.testing.assert_array_equal(self.workspace.volume(project["id"]), self.data)
        self.assertEqual(project["origin"], [8, 9, 8])

    def test_tiff_compressed_and_geometry(self):
        path = self.root / "volume.ome.tif"
        tifffile.imwrite(path, self.data, compression="deflate", photometric="minisblack", metadata={"axes": "ZYX", "PhysicalSizeX": 2, "PhysicalSizeY": 3, "PhysicalSizeZ": 4, "PhysicalSizeXUnit": "nm", "PhysicalSizeYUnit": "nm", "PhysicalSizeZUnit": "nm"})
        project = self.workspace.import_volume(path)
        self.assertEqual(project["voxel_size"], [2, 3, 4])
        np.testing.assert_array_equal(self.workspace.volume(project["id"]), self.data)
        path = self.workspace.export(self.pid, "tiff")
        self.assertEqual(tifffile.imread(path).dtype, np.uint16)

    def test_reject_color_tiff(self):
        path = self.root / "rgb.tif"
        tifffile.imwrite(path, np.zeros((9, 10, 3), np.uint8), photometric="rgb")
        with self.assertRaisesRegex(ValueError, "grayscale"):
            self.workspace.import_volume(path)

    def test_patch_metadata_mask_undo_redo_chain(self):
        plane = np.zeros((8, 11), np.uint16)
        plane[2:4, 3:7] = 1
        self.workspace.commit_patch(self.pid, "z", 2, plane, "Brush")
        self.workspace.update(self.pid, {"name": "After brush"})
        full = self.workspace.mask(self.pid).copy()
        full[1] = 1
        self.workspace.commit_mask(self.pid, full, "Fill")
        self.workspace.undo(self.pid)
        np.testing.assert_array_equal(self.workspace.mask(self.pid)[2], plane)
        self.assertFalse(self.workspace.mask(self.pid)[1].any())
        self.workspace.undo(self.pid)
        self.assertEqual(self.workspace.project(self.pid)["name"], "source")
        self.workspace.undo(self.pid)
        self.assertFalse(self.workspace.mask(self.pid).any())
        self.workspace.redo(self.pid)
        self.workspace.redo(self.pid)
        self.workspace.redo(self.pid)
        np.testing.assert_array_equal(self.workspace.mask(self.pid), full)
        self.assertEqual(self.workspace.project(self.pid)["name"], "After brush")

    def test_orthogonal_patch(self):
        plane = np.ones((5, 11), np.uint16)
        self.workspace.commit_patch(self.pid, "y", 3, plane, "Orthogonal")
        np.testing.assert_array_equal(self.workspace.mask(self.pid)[:, 3, :], plane)
        self.assertEqual(np.count_nonzero(self.workspace.mask(self.pid)), 55)
        self.workspace.undo(self.pid)
        self.assertFalse(self.workspace.mask(self.pid).any())

    def test_undo_bounded_and_redo_invalidated(self):
        for index in range(MAX_HISTORY + 4):
            self.workspace.update(self.pid, {"name": f"Revision {index}"})
        directory = self.workspace.projects_dir / self.pid / "snapshots"
        self.assertEqual(len(list(directory.iterdir())), MAX_HISTORY)
        self.workspace.undo(self.pid)
        self.workspace.update(self.pid, {"name": "Branch"})
        self.assertFalse(self.workspace.project(self.pid)["can_redo"])
        with self.assertRaisesRegex(ValueError, "Nothing to redo"):
            self.workspace.redo(self.pid)

    def test_patch_recovers_after_interruption(self):
        plane = np.ones((8, 11), np.uint16)
        real_recover = self.workspace._recover
        def interruption(directory):
            if (directory / ".transaction").exists():
                raise RuntimeError("Simulated process interruption")
            return real_recover(directory)
        with patch.object(self.workspace, "_recover", side_effect=interruption):
            with self.assertRaises(RuntimeError):
                self.workspace.commit_patch(self.pid, "z", 1, plane, "Recoverable stroke")
        self.workspace.close()
        self.workspace = Workspace(self.root / "workspace")
        np.testing.assert_array_equal(self.workspace.mask(self.pid)[1], plane)
        self.assertTrue(self.workspace.project(self.pid)["can_undo"])
        self.workspace.undo(self.pid)
        self.assertFalse(self.workspace.mask(self.pid).any())

    def test_mask_transaction_recovers_after_data_replaced(self):
        import os
        replace = os.replace
        def interrupt_metadata(source, destination):
            if Path(source).parent.name == ".transaction" and Path(source).name == "metadata.json":
                raise RuntimeError("Interrupted between mask and metadata replacement")
            return replace(source, destination)
        with patch("pickasso.workspace.os.replace", side_effect=interrupt_metadata):
            with self.assertRaises(RuntimeError):
                self.workspace.commit_mask(self.pid, np.ones(self.data.shape, np.uint16), "Durable full mask")
        self.workspace.close()
        self.workspace = Workspace(self.root / "workspace")
        self.assertTrue(np.all(self.workspace.mask(self.pid) == 1))
        self.assertEqual(self.workspace.project(self.pid)["revision"], 2)
        self.workspace.undo(self.pid)
        self.assertFalse(self.workspace.mask(self.pid).any())

    def test_validation_is_nonmutating(self):
        invalid = [
            {"name": ""}, {"voxel_size": [1, 0, 1]}, {"voxel_size": [1, float("nan"), 1]},
            {"picks": [{"x": 11, "y": 0, "z": 0}]}, {"picks": [{"x": 1, "y": 1, "z": 1, "class_id": 77}]},
            {"labels": [{"id": 1, "name": "A", "color": "red"}]}, {"source": "/etc/passwd"},
            {"measurements": [{"value": float("inf")}]},
        ]
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.workspace.update(self.pid, data)
        self.assertEqual(self.workspace.project(self.pid)["revision"], 1)
        self.assertFalse(self.workspace.project(self.pid)["can_undo"])

    def test_mask_validation_and_label_creation(self):
        path = self.root / "labels.npy"
        mask = np.zeros(self.data.shape, np.uint16)
        mask[1, 2, 3] = 12
        np.save(path, mask)
        project = self.workspace.import_mask(self.pid, path)
        self.assertEqual([label["id"] for label in project["labels"]], [1, 12])
        with self.assertRaisesRegex(ValueError, "before deleting"):
            self.workspace.update(self.pid, {"labels": project["labels"][:1]})
        self.workspace.undo(self.pid)
        self.assertEqual(len(self.workspace.project(self.pid)["labels"]), 1)
        self.assertFalse(self.workspace.mask(self.pid).any())
        for bad in (np.zeros((1, 2, 3)), np.full(self.data.shape, -.5), np.full(self.data.shape, 65536)):
            np.save(path, bad)
            with self.assertRaises(ValueError):
                self.workspace.import_mask(self.pid, path)

    def test_mask_geometry_rejected(self):
        path = self.root / "wrong.mrc"
        with mrcfile.new(path) as output:
            output.set_data(np.ones(self.data.shape, np.uint16))
            output.voxel_size = (10, 10, 10)
        with self.assertRaisesRegex(ValueError, "spacing/origin"):
            self.workspace.import_mask(self.pid, path)

    def test_csv_and_star_coordinates(self):
        self.workspace.update(self.pid, {"picks": [{"id": "p1", "x": 2, "y": 3, "z": 4, "class_id": 1, "score": .7}]})
        path = self.workspace.export(self.pid, "csv")
        with path.open() as stream:
            record = next(csv.DictReader(stream))
        self.assertEqual([float(record[key]) for key in ("x_nm", "y_nm", "z_nm")], [4, 9, 16])
        self.assertEqual(record["class_name"], "Label 1")
        star = self.workspace.export(self.pid, "star", {"coordinate_base": 1}).read_text()
        self.assertIn("3 4 5 1 0.7", star)
        self.assertIn("1-based XYZ", star)

    def test_portable_project_roundtrip(self):
        self.workspace.update(self.pid, {"notes": "Round-trip", "picks": [{"x": 1, "y": 2, "z": 3, "class_id": 1}]})
        mask = np.ones(self.data.shape, np.uint16)
        self.workspace.commit_mask(self.pid, mask, "Example mask")
        path = self.workspace.export(self.pid, "project")
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(set(archive.namelist()), {"manifest.json", "metadata.json", "volume.npy", "mask.npy"})
        self.source.unlink()
        self.workspace.remove(self.pid)
        restored = self.workspace.import_volume(path)
        np.testing.assert_array_equal(self.workspace.volume(restored["id"]), self.data)
        np.testing.assert_array_equal(self.workspace.mask(restored["id"]), mask)
        self.assertEqual(restored["voxel_size"], [2, 3, 4])
        self.assertEqual(restored["notes"], "Round-trip")
        self.assertEqual(restored["picks"][0]["z"], 3)

    def test_incomplete_archive_rejected(self):
        path = self.root / "bad.pickasso"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("../escape.txt", "malicious")
        with self.assertRaises(ValueError):
            self.workspace.import_volume(path)
        self.assertFalse((self.root / "escape.txt").exists())

    def test_demo_is_explicitly_synthetic_and_deterministic(self):
        first, second = self.workspace.demo(), self.workspace.demo()
        self.assertTrue(first["synthetic"])
        self.assertEqual(len(first["labels"]), 3)
        self.assertGreater(len(first["picks"]), 0)
        np.testing.assert_array_equal(self.workspace.volume(first["id"]), self.workspace.volume(second["id"]))
        self.assertEqual(set(np.unique(self.workspace.mask(first["id"]))), {0, 1, 2, 3})

    def test_path_traversal_rejected(self):
        for value in ("../source", "/etc", "", "A" * 32):
            with self.assertRaises(ValueError):
                self.workspace.project(value)


if __name__ == "__main__":
    unittest.main()
