//! OpenAI 兼容 chat/completions provider（镜像 `wuxing/llm/openai.py:OpenAIChatProvider`）。
use std::sync::{Arc, Mutex};

use serde_json::{json, Map, Value};

use crate::provider::LlmProvider;
use crate::retry::{retry_with_backoff, Sleeper};
use crate::sha256::sha256_hex;
use crate::transport::{HttpRequest, HttpTransport};
use crate::types::{ChatReply, LlmError, ToolCall, ToolCallResult};
use crate::usage::ProviderState;
use crate::util::{
    env_nonempty, explicit_to_object, obj_get, pairs_to_object, py_int_or_zero, py_str_or_empty,
};

/// 重试温度递增序列（`_TEMP_SEQ`）。
pub const TEMP_SEQ: [f64; 4] = [0.0, 0.3, 0.6, 0.9];

/// 构造选项（对应 Python `OpenAIChatProvider.__init__` 参数）。
#[derive(Clone, Debug)]
pub struct OpenAiOptions {
    pub model: String,
    pub base_url: String,
    pub api_key: Option<String>,
    pub timeout: f64,
    pub max_retries: u32,
    pub headers: Vec<(String, String)>,
    pub temperature: Option<f64>,
    pub reasoning_effort: Option<String>,
    pub max_tokens: Option<i64>,
    pub context_window: Option<i64>,
    pub max_tokens_field: Option<String>,
    /// 用户显式项（spec 回构仅回写这些键）。
    pub explicit: Vec<(String, Value)>,
    pub credential_ref: Option<String>,
}

impl Default for OpenAiOptions {
    fn default() -> Self {
        Self {
            model: "deepseek-chat".to_string(),
            base_url: "https://api.deepseek.com".to_string(),
            api_key: None,
            timeout: 60.0,
            max_retries: 2,
            headers: Vec::new(),
            temperature: None,
            reasoning_effort: None,
            max_tokens: None,
            context_window: None,
            max_tokens_field: None,
            explicit: Vec::new(),
            credential_ref: None,
        }
    }
}

pub struct OpenAiChatProvider {
    state: ProviderState,
    pub model: String,
    pub base_url: String,
    api_key: String,
    timeout: f64,
    max_retries: u32,
    headers: Vec<(String, String)>,
    temperature: Option<f64>,
    reasoning_effort: Option<String>,
    max_tokens: Option<i64>,
    pub context_window: Option<i64>,
    max_tokens_field: String,
    explicit: Vec<(String, Value)>,
    credential_ref: Option<String>,
    cache_key: Mutex<String>,
    transport: Arc<dyn HttpTransport>,
    sleeper: Arc<dyn Sleeper>,
    enforce_api_key: bool,
    server_cache: &'static str,
}

const SPEC_KEYS: [&str; 5] = [
    "context_window",
    "max_tokens",
    "temperature",
    "reasoning_effort",
    "max_tokens_field",
];

