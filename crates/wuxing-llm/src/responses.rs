//! OpenAI Responses API provider（镜像 `wuxing/llm/openai.py:OpenAIResponsesProvider`）。
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

use serde_json::{json, Map, Value};

use crate::provider::LlmProvider;
use crate::retry::Sleeper;
use crate::transport::{HttpRequest, HttpTransport};
use crate::types::{ChatReply, LlmError, ToolCall, ToolCallResult};
use crate::usage::ProviderState;
use crate::util::{env_nonempty, explicit_to_object, obj_get, py_int_or_zero};

#[derive(Clone, Debug)]
pub struct ResponsesOptions {
    pub model: String,
    pub base_url: String,
    pub api_key: Option<String>,
    pub timeout: f64,
    pub max_retries: u32,
    pub temperature: Option<f64>,
    pub reasoning_effort: Option<String>,
    pub max_tokens: Option<i64>,
    pub context_window: Option<i64>,
    pub explicit: Vec<(String, Value)>,
    pub credential_ref: Option<String>,
}

impl Default for ResponsesOptions {
    fn default() -> Self {
        Self {
            model: "gpt-4o-mini".to_string(),
            base_url: "https://api.openai.com/v1".to_string(),
            api_key: None,
            timeout: 60.0,
            max_retries: 2,
            temperature: None,
            reasoning_effort: None,
            max_tokens: None,
            context_window: None,
            explicit: Vec::new(),
            credential_ref: None,
        }
    }
}

pub struct OpenAIResponsesProvider {
    state: ProviderState,
    pub model: String,
    pub base_url: String,
    api_key: String,
    timeout: f64,
    max_retries: u32,
    temperature: Option<f64>,
    reasoning_effort: Option<String>,
    max_tokens: Option<i64>,
    pub context_window: Option<i64>,
    explicit: Vec<(String, Value)>,
    credential_ref: Option<String>,
    cache_key: Mutex<String>,
    stream_unsupported: AtomicBool,
    last_stream_error: Mutex<String>,
    transport: Arc<dyn HttpTransport>,
    #[allow(dead_code)]
    sleeper: Arc<dyn Sleeper>,
    enforce_api_key: bool,
}

const SPEC_KEYS: [&str; 5] = [
    "context_window",
    "max_tokens",
    "temperature",
    "reasoning_effort",
    "max_tokens_field",
];

/// 纯流式增量解析结果（`chat_stream` 的 SSE 累积语义）。
#[derive(Clone, Debug, Default)]
pub struct StreamOutcome {
    pub reasoning: String,
    pub text: String,
    pub calls: Vec<ToolCall>,
    pub completed_usage: Option<Value>,
    pub completed_output: Option<Value>,
    pub last_stream_error: String,
    pub emitted: Vec<(String, String)>,
}


