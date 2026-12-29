//! 扩展装载 / 过滤 / 事务注册 / 分发（契约 §1/§5/§6/§7）。
use std::path::{Path, PathBuf};

use serde_json::{json, Map, Value};

use crate::command::{coerce_command_args, CommandRunResult};
use crate::descriptor::{self, CommandArgDesc, Permission, RegisterDescriptor};
use crate::host::{
    abi, build_engine, build_linker, component_imports, compile_component, deny_services,
    CallError, HostConfig, HostState, LoadedExtension, Op, SharedServices,
};
use crate::manifest::{check_imports, Manifest};
use crate::trace::*;
use crate::verdict::{merge_verdicts, parse_guest_verdict, Decision, ToolVerdict};
use crate::API_VERSION;

/// 装载选项（发现根顺序 / 过滤 / 宿主配置 / 注入服务 / 预留冲突名）。
pub struct LoadOptions {
    pub workspace: PathBuf,
    /// 用户级扩展目录（默认 `~/.wuxing/extensions`；测试注入临时目录）。
    pub user_dir: Option<PathBuf>,
    /// 附加扩展目录（相对路径按 workspace 解析）。
    pub extension_dirs: Vec<String>,
    pub enabled: bool,
    pub isolated: bool,
    /// preset 白名单（`None` = 不过滤；`*` 通配）。
    pub enabled_names: Option<Vec<String>>,
    /// preset 黑名单（`*` 通配；恒生效）。
    pub disabled_names: Vec<String>,
    pub host: HostConfig,
    pub services: SharedServices,
    /// 与内置 / MCP / 已注册工具冲突的名字（冲突 → 拒绝登记 + 可见）。
    pub reserved_tools: Vec<String>,
    /// 已占用命令名。
    pub reserved_commands: Vec<String>,
}

impl LoadOptions {
    pub fn new(workspace: impl Into<PathBuf>) -> Self {
        Self {
            workspace: workspace.into(),
            user_dir: None,
            extension_dirs: Vec::new(),
            enabled: true,
            isolated: false,
            enabled_names: None,
            disabled_names: Vec::new(),
            host: HostConfig::default(),
            services: deny_services(),
            reserved_tools: Vec::new(),
            reserved_commands: Vec::new(),
        }
    }

    pub fn with_user_dir(mut self, dir: impl Into<PathBuf>) -> Self {
        self.user_dir = Some(dir.into());
        self
    }

    pub fn with_services(mut self, services: SharedServices) -> Self {
        self.services = services;
        self
    }

    pub fn with_host_config(mut self, host: HostConfig) -> Self {
        self.host = host;
        self
    }

    pub fn with_enabled(mut self, enabled: bool) -> Self {
        self.enabled = enabled;
        self
    }

    pub fn with_isolated(mut self, isolated: bool) -> Self {
        self.isolated = isolated;
        self
    }

    pub fn with_enabled_names(mut self, names: Option<Vec<String>>) -> Self {
        self.enabled_names = names;
        self
    }

    pub fn with_disabled_names(mut self, names: Vec<String>) -> Self {
        self.disabled_names = names;
        self
    }

    pub fn with_extension_dirs(mut self, dirs: Vec<String>) -> Self {
        self.extension_dirs = dirs;
        self
    }

    pub fn with_reserved_tools(mut self, tools: Vec<String>) -> Self {
        self.reserved_tools = tools;
        self
    }

    pub fn with_reserved_commands(mut self, commands: Vec<String>) -> Self {
        self.reserved_commands = commands;
        self
    }
}

/// 成功加载的扩展记录（trace / 审查可见）。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LoadedRecord {
    pub name: String,
    pub path: PathBuf,
    pub capabilities: Vec<String>,
}

/// 已注册扩展工具（权限缺省全 False；`domains` 由调用方合并进域白名单）。
#[derive(Clone, Debug, PartialEq)]
pub struct ToolRegistration {
    pub ext: String,
    pub name: String,
    pub description: String,
    pub input_schema: Value,
    pub permission: Permission,
    pub domains: Vec<String>,
}

/// 已注册钩子。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct HookRegistration {
    pub ext: String,
    pub event: String,
}

