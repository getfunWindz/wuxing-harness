//! `web_fetch` 工具（镜像 Python `wuxing/tools/web_tool.py`）。
//!
//! 传输：Windows WinHTTP FFI（零 crate 依赖；B9 先 Windows；非 Windows 显式错误）。
//! 内容：HTML→文本（去 script/style、块级换行、空白折叠、实体解码——实体表由
//! Python `html.entities.html5` 生成）；charset 解码用 `encoding_rs`。
//! 策略：默认关；URL 逐跳 `check_url` + `resolve_private`；2 MiB 下载截断；
//! 100k 字符输出上限 + G6 落盘（`truncate::dump_truncated`，unit=`web_fetch`）。
use crate::tools::ToolResult;
use crate::web_policy::{check_url, resolve_private};
use crate::workspace::Workspace;

pub const DOWNLOAD_CAP: usize = 2 * 1024 * 1024;
pub const MAX_OUTPUT_CHARS: usize = 100_000;
pub const TIMEOUT_S: f64 = 20.0;
pub const MAX_REDIRECTS: usize = 5;
pub const UA: &str = "wuxing-web-fetch/1.0";

#[derive(Clone, Debug, Default)]
pub struct HttpResp {
    pub status: u16,
    pub content_type: String,
    pub body: Vec<u8>,
    pub location: String,
}

#[derive(Clone, Debug, Default)]
pub struct WebFetchConfig {
    pub enabled: bool,
    pub allow: Vec<String>,
    pub deny: Vec<String>,
    pub timeout: f64,
}

impl WebFetchConfig {
    pub fn new(enabled: bool, allow: Vec<String>, deny: Vec<String>) -> Self {
        Self {
            enabled,
            allow,
            deny,
            timeout: TIMEOUT_S,
        }
    }
}

pub fn unescape_html(s: &str) -> String {
    if !s.contains('&') {
        return s.to_string();
    }
    let chars: Vec<char> = s.chars().collect();
    let mut out = String::new();
    let mut i = 0usize;
    while i < chars.len() {
        if chars[i] != '&' {
            out.push(chars[i]);
            i += 1;
            continue;
        }
        match match_charref(&chars[i + 1..]) {
            Some((consumed, replaced)) => {
                out.push_str(&replaced);
                i += 1 + consumed;
            }
            None => {
                out.push('&');
                i += 1;
            }
        }
    }
    out
}

fn match_charref(rest: &[char]) -> Option<(usize, String)> {
    if rest.is_empty() {
        return None;
    }
    if rest[0] == '#' {
        let mut j = 1;
        if j < rest.len()
            && (rest[j] == 'x' || rest[j] == 'X')
            && rest.get(j + 1).map(|c| c.is_ascii_hexdigit()).unwrap_or(false)
        {
            j += 1;
            let start = j;
            while j < rest.len() && rest[j].is_ascii_hexdigit() {
                j += 1;
            }
            let digits: String = rest[start..j].iter().collect();
            if j < rest.len() && rest[j] == ';' {
                j += 1;
            }
            return Some((j, replace_numeric(&digits, 16)));
        }
        if j < rest.len() && rest[j].is_ascii_digit() {
            let start = j;
            while j < rest.len() && rest[j].is_ascii_digit() {
                j += 1;
            }
            let digits: String = rest[start..j].iter().collect();
            if j < rest.len() && rest[j] == ';' {
                j += 1;
            }
            return Some((j, replace_numeric(&digits, 10)));
        }
        return None;
    }
    let mut j = 0usize;
    while j < rest.len() && j < 32 {
        let c = rest[j];
        if c == '\t'
            || c == '\n'
            || c == '\u{0c}'
            || c == ' '
            || c == '<'
            || c == '&'
            || c == '#'
            || c == ';'
        {
            break;
        }
        j += 1;
    }
    if j == 0 {
        return None;
    }
    let mut end = j;
    if end < rest.len() && rest[end] == ';' {
        end += 1;
    }
    let token: String = rest[..end].iter().collect();
    if let Some(v) = crate::html_entities::lookup(&token) {
        return Some((end, v.to_string()));
    }
    let tk: Vec<char> = token.chars().collect();
    let mut x = tk.len().saturating_sub(1);
    while x >= 2 {
        let prefix: String = tk[..x].iter().collect();
        if let Some(v) = crate::html_entities::lookup(&prefix) {
            let tail: String = tk[x..].iter().collect();
            return Some((end, format!("{v}{tail}")));
        }
        x -= 1;
    }
    Some((end, format!("&{token}")))
}

fn replace_numeric(digits: &str, radix: u32) -> String {
    let num: u64 = match u64::from_str_radix(digits, radix) {
        Ok(n) => n,
        Err(_) => return "\u{FFFD}".to_string(),
    };
    if let Some(s) = crate::html_entities::invalid_charref(num) {
        return s.to_string();
    }
    if num > 0x10FFFF || (0xD800..=0xDFFF).contains(&num) {
        return "\u{FFFD}".to_string();
    }
    if crate::html_entities::is_invalid_codepoint(num as u32) {
        return String::new();
    }
    match char::from_u32(num as u32) {
        Some(c) => c.to_string(),
        None => "\u{FFFD}".to_string(),
    }
}

const BLOCK_TAGS: &[&str] = &[
    "p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table",
    "section", "article", "header", "footer", "pre", "blockquote", "main", "nav", "aside",
    "figure", "hr",
];

