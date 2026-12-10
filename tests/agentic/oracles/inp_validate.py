"""CalculiX / Abaqus deck validator.

Input (stdin JSON):
    {
      "inp": "path/to/mesh.inp",
      "summary": {...} | "path/to/summary.json",       # optional MeshSummary: gate counts are compared when given
      "expect": {                                      # all optional
        "order": 1 | 2, "hex_formulation": "default" | "full" | "reduced" | "incompatible",
        "ties": 2,                                     # number of *TIE
        "volume": 1e6, "body_volumes": {"BODY_MAIN": 1e6}, "volume_rel": 0.03,
        "mesh_only": true,                             # no *STEP / *MATERIAL in a mesh0 export (default true); the
                                                       # placeholder material of beam bolts is the one exception
        "shell_area": 28977.36, "shell_area_rel": 0.005, "min_quad_fraction": 0.9,     # shell decks (Wave D)
        "connections": {"bolts": 9, "couplings": 18, "pretension": 9, "contact_pairs": 1}   # counts of the connection block
      },
      "thresholds": {...},                             # override gate thresholds (elements.THRESHOLDS)
      "quality": true,                                 # recompute metrics and grade QUALITY_FAIL / QUALITY_WARN
      "tie_tol": 0.01                                  # absolute slave-to-master distance tolerance (default: see below)
    }
Output: the common report; `stats` adds counts and the computed volumes.

Shell decks (S3, S6, S4, S4R, S8, S8R; Wave D PR-D3) get the checks of `check_shells`: every shell element in exactly
one *SHELL SECTION that names a material, thickness positive (per section and, with NODAL THICKNESS, per node), no
inverted element, normals consistent across every edge of two elements, no element thicker than the smallest radius
of its wall. `stats.shell` has the counts, the area, area x thickness, free and junction edges.
"""
from __future__ import annotations

from typing import Any

import numpy as np

from . import elements as E
from .common import CCX_TYPES, ELEMENTS, MIDSIDE, Report, cli, load_json_arg, point_triangle_distance
from .inp_parse import SHELL_TYPES, Deck, nodal_thickness, parse, shell_sections

# hex element name for (order, hex_formulation): CalculiX has no 20-node incompatible-mode brick, so it maps to C3D20R.
# Linear subdivision hexes default to C3D8: C3D8I is 8-11 % too flexible on them (F-3), so it is only written on request.
HEX_TYPES = {
    (1, "default"): "C3D8", (1, "incompatible"): "C3D8I", (1, "full"): "C3D8", (1, "reduced"): "C3D8R",
    (2, "default"): "C3D20R", (2, "incompatible"): "C3D20R", (2, "full"): "C3D20", (2, "reduced"): "C3D20R",
}
LIST_MAX = 20
# shells: two elements across an edge whose normals differ by more than this meet at a junction (a fold or a corner of
# the part), not on a curved wall, and say nothing about its radius
KINK_DEG = 60.0


def _first(a: Any) -> list:
    return [int(x) for x in list(a)[:LIST_MAX]]


def check_syntax(r: Report, d: Deck) -> None:
    count_err = [e for e in d.errors if "needs" in e["message"] and "nodes" in e["message"]]
    other = [e for e in d.errors if e not in count_err]
    r.check("syntax", not other, [], other[:LIST_MAX], f"{len(other)} syntax problem(s)")
    r.check("node_count_per_type", not count_err, [], count_err[:LIST_MAX], "every element line has its type's node count")
    r.check("line_length", not d.long_lines, "<= 132 characters", d.long_lines[:LIST_MAX], "CalculiX truncates longer lines")
    over16 = []
    # entries per physical line are checked from the raw text: CalculiX reads at most 16 entries on an element line
    raw = open(d.path, errors="replace").read().splitlines()
    in_el = False
    for i, line in enumerate(raw, start=1):
        s = line.strip()
        if s.startswith("*") and not s.startswith("**"):
            in_el = s[1:].split(",")[0].strip().upper() == "ELEMENT"
            continue
        if in_el and s and not s.startswith("**"):
            n = len([t for t in s.split(",") if t.strip()])
            if n > 16:
                over16.append(i)
    r.check("entries_per_element_line", not over16, "<= 16", over16[:LIST_MAX], "CalculiX reads 16 entries per element line")
    types = sorted({b.type for b in d.blocks})
    bad = [t for t in types if t not in CCX_TYPES]
    r.check("ccx_element_types", not bad, "types CalculiX accepts", types, f"unsupported: {bad}" if bad else "")


def check_order(r: Report, d: Deck, mesh_only: bool) -> None:
    names = [k.name for k in d.keywords]
    problems = []
    if names and names[0] != "HEADING":
        problems.append("first keyword is not *HEADING")
    if "NODE" in names and "ELEMENT" in names and names.index("ELEMENT") < names.index("NODE"):
        problems.append("*ELEMENT before *NODE")
    first_el = names.index("ELEMENT") if "ELEMENT" in names else len(names)
    for i, k in enumerate(d.keywords):
        if k.name in ("ELSET", "SURFACE", "TIE") and i < first_el:
            problems.append(f"*{k.name} at line {k.line} before any *ELEMENT")
    seen_surf: set[str] = set()
    for k in d.keywords:
        if k.name == "SURFACE":
            seen_surf.add(k.params.get("NAME", "").upper())
        if k.name == "TIE" and k.data and len(k.data[0][1]) == 2:
            for s in k.data[0][1]:
                if s.upper() not in seen_surf:
                    problems.append(f"*TIE at line {k.line} uses surface {s} before it is defined")
    if mesh_only:
        # a material that only the sections of connection beams name is part of the connection block (PR-D6), the
        # least a beam cannot exist without; any other material is analysis data
        c = d.connections
        placeholder = bool(c.get("blocks")) and bool(c.get("materials")) and set(c["materials"]) <= {b["material"] for b in c["beam_sections"]}
        extra = sorted({n for n in names if n in ("STEP", "MATERIAL", "BOUNDARY", "STATIC", "CLOAD") and not (n == "MATERIAL" and placeholder)})
        if extra:
            problems.append(f"mesh export contains analysis keywords {extra}")
    r.check("keyword_order", not problems, [], problems[:LIST_MAX])


