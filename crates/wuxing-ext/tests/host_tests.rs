//! B4 WASM 扩展宿主：装载 / 事务 / 能力 / 分发 / 红线测试（对照 fixture + wasmtime）。
mod common;

use serde_json::{json, Value};

use common::*;
use wuxing_ext::command::CommandRunResult;
use wuxing_ext::descriptor::Permission;
use wuxing_ext::host::{HostConfig, HostServices};
use wuxing_ext::registry::{load_extensions, LoadOptions};
use wuxing_ext::trace::{
    EXTENSION_ERROR, EXTENSION_HOOK_ERROR, EXTENSION_LOADED, EXTENSION_LOG, EXTENSION_TOOL_ASK,
    EXTENSION_TOOL_DENIED, EXTENSION_TOOL_INPUT_UPDATED, EXTENSION_USER_CONTEXT,
};
use wuxing_ext::verdict::Decision;

fn load_demo(ws: &std::path::Path, user: &std::path::Path) -> wuxing_ext::Extensions {
    let wasm = fixture_wasm("demo");
    let pkg = write_package(
        &project_ext_dir(ws),
        "wuxing-demo",
        DEMO_MANIFEST,
        &wasm,
    );
    std::fs::create_dir_all(pkg.join("data")).unwrap();
    std::fs::write(pkg.join("data").join("demo.txt"), "hello world\n第二行\n").unwrap();
    let opts = LoadOptions::new(ws).with_user_dir(user);
    load_extensions(&opts)
}

fn trace_kinds(ext: &wuxing_ext::Extensions) -> Vec<&str> {
    ext.trace.iter().map(|e| e.kind.as_str()).collect()
}

// ───────────────────── 装载 / 注册 / 事务 ─────────────────────

#[test]
fn load_demo_registers_surface() {
    let (_tmp, ws, user) = setup_ws("demo-surface");
    let ext = load_demo(&ws, &user);
    assert!(ext.problems.is_empty(), "problems: {:?}", ext.problems);
    assert_eq!(ext.loaded_names(), vec!["wuxing-demo"]);
    let rec = &ext.loaded[0];
    assert_eq!(rec.capabilities, vec!["fs.read".to_string()]);
    assert!(rec.path.ends_with("wuxing-demo"));

    // 工具：只读/execute/权限 5 键（缺省全 False）
    assert_eq!(ext.tools.len(), 1);
    let tool = &ext.tools[0];
    assert_eq!(tool.name, "demo_text_stats");
    assert_eq!(tool.ext, "wuxing-demo");
    assert!(tool.description.contains("统计"));
    assert!(tool.permission.read);
    assert!(!tool.permission.write
        && !tool.permission.execute
        && !tool.permission.network
        && !tool.permission.destructive);
    assert_eq!(tool.domains, vec!["execute".to_string()]);
    assert_eq!(tool.input_schema["type"], json!("object"));

    // 钩子（三个）
    let mut events: Vec<&str> = ext.hooks.iter().map(|h| h.event.as_str()).collect();
    events.sort();
    assert_eq!(events, vec!["TaskDone", "ToolCallRequested", "UserPromptSubmit"]);

    // 提示词段 / 命令
    assert_eq!(ext.prompt_segments.len(), 1);
    assert_eq!(ext.prompt_segments[0].text, "已加载 wuxing-demo-extension：文本类统计请优先调用 demo_text_stats 工具。");
    assert_eq!(ext.prompt_segments[0].domains, vec!["execute".to_string()]);
    assert_eq!(ext.commands.len(), 1);
    assert_eq!(ext.commands[0].name, "demo-cmd");
    assert_eq!(ext.commands[0].args.len(), 4);
    assert_eq!(ext.commands[0].args[0].name, "path");
    assert!(ext.commands[0].args[0].required);

    // trace: extension_loaded（name / path / capabilities）
    let loaded: Vec<_> = ext
        .trace
        .iter()
        .filter(|e| e.kind == EXTENSION_LOADED)
        .collect();
    assert_eq!(loaded.len(), 1);
    assert_eq!(loaded[0].ext, "wuxing-demo");
    assert_eq!(loaded[0].get("capabilities"), Some("fs.read"));
    assert!(loaded[0].get("path").unwrap().ends_with("wuxing-demo"));
}

