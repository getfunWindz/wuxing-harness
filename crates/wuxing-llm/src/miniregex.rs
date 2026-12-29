//! 小型回溯匹配器（仅覆盖 `wuxing/resources/model_presets.json` 的 pattern 子集：
//! 字面量 / `.` / `\.` 转义 / `^` / `$` / `(...)` 分组与 `|` 交替 / `?` / `*` / `+` / `[0-9]` 字符类）。
//!
//! 语义对齐 Python `re.search`（未锚定 = 任意起点尝试）；非法模式 → `Err`（调用方跳过规则）。

#[derive(Clone, Debug)]
enum Node {
    Lit(char),
    Any,
    Class(Vec<(char, char)>),
    Start,
    End,
    Seq(Vec<Node>),
    Alt(Vec<Node>),
    Opt(Box<Node>),
    Plus(Box<Node>),
    Star(Box<Node>),
}

struct Parser {
    chars: Vec<char>,
    pos: usize,
}

impl Parser {
    fn peek(&self) -> Option<char> {
        self.chars.get(self.pos).copied()
    }

    fn parse_alt(&mut self) -> Result<Node, String> {
        let mut alts = vec![self.parse_seq()?];
        while self.peek() == Some('|') {
            self.pos += 1;
            alts.push(self.parse_seq()?);
        }
        Ok(if alts.len() == 1 {
            alts.pop().unwrap()
        } else {
            Node::Alt(alts)
        })
    }

    fn parse_seq(&mut self) -> Result<Node, String> {
        let mut items = Vec::new();
        while let Some(c) = self.peek() {
            if c == '|' || c == ')' {
                break;
            }
            items.push(self.parse_quantified()?);
        }
        Ok(match items.len() {
            0 => Node::Seq(Vec::new()),
            1 => items.pop().unwrap(),
            _ => Node::Seq(items),
        })
    }

    fn parse_quantified(&mut self) -> Result<Node, String> {
        let atom = self.parse_atom()?;
        let mut node = atom;
        loop {
            match self.peek() {
                Some('?') => {
                    self.pos += 1;
                    node = Node::Opt(Box::new(node));
                }
                Some('+') => {
                    self.pos += 1;
                    node = Node::Plus(Box::new(node));
                }
                Some('*') => {
                    self.pos += 1;
                    node = Node::Star(Box::new(node));
                }
                _ => break,
            }
        }
        Ok(node)
    }

    fn parse_atom(&mut self) -> Result<Node, String> {
        let c = self.peek().ok_or_else(|| "模式意外结束".to_string())?;
        self.pos += 1;
        match c {
            '^' => Ok(Node::Start),
            '$' => Ok(Node::End),
            '.' => Ok(Node::Any),
            '\\' => {
                let e = self.peek().ok_or_else(|| "转义不完整".to_string())?;
                self.pos += 1;
                Ok(Node::Lit(e))
            }
            '(' => {
                let inner = self.parse_alt()?;
                if self.peek() != Some(')') {
                    return Err("分组未闭合".to_string());
                }
                self.pos += 1;
                Ok(inner)
            }
            '[' => {
                let mut ranges = Vec::new();
                let mut first = true;
                loop {
                    let ch = self.peek().ok_or_else(|| "字符类未闭合".to_string())?;
                    self.pos += 1;
                    if ch == ']' && !first {
                        break;
                    }
                    first = false;
                    if self.peek() == Some('-') {
                        self.pos += 1;
                        let hi = self.peek().ok_or_else(|| "字符类未闭合".to_string())?;
                        self.pos += 1;
                        ranges.push((ch, hi));
                    } else {
                        ranges.push((ch, ch));
                    }
                }
                Ok(Node::Class(ranges))
            }
            ')' | '|' | '?' | '+' | '*' => Err(format!("位置 {pos} 非法元字符", pos = self.pos)),
            other => Ok(Node::Lit(other)),
        }
    }
}

/// 编译模式（子集）。
fn compile(pattern: &str) -> Result<Node, String> {
    let mut p = Parser {
        chars: pattern.chars().collect(),
        pos: 0,
    };
    let node = p.parse_alt()?;
    if p.pos != p.chars.len() {
        return Err("模式尾部多余字符".to_string());
    }
    Ok(node)
}

fn in_class(c: char, ranges: &[(char, char)]) -> bool {
    ranges.iter().any(|(lo, hi)| c >= *lo && c <= *hi)
}

fn m(node: &Node, s: &[char], pos: usize, k: &mut dyn FnMut(usize) -> bool) -> bool {
    match node {
        Node::Lit(c) => pos < s.len() && s[pos] == *c && k(pos + 1),
        Node::Any => pos < s.len() && s[pos] != '\n' && k(pos + 1),
        Node::Class(ranges) => pos < s.len() && in_class(s[pos], ranges) && k(pos + 1),
        Node::Start => pos == 0 && k(pos),
        Node::End => pos == s.len() && k(pos),
        Node::Seq(nodes) => seq_match(nodes, s, pos, k),
        Node::Alt(alts) => alts.iter().any(|a| m(a, s, pos, k)),
        Node::Opt(inner) => m(inner, s, pos, k) || k(pos),
        Node::Plus(inner) => plus_match(inner, s, pos, k),
        Node::Star(inner) => star_match(inner, s, pos, k),
    }
}

fn seq_match(nodes: &[Node], s: &[char], pos: usize, k: &mut dyn FnMut(usize) -> bool) -> bool {
    match nodes.split_first() {
        None => k(pos),
        Some((first, rest)) => m(first, s, pos, &mut |p| seq_match(rest, s, p, &mut *k)),
    }
}

fn plus_match(inner: &Node, s: &[char], pos: usize, k: &mut dyn FnMut(usize) -> bool) -> bool {
    m(inner, s, pos, &mut |p| {
        if p == pos {
            return k(p);
        }
        if k(p) {
            return true;
        }
        plus_match(inner, s, p, &mut *k)
    })
}

fn star_match(inner: &Node, s: &[char], pos: usize, k: &mut dyn FnMut(usize) -> bool) -> bool {
    if k(pos) {
        return true;
    }
    m(inner, s, pos, &mut |p| {
        p > pos && star_match(inner, s, p, &mut *k)
    })
}

/// `re.search(pattern, text)` 布尔语义（任意起点）。
pub fn search(pattern: &str, text: &str) -> bool {
    let Ok(node) = compile(pattern) else {
        return false;
    };
    let chars: Vec<char> = text.chars().collect();
    for start in 0..=chars.len() {
        if m(&node, &chars, start, &mut |_| true) {
            return true;
        }
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preset_patterns_match() {
        assert!(search("^deepseek-(chat|reasoner|v3|v4)", "deepseek-chat"));
        assert!(!search("^deepseek-(chat|reasoner|v3|v4)", "xdeepseek-chat"));
        assert!(search("^glm-5(\\.[0-9]+)?(-|$)", "glm-5"));
        assert!(search("^glm-5(\\.[0-9]+)?(-|$)", "glm-5.1"));
        assert!(search("^glm-5(\\.[0-9]+)?(-|$)", "glm-5-air"));
        assert!(!search("^glm-5(\\.[0-9]+)?(-|$)", "glm-4"));
        assert!(search("^glm-4\\.6", "glm-4.6"));
        assert!(!search("^glm-4\\.6", "glm-4x6"));
        assert!(search("^kimi-k2", "kimi-k2-0905"));
        assert!(search("^claude-", "claude-sonnet-4-5"));
        assert!(search("qwen", "xqwen-max"));
    }
}
