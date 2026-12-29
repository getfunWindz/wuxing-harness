//! HTTP 传输抽象（真传输 = `WinHttpTransport`，见 `transport_winhttp.rs`；测试/差分注入 fake）。
use std::sync::Arc;

use serde_json::Value;

/// 出站 POST JSON 请求。
#[derive(Clone, Debug)]
pub struct HttpRequest {
    pub url: String,
    pub headers: Vec<(String, String)>,
    pub body: Value,
    pub timeout_ms: u64,
}

/// 响应（status + 原始 body 文本）。
#[derive(Clone, Debug)]
pub struct HttpResponse {
    pub status: u16,
    pub body: String,
}

/// 传输错误（`status` 用于重试判定：400≤status<500 且 ≠408/429 不可重试）。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct HttpError {
    pub message: String,
    pub status: Option<u16>,
}

impl HttpError {
    pub fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
            status: None,
        }
    }

    pub fn with_status(message: impl Into<String>, status: u16) -> Self {
        Self {
            message: message.into(),
            status: Some(status),
        }
    }
}

pub trait HttpTransport: Send + Sync {
    fn post(&self, req: &HttpRequest) -> Result<HttpResponse, HttpError>;

    /// POST 并返回 SSE 行（默认：整包 body 按行切分；真传输可覆盖为增量读取）。
    /// 配合 `OpenAIResponsesProvider::parse_sse_stream` / `chat_stream_from_lines`。
    fn post_sse(&self, req: &HttpRequest) -> Result<Vec<String>, HttpError> {
        let resp = self.post(req)?;
        Ok(resp.body.lines().map(|line| line.to_string()).collect())
    }
}

/// 未接入真实传输时的占位（调用即报错；真传输见 `transport_winhttp.rs`）。
pub struct UnimplementedTransport;

impl HttpTransport for UnimplementedTransport {
    fn post(&self, _req: &HttpRequest) -> Result<HttpResponse, HttpError> {
        Err(HttpError::new("HTTP 传输未接入（使用 WinHttpTransport 或注入 fake）"))
    }
}

pub fn unimplemented_transport() -> Arc<dyn HttpTransport> {
    Arc::new(UnimplementedTransport)
}
