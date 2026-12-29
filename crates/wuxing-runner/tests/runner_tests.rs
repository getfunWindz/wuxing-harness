//! Phase 2 切片 2：Runner 单元循环 + mock 回放对照 单测。
use std::collections::VecDeque;
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;

use serde_json::{json, Value};

use wuxing_llm::mock::MockLlmProvider;
use wuxing_llm::provider::LlmProvider;
use wuxing_llm::types::{ChatReply, LlmError, ToolCall, ToolCallResult};
use wuxing_llm::usage::ProviderState;

use wuxing_runner::contracts::{
    contract_check, last_conclusion, norm_rel_path, EXECUTE, VERIFY,
};
use wuxing_runner::replay::{diff_summary, expected_subset, load_fixture, run_fixture_summary};
use wuxing_runner::runner::{RunnerConfig, TaskRunner};

const EXPECTED_EVENTS: [&str; 19] = [
    "UnitStarted",
    "ContextManifestReady",
    "UserPromptSubmit",
    "UnitStateChanged",
    "UsageUpdated",
    "UnitStateChanged",
    "UnitStateChanged",
    "UnitDone",
    "ArtifactWritten",
    "UnitStarted",
    "ContextManifestReady",
    "UserPromptSubmit",
    "UnitStateChanged",
    "UsageUpdated",
    "UnitStateChanged",
    "UnitStateChanged",
    "UnitDone",
    "ArtifactWritten",
    "TaskDone",
];

fn fixtures_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../e2e/replay/fixtures")
}

