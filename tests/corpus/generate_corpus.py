"""Deterministic synthetic CAD corpus for the mesh0 QA audit (docs/qa-audit/EXECUTION_PLAN.md section 2).

    python3 tests/corpus/generate_corpus.py            # (re)write tests/corpus/{A..H}/, manifest.json
    python3 tests/corpus/generate_corpus.py --check    # regenerate into a temp dir, compare sha256 with manifest.json
    python3 tests/corpus/generate_corpus.py --only A01,C04 --out /tmp/x   # a subset into another directory

Every geometry is built with gmsh's OpenCASCADE kernel from fixed parameters (no randomness), single-threaded, and
written with normalised STEP / IGES headers so the bytes do not depend on the clock, the user or the file name.

Ground truth in manifest.json is computed in closed form (massprops.py and the area formulas below), never read back
from gmsh. Generation then re-imports every written file with OpenCASCADE and fails if gmsh's getMass /
getCenterOfMass / getMatrixOfInertia, the topology counts, locators, measurements, gaps, small features or the remap
design disagree with that truth beyond tolerance: a disagreement is reported, not absorbed into the truth.
Units: millimetres; inertia for unit density (mm^5) about the centroid; mass in kg for steel 7850 and aluminium
2700 kg/m^3.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import struct
import sys
import tempfile
import zlib
from pathlib import Path
from typing import Any, Callable

import gmsh
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import massprops as mp  # noqa: E402
from locate_exact import resolve as resolve_locator  # noqa: E402

PI = math.pi
DENSITY_KG_MM3 = {"steel": 7850e-9, "aluminium": 2700e-9}
FIXED_STAMP = "2000-01-01T00:00:00"
MAX_FILE_BYTES = 3 * 1024 * 1024
MAX_TOTAL_BYTES = 15 * 1024 * 1024
SMALL_FEATURE_FRACTION = 0.004  # HealingSettings.small_feature_fraction default
GAP_TOLERANCE = 0.1             # HealingSettings.gap_tolerance default
REMAP_CENTROID_TOL = 1e-3       # remap.py CENTROID_TOL (fraction of the model diagonal)
REMAP_SIZE_TOL = 0.01           # remap.py SIZE_TOL
IGES_SEW_TOL = 1e-4             # sewing tolerance that turns the corpus IGES back into its solid (cross-check only)

DEFAULT_TOL = {"volume_rel": 1e-4, "area_rel": 1e-3, "centroid_abs_frac_diag": 1e-5, "inertia_rel": 1e-3,
               "distance_abs": 1e-4, "angle_deg": 0.05, "mesh_volume_rel": {"order1": 0.03, "order2": 0.005}}
DEFAULT_BUDGET = {"server": 30, "browser": 60}
# generator cross-check tolerances (analytic vs OpenCASCADE on the written file): tighter than the audit tolerances
XCHECK = {"volume_rel": 1e-7, "area_rel": 1e-6, "centroid_abs": 1e-7, "inertia_rel": 1e-6}


# ================================================================================================
# writers
# ================================================================================================
class Writer:
    def __init__(self, out: Path):
        self.out = out

    def path(self, rel: str) -> Path:
        p = self.out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def step(self, rel: str, unit: str = "mm") -> str:
        p = self.path(rel)
        gmsh.write(str(p))
        p.write_text(normalize_step(p.read_text(encoding="latin-1"), unit), encoding="latin-1", newline="\n")
        return rel

    def iges(self, rel: str) -> str:
        p = self.path(rel)
        gmsh.write(str(p))
        p.write_text(normalize_iges(p.read_text(encoding="latin-1")), encoding="latin-1", newline="\n")
        return rel

    def brep(self, rel: str) -> str:
        p = self.path(rel)
        gmsh.write(str(p))
        return rel

    def stl(self, rel: str, size: float, curvature: int = 0) -> str:
        """Binary STL of a 2D gmsh mesh (frontal-Delaunay, one thread, so the triangles are reproducible)."""
        gmsh.option.setNumber("Mesh.MeshSizeMax", size)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", curvature)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        gmsh.option.setNumber("Mesh.Binary", 1)
        gmsh.option.setNumber("Mesh.StlOneSolidPerSurface", 0)
        gmsh.model.mesh.generate(2)
        p = self.path(rel)
        gmsh.write(str(p))
        gmsh.model.mesh.clear()
        p.write_bytes(normalize_stl(p.read_bytes()))
        return rel

    def raw(self, rel: str, data: bytes) -> str:
        self.path(rel).write_bytes(data)
        return rel


def normalize_step(text: str, unit: str = "mm") -> str:
    """Fixed FILE_NAME time stamp; optionally re-declare the length unit (the geometry must already be in that unit).

    Inch files use the form CAD exporters write: a CONVERSION_BASED_UNIT('INCH') defined as 25.4 mm."""
    text = re.sub(r"(FILE_NAME\('[^']*',')[^']*'", r"\g<1>" + FIXED_STAMP + "'", text, count=1)
    if unit == "mm":
        return text
    pat = re.compile(r"#(\d+) = \( LENGTH_UNIT\(\) NAMED_UNIT\(\*\) SI_UNIT\(\.MILLI\.,\.METRE\.\) \);")
    if not pat.search(text):
        raise RuntimeError("STEP length unit entity not found")
    # a multi-body file has one representation context (and length unit) per body: re-declare all of them
    if unit == "m":
        return pat.sub(lambda m: f"#{m.group(1)} = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );", text)
    if unit != "in":
        raise ValueError(unit)
    k = max(int(x) for x in re.findall(r"^#(\d+) =", text, re.M)) + 1
    text = pat.sub(lambda m: f"#{m.group(1)} = ( CONVERSION_BASED_UNIT('INCH',#{k}) LENGTH_UNIT() NAMED_UNIT(#{k + 2}) );", text)
    extra = (f"#{k} = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#{k + 1});\n"
             f"#{k + 1} = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );\n"
             f"#{k + 2} = DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);\n")
    return text.replace("ENDSEC;\nEND-ISO-10303-21;", extra + "ENDSEC;\nEND-ISO-10303-21;")


def _holl(s: str) -> str:
    return f"{len(s)}H{s}"


def _iges_global_fields(g: str) -> list[str]:
    fields, i, cur = [], 0, ""
    while i < len(g):
        m = re.match(r"(\d+)H", g[i:])
        if m and cur == "":
            n = int(m.group(1))
            start = i + len(m.group(0))
            cur = g[i:start + n]
            i = start + n
            continue
        c = g[i]
        if c in ",;":
            fields.append(cur)
            cur = ""
            if c == ";":
                break
        else:
            cur += c
        i += 1
    return fields


def normalize_iges(text: str, units: tuple[int, str] | None = None) -> str:
    """Rewrite the IGES global section with fixed file name, dates, author and organisation (and optionally a units
    flag / name), re-wrapped to 72 columns, and fix the terminate record."""
    lines = text.splitlines()
    sec = {k: [ln for ln in lines if len(ln) >= 73 and ln[72] == k] for k in "SGDPT"}
    f = _iges_global_fields("".join(ln[:72] for ln in sec["G"]))
    f[3] = _holl("corpus.igs")
    f[17] = _holl("20000101.000000")
    f[20] = _holl("mesh0-qa")
    f[21] = _holl("mesh0")
    if len(f) > 24:
        f[24] = _holl("20000101.000000")
    if units:
        f[13], f[14] = str(units[0]), _holl(units[1])
    g = ",".join(f) + ";"
    glines = [g[i:i + 72].ljust(72) + f"G{n + 1:7d}".replace(" ", "0") for n, i in enumerate(range(0, len(g), 72))]
    t = f"S{len(sec['S']):07d}G{len(glines):07d}D{len(sec['D']):07d}P{len(sec['P']):07d}".ljust(72) + "T0000001"
    return "\n".join(sec["S"] + glines + sec["D"] + sec["P"] + [t]) + "\n"


def normalize_stl(data: bytes) -> bytes:
    return b"mesh0 QA corpus".ljust(80, b" ") + data[80:]


def stl_triangles(data: bytes) -> np.ndarray:
    n = struct.unpack("<I", data[80:84])[0]
    rec = np.frombuffer(data[84:84 + 50 * n], dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
    return rec["v"].astype(np.float64)


def stl_volume_area(data: bytes) -> tuple[float, float]:
    """Exact volume (divergence theorem) and area of the triangle soup as written (float32 vertices)."""
    v = stl_triangles(data)
    a, b, c = v[:, 0], v[:, 1], v[:, 2]
    vol = float(np.sum(np.einsum("ij,ij->i", a, np.cross(b, c))) / 6.0)
    area = float(np.sum(np.linalg.norm(np.cross(b - a, c - a), axis=1)) / 2.0)
    return vol, area


def stl_drop_triangle(data: bytes, index: int) -> bytes:
    n = struct.unpack("<I", data[80:84])[0]
    body = data[84:84 + 50 * n]
    body = body[:50 * index] + body[50 * (index + 1):]
    return data[:80] + struct.pack("<I", n - 1) + body


def tiny_png() -> bytes:
    """A valid 8x8 grey PNG (deterministic bytes)."""
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes(range(0, 256, 32)) for _ in range(8))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


# ================================================================================================
# helpers for entries
# ================================================================================================
def F(dim: int, point, normal=None) -> dict:
    loc = {"dim": dim, "point": [float(v) for v in point]}
    if normal is not None:
        loc["normal"] = [float(v) for v in normal]
    return loc


def body_truth(m: mp.MP, locator: dict, area: float | None = None, name: str = "") -> dict:
    d = {"name": name, "locator": locator, "volume": m.volume, "centroid": m.centroid, "inertia_unit_density": m.inertia}
    if area is not None:
        d["area"] = area
    return d


def mass_kg(volume_mm3: float) -> dict:
    return {k: volume_mm3 * rho for k, rho in DENSITY_KG_MM3.items()}


def entry(gid: str, slug: str, files: dict[str, str], *, bodies: list[dict], area: float | None, topology: dict | None,
          topology_source: str = "analytic", features: list[str], locators: dict | None = None,
          n_bodies: int | None = None, **extra: Any) -> dict:  # n_bodies -1: no body count (corrupt inputs)
    """A manifest geometry, in the conventions of tests/agentic/README.md "Manifest truth conventions".

    `bodies` holds the per-body truth of the processed model (default healing: conformal, duplicates removed); the
    whole-model volume / centroid / inertia are their exact sum. Scalars without a meaningful value are left out (not
    null), so the geometry oracle only grades what is known. `topology` counts of the processed model are also flattened
    into truth.faces / edges / vertices, which the oracle grades."""
    locators = locators or {}
    tot = mp.total([b.pop("_mp") for b in bodies])
    truth: dict[str, Any] = {} if n_bodies == -1 else {"bodies": len(bodies) if n_bodies is None else n_bodies}
    if bodies:
        truth.update(volume=tot.volume, centroid=tot.centroid, inertia_unit_density=tot.inertia, mass_kg=mass_kg(tot.volume))
    if area is not None:
        truth["area"] = area
    bbox = extra.pop("bbox", None)
    if bbox is not None:
        truth["bbox"] = bbox
    if topology:
        truth.update({k: topology[k] for k in ("faces", "edges", "vertices")})
    interfaces = []
    for i in extra.pop("interfaces", []):
        interfaces.append({"kind": i["kind"], "tied": bool(i.get("tied", False)), **{k: v for k, v in i.items() if k not in ("kind", "tied")},
                           "bodies": [locators[i["a"]], locators[i["b"]]]})
    gaps = extra.pop("gaps", [])
    sf = extra.pop("small_features", {"items": [], "counts": {}})
    sf = {**sf, "min": dict(sf["counts"]), "max": dict(sf["counts"])} if sf["counts"] else sf
    truth.update({
        "body_list": bodies,
        "topology": topology,
        "interfaces": interfaces,
        "gaps": [{**g, "bodies": [locators[g["a"]], locators[g["b"]]]} for g in gaps if g["reported"]],
        "gaps_not_reported": [g for g in gaps if not g["reported"]],
        "small_features": sf,
        "measurements": extra.pop("measurements", []),
        "units": extra.pop("units", {"source_unit": None, "model_unit": "mm"}),
        "remap": extra.pop("remap", None),
        "truth_source": {"mass_properties": "analytic" if bodies else None, "area": "analytic" if area is not None else None,
                         "topology": topology_source, **extra.pop("truth_source", {})},
    })
    for k in list(extra):
        if k in ("selection_sets", "scenarios", "solver", "formats", "stl", "expect_import", "notes", "line_contacts", "cad_names", "instancing", "defeature", "midsurface", "fasteners"):
            truth[k] = extra.pop(k)
    e = {
        "id": gid, "slug": slug, "tier": gid[0], "files": files, "source_unit": truth["units"]["source_unit"] or "mm",
        "truth": truth, "locators": locators,
        "tolerances": {**DEFAULT_TOL, **extra.pop("tolerances", {})},
        "mesh_expect": {"should_mesh": True, "hex_sweepable": False, "proximity_rays": [], **extra.pop("mesh_expect", {})},
        "budget_s": extra.pop("budget_s", DEFAULT_BUDGET),
        "features": features,
    }
    if extra:
        raise TypeError(f"{gid}: unknown fields {sorted(extra)}")
    return e


def B(m: mp.MP, locator: dict, area: float | None = None, name: str = "") -> dict:
    d = body_truth(m, locator, area, name)
    d["_mp"] = m
    return d


def topo(bodies: int, faces: int, edges: int, vertices: int) -> dict:
    return {"bodies": bodies, "faces": faces, "edges": edges, "vertices": vertices}


def model(name: str) -> Any:
    gmsh.model.add(name)
    return gmsh.model.occ


def sync() -> None:
    gmsh.model.occ.synchronize()


def done() -> None:
    gmsh.model.remove()


# ================================================================================================
# Tier A: analytical primitives
# ================================================================================================
def A01(w: Writer) -> dict:
    occ = model("A01")
    occ.addBox(0, 0, 0, 100, 100, 100)
    sync()
    files = {"step": w.step("A/A01_cube_100.step"), "brep": w.brep("A/A01_cube_100.brep")}
    done()
    m = mp.box(0, 0, 0, 100, 100, 100)
    loc = {
        "body": F(3, [50, 50, 50]),
        "top": F(2, [50, 50, 100], [0, 0, 1]), "bottom": F(2, [50, 50, 0], [0, 0, -1]),
        "xmax": F(2, [100, 50, 50], [1, 0, 0]), "xmin": F(2, [0, 50, 50], [-1, 0, 0]),
        "ymin": F(2, [50, 0, 50], [0, -1, 0]), "ymax": F(2, [50, 100, 50], [0, 1, 0]),
        "edge_x_y0_z0": F(1, [50, 0, 0]), "edge_z_x100_y100": F(1, [100, 100, 50]),
        "vertex_origin": F(0, [0, 0, 0]), "vertex_far": F(0, [100, 100, 100]),
    }
    return entry("A01", "cube_100", files, bodies=[B(m, loc["body"], 6e4, "cube")], area=6e4, topology=topo(1, 6, 12, 8),
                 bbox=[0, 0, 0, 100, 100, 100], locators=loc,
                 measurements=[
                     {"name": "top_to_bottom", "a": "top", "b": "bottom", "distance": 100.0, "angle_deg": 0.0},
                     {"name": "top_to_xmax", "a": "top", "b": "xmax", "distance": 0.0, "angle_deg": 90.0},
                     {"name": "edge_to_far_vertex", "a": "edge_x_y0_z0", "b": "vertex_far", "distance": math.sqrt(2) * 100, "angle_deg": None},
                 ],
                 scenarios={
                     "split_mid": {"op": {"kind": "split", "body": "body", "point": [50, 50, 50], "normal": [0, 0, 1], "keep": "both"},
                                   "expect": {"bodies": 2, "volumes": [5e5, 5e5], "shared_faces": 1}},
                     "split_keep_positive": {"op": {"kind": "split", "body": "body", "point": [50, 50, 30], "normal": [0, 0, 1], "keep": "positive"},
                                             "expect": {"bodies": 1, "volumes": [7e5]}},
                     "sphere_of_influence": {"region": {"shape": "sphere", "center": [50, 50, 50], "radius": 20, "element_size": 2.0},
                                             "expect": {"local_h_max_inside": 2.0 * 1.5}},
                 },
                 mesh_expect={"hex_sweepable": True},
                 features=["import.step", "import.brep", "topology", "mass", "inertia", "measure.distance", "measure.angle",
                           "split.plane", "mesh.tet", "mesh.hex", "mesh.shell", "mesh.region", "quality.verdict", "quality.dof",
                           "quality.stats", "ui.histogram", "ui.stale", "ui.views", "ui.render_modes", "ui.node_mode", "export.inp"])


def A02(w: Writer) -> dict:
    r, h = 25.0, 100.0
    occ = model("A02")
    occ.addCylinder(0, 0, 0, 0, 0, h, r)
    sync()
    files = {"step": w.step("A/A02_cylinder_r25_h100.step")}
    done()
    m = mp.cylinder("z", 0, 0, r, 0, h)
    area = 2 * PI * r * (r + h)
    loc = {"body": F(3, [0, 0, 50]), "top": F(2, [0, 0, h], [0, 0, 1]), "bottom": F(2, [0, 0, 0], [0, 0, -1]),
           "lateral": F(2, [0, -r, 50], [0, -1, 0])}
    return entry("A02", "cylinder_r25_h100", files, bodies=[B(m, loc["body"], area, "cylinder")], area=area,
                 topology=topo(1, 3, 3, 2), bbox=[-r, -r, 0, r, r, h], locators=loc,
                 measurements=[{"name": "caps", "a": "top", "b": "bottom", "distance": h, "angle_deg": 0.0}],
                 features=["import.step", "topology", "mass", "inertia", "mesh.tet", "mesh.curvature", "export.inp"])


def A03(w: Writer) -> dict:
    r = 50.0
    occ = model("A03")
    occ.addSphere(0, 0, 0, r)
    sync()
    files = {"step": w.step("A/A03_sphere_r50.step")}
    done()
    m = mp.sphere([0, 0, 0], r)
    area = 4 * PI * r * r
    loc = {"body": F(3, [0, 0, 0]), "surface": F(2, [r, 0, 0])}
    return entry("A03", "sphere_r50", files, bodies=[B(m, loc["body"], area, "sphere")], area=area,
                 topology=None, topology_source="occ", bbox=[-r, -r, -r, r, r, r], locators=loc,
                 features=["import.step", "topology", "mass", "inertia", "mesh.tet", "mesh.curvature", "export.inp", "pwa.offline"])


def A04(w: Writer) -> dict:
    ri, ro, L = 20.0, 25.0, 200.0
    occ = model("A04")
    outer = occ.addCylinder(0, 0, 0, 0, 0, L, ro)
    inner = occ.addCylinder(0, 0, -1, 0, 0, L + 2, ri)
    occ.cut([(3, outer)], [(3, inner)])
    sync()
    files = {"step": w.step("A/A04_tube_ri20_ro25_l200.step")}
    done()
    m = mp.prism(mp.disc(0, 0, ro) - mp.disc(0, 0, ri), "z", 0, L)
    area = 2 * PI * (ro + ri) * L + 2 * PI * (ro * ro - ri * ri)
    loc = {"body": F(3, [0, -22.5, 100]), "outer": F(2, [0, -ro, 100], [0, -1, 0]), "inner": F(2, [0, -ri, 100], [0, 1, 0]),
           "end_bottom": F(2, [0, -22.5, 0], [0, 0, -1]), "end_top": F(2, [0, -22.5, L], [0, 0, 1])}
    return entry("A04", "tube_ri20_ro25_l200", files, bodies=[B(m, loc["body"], area, "tube")], area=area,
                 topology=topo(1, 4, 6, 4), bbox=[-ro, -ro, 0, ro, ro, L], locators=loc,
                 measurements=[{"name": "wall_thickness", "a": "outer", "b": "inner", "distance": ro - ri, "angle_deg": 0.0}],
                 mesh_expect={"proximity_rays": [{"name": "wall", "origin": [0, -ro, 100], "direction": [0, 1, 0], "length": ro - ri}]},
                 features=["import.step", "topology", "mass", "inertia", "mesh.tet", "mesh.proximity", "mesh.inflation", "export.inp"])


def A05(w: Writer) -> dict:
    R, r = 60.0, 10.0
    occ = model("A05")
    occ.addTorus(0, 0, 0, R, r)
    sync()
    files = {"step": w.step("A/A05_torus_R60_r10.step")}
    done()
    m = mp.torus_z([0, 0, 0], R, r)
    area = 4 * PI * PI * R * r
    loc = {"body": F(3, [R, 0, 0]), "surface": F(2, [R + r, 0, 0])}
    return entry("A05", "torus_R60_r10", files, bodies=[B(m, loc["body"], area, "torus")], area=area,
                 topology=None, topology_source="occ", bbox=[-R - r, -R - r, -r, R + r, R + r, r], locators=loc,
                 features=["import.step", "topology", "mass", "inertia", "mesh.tet", "mesh.curvature", "export.inp"])


def A06(w: Writer) -> dict:
    L, b, h = 200.0, 20.0, 20.0
    occ = model("A06")
    occ.addBox(0, 0, 0, L, b, h)
    sync()
    files = {"step": w.step("A/A06_cantilever_200x20x20.step")}
    done()
    m = mp.box(0, 0, 0, L, b, h)
    area = 2 * (L * b + L * h + b * h)
    E, nu, P = 210000.0, 0.3, 1000.0
    I = b * h ** 3 / 12
    G = E / (2 * (1 + nu))
    kappa = 10 * (1 + nu) / (12 + 11 * nu)  # Cowper's shear coefficient, rectangle
    d_bend = P * L ** 3 / (3 * E * I)
    d_shear = P * L / (kappa * G * b * h)
    loc = {"body": F(3, [100, 10, 10]), "fixed_end": F(2, [0, 10, 10], [-1, 0, 0]), "tip": F(2, [L, 10, 10], [1, 0, 0]),
           "top": F(2, [100, 10, h], [0, 0, 1]), "edge_top_front": F(1, [100, 0, h])}
    return entry("A06", "cantilever_200x20x20", files, bodies=[B(m, loc["body"], area, "bar")], area=area,
                 topology=topo(1, 6, 12, 8), bbox=[0, 0, 0, L, b, h], locators=loc,
                 solver={"material": {"name": "steel", "E": E, "nu": nu, "density": 7.85e-9},
                         "fixed": "fixed_end", "load_face": "tip", "load": [0, 0, -P],
                         "tip_deflection": {"bending": d_bend, "shear": d_shear, "timoshenko": d_bend + d_shear,
                                            "shear_coefficient": kappa},
                         "tolerance_rel": {"C3D20R": 0.02, "C3D10": 0.03, "C3D8I": 0.03, "C3D8": 0.5},
                         "notes": "C3D8 (full integration, linear) locks in bending: recorded, not graded strictly."},
                 mesh_expect={"hex_sweepable": True},
                 features=["import.step", "topology", "mass", "inertia", "mesh.tet", "mesh.hex", "mesh.sizing.body",
                           "mesh.sizing.face", "mesh.sizing.edge", "mesh.inflation", "ui.presets", "export.inp",
                           "export.hex_default", "solver.ccx", "pwa.offline"])


# ================================================================================================
# Tier B: thin walls and defeaturing
# ================================================================================================
def B01(w: Writer) -> dict:
    occ = model("B01")
    plate = occ.addBox(0, 0, 0, 120, 60, 1)
    slot = occ.addBox(80, 15, -1, 0.6, 30, 3)
    hole = occ.addCylinder(30, 30, -1, 0, 0, 3, 4)
    occ.cut([(3, plate)], [(3, slot), (3, hole)])
    sync()
    files = {"step": w.step("B/B01_thin_plate_1mm_slot.step")}
    done()
    m = mp.box(0, 0, 0, 120, 60, 1) - mp.box(80, 15, 0, 0.6, 30, 1) - mp.cylinder("z", 30, 30, 4, 0, 1)
    top = 7200 - 18 - 16 * PI
    area = 2 * top + 1 * (360 + 61.2 + 8 * PI)
    loc = {"body": F(3, [10, 10, 0.5]), "top": F(2, [10, 10, 1], [0, 0, 1]), "bottom": F(2, [10, 10, 0], [0, 0, -1]),
           "slot_left": F(2, [80, 30, 0.5], [1, 0, 0]), "slot_right": F(2, [80.6, 30, 0.5], [-1, 0, 0]),
           "hole": F(2, [26, 30, 0.5], [1, 0, 0])}
    return entry("B01", "thin_plate_1mm_slot", files, bodies=[B(m, loc["body"], area, "plate")], area=area,
                 topology=None, topology_source="occ", bbox=[0, 0, 0, 120, 60, 1], locators=loc,
                 measurements=[{"name": "thickness", "a": "top", "b": "bottom", "distance": 1.0, "angle_deg": 0.0},
                               {"name": "slot_width", "a": "slot_left", "b": "slot_right", "distance": 0.6, "angle_deg": 0.0}],
                 mesh_expect={"proximity_rays": [
                     {"name": "thickness", "origin": [10, 10, 0], "direction": [0, 0, 1], "length": 1.0},
                     {"name": "slot_land_x", "origin": [80.6, 30, 0.5], "direction": [1, 0, 0], "length": 39.4},
                 ], "proximity_cells": {"on_min": 3, "off_max": 2, "note": "cells across the 1 mm thickness with capture_proximity on (3 across) vs off"}},
                 features=["import.step", "mass", "mesh.tet", "mesh.proximity", "mesh.shell", "measure.distance", "pwa.offline"])


def B02(w: Writer) -> dict:
    t = 1.5
    occ = model("B02")
    outer = occ.addBox(0, 0, 0, 80, 60, 40)
    inner = occ.addBox(t, t, t, 80 - 2 * t, 60 - 2 * t, 40)
    occ.cut([(3, outer)], [(3, inner)])
    sync()
    files = {"step": w.step("B/B02_shelled_box_1p5.step")}
    done()
    ix, iy, iz = 80 - 2 * t, 60 - 2 * t, 40 - t
    m = mp.box(0, 0, 0, 80, 60, 40) - mp.box(t, t, t, ix, iy, iz)
    area = 4800 + 2 * 80 * 40 + 2 * 60 * 40 + (4800 - ix * iy) + ix * iy + 2 * (ix + iy) * iz
    loc = {"body": F(3, [40, 0.75, 20]), "outer_ymin": F(2, [40, 0, 20], [0, -1, 0]), "inner_ymin": F(2, [40, t, 20], [0, 1, 0]),
           "outer_bottom": F(2, [40, 30, 0], [0, 0, -1]), "inner_bottom": F(2, [40, 30, t], [0, 0, 1]), "rim": F(2, [40, 0.75, 40], [0, 0, 1])}
    return entry("B02", "shelled_box_1p5", files, bodies=[B(m, loc["body"], area, "shell")], area=area,
                 topology=topo(1, 11, 24, 16), bbox=[0, 0, 0, 80, 60, 40], locators=loc,
                 measurements=[{"name": "wall", "a": "outer_ymin", "b": "inner_ymin", "distance": t, "angle_deg": 0.0}],
                 mesh_expect={"proximity_rays": [{"name": "wall", "origin": [40, 0, 20], "direction": [0, 1, 0], "length": t}]},
                 features=["import.step", "mass", "mesh.tet", "mesh.proximity", "mesh.shell", "export.inp"])


def _rule_small_features(diag: float, edges: list[tuple[str, float, dict]], faces: list[tuple[str, float, float, dict]]) -> dict:
    """Small features as the documented rule (geometry_worker) classifies them: short edge if length < f*diag; small
    face if area < (f*diag)^2, otherwise sliver if area / perimeter^2 < 0.006. Input values are analytic."""
    thr = SMALL_FEATURE_FRACTION * diag
    items = []
    for name, length, loc in edges:
        if 0 < length < thr:
            items.append({"kind": "short_edge", "name": name, "at": loc, "value": length})
    for name, area, perim, loc in faces:
        if area < thr * thr:
            items.append({"kind": "small_face", "name": name, "at": loc, "value": area})
        elif area / (perim * perim) < 0.006:
            items.append({"kind": "sliver_face", "name": name, "at": loc, "value": area / (perim * perim)})
    counts: dict[str, int] = {}
    for it in items:
        counts[it["kind"]] = counts.get(it["kind"], 0) + 1
    return {"fraction": SMALL_FEATURE_FRACTION, "threshold": thr, "items": items, "counts": counts,
            "match": "items are smaller than the locator tolerance, so `at` is a point on the feature (not a locator): match a reported feature by kind and by the closest entity to `at` (exact distance below 1e-6 mm)"}


def B03(w: Writer) -> dict:
    a, r, c, s = 50.0, 0.2, 0.1, 0.05
    occ = model("B03")
    blk = occ.addBox(0, 0, 0, a, a, a)
    step = occ.addBox(-1, -1, a - s, 11, a + 2, 1)
    out, _ = occ.cut([(3, blk)], [(3, step)])
    sync()
    def edge_at(x, z):
        for _, t in gmsh.model.getEntities(1):
            b = gmsh.model.getBoundingBox(1, t)
            if abs(b[0] - x) < 1e-6 and abs(b[3] - x) < 1e-6 and abs(b[2] - z) < 1e-6 and abs(b[5] - z) < 1e-6 and b[4] - b[1] > a - 1e-6:
                return t
        raise RuntimeError("edge not found")
    e_fil, e_ch = edge_at(a, 0), edge_at(0, 0)
    out = occ.fillet([out[0][1]], [e_fil], [r], removeVolume=True)
    sync()
    # chamfer: gmsh needs a reference face per edge; the bottom face (z = 0)
    e_ch = edge_at(0, 0)
    bottom = [t for _, t in gmsh.model.getEntities(2) if abs(gmsh.model.getBoundingBox(2, t)[5]) < 1e-6][0]
    occ.chamfer([out[0][1]], [e_ch], [bottom], [c], removeVolume=True)
    sync()
    files = {"step": w.step("B/B03_block_tiny_fillet_chamfer.step")}
    done()
    m = (mp.box(0, 0, 0, a, a, a) - mp.box(0, 0, a - s, 10, a, s)
         - mp.prism(mp.spandrel(a, 0, r, -1, 1), "y", 0, a)
         - mp.prism(mp.right_triangle(0, 0, c, c, 1, 1), "y", 0, a))
    area = (6 * a * a
            + (-2 * r * a + PI / 2 * r * a - 2 * (1 - PI / 4) * r * r)
            + (-2 * c * a + math.sqrt(2) * c * a - c * c)
            + (-2 * 10 * s))
    diag = math.sqrt(3) * a
    arc = PI / 2 * r
    sf = _rule_small_features(diag, [
        ("riser_edge_y0", s, F(1, [10, 0, a - s / 2])), ("riser_edge_y50", s, F(1, [10, a, a - s / 2])),
        ("fillet_arc_y0", arc, F(1, [a - r + r * math.cos(PI / 4), 0, r - r * math.sin(PI / 4)])),
        ("fillet_arc_y50", arc, F(1, [a - r + r * math.cos(PI / 4), a, r - r * math.sin(PI / 4)])),
        ("chamfer_edge_y0", c * math.sqrt(2), F(1, [c / 2, 0, c / 2])), ("chamfer_edge_y50", c * math.sqrt(2), F(1, [c / 2, a, c / 2])),
    ], [
        ("riser", a * s, 2 * (a + s), F(2, [10, 25, a - s / 2], [1, 0, 0])),
        ("chamfer", math.sqrt(2) * c * a, 2 * (a + math.sqrt(2) * c), F(2, [c / 2, 25, c / 2])),
        ("fillet", arc * a, 2 * (a + arc), F(2, [a - r + r * math.cos(PI / 4), 25, r - r * math.sin(PI / 4)])),
    ])
    loc = {"body": F(3, [25, 25, 25]), "top_high": F(2, [30, 25, a], [0, 0, 1]), "top_low": F(2, [5, 25, a - s], [0, 0, 1]),
           }
    return entry("B03", "block_tiny_fillet_chamfer", files, bodies=[B(m, loc["body"], area, "block")], area=area,
                 topology=topo(1, 10, 24, 16), bbox=[0, 0, 0, a, a, a], locators=loc, small_features=sf,
                 measurements=[{"name": "step_height", "a": "top_high", "b": "top_low", "distance": s, "angle_deg": 0.0}],
                 mesh_expect={"size_floor": {"floor": SMALL_FEATURE_FRACTION * diag,
                                             "note": "size_floor_from_defeature on: min element size >= floor away from explicit controls; off: elements resolve the 0.05 mm step"}},
                 features=["import.step", "small_features", "healing", "mesh.tet", "mesh.size_floor", "quality.verdict",
                           "export.quality_sets", "mesh.failure_retry"])


def B04(w: Writer) -> dict:
    occ = model("B04")
    plate = occ.addBox(0, 0, 0, 80, 40, 5)
    pin = occ.addCylinder(60, 20, -1, 0, 0, 7, 0.15)
    notch = occ.addBox(20, 39.98, -1, 30, 1, 7)
    step = occ.addBox(-1, -1, 4.98, 11, 42, 1)
    occ.cut([(3, plate)], [(3, pin), (3, notch), (3, step)])
    sync()
    files = {"step": w.step("B/B04_plate_pinhole_sliver.step")}
    done()
    rp, nd, sd = 0.15, 0.02, 0.02
    m = (mp.box(0, 0, 0, 80, 40, 5) - mp.cylinder("z", 60, 20, rp, 0, 5) - mp.box(20, 40 - nd, 0, 30, nd, 5)
         - mp.box(0, 0, 5 - sd, 10, 40, sd))
    area = (2 * (3200 - PI * rp * rp - 30 * nd) + (240 + 2 * nd) * 5 + 2 * PI * rp * 5
            + (40 * sd - 40 * sd - 2 * 10 * sd))
    diag = math.sqrt(80 ** 2 + 40 ** 2 + 5 ** 2)
    sf = _rule_small_features(diag, [
        ("notch_edge_x20_z0", nd, F(1, [20, 40 - nd / 2, 0])), ("notch_edge_x20_z5", nd, F(1, [20, 40 - nd / 2, 5])),
        ("notch_edge_x50_z0", nd, F(1, [50, 40 - nd / 2, 0])), ("notch_edge_x50_z5", nd, F(1, [50, 40 - nd / 2, 5])),
        ("riser_edge_y0", sd, F(1, [10, 0, 5 - sd / 2])), ("riser_edge_y40", sd, F(1, [10, 40, 5 - sd / 2])),
        ("pin_circle_top", 2 * PI * rp, F(1, [60 + rp, 20, 5])),
    ], [
        ("notch_wall_x20", nd * 5, 2 * (nd + 5), F(2, [20, 40 - nd / 2, 2.5], [1, 0, 0])),
        ("notch_wall_x50", nd * 5, 2 * (nd + 5), F(2, [50, 40 - nd / 2, 2.5], [1, 0, 0])),
        ("riser", 40 * sd, 2 * (40 + sd), F(2, [10, 20, 5 - sd / 2], [1, 0, 0])),
        ("pin_hole", 2 * PI * rp * 5, 2 * (2 * PI * rp) + 5, F(2, [60 + rp, 20, 2.5])),
    ])
    loc = {"body": F(3, [40, 20, 2.5]), "top": F(2, [40, 20, 5], [0, 0, 1]), "pin_hole": F(2, [60 + rp, 20, 2.5]),
           }
    return entry("B04", "plate_pinhole_sliver", files, bodies=[B(m, loc["body"], area, "plate")], area=area,
                 topology=None, topology_source="occ", bbox=[0, 0, 0, 80, 40, 5], locators=loc, small_features=sf,
                 mesh_expect={"size_floor": {"floor": SMALL_FEATURE_FRACTION * diag}},
                 features=["import.step", "small_features", "healing", "mesh.tet", "mesh.size_floor", "mesh.failure_retry"])


def B05(w: Writer) -> dict:
    X, Y, Z, rf = 120.0, 80.0, 20.0, 10.0
    holes10 = [(20, 20), (100, 20), (20, 60), (100, 60)]
    holes6 = [(60, 20), (60, 60)]
    pads = [(30, 32.5), (52.5, 32.5), (75, 32.5)]
    occ = model("B05")
    blk = occ.addBox(0, 0, 0, X, Y, Z)
    sync()
    vert = [t for _, t in gmsh.model.getEntities(1) if abs(gmsh.model.getBoundingBox(1, t)[5] - gmsh.model.getBoundingBox(1, t)[2] - Z) < 1e-6]
    out = occ.fillet([blk], vert, [rf], removeVolume=True)
    tools = [(3, occ.addCylinder(x, y, -1, 0, 0, Z + 2, 5)) for x, y in holes10] + [(3, occ.addCylinder(x, y, -1, 0, 0, Z + 2, 3)) for x, y in holes6]
    out, _ = occ.cut(out, tools)
    out, _ = occ.fuse(out, [(3, occ.addBox(x, y, Z, 15, 15, 5)) for x, y in pads])
    sync()
    files = {"step": w.step("B/B05_selection_fixture.step")}
    done()
    sec = mp.rect(0, 0, X, Y)
    for cu, cv, su, sv in [(0, 0, 1, 1), (X, 0, -1, 1), (0, Y, 1, -1), (X, Y, -1, -1)]:
        sec = sec - mp.spandrel(cu, cv, rf, su, sv)
    for x, y in holes10:
        sec = sec - mp.disc(x, y, 5)
    for x, y in holes6:
        sec = sec - mp.disc(x, y, 3)
    m = mp.prism(sec, "z", 0, Z) + mp.total([mp.box(x, y, Z, 15, 15, 5) for x, y in pads])
    plan = X * Y - 4 * (1 - PI / 4) * rf * rf - 4 * PI * 25 - 2 * PI * 9
    area = 2 * plan + (2 * (X - 2 * rf) + 2 * (Y - 2 * rf) + 2 * PI * rf) * Z + 3 * 4 * 15 * 5 + (4 * 2 * PI * 5 + 2 * 2 * PI * 3) * Z
    c45 = rf * (1 - math.cos(PI / 4))
    loc = {
        "body": F(3, [10, 40, 10]),
        "side_ymin": F(2, [60, 0, 10], [0, -1, 0]), "side_xmax": F(2, [X, 40, 10], [1, 0, 0]),
        "side_ymax": F(2, [60, Y, 10], [0, 1, 0]), "side_xmin": F(2, [0, 40, 10], [-1, 0, 0]),
        "fillet_00": F(2, [c45, c45, 10]), "fillet_x0": F(2, [X - c45, c45, 10]), "fillet_0y": F(2, [c45, Y - c45, 10]),
        "fillet_xy": F(2, [X - c45, Y - c45, 10]),
        **{f"hole10_{i}": F(2, [x + 5, y, 10]) for i, (x, y) in enumerate(holes10)},
        **{f"hole6_{i}": F(2, [x + 3, y, 10]) for i, (x, y) in enumerate(holes6)},
        **{f"pad_top_{i}": F(2, [x + 7.5, y + 7.5, Z + 5], [0, 0, 1]) for i, (x, y) in enumerate(pads)},
        "top": F(2, [10, 40, Z], [0, 0, 1]), "bottom": F(2, [10, 40, 0], [0, 0, -1]),
    }
    chain = ["side_ymin", "fillet_x0", "side_xmax", "fillet_xy", "side_ymax", "fillet_0y", "side_xmin", "fillet_00"]
    return entry("B05", "selection_fixture", files, bodies=[B(m, loc["body"], area, "fixture")], area=area,
                 topology=None, topology_source="occ", bbox=[0, 0, 0, X, Y, Z + 5], locators=loc,
                 selection_sets={
                     "tangent_chain_from_side_ymin": {"seed": "side_ymin", "expand": "tangent", "expect": chain},
                     "same_radius_from_hole10_0": {"seed": "hole10_0", "expand": "same_radius", "expect": [f"hole10_{i}" for i in range(4)]},
                     "same_radius_from_hole6_0": {"seed": "hole6_0", "expand": "same_radius", "expect": ["hole6_0", "hole6_1"]},
                     "same_radius_from_fillet_00": {"seed": "fillet_00", "expand": "same_radius", "expect": ["fillet_00", "fillet_x0", "fillet_0y", "fillet_xy"]},
                     "same_size_from_pad_top_0": {"seed": "pad_top_0", "expand": "same_size", "expect": ["pad_top_0", "pad_top_1", "pad_top_2"]},
                     "invert_of_holes10": {"seed": [f"hole10_{i}" for i in range(4)], "expand": "invert", "expect_count_from": "topology.faces", "expect_count_minus": 4},
                 },
                 features=["import.step", "mass", "ui.select.tangent", "ui.select.same_radius", "ui.select.same_size",
                           "ui.select.invert", "ui.select.behind", "ui.select.box", "ui.saved_selection", "mesh.sizing.face",
                           "mesh.named_selection", "mesh.virtual_topology"])


# ================================================================================================
# Tier C: multi-body and contacts
# ================================================================================================
def C01(w: Writer) -> dict:
    occ = model("C01")
    occ.addBox(0, 0, 0, 50, 50, 50)
    occ.addBox(0, 0, 50, 50, 50, 50)
    sync()
    files = {"step": w.step("C/C01_stack_touching.step")}
    done()
    lo, hi = mp.box(0, 0, 0, 50, 50, 50), mp.box(0, 0, 50, 50, 50, 50)
    loc = {"lower": F(3, [25, 25, 25]), "upper": F(3, [25, 25, 75]), "contact": F(2, [25, 25, 50], [0, 0, 1]),
           "lower_bottom": F(2, [25, 25, 0], [0, 0, -1]), "upper_top": F(2, [25, 25, 100], [0, 0, 1])}
    return entry("C01", "stack_touching", files,
                 bodies=[B(lo, loc["lower"], 15000, "lower"), B(hi, loc["upper"], 15000, "upper")], area=30000,
                 topology=topo(2, 11, 20, 12), topology_source="analytic (after conformal fragment)",
                 bbox=[0, 0, 0, 50, 50, 100], locators=loc,
                 interfaces=[{"kind": "contact", "a": "lower", "b": "upper", "area": 2500.0, "shared_faces": ["contact"]}],
                 measurements=[{"name": "ends", "a": "lower_bottom", "b": "upper_top", "distance": 100.0, "angle_deg": 0.0}],
                 mesh_expect={"conformal_faces": ["contact"]},
                 features=["import.step", "conformal", "interfaces.contact", "mesh.tet", "export.inp", "pwa.offline"])


def C02(w: Writer) -> dict:
    occ = model("C02")
    occ.addBox(0, 0, 0, 50, 50, 50)
    occ.addBox(0, 0, 48, 50, 50, 50)
    sync()
    files = {"step": w.step("C/C02_overlap_2mm.step")}
    done()
    a, ov, b = mp.box(0, 0, 0, 50, 50, 48), mp.box(0, 0, 48, 50, 50, 2), mp.box(0, 0, 50, 50, 50, 48)
    loc = {"lower": F(3, [25, 25, 20]), "overlap": F(3, [25, 25, 49]), "upper": F(3, [25, 25, 80])}
    return entry("C02", "overlap_2mm", files,
                 bodies=[B(a, loc["lower"], 2 * 2500 + 4 * 50 * 48, "lower minus overlap"),
                         B(ov, loc["overlap"], 2 * 2500 + 4 * 50 * 2, "overlap region"),
                         B(b, loc["upper"], 2 * 2500 + 4 * 50 * 48, "upper minus overlap")],
                 area=2 * (2 * 2500 + 4 * 50 * 48) + 2 * 2500 + 4 * 50 * 2,
                 topology=topo(3, 16, 28, 16), topology_source="analytic (after conformal fragment)",
                 bbox=[0, 0, 0, 50, 50, 98], locators=loc,
                 interfaces=[{"kind": "overlap", "a": "lower", "b": "upper", "volume": 5000.0, "overlap_bodies": ["overlap"]}],
                 notes="The file holds 2 solids of 125000 mm^3 each (source volume sum 250000); the processed model has 3 bodies, union volume 245000.",
                 features=["import.step", "interfaces.overlap", "conformal", "mesh.tet"])


def C03(w: Writer) -> dict:
    occ = model("C03")
    occ.addBox(0, 0, 0, 30, 30, 30)
    occ.addBox(30.05, 0, 0, 30, 30, 30)
    occ.addBox(60.55, 0, 0, 30, 30, 30)
    sync()
    files = {"step": w.step("C/C03_gaps_0p05_and_0p5.step")}
    done()
    bs = [mp.box(x, 0, 0, 30, 30, 30) for x in (0, 30.05, 60.55)]
    loc = {"a": F(3, [15, 15, 15]), "b": F(3, [45.05, 15, 15]), "c": F(3, [75.55, 15, 15]),
           "b_xmax": F(2, [60.05, 15, 15], [1, 0, 0]), "c_xmin": F(2, [60.55, 15, 15], [-1, 0, 0])}
    return entry("C03", "gaps_0p05_and_0p5", files, bodies=[B(m, loc[k], 5400, k) for m, k in zip(bs, "abc")], area=3 * 5400,
                 topology=topo(3, 18, 36, 24), bbox=[0, 0, 0, 90.55, 30, 30], locators=loc,
                 gaps=[{"a": "a", "b": "b", "distance": 0.05, "reported": True},
                       {"a": "b", "b": "c", "distance": 0.5, "reported": False, "why": "above gap_tolerance 0.1"}],
                 measurements=[{"name": "gap_ab", "a": "a", "b": "b", "distance": 0.05, "angle_deg": None,
                                "note": "bodies: the two faces are 0.05 mm apart, closer than the locator tolerance"},
                               {"name": "gap_bc", "a": "b_xmax", "b": "c_xmin", "distance": 0.5, "angle_deg": 0.0}],
                 features=["import.step", "interfaces.gap", "measure.distance", "mesh.tet"])


def C04(w: Writer) -> dict:
    occ = model("C04")
    occ.addBox(0, 0, 0, 100, 60, 10)
    occ.addBox(10, 20, 10, 20, 20, 20)
    occ.addBox(70, 20, 10, 20, 20, 20)
    sync()
    files = {"step": w.step("C/C04_groups_tie_3body.step")}
    done()
    base, b1, b2 = mp.box(0, 0, 0, 100, 60, 10), mp.box(10, 20, 10, 20, 20, 20), mp.box(70, 20, 10, 20, 20, 20)
    loc = {"base": F(3, [50, 5, 5]), "block1": F(3, [20, 30, 20]), "block2": F(3, [80, 30, 20]),
           "base_bottom": F(2, [50, 30, 0], [0, 0, -1]), "block1_top": F(2, [20, 30, 30], [0, 0, 1]),
           "block2_top": F(2, [80, 30, 30], [0, 0, 1])}
    return entry("C04", "groups_tie_3body", files,
                 bodies=[B(base, loc["base"], 2 * 6000 + 2 * 1000 + 2 * 600, "base"), B(b1, loc["block1"], 2400, "block1"),
                         B(b2, loc["block2"], 2400, "block2")], area=15200 + 4800,
                 topology=None, topology_source="occ", bbox=[0, 0, 0, 100, 60, 30], locators=loc,
                 interfaces=[{"kind": "contact", "a": "base", "b": "block1", "area": 400.0},
                             {"kind": "contact", "a": "base", "b": "block2", "area": 400.0}],
                 scenarios={
                     "no_groups": {"body_groups": [], "expect": {"tied_interfaces": 0, "shared_contact_faces": 2, "ties_in_deck": 0}},
                     "groups_base_vs_blocks": {
                         "body_groups": [{"id": "grp_base", "name": "Base", "bodies": ["base"]},
                                         {"id": "grp_blocks", "name": "Blocks", "bodies": ["block1", "block2"]}],
                         "expect": {"tied_interfaces": 2, "shared_contact_faces": 0, "ties_in_deck": 2, "tie_area_each": 400.0,
                                    "blocks_share_topology": False, "why_blocks": "the blocks do not touch each other"}},
                     "suppress_block2": {"bodies_to_mesh": ["base", "block1"], "expect": {"bodies_in_mesh": 2, "block2_in_deck": False}},
                 },
                 solver={"material": {"name": "steel", "E": 210000.0, "nu": 0.3},
                         "scenario": "groups_base_vs_blocks", "fixed": "base_bottom",
                         "loads": [{"face": "block1_top", "force": [0, 0, 1000.0]}, {"face": "block2_top", "force": [0, 0, 1000.0]}],
                         "expect": {"reaction_z": -2000.0, "tolerance_rel": 0.01,
                                    "note": "load reaches the fixed base only through the two *TIE pairs"}},
                 features=["import.step", "groups.share_topology", "groups.tie", "interfaces.contact", "mesh.tet",
                           "mesh.suppress", "mesh.named_selection", "export.inp", "export.tie", "solver.ccx",
                           "ui.hide_isolate", "ui.body_color", "ui.select.invert", "pwa.offline"])


def C05(w: Writer) -> dict:
    rh, rp, ang = 10.08, 10.0, 30.0
    occ = model("C05")
    plate = occ.addBox(0, 0, 0, 60, 60, 20)
    hole = occ.addCylinder(30, 30, -1, 0, 0, 22, rh)
    occ.cut([(3, plate)], [(3, hole)])
    occ.addCylinder(30, 30, -10, 0, 0, 40, rp)
    blk = occ.addBox(0, 0, 0, 20, 20, 20)
    occ.rotate([(3, blk)], 0, 0, 0, 0, 0, 1, math.radians(ang))
    t = [75 - (-20 * math.sin(math.radians(ang))), 30 - 20 * math.cos(math.radians(ang)), 0]
    occ.translate([(3, blk)], *t)
    sync()
    files = {"step": w.step("C/C05_pin_in_hole_clearance.step")}
    done()
    pm = mp.box(0, 0, 0, 60, 60, 20) - mp.cylinder("z", 30, 30, rh, 0, 20)
    pin = mp.cylinder("z", 30, 30, rp, -10, 30)
    R = mp.rot_z(ang)
    bm = mp.box(0, 0, 0, 20, 20, 20).transformed(R, t)
    corner = np.array(t) + R @ np.array([0, 20.0, 0])          # (75, 30, 0): the block corner nearest the plate
    other = np.array(t)                                         # the next corner, along the face that sees the plate at 30 deg
    mid = (corner + other) / 2 + np.array([0, 0, 10])
    bc = np.array(bm.centroid)
    nrm = np.array([-(other - corner)[1], (other - corner)[0], 0])
    nrm = nrm / np.linalg.norm(nrm)
    if np.dot(nrm, mid - bc) < 0:
        nrm = -nrm
    loc = {"plate": F(3, [5, 5, 10]), "pin": F(3, [30, 30, 10]), "block": F(3, bc),
           "plate_xmax": F(2, [60, 30, 10], [1, 0, 0]), "block_face_30deg": F(2, mid, nrm),
           "pin_end_bottom": F(2, [30, 30, -10], [0, 0, -1])}
    plate_area = 2 * (3600 - PI * rh * rh) + 4 * 60 * 20 + 2 * PI * rh * 20
    return entry("C05", "pin_in_hole_clearance", files,
                 bodies=[B(pm, loc["plate"], plate_area, "plate"), B(pin, loc["pin"], 2 * PI * rp * (rp + 40), "pin"),
                         B(bm, loc["block"], 2400, "rotated block")],
                 area=plate_area + 2 * PI * rp * (rp + 40) + 2400,
                 topology=None, topology_source="occ",
                 bbox=None, locators=loc,
                 gaps=[{"a": "plate", "b": "pin", "distance": rh - rp, "reported": True, "curved": True}],
                 measurements=[{"name": "plate_to_block", "a": "plate_xmax", "b": "block_face_30deg", "distance": 15.0, "angle_deg": ang},
                               {"name": "radial_clearance", "a": "plate", "b": "pin", "distance": rh - rp, "angle_deg": None,
                                "note": "bodies: hole wall and pin wall are 0.08 mm apart, closer than the locator tolerance"}],
                 features=["import.step", "interfaces.gap", "measure.distance", "measure.angle", "mesh.tet"])


# ================================================================================================
# Tier D: dirty CAD and format parity
# ================================================================================================
def D01(w: Writer) -> dict:
    occ = model("D01")
    bar = occ.addBox(0, 0, 0, 200, 20, 20)
    hole = occ.addCylinder(100, -1, 10, 0, 22, 0, 5)
    occ.cut([(3, bar)], [(3, hole)])
    sync()
    files = {"step": w.step("D/D01_bar_format_parity.step"), "iges": w.iges("D/D01_bar_format_parity.iges"),
             "brep": w.brep("D/D01_bar_format_parity.brep")}
    files["stl"] = w.stl("D/D01_bar_format_parity.stl", size=2.0, curvature=90)
    done()
    m = mp.box(0, 0, 0, 200, 20, 20) - mp.cylinder("y", 100, 10, 5, 0, 20)  # (u, v) = (x, z) for axis y
    area = 16800 - 2 * PI * 25 + 2 * PI * 5 * 20
    vol_stl, area_stl = stl_volume_area((w.out / files["stl"]).read_bytes())
    loc = {"body": F(3, [20, 10, 10]), "hole": F(2, [100, 10, 15]), "xmin": F(2, [0, 10, 10], [-1, 0, 0]),
           "xmax": F(2, [200, 10, 10], [1, 0, 0])}
    return entry("D01", "bar_format_parity", files, bodies=[B(m, loc["body"], area, "bar")], area=area,
                 topology=topo(1, 7, 15, 10), bbox=[0, 0, 0, 200, 20, 20], locators=loc,
                 formats={"step": {"same_as": None}, "iges": {"same_as": "step", "imports_as": "7 trimmed faces, no solid",
                                   "sewing": "OpenCASCADE sews it into the solid at tolerance 1e-4 mm; at 1e-6 mm or tighter (the mesher's default healing tolerance is 1e-8) no solid forms",
                                   "note": "parity with STEP is expected after healing; a faces-only result is a finding, not a corpus error"},
                          "brep": {"same_as": "step"}, "stl": {"volume_rel_vs_truth": 0.005}},
                 stl={"triangle_volume": vol_stl, "triangle_area": area_stl,
                      "note": "exact volume / area of the written triangles; locators for STL apply to the body only"},
                 measurements=[{"name": "length", "a": "xmin", "b": "xmax", "distance": 200.0, "angle_deg": 0.0}],
                 mesh_expect={"hex_sweepable": False},
                 features=["import.step", "import.iges", "import.brep", "import.stl", "parity.format", "mass", "mesh.tet",
                           "export.inp", "pwa.offline"])


def name_step_products(text: str, names: list[str], root: str) -> str:
    """gmsh writes each solid as a STEP product called 'Open CASCADE STEP translator <ver> 1.<k>' (k = 1, 2, ... in
    entity order; the assembly root is '... 1') and ignores entity names on export. Rename the products, as a CAD
    exporter would, so that the file carries part names that XDE (gmsh Geometry.OCCImportLabels) reads back."""
    pat = re.compile(r"'Open CASCADE STEP translator [0-9]+\.[0-9]+ [0-9]+(?:\.([0-9]+))?'")
    seen: set[int] = set()

    def sub(m: re.Match) -> str:
        if m.group(1) is None:
            return f"'{root}'"
        k = int(m.group(1))
        seen.add(k)
        return f"'{names[k - 1]}'"

    text = pat.sub(sub, text)
    if seen != set(range(1, len(names) + 1)):
        raise RuntimeError(f"STEP products 1..{len(names)} not all found (got {sorted(seen)})")
    return text


def D06(w: Writer) -> dict:
    """Three disjoint parts whose STEP products are named (CAD part names and a body-level NS_ named-selection tag)."""
    occ = model("D06")
    bracket = occ.addBox(0, 0, 0, 60, 40, 10)
    hole = occ.addCylinder(30, 20, -1, 0, 0, 12, 6)
    occ.cut([(3, bracket)], [(3, hole)])
    occ.addCylinder(80, 20, 0, 0, 0, 30, 5)
    occ.addBox(100, 0, 0, 20, 40, 5)
    sync()
    names = ["Bracket", "Pin", "NS_fixed_support"]
    rel = w.step("D/D06_named_assembly.step")
    p = w.path(rel)
    p.write_text(name_step_products(p.read_text(encoding="latin-1"), names, "D06_named_assembly"), encoding="latin-1", newline="\n")
    files = {"step": rel}
    done()
    br = mp.box(0, 0, 0, 60, 40, 10) - mp.cylinder("z", 30, 20, 6, 0, 10)
    pin = mp.cylinder("z", 80, 20, 5, 0, 30)
    sup = mp.box(100, 0, 0, 20, 40, 5)
    a_br = 2 * (60 * 40 + 60 * 10 + 40 * 10) - 2 * PI * 36 + 2 * PI * 6 * 10
    a_pin = 2 * PI * 25 + 2 * PI * 5 * 30
    a_sup = 2 * (20 * 40 + 20 * 5 + 40 * 5)
    loc = {"bracket": F(3, [10, 10, 5]), "pin": F(3, [80, 20, 15]), "support": F(3, [110, 20, 2.5]),
           "support_bottom": F(2, [110, 20, 0], [0, 0, -1])}
    return entry("D06", "named_assembly", files,
                 bodies=[B(br, loc["bracket"], a_br, "Bracket"), B(pin, loc["pin"], a_pin, "Pin"),
                         B(sup, loc["support"], a_sup, "NS_fixed_support")],
                 area=a_br + a_pin + a_sup, topology=topo(3, 16, 30, 20), bbox=[0, 0, 0, 120, 40, 30], locators=loc,
                 cad_names={"bodies": [{"name": "Bracket", "locator": "bracket"}, {"name": "Pin", "locator": "pin"},
                                       {"name": "NS_fixed_support", "locator": "support"}],
                            "named_selections": [{"name": "fixed_support", "dim": 3, "bodies": ["support"]}],
                            "note": "STEP PRODUCT names written by the generator (name_step_products); a body product named NS_<x> is a named-selection tag <x>"},
                 features=["import.step", "import.step_names", "import.ns_tags", "mesh.tet"])


def D02(w: Writer) -> dict:
    a_in = 4.0
    occ = model("D02")
    occ.addBox(0, 0, 0, a_in, a_in, a_in)
    sync()
    files = {"step": w.step("D/D02_cube_in_inches.step", unit="in")}
    done()
    a = a_in * 25.4
    m = mp.box(0, 0, 0, a, a, a)
    loc = {"body": F(3, [a / 2] * 3), "top": F(2, [a / 2, a / 2, a], [0, 0, 1]), "bottom": F(2, [a / 2, a / 2, 0], [0, 0, -1])}
    return entry("D02", "cube_in_inches", files, bodies=[B(m, loc["body"], 6 * a * a, "cube")], area=6 * a * a,
                 topology=topo(1, 6, 12, 8), bbox=[0, 0, 0, a, a, a], locators=loc,
                 units={"source_unit": "in", "model_unit": "mm", "declared": "INCH (CONVERSION_BASED_UNIT = 25.4 mm)",
                        "scale_applied": 1.0,
                        "note": "OpenCASCADE converts declared STEP units to mm on import, so the mesher applies no further scale (geometry_io.resolve_scale)",
                        "overrides": [{"healing": {"source_unit": "mm"}, "expect": {"edge": a_in, "volume": a_in ** 3, "scale_applied": 1 / 25.4}},
                                      {"healing": {"scale_factor": 2.0}, "expect": {"edge": 2 * a, "volume": 8 * a ** 3, "scale_applied": 2.0}}]},
                 measurements=[{"name": "edge", "a": "top", "b": "bottom", "distance": a, "angle_deg": 0.0}],
                 features=["import.step", "units.source", "units.scale", "mass", "split.replay_unit"])


def D03(w: Writer) -> dict:
    a_m = 0.1
    occ = model("D03")
    occ.addBox(0, 0, 0, a_m, a_m, a_m)
    sync()
    files = {"step": w.step("D/D03_cube_in_metres.step", unit="m")}
    done()
    a = 100.0
    m = mp.box(0, 0, 0, a, a, a)
    loc = {"body": F(3, [50, 50, 50]), "top": F(2, [50, 50, a], [0, 0, 1]), "bottom": F(2, [50, 50, 0], [0, 0, -1])}
    return entry("D03", "cube_in_metres", files, bodies=[B(m, loc["body"], 6e4, "cube")], area=6e4,
                 topology=topo(1, 6, 12, 8), bbox=[0, 0, 0, a, a, a], locators=loc,
                 units={"source_unit": "m", "model_unit": "mm", "declared": "SI_UNIT($,.METRE.)", "scale_applied": 1.0,
                        "overrides": [{"healing": {"target_unit": "m"}, "expect": {"edge": 0.1, "volume": 1e-3, "scale_applied": 1e-3}},
                                      {"healing": {"scale_factor": 0.5}, "expect": {"edge": 50.0, "volume": 1.25e5, "scale_applied": 0.5}}]},
                 measurements=[{"name": "edge", "a": "top", "b": "bottom", "distance": a, "angle_deg": 0.0}],
                 features=["import.step", "units.source", "units.scale", "mass"])


def D04(w: Writer) -> dict:
    a, jit = 100.0, 1e-6
    occ = model("D04")
    quads = [  # the five faces of a 100 mm box without its top; each face has its own (unshared) vertices
        [(0, 0, 0), (a, 0, 0), (a, a, 0), (0, a, 0)],
        [(0, 0, 0), (a, 0, 0), (a, 0, a), (0, 0, a)],
        [(a, 0, 0), (a, a, 0), (a, a, a + jit), (a, 0, a)],     # one corner lifted 1e-6 mm (stays planar)
        [(a, a, 0), (0, a, 0), (0, a, a), (a, a, a)],
        [(0, a, 0), (0, 0, 0), (0, 0, a), (0, a, a)],
    ]
    area = 0.0
    for q in quads:
        pts = [occ.addPoint(*p) for p in q]
        loop = occ.addCurveLoop([occ.addLine(pts[i], pts[(i + 1) % 4]) for i in range(4)])
        occ.addPlaneSurface([loop])
        P = np.array(q, dtype=float)
        area += 0.5 * np.linalg.norm(np.cross(P[2] - P[0], P[3] - P[1]))
    sync()
    files = {"step": w.step("D/D04_open_shell_box.step")}
    done()
    loc = {"floor": F(2, [50, 50, 0]), "wall_xmax": F(2, [a, 50, 50]), "wall_ymin": F(2, [50, 0, 50])}
    return entry("D04", "open_shell_box", files, bodies=[], area=None, topology=None,
                 topology_source="see expect_import", locators=loc,
                 expect_import={"solid_formed": False, "warning_contains": "No solid bodies", "surface_area": area,
                                "as_written": {"faces": 5, "edges": 20, "vertices": 20, "note": "five faces with unshared edges and vertices"},
                                "sewn_exactly": {"faces": 5, "edges": 12, "vertices": 8, "free_edges": 4,
                                                 "note": "fully sewn open box; needs a sewing tolerance >= the 1e-6 mm corner offset (checked at 1e-5)"},
                                "jitter_mm": jit,
                                "default_tolerance_note": "the mesher heals at 1e-8 mm, below the 1e-6 mm offset: the lifted corner may stay unsewn (an extra edge and vertex)",
                                "reheal_off": {"healing": {"enabled": False}, "expect": {"faces": 5, "edges": 20, "vertices": 20}}},
                 mesh_expect={"should_mesh": False, "shell_meshable": True, "why": "open shell: no volume to mesh; surface mesh possible"},
                 truth_source={"mass_properties": None},
                 features=["import.step", "healing", "healing.visible", "mesh.shell", "mesh.failure_retry"])


def D05(w: Writer) -> dict:
    r = 40.0
    occ = model("D05")
    occ.addSphere(0, 0, 0, r)
    sync()
    closed = w.stl("D/D05_stl_sphere_and_leaky.closed.stl", size=1.6)
    done()
    data = (w.out / closed).read_bytes()
    n = struct.unpack("<I", data[80:84])[0]
    leaky = w.raw("D/D05_stl_sphere_and_leaky.leaky.stl", stl_drop_triangle(data, n // 2))
    vol_stl, area_stl = stl_volume_area(data)
    m = mp.sphere([0, 0, 0], r)
    loc = {"body": F(3, [0, 0, 0])}
    return entry("D05", "stl_sphere_and_leaky", {"stl_closed": closed, "stl_leaky": leaky},
                 bodies=[B(m, loc["body"], 4 * PI * r * r, "sphere")], area=4 * PI * r * r,
                 topology=None, topology_source="n/a (discrete)", bbox=[-r, -r, -r, r, r, r], locators=loc,
                 stl={"closed": {"triangles": n, "triangle_volume": vol_stl, "triangle_area": area_stl, "volume_rel_vs_truth": 0.01},
                      "leaky": {"triangles": n - 1, "missing_triangle_index": n // 2,
                                "expect": "clean warning or error (not closed), never a hang or a 500"}},
                 tolerances={"volume_rel": 0.01, "area_rel": 0.01},
                 features=["import.stl", "healing", "mass", "mesh.tet", "mesh.failure_retry"])


# ================================================================================================
# Tier E: replace / remap pairs
# ================================================================================================
def _plate_with_holes(occ, X, Y, T, holes, r):
    plate = occ.addBox(0, 0, 0, X, Y, T)
    occ.cut([(3, plate)], [(3, occ.addCylinder(x, y, -1, 0, 0, T + 2, r)) for x, y in holes])


def _ref(name: str, loc: dict) -> dict:
    return {"name": name, "locator": loc}


def E01(w: Writer) -> dict:
    holes_v1 = [(15, 15), (105, 15), (15, 55), (105, 55)]
    holes_v2 = [(15, 15), (105, 15), (15, 55), (100, 55)]
    files = {}
    for tag, holes in (("v1", holes_v1), ("v2", holes_v2)):
        occ = model(f"E01{tag}")
        _plate_with_holes(occ, 120, 70, 10, holes, 5.5)
        occ.addBox(140, 0, 0, 20, 20, 10)  # spacer, 20 mm away from the plate
        sync()
        files[f"step_{tag}"] = w.step(f"E/E01_bracket_hole_moved.{tag}.step")
        done()
    L = {
        "plate": F(3, [30, 35, 5]), "plate_left": F(3, [30, 35, 5]), "plate_right": F(3, [90, 35, 5]), "spacer": F(3, [150, 10, 5]),
        "top_left": F(2, [30, 35, 10], [0, 0, 1]), "hole_moved": F(2, [110.5, 55, 5], [-1, 0, 0]), "hole_fixed": F(2, [20.5, 15, 5], [-1, 0, 0]),
        "hole_inflation": F(2, [20.5, 55, 5], [-1, 0, 0]), "edge_front_left": F(1, [30, 0, 0]), "vertex_origin": F(0, [0, 0, 0]),
        "bottom_right": F(2, [90, 35, 0], [0, 0, -1]), "face_xmin": F(2, [0, 35, 5], [-1, 0, 0]), "face_front_left": F(2, [30, 0, 5], [0, -1, 0]),
    }
    settings = {
        "global_settings": {"element_type": "tetrahedral", "element_order": 2},
        "healing": {"body_groups": [{"id": "grp_spacer", "name": "Spacer", "bodies": [_ref("spacer", L["spacer"])]}]},
        "sizing_controls": [
            {"id": "siz_body", "name": "Plate left body", "kind": "body", "entities": [_ref("plate_left", L["plate_left"])], "element_size": 6.0},
            {"id": "siz_top", "name": "Top left face", "kind": "face", "entities": [_ref("top_left", L["top_left"])], "element_size": 3.0},
            {"id": "siz_hole_moved", "name": "Moved hole", "kind": "face", "entities": [_ref("hole_moved", L["hole_moved"])], "element_size": 1.0},
            {"id": "siz_hole_fixed", "name": "Fixed hole", "kind": "face", "entities": [_ref("hole_fixed", L["hole_fixed"])], "element_size": 1.0},
            {"id": "siz_edge", "name": "Front edge", "kind": "edge", "entities": [_ref("edge_front_left", L["edge_front_left"])], "element_size": 2.0},
            {"id": "siz_vertex", "name": "Origin vertex", "kind": "vertex", "entities": [_ref("vertex_origin", L["vertex_origin"])], "element_size": 0.8},
        ],
        "inflation_controls": [{"id": "inf_hole", "name": "Hole layers", "scope": "faces", "entities": [_ref("hole_inflation", L["hole_inflation"])],
                                "first_layer_thickness": 0.2, "num_layers": 3}],
        "named_selections": [{"id": "sel_bottom_right", "name": "BOTTOM_RIGHT", "entities": [_ref("bottom_right", L["bottom_right"])]}],
        "virtual_topology": [{"id": "vt_corner", "name": "Corner faces", "dim": 2, "entities": [_ref("face_xmin", L["face_xmin"]), _ref("face_front_left", L["face_front_left"])]}],
        "bodies": [_ref("plate_left", L["plate_left"]), _ref("plate_right", L["plate_right"])],
        "operations": [{"id": "op_split", "name": "Split at x=60", "kind": "split", "body": _ref("plate", L["plate"]),
                        "point": [60, 35, 5], "normal": [1, 0, 0], "keep": "both"}],
    }
    expect = [
        ("sizing", "siz_body", "plate_left", "found"), ("sizing", "siz_top", "top_left", "found"),
        ("sizing", "siz_hole_moved", "hole_moved", "unmatched"), ("sizing", "siz_hole_fixed", "hole_fixed", "found"),
        ("sizing", "siz_edge", "edge_front_left", "found"), ("sizing", "siz_vertex", "vertex_origin", "found"),
        ("inflation", "inf_hole", "hole_inflation", "found"), ("selection", "sel_bottom_right", "bottom_right", "found"),
        ("virtual", "vt_corner", "face_xmin", "found"), ("virtual", "vt_corner", "face_front_left", "found"),
        ("bodies", "bodies", "plate_left", "found"), ("bodies", "bodies", "plate_right", "found"),
        ("operation", "op_split", "plate", "found"), ("body_group", "grp_spacer", "spacer", "found"),
    ]
    why = {"hole_moved": "the hole moved 5 mm >> 0.1 % of the 174.9 mm diagonal",
           "bottom_right": "area unchanged, centroid moves 0.118 mm < 0.175 mm (inside the limit)",
           "plate_right": "volume unchanged, centroid moves 0.118 mm < 0.175 mm (inside the limit)"}
    return _e_entry("E01", "bracket_hole_moved", files, L, settings, expect, why, w,
                    m_v1=_plate_mp(120, 70, 10, holes_v1, 5.5) + mp.box(140, 0, 0, 20, 20, 10),
                    body_locs=[("plate", L["plate"], _plate_mp(120, 70, 10, holes_v1, 5.5)), ("spacer", L["spacer"], mp.box(140, 0, 0, 20, 20, 10))],
                    note="v2 moves the hole at (105, 55) to (100, 55). The split at x = 60 is replayed on both.")


def _plate_mp(X, Y, T, holes, r):
    return mp.box(0, 0, 0, X, Y, T) - mp.total([mp.cylinder("z", x, y, r, 0, T) for x, y in holes])


def E02(w: Writer) -> dict:
    files = {}
    shapes = {"A": lambda occ: occ.addBox(0, 0, 0, 30, 30, 30),
              "B": lambda occ: occ.addCylinder(60, 15, 0, 0, 0, 30, 10),
              "C": lambda occ: occ.addBox(90, 0, 0, 20, 30, 10)}
    for tag, order in (("v1", "ABC"), ("v2", "CAB")):
        occ = model(f"E02{tag}")
        for k in order:
            shapes[k](occ)
        sync()
        files[f"step_{tag}"] = w.step(f"E/E02_assembly_reordered.{tag}.step")
        done()
    L = {"A": F(3, [15, 15, 15]), "B": F(3, [60, 15, 15]), "C": F(3, [100, 15, 5]), "C_left": F(3, [95, 15, 5]), "C_right": F(3, [105, 15, 5]),
         "B_top": F(2, [60, 15, 30], [0, 0, 1]), "B_wall": F(2, [70, 15, 15]), "A_top": F(2, [15, 15, 30], [0, 0, 1]),
         "A_xmax": F(2, [30, 15, 15], [1, 0, 0]), "A_ymin": F(2, [15, 0, 15], [0, -1, 0]),
         "C_edge": F(1, [95, 0, 10]), "A_vertex": F(0, [0, 0, 0]), "C_top_right": F(2, [105, 15, 10], [0, 0, 1])}
    settings = {
        "global_settings": {"element_type": "tetrahedral", "element_order": 2},
        "healing": {"body_groups": [{"id": "grp_ab", "name": "A and B", "bodies": [_ref("A", L["A"]), _ref("B", L["B"])]}]},
        "sizing_controls": [
            {"id": "siz_body_a", "name": "Body A", "kind": "body", "entities": [_ref("A", L["A"])], "element_size": 4.0},
            {"id": "siz_b_top", "name": "B top", "kind": "face", "entities": [_ref("B_top", L["B_top"])], "element_size": 1.5},
            {"id": "siz_c_edge", "name": "C edge", "kind": "edge", "entities": [_ref("C_edge", L["C_edge"])], "element_size": 1.0},
            {"id": "siz_a_vertex", "name": "A vertex", "kind": "vertex", "entities": [_ref("A_vertex", L["A_vertex"])], "element_size": 0.5},
        ],
        "inflation_controls": [{"id": "inf_b", "name": "B wall layers", "scope": "faces", "entities": [_ref("B_wall", L["B_wall"])],
                                "first_layer_thickness": 0.2, "num_layers": 3}],
        "named_selections": [{"id": "sel_c_top", "name": "C_TOP_RIGHT", "entities": [_ref("C_top_right", L["C_top_right"])]}],
        "virtual_topology": [{"id": "vt_a", "name": "A corner", "dim": 2, "entities": [_ref("A_xmax", L["A_xmax"]), _ref("A_ymin", L["A_ymin"])]}],
        "bodies": [_ref("A", L["A"]), _ref("C_left", L["C_left"]), _ref("C_right", L["C_right"])],
        "operations": [{"id": "op_split_c", "name": "Split C at x=100", "kind": "split", "body": _ref("C", L["C"]),
                        "point": [100, 15, 5], "normal": [1, 0, 0], "keep": "both"}],
    }
    expect = [("sizing", "siz_body_a", "A", "found"), ("sizing", "siz_b_top", "B_top", "found"), ("sizing", "siz_c_edge", "C_edge", "found"),
              ("sizing", "siz_a_vertex", "A_vertex", "found"), ("inflation", "inf_b", "B_wall", "found"),
              ("selection", "sel_c_top", "C_top_right", "found"), ("virtual", "vt_a", "A_xmax", "found"), ("virtual", "vt_a", "A_ymin", "found"),
              ("bodies", "bodies", "A", "found"), ("bodies", "bodies", "C_left", "found"), ("bodies", "bodies", "C_right", "found"),
              ("operation", "op_split_c", "C", "found"), ("body_group", "grp_ab", "A", "found"), ("body_group", "grp_ab", "B", "found")]
    mA, mB, mC = mp.box(0, 0, 0, 30, 30, 30), mp.cylinder("z", 60, 15, 10, 0, 30), mp.box(90, 0, 0, 20, 30, 10)
    return _e_entry("E02", "assembly_reordered", files, L, settings, expect,
                    {"*": "same bodies written in another order: gmsh tags shuffle, every reference must be found (remapped where the tag changed), none lost"},
                    w, m_v1=mA + mB + mC, body_locs=[("A", L["A"], mA), ("B", L["B"], mB), ("C", L["C"], mC)],
                    note="v1 writes A, B, C; v2 writes C, A, B (identical shapes).")


def E03(w: Writer) -> dict:
    holes = [(25, 30), (75, 30)]
    files = {}
    for tag, k, unit in (("v1", 1.0, "mm"), ("v2", 1 / 25.4, "in")):
        occ = model(f"E03{tag}")
        plate = occ.addBox(0, 0, 0, 100 * k, 60 * k, 10 * k)
        occ.cut([(3, plate)], [(3, occ.addCylinder(x * k, y * k, -1 * k, 0, 0, 12 * k, 5 * k)) for x, y in holes])
        occ.addBox(120 * k, 0, 0, 20 * k, 20 * k, 10 * k)
        sync()
        files[f"step_{tag}"] = w.step(f"E/E03_bracket_mm_vs_in.{tag}.step", unit=unit)
        done()
    L = {"plate": F(3, [10, 10, 5]), "plate_left": F(3, [10, 10, 5]), "plate_right": F(3, [90, 10, 5]), "spacer": F(3, [130, 10, 5]),
         "top_left": F(2, [10, 10, 10], [0, 0, 1]), "hole_left": F(2, [30, 30, 5], [-1, 0, 0]), "edge_front": F(1, [10, 0, 0]),
         "vertex_origin": F(0, [0, 0, 0]), "hole_right": F(2, [80, 30, 5], [-1, 0, 0]), "bottom_right": F(2, [90, 10, 0], [0, 0, -1]),
         "face_xmin": F(2, [0, 30, 5], [-1, 0, 0]), "face_front_left": F(2, [10, 0, 5], [0, -1, 0])}
    settings = {
        "global_settings": {"element_type": "tetrahedral", "element_order": 2},
        "healing": {"body_groups": [{"id": "grp_spacer", "name": "Spacer", "bodies": [_ref("spacer", L["spacer"])]}]},
        "sizing_controls": [
            {"id": "siz_body", "name": "Plate left", "kind": "body", "entities": [_ref("plate_left", L["plate_left"])], "element_size": 5.0},
            {"id": "siz_top", "name": "Top left", "kind": "face", "entities": [_ref("top_left", L["top_left"])], "element_size": 3.0},
            {"id": "siz_hole", "name": "Left hole", "kind": "face", "entities": [_ref("hole_left", L["hole_left"])], "element_size": 1.0},
            {"id": "siz_edge", "name": "Front edge", "kind": "edge", "entities": [_ref("edge_front", L["edge_front"])], "element_size": 2.0},
            {"id": "siz_vertex", "name": "Origin", "kind": "vertex", "entities": [_ref("vertex_origin", L["vertex_origin"])], "element_size": 0.8},
        ],
        "inflation_controls": [{"id": "inf_hole", "name": "Right hole layers", "scope": "faces", "entities": [_ref("hole_right", L["hole_right"])],
                                "first_layer_thickness": 0.2, "num_layers": 3}],
        "named_selections": [{"id": "sel_bottom", "name": "BOTTOM_RIGHT", "entities": [_ref("bottom_right", L["bottom_right"])]}],
        "virtual_topology": [{"id": "vt_corner", "name": "Corner faces", "dim": 2, "entities": [_ref("face_xmin", L["face_xmin"]), _ref("face_front_left", L["face_front_left"])]}],
        "bodies": [_ref("plate_left", L["plate_left"]), _ref("plate_right", L["plate_right"])],
        "operations": [{"id": "op_split", "name": "Split at x=50", "kind": "split", "body": _ref("plate", L["plate"]),
                        "point": [50, 30, 5], "normal": [1, 0, 0], "keep": "both"}],
    }
    expect = [("sizing", c["id"], c["entities"][0]["name"], "found") for c in settings["sizing_controls"]] + [
        ("inflation", "inf_hole", "hole_right", "found"), ("selection", "sel_bottom", "bottom_right", "found"),
        ("virtual", "vt_corner", "face_xmin", "found"), ("virtual", "vt_corner", "face_front_left", "found"),
        ("bodies", "bodies", "plate_left", "found"), ("bodies", "bodies", "plate_right", "found"),
        ("operation", "op_split", "plate", "found"), ("body_group", "grp_spacer", "spacer", "found")]
    pm = _plate_mp(100, 60, 10, holes, 5)
    return _e_entry("E03", "bracket_mm_vs_in", files, L, settings, expect,
                    {"*": "v2 is v1 written in inches: after import both are the same millimetre geometry"}, w,
                    m_v1=pm + mp.box(120, 0, 0, 20, 20, 10), body_locs=[("plate", L["plate"], pm), ("spacer", L["spacer"], mp.box(120, 0, 0, 20, 20, 10))],
                    note="v1 in mm, v2 the same geometry declared in INCH. Units of v2: see D02 for how scale_applied is defined.",
                    units_v2={"source_unit": "in"})


def E04(w: Writer) -> dict:
    a, rf = 50.0, 5.0
    files = {}
    for tag in ("v1", "v2"):
        occ = model(f"E04{tag}")
        blk = occ.addBox(0, 0, 0, a, a, a)
        occ.addBox(70, 0, 0, 10, 10, 10)
        sync()
        if tag == "v2":
            edge = [t for _, t in gmsh.model.getEntities(1)
                    if np.allclose(np.array(gmsh.model.getBoundingBox(1, t))[[0, 1, 3, 4]], [a, a, a, a], atol=1e-6)
                    and gmsh.model.getBoundingBox(1, t)[5] - gmsh.model.getBoundingBox(1, t)[2] > a - 1e-6]
            occ.fillet([blk], edge, [rf], removeVolume=True)
            sync()
        files[f"step_{tag}"] = w.step(f"E/E04_block_fillet_added.{tag}.step")
        done()
    L = {"block": F(3, [25, 25, 25]), "block_left": F(3, [10, 25, 25]), "block_right": F(3, [35, 25, 25]), "cube": F(3, [75, 5, 5]),
         "edge_filleted": F(1, [a, a, 25]), "vertex_corner": F(0, [a, a, a]), "face_xmax": F(2, [a, 25, 25], [1, 0, 0]),
         "face_ymax_right": F(2, [35, a, 25], [0, 1, 0]), "face_top_right": F(2, [35, 25, a], [0, 0, 1]),
         "face_xmin": F(2, [0, 25, 25], [-1, 0, 0]), "face_ymin_right": F(2, [35, 0, 25], [0, -1, 0]),
         "bottom_left": F(2, [10, 25, 0], [0, 0, -1]), "face_front_left": F(2, [10, 0, 25], [0, -1, 0])}
    settings = {
        "global_settings": {"element_type": "tetrahedral", "element_order": 2},
        "healing": {"body_groups": [{"id": "grp_cube", "name": "Cube", "bodies": [_ref("cube", L["cube"])]}]},
        "sizing_controls": [
            {"id": "siz_body_right", "name": "Block right", "kind": "body", "entities": [_ref("block_right", L["block_right"])], "element_size": 5.0},
            {"id": "siz_xmax", "name": "+x face", "kind": "face", "entities": [_ref("face_xmax", L["face_xmax"])], "element_size": 2.0},
            {"id": "siz_ymax", "name": "+y face right", "kind": "face", "entities": [_ref("face_ymax_right", L["face_ymax_right"])], "element_size": 2.0},
            {"id": "siz_top", "name": "Top right", "kind": "face", "entities": [_ref("face_top_right", L["face_top_right"])], "element_size": 2.5},
            {"id": "siz_xmin", "name": "-x face", "kind": "face", "entities": [_ref("face_xmin", L["face_xmin"])], "element_size": 3.0},
            {"id": "siz_edge", "name": "Filleted edge", "kind": "edge", "entities": [_ref("edge_filleted", L["edge_filleted"])], "element_size": 1.0},
            {"id": "siz_vertex", "name": "Corner vertex", "kind": "vertex", "entities": [_ref("vertex_corner", L["vertex_corner"])], "element_size": 0.5},
        ],
        "inflation_controls": [{"id": "inf_front", "name": "Front layers", "scope": "faces", "entities": [_ref("face_ymin_right", L["face_ymin_right"])],
                                "first_layer_thickness": 0.3, "num_layers": 3}],
        "named_selections": [{"id": "sel_bottom", "name": "BOTTOM_LEFT", "entities": [_ref("bottom_left", L["bottom_left"])]}],
        "virtual_topology": [{"id": "vt_left", "name": "Left corner", "dim": 2, "entities": [_ref("face_xmin", L["face_xmin"]), _ref("face_front_left", L["face_front_left"])]}],
        "bodies": [_ref("block_left", L["block_left"]), _ref("block_right", L["block_right"])],
        "operations": [{"id": "op_split", "name": "Split at x=20", "kind": "split", "body": _ref("block", L["block"]),
                        "point": [20, 25, 25], "normal": [1, 0, 0], "keep": "both"}],
    }
    expect = [("sizing", "siz_body_right", "block_right", "found"), ("sizing", "siz_xmax", "face_xmax", "unmatched"),
              ("sizing", "siz_ymax", "face_ymax_right", "unmatched"), ("sizing", "siz_top", "face_top_right", "found"),
              ("sizing", "siz_xmin", "face_xmin", "found"), ("sizing", "siz_edge", "edge_filleted", "unmatched"),
              ("sizing", "siz_vertex", "vertex_corner", "unmatched"), ("inflation", "inf_front", "face_ymin_right", "found"),
              ("selection", "sel_bottom", "bottom_left", "found"), ("virtual", "vt_left", "face_xmin", "found"),
              ("virtual", "vt_left", "face_front_left", "found"), ("bodies", "bodies", "block_left", "found"),
              ("bodies", "bodies", "block_right", "found"), ("operation", "op_split", "block", "found"),
              ("body_group", "grp_cube", "cube", "found")]
    why = {"face_xmax": "the fillet trims a 5 mm strip: area -10 % (> 1 %)", "face_ymax_right": "area -8.3 % (> 1 %)",
           "edge_filleted": "the edge is replaced by the fillet face", "vertex_corner": "the corner vertex is gone",
           "face_top_right": "area -0.36 % (< 1 %) and centroid moves 0.098 mm < 0.107 mm: inside both limits, near the centroid limit",
           "block_right": "volume -0.36 %, centroid moves 0.098 mm < 0.107 mm"}
    mb = mp.box(0, 0, 0, a, a, a)
    return _e_entry("E04", "block_fillet_added", files, L, settings, expect, why, w,
                    m_v1=mb + mp.box(70, 0, 0, 10, 10, 10), body_locs=[("block", L["block"], mb), ("cube", L["cube"], mp.box(70, 0, 0, 10, 10, 10))],
                    note="v2 adds an r5 fillet on the vertical edge at x = y = 50. No reference is designed to be ambiguous.")


def _e_entry(gid, slug, files, L, settings, expect, why, w, *, m_v1, body_locs, note, units_v2=None):
    settings_doc = {
        "id": gid, "version": 1, "v1": files["step_v1"], "v2": files["step_v2"],
        "resolve": ("Every {name, locator} becomes an EntityRef (tag + fingerprint) on the v1 topology. operations[].body resolves on v1 "
                    "imported without operations; every other reference resolves on v1 with these healing settings and operations applied. "
                    "virtual_topology[].entities become VirtualTopology.tags; bodies (bodies to mesh) become tags; anything left out is suppressed."),
        "settings": settings,
        "expect": [{"owner_kind": k, "owner_id": oid, "ref": ref, "expect": st, "why": why.get(ref) or why.get("*", "")}
                   for k, oid, ref, st in expect],
        "expect_legend": {"found": "kept or remapped (tags may or may not change)", "unmatched": "reported unmatched, kept in unresolved, control outdated",
                          "ambiguous": "reported ambiguous"},
    }
    rel = f"E/{gid}.settings.json"
    w.path(rel).write_text(json.dumps(settings_doc, indent=2) + "\n")
    files = {**files, "settings": rel}
    bodies = [B(m, loc, None, name) for name, loc, m in body_locs]
    return entry(gid, slug, files, bodies=bodies, area=None, topology=None, topology_source="occ", locators=L,
                 remap={"settings": rel, "expect": settings_doc["expect"], "design_counts": _counts(expect),
                        # oracle form (README "Manifest truth conventions"); MappingReport.items lists only references that
                        # did not keep their tag, so `found` references are covered by the zero counts, not by items
                        "counts": {"unmatched": _counts(expect)["unmatched"], "ambiguous": _counts(expect)["ambiguous"]},
                        "items": _oracle_items(settings, expect, L)},
                 units={"source_unit": "mm", "model_unit": "mm", **({"v2": units_v2} if units_v2 else {})},
                 notes=note,
                 features=["replace.geometry", "remap.report", "remap.persistence", "split.replay_replace", "groups.share_topology",
                           "mesh.sizing.body", "mesh.sizing.face", "mesh.sizing.edge", "mesh.sizing.vertex", "mesh.inflation",
                           "mesh.named_selection", "mesh.virtual_topology", "mesh.suppress", "ui.stale"])


def _owner_names(settings: dict) -> dict[str, str]:
    """owner id -> the owner_name the mesher's MappingReport uses (remap.py note())."""
    names = {"bodies": "Bodies to mesh"}
    for key in ("sizing_controls", "inflation_controls", "named_selections", "virtual_topology", "operations"):
        for c in settings.get(key, []):
            names[c["id"]] = c["name"]
    for g in settings.get("healing", {}).get("body_groups", []):
        names[g["id"]] = g["name"]
    return names


