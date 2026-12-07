"""MultiZone-lite (Wave B PR-B4): several swept blocks as one conformal all-hex mesh.

A body without a sweep direction is cut by the kernel into blocks that each have one (geometry_kernel/decompose.py:
plane cuts at straight concave edges, a partition with shared faces). Bodies of one share-topology group that touch
each other and are each sweepable are the same thing with the cuts already made: blocks with common faces. Either
way the blocks are meshed here as one mesh:

  lattice   every block's source is a rectilinear grid (quad_source.grid: rectangles, round holes, rounded outside
            corners) and all of them take their lines and division counts, and their layers, from one lattice
            (worker/intervals.py). Where two blocks meet, a wall of one and an end or a wall of the other, both put
            the same nodes there.
  sweep     each block is swept from its own plane section like a stacked body (hex_stacked.Sweep), with its layers
            at the lattice lines.
  join      the nodes of the blocks that coincide on their common faces become one node. Elements of a partitioned
            body are put on the body's own faces, edges and vertices (each block knows where its entities lie on
            the body it was cut from); a cut carries no surface elements: it is inside the body.
  verify    every hexahedron face is used twice, or once and then it lies on a CAD face (no free face inside the
            body: the mesh is conformal across every cut); every boundary node is measured against its CAD entity;
            every face and edge of the body is covered; no corner Jacobian is negative.

A set of blocks that does not pass (a section that is not rectilinear, blocks without a common lattice, a check that
fails) is not meshed in blocks: the caller keeps tetrahedra for a body, or sweeps the bodies of a group one by one
with ties, and shows the reason.

The object answers to the same questions as hex_sweep.Swept (counts, build, checks, the arrays hex_sweep.write puts
into the gmsh model). gmsh is imported inside the functions that measure against the model.
"""
from __future__ import annotations

from typing import Any

import numpy as np

from . import hex_stacked, hex_sweep, intervals, quad_source

MERGE_RTOL = 1e-8        # nodes of two blocks are one node: distance per coordinate as a fraction of the diagonal
LATTICE_RTOL = 1e-8

REASON_TEXT = {
    "blocks": "It was cut into sweepable blocks, but the blocks could not be meshed as one conformal mesh",
}
hex_sweep.REASON_TEXT.update(REASON_TEXT)
# a group of touching bodies that is not meshed as one conformal mesh: each body is then swept on its own, with ties
GROUP_NOTE = ("{names} touch each other and are each swept on their own, joined by ties: one conformal mesh of all of them "
              "was not possible. {why}")
CONFORMAL_NOTE = "{n} touching bodies are swept as blocks of one conformal mesh: they share the nodes on their common faces ({names})."


class Block(hex_stacked.Candidate):
    """One block of a partitioned body: its plane section, classified on the block itself (self.tables: what is a
    cap, a wall, an edge of the block) and on the body it was cut from (self.on: where its elements go)."""

    def __init__(self, body: int, index: int, row: dict[str, Any], diag: float, on_tag: Any):
        """row: a block of geometry_kernel/decompose.py. on_tag(dim, number): the model's tag of the body's vertex,
        edge or face with that kernel number, or None."""
        self.body = int(body)
        self.index = int(index)
        self.entry = row
        self._read(row["section"], diag)
        on = row["on"]
        keys = ("vertices", "edges", "faces")
        self.tables = []
        self.on = []
        for key in ("vertex_class", "edge_class", "face_class"):
            rows = self.data[key]
            dims = np.full((len(rows), self.stations), -1, dtype=np.int64)
            nums = np.zeros((len(rows), self.stations), dtype=np.int64)
            odims = np.full((len(rows), self.stations), -1, dtype=np.int64)
            otags = np.zeros((len(rows), self.stations), dtype=np.int64)
            for i, stations in enumerate(rows):
                for s, (dim, num) in enumerate(stations):
                    dim, num = int(dim), int(num)
                    dims[i, s], nums[i, s] = dim, num
                    if dim == 3:
                        odims[i, s], otags[i, s] = 3, self.body
                    elif dim in (0, 1, 2):
                        D, N = (int(x) for x in on[keys[dim]][num - 1])
                        if D == 3:
                            odims[i, s], otags[i, s] = 3, self.body
                        elif D in (0, 1, 2):
                            tag = on_tag(D, N)
                            if tag is None:
                                raise hex_sweep.Refused("not_analysed", "an entity of the body was not found again in the model")
                            odims[i, s], otags[i, s] = D, int(tag)
                        else:
                            raise hex_sweep.Refused("blocks", f"block {index + 1} has a face, edge or vertex outside the body")
            self.tables.append((dims, nums))
            self.on.append((odims, otags))
        self._finish()


