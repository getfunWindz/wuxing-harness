//! MCP stdio 客户端（原生 JSON-RPC 2.0 over newline-delimited stdio）。
//!
//! 镜像 Python `wuxing/tools/mcp_bridge.py` + `mcp` SDK stdio 传输语义：
//! 行帧 JSON（UTF-8，`\n` 分隔）；initialize（协议版本门）→
//! `notifications/initialized` → tools/list / tools/call；
//! content 文本按 `\n` 连接；`isError` 不抛（镜像 `McpToolAdapter`）。
//! 边界（ADR §14）：streamable-http 未实现（可见错误）；非 text content 不镜像。
use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::time::{Duration, Instant};

use serde_json::{json, Value};

use crate::mcp_policy::{env_for, transport_of, validate_server_name};

pub const PROTOCOL_VERSION: &str = "2025-11-25";
pub const SUPPORTED_PROTOCOL_VERSIONS: [&str; 4] = [
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
];
pub const CLIENT_NAME: &str = "wuxing";
pub const CLIENT_VERSION: &str = "1.0";

#[derive(Clone, Debug)]
pub struct McpServerConfig {
    pub name: String,
    pub command: String,
    pub args: Vec<String>,
    pub url: String,
    pub env: BTreeMap<String, String>,
    pub permissions: BTreeMap<String, bool>,
}

impl McpServerConfig {
    pub fn new(name: &str, command: &str, args: Vec<String>) -> Result<Self, String> {
        validate_server_name(name)?;
        Ok(Self {
            name: name.to_string(),
            command: command.to_string(),
            args,
            url: String::new(),
            env: BTreeMap::new(),
            permissions: BTreeMap::new(),
        })
    }
}

#[derive(Clone, Debug)]
pub struct McpTool {
    pub name: String,
    pub description: String,
    pub input_schema: Value,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct McpError {
    pub kind: &'static str,
    pub message: String,
}

impl McpError {
    pub fn mcp(message: impl Into<String>) -> Self {
        Self {
            kind: "McpError",
            message: message.into(),
        }
    }

    pub fn runtime(message: impl Into<String>) -> Self {
        Self {
            kind: "RuntimeError",
            message: message.into(),
        }
    }

    pub fn os(message: impl Into<String>) -> Self {
        Self {
            kind: "OSError",
            message: message.into(),
        }
    }

    pub fn timeout() -> Self {
        Self {
            kind: "Timeout",
            message: "timeout".to_string(),
        }
    }
}

pub struct McpStdioClient {
    child: Child,
    stdin: Option<ChildStdin>,
    rx: Receiver<String>,
    next_id: i64,
    server_name: String,
}

impl std::fmt::Debug for McpStdioClient {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("McpStdioClient")
            .field("server_name", &self.server_name)
            .finish()
    }
}