/// 已注册提示词段。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RegisteredSegment {
    pub ext: String,
    pub text: String,
    pub domains: Vec<String>,
}

/// 已注册命令。
#[derive(Clone, Debug, PartialEq)]
pub struct CommandRegistration {
    pub ext: String,
    pub name: String,
    pub description: String,
    pub args: Vec<CommandArgDesc>,
}

/// 工具执行归一结果（镜像 Python `ExtensionTool.execute` → `ToolResult`）。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ToolExecResult {
    pub tool_name: String,
    pub status: String,
    pub content: String,
    pub error: String,
}

impl ToolExecResult {
    pub fn ok(tool_name: &str, content: impl Into<String>) -> Self {
        Self {
            tool_name: tool_name.to_string(),
            status: "ok".to_string(),
            content: content.into(),
            error: String::new(),
        }
    }

    pub fn error(tool_name: &str, error: impl Into<String>) -> Self {
        Self {
            tool_name: tool_name.to_string(),
            status: "error".to_string(),
            content: String::new(),
            error: error.into(),
        }
    }
}

/// 装载结果 + 分发入口（`ext` 持有 wasmtime store / world 实例，单线程串行调用）。
#[derive(Default)]
pub struct Extensions {
    pub loaded: Vec<LoadedRecord>,
    pub tools: Vec<ToolRegistration>,
    pub hooks: Vec<HookRegistration>,
    pub prompt_segments: Vec<RegisteredSegment>,
    pub commands: Vec<CommandRegistration>,
    pub problems: Vec<String>,
    pub trace: Vec<TraceEvent>,
    ext: Vec<LoadedExtension>,
}

impl Extensions {
    /// 零加载（开关关闭 / isolated / 无扩展）。
    pub fn is_empty(&self) -> bool {
        self.ext.is_empty()
    }

    pub fn loaded_names(&self) -> Vec<&str> {
        self.loaded.iter().map(|r| r.name.as_str()).collect()
    }

    /// 按单元域过滤提示词段（`pure` 不注入；空 `domains` = 全单元）。
    pub fn segments_for_domain(&self, domain_id: &str, pure: bool) -> Vec<&RegisteredSegment> {
        if pure {
            return Vec::new();
        }
        self.prompt_segments
            .iter()
            .filter(|s| {
                s.domains.is_empty() || s.domains.iter().any(|d| d == domain_id)
            })
            .collect()
    }

    fn ext_index(&self, name: &str) -> Option<usize> {
        self.ext.iter().position(|e| e.name == name)
    }

    fn tool_owner(&self, tool: &str) -> Option<usize> {
        let ext_name = &self.tools.iter().find(|t| t.name == tool)?.ext;
        self.ext_index(ext_name)
    }

    fn command_owner(&self, name: &str) -> Option<(usize, CommandRegistration)> {
        let cmd = self.commands.iter().find(|c| c.name == name)?.clone();
        let idx = self.ext_index(&cmd.ext)?;
        Some((idx, cmd))
    }

    fn targets_for_hook(&self, event: &str) -> Vec<usize> {
        self.hooks
            .iter()
            .filter(|h| h.event == event)
            .filter_map(|h| self.ext_index(&h.ext))
            .collect()
    }

    fn call_ext(&mut self, idx: usize, op: Op, payload: &str) -> Result<String, CallError> {
        let res = self.ext[idx].call_dispatch(op, payload);
        let events = self.ext[idx].take_trace();
        self.trace.extend(events);
        res
    }

    /// 只读事件钩子分发：扩展先（调用顺序 = 注册顺序）；事件为 JSON 副本（只读）；
    /// 异常/超时 → 跳过 + trace `extension_hook_error`（不阻断）。
    pub fn dispatch_event(&mut self, event: &str, data: &Value) {
        let payload = json!({"event": event, "data": data}).to_string();
        for idx in self.targets_for_hook(event) {
            let ext_name = self.ext[idx].name.clone();
            if let Err(e) = self.call_ext(idx, Op::EventHook, &payload) {
                self.trace.push(
                    TraceEvent::new(EXTENSION_HOOK_ERROR, &ext_name)
                        .with("event_name", event)
                        .with("reason", e.message()),
                );
            }
        }
    }

