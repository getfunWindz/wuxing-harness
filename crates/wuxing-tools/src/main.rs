//! wuxing-tools JSONL runner（差分对照用）：
//!   wuxing-tools --workspace <dir>  < calls.jsonl  > results.jsonl
//! 输入每行：{"id": <any>, "call": "read_file|write_file|glob|grep|todo_write|bash|run_tests|sandbox|danger_guard|permissions|outside_write|shell", "args": {...}}
//! 输出每行：{"id": <any>, "status": "...", "content": "...", "error": "...", "tool_name": "..."}
use serde::Deserialize;
use std::collections::BTreeMap;
use std::io::{BufRead, Write};

use wuxing_tools::ask_user::ask_user;
use wuxing_tools::bash::{run_bash, BashConfig};
use wuxing_tools::code_mode::{run_code_mode, CodeModeConfig};
use wuxing_tools::danger_guard::check_command as danger_check;
use wuxing_tools::mcp_client::McpServerConfig;
use wuxing_tools::mcp_policy::{
    backoff_ms, env_for, mcp_tool_name, scrub_env, should_unload, tool_permission, transport_of,
    unloaded_error, validate_server_name, ReconnectBudget,
};
use wuxing_tools::mcp_pool::{
    execute_tool as mcp_execute_tool, list_tools as mcp_list_tools, load_mcp_tools, McpPool,
};
use wuxing_tools::outside_write::detect_outside_writes;
use wuxing_tools::permissions::{allowed_tools, ToolPerm};
use wuxing_tools::run_tests::run_tests;
use wuxing_tools::sandbox::{
    describe, policy_line, render_container_command, template_hash, validate_container_template,
    MODES,
};
use wuxing_tools::session_search::session_search;
use wuxing_tools::shells::resolve_shell;
use wuxing_tools::skill_tool::{
    install_skill_execute, load_skill, search_skills_tool, InstallArgs, InstallSkillState,
};
use wuxing_tools::skills::SkillRegistry;
use wuxing_tools::web_fetch::{self, WebFetchConfig};
use wuxing_tools::web_policy::{check_url, host_allowed, is_private_host, resolve_private};
use wuxing_tools::tools::{glob, grep, read_file, todo_write, write_file, ToolResult};
use wuxing_tools::workspace::Workspace;

#[derive(Deserialize)]
struct Call {
    #[serde(default)]
    id: serde_json::Value,
    call: String,
    #[serde(default)]
    args: serde_json::Value,
}

fn ok_json(tool: &str, v: serde_json::Value) -> ToolResult {
    ToolResult::ok(tool, serde_json::to_string(&v).unwrap_or_default())
}

fn bash_cfg(args: &serde_json::Value) -> Result<BashConfig, String> {
    let mode = args
        .get("sandbox_mode")
        .and_then(|v| v.as_str())
        .unwrap_or("native")
        .to_string();
    if !MODES.contains(&mode.as_str()) {
        return Err(format!("不支持的沙箱档位: {mode}"));
    }
    Ok(BashConfig {
        timeout: args
            .get("default_timeout")
            .and_then(|v| v.as_f64())
            .unwrap_or(120.0),
        sandbox_enabled: args
            .get("sandbox_enabled")
            .and_then(|v| v.as_bool())
            .unwrap_or(true),
        sandbox_mode: mode,
        container_template: args
            .get("container_template")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string(),
        shell_path: args
            .get("shell_path")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string(),
    })
}

fn string_list(v: Option<&serde_json::Value>) -> Vec<String> {
    v.and_then(|x| x.as_array())
        .map(|a| {
            a.iter()
                .filter_map(|s| s.as_str())
                .map(|s| s.to_string())
                .collect()
        })
        .unwrap_or_default()
}

