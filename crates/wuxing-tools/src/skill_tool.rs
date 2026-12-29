//! skill 工具（镜像 Python `wuxing/tools/skill_tool.py`）：
//! load_skill（分页/附件第三层/路径守卫）、search_skills、install_skill（确认门状态机）。
use std::collections::BTreeSet;
use std::path::{Path, PathBuf};

use crate::skills::SkillRegistry;
use crate::tools::ToolResult;

pub const SKILL_FILE_MAX_BYTES: u64 = 1_048_576;
pub const SKILL_LOAD_LIMIT_CAP: i64 = 60000;
pub const ALLOW_LABEL: &str = "允许安装";

#[derive(Clone, Debug, Default)]
pub struct InstallSkillState {
    pending: Vec<(String, String, String)>, // (pid, name, hash)
    approved: Vec<String>,
    seq: i64,
}

#[derive(Clone, Debug, Default)]
pub struct InstallArgs {
    pub name: String,
    pub description: String,
    pub content: String,
    pub scripts: Vec<(String, String)>,
    pub reason: String,
}

pub fn py_repr(s: &str) -> String {
    crate::skills::py_repr_str(s)
}

pub fn slice_with_hint(text: &str, offset: usize, limit: usize) -> (String, Option<String>) {
    let chars: Vec<char> = text.chars().collect();
    let total = chars.len();
    if total == 0 {
        return (String::new(), None);
    }
    if offset >= total {
        return (
            String::new(),
            Some(format!("（offset={offset} 已超过总长度 {total} 字符）")),
        );
    }
    let end_raw = (offset + limit).min(total);
    let chunk: String = chars[offset..end_raw].iter().collect();
    let end = offset + chunk.chars().count();
    if end >= total {
        if offset > 0 {
            return (
                chunk,
                Some(format!(
                    "（已显示 {}-{} / 共 {total} 字符；已到末尾）",
                    offset + 1,
                    end
                )),
            );
        }
        return (chunk, None);
    }
    (
        chunk,
        Some(format!(
            "…（已截断：共 {total} 字符，已显示 {}-{}；用 offset={} 继续读取，limit 可调）",
            offset + 1,
            end,
            end
        )),
    )
}

fn home_dir() -> Option<PathBuf> {
    for key in ["USERPROFILE", "HOME"] {
        if let Ok(v) = std::env::var(key) {
            if !v.is_empty() {
                return Some(PathBuf::from(v));
            }
        }
    }
    None
}

fn py_str_value(v: &serde_json::Value) -> String {
    match v {
        serde_json::Value::String(s) => s.clone(),
        serde_json::Value::Null => "None".to_string(),
        serde_json::Value::Bool(b) => {
            if *b {
                "True".to_string()
            } else {
                "False".to_string()
            }
        }
        other => other.to_string(),
    }
}

pub fn load_disabled() -> BTreeSet<String> {
    let mut out: BTreeSet<String> = BTreeSet::new();
    let home = match home_dir() {
        Some(h) => h,
        None => return out,
    };
    let new_path = home
        .join(".wuxing")
        .join("state")
        .join("skills")
        .join("disabled.json");
    let legacy = home.join(".wuxing").join("skills-disabled.json");
    let path = if new_path.exists() { new_path } else { legacy };
    let text = match std::fs::read_to_string(&path) {
        Ok(t) => t,
        Err(_) => return out,
    };
    let v: serde_json::Value = match serde_json::from_str(&text) {
        Ok(v) => v,
        Err(_) => return out,
    };
    if let Some(arr) = v.get("names").and_then(|n| n.as_array()) {
        for n in arr {
            let s = py_str_value(n).trim().to_string();
            if !s.is_empty() {
                out.insert(s);
            }
        }
    }
    out
}

pub fn safe_skill_file(skill_dir: &Path, rel: &str) -> Result<PathBuf, String> {
    let raw = rel.trim().replace('\\', "/");
    if raw.is_empty() || raw.starts_with('/') || raw.contains(':') {
        return Err(format!(
            "load_skill: 非法文件路径（仅允许技能目录内相对路径）：{}",
            py_repr(rel)
        ));
    }
    let parts: Vec<&str> = raw
        .split('/')
        .filter(|p| !p.is_empty() && *p != ".")
        .collect();
    if parts.is_empty() || parts.iter().any(|p| *p == "..") {
        return Err(format!(
            "load_skill: 非法文件路径（不得含 ..）：{}",
            py_repr(rel)
        ));
    }
    let root = crate::workspace::resolve_relative(skill_dir, ".");
    let resolved = crate::workspace::resolve_relative(&root, &parts.join("/"));
    if resolved != root && !resolved.starts_with(&root) {
        return Err(format!(
            "load_skill: 非法文件路径（越界）：{}",
            py_repr(rel)
        ));
    }
    if !resolved.is_file() {
        return Err(format!("load_skill: 文件不存在：{}", py_repr(rel)));
    }
    Ok(resolved)
}

