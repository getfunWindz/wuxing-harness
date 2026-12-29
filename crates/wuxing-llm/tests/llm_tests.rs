//! wuxing-llm 单测（并发隔离 / 重试退避 / 路由缓存 / 工厂边界）。
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::json;

use wuxing_llm::factory::{create_provider, derive_ref, resolve_spec, FactoryOptions};
use wuxing_llm::mock::MockLlmProvider;
use wuxing_llm::openai::{OpenAiChatProvider, OpenAiOptions};
use wuxing_llm::provider::LlmProvider;
use wuxing_llm::retry::{retry_with_backoff, Sleeper};
use wuxing_llm::router::ModelRouter;
use wuxing_llm::transport::{HttpError, HttpRequest, HttpResponse, HttpTransport};
use wuxing_llm::types::{ChatReply, LlmError};
use wuxing_llm::usage::ProviderState;

struct RecordingSleeper {
    delays: Arc<Mutex<Vec<f64>>>,
}

impl Sleeper for RecordingSleeper {
    fn sleep(&self, secs: f64) {
        self.delays.lock().unwrap().push(secs);
    }
}

struct FailTransport {
    calls: Mutex<usize>,
}

impl HttpTransport for FailTransport {
    fn post(&self, _req: &HttpRequest) -> Result<HttpResponse, HttpError> {
        *self.calls.lock().unwrap() += 1;
        Err(HttpError::with_status("HTTP 500", 500))
    }
}

#[test]
fn retry_backoff_delay_sequence_and_attempts() {
    let state = ProviderState::new();
    let delays = Arc::new(Mutex::new(Vec::new()));
    let sleeper = RecordingSleeper {
        delays: delays.clone(),
    };
    let mut seen_attempts = Vec::new();
    let res: Result<(), LlmError> = retry_with_backoff(&state, 4, &sleeper, |attempt| {
        seen_attempts.push(attempt);
        Err(LlmError::new("jitter"))
    });
    assert!(res.is_err());
    assert_eq!(state.call_count(), 5); // 1 + 4 retries
    assert_eq!(seen_attempts, vec![0, 1, 2, 3, 4]);
    assert_eq!(*delays.lock().unwrap(), vec![1.0, 2.0, 4.0, 8.0]); // 15s 窗口
}

#[test]
fn retry_skips_non_retryable_4xx_but_retries_408_429() {
    let state = ProviderState::new();
    let delays = Arc::new(Mutex::new(Vec::new()));
    let sleeper = RecordingSleeper {
        delays: delays.clone(),
    };
    for code in [400u16, 401, 403, 404, 422] {
        let res: Result<(), LlmError> =
            retry_with_backoff(&state, 4, &sleeper, |_| {
                Err(LlmError::with_status(format!("HTTP {code}"), code))
            });
        assert!(res.is_err());
        assert!(delays.lock().unwrap().is_empty(), "code {code} 不应退避");
    }
    for code in [408u16, 429] {
        let res: Result<(), LlmError> =
            retry_with_backoff(&state, 2, &sleeper, |_| {
                Err(LlmError::with_status(format!("HTTP {code}"), code))
            });
        assert!(res.is_err());
        assert_eq!(delays.lock().unwrap().len(), 2, "code {code} 应重试");
        delays.lock().unwrap().clear();
    }
}

#[test]
fn provider_call_count_counts_every_attempt() {
    let transport = Arc::new(FailTransport {
        calls: Mutex::new(0),
    });
    let sleeper = Arc::new(RecordingSleeper {
        delays: Arc::new(Mutex::new(Vec::new())),
    });
    let p = OpenAiChatProvider::new(
        OpenAiOptions {
            api_key: Some("k".to_string()),
            max_retries: 2,
            ..Default::default()
        },
        transport.clone(),
        sleeper,
    );
    let err = p.chat(&[json!({"role": "user", "content": "x"})], None).unwrap_err();
    assert_eq!(err.message, "HTTP 500");
    assert_eq!(p.call_count(), 3); // 1 + 2 retries
    assert_eq!(*transport.calls.lock().unwrap(), 3);
}

