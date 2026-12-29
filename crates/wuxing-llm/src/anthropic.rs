//! Anthropic Messages API provider（镜像 `wuxing/llm/anthropic.py`）。
use std::sync::Arc;

use serde_json::{json, Map, Value};

use crate::provider::LlmProvider;
use crate::retry::{retry_with_backoff, Sleeper};
use crate::transport::{HttpRequest, HttpTransport};
use crate::types::{ChatReply, LlmError, ToolCall, ToolCallResult};
use crate::usage::ProviderState;
use crate::util::{env_nonempty, explicit_to_object, obj_get, pairs_to_object, py_int_or_zero};

#[derive(Clone, Debug)]
pub struct AnthropicOptions {
    pub model: String,
    pub base_url: String,
    pub api_key: Option<String>,
    pub timeout: f64,
    pub max_retries: u32,
    pub headers: Vec<(String, String)>,
    pub temperature: Option<f64>,
    pub max_tokens: Option<i64>,
    pub context_window: Option<i64>,
    pub explicit: Vec<(String, Value)>,
    pub credential_ref: Option<String>,
}

impl Default for AnthropicOptions {
    fn default() -> Self {
        Self {
            model: "claude-sonnet-4-5".to_string(),
            base_url: "https://api.anthropic.com/v1".to_string(),
            api_key: None,
            timeout: 60.0,
            max_retries: 2,
            headers: Vec::new(),
            temperature: None,
            max_tokens: None,
            context_window: None,
            explicit: Vec::new(),
            credential_ref: None,
        }
    }
}

pub struct AnthropicProvider {
    state: ProviderState,
    pub model: String,
    pub base_url: String,
    api_key: String,
    timeout: f64,
    max_retries: u32,
    headers: Vec<(String, String)>,
    temperature: Option<f64>,
    max_tokens: Option<i64>,
    pub context_window: Option<i64>,
    explicit: Vec<(String, Value)>,
    credential_ref: Option<String>,
    transport: Arc<dyn HttpTransport>,
    sleeper: Arc<dyn Sleeper>,
    enforce_api_key: bool,
}

const SPEC_KEYS: [&str; 4] = [
    "context_window",
    "max_tokens",
    "temperature",
    "reasoning_effort",
];

impl AnthropicProvider {
    pub fn new(
        opts: AnthropicOptions,
        transport: Arc<dyn HttpTransport>,
        sleeper: Arc<dyn Sleeper>,
    ) -> Self {
        let api_key = opts
            .api_key
            .filter(|s| !s.is_empty())
            .or_else(|| env_nonempty("ANTHROPIC_API_KEY"))
            .unwrap_or_default();
        Self {
            state: ProviderState::new(),
            model: opts.model,
            base_url: opts.base_url.trim_end_matches('/').to_string(),
            api_key,
            timeout: opts.timeout,
            max_retries: opts.max_retries,
            headers: opts.headers,
            temperature: opts.temperature,
            max_tokens: opts.max_tokens,
            context_window: opts.context_window,
            explicit: opts.explicit,
            credential_ref: opts.credential_ref,
            transport,
            sleeper,
            enforce_api_key: false,
        }
    }

    pub fn with_api_key_check(mut self, enforce: bool) -> Self {
        self.enforce_api_key = enforce;
        self
    }

    pub fn api_key(&self) -> &str {
        &self.api_key
    }

    pub fn headers(&self) -> &[(String, String)] {
        &self.headers
    }

    pub fn max_retries(&self) -> u32 {
        self.max_retries
    }

    pub fn temperature(&self) -> Option<f64> {
        self.temperature
    }

    pub fn max_tokens(&self) -> Option<i64> {
        self.max_tokens
    }

    pub fn timeout(&self) -> f64 {
        self.timeout
    }

    pub fn explicit(&self) -> &[(String, Value)] {
        &self.explicit
    }

    pub(crate) fn model_fields(&self) -> Vec<(String, Value)> {
        SPEC_KEYS
            .iter()
            .filter_map(|k| {
                self.explicit
                    .iter()
                    .find(|(name, _)| name == k)
                    .map(|(_, v)| (k.to_string(), v.clone()))
            })
            .collect()
    }

    /// 镜像 `_to_anthropic_tools`：OpenAI 兼容 schema → Anthropic 格式；最后一项打 cache_control。
    pub fn to_anthropic_tools(tools: &[Value]) -> Vec<Value> {
        let mut out: Vec<Value> = Vec::new();
        for t in tools {
            let func: Value = match t.as_object() {
                Some(m) => match m.get("function") {
                    Some(f) => f.clone(),
                    None => t.clone(),
                },
                None => json!({}),
            };
            let schema = obj_get(&func, "parameters")
                .cloned()
                .or_else(|| obj_get(&func, "input_schema").cloned())
                .unwrap_or_else(|| json!({"type": "object"}));
            let mut item = Map::new();
            item.insert(
                "name".into(),
                obj_get(&func, "name").cloned().unwrap_or(json!("")),
            );
            item.insert(
                "description".into(),
                obj_get(&func, "description").cloned().unwrap_or(json!("")),
            );
            item.insert("input_schema".into(), schema);
            out.push(Value::Object(item));
        }
        if let Some(last) = out.last_mut() {
            if let Some(m) = last.as_object_mut() {
                m.insert("cache_control".into(), json!({"type": "ephemeral"}));
            }
        }
        out
    }

