//! T1 会话 transcript（镜像 `wuxing/session_transcript.py` 切片 1 子集）。
//!
//! 范围（Phase 3 切片 1，见 ADR §20）：append-only 行模型（`message` / `dag_snapshot` /
//! `frozen_chunk`）+ `render_t1_view` / `render_dag_messages` / `render_unit_summary` /
//! `estimate_tokens` / `wrap_tool_result`；`freeze_round` 产出与 Python 逐字节同哈希的
//! `frozen_chunk.hash`；`stable_prefix` 排除 `_dag` 后计算 `t1_prefix_sha`。
//!
//! 边界：50k 当前轮压缩 / T2 全局压缩 / checkpoint / projection / FSC / JSONL 落盘
//! 留 Phase 3 后续切片。
use std::collections::{BTreeMap, BTreeSet};
use std::fs::OpenOptions;
use std::io::Write;
use std::path::{Path, PathBuf};

use serde_json::{json, Map, Value};
use wuxing_llm::sha256::sha256_hex;

use crate::pyjson;

pub const SCHEMA_VERSION: i64 = 2;
pub const UNIT_SUMMARY_MAX_CHARS: usize = 240;
pub const HEAD_KEEP: usize = 2000;
pub const TAIL_KEEP: usize = 2000;
pub const TOOL_RESULT_MAX_CHARS: usize = 8192;

/// DAG 快照输入（碎片投影；`task.rs` 的 `FragmentSpec` 映射而来）。
pub struct DagFragment<'a> {
    pub fragment_id: &'a str,
    pub domain: &'a str,
    pub deps: &'a [String],
    pub text: &'a str,
}

/// T1 transcript 行。
#[derive(Clone, Debug)]
pub struct T1Row {
    pub seq: u64,
    pub kind: String,
    pub message: Option<Value>,
    pub lineage: Option<Value>,
    pub messages: Option<Vec<Value>>,
    pub dag_hash: String,
    pub hash: String,
    pub round_id: String,
    pub revision: u64,
    pub seq_start: u64,
    pub seq_end: u64,
    pub compressed: bool,
    pub tokens_before: i64,
    pub tokens_after: i64,
    pub chars: usize,
    /// `frozen_compaction`：已覆盖到的行 seq。
    pub through_seq: u64,
    /// `frozen_compaction`：已覆盖到的 message seq。
    pub through_message_seq: u64,
}

/// `freeze_round` 返回摘要（镜像 Python dict 子集）。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FrozenChunk {
    pub seq: u64,
    pub round_id: String,
    pub hash: String,
    pub seq_start: u64,
    pub seq_end: u64,
    pub compressed: bool,
    pub tokens_before: i64,
    pub tokens_after: i64,
}

/// `frozen_compaction` 返回摘要（镜像 Python dict 子集）。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CompactionResult {
    pub seq: u64,
    pub through_seq: u64,
    pub through_message_seq: u64,
    pub tokens_before: i64,
    pub tokens_after: i64,
    pub hash: String,
    pub folded_messages: usize,
}

/// 单元收口摘要输入（`render_unit_summary` 子集）。
pub struct UnitSummaryInput<'a> {
    pub unit_id: &'a str,
    pub domain: &'a str,
    pub status: &'a str,
    pub artifacts: &'a [String],
    pub deliverables: &'a [String],
    pub reply: &'a str,
    pub verdict_fail: bool,
    pub failure_class: &'a str,
    pub error: &'a str,
    pub attempts: u64,
    pub reply_limit: usize,
}

fn get_str<'a>(v: &'a Value, key: &str) -> &'a str {
    v.get(key).and_then(Value::as_str).unwrap_or("")
}

fn is_truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().map(|f| f != 0.0).unwrap_or(false),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