def check_ids(r: Report, d: Deck, t: E.ElementTable) -> None:
    u, c = np.unique(d.node_ids, return_counts=True)
    r.check("node_ids_unique", bool(np.all(c == 1)), 0, int(np.sum(c > 1)), f"duplicates: {_first(u[c > 1])}")
    eu, ec = np.unique(t.ids, return_counts=True)
    r.check("element_ids_unique", bool(np.all(ec == 1)), 0, int(np.sum(ec > 1)), f"duplicates: {_first(eu[ec > 1])}")
    r.check("node_ids_positive", bool(np.all(d.node_ids > 0)) and bool(np.all(t.ids > 0)), True, None)
    known = set(d.node_ids.tolist())
    missing = sorted({int(v) for b in d.blocks for v in np.unique(b.conn) if int(v) not in known})
    r.check("connectivity_refs", not missing, 0, len(missing), f"element nodes not defined in *NODE: {missing[:LIST_MAX]}")
    # every set member exists
    cx = getattr(d, "connections", None) or {}
    elem_ids, node_ids = t.ids, d.node_ids
    if cx.get("blocks"):  # connector elements (beams, springs) and their nodes are members of sets too
        elem_ids = np.concatenate([t.ids] + [np.asarray(b.ids) for b in cx["blocks"]])
    if len(cx.get("node_ids", [])):
        node_ids = np.concatenate([d.node_ids, np.asarray(cx["node_ids"])])
    bad = {n: int(np.sum(~np.isin(v, elem_ids))) for n, v in d.elsets.items()}
    bad = {n: k for n, k in bad.items() if k}
    r.check("elset_members_exist", not bad, {}, bad)
    badn = {n: int(np.sum(~np.isin(v, node_ids))) for n, v in d.nsets.items()}
    badn = {n: k for n, k in badn.items() if k}
    r.check("nset_members_exist", not badn, {}, badn)


def check_winding(r: Report, d: Deck, t: E.ElementTable) -> None:
    m = t.metrics
    solid = np.isin(t.family, ["tet", "hex", "wedge"])
    if not solid.any():
        r.skip("winding_positive_jacobian", "no solid elements")
    else:
        bad = solid & ~(m["corner_jac_min"] > 0)
        r.check("winding_positive_jacobian", not bad.any(), 0, int(bad.sum()),
                f"elements with a non-positive corner Jacobian (inverted node order or collapsed): {_first(t.ids[bad])}")
    # mid-side nodes must sit near the middle of their edge: catches wrong node permutations of quadratic types
    far = []
    worst = 0.0
    for bi, b in enumerate(d.blocks):
        f, n, _, _ = ELEMENTS[b.type]
        table = MIDSIDE.get((f, n))
        if not table or len(b.ids) == 0:
            continue
        idx = t.full[bi]
        for mid, (a, c) in table.items():
            pa, pc, pm = d.coords[idx[:, a]], d.coords[idx[:, c]], d.coords[idx[:, mid]]
            L = np.linalg.norm(pc - pa, axis=1)
            off = np.linalg.norm(pm - 0.5 * (pa + pc), axis=1)
            with np.errstate(divide="ignore", invalid="ignore"):
                rel = np.where(L > 0, off / L, np.inf)
            worst = max(worst, float(np.nanmax(rel)) if rel.size else 0.0)
            far.extend(b.ids[rel > 0.5].tolist())
    if any(ELEMENTS[b.type][1] > ELEMENTS[b.type][2] for b in d.blocks):
        r.check("midside_nodes_on_edges", not far, "offset <= 0.5 x edge length", len(set(far)),
                f"worst offset/edge {worst:.3g}; elements: {_first(sorted(set(far)))}")
    else:
        r.skip("midside_nodes_on_edges", "linear elements only")


def check_hex(r: Report, d: Deck, t: E.ElementTable, expect: dict[str, Any]) -> None:
    hexes = sorted({b.type for b in d.blocks if ELEMENTS[b.type][0] == "hex"})
    if not hexes:
        r.skip("hex_element_type", "no hexahedra in the deck")
        return
    form = expect.get("hex_formulation", "default")
    order = expect.get("order") or E.order_of(t)
    want = HEX_TYPES[(int(order), form)]
    r.check("hex_element_type", hexes == [want], want, hexes, f"order {order}, hex_formulation={form}")


def check_quality(r: Report, d: Deck, t: E.ElementTable, summary: dict | None, thresholds: dict | None) -> None:
    if not t.gmsh_ok:
        for name in ("quality_fail_set", "quality_warn_set"):
            r.skip(name, f"gmsh metrics unavailable: {t.gmsh_error}")
        return
    g = E.gate_status(t, thresholds)
    st, border = g["status"], g["borderline"]
    for name, level in (("QUALITY_FAIL", 2), ("QUALITY_WARN", 1)):
        have = d.elsets.get(name, np.zeros(0, dtype=np.int64))
        want = t.ids[st == level]
        extra = np.setdiff1d(have, want)
        missing = np.setdiff1d(want, have)
        bmap = dict(zip(t.ids.tolist(), border.tolist()))
        hard_extra = [int(e) for e in extra if not bmap.get(int(e), False)]
        hard_missing = [int(e) for e in missing if not bmap.get(int(e), False)]
        r.check(f"{name.lower()}_set", not hard_extra and not hard_missing, len(want), len(have),
                f"recomputed {len(want)}, deck {len(have)}; extra {hard_extra[:LIST_MAX]}, missing {hard_missing[:LIST_MAX]}"
                f" ({len(extra) - len(hard_extra) + len(missing) - len(hard_missing)} borderline differences ignored)")
        if summary and "gates" in summary:
            key = "failed_elements" if level == 2 else "warned_elements"
            r.check(f"{name.lower()}_size_vs_summary", int(summary["gates"][key]) == len(have), summary["gates"][key], len(have),
                    f"gates.{key} vs |{name}|")
    st = r.extra.setdefault("stats", {})
    st["rule_counts"] = g["rule_counts"]
    st["warned_elements"], st["elements"], st["verdict_warn"] = g["warned_elements"], g["elements"], g["verdict_warn"]


def _tie_node_set(d: Deck, t: E.ElementTable) -> np.ndarray:
    lookup = d.element_lookup()
    parts = []
    # contact pairs (PR-D6) keep their two faces separate on purpose, like ties
    for tie in list(d.ties) + list((getattr(d, "connections", None) or {}).get("contact_pairs") or []):
        for nm in (tie["slave"], tie["master"]):
            s = d.surfaces.get(nm)
            if s and s["type"] == "ELEMENT":
                parts.append(_tie_surface(d, t, s["faces"], lookup, {})[0])     # shell sides and edges too (PR-D4)
    return np.unique(np.concatenate(parts)) if parts else np.zeros(0, dtype=np.int64)


