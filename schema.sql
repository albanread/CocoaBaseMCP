-- cocoa_data — a shared SQLite mirror of the macOS Objective-C surface.
--
-- Built once from the SDK; queried by every data-driven compiler in the
-- portfolio (MacModula2, MacNCL, MacBCPL, MF66, …). The point is to STOP
-- re-deriving narrow projections from the source on every new need: capture the
-- raw material faithfully here, then derive whatever a compiler wants by query.
--
--   RAW layer  — a dumb, faithful mirror; makes no decisions.
--       rt_*  : the live Objective-C runtime (libobjc, via ctypes)
--       bs_*  : Apple's BridgeSupport XML metadata
--   DERIVED layer — computed FROM raw, re-runnable, evolvable; never touches the OS.
--       structs / struct_fields : resolved layouts (member names + offsets + tier)
--
-- Re-run the raw ingest only when the SDK changes; rebuild derived whenever the
-- derivation logic changes.

PRAGMA journal_mode = OFF;
PRAGMA synchronous  = OFF;

-- ========================================================== RAW: Obj-C runtime
CREATE TABLE rt_classes (
  name        TEXT PRIMARY KEY,
  superclass  TEXT
);

CREATE TABLE rt_methods (
  class     TEXT NOT NULL,
  selector  TEXT NOT NULL,
  is_class  INTEGER NOT NULL,      -- 0 = instance, 1 = class (on the metaclass)
  encoding  TEXT,                  -- raw @encode type signature, verbatim
  PRIMARY KEY (class, selector, is_class)
) WITHOUT ROWID;
CREATE INDEX ix_rt_methods_sel ON rt_methods(selector);

-- Properties, and they are not a nicety: a property's attribute string is the
-- ONLY place the live runtime records the CLASS of an object -- `T@"NSString"`
-- rather than the bare `@` every method encoding gives. That is what lets a
-- caller know `[textView textStorage]` is an NSTextStorage without reading a
-- header, and it covers about 30% of every object-returning instance method.
CREATE TABLE rt_properties (
  class      TEXT NOT NULL,
  name       TEXT NOT NULL,
  is_class   INTEGER NOT NULL,   -- 0 = instance, 1 = class property
  getter     TEXT,               -- the selector that reads it (G overrides the name)
  setter     TEXT,               -- nil when readonly
  type_class TEXT,               -- the named class, when the type is an object
  protocols  TEXT,               -- comma-separated, from @"NSObject<NSCopying>"
  encoding   TEXT,               -- the T attribute verbatim
  attrs      TEXT,               -- the whole attribute string, nothing lost
  PRIMARY KEY (class, name, is_class)
) WITHOUT ROWID;
CREATE INDEX ix_rt_properties_getter ON rt_properties(getter);

-- ========================================================== RAW: BridgeSupport
-- Every element keeps its complete attribute dict as JSON in `attrs`, so nothing
-- the XML carries is ever lost — even attributes no compiler models yet.
CREATE TABLE bs_structs   (framework TEXT, name TEXT, type64 TEXT, attrs TEXT);
CREATE TABLE bs_enums     (framework TEXT, name TEXT, value  TEXT, attrs TEXT);
CREATE TABLE bs_constants (framework TEXT, name TEXT, type64 TEXT, attrs TEXT);
CREATE TABLE bs_cftypes   (framework TEXT, name TEXT, type64 TEXT, attrs TEXT);
CREATE TABLE bs_opaques   (framework TEXT, name TEXT, type64 TEXT, attrs TEXT);

CREATE TABLE bs_functions (framework TEXT, name TEXT, attrs TEXT);
CREATE TABLE bs_function_args (
  framework TEXT, function TEXT, kind TEXT, idx INTEGER, type64 TEXT, attrs TEXT
);                                  -- kind: 'arg' | 'retval'

CREATE TABLE bs_classes   (framework TEXT, name TEXT, attrs TEXT);
CREATE TABLE bs_methods (
  framework TEXT, class TEXT, selector TEXT, is_class INTEGER, attrs TEXT
);
CREATE TABLE bs_method_args (
  framework TEXT, class TEXT, selector TEXT, is_class INTEGER,
  kind TEXT, idx INTEGER, type64 TEXT, attrs TEXT
);                                  -- kind: 'arg' | 'retval'

CREATE INDEX ix_bs_structs_name   ON bs_structs(name);
CREATE INDEX ix_bs_methods_sel    ON bs_methods(selector);
CREATE INDEX ix_bs_enums_name     ON bs_enums(name);
CREATE INDEX ix_bs_constants_name ON bs_constants(name);

