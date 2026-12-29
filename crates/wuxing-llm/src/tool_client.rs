//! `ToolCallingLlm`：原生 function calling 包装 + 文本协议兜底解析
//! （镜像 `wuxing/llm/tool_client.py`）。
use std::sync::atomic::{AtomicU64, Ordering};

use serde_json::{json, Map, Value};

use crate::provider::LlmProvider;
use crate::types::{LlmError, ToolCall, ToolCallResult};

fn is_word(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

/// Python `str.splitlines()` 的常用子集（\n / \r\n / \r / \x0b / \x0c / \u{2028} / \u{2029}）。
pub fn split_lines(s: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0usize;
    let bytes = s.as_bytes();
    let mut i = 0usize;
    while i < bytes.len() {
        let ch = s[i..].chars().next().unwrap();
        let clen = ch.len_utf8();
        let is_break = matches!(ch, '\n' | '\r' | '\u{0b}' | '\u{0c}' | '\u{2028}' | '\u{2029}');
        if is_break {
            out.push(&s[start..i]);
            if ch == '\r' && i + 1 < bytes.len() && bytes[i + 1] == b'\n' {
                i += 2;
            } else {
                i += clen;
            }
            start = i;
            continue;
        }
        i += clen;
    }
    if start < bytes.len() {
        out.push(&s[start..]);
    }
    out
}

/// 解析 `TOOLCALL:<name> k=v ...` 文本协议（镜像 `ToolCallingLlm._parse_text`）。
///
/// `\w` 采用 Unicode 字母/数字 + `_`（与 Python `re` 默认近似）；`k=v` 中 `v`
/// 为非空白连续串，重复键后者覆盖（dict 语义）。
pub fn parse_text_protocol(raw: &str) -> ToolCallResult {
    let mut tool_calls: Vec<ToolCall> = Vec::new();
    let mut text_parts: Vec<&str> = Vec::new();
    for line in split_lines(raw) {
        let stripped = line.trim();
        if let Some(rest) = stripped.strip_prefix("TOOLCALL:") {
            let name_end = rest
                .char_indices()
                .find(|(_, c)| !is_word(*c))
                .map(|(i, _)| i)
                .unwrap_or(rest.len());
            if name_end > 0 {
                let name = &rest[..name_end];
                let tail = &rest[name_end..];
                tool_calls.push(ToolCall::new(name, Value::Object(findall_kv(tail))));
                continue;
            }
        }
        text_parts.push(line);
    }
    ToolCallResult {
        text: text_parts.join("\n"),
        tool_calls,
    }
}

/// 镜像 `re.findall(r"(\w+)=(\S+)", s)` → dict（重复键后值覆盖）。
fn findall_kv(s: &str) -> Map<String, Value> {
    let chars: Vec<char> = s.chars().collect();
    let n = chars.len();
    let mut out = Map::new();
    let mut i = 0usize;
    while i < n {
        if is_word(chars[i]) {
            let mut j = i;
            while j < n && is_word(chars[j]) {
                j += 1;
            }
            if j < n && chars[j] == '=' {
                let mut k = j + 1;
                while k < n && !chars[k].is_whitespace() {
                    k += 1;
                }
                if k > j + 1 {
                    let key: String = chars[i..j].iter().collect();
                    let val: String = chars[j + 1..k].iter().collect();
                    out.insert(key, Value::String(val));
                    i = k;
                    continue;
                }
            }
        }
        i += 1;
    }
    out
}

/// 镜像 `ToolCallingLlm._infer_schema`：工具描述 → OpenAI 兼容 functions schema。
pub fn infer_schema(tools_desc: &[Value]) -> Vec<Value> {
    tools_desc
        .iter()
        .map(|t| {
            json!({
                "type": "function",
                "function": {
                    "name": t.get("name").cloned().unwrap_or(Value::Null),
                    "description": t.get("description").cloned().unwrap_or(json!("")),
                    "parameters": t.get("input_schema").cloned().unwrap_or(json!({"type": "object"})),
                }
            })
        })
        .collect()
}

fn py_repr(v: &Value) -> String {
    match v {
        Value::Null => "None".to_string(),
        Value::Bool(b) => (if *b { "True" } else { "False" }).to_string(),
        Value::Number(n) => n.to_string(),
        Value::String(s) => format!("'{}'", s.replace('\\', "\\\\").replace('\'', "\\'")),
        Value::Array(items) => {
            let inner: Vec<String> = items.iter().map(py_repr).collect();
            format!("[{}]", inner.join(", "))
        }
        Value::Object(map) => {
            let inner: Vec<String> = map
                .iter()
                .map(|(k, v)| format!("'{}': {}", k, py_repr(v)))
                .collect();
            format!("{{{}}}", inner.join(", "))
        }
    }
}

fn py_str(v: Option<&Value>) -> String {
    match v {
        None | Some(Value::Null) => "None".to_string(),
        Some(Value::String(s)) => s.clone(),
        Some(other) => py_repr(other),
    }
}

/// 镜像 `ToolCallingLlm._chat_text_fallback` 的 system 注入消息构造（返回 `[system] + messages`）。
pub fn text_fallback_messages(messages: &[Value], tools_desc: &[Value]) -> Vec<Value> {
    let tool_block = tools_desc
        .iter()
        .map(|t| {
            let schema = t
                .get("input_schema")
                .cloned()
                .unwrap_or_else(|| json!({"type": "object"}));
            format!(
                "- {}: {} (参数: {})",
                py_str(t.get("name")),
                py_str(t.get("description")),
                py_repr(&schema)
            )
        })
        .collect::<Vec<_>>()
        .join("\n");
    let system = json!({
        "role": "system",
        "content": format!(
            "你可以调用工具。需要工具时，输出一行：TOOLCALL:<工具名> 参数=值 ... （参数用空格分隔，值不加引号），然后继续输出内容。可用工具：\n{tool_block}"
        )
    });
    let mut out = vec![system];
    out.extend(messages.iter().cloned());
    out
}

/// 原生 function calling 包装（镜像 `ToolCallingLlm`）。
pub struct ToolCallingLlm {
    inner: Box<dyn LlmProvider>,
    tools_desc: Box<dyn Fn() -> Vec<Value> + Send + Sync>,
    call_count: AtomicU64,
}

impl ToolCallingLlm {
    pub fn new(
        inner: Box<dyn LlmProvider>,
        tools_desc: impl Fn() -> Vec<Value> + Send + Sync + 'static,
    ) -> Self {
        Self {
            inner,
            tools_desc: Box::new(tools_desc),
            call_count: AtomicU64::new(0),
        }
    }

    pub fn inner(&self) -> &dyn LlmProvider {
        self.inner.as_ref()
    }

    pub fn name(&self) -> String {
        format!("toolcall:{}", self.inner.name())
    }

    pub fn spec(&self) -> Value {
        self.inner.spec()
    }

    pub fn call_count(&self) -> u64 {
        self.call_count.load(Ordering::SeqCst)
    }

    /// 调用内层 provider（带 inferred tools）；返回归一 `ToolCallResult`。
    pub fn chat(&self, messages: &[Value]) -> Result<ToolCallResult, LlmError> {
        self.call_count.fetch_add(1, Ordering::SeqCst);
        let schema = (self.tools_desc)();
        let tools = infer_schema(&schema);
        let raw = self.inner.chat(messages, Some(&tools))?;
        Ok(raw.into_result())
    }
}
