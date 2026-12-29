//! 权限剖面（镜像 Python `wuxing/permissions.py`）：
//! read-only 只保留只读工具（`read=True` 且其余全假；`delegate` 例外恒排除）。
use std::collections::BTreeMap;

pub const READ_ONLY_EXCLUDED: [&str; 1] = ["delegate"];
pub const MUTATING: [&str; 4] = ["write", "execute", "network", "destructive"];
pub const PROFILES: [&str; 3] = ["read-only", "workspace-write", "full-access"];

#[derive(Clone, Debug)]
pub struct ToolPerm {
    pub name: String,
    pub permission: BTreeMap<String, bool>,
}

impl ToolPerm {
    pub fn new(name: &str, pairs: &[(&str, bool)]) -> Self {
        let mut permission = BTreeMap::new();
        for (k, v) in pairs {
            permission.insert((*k).to_string(), *v);
        }
        Self {
            name: name.to_string(),
            permission,
        }
    }
}

pub fn tool_allowed_read_only(tool: &ToolPerm) -> bool {
    if READ_ONLY_EXCLUDED.contains(&tool.name.as_str()) {
        return false;
    }
    if !tool.permission.get("read").copied().unwrap_or(false) {
        return false;
    }
    !MUTATING
        .iter()
        .any(|k| tool.permission.get(*k).copied().unwrap_or(false))
}

pub fn allowed_tools(profile: &str, tools: &[ToolPerm]) -> Vec<String> {
    if profile != "read-only" {
        return tools.iter().map(|t| t.name.clone()).collect();
    }
    tools
        .iter()
        .filter(|t| tool_allowed_read_only(t))
        .map(|t| t.name.clone())
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample() -> Vec<ToolPerm> {
        vec![
            ToolPerm::new("read_file", &[("read", true)]),
            ToolPerm::new("bash", &[("execute", true)]),
            ToolPerm::new("write_file", &[("write", true)]),
            ToolPerm::new("delegate", &[("read", true)]),
            ToolPerm::new("grep", &[("read", true), ("network", false)]),
        ]
    }

    #[test]
    fn read_only_allows_readonly_tools_only() {
        let tools = sample();
        assert_eq!(
            allowed_tools("read-only", &tools),
            vec!["read_file".to_string(), "grep".to_string()]
        );
    }

    #[test]
    fn non_readonly_profiles_keep_all() {
        let tools = sample();
        assert_eq!(allowed_tools("workspace-write", &tools).len(), 5);
        assert_eq!(allowed_tools("full-access", &tools).len(), 5);
    }

    #[test]
    fn mutating_or_missing_read_is_excluded() {
        let tools = vec![
            ToolPerm::new("nothing", &[]),
            ToolPerm::new("write_only", &[("write", true)]),
            ToolPerm::new("read_and_net", &[("read", true), ("network", true)]),
            ToolPerm::new("rd", &[("read", true), ("destructive", false)]),
        ];
        assert_eq!(
            allowed_tools("read-only", &tools),
            vec!["rd".to_string()]
        );
    }
}
