//! 对照 fixture：注册描述非法（空提示词段）→ 宿主事务 broken 零生效（good_tool 不应提交）。
#[allow(warnings)]
mod bindings;

use bindings::exports::wuxing::extension::guest::{Guest, Op};

struct Ext;

impl Guest for Ext {
    fn api_version() -> String {
        "wuxing:extension@1".to_string()
    }

    fn register() -> Result<String, String> {
        Ok(r#"{"tools":[{"name":"good_tool","description":"x"}],"prompt_segments":[{"text":"   "}]}"#
            .to_string())
    }

    fn dispatch(_op: Op, _payload: String) -> Result<String, String> {
        Ok("{}".to_string())
    }
}

bindings::export!(Ext with_types_in bindings);