def _oracle_items(settings: dict, expect, L: dict) -> list[dict]:
    names = _owner_names(settings)
    items = []
    for kind, oid, ref, st in expect:
        if st != "found":
            items.append({"owner_name": names[oid], "dim": L[ref]["dim"], "status": st, "ref": ref})
    return items


def _counts(expect) -> dict:
    out = {"found": 0, "unmatched": 0, "ambiguous": 0}
    for *_, st in expect:
        out[st] += 1
    return out


# ================================================================================================
# Tier F: failure and stress
# ================================================================================================
def F01(w: Writer) -> dict:
    occ = model("F01")
    corners = [(0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0), (0, 0, 5), (10, 0, 5), (10, 10, -3), (0, 10, 5)]
    p = [occ.addPoint(*c) for c in corners]

    def face(idx):
        loop = occ.addCurveLoop([occ.addLine(p[idx[i]], p[idx[(i + 1) % len(idx)]]) for i in range(len(idx))])
        return occ.addSurfaceFilling(loop) if len(idx) > 3 else occ.addPlaneSurface([loop])

    faces = [face(f) for f in ([0, 1, 2, 3], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7], [4, 5, 6], [4, 6, 7])]
    occ.addVolume([occ.addSurfaceLoop(faces, sewing=True)])
    sync()
    files = {"step": w.step("F/F01_self_intersecting.step")}
    done()
    loc = {"bottom": F(2, [2, 2, 0], [0, 0, -1])}
    return entry("F01", "self_intersecting", files, bodies=[], area=None, n_bodies=1, topology=None, topology_source="occ (7 faces as built; OCC re-import splits some)",
                 locators=loc, truth_source={"mass_properties": None},
                 mesh_expect={"should_mesh": False, "failure": {"diagnostics_faces": ["bottom"], "retry_options": True,
                                                                 "why": "corner (10, 10, -3) pulls two side faces through the bottom face"}},
                 notes="Same construction as services/mesher/samples/self_intersecting.step (the product's diagnostics test); mass properties are not meaningful.",
                 features=["import.step", "mesh.failure_diagnosis", "mesh.failure_retry", "ui.diagnostics", "pwa.offline"])


