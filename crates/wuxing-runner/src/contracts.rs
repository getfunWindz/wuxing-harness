//! 域契约校验子集（镜像 `wuxing/contracts.py::contract_check` + `wuxing/domains/defaults.py`）。
//!
//! 切片 2 只落 execute / verify 两域用到的判定面：
//! markers 命中 / 产物型域 write_ok 放行 / require_write / require_read /
//! verify 结论锚定（`_last_conclusion`：`结论[^：:\n]{0,8}[：:]\s*["'`（(]*\s*(通过|不通过)`）。
//! JSON schema 校验 / claim & request 软观测 / acceptance 门 / require_run 留后续切片。
use std::path::{Path, PathBuf};

use serde_json::Value;

/// 域规格（`wuxing/protocols.py:DomainDefinition` 子集）。
#[derive(Clone, Copy, Debug)]
pub struct DomainSpec {
    pub domain_id: &'static str,
    pub artifact_kind: &'static str,
    pub success_markers: &'static [&'static str],
    pub require_write: bool,
    pub require_read: bool,
}

pub const EXECUTE: DomainSpec = DomainSpec {
    domain_id: "execute",
    artifact_kind: "result",
    success_markers: &["执行", "完成", "实现", "done", "complete", "finished"],
    require_write: true,
    require_read: false,
};

pub const VERIFY: DomainSpec = DomainSpec {
    domain_id: "verify",
    artifact_kind: "verdict",
    success_markers: &["结论", "通过", "不通过"],
    require_write: false,
    require_read: true,
};

/// 默认域查表（切片 2 只覆盖 execute / verify；其余域留后续切片）。
pub fn default_domain(domain_id: &str) -> Option<DomainSpec> {
    match domain_id {
        "execute" => Some(EXECUTE),
        "verify" => Some(VERIFY),
        _ => None,
    }
}

/// 产物（`wuxing/protocols.py:Artifact` 子集）。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Artifact {
    pub path: String,
    pub kind: String,
    pub producer_unit: String,
}

/// 单元结果（`wuxing/protocols.py:UnitResult` 子集）。
#[derive(Clone, Debug)]
pub struct UnitResult {
    pub unit_id: String,
    pub domain_id: String,
    /// `ok` | `failed`
    pub status: String,
    pub artifacts: Vec<Artifact>,
    pub deliverables: Vec<String>,
    pub verdict_fail: bool,
    pub error: Option<String>,
    /// 本单元最后一轮助手文本（镜像 `UnitResult.reply`）。
    pub reply: String,
    /// T1 原始消息增量（assistant_text / tool_result；带 `_t1_kind` 内部键）。
    pub t1_delta: Vec<Value>,
}

/// 结论锚定（镜像 `_last_conclusion`；取最后一次出现；无 → None）。
pub fn last_conclusion(text: &str) -> Option<String> {
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len();
    let mut last: Option<String> = None;
    let mut i = 0usize;
    while i + 1 < n {
        if chars[i] == '结' && chars[i + 1] == '论' {
            let mut j = i + 2;
            let mut k = 0usize;
            let mut colon: Option<usize> = None;
            while j < n && k <= 8 {
                let c = chars[j];
                if c == '：' || c == ':' {
                    colon = Some(j);
                    break;
                }
                if c == '\n' {
                    break;
                }
                j += 1;
                k += 1;
            }
            if let Some(cj) = colon {
                let mut m = cj + 1;
                while m < n
                    && (chars[m].is_whitespace()
                        || matches!(chars[m], '"' | '\'' | '`' | '（' | '('))
                {
                    m += 1;
                }
                let head: String = chars[m..].iter().take(3).collect();
                if head.starts_with("不通过") {
                    last = Some("不通过".to_string());
                } else if head.starts_with("通过") {
                    last = Some("通过".to_string());
                }
            }
        }
        i += 1;
    }
    last
}

