//! 迷你正则引擎（Thompson NFA）——Phase 1 切片 2 grep 用。
//!
//! 支持子集：字面量 `.` `*` `+` `?` `|` `( )` `(?: )` `[ ]` `[^]` `^` `$`
//! `\d \D \w \W \s \S` `\b \B` 与转义（`\.` 等）；字符类内支持 `\s \d \w`
//! 与 `\n \t \r`；惰性量词 `*? +? ??`（布尔等价）；`{n,m}` / 反向引用 /
//! lookaround 不支持（→ `Err("unsupported ...")`）。语义目标：Python `re.search`
//! 的布尔判定（`.` 不匹配 `\n`；`$` 允许结尾换行）。

#[derive(Clone, Debug)]
pub enum ClassItem {
    Range(char, char),
    Shorthand(Pred),
}

#[derive(Clone, Debug)]
pub enum Pred {
    Lit(char),
    Any,
    Class { items: Vec<ClassItem>, neg: bool },
    Digit,
    NotDigit,
    Word,
    NotWord,
    Space,
    NotSpace,
}

pub fn is_word_char(ch: char) -> bool {
    ch.is_alphanumeric() || ch == '_'
}

fn lower(c: char) -> char {
    c.to_lowercase().next().unwrap_or(c)
}

impl Pred {
    pub fn matches(&self, ch: char, ci: bool) -> bool {
        match self {
            Pred::Lit(c) => {
                if ci {
                    lower(ch) == lower(*c)
                } else {
                    ch == *c
                }
            }
            Pred::Any => ch != '\n',
            Pred::Class { items, neg } => {
                let hit = items.iter().any(|item| match item {
                    ClassItem::Range(a, b) => {
                        let (a, b) = if ci {
                            (lower(*a), lower(*b))
                        } else {
                            (*a, *b)
                        };
                        let lc = if ci { lower(ch) } else { ch };
                        lc >= a && lc <= b
                    }
                    ClassItem::Shorthand(p) => p.matches(ch, ci),
                });
                if *neg {
                    !hit
                } else {
                    hit
                }
            }
            Pred::Digit => ch.is_ascii_digit(),
            Pred::NotDigit => !ch.is_ascii_digit(),
            Pred::Word => is_word_char(ch),
            Pred::NotWord => !is_word_char(ch),
            Pred::Space => ch.is_whitespace(),
            Pred::NotSpace => !ch.is_whitespace(),
        }
    }
}

#[derive(Clone, Debug)]
enum Ast {
    Empty,
    Pred(Pred),
    Start,
    End,
    Seq(Vec<Ast>),
    Alt(Vec<Ast>),
    Repeat(Box<Ast>, usize, Option<usize>),
    WordBoundary(bool),
}

struct Parser {
    chars: Vec<char>,
    i: usize,
}

impl Parser {
    fn parse(mut self) -> Result<Ast, String> {
        let ast = self.parse_alt()?;
        if self.i != self.chars.len() {
            return Err(format!(
                "unsupported or invalid pattern near index {}",
                self.i
            ));
        }
        Ok(ast)
    }

    fn peek(&self) -> Option<char> {
        self.chars.get(self.i).copied()
    }

    fn next(&mut self) -> Option<char> {
        let c = self.peek();
        if c.is_some() {
            self.i += 1;
        }
        c
    }

    fn parse_alt(&mut self) -> Result<Ast, String> {
        let mut alts = vec![self.parse_seq()?];
        while self.peek() == Some('|') {
            self.i += 1;
            alts.push(self.parse_seq()?);
        }
        if alts.len() == 1 {
            Ok(alts.remove(0))
        } else {
            Ok(Ast::Alt(alts))
        }
    }

    fn parse_seq(&mut self) -> Result<Ast, String> {
        let mut items: Vec<Ast> = Vec::new();
        while let Some(c) = self.peek() {
            if c == '|' || c == ')' {
                break;
            }
            items.push(self.parse_repeat()?);
        }
        if items.is_empty() {
            Ok(Ast::Empty)
        } else if items.len() == 1 {
            Ok(items.remove(0))
        } else {
            Ok(Ast::Seq(items))
        }
    }

