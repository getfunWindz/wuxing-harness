//! bash 工具（镜像 Python `wuxing/tools/bash_tool.py`）——native / container 显式档。
//! 超时杀进程树、输出尾部截断 + 全文落盘（G6）、工作区外写审计注记、敏感 env 剥离。
use std::io::Read;
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use crate::outside_write::detect_outside_writes;
use crate::sandbox::render_container_command;
use crate::shells::resolve_shell;
use crate::tools::ToolResult;
use crate::truncate::dump_truncated;
use crate::workspace::Workspace;

pub const MAX_OUTPUT: usize = 20000;

pub(crate) const ENV_ALLOW: [&str; 16] = [
    "PATH",
    "TMP",
    "TEMP",
    "HOME",
    "USERPROFILE",
    "SystemRoot",
    "COMSPEC",
    "WINDIR",
    "HOMEDRIVE",
    "HOMEPATH",
    "PATHEXT",
    "OS",
    "PYTHONIOENCODING",
    "PYTHONHASHSEED",
    "LANG",
    "TZ",
];
const PS_UTF8_PREAMBLE: &str =
    "try { [Console]::OutputEncoding=[System.Text.Encoding]::UTF8 } catch {}\n";
const CONTAINER_FAIL_CODES: [i32; 4] = [125, 126, 127, 9009];
const RUNTIME_FAIL_MARKERS: [&str; 5] = [
    "is not recognized as an internal or external command",
    "不是内部或外部命令",
    "command not found",
    "cannot connect to the docker daemon",
    "error during connect",
];

#[derive(Clone, Debug)]
pub struct BashConfig {
    pub timeout: f64,
    pub sandbox_enabled: bool,
    pub sandbox_mode: String,
    pub container_template: String,
    pub shell_path: String,
}

impl Default for BashConfig {
    fn default() -> Self {
        Self {
            timeout: 120.0,
            sandbox_enabled: true,
            sandbox_mode: "native".to_string(),
            container_template: String::new(),
            shell_path: String::new(),
        }
    }
}

pub(crate) fn env_allow(key: &str) -> bool {
    let low = key.to_lowercase();
    ENV_ALLOW.iter().any(|k| k.to_lowercase() == low)
}

fn unix_tool_dirs() -> Vec<String> {
    let mut dirs: Vec<String> = Vec::new();
    for c in [
        "C:/Program Files/Git/usr/bin",
        "C:/Program Files/Git/bin",
        "C:/Program Files (x86)/Git/usr/bin",
    ] {
        if Path::new(c).is_dir() {
            dirs.push(c.to_string());
        }
    }
    if let Some(which_bash) = crate::shells::which("bash") {
        if let Some(p) = Path::new(&which_bash).parent() {
            let mut cands = vec![p.to_path_buf()];
            if let Some(pp) = p.parent() {
                cands.push(pp.join("usr").join("bin"));
            }
            for cand in cands {
                if cand.is_dir() {
                    let s = cand.to_string_lossy().to_string();
                    if !dirs.contains(&s) {
                        dirs.push(s);
                    }
                }
            }
        }
    }
    dirs
}

fn clean_env() -> Vec<(String, String)> {
    let mut clean: Vec<(String, String)> = Vec::new();
    for (k, v) in std::env::vars() {
        if env_allow(&k) {
            clean.push((k, v));
        }
    }
    let has = |clean: &Vec<(String, String)>, key: &str| {
        clean.iter().any(|(k, _)| k.eq_ignore_ascii_case(key))
    };
    if !has(&clean, "SystemRoot") {
        clean.push(("SystemRoot".to_string(), "C:\\Windows".to_string()));
    }
    if !has(&clean, "WINDIR") {
        clean.push(("WINDIR".to_string(), "C:\\Windows".to_string()));
    }
    let inject = unix_tool_dirs();
    if !inject.is_empty() {
        let path_key = clean
            .iter()
            .find(|(k, _)| k.to_uppercase() == "PATH")
            .map(|(k, _)| k.clone())
            .unwrap_or_else(|| if cfg!(windows) { "Path".to_string() } else { "PATH".to_string() });
        let base = clean
            .iter()
            .find(|(k, _)| k == &path_key)
            .map(|(_, v)| v.clone())
            .or_else(|| std::env::var(&path_key).ok())
            .unwrap_or_default();
        let sep = if cfg!(windows) { ";" } else { ":" };
        let mut parts: Vec<String> = inject.clone();
        if !base.is_empty() {
            parts.push(base);
        }
        let joined = parts.join(sep);
        if let Some(slot) = clean.iter_mut().find(|(k, _)| k == &path_key) {
            slot.1 = joined;
        } else {
            clean.push((path_key, joined));
        }
    }
    clean
}