class BlockSet:
    """Blocks that are meshed as one conformal mesh: the blocks of one partitioned body (kind "partition"), or
    touching bodies that are each sweepable (kind "group"; `fallback`: what each body is meshed as on its own when the
    set fails: its candidate, or the hex_sweep.Refused that says why it is not swept alone)."""

    kind = "partition"
    fallback: dict[int, Any] = {}

    def __init__(self, blocks: list[hex_stacked.Candidate], diag: float, order: int):
        self.blocks = list(blocks)
        self.bodies = sorted({b.body for b in self.blocks})
        self.body = self.bodies[0]
        self.diag = float(diag)
        self.order = int(order)
        self.report: dict[str, Any] = {}
        self.sweeps: list[hex_stacked.Sweep] = []
        self.sources: list[quad_source.Source] = []
        self.elements = 0
        self.nodes = 0
        self.rounds = 0

    # ---- sources and layers on one lattice ----
    def mesh(self, sizes: list[quad_source.Sizes], layer_h: list[float]) -> None:
        """Build every block's source and its layers on the lattice they share. sizes[k], layer_h[k]: the source
        sizes of block k and its element size along its sweep. Raises hex_sweep.Refused("blocks", why)."""
        lat = intervals.Lattice(LATTICE_RTOL * self.diag)
        outs: list[Any] = []
        try:
            for rnd in range(intervals.MAX_ROUNDS):
                lat.changed = False
                outs = []
                for k, (blk, sz) in enumerate(zip(self.blocks, sizes)):
                    sz.pin = intervals.Pin(lat)
                    notes: list[str] = []
                    try:
                        outs.append((self._source(blk, sz, notes), notes))
                    except quad_source.NotApplicable as e:
                        raise hex_sweep.Refused("blocks", f"block {k + 1} has no rectilinear source ({e})") from None
                    for a, b, n in self._layer_spans(lat, blk, layer_h[k]):
                        lat.record(blk.axis, [a, b], [n])
                if not lat.changed:
                    self.rounds = rnd + 1
                    break
            else:
                raise hex_sweep.Refused("blocks", "the division counts of the blocks did not settle")
        except intervals.NoLattice as e:
            raise hex_sweep.Refused("blocks", str(e)) from None
        self.lattice = lat
        self.rules = [rule for (_, rule), _ in outs]
        outs = [(out, notes) for (out, _), notes in outs]
        self.sources, self.sweeps = [], []
        for k, (blk, (out, notes)) in enumerate(zip(self.blocks, outs)):
            xy, quads, mids, face = out
            try:
                src = quad_source.finish(blk.geo, xy, quads, mids, face, self.rules[k], notes)
            except quad_source.SourceError as e:
                raise hex_sweep.Refused("blocks", f"the source of block {k + 1} failed ({e})") from None
            positions, layers = [], []
            base = float(blk.geo.origin @ blk.axis)
            spans = self._layer_spans(lat, blk, layer_h[k])
            for i in range(blk.intervals):
                lo, hi = base + float(blk.levels[i]), base + float(blk.levels[i + 1])
                pos = [lo]
                for a, b, n in spans:
                    if a >= lo - lat.tol and b <= hi + lat.tol:
                        pos += [a + (b - a) * j / n for j in range(1, n + 1)]
                pos[-1] = hi
                positions.append(np.asarray(pos) - base)
                layers.append(len(pos) - 1)
            self.sources.append(src)
            self.sweeps.append(hex_stacked.Sweep(blk, src, layers, self.order, positions))
        self.elements = int(sum(sw.elements for sw in self.sweeps))
        self.nodes = int(sum(sw.nodes for sw in self.sweeps))      # before the blocks are joined: an upper bound

    @staticmethod
    def _source(blk: hex_stacked.Candidate, sizes: quad_source.Sizes, notes: list[str]) -> tuple[Any, str]:
        """(the source of one block on the lattice, the rule that built it): a rectilinear grid, or the three blocks
        of a right-angled triangle."""
        try:
            return quad_source.grid(blk.geo, sizes, notes), "grid"
        except quad_source.NotApplicable as first:
            try:
                return quad_source.triangle(blk.geo, sizes, notes), "triangle"
            except quad_source.NotApplicable:
                raise first from None

    @staticmethod
    def _layer_spans(lat: intervals.Lattice, blk: hex_stacked.Candidate, h: float) -> list[tuple[float, float, int]]:
        """(from, to, divisions) of every lattice interval along the block's sweep, world coordinates along its axis."""
        base = float(blk.geo.origin @ blk.axis)
        out = []
        for i in range(blk.intervals):
            lo, hi = base + float(blk.levels[i]), base + float(blk.levels[i + 1])
            lines = np.concatenate([[lo], lat.between(blk.axis, lo, hi), [hi]])
            for a, b in zip(lines[:-1], lines[1:]):
                out.append((float(a), float(b), max(lat.count(blk.axis, float(a), float(b)), 1, int(round((b - a) / h)))))
        return out

    def body_hexes(self, body: int) -> np.ndarray:
        """Which hexahedra belong to a body (a group: the blocks are bodies)."""
        return np.isin(self.block_of_hex, [k for k, b in enumerate(self.blocks) if b.body == body])

    def coverage(self) -> str | None:
        """None when every face, edge and vertex of the bodies carries elements and every face's quads add up to its
        area; else what is not covered."""
        import gmsh

        area = self.surface_area()
        lines = {tag for dim, tag, _, _ in self.elements_by_entity if dim == 1}
        points = {tag for dim, tag, _, _ in self.elements_by_entity if dim == 0}
        faces = sorted({f for b in self.blocks for f in b.body_faces})
        edges = sorted({e for b in self.blocks for e in b.body_edges})
        vertices = sorted({v for b in self.blocks for v in b.body_vertices})
        for f in faces:
            want = float(gmsh.model.occ.getMass(2, f))
            if f not in area:
                return f"face {f} carries no element"
            if abs(area[f] - want) > hex_stacked.COVER_RTOL * want:
                return f"the elements on face {f} cover {area[f]:.6g} of its {want:.6g}"
        for e in edges:
            if e not in lines and float(gmsh.model.occ.getMass(1, e)) > hex_sweep.MATCH_RTOL * self.diag:
                return f"edge {e} carries no element"
        for v in vertices:
            if v not in points:
                return f"vertex {v} carries no node"
        return None

    def quality(self) -> tuple[float, float]:
        """(min, median) corner scaled Jacobian over the source quads of all blocks."""
        sj = np.concatenate([s.quality() for s in self.sources])
        return float(sj.min()), float(np.median(sj))

    # ---- one mesh ----
    def build(self) -> None:
        """Nodes (xyz, node_dim, node_tag), hexes and elements_by_entity of the set, the blocks joined."""
        for sw in self.sweeps:
            sw.build()
        offsets = np.cumsum([0] + [len(sw.xyz) for sw in self.sweeps])
        xyz = np.concatenate([sw.xyz for sw in self.sweeps])
        ndim = np.concatenate([sw.node_dim for sw in self.sweeps])
        ntag = np.concatenate([sw.node_tag for sw in self.sweeps])
        shared = np.nonzero(np.concatenate([sw.on_shape for sw in self.sweeps]))[0]
        # nodes on the boundary of a block that coincide are one node: cluster each coordinate, then compare triples
        key = np.stack([_cluster_ids(xyz[shared, c], MERGE_RTOL * self.diag) for c in range(3)], axis=1)
        _, first, inverse = np.unique(key, axis=0, return_index=True, return_inverse=True)
        inverse = inverse.ravel()
        owner = np.arange(len(xyz))
        owner[shared] = shared[first][inverse]
        # joined nodes lie on the same CAD entity seen from both blocks; a block's own inside is not a place to meet
        moved = owner != np.arange(len(xyz))
        same = (ndim[moved] == ndim[owner[moved]]) & ((ntag[moved] == ntag[owner[moved]]) | (ndim[moved] == 3))
        if not same.all():
            raise hex_sweep.Refused("blocks", "two blocks put a common node on different CAD entities")
        keep = np.nonzero(~moved)[0]
        new_id = np.full(len(xyz), -1, dtype=np.int64)
        new_id[keep] = np.arange(len(keep))
        new_id = new_id[owner]
        self.joined_nodes = int(moved.sum())
        self.xyz, self.node_dim, self.node_tag = xyz[keep], ndim[keep], ntag[keep]
        self.nodes = int(len(keep))
        grouped: dict[tuple[int, int, int], list[np.ndarray]] = {}
        hexes = []
        self.block_of_hex = []
        for k, sw in enumerate(self.sweeps):
            for dim, tag, etype, conn in sw.elements_by_entity:
                if len(conn):
                    grouped.setdefault((dim, tag, etype), []).append(new_id[conn + offsets[k]])
            hexes.append(new_id[sw.hexes + offsets[k]])
            self.block_of_hex.append(np.full(len(sw.hexes), k, dtype=np.int64))
        self.hexes = np.concatenate(hexes)
        self.block_of_hex = np.concatenate(self.block_of_hex)
        corners = {0: 1, 1: 2, 2: 4}
        el = []
        for (dim, tag, etype), parts in sorted(grouped.items(), key=lambda kv: (-kv[0][0], kv[0][1])):
            conn = np.concatenate(parts)
            if dim < 3 and len(parts) > 1:
                # the same element from two blocks (a line on an edge both lie on, a quad on a face two bodies share)
                _, idx = np.unique(np.sort(conn[:, :corners[dim]], axis=1), axis=0, return_index=True)
                conn = conn[np.sort(idx)]
            el.append((dim, tag, etype, conn))
        self.elements_by_entity = el
        self.elements = int(len(self.hexes))

    def conformity(self) -> dict[str, Any]:
        """How the hexahedra meet: {"faces", "interior", "free", "free_off_cad": free faces that are not surface
        elements, "overused": faces of more than two hexahedra, "between_blocks": interior faces whose two
        hexahedra are of different blocks}. Conformal: free_off_cad == 0 and overused == 0."""
        h = self.hexes[:, :8]
        local = np.array([[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]])
        faces = np.sort(h[:, local].reshape(-1, 4), axis=1)
        block = np.repeat(self.block_of_hex, 6)
        uniq, inverse, counts = np.unique(faces, axis=0, return_inverse=True, return_counts=True)
        inverse = inverse.ravel()
        lo = np.full(len(uniq), np.iinfo(np.int64).max, dtype=np.int64)
        hi = np.full(len(uniq), -1, dtype=np.int64)
        np.minimum.at(lo, inverse, block)
        np.maximum.at(hi, inverse, block)
        surface = [np.sort(conn[:, :4], axis=1) for dim, _, _, conn in self.elements_by_entity if dim == 2]
        surface = np.concatenate(surface) if surface else np.zeros((0, 4), dtype=np.int64)
        both = np.concatenate([uniq[counts == 1], np.unique(surface, axis=0)])
        _, c2 = np.unique(both, axis=0, return_counts=True)
        free = int((counts == 1).sum())
        on_cad = int((c2 == 2).sum())
        return {"faces": int(len(uniq)), "interior": int((counts == 2).sum()), "free": free, "free_off_cad": free - on_cad,
                "overused": int((counts > 2).sum()), "between_blocks": int(((counts == 2) & (lo != hi)).sum()),
                "surface_quads": int(len(surface))}

    # ---- checks, as hex_sweep.Swept ----
    def cad_deviation(self) -> float:
        return hex_sweep.Swept.cad_deviation(self)   # type: ignore[arg-type]

    def volume(self) -> float:
        return float(hex_sweep.hex_volumes(self.xyz, self.hexes).sum())

    def corner_jacobian(self) -> np.ndarray:
        from .quality import hex_corner_scaled_jacobian

        return hex_corner_scaled_jacobian(self.hexes[:, :8], self.xyz)

    def surface_area(self) -> dict[int, float]:
        """{CAD face: the area of the quads on it}."""
        area: dict[int, float] = {}
        for dim, tag, _, conn in self.elements_by_entity:
            if dim == 2:
                p = self.xyz[conn[:, :4]]
                area[tag] = area.get(tag, 0.0) + float(0.5 * np.linalg.norm(np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 1]), axis=1).sum())
        return area


