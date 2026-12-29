//! wuxing-llm JSONL 差分 runner（`scripts/llm_parity.py` 用）：
//!   wuxing-llm < calls.jsonl > results.jsonl
//! 输入每行：`{"id": <any>, "call": "<名>", "args": {...}}`
//! 输出每行：`{"id": <any>, "out": <值或 {"error": "..."}>}`
use std::collections::{HashMap, VecDeque};
use std::io::{BufRead, Write};
use std::sync::{Arc, Mutex};

use serde_json::{json, Map, Value};

use wuxing_llm::anthropic::{AnthropicOptions, AnthropicProvider};
use wuxing_llm::deepseek::DeepSeekLlmProvider;
use wuxing_llm::factory::{self, FactoryOptions};
use wuxing_llm::mock::MockLlmProvider;
use wuxing_llm::openai::{OpenAiChatProvider, OpenAiOptions};
use wuxing_llm::presets;
use wuxing_llm::provider::LlmProvider;
use wuxing_llm::responses::{OpenAIResponsesProvider, ResponsesOptions};
use wuxing_llm::retry::{NoSleeper, Sleeper};
use wuxing_llm::router::{self, ModelRouter};
use wuxing_llm::sha256::sha256_hex;
use wuxing_llm::tool_client::{self, ToolCallingLlm};
use wuxing_llm::transport::{HttpError, HttpRequest, HttpResponse, HttpTransport};
use wuxing_llm::types::{ChatReply, ToolCallResult};
use wuxing_llm::usage::{self, UsageRecord};

// ───────────────────── scripted transport（记录请求 + 依次回放） ─────────────────────

struct ScriptedTransport {
    steps: Mutex<VecDeque<Value>>,
    requests: Mutex<Vec<Value>>,
}

impl ScriptedTransport {
    fn new(script: &[Value]) -> Self {
        Self {
            steps: Mutex::new(script.iter().cloned().collect()),
            requests: Mutex::new(Vec::new()),
        }
    }

