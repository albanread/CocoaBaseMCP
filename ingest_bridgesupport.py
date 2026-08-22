"""Faithfully mirror Apple's BridgeSupport XML into the raw `bs_*` tables.

BridgeSupport is the richest source: named structs (with member names), typed
method/function signatures, enums, constants, cftypes, opaques. We capture every
element type and keep each element's full attribute dict as JSON, so nothing is
lost. ElementTree un-escapes `&quot;` automatically, so a stored type64 like
`{CMTime="value"q...}` already carries real quotes for the layout parser.
"""

from __future__ import annotations

import glob
import json
import os
import xml.etree.ElementTree as ET

# Top-level public frameworks. Sub/private frameworks can be added later — the
# ingest is additive and idempotent (the DB is rebuilt from scratch each run).
GLOBS = [
    "/System/Library/Frameworks/*.framework/Resources/BridgeSupport/*.bridgesupport",
]


def framework_name(path: str) -> str:
    for part in path.split("/"):
        if part.endswith(".framework"):
            return part[: -len(".framework")]
    return os.path.basename(path)


def _t64(attrib) -> str | None:
    # Prefer the 64-bit encoding; fall back to the legacy 32-bit one.
    return attrib.get("type64") or attrib.get("type")


def ingest(conn) -> tuple[int, int]:
    files = []
    for g in GLOBS:
        files += glob.glob(g)
    # The `.arm64e.` variant carries the same type encodings — skip the duplicate.
    files = sorted(f for f in files if ".arm64e." not in f)

    cur = conn.cursor()
    ok = 0
    for path in files:
        fw = framework_name(path)
        try:
            _ingest_file(cur, fw, path)
            ok += 1
        except Exception as e:  # noqa: BLE001 - one bad file shouldn't sink the build
            print(f"  ! {fw}: {e}")
    conn.commit()
    return ok, len(files)


def _ingest_file(cur, fw: str, path: str) -> None:
    root = ET.parse(path).getroot()  # <signatures>
    for el in root:  # direct children only — no double-processing of nested nodes
        tag, a = el.tag, el.attrib
        aj = json.dumps(a)

        if tag == "struct":
            cur.execute("INSERT INTO bs_structs VALUES(?,?,?,?)", (fw, a.get("name"), _t64(a), aj))
        elif tag == "enum":
            cur.execute(
                "INSERT INTO bs_enums VALUES(?,?,?,?)",
                (fw, a.get("name"), a.get("value64") or a.get("value"), aj),
            )
        elif tag == "constant":
            cur.execute("INSERT INTO bs_constants VALUES(?,?,?,?)", (fw, a.get("name"), _t64(a), aj))
        elif tag == "cftype":
            cur.execute("INSERT INTO bs_cftypes VALUES(?,?,?,?)", (fw, a.get("name"), _t64(a), aj))
        elif tag == "opaque":
            cur.execute("INSERT INTO bs_opaques VALUES(?,?,?,?)", (fw, a.get("name"), _t64(a), aj))
        elif tag == "function":
            name = a.get("name")
            cur.execute("INSERT INTO bs_functions VALUES(?,?,?)", (fw, name, aj))
            _args(cur, "bs_function_args", (fw, name), el)
        elif tag == "class":
            name = a.get("name")
            cur.execute("INSERT INTO bs_classes VALUES(?,?,?)", (fw, name, aj))
            for m in el:
                if m.tag != "method":
                    continue
                ma = m.attrib
                is_class = 1 if ma.get("class_method") == "true" else 0
                cur.execute(
                    "INSERT INTO bs_methods VALUES(?,?,?,?,?)",
                    (fw, name, ma.get("selector"), is_class, json.dumps(ma)),
                )
                _args(cur, "bs_method_args", (fw, name, ma.get("selector"), is_class), m)


def _args(cur, table: str, owner: tuple, parent) -> None:
    """Insert <arg>/<retval> children into an *_args table.

    Owner columns differ per table, so we splice the owner tuple in and add
    (kind, idx, type64, attrs).
    """
    placeholders = ",".join("?" * (len(owner) + 4))
    idx = 0
    for sub in parent:
        if sub.tag == "arg":
            cur.execute(
                f"INSERT INTO {table} VALUES({placeholders})",
                (*owner, "arg", idx, _t64(sub.attrib), json.dumps(sub.attrib)),
            )
            idx += 1
        elif sub.tag == "retval":
            cur.execute(
                f"INSERT INTO {table} VALUES({placeholders})",
                (*owner, "retval", -1, _t64(sub.attrib), json.dumps(sub.attrib)),
            )
