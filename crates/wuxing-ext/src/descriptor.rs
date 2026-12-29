//! `register()` 注册描述 JSON 的解析与校验（契约 §5）。
use serde_json::{Map, Value};

/// 工具权限 5 键（缺省全 False）。
pub const TOOL_PERMISSION_KEYS: [&str; 5] =
    ["read", "write", "execute", "network", "destructive"];

/// 钩子事件名：`wuxing/events.py` 32 个事件类 + `ToolCallRequested`（extensions.py）。
pub const HOOK_EVENT_NAMES: [&str; 33] = [
    "UnitStarted",
    "UnitDone",
    "UnitAutoRetry",
    "ArtifactWritten",
    "TaskDone",
    "TaskCancelled",
    "ProgressReport",
    "UnitNeedsConfirm",
    "UnitNeedsAnswer",
    "QuestionAnswered",
    "UnitStateChanged",
    "UnitConfirmed",
    "SafetyBlocked",
    "FscAudit",
    "FscSwitch",
    "PlanReused",
    "ContextManifestReady",
    "UnitReasoning",
    "UnitReasoningDelta",
    "UnitSummary",
    "UsageUpdated",
    "NeedsDesign",
    "DesignPhaseChanged",
    "MapWritten",
    "DecisionTicketChanged",
    "SpecWritten",
    "ImplTicketChanged",
    "SubagentStarted",
    "SubagentStopped",
    "PreCompact",
    "PostCompact",
    "UserPromptSubmit",
    "ToolCallRequested",
];

/// 工具权限剖面（缺省全 False）。
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Permission {
    pub read: bool,
    pub write: bool,
    pub execute: bool,
    pub network: bool,
    pub destructive: bool,
}

impl Permission {
    pub fn all_false(&self) -> bool {
        *self == Permission::default()
    }

