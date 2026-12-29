//! Phase 3 切片 1：T1 transcript 子集单测（哈希逐字节对齐 Python 观测）。
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};

use serde_json::json;

use wuxing_runner::pyjson;
use wuxing_runner::t1::{
    compress_tool_result, dag_hash_of, estimate_tokens, render_dag_messages, render_t1_view,
    render_unit_summary, session_transcript_id, summarize_folded, unit_summary_fields,
    wrap_tool_result, DagFragment, SessionTranscript, UnitSummaryInput,
};

const GOAL_VERIFY_TAIL: &str = "\n必须核对最终交付物是否真实完成用户目标；计划、方案、报告、样片、验证记录都不得替代最终产物。若依赖产物出现“未达成/未交付/不通过/status=failed”，结论必须不通过。";

fn goal_verify_text(task: &str) -> String {
    format!("请验收（任务目标终态验收）：{task}{GOAL_VERIFY_TAIL}")
}

fn calc_frags() -> (String, Vec<String>, String) {
    let task = "建一个网页计算器 index.html".to_string();
    let verify = goal_verify_text(&task);
    (task, vec!["F-0001".to_string()], verify)
}

fn readme_frags() -> (String, Vec<String>, String) {
    let task = "写一个项目 README.md 文档".to_string();
    let verify = goal_verify_text(&task);
    (task, vec!["F-0001".to_string()], verify)
}

#[test]
fn pyjson_matches_python_dumps_vector() {
    let v = json!({"b": "中\n\"x\"\\/<>", "a": true, "c": null, "d": [1, 2.5, false]});
    assert_eq!(
        pyjson::dumps(&v),
        r#"{"a": true, "b": "中\n\"x\"\\/<>", "c": null, "d": [1, 2.5, false]}"#
    );
}

#[test]
fn dag_hash_and_message_match_python_observations() {
    let (task, deps, verify) = calc_frags();
    let frags = vec![
        DagFragment {
            fragment_id: "F-0001",
            domain: "execute",
            deps: &[],
            text: &task,
        },
        DagFragment {
            fragment_id: "F-verify-goal",
            domain: "verify",
            deps: &deps,
            text: &verify,
        },
    ];
    assert_eq!(dag_hash_of(&frags), "cf0bda99cb956fbd");

    let messages = render_dag_messages(&frags, "r1", "2026-12-28T17:10:00Z", 1, 80);
    assert_eq!(messages.len(), 1);
    let content = messages[0]["content"].as_str().unwrap();
    let expected = "[DAG 编排 r1 · 第1版 · 2026-12-28T17:10:00Z]\n- F-0001 · execute · deps=无 · 建一个网页计算器 index.html\n- F-verify-goal · verify · deps=F-0001 · 请验收（任务目标终态验收）：建一个网页计算器 index.html 必须核对最终交付物是否真实完成用户目标；计划、方案、报告、样片、验证记录都不得替代最终产物。";
    assert_eq!(content, expected);
    assert_eq!(messages[0]["_pinned"], json!(true));
    assert_eq!(messages[0]["_dag"], json!(true));

    let (task2, deps2, verify2) = readme_frags();
    let frags2 = vec![
        DagFragment {
            fragment_id: "F-0001",
            domain: "execute",
            deps: &[],
            text: &task2,
        },
        DagFragment {
            fragment_id: "F-verify-goal",
            domain: "verify",
            deps: &deps2,
            text: &verify2,
        },
    ];
    assert_eq!(dag_hash_of(&frags2), "18655d502d9af4eb");
}

#[test]
fn dag_snapshot_dedupes_same_hash() {
    let (task, deps, verify) = calc_frags();
    let frags = vec![
        DagFragment {
            fragment_id: "F-0001",
            domain: "execute",
            deps: &[],
            text: &task,
        },
        DagFragment {
            fragment_id: "F-verify-goal",
            domain: "verify",
            deps: &deps,
            text: &verify,
        },
    ];
    let mut t1 = SessionTranscript::new();
    assert_eq!(t1.append_user_turn(&task), 1);
    let seq = t1
        .append_dag_snapshot(&frags, "r1", "2026-12-28T17:10:00Z", "")
        .expect("dag snapshot");
    assert_eq!(seq, 2);
    assert!(t1
        .append_dag_snapshot(&frags, "r1", "2026-12-28T17:11:00Z", "")
        .is_none());
    assert_eq!(t1.dag_hashes(), vec!["cf0bda99cb956fbd"]);
    let row = t1.dag_snapshots()[0];
    assert_eq!(row.revision, 1);
    assert_eq!(row.round_id, "r1");
}

