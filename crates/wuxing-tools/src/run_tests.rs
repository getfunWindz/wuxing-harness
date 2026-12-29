//! run_tests 工具（镜像 Python `wuxing/tools/run_tests_tool.py`）：
//! 白名单单命令（python -m pytest/unittest），复用 bash 沙箱路径，输出合并 stderr。
use std::sync::OnceLock;

use crate::bash::{run_bash, BashConfig};
use crate::regexlite::Regex;
use crate::tools::ToolResult;
use crate::workspace::Workspace;

const RUN_TESTS_PATTERN: &str =
    "^(?:python3?|py) +-m +(?:pytest|unittest)(?: +[^\\n;&|<>`$]*)?$";

fn pattern() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::compile(RUN_TESTS_PATTERN, false).expect("run_tests pattern"))
}

pub fn run_tests(
    ws: &Workspace,
    command: &str,
    timeout: Option<f64>,
    cfg: &BashConfig,
) -> ToolResult {
    let cmd = command.trim();
    if cmd.is_empty() {
        return ToolResult::error("run_tests", "param: command 不能为空");
    }
    if !pattern().is_match(cmd) {
        return ToolResult::error(
            "run_tests",
            "run_tests 仅允许单命令：`python -m pytest …` 或 `python -m unittest …`（禁 shell 元字符/拼接/管道/重定向）",
        );
    }
    let res = run_bash(ws, &format!("{cmd} 2>&1"), timeout, cfg);
    ToolResult {
        status: res.status,
        content: res.content,
        error: res.error,
        tool_name: "run_tests".to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    static SEQ: AtomicUsize = AtomicUsize::new(0);

    fn mk_ws(tag: &str) -> std::path::PathBuf {
        let seq = SEQ.fetch_add(1, Ordering::SeqCst);
        let mut base = std::env::temp_dir();
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        base.push(format!("wuxing-runtests-{tag}-{}-{nanos}-{seq}", std::process::id()));
        let ws_dir = base.join("ws");
        std::fs::create_dir_all(&ws_dir).unwrap();
        ws_dir
    }

    fn cfg() -> BashConfig {
        BashConfig {
            timeout: 60.0,
            ..BashConfig::default()
        }
    }

    #[test]
    fn whitelist_rejects_non_test_commands() {
        let dir = mk_ws("reject");
        let ws = Workspace::new(&dir).unwrap();
        for bad in [
            "rm -rf /",
            "python -c 'print(1)'",
            "python -m pytest && echo done",
            "python -m pytest | tee out.txt",
            "python -m pytest > out.txt",
            "curl http://127.0.0.1:1",
        ] {
            let r = run_tests(&ws, bad, None, &cfg());
            assert_eq!(r.status, "error", "{bad}");
            assert!(
                r.error.contains("run_tests 仅允许单命令"),
                "bad={bad} err={}",
                r.error
            );
            assert_eq!(r.tool_name, "run_tests");
        }
        let r = run_tests(&ws, "   ", None, &cfg());
        assert_eq!(r.error, "param: command 不能为空");
    }

    #[test]
    fn passes_unittest() {
        let dir = mk_ws("pass");
        std::fs::write(
            dir.join("test_sample.py"),
            "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n",
        )
        .unwrap();
        let ws = Workspace::new(&dir).unwrap();
        let r = run_tests(
            &ws,
            "python -m unittest discover -s . -p test_*.py",
            None,
            &cfg(),
        );
        assert_eq!(r.status, "ok", "{}", r.error);
        assert!(r.content.contains("OK"), "{}", r.content);
        assert_eq!(r.tool_name, "run_tests");
    }
}