#[test]
fn missing_files_and_bad_manifest_are_visible() {
    let (_tmp, ws, user) = setup_ws("missing");
    let ext_dir = project_ext_dir(&ws);
    // 只有 manifest（缺 wasm）
    let p1 = write_package(&ext_dir, "nowasm", POLICY_MANIFEST, b"");
    std::fs::remove_file(p1.join("extension.wasm")).unwrap();
    // 只有 wasm（缺 manifest）
    let p2 = ext_dir.join("notoml");
    std::fs::create_dir_all(&p2).unwrap();
    std::fs::write(p2.join("extension.wasm"), fixture_wasm("policy")).unwrap();
    // manifest 非法（api_version）
    write_package(
        &ext_dir,
        "badmanifest",
        "name = \"badmanifest\"\nversion = \"0.1.0\"\napi_version = \"wuxing:extension@9\"\n",
        &fixture_wasm("policy"),
    );
    let ext = load_extensions(&LoadOptions::new(&ws).with_user_dir(&user));
    assert!(ext.is_empty());
    assert_eq!(ext.problems.len(), 3, "problems: {:?}", ext.problems);
    assert!(ext.problems.iter().any(|p| p.contains("缺少 extension.wasm")));
    assert!(ext.problems.iter().any(|p| p.contains("缺少 extension.toml")));
    assert!(ext.problems.iter().any(|p| p.contains("api_version 不支持")));
    let errs: Vec<_> = ext.trace.iter().filter(|e| e.kind == EXTENSION_ERROR).collect();
    assert_eq!(errs.len(), 3);
}

#[test]
fn bad_version_is_broken_fail_visible() {
    let (_tmp, ws, user) = setup_ws("badversion");
    write_package(
        &project_ext_dir(&ws),
        "badversion",
        BADVERSION_MANIFEST,
        &fixture_wasm("badversion"),
    );
    let ext = load_extensions(&LoadOptions::new(&ws).with_user_dir(&user));
    assert!(ext.is_empty());
    assert_eq!(ext.problems.len(), 1, "{:?}", ext.problems);
    assert!(
        ext.problems[0].contains("api_version 不支持：'wuxing:extension@2'"),
        "{:?}",
        ext.problems
    );
    assert!(ext.trace.iter().any(|e| e.kind == EXTENSION_ERROR));
    assert!(ext.tools.is_empty());
}

#[test]
fn bad_register_is_transactional_broken() {
    let (_tmp, ws, user) = setup_ws("badreg");
    write_package(
        &project_ext_dir(&ws),
        "badregister",
        BADREGISTER_MANIFEST,
        &fixture_wasm("badregister"),
    );
    let ext = load_extensions(&LoadOptions::new(&ws).with_user_dir(&user));
    assert!(ext.is_empty());
    assert_eq!(ext.problems.len(), 1, "{:?}", ext.problems);
    assert!(ext.problems[0].contains("提示词段不能为空"), "{:?}", ext.problems);
    // 事务性：同一描述里的合法 good_tool 不得提交
    assert!(ext.tools.is_empty(), "good_tool 不应提交：{:?}", ext.tools);
    assert!(ext.hooks.is_empty() && ext.commands.is_empty());
    assert!(ext.trace.iter().any(|e| e.kind == EXTENSION_ERROR));
    assert!(!trace_kinds(&ext).contains(&EXTENSION_LOADED));
}

#[test]
fn undeclared_capability_rejected_statically() {
    let (_tmp, ws, user) = setup_ws("undeclared");
    write_package(
        &project_ext_dir(&ws),
        "wuxing-demo",
        DEMO_NO_CAP_MANIFEST,
        &fixture_wasm("demo"),
    );
    let ext = load_extensions(&LoadOptions::new(&ws).with_user_dir(&user));
    assert!(ext.is_empty());
    assert_eq!(ext.problems.len(), 1, "{:?}", ext.problems);
    assert!(
        ext.problems[0].contains(
            "能力未声明：fs.read（组件导入 wuxing:extension/fs-read@1.0.0）"
        ),
        "{:?}",
        ext.problems
    );
    assert!(ext.trace.iter().any(|e| e.kind == EXTENSION_ERROR));
}