#[test]
fn estimate_tokens_matches_python() {
    assert_eq!(estimate_tokens(""), 0);
    assert_eq!(estimate_tokens("建一个网页计算器 index.html"), 28);
    assert_eq!(estimate_tokens("写一个项目 README.md 文档"), 26);
}

#[test]
fn wrap_tool_result_and_compression() {
    assert_eq!(
        wrap_tool_result("[tool] write_artifact: written mock-result.md"),
        "<tool_result source=\"write_artifact\">\nwritten mock-result.md\n</tool_result>"
    );
    assert_eq!(
        wrap_tool_result("[tool] read_dependency: 执行成果：已完成"),
        "<tool_result source=\"read_dependency\">\n执行成果：已完成\n</tool_result>"
    );
    assert_eq!(
        wrap_tool_result("[tool:error] x: boom"),
        "<tool_result source=\"x\" status=\"tool:error\">\nboom\n</tool_result>"
    );
    assert_eq!(
        wrap_tool_result("plain line"),
        "<tool_result>\nplain line\n</tool_result>"
    );
    // ≤8192 原样
    let short = "<tool_result source=\"write_artifact\">\nwritten a.md\n</tool_result>";
    assert_eq!(compress_tool_result(short, 8192), short);
    // 超限头尾压缩
    let long = format!("<tool_result source=\"read_file\">\n{}\n</tool_result>", "x".repeat(10000));
    let out = compress_tool_result(&long, 8192);
    assert!(out.contains("字符已压缩"), "{out}");
    assert!(out.starts_with("<tool_result source=\"read_file\">\n"));
    assert!(out.ends_with("</tool_result>"));
}

#[test]
fn unit_summary_and_fields() {
    let artifacts = vec!["mock-result.md".to_string(), "mock-goal.html".to_string()];
    let input = UnitSummaryInput {
        unit_id: "F-0001",
        domain: "",
        status: "ok",
        artifacts: &[],
        deliverables: &artifacts,
        reply: "执行成果：已完成。产物：result.md",
        verdict_fail: false,
        failure_class: "",
        error: "",
        attempts: 0,
        reply_limit: 240,
    };
    let msg = render_unit_summary(&input);
    assert_eq!(
        msg["content"],
        json!("[单元 F-0001 · ] 状态：ok\n产物：mock-result.md、mock-goal.html\n结论：执行成果：已完成。产物：result.md")
    );
    assert_eq!(msg["role"], json!("assistant"));
    assert_eq!(msg["_unit_id"], json!("F-0001"));
    assert_eq!(msg["_domain"], json!(""));

    // attempts > 0 时渲染「尝试：n 次」行（镜像 render_unit_summary）
    let with_attempts = UnitSummaryInput {
        attempts: 2,
        ..input
    };
    let attempt_msg = render_unit_summary(&with_attempts);
    assert!(attempt_msg["content"].as_str().unwrap().contains("尝试：2 次"));

    let verify_input = UnitSummaryInput {
        unit_id: "F-verify-goal",
        domain: "",
        status: "ok",
        artifacts: &[],
        deliverables: &[],
        reply: "评审结论：通过。理由：产物满足验收标准",
        verdict_fail: false,
        failure_class: "",
        error: "",
        attempts: 0,
        reply_limit: 240,
    };
    assert_eq!(
        render_unit_summary(&verify_input)["content"],
        json!("[单元 F-verify-goal · ] 状态：ok\n结论：评审结论：通过。理由：产物满足验收标准")
    );
    assert_eq!(
        unit_summary_fields("[单元 F-0001 · ] 状态：ok"),
        ("ok".to_string(), "".to_string())
    );
    assert_eq!(
        unit_summary_fields("[单元 V · verify] 状态：failed"),
        ("failed".to_string(), "verify".to_string())
    );
}

