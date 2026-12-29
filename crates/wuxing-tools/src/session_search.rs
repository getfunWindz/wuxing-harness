//! session_search 工具（镜像 Python `wuxing/tools/session_tools.py`）：
//! 搜索工作区 `.wuxing/*.jsonl` 历史会话（排除内部 jsonl，倒序新轮优先，只读）。
use std::fs;
use std::path::PathBuf;

use crate::tools::ToolResult;
use crate::workspace::Workspace;

pub const INTERNAL_JSONL: [&str; 6] = [
    "provenance.jsonl",
    "trace.jsonl",
    "unit-bindings.jsonl",
    "context-edits.jsonl",
    "branches.jsonl",
    "tickets.jsonl",
];

fn field_text(v: Option<&serde_json::Value>) -> String {
    // Python: str(row.get(field) or "")
    match v {
        None | Some(serde_json::Value::Null) => String::new(),
        Some(serde_json::Value::Bool(false)) => String::new(),
        Some(serde_json::Value::Number(n)) => {
            if n.as_f64() == Some(0.0) {
                String::new()
            } else {
                n.to_string()
            }
        }
        Some(serde_json::Value::String(s)) => s.clone(),
        Some(other) => other.to_string(),
    }
}

fn round_text(obj: &serde_json::Map<String, serde_json::Value>) -> String {
    // Python: str(row.get('round', '?'))
    match obj.get("round") {
        None => "?".to_string(),
        Some(serde_json::Value::Null) => "None".to_string(),
        Some(serde_json::Value::Bool(b)) => {
            if *b {
                "True".to_string()
            } else {
                "False".to_string()
            }
        }
        Some(serde_json::Value::Number(n)) => n.to_string(),
        Some(serde_json::Value::String(s)) => s.clone(),
        Some(other) => other.to_string(),
    }
}

fn snippet(text: &str, q: &str) -> Option<String> {
    let tlow = text.to_lowercase();
    let qlow = q.to_lowercase();
    let byte_i = tlow.find(&qlow)?;
    let char_i = tlow[..byte_i].chars().count();
    let chars: Vec<char> = text.chars().collect();
    let total = chars.len();
    let q_chars = q.chars().count();
    let start = char_i.saturating_sub(60);
    let end = (char_i + q_chars + 90).min(total);
    if start >= end {
        return Some(String::new());
    }
    Some(chars[start..end].iter().collect())
}

pub fn session_search(
    ws: &Workspace,
    query: &str,
    limit: i64,
    max_results: i64,
) -> ToolResult {
    let q = query.trim().to_string();
    if q.is_empty() {
        return ToolResult::error("session_search", "empty query");
    }
    let cap: i64 = if limit != 0 {
        limit
    } else {
        max_results.max(1)
    };
    let base = ws.root.join(".wuxing");
    let mut outs: Vec<String> = Vec::new();
    if base.is_dir() {
        let mut files: Vec<PathBuf> = Vec::new();
        if let Ok(rd) = fs::read_dir(&base) {
            for ent in rd.flatten() {
                let p = ent.path();
                if !p.is_file() {
                    continue;
                }
                let is_jsonl = p
                    .extension()
                    .map(|e| e.eq_ignore_ascii_case("jsonl"))
                    .unwrap_or(false);
                if is_jsonl {
                    files.push(p);
                }
            }
        }
        files.sort_by(|a, b| a.file_name().cmp(&b.file_name()));
        'outer: for p in files {
            let name = p
                .file_name()
                .map(|s| s.to_string_lossy().to_string())
                .unwrap_or_default();
            if INTERNAL_JSONL.contains(&name.as_str()) {
                continue;
            }
            let text = match fs::read_to_string(&p) {
                Ok(t) => t,
                Err(_) => continue,
            };
            let lines: Vec<&str> = text.lines().collect();
            for ln in lines.iter().rev() {
                if outs.len() as i64 >= cap {
                    break 'outer;
                }
                let row: serde_json::Value = match serde_json::from_str(ln) {
                    Ok(v) => v,
                    Err(_) => continue,
                };
                let obj = match row.as_object() {
                    Some(o) => o,
                    None => continue,
                };
                for (field, label) in [
                    ("user_text", "用户"),
                    ("reply", "回复"),
                    ("summary", "小结"),
                ] {
                    let text = field_text(obj.get(field));
                    if !text.to_lowercase().contains(&q.to_lowercase()) {
                        continue;
                    }
                    let snip = snippet(&text, &q).unwrap_or_default();
                    outs.push(format!(
                        "{name} · 第{}轮 · {label}：…{snip}…",
                        round_text(obj)
                    ));
                    break;
                }
            }
        }
    }
    if outs.is_empty() {
        return ToolResult::ok("session_search", "No matching history found");
    }
    ToolResult::ok("session_search", outs.join("\n"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    static SEQ: AtomicUsize = AtomicUsize::new(0);

    fn mk_ws(tag: &str) -> (std::path::PathBuf, Workspace) {
        let seq = SEQ.fetch_add(1, Ordering::SeqCst);
        let mut base = std::env::temp_dir();
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        base.push(format!(
            "wuxing-sess-{tag}-{}-{nanos}-{seq}",
            std::process::id()
        ));
        std::fs::create_dir_all(&base).unwrap();
        let ws = Workspace::new(&base).unwrap();
        (base, ws)
    }

    fn write_wuxing(root: &std::path::Path, name: &str, content: &str) {
        let dir = root.join(".wuxing");
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join(name), content).unwrap();
    }

    #[test]
    fn finds_history_and_excludes_internal() {
        let (root, ws) = mk_ws("hit");
        write_wuxing(
            &root,
            "conversation-1.jsonl",
            "{\"round\": 1, \"user_text\": \"做站点\", \"summary\": \"done\", \"reply\": \"站点已完成，缓存 75%\"}\n{\"round\": 2, \"user_text\": \"改颜色\", \"reply\": \"已改为主色青碧\"}\n",
        );
        write_wuxing(&root, "trace.jsonl", "{\"event\":\"secret\"}\n");
        let r = session_search(&ws, "缓存", 0, 10);
        assert_eq!(r.status, "ok");
        assert_eq!(r.tool_name, "session_search");
        assert!(r.content.contains("conversation-1.jsonl · 第1轮 · 回复："), "{}", r.content);
        assert!(r.content.contains("75%"));
        assert!(!r.content.contains("trace"));
        let none = session_search(&ws, "不存在词", 0, 10);
        assert_eq!(none.content, "No matching history found");
    }

    #[test]
    fn empty_query_rejected() {
        let (_root, ws) = mk_ws("empty");
        let r = session_search(&ws, "  ", 0, 10);
        assert_eq!(r.status, "error");
        assert_eq!(r.error, "empty query");
    }

    #[test]
    fn newest_round_first_and_limit() {
        let (root, ws) = mk_ws("order");
        write_wuxing(
            &root,
            "conversation-2.jsonl",
            "{\"round\": 1, \"user_text\": \"needle one\"}\n{\"round\": 2, \"user_text\": \"needle two\"}\n",
        );
        let r = session_search(&ws, "NEEDLE", 1, 10);
        assert_eq!(r.content, "conversation-2.jsonl · 第2轮 · 用户：…needle two…");
        let missing_round = write_wuxing(&root, "a.jsonl", "{\"user_text\": \"needle z\"}\n");
        let _ = missing_round;
        let r2 = session_search(&ws, "needle", 10, 10);
        assert!(r2.content.contains("a.jsonl · 第?轮 · 用户：…needle z…"), "{}", r2.content);
    }
}
