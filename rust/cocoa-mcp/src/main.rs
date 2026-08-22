//! cocoa-mcp — MCP server exposing the cocoa_data surface (Cocoa Obj-C
//! runtime + BridgeSupport + curated POSIX/BSD libc, all mirrored into
//! cocoa.sqlite) as tools an agent can call directly, without shelling out
//! to `ccq` or hand-writing SQL.

use std::sync::Mutex;

use rmcp::{
    ErrorData as McpError, ServerHandler, ServiceExt,
    handler::server::{router::tool::ToolRouter, wrapper::Parameters},
    model::{CallToolResult, ContentBlock, Implementation, ServerCapabilities, ServerInfo},
    tool, tool_handler, tool_router,
    transport::stdio,
};
use rusqlite::Connection;
use schemars::JsonSchema;
use serde::Deserialize;

fn ok_json<T: serde::Serialize>(v: &T) -> Result<CallToolResult, McpError> {
    let text = serde_json::to_string_pretty(v)
        .map_err(|e| McpError::internal_error(e.to_string(), None))?;
    Ok(CallToolResult::success(vec![ContentBlock::text(text)]))
}

fn not_found(what: &str) -> Result<CallToolResult, McpError> {
    Ok(CallToolResult::error(vec![ContentBlock::text(format!("not found: {what}"))]))
}

#[derive(Deserialize, JsonSchema)]
struct ClassRequest {
    /// Objective-C class name, e.g. "NSString".
    name: String,
}

#[derive(Deserialize, JsonSchema)]
struct SuperclassChainRequest {
    /// Objective-C class name to start from.
    name: String,
}

#[derive(Deserialize, JsonSchema)]
struct SelectorRequest {
    /// Objective-C selector, e.g. "initWithFrame:" or "count".
    selector: String,
    /// Optional: restrict results to this class.
    class: Option<String>,
}

#[derive(Deserialize, JsonSchema)]
struct StructRequest {
    /// Struct type name, e.g. "CMTime" or "CGRect".
    name: String,
}

#[derive(Deserialize, JsonSchema)]
struct PosixFunctionRequest {
    /// POSIX/BSD libc function name, e.g. "mmap" or "kqueue".
    name: String,
}

#[derive(Deserialize, JsonSchema)]
struct PosixListRequest {
    /// Canonical header to filter by, e.g. "unistd.h". Omit to list all.
    header: Option<String>,
}

#[derive(Deserialize, JsonSchema)]
struct MethodAbiRequest {
    /// Objective-C class name.
    class: String,
    /// Objective-C selector.
    selector: String,
    /// True for a class (metaclass) method, false for an instance method.
    #[serde(default)]
    is_class_method: bool,
    /// "arm64" (AAPCS64), "x64" (System V AMD64), or "both". Defaults to both —
    /// the two ABIs disagree for thousands of sends, so ask for one only when
    /// you know which you are generating code for.
    arch: Option<String>,
}

#[derive(Deserialize, JsonSchema)]
struct SearchRequest {
    /// Substring to search for across classes, selectors, structs, posix
    /// functions and enum constants.
    term: String,
    /// Max hits per category (default 25).
    limit: Option<i64>,
}

#[derive(Clone)]
pub struct CocoaDataServer {
    db: std::sync::Arc<Mutex<Connection>>,
    tool_router: ToolRouter<Self>,
}

impl CocoaDataServer {
    pub fn new(db_path: Option<&str>) -> anyhow::Result<Self> {
        let conn = cocoa_core::open(db_path)?;
        Ok(Self { db: std::sync::Arc::new(Mutex::new(conn)), tool_router: Self::tool_router() })
    }
}

#[tool_router]
impl CocoaDataServer {
    #[tool(description = "Look up an Objective-C class by name: its direct superclass. \
        Use get_superclass_chain for the full ancestry, or list_methods_for_class for its methods.")]
    async fn get_class(
        &self,
        Parameters(req): Parameters<ClassRequest>,
    ) -> Result<CallToolResult, McpError> {
        let conn = self.db.lock().unwrap();
        match cocoa_core::get_class(&conn, &req.name) {
            Ok(Some(c)) => ok_json(&c),
            Ok(None) => not_found(&req.name),
            Err(e) => Err(McpError::internal_error(e.to_string(), None)),
        }
    }

