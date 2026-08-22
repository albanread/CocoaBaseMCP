//! Query layer over cocoa.sqlite — the shared mirror of the macOS Obj-C
//! surface and curated POSIX/BSD libc surface. Every consumer (CLI, MCP
//! server) goes through here rather than hand-rolling SQL.

use anyhow::{Context, Result};
use rusqlite::Connection;
use serde::Serialize;
use std::path::{Path, PathBuf};

/// Resolve the path to cocoa.sqlite: explicit override, then $COCOA_DATA_DB,
/// then ./cocoa.sqlite, then the well-known dev checkout location.
pub fn resolve_db_path(explicit: Option<&str>) -> Result<PathBuf> {
    if let Some(p) = explicit {
        return Ok(PathBuf::from(p));
    }
    if let Ok(p) = std::env::var("COCOA_DATA_DB") {
        return Ok(PathBuf::from(p));
    }
    let cwd_candidate = Path::new("cocoa.sqlite");
    if cwd_candidate.exists() {
        return Ok(cwd_candidate.to_path_buf());
    }
    let fallback = PathBuf::from("/Users/oberon/claudeprojects/cocoa_data/cocoa.sqlite");
    if fallback.exists() {
        return Ok(fallback);
    }
    anyhow::bail!(
        "could not locate cocoa.sqlite (pass --db, set COCOA_DATA_DB, or run from the cocoa_data checkout)"
    )
}

pub fn open(explicit: Option<&str>) -> Result<Connection> {
    let path = resolve_db_path(explicit)?;
    let conn = Connection::open_with_flags(&path, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)
        .with_context(|| format!("opening {}", path.display()))?;
    Ok(conn)
}

// ------------------------------------------------------------------- Arch

/// Which ABI a register classification speaks for. Darwin's two 64-bit targets
/// disagree for roughly 16k of the mirrored methods — most visibly a >16-byte
/// struct return, which AAPCS64 may still hand back in registers (an HFA like
/// `NSRect` uses v0-v3) while System V always makes it MEMORY — so every ABI
/// answer names its arch rather than leaving it implied.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Arch {
    Arm64,
    X64,
}

impl Arch {
    pub const ALL: [Arch; 2] = [Arch::Arm64, Arch::X64];

    /// Accepts the usual spellings; `None` for anything else.
    pub fn parse(s: &str) -> Option<Arch> {
        match s.to_ascii_lowercase().as_str() {
            "arm64" | "aarch64" | "aapcs64" => Some(Arch::Arm64),
            "x64" | "x86_64" | "x86-64" | "amd64" | "sysv" => Some(Arch::X64),
            _ => None,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Arch::Arm64 => "arm64",
            Arch::X64 => "x64",
        }
    }
}

// ---------------------------------------------------------------- Obj-C runtime

#[derive(Debug, Serialize)]
pub struct ClassInfo {
    pub name: String,
    pub superclass: Option<String>,
}

pub fn get_class(conn: &Connection, name: &str) -> Result<Option<ClassInfo>> {
    conn.query_row(
        "SELECT name, superclass FROM rt_classes WHERE name = ?1",
        [name],
        |r| Ok(ClassInfo { name: r.get(0)?, superclass: r.get(1)? }),
    )
    .map(Some)
    .or_else(|e| if e == rusqlite::Error::QueryReturnedNoRows { Ok(None) } else { Err(e.into()) })
}

/// Full superclass chain, root-most last, starting from `name` itself.
pub fn superclass_chain(conn: &Connection, name: &str) -> Result<Vec<String>> {
    let mut chain = vec![name.to_string()];
    let mut cur = name.to_string();
    loop {
        let sup: Option<String> = conn
            .query_row("SELECT superclass FROM rt_classes WHERE name = ?1", [&cur], |r| r.get(0))
            .unwrap_or(None);
        match sup {
            Some(s) if !chain.contains(&s) => {
                chain.push(s.clone());
                cur = s;
            }
            _ => break,
        }
    }
    Ok(chain)
}

#[derive(Debug, Serialize)]
pub struct MethodInfo {
    pub class: String,
    pub selector: String,
    pub is_class: bool,
    pub encoding: Option<String>,
}