def _cluster_ids(values: np.ndarray, tol: float) -> np.ndarray:
    """An integer per value: values closer than tol to their neighbour in sorted order get the same integer."""
    order = np.argsort(values, kind="stable")
    step = np.concatenate([[0], (np.diff(values[order]) > tol).astype(np.int64)])
    ids = np.empty(len(values), dtype=np.int64)
    ids[order] = np.cumsum(step)
    return ids


class Part:
    """One body of a group that is meshed as one conformal set: what hex_sweep.Plan keeps per swept body (counts, the
    report row), with the mesh itself in `unit` (the BlockSet), which hex_sweep.write writes once."""

    def __init__(self, unit: BlockSet, body: int, elements: int, nodes: int, report: dict[str, Any]):
        self.unit, self.body, self.order = unit, int(body), unit.order
        self.elements, self.nodes, self.report = int(elements), int(nodes), report


def body_blocks(body: int, entry: dict[str, Any], diag: float, order: int) -> BlockSet:
    """The blocks of a body the analyser cut (class "blocks"), from its sweep entry. Raises hex_sweep.Refused."""
    import gmsh

    part = entry.get("partition") or {}
    rows = part.get("blocks") or []
    if not rows or any("section" not in r for r in rows):
        raise hex_sweep.Refused("not_analysed", "the sections of its blocks were not built")
    faces = hex_sweep._faces_of(body)
    edges = sorted({e for f in faces for e in hex_sweep._edges_of(f)})
    vertices = sorted({v for e in edges for v in hex_sweep._vertices_of(e)})
    vxyz = {v: np.asarray(gmsh.model.getValue(0, v, []), dtype=float) for v in vertices}
    tol = hex_sweep.MATCH_RTOL * diag
    vmap: dict[int, int] = {}
    for local, p in (part.get("body_vertices") or {}).items():
        hit = [v for v in vertices if np.linalg.norm(vxyz[v] - np.asarray(p, dtype=float)) <= tol]
        if len(hit) != 1:
            raise hex_sweep.Refused("not_analysed", "a vertex of the body was not found again in the model")
        vmap[int(local)] = hit[0]
    allowed = {1: set(edges), 2: set(faces)}

    def on_tag(dim: int, num: int) -> int | None:
        if dim == 0:
            return vmap.get(int(num))
        return int(num) if int(num) in allowed[dim] else None

    blocks = []
    for k, row in enumerate(rows):
        blk = Block(body, k, row, diag, on_tag)
        blk.body_faces, blk.body_edges, blk.body_vertices = faces, edges, vertices
        blocks.append(blk)
    bs = BlockSet(blocks, diag, order)
    bs.kind = "partition"
    bs.partition = part
    bs.entry = entry
    return bs


