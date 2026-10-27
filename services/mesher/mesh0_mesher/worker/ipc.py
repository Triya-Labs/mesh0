"""Worker -> service messaging: JSON lines on stdout."""
from __future__ import annotations

import json
import sys
import time


def emit(event: str, **payload) -> None:
    payload["event"] = event
    payload.setdefault("t", time.time())
    sys.stdout.write(json.dumps(payload, default=_default) + "\n")
    sys.stdout.flush()


def _default(o):
    try:
        import numpy as np

        if isinstance(o, (np.integer,)):
            return int(o)
        if isinstance(o, (np.floating,)):
            return float(o)
        if isinstance(o, np.ndarray):
            return o.tolist()
    except Exception:
        pass
    return str(o)


def progress(value: float, phase: str, message: str = "") -> None:
    emit("progress", progress=round(max(0.0, min(100.0, value)), 1), phase=phase, message=message)


def log(text: str, level: str = "info") -> None:
    emit("log", level=level, text=text)


def result(**payload) -> None:
    emit("result", **payload)


def error(message: str, **payload) -> None:
    emit("error", error=message, **payload)