pub fn methods_for_class(conn: &Connection, class: &str) -> Result<Vec<MethodInfo>> {
    let mut stmt = conn.prepare(
        "SELECT class, selector, is_class, encoding FROM rt_methods
         WHERE class = ?1 ORDER BY is_class, selector",
    )?;
    let rows = stmt
        .query_map([class], |r| {
            Ok(MethodInfo {
                class: r.get(0)?,
                selector: r.get(1)?,
                is_class: r.get::<_, i64>(2)? != 0,
                encoding: r.get(3)?,
            })
        })?
        .collect::<Result<Vec<_>, _>>()?;
    Ok(rows)
}

/// Every class that responds to a given selector (instance or class side).
pub fn classes_for_selector(conn: &Connection, selector: &str) -> Result<Vec<MethodInfo>> {
    let mut stmt = conn.prepare(
        "SELECT class, selector, is_class, encoding FROM rt_methods
         WHERE selector = ?1 ORDER BY class",
    )?;
    let rows = stmt
        .query_map([selector], |r| {
            Ok(MethodInfo {
                class: r.get(0)?,
                selector: r.get(1)?,
                is_class: r.get::<_, i64>(2)? != 0,
                encoding: r.get(3)?,
            })
        })?
        .collect::<Result<Vec<_>, _>>()?;
    Ok(rows)
}

// -------------------------------------------------------------- Method ABI

#[derive(Debug, Serialize)]
pub struct MethodAbi {
    pub arch: Arch,
    pub class: String,
    pub selector: String,
    pub is_class: bool,
    pub ret_class: Option<String>,
    pub arg_classes: Option<String>,
    /// Which objc_msgSend entry point a send with this return class must go
    /// through. arm64 has exactly one — plain `objc_msgSend`, with any indirect
    /// result carried in x8 — while x86_64 splits it into `objc_msgSend_stret`
    /// for a MEMORY return and `objc_msgSend_fpret` for `long double`.
    pub msgsend: Option<String>,
}

pub fn method_abi(
    conn: &Connection,
    class: &str,
    selector: &str,
    is_class: bool,
    arch: Arch,
) -> Result<Option<MethodAbi>> {
    let sql = match arch {
        Arch::Arm64 => {
            "SELECT class, selector, is_class, ret_class, arg_classes, NULL FROM method_abi
             WHERE class = ?1 AND selector = ?2 AND is_class = ?3"
        }
        Arch::X64 => {
            "SELECT class, selector, is_class, ret_class, arg_classes, msgsend FROM method_abi_x64
             WHERE class = ?1 AND selector = ?2 AND is_class = ?3"
        }
    };
    conn.query_row(sql, rusqlite::params![class, selector, is_class as i64], |r| {
        Ok(MethodAbi {
            arch,
            class: r.get(0)?,
            selector: r.get(1)?,
            is_class: r.get::<_, i64>(2)? != 0,
            ret_class: r.get(3)?,
            arg_classes: r.get(4)?,
            msgsend: match arch {
                // not a per-method fact on arm64 — there is only the one entry point
                Arch::Arm64 => Some("objc_msgSend".to_string()),
                Arch::X64 => r.get(5)?,
            },
        })
    })
    .map(Some)
    .or_else(|e| if e == rusqlite::Error::QueryReturnedNoRows { Ok(None) } else { Err(e.into()) })
}

/// The same send classified for every arch, so a caller comparing the two (or
/// unsure which it is targeting) doesn't have to ask twice.
pub fn method_abi_all(
    conn: &Connection,
    class: &str,
    selector: &str,
    is_class: bool,
) -> Result<Vec<MethodAbi>> {
    let mut out = Vec::new();
    for arch in Arch::ALL {
        if let Some(m) = method_abi(conn, class, selector, is_class, arch)? {
            out.push(m);
        }
    }
    Ok(out)
}

// ------------------------------------------------------------------ Structs

#[derive(Debug, Serialize)]
pub struct StructField {
    pub idx: i64,
    pub name: Option<String>,
    pub ty: String,
    pub offset: Option<i64>,
}

#[derive(Debug, Serialize)]
pub struct StructInfo {
    pub name: String,
    pub encoding: Option<String>,
    pub size: Option<i64>,
    pub align: Option<i64>,
    pub tier: Option<String>,
    pub fields: Vec<StructField>,
}

