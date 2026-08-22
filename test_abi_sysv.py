#!/usr/bin/env python3
"""Checks for abi_sysv.py — fixed cases, plus a cross-check against clang itself.

Part 1 is a table of hand-verified shapes (no toolchain needed).

Part 2 renders real struct encodings out of cocoa.sqlite back into C, compiles
them for x86_64 with `-emit-llvm`, and compares clang's own ABI lowering to our
classification — the same "ask an authoritative tool rather than trust a reading
of the spec" approach ingest_posix.py takes with the AST. `_Static_assert` on
each sizeof also re-checks the x86_64 layout engine. Skipped (not failed) when
clang or the database is unavailable.

    python3 test_abi_sysv.py [--limit N]
"""
import os
import re
import subprocess
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import abi_sysv as A  # noqa: E402
import encoding as E  # noqa: E402

DB = os.path.join(HERE, "cocoa.sqlite")

# ---------------------------------------------------------------- fixed cases
# (encoding, expected ret token, expected arg tokens, expected msgSend variant)
CASES = [
    # scalars
    ("v16@0:8",                          "v",  "",     "objc_msgSend"),
    ("q16@0:8",                          "g",  "",     "objc_msgSend"),
    ("@16@0:8",                          "g",  "",     "objc_msgSend"),
    ("d16@0:8",                          "f",  "",     "objc_msgSend"),
    ("f16@0:8",                          "f",  "",     "objc_msgSend"),
    ("c16@0:8",                          "g",  "",     "objc_msgSend"),
    # long double: 16 bytes of x87 on x86_64 -> st(0), and the fpret entry point
    ("D16@0:8",                          "x",  "",     "objc_msgSend_fpret"),
    # 16-byte aggregates split per eightbyte
    ("{_NSRange=QQ}16@0:8",              "gg", "",     "objc_msgSend"),   # rax,rdx
    ("{CGPoint=dd}16@0:8",               "ff", "",     "objc_msgSend"),   # xmm0,xmm1
    ("{S=dq}16@0:8",                     "fg", "",     "objc_msgSend"),   # xmm0,rax
    ("{S=qd}16@0:8",                     "gf", "",     "objc_msgSend"),   # rax,xmm0
    ("{S=ffff}16@0:8",                   "ff", "",     "objc_msgSend"),   # 2 floats per xmm
    ("{S=ii}16@0:8",                     "g",  "",     "objc_msgSend"),   # 8 bytes, one gpr
    # >16 bytes: MEMORY. This is the headline arm64/x64 split — NSRect is an HFA
    # (h4, v0-v3) under AAPCS64 but sret here, hence objc_msgSend_stret.
    ("{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8", "s", "", "objc_msgSend_stret"),
    # ... and as an argument, SysV copies it onto the stack rather than passing
    # a pointer to a caller-made copy the way AAPCS64 does.
    ("v48@0:8{CGRect={CGPoint=dd}{CGSize=dd}}16", "v", "m", "objc_msgSend"),
    # mixed argument lists
    ("@64@0:8dddd16",                    "g",  "f,f,f,f", "objc_msgSend"),
    ("v32@0:8{CGPoint=dd}16q24",         "v",  "ff,g",    "objc_msgSend"),
    # a union of overlapping classes merges to INTEGER
    ("(U=dq)16@0:8",                     "g",  "",     "objc_msgSend"),
    # unmodelable
    ("",                                 "?",  "?",    "?"),
]


def fixed_cases():
    bad = 0
    for enc, want_ret, want_args, want_send in CASES:
        got = A.classify_method(enc)
        if got != (want_ret, want_args, want_send):
            print(f"  FAIL {enc!r}\n       want {(want_ret, want_args, want_send)}\n"
                  f"       got  {got}")
            bad += 1
    print(f"fixed cases: {len(CASES) - bad}/{len(CASES)} passed")
    return bad


# ------------------------------------------------------- clang cross-check
C_SCALAR = {
    "I8": "signed char", "U8": "unsigned char", "Bool": "_Bool",
    "I16": "short", "U16": "unsigned short", "I32": "int", "U32": "unsigned int",
    "I64": "long long", "U64": "unsigned long long",
    "F32": "float", "F64": "double", "F80": "long double", "Ptr": "void *",
}


