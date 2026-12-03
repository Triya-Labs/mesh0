"""Resolve corpus locators to entity tags of a GeometryTopology (optionally with its viewport tessellation).

Input (stdin JSON):
    {"topology": {...} | "topology.json", "tessellation": "tess.m0b" (optional),
     "locators": {"top_face": {"dim": 2, "point": [x,y,z], "normal": [0,0,1]}, ...},
     "tol_rel": 1e-3, "snap_rel": 0.02}
Output: the common report plus "tags": {name: tag or null} and "details": {name: {...}}.

Implements the one locator rule pinned in tests/agentic/README.md, line for line with the reference
implementation tests/agentic/harness/locate.ts (tol = 1e-3 x diagonal, snap = 2 % of the diagonal):
  dim 0      the vertex within tol of the point (exactly one).
  dim 1 / 2  the edge / face closest to the point on the tessellation (edge polyline segment pairs, face triangles).
             With `normal` (faces), faces within snap whose normal at the closest triangle (mean of its vertex normals,
             else the geometric normal) has dot >= 0.9 with it are kept; if none, the sign is ignored. The closest must
             be within snap and the runner-up farther by more than tol, else ambiguous.
  dim 3      the body (bbox grown by tol) whose tessellated boundary contains the point by ray parity; several is an
             error; none: the body with the closest centroid, the runner-up farther by more than tol.
  No tessellation: dims 1 / 2 need exactly one entity whose bbox (grown by tol) contains the point; dim 3 takes the
             one body whose bbox contains the point, else the closest centroid.
Zero or several matches are a failed check, never a guess.
"""
from __future__ import annotations

from typing import Any

import numpy as np

from .common import Report, cli, load_json_arg, point_segment_distance, point_triangle_distance, read_m0b

_DIR = np.array([0.5773, 0.5774 + 1e-3, 0.5775 + 2e-3])
RAY = _DIR / np.linalg.norm(_DIR)


class LocateError(Exception):
    pass


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / (n or 1.0)


def _in_box(bb: list[float] | None, p: np.ndarray, tol: float) -> bool:
    return bool(bb) and len(bb) >= 6 and all(bb[i] - tol <= p[i] <= bb[i + 3] + tol for i in range(3))


