//! Provider 工厂（镜像 `wuxing/llm/factory.py`：spec 解析 / 凭据解析 / 预设合并）。
use std::collections::HashMap;
use std::sync::Arc;

use serde_json::{json, Map, Value};

use crate::anthropic::{AnthropicOptions, AnthropicProvider};
use crate::deepseek::DeepSeekLlmProvider;
use crate::mock::MockLlmProvider;
use crate::openai::{OpenAiChatProvider, OpenAiOptions};
use crate::presets::{default_catalog, effective_settings};
use crate::provider::LlmProvider;
use crate::responses::{OpenAIResponsesProvider, ResponsesOptions};
use crate::retry::{RealSleeper, Sleeper};
use crate::transport::{unimplemented_transport, HttpTransport};
use crate::types::LlmError;
use crate::util::{env_nonempty, py_repr};

/// 工厂选项（transport/env/sleeper 可注入：测试与差分用 fake，不联网）。
#[derive(Clone)]
pub struct FactoryOptions {
    pub transport: Option<Arc<dyn HttpTransport>>,
    pub sleeper: Arc<dyn Sleeper>,
    /// `None` → 读进程环境变量；`Some(map)` → 仅用 map（测试/差分离线）。
    pub env: Option<HashMap<String, String>>,
    pub max_retries: Option<u32>,
    pub timeout: Option<f64>,
    pub providers: HashMap<String, Value>,
    pub allow_stored_credentials: bool,
    pub catalog: Option<Value>,
}

impl Default for FactoryOptions {
    fn default() -> Self {
        Self {
            transport: None,
            sleeper: Arc::new(RealSleeper),
            env: None,
            max_retries: None,
            timeout: None,
            providers: HashMap::new(),
            allow_stored_credentials: true,
            catalog: None,
        }
    }
}

fn env_get(opts: &FactoryOptions, name: &str) -> Option<String> {
    match &opts.env {
        Some(map) => map.get(name).cloned().filter(|s| !s.is_empty()),
        None => env_nonempty(name),
    }
}

/// 类型/供应商 id → 默认凭据 ref（镜像 `credentials.derive_ref`）。
pub fn derive_ref(name: &str) -> Option<String> {
    if name.is_empty() || name == "mock" {
        return None;
    }
    let upper = name.to_uppercase();
    let mut out = String::new();
    let mut last_us = false;
    for c in upper.chars() {
        if c.is_ascii_uppercase() || c.is_ascii_digit() {
            out.push(c);
            last_us = false;
        } else if !last_us {
            out.push('_');
            last_us = true;
        }
    }
    Some(format!("{out}_API_KEY"))
}

fn provider_id_of(spec: &Value) -> Option<String> {
    match spec {
        Value::String(s) => {
            if let Some((pid, _)) = s.split_once('/') {
                Some(pid.to_string())
            } else if let Some((pid, _)) = s.split_once(':') {
                Some(pid.to_string())
            } else {
                None
            }
        }
        Value::Object(m) => {
            if let Some(p) = m.get("provider") {
                if !p.is_null() {
                    return Some(py_repr(p).trim_matches('\'').to_string());
                }
            }
            m.get("type")
                .filter(|t| !t.is_null())
                .map(|t| py_repr(t).trim_matches('\'').to_string())
        }
        _ => None,
    }
}

fn expand_provider_entry(entry: &Map<String, Value>, extra: &Map<String, Value>) -> Map<String, Value> {
    let mut out = Map::new();
    for (k, v) in entry {
        if matches!(k.as_str(), "display_name" | "models" | "credential_refs") {
            continue;
        }
        out.insert(k.clone(), v.clone());
    }
    let has_ref = out
        .get("credential_ref")
        .map(|v| !is_falsy(v))
        .unwrap_or(false);
    if !has_ref {
        if let Some(Value::Array(refs)) = entry.get("credential_refs") {
            if let Some(first) = refs.first() {
                out.insert("credential_ref".into(), json!(first.as_str().unwrap_or("")));
            }
        }
    }
    for (k, v) in extra {
        out.insert(k.clone(), v.clone());
    }
    out
}

fn is_falsy(v: &Value) -> bool {
    match v {
        Value::Null => true,
        Value::Bool(b) => !*b,
        Value::Number(n) => n.as_f64().map(|f| f == 0.0).unwrap_or(false),
        Value::String(s) => s.is_empty(),
        Value::Array(a) => a.is_empty(),
        Value::Object(o) => o.is_empty(),
    }
}