def check_nodes(r: Report, d: Deck, t: E.ElementTable, summary: dict | None) -> None:
    used = np.zeros(len(d.node_ids), dtype=bool)
    for idx in t.full:
        used[idx.ravel()] = True
    free = int((~used).sum())
    span = d.coords.max(axis=0) - d.coords.min(axis=0) if len(d.coords) else np.zeros(3)
    tol = max(float(np.linalg.norm(span)), 1e-300) * 1e-9
    dup = dup_outside = on_ties = 0
    if len(d.coords):
        # eight grids, half a cell apart along each axis, joined: a pair of coincident nodes that a cell boundary of
        # one grid separates (the two meshes of a tied or contact interface place their edge nodes apart by round-off)
        # shares a cell in another
        label = np.arange(len(d.coords), dtype=np.int64)
        cells = []
        for sx in (0.5, 0.0):
            for sy in (0.5, 0.0):
                for sz in (0.5, 0.0):
                    keys = np.floor(d.coords / tol + np.array([sx, sy, sz])).astype(np.int64)
                    cells.append(np.unique(keys, axis=0, return_inverse=True)[1].ravel())
        changed = True
        while changed:
            changed = False
            for inv in cells:
                low = np.full(int(inv.max()) + 1, len(label), dtype=np.int64)
                np.minimum.at(low, inv, label)
                if not np.array_equal(low[inv], label):
                    label, changed = low[inv], True
        _, inv, cnt = np.unique(label, return_inverse=True, return_counts=True)
        inv = inv.ravel()
        keys = label
        dup = int(len(keys) - len(cnt))
        on_tie = np.zeros(len(keys), dtype=bool)
        on_tie[_tie_node_set(d, t)] = True
        # a coincident group is expected when every node in it lies on a tie surface (tied interfaces are not merged)
        group_all_tie = np.ones(len(cnt), dtype=bool)
        np.logical_and.at(group_all_tie, inv, on_tie)
        multi = cnt > 1
        dup_outside = int(np.sum((cnt - 1)[multi & ~group_all_tie]))
        on_ties = int(np.sum((cnt - 1)[multi & group_all_tie]))
        r.extra.setdefault("stats", {})["coincident_nodes_on_ties"] = on_ties
    r.check("free_nodes", free == 0, 0, free, "nodes no element uses")
    r.check("coincident_nodes", dup_outside == 0, 0, dup_outside,
            f"distinct node ids at the same position (1e-9 x diagonal), not counting tie surfaces; {dup} including them")
    if summary and "gates" in summary:
        rules = {x["id"]: x["count"] for x in summary["gates"].get("rules", [])}
        if "free_nodes" in rules:
            r.check("free_nodes_vs_summary", rules["free_nodes"] == free, free, rules["free_nodes"])
        if "duplicate_nodes" in rules:
            r.check("coincident_nodes_vs_summary", rules["duplicate_nodes"] == dup_outside, dup_outside, rules["duplicate_nodes"],
                    "the service's duplicate_nodes gate should not count the intentionally separate nodes of tied surfaces"
                    if rules["duplicate_nodes"] == dup and dup != dup_outside else "")
        if "tie_nodes" in rules:  # PR-10: the tie-surface coincident nodes are reported as an info row
            r.check("tie_nodes_vs_summary", rules["tie_nodes"] == on_ties, on_ties, rules["tie_nodes"])


def _surface_nodes(d: Deck, t: E.ElementTable, faces: list[tuple[int, int]], lookup: dict) -> tuple[np.ndarray, np.ndarray]:
    """(node indices of the faces incl. mid-side nodes, (T,3,3) triangles from corners)."""
    from .common import FACE_MIDS, FACES
    nodes, tris = [], []
    for eid, k in faces:
        if eid not in lookup:
            continue
        bi, row = lookup[eid]
        b = d.blocks[bi]
        f, n, _, _ = ELEMENTS[b.type]
        if f not in FACES or not (1 <= k <= len(FACES[f])):
            continue
        face = FACES[f][k - 1]
        idx = t.full[bi][row]
        cn = [idx[i] for i in face]
        nodes.extend(cn)
        if (f, n) in FACE_MIDS:
            nodes.extend(idx[i] for i in FACE_MIDS[(f, n)][k - 1])
        p = d.coords[cn]
        tris.append(p[[0, 1, 2]])
        if len(cn) == 4:
            tris.append(p[[0, 2, 3]])
    return np.unique(np.asarray(nodes, dtype=np.int64)), (np.asarray(tris).reshape(-1, 3, 3))


def _element_half_thickness(d: Deck) -> dict[int, float]:
    """{element id: half its shell thickness} of the shell elements in a *SHELL SECTION (a section with nodal
    thickness: half the largest thickness of its nodes, else of the card)."""
    nodal = nodal_thickness(d)
    lookup = d.element_lookup()
    out: dict[int, float] = {}
    for sec in shell_sections(d):
        ids = d.elsets.get(sec["elset"])
        if ids is None:
            continue
        for e in ids.tolist():
            t = sec["thickness"] or 0.0
            if sec["nodal"] and int(e) in lookup:
                bi, row = lookup[int(e)]
                t = max([nodal.get(int(n), t) for n in d.blocks[bi].conn[row]] + [t])
            out[int(e)] = 0.5 * float(t)
    return out


def _tie_surface(d: Deck, t: E.ElementTable, faces: list[tuple[int, int]], lookup: dict, half: dict[int, float]) -> tuple[np.ndarray, np.ndarray, float]:
    """(node indices, (T,3,3) triangles, offset) of a tie surface. Solid faces as _surface_nodes. A shell side (S1, S2,
    PR-D4) is its element's mid-plane (every node, triangles of the corners) and may lie half the shell's thickness
    off what it is tied to (the offset); a shell edge (S3 onwards) is its edge's nodes, without triangles."""
    from .common import EDGES

    solid = [(e, k) for e, k in faces if e in lookup and d.blocks[lookup[e][0]].type.upper() not in SHELL_TYPES]
    nodes, tris = _surface_nodes(d, t, solid, lookup)
    nodes, tris = [nodes], [tris]
    offset = 0.0
    for eid, k in faces:
        if eid not in lookup or (eid, k) in solid:
            continue
        bi, row = lookup[eid]
        f, n, nc, _ = ELEMENTS[d.blocks[bi].type]
        idx = t.full[bi][row]
        if k <= 2:
            nodes.append(np.asarray(idx, dtype=np.int64))
            p = d.coords[list(idx[:nc])]
            tris.append(p[[0, 1, 2]][None])
            if nc == 4:
                tris.append(p[[0, 2, 3]][None])
            offset = max(offset, half.get(int(eid), 0.0))
        elif k - 3 < len(EDGES[f]):
            a, b = EDGES[f][k - 3]
            nodes.append(np.asarray([idx[a], idx[b]] + ([idx[nc + k - 3]] if n > nc else []), dtype=np.int64))
    return np.unique(np.concatenate(nodes)), np.concatenate([x.reshape(-1, 3, 3) for x in tris]), offset