class Geometry:
    def __init__(self, topo: dict[str, Any], tess: Any = None, tol_rel: float = 1e-3, snap_rel: float = 0.02):
        self.topo = topo
        self.diag = float(topo["diagonal"])
        self.tol = tol_rel * self.diag
        self.snap = max(self.tol, snap_rel * self.diag)
        self.faces: list[tuple[int, np.ndarray, np.ndarray]] = []   # (tag, (T,3,3) triangles, (T,3,3) vertex normals)
        self.edges: list[tuple[int, np.ndarray]] = []               # (tag, (S,2,3) segments)
        self.has_tess = False
        if tess is not None:
            bufs, meta = read_m0b(tess) if not isinstance(tess, tuple) else tess
            pos = bufs["positions"].astype(np.float64).reshape(-1, 3)
            nrm = bufs["normals"].astype(np.float64).reshape(-1, 3) if "normals" in bufs else np.zeros_like(pos)
            idx = bufs["indices"].astype(np.int64)
            for fr in meta.get("faces", []):
                tri = idx[fr["start"]:fr["start"] + fr["count"]]
                tri = tri[: len(tri) // 3 * 3].reshape(-1, 3)
                self.faces.append((int(fr["tag"]), pos[tri], nrm[tri]))
            epos = bufs["edgePositions"].astype(np.float64).reshape(-1, 3)
            for er in meta.get("edges", []):
                seg = epos[er["start"]:er["start"] + er["count"]]
                seg = seg[: len(seg) // 2 * 2].reshape(-1, 2, 3)
                self.edges.append((int(er["tag"]), seg))
            self.has_tess = True

    # --- distances ----------------------------------------------------------------------------------------------
    def face_hits(self, p: np.ndarray) -> list[dict[str, Any]]:
        out = []
        for tag, tris, nrms in self.faces:
            if len(tris) == 0:
                out.append({"tag": tag, "distance": np.inf, "normal": np.zeros(3)})
                continue
            P = np.repeat(p[None, :], len(tris), axis=0)
            d = point_triangle_distance(P, tris[:, 0], tris[:, 1], tris[:, 2])
            k = int(np.argmin(d))
            avg = nrms[k].sum(axis=0)
            n = _unit(avg) if np.linalg.norm(avg) > 1e-12 else _unit(np.cross(tris[k, 1] - tris[k, 0], tris[k, 2] - tris[k, 0]))
            out.append({"tag": tag, "distance": float(d[k]), "normal": n})
        return out

    def edge_hits(self, p: np.ndarray) -> list[dict[str, Any]]:
        out = []
        for tag, segs in self.edges:
            if len(segs) == 0:
                out.append({"tag": tag, "distance": np.inf})
                continue
            P = np.repeat(p[None, :], len(segs), axis=0)
            out.append({"tag": tag, "distance": float(point_segment_distance(P, segs[:, 0], segs[:, 1]).min())})
        return out

    def contains(self, face_tags: set[int], p: np.ndarray) -> bool:
        tris = [t for tag, t, _ in self.faces if tag in face_tags]
        if not tris:
            return False
        T = np.concatenate(tris)
        a, b, c = T[:, 0], T[:, 1], T[:, 2]
        e1, e2 = b - a, c - a
        h = np.cross(np.broadcast_to(RAY, e2.shape), e2)
        det = np.einsum("ij,ij->i", e1, h)
        ok = np.abs(det) >= 1e-14
        det = np.where(ok, det, 1.0)
        s = p - a
        u = np.einsum("ij,ij->i", s, h) / det
        q = np.cross(s, e1)
        v = (q @ RAY) / det
        t = np.einsum("ij,ij->i", e2, q) / det
        hit = ok & (u >= 0) & (u <= 1) & (v >= 0) & (u + v <= 1) & (t > 0)
        return int(hit.sum()) % 2 == 1

    def unique(self, cands: list[dict[str, Any]], dim: int, snap: float) -> dict[str, Any]:
        srt = sorted((c for c in cands if np.isfinite(c["distance"])), key=lambda c: c["distance"])
        if not srt or srt[0]["distance"] > snap:
            raise LocateError(f"no entity of dim {dim} within {snap:.3g}", srt)
        if len(srt) > 1 and srt[1]["distance"] - srt[0]["distance"] <= self.tol:
            n = sum(1 for c in srt if c["distance"] - srt[0]["distance"] <= self.tol)
            raise LocateError(f"ambiguous: {n} entities of dim {dim} within tol {self.tol:.3g}", srt)
        return srt[0]

    # --- the rule -----------------------------------------------------------------------------------------------
    def locate(self, loc: dict[str, Any]) -> dict[str, Any]:
        dim = loc.get("dim")
        if dim not in (0, 1, 2, 3) or not isinstance(loc.get("point"), list) or len(loc["point"]) != 3:
            raise LocateError("malformed locator", [])
        p = np.asarray(loc["point"], dtype=float)
        tol = self.tol
        if dim == 0:
            c = [{"tag": v["tag"], "distance": float(np.linalg.norm(p - np.asarray(v["xyz"], float)))} for v in self.topo["vertices"]]
            c = [x for x in c if x["distance"] <= tol]
            if len(c) != 1:
                raise LocateError("ambiguous vertex" if c else "no vertex within tol", c)
            return c[0]
        if dim == 3:
            bodies = self.topo["bodies"]
            if self.has_tess:
                inside = [b for b in bodies if _in_box(b.get("bbox"), p, tol) and self.contains(set(b.get("face_tags", [])), p)]
                if len(inside) == 1:
                    return {"tag": inside[0]["tag"], "distance": 0.0}
                if len(inside) > 1:
                    raise LocateError("point lies inside several bodies (overlap)", [{"tag": b["tag"], "distance": 0.0} for b in inside])
            else:
                boxed = [b for b in bodies if _in_box(b.get("bbox"), p, 0.0)]
                if len(boxed) == 1:
                    return {"tag": boxed[0]["tag"], "distance": 0.0}
            return self.unique([{"tag": b["tag"], "distance": float(np.linalg.norm(p - np.asarray(b["centroid"], float)))} for b in bodies],
                               3, np.inf)
        if not self.has_tess:
            ents = self.topo["faces"] if dim == 2 else self.topo["edges"]
            c = [{"tag": e["tag"], "distance": float(np.linalg.norm(p - np.asarray(e["centroid"], float))) if e.get("centroid") else float("nan")}
                 for e in ents if _in_box(e.get("bbox"), p, tol)]
            if len(c) != 1:
                raise LocateError(f"ambiguous by bbox ({len(c)} candidates; pass a tessellation)" if c else "no entity bbox contains the point", c)
            return c[0]
        if dim == 1:
            return self.unique(self.edge_hits(p), 1, self.snap)
        faces = self.face_hits(p)
        if loc.get("normal") is not None:
            n = _unit(np.asarray(loc["normal"], float))
            near = [f for f in faces if f["distance"] <= self.snap]
            signed = [f for f in near if float(f["normal"] @ n) >= 0.9]
            faces = signed or [f for f in near if abs(float(f["normal"] @ n)) >= 0.9]
        hit = self.unique(faces, 2, self.snap)
        return {"tag": hit["tag"], "distance": hit["distance"]}

    def resolve(self, loc: dict[str, Any]) -> tuple[int | None, dict[str, Any]]:
        try:
            hit = self.locate(loc)
            return int(hit["tag"]), {"dim": loc.get("dim"), "distance": hit["distance"], "method": "tessellation" if self.has_tess else "bbox"}
        except LocateError as e:
            cands = e.args[1] if len(e.args) > 1 else []
            return None, {"dim": loc.get("dim"), "error": str(e.args[0]),
                          "candidates": [{"tag": int(c["tag"]), "distance": c["distance"]} for c in cands[:6]]}


def run(args: dict[str, Any]) -> Report:
    r = Report("locate")
    topo = load_json_arg(args["topology"])
    g = Geometry(topo, args.get("tessellation"), float(args.get("tol_rel", 1e-3)), float(args.get("snap_rel", 0.02)))
    tags, details = {}, {}
    for name, loc in (args.get("locators") or {}).items():
        tag, info = g.resolve(loc)
        tags[name] = tag
        details[name] = info
        r.check(f"locator[{name}]", tag is not None, "exactly one entity", tag if tag is not None else info.get("candidates"), info.get("error", ""))
    r.extra.update({"tags": tags, "details": details})
    return r


if __name__ == "__main__":
    cli("locate", run)
