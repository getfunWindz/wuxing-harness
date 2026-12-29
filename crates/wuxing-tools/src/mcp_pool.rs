//! MCP 连接池 + 工具适配器（镜像 Python `wuxing/tools/mcp_bridge.py`：
//! `McpConnectionPool` / `McpToolAdapter` / `load_mcp_tools`）。
//!
//! 语义：同 server 连接复用（initialize 一次）；失败 → 预算 `on_failure`
//! → 关连接 → 退避 → 重连重试一次；attempt ≥ 10 卸载（显式可见）；
//! Timeout 直接上抛（对应 Python `asyncio.wait_for` 在 `call_tool` 外层）。
use std::collections::BTreeMap;

use serde_json::{json, Value};

use crate::mcp_client::{McpError, McpServerConfig, McpStdioClient, McpTool};
use crate::mcp_policy::{
    adapter_error, mcp_tool_name, timeout_error, unloaded_error, ReconnectBudget,
};
use crate::tools::ToolResult;

pub struct McpPool {
    entries: BTreeMap<String, PoolEntry>,
    base_env: BTreeMap<String, String>,
}

struct PoolEntry {
    conn: Option<McpStdioClient>,
    broken: bool,
    connections: u32,
    calls: u32,
    budget: ReconnectBudget,
}

impl PoolEntry {
    fn new() -> Self {
        Self {
            conn: None,
            broken: false,
            connections: 0,
            calls: 0,
            budget: ReconnectBudget::new(),
        }
    }
}

impl McpPool {
    pub fn new(base_env: BTreeMap<String, String>) -> Self {
        Self {
            entries: BTreeMap::new(),
            base_env,
        }
    }

    pub fn stats(&self) -> Value {
        let mut obj = serde_json::Map::new();
        for (name, e) in &self.entries {
            obj.insert(
                name.clone(),
                json!({"connections": e.connections, "calls": e.calls}),
            );
        }
        Value::Object(obj)
    }

    pub fn close_all(&mut self) {
        for e in self.entries.values_mut() {
            e.conn.take();
            e.broken = true;
        }
    }

    pub fn call_tool(
        &mut self,
        cfg: &McpServerConfig,
        tool: &str,
        args: &Value,
        timeout: f64,
    ) -> Result<String, McpError> {
        let pool = self;
        let entry = pool
            .entries
            .entry(cfg.name.clone())
            .or_insert_with(PoolEntry::new);
        if entry.budget.unloaded {
            return Err(McpError::runtime(unloaded_error(&cfg.name)));
        }
        let now = now_secs();
        if !entry.budget.gate(now) {
            let wait = entry.budget.next_at - now;
            if wait > 0.0 {
                std::thread::sleep(std::time::Duration::from_secs_f64(wait));
            }
        }
        let base_env = pool.base_env.clone();
        match call_or_reconnect(entry, cfg, &base_env, tool, args, timeout) {
            Ok(out) => {
                entry.budget.on_success();
                Ok(out)
            }
            Err(e) if e.kind == "Timeout" => {
                // 镜像 Python：asyncio.wait_for 在 call_tool 外层——超时不触发预算/重试
                entry.conn.take();
                entry.broken = true;
                Err(e)
            }
            Err(_) => {
                let wait = entry.budget.on_failure(now_secs());
                if entry.budget.unloaded {
                    return Err(McpError::runtime(unloaded_error(&cfg.name)));
                }
                entry.conn.take();
                entry.broken = true;
                if wait > 0.0 {
                    std::thread::sleep(std::time::Duration::from_secs_f64(wait));
                }
                let out = call_or_reconnect(entry, cfg, &base_env, tool, args, timeout)?;
                entry.budget.on_success();
                Ok(out)
            }
        }
    }
}

fn now_secs() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

fn call_or_reconnect(
    entry: &mut PoolEntry,
    cfg: &McpServerConfig,
    base_env: &BTreeMap<String, String>,
    tool: &str,
    args: &Value,
    timeout: f64,
) -> Result<String, McpError> {
    if entry.conn.is_none() || entry.broken {
        let client = McpStdioClient::connect(cfg, base_env, timeout)?;
        entry.conn = Some(client);
        entry.broken = false;
        entry.connections += 1;
    }
    entry.calls += 1;
    match entry.conn.as_mut() {
        Some(c) => c.call_tool(tool, args, timeout),
        None => Err(McpError::runtime("MCP 连接不可用")),
    }
}

pub fn list_tools(
    cfg: &McpServerConfig,
    base_env: &BTreeMap<String, String>,
    timeout: f64,
) -> Result<Vec<McpTool>, McpError> {
    let mut client = McpStdioClient::connect(cfg, base_env, timeout)?;
    let tools = client.list_tools(timeout);
    client.close();
    tools
}

pub fn load_mcp_tools(
    configs: &[McpServerConfig],
    base_env: &BTreeMap<String, String>,
    timeout: f64,
) -> Vec<(String, McpTool)> {
    let mut out = Vec::new();
    for cfg in configs {
        if let Ok(tools) = list_tools(cfg, base_env, timeout) {
            for t in tools {
                out.push((cfg.name.clone(), t));
            }
        }
    }
    out
}

