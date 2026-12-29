//! 跨平台 shell 解析（镜像 Python `wuxing/shells.py` · O1/O4）。
//! Windows：git-bash 默认；关键字（git-bash/wsl/powershell/pwsh/cmd/zsh/bash/sh）或绝对路径。
use std::path::Path;

#[derive(Clone, Debug, PartialEq)]
pub struct ShellSpec {
    pub path: String,
    pub args: Vec<String>,
    pub kind: String,
}

impl ShellSpec {
    pub fn command_argv(&self, command: &str) -> Vec<String> {
        let mut v = vec![self.path.clone()];
        v.extend(self.args.iter().cloned());
        v.push(command.to_string());
        v
    }
}

pub fn args_for(kind: &str) -> Vec<String> {
    let v: &[&str] = match kind {
        "powershell" => &[
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
        ],
        "cmd" => &["/d", "/s", "/c"],
        "wsl" => &["-e", "bash", "-c"],
        _ => &["-c"],
    };
    v.iter().map(|s| s.to_string()).collect()
}

pub fn kind_for(path: &str) -> String {
    let norm = path.replace('\\', "/");
    let name = norm.rsplit('/').next().unwrap_or("").to_lowercase();
    let kind = match name.as_str() {
        "powershell" | "powershell.exe" | "pwsh" | "pwsh.exe" => "powershell",
        "wsl" | "wsl.exe" => "wsl",
        n if n.starts_with("cmd") => "cmd",
        n if n.contains("bash") => "bash",
        "zsh" | "zsh.exe" => "zsh",
        "sh" | "sh.exe" | "dash" | "dash.exe" => "posix",
        _ => "custom",
    };
    kind.to_string()
}

pub fn is_wsl_bash(path: &str) -> bool {
    let norm = path.replace('/', "\\").to_lowercase();
    [
        "\\system32\\bash.exe",
        "\\sysnative\\bash.exe",
        "\\windowsapps\\bash.exe",
    ]
    .iter()
    .any(|s| norm.ends_with(s))
}

fn env_get_ci(key: &str) -> Option<String> {
    for (k, v) in std::env::vars() {
        if k.to_lowercase() == key.to_lowercase() && !v.is_empty() {
            return Some(v);
        }
    }
    None
}

fn system_root() -> String {
    env_get_ci("SystemRoot").unwrap_or_else(|| "C:\\Windows".to_string())
}

pub(crate) fn which(name: &str) -> Option<String> {
    let path_var = env_get_ci("PATH")?;
    let sep = if cfg!(windows) { ';' } else { ':' };
    let pathext: Vec<String> = if cfg!(windows) {
        env_get_ci("PATHEXT")
            .unwrap_or_else(|| ".COM;.EXE;.BAT;.CMD".to_string())
            .split(';')
            .filter(|s| !s.is_empty())
            .map(|s| s.to_string())
            .collect()
    } else {
        Vec::new()
    };
    let names: Vec<String> = if cfg!(windows) {
        let low = name.to_lowercase();
        if pathext.iter().any(|e| low.ends_with(&e.to_lowercase())) {
            vec![name.to_string()]
        } else {
            pathext.iter().map(|e| format!("{name}{e}")).collect()
        }
    } else {
        vec![name.to_string()]
    };
    for dir in path_var.split(sep) {
        let d = dir.trim().trim_matches('"');
        if d.is_empty() {
            continue;
        }
        for nm in &names {
            let cand = Path::new(d).join(nm);
            if cand.is_file() {
                return Some(cand.to_string_lossy().to_string());
            }
        }
    }
    None
}