    /// `tool_call` 干预：合并 deny > ask > allow；`updated_input` 取首个提供者；
    /// 超时 / 异常 / 非法返回 → **deny（fail-closed）**；trace 只记键名不记值。
    pub fn dispatch_tool_call(&mut self, tool: &str, args: &Value) -> Option<ToolVerdict> {
        let payload = json!({"tool": tool, "args": args}).to_string();
        let mut verdicts: Vec<ToolVerdict> = Vec::new();
        for idx in self.targets_for_hook("ToolCallRequested") {
            let ext_name = self.ext[idx].name.clone();
            match self.call_ext(idx, Op::ToolCall, &payload) {
                Ok(raw) => match parse_guest_verdict(&raw) {
                    Ok(Some(v)) => verdicts.push(v),
                    Ok(None) => {}
                    Err(reason) => {
                        self.trace.push(
                            TraceEvent::new(EXTENSION_HOOK_ERROR, &ext_name)
                                .with("event_name", "ToolCallRequested")
                                .with("reason", reason.clone()),
                        );
                        verdicts.push(ToolVerdict {
                            decision: Decision::Deny,
                            reason: Some(reason),
                            updated_input: None,
                        });
                    }
                },
                Err(e) => {
                    let reason = e.message();
                    self.trace.push(
                        TraceEvent::new(EXTENSION_HOOK_ERROR, &ext_name)
                            .with("event_name", "ToolCallRequested")
                            .with("reason", reason.clone()),
                    );
                    verdicts.push(ToolVerdict {
                        decision: Decision::Deny,
                        reason: Some(reason),
                        updated_input: None,
                    });
                }
            }
        }
        let merged = merge_verdicts(verdicts);
        if let Some(v) = &merged {
            match v.decision {
                Decision::Deny => self.trace.push(
                    TraceEvent::new(EXTENSION_TOOL_DENIED, "")
                        .with("tool", tool)
                        .with("reason", v.reason.clone().unwrap_or_default()),
                ),
                Decision::Ask => self.trace.push(
                    TraceEvent::new(EXTENSION_TOOL_ASK, "")
                        .with("tool", tool)
                        .with("reason", v.reason.clone().unwrap_or_default()),
                ),
                Decision::Allow => {
                    if let Some(upd) = &v.updated_input {
                        if !upd.is_empty() {
                            let mut keys: Vec<&str> =
                                upd.keys().map(|s| s.as_str()).collect();
                            keys.sort_unstable();
                            self.trace.push(
                                TraceEvent::new(EXTENSION_TOOL_INPUT_UPDATED, "")
                                    .with("tool", tool)
                                    .with("keys", keys.join(",")),
                            );
                        }
                    }
                }
            }
        }
        merged
    }

    /// `UserPromptSubmit`：收集 `additional_context`（trim 非空；`\n\n` 连接；
    /// 总限 2000 字符）；失败 / 超时 → 跳过 + trace（不阻断）。
    pub fn dispatch_user_prompt_submit(&mut self, prompt: &str) -> Option<String> {
        let payload = json!({"prompt": prompt}).to_string();
        let mut parts: Vec<String> = Vec::new();
        for idx in self.targets_for_hook("UserPromptSubmit") {
            let ext_name = self.ext[idx].name.clone();
            match self.call_ext(idx, Op::UserPromptSubmit, &payload) {
                Ok(raw) => match serde_json::from_str::<Value>(&raw) {
                    Ok(Value::Object(m)) => {
                        if let Some(Value::String(s)) =
                            m.get("additional_context").cloned()
                        {
                            let t = s.trim().to_string();
                            if !t.is_empty() {
                                parts.push(t);
                            }
                        }
                    }
                    Ok(_) => {
                        self.trace.push(
                            TraceEvent::new(EXTENSION_HOOK_ERROR, &ext_name)
                                .with("event_name", "UserPromptSubmit")
                                .with("reason", "返回必须为 JSON 对象"),
                        );
                    }
                    Err(e) => {
                        self.trace.push(
                            TraceEvent::new(EXTENSION_HOOK_ERROR, &ext_name)
                                .with("event_name", "UserPromptSubmit")
                                .with("reason", format!("返回非法 JSON：{e}")),
                        );
                    }
                },
                Err(e) => {
                    self.trace.push(
                        TraceEvent::new(EXTENSION_HOOK_ERROR, &ext_name)
                            .with("event_name", "UserPromptSubmit")
                            .with("reason", e.message()),
                    );
                }
            }
        }
        if parts.is_empty() {
            return None;
        }
        let joined = parts.join("\n\n");
        let text: String = joined.chars().take(2000).collect();
        self.trace.push(
            TraceEvent::new(EXTENSION_USER_CONTEXT, "")
                .with("count", parts.len().to_string())
                .with("chars", text.chars().count().to_string()),
        );
        Some(text)
    }

