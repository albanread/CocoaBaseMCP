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

Pure Python stdlib — no pip, no network. macOS only (needs the live runtime + the
BridgeSupport files).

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

## Status

- **Raw layer — done.** 26k classes, 482k method encodings, 2.8k named structs,
  48k enums, 12k constants/functions, … built in ~2s.
- **Derived layer — done.** `encoding.py` ports MacModula2's `@encode` layout
  parser + ABI/tier classifier (with `test_encoding.py`); `derive.py` resolves 2,190
  structs / 16,161 fields — member names + byte offsets + tier — with nested structs
  normalized to `struct:NAME` references and a `shape` column to match an anonymous
  runtime return to its named definition. Re-runnable without re-ingesting.
- **Method ABI — done.** `derive_method_abi.py` classifies all 482k runtime methods
  into per-`(class,selector)` AAPCS64 register shapes (`method_abi.ret_class` /
  `arg_classes`: `g` gpr · `f` fp · `h2..h4` HFA · `i1 i2` small int-struct · `b`
  byref · `s` sret · `v` void) — so a backend reads a send's register layout by point
  lookup, never parsing an `@encode` string. `frame`→`h4`, `colorWithRed:…`→`f,f,f,f`,
  `fontWithName:size:`→`g,f`. Re-runnable in ~3s without re-ingesting.
- **Next: consumers.** Point each compiler's metadata layer at `cocoa.sqlite` via a
  thin `libsqlite3` binding (dlopen by name), replacing its bespoke generated file.
  (MF66/Objective Forth is first — its send synthesizer queries `method_abi`.)