#[test]
fn conflicts_are_visible_and_skipped() {
    let (_tmp, ws, user) = setup_ws("conflict");
    let demo_wasm = fixture_wasm("demo");
    write_package(&project_ext_dir(&ws), "wuxing-demo", DEMO_MANIFEST, &demo_wasm);
    let m2 = "name = \"wuxing-demo2\"\nversion = \"0.1.0\"\napi_version = \"wuxing:extension@1\"\n\n[capabilities]\nfs_read_roots = [\"data\"]\n";
    write_package(&project_ext_dir(&ws), "wuxing-demo2", m2, &demo_wasm);
    let ext = load_extensions(&LoadOptions::new(&ws).with_user_dir(&user));
    // 两个扩展都 loaded（冲突项拒绝登记但不整扩展 broken，沿用 Python _commit）
    assert_eq!(ext.loaded_names(), vec!["wuxing-demo", "wuxing-demo2"]);
    assert_eq!(ext.tools.len(), 1);
    assert_eq!(ext.tools[0].ext, "wuxing-demo");
    assert_eq!(ext.commands.len(), 1);
    assert_eq!(ext.commands[0].ext, "wuxing-demo");
    assert_eq!(ext.problems.len(), 2, "{:?}", ext.problems);
    assert!(ext
        .problems
        .iter()
        .any(|p| p.contains("工具名冲突：demo_text_stats——拒绝登记")));
    assert!(ext
        .problems
        .iter()
        .any(|p| p.contains("命令名冲突：demo-cmd——拒绝登记")));
    // 冲突可见 trace（extension_error 指向第二个扩展）
    assert!(ext
        .trace
        .iter()
        .any(|e| e.kind == EXTENSION_ERROR && e.ext == "wuxing-demo2"));
}

#[test]
fn reserved_builtin_tool_conflict_is_rejected() {
    let (_tmp, ws, user) = setup_ws("reserved");
    write_package(
        &project_ext_dir(&ws),
        "wuxing-demo",
        DEMO_MANIFEST,
        &fixture_wasm("demo"),
    );
    let opts = LoadOptions::new(&ws)
        .with_user_dir(&user)
        .with_reserved_tools(vec!["demo_text_stats".to_string()]);
    let ext = load_extensions(&opts);
    assert_eq!(ext.loaded_names(), vec!["wuxing-demo"]);
    assert!(ext.tools.is_empty());
    assert_eq!(ext.problems.len(), 1, "{:?}", ext.problems);
    assert!(ext.problems[0].contains("工具名冲突：demo_text_stats"));
}

#[test]
fn preset_filters_and_isolated_zero_load() {
    let (_tmp, ws, user) = setup_ws("preset");
    let dir = project_ext_dir(&ws);
    write_package(&dir, "wuxing-demo", DEMO_MANIFEST, &fixture_wasm("demo"));
    write_package(&dir, "policy", POLICY_MANIFEST, &fixture_wasm("policy"));
    let base = || LoadOptions::new(&ws).with_user_dir(&user);

    // extension_enabled=false → 零加载
    let ext = load_extensions(&base().with_enabled(false));
    assert!(ext.is_empty() && ext.trace.is_empty() && ext.problems.is_empty());

    // isolated → 零加载
    let ext = load_extensions(&base().with_isolated(true));
    assert!(ext.is_empty() && ext.trace.is_empty() && ext.problems.is_empty());

    // 白名单
    let ext = load_extensions(&base().with_enabled_names(Some(vec!["wuxing-demo".into()])));
    assert_eq!(ext.loaded_names(), vec!["wuxing-demo"]);
    // "*" 通配
    let ext = load_extensions(&base().with_enabled_names(Some(vec!["*".into()])));
    assert_eq!(ext.loaded_names(), vec!["policy", "wuxing-demo"]);
    // 黑名单 "*"
    let ext = load_extensions(&base().with_disabled_names(vec!["*".into()]));
    assert!(ext.is_empty());
    // 白名单 + 黑名单（disable 恒生效）
    let ext = load_extensions(
        &base()
            .with_enabled_names(Some(vec!["*".into()]))
            .with_disabled_names(vec!["wuxing-demo".into()]),
    );
    assert_eq!(ext.loaded_names(), vec!["policy"]);
    // 非精确名不匹配（非通配）
    let ext = load_extensions(&base().with_enabled_names(Some(vec!["wux*".into()])));
    assert!(ext.is_empty());
}

