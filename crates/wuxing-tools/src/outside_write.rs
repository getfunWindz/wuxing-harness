//! 工作区外写入监控（镜像 Python `wuxing/outside_write.py` · BOX-1）。
//! 静态、保守检测（审计可见，不硬阻断）；引号感知扫描；`/dev/null`、`NUL` 排除。
use std::path::{Path, PathBuf};

use crate::workspace::{is_within, resolve_relative};

const EXCLUDE: [&str; 4] = ["nul", "nul:", "/dev/null", "$null"];
const WRITE_CMDS: [&str; 16] = [
    "cp",
    "mv",
    "move",
    "copy",
    "xcopy",
    "robocopy",
    "mkdir",
    "md",
    "touch",
    "tee",
    "new-item",
    "set-content",
    "out-file",
    "add-content",
    "ni",
    "sc",
];

fn strip_q(token: &str) -> String {
    let t = token.trim();
    let chars: Vec<char> = t.chars().collect();
    if chars.len() >= 2
        && chars[0] == chars[chars.len() - 1]
        && (chars[0] == '"' || chars[0] == '\'')
    {
        return chars[1..chars.len() - 1].iter().collect();
    }
    t.to_string()
}

fn has_drive_prefix(t: &str) -> bool {
    let c: Vec<char> = t.chars().collect();
    c.len() >= 3 && c[0].is_ascii_alphabetic() && c[1] == ':' && (c[2] == '/' || c[2] == '\\')
}

fn resolve_token(root: &Path, token: &str) -> PathBuf {
    // Windows pathlib 语义：`/foo` 保留 root 盘符，其余替换（UNC/盘符绝对路径直接替换）。
    if (token.starts_with('/') || token.starts_with('\\'))
        && !token.starts_with("\\\\")
        && !has_drive_prefix(token)
    {
        let root_s = root.to_string_lossy().replace('/', "\\");
        if root_s.len() >= 2 && root_s.as_bytes()[1] == b':' {
            let combined = format!("{}{}", &root_s[..2], token.replace('/', "\\"));
            return resolve_relative(Path::new("."), &combined);
        }
    }
    resolve_relative(root, token)
}

fn outside(token: &str, root: &Path) -> bool {
    let t = strip_q(token);
    if t.is_empty() || EXCLUDE.contains(&t.to_lowercase().as_str()) {
        return false;
    }
    let target = resolve_token(root, &t);
    !is_within(&target, root)
}

fn pathish(token: &str) -> bool {
    let t = strip_q(token);
    if t.is_empty() {
        return false;
    }
    t.contains('/')
        || t.contains('\\')
        || t.contains("..")
        || has_drive_prefix(&t)
        || t.starts_with("\\\\")
        || t.starts_with('/')
}

fn iter_redirect_targets(cmd: &str) -> Vec<String> {
    let chars: Vec<char> = cmd.chars().collect();
    let n = chars.len();
    let mut out: Vec<String> = Vec::new();
    let mut i = 0usize;
    let mut quote: Option<char> = None;
    while i < n {
        let ch = chars[i];
        if let Some(q) = quote {
            if ch == q {
                quote = None;
            }
            i += 1;
            continue;
        }
        if ch == '\'' || ch == '"' {
            quote = Some(ch);
            i += 1;
            continue;
        }
        if ch != '>' {
            i += 1;
            continue;
        }
        let mut j = i + 1;
        if j < n && chars[j] == '>' {
            j += 1;
        }
        while j < n && (chars[j] == ' ' || chars[j] == '\t') {
            j += 1;
        }
        if j >= n {
            break;
        }
        if chars[j] == '\'' || chars[j] == '"' {
            let q = chars[j];
            let mut k = j + 1;
            while k < n && chars[k] != q {
                k += 1;
            }
            let end = if k < n { k + 1 } else { n };
            out.push(chars[j..end].iter().collect());
            i = end;
            continue;
        }
        let mut k = j;
        while k < n && !matches!(chars[k], ' ' | '\t' | ';' | '&' | '|' | '<' | '>') {
            k += 1;
        }
        if k > j {
            out.push(chars[j..k].iter().collect());
            i = k;
            continue;
        }
        i = j;
    }
    out
}

fn split_segments(cmd: &str) -> Vec<String> {
    let chars: Vec<char> = cmd.chars().collect();
    let mut out = Vec::new();
    let mut cur = String::new();
    let mut i = 0usize;
    while i < chars.len() {
        let c = chars[i];
        if c == '&' && i + 1 < chars.len() && chars[i + 1] == '&' {
            out.push(cur.clone());
            cur.clear();
            i += 2;
            continue;
        }
        if c == '|' && i + 1 < chars.len() && chars[i + 1] == '|' {
            out.push(cur.clone());
            cur.clear();
            i += 2;
            continue;
        }
        if c == ';' || c == '\n' || c == '|' {
            out.push(cur.clone());
            cur.clear();
            i += 1;
            continue;
        }
        cur.push(c);
        i += 1;
    }
    out.push(cur);
    out
}

