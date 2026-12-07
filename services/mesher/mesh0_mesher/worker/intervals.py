"""One division count per edge class (Wave B PR-B4): the lattice the blocks of one partition share.

Blocks that are swept along different directions meet in faces that are a wall of one block (its source edge times
its layers) and a part of an end of the other (a patch of its source mesh), or a wall of both. The two meshes are
the same there when both blocks take their nodes from one lattice: three perpendicular directions, on each a set of
lines (every coordinate at which a block has a corner, a cap level or the side of the square around a round hole) and
between two neighbouring lines one division count. A block's rectilinear source (quad_source.grid) uses the lines
and counts of its two in-plane directions, its layers those of its sweep direction; whatever a block adds or raises
(a hole needs its square, a circle its divisions, an even count) is recorded here and reaches every other block on
the next round. Lines are only added and counts only raised, so the rounds end.

Blocks whose edges do not all run along the same three perpendicular directions have no common lattice: NoLattice,
and the caller keeps them apart (tetrahedra, or one swept body each with ties).

No gmsh, no OCP: arrays only.
"""
from __future__ import annotations

from typing import Any

import numpy as np

PARALLEL_TOL = 1e-9
MAX_ROUNDS = 12


class NoLattice(Exception):
    """The blocks do not fit one lattice; the message says why."""


class Lattice:
    def __init__(self, tol: float):
        self.tol = float(tol)
        self.dirs: list[np.ndarray] = []           # unit vectors, pairwise perpendicular
        self.lines: list[np.ndarray] = []          # per direction: ascending coordinates along it
        self.counts: list[dict[int, int]] = []     # per direction: {index of the lower line: divisions up to the next}
        self.changed = False

    # ---- directions ----
    def _dir(self, d: np.ndarray) -> tuple[int, float]:
        """(index of the lattice direction parallel to d, +1 or -1: d runs with it or against it)."""
        d = np.asarray(d, dtype=float)
        d = d / np.linalg.norm(d)
        for k, g in enumerate(self.dirs):
            c = float(g @ d)
            if abs(abs(c) - 1.0) < PARALLEL_TOL:
                return k, 1.0 if c > 0 else -1.0
            if abs(c) > PARALLEL_TOL:
                raise NoLattice("the blocks do not lie along one set of three perpendicular directions")
        if len(self.dirs) == 3:
            raise NoLattice("the blocks do not lie along one set of three perpendicular directions")
        self.dirs.append(d.copy())
        self.lines.append(np.zeros(0))
        self.counts.append({})
        self.changed = True
        return len(self.dirs) - 1, 1.0

    def _index(self, k: int, x: float) -> int:
        """The index of the line at x, or -1."""
        lines = self.lines[k]
        if not len(lines):
            return -1
        i = int(np.argmin(np.abs(lines - x)))
        return i if abs(lines[i] - x) <= self.tol else -1

    # ---- what a block asks ----
    def between(self, d: np.ndarray, lo: float, hi: float) -> np.ndarray:
        """The lines strictly between the coordinates lo < hi along d (in d's own sense), ascending."""
        k, sign = self._dir(d)
        a, b = sorted((sign * lo, sign * hi))
        lines = self.lines[k]
        inside = lines[(lines > a + self.tol) & (lines < b - self.tol)]
        return np.sort(sign * inside)

    def count(self, d: np.ndarray, lo: float, hi: float) -> int:
        """The divisions recorded between two neighbouring lines at lo and hi along d (0: none yet)."""
        k, sign = self._dir(d)
        a, b = sorted((sign * lo, sign * hi))
        i = self._index(k, a)
        if i < 0 or i + 1 >= len(self.lines[k]) or abs(self.lines[k][i + 1] - b) > self.tol:
            return 0
        return self.counts[k].get(i, 0)

    # ---- what a block tells ----
    def record(self, d: np.ndarray, lines: Any, counts: Any) -> None:
        """A block's lines along d (ascending in d's sense) and its division count between each two."""
        k, sign = self._dir(d)
        lines = np.asarray(lines, dtype=float) * sign
        counts = [int(n) for n in counts]
        if sign < 0:
            lines, counts = lines[::-1], counts[::-1]
        old = self.lines[k]
        new = [x for x in lines if self._index(k, float(x)) < 0]
        if new:
            merged = np.sort(np.concatenate([old, np.asarray(new)]))
            # the counts of the intervals that were not divided stay
            kept: dict[int, int] = {}
            for i, n in self.counts[k].items():
                j = int(np.argmin(np.abs(merged - old[i])))
                if j + 1 < len(merged) and i + 1 < len(old) and abs(merged[j + 1] - old[i + 1]) <= self.tol:
                    kept[j] = n
            self.lines[k], self.counts[k] = merged, kept
            self.changed = True
        for x0, x1, n in zip(lines[:-1], lines[1:], counts):
            i = self._index(k, float(x0))
            if i < 0 or i + 1 >= len(self.lines[k]) or abs(self.lines[k][i + 1] - x1) > self.tol:
                continue        # a line of another block runs between: this block is built again with it
            if n > self.counts[k].get(i, 0):
                self.counts[k][i] = n
                self.changed = True


class Pin:
    """The lattice as quad_source.grid sees it: in the plane frame of one block's section."""

    def __init__(self, lattice: Lattice):
        self.lattice = lattice

    @staticmethod
    def _world(geo: Any, e: np.ndarray) -> tuple[np.ndarray, float]:
        d = e[0] * geo.eu + e[1] * geo.ev
        return d, float(geo.origin @ d)

    def lines(self, geo: Any, e: np.ndarray, lo: float, hi: float) -> np.ndarray:
        d, off = self._world(geo, e)
        return self.lattice.between(d, lo + off, hi + off) - off

    def count(self, geo: Any, e: np.ndarray, lo: float, hi: float) -> int:
        d, off = self._world(geo, e)
        return self.lattice.count(d, lo + off, hi + off)

    def record(self, geo: Any, e: np.ndarray, lines: Any, counts: Any) -> None:
        d, off = self._world(geo, e)
        self.lattice.record(d, np.asarray(lines, dtype=float) + off, counts)