impl OpenAIResponsesProvider {
    pub fn new(
        opts: ResponsesOptions,
        transport: Arc<dyn HttpTransport>,
        sleeper: Arc<dyn Sleeper>,
    ) -> Self {
        let api_key = opts
            .api_key
            .filter(|s| !s.is_empty())
            .or_else(|| env_nonempty("OPENAI_API_KEY"))
            .unwrap_or_default();
        Self {
            state: ProviderState::new(),
            model: opts.model,
            base_url: opts.base_url.trim_end_matches('/').to_string(),
            api_key,
            timeout: opts.timeout,
            max_retries: opts.max_retries,
            temperature: opts.temperature,
            reasoning_effort: opts.reasoning_effort.filter(|s| !s.is_empty()),
            max_tokens: opts.max_tokens,
            context_window: opts.context_window,
            explicit: opts.explicit,
            credential_ref: opts.credential_ref,
            cache_key: Mutex::new(String::new()),
            stream_unsupported: AtomicBool::new(false),
            last_stream_error: Mutex::new(String::new()),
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

    pub fn max_retries(&self) -> u32 {
        self.max_retries
    }

    pub fn temperature(&self) -> Option<f64> {
        self.temperature
    }

    pub fn reasoning_effort(&self) -> Option<&str> {
        self.reasoning_effort.as_deref()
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

    pub fn last_stream_error(&self) -> String {
        self.last_stream_error.lock().unwrap().clone()
    }

    pub fn supports_stream(&self) -> bool {
        !self.stream_unsupported.load(Ordering::SeqCst)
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

    /// 镜像 `_build_payload`（Responses 请求载荷；chat 与 chat_stream 共用）。
    pub fn build_payload(&self, messages: &[Value], tools: Option<&[Value]>) -> Value {
        let system_parts: Vec<String> = messages
            .iter()
            .filter(|m| m.get("role").and_then(Value::as_str) == Some("system"))
            .map(|m| match m.get("content") {
                Some(Value::String(s)) => s.clone(),
                _ => String::new(),
            })
            .collect();
        let input: Vec<Value> = messages
            .iter()
            .filter(|m| m.get("role").and_then(Value::as_str) != Some("system"))
            .cloned()
            .collect();
        let mut payload = Map::new();
        payload.insert("model".into(), json!(self.model));
        payload.insert("input".into(), Value::Array(input));
        payload.insert("instructions".into(), json!(system_parts.join("\n")));
        if let Some(tools) = tools {
            if !tools.is_empty() {
                let flat: Vec<Value> = tools
                    .iter()
                    .map(|t| {
                        let func = obj_get(t, "function").cloned().unwrap_or_else(|| json!({}));
                        let name = obj_get(&func, "name")
                            .and_then(Value::as_str)
                            .unwrap_or("");
                        let desc = obj_get(&func, "description")
                            .and_then(Value::as_str)
                            .unwrap_or("");
                        let params = match obj_get(&func, "parameters") {
                            Some(v) if !v.is_null() && !is_falsy(v) => v.clone(),
                            _ => json!({"type": "object", "properties": {}}),
                        };
                        json!({"type": "function", "name": name, "description": desc, "parameters": params})
                    })
                    .collect();
                payload.insert("tools".into(), Value::Array(flat));
            }
        }
        if let Some(t) = self.temperature {
            payload.insert("temperature".into(), json!(t));
        }
        if let Some(effort) = &self.reasoning_effort {
            payload.insert("reasoning".into(), json!({"effort": effort}));
        }
        if let Some(mt) = self.max_tokens {
            if mt != 0 {
                payload.insert("max_output_tokens".into(), json!(mt));
            }
        }
        let cache_key = self.cache_key.lock().unwrap().clone();
        if !cache_key.is_empty() {
            let clamped: String = cache_key.chars().take(64).collect();
            payload.insert("prompt_cache_key".into(), json!(clamped));
        }
        Value::Object(payload)
    }

    /// 镜像 `_record_responses_usage`（空/非对象 usage 不落账）。
    fn record_responses_usage(&self, u: &Value) {
        let Some(map) = u.as_object() else { return };
        if map.is_empty() {
            return;
        }
        let det = obj_get(u, "input_tokens_details").cloned().unwrap_or_else(|| json!({}));
        let cache_read = py_int_or_zero(obj_get(&det, "cached_tokens"));
        let odet = obj_get(u, "output_tokens_details").cloned().unwrap_or_else(|| json!({}));
        let rt = obj_get(&odet, "reasoning_tokens")
            .filter(|v| !v.is_null())
            .cloned();
        let mut usage = Map::new();
        usage.insert(
            "input".into(),
            obj_get(u, "input_tokens").cloned().unwrap_or(json!(0)),
        );
        usage.insert(
            "output".into(),
            obj_get(u, "output_tokens").cloned().unwrap_or(json!(0)),
        );
        usage.insert("cache_read".into(), json!(cache_read));
        usage.insert("cache_write".into(), json!(0));
        if let Some(v) = rt {
            usage.insert("reasoning_tokens".into(), v);
        }
        self.state.record_usage(Some(&Value::Object(usage)));
    }

    /// 镜像 `_parse_output_blocks`：output[] → (texts, calls, reasonings)。
    pub fn parse_output_blocks(output: &Value) -> (Vec<String>, Vec<ToolCall>, Vec<String>) {
        let mut texts = Vec::new();
        let mut calls = Vec::new();
        let mut reasonings = Vec::new();
        let Some(blocks) = output.as_array() else {
            return (texts, calls, reasonings);
        };
        for block in blocks {
            let Some(b) = block.as_object() else { continue };
            let btype = b.get("type").and_then(Value::as_str).unwrap_or("");
            if btype == "function_call" {
                let raw_args = match b.get("arguments") {
                    Some(Value::String(s)) => s.clone(),
                    Some(Value::Null) | None => "{}".to_string(),
                    Some(other) => other.to_string(),
                };
                let args = match serde_json::from_str::<Value>(&raw_args) {
                    Ok(v) if v.is_object() => v,
                    _ => json!({}),
                };
                calls.push(ToolCall::new(
                    b.get("name").and_then(Value::as_str).unwrap_or(""),
                    args,
                ));
                continue;
            }
            if btype == "reasoning" {
                if let Some(Value::Array(summary)) = b.get("summary") {
                    for s in summary {
                        if let Some(t) = s.as_object().and_then(|o| o.get("text")) {
                            if !is_falsy(t) {
                                reasonings.push(py_string(t));
                            }
                        }
                    }
                }
                if let Some(Value::Array(content)) = b.get("content") {
                    for c in content {
                        if let Some(co) = c.as_object() {
                            if co.get("type").and_then(Value::as_str) == Some("reasoning_text")
                                && co.get("text").map(|t| !is_falsy(t)).unwrap_or(false)
                            {
                                reasonings.push(py_string(co.get("text").unwrap()));
                            }
                        }
                    }
                }
                continue;
            }
            if let Some(Value::Array(content)) = b.get("content") {
                for c in content {
                    if let Some(co) = c.as_object() {
                        if co.get("type").and_then(Value::as_str) == Some("output_text") {
                            texts.push(match co.get("text") {
                                Some(Value::String(s)) => s.clone(),
                                Some(v) if !v.is_null() => py_string(v),
                                _ => String::new(),
                            });
                        }
                    }
                }
            }
        }
        (texts, calls, reasonings)
    }

    fn post_headers(&self) -> Vec<(String, String)> {
        vec![
            ("Authorization".to_string(), format!("Bearer {}", self.api_key)),
            ("Content-Type".to_string(), "application/json".to_string()),
        ]
    }

    /// `chat`：retry 无退避（镜像 Python `for attempt in range(max_retries+1)`）。
    fn do_chat(&self, messages: &[Value], tools: Option<&[Value]>) -> Result<ChatReply, LlmError> {
        if self.enforce_api_key && self.api_key.is_empty() {
            return Err(LlmError::new("未配置 OPENAI_API_KEY"));
        }
        let payload = self.build_payload(messages, tools);
        let mut last_err: Option<LlmError> = None;
        for attempt in 0..=self.max_retries {
            self.state.bump_call();
            let req = HttpRequest {
                url: format!("{}/responses", self.base_url),
                headers: self.post_headers(),
                body: payload.clone(),
                timeout_ms: (self.timeout * 1000.0) as u64,
            };
            let resp = match self.transport.post(&req) {
                Ok(r) => r,
                Err(e) => {
                    last_err = Some(LlmError {
                        message: e.message,
                        status: e.status,
                    });
                    if attempt < self.max_retries {
                        continue;
                    }
                    return Err(last_err.unwrap());
                }
            };
            if resp.status >= 400 {
                last_err = Some(LlmError::with_status(
                    format!("HTTP {}", resp.status),
                    resp.status,
                ));
                if attempt < self.max_retries {
                    continue;
                }
                return Err(last_err.unwrap());
            }
            let data: Value = serde_json::from_str(&resp.body)
                .map_err(|e| LlmError::new(format!("响应非 JSON：{e}")))?;
            let usage_v = data.get("usage").cloned().unwrap_or_else(|| json!({}));
            self.record_responses_usage(&usage_v);
            let (texts, calls, reasonings) =
                Self::parse_output_blocks(data.get("output").unwrap_or(&Value::Null));
            if !reasonings.is_empty() {
                self.state.record_reasoning(&reasonings.join("\n"));
            }
            let text = texts
                .iter()
                .filter(|t| !t.is_empty())
                .cloned()
                .collect::<Vec<_>>()
                .join("\n");
            if !calls.is_empty() {
                return Ok(ChatReply::Result(ToolCallResult::new(text, calls)));
            }
            return Ok(ChatReply::Text(if text.is_empty() {
                "(empty response)".to_string()
            } else {
                text
            }));
        }
        Err(last_err.unwrap_or_else(|| LlmError::new("chat failed")))
    }

    /// 解析 SSE 行（镜像 `chat_stream` 内 for 循环的累积逻辑；不触网）。
    pub fn parse_sse_stream<S: AsRef<str>>(lines: &[S]) -> StreamOutcome {
        let mut reasoning_parts: Vec<String> = Vec::new();
        let mut text_parts: Vec<(String, String)> = Vec::new();
        let mut args_parts: Vec<(String, String)> = Vec::new();
        let mut calls: Vec<ToolCall> = Vec::new();
        let mut completed_output: Option<Value> = None;
        let mut completed_usage: Option<Value> = None;
        let mut last_stream_error = String::new();
        let mut emitted: Vec<(String, String)> = Vec::new();

        for raw in lines {
            let line = raw.as_ref();
            if line.is_empty() || line.starts_with(':') || line.starts_with("event:") {
                continue;
            }
            if !line.starts_with("data:") {
                continue;
            }
            let data_str = line[5..].trim();
            if data_str == "[DONE]" {
                break;
            }
            let evt: Value = match serde_json::from_str(data_str) {
                Ok(v) => v,
                Err(_) => continue,
            };
            let Some(e) = evt.as_object() else { continue };
            let etype = e.get("type").and_then(Value::as_str).unwrap_or("");
            match etype {
                "response.reasoning_text.delta" => {
                    let delta = e
                        .get("delta")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string();
                    if !delta.is_empty() {
                        reasoning_parts.push(delta.clone());
                        emitted.push(("reasoning".to_string(), delta));
                    }
                }
                "response.output_text.delta" => {
                    let delta = e
                        .get("delta")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string();
                    if !delta.is_empty() {
                        let iid = e
                            .get("item_id")
                            .and_then(Value::as_str)
                            .unwrap_or("")
                            .to_string();
                        match text_parts.iter_mut().find(|(k, _)| *k == iid) {
                            Some((_, buf)) => buf.push_str(&delta),
                            None => text_parts.push((iid, delta.clone())),
                        }
                        emitted.push(("text".to_string(), delta));
                    }
                }
                "response.function_call_arguments.delta" => {
                    let delta = e
                        .get("delta")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string();
                    if !delta.is_empty() {
                        let iid = e
                            .get("item_id")
                            .and_then(Value::as_str)
                            .unwrap_or("")
                            .to_string();
                        match args_parts.iter_mut().find(|(k, _)| *k == iid) {
                            Some((_, buf)) => buf.push_str(&delta),
                            None => args_parts.push((iid, delta)),
                        }
                    }
                }
                "response.output_item.done" => {
                    if let Some(item) = e.get("item").and_then(Value::as_object) {
                        if item.get("type").and_then(Value::as_str) == Some("function_call") {
                            let raw_args = match item.get("arguments") {
                                Some(Value::String(s)) => s.clone(),
                                Some(Value::Null) | None => {
                                    let iid = item
                                        .get("id")
                                        .and_then(Value::as_str)
                                        .or_else(|| {
                                            e.get("item_id").and_then(Value::as_str)
                                        })
                                        .unwrap_or("");
                                    args_parts
                                        .iter()
                                        .find(|(k, _)| k == iid)
                                        .map(|(_, v)| v.clone())
                                        .unwrap_or_default()
                                }
                                Some(other) => other.to_string(),
                            };
                            let args = match serde_json::from_str::<Value>(&raw_args) {
                                Ok(v) if v.is_object() => v,
                                _ => json!({}),
                            };
                            calls.push(ToolCall::new(
                                item.get("name").and_then(Value::as_str).unwrap_or(""),
                                args,
                            ));
                        }
                    }
                }
                "response.completed" => {
                    if let Some(r) = e.get("response").and_then(Value::as_object) {
                        completed_output = Some(
                            r.get("output").cloned().unwrap_or(Value::Null),
                        );
                        completed_usage = Some(
                            r.get("usage").cloned().unwrap_or_else(|| json!({})),
                        );
                    }
                }
                "response.failed" | "response.incomplete" => {
                    let r = e.get("response").and_then(Value::as_object);
                    let err = r
                        .and_then(|r| r.get("error"))
                        .and_then(Value::as_object);
                    let msg = err
                        .and_then(|er| er.get("message").or_else(|| er.get("code")))
                        .filter(|v| !is_falsy(v))
                        .map(py_string)
                        .unwrap_or_else(|| etype.to_string());
                    last_stream_error = msg;
                }
                _ => {}
            }
        }

        let mut text = text_parts
            .iter()
            .filter(|(_, buf)| !buf.is_empty())
            .map(|(_, buf)| buf.clone())
            .collect::<Vec<_>>()
            .join("\n");
        let mut reasoning = reasoning_parts.join("");
        if completed_output.is_some() && (text.is_empty() || calls.is_empty() || reasoning.is_empty()) {
            let (f_texts, f_calls, f_reasonings) =
                Self::parse_output_blocks(completed_output.as_ref().unwrap());
            if text.is_empty() {
                text = f_texts
                    .iter()
                    .filter(|t| !t.is_empty())
                    .cloned()
                    .collect::<Vec<_>>()
                    .join("\n");
            }
            if calls.is_empty() {
                calls = f_calls;
            }
            if reasoning.is_empty() {
                reasoning = f_reasonings.join("\n");
            }
        }
        StreamOutcome {
            reasoning,
            text,
            calls,
            completed_usage,
            completed_output,
            last_stream_error,
            emitted,
        }
    }

    /// 流式路径的收尾（对给定 SSE 行做与 Python `chat_stream` 成功分支同构的累积并落账）。
    pub fn chat_stream_from_lines(
        &self,
        lines: &[String],
    ) -> Result<ChatReply, LlmError> {
        self.state.bump_call();
        let outcome = Self::parse_sse_stream(lines);
        if let Some(u) = &outcome.completed_usage {
            self.record_responses_usage(u);
        }
        if !outcome.reasoning.is_empty() {
            self.state.record_reasoning(&outcome.reasoning);
        }
        *self.last_stream_error.lock().unwrap() = outcome.last_stream_error.clone();
        if !outcome.calls.is_empty() {
            return Ok(ChatReply::Result(ToolCallResult::new(
                outcome.text,
                outcome.calls,
            )));
        }
        Ok(ChatReply::Text(if outcome.text.is_empty() {
            "(empty response)".to_string()
        } else {
            outcome.text
        }))
    }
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

fn py_string(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

impl LlmProvider for OpenAIResponsesProvider {
    fn name(&self) -> String {
        format!("openai-responses:{}", self.model)
    }

    fn spec(&self) -> Value {
        let extra = self.model_fields();
        if self.base_url != "https://api.openai.com/v1"
            || self.credential_ref.is_some()
            || !extra.is_empty()
        {
            let mut m = Map::new();
            m.insert("type".into(), json!("responses"));
            m.insert("model".into(), json!(self.model));
            m.insert("base_url".into(), json!(self.base_url));
            for (k, v) in extra {
                m.insert(k, v);
            }
            if let Some(r) = &self.credential_ref {
                m.insert("credential_ref".into(), json!(r));
            }
            return Value::Object(m);
        }
        json!(format!("responses:{}", self.model))
    }

    fn state(&self) -> &ProviderState {
        &self.state
    }

    fn chat(&self, messages: &[Value], tools: Option<&[Value]>) -> Result<ChatReply, LlmError> {
        self.do_chat(messages, tools)
    }

    fn set_cache_key(&self, key: &str) {
        *self.cache_key.lock().unwrap() = key.to_string();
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
            "reasoning_effort": self.reasoning_effort,
            "max_tokens": self.max_tokens,
            "context_window": self.context_window,
            "max_retries": self.max_retries,
            "timeout": self.timeout,
            "explicit": explicit_to_object(&self.explicit),
            "credential_ref": self.credential_ref,
            "stream_unsupported": self.stream_unsupported.load(Ordering::SeqCst),
            "last_stream_error": self.last_stream_error(),
        })
    }
}
