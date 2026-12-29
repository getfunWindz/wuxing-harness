//! Runner 单元循环（镜像 `wuxing/runner.py` / `runner_llm.py` 切片 2 子集）。
//!
//! 单元流程：ContextManifestReady（真字段：system/t1/prompt 层 + prefix_fp）→ UserPromptSubmit → thinking →
//! `llm.chat`（记 usage 增量 → UsageUpdated）→ tool_executing（工具分发）→
//! 域契约校验 → done/failed。预算/轮数护栏：`max_unit_budget` / `max_loop_rounds`。
use std::path::PathBuf;

use serde_json::{json, Value};
use wuxing_llm::provider::LlmProvider;
use wuxing_llm::usage;

use crate::context_manifest::{build_manifest, hash_text};
use crate::contracts::{
    contract_check, default_domain, norm_rel_path, read_workspace_file, write_workspace_file,
    UnitResult,
};
use crate::events::Event;
use crate::t1::{
    compress_tool_result, estimate_tokens, wrap_tool_result, SessionTranscript,
    TOOL_RESULT_MAX_CHARS,
};

/// 镜像 `runner_llm._provider_messages`：发 LLM 前剥除顶层 `_` 内部键。
fn provider_messages(messages: &[Value]) -> Vec<Value> {
    messages
        .iter()
        .map(|m| match m.as_object() {
            Some(obj) if obj.keys().any(|k| k.starts_with('_')) => {
                let mut out = serde_json::Map::new();
                for (k, v) in obj {
                    if !k.starts_with('_') {
                        out.insert(k.clone(), v.clone());
                    }
                }
                Value::Object(out)
            }
            _ => m.clone(),
        })
        .collect()
}

/// Runner 配置（切片 1/2 子集；其余配置项留 Phase 3+）。
#[derive(Clone, Debug)]
pub struct RunnerConfig {
    pub max_loop_rounds: usize,
    pub max_unit_budget: usize,
    pub auto_confirm: bool,
    /// T1 会话 transcript（镜像 `config.py::session_transcript_enabled`，默认开）。
    pub session_transcript_enabled: bool,
}

impl Default for RunnerConfig {
    fn default() -> Self {
        Self {
            max_loop_rounds: 1,
            max_unit_budget: 1,
            auto_confirm: true,
            session_transcript_enabled: true,
        }
    }
}

/// 任务级 Runner（持有事件流与 LLM 调用计数）。
pub struct TaskRunner<'a> {
    pub llm: &'a dyn LlmProvider,
    pub workspace: PathBuf,
    pub config: RunnerConfig,
    pub events: Vec<Event>,
    pub llm_calls: usize,
    /// T1 会话 transcript（`run_task` 根据配置初始化；单测可读）。
    pub transcript: Option<SessionTranscript>,
    state: String,
}

impl<'a> TaskRunner<'a> {
    pub fn new(llm: &'a dyn LlmProvider, workspace: PathBuf, config: RunnerConfig) -> Self {
        Self {
            llm,
            workspace,
            config,
            events: Vec::new(),
            llm_calls: 0,
            transcript: None,
            state: "idle".to_string(),
        }
    }

    pub(crate) fn emit(&mut self, ev: Event) {
        self.events.push(ev);
    }

    fn transition(&mut self, next: &str, unit_id: &str, domain_id: &str) {
        if self.state == next {
            return;
        }
        self.state = next.to_string();
        self.emit(Event::UnitStateChanged {
            unit_id: unit_id.to_string(),
            domain_id: domain_id.to_string(),
            state: next.to_string(),
        });
    }

