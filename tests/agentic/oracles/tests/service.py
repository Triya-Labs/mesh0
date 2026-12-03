"""Run the native mesher workers of services/mesher (read-only use) to produce real decks for the oracle tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
MESHER = ROOT / "services" / "mesher"
SAMPLES = MESHER / "samples"


def available() -> bool:
    r = subprocess.run([sys.executable, "-c", "import gmsh, numpy, pydantic"], cwd=MESHER, capture_output=True)
    return r.returncode == 0


def run_worker(module: str, job_dir: Path, payload: dict, timeout: float = 300) -> dict:
    job_dir.mkdir(parents=True, exist_ok=True)
    out = job_dir / "out"
    (job_dir / "input.json").write_text(json.dumps({**payload, "out_dir": str(out)}))
    env = {**os.environ, "PYTHONPATH": str(MESHER)}
    r = subprocess.run([sys.executable, "-m", f"mesh0_mesher.worker.{module}", str(job_dir)], cwd=MESHER, env=env,
                       capture_output=True, text=True, timeout=timeout)
    events = [json.loads(line.replace("NaN", "null")) for line in r.stdout.splitlines() if line.startswith("{")]
    if r.returncode != 0:
        raise RuntimeError(f"{module} failed: {[e for e in events if e.get('event') == 'error']}\n{r.stderr[-2000:]}")
    res = next(e for e in events if e.get("event") == "result")
    return {"result": res, "out": out}


def _source(sample: str | Path) -> Path:
    p = Path(sample)
    return p if p.suffix else SAMPLES / f"{sample}.step"


def topology(job_dir: Path, sample: str | Path, healing: dict | None = None) -> tuple[dict, Path]:
    src = _source(sample)
    r = run_worker("geometry_worker", job_dir, {"source_path": str(src), "filename": src.name, "healing": healing or {}})
    return json.loads((r["out"] / "topology.json").read_text()), r["out"]


def mesh(job_dir: Path, sample: str | Path, settings: dict, body_names: dict | None = None) -> tuple[dict, Path]:
    settings = {**settings, "global_settings": {"threads": 1, **settings.get("global_settings", {})}}
    src = _source(sample)
    r = run_worker("mesh_worker", job_dir, {"source_path": str(src), "filename": src.name,
                                            "settings": settings, "mode": "mesh", "body_names": body_names or {"1": "Main"},
                                            "mesh_name": "oracle"})
    return r["result"]["summary"], r["out"]


def box_step(path: Path, dx: float, dy: float, dz: float) -> Path:
    """A plain box STEP written with gmsh's OpenCASCADE kernel (the oracle tests do not depend on the corpus)."""
    code = (f"import gmsh; gmsh.initialize(); gmsh.option.setNumber('General.Terminal', 0); gmsh.model.add('b');"
            f"gmsh.model.occ.addBox(0, 0, 0, {dx}, {dy}, {dz}); gmsh.model.occ.synchronize(); gmsh.write(r'{path}'); gmsh.finalize()")
    subprocess.run([sys.executable, "-c", code], check=True, capture_output=True)
    return path
