//! `tool_call` 干预返回值规范化与合并（镜像 `wuxing/extensions.py`
//! `normalize_tool_verdict` / `EventDispatcher.dispatch_merge`；合并 deny > ask > allow）。
use serde_json::{Map, Value};

/// 工具调用决策。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Decision {
    Allow,
    Ask,
    Deny,
}

impl Decision {
    pub fn as_str(&self) -> &'static str {
        match self {
            Decision::Allow => "allow",
            Decision::Ask => "ask",
            Decision::Deny => "deny",
        }
    }

    fn rank(&self) -> u8 {
        match self {
            Decision::Allow => 0,
            Decision::Ask => 1,
            Decision::Deny => 2,
        }
    }
}

/// 规范化的工具调用决策（`updated_input` 只接受对象）。
#[derive(Clone, Debug, PartialEq)]
pub struct ToolVerdict {
    pub decision: Decision,
    pub reason: Option<String>,
    pub updated_input: Option<Map<String, Value>>,
}

/// 解析 guest `tool-call` 返回值：
/// - `Ok(None)` = 无意见（`{}` 等，忽略）；
/// - `Ok(Some(v))` = 有效决策；
/// - `Err(msg)` = 非法返回（宿主按 fail-closed → deny）。
pub fn parse_guest_verdict(raw: &str) -> Result<Option<ToolVerdict>, String> {
    let value: Value =
        serde_json::from_str(raw).map_err(|e| format!("工具决策返回非法 JSON：{e}"))?;
    let map = value
        .as_object()
        .ok_or_else(|| "工具决策必须为 JSON 对象".to_string())?;

    let decision = match map.get("decision") {
        None | Some(Value::Null) => "",
        Some(Value::String(s)) => s.as_str(),
        Some(_) => return Err("工具决策 decision 类型错误（需字符串）".to_string()),
    };
    let reason = match map.get("reason") {
        None | Some(Value::Null) => None,
        Some(Value::String(s)) if s.is_empty() => None,
        Some(v) => Some(value_to_string(v)),
    };
    let updated_input = pick_updated_input(map);

    match decision {
        "allow" | "ask" | "deny" => Ok(Some(ToolVerdict {
            decision: match decision {
                "allow" => Decision::Allow,
                "ask" => Decision::Ask,
                _ => Decision::Deny,
            },
            reason,
            updated_input,
        })),
        "" => {
            // 旧契约兼容：{"deny": str} ≡ deny；{"args": {...}} ≡ allow + updated_input。
            if let Some(v) = map.get("deny") {
                if truthy(v) {
                    let reason = match v {
                        Value::String(s) => s.clone(),
                        other => value_to_string(other),
                    };
                    return Ok(Some(ToolVerdict {
                        decision: Decision::Deny,
                        reason: Some(reason),
                        updated_input,
                    }));
                }
            }
            if updated_input.is_some() {
                return Ok(Some(ToolVerdict {
                    decision: Decision::Allow,
                    reason,
                    updated_input,
                }));
            }
            Ok(None)
        }
        other => Err(format!("工具决策 decision 非法：'{other}'")),
    }
}

/// 合并多个决策：最严决策胜出（deny > ask > allow）；`updated_input` 取首个提供者；
/// `reason` 随胜出决策（后序更高 rank 无 reason 时清空）。无有效决策 → `None`。
pub fn merge_verdicts(verdicts: Vec<ToolVerdict>) -> Option<ToolVerdict> {
    let mut merged: Option<ToolVerdict> = None;
    let mut first_updated: Option<Map<String, Value>> = None;
    for v in verdicts {
        if first_updated.is_none() {
            if let Some(u) = &v.updated_input {
                if !u.is_empty() {
                    first_updated = Some(u.clone());
                }
            }
        }
        match &mut merged {
            None => {
                merged = Some(ToolVerdict {
                    decision: v.decision,
                    reason: v.reason.clone(),
                    updated_input: None,
                });
            }
            Some(m) => {
                if v.decision.rank() > m.decision.rank() {
                    m.decision = v.decision;
                    m.reason = v.reason.clone();
                }
            }
        }
    }
    if let Some(m) = &mut merged {
        if first_updated.is_some() {
            m.updated_input = first_updated;
        }
    }
    merged
}

fn pick_updated_input(map: &Map<String, Value>) -> Option<Map<String, Value>> {
    if let Some(Value::Object(m)) = map.get("updated_input") {
        return Some(m.clone());
    }
    if let Some(Value::Object(m)) = map.get("args") {
        return Some(m.clone());
    }
    None
}

fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::String(s) => !s.is_empty(),
        Value::Number(n) => n.as_f64().map(|f| f != 0.0).unwrap_or(true),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn value_to_string(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}
