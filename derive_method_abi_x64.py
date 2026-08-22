#!/usr/bin/env python3
"""Derived: per-(class,selector) System V AMD64 (x86_64) ABI classification of
every runtime method — the x64 counterpart of `derive_method_abi.py`.

Same shape as `method_abi`, one column wider: `msgsend` names the entry point a
send with that return class must go through, which on x86_64 is not always plain
`objc_msgSend` the way it is on arm64. See `abi_sysv.py` for the token
vocabulary (g f gg gf fg ff x s m v ?) and why the two ABIs need separate tables.

Re-runnable: reads only rt_methods, writes only method_abi_x64. Never touches
the SDK.
"""
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import abi_sysv  # noqa: E402

DB = os.path.join(HERE, "cocoa.sqlite")

DDL = """
CREATE TABLE IF NOT EXISTS method_abi_x64 (
  class       TEXT NOT NULL,
  selector    TEXT NOT NULL,
  is_class    INTEGER NOT NULL,
  ret_class   TEXT,
  arg_classes TEXT,
  msgsend     TEXT,
  PRIMARY KEY (class, selector, is_class)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_method_abi_x64_sel ON method_abi_x64(selector);
"""


def derive(conn) -> int:
    conn.executescript(DDL)
    conn.execute("DELETE FROM method_abi_x64")
    rcur = conn.cursor()  # streams the SELECT
    wcur = conn.cursor()  # batched INSERTs — a separate cursor so it can't clobber rcur
    rows, n = [], 0
    for cls, sel, isc, enc in rcur.execute(
        "SELECT class, selector, is_class, encoding FROM rt_methods"
    ):
        ret, args, send = abi_sysv.classify_method(enc)
        rows.append((cls, sel, isc, ret, args, send))
        if len(rows) >= 10000:
            wcur.executemany("INSERT OR REPLACE INTO method_abi_x64 VALUES(?,?,?,?,?,?)", rows)
            n += len(rows)
            rows = []
    if rows:
        wcur.executemany("INSERT OR REPLACE INTO method_abi_x64 VALUES(?,?,?,?,?,?)", rows)
        n += len(rows)
    conn.commit()
    return n


def main():
    conn = sqlite3.connect(DB)
    n = derive(conn)
    print(f"derived method_abi_x64: {n} methods")
    conn.close()


if __name__ == "__main__":
    main()