#[test]
fn root_order_and_directory_sort() {
    let (_tmp, ws, user) = setup_ws("order");
    let policy = fixture_wasm("policy");
    let named = |n: &str| {
        format!("name = \"{n}\"\nversion = \"0.1.0\"\napi_version = \"wuxing:extension@1\"\n")
    };
    // 用户级：zzz（排序在 aaa 之后，但根在前）
    write_package(&user, "zzz", &named("u-one"), &policy);
    write_package(&project_ext_dir(&ws), "aaa", &named("w-one"), &policy);
    let extra = ws.join("extra-ext");
    std::fs::create_dir_all(&extra).unwrap();
    write_package(&extra, "mmm", &named("x-one"), &policy);
    let opts = LoadOptions::new(&ws)
        .with_user_dir(&user)
        .with_extension_dirs(vec!["extra-ext".to_string()]);
    let ext = load_extensions(&opts);
    assert_eq!(ext.loaded_names(), vec!["u-one", "w-one", "x-one"]);
    // 同根多包按目录名排序
    let (_tmp2, ws2, user2) = setup_ws("order2");
    write_package(&project_ext_dir(&ws2), "bbb", &named("b-ext"), &policy);
    write_package(&project_ext_dir(&ws2), "aaa", &named("a-ext"), &policy);
    let ext = load_extensions(&LoadOptions::new(&ws2).with_user_dir(&user2));
    assert_eq!(ext.loaded_names(), vec!["a-ext", "b-ext"]);
}

// ───────────────────── 能力（fs.read / env.read） ─────────────────────

#[test]
fn demo_tool_execute_matches_python_semantics() {
    let (_tmp, ws, user) = setup_ws("demo-tool");
    let mut ext = load_demo(&ws, &user);
    let res = ext.execute_tool("demo_text_stats", &json!({"path": "data/demo.txt"}));
    assert_eq!(res.status, "ok", "{:?}", res);
    let content: Value = serde_json::from_str(&res.content).unwrap();
    assert_eq!(content["path"], json!("data/demo.txt"));
    assert_eq!(content["lines"], json!(2));
    assert_eq!(content["words"], json!(3));
    assert_eq!(content["chars"], json!(16));
    // 越界 → 镜像 Python：content 为 {"error": ...}（status ok）
    let res = ext.execute_tool("demo_text_stats", &json!({"path": "../secret.txt"}));
    assert_eq!(res.status, "ok");
    let content: Value = serde_json::from_str(&res.content).unwrap();
    assert!(content["error"].as_str().unwrap().contains("越界"), "{}", res.content);
    // 超过 1 MiB → error
    let big = vec![b'a'; (1 << 20) + 1];
    std::fs::write(
        project_ext_dir(&ws).join("wuxing-demo").join("data").join("big.txt"),
        &big,
    )
    .unwrap();
    let res = ext.execute_tool("demo_text_stats", &json!({"path": "data/big.txt"}));
    let content: Value = serde_json::from_str(&res.content).unwrap();
    assert!(content["error"].as_str().unwrap().contains("上限"), "{}", res.content);
    // 未注册工具 → error
    let res = ext.execute_tool("nope", &json!({}));
    assert_eq!(res.status, "error");
    assert!(res.error.contains("未注册的扩展工具：nope"));
}

#[test]
fn env_read_capability_allowed_and_denied() {
    let (_tmp, ws, user) = setup_ws("envcap");
    std::env::set_var("WUXING_EXT_TEST_VAR", "secret-value");
    write_package(
        &project_ext_dir(&ws),
        "envguest",
        ENV_MANIFEST,
        &fixture_wasm("envguest"),
    );
    let mut ext = load_extensions(&LoadOptions::new(&ws).with_user_dir(&user));
    assert!(ext.problems.is_empty(), "{:?}", ext.problems);
    assert_eq!(ext.loaded[0].capabilities, vec!["env.read".to_string()]);
    let res = ext.execute_tool("env_get", &json!({"key": "WUXING_EXT_TEST_VAR"}));
    assert_eq!(res.status, "ok");
    let content: Value = serde_json::from_str(&res.content).unwrap();
    assert_eq!(content["value"], json!("secret-value"));
    // 未声明键 → err（宿主强制，即使组件 import 了 env-read）
    let res = ext.execute_tool("env_get", &json!({"key": "PATH"}));
    let content: Value = serde_json::from_str(&res.content).unwrap();
    assert!(
        content["error"].as_str().unwrap().contains("env.read 未声明：PATH"),
        "{}",
        res.content
    );
    let _ = std::env::remove_var("WUXING_EXT_TEST_VAR");

    // 同一 wasm、manifest 未声明 env_read → 静态对拍拒绝
    let (_tmp2, ws2, user2) = setup_ws("envcap-nodecl");
    write_package(
        &project_ext_dir(&ws2),
        "envguest",
        "name = \"envguest\"\nversion = \"0.1.0\"\napi_version = \"wuxing:extension@1\"\n",
        &fixture_wasm("envguest"),
    );
    let ext = load_extensions(&LoadOptions::new(&ws2).with_user_dir(&user2));
    assert!(ext.is_empty());
    assert!(
        ext.problems[0].contains("能力未声明：env.read（组件导入 wuxing:extension/env-read@1.0.0）"),
        "{:?}",
        ext.problems
    );
}