def F02(w: Writer) -> dict:
    occ = model("F02")
    occ.addBox(0, 0, 0, 50, 50, 50)
    occ.addBox(50, 50, 0, 50, 50, 50)
    sync()
    files = {"step": w.step("F/F02_edge_contact_nonmanifold.step")}
    done()
    a, b = mp.box(0, 0, 0, 50, 50, 50), mp.box(50, 50, 0, 50, 50, 50)
    loc = {"a": F(3, [25, 25, 25]), "b": F(3, [75, 75, 25]), "shared_edge": F(1, [50, 50, 25])}
    return entry("F02", "edge_contact_nonmanifold", files, bodies=[B(a, loc["a"], 15000, "a"), B(b, loc["b"], 15000, "b")], area=30000,
                 topology=None, topology_source="occ", bbox=[0, 0, 0, 100, 100, 50], locators=loc,
                 line_contacts=[{"a": "a", "b": "b", "length": 50.0, "edge": "shared_edge",
                                 "note": "touch along one edge only: no shared face, so no contact interface (area 0); the conformal mesh may share the edge's nodes"}],
                 mesh_expect={"should_mesh": True, "note": "no crash; record how interfaces and the deck describe the edge contact"},
                 features=["import.step", "interfaces.contact", "conformal", "mesh.tet", "export.inp"])