fn git_bash_candidates() -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for key in ["ProgramFiles", "ProgramFiles(x86)"] {
        if let Some(base) = env_get_ci(key) {
            let base = base.trim_end_matches(['\\', '/']).to_string();
            if !base.is_empty() {
                out.push(format!("{base}\\Git\\bin\\bash.exe"));
                out.push(format!("{base}\\Git\\usr\\bin\\bash.exe"));
            }
        }
    }
    if let Some(git) = which("git") {
        let norm = git.replace('/', "\\");
        let mut it = norm.rsplitn(3, '\\');
        let _ = it.next();
        let _ = it.next();
        let root = it.next().map(|s| s.to_string()).unwrap_or_else(|| norm.clone());
        out.push(format!("{root}\\bin\\bash.exe"));
        out.push(format!("{root}\\usr\\bin\\bash.exe"));
    }
    out
}

fn spec(path: &str, kind: &str) -> ShellSpec {
    ShellSpec {
        path: path.to_string(),
        args: args_for(kind),
        kind: kind.to_string(),
    }
}

fn resolve_keyword(key: &str) -> Result<ShellSpec, String> {
    match key {
        "git-bash" => {
            for cand in git_bash_candidates() {
                if Path::new(&cand).is_file() {
                    return Ok(spec(&cand, "bash"));
                }
            }
            if let Some(found) = which("bash") {
                if !is_wsl_bash(&found) {
                    return Ok(spec(&found, "bash"));
                }
            }
            Err("git-bash 未找到（ProgramFiles/PATH 均无 bash）".to_string())
        }
        "wsl" => {
            let mut cands = vec![Path::new(&system_root())
                .join("System32")
                .join("wsl.exe")
                .to_string_lossy()
                .to_string()];
            for name in ["wsl", "wsl.exe"] {
                if let Some(c) = which(name) {
                    cands.push(c);
                }
            }
            for c in cands {
                if Path::new(&c).is_file() {
                    return Ok(spec(&c, "wsl"));
                }
            }
            Err("wsl 未找到（wsl.exe 不存在）".to_string())
        }
        "powershell" | "pwsh" => {
            for name in ["pwsh", "pwsh.exe", "powershell", "powershell.exe"] {
                if let Some(c) = which(name) {
                    return Ok(spec(&c, "powershell"));
                }
            }
            let ps51 = Path::new(&system_root())
                .join("System32")
                .join("WindowsPowerShell")
                .join("v1.0")
                .join("powershell.exe");
            if ps51.is_file() {
                return Ok(spec(&ps51.to_string_lossy(), "powershell"));
            }
            Err("powershell 未找到（pwsh/powershell 均无）".to_string())
        }
        "cmd" => {
            let mut cands: Vec<String> = Vec::new();
            if let Some(comspec) = env_get_ci("COMSPEC") {
                cands.push(comspec);
            }
            cands.push(
                Path::new(&system_root())
                    .join("System32")
                    .join("cmd.exe")
                    .to_string_lossy()
                    .to_string(),
            );
            for name in ["cmd", "cmd.exe"] {
                if let Some(c) = which(name) {
                    cands.push(c);
                }
            }
            for c in cands {
                if Path::new(&c).is_file() {
                    return Ok(spec(&c, "cmd"));
                }
            }
            Err("cmd 未找到".to_string())
        }
        "zsh" | "bash" | "sh" => {
            let kind = match key {
                "zsh" => "zsh",
                "bash" => "bash",
                _ => "posix",
            };
            let pp = format!("/bin/{key}");
            if Path::new(&pp).is_file() {
                return Ok(spec(&pp, kind));
            }
            if let Some(found) = which(key) {
                return Ok(spec(&found, kind));
            }
            Err(format!("{key} 未找到"))
        }
        _ => Err(format!("未知 shell 关键字: {key}")),
    }
}

fn auto_windows() -> Result<ShellSpec, String> {
    for cand in git_bash_candidates() {
        if Path::new(&cand).is_file() {
            return Ok(spec(&cand, "bash"));
        }
    }
    if let Some(found) = which("bash") {
        if !is_wsl_bash(&found) {
            return Ok(spec(&found, "bash"));
        }
    }
    // 回退档：path 为空、默认 args（-c）——与 Python ShellSpec 默认值一致
    Ok(ShellSpec {
        path: String::new(),
        args: vec!["-c".to_string()],
        kind: "cmd".to_string(),
    })
}

