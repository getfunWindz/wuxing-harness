//! `extension.toml` manifest 解析/校验 + 组件 import 静态对拍（B4 契约定稿）。
use crate::{API_VERSION, CAP_IMPORTS, HOST_INTERFACES_ALWAYS};

/// `description` 上限（字符数）。
pub const DESCRIPTION_MAX_CHARS: usize = 200;

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Capabilities {
    pub fs_read_roots: Vec<String>,
    pub fs_write_roots: Vec<String>,
    pub net_http_hosts: Vec<String>,
    pub exec: bool,
    pub env_read: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Manifest {
    pub name: String,
    pub version: String,
    pub api_version: String,
    pub description: String,
    pub capabilities: Capabilities,
}

impl Manifest {
    /// 解析 `extension.toml`（TOML 子集：顶层键值 + `[capabilities]`）并校验。
    pub fn parse(text: &str) -> Result<Manifest, String> {
        let mut top: Vec<(String, Tv)> = Vec::new();
        let mut caps: Vec<(String, Tv)> = Vec::new();
        let mut section: Option<&str> = None;
        for raw_line in text.lines() {
            let line = strip_comment(raw_line).trim().to_string();
            if line.is_empty() {
                continue;
            }
            if line.starts_with('[') {
                if !line.ends_with(']') || line.len() < 3 {
                    return Err(format!("非法段头：{line}"));
                }
                let name = &line[1..line.len() - 1];
                if name != "capabilities" {
                    return Err(format!("未知段：[{name}]"));
                }
                if section.is_some() {
                    return Err(format!("重复段：[{name}]"));
                }
                section = Some("capabilities");
                continue;
            }
            let eq = line
                .find('=')
                .ok_or_else(|| format!("非法行（缺 =）：{line}"))?;
            let key = line[..eq].trim().to_string();
            if key.is_empty()
                || !key
                    .chars()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_')
            {
                return Err(format!("非法键名：{key}"));
            }
            let value = parse_value(line[eq + 1..].trim())?;
            let map = if section.is_some() { &mut caps } else { &mut top };
            if map.iter().any(|(k, _)| *k == key) {
                return Err(format!("重复键：{key}"));
            }
            map.push((key, value));
        }

        for (k, _) in &top {
            if !matches!(k.as_str(), "name" | "version" | "api_version" | "description") {
                return Err(format!("未知字段：{k}"));
            }
        }
        let get = |map: &[(String, Tv)], key: &str| -> Option<Tv> {
            map.iter().find(|(k, _)| k == key).map(|(_, v)| v.clone())
        };
        let req_str = |map: &[(String, Tv)], key: &str| -> Result<String, String> {
            match get(map, key) {
                None => Err(format!("缺少必填字段：{key}")),
                Some(Tv::Str(s)) => Ok(s),
                Some(_) => Err(format!("字段 {key} 类型错误（需字符串）")),
            }
        };
        let opt_str = |map: &[(String, Tv)], key: &str| -> Result<String, String> {
            match get(map, key) {
                None => Ok(String::new()),
                Some(Tv::Str(s)) => Ok(s),
                Some(_) => Err(format!("字段 {key} 类型错误（需字符串）")),
            }
        };
        let name = req_str(&top, "name")?;
        let version = req_str(&top, "version")?;
        let api_version = req_str(&top, "api_version")?;
        let description = opt_str(&top, "description")?;

        if !valid_name(&name) {
            return Err(format!(
                "非法扩展名：'{name}'（需 ^[a-z][a-z0-9-]{{0,40}}$）"
            ));
        }
        if !valid_version(&version) {
            return Err(format!("非法版本号：'{version}'（需三段式 semver）"));
        }
        if api_version != API_VERSION {
            return Err(format!(
                "api_version 不支持：'{api_version}'（需 {API_VERSION}）"
            ));
        }
        if description.chars().count() > DESCRIPTION_MAX_CHARS {
            return Err(format!("description 超 {DESCRIPTION_MAX_CHARS} 字符上限"));
        }

        let list_field = |map: &[(String, Tv)], key: &str| -> Result<Vec<String>, String> {
            match get(map, key) {
                None => Ok(Vec::new()),
                Some(Tv::List(items)) => Ok(items),
                Some(_) => Err(format!("字段 {key} 类型错误（需字符串数组）")),
            }
        };
        for (k, v) in &caps {
            match k.as_str() {
                "fs_read_roots" | "fs_write_roots" | "net_http_hosts" | "env_read" => {
                    if !matches!(v, Tv::List(_)) {
                        return Err(format!("字段 {k} 类型错误（需字符串数组）"));
                    }
                }
                "exec" => {
                    if !matches!(v, Tv::Bool(_)) {
                        return Err(format!("字段 {k} 类型错误（需布尔）"));
                    }
                }
                other => return Err(format!("未知能力字段：{other}")),
            }
        }
        let fs_read_roots = list_field(&caps, "fs_read_roots")?;
        let fs_write_roots = list_field(&caps, "fs_write_roots")?;
        let env_read = list_field(&caps, "env_read")?;
        let net_raw = list_field(&caps, "net_http_hosts")?;
        let exec = matches!(get(&caps, "exec"), Some(Tv::Bool(true)));

        for root in fs_read_roots.iter().chain(fs_write_roots.iter()) {
            if !valid_fs_root(root) {
                return Err(format!(
                    "非法 fs 根：'{root}'（需包内相对路径，不含 ..）"
                ));
            }
        }
        let mut net_http_hosts = Vec::new();
        for raw in net_raw {
            let host = normalize_host(&raw);
            if !valid_host(&host) {
                return Err(format!("非法 net.http 主机：'{raw}'"));
            }
            net_http_hosts.push(host);
        }
        for key in &env_read {
            if !valid_env_key(key) {
                return Err(format!("非法 env.read 键名：'{key}'"));
            }
        }
        Ok(Manifest {
            name,
            version,
            api_version,
            description,
            capabilities: Capabilities {
                fs_read_roots,
                fs_write_roots,
                net_http_hosts,
                exec,
                env_read,
            },
        })
    }

    /// 已声明能力 id（按 `CAP_IMPORTS` 顺序）。
    pub fn capability_ids(&self) -> Vec<&'static str> {
        let c = &self.capabilities;
        let mut out = Vec::new();
        if !c.fs_read_roots.is_empty() {
            out.push("fs.read");
        }
        if !c.fs_write_roots.is_empty() {
            out.push("fs.write");
        }
        if !c.net_http_hosts.is_empty() {
            out.push("net.http");
        }
        if c.exec {
            out.push("exec");
        }
        if !c.env_read.is_empty() {
            out.push("env.read");
        }
        out
    }

    /// 已声明能力对应的宿主导入接口 id。
    pub fn required_imports(&self) -> Vec<&'static str> {
        let caps = self.capability_ids();
        CAP_IMPORTS
            .iter()
            .filter(|(c, _)| caps.contains(c))
            .map(|(_, iface)| *iface)
            .collect()
    }
}