fn inner_call(ws: &Workspace, name: &str, args: &serde_json::Value) -> ToolResult {
    let s = |k: &str| {
        args.get(k)
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string()
    };
    let i = |k: &str| args.get(k).and_then(|v| v.as_i64()).unwrap_or(0);
    match name {
        "read_file" => read_file(ws, &s("path"), i("offset"), i("limit")),
        "write_file" => write_file(ws, &s("path"), &s("content")),
        "glob" => glob(ws, &s("pattern"), &s("path"), i("max_results")),
        "grep" => grep(
            ws,
            &s("pattern"),
            &s("path"),
            &s("include"),
            i("max_results"),
            args.get("case_insensitive")
                .and_then(|v| v.as_bool())
                .unwrap_or(false),
        ),
        "todo_write" => todo_write(args.get("items").unwrap_or(&serde_json::Value::Null)),
        "bash" => {
            if let Some(reason) = danger_check(&s("command"), "workspace-write") {
                return ToolResult::blocked("bash", reason);
            }
            match bash_cfg(args) {
                Ok(cfg) => run_bash(
                    ws,
                    &s("command"),
                    args.get("timeout").and_then(|v| v.as_f64()),
                    &cfg,
                ),
                Err(e) => ToolResult::error("bash", e),
            }
        }
        "run_tests" => match bash_cfg(args) {
            Ok(cfg) => run_tests(
                ws,
                &s("command"),
                args.get("timeout").and_then(|v| v.as_f64()),
                &cfg,
            ),
            Err(e) => ToolResult::error("run_tests", e),
        },
        other => ToolResult::error(other, format!("unknown tool: {other}")),
    }
}

fn skill_registry(ws: &Workspace) -> SkillRegistry {
    SkillRegistry {
        user_dir: Some(ws.root.join("user-skills")),
        project_dir: Some(ws.root.join(".agents").join("skills")),
        ..SkillRegistry::default()
    }
}

fn subst_ws(s: &str, ws: &Workspace) -> String {
    let out = s.replace("{WS}", &ws.root.display().to_string());
    match std::env::var("PARITY_HTTP_BASE") {
        Ok(base) => out.replace("{HTTP_BASE}", &base),
        Err(_) => out,
    }
}

fn hex_decode(s: &str) -> Vec<u8> {
    let bytes = s.as_bytes();
    let mut out = Vec::new();
    let mut i = 0usize;
    while i + 1 < bytes.len() {
        let hi = (bytes[i] as char).to_digit(16);
        let lo = (bytes[i + 1] as char).to_digit(16);
        match (hi, lo) {
            (Some(h), Some(l)) => out.push(((h << 4) | l) as u8),
            _ => break,
        }
        i += 2;
    }
    out
}

fn web_fetch_dispatch(ws: &Workspace, args: &serde_json::Value) -> ToolResult {
    let s = |k: &str| {
        args.get(k)
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string()
    };
    let op = s("op");
    match op.as_str() {
        "execute" => {
            let cfg = WebFetchConfig::new(
                args.get("enabled").and_then(|v| v.as_bool()).unwrap_or(false),
                string_list(args.get("allow")),
                string_list(args.get("deny")),
            );
            let url = subst_ws(&s("url"), ws);
            let max_chars = args.get("max_chars").and_then(|v| v.as_i64()).unwrap_or(0);
            web_fetch::execute(ws, &cfg, &url, max_chars)
        }
        "html_to_text" => {
            let html = args.get("html").and_then(|v| v.as_str()).unwrap_or("");
            ok_json(
                "web_fetch",
                serde_json::json!({"value": web_fetch::html_to_text(html)}),
            )
        }
        "to_text" => {
            let body = hex_decode(&s("body_hex"));
            ok_json(
                "web_fetch",
                serde_json::json!({"value": web_fetch::to_text(&body, &s("content_type"))}),
            )
        }
        "http_get" => {
            let url = subst_ws(&s("url"), ws);
            let timeout = args.get("timeout").and_then(|v| v.as_f64()).unwrap_or(20.0);
            match web_fetch::http_get(&url, timeout) {
                Ok(r) => ok_json(
                    "web_fetch",
                    serde_json::json!({
                        "status": r.status,
                        "content_type": r.content_type,
                        "body": String::from_utf8_lossy(&r.body).to_string(),
                        "location": r.location,
                    }),
                ),
                Err(e) => ok_json("web_fetch", serde_json::json!({"error": e})),
            }
        }
        other => ToolResult::error("web_fetch", format!("unknown web_fetch op: {other}")),
    }
}

fn env_map(v: Option<&serde_json::Value>) -> BTreeMap<String, String> {
    let mut out = BTreeMap::new();
    if let Some(obj) = v.and_then(|x| x.as_object()) {
        for (k, val) in obj {
            if let Some(sv) = val.as_str() {
                out.insert(k.clone(), sv.to_string());
            }
        }
    }
    out
}

fn bool_map(v: Option<&serde_json::Value>) -> BTreeMap<String, bool> {
    let mut out = BTreeMap::new();
    if let Some(obj) = v.and_then(|x| x.as_object()) {
        for (k, val) in obj {
            out.insert(k.clone(), val.as_bool().unwrap_or(false));
        }
    }
    out
}