/// Python `" ".join(s.split())` 近似（Unicode 空白折叠为单空格）。
pub fn normalize_ws(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// 取前 `max` 个 Unicode 字符。
pub fn truncate_chars(s: &str, max: usize) -> String {
    s.chars().take(max).collect()
}

fn is_cjk(c: char) -> bool {
    let o = c as u32;
    (0x3400..=0x4DBF).contains(&o)
        || (0x4E00..=0x9FFF).contains(&o)
        || (0xF900..=0xFAFF).contains(&o)
        || (0x3000..=0x303F).contains(&o)
        || (0xFF00..=0xFFEF).contains(&o)
}

/// 镜像 `wuxing/context_preview.py::estimate_tokens`（CJK×2 / 其他÷3，ceil + 8；空=0）。
pub fn estimate_tokens(text: &str) -> i64 {
    if text.is_empty() {
        return 0;
    }
    let chars: Vec<char> = text.chars().collect();
    let cjk = chars.iter().filter(|c| is_cjk(**c)).count() as f64;
    let len = chars.len() as f64;
    let raw = cjk * 2.0 + (len - cjk) / 3.0;
    raw.ceil() as i64 + 8
}

/// 镜像 `runner_support._wrap_tool_result`：`[tool] name: content` → 边界信封。
pub fn wrap_tool_result(line: &str) -> String {
    match parse_tool_line(line) {
        Some((kind, name, content)) => {
            let mut attrs = format!("source=\"{name}\"");
            if kind != "tool" {
                attrs.push_str(&format!(" status=\"{kind}\""));
            }
            format!("<tool_result {attrs}>\n{content}\n</tool_result>")
        }
        None => format!("<tool_result>\n{line}\n</tool_result>"),
    }
}

fn parse_tool_line(line: &str) -> Option<(String, String, String)> {
    let rest = line.strip_prefix('[')?;
    let (kind, after) = rest.split_once(']')?;
    if !matches!(kind, "tool" | "tool:error" | "guard" | "warn") {
        return None;
    }
    let after = after.trim_start();
    let name_end = after
        .char_indices()
        .find(|(_, c)| c.is_whitespace() || *c == ':')
        .map(|(i, _)| i)
        .unwrap_or(after.len());
    if name_end == 0 {
        return None;
    }
    let name = &after[..name_end];
    let mut tail = &after[name_end..];
    if let Some(r) = tail.strip_prefix(':') {
        tail = r;
    }
    let content = tail.trim_start();
    Some((kind.to_string(), name.to_string(), content.to_string()))
}

/// 镜像 `wuxing/context.py::_compress_single`（G6 落盘路径省略——切片 1 不落盘）。
pub fn compress_tool_result(content: &str, max_chars: usize) -> String {
    let candidate = ["[tool]", "[tool:error]", "[warn]", "[guard]", "<tool_result"]
        .iter()
        .any(|p| content.starts_with(p));
    let chars: Vec<char> = content.chars().collect();
    let size = chars.len();
    if !candidate || size <= max_chars {
        return content.to_string();
    }
    let mut head = HEAD_KEEP;
    let mut tail = TAIL_KEEP;
    for (limit, h, t) in [(64_000usize, 1500usize, 1500usize), (256_000, 800, 800)] {
        if size > limit {
            head = h;
            tail = t;
        }
    }
    let mut mid_note = format!("\n[中间 {} 字符已压缩]\n", size.saturating_sub(head + tail));
    let note_len = mid_note.chars().count();
    if head + tail + note_len > max_chars {
        let avail = max_chars.saturating_sub(note_len + 8).max(2);
        head = (avail / 2).max(1);
        tail = avail.saturating_sub(head);
        mid_note = format!("\n[中间 {} 字符已压缩]\n", size.saturating_sub(head + tail));
    }
    let head_s: String = chars[..head.min(size)].iter().collect();
    let tail_s: String = if tail == 0 {
        String::new()
    } else {
        chars[size - tail.min(size)..].iter().collect()
    };
    format!("{head_s}{mid_note}{tail_s}")
}

/// 镜像 `render_dag_messages`：DAG 编排快照 → 稳定前缀消息（pinned + `_dag`）。
pub fn render_dag_messages(
    frags: &[DagFragment],
    round_id: &str,
    settled_at: &str,
    revision: u64,
    goal_limit: usize,
) -> Vec<Value> {
    let header = format!(
        "[DAG 编排 {} · 第{}版 · {}]",
        if round_id.is_empty() { "r?" } else { round_id },
        revision.max(1),
        if settled_at.is_empty() { "-" } else { settled_at }
    );
    let mut lines = vec![header];
    for f in frags {
        if f.fragment_id.is_empty() {
            continue;
        }
        let deps: Vec<&str> = f.deps.iter().map(|s| s.as_str()).filter(|s| !s.is_empty()).collect();
        let text = truncate_chars(&normalize_ws(f.text), goal_limit);
        let mut line = format!(
            "- {} · {} · deps={}",
            f.fragment_id,
            f.domain,
            if deps.is_empty() {
                "无".to_string()
            } else {
                deps.join("、")
            }
        );
        if !text.is_empty() {
            line.push_str(&format!(" · {text}"));
        }
        lines.push(line);
    }
    if lines.len() <= 1 {
        return Vec::new();
    }
    vec![json!({
        "role": "user",
        "content": lines.join("\n"),
        "_pinned": true,
        "_dag": true
    })]
}

/// DAG 稳定哈希（`dag_hash`）：frags payload 的 Python json dumps → sha256[:16]。
pub fn dag_hash_of(frags: &[DagFragment]) -> String {
    let payload: Vec<Value> = frags
        .iter()
        .map(|f| {
            json!({
                "fragment_id": f.fragment_id,
                "domain": f.domain,
                "deps": f.deps,
                "text": truncate_chars(&normalize_ws(f.text), 80),
            })
        })
        .collect();
    let text = pyjson::dumps(&Value::Array(payload));
    sha256_hex(text.as_bytes())[..16].to_string()
}

/// 镜像 `render_unit_summary`（切片 1 子集；next-step 行省略——ok 单元不触发）。
pub fn render_unit_summary(input: &UnitSummaryInput) -> Value {
    let mut lines: Vec<String> = vec![format!(
        "[单元 {} · {}] 状态：{}",
        input.unit_id, input.domain, input.status
    )];
    let mut paths: Vec<String> = Vec::new();
    for p in input.artifacts.iter().chain(input.deliverables.iter()) {
        if !p.is_empty() && !paths.contains(p) {
            paths.push(p.clone());
        }
    }
    if !paths.is_empty() {
        lines.push(format!("产物：{}", paths.join("、")));
    }
    if input.verdict_fail {
        lines.push("验收：不通过".to_string());
    }
    if !input.failure_class.is_empty() {
        lines.push(format!("失败分类：{}", input.failure_class));
    }
    if !input.error.is_empty() {
        lines.push(format!("错误：{}", truncate_chars(input.error, 200)));
    }
    if input.attempts > 0 {
        lines.push(format!("尝试：{} 次", input.attempts));
    }
    let text = normalize_ws(input.reply);
    if !text.is_empty() {
        lines.push(format!("结论：{}", truncate_chars(&text, input.reply_limit)));
    }
    json!({
        "role": "assistant",
        "content": lines.join("\n"),
        "_unit_id": input.unit_id,
        "_domain": input.domain
    })
}

/// 镜像 `_summarize_folded`：机械折叠摘要（无 LLM）：用户意图 + 单元状态/产物。
pub fn summarize_folded(messages: &[Value], limit: usize) -> String {
    let mut intents: Vec<String> = Vec::new();
    let mut units: Vec<String> = Vec::new();
    let mut artifacts: Vec<String> = Vec::new();
    for m in messages {
        if !m.is_object() {
            continue;
        }
        let content = get_str(m, "content");
        let kind = get_str(m, "_t1_kind");
        if kind == "assistant_text" || kind == "tool_result" {
            continue;
        }
        if is_truthy(m.get("_dag")) {
            continue;
        }
        if get_str(m, "role") == "user" && !is_truthy(m.get("_checkpoint")) {
            let text = normalize_ws(content);
            if !text.is_empty() && !intents.contains(&text) {
                intents.push(truncate_chars(&text, 160));
            }
            continue;
        }
        let unit_id = get_str(m, "_unit_id");
        if get_str(m, "role") != "assistant" || unit_id.is_empty() {
            continue;
        }
        let mut status = String::new();
        for raw_line in content.lines() {
            let line = raw_line.trim();
            if line.starts_with("[单元 ") && line.contains("状态：") {
                if let Some((_, tail)) = line.split_once("状态：") {
                    status = tail.to_string();
                }
            } else if let Some(rest) = line.strip_prefix("产物：") {
                for path in rest.split('、') {
                    let path = path.trim();
                    if !path.is_empty() && !artifacts.iter().any(|a| a == path) {
                        artifacts.push(path.to_string());
                    }
                }
            }
        }
        let st = if status.is_empty() { "ok" } else { status.as_str() };
        units.push(format!("{unit_id}:{st}"));
    }
    let tail_n = |items: &[String], n: usize| -> Vec<String> {
        if items.len() > n {
            items[items.len() - n..].to_vec()
        } else {
            items.to_vec()
        }
    };
    let mut lines: Vec<String> = vec![format!("[折叠摘要] 已折叠 {} 条消息", messages.len())];
    if !intents.is_empty() {
        lines.push(format!("用户意图：{}", tail_n(&intents, 3).join("；")));
    }
    if !units.is_empty() {
        lines.push(format!("单元：{}", tail_n(&units, 8).join("；")));
    }
    if !artifacts.is_empty() {
        lines.push(format!("产物：{}", tail_n(&artifacts, 8).join("、")));
    }
    truncate_chars(&lines.join("\n"), limit)
}

/// 镜像 `_compress_messages`：checkpoint 边界折叠（机械摘要 + pinned + 最近 keep）。
pub fn compress_messages(messages: &[Value], keep_tokens: i64) -> (Vec<Value>, i64) {
    let msgs: Vec<&Value> = messages.iter().filter(|m| m.is_object()).collect();
    let owned: Vec<Value> = msgs.iter().map(|m| (*m).clone()).collect();
    let summary = summarize_folded(&owned, 1200);
    let head = json!({
        "role": "user",
        "content": format!("[会话检查点]\n{summary}"),
        "_checkpoint": true
    });
    let pinned: Vec<Value> = msgs
        .iter()
        .filter(|m| is_truthy(m.get("_pinned")) || is_truthy(m.get("_pinned_ledger")))
        .map(|m| (*m).clone())
        .collect();
    let rest: Vec<&Value> = msgs
        .iter()
        .filter(|m| {
            !(is_truthy(m.get("_pinned")) || is_truthy(m.get("_pinned_ledger")))
                && !is_truthy(m.get("_checkpoint"))
        })
        .copied()
        .collect();
    let keep = keep_tokens.max(0);
    let mut kept: Vec<Value> = Vec::new();
    let mut total = 0i64;
    for m in rest.iter().rev() {
        let size = estimate_tokens(get_str(m, "content"));
        if total + size > keep {
            break;
        }
        kept.push((*m).clone());
        total += size;
    }
    kept.reverse();
    let mut out: Vec<Value> = Vec::with_capacity(1 + pinned.len() + kept.len());
    out.push(head);
    out.extend(pinned);
    out.extend(kept);
    (out, total)
}

/// 镜像 `_unit_summary_fields`：从 summary 首行提取 (status, domain)。
pub fn unit_summary_fields(line: &str) -> (String, String) {
    let status = if let Some(idx) = line.find("状态：") {
        let tail = line[idx + "状态：".len()..].trim();
        tail.split_whitespace().next().unwrap_or("").to_string()
    } else {
        String::new()
    };
    let domain = if line.starts_with("[单元 ") {
        if let Some(idx) = line.find(" · ") {
            let rest = &line[idx + " · ".len()..];
            rest.split(']').next().unwrap_or("").trim().to_string()
        } else {
            String::new()
        }
    } else {
        String::new()
    };
    (status, domain)
}

fn with_content(m: &Value, content: &str) -> Value {
    let mut obj = m.as_object().cloned().unwrap_or_default();
    obj.insert("content".to_string(), Value::String(content.to_string()));
    Value::Object(obj)
}

/// 镜像 `render_t1_view`：raw 轻量标签 + raw 单元 header（non_ok 仅失败/verify）。
pub fn render_t1_view(messages: &[Value], unit_header_policy: &str, raw_labels: bool) -> Vec<Value> {
    let policy = if unit_header_policy.is_empty() {
        "non_ok"
    } else {
        unit_header_policy
    };
    let mut summaries: BTreeMap<String, String> = BTreeMap::new();
    let mut raw_units: BTreeSet<String> = BTreeSet::new();
    for m in messages {
        let kind = get_str(m, "_t1_kind");
        let unit_id = get_str(m, "_unit_id");
        if unit_id.is_empty() {
            continue;
        }
        if kind == "unit_summary" {
            summaries.insert(unit_id.to_string(), get_str(m, "content").to_string());
        } else if kind == "assistant_text" || kind == "tool_result" {
            raw_units.insert(unit_id.to_string());
        }
    }
    let mut headers: BTreeMap<String, String> = BTreeMap::new();
    if policy != "off" {
        for unit_id in &raw_units {
            let summary = summaries.get(unit_id).cloned().unwrap_or_default();
            let first = summary.lines().next().unwrap_or("");
            if first.is_empty() {
                continue;
            }
            let (status, domain) = unit_summary_fields(first);
            if policy == "all" || status != "ok" || domain == "verify" {
                headers.insert(unit_id.clone(), first.to_string());
            }
        }
    }
    let mut out: Vec<Value> = Vec::new();
    let mut emitted: BTreeSet<String> = BTreeSet::new();
    for m in messages {
        let kind = get_str(m, "_t1_kind").to_string();
        let unit_id = get_str(m, "_unit_id").to_string();
        if kind == "unit_summary" {
            if raw_units.contains(&unit_id) {
                continue;
            }
            out.push(m.clone());
            continue;
        }
        if (kind == "assistant_text" || kind == "tool_result")
            && !unit_id.is_empty()
            && headers.contains_key(&unit_id)
            && !emitted.contains(&unit_id)
        {
            out.push(json!({
                "role": "assistant",
                "content": headers[&unit_id],
                "_unit_id": unit_id,
                "_t1_kind": "unit_header"
            }));
            emitted.insert(unit_id.clone());
        }
        if raw_labels && kind == "assistant_text" {
            out.push(with_content(m, &format!("[上轮助手] {}", get_str(m, "content"))));
        } else if raw_labels && kind == "tool_result" {
            out.push(with_content(m, &format!("[工具结果] {}", get_str(m, "content"))));
        } else {
            out.push(m.clone());
        }
    }
    out
}

fn lineage_kind_unit(row: &T1Row) -> (String, String) {
    let lineage = row.lineage.as_ref();
    let kind = lineage
        .and_then(|l| l.get("kind"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let unit_id = lineage
        .and_then(|l| l.get("unit_id"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    (kind, unit_id)
}

/// 镜像 `_rows_to_messages`：message 行 → 投影消息（含 `_t1_kind`/`_unit_id`）。
pub fn rows_to_messages(rows: &[&T1Row], include_summaries: bool) -> Vec<Value> {
    let mut raw_units: BTreeSet<String> = BTreeSet::new();
    if !include_summaries {
        for row in rows {
            if row.kind != "message" {
                continue;
            }
            let (kind, unit_id) = lineage_kind_unit(row);
            if (kind == "assistant_text" || kind == "tool_result") && !unit_id.is_empty() {
                raw_units.insert(unit_id);
            }
        }
    }
    let mut out: Vec<Value> = Vec::new();
    for row in rows {
        if row.kind != "message" {
            continue;
        }
        let Some(message) = &row.message else { continue };
        if !message.is_object() {
            continue;
        }
        let (kind, unit_id) = lineage_kind_unit(row);
        if kind == "unit_summary"
            && !include_summaries
            && !unit_id.is_empty()
            && raw_units.contains(&unit_id)
        {
            continue;
        }
        let mut projected = message.as_object().cloned().unwrap_or_default();
        if !kind.is_empty() && !projected.contains_key("_t1_kind") {
            projected.insert("_t1_kind".to_string(), Value::String(kind));
        }
        if !unit_id.is_empty() && !projected.contains_key("_unit_id") {
            projected.insert("_unit_id".to_string(), Value::String(unit_id));
        }
        out.push(Value::Object(projected));
    }
    out
}

/// T1 会话 transcript（append-only 行模型；可选 JSONL 落盘）。
#[derive(Clone, Debug, Default)]
pub struct SessionTranscript {
    rows: Vec<T1Row>,
    path: Option<PathBuf>,
    session_id: String,
}

impl SessionTranscript {
    pub fn new() -> Self {
        Self::default()
    }

    /// 带 JSONL 落盘的 transcript：读现有行（按 session_id 过滤/损坏行跳过）并续写。
    pub fn with_path(path: PathBuf, session_id: &str) -> Self {
        let mut t = Self {
            rows: Vec::new(),
            path: Some(path),
            session_id: session_id.to_string(),
        };
        t.load();
        t
    }

    pub fn session_id(&self) -> &str {
        &self.session_id
    }

    pub fn path(&self) -> Option<&Path> {
        self.path.as_deref()
    }

    fn load(&mut self) {
        let Some(path) = &self.path else { return };
        let Ok(text) = std::fs::read_to_string(path) else {
            return;
        };
        for line in text.lines() {
            let line = line.trim();
            if line.is_empty() {
                continue;
            }
            let Ok(v) = serde_json::from_str::<Value>(line) else {
                continue;
            };
            let sid = v.get("session_id").and_then(Value::as_str).unwrap_or("");
            if sid != self.session_id {
                continue;
            }
            if let Some(row) = row_from_json(&v) {
                self.rows.push(row);
            }
        }
    }

    fn persist(&self, row: &T1Row) {
        let Some(path) = &self.path else { return };
        if let Some(parent) = path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let mut v = row_to_json(row);
        if let Some(obj) = v.as_object_mut() {
            obj.insert("session_id".to_string(), json!(self.session_id));
        }
        if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(path) {
            let _ = writeln!(f, "{}", serde_json::to_string(&v).unwrap_or_default());
        }
    }

    pub fn rows(&self) -> &[T1Row] {
        &self.rows
    }

    pub fn last_seq(&self) -> u64 {
        self.rows.iter().map(|r| r.seq).max().unwrap_or(0)
    }

    fn next_seq(&self) -> u64 {
        self.last_seq() + 1
    }

    fn blank_row(seq: u64, kind: &str) -> T1Row {
        T1Row {
            seq,
            kind: kind.to_string(),
            message: None,
            lineage: None,
            messages: None,
            dag_hash: String::new(),
            hash: String::new(),
            round_id: String::new(),
            revision: 0,
            seq_start: 0,
            seq_end: 0,
            compressed: false,
            tokens_before: 0,
            tokens_after: 0,
            chars: 0,
            through_seq: 0,
            through_message_seq: 0,
        }
    }

    /// 追加 message 行（`lineage` 为 None 时存 null）。
    pub fn append_message(&mut self, message: Value, lineage: Option<Value>) -> u64 {
        let seq = self.next_seq();
        let mut row = Self::blank_row(seq, "message");
        row.message = Some(message);
        row.lineage = lineage;
        self.persist(&row);
        self.rows.push(row);
        seq
    }

    /// 追加用户轮次（首条消息标 `_pinned`）。
    pub fn append_user_turn(&mut self, text: &str) -> u64 {
        let mut message = json!({"role": "user", "content": text});
        let has_message = self.rows.iter().any(|r| r.kind == "message");
        if !has_message {
            if let Some(obj) = message.as_object_mut() {
                obj.insert("_pinned".to_string(), Value::Bool(true));
            }
        }
        self.append_message(message, None)
    }

    fn last_dag_hash(&self) -> String {
        self.rows
            .iter()
            .rev()
            .find(|r| r.kind == "dag_snapshot")
            .map(|r| r.dag_hash.clone())
            .unwrap_or_default()
    }

    /// 追加 DAG 编排快照（同 hash 去重；无碎片 → None）。
    pub fn append_dag_snapshot(
        &mut self,
        frags: &[DagFragment],
        round_id: &str,
        settled_at: &str,
        task_id: &str,
    ) -> Option<u64> {
        let revision = self.dag_snapshots().len() as u64 + 1;
        let messages = render_dag_messages(frags, round_id, settled_at, revision, 80);
        if messages.is_empty() {
            return None;
        }
        let dag_hash = dag_hash_of(frags);
        if dag_hash == self.last_dag_hash() {
            return None;
        }
        let chars = get_str(&messages[0], "content").chars().count();
        let seq = self.next_seq();
        let mut row = Self::blank_row(seq, "dag_snapshot");
        row.messages = Some(messages);
        row.dag_hash = dag_hash;
        row.round_id = round_id.to_string();
        row.revision = revision;
        row.chars = chars;
        row.hash = String::new();
        let _ = task_id; // 行字段（审计字段不写入 Rust JSONL 子集）
        self.persist(&row);
        self.rows.push(row);
        Some(seq)
    }

    /// 追加单元收口摘要行（`kind = unit_summary`）。
    pub fn append_unit_summary(&mut self, lineage: Value, input: &UnitSummaryInput) -> u64 {
        let message = render_unit_summary(input);
        self.append_message(message, Some(lineage))
    }

    pub fn dag_snapshots(&self) -> Vec<&T1Row> {
        self.rows.iter().filter(|r| r.kind == "dag_snapshot").collect()
    }

    pub fn frozen_chunks(&self) -> Vec<&T1Row> {
        self.rows.iter().filter(|r| r.kind == "frozen_chunk").collect()
    }

    pub fn dag_hashes(&self) -> Vec<String> {
        self.dag_snapshots().iter().map(|r| r.dag_hash.clone()).collect()
    }

    pub fn frozen_hashes(&self) -> Vec<String> {
        self.frozen_chunks().iter().map(|r| r.hash.clone()).collect()
    }

    /// 已冻结/已压缩覆盖的最后 message seq（frozen_chunk.seq_end 与 compaction.through_message_seq 取大）。
    pub fn frozen_boundary_seq(&self) -> u64 {
        let chunk_max = self.frozen_chunks().iter().map(|r| r.seq_end).max().unwrap_or(0);
        let comp_max = self
            .rows
            .iter()
            .filter(|r| r.kind == "frozen_compaction")
            .map(|r| r.through_message_seq)
            .max()
            .unwrap_or(0);
        chunk_max.max(comp_max)
    }

    fn last_compaction(&self) -> Option<&T1Row> {
        self.rows.iter().rev().find(|r| r.kind == "frozen_compaction")
    }

    /// 稳定前缀视图：最近 frozen_compaction 消息 + 其后（seq > through_seq）
    /// dag_snapshot / frozen_chunk 行消息按 seq 交错（append-only 单一流）。
    pub fn stable_prefix(&self) -> Vec<Value> {
        let mut out: Vec<Value> = Vec::new();
        let mut through = 0u64;
        if let Some(comp) = self.last_compaction() {
            if let Some(msgs) = &comp.messages {
                out.extend(msgs.iter().cloned());
            }
            through = comp.through_seq;
        }
        for row in &self.rows {
            if (row.kind == "dag_snapshot" || row.kind == "frozen_chunk") && row.seq > through {
                if let Some(msgs) = &row.messages {
                    out.extend(msgs.iter().cloned());
                }
            }
        }
        out
    }

    /// 冻结前缀视图：最近 frozen_compaction + 其后的 frozen_chunk。
    pub fn frozen_prefix(&self) -> Vec<Value> {
        let mut out: Vec<Value> = Vec::new();
        let mut through = 0u64;
        if let Some(comp) = self.last_compaction() {
            if let Some(msgs) = &comp.messages {
                out.extend(msgs.iter().cloned());
            }
            through = comp.through_seq;
        }
        for row in &self.rows {
            if row.kind == "frozen_chunk" && row.seq > through {
                if let Some(msgs) = &row.messages {
                    out.extend(msgs.iter().cloned());
                }
            }
        }
        out
    }

    /// 当前未冻结轮的消息（冻结边界之后的 message 行投影）。
    pub fn current_messages(
        &self,
        include_summaries: bool,
        watermark: Option<u64>,
    ) -> Vec<Value> {
        let boundary = self.frozen_boundary_seq();
        let rows: Vec<&T1Row> = self
            .rows
            .iter()
            .filter(|r| {
                r.kind == "message"
                    && r.seq > boundary
                    && watermark.map(|w| r.seq <= w).unwrap_or(true)
            })
            .collect();
        rows_to_messages(&rows, include_summaries)
    }

    /// T1 稳定前缀指纹：排除 `_dag` 消息后 content 以 `\n---\n` 连接 → sha256[:16]。
    pub fn prefix_sha(&self) -> String {
        let contents: Vec<String> = self
            .stable_prefix()
            .iter()
            .filter(|m| !m.get("_dag").and_then(Value::as_bool).unwrap_or(false))
            .map(|m| get_str(m, "content").to_string())
            .collect();
        let joined = contents.join("\n---\n");
        sha256_hex(joined.as_bytes())[..16].to_string()
    }

    /// 冻结当前轮 T1（镜像 `freeze_round`：渲染 → 计量 →（≥阈值）只压缩本轮 → frozen_chunk）。
    pub fn freeze_round(
        &mut self,
        task_id: &str,
        unit_header_policy: &str,
        raw_labels: bool,
        threshold_tokens: i64,
        keep_tokens: i64,
    ) -> Option<FrozenChunk> {
        let boundary = self.frozen_boundary_seq();
        let rows: Vec<&T1Row> = self
            .rows
            .iter()
            .filter(|r| r.kind == "message" && r.seq > boundary)
            .collect();
        if rows.is_empty() {
            return None;
        }
        let messages = rows_to_messages(&rows, true);
        let rendered = render_t1_view(&messages, unit_header_policy, raw_labels);
        let tokens_before: i64 = rendered
            .iter()
            .map(|m| estimate_tokens(get_str(m, "content")))
            .sum();
        let (out_messages, compressed) = if threshold_tokens > 0
            && tokens_before >= threshold_tokens
        {
            let (out, _kept_tokens) = compress_messages(&rendered, keep_tokens);
            (out, true)
        } else {
            (rendered, false)
        };
        let tokens_after: i64 = out_messages
            .iter()
            .map(|m| estimate_tokens(get_str(m, "content")))
            .sum();

        let mut round_seq = 0u64;
        for r in &self.rows {
            if r.kind != "message" {
                continue;
            }
            let role = r
                .message
                .as_ref()
                .and_then(|m| m.get("role"))
                .and_then(Value::as_str)
                .unwrap_or("");
            let (kind, _) = lineage_kind_unit(r);
            if role == "user" && (kind.is_empty() || kind == "user_turn") {
                round_seq = r.seq;
            }
        }
        let round_id = if round_seq > 0 {
            format!("r{round_seq}")
        } else if !task_id.is_empty() {
            task_id.to_string()
        } else {
            "r0".to_string()
        };
        let digest_text = pyjson::dumps(&Value::Array(out_messages.clone()));
        let digest = sha256_hex(digest_text.as_bytes())[..16].to_string();
        let seq_start = rows.first().map(|r| r.seq).unwrap_or(0);
        let seq_end = rows.last().map(|r| r.seq).unwrap_or(0);
        let seq = self.next_seq();
        let mut row = Self::blank_row(seq, "frozen_chunk");
        row.messages = Some(out_messages);
        row.hash = digest.clone();
        row.round_id = round_id.clone();
        row.seq_start = seq_start;
        row.seq_end = seq_end;
        row.compressed = compressed;
        row.tokens_before = tokens_before;
        row.tokens_after = tokens_after;
        self.persist(&row);
        self.rows.push(row);
        Some(FrozenChunk {
            seq,
            round_id,
            hash: digest,
            seq_start,
            seq_end,
            compressed,
            tokens_before,
            tokens_after,
        })
    }

    /// 镜像 `compact_frozen_chunks`：T2 全局大幅度压缩（折叠冻结前缀；可选含当前轮）。
    pub fn compact_frozen_chunks(
        &mut self,
        keep_tokens: i64,
        force: bool,
        max_tokens: i64,
        include_current: bool,
    ) -> Option<CompactionResult> {
        let chunks = self.frozen_chunks().len();
        let current = if include_current {
            self.current_messages(true, None)
        } else {
            Vec::new()
        };
        if chunks == 0 && current.is_empty() {
            return None;
        }
        let mut flat = self.stable_prefix();
        flat.extend(current.iter().cloned());
        let tokens_before: i64 = flat
            .iter()
            .map(|m| estimate_tokens(get_str(m, "content")))
            .sum();
        if !force && tokens_before <= max_tokens.max(0) {
            return None;
        }
        let folded_messages = flat.len();
        let (out, _after) = compress_messages(&flat, keep_tokens.max(0));
        let tokens_after: i64 = out
            .iter()
            .map(|m| estimate_tokens(get_str(m, "content")))
            .sum();
        let through = self
            .rows
            .iter()
            .filter(|r| r.kind == "frozen_chunk" || r.kind == "dag_snapshot")
            .map(|r| r.seq)
            .max()
            .unwrap_or(0);
        let through_message_seq = if !current.is_empty() {
            self.rows
                .iter()
                .filter(|r| r.kind == "message")
                .map(|r| r.seq)
                .max()
                .unwrap_or(0)
        } else {
            self.frozen_boundary_seq()
        };
        let digest_text = pyjson::dumps(&Value::Array(out.clone()));
        let digest = sha256_hex(digest_text.as_bytes())[..16].to_string();
        let seq = self.next_seq();
        let mut row = Self::blank_row(seq, "frozen_compaction");
        row.messages = Some(out);
        row.hash = digest.clone();
        row.through_seq = through;
        row.through_message_seq = through_message_seq;
        row.tokens_before = tokens_before;
        row.tokens_after = tokens_after;
        self.persist(&row);
        self.rows.push(row);
        Some(CompactionResult {
            seq,
            through_seq: through,
            through_message_seq,
            tokens_before,
            tokens_after,
            hash: digest,
            folded_messages,
        })
    }
}

/// 镜像 `wuxing/task_identity.py::session_transcript_id`：会话路径 + 模式 → sha256[:16]。
pub fn session_transcript_id(conversation_path: &str, mode: &str) -> String {
    let canonical = std::fs::canonicalize(conversation_path)
        .map(|p| p.to_string_lossy().to_string())
        .unwrap_or_else(|_| conversation_path.to_string());
    let canonical = canonical
        .strip_prefix(r"\\?\")
        .unwrap_or(&canonical)
        .to_string();
    let payload = pyjson::dumps(&json!({"conversation": canonical, "mode": mode}));
    sha256_hex(payload.as_bytes())[..16].to_string()
}

/// 行 → 持久化 JSON（Python 行 schema 子集；`session_id` 由调用方补）。
fn row_to_json(row: &T1Row) -> Value {
    let mut m = Map::new();
    m.insert("kind".to_string(), json!(row.kind));
    m.insert("schema_version".to_string(), json!(SCHEMA_VERSION));
    m.insert("seq".to_string(), json!(row.seq));
    match row.kind.as_str() {
        "message" => {
            m.insert(
                "lineage".to_string(),
                row.lineage.clone().unwrap_or(Value::Null),
            );
            m.insert(
                "message".to_string(),
                row.message.clone().unwrap_or(Value::Null),
            );
        }
        "dag_snapshot" => {
            m.insert("round_id".to_string(), json!(row.round_id));
            m.insert("revision".to_string(), json!(row.revision));
            m.insert("dag_hash".to_string(), json!(row.dag_hash));
            m.insert(
                "messages".to_string(),
                Value::Array(row.messages.clone().unwrap_or_default()),
            );
            m.insert("chars".to_string(), json!(row.chars));
        }
        "frozen_chunk" => {
            m.insert("round_id".to_string(), json!(row.round_id));
            m.insert("seq_start".to_string(), json!(row.seq_start));
            m.insert("seq_end".to_string(), json!(row.seq_end));
            m.insert(
                "messages".to_string(),
                Value::Array(row.messages.clone().unwrap_or_default()),
            );
            m.insert("hash".to_string(), json!(row.hash));
            m.insert("compressed".to_string(), json!(row.compressed));
            m.insert("tokens_before".to_string(), json!(row.tokens_before));
            m.insert("tokens_after".to_string(), json!(row.tokens_after));
        }
        "frozen_compaction" => {
            m.insert("through_seq".to_string(), json!(row.through_seq));
            m.insert(
                "through_message_seq".to_string(),
                json!(row.through_message_seq),
            );
            m.insert(
                "messages".to_string(),
                Value::Array(row.messages.clone().unwrap_or_default()),
            );
            m.insert("hash".to_string(), json!(row.hash));
            m.insert("tokens_before".to_string(), json!(row.tokens_before));
            m.insert("tokens_after".to_string(), json!(row.tokens_after));
        }
        _ => {}
    }
    Value::Object(m)
}

fn row_from_json(v: &Value) -> Option<T1Row> {
    let kind = v.get("kind").and_then(Value::as_str)?;
    let seq = v.get("seq").and_then(Value::as_u64)?;
    let mut row = SessionTranscript::blank_row(seq, kind);
    match kind {
        "message" => {
            row.message = v.get("message").cloned().filter(|m| !m.is_null());
            row.lineage = v.get("lineage").cloned().filter(|l| !l.is_null());
        }
        "dag_snapshot" => {
            row.round_id = v
                .get("round_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            row.revision = v.get("revision").and_then(Value::as_u64).unwrap_or(0);
            row.dag_hash = v
                .get("dag_hash")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            row.messages = v.get("messages").and_then(Value::as_array).cloned();
            row.chars = v.get("chars").and_then(Value::as_u64).unwrap_or(0) as usize;
        }
        "frozen_chunk" => {
            row.round_id = v
                .get("round_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            row.seq_start = v.get("seq_start").and_then(Value::as_u64).unwrap_or(0);
            row.seq_end = v.get("seq_end").and_then(Value::as_u64).unwrap_or(0);
            row.messages = v.get("messages").and_then(Value::as_array).cloned();
            row.hash = v
                .get("hash")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            row.compressed = v.get("compressed").and_then(Value::as_bool).unwrap_or(false);
            row.tokens_before = v.get("tokens_before").and_then(Value::as_i64).unwrap_or(0);
            row.tokens_after = v.get("tokens_after").and_then(Value::as_i64).unwrap_or(0);
        }
        "frozen_compaction" => {
            row.through_seq = v.get("through_seq").and_then(Value::as_u64).unwrap_or(0);
            row.through_message_seq = v
                .get("through_message_seq")
                .and_then(Value::as_u64)
                .unwrap_or(0);
            row.messages = v.get("messages").and_then(Value::as_array).cloned();
            row.hash = v
                .get("hash")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            row.tokens_before = v.get("tokens_before").and_then(Value::as_i64).unwrap_or(0);
            row.tokens_after = v.get("tokens_after").and_then(Value::as_i64).unwrap_or(0);
        }
        _ => {}
    }
    Some(row)
}
