//! 工具实现（read_file / write_file / glob）——镜像 Python 语义。
use serde::Serialize;
use std::path::Path;

use crate::workspace::Workspace;

const SKIP_DIRS: [&str; 10] = [
    ".git",
    ".svn",
    ".hg",
    ".bzr",
    ".wuxing",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "build",
];

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ToolResult {
    pub status: String,
    pub content: String,
    pub error: String,
    pub tool_name: String,
}

impl ToolResult {
    pub fn ok(tool: &str, content: impl Into<String>) -> Self {
        Self {
            status: "ok".into(),
            content: content.into(),
            error: String::new(),
            tool_name: tool.into(),
        }
    }
    pub fn error(tool: &str, error: impl Into<String>) -> Self {
        Self {
            status: "error".into(),
            content: String::new(),
            error: error.into(),
            tool_name: tool.into(),
        }
    }
    pub fn blocked(tool: &str, error: impl Into<String>) -> Self {
        Self {
            status: "blocked".into(),
            content: String::new(),
            error: error.into(),
            tool_name: tool.into(),
        }
    }
}

pub fn read_file(ws: &Workspace, path: &str, offset: i64, limit: i64) -> ToolResult {
    let target = match ws.safe_path(path) {
        Ok(t) => t,
        Err(_) => {
            let low = path.to_lowercase();
            let internal = [
                ".wuxing",
                "reply_cache",
                "shape_cache",
                "task_state",
                "manifest",
                "brain_memory",
            ]
            .iter()
            .any(|k| low.contains(k));
            if internal {
                return ToolResult::blocked(
                    "read_file",
                    format!("internal data hidden: {path}——引擎内部文件不可读，请勿重试"),
                );
            }
            return ToolResult::blocked(
                "read_file",
                format!("not found (outside workspace): {path}"),
            );
        }
    };
    if target.is_dir() {
        return ToolResult::error("read_file", format!("is a directory: {path}"));
    }
    if !target.exists() {
        return ToolResult::ok("read_file", "not found");
    }
    let bytes = match std::fs::read(&target) {
        Ok(b) => b,
        Err(e) => return ToolResult::error("read_file", e.to_string()),
    };
    let content = normalize_newlines(&String::from_utf8_lossy(&bytes));
    if offset != 0 || limit != 0 {
        let lines = split_lines_keepends(&content);
        let total = lines.len();
        let start = if offset > 0 { (offset - 1) as usize } else { 0 };
        let chunk: Vec<&String> = if limit > 0 {
            lines.iter().skip(start).take(limit as usize).collect()
        } else {
            lines.iter().skip(start).collect()
        };
        if chunk.is_empty() {
            return ToolResult::ok(
                "read_file",
                format!("(no lines: file has {total} lines, requested from {offset})"),
            );
        }
        let end = start + chunk.len();
        let mut body = format!("[lines {}-{} of {total}]\n", start + 1, end);
        for c in chunk {
            body.push_str(c);
        }
        return ToolResult::ok("read_file", body);
    }
    ToolResult::ok("read_file", content)
}

pub fn write_file(ws: &Workspace, path: &str, content: &str) -> ToolResult {
    let target = match ws.safe_path(path) {
        Ok(t) => t,
        Err(_) => {
            return ToolResult::blocked(
                "write_file",
                format!("path escapes workspace: {path}"),
            )
        }
    };
    if let Some(parent) = target.parent() {
        if let Err(e) = std::fs::create_dir_all(parent) {
            return ToolResult::error("write_file", e.to_string());
        }
    }
    let tmp = tmp_path(&target);
    if let Err(e) = std::fs::write(&tmp, content.as_bytes()) {
        return ToolResult::error("write_file", e.to_string());
    }
    let mut last_err = String::new();
    for attempt in 0..3 {
        match std::fs::rename(&tmp, &target) {
            Ok(_) => return ToolResult::ok("write_file", format!("written {path}")),
            Err(e) => {
                last_err = e.to_string();
                std::thread::sleep(std::time::Duration::from_millis(20 * (attempt + 1)));
            }
        }
    }
    ToolResult::error("write_file", last_err)
}