fn mcp_cfg_from_args(ws: &Workspace, args: &serde_json::Value) -> Result<McpServerConfig, String> {
    let server = args.get("server").and_then(|v| v.as_str()).unwrap_or("");
    let command = args
        .get("command")
        .and_then(|v| v.as_str())
        .unwrap_or("python")
        .to_string();
    let cfg_args: Vec<String> = string_list(args.get("args"))
        .iter()
        .map(|a| subst_ws(a, ws))
        .collect();
    let mut cfg = McpServerConfig::new(server, &command, cfg_args)?;
    cfg.url = subst_ws(args.get("url").and_then(|v| v.as_str()).unwrap_or(""), ws);
    cfg.env = env_map(args.get("env"));
    cfg.permissions = bool_map(args.get("permissions"));
    Ok(cfg)
}

fn mcp_adapter_rows(server: &str, tools: &[wuxing_tools::mcp_client::McpTool]) -> Vec<serde_json::Value> {
    tools
        .iter()
        .map(|t| {
            let name = mcp_tool_name(server, &t.name).unwrap_or_else(|_| t.name.clone());
            serde_json::json!({
                "name": name,
                "description": t.description,
                "input_schema": t.input_schema,
            })
        })
        .collect()
}

fn mcp_dispatch(
    ws: &Workspace,
    pool: &std::sync::Mutex<McpPool>,
    args: &serde_json::Value,
) -> ToolResult {
    let s = |k: &str| {
        args.get(k)
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string()
    };
    let op = s("op");
    let base_env: BTreeMap<String, String> = std::env::vars().collect();
    let timeout = args.get("timeout").and_then(|v| v.as_f64()).unwrap_or(30.0);
    match op.as_str() {
        "validate_name" => {
            let name = s("name");
            match validate_server_name(&name) {
                Ok(_) => ok_json("mcp", serde_json::json!({"ok": true, "value": name})),
                Err(e) => ok_json("mcp", serde_json::json!({"ok": false, "error": e})),
            }
        }
        "tool_name" => match mcp_tool_name(&s("server"), &s("tool")) {
            Ok(v) => ok_json("mcp", serde_json::json!({"ok": true, "value": v})),
            Err(e) => ok_json("mcp", serde_json::json!({"ok": false, "error": e})),
        },
        "transport" => ok_json(
            "mcp",
            serde_json::json!({"value": transport_of(&s("url"))}),
        ),
        "scrub_env" => {
            let env = env_map(args.get("env"));
            ok_json("mcp", serde_json::json!({"value": scrub_env(&env)}))
        }
        "env_for" => {
            let env = env_map(args.get("env"));
            let declared = env_map(args.get("declared"));
            ok_json(
                "mcp",
                serde_json::json!({"value": env_for(&env, &declared)}),
            )
        }
        "backoff" => {
            let attempt = args.get("attempt").and_then(|v| v.as_i64()).unwrap_or(0);
            ok_json("mcp", serde_json::json!({"value": backoff_ms(attempt)}))
        }
        "should_unload" => {
            let attempt = args.get("attempt").and_then(|v| v.as_i64()).unwrap_or(0);
            ok_json(
                "mcp",
                serde_json::json!({"value": should_unload(attempt)}),
            )
        }
        "budget" => {
            let mut b = ReconnectBudget::new();
            let mut out: Vec<serde_json::Value> = Vec::new();
            if let Some(arr) = args.get("steps").and_then(|v| v.as_array()) {
                for step in arr {
                    let sop = step.get("op").and_then(|v| v.as_str()).unwrap_or("");
                    let now = step.get("now").and_then(|v| v.as_f64()).unwrap_or(0.0);
                    match sop {
                        "failure" => out.push(serde_json::json!(b.on_failure(now))),
                        "gate" => out.push(serde_json::json!(b.gate(now))),
                        "success" => {
                            b.on_success();
                            out.push(serde_json::Value::Null);
                        }
                        other => out.push(serde_json::json!(format!("unknown step: {other}"))),
                    }
                }
            }
            ok_json(
                "mcp",
                serde_json::json!({
                    "results": out,
                    "attempts": b.attempts,
                    "unloaded": b.unloaded,
                    "next_at": b.next_at,
                }),
            )
        }
        "permission" => {
            let declared = bool_map(args.get("declared"));
            ok_json(
                "mcp",
                serde_json::json!({"value": tool_permission(&declared)}),
            )
        }
        "list_tools" => match mcp_cfg_from_args(ws, args) {
            Ok(cfg) => match mcp_list_tools(&cfg, &base_env, timeout) {
                Ok(tools) => ok_json(
                    "mcp",
                    serde_json::json!({"ok": true, "tools": mcp_adapter_rows(&cfg.name, &tools)}),
                ),
                Err(e) => ok_json(
                    "mcp",
                    serde_json::json!({"ok": false, "error": format!("{}: {}", e.kind, e.message)}),
                ),
            },
            Err(e) => ok_json("mcp", serde_json::json!({"ok": false, "error": e})),
        },
        "load_tools" => {
            let mut cfgs = Vec::new();
            if let Some(items) = args.get("configs").and_then(|v| v.as_array()) {
                for item in items {
                    if let Ok(c) = mcp_cfg_from_args(ws, item) {
                        cfgs.push(c);
                    }
                }
            }
            let loaded: Vec<serde_json::Value> = load_mcp_tools(&cfgs, &base_env, timeout)
                .iter()
                .map(|(server, t)| {
                    let name = mcp_tool_name(server, &t.name).unwrap_or_else(|_| t.name.clone());
                    serde_json::json!({
                        "name": name,
                        "description": t.description,
                        "input_schema": t.input_schema,
                    })
                })
                .collect();
            ok_json("mcp", serde_json::json!({"tools": loaded}))
        }
        "call_tool" => {
            let cfg = match mcp_cfg_from_args(ws, args) {
                Ok(c) => c,
                Err(e) => return ToolResult::error("mcp", e),
            };
            let tool = s("tool");
            let arguments = args
                .get("arguments")
                .cloned()
                .unwrap_or_else(|| serde_json::json!({}));
            let mut p = pool.lock().unwrap();
            mcp_execute_tool(&mut p, &cfg, &tool, &arguments, timeout)
        }
        "stats" => {
            let p = pool.lock().unwrap();
            ok_json("mcp", serde_json::json!({"value": p.stats()}))
        }
        "unloaded_error" => ok_json("mcp", serde_json::json!({"value": unloaded_error(&s("server"))})),
        other => ToolResult::error("mcp", format!("unknown mcp op: {other}")),
    }
}