pub fn get_struct(conn: &Connection, name: &str) -> Result<Option<StructInfo>> {
    let head = conn
        .query_row(
            "SELECT name, encoding, size, align, tier FROM structs WHERE name = ?1",
            [name],
            |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, Option<String>>(1)?,
                    r.get::<_, Option<i64>>(2)?,
                    r.get::<_, Option<i64>>(3)?,
                    r.get::<_, Option<String>>(4)?,
                ))
            },
        )
        .map(Some)
        .or_else(|e| if e == rusqlite::Error::QueryReturnedNoRows { Ok(None) } else { Err(e) })?;

    let Some((name, encoding, size, align, tier)) = head else { return Ok(None) };

    let mut stmt = conn.prepare(
        "SELECT idx, name, ty, offset FROM struct_fields WHERE struct = ?1 ORDER BY idx",
    )?;
    let fields = stmt
        .query_map([&name], |r| {
            Ok(StructField {
                idx: r.get(0)?,
                name: r.get(1)?,
                ty: r.get(2)?,
                offset: r.get(3)?,
            })
        })?
        .collect::<Result<Vec<_>, _>>()?;

    Ok(Some(StructInfo { name, encoding, size, align, tier, fields }))
}

// ------------------------------------------------------------- POSIX/libc

#[derive(Debug, Serialize)]
pub struct PosixArg {
    pub idx: i64,
    pub ty: String,
}

#[derive(Debug, Serialize)]
pub struct PosixFunction {
    pub name: String,
    pub header: Option<String>,
    pub ret_type: Option<String>,
    pub qualtype: Option<String>,
    pub variadic: bool,
    pub args: Vec<PosixArg>,
    /// AAPCS64 (arm64) register classes — the historical, unqualified pair.
    pub ret_class: Option<String>,
    pub arg_classes: Option<String>,
    /// System V AMD64 (x86_64) register classes for the same signature.
    pub ret_class_x64: Option<String>,
    pub arg_classes_x64: Option<String>,
}

pub fn get_posix_function(conn: &Connection, name: &str) -> Result<Option<PosixFunction>> {
    let head = conn
        .query_row(
            "SELECT name, header, ret_type, qualtype, variadic FROM posix_functions WHERE name = ?1",
            [name],
            |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, Option<String>>(1)?,
                    r.get::<_, Option<String>>(2)?,
                    r.get::<_, Option<String>>(3)?,
                    r.get::<_, i64>(4)?,
                ))
            },
        )
        .map(Some)
        .or_else(|e| if e == rusqlite::Error::QueryReturnedNoRows { Ok(None) } else { Err(e) })?;

    let Some((name, header, ret_type, qualtype, variadic)) = head else { return Ok(None) };

    let mut stmt =
        conn.prepare("SELECT idx, type FROM posix_function_args WHERE name = ?1 ORDER BY idx")?;
    let args = stmt
        .query_map([&name], |r| Ok(PosixArg { idx: r.get(0)?, ty: r.get(1)? }))?
        .collect::<Result<Vec<_>, _>>()?;

    let abi = |table: &str| {
        conn.query_row(
            &format!("SELECT ret_class, arg_classes FROM {table} WHERE name = ?1"),
            [&name],
            |r| Ok((r.get::<_, Option<String>>(0)?, r.get::<_, Option<String>>(1)?)),
        )
        .unwrap_or((None, None))
    };
    let (ret_class, arg_classes) = abi("posix_function_abi");
    let (ret_class_x64, arg_classes_x64) = abi("posix_function_abi_x64");

    Ok(Some(PosixFunction {
        name,
        header,
        ret_type,
        qualtype,
        variadic: variadic != 0,
        args,
        ret_class,
        arg_classes,
        ret_class_x64,
        arg_classes_x64,
    }))
}

pub fn list_posix_functions(conn: &Connection, header: Option<&str>) -> Result<Vec<String>> {
    let mut stmt = if header.is_some() {
        conn.prepare("SELECT name FROM posix_functions WHERE header = ?1 ORDER BY name")?
    } else {
        conn.prepare("SELECT name FROM posix_functions ORDER BY name")?
    };
    let rows = if let Some(h) = header {
        stmt.query_map([h], |r| r.get(0))?.collect::<Result<Vec<String>, _>>()?
    } else {
        stmt.query_map([], |r| r.get(0))?.collect::<Result<Vec<String>, _>>()?
    };
    Ok(rows)
}

