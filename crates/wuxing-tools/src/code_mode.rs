//! Code Mode / run_script（镜像 Python `wuxing/tools/code_mode.py`）+ 最小 JSON-RPC 宿主。
//! 脚本子进程 = bash 同轴沙箱（native：cwd=工作区 + env 白名单 + 超时杀树）；
//! 脚本内工具调用经回环 TCP JSONL RPC 回到本进程派发（白名单 ∩ code_mode_tools − 恒禁）。
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpListener;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use crate::bash::{decode_output, env_allow, kill_tree};
use crate::tools::ToolResult;
use crate::workspace::Workspace;

const BOOTSTRAP: &str = include_str!("code_mode_bootstrap.py");
pub const FORBIDDEN: [&str; 3] = ["run_script", "ask_user", "delegate"];

#[derive(Clone, Debug)]
pub struct CodeModeConfig {
    pub timeout: f64,
    pub max_calls: i64,
    pub out_max: usize,
    pub subset: Vec<String>,
    pub whitelist: Vec<String>,
    pub sandbox_mode: String,
    pub unit_id: String,
    pub python_exe: String,
}

impl Default for CodeModeConfig {
    fn default() -> Self {
        Self {
            timeout: 120.0,
            max_calls: 64,
            out_max: 20000,
            subset: Vec::new(),
            whitelist: Vec::new(),
            sandbox_mode: "native".to_string(),
            unit_id: String::new(),
            python_exe: "python".to_string(),
        }
    }
}

fn py_float(f: f64) -> String {
    if f.is_finite() && f.fract() == 0.0 {
        format!("{:.1}", f)
    } else {
        format!("{}", f)
    }
}

fn make_token() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos() as u64)
        .unwrap_or(0);
    let mut x = nanos ^ ((std::process::id() as u64) << 32) ^ 0x9e37_79b9_7f4a_7c15;
    let mut out = String::new();
    for _ in 0..4 {
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        out.push_str(&format!("{:016x}", x));
    }
    out
}

fn py_falsy(v: &serde_json::Value) -> bool {
    match v {
        serde_json::Value::Null => true,
        serde_json::Value::Bool(b) => !*b,
        serde_json::Value::Number(n) => n.as_f64() == Some(0.0),
        serde_json::Value::String(s) => s.is_empty(),
        serde_json::Value::Array(a) => a.is_empty(),
        serde_json::Value::Object(o) => o.is_empty(),
    }
}

fn py_opt_str(v: Option<&serde_json::Value>) -> String {
    match v {
        None => String::new(),
        Some(serde_json::Value::String(s)) => s.clone(),
        Some(x) if py_falsy(x) => String::new(),
        Some(x) => x.to_string(),
    }
}

fn tail_chars(s: &str, n: usize) -> String {
    let chars: Vec<char> = s.chars().collect();
    let start = chars.len().saturating_sub(n);
    chars[start..].iter().collect()
}

fn handle_request(
    line: &str,
    token: &str,
    allowed: &[String],
    max_calls: i64,
    calls: &Mutex<i64>,
    inner: &Arc<dyn Fn(&str, &serde_json::Value) -> ToolResult + Send + Sync>,
) -> String {
    let req: serde_json::Value = match serde_json::from_str(line.trim()) {
        Ok(v) => v,
        Err(_) => {
            return serde_json::json!({"status":"error","error":"bad json"}).to_string()
        }
    };
    let req_token = py_opt_str(req.get("token"));
    if req_token != token {
        return serde_json::json!({"status":"error","error":"code mode: token mismatch"})
            .to_string();
    }
    let name = py_opt_str(req.get("tool"));
    if !allowed.iter().any(|a| a == &name) {
        return serde_json::json!({
            "status": "error",
            "error": format!("tool not allowed in code mode: {name}")
        })
        .to_string();
    }
    {
        let mut c = calls.lock().unwrap();
        *c += 1;
        if *c > max_calls {
            return serde_json::json!({
                "status": "error",
                "error": format!("code mode: 调用数超过上限（{max_calls}）")
            })
            .to_string();
        }
    }
    let args = match req.get("args") {
        None => serde_json::json!({}),
        Some(v) if py_falsy(v) => serde_json::json!({}),
        Some(v) => v.clone(),
    };
    if !args.is_object() {
        return serde_json::json!({"status":"error","error":"args 必须为 JSON 对象"})
            .to_string();
    }
    let res = inner(&name, &args);
    serde_json::json!({
        "status": res.status,
        "content": res.content,
        "error": res.error
    })
    .to_string()
}

