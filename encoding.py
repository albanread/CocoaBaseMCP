"""Obj-C @encode layout engine — a Python port of MacModula2's newm2-cocoa-encoding.

Parses an Obj-C type-encoding string (runtime form `{?=qiIq}` or the named
BridgeSupport `type64` `{CMTime="value"q...}`) into a layout tree, then computes:
  * Apple C layout        — size / align / field offsets (natural alignment)
  * AAPCS64 return class   — registers vs sret (HFA aware)
  * exposure tier          — flat | nested | object
  * canon(shape)           — name-stripped signature, so an anonymous runtime
                             return matches its named BridgeSupport definition

A `Ty` is a plain dict tagged by 'k':
  {'k':'scalar','s':'F64'} {'k':'ptr'} {'k':'bitfield','bits':3} {'k':'unknown','ch':'?'}
  {'k':'struct','name':str|None,'fields':[{'name':str|None,'ty':Ty},…]}
  {'k':'union', …same as struct…}   {'k':'array','len':int,'elem':Ty}

Darwin's two 64-bit targets agree on every C width except `long double` (`D`):
8 bytes on arm64 (it *is* `double`), 16 bytes of x87 extended on x86_64. Pass
`SCALAR_CHARS_X64` as the parser's `chars` table to get the x86_64 reading; the
default stays arm64, so every existing caller is unaffected. See abi_sysv.py for
the SysV AMD64 register classification built on top of this.
"""

# encoding char -> scalar name (arm64 / LP64 widths)
SCALAR_CHARS = {
    "c": "I8", "C": "U8", "B": "Bool",
    "s": "I16", "S": "U16",
    "i": "I32", "I": "U32",
    "l": "I64", "q": "I64", "L": "U64", "Q": "U64",
    "f": "F32", "d": "F64", "D": "F64",  # long double == double on arm64-darwin
    "@": "Ptr", "#": "Ptr", "*": "Ptr", ":": "Ptr",
}
SCALAR_CHARS_ARM64 = SCALAR_CHARS
# x86_64-darwin differs in exactly one width: `long double` is x87 extended,
# 16 bytes / 16-byte aligned, and classifies X87 (never SSE, never an HFA).
SCALAR_CHARS_X64 = {**SCALAR_CHARS, "D": "F80"}
SCALAR_SIZE = {
    "I8": 1, "U8": 1, "Bool": 1, "I16": 2, "U16": 2,
    "I32": 4, "U32": 4, "I64": 8, "U64": 8, "F32": 4, "F64": 8, "Ptr": 8,
    "F80": 16,  # x86_64 long double: 80-bit x87 value in a 16-byte slot
}
# canonical single-char per scalar, for the name-stripped shape signature
NORM = {
    "I8": "c", "U8": "C", "Bool": "B", "I16": "s", "U16": "S",
    "I32": "i", "U32": "I", "I64": "q", "U64": "Q", "F32": "f", "F64": "d", "Ptr": "@",
    "F80": "D",
}
SIZE_CAP = 256
_QUALS = set("rnNoORV ")