    #[tool(description = "Get the full superclass chain of an Objective-C class, \
        starting from the class itself up to NSObject (or its root).")]
    async fn get_superclass_chain(
        &self,
        Parameters(req): Parameters<SuperclassChainRequest>,
    ) -> Result<CallToolResult, McpError> {
        let conn = self.db.lock().unwrap();
        match cocoa_core::superclass_chain(&conn, &req.name) {
            Ok(chain) => ok_json(&chain),
            Err(e) => Err(McpError::internal_error(e.to_string(), None)),
        }
    }

    #[tool(description = "List every runtime method (instance and class side) \
        declared on a given Objective-C class, with its raw @encode signature.")]
    async fn list_methods_for_class(
        &self,
        Parameters(req): Parameters<ClassRequest>,
    ) -> Result<CallToolResult, McpError> {
        let conn = self.db.lock().unwrap();
        match cocoa_core::methods_for_class(&conn, &req.name) {
            Ok(rows) => ok_json(&rows),
            Err(e) => Err(McpError::internal_error(e.to_string(), None)),
        }
    }

    #[tool(description = "Find every class that responds to a given selector \
        (optionally narrowed to one class), with each method's @encode signature.")]
    async fn find_classes_for_selector(
        &self,
        Parameters(req): Parameters<SelectorRequest>,
    ) -> Result<CallToolResult, McpError> {
        let conn = self.db.lock().unwrap();
        match cocoa_core::classes_for_selector(&conn, &req.selector) {
            Ok(mut rows) => {
                if let Some(c) = req.class {
                    rows.retain(|m| m.class == c);
                }
                ok_json(&rows)
            }
            Err(e) => Err(McpError::internal_error(e.to_string(), None)),
        }
    }