impl OpenAiChatProvider {
    pub fn new(
        opts: OpenAiOptions,
        transport: Arc<dyn HttpTransport>,
        sleeper: Arc<dyn Sleeper>,
    ) -> Self {
        let api_key = opts
            .api_key
            .filter(|s| !s.is_empty())
            .or_else(|| env_nonempty("OPENAI_API_KEY"))
            .or_else(|| env_nonempty("DEEPSEEK_API_KEY"))
            .unwrap_or_default();
        let max_tokens_field = opts
            .max_tokens_field
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "max_tokens".to_string());
        Self {
            state: ProviderState::new(),
            model: opts.model,
            base_url: opts.base_url.trim_end_matches('/').to_string(),
            api_key,
            timeout: opts.timeout,
            max_retries: opts.max_retries,
            headers: opts.headers,
            temperature: opts.temperature,
            reasoning_effort: opts.reasoning_effort.filter(|s| !s.is_empty()),
            max_tokens: opts.max_tokens,
            context_window: opts.context_window,
            max_tokens_field,
            explicit: opts.explicit,
            credential_ref: opts.credential_ref,
            cache_key: Mutex::new(String::new()),
            transport,
            sleeper,
            enforce_api_key: false,
            server_cache: "openai-completions",
        }
    }

    /// 覆写服务端缓存能力声明（DeepSeek 用 `"none"`）。
    pub fn with_server_cache(mut self, mode: &'static str) -> Self {
        self.server_cache = mode;
        self
    }

    /// 由 factory 构造时启用「缺 key 即报错」（对应 Python `_http is requests` 检查）。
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

    pub fn max_tokens_field(&self) -> &str {
        &self.max_tokens_field
    }

    pub fn headers(&self) -> &[(String, String)] {
        &self.headers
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

    fn temp_for(&self, attempt: usize) -> Option<f64> {
        let t = self.temperature?;
        if attempt == 0 {
            return Some(t);
        }
        let seq = TEMP_SEQ[attempt.min(TEMP_SEQ.len() - 1)];
        Some(if t > seq { t } else { seq })
    }

    /// 镜像 `build_payload(prefix_parts, tools)`（P10 E1：OpenAI 兼容前缀缓存键）。
    pub fn build_payload(&self, prefix_parts: &[String], _tools: Option<&[Value]>) -> Value {
        let mut m = Map::new();
        m.insert("model".into(), json!(self.model));
        m.insert("temperature".into(), json!(0.0));
        if self.server_cache == "openai-completions" {
            m.insert(
                "prompt_cache_key".into(),
                json!(sha256_hex(prefix_parts.join("|").as_bytes())),
            );
        }
        Value::Object(m)
    }

    fn chat_raw(
        &self,
        messages: &[Value],
        temperature: Option<f64>,
        tools: Option<&[Value]>,
    ) -> Result<ChatReply, LlmError> {
        let mut payload = Map::new();
        payload.insert("model".into(), json!(self.model));
        payload.insert("messages".into(), Value::Array(messages.to_vec()));
        if let Some(t) = temperature {
            payload.insert("temperature".into(), json!(t));
        }
        if let Some(effort) = &self.reasoning_effort {
            payload.insert("reasoning_effort".into(), json!(effort));
        }
        if let Some(mt) = self.max_tokens {
            payload.insert(self.max_tokens_field.clone(), json!(mt));
        }
        if let Some(tools) = tools {
            if !tools.is_empty() {
                payload.insert("tools".into(), Value::Array(tools.to_vec()));
            }
        }
        let cache_key = self.cache_key.lock().unwrap().clone();
        if !cache_key.is_empty() {
            let clamped: String = cache_key.chars().take(64).collect();
            payload.insert("prompt_cache_key".into(), json!(clamped));
        }

        let mut headers: Vec<(String, String)> = vec![
            ("Authorization".to_string(), format!("Bearer {}", self.api_key)),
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
            url: format!("{}/chat/completions", self.base_url),
            headers,
            body: Value::Object(payload),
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
        let data: Value = serde_json::from_str(&resp.body)
            .map_err(|e| LlmError::new(format!("响应非 JSON：{e}")))?;
        let msg = data
            .get("choices")
            .and_then(|c| c.get(0))
            .and_then(|c| c.get("message"))
            .cloned()
            .ok_or_else(|| LlmError::new("响应缺少 choices[0].message"))?;
        let rc = {
            let a = py_str_or_empty(obj_get(&msg, "reasoning_content"));
            if !a.is_empty() {
                a
            } else {
                py_str_or_empty(obj_get(&msg, "reasoning"))
            }
        };
        if !rc.is_empty() {
            self.state.record_reasoning(&rc);
        }
        // usage 解析（OpenAI official cached_tokens / DeepSeek prompt_cache_hit_tokens）
        let u = data.get("usage").cloned().unwrap_or_else(|| json!({}));
        let cache_read_val: Value = match obj_get(&u, "prompt_tokens_details") {
            Some(d) if d.is_object() => obj_get(d, "cached_tokens").cloned().unwrap_or(json!(0)),
            _ => obj_get(&u, "prompt_cache_hit_tokens").cloned().unwrap_or(json!(0)),
        };
        let cache_read_i = py_int_or_zero(Some(&cache_read_val));
        let cache_miss = match obj_get(&u, "prompt_cache_miss_tokens") {
            Some(v) if !v.is_null() => Some(v.clone()),
            _ => {
                let pt = py_int_or_zero(obj_get(&u, "prompt_tokens"));
                if pt > 0 {
                    Some(json!((pt - cache_read_i).max(0)))
                } else {
                    None
                }
            }
        };
        let rt = obj_get(&u, "completion_tokens_details")
            .and_then(|d| obj_get(d, "reasoning_tokens"))
            .filter(|v| !v.is_null())
            .cloned();
        let mut usage_map = Map::new();
        usage_map.insert(
            "input".into(),
            obj_get(&u, "prompt_tokens").cloned().unwrap_or(json!(0)),
        );
        usage_map.insert(
            "output".into(),
            obj_get(&u, "completion_tokens").cloned().unwrap_or(json!(0)),
        );
        usage_map.insert("cache_read".into(), cache_read_val);
        usage_map.insert("cache_write".into(), json!(0));
        if let Some(v) = cache_miss {
            usage_map.insert("cache_miss".into(), v);
        }
        if let Some(v) = rt {
            usage_map.insert("reasoning_tokens".into(), v);
        }
        self.state.record_usage(Some(&Value::Object(usage_map)));

        // 原生 tool_calls
        if let Some(Value::Array(tcs)) = obj_get(&msg, "tool_calls") {
            if !tcs.is_empty() {
                let mut calls = Vec::new();
                for tc in tcs {
                    let func = obj_get(tc, "function").cloned().unwrap_or_else(|| json!({}));
                    let raw_args = obj_get(&func, "arguments")
                        .and_then(Value::as_str)
                        .unwrap_or("{}");
                    let args: Value = serde_json::from_str(raw_args).unwrap_or_else(|_| json!({}));
                    calls.push(ToolCall::new(
                        py_str_or_empty(obj_get(&func, "name")),
                        args,
                    ));
                }
                return Ok(ChatReply::Result(ToolCallResult::new(
                    py_str_or_empty(obj_get(&msg, "content")),
                    calls,
                )));
            }
        }
        Ok(ChatReply::Text(py_str_or_empty(obj_get(&msg, "content"))))
    }

    fn do_chat(&self, messages: &[Value], tools: Option<&[Value]>) -> Result<ChatReply, LlmError> {
        if self.enforce_api_key && self.api_key.is_empty() {
            return Err(LlmError::new(
                "未配置 API key（OPENAI_API_KEY 或构造/api_key 参数）",
            ));
        }
        retry_with_backoff(
            &self.state,
            self.max_retries,
            self.sleeper.as_ref(),
            |attempt| {
                let temp = self.temp_for(attempt as usize);
                self.chat_raw(messages, temp, tools)
            },
        )
    }
}

impl LlmProvider for OpenAiChatProvider {
    fn name(&self) -> String {
        format!("openai-compat:{}", self.model)
    }

    fn spec(&self) -> Value {
        let extra = self.model_fields();
        if self.base_url != "https://api.openai.com/v1"
            || !self.headers.is_empty()
            || self.credential_ref.is_some()
            || !extra.is_empty()
        {
            let mut m = Map::new();
            m.insert("type".into(), json!("openai"));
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
        json!(format!("openai:{}", self.model))
    }

    fn cache_capabilities(&self) -> Value {
        json!({"server_prompt_cache": self.server_cache})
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
            "headers": pairs_to_object(&self.headers),
            "explicit": explicit_to_object(&self.explicit),
            "max_tokens_field": self.max_tokens_field,
            "credential_ref": self.credential_ref,
        })
    }
}
