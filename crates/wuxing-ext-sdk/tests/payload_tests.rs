//! B4 同批次动作单测补齐：扩展 guest SDK JSON 载荷类型（契约 §5/§6）。
use serde_json::json;

use wuxing_ext_sdk::payload::{
    CommandArg, CommandDesc, CommandRunResult, HookDesc, PromptSegment, RegisterDescriptor,
    ToolDesc, ToolExecuteResult, ToolVerdict, UserPromptSubmitResult,
};

#[test]
fn register_descriptor_defaults_and_serialization() {
    let empty = RegisterDescriptor::default();
    assert_eq!(empty.to_json(), "{}");

    let desc = RegisterDescriptor {
        tools: vec![ToolDesc::new("my-tool", "描述").read_only()],
        hooks: vec![HookDesc::new("UnitStarted")],
        prompt_segments: vec![PromptSegment {
            text: "扩展提示".to_string(),
            domains: vec!["execute".to_string()],
        }],
        commands: vec![CommandDesc {
            name: "run".to_string(),
            description: "运行".to_string(),
            args: vec![
                CommandArg::new("target", "str").required(),
                CommandArg::new("count", "int").with_default(json!(3)),
            ],
        }],
    };
    let v: serde_json::Value = serde_json::from_str(&desc.to_json()).unwrap();
    assert_eq!(v["tools"][0]["name"], json!("my-tool"));
    assert_eq!(v["tools"][0]["description"], json!("描述"));
    assert_eq!(v["tools"][0]["input_schema"], json!({"type": "object"}));
    assert_eq!(v["tools"][0]["permission"], json!({"read": true}));
    assert_eq!(v["tools"][0]["domains"], json!(["execute"]));
    assert_eq!(v["hooks"], json!([{"event": "UnitStarted"}]));
    assert_eq!(
        v["prompt_segments"],
        json!([{"text": "扩展提示", "domains": ["execute"]}])
    );
    assert_eq!(v["commands"][0]["name"], json!("run"));
    assert_eq!(v["commands"][0]["args"][0]["name"], json!("target"));
    assert_eq!(v["commands"][0]["args"][0]["type"], json!("str"));
    assert_eq!(v["commands"][0]["args"][0]["required"], json!(true));
    assert_eq!(v["commands"][0]["args"][0].get("default"), None);
    assert_eq!(v["commands"][0]["args"][1]["type"], json!("int"));
    assert_eq!(v["commands"][0]["args"][1]["default"], json!(3));

    // roundtrip：反序列化回结构后再序列化一致
    let back: RegisterDescriptor = serde_json::from_str(&desc.to_json()).unwrap();
    assert_eq!(back.to_json(), desc.to_json());
}

#[test]
fn tool_desc_and_prompt_segment_skip_empty_fields() {
    let tool = ToolDesc::new("t", "d").with_schema(json!({
        "type": "object", "properties": {"x": {"type": "string"}}
    }));
    let v = serde_json::to_value(&tool).unwrap();
    assert_eq!(v["input_schema"]["properties"]["x"]["type"], json!("string"));
    assert!(v.get("permission").is_none());
    assert_eq!(v["domains"], json!(["execute"]));

    let mut tool2 = ToolDesc::new("t2", "");
    tool2.permission.insert("execute".to_string(), true);
    let v2 = serde_json::to_value(&tool2).unwrap();
    assert_eq!(v2["permission"], json!({"execute": true}));

    let seg = PromptSegment {
        text: "seg".to_string(),
        domains: Vec::new(),
    };
    let sv = serde_json::to_value(&seg).unwrap();
    assert_eq!(sv, json!({"text": "seg"}));
}

#[test]
fn command_arg_required_and_default_builders() {
    let arg = CommandArg::new("flag", "bool").required().with_default(json!(false));
    let v = serde_json::to_value(&arg).unwrap();
    assert_eq!(v["name"], json!("flag"));
    assert_eq!(v["type"], json!("bool"));
    assert_eq!(v["required"], json!(true));
    assert_eq!(v["default"], json!(false));
    assert!(v.get("label").is_none());

    let label_arg: CommandArg =
        serde_json::from_value(json!({"name": "x", "label": "X", "type": "float"})).unwrap();
    assert_eq!(label_arg.label.as_deref(), Some("X"));
    assert_eq!(label_arg.ty, "float");
    assert!(!label_arg.required);
}

#[test]
fn tool_execute_result_and_verdict_json() {
    let ok = ToolExecuteResult::ok("内容");
    let v: serde_json::Value = serde_json::from_str(&ok.to_json()).unwrap();
    assert_eq!(v, json!({"status": "ok", "content": "内容", "error": ""}));
    let err = ToolExecuteResult::error("boom");
    let ev: serde_json::Value = serde_json::from_str(&err.to_json()).unwrap();
    assert_eq!(ev, json!({"status": "error", "content": "", "error": "boom"}));

    let allow = ToolVerdict::allow();
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&allow.to_json()).unwrap(),
        json!({"decision": "allow"})
    );
    let ask = ToolVerdict::ask("需确认");
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&ask.to_json()).unwrap(),
        json!({"decision": "ask", "reason": "需确认"})
    );
    let deny = ToolVerdict::deny("禁止");
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&deny.to_json()).unwrap(),
        json!({"decision": "deny", "reason": "禁止"})
    );
    let mut input = serde_json::Map::new();
    input.insert("path".to_string(), json!("a.md"));
    let upd = ToolVerdict::allow().with_updated_input(input);
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&upd.to_json()).unwrap(),
        json!({"decision": "allow", "updated_input": {"path": "a.md"}})
    );
}

#[test]
fn prompt_submit_and_command_run_results() {
    let u = UserPromptSubmitResult::new("补充上下文");
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&u.to_json()).unwrap(),
        json!({"additional_context": "补充上下文"})
    );
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&UserPromptSubmitResult::default().to_json())
            .unwrap(),
        json!({"additional_context": ""})
    );

    let c = CommandRunResult::ok("完成");
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&c.to_json()).unwrap(),
        json!({"status": "ok", "text": "完成", "error": ""})
    );
    let e = CommandRunResult::error("失败");
    assert_eq!(
        serde_json::from_str::<serde_json::Value>(&e.to_json()).unwrap(),
        json!({"status": "error", "text": "", "error": "失败"})
    );
}