pub fn load_skill(
    reg: &SkillRegistry,
    skill_name: &str,
    file: Option<&str>,
    offset: i64,
    limit: Option<i64>,
    max_chars: i64,
) -> ToolResult {
    if skill_name.is_empty() {
        return ToolResult::error("load_skill", "load_skill: skill_name 必填");
    }
    if load_disabled().contains(skill_name) {
        return ToolResult::error(
            "load_skill",
            format!("load_skill: 技能已停用：{skill_name}"),
        );
    }
    if let Some(info) = reg.find(skill_name) {
        if !info.model_invocable {
            return ToolResult::error(
                "load_skill",
                format!("load_skill: 技能不可由模型调用（model_invocable=false）：{skill_name}"),
            );
        }
    }
    let detail = match reg.get_detail(skill_name) {
        Some(d) => d,
        None => {
            return ToolResult::error(
                "load_skill",
                format!("load_skill: 未找到技能 {skill_name}"),
            )
        }
    };
    let off: usize = if offset < 0 { 0 } else { offset as usize };
    let lim_raw: i64 = match limit {
        Some(l) => l,
        None => {
            if max_chars != 0 {
                max_chars
            } else {
                12000
            }
        }
    };
    let lim: usize = lim_raw.clamp(1, SKILL_LOAD_LIMIT_CAP) as usize;
    let path_str = detail.path.to_string_lossy().to_string();
    let body_budget: usize = if limit.is_none() && max_chars != 0 {
        max_chars.max(1) as usize
    } else {
        lim
    };
    if let Some(file) = file {
        if !file.is_empty() {
            let target = match safe_skill_file(&detail.path, file) {
                Ok(t) => t,
                Err(e) => return ToolResult::error("load_skill", e),
            };
            let size = std::fs::metadata(&target).map(|m| m.len()).unwrap_or(0);
            if size > SKILL_FILE_MAX_BYTES {
                return ToolResult::error(
                    "load_skill",
                    format!(
                        "load_skill: 文件过大（>{SKILL_FILE_MAX_BYTES} 字节）：{file}"
                    ),
                );
            }
            let text = match std::fs::read_to_string(&target) {
                Ok(t) => t.replace("\r\n", "\n").replace('\r', "\n"),
                Err(e) => {
                    return ToolResult::error(
                        "load_skill",
                        format!("load_skill: 读取失败 {file}：OSError: {e}"),
                    )
                }
            };
            let (chunk, hint) = slice_with_hint(&text, off, lim);
            let head = format!(
                "[技能文件] {}（技能 {skill_name}；共 {} 字符）",
                file.trim(),
                text.chars().count()
            );
            let mut lines: Vec<String> = vec![head];
            if !path_str.is_empty() {
                lines.push(format!("[技能目录] {path_str}"));
            }
            lines.push(chunk);
            if let Some(h) = hint {
                lines.push(h);
            }
            let joined = lines
                .into_iter()
                .filter(|x| !x.is_empty())
                .collect::<Vec<_>>()
                .join("\n\n");
            return ToolResult::ok("load_skill", joined);
        }
    }
    let (chunk, hint) = slice_with_hint(&detail.content, off, body_budget);
    let mut meta: Vec<String> = Vec::new();
    if !path_str.is_empty() {
        meta.push(format!("[技能目录] {path_str}"));
    }
    if !detail.scripts.is_empty() {
        let mut parts: Vec<String> = Vec::new();
        for script in &detail.scripts {
            if !path_str.is_empty() {
                let full = Path::new(&path_str)
                    .join("scripts")
                    .join(script)
                    .to_string_lossy()
                    .to_string();
                parts.push(format!("scripts/{script}（{full}）"));
            } else {
                parts.push(format!("scripts/{script}"));
            }
        }
        meta.push(format!("（脚本：{}）", parts.join("、")));
    }
    for key in ["references", "assets", "templates", "examples"] {
        if let Some(files) = detail.aux.get(key) {
            if !files.is_empty() {
                meta.push(format!("[{key}] {}", files.join("、")));
            }
        }
    }
    let mut out = chunk;
    if let Some(h) = hint {
        out.push_str("\n\n");
        out.push_str(&h);
    }
    if !meta.is_empty() {
        out.push_str("\n\n");
        out.push_str(&meta.join("\n"));
    }
    ToolResult::ok("load_skill", out)
}

