//! 模型预设（镜像 `wuxing/model_presets.py`；数据 = 同一 `wuxing/resources/model_presets.json`）。
use std::sync::OnceLock;

use serde_json::{json, Map, Value};

use crate::miniregex;

/// 预设资源（SSOT：`wuxing/resources/model_presets.json`）。
const CATALOG_JSON: &str = include_str!("../../../wuxing/resources/model_presets.json");

pub const LEVELS: [&str; 7] = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];

/// 默认目录（首次调用解析；损坏 → 空目录）。
pub fn default_catalog() -> &'static Value {
    static CAT: OnceLock<Value> = OnceLock::new();
    CAT.get_or_init(|| {
        serde_json::from_str(CATALOG_JSON).unwrap_or_else(|_| {
            json!({"version": 0, "defaults": {}, "providers": {}, "models": {}, "patterns": []})
        })
    })
}

/// 规范化模型 id：小写、去空白、取最后一段（中转站 `vendor/` 前缀）。
pub fn normalize_model_id(model: &str) -> String {
    let text = model.trim().to_lowercase();
    let text = match text.rsplit_once('/') {
        Some((_, last)) => last.to_string(),
        None => text,
    };
    text.trim().to_string()
}

fn merge(base: Option<&Value>, extra: Option<&Value>) -> Option<Value> {
    match (base, extra) {
        (None, None) => None,
        (b, None) => b.cloned(),
        (None, e) => e.cloned(),
        (Some(b), Some(e)) => {
            let mut out = b.as_object().cloned().unwrap_or_default();
            if let Some(eo) = e.as_object() {
                for (k, v) in eo {
                    if !v.is_null() {
                        out.insert(k.clone(), v.clone());
                    }
                }
            }
            Some(Value::Object(out))
        }
    }
}

/// 按 id 查预设：精确 → provider 精确 → pattern → provider fallback。
pub fn lookup(model: &str, provider_id: Option<&str>, catalog: &Value) -> Option<Value> {
    let mid = normalize_model_id(model);
    if mid.is_empty() {
        return None;
    }
    let models = catalog.get("models").and_then(Value::as_object);
    let exact = models.and_then(|m| m.get(&mid));
    let providers = catalog.get("providers").and_then(Value::as_object);
    let provider = provider_id
        .and_then(|pid| providers.and_then(|p| p.get(pid)))
        .and_then(Value::as_object);
    let provider_exact = provider
        .and_then(|p| p.get("models"))
        .and_then(Value::as_object)
        .and_then(|m| m.get(&mid));
    if exact.is_some() || provider_exact.is_some() {
        let hit = merge(exact, provider_exact);
        let mut out = match hit {
            Some(Value::Object(m)) => m,
            _ => Map::new(),
        };
        out.insert("known".into(), json!(true));
        return Some(Value::Object(out));
    }
    if let Some(Value::Array(patterns)) = catalog.get("patterns") {
        for rule in patterns {
            let Some(ro) = rule.as_object() else { continue };
            let pat = ro.get("match").and_then(Value::as_str).unwrap_or("");
            if miniregex::search(pat, &mid) {
                let mut preset = match ro.get("preset") {
                    Some(Value::Object(m)) => m.clone(),
                    _ => Map::new(),
                };
                preset.insert("known".into(), json!(true));
                preset
                    .entry("source".to_string())
                    .or_insert_with(|| json!("pattern"));
                return Some(Value::Object(preset));
            }
        }
    }
    if let Some(fb) = provider.and_then(|p| p.get("fallback")) {
        if is_truthy(fb) {
            let mut out = fb.as_object().cloned().unwrap_or_default();
            out.insert("known".into(), json!(true));
            return Some(Value::Object(out));
        }
    }
    None
}

fn is_truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map(|f| f != 0.0).unwrap_or(false),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// 默认思考档：模型支持档位（不含 `none`）的中间一档。
pub fn middle_effort(efforts: &[Value]) -> Option<String> {
    let tiers: Vec<&str> = efforts
        .iter()
        .filter_map(|e| e.as_str())
        .filter(|e| LEVELS.contains(e) && *e != "none")
        .collect();
    if tiers.is_empty() {
        return None;
    }
    Some(tiers[(tiers.len() - 1) / 2].to_string())
}

/// pi 同款收敛：命中即用；否则先向更高档找，再向更低档找。
pub fn clamp_effort(efforts: &[Value], requested: &str) -> Option<String> {
    let supported: Vec<&str> = efforts
        .iter()
        .filter_map(|e| e.as_str())
        .filter(|e| LEVELS.contains(e))
        .collect();
    if supported.is_empty() {
        return None;
    }
    if supported.contains(&requested) {
        return Some(requested.to_string());
    }
    let Some(start) = LEVELS.iter().position(|l| *l == requested) else {
        return Some(supported[0].to_string());
    };
    for level in &LEVELS[start..] {
        if supported.contains(level) {
            return Some((*level).to_string());
        }
    }
    for level in LEVELS[..start].iter().rev() {
        if supported.contains(level) {
            return Some((*level).to_string());
        }
    }
    Some(supported[0].to_string())
}

/// 合并预设与用户显式值（镜像 `effective_settings`）。
pub fn effective_settings(
    model: &str,
    provider_id: Option<&str>,
    overrides: &Map<String, Value>,
    catalog: &Value,
) -> Value {
    let preset = lookup(model, provider_id, catalog);
    let mut out = Map::new();
    out.insert("context_window".into(), Value::Null);
    out.insert("max_tokens".into(), Value::Null);
    out.insert("temperature".into(), Value::Null);
    out.insert("reasoning_effort".into(), Value::Null);
    out.insert("max_tokens_field".into(), json!("max_tokens"));
    out.insert("efforts".into(), json!([]));
    out.insert("known".into(), json!(preset.is_some()));
    out.insert("source".into(), Value::Null);
    if let Some(p) = &preset {
        for key in [
            "context_window",
            "max_tokens",
            "temperature",
            "max_tokens_field",
            "efforts",
            "source",
        ] {
            if let Some(v) = p.get(key) {
                if !v.is_null() {
                    out.insert(key.to_string(), v.clone());
                }
            }
        }
    }
    let explicit_effort = overrides.get("reasoning_effort");
    if let Some(v) = explicit_effort {
        if is_truthy(v) {
            let s = match v {
                Value::String(s) => s.clone(),
                other => other.to_string(),
            };
            out.insert("reasoning_effort".into(), json!(s));
        } else if let Some(Value::Array(efforts)) = out.get("efforts").cloned() {
            if !efforts.is_empty() {
                if let Some(m) = middle_effort(&efforts) {
                    out.insert("reasoning_effort".into(), json!(m));
                }
            }
        }
    } else if let Some(Value::Array(efforts)) = out.get("efforts").cloned() {
        if !efforts.is_empty() {
            if let Some(m) = middle_effort(&efforts) {
                out.insert("reasoning_effort".into(), json!(m));
            }
        }
    }
    for key in ["context_window", "max_tokens", "temperature", "max_tokens_field"] {
        if let Some(v) = overrides.get(key) {
            if !v.is_null() {
                out.insert(key.to_string(), v.clone());
            }
        }
    }
    Value::Object(out)
}
