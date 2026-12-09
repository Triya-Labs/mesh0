"""CalculiX .inp writer with node sets, element sets and element-face surfaces.

gmsh's own Abaqus writer would emit surface triangles of named faces as real CPS3/CPS6 shell
elements and knows nothing about *SURFACE, so we write the deck ourselves.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

import numpy as np

from .elements import CCX_SUPPORTED


# Consistent unit systems for the deck's length unit (CalculiX itself is unit-agnostic).
UNIT_SYSTEMS = {
    "mm": "Consistent set: mm, N, MPa, tonne, s (density in t/mm^3, e.g. steel 7.85e-9).",
    "m": "Consistent set: m, N, Pa, kg, s (density in kg/m^3, e.g. steel 7850).",
}


def safe_name(name: str, used: set[str] | None = None) -> str:
    s = re.sub(r"[^A-Za-z0-9_\-]+", "_", name.strip()).strip("_") or "SET"
    if s[0].isdigit():
        s = "S_" + s
    s = s[:70].upper()
    if used is not None:
        base, k = s, 2
        while s in used:
            s = f"{base}_{k}"
            k += 1
        used.add(s)
    return s


def plain_name(name: str) -> str:
    """The name as CalculiX would see it if only case and spaces changed."""
    return re.sub(r"\s+", "_", name.strip()).upper()


def renamed(name: str, written: str) -> bool:
    """True when writing `name` as `written` changed more than case and spaces (characters CalculiX cannot take,
    a leading digit, more than 70 characters, or a clash with another set)."""
    return written != plain_name(name)


def _savetxt(f, rows: np.ndarray, fmt: str | list[str], delimiter: str = ", ", newline: str = "\n", chunk: int = 20000) -> None:
    """np.savetxt(f, rows, fmt, delimiter, newline) for a 2D array, byte for byte, about 3x faster on large decks: one
    %-format over a block of rows instead of one per row (PR-20 profiling: savetxt took ~14 s of a 105 s F03 job)."""
    rows = np.asarray(rows)
    if rows.ndim != 2 or not rows.size:
        np.savetxt(f, rows, fmt=fmt, delimiter=delimiter, newline=newline)
        return
    fmts = [fmt] * rows.shape[1] if isinstance(fmt, str) else list(fmt)
    line = delimiter.join(fmts) + newline
    for i in range(0, len(rows), chunk):
        block = rows[i: i + chunk]
        f.write((line * len(block)) % tuple(block.ravel().tolist()))


def _rows(f, ids: Iterable[int], per_line: int = 16) -> None:
    arr = np.asarray(list(ids) if not isinstance(ids, np.ndarray) else ids, dtype=np.int64).ravel()
    if arr.size == 0:
        return
    full = arr.size // per_line * per_line
    if full:
        _savetxt(f, arr[:full].reshape(-1, per_line), "%d", newline=",\n")
    rest = arr[full:]
    if rest.size:
        f.write(", ".join(str(int(v)) for v in rest) + "\n")


def write_inp(path: str, *, heading: str, nodes: np.ndarray, blocks: list[dict[str, Any]],
              node_sets: dict[str, np.ndarray], element_sets: dict[str, np.ndarray],
              surfaces: dict[str, list[tuple[int, int]]], units: str = "mm",
              ties: list[dict[str, Any]] | None = None,
              equations: list[list[tuple[int, float]]] | None = None,
              comments: list[str] | None = None,
              shell_sections: list[dict[str, Any]] | None = None,
              nodal_thickness: list[tuple[int, float]] | None = None, connections: Any | None = None) -> dict[str, Any]:
    """
    nodes: (N,3) float, node id = row index + 1
    blocks: [{ccx: 'C3D10', conn: (E,n) int 1-based node ids in Abaqus order, elset: str, first_id: int}]
    node_sets / element_sets: name -> 1-based ids
    surfaces: name -> [(element id, local face 1-based)]
    ties: [{name, slave, master, comment}] with slave / master naming entries of `surfaces`
    equations: [[(node id, coefficient), ...]] linear constraints, the first node is the dependent one; written for
        each of the 3 translational dofs
    comments: extra comment lines for the head of the deck (instanced meshing says how the mesh was made)
    shell_sections (Wave D PR-D3): [{elset: an entry of `element_sets`, thickness, material, nodal: the thickness comes
        from `nodal_thickness`, offset (optional), comment}], written as *SHELL SECTION in list order. The material is
        named, never defined here: the deck has no materials
    nodal_thickness: [(node id, thickness)] for the nodes of the sections with `nodal`, written as *NODAL THICKNESS
    connections: the connection block of worker/connections.py (a Deck), or None. Its keyword lines (reference, cut and
        pre-tension nodes, beam and spring elements, placeholder material and sections, couplings, pre-tension
        sections, contact pairs) are written after the ties, naming the deck's surfaces as they were written; its
        elements are numbered after the mesh's and are not in EALL

    Returns the element types left out, the element count and `names`: {kind: {name given: name written}}.
    """
    used_el: set[str] = set()
    used_n: set[str] = set()
    used_s: set[str] = set()
    skipped: list[str] = []
    names: dict[str, dict[str, str]] = {"elset": {}, "nset": {}, "surface": {}}
    with open(path, "w") as f:
        f.write(f"*HEADING\n{heading}\n")
        f.write(f"** Units: {units} (length). {UNIT_SYSTEMS.get(units, 'CalculiX is unit-agnostic: use a consistent system.')}\n")
        f.write("** Generated by mesh0 mesher\n")
        for line in comments or []:
            f.write(f"** {line}\n")
        f.write("*NODE, NSET=NALL\n")
        ids = np.arange(1, len(nodes) + 1, dtype=np.int64)
        _savetxt(f, np.column_stack([ids, np.asarray(nodes, dtype=np.float64)]), ["%d", "%.10g", "%.10g", "%.10g"])
        for b in blocks:
            ccx = b["ccx"]
            if ccx not in CCX_SUPPORTED:
                skipped.append(ccx)
                continue
            elset = safe_name(b["elset"], used_el) if b.get("elset") else None
            header = f"*ELEMENT, TYPE={ccx}" + (f", ELSET={elset}" if elset else "")
            f.write(header + "\n")
            f.flush()
            conn = np.asarray(b["conn"], dtype=np.int64)
            eids = np.arange(b["first_id"], b["first_id"] + len(conn), dtype=np.int64)
            rows = np.column_stack([eids, conn])
            if rows.shape[1] <= 16:
                _savetxt(f, rows, "%d")
            else:
                # CalculiX reads at most 16 entries per line: id + 15 nodes, continuation line(s) for the rest
                first, rest = rows[:, :16], rows[:, 16:]
                body = np.char.add(np.char.add([", ".join(map(str, r)) for r in first], ",\n"), [", ".join(map(str, r)) for r in rest])
                f.write("\n".join(body) + "\n")
        used_el.add("EALL")
        f.write("*ELSET, ELSET=EALL, GENERATE\n")
        total = sum(len(b["conn"]) for b in blocks if b["ccx"] in CCX_SUPPORTED)
        f.write(f"1, {total}, 1\n")
        for name, ids in element_sets.items():
            if len(ids) == 0:
                continue
            names["elset"][name] = safe_name(name, used_el)
            f.write(f"*ELSET, ELSET={names['elset'][name]}\n")
            _rows(f, ids)
        for name, ids in node_sets.items():
            if len(ids) == 0:
                continue
            names["nset"][name] = safe_name(name, used_n)
            f.write(f"*NSET, NSET={names['nset'][name]}\n")
            _rows(f, ids)
        for name, faces in surfaces.items():
            if not faces:
                continue
            names["surface"][name] = safe_name(name, used_s)
            f.write(f"*SURFACE, NAME={names['surface'][name]}, TYPE=ELEMENT\n")
            f.writelines(f"{int(eid)}, S{int(lf)}\n" for eid, lf in faces)
        used_t: set[str] = set()
        for t in ties or []:
            slave, master = names["surface"].get(t["slave"]), names["surface"].get(t["master"])
            if not slave or not master:
                continue
            if t.get("comment"):
                f.write(f"** {t['comment']}\n")
            f.write(f"*TIE, NAME={safe_name(t['name'], used_t)}\n{slave}, {master}\n")
        if equations:
            f.write(f"** {len(equations)} node(s) added on split pyramid bases, tied to the neighbouring prism face\n")
            for terms in equations:
                for dof in (1, 2, 3):
                    f.write(f"*EQUATION\n{len(terms)}\n")
                    cells = [f"{int(n)}, {dof}, {c:.17g}" for n, c in terms]
                    f.writelines(", ".join(cells[i:i + 4]) + "\n" for i in range(0, len(cells), 4))
        for sec in shell_sections or []:
            elset = names["elset"].get(sec["elset"])
            if not elset:
                continue
            if sec.get("comment"):
                f.write(f"** {sec['comment']}\n")
            f.write(f"*SHELL SECTION, ELSET={elset}, MATERIAL={sec['material']}"
                    + (f", OFFSET={float(sec['offset']):.10g}" if sec.get("offset") else "")
                    + (", NODAL THICKNESS" if sec.get("nodal") else "") + "\n")
            f.write(f"{float(sec['thickness']):.10g}\n")
        if nodal_thickness:
            f.write("*NODAL THICKNESS\n")
            f.writelines(f"{int(n)}, {float(t):.10g}\n" for n, t in nodal_thickness)
        if connections is not None:
            f.writelines(line + "\n" for line in connections.lines(names["surface"]))
        f.write("** End of mesh. Material, steps and boundary conditions are appended by the solver setup.\n")
    return {"skipped_types": sorted(set(skipped)), "elements_written": total, "names": names}
