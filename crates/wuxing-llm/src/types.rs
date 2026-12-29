//! LLM 协议类型：`ChatReply` / `ToolCallResult` / `ToolCall` / `LlmError`。
use serde_json::{json, Value};

/// 结构化工具调用（镜像 Python `{"name", "arguments"}` dict）。
#[derive(Clone, Debug, PartialEq)]
pub struct ToolCall {
    pub name: String,
    pub arguments: Value,
}

impl ToolCall {
    pub fn new(name: impl Into<String>, arguments: Value) -> Self {
        Self {
            name: name.into(),
            arguments,
        }
    }

    pub fn to_json(&self) -> Value {
        json!({"name": self.name, "arguments": self.arguments})
    }
}

/// 工具调用结果（镜像 `wuxing.llm.tool_results.ToolCallResult`）。
#[derive(Clone, Debug, Default, PartialEq)]
pub struct ToolCallResult {
    pub text: String,
    pub tool_calls: Vec<ToolCall>,
}

impl ToolCallResult {
    pub fn text_only(text: impl Into<String>) -> Self {
        Self {
            text: text.into(),
            tool_calls: Vec::new(),
        }
    }

    pub fn new(text: impl Into<String>, tool_calls: Vec<ToolCall>) -> Self {
        Self {
            text: text.into(),
            tool_calls,
        }
    }

    pub fn to_json(&self) -> Value {
        json!({
            "text": self.text,
            "tool_calls": self.tool_calls.iter().map(|c| c.to_json()).collect::<Vec<_>>(),
        })
    }
}

/// provider `chat` 的返回（镜像 Python str / ToolCallResult 双形态）。
#[derive(Clone, Debug, PartialEq)]
pub enum ChatReply {
    Text(String),
    Result(ToolCallResult),
}

impl ChatReply {
    /// 归一到 `ToolCallResult`（镜像 `ToolCallingLlm.chat`：非 ToolCallResult → 文本协议解析）。
    pub fn into_result(self) -> ToolCallResult {
        match self {
            ChatReply::Result(r) => r,
            ChatReply::Text(t) => crate::tool_client::parse_text_protocol(&t),
        }
    }

    pub fn text(&self) -> &str {
        match self {
            ChatReply::Text(t) => t,
            ChatReply::Result(r) => &r.text,
        }
    }

    /// 差分对照归一：`{"kind":"text","text":...}` 或 `{"kind":"tool_calls","text":...,"tool_calls":[...]}`。
    pub fn to_json(&self) -> Value {
        match self {
            ChatReply::Text(t) => json!({"kind": "text", "text": t}),
            ChatReply::Result(r) => json!({
                "kind": "tool_calls",
                "text": r.text,
                "tool_calls": r.tool_calls.iter().map(|c| c.to_json()).collect::<Vec<_>>(),
            }),
        }
    }
}

/// provider 错误（含可选 HTTP status——重试判定用）。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LlmError {
    pub message: String,
    pub status: Option<u16>,
}

impl LlmError {
    pub fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            status: None,
        }
    }

    pub fn with_status(message: impl Into<String>, status: u16) -> Self {
        Self {
            message: message.into(),
            status: Some(status),
        }
    }
}

impl std::fmt::Display for LlmError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}", self.message)
    }
}

impl std::error::Error for LlmError {}
