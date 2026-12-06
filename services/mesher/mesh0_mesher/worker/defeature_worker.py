"""Worker process that lists the features a defeature step would remove, without removing them (the preview of the
Defeature panel). Loads the OCP kernel, so it never runs in the service process.

job_dir/input.json: {"source_path": str, "scale": float, "limits": {"holes" | "fillets" | "chamfers" | "text": size or
null (automatic)}, "small_feature_fraction": float}
Emits one result event: {"preview": {"features": [{"id", "kind", "size", "size_label", "body", "bbox", "centroid",
"area", "volume_estimate", "detail", "faces": [{"fingerprint", "adjacency"}]}], "counts", "limits" (resolved, model
units), "auto_size", "diagonal", "volume", "faces", "seconds"}}.
"""
from __future__ import annotations

import json
import math
import sys
import traceback
from pathlib import Path
from typing import Any

from . import ipc


def preview(source_path: str, scale: float, limits: dict[str, float | None], small_feature_fraction: float) -> dict[str, Any]:
    from ..geometry_kernel import defeature, features, shapes, signature

    shape = shapes.scaled(shapes.read_cad(source_path), scale)
    box = shapes.bbox(shape)
    diag = math.dist(box[:3], box[3:]) or 1.0
    auto = features.auto_limit(diag, small_feature_fraction)
    resolved = {k: (float(v) if v else auto) for k, v in limits.items()}
    rec = features.recognize(shape, resolved)
    wanted = sorted({k for f in rec["features"] for k in f["faces"]})
    sigs = {g["index"]: g for g in signature.face_signatures(shape, wanted)} if wanted else {}
    faces = shapes.subshapes(shape, "face")
    out = []
    for f in rec["features"]:
        out.append({**{k: f[k] for k in ("id", "kind", "size", "size_label", "body", "bbox", "centroid", "area", "volume_estimate", "detail")},
                    "faces": [{"fingerprint": defeature.fingerprint("face", faces[k - 1]), "adjacency": sigs[k]["adjacency"]} for k in f["faces"]]})
    return {"features": out, "counts": rec["counts"], "limits": resolved, "auto_size": auto, "diagonal": diag,
            "automatic": sorted(k for k, v in limits.items() if not v),
            "volume": shapes.mass_properties(shape, 3)["mass"], "faces": rec["faces"], "seconds": rec["seconds"]}


def main(job_dir: str) -> None:
    try:
        inp = json.loads(Path(job_dir, "input.json").read_text())
        ipc.result(preview=preview(inp["source_path"], float(inp.get("scale") or 1.0), inp.get("limits") or {},
                                   float(inp.get("small_feature_fraction") or 0.004)))
    except Exception as e:
        ipc.error(f"{type(e).__name__}: {e}", traceback=traceback.format_exc())
        sys.exit(2)


if __name__ == "__main__":
    main(sys.argv[1])