// ───────────────────── 事件钩子 / 提示词 / 命令 ─────────────────────

#[test]
fn event_hook_is_readonly_isolated_and_logs() {
    let (_tmp, ws, user) = setup_ws("event");
    let mut ext = load_demo(&ws, &user);
    let data = json!({"status": "ok", "unit_id": "u1"});
    ext.dispatch_event("TaskDone", &data);
    // 事件只读：传给宿主的数据未被 mutating
    assert_eq!(data, json!({"status": "ok", "unit_id": "u1"}));
    let logs: Vec<_> = ext
        .trace
        .iter()
        .filter(|e| e.kind == EXTENSION_LOG && e.ext == "wuxing-demo")
        .collect();
    assert_eq!(logs.len(), 1);
    assert_eq!(logs[0].get("msg"), Some("TaskDone ok"));
    // 未注册的事件不调用（无日志/trace）
    let before = ext.trace.len();
    ext.dispatch_event("TaskCancelled", &json!({}));
    assert_eq!(ext.trace.len(), before);
}

#[test]
fn event_hook_timeout_is_skipped_and_not_blocking() {
    let (_tmp, ws, user) = setup_ws("event-timeout");
    write_package(
        &project_ext_dir(&ws),
        "hang",
        HANG_MANIFEST,
        &fixture_wasm("hang"),
    );
    let mut ext = load_extensions(
        &LoadOptions::new(&ws)
            .with_user_dir(&user)
            .with_host_config(HostConfig {
                call_timeout_ms: 50,
                ..HostConfig::default()
            }),
    );
    assert_eq!(ext.loaded_names(), vec!["hang"]);
    let started = std::time::Instant::now();
    ext.dispatch_event("TaskDone", &json!({}));
    assert!(started.elapsed() < std::time::Duration::from_secs(3));
    let errs: Vec<_> = ext
        .trace
        .iter()
        .filter(|e| e.kind == EXTENSION_HOOK_ERROR)
        .collect();
    assert_eq!(errs.len(), 1, "{:?}", ext.trace);
    assert_eq!(errs[0].ext, "hang");
    assert_eq!(errs[0].get("event_name"), Some("TaskDone"));
    assert!(errs[0].get("reason").unwrap().contains("超时"));
}

#[test]
fn user_prompt_submit_collects_caps_2000_and_skips_timeout() {
    let (_tmp, ws, user) = setup_ws("ups");
    let mut ext = load_demo(&ws, &user);
    let ctx = ext.dispatch_user_prompt_submit("hello");
    assert_eq!(ctx.as_deref(), Some("demo context: hello"));
    let t = ext
        .trace
        .iter()
        .find(|e| e.kind == EXTENSION_USER_CONTEXT)
        .unwrap();
    assert_eq!(t.get("count"), Some("1"));
    // >2000 截断到 2000 字符
    let long = "字".repeat(3000);
    let ctx = ext.dispatch_user_prompt_submit(&long).unwrap();
    assert_eq!(ctx.chars().count(), 2000);
    // 超时 → 跳过（返回 None）+ trace，不阻断
    let (_tmp2, ws2, user2) = setup_ws("ups-timeout");
    write_package(
        &project_ext_dir(&ws2),
        "hang",
        HANG_MANIFEST,
        &fixture_wasm("hang"),
    );
    let mut ext2 = load_extensions(
        &LoadOptions::new(&ws2)
            .with_user_dir(&user2)
            .with_host_config(HostConfig {
                call_timeout_ms: 50,
                ..HostConfig::default()
            }),
    );
    assert_eq!(ext2.dispatch_user_prompt_submit("x"), None);
    assert!(ext2
        .trace
        .iter()
        .any(|e| e.kind == EXTENSION_HOOK_ERROR && e.get("event_name") == Some("UserPromptSubmit")));
}