def distance_to_triangles(pts: np.ndarray, tris: np.ndarray, k: int = 8, chunk: int = 512) -> np.ndarray:
    if len(tris) == 0:
        return np.full(len(pts), np.inf)
    cen = tris.mean(axis=1)
    k = min(k, len(tris))
    out = np.empty(len(pts))
    for s in range(0, len(pts), chunk):
        p = pts[s:s + chunk]
        d2 = ((p[:, None, :] - cen[None, :, :]) ** 2).sum(axis=2)
        near = np.argpartition(d2, k - 1, axis=1)[:, :k]
        best = np.full(len(p), np.inf)
        for j in range(k):
            tri = tris[near[:, j]]
            best = np.minimum(best, point_triangle_distance(p, tri[:, 0], tri[:, 1], tri[:, 2]))
        out[s:s + chunk] = best
    return out


def check_surfaces_and_ties(r: Report, d: Deck, t: E.ElementTable, expect: dict[str, Any], tie_tol: float | None) -> None:
    from .common import FACES
    keys, fe, fk = E.face_keys(d, t)
    lookup = d.element_lookup()
    if len(keys):
        uniq, inv, cnt = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
        face_count = {(int(e), int(k)): int(cnt[i]) for e, k, i in zip(fe, fk, inv.ravel())}
    else:
        face_count = {}
    bad_label, interior, unknown = {}, {}, {}
    for name, s in d.surfaces.items():
        if s["type"] != "ELEMENT":
            continue
        for eid, k in s["faces"]:
            if eid not in lookup:
                unknown.setdefault(name, []).append(eid)
                continue
            etype = d.blocks[lookup[eid][0]].type
            f = ELEMENTS[etype][0]
            if etype in SHELL_TYPES:
                # a shell: S1 the negative side, S2 the positive side, S3 onwards its edges (CalculiX's labels)
                if not (1 <= k <= 2 + ELEMENTS[etype][2]):
                    bad_label.setdefault(name, []).append([eid, k])
                continue
            if f not in FACES or not (1 <= k <= len(FACES[f])):
                bad_label.setdefault(name, []).append([eid, k])
            elif face_count.get((eid, k), 0) != 1:
                interior.setdefault(name, []).append([eid, k])
    if any(s["type"] == "ELEMENT" for s in d.surfaces.values()):
        r.check("surface_elements_exist", not unknown, {}, {n: v[:LIST_MAX] for n, v in unknown.items()})
        r.check("surface_face_labels", not bad_label, {}, {n: v[:LIST_MAX] for n, v in bad_label.items()})
        r.check("surface_faces_on_boundary", not interior, {}, {n: [len(v), v[:LIST_MAX]] for n, v in interior.items()},
                "every S-face of an element-based surface is a free face of the solid mesh")
    else:
        r.skip("surface_faces_on_boundary", "no element-based *SURFACE in the deck")
    # ties
    exp_ties = expect.get("ties")
    if exp_ties is not None:
        r.check("tie_count", len(d.ties) == int(exp_ties), int(exp_ties), len(d.ties))
    if not d.ties:
        if exp_ties is None:
            r.skip("ties", "no *TIE in the deck")
        return
    tie_rows = []
    half: dict[int, float] | None = None
    for tie in d.ties:
        name = tie["name"] or f"line {tie['line']}"
        s, m = d.surfaces.get(tie["slave"]), d.surfaces.get(tie["master"])
        ok = r.check(f"tie[{name}].surfaces_exist", s is not None and m is not None, [tie["slave"], tie["master"]],
                     [tie["slave"] if s else None, tie["master"] if m else None])
        if not ok:
            continue
        r.check(f"tie[{name}].distinct", tie["slave"] != tie["master"], "two different surfaces", [tie["slave"], tie["master"]])
        ns, nm = len(s["faces"]), len(m["faces"])
        if not r.check(f"tie[{name}].non_empty", ns > 0 and nm > 0, "> 0 faces each", {"slave": ns, "master": nm}):
            continue
        if half is None:
            half = _element_half_thickness(d)
        snodes, stris, s_off = _tie_surface(d, t, s["faces"], lookup, half)
        mnodes, mtris, m_off = _tie_surface(d, t, m["faces"], lookup, half)
        shared = np.intersect1d(snodes, mnodes)
        r.check(f"tie[{name}].no_shared_nodes", len(shared) == 0, 0, int(len(shared)),
                "slave and master of a tie must be separate node sets (shared topology needs no tie)")
        edge = float(np.mean(np.linalg.norm(mtris[:, 0] - mtris[:, 1], axis=1))) if len(mtris) else 0.0
        span = float(np.linalg.norm(d.coords.max(axis=0) - d.coords.min(axis=0)))
        tol = tie_tol if tie_tol is not None else max(1e-6 * span, 0.05 * edge)
        # a shell's side lies on its mid-plane, half its thickness off the face it is tied to (PR-D4); the slave's own
        # side is measured on its mid-plane too, and a shell edge (rim) on another shell sits half that shell's wall off
        tol += s_off + m_off
        # a shell side tied face on face is measured at its elements' centres: the slave is the elements whose centre
        # lies on the master face, and an element on the rim of the master face reaches past it with its outer nodes
        # (CalculiX leaves those untied)
        side = [(e, k) for e, k in s["faces"] if k <= 2 and e in lookup and d.blocks[lookup[e][0]].type.upper() in SHELL_TYPES]
        points = d.coords[snodes]
        if side:
            centres = []
            for e, _ in side:
                bi, row = lookup[e]
                nc = ELEMENTS[d.blocks[bi].type][2]
                centres.append(d.coords[list(t.full[bi][row][:nc])].mean(axis=0))
            rest = [(e, k) for e, k in s["faces"] if (e, k) not in set(side)]
            points = np.concatenate([np.asarray(centres), d.coords[_tie_surface(d, t, rest, lookup, half)[0]]]) if rest else np.asarray(centres)
        dist = distance_to_triangles(points, mtris)
        within = float(np.mean(dist <= tol)) if len(dist) else 0.0
        r.check(f"tie[{name}].coincident", within >= 0.99, f">= 99% of slave nodes within {tol:.3g}",
                round(within, 4), f"max slave-to-master distance {float(dist.max()) if len(dist) else float('nan'):.3g}, "
                                  f"mean {float(dist.mean()) if len(dist) else float('nan'):.3g}")
        area = lambda tr: float(0.5 * np.linalg.norm(np.cross(tr[:, 1] - tr[:, 0], tr[:, 2] - tr[:, 0]), axis=1).sum())  # noqa: E731
        tie_rows.append({"name": name, "slave": tie["slave"], "master": tie["master"], "slave_faces": ns, "master_faces": nm,
                         "slave_area": area(stris), "master_area": area(mtris), "max_distance": float(dist.max()) if len(dist) else None, "tol": tol})
    r.extra.setdefault("stats", {})["ties"] = tie_rows


