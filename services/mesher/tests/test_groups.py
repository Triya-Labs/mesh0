"""Share topology per body group: per-group fragmenting, tied interfaces and *TIE in the deck (worker/groups.py)."""
import json
from pathlib import Path

from mesh0_mesher.remap import fingerprint_of, geometry_hash, remap_settings
from test_pipeline import SAMPLES, result_of, run_worker


def topology(tmp_path: Path, healing: dict, name: str = "g", sample: str = "housing") -> dict:
    run_worker("mesh0_mesher.worker.geometry_worker", tmp_path / name,
               {"source_path": str(SAMPLES / f"{sample}.step"), "filename": f"{sample}.step", "healing": healing,
                "out_dir": str(tmp_path / name / "out")})
    return json.loads((tmp_path / name / "out" / "topology.json").read_text())


def lid_and_base_groups(topo: dict) -> list[dict]:
    """Housing: the lid (top body) in one group, the base and the pin pieces in the other."""
    lid = max(topo["bodies"], key=lambda b: b["centroid"][2] if b["volume"] > 10000 else -1)["tag"]
    ref = lambda t: {"dim": 3, "tag": t, "fingerprint": fingerprint_of(topo, 3, t)}  # noqa: E731
    return [{"id": "grp_lid", "name": "Lid", "bodies": [ref(lid)], "scale": topo["scale_applied"]},
            {"id": "grp_base", "name": "Base", "bodies": [ref(b["tag"]) for b in topo["bodies"] if b["tag"] != lid], "scale": topo["scale_applied"]}]


def test_groups_keep_bodies_apart_and_report_one_tie(tmp_path):
    shared = topology(tmp_path, {})
    groups = lid_and_base_groups(shared)
    topo = topology(tmp_path, {"body_groups": groups}, "g2")
    assert topo["stats"]["bodies"] == 4
    tied = [i for i in topo["interfaces"] if i.get("tied")]
    assert len(tied) == 1
    t = tied[0]
    assert t["kind"] == "contact" and abs(t["area"] - 2200) < 1e-6
    assert len(t["faces_a"]) == 1 and len(t["faces_b"]) == 1 and t["faces_a"] != t["faces_b"]
    # the lid's face is its own; the base and the pin pieces still share faces among themselves
    face = {f["tag"]: f for f in topo["faces"]}
    assert all(len(face[f]["body_tags"]) == 1 for f in t["faces_a"] + t["faces_b"])
    assert sum(1 for f in topo["faces"] if len(f["body_tags"]) == 2) == 2
    assert sum(1 for f in shared["faces"] if len(f["body_tags"]) == 2) == 3
    # contacts within a group are still shared-face contacts
    assert sum(1 for i in topo["interfaces"] if i["kind"] == "contact" and not i.get("tied")) == 2


def test_mesh_has_separate_nodes_on_the_tied_face_and_one_tie(tmp_path):
    shared = topology(tmp_path, {})
    groups = lid_and_base_groups(shared)
    names = {str(b["tag"]): b["name"] for b in shared["bodies"]}
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / "m",
                    {"source_path": str(SAMPLES / "housing.step"), "filename": "housing.step",
                     "settings": {"healing": {"body_groups": groups}, "global_settings": {"threads": 1}},
                     "out_dir": str(tmp_path / "m" / "out"), "mode": "mesh", "body_names": names, "mesh_name": "t"})
    assert result_of(ev)["summary"]["num_elements"] > 0
    deck = (tmp_path / "m" / "out" / "mesh.inp").read_text()
    assert deck.count("*TIE,") == 1
    assert "*TIE, NAME=TIE1\nTIE1_SLAVE, TIE1_MASTER\n" in deck

    def surface_nodes(name: str) -> set[int]:
        rows = deck.split(f"*SURFACE, NAME={name}, TYPE=ELEMENT\n")[1].split("*")[0].strip().splitlines()
        elems = {int(r.split(",")[0]) for r in rows}
        nodes: set[int] = set()
        for block in deck.split("*ELEMENT, TYPE=")[1:]:
            for line in block.split("\n*")[0].splitlines()[1:]:
                ids = [int(v) for v in line.replace(",", " ").split()]
                if ids and ids[0] in elems:
                    nodes.update(ids[1:])
        return nodes
    slave, master = surface_nodes("TIE1_SLAVE"), surface_nodes("TIE1_MASTER")
    assert slave and master
    # the two bodies have their own nodes on the tied face: no node belongs to both sides
    coords = {}
    for line in deck.split("*NODE, NSET=NALL\n")[1].split("*")[0].strip().splitlines():
        i, x, y, z = line.split(",")
        coords[int(i)] = (float(x), float(y), float(z))
    on_face = lambda ns: {n for n in ns if abs(coords[n][2] - 12) < 1e-9}  # noqa: E731
    assert on_face(slave) and on_face(master) and not (on_face(slave) & on_face(master))


def test_default_stays_all_bodies_share(tmp_path):
    plain = topology(tmp_path, {})
    empty = topology(tmp_path, {"body_groups": [{"id": "grp_x", "name": "Empty", "bodies": []}]}, "g2")
    assert [f["body_tags"] for f in plain["faces"]] == [f["body_tags"] for f in empty["faces"]]
    assert not any(i.get("tied") for i in empty["interfaces"])
    assert geometry_hash(b"x", {"conformal_assembly": True}) == geometry_hash(b"x", {"conformal_assembly": True, "body_groups": []})


def test_groups_follow_the_bodies_after_a_reheal(tmp_path):
    shared = topology(tmp_path, {})
    groups = lid_and_base_groups(shared)
    healing = {"body_groups": groups}
    topo = topology(tmp_path, healing, "g2")
    settings, report = remap_settings({"healing": healing}, shared, topo)
    for g in settings["healing"]["body_groups"]:
        assert not g["outdated"]
        assert all(r["tag"] in {b["tag"] for b in topo["bodies"]} for r in g["bodies"])
    # the remapped groups reproduce the same geometry
    again = topology(tmp_path, settings["healing"], "g3")
    assert [i for i in again["interfaces"] if i.get("tied")] == [i for i in topo["interfaces"] if i.get("tied")]
    assert geometry_hash(b"x", healing) != geometry_hash(b"x", {})


def test_sanitised_names_are_reported(tmp_path):
    ev = run_worker("mesh0_mesher.worker.mesh_worker", tmp_path / "m",
                    {"source_path": str(SAMPLES / "bracket.step"), "filename": "bracket.step",
                     "settings": {"global_settings": {"threads": 1, "element_order": 1},
                                  "named_selections": [{"name": "Bolt Ø8 / top", "entities": [{"dim": 2, "tag": 1}]},
                                                       {"name": "Fixed face", "entities": [{"dim": 2, "tag": 2}]}]},
                     "out_dir": str(tmp_path / "m" / "out"), "mode": "mesh", "body_names": {"1": "Bracket #2"}, "mesh_name": "t"})
    warnings = result_of(ev)["summary"]["warnings"]
    w = [x for x in warnings if x.startswith("Names changed for CalculiX")]
    assert len(w) == 1
    assert "'Bracket #2' -> BODY_BRACKET_2" in w[0] and "'Bolt Ø8 / top' -> BOLT_8_TOP" in w[0]
    assert "Fixed face" not in w[0]  # spaces alone are not worth a warning
