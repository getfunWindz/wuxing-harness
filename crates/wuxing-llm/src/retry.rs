//! 退避重试（镜像 `BaseLlmProvider._retry_with_backoff`）。
use std::time::Duration;

use crate::types::LlmError;
use crate::usage::ProviderState;

/// 退避睡眠抽象（测试/差分注入 `NoSleeper` 零延迟）。
pub trait Sleeper: Send + Sync {
    fn sleep(&self, secs: f64);
}

pub struct RealSleeper;

impl Sleeper for RealSleeper {
    fn sleep(&self, secs: f64) {
        if secs > 0.0 {
            std::thread::sleep(Duration::from_secs_f64(secs));
        }
    }
}

pub struct NoSleeper;

impl Sleeper for NoSleeper {
    fn sleep(&self, _secs: f64) {}
}

/// 不可重试：HTTP 4xx（除 408 超时 / 429 限流）。
pub fn non_retryable(err: &LlmError) -> bool {
    matches!(err.status, Some(code) if (400..500).contains(&code) && code != 408 && code != 429)
}

/// 镜像 `_retry_with_backoff`：`attempt = 0..=max_retries`；每次尝试 `call_count += 1`；
/// 不可重试 4xx 直接上抛；否则退避 `1, 2, 4, 8…` 秒后重试；耗尽抛最后错误。
pub fn retry_with_backoff<T>(
    state: &ProviderState,
    max_retries: u32,
    sleeper: &dyn Sleeper,
    mut f: impl FnMut(u32) -> Result<T, LlmError>,
) -> Result<T, LlmError> {
    let mut last: Option<LlmError> = None;
    for attempt in 0..=max_retries {
        state.bump_call();
        match f(attempt) {
            Ok(v) => return Ok(v),
            Err(e) => {
                last = Some(e.clone());
                if non_retryable(&e) {
                    break;
                }
                if attempt < max_retries {
                    sleeper.sleep(2f64.powi(attempt as i32));
                }
            }
        }
    }
    Err(last.unwrap_or_else(|| LlmError::new("retry failed")))
}