def F03(w: Writer) -> dict:
    X, Y, Z, r, n, pitch = 150.0, 150.0, 20.0, 2.0, 10, 15.0
    centres = [(7.5 + pitch * i, 7.5 + pitch * j) for i in range(n) for j in range(n)]
    occ = model("F03")
    blk = occ.addBox(0, 0, 0, X, Y, Z)
    occ.cut([(3, blk)], [(3, occ.addCylinder(x, y, -1, 0, 0, Z + 2, r)) for x, y in centres])
    sync()
    files = {"step": w.step("F/F03_perforated_block_100.step")}
    done()
    sec = mp.rect(0, 0, X, Y)
    for x, y in centres:
        sec = sec - mp.disc(x, y, r)
    m = mp.prism(sec, "z", 0, Z)
    area = 2 * (X * Y - n * n * PI * r * r) + 2 * (X + Y) * Z + n * n * 2 * PI * r * Z
    loc = {"body": F(3, [1, 1, 10]), "top": F(2, [1, 1, Z], [0, 0, 1]), "hole_00": F(2, [7.5 + r, 7.5, 10])}
    return entry("F03", "perforated_block_100", files, bodies=[B(m, loc["body"], area, "perforated")], area=area,
                 topology=topo(1, 106, 312, 208), bbox=[0, 0, 0, X, Y, Z], locators=loc,
                 budget_s={"server": 120, "browser": 240},
                 mesh_expect={"stress": True, "record": ["seconds", "elements", "peak_heap_mb"]},
                 features=["import.step", "mesh.tet", "perf.scaling", "perf.budget"])


def F04(w: Writer) -> dict:
    occ = model("F04")
    occ.addBox(0, 0, 0, 1000, 1, 1)
    sync()
    files = {"step": w.step("F/F04_needle_1000_to_1.step")}
    done()
    m = mp.box(0, 0, 0, 1000, 1, 1)
    loc = {"body": F(3, [500, 0.5, 0.5]), "end_a": F(2, [0, 0.5, 0.5], [-1, 0, 0]), "end_b": F(2, [1000, 0.5, 0.5], [1, 0, 0])}
    return entry("F04", "needle_1000_to_1", files, bodies=[B(m, loc["body"], 4002, "needle")], area=4002, topology=topo(1, 6, 12, 8),
                 bbox=[0, 0, 0, 1000, 1, 1], locators=loc, budget_s={"server": 60, "browser": 120},
                 measurements=[{"name": "length", "a": "end_a", "b": "end_b", "distance": 1000.0, "angle_deg": 0.0}],
                 mesh_expect={"max_elements_default": 200000, "aspect_ratio_warn_expected": True,
                              "note": "default fineness on a 1000:1 bar: no runaway element count; quality gates flag aspect ratio"},
                 features=["import.step", "mesh.tet", "quality.verdict", "export.quality_sets", "perf.budget"])


def F05(w: Writer) -> dict:
    occ = model("F05")
    occ.addBox(0, 0, 0, 10, 10, 10)
    sync()
    full = w.out / "F" / "_tmp_cube.step"
    full.parent.mkdir(parents=True, exist_ok=True)
    gmsh.write(str(full))
    step_text = normalize_step(full.read_text(encoding="latin-1"))
    full.unlink()
    igs = w.out / "F" / "_tmp_cube.igs"
    gmsh.write(str(igs))
    iges_text = normalize_iges(igs.read_text(encoding="latin-1"), units=(99, "BOGUS"))
    igs.unlink()
    done()
    cut = step_text[: step_text.rfind("\n", 0, int(len(step_text) * 0.45)) + 1]
    files = {
        "zero_byte": w.raw("F/F05_corrupt_inputs.zero.step", b""),
        "truncated": w.raw("F/F05_corrupt_inputs.truncated.step", cut.encode("latin-1")),
        "png_as_step": w.raw("F/F05_corrupt_inputs.png.step", tiny_png()),
        "iges_bad_units": w.raw("F/F05_corrupt_inputs.badunits.iges", iges_text.encode("latin-1")),
    }
    return entry("F05", "corrupt_inputs", files, bodies=[], area=None, n_bodies=-1, topology=None, topology_source="n/a",
                 truth_source={"mass_properties": None},
                 expect_import={k: {"outcome": "clean 4xx or failed job with a message", "never": ["hang", "HTTP 500", "worker crash without message"]}
                                for k in files},
                 mesh_expect={"should_mesh": False},
                 notes="iges_bad_units: a valid 10 mm cube whose global section declares units flag 99 / 'BOGUS'; accepting it with a units warning is also acceptable.",
                 features=["import.step", "import.iges", "import.errors", "perf.budget"])


# ================================================================================================
# tier G: geometry-kernel parts (Wave A)
# ================================================================================================
def G03(w: Writer) -> dict:
    """Block with the three micro-features virtual topology 2.0 suppresses (PR-A5), each 15 mm long: a 2 micron step
    between two parallel top planes (the impeller pilot's failing strips), a 2 micron chamfer strip between two
    perpendicular planes, and a 4 micron sliver between two tangent faces of the same cylinder. One profile in the
    xz plane, extruded along y, so the end faces carry the 2 and 4 micron edges."""
    L, h, cw, sl = 15.0, 0.002, 0.002, 0.004
    c = cw / math.sqrt(2)          # chamfer legs
    zt = 10.0 + h                  # top of the left part
    R = zt / 2                     # nose radius, centre (5, R)
    occ = model("G03")
    pts = [(5, 0), (40, 0), (40, 10 - c), (40 - c, 10), (15, 10), (15, zt), (5, zt)]
    P = [occ.addPoint(x, 0, z) for x, z in pts]
    lines = [occ.addLine(P[i], P[i + 1]) for i in range(len(P) - 1)]
    cen = occ.addPoint(5, 0, R)
    d = sl / R / 2                 # half angle of the sliver arc
    Q = [P[-1]] + [occ.addPoint(5 + R * math.cos(t), 0, R + R * math.sin(t)) for t in (PI - d, PI + d)] + [P[0]]
    arcs = [occ.addCircleArc(Q[i], cen, Q[i + 1]) for i in range(3)]
    face = occ.addPlaneSurface([occ.addCurveLoop(lines + arcs)])
    occ.extrude([(2, face)], 0, L, 0)
    occ.remove([(0, cen)])
    sync()
    files = {"step": w.step("G/G03_block_strip_faces.step")}
    done()
    sec = (mp.rect(5, 0, 35, 10) + mp.rect(5, 10, 10, h) + mp.quarter_disc(5, R, R, -1, 1) + mp.quarter_disc(5, R, R, -1, -1)
           - mp.right_triangle(40, 10, c, c, -1, -1))
    m = mp.prism(sec, "y", 0, L)
    a_sec = 350 + 10 * h + PI * R * R / 2 - c * c / 2
    perim = 35 + (10 - c) + cw + (25 - c) + h + 10 + PI * R
    area = perim * L + 2 * a_sec
    diag = math.sqrt((35 + R) ** 2 + L ** 2 + zt ** 2)
    sf = _rule_small_features(diag, [
        ("chamfer_edge_y0", cw, F(1, [40 - c / 2, 0, 10 - c / 2])), ("chamfer_edge_y15", cw, F(1, [40 - c / 2, L, 10 - c / 2])),
        ("step_edge_y0", h, F(1, [15, 0, 10 + h / 2])), ("step_edge_y15", h, F(1, [15, L, 10 + h / 2])),
        ("sliver_arc_y0", sl, F(1, [5 - R, 0, R])), ("sliver_arc_y15", sl, F(1, [5 - R, L, R])),
    ], [
        ("chamfer_strip", cw * L, 2 * (L + cw), F(2, [40 - c / 2, L / 2, 10 - c / 2])),
        ("step_strip", h * L, 2 * (L + h), F(2, [15, L / 2, 10 + h / 2], [1, 0, 0])),
        ("tangent_sliver", sl * L, 2 * (L + sl), F(2, [5 - R, L / 2, R], [-1, 0, 0])),
    ])
    loc = {"body": F(3, [20, L / 2, 5]), "top_right": F(2, [30, L / 2, 10], [0, 0, 1]), "top_left": F(2, [10, L / 2, zt], [0, 0, 1]),
           "end_right": F(2, [40, L / 2, 5], [1, 0, 0]), "bottom": F(2, [20, L / 2, 0], [0, 0, -1]),
           "nose_upper": F(2, [5 - R * math.sqrt(0.5), L / 2, R + R * math.sqrt(0.5)]),
           "nose_lower": F(2, [5 - R * math.sqrt(0.5), L / 2, R - R * math.sqrt(0.5)])}
    return entry("G03", "block_strip_faces", files, bodies=[B(m, loc["body"], area, "block")], area=area,
                 topology=topo(1, 11, 27, 18), bbox=[5 - R, 0, 0, 40, L, zt], locators=loc, small_features=sf,
                 mesh_expect={"should_mesh": False,
                              "why": "by design the mesh as gmsh makes it (`repair: \"off\"`) has near-degenerate elements at the "
                                     "three strip faces (verdict FAIL); with the merge_faces operation at the automatic limit it "
                                     "must mesh with none, and so must the default `repair: \"auto\"` without any operation "
                                     "(Wave C). Graded by services/mesher/tests/test_wa5_virtual_topology.py and "
                                     "test_wc2_sliver_repair.py, not by the generic mesh sweeps.",
                              "repair": {"verdict_off": "fail", "verdict_auto": ["pass", "warn"], "largest_node_move_max": 0.0044},
                              "virtual_topology": {"limit_fraction": 1e-4, "strip_faces": 3, "widths": [h, cw, sl],
                                                   "after": topo(1, 8, 18, 12)}},
                 features=["import.step", "small_features", "virtual_topology"])


# ================================================================================================
# Tier G: assemblies with repeated parts (Wave A)
# ================================================================================================
_STYLE_ENTITIES = ("MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION", "STYLED_ITEM", "OVER_RIDING_STYLED_ITEM",
                   "PRESENTATION_STYLE_ASSIGNMENT", "SURFACE_STYLE_USAGE", "SURFACE_SIDE_STYLE", "SURFACE_STYLE_FILL_AREA",
                   "FILL_AREA_STYLE", "FILL_AREA_STYLE_COLOUR", "COLOUR_RGB", "DRAUGHTING_PRE_DEFINED_COLOUR")
_COLOUR_ENTITIES = ("COLOUR_RGB", "DRAUGHTING_PRE_DEFINED_COLOUR")


def canonical_step_styles(text: str) -> str:
    """Put the colour section of a STEP file written by OpenCASCADE's XDE writer into a fixed order.

    The writer emits one block of presentation entities per coloured part, in the order of a map keyed by memory
    addresses, and shares each colour entity with the blocks that happen to follow: the bytes change from run to run.
    Here the blocks are sorted by the first shape entity they colour (those ids are stable), the colours are listed
    once each after the blocks, sorted by value, and the section is renumbered. Nothing else is touched; the function
    refuses a file whose colour section is not the last thing in DATA or holds an entity it does not know."""
    head, sep, tail = text.partition("\nENDSEC;\nEND-ISO-10303-21;")
    if not sep:
        raise RuntimeError("STEP trailer not found")
    start = head.find("MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION")
    if start < 0:
        return text
    start = head.rfind("\n#", 0, start) + 1
    body, section = head[:start], head[start:]
    stmts = [(int(m.group(1)), m.group(2), m.group(0)) for m in re.finditer(r"#(\d+) = (\w+)\(.*?;\n?", section, re.S)]
    if "".join(t for _, _, t in stmts).strip() != section.strip() or any(kind not in _STYLE_ENTITIES for _, kind, _ in stmts):
        raise RuntimeError("unexpected entities in the STEP colour section")
    first = stmts[0][0]
    blocks: list[list[tuple[int, str, str]]] = []
    colours: dict[str, list[int]] = {}
    for sid, kind, stmt in stmts:
        if kind in _COLOUR_ENTITIES:
            colours.setdefault(stmt.split("=", 1)[1].strip(), []).append(sid)
            continue
        if kind == _STYLE_ENTITIES[0]:
            blocks.append([])
        blocks[-1].append((sid, kind, stmt.strip()))

    def coloured(block: list[tuple[int, str, str]]) -> int:
        refs = [int(r) for _, kind, stmt in block if kind.endswith("STYLED_ITEM") for r in re.findall(r"#(\d+)", stmt.split("=", 1)[1])]
        return min(r for r in refs if r < first)

    blocks.sort(key=coloured)
    new_id: dict[int, int] = {}
    k = first
    for block in blocks:
        for sid, _, _ in block:
            new_id[sid] = k
            k += 1
    out = [stmt for block in blocks for _, _, stmt in block]
    for value in sorted(colours):
        for sid in colours[value]:
            new_id[sid] = k
        out.append(f"#{k + 10 ** 9} = {value}")   # numbered with the rest below (it holds no reference itself)
        new_id[k + 10 ** 9] = k
        k += 1
    renumber = lambda m: f"#{new_id.get(int(m.group(1)), int(m.group(1)))}"
    out = [re.sub(r"#(\d+)", renumber, stmt) for stmt in out]
    return body + "\n".join(out) + sep + tail


def _rot_x180() -> np.ndarray:
    return np.array([[1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, -1.0]])


def G01(w: Writer) -> dict:
    """Assembly with repeated parts and labelled faces, for the instanced import (Wave A PR-A2):

    * a plate with 12 holes;
    * one bolt (round shank, square slotted head) that the file places 12 times (STEP instances), each turned by
      another angle about its axis, two of them inserted from below;
    * four identical L blocks written as four separate solids (quarter turns and one 37 degree turn);
    * a bracket and its mirror image (the off-centre hole makes the bracket chiral: the two are different parts);
    * named and coloured faces: NS_fixed (plate bottom, red), datum_A (plate top), NS_bolt_tips (the shank end of the
      bolt, so 12 faces), NS_pad (the top of each block).

    Nothing touches (clearances of 1 mm or more), so the default import, which fragments touching bodies, keeps the
    19 bodies as they are. The parts are built with gmsh like the rest of the corpus; the assembly file is written by
    the OCP kernel (geometry_kernel.assembly.write_step_assembly), because gmsh writes neither instances nor face
    names."""
    sys.path.insert(0, str(HERE.parents[1] / "services" / "mesher"))
    from mesh0_mesher.geometry_kernel import assembly as kernel_assembly

    tmp = Path(tempfile.mkdtemp(prefix="g01_"))
    xs, ys = [15.0, 45.0, 75.0, 105.0], [15.0, 40.0, 65.0]
    holes = [(x, y) for y in ys for x in xs]
    rh, rs, ls = 3.5, 2.5, 9.0   # hole radius, shank radius, shank length

    def part(name: str, build: Callable[[Any], None]) -> str:
        occ = model(name)
        build(occ)
        sync()
        if len(gmsh.model.getEntities(3)) != 1:
            raise RuntimeError(f"G01 part {name}: {len(gmsh.model.getEntities(3))} solids")
        path = tmp / f"{name}.brep"
        gmsh.write(str(path))
        done()
        return str(path)

    def plate(occ: Any) -> None:
        body = occ.addBox(0, 0, 0, 120, 80, 6)
        occ.cut([(3, body)], [(3, occ.addCylinder(x, y, -1, 0, 0, 8, rh)) for x, y in holes])

    def bolt(occ: Any) -> None:
        head = occ.addBox(-4, -4, 0, 8, 8, 3)
        occ.cut([(3, head)], [(3, occ.addBox(-4, -0.6, 2, 8, 1.2, 1))])
        occ.fuse([(3, head)], [(3, occ.addCylinder(0, 0, -ls, 0, 0, ls, rs))])

    block_places = [(0.0, [5.0, 95.0, 0.0]), (90.0, [60.0, 95.0, 0.0]), (180.0, [95.0, 115.0, 0.0]), (37.0, [115.0, 95.0, 2.0])]

    def block(ang: float, t: list[float]) -> Callable[[Any], None]:
        def build(occ: Any) -> None:
            body = occ.addBox(0, 0, 0, 20, 10, 8)
            occ.cut([(3, body)], [(3, occ.addBox(12, 4, -1, 9, 7, 10))])
            occ.rotate([(3, body)], 0, 0, 0, 0, 0, 1, math.radians(ang))
            occ.translate([(3, body)], *t)
        return build

    def bracket(mirrored: bool) -> Callable[[Any], None]:
        def build(occ: Any) -> None:
            if not mirrored:
                body = occ.addBox(0, -40, 0, 30, 20, 20)
                occ.cut([(3, body)], [(3, occ.addBox(4, -41, 4, 27, 22, 17)), (3, occ.addCylinder(20, -34, -1, 0, 0, 6, 3))])
            else:   # the mirror image through the plane x = 60, built by construction (occ.mirror makes B-splines)
                body = occ.addBox(90, -40, 0, 30, 20, 20)
                occ.cut([(3, body)], [(3, occ.addBox(89, -41, 4, 27, 22, 17)), (3, occ.addCylinder(100, -34, -1, 0, 0, 6, 3))])
        return build

    grey, blue, red, green, orange, teal = [0.6, 0.6, 0.6], [0.2, 0.4, 0.8], [1.0, 0.0, 0.0], [0.1, 0.6, 0.3], [0.9, 0.5, 0.1], [0.1, 0.5, 0.5]
    block_local = mp.box(0, 0, 0, 20, 10, 8) - mp.box(12, 4, 0, 8, 6, 8)
    # the centre of the block's top face: the xy centre of the L section, at z = 8
    top_xy = np.array([*(mp.box(0, 0, 7, 20, 10, 1) - mp.box(12, 4, 7, 8, 6, 1)).centroid[:2], 8.0])
    parts = [{"name": "Plate", "brep": part("plate", plate), "color": grey,
              # the holes are placed symmetrically, so both large faces have their centre at the plate's
              "faces": [{"at": [60.0, 40.0, 0.0], "name": "NS_fixed", "color": red},
                        {"at": [60.0, 40.0, 6.0], "name": "datum_A", "color": None}]},
             {"name": "M5_bolt", "brep": part("bolt", bolt), "color": blue,
              "faces": [{"at": [0.0, 0.0, -ls], "name": "NS_bolt_tips", "color": None}]}]
    block_tops = []
    for k, (ang, t) in enumerate(block_places):
        at = mp.rot_z(ang) @ top_xy + np.array(t)
        block_tops.append(at)
        parts.append({"name": "Block", "brep": part(f"block{k + 1}", block(ang, t)), "color": green,
                      "faces": [{"at": [float(v) for v in at], "name": "NS_pad", "color": None}]})
    parts.append({"name": "Bracket_L", "brep": part("bracket_l", bracket(False)), "color": orange, "faces": []})
    parts.append({"name": "Bracket_R", "brep": part("bracket_r", bracket(True)), "color": teal, "faces": []})

    bolt_local = mp.cylinder("z", 0, 0, rs, -ls, 0) + mp.box(-4, -4, 0, 8, 8, 3) - mp.box(-4, -0.6, 2, 8, 1.2, 1)
    instances: list[dict] = [{"part": 0, "matrix": None}]
    bolt_moves = []
    for k, (x, y) in enumerate(holes):
        flipped = k >= 10                                   # the last two bolts come from below
        R = mp.rot_z(15.0 * k) @ (_rot_x180() if flipped else np.eye(3))
        t = np.array([x, y, -1.0 if flipped else 7.0])
        bolt_moves.append((R, t))
        instances.append({"part": 1, "matrix": [float(v) for v in np.hstack([R, t.reshape(3, 1)]).ravel()]})
    instances += [{"part": 2 + k, "matrix": None} for k in range(6)]

    rel = "G/G01_instanced_assembly.step"
    p = w.path(rel)
    kernel_assembly.write_step_assembly(str(p), "G01_instanced_assembly", parts, instances)
    p.write_text(canonical_step_styles(normalize_step(p.read_text(encoding="latin-1"))), encoding="latin-1", newline="\n")
    shutil.rmtree(tmp, ignore_errors=True)

    plate_mp = mp.box(0, 0, 0, 120, 80, 6)
    for x, y in holes:
        plate_mp = plate_mp - mp.cylinder("z", x, y, rh, 0, 6)
    a_plate = 2 * (120 * 80 + 120 * 6 + 80 * 6) - 24 * PI * rh * rh + 12 * 2 * PI * rh * 6
    a_bolt = 2 * PI * rs * ls + 237.6   # shank wall + (tip + head bottom = 64) + top 54.4 + slot 9.6 + 16 + sides 48 + 45.6
    a_block = 2 * 152 + 60 * 8
    a_bracket = 2 * 184 + 100 * 20 + 6 * PI
    # face locators of G01 are the centres of mass of their (planar) faces, so a test can also find a face by its centre
    loc: dict[str, dict] = {"plate": F(3, [5, 5, 3]), "plate_bottom": F(2, [60, 40, 0], [0, 0, -1]), "plate_top": F(2, [60, 40, 6], [0, 0, 1])}
    bodies = [B(plate_mp, loc["plate"], a_plate, "Plate")]
    for k, (R, t) in enumerate(bolt_moves):
        key = f"bolt_{k + 1}"
        loc[key] = F(3, R @ np.array([0.0, 2.5, 1.0]) + t)
        loc[f"{key}_tip"] = F(2, R @ np.array([0.0, 0.0, -ls]) + t, R @ np.array([0.0, 0.0, -1.0]))
        bodies.append(B(bolt_local.transformed(R, t), loc[key], a_bolt, "M5_bolt"))
    for k, (ang, t) in enumerate(block_places):
        key = f"block_{k + 1}"
        loc[key] = F(3, mp.rot_z(ang) @ np.array([3.0, 3.0, 4.0]) + np.array(t))
        loc[f"{key}_top"] = F(2, block_tops[k], [0, 0, 1])
        bodies.append(B(block_local.transformed(mp.rot_z(ang), t), loc[key], a_block, "Block"))
    loc["bracket_l"], loc["bracket_r"] = F(3, [2, -30, 10]), F(3, [118, -30, 10])
    br_l = mp.box(0, -40, 0, 30, 20, 20) - mp.box(4, -40, 4, 26, 20, 16) - mp.cylinder("z", 20, -34, 3, 0, 4)
    br_r = mp.box(90, -40, 0, 30, 20, 20) - mp.box(90, -40, 4, 26, 20, 16) - mp.cylinder("z", 100, -34, 3, 0, 4)
    bodies += [B(br_l, loc["bracket_l"], a_bracket, "Bracket_L"), B(br_r, loc["bracket_r"], a_bracket, "Bracket_R")]
    return entry("G01", "instanced_assembly", {"step": rel},
                 bodies=bodies, area=a_plate + 12 * a_bolt + 4 * a_block + 2 * a_bracket,
                 topology=topo(19, 18 + 12 * 12 + 4 * 8 + 2 * 9, 48 + 12 * 27 + 4 * 18 + 2 * 21, 32 + 12 * 18 + 4 * 12 + 2 * 14),
                 bbox=[0, -40, -4, 115 + 20 * math.cos(math.radians(37)), 115, 20], locators=loc,
                 instancing={
                     "prototypes": 5,
                     "families": [{"name": "M5_bolt", "count": 12, "bodies": [f"bolt_{k + 1}" for k in range(12)], "placed_by": "file"},
                                  {"name": "Block", "count": 4, "bodies": [f"block_{k + 1}" for k in range(4)], "placed_by": "shape"}],
                     "unique": ["plate", "bracket_l", "bracket_r"],
                     "mirrored_pair": ["bracket_l", "bracket_r"],
                     "face_names": [{"name": "NS_fixed", "faces": ["plate_bottom"]}, {"name": "datum_A", "faces": ["plate_top"]},
                                    {"name": "NS_bolt_tips", "faces": [f"bolt_{k + 1}_tip" for k in range(12)]},
                                    {"name": "NS_pad", "faces": [f"block_{k + 1}_top" for k in range(4)]}],
                     "face_colors": [{"color": red, "faces": ["plate_bottom"]}],
                     "body_colors": {"plate": grey, "bolt_1": blue, "block_1": green, "bracket_l": orange, "bracket_r": teal},
                     "named_selections": [{"name": "fixed", "dim": 2, "count": 1}, {"name": "bolt_tips", "dim": 2, "count": 12},
                                          {"name": "pad", "dim": 2, "count": 4}],
                     "note": "read on the instanced import path (large-assembly mode, OCP kernel): gmsh's importer reads neither face names nor colours",
                 },
                 features=["import.step", "import.assembly_instances", "import.face_names", "mesh.tet"])


