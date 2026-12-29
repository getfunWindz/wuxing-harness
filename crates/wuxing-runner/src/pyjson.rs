//! Python `json.dumps(obj, ensure_ascii=False, sort_keys=True)` 兼容序列化。
//!
//! T1 的 `dag_hash` / `frozen_chunk.hash` 是 Python `hashlib.sha256(json.dumps(...))`
//! （默认分隔符 `", "` / `": "`、键排序、`ensure_ascii=False`）。要逐字节对齐哈希，
//! 必须复刻该输出格式（含字符串转义）。
use serde_json::{Number, Value};

/// 序列化为 Python `json.dumps(..., ensure_ascii=False, sort_keys=True)` 同形字符串。
pub fn dumps(value: &Value) -> String {
    let mut out = String::new();
    write_value(value, &mut out);
    out
}

fn write_value(v: &Value, out: &mut String) {
    match v {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => out.push_str(&format_number(n)),
        Value::String(s) => write_string(s, out),
        Value::Array(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                write_value(item, out);
            }
            out.push(']');
        }
        Value::Object(map) => {
            out.push('{');
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort();
            for (i, k) in keys.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                write_string(k, out);
                out.push_str(": ");
                write_value(&map[*k], out);
            }
            out.push('}');
        }
    }
}

fn format_number(n: &Number) -> String {
    if let Some(i) = n.as_i64() {
        return i.to_string();
    }
    if let Some(u) = n.as_u64() {
        return u.to_string();
    }
    match n.as_f64() {
        Some(f) => {
            if f.is_finite() {
                let mut s = format!("{f}");
                if !s.contains('.') && !s.contains('e') && !s.contains('E') {
                    s.push_str(".0");
                }
                s
            } else {
                "null".to_string()
            }
        }
        None => "null".to_string(),
    }
}

/// Python `json.dumps(ensure_ascii=False)` 字符串转义子集。
fn write_string(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn dumps_sorted_keys_and_python_spacing() {
        let v = json!({"b": "中\n\"x\"\\/<>", "a": true, "c": null, "d": [1, 2.5, false]});
        assert_eq!(
            dumps(&v),
            r#"{"a": true, "b": "中\n\"x\"\\/<>", "c": null, "d": [1, 2.5, false]}"#
        );
    }

    #[test]
    fn dumps_control_chars_like_python() {
        let v = json!({"s": "\u{0001}\u{0008}\u{000c}"});
        assert_eq!(dumps(&v), r#"{"s": "\u0001\b\f"}"#);
    }
}
