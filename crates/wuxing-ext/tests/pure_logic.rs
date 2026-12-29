//! 纯逻辑模块单测（descriptor / verdict / command / trace / 事件名常量）。
use serde_json::{json, Map, Value};

use wuxing_ext::command::{coerce_command_args, CommandRunResult};
use wuxing_ext::descriptor::{
    validate_descriptor, CommandArgDesc, RegisterDescriptor, ToolDesc, HOOK_EVENT_NAMES,
};
use wuxing_ext::trace::TraceEvent;
use wuxing_ext::verdict::{merge_verdicts, parse_guest_verdict, Decision, ToolVerdict};

fn empty_map() -> Map<String, Value> {
    Map::new()
}

fn verdict_json(decision: &str, reason: Option<&str>, updated: Option<Value>) -> String {
    let mut m = Map::new();
    m.insert("decision".into(), json!(decision));
    if let Some(r) = reason {
        m.insert("reason".into(), json!(r));
    }
    if let Some(u) = updated {
        m.insert("updated_input".into(), u);
    }
    Value::Object(m).to_string()
}

// ───────────────────── trace ─────────────────────

#[test]
fn trace_event_fields() {
    let ev = TraceEvent::new("extension_error", "demo")
        .with("reason", "缺少 extension.wasm");
    assert_eq!(ev.kind, "extension_error");
    assert_eq!(ev.ext, "demo");
    assert_eq!(ev.get("reason"), Some("缺少 extension.wasm"));
    assert_eq!(ev.get("missing"), None);
}

// ───────────────────── descriptor ─────────────────────

const GOOD_DESC: &str = r#"{
  "tools": [{"name": "demo_text_stats", "description": "d", "input_schema": {"type": "object"},
             "permission": {"read": true}, "domains": ["execute"]}],
  "hooks": [{"event": "TaskDone"}, {"event": "ToolCallRequested"}, {"event": "UserPromptSubmit"}],
  "prompt_segments": [{"text": "  hello world  ", "domains": ["execute"]}],
  "commands": [{"name": "demo-cmd", "description": "c",
                "args": [{"name": "x", "type": "int", "required": true},
                         {"name": "label", "label": "L", "type": "str", "default": "v"}]}]
}"#;

#[test]
fn descriptor_accepts_good_descriptor() {
    let d = validate_descriptor(GOOD_DESC).expect("合法描述应通过");
    assert_eq!(d.tools.len(), 1);
    let t: &ToolDesc = &d.tools[0];
    assert_eq!(t.name, "demo_text_stats");
    assert!(t.permission.read && !t.permission.write && !t.permission.execute);
    assert_eq!(t.domains, vec!["execute".to_string()]);
    assert_eq!(d.hooks.len(), 3);
    assert_eq!(d.prompt_segments.len(), 1);
    assert_eq!(d.prompt_segments[0].text, "hello world"); // trim
    assert_eq!(d.commands.len(), 1);
    assert_eq!(d.commands[0].args.len(), 2);
    assert_eq!(d.commands[0].args[0].label, "x"); // 默认 label = name
    assert!(d.commands[0].args[0].required);
    assert_eq!(d.commands[0].args[1].label, "L");
    assert_eq!(d.commands[0].args[1].default, Some(json!("v")));
}

#[test]
fn descriptor_defaults_and_empty() {
    let d = validate_descriptor("{}").expect("空描述合法");
    assert!(d.tools.is_empty() && d.hooks.is_empty() && d.commands.is_empty());
    let d = validate_descriptor(
        r#"{"tools":[{"name":"t"}],"prompt_segments":[{"text":"seg"}]}"#,
    )
    .expect("缺省字段");
    assert_eq!(d.tools[0].domains, vec!["execute".to_string()]);
    assert_eq!(d.tools[0].description, "");
    assert_eq!(d.tools[0].input_schema, json!({}));
    assert!(d.prompt_segments[0].domains.is_empty());
    assert!(!d.tools[0].permission.read);
}