def G02(w: Writer) -> dict:
    """Defeaturing fixture: a block with two small holes (one through, one blind), one large hole, two small fillets,
    a small chamfer and three engraved glyphs ("LIT", 0.1 deep). Every feature has a closed-form volume, so the delta
    report of a defeature step can be graded exactly."""
    X, Y, Z = 60.0, 40.0, 20.0
    r_small, blind, R = 0.5, 5.0, 6.0
    rf, c, d = 0.5, 0.4, 0.1
    glyphs = {  # name -> boxes (x, y, dx, dy) on the top face
        "L": [(20.0, 31.0, 0.15, 0.6), (20.15, 31.0, 0.30, 0.15)],
        "I": [(21.0, 31.0, 0.15, 0.6)],
        "T": [(22.15, 31.0, 0.15, 0.45), (22.0, 31.45, 0.45, 0.15)],
    }
    occ = model("G02")
    blk = occ.addBox(0, 0, 0, X, Y, Z)
    tools = [occ.addCylinder(10, 10, -1, 0, 0, Z + 2, r_small), occ.addCylinder(10, 30, Z - blind, 0, 0, blind + 1, r_small),
             occ.addCylinder(40, 20, -1, 0, 0, Z + 2, R)]
    tools += [occ.addBox(x, y, Z - d, dx, dy, d + 1) for boxes in glyphs.values() for (x, y, dx, dy) in boxes]
    out, _ = occ.cut([(3, blk)], [(3, t) for t in tools])
    sync()
    def edge_at(x, y):
        for _, t in gmsh.model.getEntities(1):
            b = gmsh.model.getBoundingBox(1, t)
            if abs(b[0] - x) < 1e-6 and abs(b[3] - x) < 1e-6 and abs(b[1] - y) < 1e-6 and abs(b[4] - y) < 1e-6 and b[5] - b[2] > Z - 1e-6:
                return t
        raise RuntimeError("edge not found")
    out = occ.fillet([out[0][1]], [edge_at(X, 0), edge_at(X, Y)], [rf], removeVolume=True)
    sync()
    left = [t for _, t in gmsh.model.getEntities(2) if abs(gmsh.model.getBoundingBox(2, t)[3]) < 1e-6][0]
    occ.chamfer([out[0][1]], [edge_at(0, 0)], [left], [c], removeVolume=True)
    sync()
    files = {"step": w.step("G/G02_block_defeature_fixture.step")}
    done()
    glyph_mp = {k: mp.total([mp.box(x, y, Z - d, dx, dy, d) for (x, y, dx, dy) in boxes]) for k, boxes in glyphs.items()}
    parts = {
        "hole_through": mp.cylinder("z", 10, 10, r_small, 0, Z), "hole_blind": mp.cylinder("z", 10, 30, r_small, Z - blind, Z),
        "fillet_y0": mp.prism(mp.spandrel(X, 0, rf, -1, 1), "z", 0, Z), "fillet_y40": mp.prism(mp.spandrel(X, Y, rf, -1, -1), "z", 0, Z),
        "chamfer": mp.prism(mp.right_triangle(0, 0, c, c, 1, 1), "z", 0, Z),
        **{f"text_{k}": v for k, v in glyph_mp.items()},
    }
    plain = mp.box(0, 0, 0, X, Y, Z) - mp.cylinder("z", 40, 20, R, 0, Z)  # what is left when every small feature is removed
    m = plain
    for part in parts.values():
        m = m - part
    perimeter = {"L": 2 * (0.45 + 0.6), "I": 2 * (0.15 + 0.6), "T": 2 * (0.45 + 0.6)}
    area_plain = 2 * (X * Y + X * Z + Y * Z) - 2 * PI * R * R + 2 * PI * R * Z
    area = (area_plain
            + (-2 * PI * r_small ** 2 + 2 * PI * r_small * Z)                      # through hole: two rims lost, wall gained
            + 2 * PI * r_small * blind                                            # blind hole: the bottom replaces the opening
            + 2 * (-2 * rf * Z + PI / 2 * rf * Z - 2 * (1 - PI / 4) * rf * rf)    # two fillets
            + (-2 * c * Z + math.sqrt(2) * c * Z - c * c)                         # chamfer
            + sum(perimeter.values()) * d)                                        # glyph walls (the floor replaces the top)
    s45 = math.cos(PI / 4)
    loc = {"body": F(3, [30, 5, 10]), "end_fixed": F(2, [0, 20, 10], [-1, 0, 0]), "end_load": F(2, [X, 20, 10], [1, 0, 0]),
           "top": F(2, [50, 10, Z], [0, 0, 1]), "bottom": F(2, [50, 10, 0], [0, 0, -1]),
           "large_hole": F(2, [40, 20 - R, 10], [0, 1, 0]),
           "hole_through": F(2, [10, 10 - r_small, 10], [0, 1, 0]), "hole_blind": F(2, [10, 30 - r_small, Z - blind / 2], [0, 1, 0]),
           "hole_blind_bottom": F(2, [10, 30, Z - blind], [0, 0, 1]),
           "fillet_y0": F(2, [X - rf + rf * s45, rf - rf * s45, 10]), "fillet_y40": F(2, [X - rf + rf * s45, Y - rf + rf * s45, 10]),
           "chamfer": F(2, [c / 2, c / 2, 10])}
    # the glyph faces are smaller than the locator tolerance, so each glyph gets a point on its floor instead
    at = {"L": [20.075, 31.3, Z - d], "I": [21.075, 31.3, Z - d], "T": [22.225, 31.2, Z - d]}
    defeature = {
        "limits": {"holes": 2.0, "fillets": 1.0, "chamfers": 1.0, "text": None},
        "features": [
            {"name": "hole_through", "kind": "holes", "size": 2 * r_small, "volume": parts["hole_through"].volume},
            {"name": "hole_blind", "kind": "holes", "size": 2 * r_small, "volume": parts["hole_blind"].volume},
            {"name": "fillet_y0", "kind": "fillets", "size": rf, "volume": parts["fillet_y0"].volume},
            {"name": "fillet_y40", "kind": "fillets", "size": rf, "volume": parts["fillet_y40"].volume},
            {"name": "chamfer", "kind": "chamfers", "size": c * math.sqrt(2), "volume": parts["chamfer"].volume},
            {"name": "text_L", "kind": "text", "volume": glyph_mp["L"].volume, "at": at["L"]},
            {"name": "text_I", "kind": "text", "volume": glyph_mp["I"].volume, "at": at["I"]},
            {"name": "text_T", "kind": "text", "volume": glyph_mp["T"].volume, "at": at["T"]},
        ],
        "kept": [{"name": "large_hole", "kind": "holes", "size": 2 * R}],
        "counts": {"holes": 2, "fillets": 2, "chamfers": 1, "text": 3},
        "after": {"volume": plain.volume, "centroid": plain.centroid, "area": area_plain, "faces": 7},
        "note": "features removed with the limits above (text: automatic = small-feature fraction x diagonal) leave the block with the large hole only; every feature adds material, so the volume grows by the sum of the feature volumes",
    }
    return entry("G02", "block_defeature_fixture", files, bodies=[B(m, loc["body"], area, "block")], area=area,
                 topology=topo(1, 37, 89, 58), topology_source="occ", bbox=[0, 0, 0, X, Y, Z], locators=loc, defeature=defeature,
                 features=["import.step", "topology", "mass", "defeature", "mesh.tet", "export.inp"])


# ================================================================================================
# Tier H: hex sweep fixtures (Wave B). Appended last, in order of arrival, like tier G.
# ================================================================================================
H_FEATURES = ["import.step", "topology", "mass", "inertia", "sweep"]


def H01(w: Writer) -> dict:
    """Stepped shaft along x: three diameters, so four cap levels. A stack of prisms (many-to-one sweep); it is also a
    solid of revolution, but its section touches the axis."""
    steps = [(0.0, 40.0, 15.0), (40.0, 100.0, 22.0), (100.0, 160.0, 12.0)]   # x0, x1, radius
    occ = model("H01")
    parts = [(3, occ.addCylinder(x0, 0, 0, x1 - x0, 0, 0, r)) for x0, x1, r in steps]
    occ.fuse(parts[:1], parts[1:])
    sync()
    files = {"step": w.step("H/H01_stepped_shaft.step")}
    done()
    m = mp.total([mp.cylinder("x", 0, 0, r, x0, x1) for x0, x1, r in steps])
    (_, _, r1), (_, _, r2), (_, _, r3) = steps
    area = sum(2 * PI * r * (x1 - x0) for x0, x1, r in steps) + PI * r1 * r1 + PI * r3 * r3 + PI * (r2 * r2 - r1 * r1) + PI * (r2 * r2 - r3 * r3)
    loc = {"body": F(3, [70, 0, 0]), "fixed_end": F(2, [0, 5, 0], [-1, 0, 0]), "tip": F(2, [160, 5, 0], [1, 0, 0]),
           "shoulder_1": F(2, [40, 18.5, 0], [-1, 0, 0]), "shoulder_2": F(2, [100, 17, 0], [1, 0, 0]),
           "journal_mid": F(2, [70, 0, r2], [0, 0, 1])}
    return entry("H01", "stepped_shaft", files, bodies=[B(m, loc["body"], area, "shaft")], area=area,
                 topology=topo(1, 7, 9, 6), topology_source="occ", bbox=[0, -r2, -r2, 160, r2, r2], locators=loc,
                 measurements=[{"name": "length", "a": "fixed_end", "b": "tip", "distance": 160.0, "angle_deg": 0.0}],
                 features=H_FEATURES)


def H02(w: Writer) -> dict:
    """Flange along z: a disc with six bolt holes, a hub and a bore through both. Caps at three levels: stacked."""
    R, t, rh, H, rb, rbolt, pcd, n = 50.0, 12.0, 22.0, 42.0, 12.0, 4.0, 37.0, 6
    centres = [(pcd * math.cos(2 * PI * k / n), pcd * math.sin(2 * PI * k / n)) for k in range(n)]
    occ = model("H02")
    out, _ = occ.fuse([(3, occ.addCylinder(0, 0, 0, 0, 0, t, R))], [(3, occ.addCylinder(0, 0, t, 0, 0, H - t, rh))])
    tools = [(3, occ.addCylinder(0, 0, -1, 0, 0, H + 2, rb))] + [(3, occ.addCylinder(x, y, -1, 0, 0, t + 2, rbolt)) for x, y in centres]
    occ.cut(out, tools)
    sync()
    files = {"step": w.step("H/H02_flange_hub_bolt_holes.step")}
    done()
    plate = mp.disc(0, 0, R) - mp.disc(0, 0, rb)
    for x, y in centres:
        plate = plate - mp.disc(x, y, rbolt)
    m = mp.prism(plate, "z", 0, t) + mp.prism(mp.disc(0, 0, rh) - mp.disc(0, 0, rb), "z", t, H)
    area = (PI * (R * R - rb * rb) - n * PI * rbolt ** 2          # bottom
            + PI * (R * R - rh * rh) - n * PI * rbolt ** 2        # top of the flange around the hub
            + PI * (rh * rh - rb * rb)                            # top of the hub
            + 2 * PI * R * t + 2 * PI * rh * (H - t) + 2 * PI * rb * H + n * 2 * PI * rbolt * t)
    loc = {"body": F(3, [0, -30, 6]), "bottom": F(2, [0, -30, 0], [0, 0, -1]), "flange_top": F(2, [0, -30, t], [0, 0, 1]),
           "hub_top": F(2, [0, -17, H], [0, 0, 1]), "bore": F(2, [0, -rb, 20], [0, 1, 0]), "rim": F(2, [0, -R, 6], [0, -1, 0]),
           "bolt_hole_1": F(2, [pcd - rbolt, 0, 6], [1, 0, 0])}
    return entry("H02", "flange_hub_bolt_holes", files, bodies=[B(m, loc["body"], area, "flange")], area=area,
                 topology=topo(1, 12, 27, 18), topology_source="occ", bbox=[-R, -R, 0, R, R, H], locators=loc,
                 measurements=[{"name": "height", "a": "bottom", "b": "hub_top", "distance": H, "angle_deg": 0.0}],
                 features=H_FEATURES)


def H03(w: Writer) -> dict:
    """L-bracket with holes in both legs: two in the horizontal leg along z, one in the vertical leg along x. No single
    sweep direction (each hole is a round imprint on a wall of the other direction): not sweepable as one body. One
    plane cut at the concave edge gives two sweepable blocks (MultiZone-lite, PR-B4)."""
    LX, LY, LZ, T = 80.0, 60.0, 70.0, 8.0
    zh = [(50.0, 15.0, 5.0), (50.0, 45.0, 5.0)]   # x, y, radius of the holes along z
    yh, zc, rx = 30.0, 45.0, 6.0                  # y, z, radius of the hole along x
    occ = model("H03")
    out, _ = occ.fuse([(3, occ.addBox(0, 0, 0, LX, LY, T))], [(3, occ.addBox(0, 0, 0, T, LY, LZ))])
    tools = [(3, occ.addCylinder(x, y, -1, 0, 0, T + 2, r)) for x, y, r in zh] + [(3, occ.addCylinder(-1, yh, zc, T + 2, 0, 0, rx))]
    occ.cut(out, tools)
    sync()
    files = {"step": w.step("H/H03_l_bracket_holes_both_legs.step")}
    done()
    m = mp.box(0, 0, 0, LX, LY, T) + mp.box(0, 0, T, T, LY, LZ - T)
    for x, y, r in zh:
        m = m - mp.cylinder("z", x, y, r, 0, T)
    m = m - mp.cylinder("x", yh, zc, rx, 0, T)
    profile = LX * T + T * (LZ - T)
    area = 2 * profile + 2 * (LX + LZ) * LY + sum(-2 * PI * r * r + 2 * PI * r * T for _, _, r in zh) - 2 * PI * rx * rx + 2 * PI * rx * T
    loc = {"body": F(3, [30, 30, 4]), "base_bottom": F(2, [30, 30, 0], [0, 0, -1]), "base_top": F(2, [30, 30, T], [0, 0, 1]),
           "leg_back": F(2, [0, 30, 20], [-1, 0, 0]), "leg_front": F(2, [T, 30, 20], [1, 0, 0]),
           "base_end": F(2, [LX, 30, 4], [1, 0, 0]), "leg_top": F(2, [4, 30, LZ], [0, 0, 1]),
           "hole_z_1": F(2, [45, 15, 4], [1, 0, 0]), "hole_x": F(2, [4, 30, zc - rx], [0, 0, 1])}
    return entry("H03", "l_bracket_holes_both_legs", files, bodies=[B(m, loc["body"], area, "bracket")], area=area,
                 topology=topo(1, 11, 27, 18), topology_source="occ", bbox=[0, 0, 0, LX, LY, LZ], locators=loc,
                 measurements=[{"name": "base_thickness", "a": "base_bottom", "b": "base_top", "distance": T, "angle_deg": 0.0}],
                 features=H_FEATURES)


def H04(w: Writer) -> dict:
    """T-bracket: a flange plate with two holes along z and a web standing on its middle with a hole along x. Not
    sweepable as one body; one cut under the web gives two sweepable blocks (PR-B4)."""
    X, Y, T, x0, tw, hw = 100.0, 60.0, 8.0, 46.0, 8.0, 50.0
    zh = [(20.0, 30.0, 5.0), (80.0, 30.0, 5.0)]
    yh, zc, rx = 30.0, 35.0, 6.0
    occ = model("H04")
    out, _ = occ.fuse([(3, occ.addBox(0, 0, 0, X, Y, T))], [(3, occ.addBox(x0, 0, T, tw, Y, hw))])
    tools = [(3, occ.addCylinder(x, y, -1, 0, 0, T + 2, r)) for x, y, r in zh] + [(3, occ.addCylinder(x0 - 1, yh, zc, tw + 2, 0, 0, rx))]
    occ.cut(out, tools)
    sync()
    files = {"step": w.step("H/H04_t_bracket.step")}
    done()
    m = mp.box(0, 0, 0, X, Y, T) + mp.box(x0, 0, T, tw, Y, hw)
    for x, y, r in zh:
        m = m - mp.cylinder("z", x, y, r, 0, T)
    m = m - mp.cylinder("x", yh, zc, rx, x0, x0 + tw)
    area = (2 * (X * Y + X * T + Y * T) + 2 * Y * hw + 2 * tw * hw
            + sum(-2 * PI * r * r + 2 * PI * r * T for _, _, r in zh) - 2 * PI * rx * rx + 2 * PI * rx * tw)
    loc = {"body": F(3, [50, 5, 4]), "flange_bottom": F(2, [50, 5, 0], [0, 0, -1]), "web_top": F(2, [50, 30, T + hw], [0, 0, 1]),
           "web_side_a": F(2, [x0, 10, 30], [-1, 0, 0]), "web_side_b": F(2, [x0 + tw, 10, 30], [1, 0, 0]),
           "flange_end_a": F(2, [0, 30, 4], [-1, 0, 0]), "flange_end_b": F(2, [X, 30, 4], [1, 0, 0]),
           "hole_z_1": F(2, [15, 30, 4], [1, 0, 0]), "hole_x": F(2, [50, 30, zc - rx], [0, 0, 1])}
    return entry("H04", "t_bracket", files, bodies=[B(m, loc["body"], area, "bracket")], area=area,
                 topology=topo(1, 13, 33, 22), topology_source="occ", bbox=[0, 0, 0, X, Y, T + hw], locators=loc,
                 measurements=[{"name": "web_thickness", "a": "web_side_a", "b": "web_side_b", "distance": tw, "angle_deg": 0.0}],
                 features=H_FEATURES)


def H05(w: Writer) -> dict:
    """Ribbed plate: three ribs that stop short of the plate's ends, so no direction sees a constant section. A stack
    of prisms along z (caps at three levels) whose arrangement is rectilinear."""
    X, Y, T, hr, y0, y1 = 100.0, 60.0, 5.0, 12.0, 5.0, 55.0
    ribs = [(20.0, 4.0), (48.0, 4.0), (76.0, 4.0)]   # x0, width
    occ = model("H05")
    occ.fuse([(3, occ.addBox(0, 0, 0, X, Y, T))], [(3, occ.addBox(x, y0, T, wr, y1 - y0, hr)) for x, wr in ribs])
    sync()
    files = {"step": w.step("H/H05_ribbed_plate.step")}
    done()
    m = mp.box(0, 0, 0, X, Y, T) + mp.total([mp.box(x, y0, T, wr, y1 - y0, hr) for x, wr in ribs])
    area = 2 * (X * Y + X * T + Y * T) + sum(2 * (y1 - y0) * hr + 2 * wr * hr for _, wr in ribs)
    loc = {"body": F(3, [10, 30, 2.5]), "bottom": F(2, [10, 30, 0], [0, 0, -1]), "plate_top": F(2, [10, 30, T], [0, 0, 1]),
           "rib_1_top": F(2, [22, 30, T + hr], [0, 0, 1]), "rib_2_top": F(2, [50, 30, T + hr], [0, 0, 1]),
           "rib_3_top": F(2, [78, 30, T + hr], [0, 0, 1]), "rib_1_side": F(2, [20, 30, 10], [-1, 0, 0]),
           "end_x0": F(2, [0, 30, 2.5], [-1, 0, 0]), "end_x1": F(2, [X, 30, 2.5], [1, 0, 0])}
    return entry("H05", "ribbed_plate", files, bodies=[B(m, loc["body"], area, "plate")], area=area,
                 topology=topo(1, 21, 48, 32), topology_source="occ", bbox=[0, 0, 0, X, Y, T + hr], locators=loc,
                 measurements=[{"name": "rib_height", "a": "plate_top", "b": "rib_2_top", "distance": hr, "angle_deg": 0.0}],
                 features=H_FEATURES)


def H06(w: Writer) -> dict:
    """Tapered ring: a conical outer face, a cylindrical bore and two flat ends. The cone rules out a translation sweep;
    the body is a solid of revolution about z whose section (a trapezoid) does not touch the axis."""
    r0, r1, rb, H = 40.0, 30.0, 18.0, 30.0
    occ = model("H06")
    occ.cut([(3, occ.addCone(0, 0, 0, 0, 0, H, r0, r1))], [(3, occ.addCylinder(0, 0, -1, 0, 0, H + 2, rb))])
    sync()
    files = {"step": w.step("H/H06_tapered_ring.step")}
    done()
    m = mp.frustum_z(0, 0, r0, r1, 0, H) - mp.cylinder("z", 0, 0, rb, 0, H)
    slant = math.hypot(H, r0 - r1)
    area = PI * (r0 + r1) * slant + 2 * PI * rb * H + PI * (r0 * r0 - rb * rb) + PI * (r1 * r1 - rb * rb)
    loc = {"body": F(3, [0, -26, 15]), "bottom": F(2, [0, -29, 0], [0, 0, -1]), "top": F(2, [0, -24, H], [0, 0, 1]),
           "bore": F(2, [0, -rb, 15], [0, 1, 0]), "taper": F(2, [0, -(r0 + r1) / 2, H / 2], [0, -1, 0])}
    return entry("H06", "tapered_ring", files, bodies=[B(m, loc["body"], area, "ring")], area=area,
                 topology=topo(1, 4, 6, 4), topology_source="occ", bbox=[-r0, -r0, 0, r0, r0, H], locators=loc,
                 measurements=[{"name": "height", "a": "bottom", "b": "top", "distance": H, "angle_deg": 0.0}],
                 features=H_FEATURES)


def H07(w: Writer) -> dict:
    """Plate with a through hole along z and a bored boss on a side wall (axis along x). Negative fixture: whichever
    way the body is swept, a round face runs across the direction (a round imprint on a wall), and no plane cut at a
    straight concave edge separates the boss. Expected class: none."""
    X, Y, Z = 80.0, 60.0, 20.0
    hx, hy, rh = 30.0, 30.0, 8.0                       # through hole along z
    yb, zb, rboss, lboss, rbore, dbore = 30.0, 10.0, 8.0, 25.0, 4.0, 10.0   # boss on the x = X wall, bore dbore into the plate
    occ = model("H07")
    out, _ = occ.fuse([(3, occ.addBox(0, 0, 0, X, Y, Z))], [(3, occ.addCylinder(X, yb, zb, lboss, 0, 0, rboss))])
    occ.cut(out, [(3, occ.addCylinder(hx, hy, -1, 0, 0, Z + 2, rh)), (3, occ.addCylinder(X - dbore, yb, zb, dbore + lboss + 1, 0, 0, rbore))])
    sync()
    files = {"step": w.step("H/H07_plate_side_boss.step")}
    done()
    m = (mp.box(0, 0, 0, X, Y, Z) - mp.cylinder("z", hx, hy, rh, 0, Z) + mp.cylinder("x", yb, zb, rboss, X, X + lboss)
         - mp.cylinder("x", yb, zb, rbore, X - dbore, X + lboss))
    area = (2 * (X * Y + X * Z + Y * Z) - 2 * PI * rh * rh + 2 * PI * rh * Z      # plate with the through hole
            - PI * rboss ** 2 + 2 * PI * rboss * lboss                             # boss wall replaces its footprint
            + PI * (rboss ** 2 - rbore ** 2)                                       # boss end, a ring
            + 2 * PI * rbore * (dbore + lboss) + PI * rbore ** 2)                  # bore wall and bottom
    loc = {"body": F(3, [60, 10, 10]), "top": F(2, [60, 10, Z], [0, 0, 1]), "bottom": F(2, [60, 10, 0], [0, 0, -1]),
           "boss_wall": F(2, [X + lboss / 2, yb, zb + rboss], [0, 0, 1]), "boss_end": F(2, [X + lboss, yb, zb + 6], [1, 0, 0]),
           "bore": F(2, [X + 5, yb, zb + rbore], [0, 0, -1]), "hole": F(2, [hx - rh, hy, 10], [1, 0, 0]),
           "boss_side_wall": F(2, [X, 10, 10], [1, 0, 0])}
    return entry("H07", "plate_side_boss", files, bodies=[B(m, loc["body"], area, "plate")], area=area,
                 topology=topo(1, 11, 21, 14), topology_source="occ", bbox=[0, 0, 0, X + lboss, Y, Z], locators=loc,
                 measurements=[{"name": "thickness", "a": "bottom", "b": "top", "distance": Z, "angle_deg": 0.0}],
                 features=H_FEATURES)