pub fn run_code_mode(
    ws: &Workspace,
    script: &str,
    cfg: &CodeModeConfig,
    inner: Arc<dyn Fn(&str, &serde_json::Value) -> ToolResult + Send + Sync>,
) -> ToolResult {
    if cfg.sandbox_mode == "container" {
        return ToolResult::error(
            "run_script",
            "container: run_script 暂不支持容器档（Phase 1 为 native 沙箱；不静默回退）",
        );
    }
    if script.trim().is_empty() {
        return ToolResult::error("run_script", "param: script 不能为空");
    }
    let mut allowed: Vec<String> = cfg
        .subset
        .iter()
        .filter(|n| cfg.whitelist.contains(n) && !FORBIDDEN.contains(&n.as_str()))
        .cloned()
        .collect();
    allowed.sort();
    allowed.dedup();
    let mut subset_sorted = cfg.subset.clone();
    subset_sorted.sort();
    subset_sorted.dedup();
    let code_dir = ws.root.join(".wuxing").join("code");
    if let Err(e) = std::fs::create_dir_all(&code_dir) {
        return ToolResult::error("run_script", e.to_string());
    }
    let stamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs().to_string())
        .unwrap_or_else(|_| "0".to_string());
    let uid = if cfg.unit_id.is_empty() {
        "adhoc".to_string()
    } else {
        cfg.unit_id.clone()
    };
    let script_path = code_dir.join(format!("{stamp}-{uid}.py"));
    let boot_path = code_dir.join(format!("{stamp}-{uid}-boot.py"));
    if let Err(e) = std::fs::write(&script_path, script) {
        return ToolResult::error("run_script", e.to_string());
    }
    if let Err(e) = std::fs::write(&boot_path, BOOTSTRAP) {
        return ToolResult::error("run_script", e.to_string());
    }
    let token = make_token();
    let listener = match TcpListener::bind("127.0.0.1:0") {
        Ok(l) => l,
        Err(e) => return ToolResult::error("run_script", e.to_string()),
    };
    let port = match listener.local_addr() {
        Ok(a) => a.port(),
        Err(e) => return ToolResult::error("run_script", e.to_string()),
    };
    let _ = listener.set_nonblocking(true);
    let stop = Arc::new(AtomicBool::new(false));
    {
        let stop = stop.clone();
        let token = token.clone();
        let allowed_srv = allowed.clone();
        let inner_srv = inner.clone();
        let max_calls = cfg.max_calls;
        std::thread::spawn(move || {
            let calls = Mutex::new(0i64);
            loop {
                if stop.load(Ordering::SeqCst) {
                    break;
                }
                match listener.accept() {
                    Ok((stream, _)) => {
                        let _ = stream.set_nonblocking(false);
                        let reader_stream = match stream.try_clone() {
                            Ok(s) => s,
                            Err(_) => continue,
                        };
                        let mut reader = BufReader::new(reader_stream);
                        let mut writer = stream;
                        let mut line = String::new();
                        loop {
                            line.clear();
                            match reader.read_line(&mut line) {
                                Ok(0) => break,
                                Ok(_) => {}
                                Err(_) => break,
                            }
                            let resp = handle_request(
                                &line,
                                &token,
                                &allowed_srv,
                                max_calls,
                                &calls,
                                &inner_srv,
                            );
                            if writeln!(writer, "{resp}").is_err() {
                                break;
                            }
                            let _ = writer.flush();
                        }
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                        std::thread::sleep(Duration::from_millis(5));
                    }
                    Err(_) => break,
                }
            }
        });
    }
    let mut env: Vec<(String, String)> = std::env::vars()
        .filter(|(k, _)| env_allow(k))
        .collect();
    let set_env = |env: &mut Vec<(String, String)>, k: &str, v: &str| {
        if let Some(slot) = env.iter_mut().find(|(ek, _)| ek == k) {
            slot.1 = v.to_string();
        } else {
            env.push((k.to_string(), v.to_string()));
        }
    };
    set_env(&mut env, "WUXING_CODE_PORT", &port.to_string());
    set_env(&mut env, "WUXING_CODE_TOKEN", &token);
    set_env(
        &mut env,
        "WUXING_CODE_TOOLS",
        &serde_json::to_string(&allowed).unwrap_or_else(|_| "[]".to_string()),
    );
    set_env(
        &mut env,
        "WUXING_CODE_SUBSET",
        &serde_json::to_string(&subset_sorted).unwrap_or_else(|_| "[]".to_string()),
    );
    set_env(&mut env, "PYTHONIOENCODING", "utf-8");
    let mut cmd = Command::new(&cfg.python_exe);
    cmd.args(["-I", "-X", "utf8"])
        .arg(&boot_path)
        .arg(&script_path)
        .current_dir(&ws.root)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .env_clear();
    for (k, v) in &env {
        cmd.env(k, v);
    }
    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => {
            stop.store(true, Ordering::SeqCst);
            return ToolResult::error("run_script", e.to_string());
        }
    };
    let mut out_pipe = match child.stdout.take() {
        Some(p) => p,
        None => return ToolResult::error("run_script", "stdout pipe"),
    };
    let mut err_pipe = match child.stderr.take() {
        Some(p) => p,
        None => return ToolResult::error("run_script", "stderr pipe"),
    };
    let t_out = std::thread::spawn(move || {
        let mut buf = Vec::new();
        let _ = out_pipe.read_to_end(&mut buf);
        buf
    });
    let t_err = std::thread::spawn(move || {
        let mut buf = Vec::new();
        let _ = err_pipe.read_to_end(&mut buf);
        buf
    });
    let deadline = Instant::now() + Duration::from_secs_f64(cfg.timeout.max(0.0));
    let mut status = None;
    let mut timed_out = false;
    loop {
        match child.try_wait() {
            Ok(Some(st)) => {
                status = Some(st);
                break;
            }
            Ok(None) => {
                if Instant::now() >= deadline {
                    kill_tree(&mut child);
                    let _ = child.wait();
                    timed_out = true;
                    break;
                }
                std::thread::sleep(Duration::from_millis(10));
            }
            Err(e) => {
                let _ = child.kill();
                return ToolResult::error("run_script", e.to_string());
            }
        }
    }
    stop.store(true, Ordering::SeqCst);
    let out_bytes = t_out.join().unwrap_or_default();
    let err_bytes = t_err.join().unwrap_or_default();
    let mut stdout = decode_output(&out_bytes);
    let stderr = decode_output(&err_bytes);
    let rc = status.and_then(|s| s.code()).unwrap_or(-1);
    if stdout.chars().count() > cfg.out_max {
        let full = code_dir.join(format!("{stamp}-{uid}.out"));
        let note = if std::fs::write(&full, &stdout).is_ok() {
            format!("；全文 {}", full.to_string_lossy())
        } else {
            String::new()
        };
        let head: String = stdout.chars().take(cfg.out_max).collect();
        stdout = format!(
            "{head}\n…（stdout 超 {} 字符已截断{note}）",
            cfg.out_max
        );
    }
    if timed_out {
        return ToolResult {
            status: "error".to_string(),
            content: tail_chars(&stdout, 2000),
            error: format!("timeout: 脚本超时（{}s）已终止", py_float(cfg.timeout)),
            tool_name: "run_script".to_string(),
        };
    }
    if rc != 0 {
        let raw = if !stderr.is_empty() { &stderr } else { &stdout };
        let tail = tail_chars(raw, 2000);
        return ToolResult {
            status: "error".to_string(),
            content: tail_chars(&stdout, 2000),
            error: format!("退出码 {rc}：{tail}"),
            tool_name: "run_script".to_string(),
        };
    }
    let mut text = stdout;
    if !stderr.trim().is_empty() {
        text.push_str("\n[stderr]\n");
        text.push_str(&tail_chars(&stderr, 2000));
    }
    if text.is_empty() {
        text = "（脚本无输出）".to_string();
    }
    ToolResult::ok("run_script", text)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::danger_guard::check_command;
    use crate::tools::{grep, read_file, write_file};
    use std::sync::atomic::{AtomicUsize, Ordering};

    static SEQ: AtomicUsize = AtomicUsize::new(0);

    struct TmpWs {
        base: std::path::PathBuf,
        ws: Workspace,
    }

    impl Drop for TmpWs {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.base);
        }
    }

    fn mk(tag: &str) -> TmpWs {
        let seq = SEQ.fetch_add(1, Ordering::SeqCst);
        let mut base = std::env::temp_dir();
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        base.push(format!("wuxing-code-{tag}-{}-{nanos}-{seq}", std::process::id()));
        let ws_dir = base.join("ws");
        std::fs::create_dir_all(&ws_dir).unwrap();
        std::fs::write(ws_dir.join("hello.txt"), "你好\nline2\n").unwrap();
        let ws = Workspace::new(&ws_dir).unwrap();
        TmpWs { base, ws }
    }

    fn inner_for(ws: &Workspace) -> Arc<dyn Fn(&str, &serde_json::Value) -> ToolResult + Send + Sync> {
        let ws = ws.clone();
        Arc::new(move |name: &str, args: &serde_json::Value| {
            let s = |k: &str| args.get(k).and_then(|v| v.as_str()).unwrap_or("").to_string();
            let i = |k: &str| args.get(k).and_then(|v| v.as_i64()).unwrap_or(0);
            match name {
                "read_file" => read_file(&ws, &s("path"), i("offset"), i("limit")),
                "write_file" => write_file(&ws, &s("path"), &s("content")),
                "grep" => grep(&ws, &s("pattern"), &s("path"), &s("include"), i("max_results"), false),
                "bash" => {
                    if let Some(reason) = check_command(&s("command"), "workspace-write") {
                        return ToolResult::blocked("bash", reason);
                    }
                    ToolResult::error("bash", "bash not wired in unit test")
                }
                other => ToolResult::error(other, format!("unknown tool: {other}")),
            }
        })
    }

    fn cfg(subset: &[&str], whitelist: &[&str]) -> CodeModeConfig {
        CodeModeConfig {
            subset: subset.iter().map(|s| s.to_string()).collect(),
            whitelist: whitelist.iter().map(|s| s.to_string()).collect(),
            ..CodeModeConfig::default()
        }
    }

    #[test]
    fn happy_path_intermediate_stays_in_script() {
        let t = mk("happy");
        let inner = inner_for(&t.ws);
        let script = "data = read_file(path=\"hello.txt\")\nwrite_file(path=\"out.txt\", content=\"N=%d\" % len(data))\nprint(\"DONE\", len(data))\n";
        let r = run_code_mode(&t.ws, script, &cfg(&["read_file", "write_file"], &["read_file", "write_file"]), inner);
        assert_eq!(r.status, "ok", "{}", r.error);
        assert!(r.content.contains("DONE 9"), "{:?}", r.content);
        assert!(!r.content.contains("你好"));
        assert_eq!(
            std::fs::read_to_string(t.ws.root.join("out.txt")).unwrap(),
            "N=9"
        );
        assert_eq!(r.tool_name, "run_script");
    }

    #[test]
    fn whitelist_denied_in_script() {
        let t = mk("denied");
        let inner = inner_for(&t.ws);
        let r = run_code_mode(
            &t.ws,
            "grep(pattern=\"x\", path=\".\")\nprint(\"NG\")\n",
            &cfg(&["read_file", "grep"], &["read_file"]),
            inner,
        );
        assert_eq!(r.status, "error");
        assert!(
            r.error.contains("not allowed in code mode: grep"),
            "{}",
            r.error
        );
    }

    #[test]
    fn max_calls_enforced() {
        let t = mk("calls");
        let inner = inner_for(&t.ws);
        let mut c = cfg(&["read_file"], &["read_file"]);
        c.max_calls = 2;
        let script = "read_file(path=\"hello.txt\")\nread_file(path=\"hello.txt\")\nread_file(path=\"hello.txt\")\nprint(\"END\")\n";
        let r = run_code_mode(&t.ws, script, &c, inner);
        assert_eq!(r.status, "error");
        assert!(r.error.contains("调用数超过上限（2）"), "{}", r.error);
    }

    #[test]
    fn output_capped_and_dumped() {
        let t = mk("cap");
        let inner = inner_for(&t.ws);
        let mut c = cfg(&[], &[]);
        c.out_max = 200;
        let r = run_code_mode(&t.ws, "print(\"A\" * 5000)\n", &c, inner);
        assert_eq!(r.status, "ok", "{}", r.error);
        assert!(r.content.contains("…（stdout 超 200 字符已截断；全文"), "{}", r.content);
        let code_dir = t.ws.root.join(".wuxing").join("code");
        let dumped: Vec<_> = std::fs::read_dir(&code_dir)
            .unwrap()
            .flatten()
            .filter(|e| e.path().extension().map(|x| x == "out").unwrap_or(false))
            .collect();
        assert!(!dumped.is_empty());
        assert!(std::fs::metadata(dumped[0].path()).unwrap().len() > 5000);
    }

    #[test]
    fn timeout_kills_and_reports() {
        let t = mk("timeout");
        let inner = inner_for(&t.ws);
        let mut c = cfg(&[], &[]);
        c.timeout = 2.0;
        let started = std::time::Instant::now();
        let r = run_code_mode(&t.ws, "import time\ntime.sleep(20)\n", &c, inner);
        assert_eq!(r.status, "error");
        assert_eq!(r.error, "timeout: 脚本超时（2.0s）已终止");
        assert!(started.elapsed().as_secs_f64() < 15.0);
    }

    #[test]
    fn empty_script_and_container_rejected() {
        let t = mk("guard");
        let inner = inner_for(&t.ws);
        let r = run_code_mode(&t.ws, "   \n", &cfg(&[], &[]), inner.clone());
        assert_eq!(r.status, "error");
        assert_eq!(r.error, "param: script 不能为空");
        let mut c = cfg(&[], &[]);
        c.sandbox_mode = "container".to_string();
        let r = run_code_mode(&t.ws, "print(1)", &c, inner);
        assert_eq!(r.status, "error");
        assert_eq!(
            r.error,
            "container: run_script 暂不支持容器档（Phase 1 为 native 沙箱；不静默回退）"
        );
    }
}
