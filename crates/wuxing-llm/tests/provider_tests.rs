//! 前序 Rust 迁移（Phase 2 切片 1）+ 同批次动作单测补齐：
//! provider 载荷/解析（OpenAI / Anthropic / Responses / DeepSeek）、mock、tool_client、
//! usage、presets、router 纯函数、goal、miniregex、factory（全部脚本化传输，不联网）。
use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex};

use serde_json::{json, Map, Value};

use wuxing_llm::anthropic::{AnthropicOptions, AnthropicProvider};
use wuxing_llm::factory::{self, FactoryOptions};
use wuxing_llm::goal::requested_goal_extensions;
use wuxing_llm::miniregex;
use wuxing_llm::mock::MockLlmProvider;
use wuxing_llm::openai::{OpenAiChatProvider, OpenAiOptions, TEMP_SEQ};
use wuxing_llm::presets;
use wuxing_llm::provider::LlmProvider;
use wuxing_llm::responses::{OpenAIResponsesProvider, ResponsesOptions};
use wuxing_llm::retry::NoSleeper;
use wuxing_llm::router;
use wuxing_llm::sha256::sha256_hex;
use wuxing_llm::tool_client::{self, ToolCallingLlm};
use wuxing_llm::transport::{HttpError, HttpRequest, HttpResponse, HttpTransport};
use wuxing_llm::types::ChatReply;
use wuxing_llm::usage::{self, ProviderState, UsageRecord};

// ───────────────────── scripted transport（记录请求 + 依次回放） ─────────────────────

struct ScriptedTransport {
    steps: Mutex<VecDeque<Value>>,
    requests: Mutex<Vec<Value>>,
}

impl ScriptedTransport {
    fn new(script: Vec<Value>) -> Self {
        Self {
            steps: Mutex::new(script.into_iter().collect()),
            requests: Mutex::new(Vec::new()),
        }
    }

    fn requests(&self) -> Vec<Value> {
        self.requests.lock().unwrap().clone()
    }
}

impl HttpTransport for ScriptedTransport {
    fn post(&self, req: &HttpRequest) -> Result<HttpResponse, HttpError> {
        let mut headers = Map::new();
        for (k, v) in &req.headers {
            headers.insert(k.clone(), json!(v));
        }
        self.requests.lock().unwrap().push(json!({
            "url": req.url,
            "headers": Value::Object(headers),
            "json": req.body,
            "timeout": req.timeout_ms as f64 / 1000.0,
        }));
        let step = self
            .steps
            .lock()
            .unwrap()
            .pop_front()
            .unwrap_or_else(|| json!({"err": {"message": "no scripted response", "status": null}}));
        if let Some(ok) = step.get("ok") {
            Ok(HttpResponse {
                status: ok.get("status").and_then(Value::as_u64).unwrap_or(200) as u16,
                body: ok
                    .get("body")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string(),
            })
        } else {
            let err = step.get("err").cloned().unwrap_or_else(|| json!({}));
            Err(HttpError {
                message: err
                    .get("message")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string(),
                status: err.get("status").and_then(Value::as_u64).map(|n| n as u16),
            })
        }
    }
}

fn ok_body(body: Value) -> Value {
    json!({"ok": {"status": 200, "body": body.to_string()}})
}

// ───────────────────── OpenAI 兼容 ─────────────────────

#[test]
fn openai_build_payload_includes_cache_key() {
    let transport = Arc::new(ScriptedTransport::new(vec![]));
    let provider = OpenAiChatProvider::new(
        OpenAiOptions {
            model: "gpt-4o-mini".to_string(),
            api_key: Some("k".to_string()),
            ..Default::default()
        },
        transport,
        Arc::new(NoSleeper),
    );
    let payload = provider.build_payload(&["a".to_string(), "b".to_string()], None);
    assert_eq!(payload["model"], json!("gpt-4o-mini"));
    assert_eq!(payload["temperature"], json!(0.0));
    assert_eq!(
        payload["prompt_cache_key"],
        json!(sha256_hex(b"a|b"))
    );
}