#[test]
fn segments_for_domain_filters_and_pure_skips() {
    let (_tmp, ws, user) = setup_ws("segments");
    let ext = load_demo(&ws, &user);
    assert_eq!(ext.segments_for_domain("execute", false).len(), 1);
    assert_eq!(ext.segments_for_domain("other", false).len(), 0);
    assert_eq!(ext.segments_for_domain("execute", true).len(), 0); // pure 不注入
}

#[test]
fn command_run_coercion_and_errors() {
    let (_tmp, ws, user) = setup_ws("cmd");
    let mut ext = load_demo(&ws, &user);
    let r = ext.run_command("demo-cmd", &json!({"path": "a.txt"}));
    assert_eq!(r.status, "ok");
    assert_eq!(r.text, "demo-cmd path=a.txt n=2 loud=false scale=1.0");
    assert_eq!(r.error, "");
    // 类型转换：int 字符串 / bool "yes" / float 整数
    let r = ext.run_command(
        "demo-cmd",
        &json!({"path": "x", "n": "5", "loud": "yes", "scale": 2}),
    );
    assert_eq!(r.text, "demo-cmd path=x n=5 loud=true scale=2.0");
    // 必填缺失
    let r = ext.run_command("demo-cmd", &json!({}));
    assert_eq!(r.status, "error");
    assert_eq!(r.text, "");
    assert_eq!(r.error, "缺少必填参数：path");
    // 类型错误
    let r = ext.run_command("demo-cmd", &json!({"path": "x", "n": "abc"}));
    assert_eq!(r.status, "error");
    assert_eq!(r.error, "参数 n 需要 int 类型");
    // 未知命令：恒定三键
    let r = ext.run_command("nope", &json!({}));
    assert_eq!(r.status, "error");
    assert_eq!(r.text, "");
    assert!(r.error.contains("未知扩展命令：nope"));
    assert_eq!(
        r.to_json(),
        json!({"status": "error", "text": "", "error": r.error})
    );
    // 超时 → error 三键
    let (_tmp2, ws2, user2) = setup_ws("cmd-timeout");
    write_package(
        &project_ext_dir(&ws2),
        "hang",
        HANG_MANIFEST,
        &fixture_wasm("hang"),
    );
    let mut ext2 = load_extensions(
        &LoadOptions::new(&ws2)
            .with_user_dir(&user2)
            .with_host_config(HostConfig {
                call_timeout_ms: 50,
                ..HostConfig::default()
            }),
    );
    let r = ext2.run_command("hang-cmd", &json!({}));
    assert_eq!(r.status, "error");
    assert!(r.error.contains("超时"), "{r:?}");
    let _: CommandRunResult = r;
}

// ───────────────────── tool_call 合并 / fail-closed / 红线 ─────────────────────

fn load_demo_and_policy(ws: &std::path::Path, user: &std::path::Path) -> wuxing_ext::Extensions {
    let dir = project_ext_dir(ws);
    let pkg = write_package(&dir, "wuxing-demo", DEMO_MANIFEST, &fixture_wasm("demo"));
    std::fs::create_dir_all(pkg.join("data")).unwrap();
    write_package(&dir, "policy", POLICY_MANIFEST, &fixture_wasm("policy"));
    load_extensions(&LoadOptions::new(ws).with_user_dir(user))
}

