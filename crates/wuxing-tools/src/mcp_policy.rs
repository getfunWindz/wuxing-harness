//! MCP 协议策略纯函数（镜像 Python `wuxing/tools/mcp_bridge.py` 的策略面）：
//! 命名契约 / 传输推断 / 环境擦洗 / 重连退避预算 / 权限派生 / 错误文案。
use std::collections::BTreeMap;

pub const BACKOFF_BASE_MS: i64 = 500;
pub const BACKOFF_MAX_MS: i64 = 30_000;
pub const MAX_ATTEMPTS: i64 = 10;
pub const PERM_KEYS: [&str; 5] = ["read", "write", "execute", "network", "destructive"];

pub fn py_float(v: f64) -> String {
    if v.is_finite() && v == v.trunc() {
        format!("{:.1}", v)
    } else {
        format!("{}", v)
    }
}

pub fn validate_server_name(name: &str) -> Result<(), String> {
    let valid = !name.is_empty()
        && name.len() <= 32
        && name
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-');
    if valid {
        Ok(())
    } else {
        Err(format!(
            "非法 MCP 服务器名：{}（需 [A-Za-z0-9_-]{{1,32}}）",
            crate::skills::py_repr_str(name)
        ))
    }
}

pub fn mcp_tool_name(server: &str, tool: &str) -> Result<String, String> {
    validate_server_name(server)?;
    Ok(format!("mcp__{server}__{tool}"))
}

pub fn transport_of(url: &str) -> &'static str {
    if url.starts_with("http://") || url.starts_with("https://") {
        "streamable-http"
    } else {
        "stdio"
    }
}

fn is_secret_key(key: &str) -> bool {
    let up = key.to_uppercase();
    up.contains("KEY") || up.contains("PASSWORD") || up.contains("SECRET") || up.contains("TOKEN")
}

pub fn scrub_env(base: &BTreeMap<String, String>) -> BTreeMap<String, String> {
    base.iter()
        .filter(|(k, _)| !is_secret_key(k) && !k.starts_with("WUXING_"))
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect()
}

pub fn env_for(
    base: &BTreeMap<String, String>,
    declared: &BTreeMap<String, String>,
) -> BTreeMap<String, String> {
    let mut out = scrub_env(base);
    for (k, var) in declared {
        let val = base.get(var).cloned().unwrap_or_default();
        out.insert(k.clone(), val);
    }
    out
}

pub fn backoff_ms(attempt: i64) -> i64 {
    let attempt = attempt.max(1);
    let exp = (attempt - 1).min(30) as u32;
    BACKOFF_BASE_MS
        .saturating_mul(1i64 << exp)
        .min(BACKOFF_MAX_MS)
}

pub fn should_unload(attempt: i64) -> bool {
    attempt >= MAX_ATTEMPTS
}

#[derive(Clone, Debug)]
pub struct ReconnectBudget {
    pub attempts: i64,
    pub next_at: f64,
    pub unloaded: bool,
}

impl Default for ReconnectBudget {
    fn default() -> Self {
        Self::new()
    }
}

impl ReconnectBudget {
    pub fn new() -> Self {
        Self {
            attempts: 0,
            next_at: 0.0,
            unloaded: false,
        }
    }

    pub fn on_failure(&mut self, now: f64) -> f64 {
        self.attempts += 1;
        if should_unload(self.attempts) {
            self.unloaded = true;
            return 0.0;
        }
        let wait = backoff_ms(self.attempts) as f64 / 1000.0;
        self.next_at = now + wait;
        wait
    }

    pub fn on_success(&mut self) {
        self.attempts = 0;
        self.next_at = 0.0;
    }

    pub fn gate(&self, now: f64) -> bool {
        !self.unloaded && now >= self.next_at
    }
}

pub fn tool_permission(declared: &BTreeMap<String, bool>) -> BTreeMap<String, bool> {
    let mut out = BTreeMap::new();
    for k in PERM_KEYS {
        out.insert(k.to_string(), declared.get(k).copied().unwrap_or(false));
    }
    out
}

pub fn timeout_error(server: &str, tool: &str, timeout: f64) -> String {
    format!("mcp {server}.{tool}: timeout after {}s", py_float(timeout))
}

pub fn adapter_error(server: &str, tool: &str, kind: &str, msg: &str) -> String {
    format!("mcp {server}.{tool}: {kind}: {msg}")
}