    #[allow(clippy::too_many_arguments)]
    fn exec_tool(
        &mut self,
        name: &str,
        args: &Value,
        unit_id: &str,
        dep_paths: &[String],
        write_ok: &mut bool,
        read_ok: &mut bool,
        deliverables: &mut Vec<String>,
        logs: &mut Vec<String>,
    ) {
        let _ = unit_id;
        let arg_path = args.get("path").and_then(Value::as_str).unwrap_or("");
        match name {
            "write_artifact" => {
                let content = args
                    .get("content")
                    .and_then(Value::as_str)
                    .unwrap_or("");
                match write_workspace_file(&self.workspace, arg_path, content) {
                    Ok(_) => {
                        *write_ok = true;
                        let norm = norm_rel_path(arg_path).unwrap_or_else(|| arg_path.to_string());
                        if !deliverables.contains(&norm) {
                            deliverables.push(norm.clone());
                        }
                        logs.push(format!("[tool] write_artifact: written {norm}"));
                    }
                    Err(e) => logs.push(format!("[tool:error] write_artifact: {e}")),
                }
            }
            "write_file" => {
                let content = args
                    .get("content")
                    .and_then(Value::as_str)
                    .unwrap_or("");
                match write_workspace_file(&self.workspace, arg_path, content) {
                    Ok(_) => {
                        *write_ok = true;
                        let norm = norm_rel_path(arg_path).unwrap_or_else(|| arg_path.to_string());
                        if !deliverables.contains(&norm) {
                            deliverables.push(norm.clone());
                        }
                        logs.push(format!("[tool] write_file: written {norm}"));
                    }
                    Err(e) => logs.push(format!("[tool:error] write_file: {e}")),
                }
            }
            "read_dependency" => {
                let norm = norm_rel_path(arg_path).unwrap_or_default();
                let allowed = dep_paths.is_empty()
                    || dep_paths
                        .iter()
                        .any(|p| norm_rel_path(p).as_deref() == Some(norm.as_str()));
                if !allowed {
                    logs.push(format!(
                        "[guard] read_dependency 只允许读取当前碎片依赖产物：{arg_path}"
                    ));
                    return;
                }
                // 镜像 ReadDependencyTool：允许路径总是 status=ok（缺失→"(missing: path)"）
                let content = read_workspace_file(&self.workspace, &norm)
                    .unwrap_or_else(|| format!("(missing: {norm})"));
                *read_ok = true;
                logs.push(format!("[tool] read_dependency: {content}"));
            }
            "read_file" => {
                let norm = norm_rel_path(arg_path).unwrap_or_default();
                match read_workspace_file(&self.workspace, &norm) {
                    Some(text) => {
                        *read_ok = true;
                        logs.push(format!("[tool] read_file: {text}"));
                    }
                    None => logs.push(format!("[tool:error] read_file: not found {norm}")),
                }
            }
            other => logs.push(format!("[tool:error] unknown tool: {other}")),
        }
    }