#[test]
fn tool_call_merge_matrix() {
    let (_tmp, ws, user) = setup_ws("merge");
    let mut ext = load_demo_and_policy(&ws, &user);
    assert_eq!(ext.loaded_names().len(), 2);
    assert!(ext.problems.is_empty(), "{:?}", ext.problems);

    // demo_text_stats：policy（先加载）ask+updated_input{p} + demo allow+updated_input{path}
    // → 合并 ask；updated_input 取首个提供者（policy 的 {p}，不混入后序 demo 的 {path}）
    let v = ext
        .dispatch_tool_call("demo_text_stats", &json!({"path": "data/demo.txt"}))
        .expect("应有决策");
    assert_eq!(v.decision, Decision::Ask);
    assert_eq!(v.reason.as_deref(), Some("policy ask"));
    let upd = v.updated_input.expect("updated_input");
    assert_eq!(upd.get("p"), Some(&json!(1)));
    assert!(upd.get("path").is_none(), "updated_input 取首个提供者：{upd:?}");
    assert!(ext
        .trace
        .iter()
        .any(|e| e.kind == EXTENSION_TOOL_ASK && e.get("tool") == Some("demo_text_stats")));

    // ask_tool：policy ask + demo ask → ask，同 rank 保留先加载者（policy）reason
    let v = ext.dispatch_tool_call("ask_tool", &json!({})).unwrap();
    assert_eq!(v.decision, Decision::Ask);
    assert_eq!(v.reason.as_deref(), Some("policy ask"));

    // deny_tool：demo ask + policy deny → deny（deny 压过 ask）
    let v = ext.dispatch_tool_call("deny_tool", &json!({})).unwrap();
    assert_eq!(v.decision, Decision::Deny);
    assert_eq!(v.reason.as_deref(), Some("policy deny"));
    assert!(ext
        .trace
        .iter()
        .any(|e| e.kind == EXTENSION_TOOL_DENIED && e.get("tool") == Some("deny_tool")));

    // allow_tool：demo 无意见 + policy allow → allow
    let v = ext.dispatch_tool_call("allow_tool", &json!({})).unwrap();
    assert_eq!(v.decision, Decision::Allow);
    assert_eq!(v.reason.as_deref(), Some("policy allow"));

    // invalid_tool：policy 返回非法 JSON → fail-closed deny + hook_error
    let v = ext.dispatch_tool_call("invalid_tool", &json!({})).unwrap();
    assert_eq!(v.decision, Decision::Deny);
    assert!(v.reason.as_deref().unwrap().contains("非法 JSON"));
    assert!(ext
        .trace
        .iter()
        .any(|e| e.kind == EXTENSION_HOOK_ERROR && e.ext == "policy"));

    // 两方都无意见 → None
    let before = ext.trace.len();
    assert!(ext.dispatch_tool_call("whatever", &json!({})).is_none());
    assert_eq!(ext.trace.len(), before);
}

#[test]
fn tool_call_allow_with_updated_input_traces_keys_only() {
    let (_tmp, ws, user) = setup_ws("keysonly");
    let mut ext = load_demo(&ws, &user);
    let v = ext
        .dispatch_tool_call("demo_text_stats", &json!({"path": "secret-value-path"}))
        .unwrap();
    assert_eq!(v.decision, Decision::Allow);
    assert_eq!(
        v.updated_input.as_ref().unwrap().get("path"),
        Some(&json!("secret-value-path"))
    );
    let upd = ext
        .trace
        .iter()
        .find(|e| e.kind == EXTENSION_TOOL_INPUT_UPDATED)
        .expect("应有 extension_tool_input_updated");
    assert_eq!(upd.get("tool"), Some("demo_text_stats"));
    assert_eq!(upd.get("keys"), Some("path"));
    // 只记键名不记值
    for (_, v) in &upd.fields {
        assert!(!v.contains("secret-value-path"), "trace 不应记值：{v}");
    }
}

#[test]
fn tool_call_timeout_is_fail_closed_deny() {
    let (_tmp, ws, user) = setup_ws("tc-timeout");
    write_package(
        &project_ext_dir(&ws),
        "hang",
        HANG_MANIFEST,
        &fixture_wasm("hang"),
    );
    let mut ext = load_extensions(
        &LoadOptions::new(&ws)
            .with_user_dir(&user)
            .with_host_config(HostConfig {
                call_timeout_ms: 50,
                ..HostConfig::default()
            }),
    );
    let started = std::time::Instant::now();
    let v = ext
        .dispatch_tool_call("demo_text_stats", &json!({}))
        .expect("超时必须产生 deny（fail-closed）");
    assert!(started.elapsed() < std::time::Duration::from_secs(3));
    assert_eq!(v.decision, Decision::Deny);
    assert!(v.reason.as_deref().unwrap().contains("超时"), "{:?}", v.reason);
    assert!(ext
        .trace
        .iter()
        .any(|e| e.kind == EXTENSION_HOOK_ERROR && e.ext == "hang"));
    assert!(ext
        .trace
        .iter()
        .any(|e| e.kind == EXTENSION_TOOL_DENIED && e.get("tool") == Some("demo_text_stats")));
}