    /// 执行扩展工具（归一 `{status, content, error}`；超时 / 异常 → error 结果）。
    pub fn execute_tool(&mut self, tool: &str, args: &Value) -> ToolExecResult {
        let Some(idx) = self.tool_owner(tool) else {
            return ToolExecResult::error(tool, format!("未注册的扩展工具：{tool}"));
        };
        let payload = json!({"tool": tool, "args": args}).to_string();
        match self.call_ext(idx, Op::ToolExecute, &payload) {
            Ok(raw) => parse_tool_exec_result(tool, &raw),
            Err(e) => ToolExecResult::error(tool, e.message()),
        }
    }

    /// 执行扩展命令：宿主先 `coerce_command_args` 再 `dispatch(command-run)`；
    /// 返回恒定三键 `{status, text, error}`。
    pub fn run_command(&mut self, name: &str, args: &Value) -> CommandRunResult {
        let Some((idx, cmd)) = self.command_owner(name) else {
            return CommandRunResult::error(format!("未知扩展命令：{name}"));
        };
        let values: Map<String, Value> = match args {
            Value::Null => Map::new(),
            Value::Object(m) => m.clone(),
            _ => return CommandRunResult::error("命令参数必须是对象"),
        };
        let coerced = match coerce_command_args(&cmd.args, &values) {
            Ok(v) => v,
            Err(e) => return CommandRunResult::error(e),
        };
        let payload = json!({"name": name, "args": Value::Object(coerced)}).to_string();
        match self.call_ext(idx, Op::CommandRun, &payload) {
            Ok(raw) => match CommandRunResult::parse_guest(&raw) {
                Ok(r) => r,
                Err(e) => CommandRunResult::error(e),
            },
            Err(e) => CommandRunResult::error(e.message()),
        }
    }
}

fn parse_tool_exec_result(tool: &str, raw: &str) -> ToolExecResult {
    let value: Value = match serde_json::from_str(raw) {
        Ok(v) => v,
        Err(e) => return ToolExecResult::error(tool, format!("工具返回非法 JSON：{e}")),
    };
    let map = match value.as_object() {
        Some(m) => m,
        None => return ToolExecResult::error(tool, "工具返回必须为 JSON 对象"),
    };
    let pick = |key: &str| -> String {
        match map.get(key) {
            None | Some(Value::Null) => String::new(),
            Some(Value::String(s)) => s.clone(),
            Some(other) => other.to_string(),
        }
    };
    let status = match map.get("status") {
        None | Some(Value::Null) => "ok".to_string(),
        Some(Value::String(s)) => s.clone(),
        Some(_) => return ToolExecResult::error(tool, "工具返回 status 类型错误"),
    };
    if status == "error" {
        ToolExecResult::error(tool, pick("error"))
    } else {
        ToolExecResult::ok(tool, pick("content"))
    }
}

fn resolve_roots(opts: &LoadOptions) -> Vec<PathBuf> {
    let mut roots = Vec::new();
    roots.push(
        opts.user_dir
            .clone()
            .unwrap_or_else(default_user_extensions_dir),
    );
    roots.push(opts.workspace.join(".wuxing").join("extensions"));
    for d in &opts.extension_dirs {
        let p = PathBuf::from(d);
        roots.push(if p.is_absolute() {
            p
        } else {
            opts.workspace.join(p)
        });
    }
    roots
}

