//! wasmtime 宿主内核：组件编译 / 条件 linker / 能力导入实现 / epoch 超时 / StoreLimits。
//!
//! 无 ambient authority：只按 manifest 已声明的能力把 host 接口加入 linker；
//! 未声明的能力接口既不加入 linker，宿主函数本身也会二次检查 manifest。
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use wasmtime::component::{Component, HasSelf, Linker};
use wasmtime::{Config, Engine, Store, StoreLimits, StoreLimitsBuilder};

use crate::manifest::Manifest;
use crate::trace::{TraceEvent, EXTENSION_LOG};

/// 宿主 bindgen 绑定（聚合 world `extension-host`，仅宿主侧使用）。
pub mod abi {
    wasmtime::component::bindgen!({
        path: "wit",
        world: "extension-host",
    });
}

pub use abi::exports::wuxing::extension::guest::Op;

/// WASM 日志单行上限（字符）。
pub const LOG_MESSAGE_MAX_CHARS: usize = 4096;

/// 宿主配置（超时 / 内存 / 载荷上限；契约 §8 建议默认值）。
#[derive(Clone, Copy, Debug)]
pub struct HostConfig {
    /// 单次调用超时（ms；`extension_call_timeout_ms`）。
    pub call_timeout_ms: u64,
    /// StoreLimits 内存上限（默认 64 MiB）。
    pub memory_limit_bytes: usize,
    /// `dispatch` payload 上限（默认 1 MiB）。
    pub max_payload_bytes: usize,
    /// `dispatch` 返回上限（默认 1 MiB）。
    pub max_result_bytes: usize,
    /// `fs.read` 文件 / `fs.write` 内容上限（默认 1 MiB）。
    pub fs_max_bytes: usize,
}

impl Default for HostConfig {
    fn default() -> Self {
        Self {
            call_timeout_ms: 5000,
            memory_limit_bytes: 64 << 20,
            max_payload_bytes: 1 << 20,
            max_result_bytes: 1 << 20,
            fs_max_bytes: 1 << 20,
        }
    }
}

/// `exec` 能力返回（对应 WIT `exec-result`）。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ExecOutput {
    pub status: u32,
    pub output: String,
}

/// 宿主服务 trait：`net.http` / `exec` 由执行层（wuxing-tools / 沙箱）实现，
/// 扩展宿主自身不 import engine（契约 §3/§9）。
pub trait HostServices: Send {
    /// `net.http`：宿主已校验 manifest 主机白名单；实现方须再过 web_policy
    /// （私网硬拒 + 主机白名单 + 逐跳复检）。
    fn http_get(
        &mut self,
        ext: &str,
        url: &str,
        allowed_hosts: &[String],
    ) -> Result<String, String>;

    /// `exec`：实现方走 白名单 → danger_guard → permissions → 沙箱。
    fn exec(
        &mut self,
        ext: &str,
        command: &str,
        timeout_ms: u32,
    ) -> Result<ExecOutput, String>;
}

/// 共享宿主服务句柄（可注入测试实现 / 真实执行层实现）。
pub type SharedServices = Arc<Mutex<dyn HostServices>>;

/// 默认服务：拒绝全部 http / exec（未接线真实服务时的 fail-closed 默认）。
pub struct DenyServices;

impl HostServices for DenyServices {
    fn http_get(
        &mut self,
        _ext: &str,
        url: &str,
        _allowed_hosts: &[String],
    ) -> Result<String, String> {
        Err(format!("net.http 能力未接入宿主服务：{url}"))
    }

    fn exec(
        &mut self,
        _ext: &str,
        command: &str,
        _timeout_ms: u32,
    ) -> Result<ExecOutput, String> {
        Err(format!("exec 能力未接入宿主服务：{command}"))
    }
}

/// 默认共享服务（`DenyServices`）。
pub fn deny_services() -> SharedServices {
    Arc::new(Mutex::new(DenyServices))
}

/// 每个扩展实例的 store 数据：能力上下文 + trace 收集 + 资源限制。
pub struct HostState {
    pub(crate) limits: StoreLimits,
    pub ext_name: String,
    pub ext_dir: PathBuf,
    pub manifest: Manifest,
    pub config: HostConfig,
    pub services: SharedServices,
    pub trace: Vec<TraceEvent>,
}

