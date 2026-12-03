"""PR-02 (F-13, F-14 area, F-10): ties between coplanar faces, contact area of unfragmented contacts, line contacts.

Corpus parts: C04 (two blocks resting inside the larger top face of a base), C01 (two stacked cubes, 2500 mm² contact),
F02 (two cubes touching along one 50 mm edge)."""
import json
from pathlib import Path

from mesh0_mesher.remap import fingerprint_of
from test_pipeline import result_of, run_worker

CORPUS = Path(__file__).resolve().parents[3] / "tests" / "corpus"


def topology(tmp_path: Path, path: Path, healing: dict, name: str) -> dict:
    run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / name,
               {"source_path": str(path), "filename": path.name, "healing": healing, "out_dir": str(tmp_path / name / "out")})
    return json.loads((tmp_path / name / "out" / "topology.json").read_text())


def base_vs_blocks(topo: dict) -> list[dict]:
    """C04: the base (largest body) in one group, both blocks in another."""
    base = max(topo["bodies"], key=lambda b: b["volume"])["tag"]
    ref = lambda t: {"dim": 3, "tag": t, "fingerprint": fingerprint_of(topo, 3, t)}  # noqa: E731
    return [{"id": "grp_base", "name": "Base", "bodies": [ref(base)], "scale": topo["scale_applied"]},
            {"id": "grp_blocks", "name": "Blocks", "bodies": [ref(b["tag"]) for b in topo["bodies"] if b["tag"] != base],
             "scale": topo["scale_applied"]}]


C04 = CORPUS / "C" / "C04_groups_tie_3body.step"


def test_c04_blocks_inside_a_coplanar_face_are_tied(tmp_path):
    plain = topology(tmp_path, C04, {}, "plain")
    topo = topology(tmp_path, C04, {"body_groups": base_vs_blocks(plain)}, "groups")
    tied = [i for i in topo["interfaces"] if i.get("tied")]
    assert len(tied) == 2
    assert all(abs(t["area"] - 400.0) < 1e-6 for t in tied)
    assert all(len(t["faces_a"]) == 1 and len(t["faces_b"]) == 1 for t in tied)
    assert sum(len(i["face_tags"]) for i in topo["interfaces"] if i["kind"] == "contact" and not i.get("tied")) == 0
    # nothing else changed: same bodies, and the checks left no stray entities
    assert topo["stats"]["bodies"] == 3


def test_c04_deck_has_two_ties_with_surfaces(tmp_path):
    plain = topology(tmp_path, C04, {}, "plain")
    names = {str(b["tag"]): b["name"] for b in plain["bodies"]}
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / "m",
                    {"source_path": str(C04), "filename": C04.name,
                     "settings": {"healing": {"body_groups": base_vs_blocks(plain)}, "global_settings": {"threads": 1}},
                     "out_dir": str(tmp_path / "m" / "out"), "mode": "mesh", "body_names": names, "mesh_name": "c04"})
    assert result_of(ev)["summary"]["num_elements"] > 0
    deck = (tmp_path / "m" / "out" / "mesh.inp").read_text()
    assert deck.count("*TIE,") == 2
    for k in (1, 2):
        for side in ("SLAVE", "MASTER"):
            rows = deck.split(f"*SURFACE, NAME=TIE{k}_{side}, TYPE=ELEMENT\n")[1].split("*")[0].strip().splitlines()
            assert rows, f"TIE{k}_{side} is empty"


def test_c01_conformal_off_reports_contact_area(tmp_path):
    topo = topology(tmp_path, CORPUS / "C" / "C01_stack_touching.step", {"conformal_assembly": False}, "off")
    contacts = [i for i in topo["interfaces"] if i["kind"] == "contact"]
    assert len(contacts) == 1
    assert abs(contacts[0]["area"] - 2500.0) < 1e-6


def test_c01_conformal_on_keeps_one_shared_face(tmp_path):
    topo = topology(tmp_path, CORPUS / "C" / "C01_stack_touching.step", {}, "on")
    contacts = [i for i in topo["interfaces"] if i["kind"] == "contact"]
    assert len(contacts) == 1 and len(contacts[0]["face_tags"]) == 1
    assert abs(contacts[0]["area"] - 2500.0) < 1e-6
    assert not any("Line contact" in w for w in topo["warnings"])


def test_f02_edge_contact_is_one_line_contact_warning(tmp_path):
    for name, healing in (("on", {}), ("off", {"conformal_assembly": False})):
        topo = topology(tmp_path, CORPUS / "F" / "F02_edge_contact_nonmanifold.step", healing, name)
        assert topo["interfaces"] == [], name
        lines = [w for w in topo["warnings"] if w.startswith("Line contact (non-manifold edge)")]
        assert len(lines) == 1, (name, topo["warnings"])
        assert "(50 long)" in lines[0]