fn effective_timeout(default: f64, timeout: Option<f64>) -> f64 {
    match timeout {
        None => default,
        Some(t) => {
            if !t.is_finite() {
                return default;
            }
            t.clamp(1.0, 600.0)
        }
    }
}

pub(crate) fn decode_output(raw: &[u8]) -> String {
    if let Ok(s) = std::str::from_utf8(raw) {
        return s.to_string();
    }
    #[cfg(windows)]
    if let Some(s) = gbk_decode(raw) {
        return s;
    }
    String::from_utf8_lossy(raw).to_string()
}

#[cfg(windows)]
fn gbk_decode(raw: &[u8]) -> Option<String> {
    if raw.is_empty() {
        return Some(String::new());
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn MultiByteToWideChar(
            code_page: u32,
            dw_flags: u32,
            lp_multi_byte_str: *const u8,
            cb_multi_byte: i32,
            lp_wide_char_str: *mut u16,
            cch_wide_char: i32,
        ) -> i32;
    }
    const CP_GBK: u32 = 936;
    const MB_ERR_INVALID_CHARS: u32 = 0x0000_0008;
    let len = match i32::try_from(raw.len()) {
        Ok(v) => v,
        Err(_) => return None,
    };
    let needed = unsafe {
        MultiByteToWideChar(CP_GBK, MB_ERR_INVALID_CHARS, raw.as_ptr(), len, std::ptr::null_mut(), 0)
    };
    if needed <= 0 {
        return None;
    }
    let mut buf = vec![0u16; needed as usize];
    let written = unsafe {
        MultiByteToWideChar(CP_GBK, MB_ERR_INVALID_CHARS, raw.as_ptr(), len, buf.as_mut_ptr(), needed)
    };
    if written <= 0 {
        return None;
    }
    Some(String::from_utf16_lossy(&buf[..written as usize]))
}

fn truncate_with_spill(ws: &Workspace, out: &str) -> String {
    let total = out.chars().count();
    if total <= MAX_OUTPUT {
        return out.to_string();
    }
    let path = dump_truncated(&ws.root, out, "");
    let where_s = match path {
        Some(p) => format!("全文: {p}（用 read_file 读取）"),
        None => "全文落盘失败".to_string(),
    };
    let note = format!("[输出超 {MAX_OUTPUT} 字符——已保留末尾；{where_s}]");
    let tail: String = out.chars().skip(total - MAX_OUTPUT).collect();
    format!("{note}\n{tail}")
}

fn runtime_failure(rc: i32, text: &str) -> bool {
    if CONTAINER_FAIL_CODES.contains(&rc) {
        return true;
    }
    let low = text.to_lowercase();
    RUNTIME_FAIL_MARKERS.iter().any(|m| low.contains(m))
}