# ================================================================================================
# Tier I: repair and wrap fixtures (Wave C)
# ================================================================================================
def I01(w: Writer) -> dict:
    """Block whose wedge runs out to a knife edge rounded at 0.011 mm, so the round is a strip face 0.03 mm wide and
    420 mm long: the impeller pilot's blade-edge strip in a part that meshes in a second (Wave C PR-C2). One profile in
    the xz plane, extruded along y. At the default size the strip carries one row of triangles 0.03 mm wide beside
    elements of about 100 mm, and every tetrahedron on it fails the quality gate; the repair loop collapses the
    0.03 mm edges, which absorbs the strip face into its neighbours."""
    X, L, Z, W, width = 1400.0, 420.0, 280.0, 560.0, 0.03
    a = math.atan2(Z, W)                                  # knife angle between the bottom and the slope
    r = width / (PI - a)                                  # the round's arc is `width` long
    t = r / math.tan(a / 2)                               # from the sharp tip to both tangent points
    hyp = math.hypot(W, Z)
    cx = X + W - t                                        # centre of the round (cx, r): tangent to z = 0 and to the slope
    pb, ps, tip = (cx, 0.0), (cx + r * math.sin(a), r + r * math.cos(a)), (X + W, 0.0)
    occ = model("I01")
    P = [occ.addPoint(x, 0, z) for x, z in [(0, 0), pb, ps, (X, Z), (0, Z)]]
    cen = occ.addPoint(cx, 0, r)
    curves = [occ.addLine(P[0], P[1]), occ.addCircleArc(P[1], cen, P[2]), occ.addLine(P[2], P[3]), occ.addLine(P[3], P[4]),
              occ.addLine(P[4], P[0])]
    face = occ.addPlaneSurface([occ.addCurveLoop(curves)])
    occ.extrude([(2, face)], 0, L, 0)
    occ.remove([(0, cen)])
    sync()
    files = {"step": w.step("I/I01_block_knife_edge.step")}
    done()
    # the sharp wedge, minus what the round removes at the tip: the kite of the two tangents minus the sector
    cut = mp.polygon([pb, tip, ps, (cx, r)]) - mp.sector(cx, r, r, -PI / 2, PI / 2 - a)
    sec = mp.rect(0, 0, X, Z) + mp.right_triangle(X, 0, W, Z, 1, 1) - cut
    m = mp.prism(sec, "y", 0, L)
    perim = cx + width + (hyp - t) + X + Z
    area = perim * L + 2 * sec.A
    diag = math.sqrt((cx + r) ** 2 + L ** 2 + Z ** 2)
    mid = (cx + r * math.cos(a / 2), r - r * math.sin(a / 2))     # middle of the arc
    sf = _rule_small_features(diag, [
        ("round_arc_y0", width, F(1, [mid[0], 0, mid[1]])), ("round_arc_yL", width, F(1, [mid[0], L, mid[1]])),
    ], [
        ("round_strip", width * L, 2 * (L + width), F(2, [mid[0], L / 2, mid[1]], [math.cos(a / 2), 0, -math.sin(a / 2)])),
    ])
    n = [Z / hyp, 0, W / hyp]                             # outward normal of the slope
    loc = {"body": F(3, [X / 2, L / 2, Z / 2]), "bottom": F(2, [X / 2, L / 2, 0], [0, 0, -1]), "top": F(2, [X / 2, L / 2, Z], [0, 0, 1]),
           "back": F(2, [0, L / 2, Z / 2], [-1, 0, 0]), "slope": F(2, [X + W / 2, L / 2, Z / 2], n),
           "end_y0": F(2, [X / 2, 0, Z / 2], [0, -1, 0]), "end_yL": F(2, [X / 2, L, Z / 2], [0, 1, 0])}
    return entry("I01", "block_knife_edge", files, bodies=[B(m, loc["body"], area, "block")], area=area,
                 topology=topo(1, 7, 15, 10), bbox=[0, 0, 0, cx + r, L, Z], locators=loc, small_features=sf,
                 mesh_expect={"why": "with `repair: \"off\"` the default mesh fails the quality gate on every element of the "
                                     "0.03 mm strip (verdict FAIL); with the default `repair: \"auto\"` the loop collapses the "
                                     "short boundary edges and the mesh passes with the strip face absorbed. Graded by "
                                     "services/mesher/tests/test_wc2_sliver_repair.py.",
                              "repair": {"strip_width": width, "strip_face": "round_strip", "cause": "short_boundary_edge",
                                         "verdict_off": "fail", "verdict_auto": ["pass", "warn"]}},
                 features=["import.step", "mass", "small_features", "mesh.repair"])


# Sweep class of every body of every STEP / BREP file as written, in file order (Wave B PR-B1): one_to_one (a prism:
# caps at two levels), stacked (a stack of prisms: caps at three or more levels), revolve (a solid of revolution whose
# section stays off the axis), blocks (no single sweep, but plane cuts at its concave edges divide it into blocks that
# are each a prism or a stack of prisms: Wave B PR-B4; the kernel's sweep analyser alone calls such a body none) or
# none. Declared here from how each part is built, never read back from the analyser;
# services/mesher/tests/test_wb1_sweep_analyser.py holds the analyser to it. mesh_expect.hex_sweepable is derived: the
# primary file has bodies and none of them is "none".
_BOX, _STK = "one_to_one", "stacked"
SWEEP_CLASS: dict[str, dict[str, list[str]]] = {
    "A01": {"step": [_BOX], "brep": [_BOX]},          # cube
    "A02": {"step": [_BOX]},                          # cylinder: a prism along its axis (also a revolve touching the axis)
    "A03": {"step": ["none"]},                        # sphere
    "A04": {"step": [_BOX]},                          # tube
    "A05": {"step": ["revolve"]},                     # torus
    "A06": {"step": [_BOX]},                          # bar
    "B01": {"step": [_BOX]},                          # plate with a through slot
    "B02": {"step": [_STK]},                          # open box: floor, cavity floor, rim
    "B03": {"step": [_BOX]},                          # the fillet and the chamfer run along one direction
    "B04": {"step": [_STK]},                          # plate with a pinhole and a raised sliver step
    "B05": {"step": [_STK]},                          # selection fixture: bosses and pockets along z
    "C01": {"step": [_BOX] * 2}, "C02": {"step": [_BOX] * 2}, "C03": {"step": [_BOX] * 3}, "C04": {"step": [_BOX] * 3},
    "C05": {"step": [_BOX] * 3},
    "D01": {"step": [_BOX], "brep": [_BOX]},
    "D02": {"step": [_BOX]}, "D03": {"step": [_BOX]},
    "D04": {"step": []},                              # open shell: no body
    "D05": {},                                        # STL only
    "E01": {"step_v1": [_BOX] * 2, "step_v2": [_BOX] * 2}, "E02": {"step_v1": [_BOX] * 3, "step_v2": [_BOX] * 3},
    "E03": {"step_v1": [_BOX] * 2, "step_v2": [_BOX] * 2}, "E04": {"step_v1": [_BOX] * 2, "step_v2": [_BOX] * 2},
    "F01": {"step": ["none"]},                        # twisted free-form faces
    "F02": {"step": [_BOX] * 2},
    "F03": {"step": [_BOX]},                          # 100 through holes along one direction
    "F04": {"step": [_BOX]},
    "F05": {},                                        # corrupt inputs: nothing to read
    "D06": {"step": [_BOX] * 3},
    "G03": {"step": [_BOX]},                          # the micro-features run along one direction
    # plate, 12 bolts (shank and slotted head: stacked), 4 L blocks, a bracket and its mirror (a pocket: stacked)
    "G01": {"step": [_BOX] + [_STK] * 12 + [_BOX] * 4 + [_STK] * 2},
    "G02": {"step": [_STK]},                          # blind hole and engraved glyphs add cap levels
    "H01": {"step": [_STK]}, "H02": {"step": [_STK]},
    "H03": {"step": ["blocks"]}, "H04": {"step": ["blocks"]},   # sweepable after a partition into two blocks (PR-B4)
    "H05": {"step": [_STK]}, "H06": {"step": ["revolve"]}, "H07": {"step": ["none"]},
    "I01": {"step": [_BOX]},                          # the rounded knife edge runs along the extrusion
    "I02": {},                                        # overlapping faces: no class is declared for a body that is not valid
    "I03": {},                                        # STL only
    # tier J (Wave D): thin-walled parts. As solids the cut search finds blocks in the enclosure (the lip is one block,
    # the box under it the other) and in the bracket (base, upright, two ribs); the tube is stacked along its axis
    "J01": {"step": ["blocks"]},
    "J02": {"step": ["blocks"]},
    "J03": {"step": [_STK]},
    # two flanges (disc, hub, holes: stacked), 8 bolts (hexagon head on a round shank: stacked), 16 washers, 8 nuts,
    # the stud and its nut (one section from end to end)
    "J07": {"step": [_STK] * 2 + [_STK] * 8 + [_BOX] * 16 + [_BOX] * 8 + [_BOX] * 2},
    # PR-D2: the plate is one outline drawn along y; the hopper has no sweep direction
    "J04": {"step": [_BOX]},
    "J05": {"step": ["none"]},
    # PR-D4: three boxes (frame, plate, boss)
    "J06": {"step": [_BOX] * 3},
}
PRIMARY_KEYS = ("step", "brep", "step_v1")


def sweep_expectation(gid: str) -> dict:
    classes = SWEEP_CLASS[gid]
    primary = next((classes[k] for k in PRIMARY_KEYS if k in classes), [])
    return {"sweep_class": classes, "hex_sweepable": bool(primary) and all(c != "none" for c in primary)}


# ================================================================================================
# Tier I (Wave C): inputs for the repair loop and the watertight wrap
# ================================================================================================
def I02(w: Writer) -> dict:
    """A 30 x 20 x 10 block with a pocket of no depth in its top face that is wider below than its opening: the top
    face (with the opening), the pocket's ceiling and the pocket's floor all lie in the plane z = 10. One closed shell,
    every face a valid plane face, and three of them overlap, as on the pilot's chess bishop: the volume mesher stops
    with "overlapping facets". The solid the faces stand for is the plain block."""
    occ = model("I02")
    b = [occ.addPoint(*c) for c in [(0, 0, 0), (30, 0, 0), (30, 20, 0), (0, 20, 0), (0, 0, 10), (30, 0, 10), (30, 20, 10), (0, 20, 10)]]

    def line(i, j):
        return occ.addLine(b[i], b[j])

    def ring(points):
        p = [occ.addPoint(*c) for c in points]
        return occ.addCurveLoop([occ.addLine(p[i], p[(i + 1) % len(p)]) for i in range(len(p))])

    bottom = [line(0, 1), line(1, 2), line(2, 3), line(3, 0)]
    top = [line(4, 5), line(5, 6), line(6, 7), line(7, 4)]
    up = [line(0, 4), line(1, 5), line(2, 6), line(3, 7)]
    faces = [occ.addPlaneSurface([occ.addCurveLoop(bottom)])]
    faces += [occ.addPlaneSurface([occ.addCurveLoop([bottom[k], up[(k + 1) % 4], top[k], up[k]])]) for k in range(4)]
    opening = ring([(14, 5, 10), (16, 5, 10), (16, 15, 10), (14, 15, 10)])
    floor = ring([(12, 3, 10), (18, 3, 10), (18, 17, 10), (12, 17, 10)])
    faces += [occ.addPlaneSurface([occ.addCurveLoop(top), opening]),     # the top face around the opening
              occ.addPlaneSurface([floor, opening]),                      # the pocket's ceiling, under the top face
              occ.addPlaneSurface([floor])]                               # the pocket's floor, under both
    occ.addVolume([occ.addSurfaceLoop(faces)])
    sync()
    files = {"step": w.step("I/I02_overlapping_faces.step")}
    done()
    loc = {"bottom": F(2, [15, 10, 0], [0, 0, -1]), "end": F(2, [0, 10, 5], [-1, 0, 0]), "front": F(2, [15, 0, 5], [0, -1, 0]),
           "top": F(2, [5, 10, 10], [0, 0, 1]), "pocket_floor": F(2, [15, 10, 10], [0, 0, 1])}
    return entry("I02", "overlapping_faces", files, bodies=[], area=None, n_bodies=1, topology=None, topology_source="occ (8 faces as built)",
                 bbox=[0, 0, 0, 30, 20, 10], locators=loc, truth_source={"mass_properties": None},
                 mesh_expect={"should_mesh": False,
                              "failure": {"category": "intersection", "why": "the top face, the ceiling and the floor of a pocket of no depth overlap in the plane z = 10"},
                              "wrap": {"volume": 6000.0, "why": "the faces stand for the plain 30 x 20 x 10 block", "selections": ["bottom", "end"]}},
                 notes="Wave C PR-C4: a B-Rep whose faces overlap (the failure of the pilot's chess bishop). Mass properties of the file are not meaningful; the wrap's volume is that of the block.",
                 features=["import.step", "mesh.failure_diagnosis", "mesh.wrap", "ui.diagnostics"])


I03_HOLES = [([8.0, 8.0, 20.0], 3.0), ([40.0, 15.0, 10.0], 2.5), ([26.0, 15.0, 10.0], 2.0)]   # (centre, radius): triangles left out
I03_FLIPPED = {"face": "y = 0", "x": [10.0, 30.0], "z": [5.0, 15.0]}                         # triangles written the other way round
I03_DOUBLED = ([30.0, 22.0, 0.0], 5.0)                                                       # triangles written twice


def I03(w: Writer) -> dict:
    """An STL of a 40 x 30 x 20 block with a through hole (radius 6), then damaged the three ways the wrap is for: three
    groups of triangles are missing, a patch of one side is written with its triangles the other way round, and a patch
    of the bottom is written twice. Which triangles is decided by where their centroid is, so the file is reproducible."""
    occ = model("I03")
    block = occ.addBox(0, 0, 0, 40, 30, 20)
    occ.cut([(3, block)], [(3, occ.addCylinder(20, 15, -1, 0, 0, 22, 6))])
    sync()
    clean_rel = w.stl("I/I03_stl_holes_flipped_doubled.stl", size=2.0, curvature=32)
    done()
    data = (w.out / clean_rel).read_bytes()
    n = struct.unpack("<I", data[80:84])[0]
    rec = np.frombuffer(data[84:84 + 50 * n], dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])).copy()
    vol_clean, area_clean = stl_volume_area(data)
    c = rec["v"].astype(np.float64).mean(axis=1)
    hole = np.zeros(n, dtype=bool)
    holes = []
    for centre, radius in I03_HOLES:
        hit = np.linalg.norm(c - np.array(centre), axis=1) <= radius
        holes.append({"centre": centre, "radius": radius, "triangles": int((hit & ~hole).sum())})
        hole |= hit
    flip = (c[:, 1] < 1e-6) & (c[:, 0] >= I03_FLIPPED["x"][0]) & (c[:, 0] <= I03_FLIPPED["x"][1]) \
        & (c[:, 2] >= I03_FLIPPED["z"][0]) & (c[:, 2] <= I03_FLIPPED["z"][1]) & ~hole
    twice = (c[:, 2] < 1e-6) & (np.linalg.norm(c - np.array(I03_DOUBLED[0]), axis=1) <= I03_DOUBLED[1]) & ~hole
    rec["v"][flip] = rec["v"][flip][:, [0, 2, 1]]
    rec["n"][flip] = -rec["n"][flip]
    out = np.concatenate([rec[~hole], rec[twice]])
    w.raw(clean_rel, data[:80] + struct.pack("<I", len(out)) + out.tobytes())
    m = mp.box(0, 0, 0, 40, 30, 20) - mp.cylinder("z", 20, 15, 6, 0, 20)
    return entry("I03", "stl_holes_flipped_doubled", {"stl": clean_rel}, bodies=[], area=None, n_bodies=-1, topology=None,
                 topology_source="n/a (discrete)", bbox=[0, 0, 0, 40, 30, 20], truth_source={"mass_properties": None},
                 stl={"clean": {"triangles": n, "triangle_volume": vol_clean, "triangle_area": area_clean, "analytic_volume": m.volume},
                      "written": {"triangles": int(len(out))},
                      "defects": {"holes": holes, "flipped": {**I03_FLIPPED, "triangles": int(flip.sum())},
                                  "doubled": {"centre": I03_DOUBLED[0], "radius": I03_DOUBLED[1], "triangles": int(twice.sum())}},
                      "expect": "not closed: a clean error on a solid mesh; Wrap and mesh gives the block with its hole"},
                 mesh_expect={"should_mesh": False,
                              "failure": {"category": "empty_volume", "why": "the surface has holes, so it encloses no volume"},
                              "wrap": {"volume": vol_clean, "why": "the triangles before the damage"}},
                 notes="Wave C PR-C4: the volume and area under stl.clean are those of the triangles before the damage (float32 vertices).",
                 features=["import.stl", "mesh.failure_diagnosis", "mesh.wrap"])



# ================================================================================================
# Tier J (Wave D): thin-walled parts for the mid-surface, the shell mesher and the connections
# ================================================================================================
J_FEATURES = ["import.step", "topology", "mass", "inertia", "midsurface"]


def midsurface_truth(volume: float, thickness: float, area: float, faces: int, free_edges: int, why: str) -> dict:
    """truth.midsurface of a one-body sheet part, in closed form: the wall thickness, the area of the mid-surface (every
    wall extended to the mid-surface of the wall it joins), its face and free-edge counts once faces of one surface are
    merged, and the mass delta of the shell (area x thickness against the solid's volume: a T junction counts its
    junction volume twice, an L junction and an end plate lose a corner). Never read back from the kernel;
    services/mesher/tests/test_wd1_midsurface.py holds the kernel to it."""
    return {"bodies": [{"class": "sheet", "thickness": thickness, "area": area, "faces": faces, "free_edges": free_edges,
                        "shell_volume": area * thickness, "mass_delta_percent": 100.0 * (area * thickness - volume) / volume}],
            "why": why}


def J01(w: Writer) -> dict:
    """Sheet-metal enclosure: an open box 120 x 80 x 40 with a 1.5 mm wall, a flange lip 10 mm wide around its rim, a
    hole in the floor and a hole in one long wall. Every junction is flat and at 90 degrees: floor to wall, wall to
    wall, wall to lip (the lip stands on the outside of the wall, so the wall's mid-surface ends at the lip's)."""
    X, Y, Z, t, lip = 120.0, 80.0, 40.0, 1.5, 10.0
    r1, c1 = 6.0, (40.0, 40.0)            # floor hole along z: radius, (x, y)
    r2, c2 = 5.0, (60.0, 20.0)            # hole in the wall y = 0 along y: radius, (x, z)
    occ = model("J01")
    out, _ = occ.fuse([(3, occ.addBox(0, 0, 0, X, Y, Z))], [(3, occ.addBox(-lip, -lip, Z - t, X + 2 * lip, Y + 2 * lip, t))])
    occ.cut(out, [(3, occ.addBox(t, t, t, X - 2 * t, Y - 2 * t, Z)), (3, occ.addCylinder(c1[0], c1[1], -1, 0, 0, t + 2, r1)),
                  (3, occ.addCylinder(c2[0], -1, c2[1], 0, t + 2, 0, r2))])
    sync()
    files = {"step": w.step("J/J01_enclosure_lip_holes.step")}
    done()
    m = (mp.box(0, 0, 0, X, Y, Z) - mp.box(t, t, t, X - 2 * t, Y - 2 * t, Z - t)
         + mp.box(-lip, -lip, Z - t, X + 2 * lip, Y + 2 * lip, t) - mp.box(0, 0, Z - t, X, Y, t)
         - mp.cylinder("z", c1[0], c1[1], r1, 0, t) - mp.cylinder("y", c2[0], c2[1], r2, 0, t))
    ix, iy, ox, oy = X - 2 * t, Y - 2 * t, X + 2 * lip, Y + 2 * lip
    area = (X * Y - PI * r1 * r1 + ix * iy - PI * r1 * r1 + 2 * PI * r1 * t                       # floor: outside, inside, hole
            + 2 * (X + Y) * (Z - t) - PI * r2 * r2 + 2 * (ix + iy) * (Z - t) - PI * r2 * r2 + 2 * PI * r2 * t   # walls
            + (ox * oy - X * Y) + (ox * oy - ix * iy) + 2 * (ox + oy) * t)                        # lip: underside, top, rim
    mx, my = X - t, Y - t                 # the floor's mid-surface runs between the mid-surfaces of the walls
    mid_area = mx * my - PI * r1 * r1 + 2 * (mx + my) * (Z - t) - PI * r2 * r2 + (ox * oy - mx * my)
    loc = {"body": F(3, [60, 40, 0.75]), "floor_outside": F(2, [80, 40, 0], [0, 0, -1]), "floor_inside": F(2, [80, 40, t], [0, 0, 1]),
           "wall_outside": F(2, [30, 0, 20], [0, -1, 0]), "wall_inside": F(2, [30, t, 20], [0, 1, 0]),
           "end_outside": F(2, [0, 40, 20], [-1, 0, 0]), "lip_top": F(2, [-5, 40, Z], [0, 0, 1]), "lip_underside": F(2, [-5, 40, Z - t], [0, 0, -1]),
           "lip_rim": F(2, [-lip, 40, Z - t / 2], [-1, 0, 0]), "floor_hole": F(2, [c1[0] + r1, c1[1], t / 2], [-1, 0, 0]),
           "wall_hole": F(2, [c2[0] + r2, t / 2, c2[1]], [-1, 0, 0])}
    return entry("J01", "enclosure_lip_holes", files, bodies=[B(m, loc["body"], area, "enclosure")], area=area,
                 topology=topo(1, 18, 42, 28), topology_source="occ", bbox=[-lip, -lip, 0, X + lip, Y + lip, Z], locators=loc,
                 measurements=[{"name": "floor_thickness", "a": "floor_outside", "b": "floor_inside", "distance": t, "angle_deg": 0.0},
                               {"name": "wall_thickness", "a": "wall_outside", "b": "wall_inside", "distance": t, "angle_deg": 0.0},
                               {"name": "lip_thickness", "a": "lip_top", "b": "lip_underside", "distance": t, "angle_deg": 0.0}],
                 midsurface=midsurface_truth(m.volume, t, mid_area, 6, 6,
                                             "floor, four walls and the lip; free edges: the four sides of the lip's rim and the two holes"),
                 features=J_FEATURES)


def J02(w: Writer) -> dict:
    """Ribbed bracket: a base 100 x 60 and an upright 60 x 80, both 3 mm, joined by two triangular ribs 3 mm thick
    (legs 50), two holes in the base and one in the upright. The ribs end inside the base and inside the upright: T
    junctions whose lines stop in the middle of a face."""
    X, Y, Z, T, L = 100.0, 60.0, 80.0, 3.0, 50.0
    ribs = [13.5, 43.5]                              # y0 of each rib (thickness T)
    zh = [(25.0, 15.0, 4.0), (25.0, 45.0, 4.0)]      # base holes along z: x, y, radius
    yh, zc, rx = 30.0, 55.0, 5.0                     # upright hole along x: y, z, radius
    occ = model("J02")
    parts = [(3, occ.addBox(X - T, 0, 0, T, Y, Z))]
    for y0 in ribs:
        p = [occ.addPoint(X - T - L, y0, T), occ.addPoint(X - T, y0, T), occ.addPoint(X - T, y0, T + L)]
        loop = occ.addCurveLoop([occ.addLine(p[0], p[1]), occ.addLine(p[1], p[2]), occ.addLine(p[2], p[0])])
        parts += [e for e in occ.extrude([(2, occ.addPlaneSurface([loop]))], 0, T, 0) if e[0] == 3]
    out, _ = occ.fuse([(3, occ.addBox(0, 0, 0, X, Y, T))], parts)
    occ.cut(out, [(3, occ.addCylinder(x, y, -1, 0, 0, T + 2, r)) for x, y, r in zh] + [(3, occ.addCylinder(X - T - 1, yh, zc, T + 2, 0, 0, rx))])
    sync()
    files = {"step": w.step("J/J02_ribbed_bracket_holes.step")}
    done()
    m = mp.box(0, 0, 0, X, Y, T) + mp.box(X - T, 0, T, T, Y, Z - T)
    for y0 in ribs:
        m = m + mp.prism(mp.right_triangle(X - T, T, L, L, -1, 1), "y", y0, y0 + T)     # section (u, v) = (x, z): right angle at the upright's foot
    for x, y, r in zh:
        m = m - mp.cylinder("z", x, y, r, 0, T)
    m = m - mp.cylinder("x", yh, zc, rx, X - T, X)
    n = len(ribs)
    area = (X * Y - sum(PI * r * r for _, _, r in zh)                                         # base underside
            + (X - T) * Y - n * L * T - sum(PI * r * r for _, _, r in zh)                     # base top around the ribs
            + sum(2 * PI * r * T for _, _, r in zh) + Y * T                                   # base holes, base end
            + 2 * (X * T + T * (Z - T))                                                       # the two L-shaped sides
            + Y * Z - PI * rx * rx + Y * (Z - T) - n * L * T - PI * rx * rx + 2 * PI * rx * T + Y * T   # upright: outside, inside, hole, top
            + n * (L * L + math.sqrt(2.0) * L * T))                                           # ribs: two sides and the slope
    rib_mid = L * L / 2 + L * T / 2 + L * T / 2 + T * T / 4     # the triangle, extended half a wall into the base and into the upright
    mid_area = (X - T / 2) * Y - sum(PI * r * r for _, _, r in zh) + (Z - T / 2) * Y - PI * rx * rx + n * rib_mid
    loc = {"body": F(3, [10, 30, 1.5]), "base_underside": F(2, [10, 30, 0], [0, 0, -1]), "base_top": F(2, [10, 30, T], [0, 0, 1]),
           "upright_outside": F(2, [X, 30, 70], [1, 0, 0]), "upright_inside": F(2, [X - T, 30, 70], [-1, 0, 0]),
           "rib_1_side_a": F(2, [85, ribs[0], 10], [0, -1, 0]), "rib_1_side_b": F(2, [85, ribs[0] + T, 10], [0, 1, 0]),
           "rib_2_side_a": F(2, [85, ribs[1], 10], [0, -1, 0]), "base_end": F(2, [0, 30, 1.5], [-1, 0, 0]),
           "upright_top": F(2, [X - T / 2, 30, Z], [0, 0, 1]), "base_hole_1": F(2, [zh[0][0] + zh[0][2], zh[0][1], T / 2], [-1, 0, 0]),
           "upright_hole": F(2, [X - T / 2, yh, zc - rx], [0, 0, 1])}
    return entry("J02", "ribbed_bracket_holes", files, bodies=[B(m, loc["body"], area, "bracket")], area=area,
                 topology=topo(1, 17, 45, 30), topology_source="occ", bbox=[0, 0, 0, X, Y, Z], locators=loc,
                 measurements=[{"name": "base_thickness", "a": "base_underside", "b": "base_top", "distance": T, "angle_deg": 0.0},
                               {"name": "upright_thickness", "a": "upright_outside", "b": "upright_inside", "distance": T, "angle_deg": 0.0},
                               {"name": "rib_thickness", "a": "rib_1_side_a", "b": "rib_1_side_b", "distance": T, "angle_deg": 0.0}],
                 midsurface=midsurface_truth(m.volume, T, mid_area, 4, 15,
                                             "base, upright and two ribs; free edges: three sides of the base, three of the upright, "
                                             "the slope and the two short ends of each rib, and the three holes. The shell is heavier "
                                             "than the solid: every rib's foot is counted in the rib and in the wall it stands on"),
                 features=J_FEATURES)