#[test]
fn render_t1_view_labels_and_headers() {
    let messages = vec![
        json!({"role": "user", "content": "任务", "_pinned": true}),
        json!({"role": "user", "content": "模型文本", "_t1_kind": "assistant_text", "_unit_id": "U1"}),
        json!({"role": "user", "content": "<tool_result source=\"t\">\nx\n</tool_result>", "_t1_kind": "tool_result", "_unit_id": "U1"}),
        json!({"role": "assistant", "content": "[单元 U1 · verify] 状态：ok", "_unit_id": "U1", "_t1_kind": "unit_summary"}),
    ];
    let out = render_t1_view(&messages, "non_ok", true);
    // summary 被 raw 单元过滤；verify 域 header 先插入；raw 加标签
    assert_eq!(out.len(), 4);
    assert_eq!(out[0]["content"], json!("任务"));
    assert_eq!(out[1]["_t1_kind"], json!("unit_header"));
    assert_eq!(out[1]["content"], json!("[单元 U1 · verify] 状态：ok"));
    assert_eq!(out[2]["content"], json!("[上轮助手] 模型文本"));
    assert_eq!(out[3]["content"], json!("[工具结果] <tool_result source=\"t\">\nx\n</tool_result>"));

    let out_off = render_t1_view(&messages, "off", false);
    assert_eq!(out_off.len(), 3);
    assert_eq!(out_off[1]["content"], json!("模型文本"));
}

fn build_fixture_transcript(kind: &str) -> SessionTranscript {
    let (task, deps, verify) = if kind == "calc" {
        calc_frags()
    } else {
        readme_frags()
    };
    let frags = vec![
        DagFragment {
            fragment_id: "F-0001",
            domain: "execute",
            deps: &[],
            text: &task,
        },
        DagFragment {
            fragment_id: "F-verify-goal",
            domain: "verify",
            deps: &deps,
            text: &verify,
        },
    ];
    let mut t1 = SessionTranscript::new();
    t1.append_user_turn(&task);
    t1.append_dag_snapshot(&frags, "r1", "2026-12-28T17:10:00Z", "");
    let exec_tool_events: Vec<String> = if kind == "calc" {
        vec!["[tool] write_artifact: written mock-result.md".to_string(),
             "[tool] write_artifact: written mock-goal.html".to_string()]
    } else {
        vec!["[tool] write_artifact: written mock-result.md".to_string()]
    };
    let exec_tool_content = exec_tool_events
        .iter()
        .map(|l| wrap_tool_result(l))
        .collect::<Vec<_>>()
        .join("\n");
    let exec_summary = if kind == "calc" {
        "[单元 F-0001 · ] 状态：ok\n产物：mock-result.md、mock-goal.html\n结论：执行成果：已完成。产物：result.md"
    } else {
        "[单元 F-0001 · ] 状态：ok\n产物：mock-result.md\n结论：执行成果：已完成。产物：result.md"
    };
    let verify_tool = wrap_tool_result("[tool] read_dependency: 执行成果：已完成");
    let exec_lineage = json!({"kind": "assistant_text", "unit_id": "F-0001", "wave_id": "w0"});
    t1.append_message(json!({"role": "user", "content": "执行成果：已完成。产物：result.md"}), Some(exec_lineage));
    t1.append_message(
        json!({"role": "user", "content": exec_tool_content}),
        Some(json!({"kind": "tool_result", "unit_id": "F-0001", "wave_id": "w0"})),
    );
    t1.append_message(
        json!({"role": "assistant", "content": exec_summary, "_unit_id": "F-0001", "_domain": ""}),
        Some(json!({"kind": "unit_summary", "unit_id": "F-0001", "wave_id": "w0"})),
    );
    t1.append_message(
        json!({"role": "user", "content": "评审结论：通过。理由：产物满足验收标准"}),
        Some(json!({"kind": "assistant_text", "unit_id": "F-verify-goal", "wave_id": "w1"})),
    );
    t1.append_message(
        json!({"role": "user", "content": verify_tool}),
        Some(json!({"kind": "tool_result", "unit_id": "F-verify-goal", "wave_id": "w1"})),
    );
    t1.append_message(
        json!({"role": "assistant", "content": "[单元 F-verify-goal · ] 状态：ok\n结论：评审结论：通过。理由：产物满足验收标准", "_unit_id": "F-verify-goal", "_domain": ""}),
        Some(json!({"kind": "unit_summary", "unit_id": "F-verify-goal", "wave_id": "w1"})),
    );
    t1
}

