//! Skill 注册表最小面（镜像 Python `wuxing/skills.py`）：
//! 双层扫描（user/project/builtin/agents）/ frontmatter 解析 / 字段校验 /
//! 调用策略 fail-closed / allowed-tools / 详情 + aux 清单 / search_skills 打分。
use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};

pub const NAME_MAX: usize = 40;
pub const DESCRIPTION_MAX: usize = 500;
pub const AUX_DIRS: [&str; 4] = ["references", "assets", "templates", "examples"];
pub const AUX_MAX_FILES: usize = 50;

#[derive(Clone, Debug, Default)]
pub struct SkillRegistry {
    pub user_dir: Option<PathBuf>,
    pub project_dir: Option<PathBuf>,
    pub builtin_dir: Option<PathBuf>,
    pub user_agents_dir: Option<PathBuf>,
    pub project_agents_dir: Option<PathBuf>,
}

#[derive(Clone, Debug)]
pub struct SkillEntry {
    pub name: String,
    pub description: String,
    pub level: String,
    pub path: PathBuf,
    pub scripts: Vec<String>,
    pub model_invocable: bool,
    pub user_invocable: bool,
    pub policy_error: String,
    pub allowed_tools: Vec<String>,
}

#[derive(Clone, Debug)]
pub struct SkillDetail {
    pub name: String,
    pub content: String,
    pub scripts: Vec<String>,
    pub path: PathBuf,
    pub aux: BTreeMap<String, Vec<String>>,
}

#[derive(Clone, Debug)]
pub struct SearchRow {
    pub name: String,
    pub description: String,
    pub score: f64,
}

pub fn py_repr_str(s: &str) -> String {
    let has_single = s.contains('\'');
    let has_double = s.contains('"');
    let quote = if has_single && !has_double { '"' } else { '\'' };
    let mut out = String::new();
    out.push(quote);
    for ch in s.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

fn read_text_lf(path: &Path) -> Option<String> {
    let raw = std::fs::read_to_string(path).ok()?;
    Some(raw.replace("\r\n", "\n").replace('\r', "\n"))
}

pub fn valid_name(name: &str) -> bool {
    let chars: Vec<char> = name.chars().collect();
    if chars.is_empty() || chars.len() > NAME_MAX {
        return false;
    }
    let first_ok = chars[0].is_ascii_lowercase() || chars[0].is_ascii_digit();
    first_ok
        && chars
            .iter()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || *c == '-')
}

pub fn parse_frontmatter(text: &str) -> Option<BTreeMap<String, String>> {
    if !text.starts_with("---") {
        return None;
    }
    let rest = &text[3..];
    let nl = rest.find('\n')?;
    if !rest[..nl].chars().all(|c| c.is_whitespace()) {
        return None;
    }
    let body_start = 3 + nl + 1;
    let bytes = text.as_bytes();
    let mut idx = body_start;
    let mut closing_start: Option<usize> = None;
    while idx <= text.len() {
        if text[idx..].starts_with("---") {
            let mut j = idx + 3;
            while j < bytes.len() && (bytes[j] == b' ' || bytes[j] == b'\t' || bytes[j] == b'\r') {
                j += 1;
            }
            if j >= bytes.len() || bytes[j] == b'\n' {
                closing_start = Some(idx);
                break;
            }
        }
        match text[idx..].find('\n') {
            Some(k) => idx = idx + k + 1,
            None => break,
        }
    }
    let cs = closing_start?;
    if cs < body_start {
        return None;
    }
    let mut body_end = cs;
    if body_end > body_start && bytes[body_end - 1] == b'\n' {
        body_end -= 1;
    }
    let fm_text = &text[body_start..body_end];
    let mut fm = BTreeMap::new();
    for raw_line in fm_text.split('\n') {
        let line = raw_line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let (k, v) = line.split_once(':')?;
        let v = v.trim().trim_matches(|c| c == '"' || c == '\'').to_string();
        fm.insert(k.trim().to_string(), v);
    }
    Some(fm)
}

