#!/usr/bin/env python3
"""Derived: per-(class,selector) AAPCS64 ABI classification of every runtime method.

For each `rt_methods` row, parse the raw @encode signature and classify the RETURN and
each method ARGUMENT (after self/_cmd) into register-allocation tokens a code generator
consumes directly — so a backend never parses an @encode string itself:

  g          integer / pointer / id   -> one GPR    (return: a cell in x0)
  f          float / double           -> one v-reg  (return: d0)
  h2 h3 h4   homogeneous float aggregate (HFA) -> k consecutive v-regs
             (NSRect = h4, NSPoint / NSSize = h2)
  i1 i2      small integer struct <=16 bytes  -> ceil(size/8) GPRs (NSRange = i2)
  b          large struct (>16) by value      -> caller copy, pointer in a GPR (arg)
  s          large struct return              -> sret, hidden pointer in x8 (return)
  v          void                              (return only)
  ?          unmodelable / parse failure

`arg_classes` is a comma-separated token list (''=no args). General AAPCS64 — shared by
every backend in the portfolio. Re-runnable: reads only rt_methods, writes only
method_abi. Never touches the SDK.
"""
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import encoding as E  # noqa: E402

DB = os.path.join(HERE, "cocoa.sqlite")

DDL = """
CREATE TABLE IF NOT EXISTS method_abi (
  class       TEXT NOT NULL,
  selector    TEXT NOT NULL,
  is_class    INTEGER NOT NULL,
  ret_class   TEXT,
  arg_classes TEXT,
  PRIMARY KEY (class, selector, is_class)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_method_abi_sel ON method_abi(selector);
"""


def _split_types(enc):
    """The leading types of a method encoding, ignoring the interspersed frame
    offsets: [ret, self(@), _cmd(:), arg1, arg2, …]."""
    p = E._Parser(enc)
    out = []
    while p.peek() is not None:
        p.skip_quals()
        c = p.peek()
        if c is None:
            break
        if c.isdigit():
            p.number()
            continue
        out.append(p.parse_type())
    return out


def _tok(ty, is_ret):
    k = ty["k"]
    if k == "scalar":
        return "f" if ty["s"] in ("F64", "F32") else "g"
    if k == "ptr":
        return "g"
    if k == "unknown":
        return "v" if (is_ret and ty.get("ch") == "v") else "?"
    if k in ("struct", "union", "array"):
        h = E.hfa(ty)
        if h and 1 <= h[1] <= 4:
            return f"h{h[1]}"
        sz = E.size_align(ty)[0]
        if sz == 0:
            return "?"
        if sz <= 16:
            return f"i{(sz + 7) // 8}"
        return "s" if is_ret else "b"
    if k == "bitfield":
        return "g"
    return "?"


def _classify(enc):
    if not enc:
        return "?", "?"
    try:
        ts = _split_types(enc)
        if len(ts) < 3:
            return "?", "?"
        ret = _tok(ts[0], True)
        args = ",".join(_tok(t, False) for t in ts[3:])
        return ret, args
    except Exception:  # noqa: BLE001 — a bad encoding must not abort the pass
        return "?", "?"


def derive(conn) -> int:
    conn.executescript(DDL)
    conn.execute("DELETE FROM method_abi")
    rcur = conn.cursor()  # streams the SELECT
    wcur = conn.cursor()  # batched INSERTs — a separate cursor so it can't clobber rcur
    rows, n = [], 0
    for cls, sel, isc, enc in rcur.execute(
        "SELECT class, selector, is_class, encoding FROM rt_methods"
    ):
        ret, args = _classify(enc)
        rows.append((cls, sel, isc, ret, args))
        if len(rows) >= 10000:
            wcur.executemany("INSERT OR REPLACE INTO method_abi VALUES(?,?,?,?,?)", rows)
            n += len(rows)
            rows = []
    if rows:
        wcur.executemany("INSERT OR REPLACE INTO method_abi VALUES(?,?,?,?,?)", rows)
        n += len(rows)
    conn.commit()
    return n


def main():
    conn = sqlite3.connect(DB)
    n = derive(conn)
    print(f"derived method_abi: {n} methods")
    conn.close()


if __name__ == "__main__":
    main()
