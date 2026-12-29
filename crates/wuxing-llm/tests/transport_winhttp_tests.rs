//! Phase 2 切片 2：WinHTTP POST/SSE 真传输单测（本地回环，不触外网）。
use serde_json::json;
use wuxing_llm::transport::{HttpRequest, HttpTransport};
use wuxing_llm::transport_winhttp::{build_headers_block, parse_target, WinHttpTransport};

#[test]
fn parse_target_http_https_and_errors() {
    let (scheme, host, port, target) =
        parse_target("https://api.example.com/v1/chat/completions?x=1#frag").unwrap();
    assert_eq!(scheme, "https");
    assert_eq!(host, "api.example.com");
    assert_eq!(port, 443);
    assert_eq!(target, "/v1/chat/completions?x=1");

    let (scheme, host, port, target) = parse_target("http://127.0.0.1:8080").unwrap();
    assert_eq!(scheme, "http");
    assert_eq!(host, "127.0.0.1");
    assert_eq!(port, 8080);
    assert_eq!(target, "/");

    let (_, host, port, target) = parse_target("http://user:pass@localhost?q=1").unwrap();
    assert_eq!(host, "localhost");
    assert_eq!(port, 80);
    assert_eq!(target, "/?q=1");

    assert!(parse_target("ftp://example.com").unwrap_err().contains("unsupported scheme"));
    assert!(parse_target("not-a-url").unwrap_err().contains("invalid url"));
    assert!(parse_target("http:///nohost").unwrap_err().contains("invalid url"));
    assert!(parse_target("http://example.com:bad/").unwrap_err().contains("invalid url"));
}

#[test]
fn headers_block_formats_lines() {
    let block = build_headers_block(&[
        ("Content-Type".to_string(), "application/json".to_string()),
        ("Authorization".to_string(), "Bearer k".to_string()),
    ]);
    assert_eq!(
        block,
        "Content-Type: application/json\r\nAuthorization: Bearer k\r\n"
    );
    assert_eq!(build_headers_block(&[]), "");
    assert_eq!(
        build_headers_block(&[("   ".to_string(), "x".to_string())]),
        ""
    );
}

#[test]
fn invalid_url_is_transport_error() {
    let transport = WinHttpTransport::new();
    let req = HttpRequest {
        url: "ftp://example.com/x".to_string(),
        headers: Vec::new(),
        body: json!({}),
        timeout_ms: 1000,
    };
    let err = transport.post(&req).unwrap_err();
    assert!(err.message.contains("unsupported scheme"), "{}", err.message);
}

#[cfg(windows)]
mod local {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::sync::{Arc, Mutex};
    use std::thread;
    use std::time::Duration;
    use wuxing_llm::responses::{OpenAIResponsesProvider, ResponsesOptions};
    use wuxing_llm::retry::NoSleeper;
    use wuxing_llm::types::ChatReply;
    use wuxing_llm::LlmProvider;

