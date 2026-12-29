//! DeepSeek provider（镜像 `wuxing/llm/deepseek.py`：OpenAI 兼容默认配置 + 专属 name/spec/缓存能力）。
use std::sync::Arc;

use serde_json::{json, Map, Value};

use crate::openai::{OpenAiChatProvider, OpenAiOptions};
use crate::provider::LlmProvider;
use crate::retry::Sleeper;
use crate::transport::HttpTransport;
use crate::types::{ChatReply, LlmError};
use crate::usage::ProviderState;
use crate::util::env_nonempty;

pub struct DeepSeekLlmProvider {
    inner: OpenAiChatProvider,
}

impl DeepSeekLlmProvider {
    pub fn new(
        opts: OpenAiOptions,
        transport: Arc<dyn HttpTransport>,
        sleeper: Arc<dyn Sleeper>,
    ) -> Self {
        let mut opts = opts;
        if opts.api_key.as_deref().map(|s| s.is_empty()).unwrap_or(true) {
            opts.api_key = env_nonempty("DEEPSEEK_API_KEY");
        }
        let inner = OpenAiChatProvider::new(opts, transport, sleeper).with_server_cache("none");
        Self { inner }
    }

    pub fn inner(&self) -> &OpenAiChatProvider {
        &self.inner
    }

    pub fn build_payload(&self, prefix_parts: &[String], tools: Option<&[Value]>) -> Value {
        self.inner.build_payload(prefix_parts, tools)
    }
}

impl LlmProvider for DeepSeekLlmProvider {
    fn name(&self) -> String {
        format!("deepseek:{}", self.inner.model)
    }

    fn spec(&self) -> Value {
        let extra = self.inner.model_fields();
        if self.inner.base_url != "https://api.deepseek.com"
            || !self.inner.headers().is_empty()
            || self.inner.credential_ref().is_some()
            || !extra.is_empty()
        {
            let mut m = Map::new();
            m.insert("type".into(), json!("deepseek"));
            m.insert("model".into(), json!(self.inner.model));
            m.insert("base_url".into(), json!(self.inner.base_url));
            if !self.inner.headers().is_empty() {
                let h: Map<String, Value> = self
                    .inner
                    .headers()
                    .iter()
                    .map(|(k, v)| (k.clone(), json!(v)))
                    .collect();
                m.insert("headers".into(), Value::Object(h));
            }
            for (k, v) in extra {
                m.insert(k, v);
            }
            if let Some(r) = self.inner.credential_ref() {
                m.insert("credential_ref".into(), json!(r));
            }
            return Value::Object(m);
        }
        json!(format!("deepseek:{}", self.inner.model))
    }

    fn cache_capabilities(&self) -> Value {
        json!({"server_prompt_cache": "none"})
    }

    fn state(&self) -> &ProviderState {
        self.inner.state()
    }

    fn chat(&self, messages: &[Value], tools: Option<&[Value]>) -> Result<ChatReply, LlmError> {
        self.inner.chat(messages, tools)
    }

    fn set_cache_key(&self, key: &str) {
        self.inner.set_cache_key(key);
    }

    fn credential_ref(&self) -> Option<String> {
        self.inner.credential_ref()
    }

    fn describe(&self) -> Value {
        let mut v = self.inner.describe();
        if let Some(m) = v.as_object_mut() {
            m.insert("name".into(), json!(self.name()));
            m.insert("spec".into(), self.spec());
            m.insert("cache_capabilities".into(), self.cache_capabilities());
        }
        v
    }
}