def check_connections(r: Report, d: Deck, t: E.ElementTable, expect: dict[str, Any]) -> None:
    """The connection block of a deck (Wave D PR-D6): beam bolts, couplings, pre-tension sections, contact pairs.
    Nothing is checked, and no row is written, for a deck without any of them (unless counts are expected)."""
    c = d.connections
    want = expect.get("connections")
    blocks = c.get("blocks") or []
    if not (blocks or c.get("couplings") or c.get("pretension") or c.get("contact_pairs") or want):
        return
    mesh_nodes = set(d.node_ids.tolist())
    own = {int(n): xyz for n, xyz in zip(c["node_ids"].tolist(), c["coords"])}
    known = mesh_nodes | set(own)
    xyz_of = dict(own)
    index = d.node_index()
    beams = {int(e): row for b in blocks if b.type == "B31" for e, row in zip(b.ids.tolist(), b.conn.tolist())}
    springs = {int(e): row for b in blocks if b.type == "SPRING2" for e, row in zip(b.ids.tolist(), b.conn.tolist())}
    ids = [int(e) for b in blocks for e in b.ids.tolist()]
    clash = sorted(set(ids) & set(t.ids.tolist())) + sorted({e for e in ids if ids.count(e) > 1})
    r.check("connections.element_ids", not clash, "ids of their own", clash[:LIST_MAX], "connection elements are numbered after the mesh")
    missing = sorted({int(n) for row in list(beams.values()) + list(springs.values()) for n in row if int(n) not in known})
    r.check("connections.node_refs", not missing, 0, missing[:LIST_MAX], "every node of a beam or a spring is defined")

    def pos(n: int) -> np.ndarray | None:
        if n in xyz_of:
            return np.asarray(xyz_of[n])
        return d.coords[index[n]] if n in index else None

    # beams: a section, two distinct nodes, a length
    sectioned = set()
    for bs in c["beam_sections"]:
        sectioned |= set(d.elsets.get(bs["elset"], np.zeros(0, dtype=np.int64)).tolist())
    bad = []
    for e, (n1, n2) in beams.items():
        p1, p2 = pos(int(n1)), pos(int(n2))
        if e not in sectioned:
            bad.append(f"beam {e}: no *BEAM SECTION")
        elif n1 == n2 or p1 is None or p2 is None or float(np.linalg.norm(p1 - p2)) <= 0.0:
            bad.append(f"beam {e}: its two nodes are one node or one point")
    r.check("connections.beams", not bad, "a section and two distinct nodes each", bad[:LIST_MAX], f"{len(beams)} beam(s)")
    no_mat = [bs["elset"] for bs in c["beam_sections"] if bs["material"] not in c["materials"]]
    r.check("connections.beam_material", not no_mat, "every beam section names a material of the deck", no_mat[:LIST_MAX])
    # springs: a *SPRING card with a stiffness, an orientation that exists
    sprung: dict[int, dict[str, Any]] = {}
    for sp in c["springs"]:
        for e in d.elsets.get(sp["elset"], np.zeros(0, dtype=np.int64)).tolist():
            sprung[int(e)] = sp
    bad = [f"spring {e}: no *SPRING" for e in springs if e not in sprung]
    bad += [f"*SPRING {sp['elset']}: no positive stiffness" for sp in c["springs"] if not sp["stiffness"] or sp["stiffness"] <= 0]
    bad += [f"*SPRING {sp['elset']}: orientation {sp['orientation']} is not defined" for sp in c["springs"]
            if sp["orientation"] and sp["orientation"] not in c["orientations"]]
    r.check("connections.springs", not bad, "a *SPRING card with a stiffness each", bad[:LIST_MAX], f"{len(springs)} spring(s)")
    # couplings: the surface exists and holds faces, the reference node exists, kinematic on dofs 1 to 3, and no node
    # is the dependent of two constraints (two couplings, or a coupling and the slave side of a tie)
    lookup = d.element_lookup()
    bad = []
    owner: dict[int, str] = {}
    twice: list[str] = []
    tie_slaves: set[int] = set()
    for tie in d.ties:
        s = d.surfaces.get(tie["slave"])
        if s:
            for e, f in s["faces"]:
                if e in lookup:
                    tie_slaves.update(_face_node_ids(d, lookup, e, f))
    for cp in c["couplings"]:
        s = d.surfaces.get(cp["surface"])
        if cp["ref_node"] not in known:
            bad.append(f"coupling {cp['name']}: reference node {cp['ref_node']} is not defined")
        if not s or not s["faces"]:
            bad.append(f"coupling {cp['name']}: surface {cp['surface']} does not exist or is empty")
            continue
        if cp["kind"] != "KINEMATIC" or cp["dofs"] != [1, 2, 3]:
            bad.append(f"coupling {cp['name']}: not *KINEMATIC on dofs 1 to 3 (CalculiX 2.21 takes no other)")
        nodes: set[int] = set()
        for e, f in s["faces"]:
            if e not in lookup:
                bad.append(f"coupling {cp['name']}: element {e} of its surface is not in the mesh")
                break
            nodes.update(_face_node_ids(d, lookup, e, f))
        for n in nodes:
            if n in owner and owner[n] != cp["name"]:
                twice.append(f"node {n}: coupled by {owner[n]} and {cp['name']}")
            owner[n] = cp["name"]
        hit = sorted(nodes & tie_slaves)
        if hit:
            twice.append(f"coupling {cp['name']}: {len(hit)} node(s) are also on the slave side of a tie, e.g. {hit[:3]}")
    r.check("connections.couplings", not bad, "surface with faces, reference node, kinematic 1 to 3", bad[:LIST_MAX], f"{len(c['couplings'])} coupling(s)")
    r.check("connections.dependent_once", not twice, "no node constrained twice", twice[:LIST_MAX])
    # pre-tension sections: on a beam of the block, a node of its own used once and by no element, and not on the
    # reference node of a coupling (CalculiX 2.21: the two kinds of constraint on one node end in a singular matrix
    # once a contact pair is in the model)
    refs = {cp["ref_node"] for cp in c["couplings"]}
    used_by_elements = {int(n) for row in list(beams.values()) + list(springs.values()) for n in row}
    bad = []
    seen_nodes: dict[int, int] = {}
    seen_elems: dict[int, int] = {}
    for pt in c["pretension"]:
        if pt["element"] is None or pt["element"] not in beams:
            bad.append(f"line {pt['line']}: ELEMENT={pt['element']} is not a B31 of the connection block")
            continue
        if pt["node"] is None or pt["node"] not in known:
            bad.append(f"line {pt['line']}: pre-tension node {pt['node']} is not defined")
            continue
        seen_nodes[pt["node"]] = seen_nodes.get(pt["node"], 0) + 1
        seen_elems[pt["element"]] = seen_elems.get(pt["element"], 0) + 1
        if pt["node"] in used_by_elements or pt["node"] in mesh_nodes or pt["node"] in refs:
            bad.append(f"line {pt['line']}: pre-tension node {pt['node']} is also a node of the model")
        nrm = pt["normal"]
        if not nrm or abs(float(np.linalg.norm(nrm)) - 1.0) > 1e-6:
            bad.append(f"line {pt['line']}: the normal is not a unit vector")
        else:
            p1, p2 = pos(int(beams[pt["element"]][0])), pos(int(beams[pt["element"]][1]))
            if p1 is not None and p2 is not None and float(np.linalg.norm(p2 - p1)) > 0:
                along = float(np.dot((p2 - p1) / np.linalg.norm(p2 - p1), nrm))
                if along < 1.0 - 1e-6:
                    bad.append(f"line {pt['line']}: the normal does not run along the beam from its first node to its second ({along:.6f})")
        both = [n for n in beams[pt["element"]] if int(n) in refs]
        if len(both) == 2:
            bad.append(f"line {pt['line']}: both nodes of the pre-tensioned beam are coupling reference nodes")
    bad += [f"pre-tension node {n} is used by {k} sections" for n, k in seen_nodes.items() if k != 1]
    bad += [f"beam {e} has {k} pre-tension sections" for e, k in seen_elems.items() if k != 1]
    r.check("connections.pretension", not bad, "a beam and a node of its own each, off the coupling nodes", bad[:LIST_MAX],
            f"{len(c['pretension'])} pre-tension section(s)")
    # contact pairs: two different surfaces that exist and hold faces, an interaction that is defined
    bad = []
    for cpair in c["contact_pairs"]:
        a_, b_ = d.surfaces.get(cpair["slave"]), d.surfaces.get(cpair["master"])
        if cpair["slave"] == cpair["master"]:
            bad.append(f"line {cpair['line']}: slave and master are the same surface {cpair['slave']}")
        elif not a_ or not b_ or not a_["faces"] or not b_["faces"]:
            bad.append(f"line {cpair['line']}: surface {cpair['slave'] if not a_ or not a_['faces'] else cpair['master']} does not exist or is empty")
        elif {e for e, _ in a_["faces"]} & {e for e, _ in b_["faces"]}:
            bad.append(f"line {cpair['line']}: the two surfaces share elements")
        if cpair["interaction"] not in c["interactions"]:
            bad.append(f"line {cpair['line']}: *SURFACE INTERACTION {cpair['interaction']} is not defined")
    r.check("connections.contact_pairs", not bad, "two different surfaces and a defined interaction each", bad[:LIST_MAX],
            f"{len(c['contact_pairs'])} contact pair(s)")
    counts = {"bolts": len(c["pretension"]), "couplings": len(c["couplings"]), "pretension": len(seen_nodes), "contact_pairs": len(c["contact_pairs"]),
              "beams": len(beams), "springs": len(springs)}
    r.extra.setdefault("stats", {})["connections"] = counts
    if want:
        got = {k: counts.get(k) for k in want}
        r.check("connections.counts", got == {k: int(v) for k, v in want.items()}, want, got)