struct HtmlText {
    parts: Vec<String>,
    skip: i32,
}

impl HtmlText {
    fn start_tag(&mut self, name: &str) {
        if name == "script" || name == "style" {
            self.skip += 1;
        } else if BLOCK_TAGS.contains(&name) {
            self.parts.push("\n".to_string());
        }
    }
    fn start_end_tag(&mut self, name: &str) {
        if BLOCK_TAGS.contains(&name) {
            self.parts.push("\n".to_string());
        }
    }
    fn end_tag(&mut self, name: &str) {
        if name == "script" || name == "style" {
            if self.skip > 0 {
                self.skip -= 1;
            }
        } else if BLOCK_TAGS.contains(&name) {
            self.parts.push("\n".to_string());
        }
    }
    fn data(&mut self, raw: &str) {
        if self.skip == 0 {
            self.parts.push(unescape_html(raw));
        }
    }
    fn text(&self) -> String {
        collapse(&self.parts.concat())
    }
}

fn read_tag_name(chars: &[char], mut j: usize) -> (String, usize) {
    let n = chars.len();
    let mut name = String::new();
    while j < n
        && (chars[j].is_ascii_alphanumeric()
            || chars[j] == '-'
            || chars[j] == ':'
            || chars[j] == '_')
    {
        name.push(chars[j].to_ascii_lowercase());
        j += 1;
    }
    (name, j)
}

pub fn html_to_text(html: &str) -> String {
    let chars: Vec<char> = html.chars().collect();
    let n = chars.len();
    let mut st = HtmlText {
        parts: Vec::new(),
        skip: 0,
    };
    let mut buf = String::new();
    let mut i = 0usize;
    while i < n {
        if chars[i] != '<' {
            buf.push(chars[i]);
            i += 1;
            continue;
        }
        let next = chars.get(i + 1).copied();
        let is_comment =
            n >= i + 4 && chars[i + 1] == '!' && chars[i + 2] == '-' && chars[i + 3] == '-';
        let is_decl = next == Some('!');
        let is_pi = next == Some('?');
        let is_end = next == Some('/')
            && chars
                .get(i + 2)
                .map(|c| c.is_ascii_alphabetic())
                .unwrap_or(false);
        let is_start = next.map(|c| c.is_ascii_alphabetic()).unwrap_or(false);
        if is_comment {
            st.data(&buf);
            buf.clear();
            let mut j = i + 4;
            let mut closed = false;
            while j + 2 < n {
                if chars[j] == '-' && chars[j + 1] == '-' && chars[j + 2] == '>' {
                    j += 3;
                    closed = true;
                    break;
                }
                j += 1;
            }
            i = if closed { j } else { n };
        } else if is_decl || is_pi {
            st.data(&buf);
            buf.clear();
            let mut j = i + 2;
            while j < n && chars[j] != '>' {
                j += 1;
            }
            i = if j < n { j + 1 } else { n };
        } else if is_end {
            st.data(&buf);
            buf.clear();
            let (name, mut j) = read_tag_name(&chars, i + 2);
            while j < n && chars[j] != '>' {
                j += 1;
            }
            i = if j < n { j + 1 } else { n };
            st.end_tag(&name);
        } else if is_start {
            st.data(&buf);
            buf.clear();
            let (name, mut j) = read_tag_name(&chars, i + 1);
            let mut quote: Option<char> = None;
            let mut last_non_ws = '\0';
            while j < n {
                let c = chars[j];
                if let Some(q) = quote {
                    if c == q {
                        quote = None;
                    }
                    j += 1;
                    continue;
                }
                if c == '"' || c == '\'' {
                    quote = Some(c);
                    j += 1;
                    last_non_ws = c;
                    continue;
                }
                if c == '>' {
                    break;
                }
                if !c.is_whitespace() {
                    last_non_ws = c;
                }
                j += 1;
            }
            let self_closing = last_non_ws == '/';
            i = if j < n { j + 1 } else { n };
            if name == "script" || name == "style" {
                if !self_closing {
                    st.skip += 1;
                    let close: Vec<char> = format!("</{name}").chars().collect();
                    let mut k = i;
                    let mut found = None;
                    while k + close.len() <= n {
                        if chars[k] == '<' {
                            let mut matched = true;
                            for (o, c) in close.iter().enumerate() {
                                if chars[k + o].to_ascii_lowercase() != *c {
                                    matched = false;
                                    break;
                                }
                            }
                            if matched {
                                found = Some(k);
                                break;
                            }
                        }
                        k += 1;
                    }
                    i = match found {
                        Some(pos) => pos,
                        None => n,
                    };
                }
            } else if self_closing {
                st.start_end_tag(&name);
            } else {
                st.start_tag(&name);
            }
        } else {
            buf.push('<');
            i += 1;
        }
    }
    st.data(&buf);
    st.text()
}

fn split_lines(raw: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut cur = String::new();
    let mut it = raw.chars().peekable();
    while let Some(c) = it.next() {
        match c {
            '\r' => {
                if it.peek() == Some(&'\n') {
                    it.next();
                }
                out.push(std::mem::take(&mut cur));
            }
            '\n' | '\u{0b}' | '\u{0c}' | '\u{1c}' | '\u{1d}' | '\u{1e}' | '\u{85}'
            | '\u{2028}' | '\u{2029}' => {
                out.push(std::mem::take(&mut cur));
            }
            other => cur.push(other),
        }
    }
    out.push(cur);
    out
}

