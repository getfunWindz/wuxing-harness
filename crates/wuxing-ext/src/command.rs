//! 扩展命令参数转换（镜像 `wuxing/extensions.py:coerce_command_args`）与三键结果。
use serde_json::{Map, Number, Value};

use crate::descriptor::CommandArgDesc;

/// 命令执行结果（恒定三键：`{status, text, error}`）。
#[derive(Clone, Debug, PartialEq, Eq)]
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

    pub fn to_json(&self) -> Value {
        let mut m = Map::new();
        m.insert("status".into(), Value::String(self.status.clone()));
        m.insert("text".into(), Value::String(self.text.clone()));
        m.insert("error".into(), Value::String(self.error.clone()));
        Value::Object(m)
    }

    /// 解析 guest `command-run` 返回 JSON（缺键补默认；非对象/非法 JSON → Err）。
    pub fn parse_guest(raw: &str) -> Result<Self, String> {
        let value: Value =
            serde_json::from_str(raw).map_err(|e| format!("命令返回非法 JSON：{e}"))?;
        let map = value
            .as_object()
            .ok_or_else(|| "命令返回必须为 JSON 对象".to_string())?;
        let pick = |key: &str, default: &str| -> String {
            match map.get(key) {
                None | Some(Value::Null) => default.to_string(),
                Some(Value::String(s)) => s.clone(),
                Some(other) => other.to_string(),
            }
        };
        Ok(CommandRunResult {
            status: pick("status", "ok"),
            text: pick("text", ""),
            error: pick("error", ""),
        })
    }
}

/// 按声明转换参数并补默认值（镜像 Python `coerce_command_args`）。
/// 未声明的键原样透传；错误文案与 Python 一致。
pub fn coerce_command_args(
    schema: &[CommandArgDesc],
    values: &Map<String, Value>,
) -> Result<Map<String, Value>, String> {
    let mut out = Map::new();
    let mut declared: Vec<&str> = Vec::new();
    for spec in schema {
        declared.push(spec.name.as_str());
        let label = if spec.label.is_empty() {
            spec.name.as_str()
        } else {
            spec.label.as_str()
        };
        let raw = match values.get(&spec.name) {
            Some(v) if !v.is_null() => v.clone(),
            _ => match &spec.default {
                Some(d) if !d.is_null() => d.clone(),
                _ => {
                    if spec.required {
                        return Err(format!("缺少必填参数：{label}"));
                    }
                    continue;
                }
            },
        };
        let coerced = coerce_one(&spec.ty, &raw)
            .ok_or_else(|| format!("参数 {label} 需要 {} 类型", spec.ty))?;
        out.insert(spec.name.clone(), coerced);
    }
    for (k, v) in values {
        if !declared.contains(&k.as_str()) {
            out.insert(k.clone(), v.clone());
        }
    }
    Ok(out)
}

fn coerce_one(ty: &str, raw: &Value) -> Option<Value> {
    match ty {
        "str" => match raw {
            Value::String(s) => Some(Value::String(s.clone())),
            Value::Number(n) => Some(Value::String(n.to_string())),
            Value::Bool(b) => Some(Value::String(b.to_string())),
            _ => None,
        },
        "int" => match raw {
            Value::Bool(_) => None,
            Value::Number(n) => {
                if let Some(i) = n.as_i64() {
                    Some(Value::Number(Number::from(i)))
                } else if let Some(f) = n.as_f64() {
                    if !f.is_finite() {
                        return None;
                    }
                    Some(Value::Number(Number::from(f.trunc() as i64)))
                } else {
                    None
                }
            }
            Value::String(s) => s.trim().parse::<i64>().ok().map(|i| Value::Number(Number::from(i))),
            _ => None,
        },
        "float" => match raw {
            Value::Bool(_) => None,
            Value::Number(n) => n
                .as_f64()
                .and_then(Number::from_f64)
                .map(Value::Number),
            Value::String(s) => s
                .trim()
                .parse::<f64>()
                .ok()
                .and_then(Number::from_f64)
                .map(Value::Number),
            _ => None,
        },
        "bool" => match raw {
            Value::Bool(b) => Some(Value::Bool(*b)),
            Value::String(s) => Some(Value::Bool(is_truthy_text(s))),
            Value::Number(n) => Some(Value::Bool(is_truthy_text(&n.to_string()))),
            _ => Some(Value::Bool(false)),
        },
        _ => None,
    }
}

fn is_truthy_text(s: &str) -> bool {
    matches!(s.trim().to_lowercase().as_str(), "1" | "true" | "yes" | "on")
}