    fn parse_repeat(&mut self) -> Result<Ast, String> {
        let mut atom = self.parse_atom()?;
        loop {
            match self.peek() {
                Some('*') => {
                    self.i += 1;
                    if self.peek() == Some('?') {
                        self.i += 1; // lazy: boolean-equivalent
                    }
                    atom = Ast::Repeat(Box::new(atom), 0, None);
                }
                Some('+') => {
                    self.i += 1;
                    if self.peek() == Some('?') {
                        self.i += 1;
                    }
                    atom = Ast::Repeat(Box::new(atom), 1, None);
                }
                Some('?') => {
                    self.i += 1;
                    if self.peek() == Some('?') {
                        self.i += 1;
                    }
                    atom = Ast::Repeat(Box::new(atom), 0, Some(1));
                }
                Some('{') => return Err("unsupported repetition {n,m}".into()),
                _ => break,
            }
        }
        Ok(atom)
    }

    fn parse_atom(&mut self) -> Result<Ast, String> {
        let c = self.next().ok_or_else(|| "unexpected end".to_string())?;
        match c {
            '(' => {
                if self.peek() == Some('?') {
                    if self.chars.get(self.i + 1) == Some(&':') {
                        self.i += 2; // non-capturing group
                    } else {
                        return Err("unsupported group syntax".into());
                    }
                }
                let inner = self.parse_alt()?;
                if self.next() != Some(')') {
                    return Err("unbalanced parenthesis".into());
                }
                Ok(inner)
            }
            '[' => self.parse_class(),
            '.' => Ok(Ast::Pred(Pred::Any)),
            '^' => Ok(Ast::Start),
            '$' => Ok(Ast::End),
            '\\' => {
                let e = self.next().ok_or_else(|| "bad escape".to_string())?;
                match e {
                    'b' => Ok(Ast::WordBoundary(true)),
                    'B' => Ok(Ast::WordBoundary(false)),
                    'd' => Ok(Ast::Pred(Pred::Digit)),
                    'D' => Ok(Ast::Pred(Pred::NotDigit)),
                    'w' => Ok(Ast::Pred(Pred::Word)),
                    'W' => Ok(Ast::Pred(Pred::NotWord)),
                    's' => Ok(Ast::Pred(Pred::Space)),
                    'S' => Ok(Ast::Pred(Pred::NotSpace)),
                    'n' => Ok(Ast::Pred(Pred::Lit('\n'))),
                    't' => Ok(Ast::Pred(Pred::Lit('\t'))),
                    'r' => Ok(Ast::Pred(Pred::Lit('\r'))),
                    other if !other.is_alphanumeric() => Ok(Ast::Pred(Pred::Lit(other))),
                    other => Err(format!("bad escape \\{other}")),
                }
            }
            '*' | '+' | '?' => Err("nothing to repeat".into()),
            other => Ok(Ast::Pred(Pred::Lit(other))),
        }
    }

    fn parse_class(&mut self) -> Result<Ast, String> {
        let mut neg = false;
        if self.peek() == Some('^') {
            neg = true;
            self.i += 1;
        }
        let mut items: Vec<ClassItem> = Vec::new();
        let mut first = true;
        loop {
            let c = self
                .next()
                .ok_or_else(|| "unterminated character set".to_string())?;
            if c == ']' && !first {
                break;
            }
            first = false;
            let a = if c == '\\' {
                let e = self.next().ok_or_else(|| "bad escape".to_string())?;
                match e {
                    'd' | 'D' | 'w' | 'W' | 's' | 'S' => {
                        let p = match e {
                            'd' => Pred::Digit,
                            'D' => Pred::NotDigit,
                            'w' => Pred::Word,
                            'W' => Pred::NotWord,
                            's' => Pred::Space,
                            _ => Pred::NotSpace,
                        };
                        items.push(ClassItem::Shorthand(p));
                        continue;
                    }
                    'n' => '\n',
                    't' => '\t',
                    'r' => '\r',
                    other => other,
                }
            } else {
                c
            };
            if self.peek() == Some('-')
                && self.chars.get(self.i + 1).copied().map_or(false, |n| n != ']')
            {
                self.i += 1;
                let b = self.next().ok_or_else(|| "bad range".to_string())?;
                items.push(ClassItem::Range(a, b));
            } else {
                items.push(ClassItem::Range(a, a));
            }
        }
        Ok(Ast::Pred(Pred::Class { items, neg }))
    }
}

#[derive(Clone, Debug)]
enum Inst {
    Pred(Pred, usize),
    Split(usize, usize),
    Jmp(usize),
    Start(usize),
    End(usize),
    WordBoundary(bool, usize),
    Match,
}

type Holes = Vec<(usize, u8)>;

