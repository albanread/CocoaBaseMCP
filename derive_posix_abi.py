#!/usr/bin/env python3
"""Derived: AAPCS64 register classification of every `posix_functions` row.

Same token vocabulary as `derive_method_abi.py`'s `method_abi` (g/f/h/i/s/v/?)
so a consumer (mackb) can treat a Cocoa method send and a plain libc call
uniformly. The classification problem is much narrower here than for
Objective-C @encode strings: POSIX practically never passes or returns a
struct BY VALUE (`struct stat *`, `struct sockaddr *`, … are always by
POINTER), so this needs no general C-declarator parser — a handful of string
checks on clang's `qualType`/`type` columns is enough, PLUS two known
struct-by-value exceptions confirmed by compiling and running a `sizeof`
probe (`div_t`=8 bytes, `ldiv_t`=16 bytes — see module docstring in
`ingest_posix.py`), not guessed from memory.

  g   integer / pointer / enum        -> one GPR         (return: x0)
  f   float / double                  -> one v-reg        (return: d0)
  i1  small struct <=8 bytes by value -> one GPR           (div_t)
  i2  struct 9-16 bytes by value      -> two GPRs          (ldiv_t)
  v   void                            (return only)
  ?   unmodelable / not classified

Re-runnable: reads only posix_functions/posix_function_args, writes only
posix_function_abi. Never touches the SDK (no clang invocation here).
"""
import os
import sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "cocoa.sqlite")

DDL = """
CREATE TABLE IF NOT EXISTS posix_function_abi (
  name        TEXT PRIMARY KEY,
  ret_class   TEXT,
  arg_classes TEXT
);
"""

# Struct-by-value exceptions found in the curated POSIX_FUNCTIONS set. Sizes
# confirmed with a compiled-and-run `sizeof`/`_Alignof` probe on this SDK/target
# (see ingest_posix.py's module docstring), not asserted from memory — POSIX
# doesn't guarantee div_t/ldiv_t's exact layout, only that they have `quot`/`rem`
# members, but on every real Darwin/AAPCS64 target they're the obvious flat
# int-pair struct.
KNOWN_STRUCT_RETURNS = {
    "div_t": "i1",   # {int quot, rem} = 8 bytes -> one GPR (x0 holds both ints)
    "ldiv_t": "i2",  # {long quot, rem} = 16 bytes -> two GPRs (x0, x1)
}


def normalize(t: str) -> str:
    """Strip qualifiers/nullability that don't affect ABI classification. Shared
    with derive_posix_abi_x64.py — the spelling of a C type is arch-independent
    even where its register class isn't."""
    t = t.strip()
    for kw in ("const ", "restrict ", "volatile ", "_Nullable", "_Nonnull", "restrict"):
        t = t.replace(kw, "")
    return t.strip()


def _classify_type(t: str) -> str:
    t = normalize(t)
    if t in ("void",):
        return "v"
    if t.endswith("*"):
        return "g"  # any pointer, including a function pointer
    if t in ("float", "double"):
        return "f"
    if t in KNOWN_STRUCT_RETURNS:
        return KNOWN_STRUCT_RETURNS[t]
    if t == "<complex declarator, see qualtype>":
        # The one shape that reaches this in practice (`signal`) is a
        # function-pointer return — semantically a pointer, one GPR.
        return "g"
    # Every remaining POSIX scalar in this curated set is an integer/enum
    # typedef (size_t, ssize_t, pid_t, mode_t, off_t, time_t, socklen_t, …) —
    # all GPR-sized on AAPCS64.
    return "g"


def derive(conn) -> int:
    conn.executescript(DDL)
    conn.execute("DELETE FROM posix_function_abi")
    rows = []
    for name, ret_type in conn.execute("SELECT name, ret_type FROM posix_functions"):
        ret = _classify_type(ret_type)
        args = [
            _classify_type(t)
            for (t,) in conn.execute(
                "SELECT type FROM posix_function_args WHERE name=?1 ORDER BY idx", (name,)
            )
        ]
        rows.append((name, ret, ",".join(args)))
    conn.executemany("INSERT OR REPLACE INTO posix_function_abi VALUES(?,?,?)", rows)
    conn.commit()
    return len(rows)


def main():
    conn = sqlite3.connect(DB)
    n = derive(conn)
    print(f"derived posix_function_abi: {n} functions")
    conn.close()


if __name__ == "__main__":
    main()