pub fn glob(ws: &Workspace, pattern: &str, path: &str, max_results: i64) -> ToolResult {
    let pattern = pattern.trim();
    if pattern.is_empty() {
        return ToolResult::error("glob", "empty pattern");
    }
    let root = match ws.safe_path(if path.is_empty() { "." } else { path }) {
        Ok(r) => r,
        Err(_) => {
            return ToolResult::blocked(
                "glob",
                format!("not found (outside workspace): {path}"),
            )
        }
    };
    let limit = if max_results <= 0 {
        100usize
    } else {
        max_results as usize
    };
    let mut files: Vec<String> = Vec::new();
    let mut more = false;
    if root.exists() {
        let walk_root = if root.is_dir() {
            root.clone()
        } else {
            root.parent()
                .map(|p| p.to_path_buf())
                .unwrap_or_else(|| root.clone())
        };
        walk_glob(&walk_root, &ws.root, pattern, limit, &mut files, &mut more);
    }
    if files.is_empty() {
        return ToolResult::ok("glob", "No files found");
    }
    let mut body = files.join("\n");
    if more {
        body.push_str(&format!(
            "\n\n[{limit} files limit reached; more files may exist——use max_results={} for more, or refine pattern]",
            limit * 2
        ));
    }
    ToolResult::ok("glob", body)
}

fn tmp_path(target: &Path) -> std::path::PathBuf {
    let mut name = target
        .file_name()
        .map(|s| s.to_os_string())
        .unwrap_or_default();
    name.push(".tmp");
    target.with_file_name(name)
}

fn normalize_newlines(text: &str) -> String {
    // 镜像 Python 文本模式读的 universal newlines（\r\n / \r → \n）
    let mut out = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\r' {
            if chars.peek() == Some(&'\n') {
                chars.next();
            }
            out.push('\n');
        } else {
            out.push(c);
        }
    }
    out
}