def group_blocks(members: list[hex_stacked.Candidate], diag: float, order: int, fallback: dict[int, Any],
                 base: dict[int, dict[str, Any]]) -> BlockSet:
    """Touching bodies, each sweepable, as the blocks of one conformal mesh. fallback: what each body is on its own
    (its candidate, or the Refused); base: the keys of its report row when it is refused."""
    bs = BlockSet(members, diag, order)
    bs.kind = "group"
    bs.fallback = dict(fallback)
    bs.base = dict(base)
    return bs


def partition_row(part: dict[str, Any]) -> dict[str, Any]:
    """The partition of a body as its report row shows it: the cuts, how many blocks and interfaces, and the volume
    before and after (no partition is silent about what it did to the volume)."""
    return {"cuts": [{"point": c["point"], "normal": c["normal"], "edges": c["edges"]} for c in part["cuts"]],
            "blocks": len(part["blocks"]), "interfaces": len(part["interfaces"]), "recorded": bool(part.get("recorded")),
            "volume_before": part["volume_before"], "volume_after": part["volume_after"],
            "volume_change": (part["volume_after"] - part["volume_before"]) / part["volume_before"]}


def mesh_set(plan: Any, bs: BlockSet, settings: Any, diag: float, hmax: float, hmin: float, log: Any, build: bool,
             cap_tets: int | None, labels: dict[int, str] | None = None) -> hex_sweep.Refused | None:
    """hex_sweep.mesh_sources for one set of blocks: plan.swept and plan.rows get its bodies when the set passes its
    checks (None is returned); else nothing is registered and the reason is returned (a partitioned body then keeps
    tetrahedra, the bodies of a group are swept one by one)."""
    import gmsh

    sizes, layer_h, notes, limits = [], [], [], []
    for blk in bs.blocks:
        sz, rules, nts = hex_stacked.sizes_for(settings, blk, hmax, hmin)
        notes += [n for n in nts if n not in notes]
        h_axis = min(float(r["h"]) for r in rules)
        if any(r["divisions"] for r in rules):
            notes.append(f"An edge-division control along the sweep of a block of body {blk.body} is not applied: blocks of one "
                         "conformal mesh take their layers from the lattice they share.")
        # thin blocks: the source is not coarser than MAX_ASPECT layer heights, as far as MAX_LAYER_GROWTH allows
        thinnest = min(float(span) / max(1, int(round(float(span) / h_axis))) for span in blk.spans)
        if sz.h > hex_sweep.MAX_ASPECT * thinnest:
            sz.h = max(hex_sweep.MAX_ASPECT * thinnest, sz.h / hex_sweep.MAX_LAYER_GROWTH)
            limit = f"source size limited to keep the element aspect ratio under {hex_sweep.MAX_ASPECT:g}"
            limits += [limit] if limit not in limits else []
        sizes.append(sz)
        layer_h.append(h_axis)
    try:
        bs.mesh(sizes, layer_h)
    except hex_sweep.Refused as r:
        return r
    # the source bar: a partitioned body as a whole, the bodies of a group each
    quality = [s.quality() for s in bs.sources]
    for sj in ([np.concatenate(quality)] if bs.kind == "partition" else quality):
        if float(sj.min()) < quad_source.SOURCE_MIN_SJ or float(np.median(sj)) < quad_source.SOURCE_MEDIAN_SJ:
            return hex_sweep.Refused("no_source", f"the sources of the blocks have a corner scaled Jacobian of min {float(sj.min()):.3f}, median "
                                                  f"{float(np.median(sj)):.3f} (needs {quad_source.SOURCE_MIN_SJ:g} and {quad_source.SOURCE_MEDIAN_SJ:g})")
    block_rows = []
    for k, (blk, src, sw) in enumerate(zip(bs.blocks, bs.sources, bs.sweeps)):
        block_rows.append({"block": k + 1, "body": blk.body, "class": "stacked" if len(blk.levels) > 2 else "one_to_one",
                           "axis": [float(x) for x in blk.axis], "length": blk.length, "source_rule": bs.rules[k],
                           "source_quads": int(len(src.quads)), "layers": sw.layers, "layers_per_interval": list(sw.per_interval),
                           "elements": sw.elements, "source_scaled_jacobian": {"min": round(src.sj_min, 4), "median": round(src.sj_median, 4)}})
    notes += [f"Body {blk.body}: {n}." for blk, src in zip(bs.blocks, bs.sources) for n in src.notes]
    if bs.elements > hex_stacked.MAX_PLANNED_HEXES:
        build = False
    # over the per-part cap (a group: any of its bodies): not built, the job stops on it
    over = hex_sweep.over_cap(bs, cap_tets) if bs.kind == "partition" else any(hex_sweep.over_cap(sw, cap_tets) for sw in bs.sweeps)
    conformal = None
    joined = not over and bs.elements <= hex_stacked.MAX_PLANNED_HEXES
    if joined:
        # an estimate joins the blocks too (array code, no 3D work in gmsh): its node count is the meshed one
        try:
            bs.build()
        except hex_sweep.Refused as r:
            return r
    if build and not over:
        conf = bs.conformity()
        if conf["free_off_cad"] or conf["overused"]:
            return hex_sweep.Refused("blocks", f"{conf['free_off_cad']} element faces inside the body are not shared by two hexahedra")
        dev = bs.cad_deviation()
        if dev > hex_sweep.NODE_RTOL * diag:
            return hex_sweep.Refused("off_cad", f"up to {dev:.3g} away")
        missing = bs.coverage()
        if missing:
            return hex_sweep.Refused("not_covered", missing)
        if (bs.corner_jacobian() <= 0).any():
            return hex_sweep.Refused("invalid")
        conformal = {"interior_faces": conf["interior"], "faces_between_blocks": conf["between_blocks"], "free_faces_inside": 0,
                     "joined_nodes": bs.joined_nodes, "lattice_rounds": bs.rounds}
    all_sj = np.concatenate(quality)
    common = {"method": "sweep", "hex_fraction": 1.0, "source_rung": "grid", "size_limits": limits, "controls_not_applied": notes,
              "rungs": [{"rung": r, "status": "used"} for r in sorted(set(bs.rules))]}
    if bs.kind == "partition":
        body = bs.body
        part = bs.partition
        row = {**common, "tag": body, "class": "blocks", "axis": None, "source_faces": [], "target_faces": [], "layers": None,
               "blocks": block_rows, "source_quads": int(sum(len(s.quads) for s in bs.sources)),
               "source_scaled_jacobian": {"min": round(float(all_sj.min()), 4), "median": round(float(np.median(all_sj)), 4)},
               "partition": partition_row(part),
               "elements": bs.elements, "nodes": bs.nodes}
        if conformal is not None:
            vol = bs.volume()
            cad = float(gmsh.model.occ.getMass(3, body))
            row.update(conformal=conformal, cad_deviation=dev, cad_deviation_relative=dev / diag, volume=vol,
                       volume_error=(vol - cad) / cad if cad > 0 else None, nodes=bs.nodes)
        bs.report = row
        plan.swept[body] = bs
        plan.rows[body] = row
        plan.warnings += notes
        log(f"Sweep: body {body} in {len(bs.blocks)} blocks ({len(part['cuts'])} cut{'' if len(part['cuts']) == 1 else 's'}): "
            + ", ".join(f"{r['source_quads']:,} quads x {r['layers']} layers along {hex_sweep._axis_words(np.asarray(r['axis']))}" for r in block_rows)
            + f" = {bs.elements:,} hexahedra, one conformal mesh")
        return None
    # a group: one row and one Part per body
    owner = None
    if joined:
        # every node is counted with the first body that uses it
        owner = np.full(bs.nodes, -1, dtype=np.int64)
        for k in range(len(bs.blocks) - 1, -1, -1):
            owner[np.unique(bs.hexes[bs.block_of_hex == k])] = k
    others = {b.body: sorted(x.body for x in bs.blocks if x.body != b.body) for b in bs.blocks}
    for k, (blk, src, sw) in enumerate(zip(bs.blocks, bs.sources, bs.sweeps)):
        r = block_rows[k]
        row = {**common, "tag": blk.body, "class": r["class"], "axis": r["axis"], "length": blk.length,
               "source_faces": [], "target_faces": [], "layers": sw.layers, "layers_per_interval": list(sw.per_interval),
               "source_rung": bs.rules[k], "source_quads": r["source_quads"], "source_scaled_jacobian": r["source_scaled_jacobian"],
               "elements": sw.elements, "nodes": sw.nodes, "conformal_with": others[blk.body]}
        nodes = int((owner == k).sum()) if joined else sw.nodes
        if conformal is not None:
            sel = bs.block_of_hex == k
            vol = float(hex_sweep.hex_volumes(bs.xyz, bs.hexes[sel]).sum())
            cad = float(gmsh.model.occ.getMass(3, blk.body))
            row.update(conformal=conformal, cad_deviation=dev, cad_deviation_relative=dev / diag, volume=vol,
                       volume_error=(vol - cad) / cad if cad > 0 else None, nodes=nodes)
        part_ = Part(bs, blk.body, sw.elements, nodes, row)
        plan.swept[blk.body] = part_
        plan.rows[blk.body] = row
    plan.warnings += notes
    name = lambda b: (labels or {}).get(b, f"Body {b}")   # noqa: E731
    shown = ", ".join(name(b) for b in bs.bodies[:6]) + (f" and {len(bs.bodies) - 6} more" if len(bs.bodies) > 6 else "")
    plan.warnings.append(CONFORMAL_NOTE.format(n=len(bs.bodies), names=shown))
    log(f"Sweep: bodies {', '.join(map(str, bs.bodies))} as blocks of one conformal mesh, {bs.elements:,} hexahedra")
    return None