# --------------------------------------------------------------------- parser
class _Parser:
    def __init__(self, s: str, chars=None):
        self.b = s
        self.i = 0
        self.chars = chars or SCALAR_CHARS

    def peek(self):
        return self.b[self.i] if self.i < len(self.b) else None

    def bump(self):
        c = self.peek()
        if c is not None:
            self.i += 1
        return c

    def skip_quals(self):
        while self.peek() in _QUALS:
            self.i += 1

    def number(self) -> int:
        n = 0
        while (c := self.peek()) is not None and c.isdigit():
            n = n * 10 + int(c)
            self.i += 1
        return n

    def tag(self):
        start = self.i
        while (c := self.peek()) is not None and c not in "=})":
            self.i += 1
        s = self.b[start:self.i]
        return None if s in ("", "?") else s

    def quoted(self) -> str:
        self.bump()  # opening "
        start = self.i
        while self.peek() not in (None, '"'):
            self.i += 1
        s = self.b[start:self.i]
        self.bump()  # closing "
        return s

    def parse_type(self):
        self.skip_quals()
        c = self.peek()
        if c == "{":
            return self.parse_agg("}")
        if c == "(":
            return self.parse_agg(")")
        if c == "[":
            return self.parse_array()
        if c == "^":
            self.bump()
            self.parse_type()  # consume pointee, model as opaque pointer
            return {"k": "ptr"}
        if c == "b":
            self.bump()
            return {"k": "bitfield", "bits": self.number()}
        if c == "@":
            return self._object()
        if c is None:
            return {"k": "unknown", "ch": ""}
        self.bump()
        return _scalar(c, self.chars)

    def _object(self):
        # `@`=id, `@?`=block, `@"Class"`/`@"<Proto>"`=typed object. All are one
        # 8-byte pointer leaf — without this they split (`@?` -> ptr + a stray `?`
        # leaf; `@"NSString"` -> ptr + the class name eaten as the next field name).
        self.bump()  # @
        cls = None
        nxt = self.peek()
        if nxt == "?":  # block
            self.bump()
            if self.peek() == "<":  # inline block signature @?<...>
                self._skip_balanced("<", ">")
        elif nxt == '"':  # typed object — capture the class for typed-return work
            cls = self.quoted()
        leaf = {"k": "scalar", "s": "Ptr"}
        if cls:
            leaf["cls"] = cls
        return leaf

    def _skip_balanced(self, op, cl):
        depth = 0
        while (c := self.peek()) is not None:
            self.bump()
            if c == op:
                depth += 1
            elif c == cl:
                depth -= 1
                if depth == 0:
                    break

    def parse_array(self):
        self.bump()  # [
        n = self.number()
        elem = self.parse_type()
        if self.peek() == "]":
            self.bump()
        return {"k": "array", "len": n, "elem": elem}

    def parse_agg(self, close):
        openc = self.bump()
        name = self.tag()
        if self.peek() != "=":
            if self.peek() == close:
                self.bump()
            # `{Name}` with no body is a name-only reference to a struct defined
            # elsewhere (e.g. CGRect's `{CGPoint}`) — resolve_refs() fills it in.
            # Anonymous `{}` stays unmodelable.
            if name is not None and close == "}":
                return {"k": "ref", "name": name}
            return {"k": "unknown", "ch": openc}
        self.bump()  # =
        fields = self.parse_fields(close)
        if not fields:
            return {"k": "unknown", "ch": openc}  # empty body — unmodelable
        return {"k": "struct" if close == "}" else "union", "name": name, "fields": fields}

    def parse_fields(self, close):
        fields = []
        while True:
            self.skip_quals()
            c = self.peek()
            if c is None or c == close:
                if c == close:
                    self.bump()
                break
            if c == '"':
                fields.append({"name": self.quoted(), "ty": self.parse_type()})
            else:
                fields.append({"name": None, "ty": self.parse_type()})
        return fields


def _scalar(c, chars=None):
    name = (chars or SCALAR_CHARS).get(c)
    return {"k": "scalar", "s": name} if name else {"k": "unknown", "ch": c}


def parse(enc: str, chars=None):
    """Parse one type (the leading type of a method encoding, ignoring its tail)."""
    return _Parser(enc, chars).parse_type()


def split_method_types(enc: str, chars=None):
    """The leading types of a *method* encoding, ignoring the interspersed frame
    offsets: [ret, self(@), _cmd(:), arg1, arg2, …]."""
    p = _Parser(enc, chars)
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


