//! Phase 3 切片 3：task_state.json / provenance.jsonl 最小持久化单测。
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};

use serde_json::json;

use wuxing_runner::contracts::{Artifact, UnitResult};
use wuxing_runner::state::{
    append_provenance, load_provenance, load_task_state, new_provenance_id, save_task_state,
    task_hash, task_state_json,
};
use wuxing_runner::task::mechanical_shape;

fn tmp_dir(tag: &str) -> PathBuf {
    static SEQ: AtomicUsize = AtomicUsize::new(0);
    let dir = std::env::temp_dir().join(format!(
        "wuxing-state-test-{}-{}-{}",
        std::process::id(),
        tag,
        SEQ.fetch_add(1, Ordering::SeqCst)
    ));
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

struct Cleanup(PathBuf);
impl Drop for Cleanup {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

#[test]
fn task_hash_known_vectors() {
    assert_eq!(task_hash("建一个网页计算器 index.html"), "bcd078e4");
    assert_eq!(task_hash("abc"), "ba7816bf");
}

#[test]
fn provenance_id_is_12_hex_and_unique() {
    let a = new_provenance_id();
    let b = new_provenance_id();
    assert_eq!(a.len(), 12);
    assert!(a.chars().all(|c| c.is_ascii_hexdigit()));
    assert_ne!(a, b);
}

#[test]
fn task_state_save_load_roundtrip() {
    let dir = tmp_dir("roundtrip");
    let _c = Cleanup(dir.clone());
    let frags = mechanical_shape("建一个网页计算器 index.html");
    let unit = UnitResult {
        unit_id: "F-0001".to_string(),
        domain_id: "execute".to_string(),
        status: "ok".to_string(),
        artifacts: vec![Artifact {
            path: "F-0001-result.md".to_string(),
            kind: "result".to_string(),
            producer_unit: "F-0001".to_string(),
        }],
        deliverables: vec!["mock-result.md".to_string()],
        verdict_fail: false,
        error: None,
        reply: "ok".to_string(),
        t1_delta: Vec::new(),
    };
    let arts = vec![Artifact {
        path: "mock-result.md".to_string(),
        kind: String::new(),
        producer_unit: "F-0001".to_string(),
    }];
    let state = task_state_json(
        "建一个网页计算器 index.html",
        &frags,
        &[unit],
        &arts,
        "done",
    );
    save_task_state(&dir, &state).unwrap();
    assert!(dir.join("task_state.json").is_file());
    assert!(!dir.join("task_state.json.tmp").exists());
    let loaded = load_task_state(&dir).unwrap();
    assert_eq!(loaded, state);
    assert_eq!(loaded["status"], json!("done"));
    assert_eq!(loaded["fragments"].as_array().unwrap().len(), 2);
    assert_eq!(
        loaded["units"][0]["artifacts"][0]["path"],
        json!("F-0001-result.md")
    );
    assert_eq!(loaded["units"][0]["deliverables"], json!(["mock-result.md"]));
    assert_eq!(loaded["artifacts"][0]["path"], json!("mock-result.md"));

    // 覆盖写（目标已存在）
    let state2 = task_state_json("x", &frags, &[], &[], "failed");
    save_task_state(&dir, &state2).unwrap();
    assert_eq!(load_task_state(&dir).unwrap()["status"], json!("failed"));
    // 缺失目录 → None
    assert!(load_task_state(&dir.join("nope")).is_none());
}

#[test]
fn provenance_append_and_load() {
    let dir = tmp_dir("prov");
    let _c = Cleanup(dir.clone());
    let line = append_provenance(
        &dir,
        "F-0001",
        "",
        "建一个网页计算器 index.html",
        "goal-text",
        "execute",
        "MockLlmProvider",
        "ok",
        &["F-0001-result.md".to_string()],
    );
    assert_eq!(line["unit_id"], json!("F-0001"));
    assert_eq!(
        line["task_hash"],
        json!(task_hash("建一个网页计算器 index.html"))
    );
    assert_eq!(line["goal"], json!("goal-text"));
    assert_eq!(line["parent_id"], json!(""));
    assert_eq!(line["model"], json!("MockLlmProvider"));
    assert_eq!(line["artifacts"], json!(["F-0001-result.md"]));
    assert!(line["ts"].is_number());
    assert_eq!(line["provenance_id"].as_str().unwrap().len(), 12);
    append_provenance(
        &dir,
        "F-verify-goal",
        "",
        "g2",
        "g2",
        "verify",
        "MockLlmProvider",
        "ok",
        &[],
    );
    let rows = load_provenance(&dir);
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[1]["unit_id"], json!("F-verify-goal"));
    assert_eq!(rows[1]["domain"], json!("verify"));
}
