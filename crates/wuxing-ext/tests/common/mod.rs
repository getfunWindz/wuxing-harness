//! 宿主集成测试公共辅助（临时目录 / fixture 读取 / 扩展包写入）。
#![allow(dead_code)]

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

/// 自动清理的临时目录。
pub struct TempDir {
    pub path: PathBuf,
}

impl TempDir {
    pub fn new(tag: &str) -> Self {
        static COUNTER: AtomicU64 = AtomicU64::new(0);
        let n = COUNTER.fetch_add(1, Ordering::SeqCst);
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let path = std::env::temp_dir().join(format!(
            "wuxing-ext-test-{}-{}-{}-{}",
            std::process::id(),
            tag,
            n,
            nanos
        ));
        std::fs::create_dir_all(&path).expect("创建临时目录失败");
        Self { path }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.path);
    }
}

/// 读取预构建的 fixture 组件（缺失 → 提示运行构建脚本）。
pub fn fixture_wasm(name: &str) -> Vec<u8> {
    let p = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests")
        .join("fixtures")
        .join("wasm")
        .join(format!("{name}.wasm"));
    std::fs::read(&p).unwrap_or_else(|e| {
        panic!(
            "读取 fixture {} 失败：{e}（先运行 python -m scripts.build_ext_fixtures）",
            p.display()
        )
    })
}

/// 写扩展包 `<root>/<dir_name>/extension.toml` + `extension.wasm`，返回包目录。
pub fn write_package(root: &Path, dir_name: &str, manifest: &str, wasm: &[u8]) -> PathBuf {
    let dir = root.join(dir_name);
    std::fs::create_dir_all(&dir).expect("创建扩展包目录失败");
    std::fs::write(dir.join("extension.toml"), manifest).expect("写 extension.toml 失败");
    std::fs::write(dir.join("extension.wasm"), wasm).expect("写 extension.wasm 失败");
    dir
}

/// 一个临时工作区 + 空的用户扩展目录。
pub fn setup_ws(tag: &str) -> (TempDir, PathBuf, PathBuf) {
    let tmp = TempDir::new(tag);
    let ws = tmp.path().join("ws");
    let user = tmp.path().join("user-ext");
    std::fs::create_dir_all(ws.join(".wuxing").join("extensions")).unwrap();
    std::fs::create_dir_all(&user).unwrap();
    (tmp, ws, user)
}

/// 工作区项目级扩展目录（`<ws>/.wuxing/extensions`）。
pub fn project_ext_dir(ws: &Path) -> PathBuf {
    ws.join(".wuxing").join("extensions")
}

/// 对照 Python `wuxing-demo-extension` 的 WASM manifest（声明 fs.read 根 `data`）。
pub const DEMO_MANIFEST: &str = r#"
name = "wuxing-demo"
version = "0.1.0"
api_version = "wuxing:extension@1"
description = "WASM 扩展示例（对照 Python wuxing-demo-extension）"

[capabilities]
fs_read_roots = ["data"]
"#;

/// 不带任何能力的 demo manifest（用于静态对拍拒绝）。
pub const DEMO_NO_CAP_MANIFEST: &str = r#"
name = "wuxing-demo"
version = "0.1.0"
api_version = "wuxing:extension@1"
"#;

pub const POLICY_MANIFEST: &str = r#"
name = "policy"
version = "0.1.0"
api_version = "wuxing:extension@1"
description = "tool-call 干预策略扩展"
"#;

pub const HANG_MANIFEST: &str = r#"
name = "hang"
version = "0.1.0"
api_version = "wuxing:extension@1"
description = "死循环超时 fixture"
"#;

pub const BADREGISTER_MANIFEST: &str = r#"
name = "badregister"
version = "0.1.0"
api_version = "wuxing:extension@1"
"#;

pub const BADVERSION_MANIFEST: &str = r#"
name = "badversion"
version = "0.1.0"
api_version = "wuxing:extension@1"
"#;

pub const ENV_MANIFEST: &str = r#"
name = "envguest"
version = "0.1.0"
api_version = "wuxing:extension@1"
description = "env.read fixture"

[capabilities]
env_read = ["WUXING_EXT_TEST_VAR"]
"#;
