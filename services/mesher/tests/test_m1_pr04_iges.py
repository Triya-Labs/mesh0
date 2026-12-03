"""PR-04 (F-6, F-7): an IGES with an invalid units flag is rejected with a message (or read in the source unit the user
sets) instead of crashing the geometry worker; import-time ShapeFix is off; an import with no shapes is a clear error; surface-only IGES is sewn
with a tolerance ladder and the tolerance is reported; a worker killed by a signal gets a readable message."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from mesh0_mesher.jobs import exit_message
from mesh0_mesher.worker.geometry_io import NO_GEOMETRY, _iges_params, iges_units, sew_ladder

ROOT = Path(__file__).resolve().parents[3]
F05 = ROOT / "tests/corpus/F/F05_corrupt_inputs.badunits.iges"
D01 = ROOT / "tests/corpus/D/D01_bar_format_parity.iges"
D04 = ROOT / "tests/corpus/D/D04_open_shell_box.step"
MESHER = Path(__file__).resolve().parents[1]


def _worker(path: Path, healing: dict | None = None) -> tuple[subprocess.CompletedProcess, Path]:
    d = Path(tempfile.mkdtemp())
    (d / "input.json").write_text(json.dumps({"source_path": str(path), "filename": path.name, "out_dir": str(d),
                                              "healing": healing or {}}))
    r = subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.geometry_worker", str(d)], cwd=MESHER,
                       capture_output=True, text=True, timeout=300)
    return r, d


def _with_units(flag: str, name: str) -> bytes:
    """F05 with another units flag / name (a Hollerith string, or '') in its global section; padded with blanks so
    that the 72-column records keep their layout."""
    new = f"{flag},{name}"
    assert len(new) <= len("99,5HBOGUS")
    g = F05.read_bytes().decode("latin-1").replace(",99,5HBOGUS,", f",{new:<10},")
    return g.encode("latin-1")


def test_global_section_params():
    p = _iges_params(",,31HOpen CASCADE IGES processor 7.8,2Ha,,1.,;")
    assert [v for v, _, _ in p] == ["", "", "Open CASCADE IGES processor 7.8", "a,", "1.", ""]
    # custom delimiters: parameter 1 = '/', parameter 2 = '#'
    p = _iges_params("1H//1H#/3Hx/y/7/2HMM#")
    assert [v for v, _, _ in p] == ["/", "#", "x/y", "7", "MM"]
    assert _iges_params(",,99Habc;") is None  # Hollerith runs past the end


def test_valid_units_untouched():
    fixed, unit, warns = iges_units(D01.read_bytes())
    assert (fixed, unit, warns) == (None, "mm", None)
    for flag, name, unit in [("1", "4HINCH", "in"), ("3", "4HINCH", "in"), ("3", "2HCM", "cm"), ("6", "1HM", "m"), ("", "", "in")]:
        assert iges_units(_with_units(flag, name))[:2] == (None, unit), (flag, name)


@pytest.mark.parametrize("flag,name", [("99", "5HBOGUS"), ("3", "6HPARSEC"), ("0", "2HMM"), ("x", "")])
def test_invalid_units_rewritten_as_mm(flag, name):
    fixed, unit, problem = iges_units(_with_units(flag, name))
    assert unit is None and fixed is not None and problem.startswith(f"units flag {flag}")
    assert iges_units(fixed) == (None, "mm", None)
    lines = fixed.decode("latin-1").splitlines()
    assert all(len(ln) == 80 for ln in lines)
    ng = sum(ln[72] == "G" for ln in lines)
    assert [ln[72] for ln in lines if ln[72] == "G"] and lines[-1][72] == "T" and f"G{ng:07d}" in lines[-1]
    # D and P sections are byte-identical
    keep = [ln for ln in F05.read_text("latin-1").splitlines() if ln[72] in "DP"]
    assert [ln for ln in lines if ln[72] in "DP"] == keep


def test_sew_ladder():
    assert sew_ladder(1e-8, 202.0) == pytest.approx([1e-8, 2.02e-5, 2.02e-4, 2.02e-3])
    assert sew_ladder(1e-3, 202.0) == pytest.approx([1e-3, 2.02e-3])  # rungs below the healing tolerance collapse
    assert sew_ladder(1e-8, 1e-3) == pytest.approx([1e-8])


def _errors(r: subprocess.CompletedProcess) -> list[str]:
    return [e["error"] for e in (json.loads(ln) for ln in r.stdout.splitlines() if ln.startswith("{")) if "error" in e]


def test_f05_bad_units_is_rejected_with_a_message():
    """F-6: used to die with signal 11 inside importShapes."""
    r, _ = _worker(F05)
    assert r.returncode > 0, r.stderr[-2000:]  # reported and exited, not killed by a signal
    assert any("declares an invalid length unit (units flag 99 ('BOGUS'))" in e and "Set the source unit" in e
               for e in _errors(r)), r.stdout[-2000:]


@pytest.mark.parametrize("unit,volume", [("mm", 1000.0), ("in", 1000.0 * 25.4 ** 3)])
def test_f05_bad_units_reads_in_the_source_unit(unit, volume):
    r, d = _worker(F05, {"source_unit": unit})
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    t = json.loads((d / "topology.json").read_text())
    assert len(t["bodies"]) == 1 and t["bodies"][0]["volume"] == pytest.approx(volume, rel=1e-6)
    assert any(f"were read as {unit}, the source unit you set" in w for w in t["warnings"])


def test_d01_iges_sews_into_the_step_solid():
    """F-7: the trimmed-surface bar is one solid of 78,429.2 mm³ and the sewing tolerance is reported."""
    r, d = _worker(D01)
    assert r.returncode == 0, r.stderr[-2000:]
    t = json.loads((d / "topology.json").read_text())
    assert len(t["bodies"]) == 1
    assert t["bodies"][0]["volume"] == pytest.approx(78429.2, rel=1e-5)
    assert any(w.startswith("Surfaces were sewn into solid bodies during healing (sewing tolerance ") for w in t["warnings"])


def test_d04_open_box_is_left_as_the_healing_tolerance_left_it():
    """No ladder tolerance closes an open box: the model is re-imported, so the lifted corner stays unsewn."""
    r, d = _worker(D04)
    assert r.returncode == 0, r.stderr[-2000:]
    t = json.loads((d / "topology.json").read_text())
    s = t["stats"]
    assert (len(t["bodies"]), s["faces"], s["edges"], s["vertices"]) == (0, 5, 13, 9)
    assert any(w.startswith("Surfaces could not be sewn into a closed solid") for w in t["warnings"])


def test_d01_iges_healing_off_stays_faces():
    r, d = _worker(D01, {"enabled": False})
    assert r.returncode == 0, r.stderr[-2000:]
    t = json.loads((d / "topology.json").read_text())
    assert t["bodies"] == [] or len(t["bodies"]) == 0


def test_no_shapes_is_a_clear_error(tmp_path):
    p = tmp_path / "empty.step"
    p.write_text("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('e','2020',(''),(''),'','','');\n"
                 "FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n#1=CARTESIAN_POINT('',(0.,0.,0.));\nENDSEC;\n"
                 "END-ISO-10303-21;\n")
    r, _ = _worker(p)
    assert r.returncode > 0  # reported and exited, not killed by a signal
    assert any(NO_GEOMETRY in e for e in _errors(r)), r.stdout[-2000:]


def test_exit_message():
    assert exit_message("geometry", -11).startswith("The geometry kernel crashed while reading the file (signal 11).")
    assert exit_message("mesh", -6).startswith("The meshing engine crashed (signal 6).")
    assert exit_message("mesh", 1) == "Worker exited with code 1"
