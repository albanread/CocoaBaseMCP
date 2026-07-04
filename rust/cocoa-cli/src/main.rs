//! ccq — command-line query tool over cocoa.sqlite (Cocoa Obj-C surface +
//! curated POSIX/BSD libc surface). Thin CLI over `cocoa-core`; every
//! subcommand prints JSON by default so it composes with `jq`.

use anyhow::{Context, Result};
use clap::{Args, Parser, Subcommand};

#[derive(Parser)]
#[command(name = "ccq", version, about = "Query cocoa_data (Cocoa + POSIX/BSD surface)")]
struct Cli {
    /// Path to cocoa.sqlite (else $COCOA_DATA_DB, else ./cocoa.sqlite)
    #[arg(long, global = true)]
    db: Option<String>,

    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand)]
enum Cmd {
    /// Look up an Objective-C class: superclass, and optionally its methods.
    Class(ClassArgs),
    /// Look up an Objective-C selector: every class that responds to it.
    Method(MethodArgs),
    /// Look up a resolved struct layout (fields, offsets, size, tier).
    Struct { name: String },
    /// Look up a POSIX/BSD libc function: signature, args, ABI classes.
    Posix(PosixArgs),
    /// Look up AAPCS64 ABI register classification.
    Abi {
        #[command(subcommand)]
        target: AbiCmd,
    },
    /// Substring search across classes, selectors, structs, posix functions, enums.
    Search {
        term: String,
        #[arg(long, default_value_t = 25)]
        limit: i64,
    },
    /// Print row counts for each table this tool serves.
    Stats,
}

#[derive(Args)]
struct ClassArgs {
    name: String,
    /// Also list every rt_methods row for this class.
    #[arg(long)]
    methods: bool,
    /// Print the full superclass chain instead of just the direct superclass.
    #[arg(long)]
    chain: bool,
}

#[derive(Args)]
struct MethodArgs {
    selector: String,
    /// Restrict to one class.
    #[arg(long)]
    class: Option<String>,
}

#[derive(Args)]
struct PosixArgs {
    name: String,
    /// List all functions under a header instead (e.g. unistd.h); name is ignored.
    #[arg(long)]
    list_header: bool,
}

#[derive(Subcommand)]
enum AbiCmd {
    /// ABI for an Obj-C method: `ccq abi method NSString stringWithFormat: --class-method`
    Method { class: String, selector: String, #[arg(long)]class_method: bool },
    /// ABI for a POSIX/libc function.
    Posix { name: String },
}

fn print_json<T: serde::Serialize>(v: &T) -> Result<()> {
    println!("{}", serde_json::to_string_pretty(v)?);
    Ok(())
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let conn = cocoa_core::open(cli.db.as_deref()).context("opening cocoa.sqlite")?;

    match cli.cmd {
        Cmd::Class(a) => {
            if a.chain {
                let chain = cocoa_core::superclass_chain(&conn, &a.name)?;
                print_json(&chain)?;
            } else {
                let class = cocoa_core::get_class(&conn, &a.name)?;
                match class {
                    None => anyhow::bail!("no such class: {}", a.name),
                    Some(c) => print_json(&c)?,
                }
            }
            if a.methods {
                let methods = cocoa_core::methods_for_class(&conn, &a.name)?;
                print_json(&methods)?;
            }
        }
        Cmd::Method(a) => {
            let mut hits = cocoa_core::classes_for_selector(&conn, &a.selector)?;
            if let Some(c) = a.class {
                hits.retain(|m| m.class == c);
            }
            print_json(&hits)?;
        }
        Cmd::Struct { name } => match cocoa_core::get_struct(&conn, &name)? {
            None => anyhow::bail!("no such struct: {name}"),
            Some(s) => print_json(&s)?,
        },
        Cmd::Posix(a) => {
            if a.list_header {
                let names = cocoa_core::list_posix_functions(&conn, Some(&a.name))?;
                print_json(&names)?;
            } else {
                match cocoa_core::get_posix_function(&conn, &a.name)? {
                    None => anyhow::bail!("no such posix function: {}", a.name),
                    Some(f) => print_json(&f)?,
                }
            }
        }
        Cmd::Abi { target } => match target {
            AbiCmd::Method { class, selector, class_method } => {
                match cocoa_core::method_abi(&conn, &class, &selector, class_method)? {
                    None => anyhow::bail!("no ABI row for {class} {selector} (is_class={class_method})"),
                    Some(m) => print_json(&m)?,
                }
            }
            AbiCmd::Posix { name } => match cocoa_core::get_posix_function(&conn, &name)? {
                None => anyhow::bail!("no such posix function: {name}"),
                Some(f) => print_json(&serde_json::json!({
                    "name": f.name, "ret_class": f.ret_class, "arg_classes": f.arg_classes
                }))?,
            },
        },
        Cmd::Search { term, limit } => {
            let hits = cocoa_core::search(&conn, &term, limit)?;
            print_json(&hits)?;
        }
        Cmd::Stats => {
            print_json(&cocoa_core::stats(&conn)?)?;
        }
    }
    Ok(())
}