pub fn search_skills_tool(reg: &SkillRegistry, query: &str, limit: i64) -> ToolResult {
    let raw = if limit != 0 { limit } else { 5 };
    let lim = raw.clamp(1, 10) as usize;
    let disabled = load_disabled();
    let rows = crate::skills::search_skills(reg, query, lim, &disabled);
    let q = query.trim();
    if rows.is_empty() {
        return ToolResult::ok(
            "search_skills",
            format!(
                "未找到匹配技能（查询：{q}）——可用 load_skill 查看现有技能，或用 find-skill 发现新技能"
            ),
        );
    }
    let mut lines: Vec<String> = vec![format!(
        "找到 {} 个技能（用 load_skill(skill_name) 读全文）：",
        rows.len()
    )];
    for row in &rows {
        let mut desc = row.description.clone();
        if desc.chars().count() > 200 {
            desc = desc.chars().take(200).collect::<String>() + "…";
        }
        lines.push(format!("- {}: {desc}", row.name));
    }
    ToolResult::ok("search_skills", lines.join("\n"))
}

fn json_str(s: &str) -> String {
    serde_json::to_string(&serde_json::Value::String(s.to_string()))
        .unwrap_or_else(|_| "\"\"".to_string())
}

pub fn install_hash(name: &str, content: &str, scripts: &[(String, String)]) -> String {
    let mut sorted = scripts.to_vec();
    sorted.sort_by(|a, b| a.0.cmp(&b.0));
    let mut parts: Vec<String> = Vec::new();
    for (k, v) in &sorted {
        parts.push(format!("{}: {}", json_str(k), json_str(v)));
    }
    let payload = format!(
        "{{\"content\": {}, \"name\": {}, \"scripts\": {{{}}}}}",
        json_str(content),
        json_str(name),
        parts.join(", ")
    );
    crate::sandbox::sha256_hex(&payload)[..16].to_string()
}

pub fn validate_install_inputs(name: &str, sk_md: &str) -> Result<(), String> {
    if name.is_empty() || sk_md.is_empty() {
        return Err("install_skill: name 与 SKILL.md 内容必填".to_string());
    }
    let nm = name.trim();
    if nm == "." || nm == ".." || nm.contains('/') || nm.contains('\\') {
        return Err(format!(
            "install_skill: 非法技能名 {}（不得含路径分隔符/相对路径）",
            py_repr(nm)
        ));
    }
    if !crate::skills::valid_name(nm) {
        return Err(format!(
            "install_skill: 非法技能名 {}（须 kebab-case，≤{}）",
            py_repr(nm),
            crate::skills::NAME_MAX
        ));
    }
    let fm = match crate::skills::parse_frontmatter(sk_md) {
        Some(f) => f,
        None => return Err("install_skill: SKILL.md 缺少合法 frontmatter".to_string()),
    };
    let (errors, _warnings) = crate::skills::validate_skill_fields(&fm);
    if !errors.is_empty() {
        return Err(format!("install_skill: {}", errors.join("；")));
    }
    let fm_name = fm
        .get("name")
        .map(|s| s.trim().to_string())
        .unwrap_or_default();
    if fm_name != nm {
        return Err(format!(
            "install_skill: frontmatter name 与安装参数不一致（{} != {}）",
            py_repr(&fm_name),
            py_repr(nm)
        ));
    }
    Ok(())
}

pub fn install_skill_to_dir(
    user_dir: &Path,
    name: &str,
    sk_md: &str,
    scripts: &[(String, String)],
) -> std::io::Result<PathBuf> {
    use std::io::Write;
    let target = user_dir.join(name);
    std::fs::create_dir_all(&target)?;
    std::fs::write(target.join("SKILL.md"), sk_md.as_bytes())?;
    if !scripts.is_empty() {
        let sdir = target.join("scripts");
        std::fs::create_dir_all(&sdir)?;
        for (sname, scontent) in scripts {
            let mut f = std::fs::File::create(sdir.join(sname))?;
            f.write_all(scontent.as_bytes())?;
        }
    }
    Ok(target)
}

