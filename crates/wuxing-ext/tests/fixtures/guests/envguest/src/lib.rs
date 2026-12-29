//! 对照 fixture：`env.read` 能力扩展（工具 `env_get` 经 host env-read 读环境变量）。
#[allow(warnings)]
mod bindings;

use bindings::exports::wuxing::extension::guest::{Guest, Op};
use bindings::wuxing::extension::env_read;
use serde_json::{json, Value};

struct Ext;

impl Guest for Ext {
    fn api_version() -> String {
        "wuxing:extension@1".to_string()
    }

    fn register() -> Result<String, String> {
        Ok(json!({
            "tools": [{
                "name": "env_get",
                "description": "读取白名单环境变量",
                "input_schema": {"type": "object", "properties": {"key": {"type": "string"}}},
                "permission": {"read": true}
            }]
        })
        .to_string())
    }

    fn dispatch(op: Op, payload: String) -> Result<String, String> {
        if !matches!(op, Op::ToolExecute) {
            return Ok("{}".to_string());
        }
        let v: Value = serde_json::from_str(&payload).unwrap_or_else(|_| json!({}));
        let tool = v.get("tool").and_then(Value::as_str).unwrap_or("");
        if tool != "env_get" {
            return Ok(json!({"status": "error", "content": "", "error": "未知工具"}).to_string());
        }
        let key = v
            .get("args")
            .and_then(|a| a.get("key"))
            .and_then(Value::as_str)
            .unwrap_or("");
        let content = match env_read::get(key) {
            Ok(value) => json!({"key": key, "value": value}).to_string(),
            Err(e) => json!({"error": e}).to_string(),
        };
        Ok(json!({"status": "ok", "content": content, "error": ""}).to_string())
    }
}

bindings::export!(Ext with_types_in bindings);