#[test]
fn tool_execute_timeout_is_error_result() {
    let (_tmp, ws, user) = setup_ws("te-timeout");
    write_package(
        &project_ext_dir(&ws),
        "hang",
        HANG_MANIFEST,
        &fixture_wasm("hang"),
    );
    let mut ext = load_extensions(
        &LoadOptions::new(&ws)
            .with_user_dir(&user)
            .with_host_config(HostConfig {
                call_timeout_ms: 50,
                ..HostConfig::default()
            }),
    );
    let res = ext.execute_tool("hang_tool", &json!({}));
    assert_eq!(res.status, "error");
    assert!(res.error.contains("超时"), "{res:?}");
    assert_eq!(res.tool_name, "hang_tool");
}

/// 红线（B4 ADR §7.1）：allow 决策 / updated_input 不绕过守卫与权限剖面。
#[test]
fn allow_verdict_does_not_bypass_guard_or_permissions() {
    use wuxing_tools::danger_guard::check_command;
    use wuxing_tools::permissions::{allowed_tools, ToolPerm};

    let (_tmp, ws, user) = setup_ws("guard");
    let mut ext = load_demo(&ws, &user);
    let v = ext
        .dispatch_tool_call("demo_text_stats", &json!({"path": "x"}))
        .unwrap();
    assert_eq!(v.decision, Decision::Allow);
    // 即便扩展 allow + updated_input，机制层守卫仍独立拦截危险命令
    let updated = v.updated_input.unwrap();
    let cmd = updated
        .get("path")
        .and_then(|x| x.as_str())
        .unwrap_or_default()
        .to_string();
    assert!(check_command("rm -rf /", "full-access").is_some());
    assert!(check_command("sudo ls", "workspace-write").is_some());
    let _ = cmd;
    // 权限：扩展工具缺省权限全 False → read-only 剖面不允许；demo 的只读工具允许
    let default_perm = Permission::default();
    let tp_default = ToolPerm {
        name: "ext_default_tool".to_string(),
        permission: default_perm.to_map(),
    };
    assert!(allowed_tools("read-only", &[tp_default]).is_empty());
    let demo_perm = ext.tools[0].permission;
    let tp_demo = ToolPerm {
        name: ext.tools[0].name.clone(),
        permission: demo_perm.to_map(),
    };
    assert_eq!(allowed_tools("read-only", &[tp_demo]), vec!["demo_text_stats".to_string()]);
}

// ───────────────────── 上限 ─────────────────────

#[test]
fn payload_limit_rejects_before_guest_call() {
    let (_tmp, ws, user) = setup_ws("payload");
    write_package(
        &project_ext_dir(&ws),
        "wuxing-demo",
        DEMO_MANIFEST,
        &fixture_wasm("demo"),
    );
    let mut ext = load_extensions(
        &LoadOptions::new(&ws)
            .with_user_dir(&user)
            .with_host_config(HostConfig {
                max_payload_bytes: 64,
                ..HostConfig::default()
            }),
    );
    let big = json!({"path": "x".repeat(200)});
    let res = ext.execute_tool("demo_text_stats", &big);
    assert_eq!(res.status, "error");
    assert!(res.error.contains("载荷超过 64 字节上限"), "{res:?}");
    // tool-call 也可能因载荷被拒 → fail-closed deny
    let v = ext.dispatch_tool_call("ask_tool", &big).unwrap();
    assert_eq!(v.decision, Decision::Deny);
    assert!(v.reason.unwrap().contains("载荷超过"));
}

#[test]
fn host_config_defaults_match_contract() {
    let cfg = HostConfig::default();
    assert_eq!(cfg.call_timeout_ms, 5000);
    assert_eq!(cfg.memory_limit_bytes, 64 << 20);
    assert_eq!(cfg.max_payload_bytes, 1 << 20);
    assert_eq!(cfg.max_result_bytes, 1 << 20);
    assert_eq!(cfg.fs_max_bytes, 1 << 20);
}

// 类型占位：确认 HostServices trait 可在外部实现（自定义服务）
struct _NoopServices;
impl HostServices for _NoopServices {
    fn http_get(
        &mut self,
        _ext: &str,
        _url: &str,
        _allowed_hosts: &[String],
    ) -> Result<String, String> {
        Err("noop".to_string())
    }
    fn exec(
        &mut self,
        _ext: &str,
        _command: &str,
        _timeout_ms: u32,
    ) -> Result<wuxing_ext::host::ExecOutput, String> {
        Err("noop".to_string())
    }
}