pub fn execute_tool(
    pool: &mut McpPool,
    cfg: &McpServerConfig,
    tool: &str,
    args: &Value,
    timeout: f64,
) -> ToolResult {
    let tool_name = match mcp_tool_name(&cfg.name, tool) {
        Ok(n) => n,
        Err(e) => return ToolResult::error("mcp", e),
    };
    match pool.call_tool(cfg, tool, args, timeout) {
        Ok(content) => ToolResult::ok(&tool_name, content),
        Err(e) if e.kind == "Timeout" => {
            ToolResult::error(&tool_name, timeout_error(&cfg.name, tool, timeout))
        }
        Err(e) => ToolResult::error(
            &tool_name,
            adapter_error(&cfg.name, tool, e.kind, &e.message),
        ),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicUsize, Ordering};

    static SEQ: AtomicUsize = AtomicUsize::new(0);
    const FIXTURE: &str = include_str!("mcp_fixture_server.py");

    fn fixture_path(tag: &str) -> PathBuf {
        let seq = SEQ.fetch_add(1, Ordering::SeqCst);
        let mut dir = std::env::temp_dir();
        dir.push(format!(
            "wuxing-mcp-pool-{tag}-{}-{seq}",
            std::process::id()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("mcp_fixture_server.py");
        std::fs::write(&path, FIXTURE).unwrap();
        path
    }

    fn base_env() -> BTreeMap<String, String> {
        std::env::vars().collect()
    }

    fn cfg_for(name: &str, tag: &str, extra: &[&str]) -> McpServerConfig {
        let path = fixture_path(tag);
        let mut args = vec!["-u".to_string(), path.display().to_string()];
        args.extend(extra.iter().map(|s| s.to_string()));
        McpServerConfig::new(name, "python", args).unwrap()
    }

    #[test]
    fn pool_reuses_connection() {
        let cfg = cfg_for("probe", "reuse", &[]);
        let mut pool = McpPool::new(base_env());
        let r1 = execute_tool(&mut pool, &cfg, "echo", &json!({"text": "hi"}), 10.0);
        assert_eq!(r1.status, "ok", "{}", r1.error);
        assert_eq!(r1.content, "echo: hi");
        assert_eq!(r1.tool_name, "mcp__probe__echo");
        let r2 = execute_tool(&mut pool, &cfg, "echo", &json!({"text": "yo"}), 10.0);
        assert_eq!(r2.status, "ok");
        assert_eq!(r2.content, "echo: yo");
        let stats = pool.stats();
        assert_eq!(stats["probe"]["connections"], 1);
        assert_eq!(stats["probe"]["calls"], 2);
        pool.close_all();
    }

    #[test]
    fn unknown_tool_errors_and_reconnects_once() {
        let cfg = cfg_for("probe", "unknown", &[]);
        let mut pool = McpPool::new(base_env());
        let r = execute_tool(&mut pool, &cfg, "nope", &json!({}), 10.0);
        assert_eq!(r.status, "error");
        assert_eq!(r.error, "mcp probe.nope: McpError: Unknown tool: nope");
        assert_eq!(r.tool_name, "mcp__probe__nope");
        let stats = pool.stats();
        assert_eq!(stats["probe"]["connections"], 2);
        assert_eq!(stats["probe"]["calls"], 2);
        pool.close_all();
    }

    #[test]
    fn slow_tool_reports_timeout_text() {
        let cfg = cfg_for("probe", "slow", &[]);
        let mut pool = McpPool::new(base_env());
        let r = execute_tool(&mut pool, &cfg, "slow", &json!({}), 0.3);
        assert_eq!(r.status, "error");
        assert_eq!(r.error, "mcp probe.slow: timeout after 0.3s");
        pool.close_all();
    }

    #[test]
    fn unloaded_budget_errors_visible() {
        let cfg = cfg_for("probe", "unload", &[]);
        let mut pool = McpPool::new(base_env());
        pool.entries
            .entry("probe".to_string())
            .or_insert_with(PoolEntry::new)
            .budget
            .unloaded = true;
        let r = execute_tool(&mut pool, &cfg, "echo", &json!({"text": "hi"}), 10.0);
        assert_eq!(r.status, "error");
        assert_eq!(
            r.error,
            "mcp probe.echo: RuntimeError: MCP 服务器 probe 不可用（重试上限——已卸载）"
        );
    }

    #[test]
    fn list_tools_ok_and_bad_version() {
        let env = base_env();
        let cfg = cfg_for("probe", "list", &[]);
        let tools = list_tools(&cfg, &env, 10.0).unwrap();
        assert_eq!(tools.len(), 5);
        assert_eq!(tools[0].name, "echo");
        let bad = cfg_for("bad", "listbad", &["--bad-version"]);
        let err = list_tools(&bad, &env, 10.0).unwrap_err();
        assert_eq!(err.kind, "RuntimeError");
        assert_eq!(
            err.message,
            "Unsupported protocol version from the server: 1999-01-01"
        );
    }

    #[test]
    fn load_mcp_tools_skips_broken_server() {
        let env = base_env();
        let bad = cfg_for("bad", "loadbad", &["--bad-version"]);
        let good = cfg_for("probe", "loadgood", &[]);
        let loaded = load_mcp_tools(&[bad, good], &env, 10.0);
        assert_eq!(loaded.len(), 5);
        assert!(loaded.iter().all(|(server, _)| server == "probe"));
    }
}
