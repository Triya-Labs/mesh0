"""PR-01 (F-5, F-11, F-12): the declared STEP length unit is read from GLOBAL_UNIT_ASSIGNED_CONTEXT, and a source_unit
override is applied on top of OpenCASCADE's own conversion exactly once."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from mesh0_mesher.models import HealingSettings
from mesh0_mesher.worker.geometry_io import detect_step_units, parse_step_length_unit, resolve_scale, unit_warnings

ROOT = Path(__file__).resolve().parents[3]
D02 = ROOT / "tests/corpus/D/D02_cube_in_inches.step"
D03 = ROOT / "tests/corpus/D/D03_cube_in_metres.step"
A01 = ROOT / "tests/corpus/A/A01_cube_100.step"


def _step(units: str, ctx: str = "#346,#347,#348", extra: str = "") -> str:
    return f"""ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('SI_UNIT(.MILLI.,.METRE.) in a string; #9 = x;'),'2;1');
ENDSEC;
DATA;
#10 = PRODUCT('cube','cube','',(#8));
#345 = ( GEOMETRIC_REPRESENTATION_CONTEXT(3)
GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#349)) GLOBAL_UNIT_ASSIGNED_CONTEXT
(({ctx})) REPRESENTATION_CONTEXT('Context #1',
  '3D Context with UNIT and UNCERTAINTY') );
{units}
#347 = ( NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.) );
#348 = ( NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT() );
{extra}
ENDSEC;
END-ISO-10303-21;
"""


INCH = """#346 = ( CONVERSION_BASED_UNIT('INCH',#351) LENGTH_UNIT() NAMED_UNIT(#353) );
#351 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#352);
#352 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );"""

CASES = [
    ("inch (MILLI base unit listed after)", INCH, 25.4),
    ("millimetre", "#346 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );", 1.0),
    ("metre", "#346 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );", 1000.0),
    ("centimetre", "#346 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.CENTI.,.METRE.) );", 10.0),
    ("micrometre", "#346 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MICRO.,.METRE.) );", 1e-3),
    ("foot", INCH.replace("'INCH'", "'FOOT'").replace("25.4", "304.8"), 304.8),
    ("unnamed conversion unit (0.5 in) via its measure",
     """#346 = ( CONVERSION_BASED_UNIT('HALF_INCH',#351) LENGTH_UNIT() NAMED_UNIT(#353) );
#351 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(5.D-1),#352);
#352 = ( CONVERSION_BASED_UNIT('INCH',#354) LENGTH_UNIT() NAMED_UNIT(#353) );
#354 = LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#355);
#355 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );""", 12.7),
]


@pytest.mark.parametrize("label,units,mm", CASES, ids=[c[0] for c in CASES])
def test_parse_length_unit(label, units, mm):
    assert parse_step_length_unit(_step(units)) == pytest.approx(mm)


def test_context_lists_length_unit_last():
    # the order of the unit references in the context does not matter
    assert parse_step_length_unit(_step(INCH, ctx="#347,#348,#346")) == pytest.approx(25.4)


def test_context_wins_over_unit_instances_elsewhere():
    # a millimetre unit used by some other representation must not override the geometry context's inch
    other = "#900 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );"
    assert parse_step_length_unit(_step(INCH, extra=other)) == pytest.approx(25.4)


def test_without_context_conversion_units_come_first():
    text = _step(INCH).replace("GLOBAL_UNIT_ASSIGNED_CONTEXT", "SOME_OTHER_CONTEXT")
    assert parse_step_length_unit(text) == pytest.approx(25.4)


def test_no_unit():
    assert parse_step_length_unit("ISO-10303-21;\nDATA;\n#1 = CARTESIAN_POINT('',(0.,0.,0.));\nENDSEC;") is None


def test_corpus_files():
    assert detect_step_units(str(D02)) == "in"  # F-5: was "mm"
    assert detect_step_units(str(D03)) == "m"
    assert detect_step_units(str(A01)) == "mm"


def h(**kw) -> HealingSettings:
    return HealingSettings(**kw)


def test_resolve_scale_inch_file():
    # OCC has already converted the inch file to mm: auto and "in" change nothing, "mm" undoes the conversion
    assert resolve_scale(".step", "in", h()) == (1.0, "in")
    assert resolve_scale(".step", "in", h(source_unit="in")) == (1.0, "in")
    s, src = resolve_scale(".step", "in", h(source_unit="mm"))
    assert src == "mm" and s == pytest.approx(1 / 25.4)
    s, _ = resolve_scale(".step", "in", h(target_unit="m"))
    assert s == pytest.approx(1e-3)


def test_unit_warnings():
    assert unit_warnings(".step", "in", h()) == []
    assert unit_warnings(".step", "in", h(source_unit="in")) == []
    assert unit_warnings(".stl", None, h(source_unit="in")) == []
    w = unit_warnings(".step", "in", h(source_unit="mm"))
    assert len(w) == 1 and "undoes that in conversion" in w[0] and "0.0393701" in w[0]
    w = unit_warnings(".step", "mm", h(source_unit="in"))
    assert len(w) == 1 and "rescales the model by 25.4" in w[0]
    assert "does not recognise" in unit_warnings(".step", "other", h())[0]


def _import(path: Path, healing: dict) -> dict:
    """Topology of `path` from the real geometry worker (a separate process, like the server runs it)."""
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        job = Path(d)
        (job / "input.json").write_text(json.dumps({"source_path": str(path), "filename": path.name, "out_dir": str(job),
                                                    "healing": healing}))
        subprocess.run([sys.executable, "-m", "mesh0_mesher.worker.geometry_worker", str(job)], check=True,
                       cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=300)
        return json.loads((job / "topology.json").read_text())


@pytest.mark.parametrize("healing,edge,scale,source", [
    ({}, 101.6, 1.0, "in"),
    ({"source_unit": "in"}, 101.6, 1.0, "in"),     # F-12: was 2580.64 mm
    ({"source_unit": "mm"}, 4.0, 1 / 25.4, "in"),  # F-11: was 101.6 mm
])
def test_d02_import(healing, edge, scale, source):
    t = _import(D02, healing)
    x0, _, _, x1, _, _ = t["bbox"]
    assert t["source_units"] == source
    assert t["scale_applied"] == pytest.approx(scale)
    assert x1 - x0 == pytest.approx(edge, rel=1e-6)
    if healing.get("source_unit") == "mm":
        assert any("undoes that in conversion" in w for w in t["warnings"])
    else:
        assert not any("OpenCASCADE already converted" in w for w in t["warnings"])