def render_c(ty, name="", depth=0):
    """A C declarator for `ty` (`name` may be empty for a plain type)."""
    k = ty["k"]
    if depth > 12:
        raise ValueError("too deep")
    if k == "scalar":
        return f"{C_SCALAR[ty['s']]} {name}".strip()
    if k == "ptr":
        return f"void *{name}".strip()
    if k == "array":
        return render_c(ty["elem"], f"{name}[{ty['len']}]", depth + 1)
    if k == "bitfield":
        return f"unsigned {name} : {ty['bits']}"
    if k in ("struct", "union"):
        kw = "struct" if k == "struct" else "union"
        body = " ".join(
            render_c(f["ty"], f"f{i}", depth + 1) + ";"
            for i, f in enumerate(ty["fields"])
        )
        return f"{kw} {{ {body} }} {name}".strip()
    raise ValueError(f"unmodelable in C: {k}")


# LLVM's own ABI lowering, read back out of the `define` line. Signature shapes
# clang emits for x86_64: `{ double, double }` (two SSE eightbytes),
# `{ <2 x float>, float }` (three floats -> still two eightbytes), `i64` (one
# INTEGER eightbyte), `x86_fp80` (X87), `ptr sret(...)` / `ptr byval(...)`
# (MEMORY).
_CLOSERS = {"}": "{", ">": "<", "]": "["}
_OPENERS = {"{": "}", "<": ">", "[": "]"}


def _last_type(s):
    """The trailing type of `... <attrs> <type>` — the bit right before the @name."""
    s = s.rstrip()
    if not s:
        return ""
    if s[-1] in _CLOSERS:
        op, cl, depth = _CLOSERS[s[-1]], s[-1], 0
        for i in range(len(s) - 1, -1, -1):
            if s[i] == cl:
                depth += 1
            elif s[i] == op:
                depth -= 1
                if depth == 0:
                    return s[i:]
        return s
    j = s.rfind(" ")
    return s[j + 1:] if j >= 0 else s


def _first_type(s):
    """The leading type of one parameter, e.g. `<2 x float> %0` -> `<2 x float>`."""
    s = s.strip()
    if s and s[0] in _OPENERS:
        op, cl, depth = s[0], _OPENERS[s[0]], 0
        for i, ch in enumerate(s):
            if ch == op:
                depth += 1
            elif ch == cl:
                depth -= 1
                if depth == 0:
                    return s[:i + 1]
        return s
    return s.split(" ")[0]


def _split_ir(t):
    """`{ double, i64 }` -> ['double','i64']; a non-aggregate -> [itself]."""
    t = t.strip()
    if not t.startswith("{"):
        return [t]
    inner, depth, cur, out = t[1:t.rfind("}")], 0, "", []
    for ch in inner:
        if ch in "<[{":
            depth += 1
        elif ch in ">]}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    return out


