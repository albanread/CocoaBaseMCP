# cocoa_data

A shared SQLite mirror of the macOS Objective-C surface, for every data-driven
compiler in the portfolio (MacModula2, MacNCL, MacBCPL, MF66, …).

## Why

The compilers kept re-deriving narrow, lossy projections of the SDK metadata — a
selector "kind", then flat struct descriptors, then raw encodings, then member
names — each one a new extraction pass plus a new file format plus new consumer
plumbing. The source had all of it the whole time.

So: **ingest the source faithfully once; derive whatever a compiler needs by
query.** New needs become `SELECT`s, not new generators.

```
  macOS SDK                         cocoa.sqlite
  ─────────                         ────────────
  libobjc runtime  ──ingest──▶  RAW   rt_classes, rt_methods            (verbatim)
  BridgeSupport    ──ingest──▶  RAW   bs_structs, bs_methods, bs_enums, …(+ full attrs as JSON)
                                        │
                                 derive (code, evolvable, no SDK access)
                                        ▼
                                DERIVED  structs, struct_fields   (names + offsets + ABI tier)
                                         method_abi     / posix_function_abi      (arm64, AAPCS64)
                                         method_abi_x64 / posix_function_abi_x64  (x86_64, System V)
                                         method_ret_kind                          (result TYPE, not register)
                                        │
                            every compiler queries what it needs, lazily
```

Re-run the **raw** ingest only when the SDK changes. Rebuild **derived** whenever
the derivation logic changes. The OS is read exactly once per build.

## Two different questions about a result

`method_abi.ret_class` answers an ABI question: which register the result comes
back in. It deliberately cannot tell an `Int` from a `Bool` from an object,
because AAPCS64 puts all three in `x0`.

`method_ret_kind.kind` answers the other one — what TYPE a code generator
should give the call site — from the `@encode` string:

| | | | |
|---|---|---|---|
| `@` object (id) | `#` Class | `:` SEL | `*` char* |
| `i` signed int | `u` unsigned int | `d` float/double | `B` bool |
| `v` void | `^` pointer | `{` other struct | `?` unmodelable |
| `R` CGRect/NSRect | `P` CGPoint/NSPoint | `S` CGSize/NSSize | `N` NSRange |

The shape of this table is MacModula2's, whose README claims "return types
inferred from a 5,500-plus-selector database so `[arr count]` is a `CARDINAL`
and `[view frame]` is an `NSRect`, no casts" — and whose answers this
derivation reproduces exactly on every selector checked.

**Which object** is `method_ret_class`, and it very nearly was not here at
all. The method's own encoding never says — `method_getTypeEncoding` gives a
bare `@` for every object in the system, 48 of 522,170 carry the typed form,
and BridgeSupport records only the retvals that are *unusual* (4,918 BOOLs and
some structs, no object among them). On that evidence the class looked
unrecoverable, and MacModula2 appeared to agree: its generator maps `@` to
`ObjC.Id`.

It was the wrong place to look. **A property's attribute string carries the
class** — `T@"NSTextStorage"`, not `@` — and a property is read by a selector,
so a getter's return class is simply known. `rt_properties` ingests all
145,196 of them, 59,260 with a named class, and two sources then answer the
question for **88,117 of 160,797** object-returning instance methods:

| source | what | rows |
|---|---|---|
| `property` | the runtime's own `T@"Class"` | 59,260 |
| `instancetype` | `+alloc`, `+new`, `-init…` answer the receiver | 39,648 |