    /// 镜像 `_with_last_message_cache`：最后一条 user 消息打 cache_control（不修改调用方入参）。
    pub fn with_last_message_cache(payload: &mut Value) {
        let Some(msgs) = payload.get("messages").and_then(Value::as_array) else {
            return;
        };
        if msgs.is_empty() {
            return;
        }
        let last = msgs.last().cloned().unwrap_or(Value::Null);
        let Some(last_obj) = last.as_object() else {
            return;
        };
        if last_obj.get("role").and_then(Value::as_str) != Some("user") {
            return;
        }
        let marker = json!({"type": "ephemeral"});
        let content = last_obj.get("content").cloned().unwrap_or(Value::Null);
        let patched: Value = match &content {
            Value::String(s) => json!([{"type": "text", "text": s, "cache_control": marker}]),
            Value::Array(blocks) if !blocks.is_empty() => {
                let mut cloned: Vec<Value> = blocks
                    .iter()
                    .map(|b| b.clone())
                    .collect();
                let Some(last_block) = cloned.last_mut() else {
                    return;
                };
                let Some(block_obj) = last_block.as_object_mut() else {
                    return;
                };
                let btype = block_obj.get("type").and_then(Value::as_str).unwrap_or("");
                if !matches!(btype, "text" | "tool_result" | "image") {
                    return;
                }
                block_obj.insert("cache_control".into(), marker);
                Value::Array(cloned)
            }
            _ => return,
        };
        let mut new_last = last_obj.clone();
        new_last.insert("content".into(), patched);
        if let Some(arr) = payload.get_mut("messages").and_then(Value::as_array_mut) {
            if let Some(slot) = arr.last_mut() {
                *slot = Value::Object(new_last);
            }
        }
    }

    /// 镜像 `_parse_content`：content blocks → ChatReply（text 连接 / tool_use → ToolCallResult）。
    pub fn parse_content(blocks: &[Value]) -> ChatReply {
        let mut texts = String::new();
        let mut calls: Vec<ToolCall> = Vec::new();
        for c in blocks {
            match c.get("type").and_then(Value::as_str) {
                Some("text") => {
                    texts.push_str(
                        c.get("text")
                            .and_then(Value::as_str)
                            .unwrap_or(""),
                    );
                }
                Some("tool_use") => {
                    let args = match c.get("input") {
                        Some(v) if v.is_object() => v.clone(),
                        _ => json!({}),
                    };
                    calls.push(ToolCall::new(
                        c.get("name").and_then(Value::as_str).unwrap_or(""),
                        args,
                    ));
                }
                _ => {}
            }
        }
        if !calls.is_empty() {
            ChatReply::Result(ToolCallResult::new(texts, calls))
        } else {
            ChatReply::Text(texts)
        }
    }

    /// 镜像 `build_messages_prefix`：稳定前缀（system）打 cache_control。
    pub fn build_messages_prefix(system_parts: &[String], _tools: Option<&[Value]>) -> Value {
        let system_text = system_parts.join("\n");
        json!({"system": [{"type": "text", "text": system_text, "cache_control": {"type": "ephemeral"}}]})
    }

    /// 构建请求载荷（镜像 `chat` 中 payload 构造）。
    pub fn build_payload(&self, messages: &[Value], tools: Option<&[Value]>) -> Value {
        let system_parts: Vec<String> = messages
            .iter()
            .filter(|m| m.get("role").and_then(Value::as_str) == Some("system"))
            .map(|m| match m.get("content") {
                Some(Value::String(s)) => s.clone(),
                _ => String::new(),
            })
            .collect();
        let user_msgs: Vec<Value> = messages
            .iter()
            .filter(|m| m.get("role").and_then(Value::as_str) != Some("system"))
            .cloned()
            .collect();
        let max_tokens = self
            .max_tokens
            .filter(|v| *v != 0)
            .unwrap_or(4096);
        let mut payload = Map::new();
        payload.insert("model".into(), json!(self.model));
        payload.insert("messages".into(), Value::Array(user_msgs));
        payload.insert("max_tokens".into(), json!(max_tokens));
        if let Some(t) = self.temperature {
            payload.insert("temperature".into(), json!(t));
        }
        if let Some(tools) = tools {
            if !tools.is_empty() {
                payload.insert(
                    "tools".into(),
                    Value::Array(Self::to_anthropic_tools(tools)),
                );
            }
        }
        let mut payload = Value::Object(payload);
        Self::with_last_message_cache(&mut payload);
        if !system_parts.is_empty() {
            let sys = Self::build_messages_prefix(&system_parts, tools)
                .get("system")
                .cloned()
                .unwrap_or(Value::Null);
            if let Some(m) = payload.as_object_mut() {
                m.insert("system".into(), sys);
            }
        }
        payload
    }

