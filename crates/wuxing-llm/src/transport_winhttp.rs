//! WinHTTP POST/SSE 真传输（Rust 执行层 Phase 2 切片 2；仅 Windows；零新第三方依赖）。
//!
//! 镜像 `crates/wuxing-tools/src/web_fetch.rs` 的 WinHTTP FFI 封装思路：
//! - `post`：POST JSON（自定义头 + body），返回 status + body 文本；
//! - `post_sse`：继承 `HttpTransport` 默认实现（整包读取后按行切分；增量 on_delta 留后续切片）。
//!
//! 边界（见 ADR §19）：仅 Windows（非 Windows 返回可见错误）；不读系统代理
//! （`WINHTTP_ACCESS_TYPE_NO_PROXY`）；禁用自动重定向；不自动解压 gzip；
//! 响应体上限 2 MiB（超出截断）；真 provider 仅本地回环测试、不联网调外部服务。
use crate::transport::{HttpError, HttpRequest, HttpResponse, HttpTransport};

/// 响应体默认上限（2 MiB，镜像 web_fetch `DOWNLOAD_CAP`）。
pub const MAX_BODY: usize = 2 * 1024 * 1024;

/// WinHTTP 传输实现（`HttpTransport`）。
#[derive(Clone, Debug)]
pub struct WinHttpTransport {
    /// 响应体上限（字节）。
    pub max_body: usize,
}

impl Default for WinHttpTransport {
    fn default() -> Self {
        Self { max_body: MAX_BODY }
    }
}

impl WinHttpTransport {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn with_max_body(max_body: usize) -> Self {
        Self { max_body }
    }
}

impl HttpTransport for WinHttpTransport {
    fn post(&self, req: &HttpRequest) -> Result<HttpResponse, HttpError> {
        post_impl(req, self.max_body)
    }
}

#[cfg(windows)]
fn post_impl(req: &HttpRequest, max_body: usize) -> Result<HttpResponse, HttpError> {
    winhttp::post(req, max_body)
}

#[cfg(not(windows))]
fn post_impl(_req: &HttpRequest, _max_body: usize) -> Result<HttpResponse, HttpError> {
    Err(HttpError::new("WinHTTP 传输仅支持 Windows（B9 先 Windows）"))
}

/// URL 解析：`(scheme, host, port, target)`（镜像 web_fetch `parse_target`）。
pub fn parse_target(url: &str) -> Result<(String, String, u16, String), String> {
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

/// 组装 WinHTTP 额外请求头（`K: V\r\n`；空 → 空串）。
pub fn build_headers_block(headers: &[(String, String)]) -> String {
    let mut out = String::new();
    for (k, v) in headers {
        let key = k.trim();
        if key.is_empty() {
            continue;
        }
        out.push_str(key);
        out.push_str(": ");
        out.push_str(v.trim());
        out.push_str("\r\n");
    }
    out
}

#[cfg(windows)]
mod winhttp {
    use super::{build_headers_block, parse_target};
    use crate::transport::{HttpError, HttpRequest, HttpResponse};
    use std::ffi::c_void;

    type Handle = *mut c_void;

    const ACCESS_NO_PROXY: u32 = 1;
    const OPTION_DISABLE_FEATURE: u32 = 63;
    const DISABLE_REDIRECTS: u32 = 0x2;
    const FLAG_SECURE: u32 = 0x0080_0000;
    const QUERY_STATUS_CODE: u32 = 19;
    const QUERY_FLAG_NUMBER: u32 = 0x2000_0000;
    const AGENT: &str = "wuxing-llm/0.1";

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
            headers_len: i32,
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

    fn last_error() -> u32 {
        std::io::Error::last_os_error()
            .raw_os_error()
            .unwrap_or(0) as u32
    }

    fn map_error(code: u32) -> String {
        if code == 12001 || code == 12002 || code == 12110 {
            format!("Timeout: WinHTTP 错误 {code}")
        } else {
            format!("OSError: WinHTTP 错误 {code}")
        }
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

    pub fn post(req: &HttpRequest, max_body: usize) -> Result<HttpResponse, HttpError> {
        let (scheme, host, port, target) =
            parse_target(&req.url).map_err(HttpError::new)?;
        let body_bytes = serde_json::to_vec(&req.body)
            .map_err(|e| HttpError::new(format!("请求体序列化失败：{e}")))?;
        let headers_block = build_headers_block(&req.headers);
        let agent = wide(AGENT);
        let timeout_ms = req.timeout_ms.max(1).min(i32::MAX as u64) as i32;
        unsafe {
            let session = WinHttpOpen(
                agent.as_ptr(),
                ACCESS_NO_PROXY,
                std::ptr::null(),
                std::ptr::null(),
                0,
            );
            if session.is_null() {
                return Err(HttpError::new(format!(
                    "OSError: WinHttpOpen 失败（{}）",
                    last_error()
                )));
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
                return Err(HttpError::new(format!(
                    "OSError: WinHttpConnect 失败（{}）",
                    last_error()
                )));
            }
            let connect = HandleGuard(connect);
            let verb = wide("POST");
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
                return Err(HttpError::new(format!(
                    "OSError: WinHttpOpenRequest 失败（{}）",
                    last_error()
                )));
            }
            let request = HandleGuard(request);
            WinHttpSetOption(
                request.0,
                OPTION_DISABLE_FEATURE,
                &disable as *const u32 as *const c_void,
                4,
            );
            let headers_w = wide(&headers_block);
            let headers_ptr = if headers_block.is_empty() {
                std::ptr::null()
            } else {
                headers_w.as_ptr()
            };
            let headers_len = if headers_block.is_empty() { 0 } else { -1 };
            if WinHttpSendRequest(
                request.0,
                headers_ptr,
                headers_len,
                body_bytes.as_ptr() as *const c_void,
                body_bytes.len() as u32,
                body_bytes.len() as u32,
                0,
            ) == 0
            {
                return Err(HttpError::new(map_error(last_error())));
            }
            if WinHttpReceiveResponse(request.0, std::ptr::null_mut()) == 0 {
                return Err(HttpError::new(map_error(last_error())));
            }
            let mut status: u32 = 0;
            let mut len: u32 = 4;
            let ok = WinHttpQueryHeaders(
                request.0,
                QUERY_STATUS_CODE | QUERY_FLAG_NUMBER,
                std::ptr::null(),
                &mut status as *mut u32 as *mut c_void,
                &mut len,
                std::ptr::null_mut(),
            );
            if ok == 0 {
                return Err(HttpError::new(format!(
                    "OSError: WinHttpQueryHeaders 失败（{}）",
                    last_error()
                )));
            }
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
                    return Err(HttpError::new(map_error(last_error())));
                }
                if read == 0 {
                    break;
                }
                body.extend_from_slice(&chunk[..read as usize]);
                if body.len() >= max_body {
                    body.truncate(max_body);
                    break;
                }
            }
            Ok(HttpResponse {
                status: status as u16,
                body: String::from_utf8_lossy(&body).to_string(),
            })
        }
    }
}