#[test]
fn freeze_round_matches_python_hashes_and_tokens() {
    let mut t1 = build_fixture_transcript("calc");
    let frozen = t1
        .freeze_round("", "non_ok", true, 50000, 16384)
        .expect("frozen");
    assert_eq!(frozen.round_id, "r1");
    assert_eq!(frozen.hash, "5fb353149f9f5611");
    assert_eq!(frozen.tokens_before, 246);
    assert_eq!(frozen.tokens_after, 246);
    assert!(!frozen.compressed);
    assert_eq!((frozen.seq_start, frozen.seq_end), (1, 8));
    assert_eq!(t1.frozen_hashes(), vec!["5fb353149f9f5611"]);
    assert_eq!(t1.prefix_sha(), "04933bdce964d4ae");
    assert_eq!(t1.rows().len(), 9);

    let mut t2 = build_fixture_transcript("readme");
    let frozen2 = t2.freeze_round("", "non_ok", true, 50000, 16384).unwrap();
    assert_eq!(frozen2.hash, "b44284f8d3adf88f");
    assert_eq!(frozen2.tokens_before, 218);
    assert_eq!(t2.prefix_sha(), "3da2387098cc9381");

    // 空 transcript freeze → None
    let mut empty = SessionTranscript::new();
    assert!(empty.freeze_round("", "non_ok", true, 50000, 16384).is_none());
}

fn lineage(kind: &str, unit: &str, wave: &str) -> Option<serde_json::Value> {
    Some(json!({"kind": kind, "unit_id": unit, "attempt": 1, "wave_id": wave}))
}

#[test]
fn compress_messages_matches_python_reference() {
    let mut t1 = SessionTranscript::new();
    t1.append_user_turn("任务文本");
    t1.append_message(
        json!({"role": "user", "content": format!("执行成果：{}", "甲".repeat(30000))}),
        lineage("assistant_text", "U1", "w0"),
    );
    t1.append_message(
        json!({"role": "user", "content": format!("<tool_result source=\"t\">\n{}\n</tool_result>", "乙".repeat(30000))}),
        lineage("tool_result", "U1", "w0"),
    );
    t1.append_message(
        json!({"role": "assistant", "content": "[单元 U1 · ] 状态：ok\n产物：a.md、b.md\n结论：ok", "_unit_id": "U1", "_domain": ""}),
        lineage("unit_summary", "U1", "w0"),
    );
    t1.append_message(
        json!({"role": "user", "content": "结尾短消息"}),
        lineage("assistant_text", "U2", "w1"),
    );
    let frozen = t1.freeze_round("", "non_ok", true, 50000, 16384).unwrap();
    assert!(frozen.compressed);
    assert_eq!(frozen.tokens_before, 120101);
    assert_eq!(frozen.tokens_after, 103);
    assert_eq!(frozen.hash, "be79dd94627c5fd3");
    assert_eq!(frozen.seq_start, 1);
    assert_eq!(frozen.seq_end, 5);
    assert_eq!(t1.prefix_sha(), "0afe84e6d55eb456");
    let chunk = t1.frozen_chunks()[0];
    let msgs = chunk.messages.as_ref().unwrap();
    assert_eq!(msgs.len(), 3);
    assert_eq!(
        msgs[0]["content"],
        json!("[会话检查点]\n[折叠摘要] 已折叠 4 条消息\n用户意图：任务文本")
    );
    assert_eq!(msgs[0]["_checkpoint"], json!(true));
    assert_eq!(msgs[1]["content"], json!("任务文本"));
    assert_eq!(msgs[1]["_pinned"], json!(true));
    assert_eq!(msgs[2]["content"], json!("[上轮助手] 结尾短消息"));
    assert_eq!(msgs[2]["_t1_kind"], json!("assistant_text"));
    assert_eq!(msgs[2]["_unit_id"], json!("U2"));
}

