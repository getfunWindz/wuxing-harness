//! 对照 fixture：`dispatch` 死循环（epoch 超时：tool-call → deny；只读钩子/命令/工具 → 错误可见）。
#[allow(warnings)]
mod bindings;

use bindings::exports::wuxing::extension::guest::{Guest, Op};

struct Ext;

impl Guest for Ext {
    fn api_version() -> String {
        "wuxing:extension@1".to_string()
    }

    fn register() -> Result<String, String> {
        Ok(concat!(
            r#"{"tools":[{"name":"hang_tool","description":"死循环工具","permission":{"read":true}}],"#,
            r#""hooks":[{"event":"ToolCallRequested"},{"event":"TaskDone"},{"event":"UserPromptSubmit"}],"#,
            r#""commands":[{"name":"hang-cmd","description":"死循环命令"}]}"#
        )
        .to_string())
    }

    fn dispatch(_op: Op, _payload: String) -> Result<String, String> {
        loop {
            std::hint::spin_loop();
        }
    }
}

bindings::export!(Ext with_types_in bindings);
