"""Immutable candidates. Only approved job seeds are persisted with job artifacts."""

import hashlib
import secrets
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .processing import plane


@dataclass(frozen=True, eq=False)
class Draft:
    target: str
    revision: int
    interval: tuple[int, int]
    origin: dict
    mask: np.ndarray | None = None
    constraints: np.ndarray | None = None
    parent: str | None = None
    job: str | None = None
    scores: Path | None = None
    threshold: float = 0
    correction: str | None = None
    old_threshold: float = 0
    id: str = field(default_factory=lambda: secrets.token_hex(10))

    @property
    def z(self):
        return self.interval[0]

    def info(self):
        result = {
            "id": self.id,
            "target": self.target,
            "parent": self.parent,
            "job": self.job,
            "interval": [i + 1 for i in self.interval],
            "correction": self.correction,
        }
        if self.job:
            result.update(threshold=self.threshold)
        else:
            result.update(
                slice_number=self.z + 1,
                pixels=int(np.count_nonzero(self.mask)),
                method=self.origin.get("method"),
                threshold=self.origin.get("threshold"),
            )
        return result

    def plane(self, axis, index):
        if self.scores:
            scores = np.load(self.scores, mmap_mode="r", allow_pickle=False)
            try:
                return threshold_mask(plane(scores, axis, index), self.threshold)
            finally:
                scores._mmap.close()
        if axis == "z":
            return self.mask if index == self.z else np.zeros_like(self.mask)
        n = self.mask.shape[1 if axis == "y" else 0]
        result = np.zeros((self.origin["depth"], n), bool)
        result[self.z] = self.mask[index] if axis == "y" else self.mask[:, index]
        return result

    @contextmanager
    def planes(self):
        if not self.job:
            yield [(self.z, self.mask)]
            return
        data = np.load(self.scores, mmap_mode="r", allow_pickle=False)
        try:
            yield ((z, threshold_mask(data[z], self.threshold)) for z in range(self.z, self.interval[1] + 1))
        finally:
            data._mmap.close()

    def summarize(self, labels, material_id, locked, dest=None, verify=False):
        added = blocked = collisions = pixels = 0
        checksum = hashlib.sha256()
        with self.planes() as planes:
            for z, mask in planes:
                checksum.update(mask.tobytes())
                pixels += int(mask.sum())
                existing = labels[z][mask]
                added += int(np.count_nonzero(existing == 0))
                collisions += int(np.count_nonzero((existing != 0) & (existing != material_id)))
                if verify and np.any(existing != material_id):
                    raise ValueError("Stored result differs from review. Check History.")
                if locked:
                    blocked += int(np.isin(existing, locked).sum())
                if dest is not None:
                    dest[z][mask] = material_id
        return {
            "added": added,
            "removed": 0,
            "collisions": collisions,
            "locked": blocked,
            "pixels": pixels,
            "interval": [i + 1 for i in self.interval],
            "unprocessed": len(labels) - (self.interval[1] - self.z + 1),
            "checksum": checksum.hexdigest(),
        }


def threshold_mask(scores, threshold):
    return np.isfinite(scores) & (scores != -1e6) & (scores > np.float64(threshold))