// -------------------------------------------------------------------- Search

#[derive(Debug, Serialize)]
pub struct SearchHit {
    pub kind: String,
    pub name: String,
    pub detail: Option<String>,
}

/// Substring search across classes, selectors, structs, posix functions,
/// bs_enums and bs_constants — the "what is this thing" entry point.
pub fn search(conn: &Connection, term: &str, limit: i64) -> Result<Vec<SearchHit>> {
    let pat = format!("%{}%", term);
    let mut hits = Vec::new();

    let mut stmt = conn.prepare(
        "SELECT name, superclass FROM rt_classes WHERE name LIKE ?1 ORDER BY name LIMIT ?2",
    )?;
    for row in stmt.query_map(rusqlite::params![pat, limit], |r| {
        Ok(SearchHit {
            kind: "class".into(),
            name: r.get(0)?,
            detail: r.get::<_, Option<String>>(1)?.map(|s| format!("superclass: {s}")),
        })
    })? {
        hits.push(row?);
    }

    let mut stmt = conn.prepare(
        "SELECT DISTINCT selector FROM rt_methods WHERE selector LIKE ?1 ORDER BY selector LIMIT ?2",
    )?;
    for row in stmt.query_map(rusqlite::params![pat, limit], |r| {
        Ok(SearchHit { kind: "selector".into(), name: r.get(0)?, detail: None })
    })? {
        hits.push(row?);
    }

    let mut stmt =
        conn.prepare("SELECT name FROM structs WHERE name LIKE ?1 ORDER BY name LIMIT ?2")?;
    for row in stmt.query_map(rusqlite::params![pat, limit], |r| {
        Ok(SearchHit { kind: "struct".into(), name: r.get(0)?, detail: None })
    })? {
        hits.push(row?);
    }

    let mut stmt = conn.prepare(
        "SELECT name, header FROM posix_functions WHERE name LIKE ?1 ORDER BY name LIMIT ?2",
    )?;
    for row in stmt.query_map(rusqlite::params![pat, limit], |r| {
        Ok(SearchHit {
            kind: "posix_function".into(),
            name: r.get(0)?,
            detail: r.get::<_, Option<String>>(1)?,
        })
    })? {
        hits.push(row?);
    }

    let mut stmt = conn.prepare(
        "SELECT DISTINCT name, value FROM bs_enums WHERE name LIKE ?1 ORDER BY name LIMIT ?2",
    )?;
    for row in stmt.query_map(rusqlite::params![pat, limit], |r| {
        Ok(SearchHit {
            kind: "enum".into(),
            name: r.get(0)?,
            detail: r.get::<_, Option<String>>(1)?,
        })
    })? {
        hits.push(row?);
    }

    Ok(hits)
}

#[derive(Debug, Serialize, Default)]
pub struct Stats {
    pub classes: i64,
    pub methods: i64,
    pub structs: i64,
    pub posix_functions: i64,
    pub method_abi_rows: i64,
    pub posix_function_abi_rows: i64,
    pub method_abi_x64_rows: i64,
    pub posix_function_abi_x64_rows: i64,
}

pub fn stats(conn: &Connection) -> Result<Stats> {
    let count = |sql: &str| -> Result<i64> { Ok(conn.query_row(sql, [], |r| r.get(0))?) };
    Ok(Stats {
        classes: count("SELECT COUNT(*) FROM rt_classes")?,
        methods: count("SELECT COUNT(*) FROM rt_methods")?,
        structs: count("SELECT COUNT(*) FROM structs")?,
        posix_functions: count("SELECT COUNT(*) FROM posix_functions")?,
        method_abi_rows: count("SELECT COUNT(*) FROM method_abi")?,
        posix_function_abi_rows: count("SELECT COUNT(*) FROM posix_function_abi")?,
        method_abi_x64_rows: count("SELECT COUNT(*) FROM method_abi_x64")?,
        posix_function_abi_x64_rows: count("SELECT COUNT(*) FROM posix_function_abi_x64")?,
    })
}