    /// 5 键布尔映射（与 `wuxing-tools::permissions::ToolPerm` 同形）。
    pub fn to_map(&self) -> std::collections::BTreeMap<String, bool> {
        let mut m = std::collections::BTreeMap::new();
        m.insert("read".to_string(), self.read);
        m.insert("write".to_string(), self.write);
        m.insert("execute".to_string(), self.execute);
        m.insert("network".to_string(), self.network);
        m.insert("destructive".to_string(), self.destructive);
        m
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct ToolDesc {
    pub name: String,
    pub description: String,
    pub input_schema: Value,
    pub permission: Permission,
    pub domains: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct HookDesc {
    pub event: String,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PromptSegmentDesc {
    pub text: String,
    pub domains: Vec<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct CommandArgDesc {
    pub name: String,
    pub label: String,
    pub ty: String,
    pub required: bool,
    pub default: Option<Value>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct CommandDesc {
    pub name: String,
    pub description: String,
    pub args: Vec<CommandArgDesc>,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct RegisterDescriptor {
    pub tools: Vec<ToolDesc>,
    pub hooks: Vec<HookDesc>,
    pub prompt_segments: Vec<PromptSegmentDesc>,
    pub commands: Vec<CommandDesc>,
}

/// 解析并校验 `register()` 返回的注册描述 JSON（任一失败 = 整扩展 broken）。
pub fn validate_descriptor(raw: &str) -> Result<RegisterDescriptor, String> {
    let value: Value =
        serde_json::from_str(raw).map_err(|e| format!("注册描述 JSON 解析失败：{e}"))?;
    let obj = value
        .as_object()
        .ok_or_else(|| "注册描述必须是 JSON 对象".to_string())?;

    let tools = match obj.get("tools") {
        None => Vec::new(),
        Some(Value::Array(items)) => {
            let mut out = Vec::with_capacity(items.len());
            for (i, item) in items.iter().enumerate() {
                out.push(parse_tool(item).map_err(|e| format!("tools[{i}]：{e}"))?);
            }
            out
        }
        Some(_) => return Err("注册描述字段 tools 类型错误（需数组）".to_string()),
    };
    let hooks = match obj.get("hooks") {
        None => Vec::new(),
        Some(Value::Array(items)) => {
            let mut out = Vec::with_capacity(items.len());
            for (i, item) in items.iter().enumerate() {
                out.push(parse_hook(item).map_err(|e| format!("hooks[{i}]：{e}"))?);
            }
            out
        }
        Some(_) => return Err("注册描述字段 hooks 类型错误（需数组）".to_string()),
    };
    let prompt_segments = match obj.get("prompt_segments") {
        None => Vec::new(),
        Some(Value::Array(items)) => {
            let mut out = Vec::with_capacity(items.len());
            for (i, item) in items.iter().enumerate() {
                out.push(parse_segment(item).map_err(|e| format!("prompt_segments[{i}]：{e}"))?);
            }
            out
        }
        Some(_) => return Err("注册描述字段 prompt_segments 类型错误（需数组）".to_string()),
    };
    let commands = match obj.get("commands") {
        None => Vec::new(),
        Some(Value::Array(items)) => {
            let mut out = Vec::with_capacity(items.len());
            for (i, item) in items.iter().enumerate() {
                out.push(parse_command(item).map_err(|e| format!("commands[{i}]：{e}"))?);
            }
            out
        }
        Some(_) => return Err("注册描述字段 commands 类型错误（需数组）".to_string()),
    };
    Ok(RegisterDescriptor {
        tools,
        hooks,
        prompt_segments,
        commands,
    })
}

fn parse_tool(item: &Value) -> Result<ToolDesc, String> {
    let obj = item
        .as_object()
        .ok_or_else(|| "工具描述必须是 JSON 对象".to_string())?;
    let name = match obj.get("name") {
        Some(Value::String(s)) => s.clone(),
        Some(_) => return Err("工具 name 类型错误（需字符串）".to_string()),
        None => return Err("缺少工具 name".to_string()),
    };
    if !valid_tool_name(&name) {
        return Err(format!(
            "非法工具名：'{name}'（需 ^[a-z][a-z0-9_-]{{0,40}}$）"
        ));
    }
    let description = match obj.get("description") {
        None => String::new(),
        Some(Value::String(s)) => s.clone(),
        Some(_) => return Err(format!("工具 {name} description 类型错误（需字符串）")),
    };
    let input_schema = match obj.get("input_schema") {
        None => Value::Object(Map::new()),
        Some(Value::Object(m)) => Value::Object(m.clone()),
        Some(_) => return Err(format!("工具 {name} input_schema 类型错误（需对象）")),
    };
    let permission = match obj.get("permission") {
        None => Permission::default(),
        Some(Value::Object(m)) => parse_permission(m, &name)?,
        Some(_) => return Err(format!("工具 {name} permission 类型错误（需对象）")),
    };
    let domains = match obj.get("domains") {
        None => vec!["execute".to_string()],
        Some(Value::Array(items)) => {
            let mut out = Vec::with_capacity(items.len());
            for d in items {
                match d {
                    Value::String(s) => out.push(s.clone()),
                    _ => return Err(format!("工具 {name} domains 元素类型错误（需字符串）")),
                }
            }
            out
        }
        Some(_) => return Err(format!("工具 {name} domains 类型错误（需字符串数组）")),
    };
    Ok(ToolDesc {
        name,
        description,
        input_schema,
        permission,
        domains,
    })
}

fn parse_permission(map: &Map<String, Value>, tool: &str) -> Result<Permission, String> {
    let mut p = Permission::default();
    for (k, v) in map {
        let flag = match v {
            Value::Bool(b) => *b,
            _ => return Err(format!("工具 {tool} permission 字段 {k} 类型错误（需布尔）")),
        };
        match k.as_str() {
            "read" => p.read = flag,
            "write" => p.write = flag,
            "execute" => p.execute = flag,
            "network" => p.network = flag,
            "destructive" => p.destructive = flag,
            other => {
                return Err(format!(
                    "工具 {tool} permission 未知键：{other}（仅 read/write/execute/network/destructive）"
                ))
            }
        }
    }
    Ok(p)
}

fn parse_hook(item: &Value) -> Result<HookDesc, String> {
    let obj = item
        .as_object()
        .ok_or_else(|| "钩子描述必须是 JSON 对象".to_string())?;
    let event = match obj.get("event") {
        Some(Value::String(s)) => s.clone(),
        Some(_) => return Err("钩子 event 类型错误（需字符串）".to_string()),
        None => return Err("钩子缺少 event".to_string()),
    };
    if !HOOK_EVENT_NAMES.contains(&event.as_str()) {
        return Err(format!("未知事件名：'{event}'"));
    }
    Ok(HookDesc { event })
}

fn parse_segment(item: &Value) -> Result<PromptSegmentDesc, String> {
    let obj = item
        .as_object()
        .ok_or_else(|| "提示词段描述必须是 JSON 对象".to_string())?;
    let raw = match obj.get("text") {
        Some(Value::String(s)) => s.clone(),
        Some(_) => return Err("提示词段 text 类型错误（需字符串）".to_string()),
        None => return Err("提示词段缺少 text".to_string()),
    };
    let text = raw.trim().to_string();
    if text.is_empty() {
        return Err("提示词段不能为空".to_string());
    }
    if text.chars().count() > 2000 {
        return Err("提示词段超过 2000 字符上限".to_string());
    }
    let domains = match obj.get("domains") {
        None => Vec::new(),
        Some(Value::Array(items)) => {
            let mut out = Vec::with_capacity(items.len());
            for d in items {
                match d {
                    Value::String(s) => out.push(s.clone()),
                    _ => return Err("提示词段 domains 元素类型错误（需字符串）".to_string()),
                }
            }
            out
        }
        Some(_) => return Err("提示词段 domains 类型错误（需字符串数组）".to_string()),
    };
    Ok(PromptSegmentDesc { text, domains })
}

fn parse_command(item: &Value) -> Result<CommandDesc, String> {
    let obj = item
        .as_object()
        .ok_or_else(|| "命令描述必须是 JSON 对象".to_string())?;
    let name = match obj.get("name") {
        Some(Value::String(s)) => s.trim().to_string(),
        Some(_) => return Err("命令 name 类型错误（需字符串）".to_string()),
        None => return Err("命令缺少 name".to_string()),
    };
    if !valid_command_name(&name) {
        return Err(format!(
            "非法命令名：'{name}'（小写字母/数字/连字符）"
        ));
    }
    let description = match obj.get("description") {
        None => String::new(),
        Some(Value::String(s)) => s.clone(),
        Some(_) => return Err(format!("命令 {name} description 类型错误（需字符串）")),
    };
    let args = match obj.get("args") {
        None => Vec::new(),
        Some(Value::Array(items)) => normalize_command_args(items)?,
        Some(_) => return Err(format!("命令 {name} args 类型错误（需数组）")),
    };
    Ok(CommandDesc {
        name,
        description,
        args,
    })
}

fn normalize_command_args(items: &[Value]) -> Result<Vec<CommandArgDesc>, String> {
    let mut out = Vec::with_capacity(items.len());
    let mut seen: Vec<String> = Vec::new();
    for raw in items {
        let obj = raw
            .as_object()
            .ok_or_else(|| format!("命令参数声明必须是对象：{raw}"))?;
        let name = match obj.get("name") {
            Some(Value::String(s)) => s.trim().to_string(),
            Some(_) => return Err("命令参数 name 类型错误（需字符串）".to_string()),
            None => return Err("命令参数缺少 name".to_string()),
        };
        if !valid_arg_name(&name) {
            return Err(format!(
                "非法参数名：'{name}'（小写字母开头；字母/数字/下划线）"
            ));
        }
        if seen.contains(&name) {
            return Err(format!("重复参数名：{name}"));
        }
        seen.push(name.clone());
        let ty = match obj.get("type") {
            None => "str".to_string(),
            Some(Value::String(s)) => s.clone(),
            Some(_) => return Err(format!("参数 {name} type 类型错误（需字符串）")),
        };
        if !["str", "int", "float", "bool"].contains(&ty.as_str()) {
            return Err(format!("参数 {name} 类型非法：'{ty}'（str/int/float/bool）"));
        }
        let default = match obj.get("default") {
            None | Some(Value::Null) => None,
            Some(v) => {
                if !arg_type_ok(&ty, v) {
                    return Err(format!("参数 {name} 默认值与类型 {ty} 不符：{v}"));
                }
                Some(v.clone())
            }
        };
        let label = match obj.get("label") {
            None | Some(Value::Null) => name.clone(),
            Some(Value::String(s)) if !s.is_empty() => s.clone(),
            Some(Value::String(_)) => name.clone(),
            Some(_) => return Err(format!("参数 {name} label 类型错误（需字符串）")),
        };
        let required = match obj.get("required") {
            None => false,
            Some(Value::Bool(b)) => *b,
            Some(_) => return Err(format!("参数 {name} required 类型错误（需布尔）")),
        };
        out.push(CommandArgDesc {
            name,
            label,
            ty,
            required,
            default,
        });
    }
    Ok(out)
}

/// 参数默认值类型检查（镜像 Python `_arg_type_ok`）。
fn arg_type_ok(ty: &str, value: &Value) -> bool {
    match ty {
        "str" => value.is_string(),
        "int" => value.is_i64() || value.is_u64(),
        "float" => value.is_number(),
        "bool" => value.is_boolean(),
        _ => false,
    }
}

fn valid_tool_name(s: &str) -> bool {
    let mut it = s.chars();
    match it.next() {
        Some(c) if c.is_ascii_lowercase() => {}
        _ => return false,
    }
    s.len() <= 41
        && s.chars()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_' || c == '-')
}

fn valid_command_name(s: &str) -> bool {
    let mut it = s.chars();
    match it.next() {
        Some(c) if c.is_ascii_lowercase() => {}
        _ => return false,
    }
    s.len() <= 41
        && s.chars()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
}

fn valid_arg_name(s: &str) -> bool {
    let mut it = s.chars();
    match it.next() {
        Some(c) if c.is_ascii_lowercase() => {}
        _ => return false,
    }
    s.len() <= 41
        && s.chars()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_')
}