An `instancetype` row carries the sentinel `@self` rather than a class name,
and that is not pedantry: `alloc` is declared on **NSObject**, so a lookup
that walks the superclass chain — which is how every consumer resolves an
inherited method — would find NSObject's row and answer that `[NSString
alloc]` is an NSObject. It is an NSString. Only the caller knows the receiver.

The remaining ~45% are genuinely header-only: `stringByAppendingString:`,
`objectAtIndex:` and the rest of the non-property surface. Reading the headers
with clang is the one route to those.

## Layout

| file | what |
|---|---|
| `schema.sql` | the database design — raw + derived tables |
| `ingest_bridgesupport.py` | parse every `*.bridgesupport` → `bs_*` (stdlib `xml.etree`) |
| `ingest_runtime.py` | walk libobjc via `ctypes` → `rt_classes` / `rt_methods` |
| `build.py` | apply schema, run both ingests, print a summary |
| `derive.py` | resolve struct layouts into `structs` / `struct_fields` |
| `derive_method_abi.py`, `derive_posix_abi.py` | arm64 / AAPCS64 register classification |
| `derive_method_ret_kind.py` | what TYPE a result is, as distinct from which register it arrives in — see below |
| `abi_sysv.py` | the System V AMD64 classifier — per-eightbyte INTEGER/SSE/X87/MEMORY |
| `derive_method_abi_x64.py`, `derive_posix_abi_x64.py` | x86_64 register classification |
| `test_encoding.py`, `test_abi_sysv.py` | layout-engine checks; the x64 one cross-checks against clang's own lowering |
| `rust/` | `ccq` CLI + `cocoa-mcp` MCP server — query the database without writing SQL |
| `agents/cocoa-data.agent.json` | A2A agent card for `cocoa-mcp` |
| `.claude/agents/cocoa-data.md` | Claude Code subagent that queries via `ccq` / `cocoa-mcp` |

Pure Python stdlib — no pip, no network. Runs on Python 3.9+. macOS only (needs the
live runtime + the BridgeSupport files; the POSIX ingest and the x64 ABI cross-check
also want `clang`). The Rust tools in `rust/` are a separate, ordinary Cargo
workspace with normal crates.io dependencies.

## Build

```sh
python3 build.py        # rebuilds ./cocoa.sqlite from the live SDK (~2s, ~100 MB)
```

The `.sqlite` is a **regenerable cache of the SDK** (git-ignored). Review the
ingest code, not the data — same as you don't diff compiled headers.

## Querying (what it unlocked)

```sql
-- member names, no longer a format hack:
SELECT type64 FROM bs_structs WHERE name='CMTime';
--   {CMTime="value"q"timescale"i"flags"I"epoch"q}

-- per-(class,selector) — the "ambiguous selector dropped" hack disappears:
SELECT class, encoding FROM rt_methods WHERE selector='count' AND is_class=0;

-- which classes respond to a selector:
SELECT DISTINCT class FROM rt_methods WHERE selector='frame';

-- everything that returns a struct by value:
SELECT class, selector, type64 FROM bs_method_args
WHERE kind='retval' AND type64 LIKE '{%';

-- every send that needs a different entry point on x86_64 than on arm64:
SELECT class, selector FROM method_abi_x64 WHERE msgsend <> 'objc_msgSend';
--   3670 rows — all the objc_msgSend_stret / _fpret sends arm64 doesn't have