impl InstallSkillState {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn resolve(&mut self, pending_id: &str, approved: bool) -> serde_json::Value {
        if let Some(pos) = self.pending.iter().position(|p| p.0 == pending_id) {
            let (_pid, name, hash) = self.pending.remove(pos);
            if approved {
                self.approved.push(hash);
            }
            return serde_json::json!({
                "resolved": true,
                "approved": approved,
                "name": name
            });
        }
        serde_json::json!({"resolved": false, "reason": "unknown_pending"})
    }
}

pub fn install_skill_execute(
    reg: &SkillRegistry,
    state: &mut InstallSkillState,
    args: &InstallArgs,
) -> ToolResult {
    let nm = args.name.trim().to_string();
    let sk_md = args.content.clone();
    let mut script_map: std::collections::BTreeMap<String, String> =
        std::collections::BTreeMap::new();
    for (k, v) in &args.scripts {
        script_map.insert(k.clone(), v.clone());
    }
    if let Err(e) = validate_install_inputs(&nm, &sk_md) {
        return ToolResult::error("install_skill", e);
    }
    if let Some(existing) = reg.find(&nm) {
        return ToolResult::error(
            "install_skill",
            format!(
                "install_skill: 同名技能已存在（{nm}；路径 {}）——请换名或先卸载",
                existing.path.to_string_lossy()
            ),
        );
    }
    let scripts_vec: Vec<(String, String)> = script_map.into_iter().collect();
    let h = install_hash(&nm, &sk_md, &scripts_vec);
    if let Some(pos) = state.approved.iter().position(|x| x == &h) {
        state.approved.remove(pos);
        let user_dir = match &reg.user_dir {
            Some(d) => d.clone(),
            None => {
                return ToolResult::error("install_skill", "install_skill: 技能注册表未装配")
            }
        };
        return match install_skill_to_dir(&user_dir, &nm, &sk_md, &scripts_vec) {
            Ok(path) => ToolResult::ok(
                "install_skill",
                format!(
                    "已安装技能 {nm} → {}（注册表立即可见；再用 load_skill 查看或 search_skills 检索）",
                    path.to_string_lossy()
                ),
            ),
            Err(e) => ToolResult::error("install_skill", format!("install_skill: OSError: {e}")),
        };
    }
    if !state.pending.iter().any(|p| p.2 == h) {
        state.seq += 1;
        let pid = format!("ski-{h}-{}", state.seq);
        state.pending.push((pid, nm.clone(), h.clone()));
    }
    ToolResult {
        status: "needs_answer".to_string(),
        content: format!(
            "[skill] 安装待确认：{nm}（尚未写入——等待用户选择 「{ALLOW_LABEL}」或「拒绝」；允许后用相同参数再次调用 install_skill 即可完成安装）"
        ),
        error: String::new(),
        tool_name: "install_skill".to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::skills::SkillRegistry;
    use std::sync::atomic::{AtomicUsize, Ordering};

    static SEQ: AtomicUsize = AtomicUsize::new(0);

    struct Tmp {
        base: PathBuf,
    }

    impl Drop for Tmp {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.base);
        }
    }

    fn tmp(tag: &str) -> Tmp {
        let seq = SEQ.fetch_add(1, Ordering::SeqCst);
        let mut base = std::env::temp_dir();
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        base.push(format!("wuxing-skilltool-{tag}-{}-{nanos}-{seq}", std::process::id()));
        std::fs::create_dir_all(&base).unwrap();
        Tmp { base }
    }

    fn write_skill(root: &Path, name: &str, fm: &str, body: &str, extra: &[(&str, &str)]) {
        let dir = root.join(name);
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("SKILL.md"), format!("---\n{fm}\n---\n{body}")).unwrap();
        for (rel, content) in extra {
            let p = dir.join(rel);
            std::fs::create_dir_all(p.parent().unwrap()).unwrap();
            std::fs::write(p, content).unwrap();
        }
    }

    fn reg_for(t: &Tmp) -> SkillRegistry {
        let user = t.base.join("user");
        std::fs::create_dir_all(&user).unwrap();
        SkillRegistry {
            user_dir: Some(user),
            ..SkillRegistry::default()
        }
    }

    #[test]
    fn slice_with_hint_cases() {
        assert_eq!(slice_with_hint("", 0, 10), ("".to_string(), None));
        assert_eq!(
            slice_with_hint("abc", 5, 10),
            ("".to_string(), Some("（offset=5 已超过总长度 3 字符）".to_string()))
        );
        assert_eq!(
            slice_with_hint("abcdef", 0, 3),
            (
                "abc".to_string(),
                Some("…（已截断：共 6 字符，已显示 1-3；用 offset=3 继续读取，limit 可调）".to_string())
            )
        );
        assert_eq!(
            slice_with_hint("abcdef", 3, 10),
            ("def".to_string(), Some("（已显示 4-6 / 共 6 字符；已到末尾）".to_string()))
        );
        assert_eq!(slice_with_hint("abc", 0, 10), ("abc".to_string(), None));
    }

    #[test]
    fn load_skill_body_meta_and_paging() {
        let t = tmp("load");
        let reg = reg_for(&t);
        let user = reg.user_dir.clone().unwrap();
        write_skill(
            &user,
            "demo",
            "name: demo\ndescription: 演示技能",
            "正文",
            &[("references/guide.md", "GUIDE-CONTENT"), ("scripts/helper.py", "print(1)")],
        );
        write_skill(&user, "big", "name: big\ndescription: 大技能", &"A".repeat(20000), &[]);
        write_skill(&user, "off", "name: off\ndescription: x\nmodel_invocable: false", "x", &[]);

        let r = load_skill(&reg, "demo", None, 0, None, 12000);
        assert_eq!(r.status, "ok", "{}", r.error);
        let dir = user.join("demo");
        let expected_meta = format!(
            "[技能目录] {}\n（脚本：scripts/helper.py（{}））\n[references] references/guide.md",
            dir.to_string_lossy(),
            dir.join("scripts").join("helper.py").to_string_lossy()
        );
        assert!(r.content.contains("正文"), "{}", r.content);
        assert!(r.content.ends_with(&expected_meta), "{}", r.content);

        let r2 = load_skill(&reg, "big", None, 0, None, 12000);
        assert_eq!(r2.status, "ok");
        assert!(r2.content.contains("已截断") && r2.content.contains("offset=12000"));
        let r3 = load_skill(&reg, "big", None, 12000, None, 12000);
        assert!(r3.content.contains("已到末尾"), "{}", r3.content);

        let rf = load_skill(&reg, "demo", Some("references/guide.md"), 0, None, 12000);
        assert_eq!(rf.status, "ok");
        assert!(rf.content.starts_with(&format!(
            "[技能文件] references/guide.md（技能 demo；共 13 字符）"
        )), "{}", rf.content);
        assert!(rf.content.contains("GUIDE-CONTENT"));

        for (bad, expect) in [
            ("../secret.txt", "load_skill: 非法文件路径（不得含 ..）：'../secret.txt'"),
            ("/etc/passwd", "load_skill: 非法文件路径（仅允许技能目录内相对路径）：'/etc/passwd'"),
            ("..\\\\x.txt", "load_skill: 非法文件路径（不得含 ..）：'..\\\\\\\\x.txt'"),
            ("references/../../x", "load_skill: 非法文件路径（不得含 ..）：'references/../../x'"),
        ] {
            let e = load_skill(&reg, "demo", Some(bad), 0, None, 12000);
            assert_eq!(e.status, "error", "bad={bad}");
            assert_eq!(e.error, expect, "bad={bad}");
        }
        let missing = load_skill(&reg, "demo", Some("references/nope.md"), 0, None, 12000);
        assert_eq!(missing.error, "load_skill: 文件不存在：'references/nope.md'");

        assert_eq!(load_skill(&reg, "", None, 0, None, 12000).error, "load_skill: skill_name 必填");
        assert_eq!(
            load_skill(&reg, "off", None, 0, None, 12000).error,
            "load_skill: 技能不可由模型调用（model_invocable=false）：off"
        );
        assert_eq!(
            load_skill(&reg, "nope", None, 0, None, 12000).error,
            "load_skill: 未找到技能 nope"
        );
    }

    #[test]
    fn search_skills_tool_messages() {
        let t = tmp("search");
        let reg = reg_for(&t);
        let user = reg.user_dir.clone().unwrap();
        write_skill(&user, "alpha-tool", "name: alpha-tool\ndescription: Alpha demo tool", "body", &[]);
        write_skill(&user, "beta-tool", "name: beta-tool\ndescription: Beta demo", "body", &[]);
        let r = search_skills_tool(&reg, "alpha", 5);
        assert_eq!(r.status, "ok");
        assert_eq!(r.content, "找到 1 个技能（用 load_skill(skill_name) 读全文）：\n- alpha-tool: Alpha demo tool");
        let none = search_skills_tool(&reg, "zzz", 5);
        assert_eq!(
            none.content,
            "未找到匹配技能（查询：zzz）——可用 load_skill 查看现有技能，或用 find-skill 发现新技能"
        );
        let all = search_skills_tool(&reg, "", 5);
        assert!(all.content.starts_with("找到 2 个技能（用 load_skill(skill_name) 读全文）："));
        assert!(all.content.contains("- alpha-tool: Alpha demo tool\n- beta-tool: Beta demo"));
    }

    #[test]
    fn install_skill_validation_and_confirm_flow() {
        let t = tmp("install");
        let reg = reg_for(&t);
        let user = reg.user_dir.clone().unwrap();
        write_skill(&user, "dup", "name: dup\ndescription: 既有", "x", &[]);
        let mut state = InstallSkillState::new();
        let sk = "---\nname: demo-new\ndescription: 演示技能\n---\n正文";
        let ok_args = InstallArgs {
            name: "demo-new".to_string(),
            description: "演示技能".to_string(),
            content: sk.to_string(),
            scripts: vec![("helper.py".to_string(), "print(2)".to_string())],
            reason: String::new(),
        };

        let empty = install_skill_execute(
            &reg,
            &mut state,
            &InstallArgs { content: String::new(), ..ok_args.clone() },
        );
        assert_eq!(empty.error, "install_skill: name 与 SKILL.md 内容必填");
        let badname = install_skill_execute(
            &reg,
            &mut state,
            &InstallArgs { name: "Bad".to_string(), ..ok_args.clone() },
        );
        assert_eq!(badname.error, "install_skill: 非法技能名 'Bad'（须 kebab-case，≤40）");
        let badsep = install_skill_execute(
            &reg,
            &mut state,
            &InstallArgs { name: "a/b".to_string(), ..ok_args.clone() },
        );
        assert_eq!(
            badsep.error,
            "install_skill: 非法技能名 'a/b'（不得含路径分隔符/相对路径）"
        );
        let nofm = install_skill_execute(
            &reg,
            &mut state,
            &InstallArgs { content: "no fm".to_string(), ..ok_args.clone() },
        );
        assert_eq!(nofm.error, "install_skill: SKILL.md 缺少合法 frontmatter");
        let mismatch = install_skill_execute(
            &reg,
            &mut state,
            &InstallArgs { name: "other-name".to_string(), ..ok_args.clone() },
        );
        assert_eq!(
            mismatch.error,
            "install_skill: frontmatter name 与安装参数不一致（'demo-new' != 'other-name'）"
        );
        let dup = install_skill_execute(
            &reg,
            &mut state,
            &InstallArgs {
                name: "dup".to_string(),
                content: "---\nname: dup\ndescription: x\n---\nbody".to_string(),
                ..ok_args.clone()
            },
        );
        assert_eq!(
            dup.error,
            format!(
                "install_skill: 同名技能已存在（dup；路径 {}）——请换名或先卸载",
                user.join("dup").to_string_lossy()
            )
        );

        let r1 = install_skill_execute(&reg, &mut state, &ok_args);
        assert_eq!(r1.status, "needs_answer");
        assert_eq!(
            r1.content,
            "[skill] 安装待确认：demo-new（尚未写入——等待用户选择 「允许安装」或「拒绝」；允许后用相同参数再次调用 install_skill 即可完成安装）"
        );
        assert!(!user.join("demo-new").exists());
        let r2 = install_skill_execute(&reg, &mut state, &ok_args);
        assert_eq!(r2.status, "needs_answer");
        let h = install_hash("demo-new", sk, &ok_args.scripts);
        let pid = format!("ski-{h}-1");
        assert_eq!(state.resolve("nope", true)["resolved"], false);
        let res = state.resolve(&pid, true);
        assert_eq!(res["resolved"], true);
        assert_eq!(res["approved"], true);
        assert_eq!(res["name"], "demo-new");
        let r3 = install_skill_execute(&reg, &mut state, &ok_args);
        assert_eq!(r3.status, "ok", "{}", r3.error);
        assert!(r3.content.starts_with("已安装技能 demo-new → "));
        assert!(r3.content.ends_with("（注册表立即可见；再用 load_skill 查看或 search_skills 检索）"));
        assert!(user.join("demo-new").join("SKILL.md").is_file());
        assert_eq!(
            std::fs::read_to_string(user.join("demo-new").join("scripts").join("helper.py")).unwrap(),
            "print(2)"
        );
        assert!(reg.find("demo-new").is_some());
    }
}
