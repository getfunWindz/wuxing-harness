//! 回放夹具（`e2e/replay/fixtures/*.json`）→ ADR §6 摘要子集。
//!
//! 切片 2 对照子集：`status` / `goal_verified` / `units` / `artifacts` / `event_types` /
//! `llm_calls`（`t1_*` 属 Phase 3 上下文/T1，落地后再全字段）。
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};

use serde_json::{json, Map, Value};
use wuxing_llm::mock::MockLlmProvider;

use crate::runner::{RunnerConfig, TaskRunner};

/// ADR §6 全字段（Phase 3 切片 1 起 9 字段全量对照）。
pub const SUBSET_KEYS: [&str; 9] = [
    "status",
    "goal_verified",
    "units",
    "artifacts",
    "event_types",
    "llm_calls",
    "t1_dag_hashes",
    "t1_frozen_hashes",
    "t1_prefix_sha",
];

static TEMP_SEQ: AtomicUsize = AtomicUsize::new(0);

struct TempWorkspace {
    path: PathBuf,
}

impl TempWorkspace {
    fn new() -> Result<Self, String> {
        let seq = TEMP_SEQ.fetch_add(1, Ordering::SeqCst);
        let path = std::env::temp_dir().join(format!(
            "wuxing-rs-replay-{}-{}",
            std::process::id(),
            seq
        ));
        std::fs::create_dir_all(&path).map_err(|e| format!("创建临时工作区失败：{e}"))?;
        Ok(Self { path })
    }
}

impl Drop for TempWorkspace {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.path);
    }
}

/// 读夹具 JSON（`id` / `task_text` / `config` / `expected`）。
pub fn load_fixture(path: &Path) -> Result<Value, String> {
    let text =
        std::fs::read_to_string(path).map_err(|e| format!("读取夹具失败 {path:?}：{e}"))?;
    serde_json::from_str(&text).map_err(|e| format!("夹具非 JSON {path:?}：{e}"))
}

/// 在临时工作区用 mock LLM 跑夹具 → 切片 2 摘要子集。
pub fn run_fixture_summary(fixture: &Value) -> Result<Value, String> {
    let task_text = fixture
        .get("task_text")
        .and_then(Value::as_str)
        .unwrap_or("");
    let cfg = fixture
        .get("config")
        .cloned()
        .unwrap_or_else(|| json!({}));
    let max_loop_rounds = cfg
        .get("max_loop_rounds")
        .and_then(Value::as_u64)
        .unwrap_or(1) as usize;
    let max_unit_budget = cfg
        .get("max_unit_budget")
        .and_then(Value::as_u64)
        .unwrap_or(1) as usize;
    let session_transcript_enabled = cfg
        .get("session_transcript_enabled")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    let ws = TempWorkspace::new()?;
    let llm = MockLlmProvider::new();
    let mut runner = TaskRunner::new(
        &llm,
        ws.path.clone(),
        RunnerConfig {
            max_loop_rounds,
            max_unit_budget,
            auto_confirm: true,
            session_transcript_enabled,
        },
    );
    let outcome = runner.run_task(task_text);
    let units: Vec<Value> = outcome
        .units
        .iter()
        .map(|u| json!([u.unit_id, u.domain_id, u.status]))
        .collect();
    let mut names: Vec<String> = outcome
        .artifacts
        .iter()
        .map(|a| {
            let norm = a.path.replace('\\', "/");
            norm.rsplit('/').next().unwrap_or("").to_string()
        })
        .collect();
    names.sort();
    Ok(json!({
        "status": outcome.status,
        "goal_verified": outcome.goal_verified,
        "units": units,
        "artifacts": names,
        "event_types": outcome.event_types,
        "llm_calls": outcome.llm_calls,
        "t1_dag_hashes": outcome.t1_dag_hashes,
        "t1_frozen_hashes": outcome.t1_frozen_hashes,
        "t1_prefix_sha": outcome.t1_prefix_sha,
    }))
}

/// 取夹具 `expected` 的切片 2 子集字段。
pub fn expected_subset(expected: &Value) -> Value {
    let mut m = Map::new();
    if let Some(obj) = expected.as_object() {
        for k in SUBSET_KEYS {
            if let Some(v) = obj.get(k) {
                m.insert(k.to_string(), v.clone());
            }
        }
    }
    Value::Object(m)
}

/// 字段级差异（空 object = 一致；只比较 expected 中出现的子集字段）。
pub fn diff_summary(expected_subset: &Value, got: &Value) -> Value {
    let mut diff = Map::new();
    let empty = Map::new();
    let exp_obj = expected_subset.as_object().unwrap_or(&empty);
    for k in SUBSET_KEYS {
        if let Some(exp) = exp_obj.get(k) {
            let got_v = got.get(k).cloned().unwrap_or(Value::Null);
            if exp != &got_v {
                diff.insert(k.to_string(), json!({"expected": exp, "got": got_v}));
            }
        }
    }
    Value::Object(diff)
}
