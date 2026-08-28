#!/usr/bin/env python3
"""Build cocoa.sqlite: apply the schema, run the raw ingests, print a summary.

    python3 build.py            # rebuild ./cocoa.sqlite from the live SDK

Raw-layer only for now; derive.py (the resolved struct layouts) is the next slice.
Runs on macOS (needs the live Obj-C runtime + the BridgeSupport files). Stdlib only.
"""

import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import derive  # noqa: E402
import derive_method_abi  # noqa: E402
import derive_method_ret_kind  # noqa: E402
import derive_method_ret_class  # noqa: E402
import derive_method_abi_x64  # noqa: E402
import derive_posix_abi  # noqa: E402
import derive_posix_abi_x64  # noqa: E402
import ingest_bridgesupport  # noqa: E402
import ingest_posix  # noqa: E402
import ingest_runtime  # noqa: E402

DB = os.path.join(HERE, "cocoa.sqlite")
SCHEMA = os.path.join(HERE, "schema.sql")

SUMMARY_TABLES = [
    "rt_classes", "rt_methods", "rt_properties",
    "bs_structs", "bs_enums", "bs_constants", "bs_functions",
    "bs_function_args", "bs_classes", "bs_methods", "bs_method_args",
    "bs_cftypes", "bs_opaques",
    "posix_functions", "posix_function_args", "posix_function_abi",
    "structs", "struct_fields", "method_abi", "method_abi_x64",
    "method_ret_kind", "method_ret_class",
    "posix_function_abi_x64",
]


def main() -> None:
    t0 = time.time()
    if os.path.exists(DB):
        os.remove(DB)
    conn = sqlite3.connect(DB)
    with open(SCHEMA) as f:
        conn.executescript(f.read())

    print("BridgeSupport ...")
    ok, total = ingest_bridgesupport.ingest(conn)
    print(f"  parsed {ok}/{total} framework files")

    print("Runtime ...")
    try:
        loaded, ncls, nmeth, nprop = ingest_runtime.ingest(conn)
        print(
            f"  loaded {loaded} frameworks -> {ncls} classes, {nmeth} methods,"
            f" {nprop} properties"
        )
    except Exception as e:  # noqa: BLE001 - BridgeSupport alone is still a useful DB
        print(f"  ! runtime ingest skipped: {e}")

    print("POSIX/libc (clang AST over the SDK headers) ...")
    try:
        found, targeted, nargs = ingest_posix.ingest(conn)
        print(f"  {found}/{targeted} curated functions -> posix_functions ({nargs} arg rows)")
    except Exception as e:  # noqa: BLE001 - the rest of the DB is still useful without it
        print(f"  ! POSIX ingest skipped: {e}")

    print("Derive ...")
    named, anon = derive.derive(conn)
    print(f"  {named} named structs + {anon} anonymous -> structs / struct_fields")
    n_abi = derive_method_abi.derive(conn)
    print(f"  {n_abi} methods -> method_abi (per-(class,selector) register classes)")
    n_ret_kind = derive_method_ret_kind.derive(conn)
    print(f"  {n_ret_kind} methods -> method_ret_kind (result TYPE, not register)")
    n_ret_class = derive_method_ret_class.derive(conn)
    print(f"  {n_ret_class} methods -> method_ret_class (WHICH object, from properties + instancetype)")
    n_posix_abi = derive_posix_abi.derive(conn)
    print(f"  {n_posix_abi} POSIX functions -> posix_function_abi (register classes)")
    n_abi_x64 = derive_method_abi_x64.derive(conn)
    print(f"  {n_abi_x64} methods -> method_abi_x64 (System V AMD64 classes + msgSend variant)")
    n_posix_abi_x64 = derive_posix_abi_x64.derive(conn)
    print(f"  {n_posix_abi_x64} POSIX functions -> posix_function_abi_x64 (register classes)")

    print("row counts:")
    cur = conn.cursor()
    for t in SUMMARY_TABLES:
        c = cur.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        print(f"  {t:18} {c:>8}")

    conn.commit()
    conn.close()
    kb = os.path.getsize(DB) // 1024
    print(f"\nbuilt {DB}  ({kb} KB)  in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