fn default_user_extensions_dir() -> PathBuf {
    let home = std::env::var_os("HOME")
        .or_else(|| std::env::var_os("USERPROFILE"))
        .map(PathBuf::from)
        .unwrap_or_default();
    home.join(".wuxing").join("extensions")
}

fn allowed(opts: &LoadOptions, dir_name: &str) -> bool {
    if opts
        .disabled_names
        .iter()
        .any(|n| n == "*" || n == dir_name)
    {
        return false;
    }
    match &opts.enabled_names {
        None => true,
        Some(list) => list.iter().any(|n| n == "*" || n == dir_name),
    }
}

fn record_problem(out: &mut Extensions, name: &str, reason: String) {
    out.problems.push(format!("{name}（{reason}）"));
    out.trace
        .push(TraceEvent::new(EXTENSION_ERROR, name).with("reason", reason));
}

fn conflict(out: &mut Extensions, name: &str, reason: String) {
    record_problem(out, name, reason);
}

/// 扫描并按根顺序装载扩展（用户级 → 项目级 → 附加；目录名排序；preset 过滤；
/// `enabled=false` / `isolated=true` → 零加载）。
pub fn load_extensions(opts: &LoadOptions) -> Extensions {
    let mut out = Extensions::default();
    if !opts.enabled || opts.isolated {
        return out;
    }
    let engine = match build_engine() {
        Ok(e) => e,
        Err(e) => {
            record_problem(&mut out, "", e);
            return out;
        }
    };
    for root in resolve_roots(opts) {
        let Ok(rd) = std::fs::read_dir(&root) else {
            continue;
        };
        let mut pkgs: Vec<(String, PathBuf)> = rd
            .filter_map(|e| e.ok())
            .filter(|e| e.path().is_dir())
            .map(|e| {
                (
                    e.file_name().to_string_lossy().to_string(),
                    e.path(),
                )
            })
            .collect();
        pkgs.sort_by(|a, b| a.0.cmp(&b.0));
        for (dir_name, pkg_dir) in pkgs {
            if !allowed(opts, &dir_name) {
                continue;
            }
            load_package(opts, &engine, &dir_name, &pkg_dir, &mut out);
        }
    }
    out
}