impl HostState {
    pub fn new(
        ext_name: &str,
        ext_dir: PathBuf,
        manifest: Manifest,
        config: HostConfig,
        services: SharedServices,
    ) -> Self {
        let limits = StoreLimitsBuilder::new()
            .memory_size(config.memory_limit_bytes)
            .build();
        Self {
            limits,
            ext_name: ext_name.to_string(),
            ext_dir,
            manifest,
            config,
            services,
            trace: Vec::new(),
        }
    }

    fn fs_read_impl(&self, rel: &str) -> Result<String, String> {
        let roots = &self.manifest.capabilities.fs_read_roots;
        if roots.is_empty() {
            return Err("fs.read 未声明".to_string());
        }
        let path = jailed_read_path(&self.ext_dir, roots, rel)?;
        let meta = std::fs::metadata(&path).map_err(|e| format!("读取失败：{e}"))?;
        if meta.len() > self.config.fs_max_bytes as u64 {
            return Err(format!(
                "文件超过 {} 字节上限",
                self.config.fs_max_bytes
            ));
        }
        let bytes = std::fs::read(&path).map_err(|e| format!("读取失败：{e}"))?;
        String::from_utf8(bytes).map_err(|_| "文件不是合法 UTF-8 文本".to_string())
    }

    fn fs_write_impl(&self, rel: &str, content: &str) -> Result<u32, String> {
        let roots = &self.manifest.capabilities.fs_write_roots;
        if roots.is_empty() {
            return Err("fs.write 未声明".to_string());
        }
        if content.len() > self.config.fs_max_bytes {
            return Err(format!(
                "写入内容超过 {} 字节上限",
                self.config.fs_max_bytes
            ));
        }
        let path = jailed_write_path(&self.ext_dir, roots, rel)?;
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).map_err(|e| format!("创建目录失败：{e}"))?;
        }
        std::fs::write(&path, content).map_err(|e| format!("写入失败：{e}"))?;
        Ok(content.len() as u32)
    }

    fn http_get_impl(&self, url: &str) -> Result<String, String> {
        let hosts = &self.manifest.capabilities.net_http_hosts;
        if hosts.is_empty() {
            return Err("net.http 未声明".to_string());
        }
        let host = url_host(url).ok_or_else(|| format!("非法 URL：{url}"))?;
        if !hosts.iter().any(|h| h == &host) {
            return Err(format!("主机不在白名单：{host}"));
        }
        let mut services = self
            .services
            .lock()
            .map_err(|_| "宿主服务锁已中毒".to_string())?;
        services.http_get(&self.ext_name, url, hosts)
    }

    fn exec_impl(&self, command: &str, timeout_ms: u32) -> Result<ExecOutput, String> {
        if !self.manifest.capabilities.exec {
            return Err("exec 未声明".to_string());
        }
        let mut services = self
            .services
            .lock()
            .map_err(|_| "宿主服务锁已中毒".to_string())?;
        services.exec(&self.ext_name, command, timeout_ms)
    }

    fn env_get_impl(&self, key: &str) -> Result<String, String> {
        if !self
            .manifest
            .capabilities
            .env_read
            .iter()
            .any(|k| k == key)
        {
            return Err(format!("env.read 未声明：{key}"));
        }
        std::env::var(key).map_err(|_| format!("环境变量不存在：{key}"))
    }
}

impl abi::wuxing::extension::log::Host for HostState {
    fn log(&mut self, level: String, message: String) {
        let msg: String = message.chars().take(LOG_MESSAGE_MAX_CHARS).collect();
        self.trace.push(
            TraceEvent::new(EXTENSION_LOG, &self.ext_name)
                .with("level", level)
                .with("msg", msg),
        );
    }
}

impl abi::wuxing::extension::clock::Host for HostState {
    fn now_ms(&mut self) -> u64 {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0)
    }
}

impl abi::wuxing::extension::fs_read::Host for HostState {
    fn read(&mut self, path: String) -> Result<String, String> {
        self.fs_read_impl(&path)
    }
}