def _face_node_ids(d: Deck, lookup: dict, eid: int, k: int) -> list[int]:
    """The node ids of face Sk of a solid element (corners and mid-side nodes)."""
    from .common import ELEMENTS as _EL, FACE_MIDS as _FM, FACES as _F

    bi, row = lookup[eid]
    blk = d.blocks[bi]
    fam, n, _, dim = _EL[blk.type]
    if dim != 3 or k < 1 or k > len(_F[fam]):
        return []
    local = list(_F[fam][k - 1]) + list(_FM.get((fam, n), [()] * len(_F[fam]))[k - 1])
    return [int(blk.conn[row, i]) for i in local]


def check_bodies(r: Report, d: Deck, t: E.ElementTable, expect: dict[str, Any]) -> None:
    m = t.metrics
    vol = m["volume_iso"] if t.gmsh_ok else m["volume_linear"]
    vol = np.where(np.isfinite(vol), np.abs(vol), 0.0)
    solid = np.isin(t.family, ["tet", "hex", "wedge"])
    order = expect.get("order") or E.order_of(t)
    rel = float(expect.get("volume_rel", 0.03 if order == 1 else 0.005))
    total = float(vol[solid].sum())
    stats = r.extra.setdefault("stats", {})
    stats.update({"nodes": int(len(d.node_ids)), "elements": int(len(t.ids)), "order": int(order),
                  "types": {b.type: int(len(b.ids)) for b in d.blocks}, "volume": total,
                  "volume_method": "isoparametric Gauss quadrature (gmsh Jacobians)" if t.gmsh_ok else "straight-sided corners"})
    if "volume" in expect:
        r.close(rel, float(expect["volume"]), total, "mesh_volume_vs_truth")
    bodies = {n: v for n, v in d.elsets.items() if n.startswith("BODY_")}
    if not bodies:
        r.skip("body_elsets", "no BODY_* element sets")
        return
    pos = {int(e): i for i, e in enumerate(t.ids)}
    per = {}
    allm = np.concatenate(list(bodies.values()))
    r.check("body_elsets_disjoint", len(np.unique(allm)) == len(allm), len(allm), int(len(np.unique(allm))),
            "an element belongs to one body")
    covered = np.isin(t.ids[solid], allm)
    r.check("body_elsets_cover_solids", bool(covered.all()), int(solid.sum()), int(covered.sum()), "every solid element is in a BODY_ set")
    for n, ids in bodies.items():
        per[n] = float(sum(vol[pos[int(e)]] for e in ids if int(e) in pos and solid[pos[int(e)]]))
    stats["body_volumes"] = per
    r.close(1e-9, total, float(sum(per.values())), "body_volumes_sum_to_total")
    for n, v in (expect.get("body_volumes") or {}).items():
        key = n.upper() if n.upper() in per else ("BODY_" + n.upper())
        r.close(rel, float(v), per.get(key), f"body_volume[{key}]")