-- ========================================================= RAW: POSIX/libc
-- BridgeSupport has no libc coverage (it's a Cocoa-bridging format, never
-- meant for plain C) so a curated POSIX/BSD systems-programming surface
-- (ingest_posix.py) is ingested separately, straight from clang's AST over
-- the live SDK headers — not hand-typed, not from BridgeSupport.
CREATE TABLE posix_functions (
  name      TEXT PRIMARY KEY,
  header    TEXT,      -- canonical header, e.g. 'unistd.h' (curation, not a clang fact)
  ret_type  TEXT,       -- best-effort C return type, e.g. 'ssize_t' (see ingest_posix.py)
  qualtype  TEXT,       -- the full function type exactly as clang reports it
  variadic  INTEGER
);
CREATE TABLE posix_function_args (
  name  TEXT, idx INTEGER, type TEXT,
  PRIMARY KEY (name, idx)
) WITHOUT ROWID;

-- ================================================================ DERIVED layer
-- Populated by derive.py (next slice) from the raw encodings. The resolved struct
-- layouts every compiler shares — member names, byte offsets, ABI tier — so no
-- compiler parses an @encode string itself.
CREATE TABLE structs (
  name      TEXT PRIMARY KEY,       -- 'CMTime' (or a synthetic id for anonymous)
  encoding  TEXT,                   -- source encoding (named type64, or runtime token)
  size      INTEGER,
  align     INTEGER,
  tier      TEXT,                   -- flat | nested | object
  shape     TEXT                    -- name-stripped canonical form, for matching an
);                                  -- anonymous runtime return `{?=qiIq}` to its name
CREATE TABLE struct_fields (
  struct  TEXT, idx INTEGER, name TEXT, ty TEXT, offset INTEGER,
  PRIMARY KEY (struct, idx)         -- ty: leaf code | '^' | 'struct:NAME' | '[N]ty'
);
CREATE INDEX ix_structs_shape ON structs(shape);

-- Per-(class,selector) AAPCS64 (arm64) register classification of every runtime
-- method, derived from rt_methods.encoding by derive_method_abi.py — so a backend
-- reads a send's register shape straight from here instead of parsing an @encode
-- string. `method_abi_x64` below is the same idea under System V AMD64; the two
-- ABIs disagree for ~16k methods, so they are separate tables rather than one
-- table with an arch column (existing consumers keep querying method_abi by
-- (class, selector, is_class) and get exactly what they got before).
CREATE TABLE method_abi (
  class       TEXT NOT NULL,
  selector    TEXT NOT NULL,
  is_class    INTEGER NOT NULL,
  ret_class   TEXT,            -- g f h1..h4 i1 i2 s v ?  (see derive_method_abi.py)
  arg_classes TEXT,            -- comma-separated tokens per arg, '' = no args
  PRIMARY KEY (class, selector, is_class)
) WITHOUT ROWID;
CREATE INDEX ix_method_abi_sel ON method_abi(selector);

-- AAPCS64 register classification of every posix_functions row, derived by
-- derive_posix_abi.py. Same token vocabulary as method_abi (g/f/i1/i2/v/?)
-- so a consumer treats a libc call and a Cocoa send uniformly.
CREATE TABLE posix_function_abi (
  name        TEXT PRIMARY KEY,
  ret_class   TEXT,
  arg_classes TEXT
);

-- x86_64 counterpart of method_abi, derived by derive_method_abi_x64.py from the
-- same encodings. Tokens are System V AMD64 per-eightbyte classes, not AAPCS64
-- register counts (see abi_sysv.py): g=one INTEGER eightbyte · f=one SSE
-- eightbyte · gg/gf/fg/ff=two eightbytes in order · x=X87 long double ·
-- s=MEMORY return (hidden pointer in rdi) · m=MEMORY argument (copied to the
-- stack) · v=void · ?=unmodelable.
CREATE TABLE method_abi_x64 (
  class       TEXT NOT NULL,
  selector    TEXT NOT NULL,
  is_class    INTEGER NOT NULL,
  ret_class   TEXT,
  arg_classes TEXT,
  msgsend     TEXT,            -- objc_msgSend | objc_msgSend_stret | objc_msgSend_fpret
  PRIMARY KEY (class, selector, is_class)  -- (arm64 always uses plain objc_msgSend)
) WITHOUT ROWID;
CREATE INDEX ix_method_abi_x64_sel ON method_abi_x64(selector);

-- x86_64 counterpart of posix_function_abi, derived by derive_posix_abi_x64.py.
-- Same token vocabulary as method_abi_x64.
CREATE TABLE posix_function_abi_x64 (
  name        TEXT PRIMARY KEY,
  ret_class   TEXT,
  arg_classes TEXT
);