impl abi::wuxing::extension::fs_write::Host for HostState {
    fn write(&mut self, path: String, content: String) -> Result<u32, String> {
        self.fs_write_impl(&path, &content)
    }
}

impl abi::wuxing::extension::http::Host for HostState {
    fn get(&mut self, url: String) -> Result<String, String> {
        self.http_get_impl(&url)
    }
}

impl abi::wuxing::extension::exec::Host for HostState {
    fn run(
        &mut self,
        command: String,
        timeout_ms: u32,
    ) -> Result<abi::wuxing::extension::exec::ExecResult, String> {
        let out = self.exec_impl(&command, timeout_ms)?;
        Ok(abi::wuxing::extension::exec::ExecResult {
            status: out.status,
            output: out.output,
        })
    }
}

impl abi::wuxing::extension::env_read::Host for HostState {
    fn get(&mut self, key: String) -> Result<String, String> {
        self.env_get_impl(&key)
    }
}

// ───────────────────── 组件 / engine / linker ─────────────────────

/// 创建 wasmtime 引擎（component model + epoch 中断；不启 WASI）。
pub fn build_engine() -> Result<Engine, String> {
    let mut cfg = Config::new();
    cfg.epoch_interruption(true);
    cfg.wasm_component_model(true);
    Engine::new(&cfg).map_err(|e| format!("wasmtime 引擎创建失败：{e}"))
}

/// 编译 WASM 组件（失败 → 文本原因）。
pub fn compile_component(engine: &Engine, wasm: &[u8]) -> Result<Component, String> {
    Component::new(engine, wasm).map_err(|e| format!("组件编译失败：{e}"))
}

/// 组件声明的宿主导入接口 id 列表（静态对拍用；不执行扩展代码）。
pub fn component_imports(engine: &Engine, component: &Component) -> Vec<String> {
    component
        .component_type()
        .imports(engine)
        .map(|(name, _)| name.to_string())
        .collect()
}

/// 按 manifest 已声明能力构建 linker：`log`/`clock` 常开；能力接口仅在声明时加入。
pub fn build_linker(engine: &Engine, manifest: &Manifest) -> Result<Linker<HostState>, String> {
    let mut linker: Linker<HostState> = Linker::new(engine);
    let add_err = |what: &str, e: wasmtime::Error| format!("链接 {what} 接口失败：{e}");
    abi::wuxing::extension::log::add_to_linker::<_, HasSelf<_>>(&mut linker, |h: &mut HostState| h)
        .map_err(|e| add_err("log", e))?;
    abi::wuxing::extension::clock::add_to_linker::<_, HasSelf<_>>(
        &mut linker,
        |h: &mut HostState| h,
    )
    .map_err(|e| add_err("clock", e))?;
    for cap in manifest.capability_ids() {
        match cap {
            "fs.read" => abi::wuxing::extension::fs_read::add_to_linker::<_, HasSelf<_>>(
                &mut linker,
                |h: &mut HostState| h,
            )
            .map_err(|e| add_err("fs-read", e))?,
            "fs.write" => abi::wuxing::extension::fs_write::add_to_linker::<_, HasSelf<_>>(
                &mut linker,
                |h: &mut HostState| h,
            )
            .map_err(|e| add_err("fs-write", e))?,
            "net.http" => abi::wuxing::extension::http::add_to_linker::<_, HasSelf<_>>(
                &mut linker,
                |h: &mut HostState| h,
            )
            .map_err(|e| add_err("http", e))?,
            "exec" => abi::wuxing::extension::exec::add_to_linker::<_, HasSelf<_>>(
                &mut linker,
                |h: &mut HostState| h,
            )
            .map_err(|e| add_err("exec", e))?,
            "env.read" => abi::wuxing::extension::env_read::add_to_linker::<_, HasSelf<_>>(
                &mut linker,
                |h: &mut HostState| h,
            )
            .map_err(|e| add_err("env-read", e))?,
            _ => {}
        }
    }
    Ok(linker)
}