    fn take_requests(&self) -> Vec<Value> {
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
        let step = self.steps.lock().unwrap().pop_front().unwrap_or_else(|| {
            json!({"err": {"message": "no scripted response", "status": null}})
        });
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

// ───────────────────── 参数读取辅助 ─────────────────────

fn s(v: &Value, key: &str) -> Option<String> {
    v.get(key).and_then(Value::as_str).map(|x| x.to_string())
}
fn f(v: &Value, key: &str) -> Option<f64> {
    v.get(key).and_then(Value::as_f64)
}
fn i(v: &Value, key: &str) -> Option<i64> {
    v.get(key).and_then(Value::as_i64)
}
fn headers_of(v: &Value, key: &str) -> Vec<(String, String)> {
    match v.get(key).and_then(Value::as_object) {
        Some(m) => m
            .iter()
            .filter_map(|(k, val)| val.as_str().map(|x| (k.clone(), x.to_string())))
            .collect(),
        None => Vec::new(),
    }
}
fn explicit_of(v: &Value, key: &str) -> Vec<(String, Value)> {
    match v.get(key).and_then(Value::as_object) {
        Some(m) => m.iter().map(|(k, val)| (k.clone(), val.clone())).collect(),
        None => Vec::new(),
    }
}
fn env_map(v: &Value) -> Option<HashMap<String, String>> {
    v.as_object().map(|m| {
        m.iter()
            .filter_map(|(k, val)| val.as_str().map(|x| (k.clone(), x.to_string())))
            .collect()
    })
}

fn openai_opts(o: &Value) -> OpenAiOptions {
    OpenAiOptions {
        model: s(o, "model").unwrap_or_else(|| "deepseek-chat".to_string()),
        base_url: s(o, "base_url")
            .unwrap_or_else(|| "https://api.deepseek.com".to_string()),
        api_key: o
            .get("api_key")
            .and_then(|v| if v.is_null() { None } else { v.as_str().map(|x| x.to_string()) }),
        timeout: f(o, "timeout").unwrap_or(60.0),
        max_retries: i(o, "max_retries").map(|n| n as u32).unwrap_or(2),
        headers: headers_of(o, "headers"),
        temperature: f(o, "temperature"),
        reasoning_effort: s(o, "reasoning_effort"),
        max_tokens: i(o, "max_tokens"),
        context_window: i(o, "context_window"),
        max_tokens_field: s(o, "max_tokens_field"),
        explicit: explicit_of(o, "explicit"),
        credential_ref: s(o, "credential_ref"),
    }
}

fn anthropic_opts(o: &Value) -> AnthropicOptions {
    AnthropicOptions {
        model: s(o, "model").unwrap_or_else(|| "claude-sonnet-4-5".to_string()),
        base_url: s(o, "base_url")
            .unwrap_or_else(|| "https://api.anthropic.com/v1".to_string()),
        api_key: o
            .get("api_key")
            .and_then(|v| if v.is_null() { None } else { v.as_str().map(|x| x.to_string()) }),
        timeout: f(o, "timeout").unwrap_or(60.0),
        max_retries: i(o, "max_retries").map(|n| n as u32).unwrap_or(2),
        headers: headers_of(o, "headers"),
        temperature: f(o, "temperature"),
        max_tokens: i(o, "max_tokens"),
        context_window: i(o, "context_window"),
        explicit: explicit_of(o, "explicit"),
        credential_ref: s(o, "credential_ref"),
    }
}

fn responses_opts(o: &Value) -> ResponsesOptions {
    ResponsesOptions {
        model: s(o, "model").unwrap_or_else(|| "gpt-4o-mini".to_string()),
        base_url: s(o, "base_url")
            .unwrap_or_else(|| "https://api.openai.com/v1".to_string()),
        api_key: o
            .get("api_key")
            .and_then(|v| if v.is_null() { None } else { v.as_str().map(|x| x.to_string()) }),
        timeout: f(o, "timeout").unwrap_or(60.0),
        max_retries: i(o, "max_retries").map(|n| n as u32).unwrap_or(2),
        temperature: f(o, "temperature"),
        reasoning_effort: s(o, "reasoning_effort"),
        max_tokens: i(o, "max_tokens"),
        context_window: i(o, "context_window"),
        explicit: explicit_of(o, "explicit"),
        credential_ref: s(o, "credential_ref"),
    }
}

fn factory_opts(args: &Value) -> FactoryOptions {
    let mut o = FactoryOptions::default();
    if let Some(env) = args.get("env") {
        if !env.is_null() {
            o.env = env_map(env);
        }
    }
    if let Some(providers) = args.get("providers").and_then(Value::as_object) {
        o.providers = providers.iter().map(|(k, v)| (k.clone(), v.clone())).collect();
    }
    if let Some(cat) = args.get("catalog") {
        if !cat.is_null() {
            o.catalog = Some(cat.clone());
        }
    }
    if let Some(mr) = i(args, "max_retries") {
        o.max_retries = Some(mr as u32);
    }
    if let Some(t) = f(args, "timeout") {
        o.timeout = Some(t);
    }
    o.sleeper = Arc::new(NoSleeper);
    // transport 可注入（fake）；未提供 → None（factory 认为真实传输，启用 key 检查）
    if let Some(t) = args.get("transport") {
        if !t.is_null() {
            let script = t
                .get("script")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            o.transport = Some(Arc::new(ScriptedTransport::new(&script)));
        }
    }
    o
}

// ───────────────────── 各 call 实现 ─────────────────────

fn call_mock_chat(args: &Value) -> Value {
    let p = MockLlmProvider::new();
    let messages = args
        .get("messages")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let reply = p.chat(&messages, None).expect("mock chat never fails");
    json!({
        "reply": reply.to_json(),
        "call_count": p.call_count(),
        "usage_history": p.usage_history().iter().map(|u| u.to_json()).collect::<Vec<_>>(),
        "describe": p.describe(),
    })
}

fn call_parse_toolcall(args: &Value) -> Value {
    let raw = args.get("raw").and_then(Value::as_str).unwrap_or("");
    json!({"result": tool_client::parse_text_protocol(raw).to_json()})
}

fn call_infer_schema(args: &Value) -> Value {
    let tools = args
        .get("tools")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    json!({"tools": tool_client::infer_schema(&tools)})
}

fn call_text_fallback(args: &Value) -> Value {
    let messages = args
        .get("messages")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let tools = args
        .get("tools")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    json!({"messages": tool_client::text_fallback_messages(&messages, &tools)})
}

fn call_goal(args: &Value) -> Value {
    let text = args.get("text").and_then(Value::as_str).unwrap_or("");
    json!({"extensions": wuxing_llm::goal::requested_goal_extensions(text)})
}

fn call_provider_chat(args: &Value) -> Value {
    let kind = args.get("kind").and_then(Value::as_str).unwrap_or("");
    let opts_v = args.get("options").cloned().unwrap_or_else(|| json!({}));
    let script = args
        .get("transport")
        .and_then(|t| t.get("script"))
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let transport = Arc::new(ScriptedTransport::new(&script));
    let sleeper: Arc<dyn Sleeper> = Arc::new(NoSleeper);

    let mut out = Map::new();
    let payload_result: Option<Value> = None;

    let provider: Box<dyn LlmProvider> = match kind {
        "openai" => {
            let o = openai_opts(&opts_v);
            let p = OpenAiChatProvider::new(o, transport.clone(), sleeper.clone());
            Box::new(p)
        }
        "deepseek" => {
            let o = openai_opts(&opts_v);
            let p = DeepSeekLlmProvider::new(o, transport.clone(), sleeper.clone());
            Box::new(p)
        }
        "anthropic" => {
            let o = anthropic_opts(&opts_v);
            let p = AnthropicProvider::new(o, transport.clone(), sleeper.clone());
            Box::new(p)
        }
        "responses" => {
            let o = responses_opts(&opts_v);
            let p = OpenAIResponsesProvider::new(o, transport.clone(), sleeper.clone());
            Box::new(p)
        }
        other => return json!({"error": format!("unknown kind {other}")}),
    };
    if let Some(ck) = args.get("cache_key").and_then(Value::as_str) {
        if !ck.is_empty() {
            provider.set_cache_key(ck);
        }
    }
    // build_payload（仅 openai 兼容 / deepseek）
    if let Some(bp) = args.get("build_payload") {
        let prefix_parts: Vec<String> = bp
            .get("prefix_parts")
            .and_then(Value::as_array)
            .map(|a| {
                a.iter()
                    .map(|v| v.as_str().unwrap_or("").to_string())
                    .collect()
            })
            .unwrap_or_default();
        let tools = bp.get("tools").cloned();
        let payload = match kind {
            "openai" => {
                let o = openai_opts(&opts_v);
                let p = OpenAiChatProvider::new(o, transport.clone(), sleeper.clone());
                p.build_payload(&prefix_parts, tools.as_ref().and_then(Value::as_array).map(|a| a.as_slice()))
            }
            "deepseek" => {
                let o = openai_opts(&opts_v);
                let p = DeepSeekLlmProvider::new(o, transport.clone(), sleeper.clone());
                p.build_payload(&prefix_parts, tools.as_ref().and_then(Value::as_array).map(|a| a.as_slice()))
            }
            _ => Value::Null,
        };
        out.insert("build_payload".into(), payload);
    }
    if let Some(chat) = args.get("chat") {
        let messages = chat
            .get("messages")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let tools = chat
            .get("tools")
            .filter(|t| !t.is_null())
            .and_then(Value::as_array)
            .cloned();
        match provider.chat(&messages, tools.as_deref()) {
            Ok(reply) => {
                out.insert("reply".into(), reply.to_json());
                out.insert("error".into(), Value::Null);
            }
            Err(e) => {
                out.insert("reply".into(), Value::Null);
                out.insert("error".into(), json!(e.message));
                out.insert("error_status".into(), json!(e.status));
            }
        }
        out.insert("call_count".into(), json!(provider.call_count()));
        out.insert(
            "usage_history".into(),
            Value::Array(provider.usage_history().iter().map(|u| u.to_json()).collect()),
        );
        out.insert("reasoning".into(), json!(provider.take_reasoning()));
        out.insert("requests".into(), Value::Array(transport.take_requests()));
    } else if let Some(payload) = payload_result {
        out.insert("build_payload".into(), payload);
    }
    out.insert("describe".into(), provider.describe());
    Value::Object(out)
}

fn call_anthropic_helpers(args: &Value) -> Value {
    let op = args.get("op").and_then(Value::as_str).unwrap_or("");
    match op {
        "to_tools" => {
            let tools = args.get("tools").and_then(Value::as_array).cloned().unwrap_or_default();
            json!({"tools": AnthropicProvider::to_anthropic_tools(&tools)})
        }
        "last_message_cache" => {
            let mut payload = args.get("payload").cloned().unwrap_or_else(|| json!({}));
            AnthropicProvider::with_last_message_cache(&mut payload);
            json!({"payload": payload})
        }
        "build_prefix" => {
            let parts: Vec<String> = args
                .get("system_parts")
                .and_then(Value::as_array)
                .map(|a| a.iter().map(|v| v.as_str().unwrap_or("").to_string()).collect())
                .unwrap_or_default();
            json!({"prefix": AnthropicProvider::build_messages_prefix(&parts, None)})
        }
        "parse_content" => {
            let blocks = args.get("blocks").and_then(Value::as_array).cloned().unwrap_or_default();
            json!({"reply": AnthropicProvider::parse_content(&blocks).to_json()})
        }
        other => json!({"error": format!("unknown anthropic helper {other}")}),
    }
}

fn call_responses_stream(args: &Value) -> Value {
    let opts_v = args.get("options").cloned().unwrap_or_else(|| json!({}));
    let transport = Arc::new(ScriptedTransport::new(&[]));
    let sleeper: Arc<dyn Sleeper> = Arc::new(NoSleeper);
    let p = OpenAIResponsesProvider::new(responses_opts(&opts_v), transport, sleeper);
    let lines: Vec<String> = args
        .get("lines")
        .and_then(Value::as_array)
        .map(|a| a.iter().map(|v| v.as_str().unwrap_or("").to_string()).collect())
        .unwrap_or_default();
    let outcome = OpenAIResponsesProvider::parse_sse_stream(&lines);
    let reply = p
        .chat_stream_from_lines(&lines)
        .map(|r| r.to_json())
        .unwrap_or_else(|e| json!({"error": e.message}));
    json!({
        "reply": reply,
        "call_count": p.call_count(),
        "usage_history": p.usage_history().iter().map(|u| u.to_json()).collect::<Vec<_>>(),
        "reasoning": p.take_reasoning(),
        "last_stream_error": p.last_stream_error(),
        "describe": p.describe(),
        "emitted": outcome.emitted.iter().map(|(k, t)| json!([k, t])).collect::<Vec<_>>(),
    })
}

fn call_factory_create(args: &Value) -> Value {
    let opts = factory_opts(args);
    let spec = args.get("spec").cloned().unwrap_or(Value::Null);
    match factory::create_provider(&spec, &opts) {
        Ok(p) => json!({"describe": p.describe(), "name": p.name(), "spec": p.spec()}),
        Err(e) => json!({"error": e.message}),
    }
}

fn call_factory_resolve_key(args: &Value) -> Value {
    let opts = factory_opts(args);
    let spec = args.get("spec").cloned().unwrap_or(Value::Null);
    match factory::resolve_api_key_for(&spec, &opts.providers, &opts) {
        Ok(k) => json!({"key": k}),
        Err(e) => json!({"error": e.message}),
    }
}

fn call_router(args: &Value) -> Value {
    let opts = factory_opts(args);
    let spec = args.get("spec").cloned().unwrap_or_else(|| json!({}));
    let router = ModelRouter::new(spec, opts);
    let domain = args.get("domain").and_then(Value::as_str).unwrap_or("_default");
    let idx = args.get("candidate_index").and_then(Value::as_u64).unwrap_or(0) as usize;
    match router.for_domain(domain, idx) {
        Ok(p) => json!({
            "describe": p.describe(),
            "candidate_count": router.candidate_count(domain),
        }),
        Err(e) => json!({"error": e.message}),
    }
}

fn call_presets(args: &Value) -> Value {
    let catalog = args
        .get("catalog")
        .filter(|v| !v.is_null())
        .cloned()
        .unwrap_or_else(|| presets::default_catalog().clone());
    let op = args.get("op").and_then(Value::as_str).unwrap_or("lookup");
    match op {
        "lookup" => {
            let model = args.get("model").and_then(Value::as_str).unwrap_or("");
            let pid = args.get("provider_id").and_then(Value::as_str);
            json!({"preset": presets::lookup(model, pid, &catalog)})
        }
        "lookup_many" => {
            let queries = args.get("queries").and_then(Value::as_array).cloned().unwrap_or_default();
            let results: Vec<Value> = queries
                .iter()
                .map(|q| {
                    let model = q.get(0).and_then(Value::as_str).unwrap_or("");
                    let pid = q.get(1).and_then(Value::as_str);
                    presets::lookup(model, pid, &catalog).unwrap_or(Value::Null)
                })
                .collect();
            json!({"results": results})
        }
        "effective" => {
            let model = args.get("model").and_then(Value::as_str).unwrap_or("");
            let pid = args.get("provider_id").and_then(Value::as_str);
            let overrides = args
                .get("overrides")
                .and_then(Value::as_object)
                .cloned()
                .unwrap_or_default();
            json!({"settings": presets::effective_settings(model, pid, &overrides, &catalog)})
        }
        "middle_effort" => {
            let efforts = args.get("efforts").and_then(Value::as_array).cloned().unwrap_or_default();
            json!({"value": presets::middle_effort(&efforts)})
        }
        "clamp_effort" => {
            let efforts = args.get("efforts").and_then(Value::as_array).cloned().unwrap_or_default();
            let req = args.get("requested").and_then(Value::as_str).unwrap_or("");
            json!({"value": presets::clamp_effort(&efforts, req)})
        }
        other => json!({"error": format!("unknown presets op {other}")}),
    }
}

fn call_usage(args: &Value) -> Value {
    let op = args.get("op").and_then(Value::as_str).unwrap_or("");
    let records: Vec<UsageRecord> = args
        .get("records")
        .and_then(Value::as_array)
        .map(|a| a.iter().map(UsageRecord::from_json).collect())
        .unwrap_or_default();
    match op {
        "aggregate" => json!({"value": usage::aggregate(&records)}),
        "split_calls" => json!({"value": usage::split_calls(&records)}),
        "band_of" => {
            let ratio = args.get("ratio").and_then(Value::as_f64);
            json!({"value": usage::band_of(ratio)})
        }
        "miss_reason" => {
            let rec = args
                .get("record")
                .map(UsageRecord::from_json)
                .unwrap_or_default();
            let is_first = args.get("is_first").and_then(Value::as_bool).unwrap_or(false);
            json!({"value": usage::miss_reason(&rec, is_first)})
        }
        "normalize" => {
            let raw = args.get("usage").cloned().unwrap_or(Value::Null);
            let rec = usage::normalize_usage(if raw.is_null() { None } else { Some(&raw) });
            json!({"value": rec.to_json()})
        }
        other => json!({"error": format!("unknown usage op {other}")}),
    }
}

fn call_router_fns(args: &Value) -> Value {
    let op = args.get("op").and_then(Value::as_str).unwrap_or("");
    match op {
        "case_success_rate" => {
            let case = args.get("case").cloned().unwrap_or(Value::Null);
            json!({"value": router::case_success_rate(&case)})
        }
        "strong_evidence" => {
            let case = args.get("case").cloned().unwrap_or(Value::Null);
            json!({"value": router::strong_evidence(&case)})
        }
        "wheel" => {
            let hits = args.get("hits").and_then(Value::as_array).cloned().unwrap_or_default();
            let cands = args.get("candidates").and_then(Value::as_array).cloned().unwrap_or_default();
            let (weights, picked) = router::wheel(&hits, &cands);
            json!({"weights": weights, "picked": picked})
        }
        other => json!({"error": format!("unknown router fn {other}")}),
    }
}

fn call_toolcalling(args: &Value) -> Value {
    let messages = args.get("messages").and_then(Value::as_array).cloned().unwrap_or_default();
    let tools_desc = args.get("tools_desc").and_then(Value::as_array).cloned().unwrap_or_default();
    let llm = ToolCallingLlm::new(Box::new(MockLlmProvider::new()), move || tools_desc.clone());
    match llm.chat(&messages) {
        Ok(res) => json!({
            "result": res.to_json(),
            "call_count": llm.call_count(),
            "name": llm.name(),
            "spec": llm.spec(),
        }),
        Err(e) => json!({"error": e.message}),
    }
}

fn dispatch(call: &str, args: &Value) -> Value {
    match call {
        "mock_chat" => call_mock_chat(args),
        "parse_toolcall" => call_parse_toolcall(args),
        "infer_schema" => call_infer_schema(args),
        "text_fallback_messages" => call_text_fallback(args),
        "requested_goal_extensions" => call_goal(args),
        "provider_chat" => call_provider_chat(args),
        "anthropic_helpers" => call_anthropic_helpers(args),
        "responses_stream" => call_responses_stream(args),
        "factory_create" => call_factory_create(args),
        "factory_resolve_key" => call_factory_resolve_key(args),
        "router_for_domain" => call_router(args),
        "presets" => call_presets(args),
        "usage" => call_usage(args),
        "router_fns" => call_router_fns(args),
        "sha256" => {
            let text = args.get("text").and_then(Value::as_str).unwrap_or("");
            json!({"hex": sha256_hex(text.as_bytes())})
        }
        "toolcalling_chat" => call_toolcalling(args),
        other => json!({"error": format!("unknown call {other}")}),
    }
}

fn main() {
    let stdin = std::io::stdin();
    let stdout = std::io::stdout();
    let mut out = std::io::BufWriter::new(stdout.lock());
    for line in stdin.lock().lines() {
        let Ok(line) = line else { break };
        let line = line.trim().to_string();
        if line.is_empty() {
            continue;
        }
        let req: Value = match serde_json::from_str(&line) {
            Ok(v) => v,
            Err(e) => {
                let _ = writeln!(out, "{}", json!({"id": null, "out": {"error": format!("输入非法 JSON：{e}")}}));
                continue;
            }
        };
        let id = req.get("id").cloned().unwrap_or(Value::Null);
        let call = req.get("call").and_then(Value::as_str).unwrap_or("");
        let args = req.get("args").cloned().unwrap_or_else(|| json!({}));
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| dispatch(call, &args)))
            .unwrap_or_else(|_| json!({"error": "panic"}));
        let _ = writeln!(out, "{}", json!({"id": id, "out": result}));
        let _ = out.flush();
    }
    // 避免 ChatReply/ToolCallResult 未使用告警
    let _ = (ChatReply::Text(String::new()), ToolCallResult::default());
}