fn tmp_ws(tag: &str) -> PathBuf {
    static SEQ: AtomicUsize = AtomicUsize::new(0);
    let dir = std::env::temp_dir().join(format!(
        "wuxing-runner-test-{}-{}-{}",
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

/// 脚本化 LLM（离线单测用；不触网）。
struct ScriptedLlm {
    state: ProviderState,
    replies: Mutex<VecDeque<ChatReply>>,
}

impl ScriptedLlm {
    fn new(replies: Vec<ChatReply>) -> Self {
        Self {
            state: ProviderState::new(),
            replies: Mutex::new(replies.into_iter().collect()),
        }
    }
}

impl LlmProvider for ScriptedLlm {
    fn name(&self) -> String {
        "scripted".to_string()
    }
    fn spec(&self) -> Value {
        json!("scripted")
    }
    fn chat(&self, _messages: &[Value], _tools: Option<&[Value]>) -> Result<ChatReply, LlmError> {
        self.state.bump_call();
        self.state.record_usage(None);
        self.replies
            .lock()
            .unwrap()
            .pop_front()
            .ok_or_else(|| LlmError::new("no scripted reply"))
    }
    fn state(&self) -> &ProviderState {
        &self.state
    }
}

#[test]
fn last_conclusion_anchors_last_verdict() {
    assert_eq!(last_conclusion("评审结论：通过。理由：产物满足验收标准").as_deref(), Some("通过"));
    assert_eq!(last_conclusion("结论：不通过（产物缺失）").as_deref(), Some("不通过"));
    assert_eq!(last_conclusion("结论 : 通过").as_deref(), Some("通过")); // `结论 [^：:\n]{0,8}` 允许 1 空格
    assert_eq!(last_conclusion("这不构成不通过"), None);
    assert_eq!(
        last_conclusion("结论：不通过\n复查后\n结论：通过").as_deref(),
        Some("通过")
    );
}

#[test]
fn norm_rel_path_rejects_escapes() {
    assert_eq!(norm_rel_path("./a/b.md").as_deref(), Some("a/b.md"));
    assert_eq!(norm_rel_path("a\\b.md").as_deref(), Some("a/b.md"));
    assert_eq!(norm_rel_path("../evil.md"), None);
    assert_eq!(norm_rel_path("a/../b.md"), None);
    assert_eq!(norm_rel_path("/abs/path.md"), None);
    assert_eq!(norm_rel_path("C:/x.md"), None);
    assert_eq!(norm_rel_path(""), None);
}

#[test]
fn contract_check_execute_and_verify_gates() {
    // execute：无写物证 → 不通过（即便文本含 marker）
    assert!(contract_check(EXECUTE, "执行完成", "F-0001", false, false, &[], &[], None).is_none());
    let ok = contract_check(
        EXECUTE,
        "执行成果：已完成。产物：result.md",
        "F-0001",
        true,
        false,
        &["mock-result.md".to_string()],
        &[],
        None,
    )
    .expect("execute passed");
    assert_eq!(ok.status, "ok");
    assert!(!ok.verdict_fail);
    assert_eq!(ok.artifacts[0].path, "F-0001-result.md");
    assert_eq!(ok.artifacts[0].kind, "result");

    // verify：无读物证 → 不通过
    assert!(contract_check(VERIFY, "评审结论：通过", "F-verify-goal", false, false, &[], &[], None).is_none());
    let v = contract_check(VERIFY, "评审结论：通过", "F-verify-goal", false, true, &[], &[], None)
        .expect("verify passed");
    assert!(!v.verdict_fail);
    assert_eq!(v.artifacts[0].path, "F-verify-goal-verdict.md");

    // verify：结论不通过 → 通过契约但 verdict_fail
    let vf = contract_check(VERIFY, "结论：不通过（产物缺失）", "F-verify-goal", false, true, &[], &[], None)
        .expect("verify passed with verdict_fail");
    assert!(vf.verdict_fail);
}

#[test]
fn mock_replay_calc_html_events_and_artifacts() {
    let ws = tmp_ws("calc");
    let _cleanup = Cleanup(ws.clone());
    let llm = MockLlmProvider::new();
    let mut runner = TaskRunner::new(&llm, ws.clone(), RunnerConfig::default());
    let outcome = runner.run_task("建一个网页计算器 index.html");

    assert_eq!(outcome.status, "done");
    assert!(outcome.goal_verified);
    assert_eq!(outcome.llm_calls, 2);
    let units: Vec<(String, String, String)> = outcome
        .units
        .iter()
        .map(|u| (u.unit_id.clone(), u.domain_id.clone(), u.status.clone()))
        .collect();
    assert_eq!(
        units,
        vec![
            ("F-0001".to_string(), "execute".to_string(), "ok".to_string()),
            ("F-verify-goal".to_string(), "verify".to_string(), "ok".to_string()),
        ]
    );
    let art_paths: Vec<String> = outcome.artifacts.iter().map(|a| a.path.clone()).collect();
    assert_eq!(art_paths, vec!["mock-result.md", "mock-goal.html"]);
    assert_eq!(outcome.event_types, EXPECTED_EVENTS.to_vec());
    assert!(ws.join("mock-result.md").is_file());
    assert!(ws.join("mock-goal.html").is_file());
    assert!(ws.join(".wuxing/reports/F-0001-result.md").is_file());
    assert!(ws.join(".wuxing/reports/F-verify-goal-verdict.md").is_file());
    // 内部契约产物已归档且不计入用户面产物
    assert_eq!(
        outcome.units[0].artifacts[0].path,
        ".wuxing/reports/F-0001-result.md"
    );
}

#[test]
fn mock_replay_readme_artifacts_only_md() {
    let ws = tmp_ws("readme");
    let _cleanup = Cleanup(ws.clone());
    let llm = MockLlmProvider::new();
    let mut runner = TaskRunner::new(&llm, ws.clone(), RunnerConfig::default());
    let outcome = runner.run_task("写一个项目 README.md 文档");
    assert_eq!(outcome.status, "done");
    assert!(outcome.goal_verified);
    assert_eq!(outcome.llm_calls, 2);
    let art_paths: Vec<String> = outcome.artifacts.iter().map(|a| a.path.clone()).collect();
    assert_eq!(art_paths, vec!["mock-result.md"]);
    assert_eq!(outcome.event_types, EXPECTED_EVENTS.to_vec());
    assert!(!ws.join("mock-goal.md").exists());
}

#[test]
fn fixtures_summary_matches_expected_subset() {
    for name in ["calc-html", "readme-doc"] {
        let fixture = load_fixture(&fixtures_dir().join(format!("{name}.json"))).unwrap();
        let got = run_fixture_summary(&fixture).unwrap();
        let expected = expected_subset(&fixture["expected"]);
        let diff = diff_summary(&expected, &got);
        assert!(
            diff.as_object().unwrap().is_empty(),
            "fixture {name} diff: {diff}"
        );
    }
}

#[test]
fn diff_summary_reports_mismatch() {
    let expected = json!({"status": "done", "llm_calls": 2});
    let got = json!({"status": "failed", "llm_calls": 2});
    let diff = diff_summary(&expected, &got);
    let obj = diff.as_object().unwrap();
    assert!(obj.contains_key("status"));
    assert!(!obj.contains_key("llm_calls"));
}

#[test]
fn verify_without_read_evidence_fails() {
    let ws = tmp_ws("verify-noread");
    let _cleanup = Cleanup(ws.clone());
    let llm = ScriptedLlm::new(vec![ChatReply::Result(ToolCallResult::new(
        "评审结论：通过。理由：满足",
        vec![],
    ))]);
    let mut runner = TaskRunner::new(&llm, ws.clone(), RunnerConfig::default());
    let res = runner.run_unit(
        "F-verify-goal",
        "verify",
        "任务",
        &["mock-result.md".to_string()],
    );
    assert_eq!(res.status, "failed");
}

#[test]
fn read_dependency_must_be_in_dep_paths() {
    let ws = tmp_ws("dep-bind");
    let _cleanup = Cleanup(ws.clone());
    std::fs::write(ws.join("other.md"), "x").unwrap();
    let llm = ScriptedLlm::new(vec![ChatReply::Result(ToolCallResult::new(
        "评审结论：通过。理由：满足",
        vec![ToolCall::new("read_dependency", json!({"path": "other.md"}))],
    ))]);
    let mut runner = TaskRunner::new(&llm, ws.clone(), RunnerConfig::default());
    let res = runner.run_unit(
        "F-verify-goal",
        "verify",
        "任务",
        &["mock-result.md".to_string()],
    );
    assert_eq!(res.status, "failed");
}

#[test]
fn verify_verdict_fail_sets_goal_unverified() {
    let ws = tmp_ws("verdict-fail");
    let _cleanup = Cleanup(ws.clone());
    let llm = ScriptedLlm::new(vec![
        ChatReply::Result(ToolCallResult::new(
            "执行完成",
            vec![ToolCall::new(
                "write_artifact",
                json!({"path": "mock-result.md", "kind": "result", "content": "x"}),
            )],
        )),
        ChatReply::Result(ToolCallResult::new(
            "结论：不通过（产物缺失）",
            vec![ToolCall::new("read_dependency", json!({"path": "mock-result.md"}))],
        )),
    ]);
    let mut runner = TaskRunner::new(&llm, ws.clone(), RunnerConfig::default());
    let outcome = runner.run_task("做一个东西");
    assert_eq!(outcome.status, "done");
    assert!(!outcome.goal_verified, "goal verify 不通过 → goal_verified=false");
    assert!(outcome.units[1].verdict_fail);
}

#[test]
fn write_artifact_path_escape_is_rejected() {
    let ws = tmp_ws("escape");
    let _cleanup = Cleanup(ws.clone());
    let llm = ScriptedLlm::new(vec![ChatReply::Result(ToolCallResult::new(
        "执行完成",
        vec![ToolCall::new(
            "write_artifact",
            json!({"path": "../evil.md", "kind": "result", "content": "evil"}),
        )],
    ))]);
    let mut runner = TaskRunner::new(&llm, ws.clone(), RunnerConfig::default());
    let res = runner.run_unit("F-0001", "execute", "任务", &[]);
    assert_eq!(res.status, "failed");
    assert!(!ws.parent().unwrap().join("evil.md").exists());
}

#[test]
fn usage_updated_event_emitted_with_zero_usage_for_mock() {
    let ws = tmp_ws("usage");
    let _cleanup = Cleanup(ws.clone());
    let llm = MockLlmProvider::new();
    let mut runner = TaskRunner::new(&llm, ws.clone(), RunnerConfig::default());
    let outcome = runner.run_task("写一个项目 README.md 文档");
    let usage_events: Vec<_> = runner
        .events
        .iter()
        .filter_map(|e| match e {
            wuxing_runner::Event::UsageUpdated {
                input,
                output,
                cache_read,
                cache_write,
                reasoning_tokens,
                ..
            } => Some((*input, *output, *cache_read, *cache_write, *reasoning_tokens)),
            _ => None,
        })
        .collect();
    assert_eq!(usage_events.len(), 2);
    assert_eq!(usage_events[0], (0, 0, 0, 0, 0));
    assert_eq!(outcome.llm_calls, 2);
}

#[test]
fn mock_replay_full_summary_t1_fields() {
    let ws = tmp_ws("t1-full");
    let _cleanup = Cleanup(ws.clone());
    let llm = MockLlmProvider::new();
    let mut runner = TaskRunner::new(&llm, ws.clone(), RunnerConfig::default());
    let outcome = runner.run_task("建一个网页计算器 index.html");
    assert_eq!(outcome.t1_dag_hashes, vec!["cf0bda99cb956fbd"]);
    assert_eq!(outcome.t1_frozen_hashes, vec!["5fb353149f9f5611"]);
    assert_eq!(outcome.t1_prefix_sha, "04933bdce964d4ae");

    let t1 = runner.transcript.as_ref().expect("transcript recorded");
    let kinds: Vec<&str> = t1.rows().iter().map(|r| r.kind.as_str()).collect();
    assert_eq!(
        kinds,
        vec![
            "message",
            "dag_snapshot",
            "message",
            "message",
            "message",
            "message",
            "message",
            "message",
            "frozen_chunk"
        ]
    );
    let seqs: Vec<u64> = t1.rows().iter().map(|r| r.seq).collect();
    assert_eq!(seqs, vec![1, 2, 3, 4, 5, 6, 7, 8, 9]);
    let frozen = t1.frozen_chunks()[0];
    assert_eq!(frozen.tokens_before, 246);
    assert_eq!(frozen.tokens_after, 246);
    assert!(!frozen.compressed);
    assert_eq!((frozen.seq_start, frozen.seq_end), (1, 8));
    // unit_summary domain 空（镜像 Python _commit_t1_wave）
    let summary_row = t1
        .rows()
        .iter()
        .find(|r| {
            r.lineage
                .as_ref()
                .and_then(|l| l.get("kind"))
                .and_then(serde_json::Value::as_str)
                == Some("unit_summary")
        })
        .expect("unit_summary row");
    assert!(summary_row
        .message
        .as_ref()
        .unwrap()["content"]
        .as_str()
        .unwrap()
        .starts_with("[单元 F-0001 · ] 状态：ok"));
}

#[test]
fn mock_replay_readme_t1_hashes() {
    let ws = tmp_ws("t1-readme");
    let _cleanup = Cleanup(ws.clone());
    let llm = MockLlmProvider::new();
    let mut runner = TaskRunner::new(&llm, ws.clone(), RunnerConfig::default());
    let outcome = runner.run_task("写一个项目 README.md 文档");
    assert_eq!(outcome.t1_dag_hashes, vec!["18655d502d9af4eb"]);
    assert_eq!(outcome.t1_frozen_hashes, vec!["b44284f8d3adf88f"]);
    assert_eq!(outcome.t1_prefix_sha, "3da2387098cc9381");
    let t1 = runner.transcript.as_ref().unwrap();
    assert_eq!(t1.frozen_chunks()[0].tokens_before, 218);
}

#[test]
fn transcript_disabled_emits_empty_t1_fields() {
    let ws = tmp_ws("t1-off");
    let _cleanup = Cleanup(ws.clone());
    let llm = MockLlmProvider::new();
    let mut runner = TaskRunner::new(
        &llm,
        ws.clone(),
        RunnerConfig {
            session_transcript_enabled: false,
            ..Default::default()
        },
    );
    let outcome = runner.run_task("建一个网页计算器 index.html");
    assert!(outcome.t1_dag_hashes.is_empty());
    assert!(outcome.t1_frozen_hashes.is_empty());
    assert_eq!(outcome.t1_prefix_sha, "");
    assert!(runner.transcript.is_none());
}

#[test]
fn run_task_persists_t1_jsonl() {
    let ws = tmp_ws("t1-persist");
    let _cleanup = Cleanup(ws.clone());
    let llm = MockLlmProvider::new();
    let mut runner = TaskRunner::new(&llm, ws.clone(), RunnerConfig::default());
    let outcome = runner.run_task("建一个网页计算器 index.html");
    assert_eq!(outcome.t1_dag_hashes, vec!["cf0bda99cb956fbd"]);
    let conv = ws.join(".wuxing").join("conversation-rs.jsonl");
    let sid = wuxing_runner::t1::session_transcript_id(&conv.to_string_lossy(), "");
    let path = ws
        .join(".wuxing")
        .join("transcripts")
        .join("t1")
        .join(format!("{sid}.jsonl"));
    assert!(path.is_file(), "transcript jsonl 应存在：{path:?}");
    let line_count = std::fs::read_to_string(&path).unwrap().lines().count();
    assert_eq!(line_count, 9);
    let reloaded = wuxing_runner::SessionTranscript::with_path(path, &sid);
    assert_eq!(reloaded.rows().len(), 9);
    assert_eq!(reloaded.dag_hashes(), vec!["cf0bda99cb956fbd"]);
    assert_eq!(reloaded.frozen_hashes(), vec!["5fb353149f9f5611"]);
    assert_eq!(reloaded.prefix_sha(), "04933bdce964d4ae");
}

#[test]
fn manifest_event_filled_from_layers() {
    let ws = tmp_ws("manifest-event");
    let _cleanup = Cleanup(ws.clone());
    let llm = MockLlmProvider::new();
    let mut runner = TaskRunner::new(&llm, ws.clone(), RunnerConfig::default());
    let outcome = runner.run_task("建一个网页计算器 index.html");
    assert_eq!(outcome.status, "done");
    let manifests: Vec<_> = runner
        .events
        .iter()
        .filter_map(|e| match e {
            wuxing_runner::Event::ContextManifestReady {
                unit_id,
                domain_id,
                profile,
                prefix_fp,
                total_tokens,
                omitted,
                retrieval,
                layer_sizes,
            } => Some((
                unit_id.clone(),
                domain_id.clone(),
                profile.clone(),
                prefix_fp.clone(),
                *total_tokens,
                omitted.clone(),
                retrieval.clone(),
                layer_sizes.clone(),
            )),
            _ => None,
        })
        .collect();
    assert_eq!(manifests.len(), 2);
    let (unit_id, domain_id, profile, prefix_fp, total, omitted, retrieval, layers) = &manifests[0];
    assert_eq!(unit_id, "F-0001");
    assert_eq!(domain_id, "execute");
    assert_eq!(profile, "execute");
    assert!(omitted.is_empty());
    assert_eq!(
        retrieval,
        &vec![
            "transcript_read".to_string(),
            "transcript_search".to_string(),
            "request_context".to_string()
        ]
    );
    assert_eq!(
        layers.iter().map(|(k, _)| k.as_str()).collect::<Vec<_>>(),
        vec!["system", "t1", "prompt"]
    );
    let sum: u64 = layers.iter().map(|(_, v)| *v).sum();
    assert_eq!(sum, *total);
    assert_eq!(prefix_fp.len(), 12);
    assert!(prefix_fp.chars().all(|c| c.is_ascii_hexdigit()));
    let t1 = runner.transcript.as_ref().unwrap();
    let dag_content = t1.dag_snapshots()[0].messages.as_ref().unwrap()[0]["content"]
        .as_str()
        .unwrap();
    let system = "域：execute\n任务背景：建一个网页计算器 index.html";
    assert_eq!(
        prefix_fp,
        &wuxing_runner::context_manifest::hash_text(&format!("{system}\n\n{dag_content}"))
    );
    assert_eq!(
        layers[0].1,
        wuxing_runner::t1::estimate_tokens(system) as u64
    );
    assert_eq!(
        layers[1].1,
        wuxing_runner::t1::estimate_tokens(dag_content) as u64
    );

    // verify 单元：profile=verify，层仍 system/t1/prompt，prompt 更长
    let m2 = &manifests[1];
    assert_eq!(m2.0, "F-verify-goal");
    assert_eq!(m2.2, "verify");
    assert_eq!(
        m2.7.iter().map(|(k, _)| k.as_str()).collect::<Vec<_>>(),
        vec!["system", "t1", "prompt"]
    );
    assert!(m2.4 > *total);
    let sys2 = "域：verify\n任务背景：建一个网页计算器 index.html";
    assert_eq!(
        m2.7[0].1,
        wuxing_runner::t1::estimate_tokens(sys2) as u64
    );
}

#[test]
fn manifest_event_empty_when_transcript_disabled() {
    let ws = tmp_ws("manifest-off");
    let _cleanup = Cleanup(ws.clone());
    let llm = MockLlmProvider::new();
    let mut runner = TaskRunner::new(
        &llm,
        ws.clone(),
        RunnerConfig {
            session_transcript_enabled: false,
            ..Default::default()
        },
    );
    let _ = runner.run_task("建一个网页计算器 index.html");
    let first = runner
        .events
        .iter()
        .find_map(|e| match e {
            wuxing_runner::Event::ContextManifestReady {
                profile,
                prefix_fp,
                total_tokens,
                retrieval,
                layer_sizes,
                ..
            } => Some((profile.clone(), prefix_fp.clone(), *total_tokens, retrieval.clone(), layer_sizes.clone())),
            _ => None,
        })
        .expect("manifest event");
    assert_eq!(first.0, "execute");
    assert_eq!(first.1, "");
    assert_eq!(first.2, 0);
    assert!(first.3.is_empty());
    assert!(first.4.is_empty());
}

#[test]
fn run_task_persists_state_and_provenance() {
    let ws = tmp_ws("state-persist");
    let _cleanup = Cleanup(ws.clone());
    let llm = MockLlmProvider::new();
    let mut runner = TaskRunner::new(&llm, ws.clone(), RunnerConfig::default());
    let _ = runner.run_task("建一个网页计算器 index.html");

    let st: Value =
        serde_json::from_str(&std::fs::read_to_string(ws.join("task_state.json")).unwrap())
            .unwrap();
    assert_eq!(st["task_text"], json!("建一个网页计算器 index.html"));
    assert_eq!(st["status"], json!("done"));
    assert_eq!(st["fragments"].as_array().unwrap().len(), 2);
    assert_eq!(st["units"].as_array().unwrap().len(), 2);
    assert_eq!(
        st["units"][0]["artifacts"][0]["path"],
        json!("F-0001-result.md")
    );
    assert_eq!(
        st["units"][0]["deliverables"],
        json!(["mock-result.md", "mock-goal.html"])
    );
    assert_eq!(
        st["units"][0]["reply"],
        json!("执行成果：已完成。产物：result.md")
    );
    assert_eq!(
        st["units"][1]["artifacts"][0]["path"],
        json!("F-verify-goal-verdict.md")
    );
    let arts: Vec<String> = st["artifacts"]
        .as_array()
        .unwrap()
        .iter()
        .map(|a| a["path"].as_str().unwrap().to_string())
        .collect();
    assert_eq!(arts, vec!["mock-result.md", "mock-goal.html"]);

    let prov_text =
        std::fs::read_to_string(ws.join(".wuxing").join("provenance.jsonl")).unwrap();
    let rows: Vec<Value> = prov_text
        .lines()
        .map(|l| serde_json::from_str::<Value>(l).unwrap())
        .collect();
    assert_eq!(rows.len(), 2);
    assert_eq!(rows[0]["unit_id"], json!("F-0001"));
    assert_eq!(rows[0]["task_hash"], json!("bcd078e4"));
    assert_eq!(rows[0]["goal"], json!("建一个网页计算器 index.html"));
    assert_eq!(rows[0]["domain"], json!("execute"));
    assert_eq!(rows[0]["model"], json!("MockLlmProvider"));
    assert_eq!(rows[0]["status"], json!("ok"));
    assert_eq!(rows[0]["artifacts"], json!(["F-0001-result.md"]));
    assert_eq!(rows[1]["unit_id"], json!("F-verify-goal"));
    assert_eq!(rows[1]["task_hash"], json!("ec99c8ee"));
    assert_eq!(rows[1]["artifacts"], json!(["F-verify-goal-verdict.md"]));
}