impl McpStdioClient {
    pub fn connect(
        cfg: &McpServerConfig,
        base_env: &BTreeMap<String, String>,
        timeout: f64,
    ) -> Result<Self, McpError> {
        validate_server_name(&cfg.name).map_err(McpError::runtime)?;
        if transport_of(&cfg.url) != "stdio" {
            return Err(McpError::runtime(
                "streamable-http 传输未实现（Phase 1 仅 stdio；B5=C 后置）",
            ));
        }
        let env = env_for(base_env, &cfg.env);
        let mut child = Command::new(&cfg.command)
            .args(&cfg.args)
            .env_clear()
            .envs(&env)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| McpError::os(format!("{e}")))?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| McpError::os("stdout 不可用"))?;
        let stdin = child
            .stdin
            .take()
            .ok_or_else(|| McpError::os("stdin 不可用"))?;
        let (tx, rx) = mpsc::channel::<String>();
        std::thread::spawn(move || {
            let reader = BufReader::new(stdout);
            for line in reader.lines() {
                let line = match line {
                    Ok(l) => l,
                    Err(_) => break,
                };
                if tx.send(line).is_err() {
                    break;
                }
            }
        });
        let mut client = Self {
            child,
            stdin: Some(stdin),
            rx,
            next_id: 1,
            server_name: cfg.name.clone(),
        };
        client.initialize(timeout)?;
        Ok(client)
    }

    fn write_line(&mut self, msg: &Value) -> Result<(), McpError> {
        let line = serde_json::to_string(msg).map_err(|e| McpError::mcp(e.to_string()))?;
        let name = self.server_name.clone();
        let stdin = self
            .stdin
            .as_mut()
            .ok_or_else(|| McpError::mcp(format!("MCP 服务器 {name} 连接已关闭")))?;
        writeln!(stdin, "{line}")
            .and_then(|_| stdin.flush())
            .map_err(|e| McpError::mcp(format!("MCP 服务器 {name} 连接已关闭：{e}")))
    }

    fn notify(&mut self, method: &str) -> Result<(), McpError> {
        let msg = json!({"jsonrpc": "2.0", "method": method});
        self.write_line(&msg)
    }

    fn request(&mut self, method: &str, params: Value, timeout: f64) -> Result<Value, McpError> {
        let id = self.next_id;
        self.next_id += 1;
        let msg = json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params});
        self.write_line(&msg)?;
        let deadline = Instant::now() + Duration::from_secs_f64(timeout.max(0.0));
        loop {
            let now = Instant::now();
            if now >= deadline {
                return Err(McpError::timeout());
            }
            match self.rx.recv_timeout(deadline - now) {
                Ok(line) => {
                    let v: Value = match serde_json::from_str(&line) {
                        Ok(v) => v,
                        Err(_) => continue,
                    };
                    if v.get("id").and_then(|x| x.as_i64()) != Some(id) {
                        continue; // 通知或无关响应
                    }
                    if let Some(err) = v.get("error") {
                        let msg = err
                            .get("message")
                            .and_then(|m| m.as_str())
                            .unwrap_or("")
                            .to_string();
                        return Err(McpError::mcp(msg));
                    }
                    return Ok(v.get("result").cloned().unwrap_or(Value::Null));
                }
                Err(RecvTimeoutError::Timeout) => return Err(McpError::timeout()),
                Err(RecvTimeoutError::Disconnected) => {
                    return Err(McpError::mcp(format!(
                        "MCP 服务器 {} 连接已关闭",
                        self.server_name
                    )));
                }
            }
        }
    }

    fn initialize(&mut self, timeout: f64) -> Result<(), McpError> {
        let params = json!({
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": CLIENT_NAME, "version": CLIENT_VERSION},
        });
        let result = self.request("initialize", params, timeout)?;
        let version = result
            .get("protocolVersion")
            .and_then(|v| v.as_str())
            .unwrap_or("");
        if !SUPPORTED_PROTOCOL_VERSIONS.contains(&version) {
            return Err(McpError::runtime(format!(
                "Unsupported protocol version from the server: {version}"
            )));
        }
        self.notify("notifications/initialized")
    }

    pub fn list_tools(&mut self, timeout: f64) -> Result<Vec<McpTool>, McpError> {
        let result = self.request("tools/list", json!({}), timeout)?;
        let arr = result
            .get("tools")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        Ok(arr
            .iter()
            .map(|t| McpTool {
                name: t
                    .get("name")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string(),
                description: t
                    .get("description")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string(),
                input_schema: t
                    .get("inputSchema")
                    .cloned()
                    .unwrap_or_else(|| json!({})),
            })
            .collect())
    }

    pub fn call_tool(
        &mut self,
        tool: &str,
        args: &Value,
        timeout: f64,
    ) -> Result<String, McpError> {
        let arguments = if args.is_null() {
            json!({})
        } else {
            args.clone()
        };
        let result = self.request(
            "tools/call",
            json!({"name": tool, "arguments": arguments}),
            timeout,
        )?;
        let content = result
            .get("content")
            .and_then(|v| v.as_array())
            .cloned()
            .unwrap_or_default();
        let parts: Vec<String> = content
            .iter()
            .map(|c| match c.get("text").and_then(|t| t.as_str()) {
                Some(t) => t.to_string(),
                None => c.to_string(),
            })
            .collect();
        // isError 不抛：镜像 Python McpToolAdapter（直接取 content 文本）
        Ok(parts.join("\n"))
    }

    pub fn close(&mut self) {
        self.stdin.take(); // 关闭 stdin 管道（MCP stdio 关停序列）
        let deadline = Instant::now() + Duration::from_secs(2);
        loop {
            match self.child.try_wait() {
                Ok(Some(_)) => break,
                Ok(None) => {
                    if Instant::now() >= deadline {
                        crate::bash::kill_tree(&mut self.child);
                        let _ = self.child.wait();
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(20));
                }
                Err(_) => {
                    crate::bash::kill_tree(&mut self.child);
                    let _ = self.child.wait();
                    break;
                }
            }
        }
    }
}