def check_shells(r: Report, d: Deck, t: E.ElementTable, expect: dict[str, Any]) -> None:
    """Shell elements (Wave D): every one in exactly one *SHELL SECTION that names a material, thickness positive
    (the card's and, with NODAL THICKNESS, the entry of every node), not inverted, normals consistent across every
    edge two elements share, and no element thicker than the smallest radius its wall bends with. The radius is read
    from the mesh: on a quadratic element from how far a mid-side node stands off its chord along the element normal
    (chord^2 / 8 x offset), and for every order from the angle between the normals of two neighbours and the distance
    of their centres. Two neighbours more than KINK_DEG apart meet at a junction and are left out."""
    shell = np.isin(t.types, list(SHELL_TYPES))
    if not shell.any():
        r.skip("shell_sections", "no shell elements in the deck")
        return
    sections = shell_sections(d)
    if not sections:
        # a mesh-only surface deck (element type surface_tri / surface_quad: S3, S6, S4, S8 with no section, no
        # material) is the deck it always was; the shell checks are for decks that the shell job writes (gate run
        # PR-D8: the audit row quality_export/D04/server/export.inp failed here although its deck had not changed)
        r.skip("shell_sections", "no *SHELL SECTION in the deck: a mesh-only surface deck, not a shell deck")
        return
    pos = {int(e): i for i, e in enumerate(t.ids)}
    n_el = len(t.ids)
    count = np.zeros(n_el, dtype=np.int64)
    thick = np.full(n_el, np.nan)
    by_node = nodal_thickness(d)
    node_pos = d.node_index()
    node_t = np.full(len(d.node_ids), np.nan)
    for nid, v in by_node.items():
        if nid in node_pos:
            node_t[node_pos[nid]] = v
    unknown, no_material, bad_thickness, not_shell = [], [], [], []
    nodal_missing = 0
    nodal_el = np.zeros(n_el, dtype=bool)
    for s in sections:
        members = d.elsets.get(s["elset"])
        if members is None:
            unknown.append(s["elset"])
            continue
        if not s["material"]:
            no_material.append(s["elset"])
        if s["thickness"] is None or not s["thickness"] > 0:
            bad_thickness.append([s["elset"], s["thickness"]])
        idx = np.array([pos[int(e)] for e in members if int(e) in pos], dtype=np.int64)
        if len(idx) and not shell[idx].all():
            not_shell.append(s["elset"])
        count[idx] += 1
        thick[idx] = s["thickness"] if s["thickness"] is not None else np.nan
        nodal_el[idx] = bool(s["nodal"])
    # geometry of every shell element: corner points, normal, centre, thickness at its nodes
    normal = np.zeros((n_el, 3))
    centre = np.zeros((n_el, 3))
    inverted = np.zeros(n_el, dtype=bool)
    radius = np.full(n_el, np.inf)
    ea, eb, ee = [], [], []
    for bi, b in enumerate(d.blocks):
        if b.type not in SHELL_TYPES or not len(b.ids):
            continue
        rows = np.array([pos[int(e)] for e in b.ids], dtype=np.int64)
        c = t.corners[bi]
        P = d.coords[c][:, :, :3]
        k = c.shape[1]
        corner_n = np.stack([np.cross(P[:, (i + 1) % k] - P[:, i], P[:, (i - 1) % k] - P[:, i]) for i in range(k)], axis=1)
        nrm = corner_n.sum(axis=1)
        length = np.linalg.norm(nrm, axis=1)
        nrm = nrm / np.where(length > 0, length, 1.0)[:, None]
        normal[rows], centre[rows] = nrm, P.mean(axis=1)
        inverted[rows] = (np.einsum("ecj,ej->ec", corner_n, nrm) <= 0).any(axis=1) | (length <= 0)
        for i in range(k):
            ea.append(c[:, i]); eb.append(c[:, (i + 1) % k]); ee.append(rows)
        full = t.full[bi]
        if nodal_el[rows].any():
            tn = node_t[full]
            sel = nodal_el[rows]
            nodal_missing += int((~(tn[sel] > 0)).sum())
            with np.errstate(invalid="ignore"):
                thick[rows[sel]] = np.nanmax(np.where(np.isfinite(tn[sel]), tn[sel], -np.inf), axis=1)
        table = MIDSIDE.get((ELEMENTS[b.type][0], ELEMENTS[b.type][1])) or {}
        for mid, (a, cc) in table.items():
            pa, pc, pm = d.coords[full[:, a], :3], d.coords[full[:, cc], :3], d.coords[full[:, mid], :3]
            chord = np.linalg.norm(pc - pa, axis=1)
            sag = np.abs(np.einsum("ej,ej->e", pm - 0.5 * (pa + pc), nrm))
            with np.errstate(divide="ignore", invalid="ignore"):
                rad = np.where(sag > 1e-9 * chord, chord ** 2 / (8.0 * sag), np.inf)
            radius[rows] = np.minimum(radius[rows], rad)
    r.check("shell_section_sets_exist", not unknown, [], unknown[:LIST_MAX], "the ELSET of every *SHELL SECTION is defined")
    once = count[shell] == 1
    r.check("shell_elements_in_one_section", bool(once.all()) and not not_shell, int(shell.sum()), int(once.sum()),
            f"in none: {_first(t.ids[shell][count[shell] == 0])}; in several: {_first(t.ids[shell][count[shell] > 1])}"
            + (f"; sections with other elements: {not_shell[:LIST_MAX]}" if not_shell else ""))
    r.check("shell_section_material", not no_material, [], no_material[:LIST_MAX], "every *SHELL SECTION names a material")
    with np.errstate(invalid="ignore"):
        thin = shell & (count >= 1) & ~(thick > 0)
    r.check("shell_thickness_positive", not bad_thickness and nodal_missing == 0 and not thin.any(), "thickness > 0",
            {"sections": bad_thickness[:LIST_MAX], "nodes_without_positive_thickness": nodal_missing, "elements": _first(t.ids[thin])},
            "the thickness of every section and, with NODAL THICKNESS, of every node of its elements")
    r.check("shell_elements_not_inverted", not inverted[shell].any(), 0, int(inverted[shell].sum()),
            f"a corner turns against the element normal: {_first(t.ids[inverted])}")
    # edges: two elements must run along a shared edge in opposite directions
    A, B, EL = np.concatenate(ea), np.concatenate(eb), np.concatenate(ee)
    lo, hi = np.minimum(A, B), np.maximum(A, B)
    key = lo.astype(np.int64) * (int(len(d.node_ids)) + 1) + hi
    order = np.argsort(key, kind="stable")
    key, forward, EL = key[order], (A < B)[order], EL[order]
    _, start, cnt = np.unique(key, return_index=True, return_counts=True)
    two = start[cnt == 2]
    flipped = forward[two] == forward[two + 1]
    e1, e2 = EL[two], EL[two + 1]
    r.check("shell_normals_consistent", not flipped.any(), 0, int(flipped.sum()),
            f"edges of exactly two shell elements that run the same way in both (the normals flip there): elements {_first(t.ids[e1[flipped]])}")
    cos = np.clip(np.einsum("ej,ej->e", normal[e1], normal[e2]) * np.where(flipped, -1.0, 1.0), -1.0, 1.0)
    angle = np.arccos(cos)
    smooth = (angle > 1e-9) & (angle <= np.radians(KINK_DEG))
    rad = np.linalg.norm(centre[e1] - centre[e2], axis=1)[smooth] / angle[smooth]
    np.minimum.at(radius, e1[smooth], rad)
    np.minimum.at(radius, e2[smooth], rad)
    with np.errstate(invalid="ignore"):
        thick_el = shell & (thick > radius)
        ratio = np.where(shell & np.isfinite(radius) & (thick > 0), thick / radius, 0.0)
    r.check("shell_thickness_vs_curvature", not thick_el.any(), "thickness <= smallest radius of the wall", int(thick_el.sum()),
            f"worst thickness / radius {float(ratio.max()) if ratio.size else 0.0:.3g}; elements: {_first(t.ids[thick_el])}")
    area = np.where(np.isfinite(t.metrics.get("volume_iso", np.full(n_el, np.nan))), np.abs(t.metrics.get("volume_iso", np.zeros(n_el))), 0.0) \
        if t.gmsh_ok else np.zeros(n_el)
    quads = shell & (t.family == "quad")
    stats = r.extra.setdefault("stats", {})
    stats["shell"] = {"elements": int(shell.sum()), "quads": int(quads.sum()), "quad_fraction": float(quads.sum() / shell.sum()),
                      "sections": len(sections), "nodal_thickness_nodes": len(by_node),
                      "area": float(area[shell].sum()), "volume": float(np.nansum(area[shell] * np.where(thick[shell] > 0, thick[shell], 0.0))),
                      "free_edges": int((cnt == 1).sum()), "junction_edges": int((cnt > 2).sum()), "kinks": int((angle > np.radians(KINK_DEG)).sum()),
                      "thickness_over_radius_max": float(ratio.max()) if ratio.size else 0.0}
    bodies = [v for n, v in d.elsets.items() if n.startswith("BODY_")]
    if bodies:
        r.check("body_elsets_cover_shells", bool(np.isin(t.ids[shell], np.concatenate(bodies)).all()), int(shell.sum()),
                int(np.isin(t.ids[shell], np.concatenate(bodies)).sum()), "every shell element is in a BODY_ set")
    if "shell_area" in expect and t.gmsh_ok:
        r.close(float(expect.get("shell_area_rel", 0.005)), float(expect["shell_area"]), stats["shell"]["area"], "shell_area_vs_truth")
    if "min_quad_fraction" in expect:
        r.check("shell_quad_fraction", stats["shell"]["quad_fraction"] >= float(expect["min_quad_fraction"]),
                f">= {expect['min_quad_fraction']}", stats["shell"]["quad_fraction"])