fn collapse(raw: &str) -> String {
    let mut out: Vec<String> = Vec::new();
    let mut blank = false;
    for ln in split_lines(raw) {
        let mut collapsed = String::new();
        let mut in_space = false;
        for c in ln.chars() {
            if c == ' ' || c == '\t' || c == '\r' || c == '\u{0c}' || c == '\u{0b}' {
                if !in_space {
                    collapsed.push(' ');
                    in_space = true;
                }
            } else {
                collapsed.push(c);
                in_space = false;
            }
        }
        let line = collapsed.trim().to_string();
        if line.is_empty() {
            if !out.is_empty() && !blank {
                out.push(String::new());
            }
            blank = true;
        } else {
            out.push(line);
            blank = false;
        }
    }
    out.join("\n").trim().to_string()
}

fn extract_charset(ct_lower: &str) -> String {
    if let Some(i) = ct_lower.find("charset=") {
        let rest = &ct_lower[i + 8..];
        return rest
            .chars()
            .take_while(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '.' || *c == '-')
            .collect();
    }
    String::new()
}

pub fn to_text(body: &[u8], content_type: &str) -> String {
    let ct = content_type.to_lowercase();
    let charset = extract_charset(&ct);
    let label = if charset.is_empty() {
        "utf-8".to_string()
    } else {
        charset
    };
    let enc = encoding_rs::Encoding::for_label(label.as_bytes()).unwrap_or(encoding_rs::UTF_8);
    let (cow, _had_errors) = enc.decode_without_bom_handling(body);
    let text = cow.into_owned();
    if ct.contains("html") || ct.contains("xml") || ct.is_empty() {
        html_to_text(&text)
    } else {
        text
    }
}

fn split_scheme(url: &str) -> (&str, &str) {
    match url.find("://") {
        Some(i) => (&url[..i], &url[i + 3..]),
        None => ("", url),
    }
}

fn split_authority(rest: &str) -> (&str, &str) {
    let end = rest
        .find(|c| c == '/' || c == '?' || c == '#')
        .unwrap_or(rest.len());
    (&rest[..end], &rest[end..])
}

pub fn url_host(url: &str) -> String {
    let (_scheme, rest) = split_scheme(url.trim());
    let (auth, _) = split_authority(rest);
    let hostport = match auth.rfind('@') {
        Some(i) => &auth[i + 1..],
        None => auth,
    };
    let host = if hostport.starts_with('[') {
        match hostport.find(']') {
            Some(j) => &hostport[1..j],
            None => hostport,
        }
    } else {
        match hostport.rfind(':') {
            Some(j) => &hostport[..j],
            None => hostport,
        }
    };
    host.to_lowercase()
}

fn remove_dot_segments(path: &str) -> String {
    let (path_only, suffix) = match path.find(|c| c == '?' || c == '#') {
        Some(i) => (&path[..i], &path[i..]),
        None => (path, ""),
    };
    let leading = path_only.starts_with('/');
    let trailing = path_only.ends_with('/');
    let mut stack: Vec<&str> = Vec::new();
    for seg in path_only.split('/') {
        match seg {
            "" | "." => {}
            ".." => {
                stack.pop();
            }
            other => stack.push(other),
        }
    }
    let mut out = String::new();
    if leading {
        out.push('/');
    }
    out.push_str(&stack.join("/"));
    if trailing && !out.ends_with('/') {
        out.push('/');
    }
    if out.is_empty() {
        out.push('/');
    }
    out.push_str(suffix);
    out
}

pub fn urljoin(base: &str, location: &str) -> String {
    let loc = location.trim();
    if loc.is_empty() {
        return base.to_string();
    }
    if let Some(idx) = loc.find("://") {
        let scheme_part = &loc[..idx];
        if !scheme_part.is_empty()
            && scheme_part
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || c == '+' || c == '-' || c == '.')
        {
            return loc.to_string();
        }
    }
    let (scheme, rest) = split_scheme(base);
    let (auth, base_path_q) = split_authority(rest);
    let base_path = base_path_q.split('?').next().unwrap_or("");
    let base_path = base_path.split('#').next().unwrap_or("");
    if let Some(rest_loc) = loc.strip_prefix("//") {
        return format!("{scheme}://{rest_loc}");
    }
    if loc.starts_with('/') {
        return format!("{scheme}://{auth}{loc}");
    }
    if loc.starts_with('?') {
        return format!("{scheme}://{auth}{base_path}{loc}");
    }
    let dir = match base_path.rfind('/') {
        Some(i) => &base_path[..i + 1],
        None => "/",
    };
    let merged = format!("{dir}{loc}");
    format!("{scheme}://{auth}{}", remove_dot_segments(&merged))
}

fn limit_of(max_chars: i64) -> usize {
    if max_chars == 0 {
        MAX_OUTPUT_CHARS
    } else {
        max_chars.max(1).min(MAX_OUTPUT_CHARS as i64) as usize
    }
}

fn truncate_with_spill(ws: &Workspace, text: &str, limit: usize) -> String {
    let path = crate::truncate::dump_truncated(&ws.root, text, "web_fetch");
    let note = match path {
        Some(p) => format!("\n[输出超 {limit} 字符已截断——全文: {p}（用 read_file 读取）]"),
        None => format!("\n[输出超 {limit} 字符已截断]"),
    };
    let head: String = text.chars().take(limit).collect();
    format!("{head}{note}")
}

