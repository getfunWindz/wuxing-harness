//! 对照 fixture：api-version 不匹配（`wuxing:extension@2`）→ 宿主 fail-visible broken。
#[allow(warnings)]
mod bindings;

use bindings::exports::wuxing::extension::guest::{Guest, Op};

struct Ext;

impl Guest for Ext {
    fn api_version() -> String {
        "wuxing:extension@2".to_string()
    }

    fn register() -> Result<String, String> {
        Ok("{}".to_string())
    }

    fn dispatch(_op: Op, _payload: String) -> Result<String, String> {
        Ok("{}".to_string())
    }
}

bindings::export!(Ext with_types_in bindings);
