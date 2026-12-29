//! WUXING 扩展契约（B4：WASM 组件 / wasmtime + Component Model/WIT）。
//!
//! Phase 1 末定稿的契约面（B4 ADR §5/§6）：
//! - `wit/wuxing-extension.wit`：WIT world 与接口（host 能力接口按能力拆分；guest 导出面）；
//! - `manifest.schema.json`：`extension.toml` 解析后 JSON 形态的 JSON Schema；
//! - `manifest` 模块：manifest TOML 子集解析/校验 + 能力↔组件 import 静态对拍。
//!
//! 不变量：无 ambient authority；未声明能力不授予；`api_version` 不一致 fail-visible；
//! 机制语义由宿主强制（不信任 guest）。契约文档见
//! `docs/WUXING_扩展系统_WIT契约_2026-12-26.md`。

pub mod command;
pub mod descriptor;
pub mod host;
pub mod manifest;
pub mod registry;
pub mod trace;
pub mod verdict;

pub use registry::{
    load_extensions, CommandRegistration, Extensions, HookRegistration, LoadOptions,
    LoadedRecord, RegisteredSegment, ToolExecResult, ToolRegistration,
};

/// manifest `api_version` 必须等于本值（major 1 兼容线）。
pub const API_VERSION: &str = "wuxing:extension@1";

/// WIT package 标识（Component Model 导入 id 前缀；`@1.0.0` 为 semver 形态）。
pub const WIT_PACKAGE: &str = "wuxing:extension@1.0.0";

/// 常开宿主接口（不属能力门；无环境权限）。
pub const HOST_INTERFACES_ALWAYS: [&str; 2] = [
    "wuxing:extension/log@1.0.0",
    "wuxing:extension/clock@1.0.0",
];

/// 能力 ↔ 宿主导入接口（组件 import 对拍表）。
pub const CAP_IMPORTS: [(&str, &str); 5] = [
    ("fs.read", "wuxing:extension/fs-read@1.0.0"),
    ("fs.write", "wuxing:extension/fs-write@1.0.0"),
    ("net.http", "wuxing:extension/http@1.0.0"),
    ("exec", "wuxing:extension/exec@1.0.0"),
    ("env.read", "wuxing:extension/env-read@1.0.0"),
];
