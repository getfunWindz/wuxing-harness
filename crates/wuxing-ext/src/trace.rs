//! 扩展 trace 事件（宿主侧可见性：加载 / 钩子 / 工具决策 / 日志）。

/// 加载 / 注册失败（broken）。
pub const EXTENSION_ERROR: &str = "extension_error";
/// 扩展成功加载。
pub const EXTENSION_LOADED: &str = "extension_loaded";
/// 扩展 `log` 宿主导入。
pub const EXTENSION_LOG: &str = "extension_log";
/// 钩子调用失败 / 超时（含 `tool_call` fail-closed）。
pub const EXTENSION_HOOK_ERROR: &str = "extension_hook_error";
/// `tool-call` 合并结果为 deny。
pub const EXTENSION_TOOL_DENIED: &str = "extension_tool_denied";
/// `tool-call` 合并结果为 ask。
pub const EXTENSION_TOOL_ASK: &str = "extension_tool_ask";
/// `tool-call` 合并结果带 `updated_input`（只记键名不记值）。
pub const EXTENSION_TOOL_INPUT_UPDATED: &str = "extension_tool_input_updated";
/// `UserPromptSubmit` 收集到 `additional_context`。
pub const EXTENSION_USER_CONTEXT: &str = "extension_user_context";

/// 一条扩展 trace 事件（`kind` + 扩展名 + 键值字段）。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TraceEvent {
    pub kind: String,
    pub ext: String,
    pub fields: Vec<(String, String)>,
}

impl TraceEvent {
    pub fn new(kind: &str, ext: &str) -> Self {
        Self {
            kind: kind.to_string(),
            ext: ext.to_string(),
            fields: Vec::new(),
        }
    }

    /// 追加一个字段（链式）。
    pub fn with(mut self, key: &str, value: impl Into<String>) -> Self {
        self.fields.push((key.to_string(), value.into()));
        self
    }

    pub fn get(&self, key: &str) -> Option<&str> {
        self.fields
            .iter()
            .find(|(k, _)| k == key)
            .map(|(_, v)| v.as_str())
    }
}