#[test]
fn summarize_folded_units_and_artifacts() {
    let messages = vec![
        json!({"role": "user", "content": "任务  文本\n换行"}),
        json!({"role": "assistant", "content": "[单元 V1 · verify] 状态：failed", "_unit_id": "V1", "_t1_kind": "unit_header"}),
        json!({"role": "assistant", "content": "[单元 W1 · ] 状态：ok\n产物：a.md、b.md\n产物：b.md、c.md", "_unit_id": "W1"}),
        json!({"role": "user", "content": "[上轮助手] 不算意图", "_t1_kind": "assistant_text", "_unit_id": "V1"}),
        json!({"role": "user", "content": "DAG 行", "_dag": true, "_pinned": true}),
    ];
    let summary = summarize_folded(&messages, 1200);
    assert_eq!(
        summary,
        "[折叠摘要] 已折叠 5 条消息\n用户意图：任务 文本 换行\n单元：V1:failed；W1:ok\n产物：a.md、b.md、c.md"
    );
}

#[test]
fn compact_frozen_chunks_matches_python_reference() {
    let mut t1 = SessionTranscript::new();
    t1.append_user_turn("任务文本");
    t1.append_message(
        json!({"role": "user", "content": format!("执行成果：{}", "甲".repeat(30000))}),
        lineage("assistant_text", "U1", "w0"),
    );
    t1.append_message(
        json!({"role": "user", "content": format!("<tool_result source=\"t\">\n{}\n</tool_result>", "乙".repeat(30000))}),
        lineage("tool_result", "U1", "w0"),
    );
    t1.append_message(
        json!({"role": "assistant", "content": "[单元 U1 · ] 状态：ok\n产物：a.md、b.md\n结论：ok", "_unit_id": "U1", "_domain": ""}),
        lineage("unit_summary", "U1", "w0"),
    );
    t1.append_message(
        json!({"role": "user", "content": "结尾短消息"}),
        lineage("assistant_text", "U2", "w1"),
    );
    t1.freeze_round("", "non_ok", true, 50000, 16384).unwrap();
    t1.append_message(
        json!({"role": "user", "content": "当前轮末尾"}),
        lineage("assistant_text", "U3", "w2"),
    );
    assert_eq!(t1.frozen_boundary_seq(), 5);
    let current = t1.current_messages(true, None);
    assert_eq!(current.len(), 1);
    assert_eq!(current[0]["content"], json!("当前轮末尾"));
    assert_eq!(current[0]["_t1_kind"], json!("assistant_text"));
    assert_eq!(current[0]["_unit_id"], json!("U3"));

    // force=false 且 tokens_before <= max_tokens → None
    assert!(t1.compact_frozen_chunks(16384, false, 100000, true).is_none());

    let comp = t1.compact_frozen_chunks(16384, true, 0, true).unwrap();
    assert_eq!(comp.seq, 8);
    assert_eq!(comp.through_seq, 6);
    assert_eq!(comp.through_message_seq, 7);
    assert_eq!(comp.tokens_before, 121);
    assert_eq!(comp.tokens_after, 121);
    assert_eq!(comp.hash, "9a88a515c6a8e474");
    assert_eq!(comp.folded_messages, 4);
    assert_eq!(t1.prefix_sha(), "24eb74f430792a2d");
    assert_eq!(t1.frozen_boundary_seq(), 7);
    assert!(t1.current_messages(true, None).is_empty());
    let sp = t1.stable_prefix();
    assert_eq!(sp.len(), 4);
    assert_eq!(sp[0]["_checkpoint"], json!(true));
    assert_eq!(sp[1]["content"], json!("任务文本"));
    assert_eq!(sp[2]["content"], json!("[上轮助手] 结尾短消息"));
    assert_eq!(sp[3]["content"], json!("当前轮末尾"));
    let fp = t1.frozen_prefix();
    assert_eq!(fp.len(), 4);
    // 再做一次 compaction（无新消息）仍可强制折叠（force=true）
    let comp2 = t1.compact_frozen_chunks(16384, true, 0, false).unwrap();
    assert_eq!(comp2.folded_messages, 4);
    assert_eq!(comp2.tokens_after, 121);
}