    fn chat_once(&self, payload: &Value) -> Result<ChatReply, LlmError> {
        let mut headers: Vec<(String, String)> = vec![
            ("x-api-key".to_string(), self.api_key.clone()),
            ("anthropic-version".to_string(), "2023-06-01".to_string()),
            ("Content-Type".to_string(), "application/json".to_string()),
        ];
        for (k, v) in &self.headers {
            if let Some(slot) = headers.iter_mut().find(|(hk, _)| hk == k) {
                slot.1 = v.clone();
            } else {
                headers.push((k.clone(), v.clone()));
            }
        }
        let req = HttpRequest {
            url: format!("{}/messages", self.base_url),
            headers,
            body: payload.clone(),
            timeout_ms: (self.timeout * 1000.0) as u64,
        };
        let resp = self.transport.post(&req).map_err(|e| LlmError {
            message: e.message,
            status: e.status,
        })?;
        if resp.status >= 400 {
            return Err(LlmError::with_status(
                format!("HTTP {}", resp.status),
                resp.status,
            ));
        }
        let data: Value = match serde_json::from_str(&resp.body) {
            Ok(v) => v,
            Err(_) => {
                let snippet: String = resp.body.chars().take(120).collect();
                return Err(LlmError::new(format!(
                    "provider 返回非 JSON（status={}）: {}",
                    resp.status, snippet
                )));
            }
        };
        let u = data.get("usage").cloned().unwrap_or_else(|| json!({}));
        let inp = py_int_or_zero(obj_get(&u, "input_tokens"));
        let cr = py_int_or_zero(obj_get(&u, "cache_read_input_tokens"));
        let cw = py_int_or_zero(obj_get(&u, "cache_creation_input_tokens"));
        let usage = json!({
            "input": inp + cr + cw,
            "output": obj_get(&u, "output_tokens").cloned().unwrap_or(json!(0)),
            "cache_read": cr,
            "cache_write": cw,
        });
        self.state.record_usage(Some(&usage));
        let blocks = data
            .get("content")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        Ok(Self::parse_content(&blocks))
    }
}

impl LlmProvider for AnthropicProvider {
    fn name(&self) -> String {
        format!("anthropic:{}", self.model)
    }

    fn spec(&self) -> Value {
        let extra = self.model_fields();
        if self.base_url != "https://api.anthropic.com/v1"
            || !self.headers.is_empty()
            || self.credential_ref.is_some()
            || !extra.is_empty()
        {
            let mut m = Map::new();
            m.insert("type".into(), json!("anthropic"));
            m.insert("model".into(), json!(self.model));
            m.insert("base_url".into(), json!(self.base_url));
            if !self.headers.is_empty() {
                let h: Map<String, Value> = self
                    .headers
                    .iter()
                    .map(|(k, v)| (k.clone(), json!(v)))
                    .collect();
                m.insert("headers".into(), Value::Object(h));
            }
            for (k, v) in extra {
                m.insert(k, v);
            }
            if let Some(r) = &self.credential_ref {
                m.insert("credential_ref".into(), json!(r));
            }
            return Value::Object(m);
        }
        json!(format!("anthropic:{}", self.model))
    }

    fn cache_capabilities(&self) -> Value {
        json!({"server_prompt_cache": "anthropic"})
    }

    fn state(&self) -> &ProviderState {
        &self.state
    }

    fn chat(&self, messages: &[Value], tools: Option<&[Value]>) -> Result<ChatReply, LlmError> {
        if self.enforce_api_key && self.api_key.is_empty() {
            return Err(LlmError::new("未配置 ANTHROPIC_API_KEY"));
        }
        let payload = self.build_payload(messages, tools);
        retry_with_backoff(
            &self.state,
            self.max_retries,
            self.sleeper.as_ref(),
            |_| self.chat_once(&payload),
        )
    }

    fn credential_ref(&self) -> Option<String> {
        self.credential_ref.clone()
    }

    fn describe(&self) -> Value {
        json!({
            "name": self.name(),
            "spec": self.spec(),
            "cache_capabilities": self.cache_capabilities(),
            "supports_native_tools": self.supports_native_tools(),
            "call_count": self.call_count(),
            "model": self.model,
            "base_url": self.base_url,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "context_window": self.context_window,
            "max_retries": self.max_retries,
            "timeout": self.timeout,
            "headers": pairs_to_object(&self.headers),
            "explicit": explicit_to_object(&self.explicit),
            "credential_ref": self.credential_ref,
        })
    }
}