    #[tool(description = "Get the resolved layout of a C struct (member names, \
        byte offsets, size, alignment, tier) by its type name, e.g. CGRect or CMTime.")]
    async fn get_struct(
        &self,
        Parameters(req): Parameters<StructRequest>,
    ) -> Result<CallToolResult, McpError> {
        let conn = self.db.lock().unwrap();
        match cocoa_core::get_struct(&conn, &req.name) {
            Ok(Some(s)) => ok_json(&s),
            Ok(None) => not_found(&req.name),
            Err(e) => Err(McpError::internal_error(e.to_string(), None)),
        }
    }

    #[tool(description = "Get a POSIX/BSD libc function's signature: header, \
        return type, argument types, variadic flag, and ABI register classes for \
        both arm64 (ret_class/arg_classes) and x86_64 (ret_class_x64/arg_classes_x64).")]
    async fn get_posix_function(
        &self,
        Parameters(req): Parameters<PosixFunctionRequest>,
    ) -> Result<CallToolResult, McpError> {
        let conn = self.db.lock().unwrap();
        match cocoa_core::get_posix_function(&conn, &req.name) {
            Ok(Some(f)) => ok_json(&f),
            Ok(None) => not_found(&req.name),
            Err(e) => Err(McpError::internal_error(e.to_string(), None)),
        }
    }

    #[tool(description = "List POSIX/BSD libc function names, optionally filtered \
        to one canonical header (e.g. 'unistd.h', 'sys/mman.h').")]
    async fn list_posix_functions(
        &self,
        Parameters(req): Parameters<PosixListRequest>,
    ) -> Result<CallToolResult, McpError> {
        let conn = self.db.lock().unwrap();
        match cocoa_core::list_posix_functions(&conn, req.header.as_deref()) {
            Ok(names) => ok_json(&names),
            Err(e) => Err(McpError::internal_error(e.to_string(), None)),
        }
    }

    #[tool(description = "Get the register classification of one Objective-C \
        (class, selector) method send, for arm64, x86_64, or both (the `arch` \
        argument; both by default). arm64/AAPCS64 tokens: g=gpr, f=fp, h1..h4=HFA, \
        i1/i2=small int struct, s=sret, b=byref, v=void. x64/System V tokens are \
        per-eightbyte: g=one INTEGER eightbyte, f=one SSE eightbyte, gg/gf/fg/ff=two \
        eightbytes in order, x=x87 long double, s=MEMORY return (hidden pointer in \
        rdi), m=MEMORY argument (copied to the stack), v=void. Each answer also \
        names the msgsend entry point the send must use — x86_64 needs \
        objc_msgSend_stret for an s return and objc_msgSend_fpret for an x return, \
        where arm64 always uses plain objc_msgSend.")]
    async fn get_method_abi(
        &self,
        Parameters(req): Parameters<MethodAbiRequest>,
    ) -> Result<CallToolResult, McpError> {
        let conn = self.db.lock().unwrap();
        let arch = req.arch.as_deref().unwrap_or("both");
        let missing = format!("{}::{}", req.class, req.selector);
        if arch.eq_ignore_ascii_case("both") {
            return match cocoa_core::method_abi_all(
                &conn, &req.class, &req.selector, req.is_class_method,
            ) {
                Ok(rows) if rows.is_empty() => not_found(&missing),
                Ok(rows) => ok_json(&rows),
                Err(e) => Err(McpError::internal_error(e.to_string(), None)),
            };
        }
        let Some(a) = cocoa_core::Arch::parse(arch) else {
            return Ok(CallToolResult::error(vec![ContentBlock::text(format!(
                "unknown arch {arch:?}: want arm64, x64, or both"
            ))]));
        };
        match cocoa_core::method_abi(&conn, &req.class, &req.selector, req.is_class_method, a) {
            Ok(Some(m)) => ok_json(&m),
            Ok(None) => not_found(&missing),
            Err(e) => Err(McpError::internal_error(e.to_string(), None)),
        }
    }

    #[tool(description = "Substring search across Objective-C classes, selectors, \
        resolved structs, POSIX/BSD functions, and BridgeSupport enum constants. \
        The general-purpose \"what is this thing / where do I look\" entry point.")]
    async fn search(
        &self,
        Parameters(req): Parameters<SearchRequest>,
    ) -> Result<CallToolResult, McpError> {
        let conn = self.db.lock().unwrap();
        match cocoa_core::search(&conn, &req.term, req.limit.unwrap_or(25)) {
            Ok(hits) => ok_json(&hits),
            Err(e) => Err(McpError::internal_error(e.to_string(), None)),
        }
    }

    #[tool(description = "Row counts for every table this server serves \
        (classes, methods, structs, posix functions, ABI rows) — a quick health check.")]
    async fn stats(&self) -> Result<CallToolResult, McpError> {
        let conn = self.db.lock().unwrap();
        match cocoa_core::stats(&conn) {
            Ok(s) => ok_json(&s),
            Err(e) => Err(McpError::internal_error(e.to_string(), None)),
        }
    }
}

#[tool_handler]
impl ServerHandler for CocoaDataServer {
    fn get_info(&self) -> ServerInfo {
        ServerInfo::new(ServerCapabilities::builder().enable_tools().build())
            .with_server_info(Implementation::from_build_env())
            .with_instructions(
                "Query cocoa_data: a SQLite mirror of the macOS Objective-C runtime \
                 (classes, methods, resolved struct layouts) plus a curated POSIX/BSD \
                 libc surface, both classified for two ABIs: arm64/AAPCS64 and \
                 x86_64/System V. They genuinely disagree — an NSRect return is four \
                 float registers on arm64 but an sret through objc_msgSend_stret on \
                 x86_64 — so never carry an answer from one arch over to the other. \
                 Start with `search` if you don't know the exact name; otherwise use \
                 the specific get_/list_ tools.",
            )
    }
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let db_path = std::env::var("COCOA_DATA_DB").ok();
    let server = CocoaDataServer::new(db_path.as_deref())?;
    let service = server.serve(stdio()).await?;
    service.waiting().await?;
    Ok(())
}