    /// 执行一个单元（镜像 `Runner.run_unit` 的切片 2 子集）。
    pub fn run_unit(
        &mut self,
        unit_id: &str,
        domain_id: &str,
        task_text: &str,
        dep_paths: &[String],
    ) -> UnitResult {
        self.state = "idle".to_string();
        let domain = default_domain(domain_id).unwrap_or(crate::contracts::EXECUTE);

        let system_text = format!("域：{domain_id}\n任务背景：{task_text}");
        let prompt_content = if domain_id == "verify" {
            format!(
                "任务背景：{task_text}\n待验产物路径：{}",
                dep_paths.join("\n")
            )
        } else {
            format!("任务背景：{task_text}\n目标：{task_text}")
        };
        // T1 稳定前缀消息（transcript 启用时；内部标 `_t1`，发 LLM 前剥除）
        let t1_messages: Vec<Value> = self
            .transcript
            .as_ref()
            .map(|t| t.stable_prefix())
            .unwrap_or_default();
        let t1_text = t1_messages
            .iter()
            .map(|m| m.get("content").and_then(Value::as_str).unwrap_or(""))
            .collect::<Vec<_>>()
            .join("\n");
        let transcript_active = self.transcript.is_some();
        // 上下文清单（按 Rust runner 实际层计算：system / t1 / prompt）
        let manifest = if transcript_active {
            let mut layers: Vec<(String, i64)> =
                vec![("system".to_string(), estimate_tokens(&system_text))];
            if !t1_text.is_empty() {
                layers.push(("t1".to_string(), estimate_tokens(&t1_text)));
            }
            layers.push((
                "prompt".to_string(),
                estimate_tokens(&prompt_content),
            ));
            let prefix = format!("{system_text}\n\n{t1_text}");
            let task_id = self
                .transcript
                .as_ref()
                .map(|t| t.session_id().to_string())
                .unwrap_or_default();
            build_manifest(
                &task_id,
                domain_id,
                &layers,
                &[],
                &hash_text(&prefix),
                &[
                    "transcript_read".to_string(),
                    "transcript_search".to_string(),
                    "request_context".to_string(),
                ],
            )
        } else {
            build_manifest("", domain_id, &[], &[], "", &[])
        };
        self.emit(Event::ContextManifestReady {
            unit_id: unit_id.to_string(),
            domain_id: domain_id.to_string(),
            profile: manifest.profile.clone(),
            prefix_fp: manifest.prefix_fp.clone(),
            total_tokens: manifest.total_tokens.max(0) as u64,
            omitted: manifest.omitted.clone(),
            retrieval: manifest.retrieval.clone(),
            layer_sizes: manifest
                .layer_sizes
                .iter()
                .map(|(k, v)| (k.clone(), (*v).max(0) as u64))
                .collect(),
        });
        self.emit(Event::UserPromptSubmit {
            unit_id: unit_id.to_string(),
            domain_id: domain_id.to_string(),
        });
        self.transition("thinking", unit_id, domain_id);

        // 消息序：system → T1 稳定前缀 → raw task → 上下文清单 → prompt
        let mut internal_messages: Vec<Value> =
            vec![json!({"role": "system", "content": system_text})];
        if transcript_active {
            for m in &t1_messages {
                let mut obj = m.clone();
                if let Some(o) = obj.as_object_mut() {
                    o.insert("_t1".to_string(), Value::Bool(true));
                }
                internal_messages.push(obj);
            }
        }
        internal_messages.push(json!({"role": "user", "content": task_text}));
        if transcript_active {
            internal_messages.push(json!({
                "role": "user",
                "content": manifest.render(),
                "_manifest": true
            }));
        }
        internal_messages.push(json!({"role": "user", "content": prompt_content}));
        let messages: Vec<Value> = provider_messages(&internal_messages);

        let mut write_ok = false;
        let mut read_ok = false;
        let mut deliverables: Vec<String> = Vec::new();
        let mut logs: Vec<String> = Vec::new();
        let mut t1_delta: Vec<Value> = Vec::new();
        let mut last_reply = String::new();
        let mut rounds = 0usize;
        let mut calls = 0usize;
        let snap = self.llm.state().usage_snapshot();

        while rounds < self.config.max_loop_rounds && calls < self.config.max_unit_budget {
            rounds += 1;
            calls += 1;
            self.llm_calls += 1;
            let reply = match self.llm.chat(&messages, None) {
                Ok(r) => r,
                Err(e) => {
                    self.transition("failed", unit_id, domain_id);
                    return UnitResult {
                        unit_id: unit_id.to_string(),
                        domain_id: domain_id.to_string(),
                        status: "failed".to_string(),
                        artifacts: Vec::new(),
                        deliverables,
                        verdict_fail: false,
                        error: Some(e.message),
                        reply: last_reply,
                        t1_delta,
                    };
                }
            };
            let out = reply.into_result();
            let used = self.llm.state().take_usage_since(snap);
            if !used.is_empty() {
                let agg = usage::aggregate(&used);
                let get_i = |k: &str| agg.get(k).and_then(Value::as_i64).unwrap_or(0);
                self.emit(Event::UsageUpdated {
                    unit_id: unit_id.to_string(),
                    domain_id: domain_id.to_string(),
                    input: get_i("input"),
                    output: get_i("output"),
                    cache_read: get_i("cache_read"),
                    cache_write: get_i("cache_write"),
                    reasoning_tokens: get_i("reasoning_tokens"),
                });
            }
            let contract_out = out.text.clone();
            last_reply = out.text.trim().to_string();
            if !out.text.trim().is_empty() {
                // 镜像 runner_records._append_round_history：assistant_text 先入 delta
                t1_delta.push(json!({
                    "role": "user",
                    "content": out.text,
                    "_t1_kind": "assistant_text"
                }));
            }
            if !out.tool_calls.is_empty() {
                self.transition("tool_executing", unit_id, domain_id);
                let before_logs = logs.len();
                for tc in &out.tool_calls {
                    self.exec_tool(
                        &tc.name,
                        &tc.arguments,
                        unit_id,
                        dep_paths,
                        &mut write_ok,
                        &mut read_ok,
                        &mut deliverables,
                        &mut logs,
                    );
                }
                let tool_lines: Vec<String> = logs[before_logs..].to_vec();
                if !tool_lines.is_empty() {
                    let wrapped: Vec<String> = tool_lines
                        .iter()
                        .map(|line| wrap_tool_result(line))
                        .collect();
                    let content = compress_tool_result(
                        &wrapped.join("\n"),
                        TOOL_RESULT_MAX_CHARS,
                    );
                    t1_delta.push(json!({
                        "role": "user",
                        "content": content,
                        "_t1_kind": "tool_result"
                    }));
                }
                logs.push(out.text.clone());
            } else {
                logs.push(out.text.clone());
            }
            let verdict = contract_check(
                domain,
                &contract_out,
                unit_id,
                write_ok,
                read_ok,
                &deliverables,
                &logs,
                Some(&self.workspace),
            );
            if let Some(mut v) = verdict {
                v.deliverables = deliverables.clone();
                v.reply = last_reply.clone();
                v.t1_delta = t1_delta.clone();
                self.transition("done", unit_id, domain_id);
                return v;
            }
        }

        self.transition("failed", unit_id, domain_id);
        UnitResult {
            unit_id: unit_id.to_string(),
            domain_id: domain_id.to_string(),
            status: "failed".to_string(),
            artifacts: Vec::new(),
            deliverables,
            verdict_fail: false,
            error: Some("guard: 轮数/调用预算耗尽".to_string()),
            reply: last_reply,
            t1_delta,
        }
    }
}