#[test]
fn openai_chat_parses_tools_reasoning_usage_and_clamps_cache_key() {
    let transport = Arc::new(ScriptedTransport::new(vec![ok_body(json!({
        "choices": [{"message": {
            "content": "hello",
            "reasoning_content": "think",
            "tool_calls": [{
                "function": {"name": "write_file", "arguments": "{\"path\":\"a.md\"}"}
            }]
        }}],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 60},
            "completion_tokens_details": {"reasoning_tokens": 7}
        }
    }))]));
    let provider = OpenAiChatProvider::new(
        OpenAiOptions {
            model: "gpt-test".to_string(),
            base_url: "http://fake.local/v1".to_string(),
            api_key: Some("test-key".to_string()),
            timeout: 42.0,
            max_retries: 0,
            temperature: Some(0.2),
            reasoning_effort: Some("high".to_string()),
            max_tokens: Some(128),
            max_tokens_field: Some("max_completion_tokens".to_string()),
            ..Default::default()
        },
        transport.clone(),
        Arc::new(NoSleeper),
    );
    let long_key = "k".repeat(80);
    provider.set_cache_key(&long_key);
    let messages = vec![json!({"role": "user", "content": "hi"})];
    let tools = vec![json!({"type": "function", "function": {"name": "write_file"}})];
    let reply = provider.chat(&messages, Some(&tools)).expect("chat ok");
    match reply {
        ChatReply::Result(r) => {
            assert_eq!(r.text, "hello");
            assert_eq!(r.tool_calls.len(), 1);
            assert_eq!(r.tool_calls[0].name, "write_file");
            assert_eq!(r.tool_calls[0].arguments, json!({"path": "a.md"}));
        }
        other => panic!("expected result, got {other:?}"),
    }
    assert_eq!(provider.take_reasoning(), "think");
    let hist = provider.usage_history();
    assert_eq!(hist.len(), 1);
    assert_eq!(hist[0].input, 100);
    assert_eq!(hist[0].output, 20);
    assert_eq!(hist[0].cache_read, 60);
    assert_eq!(hist[0].cache_write, 0);
    assert_eq!(hist[0].cache_miss, Some(40));
    assert_eq!(hist[0].reasoning_tokens, Some(7));

    let reqs = transport.requests();
    assert_eq!(reqs.len(), 1);
    assert_eq!(reqs[0]["url"], json!("http://fake.local/v1/chat/completions"));
    assert_eq!(reqs[0]["timeout"], json!(42.0));
    assert_eq!(reqs[0]["headers"]["Authorization"], json!("Bearer test-key"));
    assert_eq!(reqs[0]["headers"]["Content-Type"], json!("application/json"));
    let body = &reqs[0]["json"];
    assert_eq!(body["messages"], json!(messages));
    assert_eq!(body["temperature"], json!(0.2));
    assert_eq!(body["reasoning_effort"], json!("high"));
    assert_eq!(body["max_completion_tokens"], json!(128));
    assert_eq!(body["tools"], json!(tools));
    assert_eq!(body["prompt_cache_key"], json!("k".repeat(64)));
}

#[test]
fn openai_retry_uses_temperature_sequence() {
    let transport = Arc::new(ScriptedTransport::new(vec![
        json!({"err": {"message": "HTTP 429", "status": 429}}),
        ok_body(json!({"choices": [{"message": {"content": "ok"}}]})),
    ]));
    let provider = OpenAiChatProvider::new(
        OpenAiOptions {
            model: "gpt-test".to_string(),
            api_key: Some("k".to_string()),
            max_retries: 1,
            temperature: Some(0.1),
            ..Default::default()
        },
        transport.clone(),
        Arc::new(NoSleeper),
    );
    let reply = provider
        .chat(&[json!({"role": "user", "content": "hi"})], None)
        .expect("retry ok");
    assert_eq!(reply, ChatReply::Text("ok".to_string()));
    let reqs = transport.requests();
    assert_eq!(reqs.len(), 2);
    assert_eq!(reqs[0]["json"]["temperature"], json!(0.1));
    assert_eq!(reqs[1]["json"]["temperature"], json!(TEMP_SEQ[1]));
    assert_eq!(provider.call_count(), 2);
}

#[test]
fn openai_text_reply_and_http_error() {
    let transport = Arc::new(ScriptedTransport::new(vec![ok_body(json!({
        "choices": [{"message": {"content": "plain"}}]
    }))]));
    let provider = OpenAiChatProvider::new(
        OpenAiOptions {
            model: "gpt-test".to_string(),
            api_key: Some("k".to_string()),
            max_retries: 0,
            ..Default::default()
        },
        transport,
        Arc::new(NoSleeper),
    );
    let reply = provider.chat(&[json!({"role": "user", "content": "hi"})], None).unwrap();
    assert_eq!(reply, ChatReply::Text("plain".to_string()));

    let transport = Arc::new(ScriptedTransport::new(vec![json!({
        "ok": {"status": 400, "body": "bad"}
    })]));
    let provider = OpenAiChatProvider::new(
        OpenAiOptions {
            model: "gpt-test".to_string(),
            api_key: Some("k".to_string()),
            max_retries: 0,
            ..Default::default()
        },
        transport,
        Arc::new(NoSleeper),
    );
    let err = provider.chat(&[], None).unwrap_err();
    assert_eq!(err.status, Some(400));
    assert_eq!(err.message, "HTTP 400");
}

// ───────────────────── Anthropic ─────────────────────