fn load_package(
    opts: &LoadOptions,
    engine: &wasmtime::Engine,
    dir_name: &str,
    pkg_dir: &Path,
    out: &mut Extensions,
) {
    let manifest_path = pkg_dir.join("extension.toml");
    let manifest_text = match std::fs::read_to_string(&manifest_path) {
        Ok(t) => t,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            record_problem(out, dir_name, "缺少 extension.toml".to_string());
            return;
        }
        Err(e) => {
            record_problem(out, dir_name, format!("读取 extension.toml 失败：{e}"));
            return;
        }
    };
    let manifest = match Manifest::parse(&manifest_text) {
        Ok(m) => m,
        Err(e) => {
            record_problem(out, dir_name, e);
            return;
        }
    };
    let ext_name = manifest.name.clone();

    let wasm_path = pkg_dir.join("extension.wasm");
    let wasm = match std::fs::read(&wasm_path) {
        Ok(b) => b,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            record_problem(out, &ext_name, "缺少 extension.wasm".to_string());
            return;
        }
        Err(e) => {
            record_problem(out, &ext_name, format!("读取 extension.wasm 失败：{e}"));
            return;
        }
    };
    let component = match compile_component(engine, &wasm) {
        Ok(c) => c,
        Err(e) => {
            record_problem(out, &ext_name, e);
            return;
        }
    };
    let imports = component_imports(engine, &component);
    if let Err(e) = check_imports(&manifest, &imports) {
        record_problem(out, &ext_name, e);
        return;
    }
    let linker = match build_linker(engine, &manifest) {
        Ok(l) => l,
        Err(e) => {
            record_problem(out, &ext_name, e);
            return;
        }
    };
    let state = HostState::new(
        &ext_name,
        pkg_dir.to_path_buf(),
        manifest.clone(),
        opts.host,
        opts.services.clone(),
    );
    let mut store = wasmtime::Store::new(engine, state);
    store.limiter(|h: &mut HostState| &mut h.limits);
    // epoch 默认截止时间为 0（已过期）→ 实例化前先重置 deadline（实例化期间无 tick）
    store.set_epoch_deadline(1);
    let world = match abi::ExtensionHost::instantiate(&mut store, &component, &linker) {
        Ok(w) => w,
        Err(e) => {
            record_problem(out, &ext_name, format!("实例化失败：{e}"));
            return;
        }
    };
    let mut ext = LoadedExtension {
        name: ext_name.clone(),
        path: pkg_dir.to_path_buf(),
        manifest: manifest.clone(),
        store,
        world,
    };

    match ext.call_api_version() {
        Err(e) => {
            let events = ext.take_trace();
            out.trace.extend(events);
            record_problem(
                out,
                &ext_name,
                format!("api-version 调用失败：{}", e.message()),
            );
            return;
        }
        Ok(v) if v != API_VERSION => {
            let events = ext.take_trace();
            out.trace.extend(events);
            record_problem(
                out,
                &ext_name,
                format!("api_version 不支持：'{v}'（需 {API_VERSION}）"),
            );
            return;
        }
        Ok(_) => {}
    }

    let raw = match ext.call_register() {
        Ok(r) => r,
        Err(CallError::Guest(e)) => {
            let events = ext.take_trace();
            out.trace.extend(events);
            record_problem(out, &ext_name, format!("注册失败：{e}"));
            return;
        }
        Err(e) => {
            let events = ext.take_trace();
            out.trace.extend(events);
            record_problem(out, &ext_name, format!("register 调用失败：{}", e.message()));
            return;
        }
    };
    let events = ext.take_trace();
    out.trace.extend(events);
    let desc: RegisterDescriptor = match descriptor::validate_descriptor(&raw) {
        Ok(d) => d,
        Err(e) => {
            record_problem(out, &ext_name, e);
            return;
        }
    };

    let mut taken_tools: Vec<String> = opts.reserved_tools.clone();
    taken_tools.extend(out.tools.iter().map(|t| t.name.clone()));
    for tool in desc.tools {
        if taken_tools.contains(&tool.name) {
            conflict(
                out,
                &ext_name,
                format!("工具名冲突：{}——拒绝登记", tool.name),
            );
            continue;
        }
        taken_tools.push(tool.name.clone());
        out.tools.push(ToolRegistration {
            ext: ext_name.clone(),
            name: tool.name,
            description: tool.description,
            input_schema: tool.input_schema,
            permission: tool.permission,
            domains: tool.domains,
        });
    }
    for hook in desc.hooks {
        if !out
            .hooks
            .iter()
            .any(|h| h.ext == ext_name && h.event == hook.event)
        {
            out.hooks.push(HookRegistration {
                ext: ext_name.clone(),
                event: hook.event,
            });
        }
    }
    for seg in desc.prompt_segments {
        out.prompt_segments.push(RegisteredSegment {
            ext: ext_name.clone(),
            text: seg.text,
            domains: seg.domains,
        });
    }
    let mut taken_commands: Vec<String> = opts.reserved_commands.clone();
    taken_commands.extend(out.commands.iter().map(|c| c.name.clone()));
    for cmd in desc.commands {
        if taken_commands.contains(&cmd.name) {
            conflict(
                out,
                &ext_name,
                format!("命令名冲突：{}——拒绝登记", cmd.name),
            );
            continue;
        }
        taken_commands.push(cmd.name.clone());
        out.commands.push(CommandRegistration {
            ext: ext_name.clone(),
            name: cmd.name,
            description: cmd.description,
            args: cmd.args,
        });
    }

    out.loaded.push(LoadedRecord {
        name: ext_name.clone(),
        path: pkg_dir.to_path_buf(),
        capabilities: manifest
            .capability_ids()
            .into_iter()
            .map(|c| c.to_string())
            .collect(),
    });
    out.trace.push(
        TraceEvent::new(EXTENSION_LOADED, &ext_name)
            .with("path", pkg_dir.display().to_string())
            .with("capabilities", manifest.capability_ids().join(",")),
    );
    out.ext.push(ext);
}
