//! 截断全文落盘（镜像 Python `wuxing/truncate_dump.py` · G6）。
//! 位置 `<workdir>/.wuxing/truncated/`；命名 `{seq:06d}-{unit}.txt`；≤50 文件 / ≤64MiB。
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};

pub const MAX_FILES: usize = 50;
pub const MAX_BYTES: u64 = 64 * 1024 * 1024;

fn rel_dir(root: &Path) -> PathBuf {
    root.join(".wuxing").join("truncated")
}

pub fn sanitize_unit(unit: &str) -> String {
    let name: String = unit
        .trim()
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '.' || c == '_' || c == '-' {
                c
            } else {
                '_'
            }
        })
        .collect();
    if name.is_empty() {
        "unit".to_string()
    } else {
        name
    }
}

fn entries(dir: &Path) -> Vec<(u64, PathBuf, u64)> {
    let mut out: Vec<(u64, PathBuf, u64)> = Vec::new();
    let rd = match fs::read_dir(dir) {
        Ok(r) => r,
        Err(_) => return out,
    };
    for ent in rd.flatten() {
        let p = ent.path();
        let meta = match fs::metadata(&p) {
            Ok(m) => m,
            Err(_) => continue,
        };
        if !meta.is_file() {
            continue;
        }
        let fname = match p.file_name().and_then(|s| s.to_str()) {
            Some(s) => s.to_string(),
            None => continue,
        };
        let bytes = fname.as_bytes();
        let mut i = 0usize;
        while i < bytes.len() && bytes[i].is_ascii_digit() {
            i += 1;
        }
        if i < 6 || i >= bytes.len() || bytes[i] != b'-' {
            continue;
        }
        let seq: u64 = match fname[..i].parse() {
            Ok(v) => v,
            Err(_) => continue,
        };
        out.push((seq, p, meta.len()));
    }
    out.sort_by_key(|e| e.0);
    out
}

pub fn prune_truncated(workdir: &Path) -> usize {
    let dir = rel_dir(workdir);
    let mut es = entries(&dir);
    let mut removed = 0usize;
    let mut total: u64 = es.iter().map(|e| e.2).sum();
    while !es.is_empty() && (es.len() > MAX_FILES || total > MAX_BYTES) {
        let (_seq, path, size) = es.remove(0);
        if fs::remove_file(&path).is_err() {
            continue;
        }
        total = total.saturating_sub(size);
        removed += 1;
    }
    removed
}

pub fn dump_truncated(workdir: &Path, text: &str, unit: &str) -> Option<String> {
    if text.is_empty() {
        return None;
    }
    let dir = rel_dir(workdir);
    if fs::create_dir_all(&dir).is_err() {
        return None;
    }
    let tail = sanitize_unit(unit);
    for _ in 0..64 {
        let es = entries(&dir);
        let seq = es.last().map(|e| e.0 + 1).unwrap_or(1);
        let fname = format!("{:06}-{tail}.txt", seq);
        let path = dir.join(&fname);
        let mut f = match fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)
        {
            Ok(f) => f,
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(_) => return None,
        };
        if f.write_all(text.as_bytes()).is_err() {
            return None;
        }
        prune_truncated(workdir);
        return Some(format!(".wuxing/truncated/{fname}"));
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    static SEQ: AtomicUsize = AtomicUsize::new(0);

    fn tmp_root(tag: &str) -> std::path::PathBuf {
        let seq = SEQ.fetch_add(1, Ordering::SeqCst);
        let mut p = std::env::temp_dir();
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        p.push(format!("wuxing-trunc-{tag}-{}-{nanos}-{seq}", std::process::id()));
        std::fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn sanitize_mirrors_python() {
        assert_eq!(sanitize_unit(""), "unit");
        assert_eq!(sanitize_unit("a b/c"), "a_b_c");
        assert_eq!(sanitize_unit("unit-1.x_y"), "unit-1.x_y");
        assert_eq!(sanitize_unit("中文"), "__");
    }

    #[test]
    fn dump_increments_and_returns_posix_rel() {
        let root = tmp_root("dump");
        let a = dump_truncated(&root, "abc", "").unwrap();
        assert_eq!(a, ".wuxing/truncated/000001-unit.txt");
        let b = dump_truncated(&root, "def", "u 1").unwrap();
        assert_eq!(b, ".wuxing/truncated/000002-u_1.txt");
        assert_eq!(
            std::fs::read_to_string(root.join(".wuxing/truncated/000001-unit.txt")).unwrap(),
            "abc"
        );
        assert_eq!(dump_truncated(&root, "", ""), None);
    }

    #[test]
    fn prune_keeps_at_most_max_files() {
        let root = tmp_root("prune");
        let dir = root.join(".wuxing/truncated");
        std::fs::create_dir_all(&dir).unwrap();
        for i in 1..=(MAX_FILES + 3) {
            std::fs::write(dir.join(format!("{:06}-unit.txt", i)), "x").unwrap();
        }
        let removed = prune_truncated(&root);
        assert_eq!(removed, 3);
        assert!(!dir.join("000001-unit.txt").exists());
        assert!(dir.join("000004-unit.txt").exists());
    }
}