fn tmp_dir(tag: &str) -> PathBuf {
    static SEQ: AtomicUsize = AtomicUsize::new(0);
    let dir = std::env::temp_dir().join(format!(
        "wuxing-t1-test-{}-{}-{}",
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
fn transcript_jsonl_roundtrip_and_seq() {
    let dir = tmp_dir("jsonl");
    let _c = Cleanup(dir.clone());
    let path = dir
        .join(".wuxing")
        .join("transcripts")
        .join("t1")
        .join("sess.jsonl");
    let mut t1 = SessionTranscript::with_path(path.clone(), "sess-a");
    assert_eq!(t1.append_user_turn("任务文本"), 1);
    t1.append_message(
        json!({"role": "user", "content": "执行成果：ok"}),
        lineage("assistant_text", "U1", "w0"),
    );
    let frozen = t1.freeze_round("", "non_ok", true, 50000, 16384).unwrap();
    assert!(path.is_file());
    let lines: Vec<String> = std::fs::read_to_string(&path)
        .unwrap()
        .lines()
        .map(|s| s.to_string())
        .collect();
    assert_eq!(lines.len(), 3);
    let v0: serde_json::Value = serde_json::from_str(&lines[0]).unwrap();
    assert_eq!(v0["kind"], json!("message"));
    assert_eq!(v0["session_id"], json!("sess-a"));
    assert_eq!(v0["seq"], json!(1));
    assert_eq!(v0["schema_version"], json!(2));

    let reloaded = SessionTranscript::with_path(path.clone(), "sess-a");
    assert_eq!(reloaded.rows().len(), 3);
    assert_eq!(reloaded.last_seq(), 3);
    assert_eq!(reloaded.frozen_hashes(), vec![frozen.hash.clone()]);
    assert_eq!(reloaded.prefix_sha(), t1.prefix_sha());
    assert_eq!(reloaded.session_id(), "sess-a");
    assert_eq!(reloaded.path(), Some(path.as_path()));

    let other = SessionTranscript::with_path(path.clone(), "sess-b");
    assert_eq!(other.rows().len(), 0);

    // 損坏行跳过；续号从已有最大 seq + 1
    {
        use std::io::Write;
        let mut f = std::fs::OpenOptions::new().append(true).open(&path).unwrap();
        writeln!(f, "not-json").unwrap();
    }
    let mut t2 = SessionTranscript::with_path(path.clone(), "sess-a");
    assert_eq!(
        t2.append_message(json!({"role": "user", "content": "后续"}), None),
        4
    );
    let t3 = SessionTranscript::with_path(path.clone(), "sess-a");
    assert_eq!(t3.rows().len(), 4);
    assert_eq!(t3.last_seq(), 4);
}

#[test]
fn session_transcript_id_stable_and_mode_sensitive() {
    let a = session_transcript_id("C:/nonexistent-dir/replay.jsonl", "");
    let b = session_transcript_id("C:/nonexistent-dir/replay.jsonl", "");
    assert_eq!(a, b);
    assert_eq!(a.len(), 16);
    assert!(a.chars().all(|c| c.is_ascii_hexdigit()));
    assert_ne!(a, session_transcript_id("C:/nonexistent-dir/replay.jsonl", "mode"));

    let dir = tmp_dir("sid");
    let _c = Cleanup(dir.clone());
    let f = dir.join("conversation-replay.jsonl");
    std::fs::write(&f, "{}").unwrap();
    let id1 = session_transcript_id(&f.to_string_lossy(), "");
    let id2 = session_transcript_id(&f.to_string_lossy(), "");
    assert_eq!(id1, id2);
    assert_eq!(id1.len(), 16);
}
