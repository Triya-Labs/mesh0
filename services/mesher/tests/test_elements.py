"""Node-ordering self check: our Abaqus permutations must agree with gmsh's own .inp writer."""
import re
import subprocess
import sys
import textwrap

import numpy as np

from mesh0_mesher.worker.elements import CCX_SUPPORTED, GMSH_TYPES, solver_type, to_abaqus

SCRIPT = textwrap.dedent('''
import gmsh, json, sys
gmsh.initialize(); gmsh.option.setNumber("General.Terminal", 0)
gmsh.model.add("t"); gmsh.model.occ.addBox(0,0,0,1,1,1); gmsh.model.occ.synchronize()
gmsh.option.setNumber("Mesh.MeshSizeMax", 0.6); gmsh.option.setNumber("Mesh.ElementOrder", 2)
gmsh.option.setNumber("Mesh.SecondOrderIncomplete", 1)
mode = sys.argv[1]
if mode == "hex":
    gmsh.option.setNumber("Mesh.SubdivisionAlgorithm", 2); gmsh.option.setNumber("Mesh.Algorithm3D", 1)
gmsh.model.mesh.generate(3)
if mode == "prism":
    # extrude a quad surface to get prisms
    gmsh.model.remove(); gmsh.model.add("p"); s = gmsh.model.occ.addRectangle(0,0,0,1,1); gmsh.model.occ.synchronize()
    gmsh.model.occ.extrude([(2, s)], 0, 0, 1, numElements=[2], recombine=True); gmsh.model.occ.synchronize()
    gmsh.option.setNumber("Mesh.Algorithm", 6); gmsh.model.mesh.generate(3)
et, etags, enodes = gmsh.model.mesh.getElements(3)
out = {}
for t, tg, nd in zip(et, etags, enodes):
    out[int(t)] = {"tags": [int(x) for x in tg[:5]], "nodes": [int(x) for x in nd[:5*len(nd)//len(tg)]], "nn": len(nd)//len(tg)}
gmsh.write(sys.argv[2])
print(json.dumps(out))
gmsh.finalize()
''')


def _run(mode: str, tmp_path):
    inp = tmp_path / f"{mode}.inp"
    p = subprocess.run([sys.executable, "-I", "-c", SCRIPT, mode, str(inp)], capture_output=True, text=True, check=True)
    import json

    data = json.loads(p.stdout.strip().splitlines()[-1])
    return {int(k): v for k, v in data.items()}, inp.read_text()


def _parse_inp(text: str) -> dict[str, dict[int, list[int]]]:
    blocks: dict[str, dict[int, list[int]]] = {}
    current = None
    buf: list[int] = []
    for line in text.splitlines():
        if line.startswith("*ELEMENT"):
            m = re.search(r"type=(\w+)", line, re.I)
            current = m.group(1)
            blocks.setdefault(current, {})
            buf = []
        elif line.startswith("*"):
            current = None
        elif current:
            parts = [int(x) for x in line.replace(",", " ").split()]
            buf += parts
            # gmsh wraps long element lines; element complete when count reached
            nn = {"C3D10": 10, "C3D20": 20, "C3D15": 15, "C3D4": 4, "C3D8": 8, "C3D6": 6}.get(current)
            if nn and len(buf) >= nn + 1:
                blocks[current][buf[0]] = buf[1 : nn + 1]
                buf = buf[nn + 1 :]
    return blocks


def _check(mode, gmsh_type, ccx, tmp_path):
    data, inp = _run(mode, tmp_path)
    assert gmsh_type in data, f"no type {gmsh_type} in {list(data)}"
    nn = data[gmsh_type]["nn"]
    conn = np.asarray(data[gmsh_type]["nodes"]).reshape(-1, nn)
    ours = to_abaqus(conn, gmsh_type)
    theirs = _parse_inp(inp)[ccx]
    for tag, row in zip(data[gmsh_type]["tags"], ours):
        assert list(row) == theirs[tag], f"{ccx} element {tag}: ours {list(row)} vs gmsh {theirs[tag]}"


def test_tet10_matches_gmsh_writer(tmp_path):
    _check("tet", 11, "C3D10", tmp_path)


def test_hex20_matches_gmsh_writer(tmp_path):
    _check("hex", 17, "C3D20", tmp_path)


def test_prism15_matches_gmsh_writer(tmp_path):
    _check("prism", 18, "C3D15", tmp_path)


def test_type_table_consistent():
    for t, (name, dim, nn, nc, perm) in GMSH_TYPES.items():
        if perm is not None:
            assert len(perm) <= nn and len(set(perm)) == len(perm)
            assert perm[:nc] == list(range(nc)), "corner nodes keep their order"


def test_hex_formulation_names():
    assert solver_type("C3D20") == "C3D20R" and solver_type("C3D8") == "C3D8" and solver_type("C3D8", "incompatible") == "C3D8I"
    assert solver_type("C3D20", "full") == "C3D20" and solver_type("C3D20", "incompatible") == "C3D20R"
    assert solver_type("C3D8", "full") == "C3D8" and solver_type("C3D8", "reduced") == "C3D8R"
    assert solver_type("C3D15", "reduced") == "C3D15" and solver_type("C3D10", "full") == "C3D10"
    for f in ("default", "full", "reduced", "incompatible"):
        assert solver_type("C3D8", f) in CCX_SUPPORTED and solver_type("C3D20", f) in CCX_SUPPORTED
