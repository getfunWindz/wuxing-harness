//! 对照 fixture：tool-call 干预策略扩展（与 demo 组成合并矩阵：allow/ask/deny/非法返回）。
#[allow(warnings)]
mod bindings;

use bindings::exports::wuxing::extension::guest::{Guest, Op};
use serde_json::{json, Value};

struct Ext;

impl Guest for Ext {
    fn api_version() -> String {
        "wuxing:extension@1".to_string()
    }

    fn register() -> Result<String, String> {
        Ok(r#"{"hooks":[{"event":"ToolCallRequested"}]}"#.to_string())
    }

    fn dispatch(op: Op, payload: String) -> Result<String, String> {
        if !matches!(op, Op::ToolCall) {
            return Ok("{}".to_string());
        }
        let v: Value = serde_json::from_str(&payload).unwrap_or_else(|_| json!({}));
        let tool = v.get("tool").and_then(Value::as_str).unwrap_or("");
        let out = match tool {
            "ask_tool" => json!({"decision": "ask", "reason": "policy ask"}),
            "deny_tool" => json!({"decision": "deny", "reason": "policy deny"}),
            "allow_tool" => json!({"decision": "allow", "reason": "policy allow"}),
            "demo_text_stats" => {
                json!({"decision": "ask", "reason": "policy ask", "updated_input": {"p": 1}})
            }
            "invalid_tool" => return Ok("not json".to_string()),
            _ => json!({}),
        };
        Ok(out.to_string())
    }
}

bindings::export!(Ext with_types_in bindings);