pub fn unloaded_error(name: &str) -> String {
    format!("MCP 服务器 {name} 不可用（重试上限——已卸载）")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn map(pairs: &[(&str, &str)]) -> BTreeMap<String, String> {
        pairs
            .iter()
            .map(|(k, v)| (k.to_string(), v.to_string()))
            .collect()
    }

    #[test]
    fn server_name_validation() {
        assert_eq!(validate_server_name("echo"), Ok(()));
        assert_eq!(validate_server_name("a-b_C9"), Ok(()));
        assert_eq!(validate_server_name(&"a".repeat(32)), Ok(()));
        for bad in ["", "bad name", "中文", &"a".repeat(33), "a.b", "a/b"] {
            let err = validate_server_name(bad).unwrap_err();
            assert!(
                err.starts_with("非法 MCP 服务器名：") && err.contains("（需 [A-Za-z0-9_-]{1,32}）"),
                "{bad:?} -> {err}"
            );
        }
        assert_eq!(
            validate_server_name("bad name").unwrap_err(),
            "非法 MCP 服务器名：'bad name'（需 [A-Za-z0-9_-]{1,32}）"
        );
    }

    #[test]
    fn tool_name_and_transport() {
        assert_eq!(mcp_tool_name("probe", "echo").unwrap(), "mcp__probe__echo");
        assert!(mcp_tool_name("bad name", "echo").is_err());
        assert_eq!(transport_of("http://x"), "streamable-http");
        assert_eq!(transport_of("https://x/y"), "streamable-http");
        assert_eq!(transport_of(""), "stdio");
        assert_eq!(transport_of("cmd"), "stdio");
    }

    #[test]
    fn scrub_env_drops_secrets_and_wuxing_prefix() {
        let base = map(&[
            ("API_KEY", "1"),
            ("my_token", "2"),
            ("Password", "3"),
            ("SECRET_X", "4"),
            ("WUXING_HOME", "5"),
            ("wuxing_lower", "6"),
            ("PATH", "/bin"),
            ("NORMAL", "ok"),
        ]);
        let out = scrub_env(&base);
        assert_eq!(
            out,
            map(&[("PATH", "/bin"), ("NORMAL", "ok"), ("wuxing_lower", "6")])
        );
    }

    #[test]
    fn env_for_applies_declared_mapping() {
        let base = map(&[
            ("PATH", "/bin"),
            ("API_KEY", "secretval"),
            ("WUXING_X", "w"),
            ("PLAIN", "p"),
        ]);
        let declared = map(&[
            ("FOO", "PATH"),
            ("MISSING", "NOPE"),
            ("LEAK", "API_KEY"),
            ("ALLOW", "PLAIN"),
        ]);
        let out = env_for(&base, &declared);
        assert_eq!(out.get("FOO").map(String::as_str), Some("/bin"));
        assert_eq!(out.get("MISSING").map(String::as_str), Some(""));
        // 显式声明 opt-in：可从 base 取回被擦洗的变量值（Python `_env_for` 同义）
        assert_eq!(out.get("LEAK").map(String::as_str), Some("secretval"));
        assert_eq!(out.get("ALLOW").map(String::as_str), Some("p"));
        assert!(!out.contains_key("API_KEY"));
        assert!(!out.contains_key("WUXING_X"));
    }

    #[test]
    fn backoff_and_unload_threshold() {
        assert_eq!(backoff_ms(0), 500);
        assert_eq!(backoff_ms(1), 500);
        assert_eq!(backoff_ms(2), 1000);
        assert_eq!(backoff_ms(3), 2000);
        assert_eq!(backoff_ms(6), 16000);
        assert_eq!(backoff_ms(7), 30000);
        assert_eq!(backoff_ms(10), 30000);
        assert_eq!(backoff_ms(20), 30000);
        assert!(!should_unload(9));
        assert!(should_unload(10));
        assert!(should_unload(11));
    }

    #[test]
    fn reconnect_budget_state_machine() {
        let mut b = ReconnectBudget::new();
        assert_eq!(b.on_failure(0.0), 0.5);
        assert_eq!(b.next_at, 0.5);
        assert!(!b.gate(0.3));
        assert!(b.gate(0.5));
        assert_eq!(b.on_failure(0.5), 1.0);
        assert_eq!(b.next_at, 1.5);
        assert!(!b.gate(1.0));
        assert!(b.gate(1.5));
        b.on_success();
        assert_eq!(b.attempts, 0);
        assert_eq!(b.next_at, 0.0);
        assert!(b.gate(0.0));
        for i in 1..=9 {
            let w = b.on_failure(10.0 * i as f64);
            assert!(w > 0.0, "attempt {i}");
            assert!(!b.unloaded);
        }
        assert_eq!(b.on_failure(100.0), 0.0);
        assert!(b.unloaded);
        assert!(!b.gate(200.0));
    }

    #[test]
    fn tool_permission_defaults_and_overrides() {
        let none = BTreeMap::new();
        let p = tool_permission(&none);
        assert_eq!(p.len(), 5);
        assert!(p.values().all(|v| !*v));
        let mut declared = BTreeMap::new();
        declared.insert("read".to_string(), true);
        declared.insert("bogus".to_string(), true);
        let p = tool_permission(&declared);
        assert!(p["read"]);
        assert!(!p["write"]);
        assert!(!p.contains_key("bogus"));
        let mut declared2 = BTreeMap::new();
        declared2.insert("execute".to_string(), true);
        let p2 = tool_permission(&declared2);
        assert!(p2["execute"]);
        assert!(!p2["read"]);
    }

    #[test]
    fn error_text_mirrors_python() {
        assert_eq!(
            timeout_error("probe", "slow", 0.3),
            "mcp probe.slow: timeout after 0.3s"
        );
        assert_eq!(
            timeout_error("probe", "slow", 30.0),
            "mcp probe.slow: timeout after 30.0s"
        );
        assert_eq!(
            timeout_error("probe", "slow", 2.5),
            "mcp probe.slow: timeout after 2.5s"
        );
        assert_eq!(
            adapter_error("p", "t", "McpError", "Unknown tool: nope"),
            "mcp p.t: McpError: Unknown tool: nope"
        );
        assert_eq!(
            unloaded_error("probe"),
            "MCP 服务器 probe 不可用（重试上限——已卸载）"
        );
        assert_eq!(py_float(30.0), "30.0");
        assert_eq!(py_float(0.5), "0.5");
    }
}