pub fn execute_with<F>(
    ws: &Workspace,
    cfg: &WebFetchConfig,
    url: &str,
    max_chars: i64,
    getter: F,
) -> ToolResult
where
    F: Fn(&str, f64) -> Result<HttpResp, String>,
{
    let tool = "web_fetch";
    if !cfg.enabled {
        return ToolResult::error(tool, "policy: web_fetch 未启用（web_fetch_enabled=false）");
    }
    let target = url.trim();
    if target.is_empty() {
        return ToolResult::error(tool, "param: url 必填");
    }
    let timeout = if cfg.timeout > 0.0 {
        cfg.timeout
    } else {
        TIMEOUT_S
    };
    let mut url_now = target.to_string();
    let mut last: Option<HttpResp> = None;
    let mut followed = false;
    for _hop in 0..=MAX_REDIRECTS {
        if let Err(e) = check_url(&url_now, &cfg.allow, &cfg.deny) {
            return ToolResult::error(tool, format!("policy: {e}"));
        }
        let host = url_host(&url_now);
        if resolve_private(&host) {
            return ToolResult::error(tool, format!("policy: host resolves to private: {host}"));
        }
        let resp = match getter(&url_now, timeout) {
            Ok(r) => r,
            Err(e) => return ToolResult::error(tool, format!("fetch: {e}")),
        };
        if matches!(resp.status, 301 | 302 | 303 | 307 | 308) && !resp.location.is_empty() {
            url_now = urljoin(&url_now, &resp.location);
            followed = true;
            continue;
        }
        last = Some(resp);
        followed = false;
        break;
    }
    if followed || last.is_none() {
        return ToolResult::error(
            tool,
            format!("fetch: too many redirects (>{MAX_REDIRECTS})"),
        );
    }
    let resp = match last {
        Some(r) => r,
        None => return ToolResult::error(tool, "fetch: no response"),
    };
    if resp.status != 200 {
        return ToolResult::error(tool, format!("fetch: http {}", resp.status));
    }
    let ctype = resp.content_type;
    let ct = ctype.to_lowercase();
    if !(ct.starts_with("text/") || ct.contains("json") || ct.contains("xhtml")) {
        let shown = if ctype.is_empty() {
            "(none)"
        } else {
            ctype.as_str()
        };
        return ToolResult::error(tool, format!("fetch: unsupported content-type: {shown}"));
    }
    let mut body = resp.body;
    let mut download_note = String::new();
    if body.len() > DOWNLOAD_CAP {
        body.truncate(DOWNLOAD_CAP);
        download_note = "\n[下载超 2 MiB 已截断]".to_string();
    }
    let mut text = format!("{}{}", to_text(&body, &ctype), download_note);
    let limit = limit_of(max_chars);
    if text.chars().count() > limit {
        text = truncate_with_spill(ws, &text, limit);
    }
    ToolResult::ok(tool, text)
}

pub fn execute(ws: &Workspace, cfg: &WebFetchConfig, url: &str, max_chars: i64) -> ToolResult {
    execute_with(ws, cfg, url, max_chars, http_get)
}

#[cfg(windows)]
pub fn http_get(url: &str, timeout: f64) -> Result<HttpResp, String> {
    winhttp::http_get(url, timeout)
}

#[cfg(not(windows))]
pub fn http_get(_url: &str, _timeout: f64) -> Result<HttpResp, String> {
    Err("OSError: web_fetch 传输仅 Windows 实现（B9 先 Windows）".to_string())
}

#[cfg(windows)]
mod winhttp {
    use super::{HttpResp, DOWNLOAD_CAP, UA};
    use std::ffi::c_void;

    type Handle = *mut c_void;

    const ACCESS_NO_PROXY: u32 = 1;
    const OPTION_DISABLE_FEATURE: u32 = 63;
    const DISABLE_REDIRECTS: u32 = 0x2;
    const FLAG_SECURE: u32 = 0x0080_0000;
    const QUERY_RAW_HEADERS_CRLF: u32 = 22;

    #[link(name = "winhttp")]
    extern "system" {
        fn WinHttpOpen(
            agent: *const u16,
            access: u32,
            proxy: *const u16,
            bypass: *const u16,
            flags: u32,
        ) -> Handle;
        fn WinHttpConnect(session: Handle, server: *const u16, port: u16, reserved: u32) -> Handle;
        fn WinHttpOpenRequest(
            connect: Handle,
            verb: *const u16,
            object: *const u16,
            version: *const u16,
            referrer: *const u16,
            accept_types: *const *const u16,
            flags: u32,
        ) -> Handle;
        fn WinHttpSetOption(handle: Handle, option: u32, buffer: *const c_void, len: u32) -> i32;
        fn WinHttpSetTimeouts(
            handle: Handle,
            resolve: i32,
            connect: i32,
            send: i32,
            receive: i32,
        ) -> i32;
        fn WinHttpSendRequest(
            handle: Handle,
            headers: *const u16,
            headers_len: u32,
            optional: *const c_void,
            optional_len: u32,
            total_len: u32,
            context: usize,
        ) -> i32;
        fn WinHttpReceiveResponse(handle: Handle, reserved: *mut c_void) -> i32;
        fn WinHttpQueryHeaders(
            handle: Handle,
            info_level: u32,
            name: *const u16,
            buffer: *mut c_void,
            len: *mut u32,
            index: *mut u32,
        ) -> i32;
        fn WinHttpReadData(
            handle: Handle,
            buffer: *mut c_void,
            to_read: u32,
            read: *mut u32,
        ) -> i32;
        fn WinHttpCloseHandle(handle: Handle) -> i32;
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn GetLastError() -> u32;
    }

