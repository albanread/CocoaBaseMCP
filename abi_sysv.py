#!/usr/bin/env python3
"""System V AMD64 (x86_64) ABI classification — the x64 counterpart of the
AAPCS64 tokens produced by `derive_method_abi.py` / `derive_posix_abi.py`.

The two ABIs disagree in ways a backend cannot paper over, so the x64 classes
live in their own tables (`method_abi_x64`, `posix_function_abi_x64`) rather
than trying to stretch one token vocabulary over both:

  * **No HFA.** AAPCS64 hands a homogeneous float aggregate up to 4 v-regs, so
    `NSRect` (4 doubles, 32 bytes) returns in v0-v3. SysV has no such rule: any
    aggregate over 16 bytes is MEMORY, so the same `NSRect` returns via a hidden
    pointer — this is exactly why `objc_msgSend_stret` exists on x86_64 and not
    on arm64.
  * **Per-eightbyte classes.** SysV classifies each 8-byte chunk independently
    into INTEGER or SSE, so a 16-byte aggregate can straddle both register files
    (`{double,long}` -> xmm0 + rax). AAPCS64's `i1`/`i2`/`h2` tokens can't say
    that, so the x64 tokens spell the chunk sequence out.
  * **Big aggregates go on the stack, not by reference.** AAPCS64 replaces a
    >16-byte composite argument with a pointer to a caller-made copy (`b`); SysV
    copies the bytes onto the stack itself (`m`).
  * **`long double` is real.** 16 bytes of x87 on x86_64 vs plain `double` on
    arm64 — see `SCALAR_CHARS_X64` in encoding.py.

Token vocabulary (`ret_class` / each entry of `arg_classes`):

  v        void                                        (return only)
  g        one INTEGER eightbyte   ret: rax    arg: next of rdi rsi rdx rcx r8 r9
  f        one SSE eightbyte       ret: xmm0   arg: next of xmm0..xmm7
  gg gf    two eightbytes, in order, each drawn from its own register pool:
  fg ff      ret `gg`->rax,rdx  `ff`->xmm0,xmm1  `gf`->rax,xmm0  `fg`->xmm0,rax
  x        X87 (long double)       ret: st(0)  arg: always on the stack, no register
  s        MEMORY return: caller passes a hidden buffer pointer in rdi (which
           shifts self to rsi, _cmd to rdx) and it comes back in rax
  m        MEMORY argument: the bytes are copied onto the stack
  ?        unmodelable / parse failure

Register *exhaustion* is a call-site property, not a property of the type, so —
as on the arm64 side — these tokens give the class and the backend does the
allocation. Two x64-only call-site rules the tokens can't carry: a variadic call
must set AL to the number of SSE registers used, and the stack must be 16-byte
aligned at the call.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import encoding as E  # noqa: E402

# SysV eightbyte classes. SSEUP/COMPLEX_X87 are unreachable from @encode (no
# vector or _Complex type survives the encoding), so they are not modelled.
NO_CLASS, INTEGER, SSE, X87, X87UP, MEMORY = "none", "int", "sse", "x87", "x87up", "mem"


def _merge(a, b):
    """SysV §3.2.3 post-merger rules (a)-(f), in the spec's own order — note that
    INTEGER beats X87, which is checked only after it."""
    if a == b:
        return a
    if a == NO_CLASS:
        return b
    if b == NO_CLASS:
        return a
    if MEMORY in (a, b):
        return MEMORY
    if INTEGER in (a, b):
        return INTEGER
    if X87 in (a, b) or X87UP in (a, b):
        return MEMORY
    return SSE


def _leaves(ty, off, out):
    """Flatten to (offset, size, class) per scalar leaf. Union members all sit at
    the parent's offset, which is what makes `_merge` do the overlap work."""
    k = ty["k"]
    if k == "scalar":
        s = ty["s"]
        sz = E.SCALAR_SIZE[s]
        if s == "F80":
            out.append((off, sz, X87))
        elif s in ("F32", "F64"):
            out.append((off, sz, SSE))
        else:
            out.append((off, sz, INTEGER))
    elif k == "ptr":
        out.append((off, 8, INTEGER))
    elif k == "bitfield":
        out.append((off, max((ty["bits"] + 7) // 8, 1), INTEGER))
    elif k == "array":
        es, ea = E.size_align(ty["elem"])
        stride = E.round_up(es, max(ea, 1))
        for i in range(ty["len"]):
            _leaves(ty["elem"], off + i * stride, out)
    elif k in ("struct", "union"):
        for _name, foff, fty in E.top_fields(ty):
            _leaves(fty, off + foff, out)
    else:
        out.append((off, 0, MEMORY))  # unknown / unresolved ref -> unmodelable
    return out


def eightbyte_classes(ty):
    """Per-eightbyte SysV classes of `ty`; `[MEMORY]` for a stack/sret type, or
    None when the type can't be modelled at all."""
    size = E.size_align(ty)[0]
    if size == 0:
        return None
    if size > 16:
        return [MEMORY]
    cls = [NO_CLASS] * ((size + 7) // 8)
    for off, sz, c in _leaves(ty, 0, []):
        if sz == 0:
            return None
        first, last = off // 8, (off + sz - 1) // 8
        if last >= len(cls):
            return None  # a field reaching past the computed size — don't guess
        if c == X87:
            # a long double occupies two eightbytes: X87 then X87UP
            cls[first] = _merge(cls[first], X87)
            if first + 1 < len(cls):
                cls[first + 1] = _merge(cls[first + 1], X87UP)
            continue
        for i in range(first, last + 1):
            cls[i] = _merge(cls[i], c)
    if MEMORY in cls:
        return [MEMORY]
    for i, c in enumerate(cls):
        if c == X87UP and (i == 0 or cls[i - 1] not in (X87, X87UP)):
            return [MEMORY]
    return cls


_REG = {INTEGER: "g", SSE: "f"}


def token(ty, is_ret):
    """One `ret_class` / `arg_classes` token for `ty`."""
    if ty["k"] == "unknown":
        return "v" if (is_ret and ty.get("ch") == "v") else "?"
    cls = eightbyte_classes(ty)
    if cls is None:
        return "?"
    if cls == [MEMORY]:
        return "s" if is_ret else "m"
    if cls[0] in (X87, X87UP):
        return "x"
    t = "".join(_REG[c] for c in cls if c != NO_CLASS)
    return t or "?"


def msgsend_variant(ret_tok):
    """Which objc_msgSend entry point a send with this return class must use.
    (The `Super` forms follow the same rule: objc_msgSendSuper_stret, …)

    `objc_msgSend_fp2ret` — the `_Complex long double` case — is unreachable
    here: @encode's complex types (`j`-prefixed) never survive the parser, and
    no such method exists in the mirrored runtime anyway."""
    if ret_tok == "?":
        return "?"
    if ret_tok == "s":
        return "objc_msgSend_stret"
    if ret_tok == "x":
        return "objc_msgSend_fpret"
    return "objc_msgSend"


def classify_method(enc):
    """(ret_class, arg_classes, msgsend) for a raw rt_methods.encoding."""
    if not enc:
        return "?", "?", "?"
    try:
        ts = E.split_method_types(enc, E.SCALAR_CHARS_X64)
        if len(ts) < 3:
            return "?", "?", "?"
        ret = token(ts[0], True)
        args = ",".join(token(t, False) for t in ts[3:])
        return ret, args, msgsend_variant(ret)
    except Exception:  # noqa: BLE001 — a bad encoding must not abort the pass
        return "?", "?", "?"
