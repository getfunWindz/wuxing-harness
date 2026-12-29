//! WUXING LLM 协议层（Rust 执行层 Phase 2 切片 1）——镜像 `wuxing/llm/`。
//!
//! 范围：provider 抽象 + usage 记账（含线程段）+ mock provider + `ToolCallingLlm`
//! 文本协议 + OpenAI 兼容 / Responses / Anthropic / DeepSeek 请求载荷与响应解析
//! + 模型预设（`wuxing/resources/model_presets.json` SSOT）+ 工厂 spec 解析 + 路由确定性路径。
//! 差分对照：`scripts/llm_parity.py`（Python ↔ Rust 逐调用 JSON 相等）。
//!
//! 边界（切片 1，见 `docs/WUXING_Rust迁移_Phase0_ADR_2026-12-24.md` §18）：真 HTTP 传输
//! （WinHTTP POST/SSE）留切片 2；凭据存储文件（`~/.wuxing/credentials.json`）仍 env-only；
//! `completion.extract_requested_paths`（完成门）与 Runner 单元循环留后续切片；不改默认引擎。

pub mod anthropic;
pub mod deepseek;
pub mod factory;
pub mod goal;
pub mod miniregex;
pub mod mock;
pub mod openai;
pub mod presets;
pub mod provider;
pub mod responses;
pub mod retry;
pub mod router;
pub mod sha256;
pub mod tool_client;
pub mod transport;
pub mod transport_winhttp;
pub mod types;
pub mod usage;
pub mod util;

pub use provider::LlmProvider;
pub use types::{ChatReply, LlmError, ToolCall, ToolCallResult};
