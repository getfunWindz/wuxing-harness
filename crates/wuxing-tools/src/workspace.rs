//! 工作区路径守卫（镜像 Python `wuxing/workspace.py::Workspace._safe_path`）。
use std::path::{Component, Path, PathBuf};

const INTERNAL_FILES: [&str; 5] = [
    "reply_cache.json",
    "shape_cache.json",
    "task_state.json",
    "manifest.json",
    "brain_memory.json",
];

#[derive(Clone, Debug)]
pub struct Workspace {
    pub root: PathBuf,
    pub permission_profile: String,
}

impl Workspace {
    pub fn new(root: &Path) -> std::io::Result<Self> {
        std::fs::create_dir_all(root)?;
        let root = resolve_relative(root, ".");
        Ok(Self {
            root,
            permission_profile: "workspace-write".into(),
        })
    }

    pub fn safe_path(&self, path: &str) -> Result<PathBuf, String> {
        if path.is_empty() {
            return Err("empty path".into());
        }
        let target = resolve_relative(&self.root, path);
        if self.permission_profile != "full-access" && !is_within(&target, &self.root) {
            return Err(format!("path escapes workspace: {path}"));
        }
        let rel = target.strip_prefix(&self.root).unwrap_or(target.as_path());
        let parts: Vec<String> = rel
            .components()
            .filter_map(|c| match c {
                Component::Normal(s) => Some(s.to_string_lossy().to_lowercase()),
                _ => None,
            })
            .collect();
        if let Some(idx) = parts.iter().position(|p| p == ".wuxing") {
            let visible = parts.len() > idx + 1
                && (parts[idx + 1] == "truncated" || parts[idx + 1] == "reports");
            if !visible {
                return Err(format!("internal dir hidden: {path}"));
            }
        }
        if let Some(name) = target.file_name().map(|s| s.to_string_lossy().to_lowercase()) {
            if INTERNAL_FILES.iter().any(|f| *f == name) {
                return Err(format!("internal file hidden: {path}"));
            }
        }
        Ok(target)
    }
}

fn normalize_lexical(p: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for comp in p.components() {
        match comp {
            Component::CurDir => {}
            Component::ParentDir => {
                if !out.pop() {
                    out.push("..");
                }
            }
            other => out.push(other.as_os_str()),
        }
    }
    out
}

pub(crate) fn resolve_relative(root: &Path, raw: &str) -> PathBuf {
    let joined = root.join(raw);
    let lex = normalize_lexical(&joined);
    // 最长存在祖先 canonicalize（镜像 os.path.realpath 的符号链接解析）
    let mut tail: Vec<std::ffi::OsString> = Vec::new();
    let mut cur = lex.clone();
    loop {
        if cur.exists() {
            if let Ok(canon) = std::fs::canonicalize(&cur) {
                let mut out = canon;
                for part in tail.iter().rev() {
                    out.push(part);
                }
                return normalize_lexical(&out);
            }
            break;
        }
        match cur.file_name() {
            Some(name) => {
                tail.push(name.to_os_string());
                if !cur.pop() {
                    break;
                }
            }
            None => break,
        }
    }
    lex
}

pub(crate) fn is_within(target: &Path, root: &Path) -> bool {
    let t = target.to_string_lossy().replace('\\', "/").to_lowercase();
    let r = root.to_string_lossy().replace('\\', "/").to_lowercase();
    let r = r.trim_end_matches('/').to_string();
    t == r || t.starts_with(&(r + "/"))
}