/// 已加载的扩展实例（单线程串行调用；Component Model 实例非线程安全）。
pub struct LoadedExtension {
    pub name: String,
    pub path: PathBuf,
    pub manifest: Manifest,
    pub(crate) store: Store<HostState>,
    pub(crate) world: abi::ExtensionHost,
}

/// 调用失败分类（超时 / trap / guest err / 上限）。
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum CallError {
    Timeout(u64),
    Trap(String),
    Guest(String),
    PayloadTooLarge(usize),
    ResultTooLarge(usize),
}

impl CallError {
    pub fn message(&self) -> String {
        match self {
            CallError::Timeout(ms) => format!("扩展调用超时（{ms} ms）"),
            CallError::Trap(m) => format!("扩展实例异常：{m}"),
            CallError::Guest(m) => m.clone(),
            CallError::PayloadTooLarge(limit) => format!("载荷超过 {limit} 字节上限"),
            CallError::ResultTooLarge(limit) => format!("返回超过 {limit} 字节上限"),
        }
    }
}

impl LoadedExtension {
    /// 初始化 epoch 截止时间（每次调用前重置为 1 tick）。
    pub(crate) fn set_deadline(&mut self) {
        self.store.set_epoch_deadline(1);
    }

    /// 取走调用期间累积的宿主 trace（`extension_log` 等）。
    pub(crate) fn take_trace(&mut self) -> Vec<TraceEvent> {
        std::mem::take(&mut self.store.data_mut().trace)
    }

    /// 带 epoch 超时的通用调用包装（计时线程到点触发 `increment_epoch`）。
    pub(crate) fn with_timeout<T>(
        &mut self,
        f: impl FnOnce(&mut Store<HostState>, &abi::ExtensionHost) -> T,
    ) -> (T, bool) {
        let timeout_ms = self.store.data().config.call_timeout_ms.max(1);
        let engine = self.store.engine().clone();
        let fired = Arc::new(AtomicBool::new(false));
        let done = Arc::new(AtomicBool::new(false));
        let fired_t = fired.clone();
        let done_t = done.clone();
        self.set_deadline();
        let handle = std::thread::spawn(move || {
            let start = Instant::now();
            let dur = Duration::from_millis(timeout_ms);
            while !done_t.load(Ordering::SeqCst) {
                if start.elapsed() >= dur {
                    fired_t.store(true, Ordering::SeqCst);
                    engine.increment_epoch();
                    break;
                }
                std::thread::sleep(Duration::from_millis(1));
            }
        });
        let out = f(&mut self.store, &self.world);
        done.store(true, Ordering::SeqCst);
        let _ = handle.join();
        (out, fired.load(Ordering::SeqCst))
    }

    /// 调用 `api-version()`（握手；返回 guest 版本字符串）。
    pub(crate) fn call_api_version(&mut self) -> Result<String, CallError> {
        let (res, fired) = self.with_timeout(|store, world| {
            world.wuxing_extension_guest().call_api_version(store)
        });
        if fired {
            return Err(CallError::Timeout(
                self.store.data().config.call_timeout_ms,
            ));
        }
        res.map_err(|e| CallError::Trap(e.to_string()))
    }

    /// 调用 `register()`（返回注册描述 JSON；guest err → CallError::Guest）。
    pub(crate) fn call_register(&mut self) -> Result<String, CallError> {
        let (res, fired) = self.with_timeout(|store, world| {
            world.wuxing_extension_guest().call_register(store)
        });
        if fired {
            return Err(CallError::Timeout(
                self.store.data().config.call_timeout_ms,
            ));
        }
        match res {
            Err(e) => Err(CallError::Trap(e.to_string())),
            Ok(Err(msg)) => Err(CallError::Guest(msg)),
            Ok(Ok(raw)) => Ok(raw),
        }
    }

