"""PR-14 (F-14, F-15): duplicate removal (occ.removeAllDuplicates, which fragments every body against every other) runs
only with healing and conformal assembly on. Corpus parts: C01 (two stacked cubes touching on a 50 x 50 face),
D04 (open box written as five unshared faces)."""
import json
from pathlib import Path

from test_pipeline import run_worker

CORPUS = Path(__file__).resolve().parents[3] / "tests" / "corpus"
C01 = CORPUS / "C" / "C01_stack_touching.step"
D04 = CORPUS / "D" / "D04_open_shell_box.step"


def topology(tmp_path: Path, path: Path, healing: dict, name: str) -> dict:
    run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / name,
               {"source_path": str(path), "filename": path.name, "healing": healing, "out_dir": str(tmp_path / name / "out")})
    return json.loads((tmp_path / name / "out" / "topology.json").read_text())


def shared_faces(topo: dict) -> int:
    """Faces that bound more than one body."""
    seen: dict[int, int] = {}
    for b in topo["bodies"]:
        for f in b["face_tags"]:
            seen[f] = seen.get(f, 0) + 1
    return sum(1 for n in seen.values() if n > 1)


def counts(topo: dict) -> tuple[int, int, int, int]:
    s = topo["stats"]
    return s["bodies"], s["faces"], s["edges"], s["vertices"]


def test_c01_conformal_off_shares_no_face(tmp_path):
    topo = topology(tmp_path, C01, {"conformal_assembly": False}, "off")
    assert counts(topo)[:2] == (2, 12)
    assert shared_faces(topo) == 0
    assert not topo["stats"]["fragmented"]


def test_c01_conformal_off_without_dedupe_matches_conformal_off(tmp_path):
    a = topology(tmp_path, C01, {"conformal_assembly": False}, "a")
    b = topology(tmp_path, C01, {"conformal_assembly": False, "remove_duplicates": False}, "b")
    assert counts(a) == counts(b)


def test_c01_default_still_shares_the_contact_face(tmp_path):
    topo = topology(tmp_path, C01, {}, "on")
    assert counts(topo)[:2] == (2, 11)
    assert shared_faces(topo) == 1
    assert topo["stats"]["fragmented"]


def test_d04_healing_off_keeps_the_faces_as_written(tmp_path):
    topo = topology(tmp_path, D04, {"enabled": False}, "off")
    assert counts(topo) == (0, 5, 20, 20)


def test_d04_healing_on_still_merges(tmp_path):
    # healing on (default): duplicate removal still merges the coincident edges and vertices
    topo = topology(tmp_path, D04, {}, "on")
    _, faces, edges, vertices = counts(topo)
    assert faces == 5 and edges < 20 and vertices < 20
