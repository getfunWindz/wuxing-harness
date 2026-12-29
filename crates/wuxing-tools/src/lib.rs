//! WUXING Rust 工具层（Phase 1 切片 1）——read_file / write_file / glob。
//!
//! 行为镜像 Python 工具（`wuxing/tools/fs_tools.py`、`wuxing/tools/search_tools.py`
//! 的纯扫描兜底路径）——差分对照见 `scripts/tools_parity.py`。
pub mod ask_user;
pub mod bash;
pub mod run_tests;
pub mod code_mode;
pub mod danger_guard;
pub mod html_entities;
pub mod mcp_client;
pub mod mcp_policy;
pub mod mcp_pool;
pub mod outside_write;
pub mod permissions;
pub mod regexlite;
pub mod sandbox;
pub mod session_search;
pub mod shells;
pub mod skill_tool;
pub mod skills;
pub mod tools;
pub mod truncate;
pub mod web_fetch;
pub mod web_policy;
pub mod workspace;