def J03(w: Writer) -> dict:
    """Cylindrical shell: a tube of mid radius 50 and wall 2, 200 long, closed at z = 0 by a welded end plate 2 thick.
    The junction of the plate and the tube is a circle: the tube's mid-surface is extended along its axis into the
    plate, the plate's mid-surface radially into the tube's wall."""
    ro, ri, L, t = 51.0, 49.0, 200.0, 2.0
    occ = model("J03")
    occ.cut([(3, occ.addCylinder(0, 0, 0, 0, 0, L, ro))], [(3, occ.addCylinder(0, 0, t, 0, 0, L, ri))])
    sync()
    files = {"step": w.step("J/J03_tube_end_plate.step")}
    done()
    m = mp.prism(mp.disc(0, 0, ro) - mp.disc(0, 0, ri), "z", t, L) + mp.prism(mp.disc(0, 0, ro), "z", 0, t)
    area = 2 * PI * ro * L + 2 * PI * ri * (L - t) + PI * ro * ro + PI * ri * ri + PI * (ro * ro - ri * ri)
    rm = (ro + ri) / 2
    mid_area = 2 * PI * rm * (L - t / 2) + PI * rm * rm
    loc = {"body": F(3, [0, -rm, 100]), "outer": F(2, [0, -ro, 100], [0, -1, 0]), "inner": F(2, [0, -ri, 100], [0, 1, 0]),
           "plate_outside": F(2, [10, 10, 0], [0, 0, -1]), "plate_inside": F(2, [10, 10, t], [0, 0, 1]), "open_end": F(2, [0, -rm, L], [0, 0, 1])}
    return entry("J03", "tube_end_plate", files, bodies=[B(m, loc["body"], area, "tube")], area=area,
                 topology=topo(1, 5, 6, 4), topology_source="occ", bbox=[-ro, -ro, 0, ro, ro, L], locators=loc,
                 measurements=[{"name": "wall_thickness", "a": "outer", "b": "inner", "distance": t, "angle_deg": 0.0},
                               {"name": "plate_thickness", "a": "plate_outside", "b": "plate_inside", "distance": t, "angle_deg": 0.0}],
                 midsurface=midsurface_truth(m.volume, t, mid_area, 2, 1,
                                             "the tube at radius 50 and the end plate; the only free edge is the circle of the open end"),
                 features=J_FEATURES)


# ---- tier J, fasteners and connections (Wave D PR-D5) ----
def J07(w: Writer) -> dict:
    """Bolted flange pair, the fixture of fastener recognition (Wave D PR-D5) and of the bolted-joint gate:

    * two flanges (disc of radius 70 and 12 thick with a hub and a bore) face to face at z = 0, eight clearance holes
      of radius 6 (the coarse series for M10) on a circle of radius 56;
    * eight M10 x 40 hexagon bolts through them, each with a washer under the head, a washer under the nut and a
      hexagon nut; the file places ONE bolt, ONE washer and ONE nut (STEP instances). Every second bolt is put in
      from the other side, and every bolt is turned by another angle about its own axis, its nut with it;
    * one stud between two bolts: it ends in a blind hole of flange A drawn at the stud's own diameter (the "threaded
      hole" of a CAD model with no thread drawn), passes a clearance hole of flange B and carries a nut, no washer.

    36 bodies, 9 bolted joints (8 bolt + nut, 1 stud + nut), 34 fastener bodies. Bodies touch where a real joint
    bears (head on washer, washer on flange, flange on flange, nut on washer, stud in its hole), so the default
    import, which fragments touching bodies, keeps the 36 bodies and makes their contact faces shared. Clearances are
    1 mm on the radius and the washer's bore is the hole's, so the fixture has no ring face narrower than that and no
    short edge (a nut is turned with its bolt: the seams of the two round faces that share the thread coincide). The
    parts are built with gmsh; the assembly file is written by the OCP kernel, like G01."""
    sys.path.insert(0, str(HERE.parents[1] / "services" / "mesher"))
    from mesh0_mesher.geometry_kernel import assembly as kernel_assembly

    tmp = Path(tempfile.mkdtemp(prefix="j07_"))
    RF, TF, RH, LH, RB = 70.0, 12.0, 32.0, 20.0, 16.0      # flange radius and thickness, hub radius and length, bore
    RC, rc, rs = 56.0, 6.0, 5.0                            # bolt circle, clearance hole, shank (M10)
    AF, HK, LB, HN = 16.0, 6.4, 40.0, 8.0                  # across flats, head height, bolt length, nut height
    RW, rw, TW = 10.0, 6.0, 2.0                            # washer outer and inner radius, thickness
    LS, DT = 33.0, 10.0                                    # stud length, depth of its threaded hole in flange A
    bolt_xy = [(RC * math.cos(math.radians(45.0 * k)), RC * math.sin(math.radians(45.0 * k))) for k in range(8)]
    stud_xy = (RC * math.cos(math.radians(22.5)), RC * math.sin(math.radians(22.5)))
    hexagon = [(AF / math.sqrt(3.0) * math.cos(math.radians(60.0 * k)), AF / math.sqrt(3.0) * math.sin(math.radians(60.0 * k))) for k in range(6)]

    def part(name: str, build: Callable[[Any], None]) -> str:
        occ = model(name)
        build(occ)
        sync()
        if len(gmsh.model.getEntities(3)) != 1:
            raise RuntimeError(f"J07 part {name}: {len(gmsh.model.getEntities(3))} solids")
        path = tmp / f"{name}.brep"
        gmsh.write(str(path))
        done()
        return str(path)

    def hex_prism(occ: Any, z0: float, h: float) -> int:
        pts = [occ.addPoint(x, y, z0) for x, y in hexagon]
        loop = occ.addCurveLoop([occ.addLine(pts[k], pts[(k + 1) % 6]) for k in range(6)])
        return next(t for d, t in occ.extrude([(2, occ.addPlaneSurface([loop]))], 0, 0, h) if d == 3)

    def flange(side: int) -> Callable[[Any], None]:
        def build(occ: Any) -> None:   # side -1: flange A (z from -12 to 0, hub below), +1: flange B
            body = occ.addCylinder(0, 0, 0, 0, 0, side * TF, RF)
            occ.fuse([(3, body)], [(3, occ.addCylinder(0, 0, side * TF, 0, 0, side * LH, RH))])
            cuts = [occ.addCylinder(0, 0, -side, 0, 0, side * (TF + LH + 2), RB)]
            cuts += [occ.addCylinder(x, y, -side, 0, 0, side * (TF + 2), rc) for x, y in bolt_xy]
            cuts.append(occ.addCylinder(*stud_xy, -DT, 0, 0, DT + 1, rs) if side < 0 else occ.addCylinder(*stud_xy, -1, 0, 0, TF + 2, rc))
            occ.cut([(3, body)], [(3, c) for c in cuts])
        return build

    def bolt(occ: Any) -> None:          # under the head at z = 0, the shank towards -z
        occ.fuse([(3, hex_prism(occ, 0.0, HK))], [(3, occ.addCylinder(0, 0, -LB, 0, 0, LB, rs))])

    def washer(occ: Any) -> None:
        occ.cut([(3, occ.addCylinder(0, 0, 0, 0, 0, TW, RW))], [(3, occ.addCylinder(0, 0, -1, 0, 0, TW + 2, rw))])

    def nut(occ: Any) -> None:
        occ.cut([(3, hex_prism(occ, 0.0, HN))], [(3, occ.addCylinder(0, 0, -1, 0, 0, HN + 2, rs))])

    def stud(occ: Any) -> None:
        occ.addCylinder(0, 0, 0, 0, 0, LS, rs)

    steel, zinc, dark = [0.55, 0.57, 0.6], [0.8, 0.78, 0.6], [0.25, 0.25, 0.28]
    parts = [{"name": "Flange_A", "brep": part("flange_a", flange(-1)), "color": steel, "faces": []},
             {"name": "Flange_B", "brep": part("flange_b", flange(1)), "color": steel, "faces": []},
             {"name": "Hex_bolt_M10x40", "brep": part("bolt", bolt), "color": dark, "faces": []},
             {"name": "Washer_M10", "brep": part("washer", washer), "color": zinc, "faces": []},
             {"name": "Hex_nut_M10", "brep": part("nut", nut), "color": zinc, "faces": []},
             {"name": "Stud_M10x33", "brep": part("stud", stud), "color": dark, "faces": []}]

    hex_sec = mp.polygon(hexagon)
    a_hex = 1.5 * math.sqrt(3.0) * (AF / math.sqrt(3.0)) ** 2
    side_hex = 6.0 * AF / math.sqrt(3.0)                    # perimeter of the hexagon
    m_bolt = mp.prism(hex_sec, "z", 0.0, HK) + mp.cylinder("z", 0, 0, rs, -LB, 0)
    m_washer = mp.cylinder("z", 0, 0, RW, 0, TW) - mp.cylinder("z", 0, 0, rw, 0, TW)
    m_nut = mp.prism(hex_sec, "z", 0.0, HN) - mp.cylinder("z", 0, 0, rs, 0, HN)
    m_stud = mp.cylinder("z", 0, 0, rs, 0, LS)
    a_bolt = 2 * a_hex + side_hex * HK + 2 * PI * rs * LB
    a_washer = 2 * PI * (RW * RW - rw * rw) + 2 * PI * (RW + rw) * TW
    a_nut = 2 * (a_hex - PI * rs * rs) + side_hex * HN + 2 * PI * rs * HN
    a_stud = 2 * PI * rs * rs + 2 * PI * rs * LS

    def m_flange(side: int) -> mp.MP:
        lo, hi = (-TF, 0.0) if side < 0 else (0.0, TF)
        hub = (-TF - LH, -TF) if side < 0 else (TF, TF + LH)
        m = mp.cylinder("z", 0, 0, RF, lo, hi) + mp.cylinder("z", 0, 0, RH, *hub) - mp.cylinder("z", 0, 0, RB, min(lo, *hub), max(hi, *hub))
        for x, y in bolt_xy:
            m = m - mp.cylinder("z", x, y, rc, lo, hi)
        return m - (mp.cylinder("z", *stud_xy, rs, -DT, 0.0) if side < 0 else mp.cylinder("z", *stud_xy, rc, lo, hi))

    a_revolved = 2 * PI * RF * TF + PI * (RF * RF - RH * RH) + 2 * PI * RH * LH + PI * (RH * RH - RB * RB) + 2 * PI * RB * (TF + LH) + PI * (RF * RF - RB * RB)
    a_through = 2 * PI * rc * TF - 2 * PI * rc * rc         # one clearance hole: its wall, less the two openings
    a_flange_a = a_revolved + 8 * a_through + 2 * PI * rs * DT   # the blind hole: its wall (the floor replaces the opening)
    a_flange_b = a_revolved + 9 * a_through

    loc: dict[str, dict] = {"flange_a": F(3, [0, 24, -20]), "flange_b": F(3, [0, 24, 20])}
    bodies = [B(m_flange(-1), loc["flange_a"], a_flange_a, "Flange_A"), B(m_flange(1), loc["flange_b"], a_flange_b, "Flange_B")]
    instances: list[dict] = [{"part": 0, "matrix": None}, {"part": 1, "matrix": None}]
    order = ["flange_a", "flange_b"]

    def place(part_index: int, key: str, m: mp.MP, area: float, name: str, R: np.ndarray, t: list[float], inside: list[float]) -> None:
        tv = np.array(t, dtype=float)
        instances.append({"part": part_index, "matrix": [float(v) for v in np.hstack([R, tv.reshape(3, 1)]).ravel()]})
        loc[key] = F(3, R @ np.array(inside, dtype=float) + tv)
        bodies.append(B(m.transformed(R, tv), loc[key], area, name))
        order.append(key)

    zw = TF + TW                                            # the bearing plane of a head or a nut on its washer
    groups = []
    for k, (x, y) in enumerate(bolt_xy):                    # all bolts, then all washers, then all nuts
        up = k % 2 == 0                                     # head below flange A, shank towards +z
        place(2, f"bolt_{k + 1}", m_bolt, a_bolt, "Hex_bolt_M10x40", mp.rot_z(15.0 * k) @ (_rot_x180() if up else np.eye(3)),
              [x, y, -zw if up else zw], [0.0, 0.0, -LB / 2])
    for k, (x, y) in enumerate(bolt_xy):
        place(3, f"washer_{k + 1}a", m_washer, a_washer, "Washer_M10", np.eye(3), [x, y, -zw], [7.5, 0.0, TW / 2])
        place(3, f"washer_{k + 1}b", m_washer, a_washer, "Washer_M10", np.eye(3), [x, y, TF], [7.5, 0.0, TW / 2])
    for k, (x, y) in enumerate(bolt_xy):
        up = k % 2 == 0
        place(4, f"nut_{k + 1}", m_nut, a_nut, "Hex_nut_M10", mp.rot_z(15.0 * k), [x, y, zw if up else -zw - HN], [6.5, 0.0, HN / 2])
        groups.append({"kind": "bolt_nut", "bolt": f"bolt_{k + 1}", "nut": f"nut_{k + 1}",
                       "washers": [f"washer_{k + 1}a", f"washer_{k + 1}b"], "clamped": ["flange_a", "flange_b"], "threaded": None,
                       "axis": {"point": [x, y, -zw if up else zw], "direction": [0.0, 0.0, 1.0 if up else -1.0]},
                       "shank_radius": rs, "grip_length": 2 * TF, "head_side": "flange_a" if up else "flange_b",
                       "bearing_outer_radius": RW})
    place(5, "stud", m_stud, a_stud, "Stud_M10x33", np.eye(3), [*stud_xy, -DT], [0.0, 0.0, LS / 2])
    place(4, "stud_nut", m_nut, a_nut, "Hex_nut_M10", np.eye(3), [*stud_xy, TF], [6.5, 0.0, HN / 2])
    groups.append({"kind": "stud_nut", "bolt": "stud", "nut": "stud_nut", "washers": [], "clamped": ["flange_b"], "threaded": "flange_a",
                   "axis": {"point": [*stud_xy, TF], "direction": [0.0, 0.0, -1.0]}, "shank_radius": rs, "grip_length": TF,
                   "thread_length": DT, "head_side": "flange_b", "bearing_outer_radius": AF / math.sqrt(3.0)})

    rel = "J/J07_bolted_flange_pair.step"
    p = w.path(rel)
    kernel_assembly.write_step_assembly(str(p), "J07_bolted_flange_pair", parts, instances)
    p.write_text(canonical_step_styles(normalize_step(p.read_text(encoding="latin-1"))), encoding="latin-1", newline="\n")
    shutil.rmtree(tmp, ignore_errors=True)

    reach = RC + AF / math.sqrt(3.0)
    return entry("J07", "bolted_flange_pair", {"step": rel},
                 bodies=bodies, area=a_flange_a + a_flange_b + 8 * a_bolt + 16 * a_washer + 9 * a_nut + a_stud,
                 topology=None, topology_source="occ", bbox=[-RF, -RF, -TF - LH, RF, RF, TF + LH], locators=loc,
                 instancing={
                     "prototypes": 6,
                     "families": [{"name": "Hex_bolt_M10x40", "count": 8, "bodies": [f"bolt_{k + 1}" for k in range(8)], "placed_by": "file"},
                                  {"name": "Washer_M10", "count": 16, "bodies": [f"washer_{k + 1}{s}" for k in range(8) for s in "ab"], "placed_by": "file"},
                                  {"name": "Hex_nut_M10", "count": 9, "bodies": [f"nut_{k + 1}" for k in range(8)] + ["stud_nut"], "placed_by": "file"}],
                     "unique": ["flange_a", "flange_b", "stud"],
                     "note": "read on the instanced import path (large-assembly mode, OCP kernel)",
                 },
                 fasteners={
                     "order": order,
                     "groups": groups,
                     "counts": {"groups": 9, "bolt_nut": 8, "stud_nut": 1, "fastener_bodies": 34, "bolts": 8, "studs": 1, "nuts": 9, "washers": 16},
                     "not_fasteners": ["flange_a", "flange_b"],
                     "conventions": {
                         "bodies": "locator keys; `order` lists them as the file writes the bodies (= body_list order)",
                         "axis": "point: the centre of the bearing plane under the head (a stud: under its nut); direction: from there along the shank",
                         "grip_length": "between the two bearing faces on the clamped bodies, washers not counted (a stud: from the face under its nut to the mouth of the threaded hole)",
                         "bearing_outer_radius": "what bears on the clamped body: the washer, or the nut's corners where there is no washer",
                     },
                     "reach": reach,
                 },
                 features=["import.step", "import.assembly_instances", "connections.fasteners"])


# ---- tier J, general junctions (Wave D PR-D2) ----
def midsurface_truth_walls(volume: float, walls: list[dict], faces: int, free_edges: int, why: str, **more: Any) -> dict:
    """truth.midsurface of a one-body sheet part with more than one wall thickness or a tapered wall, in closed form.
    walls: [{"thickness" (of a tapered wall: its mean over its face), "area", "faces", and for a tapered wall "tapered":
    True, "min", "max"}], thinnest first; the body's `thickness` is null. The shell's volume is the sum of area x
    thickness. Never read back from the kernel; services/mesher/tests/test_wd2_junctions.py holds the kernel to it."""
    area = sum(x["area"] for x in walls)
    shell_volume = sum(x["area"] * x["thickness"] for x in walls)
    return {"bodies": [{"class": "sheet", "thickness": None, "area": area, "faces": faces, "free_edges": free_edges, "shell_volume": shell_volume,
                        "mass_delta_percent": 100.0 * (shell_volume - volume) / volume, "walls": walls, **more}],
            "why": why}


def J04(w: Writer) -> dict:
    """Plate with a step in thickness and a tapered end, one outline in the (x, z) plane drawn 100 wide along y:

    * x from 0 to 40: 2 thick, between z = -1 and z = 1;
    * x from 40 to 80: 4 thick, between z = -2 and z = 2. The step is the same on both sides, so the two walls have one
      mid-plane, z = 0, and the mid-surface is cut at the step with a thickness on each side;
    * x from 80 to 140: tapered. The underside stays at z = -2, the top comes down from z = 2 to z = 0, so the wall goes
      from 4 to 2. Its mid-surface is the plane that halves the angle between the top and the underside. The two planes
      meet at x = 200, z = -2 under the angle alpha with tan(alpha) = 1 / 30; the mid-plane climbs from there at
      alpha / 2 and reaches z = 0, the mid-plane of the 4 mm wall, at x_k = 200 - 2 / tan(alpha / 2) = 79.9667: the
      kink of the mid-surface lies a thirtieth of a millimetre before the corner of the solid.

    Thickness of the tapered wall at a point of its mid-plane with abscissa x, measured along the mid-plane's normal
    (which is how a shell element carries it): t(x) = 2 (200 - x) tan(alpha / 2) / cos(alpha / 2); 4.00056 at the kink,
    1.99972 at the end. The field is linear, so its mean over the face is its value at the middle of the face."""
    W, X1, X2, X3, T1, T2 = 100.0, 40.0, 80.0, 140.0, 2.0, 4.0
    outline = [(0, -T1 / 2), (X1, -T1 / 2), (X1, -T2 / 2), (X3, -T2 / 2), (X3, T2 / 2 - T1), (X2, T2 / 2), (X1, T2 / 2), (X1, T1 / 2), (0, T1 / 2)]
    occ = model("J04")
    pts = [occ.addPoint(x, 0, z) for x, z in outline]
    loop = occ.addCurveLoop([occ.addLine(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))])
    occ.extrude([(2, occ.addPlaneSurface([loop]))], 0, W, 0)
    sync()
    files = {"step": w.step("J/J04_stepped_tapered_plate.step")}
    done()
    # (u, v) of a prism along y are (x, z)
    m = mp.prism(mp.polygon([(float(x), float(z)) for x, z in outline]), "y", 0, W)
    slope = math.hypot(X3 - X2, T1)                      # length of the sloping top
    perimeter = sum(math.dist(outline[i], outline[(i + 1) % len(outline)]) for i in range(len(outline)))
    section = X1 * T1 + (X2 - X1) * T2 + (X3 - X2) * (T2 + T2 - T1) / 2
    area = perimeter * W + 2 * section
    apex = X2 + T2 * (X3 - X2) / T1                      # where the top of the taper meets the underside: x = 200
    half = math.atan(T1 / (X3 - X2)) / 2                 # alpha / 2
    xk = apex - (T2 / 2) / math.tan(half)

    def t_at(x: float) -> float:
        return 2 * (apex - x) * math.tan(half) / math.cos(half)

    a_taper = (X3 - xk) / math.cos(half) * W
    walls = [{"thickness": T1, "area": X1 * W, "faces": 1},
             {"thickness": t_at((xk + X3) / 2), "area": a_taper, "faces": 1, "tapered": True, "min": t_at(X3), "max": t_at(xk)},
             {"thickness": T2, "area": (xk - X1) * W, "faces": 1}]
    loc = {"body": F(3, [60, 50, 0]), "thin_top": F(2, [20, 50, T1 / 2], [0, 0, 1]), "thin_underside": F(2, [20, 50, -T1 / 2], [0, 0, -1]),
           "thick_top": F(2, [60, 50, T2 / 2], [0, 0, 1]), "underside": F(2, [60, 50, -T2 / 2], [0, 0, -1]),
           "taper_top": F(2, [110, 50, T2 / 2 - T1 / 2], [T1 / slope, 0, (X3 - X2) / slope]),
           "step_up": F(2, [X1, 50, (T1 + T2) / 4], [-1, 0, 0]), "thin_end": F(2, [0, 50, 0], [-1, 0, 0]), "taper_end": F(2, [X3, 50, -T1 / 2], [1, 0, 0])}
    return entry("J04", "stepped_tapered_plate", files, bodies=[B(m, loc["body"], area, "plate")], area=area,
                 topology=topo(1, 11, 27, 18), topology_source="occ", bbox=[0, 0, -T2 / 2, X3, W, T2 / 2], locators=loc,
                 measurements=[{"name": "thin_thickness", "a": "thin_top", "b": "thin_underside", "distance": T1, "angle_deg": 0.0},
                               {"name": "thick_thickness", "a": "thick_top", "b": "underside", "distance": T2, "angle_deg": 0.0}],
                 midsurface=midsurface_truth_walls(
                     m.volume, walls, 3, 8,
                     "three faces: the 2 mm wall, the 4 mm wall as far as the kink, the tapered wall; free edges: the two "
                     "ends and three stretches of each long side. The mid-surface is cut at the step, where the thickness "
                     "changes on one mid-plane",
                     taper={"apex_x": apex, "apex_z": -T2 / 2, "half_angle": half, "x_from": xk, "x_to": X3,
                            "thickness": "2 (apex_x - x) tan(half_angle) / cos(half_angle) at the point of the mid-plane with abscissa x, along the mid-plane's normal"}),
                 features=J_FEATURES)


def J05(w: Writer) -> dict:
    """Hopper with a round collar. Four flat walls 3 thick lean outwards from a floor 80 x 60: the two walls across x
    at 60 degrees to the floor, the two across y at 75 degrees, 100 high (inside). The floor is 3 thick; the walls
    stand on it at 120 and 105 degrees and meet each other along four slanting corners, none at 90 degrees. Through
    the floor goes a hole of radius 15 with a collar under it: a tube 2 thick and 40 long, flush with the hole.

    The outside of every wall is the inside moved out by the wall thickness, the top is cut level at z = 100, and the
    underside of the floor is the plane z = -3 as far as the outsides of the walls. So the solid is the outer
    polyhedron (z from -3 to 100) less the inner one (z from 0 to 100), plus the collar, less the bore.

    Mid-surface: the floor's plane z = -1.5 between the mid-planes of the walls and around the collar's mid cylinder
    (radius 16); each wall between the floor's mid-plane, the top and the mid-planes of its two neighbours (a
    trapezoid whose corners are where three of these planes meet); the collar from its open end up to the floor's
    mid-plane. Two wall thicknesses: 3 and 2."""
    T, TC, A0, B0, H, RI, LC = 3.0, 2.0, 40.0, 30.0, 100.0, 15.0, 40.0
    sx, sy = math.radians(60.0), math.radians(75.0)

    def half(z: float, off: float) -> tuple[float, float]:
        """Half sizes of the rectangle at height z of the walls' inside moved out by `off`."""
        return A0 + z / math.tan(sx) + off / math.sin(sx), B0 + z / math.tan(sy) + off / math.sin(sy)

    def corners(z0: float, z1: float, off: float) -> list[tuple[float, float, float]]:
        return [(i * h[0], j * h[1], z) for z, h in ((z0, half(z0, off)), (z1, half(z1, off))) for i, j in ((-1, -1), (1, -1), (1, 1), (-1, 1))]

    # the faces of such a frustum, counter-clockwise seen from outside: bottom, top, then the sides -y, +x, +y, -x
    quads = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]
    occ = model("J05")

    def frustum(c: list[tuple[float, float, float]]) -> int:
        p = [occ.addPoint(*x) for x in c]
        edge: dict[tuple[int, int], int] = {}

        def line(i: int, j: int) -> int:
            if (j, i) in edge:
                return -edge[(j, i)]
            edge[(i, j)] = occ.addLine(p[i], p[j])
            return edge[(i, j)]

        return occ.addVolume([occ.addSurfaceLoop([occ.addPlaneSurface([occ.addCurveLoop([line(q[k], q[(k + 1) % 4]) for k in range(4)])]) for q in quads])])

    outer, inner = corners(-T, H, T), corners(0.0, H, 0.0)
    body, _ = occ.cut([(3, frustum(outer))], [(3, frustum(inner))])
    body, _ = occ.fuse(body, [(3, occ.addCylinder(0, 0, -T - LC, 0, 0, LC, RI + TC))])
    occ.cut(body, [(3, occ.addCylinder(0, 0, -T - LC - 1, 0, 0, LC + T + 2, RI))])
    sync()
    files = {"step": w.step("J/J05_hopper_collar.step")}
    done()

    m = (mp.polyhedron(outer, quads) - mp.polyhedron(inner, quads) - mp.cylinder("z", 0, 0, RI, -T, 0)
         + mp.cylinder("z", 0, 0, RI + TC, -T - LC, -T) - mp.cylinder("z", 0, 0, RI, -T - LC, -T))

    def quad_area(c: list[tuple[float, float, float]], q: list[int]) -> float:
        v = np.array([c[k] for k in q])
        return 0.5 * float(np.linalg.norm(np.cross(v[2] - v[0], v[3] - v[1])))

    ro = RI + TC
    o_lo, o_hi, i_lo, i_hi = half(-T, T), half(H, T), half(0.0, 0.0), half(H, 0.0)
    area = (sum(quad_area(outer, q) for q in quads[2:]) + sum(quad_area(inner, q) for q in quads[2:])     # walls: outsides, insides
            + 4 * o_hi[0] * o_hi[1] - 4 * i_hi[0] * i_hi[1]                                               # the level top
            + 4 * i_lo[0] * i_lo[1] - PI * RI * RI + 4 * o_lo[0] * o_lo[1] - PI * ro * ro                  # floor: inside, underside
            + 2 * PI * ro * LC + 2 * PI * RI * (LC + T) + PI * (ro * ro - RI * RI))                       # collar: outside, bore, end
    zb, rm = -T / 2, RI + TC / 2
    mid = corners(zb, H, T / 2)                             # where the mid-planes of the walls meet the floor's mid-plane and the top
    lo = half(zb, T / 2)
    walls = [{"thickness": TC, "area": 2 * PI * rm * (LC + T / 2), "faces": 1},
             {"thickness": T, "area": 4 * lo[0] * lo[1] - PI * rm * rm + sum(quad_area(mid, q) for q in quads[2:]), "faces": 5}]
    nx, ny = (math.sin(sx), 0.0, -math.cos(sx)), (0.0, math.sin(sy), -math.cos(sy))       # outward normals of the walls +x and +y
    px, py = half(50.0, 0.0)
    loc = {"body": F(3, [0, 20, -T / 2]), "floor_inside": F(2, [0, 22, 0], [0, 0, 1]), "floor_underside": F(2, [0, 22, -T], [0, 0, -1]),
           "wall_x_inside": F(2, [px, 0, 50], [-nx[0], 0, -nx[2]]), "wall_x_outside": F(2, [px + T * nx[0], 0, 50 + T * nx[2]], list(nx)),
           "wall_y_inside": F(2, [0, py, 50], [0, -ny[1], -ny[2]]), "wall_y_outside": F(2, [0, py + T * ny[1], 50 + T * ny[2]], list(ny)),
           "top": F(2, [0, i_hi[1] + T / math.sin(sy) / 2, H], [0, 0, 1]), "collar_outside": F(2, [ro, 0, -T - LC / 2], [1, 0, 0]),
           "bore": F(2, [RI, 0, -T - LC / 2], [-1, 0, 0]), "collar_end": F(2, [rm, 0, -T - LC], [0, 0, -1])}
    return entry("J05", "hopper_collar", files, bodies=[B(m, loc["body"], area, "hopper")], area=area,
                 topology=topo(1, 14, 30, 20), topology_source="occ", bbox=[-o_hi[0], -o_hi[1], -T - LC, o_hi[0], o_hi[1], H], locators=loc,
                 measurements=[{"name": "floor_thickness", "a": "floor_inside", "b": "floor_underside", "distance": T, "angle_deg": 0.0},
                               {"name": "wall_x_thickness", "a": "wall_x_inside", "b": "wall_x_outside", "distance": T, "angle_deg": 0.0},
                               {"name": "wall_y_thickness", "a": "wall_y_inside", "b": "wall_y_outside", "distance": T, "angle_deg": 0.0}],
                 midsurface=midsurface_truth_walls(
                     m.volume, walls, 6, 5,
                     "the floor, four walls and the collar; free edges: the top of each wall and the open end of the collar. "
                     "Walls meet the floor at 120 and 105 degrees and each other along slanting corners; the collar is 2 thick, the rest 3",
                     junction_angles_deg={"wall_x_to_floor": 120.0, "wall_y_to_floor": 105.0,
                                          "wall_x_to_wall_y": math.degrees(math.acos(-(nx[2] * ny[2])))}),
                 features=J_FEATURES)