/// 静态对拍：组件实际 import 的宿主接口必须属于常开接口或 manifest 已声明能力。
pub fn check_imports(manifest: &Manifest, imports: &[String]) -> Result<(), String> {
    let granted = manifest.required_imports();
    for id in imports {
        if HOST_INTERFACES_ALWAYS.contains(&id.as_str()) || granted.contains(&id.as_str()) {
            continue;
        }
        if let Some((cap, _)) = CAP_IMPORTS.iter().find(|(_, iface)| *iface == id.as_str()) {
            return Err(format!("能力未声明：{cap}（组件导入 {id}）"));
        }
        return Err(format!("未知宿主接口：{id}"));
    }
    Ok(())
}

#[derive(Clone, Debug)]
enum Tv {
    Str(String),
    Bool(bool),
    List(Vec<String>),
}

fn strip_comment(line: &str) -> String {
    let mut out = String::new();
    let mut quote: Option<char> = None;
    let mut escaped = false;
    for ch in line.chars() {
        if let Some(q) = quote {
            out.push(ch);
            if escaped {
                escaped = false;
            } else if ch == '\\' && q == '"' {
                escaped = true;
            } else if ch == q {
                quote = None;
            }
            continue;
        }
        if ch == '#' {
            break;
        }
        if ch == '"' || ch == '\'' {
            quote = Some(ch);
        }
        out.push(ch);
    }
    out
}

