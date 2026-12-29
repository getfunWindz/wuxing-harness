//! 契约 §5（`register()` 注册描述）与 §6（`dispatch` 载荷/返回）的 JSON 类型。
//!
//! 全部派生 `Serialize`/`Deserialize`；`to_json()` 生成 guest 返回值字符串。
use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

/// `register()` 注册描述（§5）。
#[derive(Serialize, Deserialize, Clone, Debug, Default)]
pub struct RegisterDescriptor {
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub tools: Vec<ToolDesc>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub hooks: Vec<HookDesc>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub prompt_segments: Vec<PromptSegment>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub commands: Vec<CommandDesc>,
}

impl RegisterDescriptor {
    pub fn to_json(&self) -> String {
        serde_json::to_string(self).expect("RegisterDescriptor to_json failed")
    }
}

/// 扩展工具声明。
#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct ToolDesc {
    pub name: String,
    #[serde(default)]
    pub description: String,
    #[serde(default = "default_schema")]
    pub input_schema: Value,
    /// 5 键布尔（`read`/`write`/`execute`/`network`/`destructive`）；缺省全 False。
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub permission: BTreeMap<String, bool>,
    #[serde(default = "default_domains")]
    pub domains: Vec<String>,
}

impl ToolDesc {
    /// 默认 `domains=["execute"]`、`input_schema={"type":"object"}`、权限全 False。
    pub fn new(name: &str, description: &str) -> Self {
        Self {
            name: name.to_string(),
            description: description.to_string(),
            input_schema: default_schema(),
            permission: BTreeMap::new(),
            domains: default_domains(),
        }
    }

    /// 只读权限（`{"read": true}`）。
    pub fn read_only(mut self) -> Self {
        self.permission.insert("read".to_string(), true);
        self
    }

    pub fn with_schema(mut self, schema: Value) -> Self {
        self.input_schema = schema;
        self
    }
}

fn default_schema() -> Value {
    let mut m = Map::new();
    m.insert("type".to_string(), Value::String("object".to_string()));
    Value::Object(m)
}

fn default_domains() -> Vec<String> {
    vec!["execute".to_string()]
}

/// 事件钩子声明（`event` ∈ `wuxing/events.py` 事件类名 + `ToolCallRequested`）。
#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct HookDesc {
    pub event: String,
}

impl HookDesc {
    pub fn new(event: &str) -> Self {
        Self {
            event: event.to_string(),
        }
    }
}

/// 提示词段（`text` 非空 ≤2000 字符；空 `domains` = 全单元）。
#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct PromptSegment {
    pub text: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub domains: Vec<String>,
}

/// 扩展命令声明。
#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct CommandDesc {
    pub name: String,
    #[serde(default)]
    pub description: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub args: Vec<CommandArg>,
}

/// 命令参数声明（`type` ∈ str/int/float/bool）。
#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct CommandArg {
    pub name: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub label: Option<String>,
    #[serde(rename = "type", default = "default_arg_type")]
    pub ty: String,
    #[serde(default)]
    pub required: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub default: Option<Value>,
}

fn default_arg_type() -> String {
    "str".to_string()
}

impl CommandArg {
    pub fn new(name: &str, ty: &str) -> Self {
        Self {
            name: name.to_string(),
            label: None,
            ty: ty.to_string(),
            required: false,
            default: None,
        }
    }

    pub fn required(mut self) -> Self {
        self.required = true;
        self
    }

    pub fn with_default(mut self, value: Value) -> Self {
        self.default = Some(value);
        self
    }
}

/// `tool-execute` 返回（§6）。
#[derive(Serialize, Deserialize, Clone, Debug, PartialEq, Eq)]
pub struct ToolExecuteResult {
    pub status: String,
    pub content: String,
    pub error: String,
}

impl ToolExecuteResult {
    pub fn ok(content: impl Into<String>) -> Self {
        Self {
            status: "ok".to_string(),
            content: content.into(),
            error: String::new(),
        }
    }

    pub fn error(error: impl Into<String>) -> Self {
        Self {
            status: "error".to_string(),
            content: String::new(),
            error: error.into(),
        }
    }

    pub fn to_json(&self) -> String {
        serde_json::to_string(self).expect("ToolExecuteResult to_json failed")
    }
}

/// `tool-call` 干预返回（§6）：`decision` allow/deny/ask；可选 `reason` / `updated_input`。
#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct ToolVerdict {
    pub decision: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reason: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub updated_input: Option<Map<String, Value>>,
}

impl ToolVerdict {
    pub fn allow() -> Self {
        Self {
            decision: "allow".to_string(),
            reason: None,
            updated_input: None,
        }
    }

    pub fn ask(reason: &str) -> Self {
        Self {
            decision: "ask".to_string(),
            reason: Some(reason.to_string()),
            updated_input: None,
        }
    }

    pub fn deny(reason: &str) -> Self {
        Self {
            decision: "deny".to_string(),
            reason: Some(reason.to_string()),
            updated_input: None,
        }
    }

    pub fn with_updated_input(mut self, input: Map<String, Value>) -> Self {
        self.updated_input = Some(input);
        self
    }

    pub fn to_json(&self) -> String {
        serde_json::to_string(self).expect("ToolVerdict to_json failed")
    }
}

/// `user-prompt-submit` 返回（§6）。
#[derive(Serialize, Deserialize, Clone, Debug, Default)]
pub struct UserPromptSubmitResult {
    #[serde(default)]
    pub additional_context: String,
}

impl UserPromptSubmitResult {
    pub fn new(text: &str) -> Self {
        Self {
            additional_context: text.to_string(),
        }
    }

    pub fn to_json(&self) -> String {
        serde_json::to_string(self).expect("UserPromptSubmitResult to_json failed")
    }
}

/// `command-run` 返回（§6 恒定三键）。
#[derive(Serialize, Deserialize, Clone, Debug, PartialEq, Eq)]
pub struct CommandRunResult {
    pub status: String,
    pub text: String,
    pub error: String,
}

impl CommandRunResult {
    pub fn ok(text: impl Into<String>) -> Self {
        Self {
            status: "ok".to_string(),
            text: text.into(),
            error: String::new(),
        }
    }

    pub fn error(error: impl Into<String>) -> Self {
        Self {
            status: "error".to_string(),
            text: String::new(),
            error: error.into(),
        }
    }

    pub fn to_json(&self) -> String {
        serde_json::to_string(self).expect("CommandRunResult to_json failed")
    }
}
