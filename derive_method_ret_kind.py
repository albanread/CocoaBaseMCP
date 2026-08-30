#!/usr/bin/env python3
"""Derived: the KIND of every runtime method's result, for typing a call site.

`method_abi.ret_class` answers an ABI question -- which register the result
comes back in -- and deliberately cannot tell an `Int` from a `Bool` from an
object, because AAPCS64 puts all three in x0. A code generator choosing the
Mojo/Modula-2/Swift TYPE of `[arr count]` needs the other question answered,
and the `@encode` string answers it:

  @   object (id)              #   Class                :   SEL
  i   signed integer           u   unsigned integer     d   float or double
  B   boolean                  v   void                 *   char*
  R   CGRect/NSRect            P   CGPoint/NSPoint      S   CGSize/NSSize
  N   NSRange                  {   some other struct    ^   pointer
  ?   unmodelable

The shape of this table is MacModula2's -- see `library/macrtdef/
cocoa-selectors.json` and the `kind_of`/`m2_type` pair in newm2-cocoa-gen --
which is what lets it claim "[arr count] is a CARDINAL and [view frame] is an
NSRect, no casts". Worth stating what it does NOT give, because it is the
question everyone asks first: the CLASS of a returned object is not in here
and is not in the SDK metadata at all. The runtime's encodings say `@`, not
`@"NSString"` (48 of 522,170 methods carry the typed form), and BridgeSupport
records only the retvals that are unusual -- 4,918 BOOLs and some structs,
and no object at all. MacModula2 does not recover it either: its generator
maps `@` to `ObjC.Id` and its documentation says an unbound selector "just
defaults to an id result". Only the headers have it.

Re-runnable: reads only rt_methods, writes only method_ret_kind. Never
touches the SDK.
"""
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import encoding as E  # noqa: E402

DB = os.path.join(HERE, "cocoa.sqlite")

DDL = """
CREATE TABLE IF NOT EXISTS method_ret_kind (
  class    TEXT NOT NULL,
  selector TEXT NOT NULL,
  is_class INTEGER NOT NULL,
  kind     TEXT,
  PRIMARY KEY (class, selector, is_class)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_method_ret_kind_sel ON method_ret_kind(selector);
"""

# The named structs worth a type of their own: they are most of the struct
# returns anyone writes, and a caller wants NSRect rather than "a struct".
_NAMED = {
    "CGRect": "R", "NSRect": "R",
    "CGPoint": "P", "NSPoint": "P",
    "CGSize": "S", "NSSize": "S",
    "NSRange": "N", "_NSRange": "N",
}

_SIGNED = {"I8", "I16", "I32", "I64", "ISize"}
_UNSIGNED = {"U8", "U16", "U32", "U64", "USize"}


def _kind(enc: str) -> str:
    """The result kind of a method encoding, or '?' if it cannot be modelled."""
    if not enc:
        return "?"
    try:
        parts = E.split_method_types(enc)
    except Exception:  # noqa: BLE001 -- a bad encoding must not abort the pass
        return "?"
    if len(parts) < 3:
        return "?"
    ty = parts[0]

    # The parser folds @, # and : all into a pointer scalar, so the leading
    # character of the encoding is what keeps them apart. Qualifiers (r, n,
    # N, o, O, R, V) may precede it and are not part of the type.
    head = enc.lstrip("rnNoORV")[:1]
    if head in ("@", "#", ":", "*"):
        return head

    # BOOL is `c` on x86-64, and `B` only on arm64.
    #
    # `B` is C99 _Bool, which is what the arm64 runtime reports for BOOL. The
    # x86-64 runtime does not: here `@encode(BOOL)` is `c`, signed char,
    # because on this architecture that is what BOOL IS. So a predicate
    # reaches this function indistinguishable from a one-byte integer, falls
    # into _SIGNED as I8, and is typed `i`.
    #
    # It is not a corner: 59,468 methods return `c` on this machine, against
    # 1,035 that report `B`, and they are predicates -- isValid:,
    # hasSwitchedApp, supportsShaderMinLODClamp, allowsDocumentSharing,
    # createsNewApplicationInstance. Typing all of them Int is wrong for
    # every one, and it is what makes `view.isFlipped()` an Int here and a
    # Bool on the sister machine, which breaks the promise that the same
    # source builds on both.
    #
    # The ambiguity is accepted knowingly rather than overlooked: a method
    # that genuinely returned a CHARACTER would now be typed Bool. Cocoa does
    # not appear to have one, and if it does the cost is a wrong type for a
    # one-byte value travelling in the same register -- not a wrong ABI. The
    # opposite choice is wrong 59,468 times.
    #
    # Same fact as the one that made the ABI side treat B and c as a single
    # class: that fixed which register, this fixes which type.
    if head == "c":
        return "B"

    k = ty.get("k")
    if k == "unknown":
        return "v" if ty.get("ch") == "v" else "?"
    if k == "ptr":
        return "^"
    if k == "scalar":
        s = ty.get("s")
        if s in ("F32", "F64"):
            return "d"
        if s == "Bool":
            return "B"
        if s == "Ptr":
            return "@"  # a pointer the head check did not name
        if s in _SIGNED:
            return "i"
        if s in _UNSIGNED:
            return "u"
        return "?"
    if k in ("struct", "union", "array"):
        name = ty.get("name")
        if name in _NAMED:
            return _NAMED[name]
        return "{"
    if k == "bitfield":
        return "u"
    return "?"


def derive(conn) -> int:
    conn.executescript(DDL)
    conn.execute("DELETE FROM method_ret_kind")
    rcur = conn.cursor()  # streams the SELECT
    wcur = conn.cursor()  # batched INSERTs, on its own cursor
    rows, n = [], 0
    for cls, sel, isc, enc in rcur.execute(
        "SELECT class, selector, is_class, encoding FROM rt_methods"
    ):
        rows.append((cls, sel, isc, _kind(enc)))
        if len(rows) >= 10000:
            wcur.executemany(
                "INSERT OR REPLACE INTO method_ret_kind VALUES(?,?,?,?)", rows
            )
            n += len(rows)
            rows = []
    if rows:
        wcur.executemany(
            "INSERT OR REPLACE INTO method_ret_kind VALUES(?,?,?,?)", rows
        )
        n += len(rows)
    conn.commit()
    return n


def main():
    conn = sqlite3.connect(DB)
    n = derive(conn)
    print(f"derived method_ret_kind: {n} methods")
    conn.close()


if __name__ == "__main__":
    main()
