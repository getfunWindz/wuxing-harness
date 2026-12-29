//! ask_user 工具（镜像 Python `wuxing/tools/ask_tool.py`）：
//! 1-3 题、title ≤200、2-4 选项、multi 布尔；返回 status="needs_answer" 挂起标记。
use crate::tools::ToolResult;

pub const MAX_QUESTIONS: usize = 3;
pub const MIN_OPTIONS: usize = 2;
pub const MAX_OPTIONS: usize = 4;
pub const MAX_TITLE_CHARS: usize = 200;

pub fn validate_questions(questions: &serde_json::Value) -> String {
    let arr = match questions.as_array() {
        Some(a) => a,
        None => return "param: questions 必须为数组".to_string(),
    };
    if arr.is_empty() || arr.len() > MAX_QUESTIONS {
        return format!(
            "questions 数量非法（{}）——须 1-{MAX_QUESTIONS} 题",
            arr.len()
        );
    }
    for (i, q) in arr.iter().enumerate() {
        let obj = match q.as_object() {
            Some(o) => o,
            None => return format!("questions[{i}] 必须为对象"),
        };
        let title = match obj.get("title") {
            Some(serde_json::Value::String(s)) if !s.trim().is_empty() => s,
            _ => return format!("questions[{i}].title 不能为空"),
        };
        let tlen = title.chars().count();
        if tlen > MAX_TITLE_CHARS {
            return format!(
                "questions[{i}].title 超长（{tlen} > {MAX_TITLE_CHARS} 字符）"
            );
        }
        let opts = match obj.get("options").and_then(|v| v.as_array()) {
            Some(a) => a,
            None => return format!("questions[{i}].options 必须为数组"),
        };
        if opts.len() < MIN_OPTIONS || opts.len() > MAX_OPTIONS {
            return format!(
                "questions[{i}].options 数量非法（{}）——须 {MIN_OPTIONS}-{MAX_OPTIONS} 项",
                opts.len()
            );
        }
        for (j, o) in opts.iter().enumerate() {
            let ok = matches!(o, serde_json::Value::String(s) if !s.trim().is_empty());
            if !ok {
                return format!("questions[{i}].options[{j}] 不能为空");
            }
        }
        if let Some(m) = obj.get("multi") {
            if !m.is_boolean() {
                return format!("questions[{i}].multi 须为布尔");
            }
        }
    }
    String::new()
}

pub fn ask_user(questions: &serde_json::Value) -> ToolResult {
    let err = validate_questions(questions);
    if !err.is_empty() {
        return ToolResult::error("ask_user", err);
    }
    let arr = questions.as_array().unwrap();
    let mut parts: Vec<String> = Vec::new();
    for (i, q) in arr.iter().enumerate() {
        let obj = q.as_object().unwrap();
        let title = obj
            .get("title")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_string();
        let options: Vec<String> = obj
            .get("options")
            .and_then(|v| v.as_array())
            .map(|a| {
                a.iter()
                    .filter_map(|o| o.as_str())
                    .map(|s| s.trim().to_string())
                    .collect()
            })
            .unwrap_or_default();
        parts.push(format!(
            "问题{}：{}（选项：{}）",
            i + 1,
            title,
            options.join(" / ")
        ));
    }
    ToolResult {
        status: "needs_answer".to_string(),
        content: parts.join("；"),
        error: String::new(),
        tool_name: "ask_user".to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn q(title: &str, options: &[&str], multi: Option<bool>) -> serde_json::Value {
        let mut o = serde_json::Map::new();
        o.insert("title".into(), json!(title));
        o.insert("options".into(), json!(options));
        if let Some(m) = multi {
            o.insert("multi".into(), json!(m));
        }
        serde_json::Value::Object(o)
    }

    #[test]
    fn valid_questions_needs_answer() {
        let r = ask_user(&json!([
            q("范围？", &["A", "B"], Some(false)),
            q("第二题", &["X", "Y"], None)
        ]));
        assert_eq!(r.status, "needs_answer");
        assert_eq!(r.error, "");
        assert_eq!(r.tool_name, "ask_user");
        assert_eq!(r.content, "问题1：范围？（选项：A / B）；问题2：第二题（选项：X / Y）");
    }

    #[test]
    fn validation_matrix() {
        let cases: Vec<(serde_json::Value, &str)> = vec![
            (json!("x"), "param: questions 必须为数组"),
            (json!([]), "questions 数量非法（0）——须 1-3 题"),
            (
                json!([q("a", &["A", "B"], None), q("b", &["A", "B"], None),
                       q("c", &["A", "B"], None), q("d", &["A", "B"], None)]),
                "questions 数量非法（4）——须 1-3 题",
            ),
            (json!([1]), "questions[0] 必须为对象"),
            (json!([q("", &["A", "B"], None)]), "questions[0].title 不能为空"),
            (json!([q("  ", &["A", "B"], None)]), "questions[0].title 不能为空"),
            (
                json!([q(&"x".repeat(201), &["A", "B"], None)]),
                "questions[0].title 超长（201 > 200 字符）",
            ),
            (
                json!([{"title": "T", "options": "A"}]),
                "questions[0].options 必须为数组",
            ),
            (
                json!([q("T", &["A"], None)]),
                "questions[0].options 数量非法（1）——须 2-4 项",
            ),
            (
                json!([q("T", &["A", "B", "C", "D", "E"], None)]),
                "questions[0].options 数量非法（5）——须 2-4 项",
            ),
            (
                json!([q("T", &["A", ""], None)]),
                "questions[0].options[1] 不能为空",
            ),
            (
                json!([{"title": "T", "options": ["A", "B"], "multi": "yes"}]),
                "questions[0].multi 须为布尔",
            ),
        ];
        for (value, expect) in cases {
            let r = ask_user(&value);
            assert_eq!(r.status, "error", "value={value}");
            assert_eq!(r.error, expect, "value={value}");
            assert_eq!(r.tool_name, "ask_user");
        }
    }

    #[test]
    fn strips_titles_and_options() {
        let r = ask_user(&json!([{"title": "  问  ", "options": [" A ", " B "], "multi": true}]));
        assert_eq!(r.status, "needs_answer");
        assert_eq!(r.content, "问题1：问（选项：A / B）");
    }
}
