#!/usr/bin/env python3
"""Derived layer: resolve raw @encode strings into the shared `structs` /
`struct_fields` tables — member names + byte offsets + ABI tier.

Two passes:
  1. Every named BridgeSupport struct (`bs_structs.type64`) -> a struct row plus a
     row per field (real member names), recursing into nested structs.
  2. Every distinct struct the runtime returns/takes that no named struct already
     covers (matched by shape) -> a synthetic anonymous struct, so a compiler can
     still resolve a layout for it.

Re-runnable against an existing cocoa.sqlite; reads only raw tables, writes only
derived ones. Never touches the SDK.
"""
import hashlib
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import encoding as e  # noqa: E402

DB = os.path.join(HERE, "cocoa.sqlite")


def _synth(ty) -> str:
    return "anon_" + hashlib.sha1(e.canon(ty).encode()).hexdigest()[:10]


def _field_tag(cur, fty, registered) -> str:
    """Compact, language-neutral type tag for a field; registers nested aggregates."""
    k = fty["k"]
    if k == "scalar":
        return e.NORM[fty["s"]]
    if k == "ptr":
        return "^"
    if k in ("struct", "union"):
        return f"{k}:{_register(cur, fty, e.canon(fty), registered)}"
    if k == "array":
        return f"[{fty['len']}]{_field_tag(cur, fty['elem'], registered)}"
    if k == "bitfield":
        return f"b{fty['bits']}"
    return "?"


def _register(cur, ty, source_enc, registered, fallback=None) -> str:
    """Insert an aggregate (and its nested aggregates) into structs/struct_fields."""
    name = ty.get("name") or fallback or _synth(ty)
    if name in registered:
        return name
    registered.add(name)
    size, align = e.size_align(ty)
    tier, _ = e.classify(ty)
    cur.execute(
        "INSERT OR REPLACE INTO structs VALUES(?,?,?,?,?,?)",
        (name, source_enc, size, align, tier, e.canon(ty)),
    )
    for idx, (fname, off, fty) in enumerate(e.top_fields(ty)):
        cur.execute(
            "INSERT OR REPLACE INTO struct_fields VALUES(?,?,?,?,?)",
            (name, idx, fname or f"f{idx}", _field_tag(cur, fty, registered), off),
        )
    return name


def derive(conn) -> tuple[int, int]:
    cur = conn.cursor()
    cur.execute("DELETE FROM struct_fields")
    cur.execute("DELETE FROM structs")
    registered: set[str] = set()

    # 1. named BridgeSupport structs (authoritative member names). Some encode
    #    nested members as name-only refs (CGRect = {CGRect="origin"{CGPoint}…}), so
    #    first build a name -> Ty registry, then resolve refs against it before
    #    laying out — otherwise CGRect & friends bail to a degenerate size-0 object.
    rows = cur.execute(
        "SELECT DISTINCT name, type64 FROM bs_structs WHERE type64 IS NOT NULL"
    ).fetchall()
    defs: dict = {}
    parsed = []
    for name, type64 in rows:
        ty = e.parse(type64)
        if ty["k"] != "struct":
            continue
        key = ty.get("name") or name
        defs.setdefault(key, ty)
        defs.setdefault(name, ty)
        parsed.append((name, type64, ty))

    n_named = 0
    for name, type64, ty in parsed:
        _register(cur, e.resolve_refs(ty, defs), type64, registered, fallback=name)
        n_named += 1

    # 2. anonymous structs the runtime uses, not already covered by shape
    shapes = {r[0] for r in cur.execute("SELECT DISTINCT shape FROM structs").fetchall()}
    n_anon = 0
    for (enc,) in cur.execute(
        "SELECT DISTINCT encoding FROM rt_methods WHERE encoding LIKE '{%'"
    ).fetchall():
        ty = e.parse(enc)
        if ty["k"] != "struct":
            continue
        sh = e.canon(ty)
        if sh in shapes:
            continue
        _register(cur, ty, sh, registered)
        shapes.add(sh)
        n_anon += 1

    conn.commit()
    return n_named, n_anon


def main():
    conn = sqlite3.connect(DB)
    named, anon = derive(conn)
    n_structs = conn.execute("SELECT count(*) FROM structs").fetchone()[0]
    n_fields = conn.execute("SELECT count(*) FROM struct_fields").fetchone()[0]
    print(f"derived {n_structs} structs ({named} named + {anon} anonymous), {n_fields} fields")
    conn.close()


if __name__ == "__main__":
    main()
