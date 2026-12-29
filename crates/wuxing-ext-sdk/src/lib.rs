//! WUXING 扩展 guest SDK（B4：WASM 组件 / wasmtime + Component Model）。
//!
//! 提供契约（`docs/WUXING_扩展系统_WIT契约_2026-12-26.md` §5/§6）JSON 载荷的类型化
//! serde 辅助；**WIT 契约（`crates/wuxing-ext/wit/wuxing-extension.wit`）是唯一权威**，
//! 宿主不信任 guest 返回值，全部字段由宿主重新校验。
//!
//! guest crate 用法（`wasm32-unknown-unknown`，`crate-type = ["cdylib"]`）：
//!
//! ```ignore
//! mod bindings {
//!     wit_bindgen::generate!({ path: "../../../../wit", world: "extension" });
//! }
//!
//! struct Ext;
//! impl bindings::exports::wuxing::extension::guest::Guest for Ext {
//!     fn api_version() -> String { "wuxing:extension@1".to_string() }
//!     fn register() -> Result<String, String> {
//!         let d = wuxing_ext_sdk::payload::RegisterDescriptor {
//!             tools: vec![wuxing_ext_sdk::payload::ToolDesc::new("my-tool", "desc")],
//!             ..Default::default()
//!         };
//!         Ok(d.to_json())
//!     }
//!     fn dispatch(
//!         op: bindings::exports::wuxing::extension::guest::Op,
//!         payload: String,
//!     ) -> Result<String, String> {
//!         let _ = (op, payload);
//!         Ok("{}".to_string())
//!     }
//! }
//! bindings::export!(Ext with_types_in bindings);
//! ```
//!
//! 能力 world：`extension-fs-read` / `extension-fs-write` / `extension-http` /
//! `extension-exec` / `extension-env-read`（按需选 world；组件实际 import 必须与
//! `extension.toml` 的 `[capabilities]` 声明一致，否则宿主静态对拍拒绝）。

pub mod payload;