fn parse_quoted(raw: &str) -> Result<String, String> {
    let chars: Vec<char> = raw.chars().collect();
    if chars.len() < 2 {
        return Err(format!("非法字符串：{raw}"));
    }
    if chars[0] == '\'' {
        if *chars.last().unwrap() != '\'' || chars[1..chars.len() - 1].contains(&'\'') {
            return Err(format!("非法字符串：{raw}"));
        }
        return Ok(chars[1..chars.len() - 1].iter().collect());
    }
    if chars[0] != '"' || *chars.last().unwrap() != '"' {
        return Err(format!("非法字符串：{raw}"));
    }
    let mut out = String::new();
    let mut i = 1;
    while i < chars.len() - 1 {
        let c = chars[i];
        if c == '\\' {
            i += 1;
            if i >= chars.len() - 1 {
                return Err(format!("非法字符串：{raw}"));
            }
            match chars[i] {
                'n' => out.push('\n'),
                't' => out.push('\t'),
                '"' => out.push('"'),
                '\\' => out.push('\\'),
                other => return Err(format!("不支持的转义：\\{other}")),
            }
        } else if c == '"' {
            return Err(format!("非法字符串：{raw}"));
        } else {
            out.push(c);
        }
        i += 1;
    }
    Ok(out)
}

fn parse_value(raw: &str) -> Result<Tv, String> {
    if raw.is_empty() {
        return Err("值不能为空".to_string());
    }
    if raw == "true" {
        return Ok(Tv::Bool(true));
    }
    if raw == "false" {
        return Ok(Tv::Bool(false));
    }
    if raw.starts_with('"') || raw.starts_with('\'') {
        return Ok(Tv::Str(parse_quoted(raw)?));
    }
    if let Some(inner) = raw.strip_prefix('[').and_then(|s| s.strip_suffix(']')) {
        let mut items = Vec::new();
        let chars: Vec<char> = inner.chars().collect();
        let mut i = 0;
        loop {
            while i < chars.len() && chars[i].is_whitespace() {
                i += 1;
            }
            if i >= chars.len() {
                break;
            }
            if chars[i] == ',' {
                i += 1;
                continue;
            }
            let q = chars[i];
            if q != '"' && q != '\'' {
                return Err(format!("非法数组元素：{inner}"));
            }
            let start = i;
            i += 1;
            let mut escaped = false;
            while i < chars.len() {
                let c = chars[i];
                if escaped {
                    escaped = false;
                } else if c == '\\' && q == '"' {
                    escaped = true;
                } else if c == q {
                    break;
                }
                i += 1;
            }
            if i >= chars.len() {
                return Err(format!("非法数组元素：{inner}"));
            }
            i += 1;
            let token: String = chars[start..i].iter().collect();
            items.push(parse_quoted(&token)?);
        }
        return Ok(Tv::List(items));
    }
    Err(format!("不支持的值：{raw}"))
}

fn valid_name(s: &str) -> bool {
    let mut it = s.chars();
    match it.next() {
        Some(c) if c.is_ascii_lowercase() => {}
        _ => return false,
    }
    s.len() <= 41 && s.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
}

fn valid_version(s: &str) -> bool {
    let (core, tail) = match s.find(|c| c == '-' || c == '+') {
        Some(i) => (&s[..i], Some(&s[i + 1..])),
        None => (s, None),
    };
    let parts: Vec<&str> = core.split('.').collect();
    if parts.len() != 3
        || !parts
            .iter()
            .all(|p| !p.is_empty() && p.chars().all(|c| c.is_ascii_digit()))
    {
        return false;
    }
    if let Some(tail) = tail {
        if tail.is_empty()
            || !tail
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || c == '.' || c == '-')
        {
            return false;
        }
    }
    true
}

fn valid_fs_root(root: &str) -> bool {
    if root.is_empty() || root.starts_with('/') || root.starts_with('\\') {
        return false;
    }
    let bytes = root.as_bytes();
    if bytes.len() >= 2 && bytes[1] == b':' {
        return false;
    }
    !root.replace('\\', "/").split('/').any(|seg| seg == "..")
}

fn normalize_host(raw: &str) -> String {
    raw.trim().to_lowercase().trim_end_matches('.').to_string()
}

fn valid_host(host: &str) -> bool {
    if host.is_empty() || host.len() > 253 {
        return false;
    }
    if !host
        .chars()
        .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '.' || c == '-')
    {
        return false;
    }
    host.split('.')
        .all(|l| !l.is_empty() && !l.starts_with('-') && !l.ends_with('-'))
}

fn valid_env_key(key: &str) -> bool {
    let mut it = key.chars();
    match it.next() {
        Some(c) if c.is_ascii_alphabetic() || c == '_' => {}
        _ => return false,
    }
    key.chars()
        .all(|c| c.is_ascii_alphanumeric() || c == '_')
}

#[cfg(test)]
mod tests {
    use super::*;