fn dispatch(
    ws: &Workspace,
    install_state: &std::sync::Mutex<InstallSkillState>,
    pool: &std::sync::Mutex<McpPool>,
    call: &str,
    args: &serde_json::Value,
) -> ToolResult {
    let s = |k: &str| {
        args.get(k)
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string()
    };
    let i = |k: &str| args.get(k).and_then(|v| v.as_i64()).unwrap_or(0);
    match call {
        "read_file" => read_file(ws, &s("path"), i("offset"), i("limit")),
        "write_file" => write_file(ws, &s("path"), &s("content")),
        "glob" => glob(ws, &s("pattern"), &s("path"), i("max_results")),
        "grep" => grep(
            ws,
            &s("pattern"),
            &s("path"),
            &s("include"),
            i("max_results"),
            args.get("case_insensitive")
                .and_then(|v| v.as_bool())
                .unwrap_or(false),
        ),
        "todo_write" => todo_write(args.get("items").unwrap_or(&serde_json::Value::Null)),
        "bash" => match bash_cfg(args) {
            Ok(cfg) => run_bash(
                ws,
                &s("command"),
                args.get("timeout").and_then(|v| v.as_f64()),
                &cfg,
            ),
            Err(e) => ToolResult::error("bash", e),
        },
        "run_tests" => match bash_cfg(args) {
            Ok(cfg) => run_tests(
                ws,
                &s("command"),
                args.get("timeout").and_then(|v| v.as_f64()),
                &cfg,
            ),
            Err(e) => ToolResult::error("run_tests", e),
        },
        "ask_user" => ask_user(args.get("questions").unwrap_or(&serde_json::Value::Null)),
        "session_search" => session_search(
            ws,
            &s("query"),
            args.get("limit").and_then(|v| v.as_i64()).unwrap_or(0),
            args.get("max_results")
                .and_then(|v| v.as_i64())
                .unwrap_or(10),
        ),
        "run_script" => {
            let cfg = CodeModeConfig {
                timeout: args
                    .get("default_timeout")
                    .and_then(|v| v.as_f64())
                    .unwrap_or(120.0),
                max_calls: args.get("max_calls").and_then(|v| v.as_i64()).unwrap_or(64),
                out_max: args
                    .get("out_max")
                    .and_then(|v| v.as_u64())
                    .unwrap_or(20000) as usize,
                subset: string_list(args.get("code_mode_tools")),
                whitelist: string_list(args.get("whitelist")),
                sandbox_mode: args
                    .get("sandbox_mode")
                    .and_then(|v| v.as_str())
                    .unwrap_or("native")
                    .to_string(),
                unit_id: args
                    .get("unit_id")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string(),
                python_exe: args
                    .get("python_exe")
                    .and_then(|v| v.as_str())
                    .unwrap_or("python")
                    .to_string(),
            };
            let ws_inner = ws.clone();
            let inner = std::sync::Arc::new(
                move |name: &str, a: &serde_json::Value| inner_call(&ws_inner, name, a),
            );
            run_code_mode(ws, &s("script"), &cfg, inner)
        }
        "sandbox" => {
            let op = args.get("op").and_then(|v| v.as_str()).unwrap_or("");
            let enabled = args
                .get("enabled")
                .and_then(|v| v.as_bool())
                .unwrap_or(true);
            let workdir = s("workdir");
            let mode = args
                .get("mode")
                .and_then(|v| v.as_str())
                .unwrap_or("native");
            let template = s("template");
            match op {
                "policy_line" => ok_json(
                    "sandbox",
                    serde_json::json!({"line": policy_line(enabled, &workdir, mode, &template)}),
                ),
                "describe" => ok_json(
                    "sandbox",
                    serde_json::json!({"text": describe(enabled, mode)}),
                ),
                "template_hash" => ok_json(
                    "sandbox",
                    serde_json::json!({"hash": template_hash(&template)}),
                ),
                "validate" => match validate_container_template(&template) {
                    Ok(_) => ok_json("sandbox", serde_json::json!({"ok": true, "error": ""})),
                    Err(e) => ok_json("sandbox", serde_json::json!({"ok": false, "error": e})),
                },
                "render" => match render_container_command(&template, &workdir, &s("command")) {
                    Ok(v) => ok_json("sandbox", serde_json::json!({"ok": true, "value": v, "error": ""})),
                    Err(e) => ok_json("sandbox", serde_json::json!({"ok": false, "value": "", "error": e})),
                },
                other => ToolResult::error("sandbox", format!("unknown sandbox op: {other}")),
            }
        }
        "danger_guard" => {
            let profile = args
                .get("profile")
                .and_then(|v| v.as_str())
                .unwrap_or("workspace-write");
            let reason = danger_check(&s("command"), profile);
            ok_json(
                "danger_guard",
                serde_json::json!({"blocked": reason.is_some(), "reason": reason}),
            )
        }
        "permissions" => {
            let profile = args
                .get("profile")
                .and_then(|v| v.as_str())
                .unwrap_or("workspace-write");
            let mut tools: Vec<ToolPerm> = Vec::new();
            if let Some(arr) = args.get("tools").and_then(|v| v.as_array()) {
                for item in arr {
                    let name = item.get("name").and_then(|v| v.as_str()).unwrap_or("");
                    let mut perm: BTreeMap<String, bool> = BTreeMap::new();
                    if let Some(obj) = item.get("permission").and_then(|v| v.as_object()) {
                        for (k, v) in obj {
                            perm.insert(k.clone(), v.as_bool().unwrap_or(false));
                        }
                    }
                    tools.push(ToolPerm {
                        name: name.to_string(),
                        permission: perm,
                    });
                }
            }
            let allowed = allowed_tools(profile, &tools);
            ok_json("permissions", serde_json::json!({"allowed": allowed}))
        }
        "outside_write" => {
            let hits = detect_outside_writes(&s("command"), &ws.root);
            ok_json("outside_write", serde_json::json!({"hits": hits}))
        }
        "shell" => {
            let choice = args.get("choice").and_then(|v| v.as_str()).unwrap_or("");
            match resolve_shell(choice) {
                Ok(sp) => ok_json(
                    "shell",
                    serde_json::json!({"ok": true, "path": sp.path, "kind": sp.kind, "args": sp.args}),
                ),
                Err(e) => ok_json("shell", serde_json::json!({"ok": false, "error": e})),
            }
        }
        "load_skill" => {
            let reg = skill_registry(ws);
            let file = args.get("file").and_then(|v| v.as_str());
            let offset = args.get("offset").and_then(|v| v.as_i64()).unwrap_or(0);
            let limit = args.get("limit").and_then(|v| v.as_i64());
            let max_chars = args
                .get("max_chars")
                .and_then(|v| v.as_i64())
                .unwrap_or(12000);
            load_skill(&reg, &s("skill_name"), file, offset, limit, max_chars)
        }
        "search_skills" => {
            let reg = skill_registry(ws);
            let limit = args.get("limit").and_then(|v| v.as_i64()).unwrap_or(5);
            search_skills_tool(&reg, &s("query"), limit)
        }
        "install_skill" => {
            let reg = skill_registry(ws);
            let mut scripts: Vec<(String, String)> = Vec::new();
            if let Some(obj) = args.get("scripts").and_then(|v| v.as_object()) {
                for (k, v) in obj {
                    let sv = match v {
                        serde_json::Value::String(sv) => sv.clone(),
                        other => other.to_string(),
                    };
                    scripts.push((k.clone(), sv));
                }
            }
            let ia = InstallArgs {
                name: s("name"),
                description: s("description"),
                content: s("content"),
                scripts,
                reason: s("reason"),
            };
            let mut st = install_state.lock().unwrap();
            install_skill_execute(&reg, &mut st, &ia)
        }
        "install_skill_resolve" => {
            let pid = s("pending_id");
            let approved = args
                .get("approved")
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            let mut st = install_state.lock().unwrap();
            let out = st.resolve(&pid, approved);
            ok_json("install_skill_resolve", out)
        }
        "web_policy" => {
            let op = args.get("op").and_then(|v| v.as_str()).unwrap_or("");
            let allow = string_list(args.get("allow"));
            let deny = string_list(args.get("deny"));
            match op {
                "is_private_host" => ok_json(
                    "web_policy",
                    serde_json::json!({"value": is_private_host(&s("host"))}),
                ),
                "host_allowed" => ok_json(
                    "web_policy",
                    serde_json::json!({"value": host_allowed(&s("host"), &allow, &deny)}),
                ),
                "check_url" => {
                    let r = check_url(&s("url"), &allow, &deny);
                    let (ok, error) = match r {
                        Ok(_) => (true, String::new()),
                        Err(e) => (false, e),
                    };
                    ok_json("web_policy", serde_json::json!({"ok": ok, "error": error}))
                }
                "resolve_private" => ok_json(
                    "web_policy",
                    serde_json::json!({"value": resolve_private(&s("host"))}),
                ),
                other => ToolResult::error("web_policy", format!("unknown web_policy op: {other}")),
            }
        }
        "mcp" => mcp_dispatch(ws, pool, args),
        "web_fetch" => web_fetch_dispatch(ws, args),
        other => ToolResult::error(other, format!("unknown call: {other}")),
    }
}