#[test]
fn anthropic_helpers_tools_cache_and_parse_content() {
    let tools = vec![
        json!({"type": "function", "function": {
            "name": "read_file", "description": "read", "parameters": {"type": "object"}
        }}),
        json!({"type": "function", "function": {
            "name": "write_file", "description": "write", "parameters": {"type": "object"}
        }}),
    ];
    let out = AnthropicProvider::to_anthropic_tools(&tools);
    assert_eq!(out.len(), 2);
    assert_eq!(out[0]["name"], json!("read_file"));
    assert_eq!(out[0]["input_schema"], json!({"type": "object"}));
    assert!(out[0].get("cache_control").is_none());
    assert_eq!(out[1]["cache_control"], json!({"type": "ephemeral"}));

    let mut payload = json!({"messages": [
        {"role": "user", "content": "first"},
        {"role": "user", "content": "last"}
    ]});
    AnthropicProvider::with_last_message_cache(&mut payload);
    assert_eq!(payload["messages"][0]["content"], json!("first"));
    assert_eq!(
        payload["messages"][1]["content"],
        json!([{"type": "text", "text": "last", "cache_control": {"type": "ephemeral"}}])
    );
    // 最后一条不是 user → 不改
    let mut payload_assistant = json!({"messages": [{"role": "assistant", "content": "x"}]});
    AnthropicProvider::with_last_message_cache(&mut payload_assistant);
    assert_eq!(payload_assistant["messages"][0]["content"], json!("x"));

    let prefix = AnthropicProvider::build_messages_prefix(
        &["sys1".to_string(), "sys2".to_string()],
        None,
    );
    assert_eq!(
        prefix["system"][0]["cache_control"],
        json!({"type": "ephemeral"})
    );
    assert_eq!(prefix["system"][0]["text"], json!("sys1\nsys2"));

    let reply = AnthropicProvider::parse_content(&[
        json!({"type": "text", "text": "结论：通过"}),
        json!({"type": "tool_use", "name": "read_dependency", "input": {"path": "a.md"}}),
    ]);
    match reply {
        ChatReply::Result(r) => {
            assert_eq!(r.text, "结论：通过");
            assert_eq!(r.tool_calls[0].name, "read_dependency");
            assert_eq!(r.tool_calls[0].arguments, json!({"path": "a.md"}));
        }
        other => panic!("expected result, got {other:?}"),
    }
    assert_eq!(
        AnthropicProvider::parse_content(&[json!({"type": "text", "text": "only"})]),
        ChatReply::Text("only".to_string())
    );
}