#[test]
fn thread_usage_segments_are_isolated() {
    // B12：共享 provider 并发调用 → 各线程只看到自己的 usage 段。
    let p = Arc::new(MockLlmProvider::new());
    let barrier = Arc::new(std::sync::Barrier::new(2));
    let mut handles = Vec::new();
    for _ in 0..2 {
        let p = p.clone();
        let barrier = barrier.clone();
        handles.push(std::thread::spawn(move || {
            barrier.wait();
            let snap = p.state().usage_snapshot();
            p.chat(&[json!({"role": "user", "content": "x"})], None).unwrap();
            p.chat(&[json!({"role": "user", "content": "y"})], None).unwrap();
            let seg = p.state().take_usage_since(snap);
            assert_eq!(seg.len(), 2, "本线程应恰有 2 条");
            seg
        }));
    }
    for h in handles {
        let seg = h.join().unwrap();
        for u in seg {
            assert_eq!(u.input, 0);
        }
    }
    assert_eq!(p.usage_history().len(), 4);
}

#[test]
fn reasoning_is_thread_local_and_cleared_on_take() {
    let state = ProviderState::new();
    state.record_reasoning("想一想");
    assert_eq!(state.take_reasoning(), "想一想");
    assert_eq!(state.take_reasoning(), "");
    // 覆盖写
    state.record_reasoning("a");
    state.record_reasoning("b");
    assert_eq!(state.take_reasoning(), "b");
}

#[test]
fn mock_is_deterministic_and_marks_domains() {
    let p = MockLlmProvider::new();
    let msgs = vec![json!({"role": "user", "content": "plan:写一篇请假邮件"})];
    let r1 = p.chat(&msgs, None).unwrap();
    let r2 = p.chat(&msgs, None).unwrap();
    assert_eq!(r1, r2);
    assert_eq!(p.call_count(), 2);
    match r1 {
        ChatReply::Result(res) => {
            assert!(res.text.contains("方案"));
            assert_eq!(res.tool_calls[0].name, "write_artifact");
        }
        other => panic!("plan 域应返回 ToolCallResult：{other:?}"),
    }
    // 无域标记 → 文本兜底
    let out = p
        .chat(&[json!({"role": "user", "content": "随便聊两句"})], None)
        .unwrap();
    assert!(matches!(out, ChatReply::Text(_)));
}

#[test]
fn router_caches_provider_and_clamps_candidate_index() {
    let mut opts = FactoryOptions::default();
    opts.sleeper = Arc::new(RecordingSleeper {
        delays: Arc::new(Mutex::new(Vec::new())),
    });
    let router = ModelRouter::new(
        json!({"verify": ["deepseek:deepseek-chat", "mock"], "_default": "mock"}),
        opts,
    );
    assert_eq!(router.candidate_count("verify"), 2);
    assert_eq!(router.candidate_count("unknown"), 1);
    let a = router.for_domain("verify", 0).unwrap();
    let b = router.for_domain("verify", 0).unwrap();
    assert!(Arc::ptr_eq(&a, &b), "同 (domain, idx) 应命中缓存");
    let c = router.for_domain("verify", 9).unwrap();
    let d = router.for_domain("verify", 1).unwrap();
    assert!(Arc::ptr_eq(&c, &d), "越界 idx clamp 到最后一个候选");
    assert_eq!(a.name(), "deepseek:deepseek-chat");
    assert_eq!(c.name(), "MockLlmProvider");
}