fn main() {
    let argv: Vec<String> = std::env::args().collect();
    let mut root = std::path::PathBuf::from(".");
    let mut i = 1;
    while i < argv.len() {
        if argv[i] == "--workspace" && i + 1 < argv.len() {
            root = std::path::PathBuf::from(&argv[i + 1]);
            i += 2;
        } else {
            i += 1;
        }
    }
    let ws = match Workspace::new(&root) {
        Ok(w) => w,
        Err(e) => {
            eprintln!("workspace error: {e}");
            std::process::exit(2);
        }
    };
    let install_state = std::sync::Mutex::new(InstallSkillState::new());
    let mcp_pool = std::sync::Mutex::new(McpPool::new(std::env::vars().collect()));
    let stdin = std::io::stdin();
    let stdout = std::io::stdout();
    let mut out = std::io::BufWriter::new(stdout.lock());
    for line in stdin.lock().lines() {
        let line = match line {
            Ok(l) => l,
            Err(_) => break,
        };
        if line.trim().is_empty() {
            continue;
        }
        let parsed: Result<Call, _> = serde_json::from_str(&line);
        match parsed {
            Ok(c) => {
                let res = dispatch(&ws, &install_state, &mcp_pool, &c.call, &c.args);
                let mut v = serde_json::to_value(&res).unwrap_or_default();
                v["id"] = c.id.clone();
                let _ = writeln!(out, "{v}");
                let _ = out.flush();
            }
            Err(e) => {
                let msg = format!("bad request: {e}");
                let row = serde_json::json!({
                    "id": null, "status": "error", "content": "",
                    "error": msg, "tool_name": ""
                });
                let _ = writeln!(out, "{row}");
                let _ = out.flush();
            }
        }
    }
    mcp_pool.lock().unwrap().close_all();
}