def validate(args: dict[str, Any]) -> Report:
    r = Report("inp_validate")
    d = parse(args["inp"])
    expect = args.get("expect") or {}
    summary = load_json_arg(args.get("summary"))
    t = E.build(d)
    E.compute_metrics(d, t, use_gmsh=args.get("quality", True) is not False or bool(expect.get("volume")))
    check_syntax(r, d)
    check_order(r, d, expect.get("mesh_only", True))
    check_ids(r, d, t)
    check_winding(r, d, t)
    check_hex(r, d, t, expect)
    if "order" in expect:
        r.check("element_order", E.order_of(t) == int(expect["order"]), int(expect["order"]), E.order_of(t))
    if args.get("quality", True):
        check_quality(r, d, t, summary, args.get("thresholds"))
    check_nodes(r, d, t, summary)
    check_surfaces_and_ties(r, d, t, expect, args.get("tie_tol"))
    check_connections(r, d, t, expect)
    check_bodies(r, d, t, expect)
    check_shells(r, d, t, expect)
    if summary:
        r.check("element_count_vs_summary", int(summary.get("num_elements", -1)) == len(t.ids), summary.get("num_elements"), len(t.ids))
        r.check("node_count_vs_summary", int(summary.get("num_nodes", -1)) == len(d.node_ids), summary.get("num_nodes"), len(d.node_ids))
    if t.gmsh_error:
        r.extra.setdefault("stats", {})["gmsh_error"] = t.gmsh_error
    return r


if __name__ == "__main__":
    cli("inp_validate", validate)
