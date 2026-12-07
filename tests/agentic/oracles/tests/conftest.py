"""Fixtures for the oracle unit tests: hand-written decks and real decks from the service's own workers."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import service  # noqa: E402

SERVICE_OK = service.available()
needs_service = pytest.mark.skipif(not SERVICE_OK, reason="python3 with gmsh / numpy / pydantic is not available")


def run_oracle(name: str, args: dict) -> tuple[dict, int]:
    """Run an oracle exactly as the suites do: python3 -m tests.agentic.oracles.<name>, JSON on stdin / stdout."""
    p = subprocess.run([sys.executable, "-m", f"tests.agentic.oracles.{name}"], input=json.dumps(args), capture_output=True,
                       text=True, cwd=ROOT, timeout=600)
    assert p.stdout.strip(), p.stderr[-2000:]
    out = json.loads(p.stdout.strip().splitlines()[-1])
    return out, p.returncode


def checks(out: dict) -> dict[str, dict]:
    return {c["name"]: c for c in out["checks"]}


@pytest.fixture(scope="session")
def work(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("oracles")


@pytest.fixture(scope="session")
def bracket_tet10(work):
    if not SERVICE_OK:
        pytest.skip("service workers unavailable")
    summary, out = service.mesh(work / "bracket_tet10", "bracket", {"global_settings": {"element_order": 2, "fineness": 0.3}})
    return summary, out


@pytest.fixture(scope="session")
def bracket_hex8(work):
    if not SERVICE_OK:
        pytest.skip("service workers unavailable")
    summary, out = service.mesh(work / "bracket_hex8", "bracket",
                                {"global_settings": {"element_type": "hexahedral", "hex_method": "subdivision", "element_order": 1, "fineness": 0.1}})
    return summary, out


@pytest.fixture(scope="session")
def bracket_topology(work):
    if not SERVICE_OK:
        pytest.skip("service workers unavailable")
    return service.topology(work / "bracket_topo", "bracket")


@pytest.fixture(scope="session")
def housing_tied(work):
    """Housing with the lid in its own share-topology group: one *TIE, separate nodes on the tied face."""
    if not SERVICE_OK:
        pytest.skip("service workers unavailable")
    sys.path.insert(0, str(service.MESHER))
    from mesh0_mesher.remap import fingerprint_of  # read-only use of the service's fingerprint to build body refs

    topo, _ = service.topology(work / "housing_topo", "housing")
    lid = max(topo["bodies"], key=lambda b: b["centroid"][2] if b["volume"] > 10000 else -1)["tag"]
    ref = lambda t: {"dim": 3, "tag": t, "fingerprint": fingerprint_of(topo, 3, t)}  # noqa: E731
    groups = [{"id": "grp_lid", "name": "Lid", "bodies": [ref(lid)], "scale": topo["scale_applied"]},
              {"id": "grp_base", "name": "Base", "bodies": [ref(b["tag"]) for b in topo["bodies"] if b["tag"] != lid], "scale": topo["scale_applied"]}]
    names = {str(b["tag"]): b["name"] for b in topo["bodies"]}
    summary, out = service.mesh(work / "housing_tied", "housing", {"healing": {"body_groups": groups}, "global_settings": {"element_order": 2}}, names)
    return summary, out, topo
