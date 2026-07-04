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
                                        │
                            every compiler queries what it needs, lazily
```

Re-run the **raw** ingest only when the SDK changes. Rebuild **derived** whenever
the derivation logic changes. The OS is read exactly once per build.

## Layout

| file | what |
|---|---|
| `schema.sql` | the database design — raw + derived tables |
| `ingest_bridgesupport.py` | parse every `*.bridgesupport` → `bs_*` (stdlib `xml.etree`) |
| `ingest_runtime.py` | walk libobjc via `ctypes` → `rt_classes` / `rt_methods` |
| `build.py` | apply schema, run both ingests, print a summary |
| `derive.py` | *(next)* resolve struct layouts into `structs` / `struct_fields` |
| `rust/` | `ccq` CLI + `cocoa-mcp` MCP server — query the database without writing SQL |
| `agents/cocoa-data.agent.json` | A2A agent card for `cocoa-mcp` |
| `.claude/agents/cocoa-data.md` | Claude Code subagent that queries via `ccq` / `cocoa-mcp` |

Pure Python stdlib — no pip, no network. macOS only (needs the live runtime + the
BridgeSupport files). The Rust tools in `rust/` are a separate, ordinary Cargo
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
ccq abi method NSColor colorWithRed:green:blue:alpha: --class-method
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
- **Method ABI — done.** `derive_method_abi.py` classifies all runtime methods
  into per-`(class,selector)` AAPCS64 register shapes (`method_abi.ret_class` /
  `arg_classes`: `g` gpr · `f` fp · `h2..h4` HFA · `i1 i2` small int-struct · `b`
  byref · `s` sret · `v` void) — so a backend reads a send's register layout by point
  lookup, never parsing an `@encode` string. `frame`→`h4`, `colorWithRed:…`→`f,f,f,f`,
  `fontWithName:size:`→`g,f`. Re-runnable in ~3s without re-ingesting.
- **Rust consumer — done.** `rust/` (`cocoa-core` + `ccq` CLI + `cocoa-mcp` MCP
  server) queries the full surface — classes, methods, struct layouts, POSIX/BSD
  functions, both ABI tables — via `rusqlite`, with an A2A agent card and a
  Claude Code subagent on top.
- **Next: compiler consumers.** Point each compiler's metadata layer at
  `cocoa.sqlite` via a thin `libsqlite3` binding (dlopen by name), replacing its
  bespoke generated file. (MF66/Objective Forth is first — its send synthesizer
  queries `method_abi`.)