-- where the two ABIs disagree at all (16502 methods):
SELECT a.ret_class, x.ret_class, count(*) FROM method_abi a
JOIN method_abi_x64 x USING(class, selector, is_class)
WHERE a.ret_class <> x.ret_class GROUP BY 1, 2;
--   h4|s|2262   h2|ff|1791   i2|gg|821   i1|g|519   h3|s|158   …
```

A compiler consumes it by binding `libsqlite3` (dlopen by name, like the runtime
FFI) and running indexed point lookups on demand — only the rows a given
compilation touches.

## Rust tools: `ccq` CLI + `cocoa-mcp` MCP server

`rust/` is a Cargo workspace with three crates built around the same query
surface, so nothing needs to hand-roll SQL to use this database:

| crate | what |
|---|---|
| `cocoa-core` | the query layer — typed lookups over `rt_*` / `bs_*` / `structs` / `posix_*` / `*_abi`, shared by both binaries |
| `cocoa-cli` (`ccq`) | a JSON-emitting command-line tool over `cocoa-core` |
| `cocoa-mcp` | an MCP server (stdio transport) exposing the same lookups as tools for an agent to call directly |

```sh
cd rust
cargo build --release
export COCOA_DATA_DB=../cocoa.sqlite   # or run from repo root; ./cocoa.sqlite is found automatically
```

### `ccq` — command line

```sh
ccq class NSAttributedString --chain           # superclass chain
ccq method frame --class NSView                # who responds to a selector
ccq struct CGRect                               # member names + byte offsets
ccq posix mmap                                  # libc signature + ABI classes
ccq abi method NSView frame                     # both ABIs side by side
ccq abi method NSColor colorWithRed:green:blue:alpha: --class-method --arch x64
ccq search NSColor --limit 10                   # classes/selectors/structs/posix/enums
ccq stats                                       # row counts, sanity check
```

Every subcommand prints JSON, so it composes with `jq` in scripts or CI.

### `cocoa-mcp` — MCP server

Same lookups, exposed as MCP tools (`get_class`, `get_superclass_chain`,
`list_methods_for_class`, `find_classes_for_selector`, `get_struct`,
`get_posix_function`, `list_posix_functions`, `get_method_abi`, `search`,
`stats`) over stdio, for an agent/IDE that speaks MCP to call directly instead
of shelling out:

```json
{
  "mcpServers": {
    "cocoa-data": {
      "command": "/path/to/rust/target/release/cocoa-mcp",
      "env": { "COCOA_DATA_DB": "/path/to/cocoa_data/cocoa.sqlite" }
    }
  }
}
```

### Agent cards

- [`agents/cocoa-data.agent.json`](agents/cocoa-data.agent.json) — an A2A-style
  agent card describing `cocoa-mcp`'s skills, for agent-to-agent discovery.
- [`.claude/agents/cocoa-data.md`](.claude/agents/cocoa-data.md) — a Claude
  Code subagent that answers Cocoa/POSIX/ABI questions by calling `ccq` (or the
  MCP server, when already connected) instead of guessing from training data.

## Status

- **Raw layer — done.** 29k classes, 522k method encodings, 2.8k named structs,
  48k enums, 12k constants/functions, … built in ~7s. `ingest_runtime.py` dlopens
  Foundation, AppKit, CoreGraphics, QuartzCore, CoreImage, AVFoundation, CoreMedia,
  **WebKit, and JavaScriptCore** before enumerating — a framework absent from this
  list simply never registers its classes (e.g. `WKWebView` was missing until
  WebKit was added); extend `FRAMEWORKS` in `ingest_runtime.py` for wider coverage.
- **Derived layer — done.** `encoding.py` ports MacModula2's `@encode` layout
  parser + ABI/tier classifier (with `test_encoding.py`); `derive.py` resolves
  named + anonymous structs — member names + byte offsets + tier — with nested
  structs normalized to `struct:NAME` references and a `shape` column to match an
  anonymous runtime return to its named definition. Re-runnable without re-ingesting.
- **Method ABI (arm64) — done.** `derive_method_abi.py` classifies all runtime methods
  into per-`(class,selector)` AAPCS64 register shapes (`method_abi.ret_class` /
  `arg_classes`: `g` gpr · `f` fp · `h2..h4` HFA · `i1 i2` small int-struct · `b`
  byref · `s` sret · `v` void) — so a backend reads a send's register layout by point
  lookup, never parsing an `@encode` string. `frame`→`h4`, `colorWithRed:…`→`f,f,f,f`,
  `fontWithName:size:`→`g,f`. Re-runnable in ~3s without re-ingesting.
- **Method ABI (x86_64) — done.** `abi_sysv.py` + `derive_method_abi_x64.py` do the
  same job under System V AMD64, into `method_abi_x64`. This is not a relabelling:
  SysV has no HFA rule and classifies per eightbyte, so **16502 methods land
  differently** and **3670 sends need an entry point arm64 doesn't have**. `frame`
  returns `h4` in v0-v3 on arm64 but `s` via `objc_msgSend_stret` on x86_64;
  `NSRange` is `i2` there and `gg` (rax+rdx) here; `NSPoint` is `h2` there and `ff`
  (xmm0+xmm1) here. Tokens: `g` one INTEGER eightbyte · `f` one SSE eightbyte ·
  `gg gf fg ff` two eightbytes in order · `x` x87 `long double` · `s` MEMORY return
  (hidden pointer in rdi) · `m` MEMORY argument (copied to the stack) · `v` void.
  Each row also carries the `msgsend` entry point. Verified by rendering 1212 real
  struct encodings back into C and diffing our classification against clang's own
  x86_64 lowering — 2424/2424 positions agree (`python3 test_abi_sysv.py`).
- **Struct layouts need no port.** Checked, not assumed: every one of the 2355
  resolved structs has identical size/align on both targets, because Darwin's two
  64-bit ABIs agree on every C width except `long double` (8 bytes on arm64, 16 on
  x86_64 — `SCALAR_CHARS_X64` in encoding.py) and no mirrored struct contains one.
  So `structs` / `struct_fields` stay arch-neutral; only the register
  classification is per-arch.
- **Rust consumer — done.** `rust/` (`cocoa-core` + `ccq` CLI + `cocoa-mcp` MCP
  server) queries the full surface — classes, methods, struct layouts, POSIX/BSD
  functions, all four ABI tables — via `rusqlite`, with an A2A agent card and a
  Claude Code subagent on top. Every ABI answer names its `arch`; `ccq abi method`
  and the `get_method_abi` MCP tool return both arches unless asked for one
  (`--arch arm64|x64`), since silently assuming an arch is how a backend gets it
  wrong.
- **Next: compiler consumers.** Point each compiler's metadata layer at
  `cocoa.sqlite` via a thin `libsqlite3` binding (dlopen by name), replacing its
  bespoke generated file. (MF66/Objective Forth is first — its send synthesizer
  queries `method_abi`.)
