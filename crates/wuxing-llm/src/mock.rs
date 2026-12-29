//! Mock provider（镜像 `wuxing/llm/mock.py:MockLlmProvider`）——确定性回放用。
use serde_json::{json, Value};

use crate::goal::requested_goal_extensions;
use crate::provider::LlmProvider;
use crate::types::{ChatReply, LlmError, ToolCall, ToolCallResult};
use crate::usage::ProviderState;

const SCOPE_MARKS: [&str; 6] = [
    "域：plan",
    "域：execute",
    "域：verify",
    "plan:",
    "execute:",
    "verify:",
];

pub struct MockLlmProvider {
    state: ProviderState,
}

impl Default for MockLlmProvider {
    fn default() -> Self {
        Self::new()
    }
}

impl MockLlmProvider {
    pub fn new() -> Self {
        Self {
            state: ProviderState::new(),
        }
    }
}

fn content_of(m: &Value) -> String {
    match m.get("content") {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Null) | None => String::new(),
        Some(other) => other.to_string(),
    }
}

impl LlmProvider for MockLlmProvider {
    fn name(&self) -> String {
        "MockLlmProvider".to_string()
    }

    fn spec(&self) -> Value {
        json!("mock")
    }

    fn supports_native_tools(&self) -> bool {
        false
    }

    fn state(&self) -> &ProviderState {
        &self.state
    }

    fn chat(&self, messages: &[Value], _tools: Option<&[Value]>) -> Result<ChatReply, LlmError> {
        self.state.bump_call();
        self.state.record_usage(None);
        let text = messages
            .iter()
            .map(content_of)
            .collect::<Vec<_>>()
            .join(" ");
        let system = messages
            .iter()
            .filter(|m| m.get("role").and_then(Value::as_str) == Some("system"))
            .map(content_of)
            .collect::<Vec<_>>()
            .join(" ");
        let scope_owned;
        let scope: &str = if SCOPE_MARKS.iter().any(|k| system.contains(k)) {
            &system
        } else {
            scope_owned = text.clone();
            &scope_owned
        };

        if scope.contains("域：plan") || scope.contains("plan:") {
            let plan_text = "实施工作流：\n- 工作流：docs——方案产物与文档（mock 契约）\n方案：1. 收集信息 2. 产出内容 3. 校验\n验收标准：内容完整";
            let content = "实施工作流：\n- 工作流：docs——方案产物与文档\n方案内容：1. 收集信息 2. 产出内容 3. 校验";
            let call = ToolCall::new(
                "write_artifact",
                json!({"path": "mock-plan.md", "kind": "plan", "content": content}),
            );
            return Ok(ChatReply::Result(ToolCallResult::new(
                plan_text,
                vec![call],
            )));
        }
        if scope.contains("域：execute") || scope.contains("execute:") {
            let mut calls = vec![ToolCall::new(
                "write_artifact",
                json!({"path": "mock-result.md", "kind": "result", "content": "执行成果：已完成"}),
            )];
            let users: Vec<String> = messages
                .iter()
                .filter(|m| m.get("role").and_then(Value::as_str) == Some("user"))
                .map(content_of)
                .collect();
            let task_src = users
                .iter()
                .find(|c| {
                    !c.is_empty()
                        && c.chars().count() <= 300
                        && !c.starts_with('[')
                        && !c.starts_with("目标：")
                        && !c.starts_with("本碎片")
                })
                .cloned()
                .unwrap_or_else(|| text.clone());
            let exts = requested_goal_extensions(&task_src);
            for ext in exts.iter().take(2) {
                if ext == "md" {
                    continue;
                }
                calls.push(ToolCall::new(
                    "write_artifact",
                    json!({
                        "path": format!("mock-goal.{ext}"),
                        "kind": "result",
                        "content": "mock goal artifact"
                    }),
                ));
            }
            return Ok(ChatReply::Result(ToolCallResult::new(
                "执行成果：已完成。产物：result.md",
                calls,
            )));
        }
        if scope.contains("域：verify") || scope.contains("verify:") {
            let dep = find_pending_artifact_path(&text).unwrap_or_else(|| "mock-result.md".to_string());
            return Ok(ChatReply::Result(ToolCallResult::new(
                "评审结论：通过。理由：产物满足验收标准",
                vec![ToolCall::new("read_dependency", json!({"path": dep}))],
            )));
        }
        let short: String = text.chars().take(50).collect();
        Ok(ChatReply::Text(format!("（mock 响应）已处理：{short}")))
    }
}

/// 镜像 `re.search(r"待验产物路径：(\S+)", text)` → 首个非空白 token。
fn find_pending_artifact_path(text: &str) -> Option<String> {
    let idx = text.find("待验产物路径：")?;
    let rest = &text[idx + "待验产物路径：".len()..];
    let token: String = rest.chars().take_while(|c| !c.is_whitespace()).collect();
    let token = token.trim().to_string();
    if token.is_empty() {
        None
    } else {
        Some(token.split_whitespace().next().unwrap_or("").to_string())
    }
}
