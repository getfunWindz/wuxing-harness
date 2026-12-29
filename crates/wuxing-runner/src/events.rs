//! Runner 事件（镜像 `wuxing/events.py` 切片 2 最小子集）。
use serde_json::{json, Value};

/// 单元/任务事件。类型名与 Python 事件类名逐字一致（回放摘要 `event_types` 用）。
#[derive(Clone, Debug, PartialEq)]
pub enum Event {
    UnitStarted {
        unit_id: String,
        domain_id: String,
    },
    /// T1/上下文清单（切片 2 占位——Phase 3 接入 T1 后填真）。
    ContextManifestReady {
        unit_id: String,
        domain_id: String,
        profile: String,
        prefix_fp: String,
        total_tokens: u64,
        omitted: Vec<String>,
        retrieval: Vec<String>,
        layer_sizes: Vec<(String, u64)>,
    },
    UserPromptSubmit {
        unit_id: String,
        domain_id: String,
    },
    UnitStateChanged {
        unit_id: String,
        domain_id: String,
        state: String,
    },
    UsageUpdated {
        unit_id: String,
        domain_id: String,
        input: i64,
        output: i64,
        cache_read: i64,
        cache_write: i64,
        reasoning_tokens: i64,
    },
    UnitDone {
        unit_id: String,
        domain_id: String,
        status: String,
    },
    ArtifactWritten {
        unit_id: String,
        path: String,
        kind: String,
    },
    TaskDone {
        status: String,
    },
}

impl Event {
    /// 事件类型名（Python `type(e).__name__` 口径）。
    pub fn type_name(&self) -> &'static str {
        match self {
            Event::UnitStarted { .. } => "UnitStarted",
            Event::ContextManifestReady { .. } => "ContextManifestReady",
            Event::UserPromptSubmit { .. } => "UserPromptSubmit",
            Event::UnitStateChanged { .. } => "UnitStateChanged",
            Event::UsageUpdated { .. } => "UsageUpdated",
            Event::UnitDone { .. } => "UnitDone",
            Event::ArtifactWritten { .. } => "ArtifactWritten",
            Event::TaskDone { .. } => "TaskDone",
        }
    }

    /// JSON 形态（诊断/回放扩展用；字段为切片 2 最小面）。
    pub fn to_json(&self) -> Value {
        match self {
            Event::UnitStarted {
                unit_id,
                domain_id,
            } => json!({
                "type": "UnitStarted",
                "unit_id": unit_id,
                "domain_id": domain_id,
            }),
            Event::ContextManifestReady {
                unit_id,
                domain_id,
                profile,
                prefix_fp,
                total_tokens,
                omitted,
                retrieval,
                layer_sizes,
            } => json!({
                "type": "ContextManifestReady",
                "unit_id": unit_id,
                "domain_id": domain_id,
                "profile": profile,
                "prefix_fp": prefix_fp,
                "total_tokens": total_tokens,
                "omitted": omitted,
                "retrieval": retrieval,
                "layer_sizes": layer_sizes,
            }),
            Event::UserPromptSubmit {
                unit_id,
                domain_id,
            } => json!({
                "type": "UserPromptSubmit",
                "unit_id": unit_id,
                "domain_id": domain_id,
            }),
            Event::UnitStateChanged {
                unit_id,
                domain_id,
                state,
            } => json!({
                "type": "UnitStateChanged",
                "unit_id": unit_id,
                "domain_id": domain_id,
                "state": state,
            }),
            Event::UsageUpdated {
                unit_id,
                domain_id,
                input,
                output,
                cache_read,
                cache_write,
                reasoning_tokens,
            } => json!({
                "type": "UsageUpdated",
                "unit_id": unit_id,
                "domain_id": domain_id,
                "input": input,
                "output": output,
                "cache_read": cache_read,
                "cache_write": cache_write,
                "reasoning_tokens": reasoning_tokens,
            }),
            Event::UnitDone {
                unit_id,
                domain_id,
                status,
            } => json!({
                "type": "UnitDone",
                "unit_id": unit_id,
                "domain_id": domain_id,
                "status": status,
            }),
            Event::ArtifactWritten {
                unit_id,
                path,
                kind,
            } => json!({
                "type": "ArtifactWritten",
                "unit_id": unit_id,
                "path": path,
                "kind": kind,
            }),
            Event::TaskDone { status } => json!({"type": "TaskDone", "status": status}),
        }
    }
}
