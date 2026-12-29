//! Phase 3 切片 3：ContextManifest 纯函数（Python 实测向量逐字对齐）。
use wuxing_runner::context_manifest::{
    build_manifest, hash_text, render_manifest_message, ContextManifest,
};

#[test]
fn hash_text_known_vector() {
    assert_eq!(hash_text("abc"), "ba7816bf8f01");
    assert_eq!(hash_text("").len(), 12);
    assert_ne!(hash_text("abc"), hash_text("abd"));
}

#[test]
fn render_matches_python_full_layers() {
    let m = build_manifest(
        "t1",
        "execute",
        &[
            ("system".to_string(), 1912),
            ("header".to_string(), 100),
            ("t1".to_string(), 234),
            ("prompt".to_string(), 117),
            ("skills".to_string(), 4031),
        ],
        &[],
        "c364f1dbcc2b",
        &[
            "transcript_read".to_string(),
            "transcript_search".to_string(),
            "request_context".to_string(),
        ],
    );
    assert_eq!(m.total_tokens, 6394);
    assert_eq!(
        render_manifest_message(&m),
        "[上下文清单]\n任务：t1 · profile：execute\n看到：system 1912 · header 100 · t1 234 · prompt 117 · skills 4031（合计约 6394 tokens）\n省略：无\n取回：transcript_read · transcript_search · request_context\n说明：省略的内容仍在 transcript；需要时用取回工具读取，不要猜测。"
    );
}

#[test]
fn render_matches_python_omitted_and_disabled_retrieval() {
    let m = build_manifest(
        "t1",
        "verify",
        &[("system".to_string(), 10), ("t1".to_string(), 5)],
        &["t1_older".to_string()],
        "abc",
        &[],
    );
    assert_eq!(m.total_tokens, 15);
    assert_eq!(
        m.render(),
        "[上下文清单]\n任务：t1 · profile：verify\n看到：system 10 · t1 5（合计约 15 tokens）\n省略：t1_older\n取回：（transcript 未启用）\n说明：省略的内容仍在 transcript；需要时用取回工具读取，不要猜测。"
    );
    // 多个 omitted 用「、」连接；layer 顺序保留
    let m2 = build_manifest(
        "tid",
        "execute",
        &[("prompt".to_string(), 2), ("system".to_string(), 1)],
        &["a".to_string(), "b".to_string()],
        "",
        &["transcript_read".to_string()],
    );
    assert_eq!(m2.total_tokens, 3);
    assert_eq!(
        m2.render(),
        "[上下文清单]\n任务：tid · profile：execute\n看到：prompt 2 · system 1（合计约 3 tokens）\n省略：a、b\n取回：transcript_read\n说明：省略的内容仍在 transcript；需要时用取回工具读取，不要猜测。"
    );
    assert_eq!(m2.prefix_fp, "");
    let _: ContextManifest = m2;
}