fn split_lines_keepends(text: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut cur = String::new();
    let chars: Vec<char> = text.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        let c = chars[i];
        cur.push(c);
        if c == '\r' {
            if i + 1 < chars.len() && chars[i + 1] == '\n' {
                cur.push('\n');
                i += 1;
            }
            out.push(std::mem::take(&mut cur));
        } else if c == '\n' {
            out.push(std::mem::take(&mut cur));
        }
        i += 1;
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

fn walk_glob(
    walk_root: &Path,
    ws_root: &Path,
    pattern: &str,
    limit: usize,
    files: &mut Vec<String>,
    more: &mut bool,
) {
    if *more {
        return;
    }
    let entries = match std::fs::read_dir(walk_root) {
        Ok(e) => e,
        Err(_) => return,
    };
    let mut names: Vec<(bool, std::path::PathBuf)> = Vec::new();
    for entry in entries.flatten() {
        let p = entry.path();
        let is_dir = p.is_dir();
        names.push((is_dir, p));
    }
    names.sort_by(|a, b| a.1.file_name().cmp(&b.1.file_name()));
    for (is_dir, p) in names.iter() {
        if *is_dir {
            let base = p
                .file_name()
                .map(|s| s.to_string_lossy().to_lowercase())
                .unwrap_or_default();
            if SKIP_DIRS.iter().any(|d| *d == base) {
                continue;
            }
            walk_glob(p, ws_root, pattern, limit, files, more);
            if *more {
                return;
            }
            continue;
        }
        if !p.is_file() {
            continue;
        }
        let rel = match p.strip_prefix(ws_root) {
            Ok(r) => r.to_string_lossy().replace('\\', "/"),
            Err(_) => continue,
        };
        let fname = p
            .file_name()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default();
        if !(fnmatch(&fname, pattern) || fnmatch(&rel, pattern)) {
            continue;
        }
        if files.len() >= limit {
            *more = true;
            return;
        }
        files.push(rel);
    }
}

/// Python `fnmatch.fnmatch` 语义（Windows：小写比较；`*` 匹配含 `/` 的任意串）。
pub fn fnmatch(text: &str, pattern: &str) -> bool {
    let t: Vec<char> = text.to_lowercase().chars().collect();
    let p: Vec<char> = pattern.to_lowercase().chars().collect();
    fnmatch_rec(&t, &p)
}

fn fnmatch_rec(t: &[char], p: &[char]) -> bool {
    if p.is_empty() {
        return t.is_empty();
    }
    match p[0] {
        '*' => {
            let mut pi = 0;
            while pi < p.len() && p[pi] == '*' {
                pi += 1;
            }
            if pi == p.len() {
                return true;
            }
            for i in 0..=t.len() {
                if fnmatch_rec(&t[i..], &p[pi..]) {
                    return true;
                }
            }
            false
        }
        '?' => !t.is_empty() && fnmatch_rec(&t[1..], &p[1..]),
        '[' => {
            if t.is_empty() {
                return false;
            }
            match parse_class(p) {
                Some((matched, rest)) => matched(t[0]) && fnmatch_rec(&t[1..], rest),
                None => t[0] == '[' && fnmatch_rec(&t[1..], &p[1..]),
            }
        }
        c => !t.is_empty() && t[0] == c && fnmatch_rec(&t[1..], &p[1..]),
    }
}

fn parse_class(p: &[char]) -> Option<(Box<dyn Fn(char) -> bool + '_>, &[char])> {
    // p[0] == '['
    let mut i = 1;
    let neg = i < p.len() && (p[i] == '!' || p[i] == '^');
    if neg {
        i += 1;
    }
    let mut items: Vec<(char, char)> = Vec::new();
    let mut first = true;
    while i < p.len() {
        if p[i] == ']' && !first {
            let pred = move |ch: char| {
                let hit = items.iter().any(|(a, b)| ch >= *a && ch <= *b);
                if neg {
                    !hit
                } else {
                    hit
                }
            };
            return Some((Box::new(pred), &p[i + 1..]));
        }
        first = false;
        if i + 2 < p.len() && p[i + 1] == '-' && p[i + 2] != ']' {
            items.push((p[i], p[i + 2]));
            i += 3;
        } else {
            items.push((p[i], p[i]));
            i += 1;
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::workspace::Workspace;
    use std::path::PathBuf;

    fn tmp_ws(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "wuxing-tools-test-{tag}-{}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn safe_path_blocks_escape_and_internal() {
        let dir = tmp_ws("safe");
        let ws = Workspace::new(&dir).unwrap();
        assert!(ws.safe_path("../x.txt").is_err());
        assert!(ws.safe_path(".wuxing/x.json").is_err());
        assert!(ws.safe_path(".wuxing/reports/r.md").is_ok());
        assert!(ws.safe_path("reply_cache.json").is_err());
        assert!(ws.safe_path("a.txt").is_ok());
    }

    #[test]
    fn read_write_roundtrip_and_paging() {
        let dir = tmp_ws("rw");
        let ws = Workspace::new(&dir).unwrap();
        let r = write_file(&ws, "out/new.txt", "a\nb\nc\n");
        assert_eq!(r.status, "ok");
        assert_eq!(r.content, "written out/new.txt");
        let r = read_file(&ws, "out/new.txt", 0, 0);
        assert_eq!(r.content, "a\nb\nc\n");
        let r = read_file(&ws, "out/new.txt", 2, 2);
        assert_eq!(r.content, "[lines 2-3 of 3]\nb\nc\n");
        let r = read_file(&ws, "out/new.txt", 9, 2);
        assert_eq!(r.content, "(no lines: file has 3 lines, requested from 9)");
        assert_eq!(read_file(&ws, "missing.txt", 0, 0).content, "not found");
        assert_eq!(read_file(&ws, "out", 0, 0).status, "error");
        assert_eq!(read_file(&ws, "../x", 0, 0).status, "blocked");
        assert_eq!(write_file(&ws, "../x", "x").status, "blocked");
    }

    #[test]
    fn crlf_is_normalized_like_python_text_mode() {
        let dir = tmp_ws("crlf");
        let ws = Workspace::new(&dir).unwrap();
        std::fs::write(dir.join("w.txt"), "a\r\nb\r\n").unwrap();
        assert_eq!(read_file(&ws, "w.txt", 0, 0).content, "a\nb\n");
    }

    #[test]
    fn fnmatch_semantics() {
        assert!(fnmatch("a.py", "*.py"));
        assert!(fnmatch("src/a.py", "**/*.py"));
        assert!(!fnmatch("a.py", "**/*.py"));
        assert!(fnmatch("src/main.py", "src/*.py"));
        assert!(fnmatch("A.PY", "*.py"));
        assert!(!fnmatch("a.txt", "*.py"));
        assert!(fnmatch("x1", "x[0-9]"));
    }

    #[test]
    fn glob_skips_dirs_and_matches() {
        let dir = tmp_ws("glob");
        let ws = Workspace::new(&dir).unwrap();
        write_file(&ws, "src/main.py", "print(1)");
        write_file(&ws, "src/util.py", "x");
        write_file(&ws, "node_modules/m.js", "x");
        write_file(&ws, "README.md", "x");
        let r = glob(&ws, "**/*.py", ".", 0);
        let mut lines: Vec<&str> = r.content.lines().collect();
        lines.sort();
        assert_eq!(lines, vec!["src/main.py", "src/util.py"]);
        assert_eq!(glob(&ws, "*.md", ".", 0).content, "README.md");
        assert_eq!(glob(&ws, "nope*", ".", 0).content, "No files found");
        let r = glob(&ws, "**/*.py", ".", 1);
        assert!(r.content.contains("files limit reached"));
    }
}

// ---- Phase 1 切片 2：grep / todo_write -----------------------------------

const GREP_MAX_FILE_BYTES: u64 = 1_000_000;
const GREP_MAX_LINE_CHARS: usize = 2000;

fn split_lines(text: &str) -> Vec<String> {
    // Python str.splitlines()（\n / \r\n / \r；行不含结尾）
    let mut out: Vec<String> = Vec::new();
    let mut cur = String::new();
    let chars: Vec<char> = text.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        let c = chars[i];
        if c == '\r' {
            if i + 1 < chars.len() && chars[i + 1] == '\n' {
                i += 1;
            }
            out.push(std::mem::take(&mut cur));
        } else if c == '\n' {
            out.push(std::mem::take(&mut cur));
        } else {
            cur.push(c);
        }
        i += 1;
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

fn collect_files(dir: &Path, out: &mut Vec<std::path::PathBuf>) {
    let entries = match std::fs::read_dir(dir) {
        Ok(e) => e,
        Err(_) => return,
    };
    let mut items: Vec<std::path::PathBuf> = entries.flatten().map(|e| e.path()).collect();
    items.sort();
    for p in items {
        if p.is_dir() {
            let base = p
                .file_name()
                .map(|s| s.to_string_lossy().to_lowercase())
                .unwrap_or_default();
            if SKIP_DIRS.iter().any(|d| *d == base) {
                continue;
            }
            collect_files(&p, out);
        } else {
            out.push(p);
        }
    }
}

fn rel_key(p: &Path, root: &Path) -> String {
    p.strip_prefix(root)
        .map(|r| r.to_string_lossy().replace('\\', "/").to_lowercase())
        .unwrap_or_else(|_| p.to_string_lossy().to_lowercase())
}

pub fn grep(
    ws: &Workspace,
    pattern: &str,
    path: &str,
    include: &str,
    max_results: i64,
    case_insensitive: bool,
) -> ToolResult {
    if pattern.trim().is_empty() {
        return ToolResult::error("grep", "empty pattern");
    }
    let rx = match crate::regexlite::Regex::compile(pattern, case_insensitive) {
        Ok(r) => r,
        Err(e) => return ToolResult::error("grep", format!("invalid pattern: {e}")),
    };
    let root = match ws.safe_path(if path.is_empty() { "." } else { path }) {
        Ok(r) => r,
        Err(_) => {
            return ToolResult::blocked(
                "grep",
                format!("not found (outside workspace): {path}"),
            )
        }
    };
    let limit = if max_results <= 0 {
        100usize
    } else {
        max_results as usize
    };
    let mut files: Vec<std::path::PathBuf> = Vec::new();
    if root.exists() {
        if root.is_file() {
            files.push(root.clone());
        } else {
            collect_files(&root, &mut files);
        }
    }
    files.sort_by(|a, b| rel_key(a, &ws.root).cmp(&rel_key(b, &ws.root)));
    let mut hits: Vec<String> = Vec::new();
    let mut more = false;
    for fp in &files {
        let size = std::fs::metadata(fp).map(|m| m.len()).unwrap_or(0);
        if size > GREP_MAX_FILE_BYTES {
            continue;
        }
        let raw = match std::fs::read(fp) {
            Ok(b) => b,
            Err(_) => continue,
        };
        let head = &raw[..raw.len().min(4096)];
        if head.contains(&0u8) {
            continue;
        }
        let rel = match fp.strip_prefix(&ws.root) {
            Ok(r) => r.to_string_lossy().replace('\\', "/"),
            Err(_) => continue,
        };
        let fname = fp
            .file_name()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_default();
        if !include.is_empty() && !(fnmatch(&fname, include) || fnmatch(&rel, include)) {
            continue;
        }
        let text = String::from_utf8_lossy(&raw);
        for (i, line) in split_lines(&text).into_iter().enumerate() {
            if rx.is_match(&line) {
                if hits.len() >= limit {
                    more = true;
                    break;
                }
                let preview: String = line.chars().take(GREP_MAX_LINE_CHARS).collect();
                hits.push(format!("{rel}:{}: {preview}", i + 1));
            }
        }
        if more {
            break;
        }
    }
    if hits.is_empty() {
        return ToolResult::ok("grep", "No matches found");
    }
    let mut body = hits.join("\n");
    if more {
        body.push_str(&format!(
            "\n\n[{limit} matches limit reached; more matches may exist——use max_results={} for more, or refine pattern]",
            limit * 2
        ));
    }
    ToolResult::ok("grep", body)
}

const MAX_TODO_ITEMS: usize = 20;
const MAX_TODO_ITEM_CHARS: usize = 200;
const TODO_STATUSES: [&str; 3] = ["pending", "in_progress", "completed"];

pub fn py_repr(v: &serde_json::Value) -> String {
    match v {
        serde_json::Value::String(s) => format!("'{s}'"),
        serde_json::Value::Null => "None".to_string(),
        serde_json::Value::Bool(b) => {
            if *b {
                "True".into()
            } else {
                "False".into()
            }
        }
        serde_json::Value::Number(n) => n.to_string(),
        other => format!("{other}"),
    }
}

pub fn todo_write(items: &serde_json::Value) -> ToolResult {
    let arr = match items.as_array() {
        Some(a) => a,
        None => return ToolResult::error("todo_write", "param: items 必须为数组"),
    };
    if arr.len() > MAX_TODO_ITEMS {
        return ToolResult::error(
            "todo_write",
            format!("items 超出上限（{} > {MAX_TODO_ITEMS} 项）", arr.len()),
        );
    }
    for (i, it) in arr.iter().enumerate() {
        let obj = match it.as_object() {
            Some(o) => o,
            None => return ToolResult::error("todo_write", format!("items[{i}] 必须为对象")),
        };
        let status = obj
            .get("status")
            .cloned()
            .unwrap_or(serde_json::Value::Null);
        let ok_status = status
            .as_str()
            .map_or(false, |s| TODO_STATUSES.contains(&s));
        if !ok_status {
            return ToolResult::error(
                "todo_write",
                format!(
                    "items[{i}].status 非法：{}（合法值：{}）",
                    py_repr(&status),
                    TODO_STATUSES.join(" / ")
                ),
            );
        }
        let content = obj.get("content");
        let text = match content {
            Some(serde_json::Value::String(s)) if !s.trim().is_empty() => s.clone(),
            _ => return ToolResult::error("todo_write", format!("items[{i}].content 不能为空")),
        };
        if text.chars().count() > MAX_TODO_ITEM_CHARS {
            return ToolResult::error(
                "todo_write",
                format!(
                    "items[{i}].content 超长（{} > {MAX_TODO_ITEM_CHARS} 字符）",
                    text.chars().count()
                ),
            );
        }
    }
    ToolResult::ok("todo_write", format!("清单已更新：{} 项", arr.len()))
}

#[cfg(test)]
mod slice2_tests {
    use super::*;
    use crate::workspace::Workspace;
    use std::path::PathBuf;

    fn tmp_ws(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "wuxing-tools-s2-{tag}-{}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn grep_basic_matches_and_limit() {
        let dir = tmp_ws("grep");
        let ws = Workspace::new(&dir).unwrap();
        write_file(&ws, "a.txt", "line1\nline2\nline3\n");
        write_file(&ws, "src/m.py", "print('x')\n");
        write_file(&ws, "node_modules/n.js", "line2\n");
        let r = grep(&ws, "line2", "", "", 0, false);
        assert_eq!(r.content, "a.txt:2: line2");
        let r = grep(&ws, "^print", "", "*.py", 0, false);
        assert_eq!(r.content, "src/m.py:1: print('x')");
        let r = grep(&ws, "line", "", "", 2, false);
        assert!(r.content.contains("matches limit reached"));
        assert_eq!(grep(&ws, "zzz", "", "", 0, false).content, "No matches found");
        assert_eq!(grep(&ws, "", "", "", 0, false).error, "empty pattern");
        assert_eq!(grep(&ws, "LINE2", "", "", 0, true).content, "a.txt:2: line2");
    }

    #[test]
    fn todo_write_validation_mirrors_python() {
        let ok = todo_write(&serde_json::json!([
            {"content": "a", "status": "pending"},
            {"content": "b", "status": "completed"}]));
        assert_eq!(ok.content, "清单已更新：2 项");
        assert_eq!(todo_write(&serde_json::json!([])).content, "清单已更新：0 项");
        let bad = todo_write(&serde_json::json!([
            {"content": "x", "status": "done"}]));
        assert_eq!(
            bad.error,
            "items[0].status 非法：'done'（合法值：pending / in_progress / completed）"
        );
        let empty = todo_write(&serde_json::json!([
            {"content": "  ", "status": "pending"}]));
        assert_eq!(empty.error, "items[0].content 不能为空");
        let long = todo_write(&serde_json::json!([
            {"content": "y".repeat(201), "status": "pending"}]));
        assert_eq!(long.error, "items[0].content 超长（201 > 200 字符）");
        assert_eq!(
            todo_write(&serde_json::Value::Null).error,
            "param: items 必须为数组"
        );
    }
}
