"""A strict reader for the CalculiX / Abaqus model-data subset that mesh0 writes (and the keywords appended by
ccx_check). Problems are collected in `Deck.errors` with line numbers instead of raising, so the validator can report
them as failed checks."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .common import ELEMENTS

NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]*$")
MODEL_KEYWORDS = {"HEADING", "NODE", "ELEMENT", "ELSET", "NSET", "SURFACE", "TIE", "MATERIAL", "ELASTIC", "DENSITY",
                  "SOLID SECTION", "SHELL SECTION", "BOUNDARY", "STEP", "STATIC", "CLOAD", "DLOAD", "NODE PRINT", "EL PRINT",
                  "NODE FILE", "EL FILE", "END STEP", "INCLUDE", "EQUATION", "CONTACT PAIR", "SURFACE INTERACTION",
                  "AMPLITUDE", "ORIENTATION", "FREQUENCY", "BUCKLE", "CONTACT PRINT", "SPRING", "MASS", "BEAM SECTION",
                  "NODAL THICKNESS"}


@dataclass
class Keyword:
    name: str
    params: dict[str, str]
    line: int
    data: list[tuple[int, list[str]]] = field(default_factory=list)  # (line number, tokens)


@dataclass
class ElementBlock:
    type: str
    elset: str | None
    line: int
    ids: np.ndarray
    conn: np.ndarray  # (E, n) node ids


@dataclass
class Deck:
    path: str
    keywords: list[Keyword]
    node_ids: np.ndarray
    coords: np.ndarray
    blocks: list[ElementBlock]
    elsets: dict[str, np.ndarray]
    nsets: dict[str, np.ndarray]
    surfaces: dict[str, dict[str, Any]]          # name -> {type, line, faces: [(eid, k)] or nodes}
    ties: list[dict[str, Any]]                   # {name, slave, master, line, params}
    errors: list[dict[str, Any]]                 # {line, message}
    long_lines: list[int]
    set_lines: dict[str, int] = field(default_factory=dict)

    # --- lookups -------------------------------------------------------------------------------------------------
    def node_index(self) -> dict[int, int]:
        return {int(n): i for i, n in enumerate(self.node_ids)}

    def element_ids(self) -> np.ndarray:
        return np.concatenate([b.ids for b in self.blocks]) if self.blocks else np.zeros(0, dtype=np.int64)

    def element_lookup(self) -> dict[int, tuple[int, int]]:
        """element id -> (block index, row)."""
        out: dict[int, tuple[int, int]] = {}
        for bi, b in enumerate(self.blocks):
            for r, e in enumerate(b.ids.tolist()):
                out.setdefault(e, (bi, r))
        return out


def _split(line: str) -> list[str]:
    return [t.strip() for t in line.split(",")]


def _params(tokens: list[str]) -> dict[str, str]:
    out = {}
    for t in tokens:
        if not t:
            continue
        if "=" in t:
            k, v = t.split("=", 1)
            out[k.strip().upper()] = v.strip()
        else:
            out[t.strip().upper()] = ""
    return out


def read_keywords(text: str) -> tuple[list[Keyword], list[dict[str, Any]], list[int]]:
    kws: list[Keyword] = []
    errors: list[dict[str, Any]] = []
    long_lines: list[int] = []
    pending: list[str] | None = None  # continuation of a data line ending with ','
    pending_line = 0
    for ln, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip("\r\n")
        if len(line) > 132:
            long_lines.append(ln)
        s = line.strip()
        if not s or s.startswith("**"):
            continue
        if s.startswith("*"):
            if pending is not None:
                errors.append({"line": pending_line, "message": "data line ends with ',' but the next line is a keyword"})
                kws[-1].data.append((pending_line, [t for t in pending if t]))
                pending = None
            tok = _split(s[1:])
            name = re.sub(r"\s+", " ", tok[0]).upper()
            if name not in MODEL_KEYWORDS:
                errors.append({"line": ln, "message": f"unknown keyword *{tok[0]}"})
            kws.append(Keyword(name, _params(tok[1:]), ln))
            continue
        if not kws:
            errors.append({"line": ln, "message": "data line before the first keyword"})
            continue
        tok = _split(s)
        if pending is not None:
            tok = pending + tok
            ln_used = pending_line
        else:
            ln_used = ln
        # NODE / ELEMENT lines continue when they end with a comma (CalculiX reads 16 entries per line)
        if s.endswith(",") and kws[-1].name in ("ELEMENT",):
            pending, pending_line = tok[:-1] if tok and tok[-1] == "" else tok, ln_used
            continue
        pending = None
        kws[-1].data.append((ln_used, [t for t in tok if t != ""]))
    if pending is not None:
        kws[-1].data.append((pending_line, [t for t in pending if t]))
    return kws, errors, long_lines


def _ints(tokens: list[str]) -> list[int] | None:
    try:
        return [int(t) for t in tokens]
    except ValueError:
        return None


def parse(path: str | Path) -> Deck:
    text = Path(path).read_text(errors="replace")
    kws, errors, long_lines = read_keywords(text)
    node_ids: list[int] = []
    coords: list[list[float]] = []
    blocks: list[ElementBlock] = []
    elsets: dict[str, list[int]] = {}
    nsets: dict[str, list[int]] = {}
    surfaces: dict[str, dict[str, Any]] = {}
    ties: list[dict[str, Any]] = []
    set_lines: dict[str, int] = {}

    def err(line: int, msg: str) -> None:
        errors.append({"line": line, "message": msg})

    def set_name(kw: Keyword, key: str) -> str | None:
        v = kw.params.get(key)
        if v is None:
            return None
        if not NAME_RE.match(v) or len(v) > 80:
            err(kw.line, f"invalid {key} name '{v}' (letter first, then letters, digits, _ or -, at most 80 characters)")
        return v.upper()

    for kw in kws:
        if kw.name == "NODE":
            ns = set_name(kw, "NSET")
            ids_here = []
            for ln, tok in kw.data:
                if len(tok) < 2 or len(tok) > 4:
                    err(ln, f"*NODE line needs id and 1 to 3 coordinates, got {len(tok)} entries")
                    continue
                try:
                    nid = int(tok[0])
                    xyz = [float(t) for t in tok[1:]] + [0.0] * (4 - len(tok))
                except ValueError:
                    err(ln, "non-numeric *NODE entry")
                    continue
                node_ids.append(nid)
                coords.append(xyz)
                ids_here.append(nid)
            if ns:
                nsets.setdefault(ns, []).extend(ids_here)
                set_lines.setdefault("NSET:" + ns, kw.line)
        elif kw.name == "ELEMENT":
            etype = kw.params.get("TYPE", "").upper()
            if etype not in ELEMENTS:
                err(kw.line, f"unknown element type '{etype}'")
                continue
            n = ELEMENTS[etype][1]
            es = set_name(kw, "ELSET")
            ids, conn = [], []
            for ln, tok in kw.data:
                vals = _ints(tok)
                if vals is None:
                    err(ln, "non-integer *ELEMENT entry")
                    continue
                if len(vals) != n + 1:
                    err(ln, f"{etype} needs {n} nodes, got {len(vals) - 1}")
                    continue
                ids.append(vals[0])
                conn.append(vals[1:])
            blk = ElementBlock(etype, es, kw.line, np.asarray(ids, dtype=np.int64), np.asarray(conn, dtype=np.int64).reshape(-1, n))
            blocks.append(blk)
            if es:
                elsets.setdefault(es, []).extend(ids)
                set_lines.setdefault("ELSET:" + es, kw.line)
        elif kw.name in ("ELSET", "NSET"):
            key = kw.name
            name = set_name(kw, key)
            if not name:
                err(kw.line, f"*{key} without {key}=")
                continue
            target = elsets if key == "ELSET" else nsets
            lst = target.setdefault(name, [])
            set_lines.setdefault(f"{key}:{name}", kw.line)
            gen = "GENERATE" in kw.params
            for ln, tok in kw.data:
                if gen:
                    vals = _ints(tok)
                    if vals is None or len(vals) not in (2, 3):
                        err(ln, "GENERATE line needs start, end[, step]")
                        continue
                    a, b, st = vals[0], vals[1], (vals[2] if len(vals) == 3 else 1)
                    if st <= 0 or b < a:
                        err(ln, "GENERATE range is empty or has a non-positive step")
                        continue
                    lst.extend(range(a, b + 1, st))
                    continue
                for t in tok:
                    try:
                        lst.append(int(t))
                    except ValueError:
                        ref = t.upper()
                        if ref in target:
                            lst.extend(target[ref])
                        else:
                            err(ln, f"*{key} {name} refers to unknown set or bad id '{t}'")
        elif kw.name == "SURFACE":
            name = set_name(kw, "NAME")
            if not name:
                err(kw.line, "*SURFACE without NAME=")
                continue
            stype = kw.params.get("TYPE", "ELEMENT").upper()
            faces: list[tuple[int, int]] = []
            elset_refs: list[tuple[str, int]] = []
            for ln, tok in kw.data:
                if stype == "ELEMENT":
                    if len(tok) != 2:
                        err(ln, "*SURFACE, TYPE=ELEMENT line needs 'element or elset, Sn'")
                        continue
                    m = re.fullmatch(r"S(\d)", tok[1].upper())
                    if not m:
                        err(ln, f"bad face label '{tok[1]}'")
                        continue
                    try:
                        faces.append((int(tok[0]), int(m.group(1))))
                    except ValueError:
                        elset_refs.append((tok[0].upper(), int(m.group(1))))
                else:
                    for t in tok:
                        if t:
                            elset_refs.append((t.upper(), 0))
            surfaces[name] = {"type": stype, "line": kw.line, "faces": faces, "set_refs": elset_refs}
        elif kw.name == "TIE":
            name = kw.params.get("NAME")
            if not name:
                err(kw.line, "*TIE without NAME=")
            if len(kw.data) != 1 or len(kw.data[0][1]) != 2:
                err(kw.line, "*TIE needs exactly one data line 'slave, master'")
                continue
            s, m = kw.data[0][1]
            ties.append({"name": (name or "").upper(), "slave": s.upper(), "master": m.upper(), "line": kw.line, "params": kw.params})
        elif kw.name == "HEADING":
            pass
    # resolve element-set references inside element-based surfaces
    for name, s in surfaces.items():
        for ref, k in s["set_refs"]:
            if s["type"] == "ELEMENT" and ref in elsets:
                s["faces"].extend((e, k) for e in elsets[ref])
            elif s["type"] == "NODE" and ref in nsets:
                pass
            else:
                errors.append({"line": s["line"], "message": f"*SURFACE {name} refers to unknown set '{ref}'"})
    return Deck(
        path=str(path), keywords=kws,
        node_ids=np.asarray(node_ids, dtype=np.int64),
        coords=np.asarray(coords, dtype=np.float64).reshape(-1, 3),
        blocks=blocks,
        elsets={k: np.asarray(v, dtype=np.int64) for k, v in elsets.items()},
        nsets={k: np.asarray(v, dtype=np.int64) for k, v in nsets.items()},
        surfaces=surfaces, ties=ties, errors=errors, long_lines=long_lines, set_lines=set_lines,
    )


SHELL_TYPES = ("S3", "S6", "S4", "S4R", "S8", "S8R")


def shell_sections(d: Deck) -> list[dict[str, Any]]:
    """The *SHELL SECTION cards of the deck: [{"elset", "material", "nodal", "thickness", "line"}]. `nodal` is the
    NODAL THICKNESS parameter: the thickness of the card is then only the default of nodes with no entry."""
    out = []
    for k in d.keywords:
        if k.name == "SHELL SECTION":
            t = None
            if k.data and k.data[0][1]:
                try:
                    t = float(k.data[0][1][0])
                except ValueError:
                    t = None
            out.append({"elset": (k.params.get("ELSET") or "").upper(), "material": k.params.get("MATERIAL"),
                        "nodal": "NODAL THICKNESS" in k.params, "thickness": t, "line": k.line})
    return out


def nodal_thickness(d: Deck) -> dict[int, float]:
    """{node id: thickness} of the *NODAL THICKNESS cards (a line that does not read as `node, thickness` is nan)."""
    out: dict[int, float] = {}
    for k in d.keywords:
        if k.name == "NODAL THICKNESS":
            for _, tok in k.data:
                try:
                    out[int(tok[0])] = float(tok[1])
                except (ValueError, IndexError):
                    if tok:
                        out[-len(out) - 1] = float("nan")
    return out