/// 镜像 `resolve_spec`：provider/model 引用展开（未命中回退旧解析）。
pub fn resolve_spec(spec: &Value, providers: &HashMap<String, Value>) -> Result<Value, LlmError> {
    if let Some(m) = spec.as_object() {
        let Some(pid_val) = m.get("provider") else {
            return Ok(spec.clone());
        };
        if pid_val.is_null() {
            return Ok(spec.clone());
        }
        let pid = pid_val.as_str().unwrap_or("").to_string();
        let Some(Value::Object(entry)) = providers.get(&pid) else {
            let mut ks: Vec<&String> = providers.keys().collect();
            ks.sort();
            let avail = format!(
                "[{}]",
                ks.iter()
                    .map(|k| py_repr(&json!(k)))
                    .collect::<Vec<_>>()
                    .join(", ")
            );
            return Err(LlmError::new(format!(
                "spec.provider 未在 providers 注册：{}（可用：{}）",
                py_repr(&json!(pid)),
                avail
            )));
        };
        let extra: Map<String, Value> = m
            .iter()
            .filter(|(k, _)| k.as_str() != "provider")
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect();
        return Ok(Value::Object(expand_provider_entry(entry, &extra)));
    }
    if let Some(s) = spec.as_str() {
        if let Some((pid, model)) = s.split_once('/') {
            if !model.is_empty() {
                if let Some(Value::Object(entry)) = providers.get(pid) {
                    let mut extra = Map::new();
                    extra.insert("model".into(), json!(model));
                    return Ok(Value::Object(expand_provider_entry(entry, &extra)));
                }
            }
        }
    }
    Ok(spec.clone())
}

fn heal_credentials_ref(
    spec: &Map<String, Value>,
    providers: &HashMap<String, Value>,
) -> Map<String, Value> {
    if providers.is_empty() {
        return spec.clone();
    }
    if ["api_key", "credential_ref", "api_key_env"]
        .iter()
        .any(|k| spec.contains_key(*k))
    {
        return spec.clone();
    }
    let stype = spec.get("type").and_then(Value::as_str).unwrap_or("");
    if stype.is_empty() {
        return spec.clone();
    }
    let base = spec
        .get("base_url")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim_end_matches('/')
        .to_string();
    for entry in providers.values() {
        let Some(e) = entry.as_object() else { continue };
        if e.get("type").and_then(Value::as_str).unwrap_or("") != stype {
            continue;
        }
        let ebase = e
            .get("base_url")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim_end_matches('/');
        if ebase != base {
            continue;
        }
        let mut rf = e
            .get("credential_ref")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .map(|s| s.to_string())
            .or_else(|| {
                e.get("api_key_env")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .map(|s| s.to_string())
            });
        if rf.is_none() {
            if let Some(Value::Array(refs)) = e.get("credential_refs") {
                if let Some(first) = refs.first().and_then(Value::as_str) {
                    rf = Some(first.to_string());
                }
            }
        }
        if let Some(ref_name) = rf {
            let mut out = spec.clone();
            out.insert("credential_ref".into(), json!(ref_name));
            return out;
        }
    }
    spec.clone()
}

fn resolve_api_key(spec: &Map<String, Value>, opts: &FactoryOptions) -> Option<String> {
    if let Some(Value::String(k)) = spec.get("api_key") {
        return Some(k.clone());
    }
    if let Some(v) = spec.get("credential_ref") {
        if is_falsy(v) {
            return None; // 显式空 = 供应商原生认证链
        }
    }
    let truthy_str = |key: &str| -> Option<String> {
        spec.get(key)
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .map(|s| s.to_string())
    };
    let rf = truthy_str("api_key_env")
        .or_else(|| truthy_str("credential_ref"))
        .or_else(|| {
            let t = spec.get("type").and_then(Value::as_str).unwrap_or("");
            derive_ref(t)
        });
    let rf = rf?;
    let _ = opts.allow_stored_credentials; // 凭据存储文件留 Phase 4（env-only）
    env_get(opts, &rf)
}

