#!/usr/bin/env python3
"""Plain-assert tests for encoding.py (no pytest needed): python3 test_encoding.py"""
import encoding as e


def offs(enc):
    return [(n, off) for (n, off, _) in e.top_fields(e.parse(enc))]


def check():
    # CGPoint: 2×f64, HFA, registers, flat
    ty = e.parse("{CGPoint=dd}")
    assert e.size_align(ty) == (16, 8)
    assert e.hfa(ty) == (64, 2)
    assert e.abi_return(ty) == "registers"
    assert e.classify(ty)[0] == "flat"
    assert offs("{CGPoint=dd}") == [(None, 0), (None, 8)]

    # CGRect: nested, flattens to 4×f64 -> HFA(64,4) -> registers
    ty = e.parse("{CGRect={CGPoint=dd}{CGSize=dd}}")
    assert e.size_align(ty) == (32, 8)
    assert e.hfa(ty) == (64, 4)
    assert e.abi_return(ty) == "registers"
    assert e.classify(ty)[0] == "nested"

    # NSRange: 2×u64, not HFA, <=16 -> registers, flat
    ty = e.parse("{_NSRange=QQ}")
    assert e.size_align(ty) == (16, 8) and e.hfa(ty) is None
    assert e.abi_return(ty) == "registers"

    # CMTime: NAMED + MIXED WIDTH — the headline case.
    enc = '{CMTime="value"q"timescale"i"flags"I"epoch"q}'
    ty = e.parse(enc)
    assert e.size_align(ty) == (24, 8)                       # not 32: i32/u32 are 4 bytes
    assert offs(enc) == [("value", 0), ("timescale", 8), ("flags", 12), ("epoch", 16)]
    assert e.classify(ty)[0] == "flat"
    # the anonymous runtime form matches by shape:
    assert e.canon(ty) == e.canon(e.parse("{?=qiIq}")) == "{qiIq}"

    # {?=ii} two i32 -> 8 bytes (the case the old flat path called 16)
    assert e.size_align(e.parse("{?=ii}"))[0] == 8

    # 16 doubles: homogeneous but >4 members -> sret, still flat
    ty = e.parse("{CATransform3D=" + "d" * 16 + "}")
    assert e.size_align(ty)[0] == 128 and e.abi_return(ty) == "sret"
    assert e.classify(ty)[0] == "flat"

    # [4f] HFA via array; [4[4f]] nested-array sret
    assert e.hfa(e.parse("{v=[4f]}")) == (32, 4)
    assert e.abi_return(e.parse("{m=[4[4f]]}")) == "sret"

    # union / bitfield / fn-ptr / oversize -> object
    assert e.classify(e.parse("{T=i(U=if)}")) == ("object", "contains a union")
    assert e.classify(e.parse("{F=b1b1b6}")) == ("object", "contains a bitfield")
    assert e.classify(e.parse("{H=i?}")) == ("object", "unmodelable field")
    assert e.classify(e.parse("{B=" + "d" * 40 + "}")) == ("object", "oversize")

    # pointer field stays a record (ADDRESS leaf); pointer-to-union is opaque
    assert e.classify(e.parse("{N=^vi}"))[0] == "flat"
    assert e.classify(e.parse("{H=^(U=if)q}"))[0] == "flat"

    # empty-body struct -> object (consistent with bodyless)
    assert e.parse("{X=}")["k"] == "unknown"

    # name-only nested refs resolve against a registry (the CGRect derive bug)
    defs = {"CGPoint": e.parse('{CGPoint="x"d"y"d}'), "CGSize": e.parse('{CGSize="w"d"h"d}')}
    rect = e.resolve_refs(e.parse('{CGRect="origin"{CGPoint}"size"{CGSize}}'), defs)
    assert e.size_align(rect) == (32, 8)
    assert e.classify(rect)[0] == "nested"
    assert [n for (n, _, _) in e.top_fields(rect)] == ["origin", "size"]
    # an unresolved ref degrades to object (the safe fallback)
    assert e.classify(e.resolve_refs(e.parse("{X=i{Gone}}"), {}))[0] == "object"

    # @?/@"Class" are ONE pointer leaf, not split (the block / typed-object bug)
    blk = e.parse("{B=@?i}")
    assert len(blk["fields"]) == 2 and e.size_align(blk) == (16, 8)   # ptr@0, i32@8
    typ = e.parse('{S=@"NSString"i}')
    assert len(typ["fields"]) == 2
    assert typ["fields"][0]["ty"].get("cls") == "NSString"            # class captured
    assert len(e.parse('{T=@"NSView"@"NSColor"d}')["fields"]) == 3    # id, id, double
    # a block with an inline signature is still one leaf
    assert e.parse('{H=@?<v@?@"NSError">i}')["fields"][0]["ty"]["s"] == "Ptr"
    assert len(e.parse('{H=@?<v@?@"NSError">i}')["fields"]) == 2

    print("encoding.py: all checks passed")


if __name__ == "__main__":
    check()
