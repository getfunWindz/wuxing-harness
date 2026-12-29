//! provider 抽象（镜像 `wuxing/protocols.py:LlmProvider` + `base.py` 状态面）。
use serde_json::{json, Value};

use crate::types::{ChatReply, LlmError};
use crate::usage::{ProviderState, UsageRecord};

pub trait LlmProvider: Send + Sync {
    fn name(&self) -> String;

    /// 可回构配置 spec（默认 = `name()`）。
    fn spec(&self) -> Value {
        Value::String(self.name())
    }

    /// 服务端前缀缓存能力声明。
    fn cache_capabilities(&self) -> Value {
        json!({"server_prompt_cache": "none"})
    }

    /// 原生工具调用能力声明。
    fn supports_native_tools(&self) -> bool {
        true
    }

    /// 差分对照用属性快照（默认：公共字段；各 provider 扩展）。
    fn describe(&self) -> Value {
        json!({
            "name": self.name(),
            "spec": self.spec(),
            "cache_capabilities": self.cache_capabilities(),
            "supports_native_tools": self.supports_native_tools(),
            "call_count": self.call_count(),
        })
    }

    fn chat(&self, messages: &[Value], tools: Option<&[Value]>) -> Result<ChatReply, LlmError>;

    /// 记账状态（call_count / usage_history / 线程段 / reasoning）。
    fn state(&self) -> &ProviderState;

    fn call_count(&self) -> u64 {
        self.state().call_count()
    }

    fn usage_history(&self) -> Vec<UsageRecord> {
        self.state().usage_history()
    }

    fn take_reasoning(&self) -> String {
        self.state().take_reasoning()
    }

    /// 会话亲和缓存键透传（OpenAI 兼容 provider 生效）。
    fn set_cache_key(&self, _key: &str) {}

    /// 凭据引用（spec 回构保留）。
    fn credential_ref(&self) -> Option<String> {
        None
    }
}