    fn last_error() -> u32 {
        unsafe { GetLastError() }
    }

    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    struct HandleGuard(Handle);
    impl Drop for HandleGuard {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    WinHttpCloseHandle(self.0);
                }
            }
        }
    }

    fn parse_target(url: &str) -> Result<(String, String, u16, String), String> {
        let raw = url.trim();
        let (scheme, rest) = match raw.find("://") {
            Some(i) => (raw[..i].to_ascii_lowercase(), &raw[i + 3..]),
            None => return Err(format!("invalid url: {raw}")),
        };
        if scheme != "http" && scheme != "https" {
            return Err(format!("unsupported scheme: {scheme}"));
        }
        let end = rest
            .find(|c| c == '/' || c == '?' || c == '#')
            .unwrap_or(rest.len());
        let auth = &rest[..end];
        let mut target = rest[end..].to_string();
        if let Some(h) = target.find('#') {
            target.truncate(h);
        }
        if target.is_empty() {
            target = "/".to_string();
        } else if target.starts_with('?') {
            target = format!("/{target}");
        }
        let hostport = match auth.rfind('@') {
            Some(i) => &auth[i + 1..],
            None => auth,
        };
        let (host, port_str) = if hostport.starts_with('[') {
            let close = hostport
                .find(']')
                .ok_or_else(|| format!("invalid url: {raw}"))?;
            let h = hostport[1..close].to_string();
            let p = hostport[close + 1..].strip_prefix(':').unwrap_or("");
            (h, p.to_string())
        } else {
            match hostport.rfind(':') {
                Some(i) => (hostport[..i].to_string(), hostport[i + 1..].to_string()),
                None => (hostport.to_string(), String::new()),
            }
        };
        if host.is_empty() {
            return Err(format!("invalid url: {raw}"));
        }
        if host.chars().any(|c| c.is_control() || c.is_whitespace())
            || target.chars().any(|c| c.is_control())
        {
            return Err(format!("invalid url: {raw}"));
        }
        let default_port = if scheme == "https" { 443 } else { 80 };
        let port = if port_str.is_empty() {
            default_port
        } else {
            port_str
                .parse::<u16>()
                .map_err(|_| format!("invalid url: {raw}"))?
        };
        Ok((scheme, host, port, target))
    }

    fn map_error(code: u32) -> String {
        if code == 12001 || code == 12002 || code == 12110 {
            format!("Timeout: WinHTTP 错误 {code}")
        } else {
            format!("OSError: WinHTTP 错误 {code}")
        }
    }

    fn parse_headers(raw: &str) -> (u16, String, String) {
        let mut lines = raw.split("\r\n");
        let status_line = lines.next().unwrap_or("");
        let mut status = 0u16;
        for part in status_line.split_whitespace() {
            if let Ok(v) = part.parse::<u16>() {
                status = v;
                break;
            }
        }
        let mut content_type = String::new();
        let mut location = String::new();
        for line in lines {
            if let Some((k, v)) = line.split_once(':') {
                let key = k.trim().to_ascii_lowercase();
                let val = v.trim().to_string();
                if key == "content-type" && content_type.is_empty() {
                    content_type = val;
                } else if key == "location" && location.is_empty() {
                    location = val;
                }
            }
        }
        (status, content_type, location)
    }

    pub fn http_get(url: &str, timeout: f64) -> Result<HttpResp, String> {
        let (scheme, host, port, target) = parse_target(url)?;
        let agent = wide(UA);
        let timeout_ms = (timeout.max(0.05) * 1000.0).min(i32::MAX as f64) as i32;
        unsafe {
            let session = WinHttpOpen(
                agent.as_ptr(),
                ACCESS_NO_PROXY,
                std::ptr::null(),
                std::ptr::null(),
                0,
            );
            if session.is_null() {
                return Err(format!("OSError: WinHttpOpen 失败（{}）", last_error()));
            }
            let session = HandleGuard(session);
            let disable: u32 = DISABLE_REDIRECTS;
            WinHttpSetOption(
                session.0,
                OPTION_DISABLE_FEATURE,
                &disable as *const u32 as *const c_void,
                4,
            );
            WinHttpSetTimeouts(session.0, timeout_ms, timeout_ms, timeout_ms, timeout_ms);
            let host_w = wide(&host);
            let connect = WinHttpConnect(session.0, host_w.as_ptr(), port, 0);
            if connect.is_null() {
                return Err(format!("OSError: WinHttpConnect 失败（{}）", last_error()));
            }
            let connect = HandleGuard(connect);
            let verb = wide("GET");
            let object = wide(&target);
            let flags = if scheme == "https" { FLAG_SECURE } else { 0 };
            let request = WinHttpOpenRequest(
                connect.0,
                verb.as_ptr(),
                object.as_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                std::ptr::null(),
                flags,
            );
            if request.is_null() {
                return Err(format!(
                    "OSError: WinHttpOpenRequest 失败（{}）",
                    last_error()
                ));
            }
            let request = HandleGuard(request);
            WinHttpSetOption(
                request.0,
                OPTION_DISABLE_FEATURE,
                &disable as *const u32 as *const c_void,
                4,
            );
            if WinHttpSendRequest(
                request.0,
                std::ptr::null(),
                0,
                std::ptr::null(),
                0,
                0,
                0,
            ) == 0
            {
                return Err(map_error(last_error()));
            }
            if WinHttpReceiveResponse(request.0, std::ptr::null_mut()) == 0 {
                return Err(map_error(last_error()));
            }
            let mut len: u32 = 0;
            WinHttpQueryHeaders(
                request.0,
                QUERY_RAW_HEADERS_CRLF,
                std::ptr::null(),
                std::ptr::null_mut(),
                &mut len,
                std::ptr::null_mut(),
            );
            let mut buf: Vec<u16> = vec![0; (len as usize / 2).max(1) + 2];
            let mut len2 = (buf.len() * 2) as u32;
            let ok = WinHttpQueryHeaders(
                request.0,
                QUERY_RAW_HEADERS_CRLF,
                std::ptr::null(),
                buf.as_mut_ptr() as *mut c_void,
                &mut len2,
                std::ptr::null_mut(),
            );
            let raw = if ok == 0 {
                String::new()
            } else {
                let take = (len2 as usize / 2).min(buf.len());
                String::from_utf16_lossy(&buf[..take])
                    .trim_end_matches('\0')
                    .to_string()
            };
            let (status, content_type, location) = parse_headers(&raw);
            let mut body: Vec<u8> = Vec::new();
            let mut chunk = vec![0u8; 65536];
            loop {
                let mut read: u32 = 0;
                if WinHttpReadData(
                    request.0,
                    chunk.as_mut_ptr() as *mut c_void,
                    chunk.len() as u32,
                    &mut read,
                ) == 0
                {
                    return Err(map_error(last_error()));
                }
                if read == 0 {
                    break;
                }
                body.extend_from_slice(&chunk[..read as usize]);
                if body.len() > DOWNLOAD_CAP {
                    break;
                }
            }
            Ok(HttpResp {
                status,
                content_type,
                body,
                location,
            })
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    static SEQ: AtomicUsize = AtomicUsize::new(0);

    fn tmp_ws(tag: &str) -> (std::path::PathBuf, Workspace) {
        let seq = SEQ.fetch_add(1, Ordering::SeqCst);
        let mut base = std::env::temp_dir();
        base.push(format!(
            "wuxing-webfetch-{tag}-{}-{seq}",
            std::process::id()
        ));
        let ws_dir = base.join("ws");
        std::fs::create_dir_all(&ws_dir).unwrap();
        let ws = Workspace::new(&ws_dir).unwrap();
        (base, ws)
    }

    fn cfg_on() -> WebFetchConfig {
        WebFetchConfig::new(true, vec![], vec![])
    }

    fn resp(status: u16, ct: &str, body: &[u8], loc: &str) -> HttpResp {
        HttpResp {
            status,
            content_type: ct.to_string(),
            body: body.to_vec(),
            location: loc.to_string(),
        }
    }

    #[test]
    fn unescape_mirrors_python_html_unescape() {
        assert_eq!(unescape_html("a &amp; b"), "a & b");
        assert_eq!(unescape_html("a &amp b"), "a & b");
        assert_eq!(unescape_html("&notit;"), "¬it;");
        assert_eq!(unescape_html("&#65;&#x41;&#X41;"), "AAA");
        assert_eq!(unescape_html("&#0;"), "\u{FFFD}");
        assert_eq!(unescape_html("&#xD800;"), "\u{FFFD}");
        assert_eq!(unescape_html("&#x110000;"), "\u{FFFD}");
        assert_eq!(unescape_html("&#1;"), "");
        assert_eq!(unescape_html("&#128;"), "€");
        assert_eq!(unescape_html("&unknown;"), "&unknown;");
        assert_eq!(unescape_html("a < b & c"), "a < b & c");
        assert_eq!(unescape_html("&#;"), "&#;");
        assert_eq!(unescape_html("&copy2024"), "©2024");
        assert_eq!(unescape_html("no-amp"), "no-amp");
    }

    #[test]
    fn html_to_text_mirrors_parser() {
        assert_eq!(
            html_to_text("<html><script>x()</script><p>Hello &amp; hi</p></html>"),
            "Hello & hi"
        );
        assert_eq!(html_to_text("<div>a</div><div>b</div>"), "a\n\nb");
        assert_eq!(html_to_text("a<br>b<br/>c"), "a\nb\nc");
        assert_eq!(html_to_text("<p>a   b\tc</p>"), "a b c");
        assert_eq!(html_to_text("<p>a</p><p></p><p></p><p>b</p>"), "a\n\nb");
        assert_eq!(html_to_text("<!-- c -->x<!doctype html>y"), "xy");
        assert_eq!(html_to_text("<a title=\"a>b\">x</a>"), "x");
        assert_eq!(html_to_text("<style>p{color:red}</style><p>ok</p>"), "ok");
        assert_eq!(html_to_text("<script><p>no</p></script>z"), "z");
        assert_eq!(html_to_text("1 < 2 &amp;&amp; 3 > 2"), "1 < 2 && 3 > 2");
        assert_eq!(html_to_text("<ul><li>a</li><li>b</li></ul>"), "a\n\nb");
    }

    #[test]
    fn to_text_handles_charset_and_types() {
        assert_eq!(to_text(b"<p>hi</p>", "text/html"), "hi");
        assert_eq!(to_text(b"plain text", "text/plain"), "plain text");
        assert_eq!(to_text(b"{\"a\": 1}", "application/json"), "{\"a\": 1}");
        assert_eq!(to_text(b"<p>x</p>", ""), "x");
        assert_eq!(
            to_text(&[0xB2, 0xE2, 0xCA, 0xD4], "text/plain; charset=gbk"),
            "测试"
        );
        assert_eq!(
            to_text(b"<p>ok</p>", "text/html; charset=\"utf-8\""),
            "ok"
        );
        assert_eq!(to_text(&[0xE9], "text/plain; charset=iso-8859-1"), "é");
    }

    #[test]
    fn url_host_and_urljoin_subset() {
        assert_eq!(
            url_host("https://user:pw@Example.COM:8443/x?y=1"),
            "example.com"
        );
        assert_eq!(url_host("http://[::1]:80/"), "::1");
        assert_eq!(url_host("https://example.com"), "example.com");
        let b = "https://example.com/a/b?x=1";
        assert_eq!(urljoin(b, "https://other.org/z"), "https://other.org/z");
        assert_eq!(urljoin(b, "//cdn.example.com/p"), "https://cdn.example.com/p");
        assert_eq!(urljoin(b, "/root"), "https://example.com/root");
        assert_eq!(urljoin(b, "c"), "https://example.com/a/c");
        assert_eq!(urljoin(b, "?q=2"), "https://example.com/a/b?q=2");
        assert_eq!(urljoin(b, "../up"), "https://example.com/up");
    }

    #[test]
    fn execute_disabled_and_param_errors() {
        let (_b, ws) = tmp_ws("disabled");
        let off = WebFetchConfig::default();
        let r = execute_with(&ws, &off, "https://example.com/", 0, |_, _| {
            panic!("must not fetch")
        });
        assert_eq!(r.status, "error");
        assert_eq!(r.error, "policy: web_fetch 未启用（web_fetch_enabled=false）");
        assert_eq!(r.tool_name, "web_fetch");
        let r = execute_with(&ws, &cfg_on(), "   ", 0, |_, _| panic!("must not fetch"));
        assert_eq!(r.error, "param: url 必填");
    }

    #[test]
    fn execute_policy_rejects_before_network() {
        let (_b, ws) = tmp_ws("policy");
        let n = AtomicUsize::new(0);
        let getter = |_u: &str, _t: f64| -> Result<HttpResp, String> {
            n.fetch_add(1, Ordering::SeqCst);
            Ok(resp(200, "text/html", b"x", ""))
        };
        let r = execute_with(&ws, &cfg_on(), "ftp://x/y", 0, &getter);
        assert_eq!(r.error, "policy: scheme not allowed: ftp");
        let r = execute_with(&ws, &cfg_on(), "http://127.0.0.1/admin", 0, &getter);
        assert_eq!(r.error, "policy: private/loopback host rejected: 127.0.0.1");
        let r = execute_with(&ws, &cfg_on(), "http://localhost:8000/a", 0, &getter);
        assert_eq!(r.error, "policy: private/loopback host rejected: localhost");
        let cfg_deny = WebFetchConfig::new(true, vec![], vec!["evil.com".to_string()]);
        let r = execute_with(&ws, &cfg_deny, "https://a.evil.com/x", 0, &getter);
        assert_eq!(r.error, "policy: domain not allowed: a.evil.com");
        let cfg_allow = WebFetchConfig::new(true, vec!["python.org".to_string()], vec![]);
        let r = execute_with(&ws, &cfg_allow, "https://example.com/x", 0, &getter);
        assert_eq!(r.error, "policy: domain not allowed: example.com");
        assert_eq!(n.load(Ordering::SeqCst), 0);
    }

    #[test]
    fn execute_redirect_hop_rechecked_and_limit() {
        let (_b, ws) = tmp_ws("redir");
        let calls = AtomicUsize::new(0);
        let getter = |_u: &str, _t: f64| -> Result<HttpResp, String> {
            let c = calls.fetch_add(1, Ordering::SeqCst);
            if c == 0 {
                Ok(resp(302, "text/html", b"", "http://127.0.0.1/steal"))
            } else {
                panic!("must not follow private redirect")
            }
        };
        let r = execute_with(&ws, &cfg_on(), "https://example.com/start", 0, &getter);
        assert_eq!(r.error, "policy: private/loopback host rejected: 127.0.0.1");
        assert_eq!(calls.load(Ordering::SeqCst), 1);

        let getter2 = |u: &str, _t: f64| -> Result<HttpResp, String> {
            if u.ends_with("/start") {
                Ok(resp(302, "text/html", b"", "/final"))
            } else {
                assert_eq!(u, "https://example.com/final");
                Ok(resp(200, "text/html; charset=utf-8", b"<p>done</p>", ""))
            }
        };
        let r = execute_with(&ws, &cfg_on(), "https://example.com/start", 0, &getter2);
        assert_eq!(r.status, "ok", "{}", r.error);
        assert_eq!(r.content, "done");

        let hops = AtomicUsize::new(0);
        let getter3 = |_u: &str, _t: f64| -> Result<HttpResp, String> {
            hops.fetch_add(1, Ordering::SeqCst);
            Ok(resp(302, "text/html", b"", "https://example.com/loop"))
        };
        let r = execute_with(&ws, &cfg_on(), "https://example.com/loop", 0, &getter3);
        assert_eq!(r.error, "fetch: too many redirects (>5)");
        assert_eq!(hops.load(Ordering::SeqCst), 6);
    }

    #[test]
    fn execute_status_and_content_type() {
        let (_b, ws) = tmp_ws("status");
        let r = execute_with(&ws, &cfg_on(), "https://example.com/x", 0, |_, _| {
            Ok(resp(404, "text/html", b"nope", ""))
        });
        assert_eq!(r.error, "fetch: http 404");
        let r = execute_with(&ws, &cfg_on(), "https://example.com/x", 0, |_, _| {
            Ok(resp(200, "application/octet-stream", b"\x00\x01", ""))
        });
        assert_eq!(
            r.error,
            "fetch: unsupported content-type: application/octet-stream"
        );
        let r = execute_with(&ws, &cfg_on(), "https://example.com/x", 0, |_, _| {
            Ok(resp(200, "", b"<p>ok</p>", ""))
        });
        assert_eq!(r.error, "fetch: unsupported content-type: (none)");
    }

    #[test]
    fn execute_download_cap_and_output_spill() {
        let (_b, ws) = tmp_ws("cap");
        let big = vec![b'A'; DOWNLOAD_CAP + 10];
        let r = execute_with(&ws, &cfg_on(), "https://example.com/x", 0, |_, _| {
            Ok(resp(200, "text/plain", &big, ""))
        });
        assert_eq!(r.status, "ok");
        // 2 MiB 下载截断 + 100k 输出截断：返回 = 100k 前缀 + G6 注记；全文落盘含下载截断注记
        assert!(r.content.starts_with("AAAA"));
        assert!(
            r.content.contains(
                "[输出超 100000 字符已截断——全文: .wuxing/truncated/000001-web_fetch.txt（用 read_file 读取）]"
            ),
            "{}",
            &r.content[r.content.len().saturating_sub(120)..]
        );
        let dumped = std::fs::read_to_string(
            ws.root.join(".wuxing/truncated/000001-web_fetch.txt"),
        )
        .unwrap();
        assert!(dumped.ends_with("\n[下载超 2 MiB 已截断]"));
        assert_eq!(
            dumped.chars().count(),
            DOWNLOAD_CAP + "\n[下载超 2 MiB 已截断]".chars().count()
        );

        let (_b2, ws2) = tmp_ws("spill");
        let r = execute_with(&ws2, &cfg_on(), "https://example.com/x", 10, |_, _| {
            Ok(resp(200, "text/plain", b"0123456789ABCDEF", ""))
        });
        assert_eq!(r.status, "ok");
        assert!(r.content.starts_with("0123456789"));
        assert!(
            r.content.contains(
                "[输出超 10 字符已截断——全文: .wuxing/truncated/000001-web_fetch.txt（用 read_file 读取）]"
            ),
            "{}",
            r.content
        );
        let dumped = std::fs::read_to_string(
            ws2.root.join(".wuxing/truncated/000001-web_fetch.txt"),
        )
        .unwrap();
        assert_eq!(dumped, "0123456789ABCDEF");
    }

    #[test]
    fn execute_getter_error_is_classified() {
        let (_b, ws) = tmp_ws("err");
        let r = execute_with(&ws, &cfg_on(), "https://example.com/x", 0, |_, _| {
            Err("Timeout: timed out".to_string())
        });
        assert_eq!(r.status, "error");
        assert_eq!(r.error, "fetch: Timeout: timed out");
    }

    #[cfg(windows)]
    #[test]
    fn http_get_winhttp_against_local_server() {
        use std::io::{Read, Write};
        use std::net::TcpListener;
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        std::thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                let mut s = stream;
                let mut buf = [0u8; 4096];
                let n = s.read(&mut buf).unwrap_or(0);
                let req = String::from_utf8_lossy(&buf[..n]).to_string();
                let path = req
                    .split_whitespace()
                    .nth(1)
                    .unwrap_or("/")
                    .to_string();
                let (head, body): (String, Vec<u8>) = match path.as_str() {
                    "/ok" => (
                        "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: 32\r\nConnection: close\r\n\r\n".into(),
                        b"<html><body><p>Hello</p></body>".to_vec(),
                    ),
                    "/redir" => (
                        "HTTP/1.1 302 Found\r\nLocation: /ok\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into(),
                        Vec::new(),
                    ),
                    _ => (
                        "HTTP/1.1 404 Not Found\r\nContent-Type: text/plain\r\nContent-Length: 4\r\nConnection: close\r\n\r\n".into(),
                        b"nope".to_vec(),
                    ),
                };
                let _ = s.write_all(head.as_bytes());
                let _ = s.write_all(&body);
                let _ = s.flush();
            }
        });
        let base = format!("http://127.0.0.1:{port}");
        let r = http_get(&format!("{base}/ok"), 5.0).unwrap();
        assert_eq!(r.status, 200);
        assert_eq!(r.content_type, "text/html; charset=utf-8");
        assert_eq!(
            String::from_utf8_lossy(&r.body),
            "<html><body><p>Hello</p></body>"
        );
        let r = http_get(&format!("{base}/redir"), 5.0).unwrap();
        assert_eq!(r.status, 302);
        assert_eq!(r.location, "/ok");
        let r = http_get(&format!("{base}/missing"), 5.0).unwrap();
        assert_eq!(r.status, 404);
        assert_eq!(r.content_type, "text/plain");
    }
}
