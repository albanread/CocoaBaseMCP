#!/usr/bin/env python3
"""Derived: System V AMD64 (x86_64) register classification of every
`posix_functions` row — the x64 counterpart of `derive_posix_abi.py`.

Same token vocabulary as `method_abi_x64` (see abi_sysv.py), so a consumer can
treat a Cocoa send and a libc call uniformly on x86_64 exactly as it does on
arm64. The type-string normalisation is shared with the arm64 pass; only the
struct-by-value tokens differ, since SysV classifies per eightbyte rather than
counting whole registers.

The curated POSIX surface makes this narrow: no function in it takes or returns
a float, a `long double`, or any struct by value except `div_t`/`ldiv_t` (every
`struct stat`, `struct sockaddr`, … is passed by pointer), so the only genuinely
x64-specific decision is how those two are spelled.

Re-runnable: reads only posix_functions/posix_function_args, writes only
posix_function_abi_x64. Never touches the SDK.
"""
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from derive_posix_abi import normalize  # noqa: E402

DB = os.path.join(HERE, "cocoa.sqlite")

DDL = """
CREATE TABLE IF NOT EXISTS posix_function_abi_x64 (
  name        TEXT PRIMARY KEY,
  ret_class   TEXT,
  arg_classes TEXT
);
"""

# The struct-by-value exceptions in the curated set, classified per eightbyte.
# Both confirmed against clang's own x86_64 lowering (`div_t` -> `i64`,
# `ldiv_t` -> `{ i64, i64 }`), not asserted from memory — the arm64 pass calls
# these i1/i2, which is the same registers said in the other ABI's dialect.
KNOWN_STRUCT_RETURNS = {
    "div_t": "g",    # {int quot, rem} = 8 bytes -> one INTEGER eightbyte, rax
    "ldiv_t": "gg",  # {long quot, rem} = 16 bytes -> two INTEGER eightbytes, rax+rdx
}


def _classify_type(t: str) -> str:
    t = normalize(t)
    if t == "void":
        return "v"
    if t.endswith("*"):
        return "g"  # any pointer, including a function pointer
    if t in ("float", "double"):
        return "f"  # one SSE eightbyte: xmm0 on return, next xmm0-7 as an arg
    if t == "long double":
        return "x"  # x87: st(0) on return, always a stack slot as an argument
    if t in KNOWN_STRUCT_RETURNS:
        return KNOWN_STRUCT_RETURNS[t]
    if t == "<complex declarator, see qualtype>":
        # The one shape that reaches this in practice (`signal`) is a
        # function-pointer return — semantically a pointer, one INTEGER eightbyte.
        return "g"
    # Every remaining POSIX scalar in this curated set is an integer/enum typedef
    # (size_t, ssize_t, pid_t, mode_t, off_t, time_t, socklen_t, …), all of which
    # fit one INTEGER eightbyte on x86_64 just as they do on arm64.
    return "g"


def derive(conn) -> int:
    conn.executescript(DDL)
    conn.execute("DELETE FROM posix_function_abi_x64")
    rows = []
    for name, ret_type in conn.execute("SELECT name, ret_type FROM posix_functions"):
        args = [
            _classify_type(t)
            for (t,) in conn.execute(
                "SELECT type FROM posix_function_args WHERE name=?1 ORDER BY idx", (name,)
            )
        ]
        rows.append((name, _classify_type(ret_type), ",".join(args)))
    conn.executemany("INSERT OR REPLACE INTO posix_function_abi_x64 VALUES(?,?,?)", rows)
    conn.commit()
    return len(rows)


def main():
    conn = sqlite3.connect(DB)
    n = derive(conn)
    print(f"derived posix_function_abi_x64: {n} functions")
    conn.close()


if __name__ == "__main__":
    main()