    fn serve_once(response: Vec<u8>) -> (String, Arc<Mutex<String>>, thread::JoinHandle<()>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let captured = Arc::new(Mutex::new(String::new()));
        let cap = captured.clone();
        let handle = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            stream
                .set_read_timeout(Some(Duration::from_secs(10)))
                .unwrap();
            let mut buf: Vec<u8> = Vec::new();
            let mut tmp = [0u8; 8192];
            loop {
                let n = match stream.read(&mut tmp) {
                    Ok(n) => n,
                    Err(_) => 0,
                };
                if n == 0 {
                    break;
                }
                buf.extend_from_slice(&tmp[..n]);
                let text = String::from_utf8_lossy(&buf).to_string();
                if let Some(idx) = text.find("\r\n\r\n") {
                    let head = &text[..idx];
                    let cl = head
                        .lines()
                        .find_map(|l| {
                            let low = l.to_ascii_lowercase();
                            low.strip_prefix("content-length:")
                                .map(|v| v.trim().parse::<usize>().unwrap_or(0))
                        })
                        .unwrap_or(0);
                    if buf.len() >= idx + 4 + cl {
                        break;
                    }
                }
            }
            *cap.lock().unwrap() = String::from_utf8_lossy(&buf).to_string();
            let _ = stream.write_all(&response);
            let _ = stream.flush();
        });
        (format!("http://127.0.0.1:{port}"), captured, handle)
    }

    fn http_response(status: &str, content_type: &str, body: &str) -> Vec<u8> {
        format!(
            "HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
            body.len()
        )
        .into_bytes()
    }

    #[test]
    fn winhttp_post_roundtrip_local_server() {
        let body = r#"{"choices":[{"message":{"content":"ok"}}]}"#;
        let (base, captured, handle) = serve_once(http_response("200 OK", "application/json", body));
        let transport = WinHttpTransport::new();
        let resp = transport
            .post(&HttpRequest {
                url: format!("{base}/v1/chat/completions"),
                headers: vec![
                    ("Content-Type".to_string(), "application/json".to_string()),
                    ("Authorization".to_string(), "Bearer test-key".to_string()),
                ],
                body: json!({"model": "m", "messages": [{"role": "user", "content": "hi"}]}),
                timeout_ms: 5000,
            })
            .expect("post ok");
        handle.join().unwrap();
        assert_eq!(resp.status, 200);
        assert_eq!(resp.body, body);
        let req = captured.lock().unwrap().clone();
        assert!(req.starts_with("POST /v1/chat/completions HTTP/1.1"), "{req}");
        let low = req.to_ascii_lowercase();
        assert!(low.contains("content-type: application/json"), "{req}");
        assert!(low.contains("authorization: bearer test-key"), "{req}");
        assert!(req.contains("\"model\":\"m\""), "{req}");
    }

    #[test]
    fn winhttp_post_http_error_status_passthrough() {
        let (base, _captured, handle) = serve_once(http_response("500 Internal Server Error", "text/plain", "oops"));
        let transport = WinHttpTransport::new();
        let resp = transport
            .post(&HttpRequest {
                url: format!("{base}/x"),
                headers: vec![("Content-Type".to_string(), "application/json".to_string())],
                body: json!({}),
                timeout_ms: 5000,
            })
            .expect("HTTP 500 作为 status 透传（由 provider 决定重试）");
        handle.join().unwrap();
        assert_eq!(resp.status, 500);
        assert_eq!(resp.body, "oops");
    }

    #[test]
    fn winhttp_sse_lines_local_server() {
        let sse = concat!(
            "data: {\"type\":\"response.reasoning_text.delta\",\"delta\":\"想\"}\r\n",
            "\r\n",
            "data: {\"type\":\"response.output_text.delta\",\"delta\":\"你好\",\"item_id\":\"i1\"}\r\n",
            "\r\n",
            "data: {\"type\":\"response.completed\",\"response\":{\"usage\":{\"input_tokens\":3,\"output_tokens\":2,\"total_tokens\":5},\"output\":[]}}\r\n",
            "\r\n",
            "data: [DONE]\r\n",
        );
        let (base, _captured, handle) = serve_once(http_response("200 OK", "text/event-stream", sse));
        let transport = WinHttpTransport::new();
        let lines = transport
            .post_sse(&HttpRequest {
                url: format!("{base}/responses"),
                headers: vec![
                    ("Content-Type".to_string(), "application/json".to_string()),
                    ("Accept".to_string(), "text/event-stream".to_string()),
                ],
                body: json!({"stream": true}),
                timeout_ms: 5000,
            })
            .expect("post_sse ok");
        handle.join().unwrap();
        assert!(lines.iter().any(|l| l.contains("response.output_text.delta")));
        assert!(lines.iter().any(|l| l.trim() == "data: [DONE]"));

        let outcome = OpenAIResponsesProvider::parse_sse_stream(&lines);
        assert_eq!(outcome.text, "你好");
        assert_eq!(outcome.reasoning, "想");
        assert!(outcome.completed_usage.is_some());
        assert_eq!(
            outcome.emitted,
            vec![
                ("reasoning".to_string(), "想".to_string()),
                ("text".to_string(), "你好".to_string())
            ]
        );

        let provider = OpenAIResponsesProvider::new(
            ResponsesOptions {
                model: "gpt-test".to_string(),
                api_key: Some("k".to_string()),
                ..Default::default()
            },
            Arc::new(WinHttpTransport::new()),
            Arc::new(NoSleeper),
        );
        let reply = provider.chat_stream_from_lines(&lines).unwrap();
        assert_eq!(reply, ChatReply::Text("你好".to_string()));
        assert_eq!(provider.take_reasoning(), "想");
        assert_eq!(provider.usage_history().len(), 1);
    }
}