/// `resolve_api_key_for`：spec → api_key（env 优先；凭据存储留后续）。
pub fn resolve_api_key_for(
    spec: &Value,
    providers: &HashMap<String, Value>,
    opts: &FactoryOptions,
) -> Result<Option<String>, LlmError> {
    let resolved = resolve_spec(spec, providers)?;
    if let Some(m) = resolved.as_object() {
        return Ok(resolve_api_key(m, opts));
    }
    if let Some(s) = resolved.as_str() {
        let text = s.trim();
        if text.is_empty() || text == "mock" || !text.contains(':') {
            return Ok(None);
        }
        let ptype = text.split(':').next().unwrap_or("");
        let Some(rf) = derive_ref(ptype) else {
            return Ok(None);
        };
        return Ok(env_get(opts, &rf));
    }
    Ok(None)
}

fn setting_f64(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        _ => None,
    }
}

fn setting_i64(v: &Value) -> Option<i64> {
    match v {
        Value::Number(n) => n.as_i64().or_else(|| n.as_f64().map(|f| f.trunc() as i64)),
        _ => None,
    }
}

fn setting_str(v: &Value) -> Option<String> {
    match v {
        Value::String(s) if !s.is_empty() => Some(s.clone()),
        _ => None,
    }
}

/// spec → LlmProvider（镜像 `create_provider`）。
pub fn create_provider(
    spec: &Value,
    opts: &FactoryOptions,
) -> Result<Box<dyn LlmProvider>, LlmError> {
    let pid = provider_id_of(spec);
    let spec = resolve_spec(spec, &opts.providers)?;
    if let Some(s) = spec.as_str() {
        if s == "mock" {
            return Ok(Box::new(MockLlmProvider::new()));
        }
        let Some((ptype, model)) = s.split_once(':') else {
            return Err(LlmError::new(format!(
                "未知 provider spec: {s}（格式 type:model，如 deepseek:deepseek-chat）"
            )));
        };
        let mut sub = opts.clone();
        sub.providers = HashMap::new();
        return create_provider(&json!({"type": ptype, "model": model}), &sub);
    }
    let Some(spec_obj_raw) = spec.as_object() else {
        return Err(LlmError::new(format!(
            "未知 provider spec: {}",
            py_repr(&spec)
        )));
    };
    let spec_obj = heal_credentials_ref(spec_obj_raw, &opts.providers);
    let ptype = spec_obj
        .get("type")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let model = spec_obj
        .get("model")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let resolved_key = resolve_api_key(&spec_obj, opts);
    // 镜像各 provider 构造器的 env 兜底（用 factory 的 env 视图，不读进程环境）。
    let api_key: Option<String> = resolved_key.or_else(|| match ptype.as_str() {
        "openai" => env_get(opts, "OPENAI_API_KEY")
            .or_else(|| env_get(opts, "DEEPSEEK_API_KEY")),
        "deepseek" => env_get(opts, "DEEPSEEK_API_KEY")
            .or_else(|| env_get(opts, "OPENAI_API_KEY")),
        "anthropic" => env_get(opts, "ANTHROPIC_API_KEY"),
        "responses" => env_get(opts, "OPENAI_API_KEY"),
        _ => None,
    });
    let spec_ref = spec_obj
        .get("credential_ref")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .or_else(|| {
            spec_obj
                .get("api_key_env")
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
        })
        .map(|s| s.to_string());
    let headers: Vec<(String, String)> = match spec_obj.get("headers") {
        Some(Value::Object(h)) => h
            .iter()
            .filter_map(|(k, v)| v.as_str().map(|s| (k.clone(), s.to_string())))
            .collect(),
        _ => Vec::new(),
    };
    let catalog = opts.catalog.as_ref().unwrap_or_else(|| default_catalog());
    let settings = effective_settings(&model, pid.as_deref(), &spec_obj, catalog);
    let temperature = setting_f64(&settings["temperature"]);
    let reasoning_effort = setting_str(&settings["reasoning_effort"]);
    let max_tokens = setting_i64(&settings["max_tokens"]);
    let context_window = setting_i64(&settings["context_window"]);
    let max_tokens_field = setting_str(&settings["max_tokens_field"])
        .unwrap_or_else(|| "max_tokens".to_string());
    let explicit_keys = [
        "context_window",
        "max_tokens",
        "temperature",
        "reasoning_effort",
        "max_tokens_field",
    ];
    let explicit: Vec<(String, Value)> = explicit_keys
        .iter()
        .filter_map(|k| spec_obj.get(*k).map(|v| (k.to_string(), v.clone())))
        .collect();

    let mr = opts.max_retries.unwrap_or(4);
    let spec_to: Option<f64> = match spec_obj.get("timeout") {
        None | Some(Value::Null) => None,
        Some(v) => {
            let parsed = match v {
                Value::Number(n) => n.as_f64(),
                Value::String(s) => s.trim().parse::<f64>().ok(),
                _ => None,
            };
            let Some(t) = parsed else {
                return Err(LlmError::new(format!(
                    "provider timeout 非法：{}",
                    py_repr(v)
                )));
            };
            if t <= 0.0 {
                return Err(LlmError::new(format!(
                    "provider timeout 必须为正数：{}",
                    py_repr(&json!(t))
                )));
            }
            Some(t)
        }
    };
    let to = spec_to.or(opts.timeout).unwrap_or(60.0);
    let transport = opts
        .transport
        .clone()
        .unwrap_or_else(unimplemented_transport);
    let enforce = opts.transport.is_none();
    let sleeper = opts.sleeper.clone();
    let base_url_opt = spec_obj
        .get("base_url")
        .and_then(Value::as_str)
        .map(|s| s.to_string());

    match ptype.as_str() {
        "deepseek" => {
            let o = OpenAiOptions {
                model: if model.is_empty() {
                    "deepseek-chat".to_string()
                } else {
                    model
                },
                base_url: base_url_opt
                    .unwrap_or_else(|| "https://api.deepseek.com".to_string()),
                api_key: Some(api_key.clone().unwrap_or_default()),
                timeout: to,
                max_retries: mr,
                headers,
                temperature,
                reasoning_effort,
                max_tokens,
                context_window,
                max_tokens_field: Some(max_tokens_field),
                explicit,
                credential_ref: spec_ref,
            };
            let p = DeepSeekLlmProvider::new(o, transport, sleeper);
            Ok(Box::new(p))
        }
        "openai" => {
            let o = OpenAiOptions {
                model: if model.is_empty() {
                    "gpt-4o-mini".to_string()
                } else {
                    model
                },
                base_url: base_url_opt
                    .unwrap_or_else(|| "https://api.openai.com/v1".to_string()),
                api_key: Some(api_key.clone().unwrap_or_default()),
                timeout: to,
                max_retries: mr,
                headers,
                temperature,
                reasoning_effort,
                max_tokens,
                context_window,
                max_tokens_field: Some(max_tokens_field),
                explicit,
                credential_ref: spec_ref,
            };
            let p = OpenAiChatProvider::new(o, transport, sleeper).with_api_key_check(enforce);
            Ok(Box::new(p))
        }
        "responses" => {
            if enforce && api_key.clone().unwrap_or_default().is_empty() {
                // 镜像 Python __init__：无 _http 且无 key → 构造即 RuntimeError
                return Err(LlmError::new("未配置 OPENAI_API_KEY"));
            }
            let o = ResponsesOptions {
                model: if model.is_empty() {
                    "gpt-4o-mini".to_string()
                } else {
                    model
                },
                base_url: base_url_opt
                    .unwrap_or_else(|| "https://api.openai.com/v1".to_string()),
                api_key: Some(api_key.clone().unwrap_or_default()),
                timeout: to,
                max_retries: mr,
                temperature,
                reasoning_effort,
                max_tokens,
                context_window,
                explicit,
                credential_ref: spec_ref,
            };
            let p = OpenAIResponsesProvider::new(o, transport, sleeper).with_api_key_check(enforce);
            Ok(Box::new(p))
        }
        "anthropic" => {
            let o = AnthropicOptions {
                model: if model.is_empty() {
                    "claude-sonnet-4-5".to_string()
                } else {
                    model
                },
                base_url: base_url_opt
                    .unwrap_or_else(|| "https://api.anthropic.com/v1".to_string()),
                api_key: Some(api_key.clone().unwrap_or_default()),
                timeout: to,
                max_retries: mr,
                headers,
                temperature,
                max_tokens,
                context_window,
                explicit,
                credential_ref: spec_ref,
            };
            let p = AnthropicProvider::new(o, transport, sleeper).with_api_key_check(enforce);
            Ok(Box::new(p))
        }
        other => Err(LlmError::new(format!("未知 provider type: {other}"))),
    }
}