# --------------------------------------------------------------------- layout
def round_up(x, a):
    return x if a <= 1 else ((x + a - 1) // a) * a


def size_align(ty):
    k = ty["k"]
    if k == "scalar":
        s = SCALAR_SIZE[ty["s"]]
        return s, s
    if k == "ptr":
        return 8, 8
    if k == "bitfield":
        return max((ty["bits"] + 7) // 8, 1), 1
    if k == "unknown":
        return 0, 1
    if k == "array":
        es, ea = size_align(ty["elem"])
        return round_up(es, ea) * ty["len"], max(ea, 1)
    if k == "struct":
        _, sz, al = _lay(ty["fields"])
        return sz, al
    if k == "union":
        sz, al = 0, 1
        for f in ty["fields"]:
            fs, fa = size_align(f["ty"])
            sz, al = max(sz, fs), max(al, fa, 1)
        return round_up(sz, al), al
    return 0, 1


def _lay(fields):
    off, al, laid = 0, 1, []
    for f in fields:
        fs, fa = size_align(f["ty"])
        fa = max(fa, 1)
        off = round_up(off, fa)
        laid.append((f.get("name"), off, f["ty"]))
        off += fs
        al = max(al, fa)
    return laid, round_up(off, al), al


def top_fields(ty):
    """Top-level (name, offset, ty) of a struct/union; [] otherwise."""
    if ty["k"] == "struct":
        return _lay(ty["fields"])[0]
    if ty["k"] == "union":
        return [(f.get("name"), 0, f["ty"]) for f in ty["fields"]]
    return []


# --------------------------------------------------------------------- ABI / tier
def hfa(ty):
    """(width_bits, member_count) if a homogeneous float aggregate, else None."""
    k = ty["k"]
    if k == "scalar":
        return {"F32": (32, 1), "F64": (64, 1)}.get(ty["s"])
    if k == "array":
        h = hfa(ty["elem"])
        return (h[0], h[1] * ty["len"]) if h else None
    if k == "struct":
        acc = None
        for f in ty["fields"]:
            h = hfa(f["ty"])
            if h is None:
                return None
            if acc is None:
                acc = h
            elif acc[0] == h[0]:
                acc = (acc[0], acc[1] + h[1])
            else:
                return None
        return acc
    return None


def abi_return(ty):
    h = hfa(ty)
    if h and 1 <= h[1] <= 4:
        return "registers"
    size, _ = size_align(ty)
    return "registers" if size <= 16 else "sret"


def _has(ty, pred):
    if pred(ty):
        return True
    k = ty["k"]
    if k in ("struct", "union"):
        return any(_has(f["ty"], pred) for f in ty["fields"])
    if k == "array":
        return _has(ty["elem"], pred)
    return False


def classify(ty):
    """(tier, reason): object is the always-correct fallback; structural blockers
    are checked before size."""
    if _has(ty, lambda t: t["k"] == "union"):
        return "object", "contains a union"
    if _has(ty, lambda t: t["k"] == "bitfield"):
        return "object", "contains a bitfield"
    if _has(ty, lambda t: t["k"] in ("unknown", "ref")):
        return "object", "unmodelable field"  # an unresolved ref is unmodelable
    if size_align(ty)[0] > SIZE_CAP:
        return "object", "oversize"
    if ty["k"] == "struct":
        nested = any(f["ty"]["k"] in ("struct", "union", "array") for f in ty["fields"]) \
            or _has(ty, lambda t: t["k"] == "array")
        return ("nested", "nested/array") if nested else ("flat", "flat scalars")
    if ty["k"] == "array":
        return "nested", "array"
    return "flat", "scalar"


def canon(ty):
    """Name-stripped canonical signature: `{CMTime="value"q…}` and `{?=qiIq}` both
    canon to `{qiIq}`, so a compiler can match an anonymous return to its name."""
    k = ty["k"]
    if k == "scalar":
        return NORM[ty["s"]]
    if k == "ptr":
        return "^"
    if k == "struct":
        return "{" + "".join(canon(f["ty"]) for f in ty["fields"]) + "}"
    if k == "union":
        return "(" + "".join(canon(f["ty"]) for f in ty["fields"]) + ")"
    if k == "array":
        return f"[{ty['len']}{canon(ty['elem'])}]"
    if k == "bitfield":
        return f"b{ty['bits']}"
    return "?"


def resolve_refs(ty, defs, _seen=None):
    """Replace name-only struct refs (`{'k':'ref'}`) with their definition from
    `defs` (name -> Ty), recursively. An unresolved ref (or a cycle, which can't
    occur for by-value C structs) degrades to `unknown` -> the object tier."""
    k = ty["k"]
    if k == "ref":
        seen = _seen or frozenset()
        d = defs.get(ty["name"])
        if d is None or ty["name"] in seen:
            return {"k": "unknown", "ch": "{"}
        return resolve_refs(d, defs, seen | {ty["name"]})
    if k in ("struct", "union"):
        return {
            **ty,
            "fields": [
                {"name": f.get("name"), "ty": resolve_refs(f["ty"], defs, _seen)}
                for f in ty["fields"]
            ],
        }
    if k == "array":
        return {**ty, "elem": resolve_refs(ty["elem"], defs, _seen)}
    return ty