pub(crate) fn kill_tree(child: &mut Child) {
    #[cfg(windows)]
    {
        let root = std::env::var("SystemRoot").unwrap_or_else(|_| "C:\\Windows".to_string());
        let taskkill = Path::new(&root).join("System32").join("taskkill.exe");
        let _ = Command::new(taskkill)
            .args(["/F", "/T", "/PID", &child.id().to_string()])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
    let _ = child.kill();
}

fn attach_outside_write_note(ws: &Workspace, command: &str, res: &mut ToolResult) {
    let hits = detect_outside_writes(command, &ws.root);
    if hits.is_empty() {
        return;
    }
    let detail = hits
        .iter()
        .take(5)
        .cloned()
        .collect::<Vec<_>>()
        .join("；");
    let note = format!("[warn] 检测到工作区外写入目标（审计，不阻断）：{detail}");
    res.content = if res.content.is_empty() {
        note
    } else {
        format!("{note}\n{}", res.content)
    };
}

fn run_inner(
    ws: &Workspace,
    cmd_line: &str,
    container: bool,
    timeout: Option<f64>,
    cfg: &BashConfig,
    tool_name: &str,
) -> ToolResult {
    let prefix = if container { "container: " } else { "" };
    let eff_timeout = effective_timeout(cfg.timeout, timeout);
    let shell = match resolve_shell(&cfg.shell_path) {
        Ok(s) => s,
        Err(e) => return ToolResult::error(tool_name, format!("{prefix}{e}")),
    };
    let use_shell_cmd = container || shell.path.is_empty();
    let mut line = cmd_line.to_string();
    if !container && shell.kind == "powershell" {
        line = format!("{PS_UTF8_PREAMBLE}{line}");
    }
    let mut cmd = if use_shell_cmd {
        if cfg!(windows) {
            let comspec = std::env::var("COMSPEC").unwrap_or_else(|_| "cmd.exe".to_string());
            let mut c = Command::new(comspec);
            c.args(["/d", "/s", "/c"]).arg(&line);
            c
        } else {
            let mut c = Command::new("/bin/sh");
            c.args(["-c"]).arg(&line);
            c
        }
    } else {
        let mut c = Command::new(&shell.path);
        c.args(&shell.args).arg(&line);
        c
    };
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .current_dir(&ws.root);
    if cfg.sandbox_enabled {
        cmd.env_clear();
        for (k, v) in clean_env() {
            cmd.env(k, v);
        }
    }
    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => return ToolResult::error(tool_name, format!("{prefix}{e}")),
    };
    let mut out_pipe = match child.stdout.take() {
        Some(p) => p,
        None => return ToolResult::error(tool_name, format!("{prefix}stdout pipe")),
    };
    let mut err_pipe = match child.stderr.take() {
        Some(p) => p,
        None => return ToolResult::error(tool_name, format!("{prefix}stderr pipe")),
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
    let deadline = Instant::now() + Duration::from_secs_f64(eff_timeout.max(0.0));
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
                return ToolResult::error(tool_name, format!("{prefix}{e}"));
            }
        }
    }
    let out_bytes = t_out.join().unwrap_or_default();
    let err_bytes = t_err.join().unwrap_or_default();
    if timed_out {
        return ToolResult::error(
            tool_name,
            format!("{prefix}timeout: command and descendants killed"),
        );
    }
    let rc = status.and_then(|s| s.code()).unwrap_or(-1);
    let stdout = decode_output(&out_bytes);
    let stderr = decode_output(&err_bytes);
    if container && runtime_failure(rc, &format!("{stderr}\n{stdout}")) {
        let raw = if !stderr.is_empty() {
            stderr.as_str()
        } else if !stdout.is_empty() {
            stdout.as_str()
        } else {
            ""
        };
        let trimmed = raw.trim();
        let detail: String = trimmed.chars().take(500).collect();
        let detail = if detail.is_empty() {
            "(no output)".to_string()
        } else {
            detail
        };
        return ToolResult::error(
            tool_name,
            format!("container: 容器运行时失败（exit {rc}）: {detail}"),
        );
    }
    let out = if !stderr.is_empty() && rc != 0 {
        format!("{stdout}\n[stderr] {stderr}")
    } else {
        stdout
    };
    let content = if !out.is_empty() {
        truncate_with_spill(ws, &out)
    } else {
        format!("(exit {rc})")
    };
    ToolResult::ok(tool_name, content)
}