impl Drop for McpStdioClient {
    fn drop(&mut self) {
        self.close();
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
            "wuxing-mcp-fixture-{tag}-{}-{seq}",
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

    fn cfg_for(tag: &str, extra: &[&str]) -> McpServerConfig {
        let path = fixture_path(tag);
        let mut args = vec!["-u".to_string(), path.display().to_string()];
        args.extend(extra.iter().map(|s| s.to_string()));
        McpServerConfig::new("probe", "python", args).unwrap()
    }

    #[test]
    fn list_tools_reads_fixture_tools() {
        let cfg = cfg_for("list", &[]);
        let mut c = McpStdioClient::connect(&cfg, &base_env(), 10.0).unwrap();
        let tools = c.list_tools(10.0).unwrap();
        let names: Vec<&str> = tools.iter().map(|t| t.name.as_str()).collect();
        assert_eq!(names, vec!["echo", "multi", "boom", "slow", "getenv"]);
        assert_eq!(tools[0].description, "回声工具");
        assert_eq!(tools[0].input_schema["required"][0], "text");
        assert_eq!(tools[1].input_schema, json!({"type": "object"}));
        c.close();
    }

    #[test]
    fn call_tool_text_multi_and_is_error() {
        let cfg = cfg_for("call", &[]);
        let mut c = McpStdioClient::connect(&cfg, &base_env(), 10.0).unwrap();
        assert_eq!(
            c.call_tool("echo", &json!({"text": "hi"}), 10.0).unwrap(),
            "echo: hi"
        );
        assert_eq!(
            c.call_tool("multi", &json!({}), 10.0).unwrap(),
            "part1\npart2"
        );
        // isError 不抛：镜像 Python McpToolAdapter（status=ok + 文本内容）
        assert_eq!(
            c.call_tool("boom", &json!({}), 10.0).unwrap(),
            "boom: failed"
        );
        c.close();
    }

    #[test]
    fn call_tool_unknown_returns_mcp_error() {
        let cfg = cfg_for("unknown", &[]);
        let mut c = McpStdioClient::connect(&cfg, &base_env(), 10.0).unwrap();
        let err = c.call_tool("nope", &json!({}), 10.0).unwrap_err();
        assert_eq!(err.kind, "McpError");
        assert_eq!(err.message, "Unknown tool: nope");
        c.close();
    }

    #[test]
    fn call_tool_slow_times_out() {
        let cfg = cfg_for("slow", &[]);
        let mut c = McpStdioClient::connect(&cfg, &base_env(), 10.0).unwrap();
        let err = c.call_tool("slow", &json!({}), 0.3).unwrap_err();
        assert_eq!(err.kind, "Timeout");
        c.close();
    }

    #[test]
    fn bad_protocol_version_is_rejected() {
        let cfg = cfg_for("badver", &["--bad-version"]);
        let err = McpStdioClient::connect(&cfg, &base_env(), 10.0).unwrap_err();
        assert_eq!(err.kind, "RuntimeError");
        assert_eq!(
            err.message,
            "Unsupported protocol version from the server: 1999-01-01"
        );
    }

    #[test]
    fn child_env_is_scrubbed_and_declared_opt_in() {
        let mut base = base_env();
        base.insert("PARITY_PLAIN".to_string(), "plain".to_string());
        base.insert("PARITY_TOKEN".to_string(), "tok".to_string());
        base.insert("WUXING_X".to_string(), "1".to_string());
        let mut cfg = cfg_for("env", &[]);
        cfg.env.insert("FOO".to_string(), "PARITY_PLAIN".to_string());
        let mut c = McpStdioClient::connect(&cfg, &base, 10.0).unwrap();
        assert_eq!(
            c.call_tool("getenv", &json!({"key": "FOO"}), 10.0).unwrap(),
            "env:FOO=plain"
        );
        assert_eq!(
            c.call_tool("getenv", &json!({"key": "PARITY_PLAIN"}), 10.0)
                .unwrap(),
            "env:PARITY_PLAIN=plain"
        );
        assert_eq!(
            c.call_tool("getenv", &json!({"key": "PARITY_TOKEN"}), 10.0)
                .unwrap(),
            "env:PARITY_TOKEN="
        );
        assert_eq!(
            c.call_tool("getenv", &json!({"key": "WUXING_X"}), 10.0)
                .unwrap(),
            "env:WUXING_X="
        );
        c.close();
    }

    #[test]
    fn streamable_http_fails_visible() {
        let mut cfg = McpServerConfig::new("probe", "python", vec![]).unwrap();
        cfg.url = "http://127.0.0.1:1/mcp".to_string();
        let err = McpStdioClient::connect(&cfg, &base_env(), 2.0).unwrap_err();
        assert_eq!(err.kind, "RuntimeError");
        assert!(err.message.contains("streamable-http"), "{}", err.message);
    }

    #[test]
    fn exited_server_fails_visible() {
        let cfg = McpServerConfig::new(
            "probe",
            "python",
            vec!["-c".to_string(), "import sys; sys.exit(0)".to_string()],
        )
        .unwrap();
        let err = McpStdioClient::connect(&cfg, &base_env(), 2.0).unwrap_err();
        assert!(
            ["McpError", "OSError", "RuntimeError"].contains(&err.kind),
            "kind={} msg={}",
            err.kind,
            err.message
        );
    }
}