fn patch(prog: &mut Vec<Inst>, holes: Holes, target: usize) {
    for (idx, slot) in holes {
        match &mut prog[idx] {
            Inst::Pred(_, n) => *n = target,
            Inst::Split(a, b) => {
                if slot == 0 {
                    *a = target
                } else {
                    *b = target
                }
            }
            Inst::Jmp(t) => *t = target,
            Inst::Start(t) => *t = target,
            Inst::End(t) => *t = target,
            Inst::WordBoundary(_, t) => *t = target,
            Inst::Match => {}
        }
    }
}

fn emit(prog: &mut Vec<Inst>, inst: Inst) -> (usize, Holes) {
    let idx = prog.len();
    prog.push(inst);
    (idx, vec![(idx, 0)])
}

fn compile(ast: &Ast, prog: &mut Vec<Inst>) -> (usize, Holes) {
    match ast {
        Ast::Empty => emit(prog, Inst::Jmp(0)),
        Ast::Pred(p) => emit(prog, Inst::Pred(p.clone(), 0)),
        Ast::Start => emit(prog, Inst::Start(0)),
        Ast::End => emit(prog, Inst::End(0)),
        Ast::WordBoundary(expect) => emit(prog, Inst::WordBoundary(*expect, 0)),
        Ast::Seq(items) => {
            let mut iter = items.iter();
            let (start, mut holes) = compile(iter.next().unwrap(), prog);
            for item in iter {
                let (s, h) = compile(item, prog);
                patch(prog, holes, s);
                holes = h;
            }
            (start, holes)
        }
        Ast::Alt(alts) => {
            // 右折叠：Alt([a, b, c]) → Split(a, Split(b, c))
            let mut rev = alts.iter().rev();
            let last = rev.next().unwrap();
            let (mut acc_start, mut acc_holes) = compile(last, prog);
            for a in rev {
                let (sa, ha) = compile(a, prog);
                let idx = prog.len();
                prog.push(Inst::Split(sa, acc_start));
                let mut holes = ha;
                holes.extend(acc_holes);
                acc_start = idx;
                acc_holes = holes;
            }
            (acc_start, acc_holes)
        }
        Ast::Repeat(inner, min, max) => compile_repeat(inner, *min, *max, prog),
    }
}

fn compile_star(inner: &Ast, prog: &mut Vec<Inst>) -> (usize, Holes) {
    let split_idx = prog.len();
    prog.push(Inst::Split(0, 0));
    let (s_inner, h_inner) = compile(inner, prog);
    patch(prog, h_inner, split_idx);
    if let Inst::Split(a, _) = &mut prog[split_idx] {
        *a = s_inner;
    }
    (split_idx, vec![(split_idx, 1)])
}

fn compile_repeat(
    inner: &Ast,
    min: usize,
    max: Option<usize>,
    prog: &mut Vec<Inst>,
) -> (usize, Holes) {
    let mut frags: Vec<(usize, Holes)> = Vec::new();
    for _ in 0..min {
        frags.push(compile(inner, prog));
    }
    match max {
        None => frags.push(compile_star(inner, prog)),
        Some(m) => {
            for _ in min..m {
                let (s_inner, h_inner) = compile(inner, prog);
                let split = prog.len();
                prog.push(Inst::Split(s_inner, 0));
                let mut holes = h_inner;
                holes.push((split, 1));
                frags.push((split, holes));
            }
        }
    }
    if frags.is_empty() {
        return emit(prog, Inst::Jmp(0));
    }
    let mut it = frags.into_iter();
    let (start, mut holes) = it.next().unwrap();
    for (s, h) in it {
        patch(prog, holes, s);
        holes = h;
    }
    (start, holes)
}

pub struct Regex {
    prog: Vec<Inst>,
    start: usize,
    ci: bool,
}

impl Regex {
    pub fn compile(pattern: &str, case_insensitive: bool) -> Result<Regex, String> {
        let parser = Parser {
            chars: pattern.chars().collect(),
            i: 0,
        };
        let ast = parser.parse()?;
        let mut prog: Vec<Inst> = Vec::new();
        let (start, holes) = compile(&ast, &mut prog);
        let match_idx = prog.len();
        prog.push(Inst::Match);
        patch(&mut prog, holes, match_idx);
        Ok(Regex {
            prog,
            start,
            ci: case_insensitive,
        })
    }

    pub fn is_match(&self, text: &str) -> bool {
        let chars: Vec<char> = text.chars().collect();
        for start in 0..=chars.len() {
            if self.match_from(&chars, start) {
                return true;
            }
        }
        false
    }