fn tokenize(seg: &str) -> Vec<String> {
    let chars: Vec<char> = seg.chars().collect();
    let n = chars.len();
    let mut out: Vec<String> = Vec::new();
    let mut i = 0usize;
    while i < n {
        if chars[i].is_whitespace() {
            i += 1;
            continue;
        }
        if chars[i] == '"' || chars[i] == '\'' {
            let q = chars[i];
            let mut k = i + 1;
            while k < n && chars[k] != q {
                k += 1;
            }
            if k < n && k > i + 1 {
                out.push(chars[i..=k].iter().collect());
                i = k + 1;
                continue;
            }
        }
        let start = i;
        while i < n && !chars[i].is_whitespace() {
            i += 1;
        }
        out.push(chars[start..i].iter().collect());
    }
    out
}

fn cmd_name(token: &str) -> String {
    let t = strip_q(token).to_lowercase();
    let trimmed = t.trim_end_matches(['/', '\\']);
    let seg = trimmed
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or("")
        .to_string();
    seg.strip_suffix(".exe").unwrap_or(&seg).to_string()
}

pub fn detect_outside_writes(command: &str, root: &Path) -> Vec<String> {
    let root_p = resolve_relative(root, ".");
    let mut hits: Vec<String> = Vec::new();
    for target in iter_redirect_targets(command) {
        if outside(&target, &root_p) {
            hits.push(format!("重定向 → {}", strip_q(&target)));
        }
    }
    for seg in split_segments(command) {
        let tokens = tokenize(seg.trim());
        if tokens.is_empty() {
            continue;
        }
        let name = cmd_name(&tokens[0]);
        if !WRITE_CMDS.contains(&name.as_str()) {
            continue;
        }
        for tok in tokens.iter().skip(1) {
            if tok.starts_with('-') {
                continue;
            }
            if pathish(tok) && outside(tok, &root_p) {
                hits.push(format!("{name} → {}", strip_q(tok)));
            }
        }
    }
    hits
}

#[allow(dead_code)]
fn _unused(_: PathBuf) {}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    static SEQ: AtomicUsize = AtomicUsize::new(0);

    fn tmp_root(tag: &str) -> PathBuf {
        let seq = SEQ.fetch_add(1, Ordering::SeqCst);
        let mut p = std::env::temp_dir();
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        p.push(format!(
            "wuxing-outside-{tag}-{}-{nanos}-{seq}",
            std::process::id()
        ));
        std::fs::create_dir_all(&p).unwrap();
        crate::workspace::resolve_relative(&p, ".")
    }

    #[test]
    fn relative_inside_and_outside() {
        let root = tmp_root("rel");
        assert!(detect_outside_writes("echo hi > out.txt", &root).is_empty());
        assert_eq!(
            detect_outside_writes("echo hi > ../escape.txt", &root),
            vec!["重定向 → ../escape.txt".to_string()]
        );
        assert_eq!(
            detect_outside_writes("printf x >> ../log.txt", &root),
            vec!["重定向 → ../log.txt".to_string()]
        );
    }

    #[test]
    fn absolute_paths_and_excludes() {
        let root = tmp_root("abs");
        let outside = root.parent().unwrap().join("x.txt");
        let cmd = format!("echo hi > {}", outside.display());
        assert_eq!(
            detect_outside_writes(&cmd, &root),
            vec![format!("重定向 → {}", outside.display())]
        );
        let inside = root.join("in.txt");
        let cmd = format!("echo hi > {}", inside.display());
        assert!(detect_outside_writes(&cmd, &root).is_empty());
        assert!(detect_outside_writes("echo x > /dev/null", &root).is_empty());
        assert!(detect_outside_writes("echo x > NUL", &root).is_empty());
    }

    #[test]
    fn quoted_and_compound_targets() {
        let root = tmp_root("quote");
        assert_eq!(
            detect_outside_writes("echo hi > \"../quoted x.txt\"", &root),
            vec!["重定向 → ../quoted x.txt".to_string()]
        );
        assert_eq!(
            detect_outside_writes("echo a && echo b > ../x.txt", &root),
            vec!["重定向 → ../x.txt".to_string()]
        );
        assert!(detect_outside_writes("echo 'a > /outside'", &root).is_empty());
        assert!(detect_outside_writes("echo \"b > /tmp/xx\"", &root).is_empty());
        assert_eq!(
            detect_outside_writes("echo x>../nospace.txt", &root),
            vec!["重定向 → ../nospace.txt".to_string()]
        );
        assert!(detect_outside_writes("echo hi > out.txt 2>&1", &root).is_empty());
        assert!(detect_outside_writes("echo x > $TEMP/x.txt", &root).is_empty());
    }

    #[test]
    fn write_commands_flagged() {
        let root = tmp_root("cmd");
        assert_eq!(
            detect_outside_writes("cp a.txt ../y.txt", &root),
            vec!["cp → ../y.txt".to_string()]
        );
        assert_eq!(
            detect_outside_writes("mkdir ../newdir", &root),
            vec!["mkdir → ../newdir".to_string()]
        );
        assert_eq!(
            detect_outside_writes("Set-Content -Path \"../x.txt\" -Value hi", &root),
            vec!["set-content → ../x.txt".to_string()]
        );
        assert!(detect_outside_writes("mkdir sub && touch sub/a.txt", &root).is_empty());
    }
}