# ---- tier J, shells beside solids (Wave D PR-D4) ----
J06_FRAME = (-20.0, -10.0, -10.0, 20.0, 80.0, 23.0)   # x, y, z, dx, dy, dz of each box
J06_PLATE = (0.0, 0.0, 0.0, 160.0, 60.0, 3.0)
J06_BOSS = (110.0, 20.0, 3.0, 20.0, 20.0, 15.0)


def J06(w: Writer) -> dict:
    """A thin plate welded to a thick frame and carrying a thick boss: three bodies in one file. The plate (160 x 60,
    3 thick) stands out of the face x = 0 of the frame (a block 20 x 80 x 23) with its end face on it, and the boss
    (20 x 20 x 15) sits on the plate's top near its free end. Imported conformal, the plate shares its end face with
    the frame and the square under the boss with the boss. As a mixed model the plate is a shell: its edge is tied to
    the frame's face, its top side to the boss. The all-solid reference of decision D1 is a structured C3D20R mesh of
    the three boxes (tests/agentic/pilot/bench_wave_d.py, fixture wd4_mixed_reference.json)."""
    occ = model("J06")
    for b in (J06_FRAME, J06_PLATE, J06_BOSS):
        occ.addBox(*b)
    sync()
    files = {"step": w.step("J/J06_plate_frame_boss.step")}
    done()
    frame, plate, boss = (mp.box(*b) for b in (J06_FRAME, J06_PLATE, J06_BOSS))

    def box_area(b: tuple[float, ...]) -> float:
        return 2 * (b[3] * b[4] + b[3] * b[5] + b[4] * b[5])

    loc = {"frame": F(3, [-10, 30, 0]), "plate": F(3, [80, 30, 1.5]), "boss": F(3, [120, 30, 10]),
           "frame_back": F(2, [-20, 30, 0], [-1, 0, 0]), "boss_top": F(2, [120, 30, 18], [0, 0, 1]),
           "plate_top": F(2, [60, 30, 3], [0, 0, 1]), "plate_underside": F(2, [60, 30, 0], [0, 0, -1]),
           "plate_tip": F(2, [160, 30, 1.5], [1, 0, 0])}
    t = J06_PLATE[5]
    return entry("J06", "plate_frame_boss", files,
                 bodies=[B(frame, loc["frame"], box_area(J06_FRAME), "frame"), B(plate, loc["plate"], box_area(J06_PLATE), "plate"),
                         B(boss, loc["boss"], box_area(J06_BOSS), "boss")],
                 area=sum(box_area(b) for b in (J06_FRAME, J06_PLATE, J06_BOSS)),
                 topology=None, topology_source="occ", bbox=[-20, -10, -10, 160, 70, 18], locators=loc,
                 interfaces=[{"kind": "contact", "a": "frame", "b": "plate", "area": J06_PLATE[4] * t},
                             {"kind": "contact", "a": "plate", "b": "boss", "area": J06_BOSS[3] * J06_BOSS[4]}],
                 measurements=[{"name": "plate_thickness", "a": "plate_top", "b": "plate_underside", "distance": t, "angle_deg": 0.0}],
                 notes="PR-D4 mixed model: the plate as a shell (edge tied to the frame, top side tied to the boss), frame and boss "
                       "solid; graded against the all-solid reference held at frame_back with a load on boss_top",
                 features=["import.step", "mass", "interfaces.contact", "midsurface", "mesh.shell", "mesh.mixed", "export.tie"])


GEOMETRIES: dict[str, Callable[[Writer], dict]] = {f.__name__: f for f in (
    A01, A02, A03, A04, A05, A06, B01, B02, B03, B04, B05, C01, C02, C03, C04, C05,
    D01, D02, D03, D04, D05, E01, E02, E03, E04, F01, F02, F03, F04, F05,
    D06,   # after F05: OCC numbers the STEP products of a session, so inserting it earlier would change later files
    G03,   # tier G (Wave A) is appended in order of arrival for the same reason
    G01,   # G01's assembly file is written by the OCP kernel
    G02,
    H01, H02, H03, H04, H05, H06, H07,    # tier H (Wave B): hex sweep fixtures
    I01,                                  # tier I (Wave C): repair and wrap fixtures, generated last
    I02, I03,                             # wrap fixtures (PR-C4), after I01
    J01, J02, J03,                        # tier J (Wave D): thin-walled parts (PR-D1)
    J07,                                  # J07 bolted flange pair (PR-D5), written by the OCP kernel
    J04, J05,                             # general junctions (PR-D2): stepped and tapered plate, hopper
    J06)}                                 # shells beside solids (PR-D4): plate, frame and boss; generated last


# ================================================================================================
# cross-checks against OpenCASCADE on the written files
# ================================================================================================
class CheckError(AssertionError):
    pass


def _import(path: Path, fragment: bool = True, operations: list[dict] | None = None) -> None:
    gmsh.model.add("check")
    gmsh.option.setNumber("Geometry.OCCScaling", 1.0)
    gmsh.model.occ.importShapes(str(path), highestDimOnly=False)
    gmsh.model.occ.synchronize()
    if path.suffix.lower() in (".iges", ".igs") and not gmsh.model.getEntities(3):
        # IGES carries faces only; OCC sews this corpus's IGES back into the solid at 1e-4 mm, not at 1e-6 or tighter
        gmsh.model.occ.healShapes(tolerance=IGES_SEW_TOL, sewFaces=True, makeSolids=True)
        gmsh.model.occ.synchronize()
    for op in operations or []:
        _split(op)
    vols = gmsh.model.getEntities(3)
    if fragment and len(vols) > 1:
        gmsh.model.occ.removeAllDuplicates()
        gmsh.model.occ.synchronize()
        vols = gmsh.model.getEntities(3)
        gmsh.model.occ.fragment(vols[:1], vols[1:])
        gmsh.model.occ.synchronize()
    # drop free points/curves left over (as the mesher does)
    for dim in (2, 1, 0):
        if gmsh.model.getEntities(dim + 1):
            stray = [(d, t) for d, t in gmsh.model.getEntities(dim) if len(gmsh.model.getAdjacencies(d, t)[0]) == 0]
            if stray:
                gmsh.model.removeEntities(stray)


def _split(op: dict) -> None:
    """Plane split of the body containing op['body_point'] (a plain OCC fragment; both halves kept)."""
    occ = gmsh.model.occ
    vols = [t for _, t in gmsh.model.getEntities(3) if gmsh.model.isInside(3, t, op["body_point"])]
    if len(vols) != 1:
        raise CheckError(f"split body not unique: {vols}")
    n = np.asarray(op["normal"], float)
    n = n / np.linalg.norm(n)
    face = occ.addRectangle(-1e3, -1e3, 0, 2e3, 2e3)
    ax = np.cross([0, 0, 1], n)
    if np.linalg.norm(ax) > 1e-12:
        occ.rotate([(2, face)], 0, 0, 0, *ax, math.atan2(np.linalg.norm(ax), n[2]))
    occ.translate([(2, face)], *op["point"])
    out, _ = occ.fragment([(3, vols[0])], [(2, face)])
    occ.synchronize()
    free = [(d, t) for d, t in gmsh.model.getEntities(2) if not gmsh.model.getAdjacencies(d, t)[0].size]
    if free:
        occ.remove(free, recursive=True)
        occ.synchronize()


def _close(a: float, b: float, rel: float, abs_: float = 0.0) -> bool:
    return abs(a - b) <= max(rel * max(abs(a), abs(b)), abs_)


def _occ_massprops(tags: list[int]) -> tuple[float, np.ndarray, np.ndarray]:
    occ = gmsh.model.occ
    V = 0.0
    q = np.zeros(3)
    S = np.zeros((3, 3))
    for t in tags:
        v = occ.getMass(3, t)
        c = np.array(occ.getCenterOfMass(3, t))
        I = np.array(occ.getMatrixOfInertia(3, t)).reshape(3, 3)
        Sc = 0.5 * np.trace(I) * np.eye(3) - I  # invert I = tr(Sc) Id - Sc
        V += v
        q += v * c
        S += Sc + v * np.outer(c, c)
    c = q / V
    Sc = S - V * np.outer(c, c)
    return V, c, np.trace(Sc) * np.eye(3) - Sc


def _cmp_mass(label: str, V: float, c: np.ndarray, I: np.ndarray, truth_v: float, truth_c, truth_I, scale: float, errs: list[str]) -> None:
    if not _close(V, truth_v, XCHECK["volume_rel"]):
        errs.append(f"{label}: volume occ {V!r} vs analytic {truth_v!r}")
    if np.linalg.norm(c - np.asarray(truth_c)) > XCHECK["centroid_abs"] * max(1.0, scale):
        errs.append(f"{label}: centroid occ {c.tolist()} vs analytic {truth_c}")
    TI = np.asarray(truth_I)
    if np.max(np.abs(I - TI)) > XCHECK["inertia_rel"] * np.max(np.abs(TI)):
        errs.append(f"{label}: inertia occ {I.tolist()} vs analytic {TI.tolist()}")


def check_geometry(e: dict, root: Path) -> list[str]:
    """Re-import every CAD file of the entry and compare with its analytic truth. Returns the discrepancies."""
    errs: list[str] = []
    t = e["truth"]
    cad = [k for k in e["files"] if k in ("step", "iges", "brep")]
    for fmt in cad:
        path = root / _fp(e, fmt)
        _import(path)
        try:
            vols = [v for _, v in gmsh.model.getEntities(3)]
            label = f"{e['id']}[{fmt}]"
            _, diag = _bbox_diag()
            if t.get("volume") is not None:
                V, c, I = _occ_massprops(vols)
                _cmp_mass(label, V, c, I, t["volume"], t["centroid"], t["inertia_unit_density"], diag, errs)
                if len(vols) != t["bodies"]:
                    errs.append(f"{label}: {len(vols)} bodies, truth {t['bodies']}")
                for b in t["body_list"]:
                    hit = resolve_locator(b["locator"], diag)
                    if len(hit) != 1:
                        errs.append(f"{label}: body locator {b['name']} -> {hit}")
                        continue
                    Vb, cb, Ib = _occ_massprops(hit)
                    _cmp_mass(f"{label}:{b['name']}", Vb, cb, Ib, b["volume"], b["centroid"], b["inertia_unit_density"], diag, errs)
                    if "area" in b and b["area"] is not None:
                        fa = _body_area(hit[0])
                        if not _close(fa, b["area"], XCHECK["area_rel"]):
                            errs.append(f"{label}:{b['name']}: area occ {fa} vs analytic {b['area']}")
            if t.get("area") is not None:
                A = sum(_body_area(v) for v in vols) if vols else sum(gmsh.model.occ.getMass(2, f) for _, f in gmsh.model.getEntities(2))
                if not _close(A, t["area"], XCHECK["area_rel"]):
                    errs.append(f"{label}: area occ {A} vs analytic {t['area']}")
            if t["topology"] and fmt != "iges":
                got = {"bodies": len(vols), "faces": len(gmsh.model.getEntities(2)), "edges": len(gmsh.model.getEntities(1)),
                       "vertices": len(gmsh.model.getEntities(0))}
                if got != t["topology"]:
                    errs.append(f"{label}: topology occ {got} vs truth {t['topology']}")
            if t.get("bbox") and vols:
                # OCC boxes of curved (B-spline / torus) faces are loose: require that OCC's box contains the exact one
                bb = gmsh.model.getBoundingBox(-1, -1)
                slack = 1e-5 * diag + 2e-7
                if any(bb[k] > t["bbox"][k] + slack for k in range(3)) or any(bb[k] < t["bbox"][k] - slack for k in range(3, 6)):
                    errs.append(f"{label}: bbox occ {bb} vs truth {t['bbox']}")
            if "expect_import" in t and "sewn_exactly" in t["expect_import"]:
                errs += _check_open_shell(e, t["expect_import"])
            if fmt == "step" and t.get("cad_names"):
                errs += _check_cad_names(e, diag)
            if fmt == cad[0]:
                errs += _check_locators_measurements(e, diag)
                errs += _check_small_features(e, diag)
                errs += _check_gaps(e, diag)
        finally:
            gmsh.model.remove()
    for key in ("stl", "stl_closed"):
        if key in e["files"] and t.get("volume"):
            vol, _ = stl_volume_area((root / _fp(e, key)).read_bytes())
            tol = e["truth"]["formats"]["stl"]["volume_rel_vs_truth"] if key == "stl" else e["truth"]["stl"]["closed"]["volume_rel_vs_truth"]
            if not _close(vol, t["volume"], tol):
                errs.append(f"{e['id']}[{key}]: STL triangle volume {vol} vs analytic {t['volume']} (> {tol})")
    return errs


def _check_cad_names(e: dict, diag: float) -> list[str]:
    """The STEP product names read back through XDE (Geometry.OCCImportLabels, as the mesher imports) on each body."""
    errs = []
    for b in e["truth"]["cad_names"]["bodies"]:
        hit = resolve_locator(e["locators"][b["locator"]], diag)
        got = [gmsh.model.getEntityName(3, h).split("/")[-1] for h in hit]
        if got != [b["name"]]:
            errs.append(f"{e['id']}: body {b['locator']} STEP name {got} vs {b['name']!r}")
    return errs


def _fp(e: dict, key: str) -> str:
    f = e["files"][key]
    return f["path"] if isinstance(f, dict) else f


def _check_open_shell(e: dict, x: dict) -> list[str]:
    """D04: area of the five faces as written, and the counts once sewn at a tolerance above the corner offset."""
    errs = []
    occ = gmsh.model.occ
    got = {"faces": len(gmsh.model.getEntities(2)), "edges": len(gmsh.model.getEntities(1)), "vertices": len(gmsh.model.getEntities(0))}
    want = {k: x["as_written"][k] for k in got}
    if got != want:
        errs.append(f"{e['id']}: as written {got} vs {want}")
    A = sum(occ.getMass(2, f) for _, f in gmsh.model.getEntities(2))
    if not _close(A, x["surface_area"], XCHECK["area_rel"]):
        errs.append(f"{e['id']}: face area occ {A} vs analytic {x['surface_area']}")
    occ.healShapes(tolerance=1e-5, sewFaces=True, makeSolids=True)
    occ.synchronize()
    got = {"faces": len(gmsh.model.getEntities(2)), "edges": len(gmsh.model.getEntities(1)), "vertices": len(gmsh.model.getEntities(0))}
    want = {k: x["sewn_exactly"][k] for k in got}
    if got != want or gmsh.model.getEntities(3):
        errs.append(f"{e['id']}: sewn at 1e-5 {got} (+{len(gmsh.model.getEntities(3))} solids) vs {want}")
    return errs


def _bbox_diag() -> tuple[list[float], float]:
    bb = list(gmsh.model.getBoundingBox(-1, -1))
    return bb, math.dist(bb[:3], bb[3:]) or 1.0


def _body_area(v: int) -> float:
    faces = {abs(f) for _, f in gmsh.model.getBoundary([(3, v)], combined=False, oriented=False)}
    return sum(gmsh.model.occ.getMass(2, f) for f in faces)


def _check_locators_measurements(e: dict, diag: float) -> list[str]:
    errs = []
    tags = {}
    for name, loc in e["locators"].items():
        hit = resolve_locator(loc, diag)
        if len(hit) != 1:
            errs.append(f"{e['id']}: locator {name} resolves to {hit}")
        else:
            tags[name] = (loc["dim"], hit[0])
    occ = gmsh.model.occ
    for m in e["truth"]["measurements"]:
        if m["a"] not in tags or m["b"] not in tags:
            continue
        (da, ta), (db, tb) = tags[m["a"]], tags[m["b"]]
        d = occ.getDistance(da, ta, db, tb)[0]
        if abs(d - m["distance"]) > 1e-6 * max(1.0, m["distance"]) + 1e-9:
            errs.append(f"{e['id']}: measurement {m['name']} occ {d} vs analytic {m['distance']}")
    return errs


def _check_small_features(e: dict, diag: float) -> list[str]:
    sf = e["truth"]["small_features"]
    if not sf.get("items"):
        return []
    thr = SMALL_FEATURE_FRACTION * diag
    occ = gmsh.model.occ
    counts: dict[str, int] = {}
    length = {t: occ.getMass(1, t) for _, t in gmsh.model.getEntities(1)}
    for t, L in length.items():
        if 0 < L < thr:
            counts["short_edge"] = counts.get("short_edge", 0) + 1
    for _, f in gmsh.model.getEntities(2):
        a = occ.getMass(2, f)
        per = sum(length[abs(x[1])] for x in {(1, abs(b[1])) for b in gmsh.model.getBoundary([(2, f)], combined=False, oriented=False)})
        if a < thr * thr:
            counts["small_face"] = counts.get("small_face", 0) + 1
        elif per > 0 and a / (per * per) < 0.006:
            counts["sliver_face"] = counts.get("sliver_face", 0) + 1
    errs = []
    if counts != sf["counts"]:
        errs.append(f"{e['id']}: small features by the rule on OCC {counts} vs analytic {sf['counts']}")
    for it in sf["items"]:
        if len(resolve_locator(it["at"], 1e-3)) != 1:  # tol 1e-6 mm: the point lies on exactly one entity
            errs.append(f"{e['id']}: small feature point {it['name']} is not on exactly one entity")
    return errs


def _check_gaps(e: dict, diag: float) -> list[str]:
    errs = []
    loc = e["locators"]
    for g in e["truth"]["gaps"]:
        a, b = resolve_locator(loc[g["a"]], diag), resolve_locator(loc[g["b"]], diag)
        if len(a) == 1 and len(b) == 1:
            d = gmsh.model.occ.getDistance(3, a[0], 3, b[0])[0]
            if abs(d - g["distance"]) > 1e-6:
                errs.append(f"{e['id']}: gap {g['a']}-{g['b']} occ {d} vs analytic {g['distance']}")
    return errs


def _fingerprint(dim: int, tag: int) -> dict:
    occ = gmsh.model.occ
    if dim == 0:
        bb = gmsh.model.getBoundingBox(0, tag)
        return {"type": "Point", "centroid": list(bb[:3]), "size": 0.0}
    return {"type": "Volume" if dim == 3 else gmsh.model.getType(dim, tag), "centroid": list(occ.getCenterOfMass(dim, tag)),
            "size": occ.getMass(dim, tag)}


def _same(a: dict, b: dict, diag: float) -> bool:
    if a["type"] != b["type"] or math.dist(a["centroid"], b["centroid"]) > REMAP_CENTROID_TOL * diag:
        return False
    return abs(a["size"] - b["size"]) <= REMAP_SIZE_TOL * max(abs(a["size"]), abs(b["size"]))


def check_remap_design(e: dict, root: Path) -> list[str]:
    """Apply the documented remap rule (remap.py docstring) to OCC fingerprints of v1 and v2 (with the split replayed)
    and confirm every designed expectation. This checks the corpus design, not the product."""
    doc = json.loads((root / _fp(e, "settings")).read_text())
    s = doc["settings"]
    ops = [{"body_point": o["body"]["locator"]["point"], "point": o["point"], "normal": o["normal"]} for o in s.get("operations", [])]
    refs: dict[str, dict] = {}

    def collect(x):
        if isinstance(x, dict):
            if "locator" in x and "name" in x:
                refs[x["name"]] = x["locator"]
            for v in x.values():
                collect(v)
        elif isinstance(x, list):
            for v in x:
                collect(v)
    collect(s)
    op_bodies = {o["body"]["name"] for o in s.get("operations", [])}
    fps: dict[str, dict] = {}
    errs: list[str] = []
    for ver in ("v1", "v2"):
        for with_ops in (False, True):
            _import(root / doc[ver], fragment=False, operations=ops if with_ops else [])
            try:
                _, diag = _bbox_diag()
                ents = {d: [t for _, t in gmsh.model.getEntities(d)] for d in range(4)}
                for name, loc in refs.items():
                    if (name in op_bodies) == with_ops:
                        continue
                    if ver == "v1":
                        hit = resolve_locator(loc, diag)
                        if len(hit) != 1:
                            errs.append(f"{e['id']}: v1 locator {name} -> {hit}")
                            continue
                        fps[name] = _fingerprint(loc["dim"], hit[0])
                    else:
                        if name not in fps:
                            continue
                        cands = [t for t in ents[loc["dim"]] if _same(fps[name], _fingerprint(loc["dim"], t), diag)]
                        st = "found" if len(cands) == 1 else "ambiguous" if cands else "unmatched"
                        fps[name]["_status"] = st
            finally:
                gmsh.model.remove()
    for x in doc["expect"]:
        got = fps.get(x["ref"], {}).get("_status")
        if got != x["expect"]:
            errs.append(f"{e['id']}: remap design {x['owner_id']}/{x['ref']} rule gives {got}, designed {x['expect']}")
    return errs


# ================================================================================================
# driver
# ================================================================================================
class _quiet_stdout:
    """OpenCASCADE's STEP / IGES writers print to file descriptor 1 whatever General.Terminal says."""
    def __enter__(self):
        import os
        sys.stdout.flush()
        self.saved = os.dup(1)
        self.null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(self.null, 1)

    def __exit__(self, *exc):
        import os
        os.dup2(self.saved, 1)
        os.close(self.null)
        os.close(self.saved)


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def generate(out: Path, only: list[str] | None = None, verify: bool = True) -> dict:
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("General.Verbosity", 1)
    gmsh.option.setNumber("General.NumThreads", 1)
    gmsh.option.setNumber("Geometry.OCCParallel", 0)
    entries = []
    errors: list[str] = []
    try:
        for gid, fn in GEOMETRIES.items():
            if only and gid not in only:
                continue
            with _quiet_stdout():
                e = fn(Writer(out))
            for k, rel in e["files"].items():
                p = out / rel
                e["files"][k] = {"path": rel, "sha256": sha256(p), "bytes": p.stat().st_size}
            e["mesh_expect"].update(sweep_expectation(gid))
            entries.append(e)
        if verify:
            with _quiet_stdout():
                for e in entries:
                    errors += check_geometry(e, out)
                    if e["truth"]["remap"]:
                        errors += check_remap_design(e, out)
    finally:
        gmsh.finalize()
    manifest = {
        "version": 1,
        "generator": "tests/corpus/generate_corpus.py",
        "gmsh": gmsh.__version__,
        "unit": "mm",
        "densities_kg_m3": {"steel": 7850, "aluminium": 2700},
        "conventions": {
            "inertia_unit_density": "3x3 tensor about the centroid for density 1 (mm^5): diagonal = moments of inertia, off-diagonal = minus the products of inertia (OpenCASCADE GProp convention)",
            "area": "sum over processed bodies of each body's closed boundary area (a face shared by two bodies counts for both), as the topology report sums body areas",
            "volume": "sum of processed body volumes (= union volume; the overlap of C02 counts once)",
            "processed": "default HealingSettings: duplicates removed, touching bodies fragmented (conformal), no body groups",
            "locators": "tests/agentic/README.md: points in mm after import scaling; faces closest to point (normal optional), edges, vertices, bodies containing the point",
            "sweep_class": "mesh_expect.sweep_class: per STEP / BREP file, the sweep class of each body as written, in file order (one_to_one, stacked, revolve, blocks, none), declared from how the part is built; mesh_expect.hex_sweepable: the primary file has bodies and none is 'none'",
            "truth_source": "analytic = closed form (massprops.py / formulas in generate_corpus.py), cross-checked against OpenCASCADE at generation; occ = observed on the written file because no closed form is practical",
        },
        "geometries": entries,
    }
    total = sum(f["bytes"] for e in entries for f in e["files"].values())
    big = [f["path"] for e in entries for f in e["files"].values() if f["bytes"] > MAX_FILE_BYTES]
    if big:
        errors.append(f"files over {MAX_FILE_BYTES} bytes: {big}")
    if total > MAX_TOTAL_BYTES:
        errors.append(f"corpus is {total} bytes, over {MAX_TOTAL_BYTES}")
    manifest["total_bytes"] = total
    if errors:
        raise CheckError("corpus truth does not match OpenCASCADE:\n  " + "\n  ".join(errors))
    return manifest


def _round(x):
    """Stable JSON numbers: 12 significant digits (well inside every tolerance, and immune to last-bit noise)."""
    if isinstance(x, float):
        return float(f"{x:.12g}")
    if isinstance(x, dict):
        return {k: _round(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_round(v) for v in x]
    return x


def dump_manifest(m: dict) -> str:
    return json.dumps(_round(m), indent=1) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="regenerate into a temp dir and compare with manifest.json")
    ap.add_argument("--only", help="comma-separated geometry ids")
    ap.add_argument("--out", type=Path, default=HERE, help="output directory (default: tests/corpus)")
    ap.add_argument("--no-verify", action="store_true", help="skip the OpenCASCADE cross-checks")
    args = ap.parse_args()
    only = args.only.split(",") if args.only else None
    if args.check:
        committed = json.loads((HERE / "manifest.json").read_text())
        with tempfile.TemporaryDirectory(prefix="mesh0-corpus-") as tmp:
            m = generate(Path(tmp), only, verify=not args.no_verify)
            fresh = json.loads(dump_manifest(m))
            bad = []
            want = {e["id"]: e for e in committed["geometries"]}
            for e in fresh["geometries"]:
                c = want.get(e["id"])
                if c is None:
                    bad.append(f"{e['id']}: not in manifest.json")
                    continue
                for k, f in e["files"].items():
                    cf = c["files"].get(k)
                    if not cf or cf["sha256"] != f["sha256"]:
                        bad.append(f"{e['id']}.{k}: sha256 {f['sha256'][:12]} != committed {(cf or {}).get('sha256', '-')[:12]}")
                    elif (HERE / cf["path"]).exists() and sha256(HERE / cf["path"]) != cf["sha256"]:
                        bad.append(f"{e['id']}.{k}: committed file {cf['path']} does not match its manifest hash")
                if not only and json.dumps(e, sort_keys=True) != json.dumps(c, sort_keys=True):
                    bad.append(f"{e['id']}: manifest entry differs from a fresh generation")
        if bad:
            print("corpus check FAILED:\n  " + "\n  ".join(bad))
            return 1
        print(f"corpus check OK: {len(fresh['geometries'])} geometries, {sum(len(e['files']) for e in fresh['geometries'])} files reproduce byte for byte")
        return 0
    out = args.out.resolve()
    if out == HERE and not only:
        for tier in "ABCDEFGHIJ":
            shutil.rmtree(out / tier, ignore_errors=True)
    m = generate(out, only, verify=not args.no_verify)
    if not only:
        (out / "manifest.json").write_text(dump_manifest(m))
    n = sum(len(e["files"]) for e in m["geometries"])
    print(f"wrote {len(m['geometries'])} geometries, {n} files, {m['total_bytes'] / 1e6:.2f} MB into {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