    fn add(&self, set: &mut Vec<usize>, pc: usize, pos: usize, chars: &[char]) {
        if set.contains(&pc) {
            return;
        }
        set.push(pc);
        match &self.prog[pc] {
            Inst::Jmp(t) => self.add(set, *t, pos, chars),
            Inst::Split(a, b) => {
                self.add(set, *a, pos, chars);
                self.add(set, *b, pos, chars);
            }
            Inst::Start(t) => {
                if pos == 0 {
                    self.add(set, *t, pos, chars)
                }
            }
            Inst::End(t) => {
                let at_end = pos == chars.len()
                    || (pos + 1 == chars.len() && chars[pos] == '\n');
                if at_end {
                    self.add(set, *t, pos, chars)
                }
            }
            Inst::WordBoundary(expect, t) => {
                let prev_word = pos > 0 && is_word_char(chars[pos - 1]);
                let cur_word = pos < chars.len() && is_word_char(chars[pos]);
                if (prev_word != cur_word) == *expect {
                    self.add(set, *t, pos, chars)
                }
            }
            _ => {}
        }
    }

    fn match_from(&self, chars: &[char], start: usize) -> bool {
        let mut cur: Vec<usize> = Vec::new();
        self.add(&mut cur, self.start, start, chars);
        if cur.iter().any(|&pc| matches!(self.prog[pc], Inst::Match)) {
            return true;
        }
        for pos in start..chars.len() {
            let ch = chars[pos];
            let mut next: Vec<usize> = Vec::new();
            for &pc in &cur {
                if let Inst::Pred(p, t) = &self.prog[pc] {
                    if p.matches(ch, self.ci) {
                        self.add(&mut next, *t, pos + 1, chars);
                    }
                }
            }
            cur = next;
            if cur.is_empty() {
                return false;
            }
            if cur.iter().any(|&pc| matches!(self.prog[pc], Inst::Match)) {
                return true;
            }
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::Regex;

    fn m(p: &str, t: &str) -> bool {
        Regex::compile(p, false).unwrap().is_match(t)
    }

    #[test]
    fn literals_and_quantifiers() {
        assert!(m("abc", "xxabcxx"));
        assert!(!m("abc", "ab"));
        assert!(m("a.c", "axc"));
        assert!(m("ab*c", "ac"));
        assert!(m("ab*c", "abbbc"));
        assert!(m("ab+c", "abc"));
        assert!(!m("ab+c", "ac"));
        assert!(m("ab?c", "ac"));
    }

    #[test]
    fn anchors_classes_alt_escapes() {
        assert!(m("^print", "print('hi')"));
        assert!(!m("^print", " print"));
        assert!(m("end$", "the end"));
        assert!(m("line[23]", "line2"));
        assert!(!m("line[23]", "line1"));
        assert!(m("line[^23]", "line1"));
        assert!(m("a|b", "zzb"));
        assert!(m("line\\d", "line4"));
        assert!(m("a\\.b", "a.b"));
        assert!(!m("a\\.b", "axb"));
        assert!(m("(ab)+c", "ababc"));
        assert!(Regex::compile("x", true).unwrap().is_match("X"));
        assert!(!Regex::compile("x", false).unwrap().is_match("X"));
    }

    #[test]
    fn unsupported_is_error() {
        assert!(Regex::compile("a{2}", false).is_err());
        assert!(Regex::compile("(a", false).is_err());
        assert!(Regex::compile("*a", false).is_err());
    }

    #[test]
    fn extended_syntax_for_guards() {
        assert!(m("(?:ab)+c", "ababc"));
        assert!(m("\\brm\\b", "rm -rf /"));
        assert!(!m("\\brm\\b", "xrmy"));
        assert!(m("[^\\s]+", "abc"));
        assert!(!m("[^\\s]+", "   "));
        assert!(m("[^\\n]*", "abc"));
        assert!(m("a*?b", "aaab"));
        assert!(!Regex::compile(".", false).unwrap().is_match("\n"));
        assert!(Regex::compile("end$", false).unwrap().is_match("the end\n"));
        let run_tests =
            "^(?:python3?|py) +-m +(?:pytest|unittest)(?: +[^\\n;&|<>`$]*)?$";
        assert!(m(run_tests, "python -m pytest -q test_sample.py"));
        assert!(m(run_tests, "py -m unittest discover -s . -p test_*.py"));
        assert!(!m(run_tests, "python -m pytest && echo done"));
    }
}
