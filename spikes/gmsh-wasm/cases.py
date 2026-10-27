"""Record native traces for every spike case (one process per case, like the service).

    python cases.py              # all cases
    python cases.py vt-compound hex-linear
"""
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SAMPLES = HERE.parents[1] / "services" / "mesher" / "samples"
BRACKET, FLANGE, HOUSING = SAMPLES / "bracket.step", SAMPLES / "flange.step", SAMPLES / "housing.step"
STL = HERE / "out" / "bracket.stl"
LIN = {"element_order": 1, "fineness": 0.3}

# name: (worker, input, threads, settings)
CASES = {
    "native-geometry": ("geometry", BRACKET, 1, None),
    "native-mesh": ("mesh", BRACKET, 1, {}),
    "native-flange-1mm": ("mesh", FLANGE, 4, {"element_order": 1, "size_mode": "manual", "max_size": 1.0}),
    # inflation (settings from tests/test_pipeline.py)
    "native-prism-linear": ("mesh", BRACKET, 1, {"global_settings": LIN, "inflation_controls": [
        {"scope": "body", "entities": [{"dim": 3, "tag": 1}], "first_layer_thickness": 0.4, "growth_rate": 1.3, "num_layers": 3}]}),
    "native-prism-quadratic": ("mesh", BRACKET, 1, {"global_settings": {"element_order": 2, "fineness": 0.3}, "inflation_controls": [
        {"scope": "body", "entities": [{"dim": 3, "tag": 1}], "first_layer_thickness": 0.3, "growth_rate": 1.2, "num_layers": 2}]}),
    "native-graded-faces": ("mesh", BRACKET, 1, {"global_settings": LIN, "inflation_controls": [
        {"scope": "faces", "entities": [{"dim": 2, "tag": 1}, {"dim": 2, "tag": 2}], "first_layer_thickness": 0.2, "growth_rate": 1.2, "num_layers": 5}]}),
    # virtual topology: fillet (torus face 2) + boss cylinder (face 11) share edge 11
    "vt-compound": ("mesh", BRACKET, 1, {"global_settings": LIN, "virtual_topology": [{"dim": 2, "tags": [2, 11]}],
                                          "named_selections": [{"name": "Fillet", "entities": [{"dim": 2, "tag": 2}]}]}),
    # the same compound meshes with Delaunay; two side faces of the plate (3, 4: shared edge 12) and an edge compound
    "vt-compound-delaunay": ("mesh", BRACKET, 1, {"global_settings": {**LIN, "algorithm_3d": "delaunay"}, "virtual_topology": [{"dim": 2, "tags": [2, 11]}],
                                                   "named_selections": [{"name": "Fillet", "entities": [{"dim": 2, "tag": 2}]}]}),
    "vt-side-faces": ("mesh", BRACKET, 1, {"global_settings": LIN, "virtual_topology": [{"dim": 2, "tags": [3, 4]}, {"dim": 1, "tags": [2, 3]}]}),
    # sphere around the boss + box at a corner of the plate
    "regions": ("mesh", BRACKET, 1, {"global_settings": LIN, "refinement_regions": [
        {"shape": "sphere", "center": [60, 35, 16], "radius": 15, "element_size": 0.8},
        {"shape": "box", "center": [15, 15, 5], "size": [20, 20, 10], "element_size": 1.0, "transition_thickness": 5}]}),
    # 35 divisions on the two 70 mm edges of face 3, plus edge sizing on the boss circle
    "edge-divisions": ("mesh", BRACKET, 1, {"global_settings": LIN, "sizing_controls": [
        {"kind": "edge", "entities": [{"dim": 1, "tag": 2}, {"dim": 1, "tag": 13}], "num_divisions": 35},
        {"kind": "edge", "entities": [{"dim": 1, "tag": 11}], "element_size": 0.8}]}),
    "hex-linear": ("mesh", BRACKET, 1, {"element_type": "hexahedral", "element_order": 1, "fineness": 0.2}),
    "hex-quadratic": ("mesh", BRACKET, 1, {"element_type": "hexahedral", "element_order": 2, "fineness": 0.15}),
    "stl-geometry": ("geometry", STL, 1, None),
    "stl-mesh": ("mesh", STL, 1, LIN),
    # multi-body: conformal assembly, inflation on body 2 (its interface faces are excluded -> graded)
    "housing-geometry": ("geometry", HOUSING, 1, None),
    "housing-inflation": ("mesh", HOUSING, 1, {"global_settings": LIN, "inflation_controls": [
        {"scope": "body", "entities": [{"dim": 3, "tag": 2}], "first_layer_thickness": 0.2, "growth_rate": 1.2, "num_layers": 2}]}),
    "housing-inflation-delaunay": ("mesh", HOUSING, 1, {"global_settings": {**LIN, "algorithm_3d": "delaunay"}, "inflation_controls": [
        {"scope": "body", "entities": [{"dim": 3, "tag": 2}], "first_layer_thickness": 0.2, "growth_rate": 1.2, "num_layers": 2}]}),
}


def main() -> None:
    names = sys.argv[1:] or list(CASES)
    if any(CASES[n][1] == STL for n in names) and not STL.exists():
        STL.parent.mkdir(exist_ok=True)
        subprocess.run([sys.executable, str(HERE / "make_stl.py"), str(BRACKET), str(STL)], check=True)
    for n in names:
        worker, src, threads, settings = CASES[n]
        cmd = [sys.executable, str(HERE / "record_trace.py"), worker, str(src), str(HERE / "out" / n), str(threads)]
        if settings is not None:
            cmd.append(json.dumps(settings))
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