    /// 调用 `dispatch(op, payload)`（含载荷/返回上限与 epoch 超时）。
    pub(crate) fn call_dispatch(&mut self, op: Op, payload: &str) -> Result<String, CallError> {
        let cfg = self.store.data().config;
        if payload.len() > cfg.max_payload_bytes {
            return Err(CallError::PayloadTooLarge(cfg.max_payload_bytes));
        }
        let (res, fired) = self.with_timeout(|store, world| {
            world.wuxing_extension_guest().call_dispatch(store, op, payload)
        });
        if fired {
            return Err(CallError::Timeout(cfg.call_timeout_ms));
        }
        match res {
            Err(e) => Err(CallError::Trap(e.to_string())),
            Ok(Err(msg)) => Err(CallError::Guest(msg)),
            Ok(Ok(s)) => {
                if s.len() > cfg.max_result_bytes {
                    return Err(CallError::ResultTooLarge(cfg.max_result_bytes));
                }
                Ok(s)
            }
        }
    }
}

// ───────────────────── 能力实现辅助（纯函数） ─────────────────────

/// 路径字面量 jail 检查：拒绝绝对路径 / 盘符 / `..`；必须落在某个根内。
fn normalize_rel(rel: &str) -> Result<Vec<String>, String> {
    if rel.trim().is_empty() {
        return Err("路径不能为空".to_string());
    }
    let bytes = rel.as_bytes();
    if rel.starts_with('/') || rel.starts_with('\\') {
        return Err(format!("越界路径：{rel}"));
    }
    if bytes.len() >= 2 && bytes[1] == b':' {
        return Err(format!("越界路径：{rel}"));
    }
    let mut out = Vec::new();
    for seg in rel.split(['/', '\\']) {
        match seg {
            "" | "." => {}
            ".." => return Err(format!("越界路径：{rel}")),
            other => out.push(other.to_string()),
        }
    }
    if out.is_empty() {
        return Err(format!("越界路径：{rel}"));
    }
    Ok(out)
}

fn lexical_under_root(ext_dir: &Path, roots: &[String], rel: &str) -> Result<(PathBuf, PathBuf), String> {
    let segs = normalize_rel(rel)?;
    let candidate = ext_dir.join(segs.join(std::path::MAIN_SEPARATOR_STR));
    for root in roots {
        let root_dir = ext_dir.join(root);
        if candidate.starts_with(&root_dir) {
            return Ok((candidate, root_dir));
        }
    }
    Err(format!("越界路径：{rel}"))
}

fn jailed_read_path(ext_dir: &Path, roots: &[String], rel: &str) -> Result<PathBuf, String> {
    let (candidate, root_dir) = lexical_under_root(ext_dir, roots, rel)?;
    let real = std::fs::canonicalize(&candidate).map_err(|e| format!("读取失败：{e}"))?;
    let real_root = std::fs::canonicalize(&root_dir).map_err(|e| format!("读取失败：{e}"))?;
    if !real.starts_with(&real_root) {
        return Err(format!("越界路径：{rel}"));
    }
    Ok(real)
}

fn jailed_write_path(ext_dir: &Path, roots: &[String], rel: &str) -> Result<PathBuf, String> {
    let (candidate, root_dir) = lexical_under_root(ext_dir, roots, rel)?;
    let parent = candidate
        .parent()
        .ok_or_else(|| format!("越界路径：{rel}"))?
        .to_path_buf();
    std::fs::create_dir_all(&parent).map_err(|e| format!("创建目录失败：{e}"))?;
    let real_parent = std::fs::canonicalize(&parent).map_err(|e| format!("写入失败：{e}"))?;
    let real_root = std::fs::canonicalize(&root_dir).map_err(|e| format!("写入失败：{e}"))?;
    if !real_parent.starts_with(&real_root) {
        return Err(format!("越界路径：{rel}"));
    }
    Ok(candidate)
}