#[test]
fn descriptor_rejects_malformed_json_and_types() {
    let err = validate_descriptor("not json").unwrap_err();
    assert!(err.contains("JSON"), "{err}");
    let err = validate_descriptor("[]").unwrap_err();
    assert!(err.contains("对象"), "{err}");
    let err = validate_descriptor(r#"{"tools": "x"}"#).unwrap_err();
    assert!(err.contains("tools"), "{err}");
    let err = validate_descriptor(r#"{"tools":[{"name":"ok","permission":{"read":"yes"}}]}"#)
        .unwrap_err();
    assert!(err.contains("permission"), "{err}");
    let err = validate_descriptor(r#"{"tools":[{"name":"ok","permission":{"bogus":true}}]}"#)
        .unwrap_err();
    assert!(err.contains("permission"), "{err}");
    let err = validate_descriptor(r#"{"tools":[{"name":"ok","domains":"execute"}]}"#).unwrap_err();
    assert!(err.contains("domains"), "{err}");
}

#[test]
fn descriptor_validates_tool_names() {
    for bad in ["", "Upper", "a b", "1abc", &"a".repeat(42), "a.b"] {
        let desc = json!({"tools":[{"name": bad}]}).to_string();
        let err = validate_descriptor(&desc).unwrap_err();
        assert!(err.contains("非法工具名"), "{bad:?} -> {err}");
    }
    let ok = json!({"tools":[{"name":"a_b-c9"}]}).to_string();
    assert!(validate_descriptor(&ok).is_ok());
}

#[test]
fn descriptor_validates_hooks_events() {
    let err = validate_descriptor(r#"{"hooks":[{"event":"Nope"}]}"#).unwrap_err();
    assert!(err.contains("未知事件名"), "{err}");
    let err = validate_descriptor(r#"{"hooks":[{}]}"#).unwrap_err();
    assert!(err.contains("event"), "{err}");
    // 已知事件（events.py 32 类 + ToolCallRequested）
    assert_eq!(HOOK_EVENT_NAMES.len(), 33);
    assert!(HOOK_EVENT_NAMES.contains(&"ToolCallRequested"));
    assert!(HOOK_EVENT_NAMES.contains(&"UserPromptSubmit"));
    assert!(validate_descriptor(r#"{"hooks":[{"event":"TaskDone"}]}"#).is_ok());
}

#[test]
fn hook_event_names_match_python_events() {
    // 跨语言对拍：HOOK_EVENT_NAMES 前 32 项 == wuxing/events.py 的类名（32 个）。
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../wuxing/events.py");
    let text = std::fs::read_to_string(&path).expect("读 wuxing/events.py");
    let mut py: Vec<String> = text
        .lines()
        .filter_map(|l| l.strip_prefix("class "))
        .filter_map(|rest| rest.split(['(', ':']).next())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    py.sort();
    let mut rs: Vec<String> = HOOK_EVENT_NAMES[..32].iter().map(|s| s.to_string()).collect();
    rs.sort();
    assert_eq!(py, rs);
}

#[test]
fn descriptor_validates_prompt_segments() {
    let long = "字".repeat(2001);
    let err = validate_descriptor(&json!({"prompt_segments":[{"text": long}]}).to_string())
        .unwrap_err();
    assert!(err.contains("2000"), "{err}");
    let err = validate_descriptor(r#"{"prompt_segments":[{"text":"   "}]}"#).unwrap_err();
    assert!(err.contains("不能为空"), "{err}");
    let ok = "字".repeat(2000);
    assert!(validate_descriptor(&json!({"prompt_segments":[{"text": ok}]}).to_string()).is_ok());
    let err =
        validate_descriptor(r#"{"prompt_segments":[{"text":"x","domains":"execute"}]}"#)
            .unwrap_err();
    assert!(err.contains("domains"), "{err}");
}

#[test]
fn descriptor_validates_commands_and_args() {
    for bad in ["", "Upper", "a b", "1abc", &"a".repeat(42)] {
        let desc = json!({"commands":[{"name": bad}]}).to_string();
        let err = validate_descriptor(&desc).unwrap_err();
        assert!(err.contains("非法命令名"), "{bad:?} -> {err}");
    }
    let err = validate_descriptor(
        r#"{"commands":[{"name":"ok","args":[{"name":"Bad"}]}]}"#,
    )
    .unwrap_err();
    assert!(err.contains("非法参数名"), "{err}");
    let err = validate_descriptor(
        r#"{"commands":[{"name":"ok","args":[{"name":"a"},{"name":"a"}]}]}"#,
    )
    .unwrap_err();
    assert!(err.contains("重复参数名"), "{err}");
    let err = validate_descriptor(
        r#"{"commands":[{"name":"ok","args":[{"name":"a","type":"uuid"}]}]}"#,
    )
    .unwrap_err();
    assert!(err.contains("类型非法"), "{err}");
    let err = validate_descriptor(
        r#"{"commands":[{"name":"ok","args":[{"name":"a","type":"int","default":"x"}]}]}"#,
    )
    .unwrap_err();
    assert!(err.contains("默认值"), "{err}");
    assert!(validate_descriptor(
        r#"{"commands":[{"name":"ok","args":[{"name":"a","type":"float","default":1}]}]}"#
    )
    .is_ok());
    assert!(validate_descriptor(
        r#"{"commands":[{"name":"ok","args":[{"name":"a","type":"int","default":1.5}]}]}"#
    )
    .is_err());
}

// ───────────────────── verdict ─────────────────────

#[test]
fn verdict_parses_three_decisions() {
    let v = parse_guest_verdict(&verdict_json("allow", Some("ok"), None))
        .unwrap()
        .unwrap();
    assert_eq!(v.decision, Decision::Allow);
    assert_eq!(v.reason.as_deref(), Some("ok"));
    let v = parse_guest_verdict(&verdict_json("ask", None, None)).unwrap().unwrap();
    assert_eq!(v.decision, Decision::Ask);
    assert_eq!(v.reason, None);
    let v = parse_guest_verdict(&verdict_json("deny", Some("no"), None))
        .unwrap()
        .unwrap();
    assert_eq!(v.decision, Decision::Deny);
}

#[test]
fn verdict_legacy_and_no_opinion() {
    // legacy deny 字符串
    let v = parse_guest_verdict(r#"{"deny":"forbidden"}"#).unwrap().unwrap();
    assert_eq!(v.decision, Decision::Deny);
    assert_eq!(v.reason.as_deref(), Some("forbidden"));
    // legacy args → allow + updated_input
    let v = parse_guest_verdict(r#"{"args":{"a":1}}"#).unwrap().unwrap();
    assert_eq!(v.decision, Decision::Allow);
    assert_eq!(v.updated_input.unwrap().get("a"), Some(&json!(1)));
    // 空对象 = 无意见
    assert!(parse_guest_verdict("{}").unwrap().is_none());
    // 有效决策 + 非对象 updated_input → 忽略 updated_input（镜像 Python）
    let v = parse_guest_verdict(r#"{"decision":"allow","updated_input":"x"}"#)
        .unwrap()
        .unwrap();
    assert_eq!(v.decision, Decision::Allow);
    assert!(v.updated_input.is_none());
    // 空 reason 省略
    let v = parse_guest_verdict(r#"{"decision":"allow","reason":""}"#).unwrap().unwrap();
    assert_eq!(v.reason, None);
}

#[test]
fn verdict_invalid_is_err() {
    assert!(parse_guest_verdict("not json").is_err());
    assert!(parse_guest_verdict("[1]").is_err());
    assert!(parse_guest_verdict(r#"{"decision":"maybe"}"#).is_err());
    assert!(parse_guest_verdict(r#"{"decision":1}"#).is_err());
}

#[test]
fn verdict_merge_deny_beats_ask_beats_allow() {
    let allow = parse_guest_verdict(r#"{"decision":"allow"}"#).unwrap().unwrap();
    let ask = parse_guest_verdict(r#"{"decision":"ask","reason":"check"}"#)
        .unwrap()
        .unwrap();
    let deny = parse_guest_verdict(r#"{"decision":"deny","reason":"blocked"}"#)
        .unwrap()
        .unwrap();
    assert_eq!(
        merge_verdicts(vec![allow.clone(), ask.clone()]).unwrap().decision,
        Decision::Ask
    );
    assert_eq!(
        merge_verdicts(vec![ask.clone(), deny.clone()]).unwrap().decision,
        Decision::Deny
    );
    assert_eq!(
        merge_verdicts(vec![allow.clone(), deny.clone()]).unwrap().decision,
        Decision::Deny
    );
    // 后序 allow 不放宽前序 deny/ask
    assert_eq!(
        merge_verdicts(vec![deny.clone(), allow.clone()]).unwrap().decision,
        Decision::Deny
    );
    assert_eq!(
        merge_verdicts(vec![ask.clone(), allow.clone()]).unwrap().decision,
        Decision::Ask
    );
    // reason 随胜出决策（高 rank 无 reason → 清空）
    let ask_reason = parse_guest_verdict(r#"{"decision":"ask","reason":"r1"}"#)
        .unwrap()
        .unwrap();
    let deny_noreason = parse_guest_verdict(r#"{"decision":"deny"}"#).unwrap().unwrap();
    let m = merge_verdicts(vec![ask_reason, deny_noreason]).unwrap();
    assert_eq!(m.decision, Decision::Deny);
    assert_eq!(m.reason, None);
    assert!(merge_verdicts(vec![]).is_none());
}

#[test]
fn verdict_merge_first_updated_input_wins() {
    let v1: ToolVerdict = parse_guest_verdict(
        r#"{"decision":"allow","updated_input":{"a":1}}"#,
    )
    .unwrap()
    .unwrap();
    let v2: ToolVerdict = parse_guest_verdict(
        r#"{"decision":"allow","updated_input":{"a":2,"b":3}}"#,
    )
    .unwrap()
    .unwrap();
    let m = merge_verdicts(vec![v1, v2]).unwrap();
    assert_eq!(m.updated_input.unwrap().get("a"), Some(&json!(1)));
    // 空 updated_input 不算提供者（Python truthy 检查）
    let empty = parse_guest_verdict(r#"{"decision":"allow","updated_input":{}}"#)
        .unwrap()
        .unwrap();
    let real = parse_guest_verdict(r#"{"decision":"deny","updated_input":{"x":1}}"#)
        .unwrap()
        .unwrap();
    let m = merge_verdicts(vec![empty, real]).unwrap();
    assert_eq!(m.decision, Decision::Deny);
    assert_eq!(m.updated_input.unwrap().get("x"), Some(&json!(1)));
    // updated_input 不随胜出决策切换（仍取首个提供者）
    let v1 = parse_guest_verdict(r#"{"decision":"allow","updated_input":{"a":1}}"#)
        .unwrap()
        .unwrap();
    let v2 = parse_guest_verdict(r#"{"decision":"deny","updated_input":{"a":2}}"#)
        .unwrap()
        .unwrap();
    let m = merge_verdicts(vec![v1, v2]).unwrap();
    assert_eq!(m.decision, Decision::Deny);
    assert_eq!(m.updated_input.unwrap().get("a"), Some(&json!(1)));
}

// ───────────────────── command ─────────────────────

fn arg(name: &str, ty: &str, required: bool, default: Option<Value>) -> CommandArgDesc {
    CommandArgDesc {
        name: name.to_string(),
        label: name.to_string(),
        ty: ty.to_string(),
        required,
        default,
    }
}

#[test]
fn coerce_command_args_types_and_defaults() {
    let schema = vec![
        arg("s", "str", false, None),
        arg("i", "int", false, None),
        arg("f", "float", false, None),
        arg("b", "bool", false, None),
        arg("d", "int", false, Some(json!(7))),
    ];
    let mut vals = Map::new();
    vals.insert("s".into(), json!(5));
    vals.insert("i".into(), json!(" 42 "));
    vals.insert("f".into(), json!(2));
    vals.insert("b".into(), json!("yes"));
    vals.insert("extra".into(), json!({"k": 1}));
    let out = coerce_command_args(&schema, &vals).unwrap();
    assert_eq!(out["s"], json!("5"));
    assert_eq!(out["i"], json!(42));
    assert_eq!(out["f"], json!(2.0));
    assert_eq!(out["b"], json!(true));
    assert_eq!(out["d"], json!(7));
    assert_eq!(out["extra"], json!({"k": 1})); // 未声明键透传
    // int 从 float 截断（Python int(1.9)==1）
    let mut vals = Map::new();
    vals.insert("i".into(), json!(1.9));
    let out = coerce_command_args(&schema, &vals).unwrap();
    assert_eq!(out["i"], json!(1));
    // bool 非布尔字符串 → false；数字 1 → true
    let mut vals = Map::new();
    vals.insert("b".into(), json!("off"));
    assert_eq!(coerce_command_args(&schema, &vals).unwrap()["b"], json!(false));
    let mut vals = Map::new();
    vals.insert("b".into(), json!(1));
    assert_eq!(coerce_command_args(&schema, &vals).unwrap()["b"], json!(true));
}

#[test]
fn coerce_command_args_errors() {
    let schema = vec![
        arg("need", "int", true, None),
        arg("n", "int", false, None),
        arg("fl", "float", false, None),
        arg("b", "bool", false, None),
    ];
    let err = coerce_command_args(&schema, &empty_map()).unwrap_err();
    assert_eq!(err, "缺少必填参数：need");
    let mut vals = Map::new();
    vals.insert("need".into(), json!(1));
    vals.insert("n".into(), json!("abc"));
    let err = coerce_command_args(&schema, &vals).unwrap_err();
    assert_eq!(err, "参数 n 需要 int 类型");
    let mut vals = Map::new();
    vals.insert("need".into(), json!(1));
    vals.insert("n".into(), json!(true)); // bool 不算 int
    let err = coerce_command_args(&schema, &vals).unwrap_err();
    assert_eq!(err, "参数 n 需要 int 类型");
    let mut vals = Map::new();
    vals.insert("need".into(), json!(1));
    vals.insert("fl".into(), json!("x"));
    let err = coerce_command_args(&schema, &vals).unwrap_err();
    assert_eq!(err, "参数 fl 需要 float 类型");
    // 可选缺省且无默认 → 不出现
    let mut vals = Map::new();
    vals.insert("need".into(), json!(3));
    let out = coerce_command_args(&schema, &vals).unwrap();
    assert_eq!(out.len(), 1);
    assert_eq!(out["need"], json!(3));
}

#[test]
fn command_result_three_keys_and_parse() {
    let r = CommandRunResult::ok("hi");
    assert_eq!(r.to_json(), json!({"status": "ok", "text": "hi", "error": ""}));
    let r = CommandRunResult::error("boom");
    assert_eq!(r.to_json(), json!({"status": "error", "text": "", "error": "boom"}));
    let parsed = CommandRunResult::parse_guest(r#"{"status":"ok","text":"x"}"#).unwrap();
    assert_eq!(parsed, CommandRunResult::ok("x"));
    let parsed =
        CommandRunResult::parse_guest(r#"{"status":"error","error":"bad"}"#).unwrap();
    assert_eq!(parsed, CommandRunResult::error("bad"));
    assert!(CommandRunResult::parse_guest("nope").is_err());
    assert!(CommandRunResult::parse_guest("[]").is_err());
}

// 让未使用的导入在实现前也参与编译（红阶段编译失败即符合预期）
#[allow(dead_code)]
fn _typecheck(_: RegisterDescriptor) {}