#[test]
fn anthropic_build_payload_and_chat_usage_synthesis() {
    let transport = Arc::new(ScriptedTransport::new(vec![
        ok_body(json!({
            "content": [{"type": "text", "text": "ok"}],
            "usage": {
                "input_tokens": 10,
                "cache_read_input_tokens": 4,
                "cache_creation_input_tokens": 2,
                "output_tokens": 5
            }
        })),
        json!({"ok": {"status": 200, "body": "not-json"}}),
    ]));
    let provider = AnthropicProvider::new(
        AnthropicOptions {
            model: "claude-test".to_string(),
            api_key: Some("ak".to_string()),
            max_retries: 0,
            ..Default::default()
        },
        transport.clone(),
        Arc::new(NoSleeper),
    );
    let messages = vec![
        json!({"role": "system", "content": "sys"}),
        json!({"role": "user", "content": "hi"}),
    ];
    let tools = vec![json!({"type": "function", "function": {"name": "t"}})];
    let payload = provider.build_payload(&messages, Some(&tools));
    assert_eq!(payload["model"], json!("claude-test"));
    assert_eq!(payload["max_tokens"], json!(4096));
    // 最后一条 user 消息打 cache_control → content 成块数组
    assert_eq!(
        payload["messages"][0]["content"],
        json!([{"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}}])
    );
    assert_eq!(payload["system"][0]["text"], json!("sys"));
    assert_eq!(
        payload["tools"][0]["cache_control"],
        json!({"type": "ephemeral"})
    );

    let reply = provider.chat(&messages, Some(&tools)).unwrap();
    assert_eq!(reply, ChatReply::Text("ok".to_string()));
    let hist = provider.usage_history();
    assert_eq!(hist[0].input, 16); // 10 + 4 + 2
    assert_eq!(hist[0].cache_read, 4);
    assert_eq!(hist[0].cache_write, 2);
    assert_eq!(hist[0].output, 5);
    let reqs = transport.requests();
    assert_eq!(reqs[0]["url"], json!("https://api.anthropic.com/v1/messages"));
    assert_eq!(reqs[0]["headers"]["x-api-key"], json!("ak"));
    assert_eq!(reqs[0]["headers"]["anthropic-version"], json!("2023-06-01"));

    let err = provider.chat(&messages, None).unwrap_err();
    assert!(err.message.contains("provider 返回非 JSON（status=200）"), "{}", err.message);
}

// ───────────────────── Responses ─────────────────────

#[test]
fn responses_build_payload_and_parse_output_blocks() {
    let provider = OpenAIResponsesProvider::new(
        ResponsesOptions {
            model: "gpt-test".to_string(),
            api_key: Some("k".to_string()),
            temperature: Some(0.5),
            reasoning_effort: Some("medium".to_string()),
            max_tokens: Some(256),
            ..Default::default()
        },
        Arc::new(ScriptedTransport::new(vec![])),
        Arc::new(NoSleeper),
    );
    let messages = vec![
        json!({"role": "system", "content": "sys"}),
        json!({"role": "user", "content": "hi"}),
    ];
    let tools = vec![json!({"type": "function", "function": {
        "name": "t", "description": "d", "parameters": {"type": "object"}
    }})];
    let payload = provider.build_payload(&messages, Some(&tools));
    assert_eq!(payload["model"], json!("gpt-test"));
    assert_eq!(payload["instructions"], json!("sys"));
    assert_eq!(payload["input"], json!([{"role": "user", "content": "hi"}]));
    assert_eq!(payload["temperature"], json!(0.5));
    assert_eq!(payload["reasoning"], json!({"effort": "medium"}));
    assert_eq!(payload["max_output_tokens"], json!(256));
    assert_eq!(
        payload["tools"],
        json!([{"type": "function", "name": "t", "description": "d", "parameters": {"type": "object"}}])
    );

    let output = json!([
        {"type": "reasoning", "summary": [{"text": "想"}], "content": [{"type": "reasoning_text", "text": "细想"}]},
        {"type": "message", "content": [{"type": "output_text", "text": "hello"}]},
        {"type": "function_call", "name": "write_file", "arguments": "{\"path\":\"a.md\"}"}
    ]);
    let (texts, calls, reasonings) = OpenAIResponsesProvider::parse_output_blocks(&output);
    assert_eq!(texts, vec!["hello".to_string()]);
    assert_eq!(calls.len(), 1);
    assert_eq!(calls[0].name, "write_file");
    assert_eq!(calls[0].arguments, json!({"path": "a.md"}));
    assert_eq!(reasonings, vec!["想".to_string(), "细想".to_string()]);
}

#[test]
fn responses_chat_and_sse_stream_and_empty_response() {
    let transport = Arc::new(ScriptedTransport::new(vec![ok_body(json!({
        "output": [
            {"type": "reasoning", "summary": [{"text": "r"}]},
            {"type": "message", "content": [{"type": "output_text", "text": "done"}]}
        ],
        "usage": {
            "input_tokens": 9,
            "output_tokens": 4,
            "input_tokens_details": {"cached_tokens": 3},
            "output_tokens_details": {"reasoning_tokens": 2}
        }
    }))]));
    let provider = OpenAIResponsesProvider::new(
        ResponsesOptions {
            model: "gpt-test".to_string(),
            api_key: Some("k".to_string()),
            max_retries: 0,
            ..Default::default()
        },
        transport,
        Arc::new(NoSleeper),
    );
    let reply = provider
        .chat(&[json!({"role": "user", "content": "hi"})], None)
        .unwrap();
    assert_eq!(reply, ChatReply::Text("done".to_string()));
    assert_eq!(provider.take_reasoning(), "r");
    let hist = provider.usage_history();
    assert_eq!(hist[0].input, 9);
    assert_eq!(hist[0].output, 4);
    assert_eq!(hist[0].cache_read, 3);
    assert_eq!(hist[0].cache_miss, None);
    assert_eq!(hist[0].reasoning_tokens, Some(2));

    // SSE 解析（文本 + 工具调用 + completed usage；无工具时 Text）
    let lines = vec![
        "data: {\"type\":\"response.reasoning_text.delta\",\"delta\":\"思\"}".to_string(),
        "data: {\"type\":\"response.output_text.delta\",\"delta\":\"你\",\"item_id\":\"i1\"}".to_string(),
        "data: {\"type\":\"response.output_text.delta\",\"delta\":\"好\",\"item_id\":\"i1\"}".to_string(),
        "data: {\"type\":\"response.completed\",\"response\":{\"usage\":{\"input_tokens\":5,\"output_tokens\":2,\"total_tokens\":7,\"input_tokens_details\":{\"cached_tokens\":1}},\"output\":[]}}".to_string(),
        "data: [DONE]".to_string(),
    ];
    let outcome = OpenAIResponsesProvider::parse_sse_stream(&lines);
    assert_eq!(outcome.text, "你好");
    assert_eq!(outcome.reasoning, "思");
    assert!(outcome.completed_usage.is_some());
    assert_eq!(
        outcome.emitted,
        vec![
            ("reasoning".to_string(), "思".to_string()),
            ("text".to_string(), "你".to_string()),
            ("text".to_string(), "好".to_string()),
        ]
    );

    let provider2 = OpenAIResponsesProvider::new(
        ResponsesOptions {
            model: "gpt-test".to_string(),
            api_key: Some("k".to_string()),
            ..Default::default()
        },
        Arc::new(ScriptedTransport::new(vec![])),
        Arc::new(NoSleeper),
    );
    let reply = provider2.chat_stream_from_lines(&lines).unwrap();
    assert_eq!(reply, ChatReply::Text("你好".to_string()));
    assert_eq!(provider2.take_reasoning(), "思");
    assert_eq!(provider2.usage_history()[0].cache_read, 1);

    let reply_empty = provider2
        .chat_stream_from_lines(&["data: [DONE]".to_string()])
        .unwrap();
    assert_eq!(reply_empty, ChatReply::Text("(empty response)".to_string()));

    // SSE 工具调用（function_call_arguments.delta + output_item.done）
    let tool_lines = vec![
        "data: {\"type\":\"response.function_call_arguments.delta\",\"delta\":\"{\\\"path\\\":\",\"item_id\":\"f1\"}".to_string(),
        "data: {\"type\":\"response.function_call_arguments.delta\",\"delta\":\"\\\"a.md\\\"}\",\"item_id\":\"f1\"}".to_string(),
        "data: {\"type\":\"response.output_item.done\",\"item\":{\"type\":\"function_call\",\"id\":\"f1\",\"name\":\"write_file\",\"arguments\":null}}".to_string(),
        "data: [DONE]".to_string(),
    ];
    let outcome = OpenAIResponsesProvider::parse_sse_stream(&tool_lines);
    assert_eq!(outcome.calls.len(), 1);
    assert_eq!(outcome.calls[0].name, "write_file");
    assert_eq!(outcome.calls[0].arguments, json!({"path": "a.md"}));
}

// ───────────────────── mock ─────────────────────

#[test]
fn mock_domains_and_goal_extension_and_text_fallback() {
    let mock = MockLlmProvider::new();
    assert_eq!(mock.name(), "MockLlmProvider");
    assert_eq!(mock.spec(), json!("mock"));
    assert!(!mock.supports_native_tools());

    let plan = mock
        .chat(
            &[json!({"role": "system", "content": "域：plan 任务"})],
            None,
        )
        .unwrap();
    match plan {
        ChatReply::Result(r) => {
            assert_eq!(r.tool_calls[0].name, "write_artifact");
            assert_eq!(r.tool_calls[0].arguments["path"], json!("mock-plan.md"));
        }
        other => panic!("unexpected {other:?}"),
    }

    let exec = mock
        .chat(
            &[
                json!({"role": "system", "content": "域：execute"}),
                json!({"role": "user", "content": "建一个网页计算器 index.html"}),
            ],
            None,
        )
        .unwrap();
    match exec {
        ChatReply::Result(r) => {
            let paths: Vec<String> = r
                .tool_calls
                .iter()
                .map(|c| c.arguments["path"].as_str().unwrap_or("").to_string())
                .collect();
            assert_eq!(paths, vec!["mock-result.md", "mock-goal.html"]);
        }
        other => panic!("unexpected {other:?}"),
    }

    let verify = mock
        .chat(
            &[
                json!({"role": "system", "content": "域：verify"}),
                json!({"role": "user", "content": "待验产物路径：mock-result.md\nmock-goal.html"}),
            ],
            None,
        )
        .unwrap();
    match verify {
        ChatReply::Result(r) => {
            assert_eq!(r.tool_calls[0].name, "read_dependency");
            assert_eq!(r.tool_calls[0].arguments["path"], json!("mock-result.md"));
        }
        other => panic!("unexpected {other:?}"),
    }

    let text = mock
        .chat(&[json!({"role": "user", "content": "随便问问"})], None)
        .unwrap();
    match text {
        ChatReply::Text(t) => assert!(t.starts_with("（mock 响应）已处理：")),
        other => panic!("unexpected {other:?}"),
    }
    assert_eq!(mock.call_count(), 4);
}

// ───────────────────── tool_client ─────────────────────

#[test]
fn tool_client_parse_protocol_and_schema_and_wrapper() {
    let raw = "先说明\nTOOLCALL:read_file path=a.md offset=10 path=b.md\n结尾";
    let parsed = tool_client::parse_text_protocol(raw);
    assert_eq!(parsed.text, "先说明\n结尾");
    assert_eq!(parsed.tool_calls.len(), 1);
    assert_eq!(parsed.tool_calls[0].name, "read_file");
    // 重复键后者覆盖；值均为字符串
    assert_eq!(parsed.tool_calls[0].arguments, json!({"path": "b.md", "offset": "10"}));

    let schema = tool_client::infer_schema(&[json!({
        "name": "read_file", "description": "读文件",
        "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}}
    })]);
    assert_eq!(schema[0]["type"], json!("function"));
    assert_eq!(schema[0]["function"]["name"], json!("read_file"));
    assert_eq!(schema[0]["function"]["description"], json!("读文件"));
    assert_eq!(
        schema[0]["function"]["parameters"]["properties"]["path"]["type"],
        json!("string")
    );
    let default_schema = tool_client::infer_schema(&[json!({"name": "t"})]);
    assert_eq!(default_schema[0]["function"]["parameters"], json!({"type": "object"}));

    let messages = vec![json!({"role": "user", "content": "hi"})];
    let msgs = tool_client::text_fallback_messages(
        &messages,
        &[json!({"name": "t", "description": "d", "input_schema": {"type": "object"}})],
    );
    assert_eq!(msgs.len(), 2);
    assert_eq!(msgs[0]["role"], json!("system"));
    let content = msgs[0]["content"].as_str().unwrap();
    assert!(content.contains("你可以调用工具"), "{content}");
    assert!(content.contains("- t: d (参数: {'type': 'object'})"), "{content}");
    assert_eq!(msgs[1], messages[0]);

    let wrapper = ToolCallingLlm::new(
        Box::new(MockLlmProvider::new()),
        || vec![json!({"name": "write_artifact", "description": "写"})],
    );
    assert_eq!(wrapper.name(), "toolcall:MockLlmProvider");
    assert_eq!(wrapper.spec(), json!("mock"));
    let out = wrapper
        .chat(&[
            json!({"role": "system", "content": "域：execute"}),
            json!({"role": "user", "content": "写一个项目 README.md 文档"}),
        ])
        .unwrap();
    assert_eq!(out.tool_calls[0].name, "write_artifact");
    assert_eq!(wrapper.call_count(), 1);
    assert_eq!(tool_client::split_lines("a\r\nb\rc\n"), vec!["a", "b", "c"]);
}

// ───────────────────── usage ─────────────────────

#[test]
fn usage_normalize_and_tracker_helpers() {
    let rec = usage::normalize_usage(Some(&json!({
        "input": "12", "output": 3.9, "cache_read": null,
        "cache_write": true, "cache_miss": "4", "reasoning_tokens": 5
    })));
    assert_eq!(rec.input, 12);
    assert_eq!(rec.output, 3);
    assert_eq!(rec.cache_read, 0);
    assert_eq!(rec.cache_write, 1);
    assert_eq!(rec.cache_miss, Some(4));
    assert_eq!(rec.reasoning_tokens, Some(5));
    assert_eq!(usage::normalize_usage(None), UsageRecord::default());

    let rows = vec![
        UsageRecord { input: 100, output: 10, cache_read: 80, cache_write: 0, cache_miss: Some(20), reasoning_tokens: Some(3) },
        UsageRecord { input: 50, output: 5, cache_read: 10, cache_write: 0, cache_miss: Some(40), reasoning_tokens: None },
    ];
    let agg = usage::aggregate(&rows);
    assert_eq!(agg["input"], json!(150));
    assert_eq!(agg["output"], json!(15));
    assert_eq!(agg["cache_read"], json!(90));
    assert_eq!(agg["cache_miss"], json!(60));
    assert_eq!(agg["reasoning_tokens"], json!(3));
    let empty = usage::aggregate(&[]);
    assert_eq!(empty["input"], json!(0));
    assert!(empty.get("cache_miss").is_none());

    assert_eq!(usage::band_of(None), "");
    assert_eq!(usage::band_of(Some(0.69)), "below");
    assert_eq!(usage::band_of(Some(0.7)), "good");
    assert_eq!(usage::band_of(Some(0.8)), "dream");

    let first = rows[0].clone();
    assert_eq!(usage::miss_reason(&first, true), None); // 80/100 >= 0.7
    let poor = UsageRecord { input: 100, cache_read: 10, ..UsageRecord::default() };
    assert_eq!(usage::miss_reason(&poor, true), Some("new_session"));
    assert_eq!(usage::miss_reason(&poor, false), Some("prefix_change"));
    assert_eq!(usage::miss_reason(&UsageRecord::default(), true), None);

    assert!(usage::call_category(&[]).is_none());
    let cat = usage::call_category(&rows).unwrap();
    assert_eq!(cat["calls"], json!(2));
    assert_eq!(cat["prompt_tokens"], json!(150));
    assert_eq!(cat["cache_read_tokens"], json!(90));
    assert_eq!(cat["band"], json!("below")); // 90/150 = 0.6 < GOOD

    let split = usage::split_calls(&rows);
    assert_eq!(split["first"]["calls"], json!(1));
    assert_eq!(split["continuation"]["calls"], json!(1));
    // 首行命中率 0.8（无 miss）；第二行 0.2 → prefix_change
    assert_eq!(split["miss_reasons"]["prefix_change"], json!(1));
    assert!(split["miss_reasons"].get("new_session").is_none());
}

// ───────────────────── presets ─────────────────────

#[test]
fn presets_lookup_effort_and_effective_settings() {
    let catalog = presets::default_catalog();
    assert_eq!(presets::normalize_model_id(" Vendor/DeepSeek-Chat "), "deepseek-chat");
    let hit = presets::lookup("deepseek-chat", None, catalog).expect("pattern hit");
    assert_eq!(hit["known"], json!(true));
    assert!(hit["source"].is_string(), "source 应存在: {hit}");
    assert!(presets::lookup("claude-sonnet-4-5", None, catalog).is_some());
    assert!(presets::lookup("zzz-unknown-model-123", None, catalog).is_none());
    assert!(presets::lookup("", None, catalog).is_none());

    let custom = json!({
        "models": {"m1": {"context_window": 1000, "efforts": ["none", "low", "medium", "high"]}},
        "providers": {"p": {"models": {"m1": {"max_tokens": 100}}, "fallback": {"context_window": 500}}},
        "patterns": []
    });
    let p1 = presets::lookup("m1", Some("p"), &custom).unwrap();
    assert_eq!(p1["context_window"], json!(1000));
    assert_eq!(p1["max_tokens"], json!(100));
    let fb = presets::lookup("zz", Some("p"), &custom).unwrap();
    assert_eq!(fb["context_window"], json!(500));
    assert_eq!(fb["known"], json!(true));

    let efforts = vec![json!("none"), json!("low"), json!("medium"), json!("high")];
    assert_eq!(presets::middle_effort(&efforts).as_deref(), Some("medium"));
    assert_eq!(presets::middle_effort(&[json!("none")]), None);
    assert_eq!(
        presets::clamp_effort(&[json!("low"), json!("high")], "medium").as_deref(),
        Some("high")
    );
    assert_eq!(
        presets::clamp_effort(&[json!("low"), json!("high")], "max").as_deref(),
        Some("high")
    );
    assert_eq!(
        presets::clamp_effort(&[json!("low"), json!("high")], "none").as_deref(),
        Some("low")
    );
    assert_eq!(presets::clamp_effort(&[], "low"), None);
    assert_eq!(
        presets::clamp_effort(&[json!("low")], "bogus").as_deref(),
        Some("low")
    );

    let mut overrides = Map::new();
    overrides.insert("reasoning_effort".to_string(), json!("high"));
    overrides.insert("temperature".to_string(), json!(0.3));
    let eff = presets::effective_settings("m1", Some("p"), &overrides, &custom);
    assert_eq!(eff["reasoning_effort"], json!("high"));
    assert_eq!(eff["temperature"], json!(0.3));
    assert_eq!(eff["max_tokens"], json!(100));
    assert_eq!(eff["max_tokens_field"], json!("max_tokens"));
    assert_eq!(eff["known"], json!(true));

    let mut overrides_mid = Map::new();
    overrides_mid.insert("reasoning_effort".to_string(), Value::Null);
    let eff_mid = presets::effective_settings("m1", Some("p"), &overrides_mid, &custom);
    assert_eq!(eff_mid["reasoning_effort"], json!("medium"));
}

// ───────────────────── router 纯函数 ─────────────────────

#[test]
fn router_pure_functions() {
    assert_eq!(
        router::case_success_rate(&json!({"attempts": 4, "success_count": 3})),
        0.75
    );
    assert_eq!(router::case_success_rate(&json!({"attempts": 0})), 0.0);
    assert_eq!(
        router::case_success_rate(&json!({"attempts": 2, "success": true})),
        1.0
    );
    assert!(router::strong_evidence(
        &json!({"similarity": 0.75, "attempts": 4, "success_count": 4})
    ));
    assert!(!router::strong_evidence(
        &json!({"similarity": 0.5, "attempts": 4, "success_count": 4})
    ));

    let hits = vec![
        json!({"spec": "openai:gpt-a", "similarity": 0.9, "attempts": 10, "success_count": 9}),
        json!({"model": "deepseek:chat", "similarity": 0.5, "attempts": 10, "success_count": 5}),
    ];
    let candidates = vec![json!("openai:gpt-a"), json!("anthropic:claude")];
    let (weights, picked) = router::wheel(&hits, &candidates);
    assert_eq!(weights.len(), 3);
    assert_eq!(picked.len(), 3);
    assert!((weights[0] - 0.81).abs() < 1e-9);
    assert!((weights[1] - 0.25).abs() < 1e-9);
    assert!((weights[2] - router::EXPLORE_PRIOR).abs() < 1e-9);
    assert_eq!(picked[0], json!("openai:gpt-a"));
    assert_eq!(picked[1], json!("deepseek:chat"));
    assert_eq!(picked[2], json!("anthropic:claude"));
}

// ───────────────────── goal / miniregex ─────────────────────

#[test]
fn goal_extensions_and_miniregex() {
    assert_eq!(requested_goal_extensions("建一个网页计算器 index.html"), vec!["html"]);
    assert_eq!(requested_goal_extensions("写一个项目 README.md 文档"), vec!["md"]);
    assert_eq!(requested_goal_extensions("输出一个 PDF 报告"), vec!["pdf", "md"]);
    assert_eq!(requested_goal_extensions("生成短视频"), vec!["mp4"]);
    assert!(requested_goal_extensions("做一个东西").is_empty());

    assert!(miniregex::search("^deepseek-(chat|reasoner)", "deepseek-chat"));
    assert!(!miniregex::search("^deepseek-(chat|reasoner)", "xdeepseek-chat"));
    assert!(miniregex::search("a.c", "abc"));
    assert!(!miniregex::search("a.c", "ac"));
    assert!(miniregex::search("ab*c", "ac"));
    assert!(miniregex::search("ab+c", "abbc"));
    assert!(!miniregex::search("ab+c", "ac"));
    assert!(miniregex::search("colou?r", "color"));
    assert!(miniregex::search("[0-9]+", "v12"));
    assert!(!miniregex::search("[0-9]+", "vvv"));
    assert!(miniregex::search("glm-4\\.6", "glm-4.6"));
    assert!(!miniregex::search("^DeepSeek", "deepseek"));
    assert!(!miniregex::search("[", "anything")); // 非法模式 → false
}

// ───────────────────── factory ─────────────────────

fn factory_opts(env: &[(&str, &str)]) -> FactoryOptions {
    let mut map = HashMap::new();
    for (k, v) in env {
        map.insert(k.to_string(), v.to_string());
    }
    FactoryOptions {
        transport: Some(Arc::new(ScriptedTransport::new(vec![]))),
        sleeper: Arc::new(NoSleeper),
        env: Some(map),
        ..Default::default()
    }
}

#[test]
fn factory_creates_four_provider_types_and_validates() {
    let opts = factory_opts(&[
        ("DEEPSEEK_API_KEY", "dsk"),
        ("OPENAI_API_KEY", "osk"),
        ("ANTHROPIC_API_KEY", "ask"),
    ]);
    let ds = factory::create_provider(&json!("deepseek:deepseek-chat"), &opts).unwrap();
    assert_eq!(ds.name(), "deepseek:deepseek-chat");
    assert_eq!(ds.spec(), json!("deepseek:deepseek-chat"));
    assert_eq!(ds.cache_capabilities(), json!({"server_prompt_cache": "none"}));

    let oa = factory::create_provider(&json!("openai:gpt-4o-mini"), &opts).unwrap();
    assert_eq!(oa.name(), "openai-compat:gpt-4o-mini");
    assert_eq!(
        oa.cache_capabilities(),
        json!({"server_prompt_cache": "openai-completions"})
    );

    let an = factory::create_provider(&json!("anthropic:claude-sonnet-4-5"), &opts).unwrap();
    assert_eq!(an.name(), "anthropic:claude-sonnet-4-5");
    assert_eq!(
        an.cache_capabilities(),
        json!({"server_prompt_cache": "anthropic"})
    );

    let rs = factory::create_provider(&json!("responses:gpt-4o-mini"), &opts).unwrap();
    assert_eq!(rs.name(), "openai-responses:gpt-4o-mini");

    let mock = factory::create_provider(&json!("mock"), &opts).unwrap();
    assert_eq!(mock.name(), "MockLlmProvider");

    // timeout 校验
    let err = factory::create_provider(
        &json!({"type": "openai", "model": "m", "timeout": -1}),
        &opts,
    )
    .err()
    .expect("timeout <= 0 should fail");
    assert!(err.message.contains("必须为正数"), "{}", err.message);
    let err = factory::create_provider(
        &json!({"type": "openai", "model": "m", "timeout": "abc"}),
        &opts,
    )
    .err()
    .expect("timeout non-number should fail");
    assert!(err.message.contains("非法"), "{}", err.message);
    let err = factory::create_provider(&json!({"type": "nosuch", "model": "m"}), &opts)
        .err()
        .expect("unknown type should fail");
    assert!(err.message.contains("未知 provider type"), "{}", err.message);
    let err = factory::create_provider(&json!("nosuch"), &opts)
        .err()
        .expect("bad spec should fail");
    assert!(err.message.contains("未知 provider spec"), "{}", err.message);
}

#[test]
fn factory_env_fallback_and_fail_closed_without_key() {
    // env 兜底：openai 无 key → 用 OPENAI_API_KEY（工厂 env 视图）
    let mut env_opts = factory_opts(&[("OPENAI_API_KEY", "env-key")]);
    env_opts.transport = Some(Arc::new(ScriptedTransport::new(vec![ok_body(json!({
        "choices": [{"message": {"content": "ok"}}]
    }))])));
    let p = factory::create_provider(&json!("openai:gpt-4o-mini"), &env_opts).unwrap();
    let reply = p.chat(&[json!({"role": "user", "content": "hi"})], None).unwrap();
    assert_eq!(reply, ChatReply::Text("ok".to_string()));

    // 无 transport（enforce）+ 无 key → responses 构造即报错；openai chat 报错
    let mut no_key = factory_opts(&[]);
    no_key.transport = None;
    let err = factory::create_provider(&json!("responses:gpt-4o-mini"), &no_key)
        .err()
        .expect("responses without key should fail");
    assert_eq!(err.message, "未配置 OPENAI_API_KEY");
    let p = factory::create_provider(&json!("openai:gpt-4o-mini"), &no_key).unwrap();
    let err = p.chat(&[json!({"role": "user", "content": "hi"})], None).unwrap_err();
    assert!(err.message.contains("未配置 API key"), "{}", err.message);
}

#[test]
fn provider_state_thread_isolation_smoke() {
    let state = ProviderState::new();
    state.bump_call();
    state.record_usage(None);
    assert_eq!(state.call_count(), 1);
    assert_eq!(state.usage_history().len(), 1);
    let snap = state.usage_snapshot();
    state.record_usage(Some(&json!({"input": 5})));
    let used = state.take_usage_since(snap);
    assert_eq!(used.len(), 1);
    assert_eq!(used[0].input, 5);
}