pub fn run_bash(
    ws: &Workspace,
    command: &str,
    timeout: Option<f64>,
    cfg: &BashConfig,
) -> ToolResult {
    if cfg.sandbox_mode == "container" {
        let workdir = ws.root.to_string_lossy().to_string();
        let cmd_line = match render_container_command(&cfg.container_template, &workdir, command) {
            Ok(c) => c,
            Err(e) => {
                return ToolResult::error("bash", format!("container: 模板渲染失败: {e}"))
            }
        };
        return run_inner(ws, &cmd_line, true, timeout, cfg, "bash");
    }
    let mut res = run_inner(ws, command, false, timeout, cfg, "bash");
    attach_outside_write_note(ws, command, &mut res);
    res
}

#[cfg(test)]
mod tests {
    use super::*;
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
        base.push(format!("wuxing-bash-{tag}-{}-{nanos}-{seq}", std::process::id()));
        let ws_dir = base.join("ws");
        std::fs::create_dir_all(&ws_dir).unwrap();
        let ws = Workspace::new(&ws_dir).unwrap();
        TmpWs { base, ws }
    }

    fn cfg() -> BashConfig {
        BashConfig {
            timeout: 30.0,
            ..BashConfig::default()
        }
    }

    #[test]
    fn echo_ok() {
        let t = mk("echo");
        let r = run_bash(&t.ws, "echo hello-wuxing", None, &cfg());
        assert_eq!(r.status, "ok", "{}", r.error);
        assert_eq!(r.content, "hello-wuxing\n");
        assert_eq!(r.tool_name, "bash");
    }

    #[test]
    fn nonzero_and_stderr_shape() {
        let t = mk("rc");
        let r = run_bash(&t.ws, "exit 3", None, &cfg());
        assert_eq!(r.status, "ok");
        assert_eq!(r.content, "(exit 3)");
        let r = run_bash(&t.ws, "echo oops 1>&2; exit 2", None, &cfg());
        assert_eq!(r.content, "\n[stderr] oops\n");
    }

    #[test]
    fn timeout_kills_and_reports() {
        let t = mk("timeout");
        let r = run_bash(
            &t.ws,
            "python -c \"import time; time.sleep(5)\"",
            Some(1.0),
            &cfg(),
        );
        assert_eq!(r.status, "error");
        assert_eq!(r.error, "timeout: command and descendants killed");
    }

    #[test]
    fn truncation_spills_to_workspace() {
        let t = mk("trunc");
        let r = run_bash(&t.ws, "python -c \"print('x'*25000)\"", None, &cfg());
        assert_eq!(r.status, "ok", "{}", r.error);
        assert!(r.content.starts_with(
            "[输出超 20000 字符——已保留末尾；全文: .wuxing/truncated/000001-unit.txt（用 read_file 读取）]\n"
        ));
        assert!(t.ws.root.join(".wuxing/truncated/000001-unit.txt").is_file());
    }

    #[test]
    fn outside_write_note_prefixed() {
        let t = mk("outside");
        let r = run_bash(&t.ws, "echo hi > ../escape.txt", None, &cfg());
        assert_eq!(
            r.content,
            "[warn] 检测到工作区外写入目标（审计，不阻断）：重定向 → ../escape.txt\n(exit 0)"
        );
        assert!(t.base.join("escape.txt").is_file());
    }

    #[test]
    fn container_runtime_failure_is_visible() {
        let t = mk("container");
        let mut c = cfg();
        c.sandbox_mode = "container".into();
        c.container_template = "nosuchruntime_xyz {workdir} {cmd_b64}".into();
        let r = run_bash(&t.ws, "echo hi", None, &c);
        assert_eq!(r.status, "error", "content={:?} error={:?}", r.content, r.error);
        assert!(
            r.error.starts_with("container: 容器运行时失败（exit "),
            "{}",
            r.error
        );
        assert!(
            r.error.contains("不是内部或外部命令")
                || r
                    .error
                    .contains("is not recognized as an internal or external command"),
            "{}",
            r.error
        );
    }

    #[test]
    fn decode_output_gbk_fallback() {
        assert_eq!(decode_output("中文".as_bytes()), "中文");
        assert_eq!(decode_output(&[0xD6, 0xD0, 0xCE, 0xC4]), "中文");
        assert_eq!(decode_output(&[0xFF, 0xFF]), "\u{FFFD}\u{FFFD}");
    }
}