    const DEMO: &str = r#"
# 示例扩展
name = "wuxing-demo"
version = "0.1.0"
api_version = "wuxing:extension@1"
description = "示例扩展"

[capabilities]
fs_read_roots = ["data"]
"#;

    #[test]
    fn parse_demo_and_capabilities() {
        let m = Manifest::parse(DEMO).unwrap();
        assert_eq!(m.name, "wuxing-demo");
        assert_eq!(m.version, "0.1.0");
        assert_eq!(m.api_version, API_VERSION);
        assert_eq!(m.description, "示例扩展");
        assert_eq!(m.capabilities.fs_read_roots, vec!["data".to_string()]);
        assert!(m.capabilities.net_http_hosts.is_empty());
        assert!(!m.capabilities.exec);
        assert_eq!(m.capability_ids(), vec!["fs.read"]);
        assert_eq!(m.required_imports(), vec!["wuxing:extension/fs-read@1.0.0"]);
    }

    #[test]
    fn empty_capabilities_when_section_absent() {
        let m = Manifest::parse(
            "name = \"a\"\nversion = \"1.0.0\"\napi_version = \"wuxing:extension@1\"\n",
        )
        .unwrap();
        assert_eq!(m.capability_ids(), Vec::<&str>::new());
        assert_eq!(m.required_imports(), Vec::<&str>::new());
        assert_eq!(m.description, "");
    }

    #[test]
    fn all_capabilities_and_imports() {
        let text = r#"
name = "full-ext"
version = "1.2.3"
api_version = "wuxing:extension@1"
description = 'x'

[capabilities]
fs_read_roots = ["data", "docs"]
fs_write_roots = ["out"]
net_http_hosts = ["API.Example.com", "example.org."]
exec = true
env_read = ["MY_VAR", "_X1"]
"#;
        let m = Manifest::parse(text).unwrap();
        assert_eq!(
            m.capabilities.net_http_hosts,
            vec!["api.example.com".to_string(), "example.org".to_string()]
        );
        assert_eq!(
            m.capability_ids(),
            vec!["fs.read", "fs.write", "net.http", "exec", "env.read"]
        );
        assert_eq!(m.required_imports().len(), 5);
    }

    #[test]
    fn name_errors() {
        for bad in ["", "Upper", "a_b", "1abc", &"a".repeat(42)] {
            let text = format!(
                "name = \"{bad}\"\nversion = \"1.0.0\"\napi_version = \"wuxing:extension@1\"\n"
            );
            let err = Manifest::parse(&text).unwrap_err();
            assert!(err.contains("非法扩展名"), "{bad:?} -> {err}");
        }
        let ok = "a".repeat(41);
        let text = format!(
            "name = \"{ok}\"\nversion = \"1.0.0\"\napi_version = \"wuxing:extension@1\"\n"
        );
        assert!(Manifest::parse(&text).is_ok());
    }

    #[test]
    fn required_fields_and_versions() {
        let err = Manifest::parse("version = \"1.0.0\"\n").unwrap_err();
        assert_eq!(err, "缺少必填字段：name");
        let err = Manifest::parse("name = \"a\"\n").unwrap_err();
        assert_eq!(err, "缺少必填字段：version");
        let err = Manifest::parse("name = \"a\"\nversion = \"1.0.0\"\n").unwrap_err();
        assert_eq!(err, "缺少必填字段：api_version");
        for bad in ["1.0", "", "v1.0.0", "1.0.0.0", "1.x.0"] {
            let text = format!(
                "name = \"a\"\nversion = \"{bad}\"\napi_version = \"wuxing:extension@1\"\n"
            );
            let err = Manifest::parse(&text).unwrap_err();
            assert!(err.contains("非法版本号"), "{bad:?} -> {err}");
        }
        let text = "name = \"a\"\nversion = \"1.0.0-beta.1\"\napi_version = \"wuxing:extension@1\"\n";
        assert!(Manifest::parse(text).is_ok());
        let bad_api = "name = \"a\"\nversion = \"1.0.0\"\napi_version = \"wuxing:extension@2\"\n";
        let err = Manifest::parse(bad_api).unwrap_err();
        assert_eq!(err, "api_version 不支持：'wuxing:extension@2'（需 wuxing:extension@1）");
    }

