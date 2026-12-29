//! 任务状态/溯源最小持久化（镜像 `wuxing/state.py::TaskState/save_state` +
//! `wuxing/provenance.py::ProvenanceLedger.record` 的子集）。
//!
//! 边界（ADR §22）：`task_state.json` 为 Python TaskState schema 子集（不含 metrics/logs/
//! t1_delta/pending_question 等全量字段）；`provenance.jsonl` 字段与 Python 一致
//! （`provenance_id` 用本地时间+计数器 sha256[:12] 近似 uuid4 随机）；不镜像 filelock。
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};
use wuxing_llm::sha256::sha256_hex;

use crate::contracts::{Artifact, UnitResult};
use crate::task::FragmentSpec;

/// `task_state.json` 数据（镜像 `TaskState` 子集）。
pub fn task_state_json(
    task_text: &str,
    fragments: &[FragmentSpec],
    units: &[UnitResult],
    artifacts: &[Artifact],
    status: &str,
) -> Value {
    let frags: Vec<Value> = fragments
        .iter()
        .map(|f| {
            json!({
                "fragment_id": f.fragment_id,
                "domain": f.domain_id,
                "deps": f.deps,
                "text": f.text,
                "goal_extensions": f.goal_extensions,
                "goal": f.goal,
            })
        })
        .collect();
    let units_v: Vec<Value> = units
        .iter()
        .map(|u| {
            let arts: Vec<Value> = u
                .artifacts
                .iter()
                .map(|a| {
                    json!({
                        "path": a.path,
                        "kind": a.kind,
                        "producer_unit": a.producer_unit,
                    })
                })
                .collect();
            json!({
                "unit_id": u.unit_id,
                "domain_id": u.domain_id,
                "status": u.status,
                "artifacts": arts,
                "deliverables": u.deliverables,
                "verdict_fail": u.verdict_fail,
                "error": u.error,
                "reply": u.reply,
            })
        })
        .collect();
    let arts_v: Vec<Value> = artifacts
        .iter()
        .map(|a| {
            json!({
                "path": a.path,
                "kind": a.kind,
                "producer_unit": a.producer_unit,
            })
        })
        .collect();
    json!({
        "task_text": task_text,
        "fragments": frags,
        "units": units_v,
        "artifacts": arts_v,
        "status": status,
    })
}

/// 原子写 `task_state.json`（tmp + rename；镜像 `atomic_write_text` 子集）。
pub fn save_task_state(workspace: &Path, state: &Value) -> Result<(), String> {
    let path = workspace.join("task_state.json");
    let tmp = workspace.join("task_state.json.tmp");
    let text = serde_json::to_string_pretty(state).map_err(|e| e.to_string())?;
    fs::write(&tmp, text).map_err(|e| format!("写 task_state 临时文件失败：{e}"))?;
    if fs::rename(&tmp, &path).is_err() {
        // Windows 覆盖已存在文件可能失败：先移除目标再重试
        let _ = fs::remove_file(&path);
        fs::rename(&tmp, &path).map_err(|e| format!("task_state 原子替换失败：{e}"))?;
    }
    Ok(())
}

/// 读回 `task_state.json`（缺失/损坏 → None）。
pub fn load_task_state(workspace: &Path) -> Option<Value> {
    let text = fs::read_to_string(workspace.join("task_state.json")).ok()?;
    serde_json::from_str(&text).ok()
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

static PROV_SEQ: AtomicU64 = AtomicU64::new(0);

/// 12 位十六进制记录 ID（近似 `uuid.uuid4().hex[:12]`）。
pub fn new_provenance_id() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let seq = PROV_SEQ.fetch_add(1, Ordering::SeqCst);
    let seed = format!("{nanos}-{seq}-{}", std::process::id());
    sha256_hex(seed.as_bytes())[..12].to_string()
}

/// 镜像 `provenance.task_hash`：任务/目标文本 sha256 前 8 位。
pub fn task_hash(text: &str) -> String {
    sha256_hex(text.as_bytes())[..8].to_string()
}

/// 追加一条溯源记录到 `<workspace>/.wuxing/provenance.jsonl`（镜像 `ProvenanceLedger.record`）。
pub fn append_provenance(
    workspace: &Path,
    unit_id: &str,
    parent_id: &str,
    fragment_key: &str,
    goal: &str,
    domain: &str,
    model: &str,
    status: &str,
    artifacts: &[String],
) -> Value {
    let line = json!({
        "provenance_id": new_provenance_id(),
        "unit_id": unit_id,
        "parent_id": parent_id,
        "task_hash": task_hash(fragment_key),
        "goal": goal,
        "domain": domain,
        "model": model,
        "status": status,
        "artifacts": artifacts,
        "ts": now_secs(),
    });
    let path = workspace.join(".wuxing").join("provenance.jsonl");
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&path) {
        let _ = writeln!(f, "{}", serde_json::to_string(&line).unwrap_or_default());
    }
    line
}

/// 读回 provenance 记录（损坏行跳过）。
pub fn load_provenance(workspace: &Path) -> Vec<Value> {
    let path = workspace.join(".wuxing").join("provenance.jsonl");
    let Ok(text) = fs::read_to_string(path) else {
        return Vec::new();
    };
    text.lines()
        .filter_map(|line| {
            let line = line.trim();
            if line.is_empty() {
                None
            } else {
                serde_json::from_str::<Value>(line).ok()
            }
        })
        .collect()
}
