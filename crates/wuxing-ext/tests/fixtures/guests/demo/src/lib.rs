//! 对照 fixture：Python `wuxing-demo-extension` 语义的 WASM 版本
//! （提示词段 + 只读工具 demo_text_stats + TaskDone 观察 + ToolCallRequested + UserPromptSubmit + 命令）。
#[allow(warnings)]
mod bindings;

use bindings::exports::wuxing::extension::guest::{Guest, Op};
use bindings::wuxing::extension::{fs_read, log};
use serde_json::{json, Map, Value};
use wuxing_ext_sdk::payload::{
    CommandArg, CommandDesc, HookDesc, PromptSegment, RegisterDescriptor, ToolDesc,
};

struct Ext;

impl Guest for Ext {
    fn api_version() -> String {
        "wuxing:extension@1".to_string()
    }

    fn register() -> Result<String, String> {
        let tool = ToolDesc::new(
            "demo_text_stats",
            "统计工作区内文本文件的行数/词数/字符数（示例扩展工具，只读）",
        )
        .read_only()
        .with_schema(json!({
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"]
        }));
        let desc = RegisterDescriptor {
            tools: vec![tool],
            hooks: vec![
                HookDesc::new("TaskDone"),
                HookDesc::new("ToolCallRequested"),
                HookDesc::new("UserPromptSubmit"),
            ],
            prompt_segments: vec![PromptSegment {
                text: "已加载 wuxing-demo-extension：文本类统计请优先调用 demo_text_stats 工具。"
                    .to_string(),
                domains: vec!["execute".to_string()],
            }],
            commands: vec![CommandDesc {
                name: "demo-cmd".to_string(),
                description: "示例扩展命令".to_string(),
                args: vec![
                    CommandArg::new("path", "str").required(),
                    CommandArg::new("n", "int").with_default(json!(2)),
                    CommandArg::new("loud", "bool").with_default(json!(false)),
                    CommandArg::new("scale", "float").with_default(json!(1.0)),
                ],
            }],
        };
        Ok(desc.to_json())
    }

    fn dispatch(op: Op, payload: String) -> Result<String, String> {
        let v: Value = serde_json::from_str(&payload).unwrap_or_else(|_| json!({}));
        let args = v.get("args").cloned().unwrap_or_else(|| json!({}));
        match op {
            Op::ToolExecute => {
                let tool = v.get("tool").and_then(Value::as_str).unwrap_or("");
                if tool != "demo_text_stats" {
                    return Ok(json!({
                        "status": "error", "content": "", "error": format!("未知工具：{tool}")
                    })
                    .to_string());
                }
                let path = args.get("path").and_then(Value::as_str).unwrap_or("");
                match fs_read::read(path) {
                    Ok(text) => {
                        let content = json!({
                            "path": path,
                            "lines": text.lines().count(),
                            "words": text.split_whitespace().count(),
                            "chars": text.chars().count(),
                        })
                        .to_string();
                        Ok(json!({"status": "ok", "content": content, "error": ""}).to_string())
                    }
                    Err(e) => {
                        let content = json!({"error": format!("OSError: {e}")}).to_string();
                        Ok(json!({"status": "ok", "content": content, "error": ""}).to_string())
                    }
                }
            }
            Op::EventHook => {
                let event = v.get("event").and_then(Value::as_str).unwrap_or("");
                if event == "TaskDone" {
                    let data = v.get("data").cloned().unwrap_or_else(|| json!({}));
                    let detail = data
                        .get("status")
                        .and_then(Value::as_str)
                        .or_else(|| data.get("unit_id").and_then(Value::as_str))
                        .unwrap_or("");
                    let msg = if detail.is_empty() {
                        "TaskDone".to_string()
                    } else {
                        format!("TaskDone {detail}")
                    };
                    log::log("info", &msg);
                }
                Ok("{}".to_string())
            }
            Op::ToolCall => {
                let tool = v.get("tool").and_then(Value::as_str).unwrap_or("");
                match tool {
                    "demo_text_stats" => {
                        let path = args
                            .get("path")
                            .and_then(Value::as_str)
                            .unwrap_or("demo.txt");
                        let mut upd = Map::new();
                        upd.insert("path".to_string(), Value::String(path.to_string()));
                        Ok(json!({"decision": "allow", "updated_input": upd}).to_string())
                    }
                    "ask_tool" => Ok(json!({"decision": "ask", "reason": "demo ask"}).to_string()),
                    "deny_tool" => Ok(json!({"decision": "ask", "reason": "demo ask"}).to_string()),
                    _ => Ok("{}".to_string()),
                }
            }
            Op::UserPromptSubmit => {
                let prompt = v.get("prompt").and_then(Value::as_str).unwrap_or("");
                Ok(json!({"additional_context": format!("demo context: {prompt}")}).to_string())
            }
            Op::CommandRun => {
                let name = v.get("name").and_then(Value::as_str).unwrap_or("");
                if name != "demo-cmd" {
                    return Ok(json!({
                        "status": "error", "text": "", "error": format!("未知命令：{name}")
                    })
                    .to_string());
                }
                let text = format!(
                    "demo-cmd path={} n={} loud={} scale={}",
                    args.get("path").and_then(Value::as_str).unwrap_or(""),
                    args.get("n").map(|v| v.to_string()).unwrap_or_default(),
                    args.get("loud").map(|v| v.to_string()).unwrap_or_default(),
                    args.get("scale").map(|v| v.to_string()).unwrap_or_default(),
                );
                Ok(json!({"status": "ok", "text": text, "error": ""}).to_string())
            }
        }
    }
}

bindings::export!(Ext with_types_in bindings);