    #[test]
    fn unknown_and_duplicate_keys() {
        let base = "name = \"a\"\nversion = \"1.0.0\"\napi_version = \"wuxing:extension@1\"\n";
        let err = Manifest::parse(&format!("{base}extra = \"x\"\n")).unwrap_err();
        assert_eq!(err, "未知字段：extra");
        let err = Manifest::parse(&format!("{base}[capabilities]\nnet = [\"x\"]\n")).unwrap_err();
        assert_eq!(err, "未知能力字段：net");
        let err = Manifest::parse("[other]\nx = 1\n").unwrap_err();
        assert!(err.contains("未知段"), "{err}");
        let err = Manifest::parse(&format!("{base}name = \"b\"\n")).unwrap_err();
        assert_eq!(err, "重复键：name");
        let err = Manifest::parse(&format!("{base}[capabilities]\nexec = \"yes\"\n")).unwrap_err();
        assert!(err.contains("类型"), "{err}");
    }

    #[test]
    fn description_limit_and_escapes() {
        let long = "字".repeat(201);
        let text = format!(
            "name = \"a\"\nversion = \"1.0.0\"\napi_version = \"wuxing:extension@1\"\ndescription = \"{long}\"\n"
        );
        let err = Manifest::parse(&text).unwrap_err();
        assert_eq!(err, "description 超 200 字符上限");
        let text = "name = \"a\"\nversion = \"1.0.0\"\napi_version = \"wuxing:extension@1\"\ndescription = \"a\\\"b\\n\\t\\\\c\"\n";
        let m = Manifest::parse(text).unwrap();
        assert_eq!(m.description, "a\"b\n\t\\c");
    }

    #[test]
    fn capability_value_validation() {
        let base = "name = \"a\"\nversion = \"1.0.0\"\napi_version = \"wuxing:extension@1\"\n";
        for bad in ["/abs", "C:/x", "a/../b", "..", ""] {
            let text = format!("{base}[capabilities]\nfs_read_roots = [\"{bad}\"]\n");
            let err = Manifest::parse(&text).unwrap_err();
            assert!(err.contains("非法 fs 根"), "{bad:?} -> {err}");
        }
        for bad in ["http://x", "x:8080", "a b", "a/b", "-x", ""] {
            let text = format!("{base}[capabilities]\nnet_http_hosts = [\"{bad}\"]\n");
            let err = Manifest::parse(&text).unwrap_err();
            assert!(err.contains("非法 net.http 主机"), "{bad:?} -> {err}");
        }
        for bad in ["1ABC", "A-B", ""] {
            let text = format!("{base}[capabilities]\nenv_read = [\"{bad}\"]\n");
            let err = Manifest::parse(&text).unwrap_err();
            assert!(err.contains("非法 env.read 键名"), "{bad:?} -> {err}");
        }
    }

    #[test]
    fn check_imports_static_review() {
        let m = Manifest::parse(DEMO).unwrap();
        let s = |v: &[&str]| v.iter().map(|x| x.to_string()).collect::<Vec<_>>();
        assert!(check_imports(&m, &s(&[])).is_ok());
        assert!(check_imports(
            &m,
            &s(&["wuxing:extension/log@1.0.0", "wuxing:extension/clock@1.0.0"])
        )
        .is_ok());
        assert!(check_imports(&m, &s(&["wuxing:extension/fs-read@1.0.0"])).is_ok());
        let err = check_imports(&m, &s(&["wuxing:extension/fs-write@1.0.0"])).unwrap_err();
        assert_eq!(
            err,
            "能力未声明：fs.write（组件导入 wuxing:extension/fs-write@1.0.0）"
        );
        let err = check_imports(&m, &s(&["wasi:filesystem/types@0.2.0"])).unwrap_err();
        assert_eq!(err, "未知宿主接口：wasi:filesystem/types@0.2.0");
    }

    #[test]
    fn schema_file_matches_contract() {
        let raw = include_str!("../manifest.schema.json");
        let v: serde_json::Value = serde_json::from_str(raw).expect("schema 不是合法 JSON");
        assert_eq!(v["properties"]["api_version"]["const"], API_VERSION);
        assert_eq!(
            v["properties"]["name"]["pattern"],
            "^[a-z][a-z0-9-]{0,40}$"
        );
        assert_eq!(
            v["properties"]["description"]["maxLength"],
            DESCRIPTION_MAX_CHARS
        );
        assert!(HOST_INTERFACES_ALWAYS[0].contains("/log@"));
        let caps: Vec<&str> = CAP_IMPORTS.iter().map(|(c, _)| *c).collect();
        assert_eq!(caps.len(), 5);
    }
}