def _ir_leaf(t):
    """(class char, byte size) for a non-aggregate IR type, or None."""
    t = t.strip()
    if t == "x86_fp80":
        return ("x", 16)
    if t == "float":
        return ("f", 4)
    if t == "double":
        return ("f", 8)
    if t == "ptr":
        return ("g", 8)
    m = re.fullmatch(r"i(\d+)", t)
    if m:
        return ("g", max(int(m.group(1)) // 8, 1))
    m = re.fullmatch(r"<(\d+) x (.+)>", t) or re.fullmatch(r"\[(\d+) x (.+)\]", t)
    if m:
        inner = _ir_leaf(m.group(2))
        if inner:
            return (inner[0], inner[1] * int(m.group(1)))
    return None


def _ir_token(t):
    """One IR type -> our eightbyte-class token."""
    t = t.strip()
    if t == "void":
        return ""
    if t.startswith("{"):
        return "".join(_ir_token(x) for x in _split_ir(t))
    leaf = _ir_leaf(t)
    if leaf is None:
        return "?"
    c, n = leaf
    return "x" if c == "x" else c * max((n + 7) // 8, 1)


def _signatures(ir, prefix):
    """{index: (ret_text, params_text)} for every `define ... @<prefix><n>(...)`."""
    out = {}
    for line in ir.splitlines():
        if not line.startswith("define"):
            continue
        m = re.search(rf"@{prefix}(\d+)\(", line)
        if not m:
            continue
        head, depth, i = line[:m.start()], 0, m.end() - 1
        for j in range(m.end() - 1, len(line)):
            if line[j] == "(":
                depth += 1
            elif line[j] == ")":
                depth -= 1
                if depth == 0:
                    i = j
                    break
        out[int(m.group(1))] = (head[len("define"):], line[m.end():i])
    return out


def clang_check(limit=400):
    if not os.path.exists(DB):
        print("clang cross-check: skipped (no cocoa.sqlite)")
        return 0
    try:
        subprocess.run(["clang", "--version"], capture_output=True, check=True)
    except Exception:  # noqa: BLE001
        print("clang cross-check: skipped (no clang)")
        return 0

    conn = sqlite3.connect(DB)
    rows = conn.execute(
        "SELECT DISTINCT encoding FROM structs WHERE encoding LIKE '{%' LIMIT ?", (limit,)
    ).fetchall()

    cases, src = [], ['typedef struct { char _; } _unused;']
    for i, (enc,) in enumerate(rows):
        try:
            ty = E.parse(enc, E.SCALAR_CHARS_X64)
            if ty["k"] != "struct":
                continue
            size = E.size_align(ty)[0]
            if size == 0:
                continue
            decl = render_c(ty)
            ret_tok = A.token(ty, True)
            arg_tok = A.token(ty, False)
            if "?" in (ret_tok, arg_tok):
                continue
        except Exception:  # noqa: BLE001 — unrenderable shapes aren't the subject
            continue
        src.append(f"typedef {decl} T{i};")
        src.append(f'_Static_assert(sizeof(T{i}) == {size}, "size T{i}");')
        src.append(f"T{i} r{i}(void);  T{i} r{i}(void) {{ T{i} v; return v; }}")
        src.append(f"void a{i}(T{i} v);  void a{i}(T{i} v) {{ (void)v; }}")
        cases.append((i, enc, ret_tok, arg_tok))

    if not cases:
        print("clang cross-check: skipped (no renderable structs)")
        return 0

    cfile = os.path.join(HERE, ".abi_sysv_check.c")
    with open(cfile, "w") as f:
        f.write("\n".join(src) + "\n")
    try:
        p = subprocess.run(
            ["clang", "-target", "x86_64-apple-macos", "-S", "-emit-llvm",
             "-O0", "-o", "-", cfile],
            capture_output=True, text=True,
        )
    finally:
        os.unlink(cfile)
    if p.returncode != 0:
        print("clang cross-check: FAILED to compile probe\n" + p.stderr[:2000])
        return 1

    ir = p.stdout
    rets, args = {}, {}
    for idx, (head, params) in _signatures(ir, "r").items():
        rets[idx] = "s" if "sret(" in params else _ir_token(_last_type(head))
    for idx, (_head, params) in _signatures(ir, "a").items():
        if "byval(" in params:
            args[idx] = "m"
        else:
            args[idx] = "".join(
                _ir_token(_first_type(x)) for x in _split_ir("{" + params + "}") if x.strip()
            )

    bad = 0
    for i, enc, ret_tok, arg_tok in cases:
        for what, mine, theirs in (("ret", ret_tok, rets.get(i)), ("arg", arg_tok, args.get(i))):
            if theirs is None or theirs == mine:
                continue
            if what == "arg" and {mine, theirs} == {"x", "m"}:
                continue  # X87 and MEMORY args both go on the stack
            bad += 1
            if bad <= 15:
                print(f"  MISMATCH {what} {enc[:60]}\n       ours={mine!r} clang={theirs!r}")
    print(f"clang cross-check: {len(cases)} structs, {len(cases) * 2 - bad}/{len(cases) * 2} "
          f"positions agree with clang's own lowering")
    return bad


def main():
    limit = 400
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
    bad = fixed_cases() + clang_check(limit)
    print("abi_sysv.py: all checks passed" if bad == 0 else f"abi_sysv.py: {bad} FAILURES")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