/// 相对路径归一/守卫：拒绝对路径、盘符、`..` 逃逸；`\\` → `/`；去 `./`。
pub fn norm_rel_path(raw: &str) -> Option<String> {
    let s = raw.trim().replace('\\', "/");
    if s.is_empty() || s.starts_with('/') {
        return None;
    }
    let bytes = s.as_bytes();
    if bytes.len() >= 2 && bytes[1] == b':' {
        return None;
    }
    let mut parts: Vec<&str> = Vec::new();
    for part in s.split('/') {
        if part.is_empty() || part == "." {
            continue;
        }
        if part == ".." {
            return None;
        }
        parts.push(part);
    }
    if parts.is_empty() {
        None
    } else {
        Some(parts.join("/"))
    }
}

/// 工作区安全路径（越界/非法 → None）。
pub fn safe_join(root: &Path, rel: &str) -> Option<PathBuf> {
    norm_rel_path(rel).map(|norm| root.join(norm))
}

/// 写工作区文件（自动建父目录）；返回写入字节数。
pub fn write_workspace_file(root: &Path, rel: &str, content: &str) -> Result<usize, String> {
    let path = safe_join(root, rel).ok_or_else(|| format!("路径越界/非法：{rel}"))?;
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("创建目录失败：{e}"))?;
    }
    std::fs::write(&path, content.as_bytes()).map_err(|e| format!("写入失败：{e}"))?;
    Ok(content.as_bytes().len())
}

/// 读工作区文件（读不到/越界 → None）。
pub fn read_workspace_file(root: &Path, rel: &str) -> Option<String> {
    let path = safe_join(root, rel)?;
    std::fs::read_to_string(path).ok()
}

fn fallback_result_text(domain: DomainSpec, logs: &[String], deliverables: &[String]) -> String {
    let dels = if deliverables.is_empty() {
        "（无）".to_string()
    } else {
        deliverables
            .iter()
            .map(|p| format!("`{p}`"))
            .collect::<Vec<_>>()
            .join("、")
    };
    let tool_lines: Vec<String> = logs
        .iter()
        .filter(|x| {
            x.starts_with("[tool") || x.starts_with("[guard") || x.starts_with("[warn")
        })
        .map(|x| x.chars().take(200).collect::<String>())
        .collect();
    let tail = if tool_lines.len() > 12 {
        &tool_lines[tool_lines.len() - 12..]
    } else {
        &tool_lines[..]
    };
    let mut out = format!(
        "# 交付摘要（模型无收口文本——自动生成）\n\n- 域：{}\n- 交付物：{}\n- 工具链（尾部摘录）：\n",
        domain.domain_id, dels
    );
    for line in tail {
        out.push_str(&format!("  - {line}\n"));
    }
    out
}

/// 域契约校验（镜像 `contract_check` 的切片 2 子集）；通过 → `Some(UnitResult)`（并写收口产物）。
pub fn contract_check(
    domain: DomainSpec,
    out: &str,
    unit_id: &str,
    write_ok: bool,
    read_ok: bool,
    deliverables: &[String],
    logs: &[String],
    workspace: Option<&Path>,
) -> Option<UnitResult> {
    if domain.success_markers.is_empty() {
        return None;
    }
    let mut passed = domain.success_markers.iter().any(|m| out.contains(m));
    if !passed && write_ok && matches!(domain.artifact_kind, "plan" | "result") {
        passed = true;
    }
    if passed {
        if domain.require_write && !write_ok {
            passed = false;
        }
        if domain.require_read && !read_ok {
            passed = false;
        }
    }
    if !passed {
        return None;
    }
    let verdict_fail = if domain.domain_id == "verify" {
        last_conclusion(out).map(|c| c == "不通过").unwrap_or(false)
    } else {
        false
    };
    let kind = domain.artifact_kind;
    let path = format!("{unit_id}-{kind}.md");
    let artifact = Artifact {
        path: path.clone(),
        kind: kind.to_string(),
        producer_unit: unit_id.to_string(),
    };
    if let Some(ws) = workspace {
        let content = if out.trim().is_empty() {
            fallback_result_text(domain, logs, deliverables)
        } else {
            out.trim().to_string()
        };
        let _ = write_workspace_file(ws, &path, &content);
    }
    Some(UnitResult {
        unit_id: unit_id.to_string(),
        domain_id: domain.domain_id.to_string(),
        status: "ok".to_string(),
        artifacts: vec![artifact],
        deliverables: Vec::new(),
        verdict_fail,
        error: None,
        reply: String::new(),
        t1_delta: Vec::new(),
    })
}