fn auto_darwin() -> Result<ShellSpec, String> {
    if Path::new("/bin/zsh").is_file() {
        return Ok(spec("/bin/zsh", "zsh"));
    }
    if let Some(found) = which("zsh") {
        return Ok(spec(&found, "zsh"));
    }
    if Path::new("/bin/bash").is_file() {
        return Ok(spec("/bin/bash", "bash"));
    }
    if let Some(found) = which("bash") {
        return Ok(spec(&found, "bash"));
    }
    Ok(spec("/bin/sh", "posix"))
}

fn auto_posix() -> Result<ShellSpec, String> {
    if Path::new("/bin/bash").is_file() {
        return Ok(spec("/bin/bash", "bash"));
    }
    if let Some(found) = which("bash") {
        return Ok(spec(&found, "bash"));
    }
    Ok(spec("/bin/sh", "posix"))
}

pub fn resolve_shell(choice: &str) -> Result<ShellSpec, String> {
    const KEYWORDS: [&str; 8] = ["git-bash", "wsl", "powershell", "pwsh", "cmd", "zsh", "bash", "sh"];
    if !choice.is_empty() {
        let key = choice.trim().to_lowercase();
        if KEYWORDS.contains(&key.as_str()) {
            return resolve_keyword(&key);
        }
        if !Path::new(choice).is_file() {
            return Err(format!("bash_shell_path 不存在: {choice}"));
        }
        let kind = kind_for(choice);
        return Ok(spec(choice, &kind));
    }
    match std::env::consts::OS {
        "windows" => auto_windows(),
        "macos" => auto_darwin(),
        _ => auto_posix(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn kind_and_args_mapping() {
        assert_eq!(kind_for("C:\\Program Files\\Git\\bin\\bash.exe"), "bash");
        assert_eq!(kind_for("C:\\WINDOWS\\system32\\cmd.exe"), "cmd");
        assert_eq!(kind_for("powershell.EXE"), "powershell");
        assert_eq!(kind_for("pwsh"), "powershell");
        assert_eq!(kind_for("/usr/bin/wsl"), "wsl");
        assert_eq!(kind_for("/bin/zsh"), "zsh");
        assert_eq!(kind_for("/bin/sh"), "posix");
        assert_eq!(kind_for("dash.exe"), "posix");
        assert_eq!(kind_for("mystery"), "custom");
        assert_eq!(args_for("powershell"), vec!["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command"]);
        assert_eq!(args_for("cmd"), vec!["/d", "/s", "/c"]);
        assert_eq!(args_for("wsl"), vec!["-e", "bash", "-c"]);
        assert_eq!(args_for("bash"), vec!["-c"]);
    }

    #[test]
    fn wsl_bash_detection() {
        assert!(is_wsl_bash("C:\\Windows\\System32\\bash.exe"));
        assert!(is_wsl_bash("C:/Windows/Sysnative/bash.exe"));
        assert!(is_wsl_bash("C:\\Users\\x\\WindowsApps\\bash.exe"));
        assert!(!is_wsl_bash("C:\\Program Files\\Git\\bin\\bash.exe"));
    }

    #[test]
    fn unknown_choice_errors_loud() {
        assert_eq!(
            resolve_shell("no-such-shell-xyz"),
            Err("bash_shell_path 不存在: no-such-shell-xyz".to_string())
        );
    }

    #[cfg(windows)]
    #[test]
    fn windows_auto_and_keywords() {
        let auto = resolve_shell("").unwrap();
        assert!(["bash", "cmd"].contains(&auto.kind.as_str()));
        if auto.kind == "bash" {
            assert!(auto.path.to_lowercase().contains("bash"));
            assert_eq!(auto.args, vec!["-c"]);
        }
        let cmd = resolve_shell("cmd").unwrap();
        assert_eq!(cmd.kind, "cmd");
        assert_eq!(cmd.args, vec!["/d", "/s", "/c"]);
        let ps = resolve_shell("powershell").unwrap();
        assert_eq!(ps.kind, "powershell");
    }
}
