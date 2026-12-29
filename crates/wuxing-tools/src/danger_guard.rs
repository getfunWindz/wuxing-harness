//! 危险命令拦截（镜像 Python `wuxing/danger_guard.py`）。
//! 保守策略：危险即拦截；full-access 仅放宽路径类（相对逃逸删除）约束。
use std::sync::OnceLock;

use crate::regexlite::Regex;

const DANGER_PATTERNS: [(&str, &str); 10] = [
    (
        r"\brm\b[^\n]*?\s(?:/(?:[^\s]*)|[A-Za-z]:(?:[\\/][^\s]*)?|~(?:[\\/]?[^\s]*))",
        "根/盘符/家目录删除",
    ),
    (r"\bsudo\b", "提权命令"),
    (r"\b(?:del|erase)\b[^\n]*(?:/[sq]\b)", "Windows 静默/递归删除"),
    (r"\b(?:rmdir|rd)\b[^\n]*(?:/s\b)", "Windows 递归目录删除"),
    (
        r"\bRemove-Item\b[^\n]*-(?:recurse|force|r|f)\b",
        "PowerShell 递归/强制删除",
    ),
    (r"\bformat\b\s+[A-Za-z]:", "磁盘格式化"),
    (r"\bshutdown\b\s+(?:/[a-z]\b|-\w)", "关机/重启（带参数）"),
    (r"\breg\s+delete\b", "注册表删除"),
    (r"\bmkfs\b", "格式化文件系统"),
    (r"\bdd\b[^\n]*\bof=/dev/", "dd 覆写设备"),
];

const DELETE_CMD_PATTERN: &str = r"\b(?:rm|del|erase|rd|rmdir|Remove-Item)\b";
const TRAVERSAL_SEG_PATTERN: &str = r#"(?:^|[\s"'=:\\/])\.\.(?:[\\/]|[\s"']|$)"#;

static PATTERNS: OnceLock<Vec<(Regex, &'static str)>> = OnceLock::new();
static DELETE_CMD: OnceLock<Regex> = OnceLock::new();
static TRAVERSAL_SEG: OnceLock<Regex> = OnceLock::new();

fn patterns() -> &'static Vec<(Regex, &'static str)> {
    PATTERNS.get_or_init(|| {
        DANGER_PATTERNS
            .iter()
            .map(|(p, r)| (Regex::compile(p, true).expect("danger pattern"), *r))
            .collect()
    })
}

pub fn check_command(command: &str, profile: &str) -> Option<String> {
    let cmd = command;
    for (re, reason) in patterns() {
        if re.is_match(cmd) {
            return Some((*reason).to_string());
        }
    }
    if profile != "full-access" {
        let del = DELETE_CMD.get_or_init(|| {
            Regex::compile(DELETE_CMD_PATTERN, true).expect("delete cmd pattern")
        });
        let trav = TRAVERSAL_SEG.get_or_init(|| {
            Regex::compile(TRAVERSAL_SEG_PATTERN, false).expect("traversal pattern")
        });
        if del.is_match(cmd) && trav.is_match(cmd) {
            return Some("相对路径逃逸删除".to_string());
        }
    }
    None
}

pub fn guard_command(command: &str, profile: &str) -> bool {
    check_command(command, profile).is_none()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dangerous_patterns_blocked() {
        let cases = [
            ("rm -rf /", "根/盘符/家目录删除"),
            ("rm -rf C:/Windows", "根/盘符/家目录删除"),
            ("sudo apt install x", "提权命令"),
            ("format C: /q", "磁盘格式化"),
            ("shutdown /s /t 0", "关机/重启（带参数）"),
            ("shutdown -h now", "关机/重启（带参数）"),
            ("reg delete HKLM\\Software\\Foo /f", "注册表删除"),
            ("mkfs.ext4 /dev/sda1", "格式化文件系统"),
            ("dd if=/dev/zero of=/dev/sda bs=1M", "dd 覆写设备"),
            ("del /q C:\\Users", "Windows 静默/递归删除"),
            ("del /s /q x", "Windows 静默/递归删除"),
            ("rd /s /q x", "Windows 递归目录删除"),
            ("Remove-Item -Recurse -Force x", "PowerShell 递归/强制删除"),
            ("rm -rf ~", "根/盘符/家目录删除"),
            ("rm -rf ~/x", "根/盘符/家目录删除"),
            ("echo rm /x", "根/盘符/家目录删除"),
        ];
        for (cmd, reason) in cases {
            assert_eq!(
                check_command(cmd, "workspace-write").as_deref(),
                Some(reason),
                "cmd={cmd}"
            );
        }
    }

    #[test]
    fn allowed_commands() {
        let ok = [
            "rm tmp.txt",
            "rm -rf build/",
            "rm -rf src/old.py",
            "rm -rf dist/tmp.txt",
            "mkdir -p a/b",
            "echo hi",
            "echo shutdown later",
            "git commit -m 'fix reboot handling'",
            "python -m pip install black && black --check .",
            "del x",
            "echo a > b",
            "rm -rf ./build",
        ];
        for cmd in ok {
            assert_eq!(check_command(cmd, "workspace-write"), None, "cmd={cmd}");
        }
    }

    #[test]
    fn traversal_delete_and_full_access() {
        for cmd in ["rm -rf ..", "cd .. && rm x", "echo hi && rm ../x"] {
            assert_eq!(
                check_command(cmd, "workspace-write").as_deref(),
                Some("相对路径逃逸删除"),
                "cmd={cmd}"
            );
            assert_eq!(check_command(cmd, "full-access"), None, "cmd={cmd}");
        }
        assert_eq!(
            check_command("sudo ls", "full-access").as_deref(),
            Some("提权命令")
        );
        assert_eq!(
            check_command("rm -rf /", "full-access").as_deref(),
            Some("根/盘符/家目录删除")
        );
    }

    #[test]
    fn guard_command_bool() {
        assert!(!guard_command("rm -rf /", "workspace-write"));
        assert!(guard_command("echo hi", "workspace-write"));
    }
}