pub fn validate_skill_fields(fm: &BTreeMap<String, String>) -> (Vec<String>, Vec<String>) {
    let mut errors = Vec::new();
    let mut warnings = Vec::new();
    let name = fm.get("name").map(|s| s.as_str()).unwrap_or("").trim().to_string();
    if name.is_empty() {
        errors.push("name 必填".to_string());
    } else if !valid_name(&name) {
        errors.push(format!(
            "name 非法（须 kebab-case，≤{NAME_MAX}）：{}",
            py_repr_str(&name)
        ));
    }
    let desc = fm
        .get("description")
        .map(|s| s.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    if desc.is_empty() {
        errors.push("description 必填".to_string());
    } else if desc.chars().count() > DESCRIPTION_MAX {
        warnings.push(format!(
            "description 超长（{}>{DESCRIPTION_MAX}，索引截断显示）",
            desc.chars().count()
        ));
    }
    let level = fm.get("level").map(|s| s.as_str()).unwrap_or("").trim().to_string();
    if !level.is_empty() && level != "domain" && level != "fragment" {
        warnings.push(format!(
            "level 非法（{}）——回落 fragment",
            py_repr_str(&level)
        ));
    }
    if fm.contains_key("allowed-tools") && parse_allowed_tools(fm).is_empty() {
        warnings.push("allowed-tools 为空（忽略）".to_string());
    }
    (errors, warnings)
}

fn parse_bool(value: &str) -> Option<bool> {
    match value.trim().to_lowercase().as_str() {
        "true" => Some(true),
        "false" => Some(false),
        _ => None,
    }
}

pub fn parse_invocation(fm: &BTreeMap<String, String>) -> (bool, bool, String) {
    let mut m = true;
    let mut u = true;
    let mut errs: Vec<String> = Vec::new();
    for key in ["model_invocable", "user_invocable"] {
        if let Some(v) = fm.get(key) {
            match parse_bool(v) {
                Some(b) => {
                    if key == "model_invocable" {
                        m = b;
                    } else {
                        u = b;
                    }
                }
                None => errs.push(format!("{key}={} 非法", py_repr_str(v.trim()))),
            }
        }
    }
    if !errs.is_empty() {
        m = false;
        u = false;
    }
    (m, u, errs.join("；"))
}

pub fn parse_allowed_tools(fm: &BTreeMap<String, String>) -> Vec<String> {
    let mut raw = fm
        .get("allowed-tools")
        .map(|s| s.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    if raw.starts_with('[') && raw.ends_with(']') && raw.len() >= 2 {
        raw = raw[1..raw.len() - 1].to_string();
    }
    let mut out: Vec<String> = Vec::new();
    for part in raw.split(',') {
        let name = part.trim().trim_matches(|c| c == '"' || c == '\'').to_string();
        if !name.is_empty() && !out.contains(&name) {
            out.push(name);
        }
    }
    out
}

fn list_aux_files(skill_dir: &Path) -> BTreeMap<String, Vec<String>> {
    let mut out: BTreeMap<String, Vec<String>> = BTreeMap::new();
    for sub in AUX_DIRS {
        let d = skill_dir.join(sub);
        if !d.is_dir() {
            continue;
        }
        let mut files: Vec<String> = Vec::new();
        collect_files(&d, skill_dir, &mut files);
        files.sort();
        files.truncate(AUX_MAX_FILES);
        if !files.is_empty() {
            out.insert(sub.to_string(), files);
        }
    }
    out
}

fn collect_files(dir: &Path, skill_dir: &Path, out: &mut Vec<String>) {
    let rd = match std::fs::read_dir(dir) {
        Ok(r) => r,
        Err(_) => return,
    };
    let mut entries: Vec<PathBuf> = rd.flatten().map(|e| e.path()).collect();
    entries.sort();
    for p in entries {
        if p.is_dir() {
            collect_files(&p, skill_dir, out);
        } else if p.is_file() {
            if let Ok(rel) = p.strip_prefix(skill_dir) {
                out.push(rel.to_string_lossy().replace('\\', "/"));
            }
        }
    }
}

impl SkillRegistry {
    fn dirs(&self) -> Vec<&PathBuf> {
        let mut v: Vec<&PathBuf> = Vec::new();
        if let Some(d) = &self.builtin_dir {
            v.push(d);
        }
        if let Some(d) = &self.user_dir {
            v.push(d);
        }
        if let Some(d) = &self.user_agents_dir {
            v.push(d);
        }
        if let Some(d) = &self.project_dir {
            v.push(d);
        }
        if let Some(d) = &self.project_agents_dir {
            v.push(d);
        }
        v
    }

    fn parse_skill_dir(skill_dir: &Path) -> Option<SkillEntry> {
        let sp = skill_dir.join("SKILL.md");
        if !sp.exists() {
            return None;
        }
        let text = read_text_lf(&sp)?;
        let fm = parse_frontmatter(&text)?;
        let (errors, _warnings) = validate_skill_fields(&fm);
        if !errors.is_empty() {
            return None;
        }
        let (m, u, policy_error) = parse_invocation(&fm);
        let mut level = fm
            .get("level")
            .map(|s| s.as_str())
            .unwrap_or("")
            .trim()
            .to_string();
        if level != "domain" && level != "fragment" {
            level = "fragment".to_string();
        }
        let mut scripts: Vec<String> = Vec::new();
        let sd = skill_dir.join("scripts");
        if sd.is_dir() {
            if let Ok(rd) = std::fs::read_dir(&sd) {
                for e in rd.flatten() {
                    if e.path().is_file() {
                        if let Some(n) = e.file_name().to_str() {
                            scripts.push(n.to_string());
                        }
                    }
                }
            }
            scripts.sort();
        }
        Some(SkillEntry {
            name: fm.get("name").map(|s| s.trim().to_string()).unwrap_or_default(),
            description: fm
                .get("description")
                .map(|s| s.trim().to_string())
                .unwrap_or_default(),
            level,
            path: skill_dir.to_path_buf(),
            scripts,
            model_invocable: m,
            user_invocable: u,
            policy_error,
            allowed_tools: parse_allowed_tools(&fm),
        })
    }

    pub fn index(&self) -> Vec<SkillEntry> {
        let mut idx: Vec<SkillEntry> = Vec::new();
        for d in self.dirs() {
            if !d.exists() {
                continue;
            }
            let rd = match std::fs::read_dir(d) {
                Ok(r) => r,
                Err(_) => continue,
            };
            let mut dirs: Vec<PathBuf> = rd
                .flatten()
                .map(|e| e.path())
                .filter(|p| p.is_dir())
                .collect();
            dirs.sort_by(|a, b| a.file_name().cmp(&b.file_name()));
            for skill_dir in dirs {
                if let Some(info) = Self::parse_skill_dir(&skill_dir) {
                    if let Some(pos) = idx.iter().position(|e| e.name == info.name) {
                        idx[pos] = info;
                    } else {
                        idx.push(info);
                    }
                }
            }
        }
        idx
    }

    pub fn get_detail(&self, name: &str) -> Option<SkillDetail> {
        let info = self.find(name)?;
        let content = read_text_lf(&info.path.join("SKILL.md"))?;
        let aux = list_aux_files(&info.path);
        Some(SkillDetail {
            name: name.to_string(),
            content,
            scripts: info.scripts,
            path: info.path,
            aux,
        })
    }

    pub fn find(&self, name: &str) -> Option<SkillEntry> {
        self.index().into_iter().rev().find(|e| e.name == name)
    }
}

fn tokens(text: &str) -> BTreeSet<String> {
    let low = text.to_lowercase();
    let mut cur = String::new();
    let mut out: BTreeSet<String> = BTreeSet::new();
    for ch in low.chars() {
        if ch.is_alphanumeric() {
            cur.push(ch);
        } else if !cur.is_empty() {
            out.insert(std::mem::take(&mut cur));
        }
    }
    if !cur.is_empty() {
        out.insert(cur);
    }
    out
}

pub fn search_skills(
    reg: &SkillRegistry,
    query: &str,
    limit: usize,
    disabled: &BTreeSet<String>,
) -> Vec<SearchRow> {
    let idx = reg.index();
    let lim = limit.clamp(1, 10);
    let q = tokens(query);
    let ql = query.trim().to_lowercase();
    let mut rows: Vec<SearchRow> = Vec::new();
    for info in &idx {
        if disabled.contains(&info.name) || !info.model_invocable {
            continue;
        }
        let desc = info.description.clone();
        if q.is_empty() && ql.is_empty() {
            rows.push(SearchRow {
                name: info.name.clone(),
                description: desc,
                score: 0.0,
            });
            continue;
        }
        let body_full = read_text_lf(&info.path.join("SKILL.md")).unwrap_or_default();
        let body: String = body_full.chars().take(50000).collect();
        let mut score = 3 * q.intersection(&tokens(&info.name)).count() as i64
            + 2 * q.intersection(&tokens(&desc)).count() as i64
            + q.intersection(&tokens(&body)).count() as i64;
        if !ql.is_empty() {
            if info.name.to_lowercase().contains(&ql) {
                score += 5;
            }
            if desc.to_lowercase().contains(&ql) {
                score += 3;
            }
            if body.to_lowercase().contains(&ql) {
                score += 1;
            }
        }
        if score > 0 {
            rows.push(SearchRow {
                name: info.name.clone(),
                description: desc,
                score: score as f64,
            });
        }
    }
    rows.sort_by(|a, b| {
        b.score
            .partial_cmp(&a.score)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| a.name.cmp(&b.name))
    });
    rows.truncate(lim);
    rows
}

#[cfg(test)]
mod tests {
    use super::*;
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
        base.push(format!("wuxing-skills-{tag}-{}-{nanos}-{seq}", std::process::id()));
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

    #[test]
    fn frontmatter_parsing() {
        let fm = parse_frontmatter("---\nname: demo\ndescription: \"演示\"\n# c\n---\nbody").unwrap();
        assert_eq!(fm.get("name").map(|s| s.as_str()), Some("demo"));
        assert_eq!(fm.get("description").map(|s| s.as_str()), Some("演示"));
        assert!(parse_frontmatter("no frontmatter").is_none());
        assert!(parse_frontmatter("---\nname demo\n---\nbody").is_none());
    }

    #[test]
    fn field_validation_and_invocation() {
        let mut fm = BTreeMap::new();
        fm.insert("name".to_string(), "Bad_Name".to_string());
        let (errs, warns) = validate_skill_fields(&fm);
        assert_eq!(errs, vec!["name 非法（须 kebab-case，≤40）：'Bad_Name'".to_string(), "description 必填".to_string()]);
        assert!(warns.is_empty());

        let mut fm2 = BTreeMap::new();
        fm2.insert("name".to_string(), "ok-name".to_string());
        fm2.insert("description".to_string(), "x".repeat(501));
        fm2.insert("level".to_string(), "weird".to_string());
        fm2.insert("allowed-tools".to_string(), String::new());
        let (errs2, warns2) = validate_skill_fields(&fm2);
        assert!(errs2.is_empty());
        assert_eq!(
            warns2,
            vec![
                "description 超长（501>500，索引截断显示）".to_string(),
                "level 非法（'weird'）——回落 fragment".to_string(),
                "allowed-tools 为空（忽略）".to_string(),
            ]
        );

        let mut fm3 = BTreeMap::new();
        fm3.insert("model_invocable".to_string(), "yes".to_string());
        fm3.insert("user_invocable".to_string(), "false".to_string());
        let (m, u, err) = parse_invocation(&fm3);
        assert!(!m && !u);
        assert_eq!(err, "model_invocable='yes' 非法");
        let (m2, u2, err2) = parse_invocation(&BTreeMap::new());
        assert!(m2 && u2 && err2.is_empty());

        let mut fm4 = BTreeMap::new();
        fm4.insert("allowed-tools".to_string(), "[a, \"b\", a]".to_string());
        assert_eq!(parse_allowed_tools(&fm4), vec!["a".to_string(), "b".to_string()]);
    }

    #[test]
    fn index_detail_and_project_override() {
        let t = tmp("index");
        let user = t.base.join("user");
        let project = t.base.join("proj");
        write_skill(
            &user,
            "demo",
            "name: demo\ndescription: 演示技能",
            "正文",
            &[("references/guide.md", "GUIDE"), ("scripts/helper.py", "print(1)")],
        );
        write_skill(&user, "broken", "not-frontmatter", "", &[]);
        let dir = user.join("broken");
        std::fs::write(dir.join("SKILL.md"), "no frontmatter").unwrap();
        write_skill(&user, "same", "name: same\ndescription: user", "u", &[]);
        write_skill(&project, "same", "name: same\ndescription: project", "p", &[]);
        let reg = SkillRegistry {
            user_dir: Some(user.clone()),
            project_dir: Some(project.clone()),
            ..SkillRegistry::default()
        };
        let idx = reg.index();
        let names: Vec<&str> = idx.iter().map(|e| e.name.as_str()).collect();
        assert_eq!(names, vec!["demo", "same"]);
        let same = reg.find("same").unwrap();
        assert_eq!(same.description, "project");
        let detail = reg.get_detail("demo").unwrap();
        assert_eq!(detail.scripts, vec!["helper.py".to_string()]);
        assert_eq!(detail.aux.get("references").unwrap(), &vec!["references/guide.md".to_string()]);
        assert!(detail.content.contains("正文"));
    }

    #[test]
    fn search_scoring_filters_and_order() {
        let t = tmp("search");
        let user = t.base.join("user");
        write_skill(&user, "alpha-tool", "name: alpha-tool\ndescription: Alpha demo tool", "body", &[]);
        write_skill(&user, "beta-tool", "name: beta-tool\ndescription: Beta demo", "body", &[]);
        write_skill(&user, "off-tool", "name: off-tool\ndescription: Alpha\nmodel_invocable: false", "x", &[]);
        let reg = SkillRegistry {
            user_dir: Some(user),
            ..SkillRegistry::default()
        };
        let none = BTreeSet::new();
        let rows = search_skills(&reg, "", 5, &none);
        let names: Vec<&str> = rows.iter().map(|r| r.name.as_str()).collect();
        assert_eq!(names, vec!["alpha-tool", "beta-tool"]);
        let rows = search_skills(&reg, "alpha", 5, &none);
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0].name, "alpha-tool");
        assert!(rows[0].score > 0.0);
        let mut dis = BTreeSet::new();
        dis.insert("alpha-tool".to_string());
        let rows = search_skills(&reg, "alpha", 5, &dis);
        assert!(rows.is_empty());
        assert_eq!(search_skills(&reg, "zzz", 5, &none).len(), 0);
    }
}