/// 从 URL 提取小写主机名（去端口/尾点；无主机 → None）。
pub fn url_host(url: &str) -> Option<String> {
    let rest = url.split_once("://")?.1;
    let authority = rest
        .split(['/', '?', '#'])
        .next()
        .unwrap_or_default();
    let hostport = authority.rsplit('@').next().unwrap_or(authority);
    let host = if let Some(stripped) = hostport.strip_prefix('[') {
        stripped.split(']').next()?.to_string()
    } else {
        hostport.split(':').next()?.to_string()
    };
    let host = host.trim().to_lowercase();
    let host = host.trim_end_matches('.').to_string();
    if host.is_empty() {
        None
    } else {
        Some(host)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn url_host_parsing() {
        assert_eq!(url_host("https://API.Example.com:8443/x?y=1").as_deref(), Some("api.example.com"));
        assert_eq!(url_host("http://user:pw@example.org./p").as_deref(), Some("example.org"));
        assert_eq!(url_host("http://[::1]:80/").as_deref(), Some("::1"));
        assert_eq!(url_host("not a url"), None);
    }

    #[test]
    fn normalize_rel_rejects_escapes() {
        assert!(normalize_rel("../x").is_err());
        assert!(normalize_rel("a/../b").is_err());
        assert!(normalize_rel("/abs").is_err());
        assert!(normalize_rel("C:/x").is_err());
        assert!(normalize_rel("").is_err());
        assert_eq!(normalize_rel("data/a.txt").unwrap(), vec!["data", "a.txt"]);
    }

    use crate::manifest::Manifest;

    struct FakeServices {
        calls: Arc<Mutex<Vec<String>>>,
    }

    impl HostServices for FakeServices {
        fn http_get(
            &mut self,
            ext: &str,
            url: &str,
            hosts: &[String],
        ) -> Result<String, String> {
            self.calls
                .lock()
                .unwrap()
                .push(format!("http:{ext}:{url}:{}", hosts.join(",")));
            Ok(format!("body:{url}"))
        }

        fn exec(
            &mut self,
            ext: &str,
            command: &str,
            timeout_ms: u32,
        ) -> Result<ExecOutput, String> {
            self.calls
                .lock()
                .unwrap()
                .push(format!("exec:{ext}:{command}:{timeout_ms}"));
            Ok(ExecOutput {
                status: 0,
                output: format!("out:{command}"),
            })
        }
    }

    const FULL_MANIFEST: &str = r#"
name = "x"
version = "1.0.0"
api_version = "wuxing:extension@1"

[capabilities]
fs_read_roots = ["data"]
fs_write_roots = ["out"]
net_http_hosts = ["api.example.com"]
exec = true
env_read = ["WUXING_UNIT_ENV"]
"#;

    const NO_CAP_MANIFEST: &str = "name = \"x\"\nversion = \"1.0.0\"\napi_version = \"wuxing:extension@1\"\n";

    fn tmp_dir(tag: &str) -> PathBuf {
        static N: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
        let p = std::env::temp_dir().join(format!(
            "wuxing-ext-host-unit-{}-{}-{}",
            std::process::id(),
            tag,
            N.fetch_add(1, Ordering::SeqCst)
        ));
        std::fs::create_dir_all(&p).unwrap();
        p
    }

    fn make_state(
        dir: &Path,
        manifest: Manifest,
        config: HostConfig,
        services: SharedServices,
    ) -> HostState {
        HostState::new("x", dir.to_path_buf(), manifest, config, services)
    }

    #[test]
    fn fs_read_and_write_jail() {
        let dir = tmp_dir("fs");
        let manifest = Manifest::parse(FULL_MANIFEST).unwrap();
        let calls = Arc::new(Mutex::new(Vec::new()));
        let services: SharedServices = Arc::new(Mutex::new(FakeServices { calls }));
        let cfg = HostConfig {
            fs_max_bytes: 10,
            ..HostConfig::default()
        };
        let state = make_state(&dir, manifest, cfg, services);
        std::fs::create_dir_all(dir.join("data")).unwrap();
        std::fs::write(dir.join("data").join("a.txt"), "hello").unwrap();
        assert_eq!(state.fs_read_impl("data/a.txt").unwrap(), "hello");
        assert!(state.fs_read_impl("../x").unwrap_err().contains("越界"));
        assert!(state.fs_read_impl("out/a.txt").unwrap_err().contains("越界"));
        // 超限
        std::fs::write(dir.join("data").join("big.txt"), "01234567890").unwrap();
        assert!(state.fs_read_impl("data/big.txt").unwrap_err().contains("上限"));
        // 写入：根内 ok + 创建父目录
        let n = state.fs_write_impl("out/sub/b.txt", "abc").unwrap();
        assert_eq!(n, 3);
        assert_eq!(std::fs::read_to_string(dir.join("out").join("sub").join("b.txt")).unwrap(), "abc");
        assert!(state.fs_write_impl("out/../evil.txt", "x").unwrap_err().contains("越界"));
        assert!(state.fs_write_impl("data/a.txt", "x").unwrap_err().contains("越界"));
        assert!(state.fs_write_impl("out/big.txt", "01234567890").unwrap_err().contains("上限"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn http_and_exec_delegate_and_gate() {
        let dir = tmp_dir("services");
        let calls = Arc::new(Mutex::new(Vec::new()));
        let services: SharedServices = Arc::new(Mutex::new(FakeServices {
            calls: calls.clone(),
        }));
        let manifest = Manifest::parse(FULL_MANIFEST).unwrap();
        let state = make_state(&dir, manifest, HostConfig::default(), services);
        // http：白名单命中 → 委托服务（传 allowed_hosts）
        assert_eq!(
            state.http_get_impl("https://API.Example.com/v").unwrap(),
            "body:https://API.Example.com/v"
        );
        assert_eq!(
            calls.lock().unwrap().as_slice(),
            &["http:x:https://API.Example.com/v:api.example.com".to_string()]
        );
        // 非白名单 → 拒（不调用服务）
        let err = state.http_get_impl("https://evil.com/").unwrap_err();
        assert!(err.contains("主机不在白名单"), "{err}");
        assert_eq!(calls.lock().unwrap().len(), 1);
        // exec：委托服务
        let out = state.exec_impl("echo hi", 100).unwrap();
        assert_eq!(out.status, 0);
        assert_eq!(out.output, "out:echo hi");
        assert_eq!(calls.lock().unwrap().len(), 2);

        // 未声明能力 → 二次检查拒绝
        let no_cap = Manifest::parse(NO_CAP_MANIFEST).unwrap();
        let state2 = make_state(&dir, no_cap, HostConfig::default(), Arc::new(Mutex::new(FakeServices { calls: calls.clone() })));
        assert!(state2.http_get_impl("https://api.example.com/").unwrap_err().contains("net.http 未声明"));
        assert!(state2.exec_impl("echo", 1).unwrap_err().contains("exec 未声明"));
        assert!(state2.fs_read_impl("data/a.txt").unwrap_err().contains("fs.read 未声明"));
        assert!(state2.fs_write_impl("out/a", "x").unwrap_err().contains("fs.write 未声明"));
        assert!(state2.env_get_impl("WUXING_UNIT_ENV").unwrap_err().contains("env.read 未声明"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn env_read_only_allowed_keys() {
        let dir = tmp_dir("env");
        std::env::set_var("WUXING_UNIT_ENV", "v1");
        let manifest = Manifest::parse(FULL_MANIFEST).unwrap();
        let services = deny_services();
        let state = make_state(&dir, manifest, HostConfig::default(), services);
        assert_eq!(state.env_get_impl("WUXING_UNIT_ENV").unwrap(), "v1");
        assert!(state.env_get_impl("PATH").unwrap_err().contains("env.read 未声明：PATH"));
        let _ = std::env::remove_var("WUXING_UNIT_ENV");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn linker_without_declared_capability_fails_instantiation() {
        // 纵深防御：静态对拍之外，未声明能力不加入 linker → 实例化必须失败。
        let engine = build_engine().unwrap();
        let wasm = std::fs::read(
            Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/wasm/demo.wasm"),
        )
        .expect("demo fixture 缺失（先运行 python -m scripts.build_ext_fixtures）");
        let component = compile_component(&engine, &wasm).unwrap();
        let no_cap = Manifest::parse(NO_CAP_MANIFEST).unwrap();
        let linker = build_linker(&engine, &no_cap).unwrap();
        let state = HostState::new("demo", PathBuf::from("."), no_cap, HostConfig::default(), deny_services());
        let mut store = Store::new(&engine, state);
        store.limiter(|h: &mut HostState| &mut h.limits);
        let res = abi::ExtensionHost::instantiate(&mut store, &component, &linker);
        assert!(res.is_err(), "未提供 fs-read 接口时实例化必须失败");
    }
}
