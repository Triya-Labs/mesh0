"""M0B: a tiny self-describing binary container for geometry tessellations and FE meshes.

Layout (little endian):
    magic   4 bytes  b"M0B1"
    hlen    uint32   byte length of the JSON header (padded to a multiple of 4)
    header  JSON (utf-8) = {"meta": {...}, "buffers": [{name, dtype, shape, byteOffset, byteLength}]}
    data    buffers, each starting at a 4-byte aligned offset relative to the start of `data`

The TypeScript twin lives in apps/web/src/lib/m0b.ts.
"""
from __future__ import annotations

import json
from typing import Any

import numpy as np

MAGIC = b"M0B1"
_DTYPES = {
    np.dtype("float32"): "f32",
    np.dtype("uint32"): "u32",
    np.dtype("int32"): "i32",
    np.dtype("uint16"): "u16",
    np.dtype("uint8"): "u8",
}


def _pad4(n: int) -> int:
    return (n + 3) & ~3


def pack(buffers: dict[str, np.ndarray], meta: dict[str, Any]) -> bytes:
    descs = []
    chunks = []
    offset = 0
    for name, arr in buffers.items():
        arr = np.ascontiguousarray(arr)
        if arr.dtype not in _DTYPES:
            raise TypeError(f"unsupported dtype {arr.dtype} for buffer {name}")
        raw = arr.tobytes()
        descs.append({
            "name": name,
            "dtype": _DTYPES[arr.dtype],
            "shape": list(arr.shape),
            "byteOffset": offset,
            "byteLength": len(raw),
        })
        pad = _pad4(len(raw)) - len(raw)
        chunks.append(raw)
        if pad:
            chunks.append(b"\0" * pad)
        offset += _pad4(len(raw))
    header = json.dumps({"meta": meta, "buffers": descs}, separators=(",", ":")).encode("utf-8")
    hpad = _pad4(len(header)) - len(header)
    header += b" " * hpad
    out = bytearray()
    out += MAGIC
    out += np.uint32(len(header)).tobytes()
    out += header
    for c in chunks:
        out += c
    return bytes(out)


def unpack(blob: bytes) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    assert blob[:4] == MAGIC, "not an M0B blob"
    hlen = int(np.frombuffer(blob[4:8], dtype=np.uint32)[0])
    header = json.loads(blob[8 : 8 + hlen].decode("utf-8"))
    base = 8 + hlen
    inv = {v: k for k, v in _DTYPES.items()}
    buffers = {}
    for d in header["buffers"]:
        start = base + d["byteOffset"]
        arr = np.frombuffer(blob[start : start + d["byteLength"]], dtype=inv[d["dtype"]])
        buffers[d["name"]] = arr.reshape(d["shape"])
    return buffers, header["meta"]