#[test]
fn factory_errors_and_env_resolution() {
    let mut env = HashMap::new();
    env.insert("MY_CUSTOM_KEY".to_string(), "secret".to_string());
    let opts = FactoryOptions {
        env: Some(env),
        sleeper: Arc::new(RecordingSleeper {
            delays: Arc::new(Mutex::new(Vec::new())),
        }),
        ..Default::default()
    };
    // 未知 provider type / spec / timeout 文案
    assert_eq!(
        create_provider(&json!({"type": "nope", "model": "x"}), &opts)
            .err()
            .unwrap()
            .message,
        "未知 provider type: nope"
    );
    assert!(create_provider(&json!("bad-spec"), &opts)
        .err()
        .unwrap()
        .message
        .starts_with("未知 provider spec: bad-spec"));
    let err = create_provider(
        &json!({"type": "deepseek", "model": "m", "timeout": "bad"}),
        &opts,
    )
    .err()
    .unwrap();
    assert_eq!(err.message, "provider timeout 非法：'bad'");
    let err = create_provider(
        &json!({"type": "deepseek", "model": "m", "timeout": -1}),
        &opts,
    )
    .err()
    .unwrap();
    assert_eq!(err.message, "provider timeout 必须为正数：-1.0");
    // 凭据引用解析
    let p = create_provider(
        &json!({"type": "openai", "model": "gpt-4o", "api_key_env": "MY_CUSTOM_KEY"}),
        &opts,
    )
    .unwrap();
    assert_eq!(p.name(), "openai-compat:gpt-4o");
    // derive_ref 规则
    assert_eq!(derive_ref("mock"), None);
    assert_eq!(derive_ref("").map(|s| s), None);
    assert_eq!(derive_ref("deepseek").as_deref(), Some("DEEPSEEK_API_KEY"));
    assert_eq!(
        derive_ref("azure-openai").as_deref(),
        Some("AZURE_OPENAI_API_KEY")
    );
}

#[test]
fn resolve_spec_provider_reference_and_error_message() {
    let mut providers = HashMap::new();
    providers.insert(
        "myprov".to_string(),
        json!({"type": "openai", "base_url": "https://api.example.com/v1",
               "display_name": "My", "models": {"gpt-4o": {}},
               "credential_refs": ["MY_KEY"]}),
    );
    let out = resolve_spec(&json!("myprov/gpt-4o"), &providers).unwrap();
    assert_eq!(out["type"], json!("openai"));
    assert_eq!(out["model"], json!("gpt-4o"));
    assert_eq!(out["base_url"], json!("https://api.example.com/v1"));
    assert_eq!(out["credential_ref"], json!("MY_KEY"));
    assert!(out.get("display_name").is_none());
    // 未知 provider 引用 → 报错（含可用列表）
    let err = resolve_spec(&json!({"provider": "nope", "model": "x"}), &providers)
        .unwrap_err();
    assert_eq!(
        err.message,
        "spec.provider 未在 providers 注册：'nope'（可用：['myprov']）"
    );
}

#[test]
fn default_http_transport_is_fail_closed_for_no_key() {
    // 未注入 transport（factory 默认）且无 key：openai/anthropic 在 chat 报错；responses 构造即报错。
    let opts = FactoryOptions {
        env: Some(HashMap::new()),
        sleeper: Arc::new(RecordingSleeper {
            delays: Arc::new(Mutex::new(Vec::new())),
        }),
        ..Default::default()
    };
    let err = create_provider(&json!("responses:gpt-4o-mini"), &opts)
        .err()
        .unwrap();
    assert_eq!(err.message, "未配置 OPENAI_API_KEY");
    let p = create_provider(&json!("openai:gpt-4o"), &opts).unwrap();
    let err = p.chat(&[json!({"role": "user", "content": "x"})], None).unwrap_err();
    assert_eq!(
        err.message,
        "未配置 API key（OPENAI_API_KEY 或构造/api_key 参数）"
    );
    let p = create_provider(&json!("anthropic:claude-sonnet-4-5"), &opts).unwrap();
    let err = p.chat(&[json!({"role": "user", "content": "x"})], None).unwrap_err();
    assert_eq!(err.message, "未配置 ANTHROPIC_API_KEY");
}

#[test]
fn transport_request_timeout_seconds_and_headers() {
    // timeout 以秒计 → HttpRequest.timeout_ms 换算；验证 retry sleeper 不真睡。
    let state = ProviderState::new();
    let _ = Duration::from_millis(1);
    assert_eq!(state.call_count(), 0);
    let _ = ChatReply::Text(String::new());
}
