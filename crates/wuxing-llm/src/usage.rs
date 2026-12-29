//! usage 标准化 / 汇总（镜像 `wuxing/usage_tracker.py` + `BaseLlmProvider._record_usage`）
//! 与线程局部调用段（并发隔离）。
use std::cell::RefCell;
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;

use serde_json::{Map, Value};

/// 单次成功调用的标准化 usage。
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct UsageRecord {
    pub input: i64,
    pub output: i64,
    pub cache_read: i64,
    pub cache_write: i64,
    pub cache_miss: Option<i64>,
    pub reasoning_tokens: Option<i64>,
}

impl UsageRecord {
    /// 镜像 Python dict 形态：可选键仅在出现时输出。
    pub fn to_json(&self) -> Value {
        let mut m = Map::new();
        m.insert("input".into(), Value::from(self.input));
        m.insert("output".into(), Value::from(self.output));
        m.insert("cache_read".into(), Value::from(self.cache_read));
        m.insert("cache_write".into(), Value::from(self.cache_write));
        if let Some(v) = self.cache_miss {
            m.insert("cache_miss".into(), Value::from(v));
        }
        if let Some(v) = self.reasoning_tokens {
            m.insert("reasoning_tokens".into(), Value::from(v));
        }
        Value::Object(m)
    }

    /// 从 JSON dict 归一（缺省 0；可选键保留）。
    pub fn from_json(v: &Value) -> Self {
        let get = |k: &str| v.get(k).and_then(py_int);
        Self {
            input: get("input").unwrap_or(0),
            output: get("output").unwrap_or(0),
            cache_read: get("cache_read").unwrap_or(0),
            cache_write: get("cache_write").unwrap_or(0),
            cache_miss: v.get("cache_miss").and_then(py_int),
            reasoning_tokens: v.get("reasoning_tokens").and_then(py_int),
        }
    }
}

/// Python `int(x)` 语义的容错近似（失败 → None）。
fn py_int(v: &Value) -> Option<i64> {
    match v {
        Value::Null => None,
        Value::Bool(b) => Some(if *b { 1 } else { 0 }),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Some(i)
            } else {
                n.as_f64().filter(|f| f.is_finite()).map(|f| f.trunc() as i64)
            }
        }
        Value::String(s) => s.trim().parse::<i64>().ok(),
        _ => None,
    }
}

/// 镜像 `BaseLlmProvider._record_usage`：容错标准化（缺失/非法 → 0，可选字段非法跳过）。
pub fn normalize_usage(usage: Option<&Value>) -> UsageRecord {
    let mut rec = UsageRecord::default();
    if let Some(Value::Object(m)) = usage {
        let core = |k: &str| -> i64 {
            match m.get(k) {
                None | Some(Value::Null) => 0,
                Some(v) => py_int(v).unwrap_or(0),
            }
        };
        rec.input = core("input");
        rec.output = core("output");
        rec.cache_read = core("cache_read");
        rec.cache_write = core("cache_write");
        if let Some(v) = m.get("cache_miss") {
            if !v.is_null() {
                rec.cache_miss = py_int(v);
            }
        }
        if let Some(v) = m.get("reasoning_tokens") {
            if !v.is_null() {
                rec.reasoning_tokens = py_int(v);
            }
        }
    }
    rec
}

// 线程局部段：provider id → 本线程调用序列 / 最近一次推理文本。
thread_local! {
    static TL_USAGE: RefCell<HashMap<u64, Vec<UsageRecord>>> = RefCell::new(HashMap::new());
    static TL_REASONING: RefCell<HashMap<u64, String>> = RefCell::new(HashMap::new());
}

static NEXT_PROVIDER_ID: AtomicU64 = AtomicU64::new(1);

/// provider 记账状态（call_count / usage_history / thread-local 段 / reasoning）。
pub struct ProviderState {
    id: u64,
    call_count: AtomicU64,
    usage_history: Mutex<Vec<UsageRecord>>,
}

impl Default for ProviderState {
    fn default() -> Self {
        Self::new()
    }
}

impl ProviderState {
    pub fn new() -> Self {
        Self {
            id: NEXT_PROVIDER_ID.fetch_add(1, Ordering::SeqCst),
            call_count: AtomicU64::new(0),
            usage_history: Mutex::new(Vec::new()),
        }
    }

    pub fn id(&self) -> u64 {
        self.id
    }

    /// `self.call_count += 1`（返回递增后的值）。
    pub fn bump_call(&self) -> u64 {
        self.call_count.fetch_add(1, Ordering::SeqCst) + 1
    }

    pub fn call_count(&self) -> u64 {
        self.call_count.load(Ordering::SeqCst)
    }

    /// 记录一次调用 usage（`None` → 全 0 条目，仍入账）。
    pub fn record_usage(&self, usage: Option<&Value>) {
        let rec = normalize_usage(usage);
        self.usage_history.lock().unwrap().push(rec.clone());
        TL_USAGE.with(|tl| {
            tl.borrow_mut().entry(self.id).or_default().push(rec);
        });
    }

    /// 记录已标准化的 usage。
    pub fn record_usage_record(&self, rec: UsageRecord) {
        self.usage_history.lock().unwrap().push(rec.clone());
        TL_USAGE.with(|tl| {
            tl.borrow_mut().entry(self.id).or_default().push(rec);
        });
    }

    pub fn usage_history(&self) -> Vec<UsageRecord> {
        self.usage_history.lock().unwrap().clone()
    }

    /// 线程内 usage 段起点。
    pub fn usage_snapshot(&self) -> usize {
        TL_USAGE.with(|tl| tl.borrow().get(&self.id).map(|v| v.len()).unwrap_or(0))
    }

    /// 线程内 usage 段 `[snap, now)`。
    pub fn take_usage_since(&self, snap: usize) -> Vec<UsageRecord> {
        TL_USAGE.with(|tl| {
            tl.borrow()
                .get(&self.id)
                .map(|v| v.get(snap..).map(|s| s.to_vec()).unwrap_or_default())
                .unwrap_or_default()
        })
    }

    /// 线程内暂存最近一次推理文本（覆盖写）。
    pub fn record_reasoning(&self, text: &str) {
        TL_REASONING.with(|tl| {
            tl.borrow_mut().insert(self.id, text.to_string());
        });
    }

    /// 取回并清空本线程最近一次推理文本。
    pub fn take_reasoning(&self) -> String {
        TL_REASONING.with(|tl| tl.borrow_mut().remove(&self.id).unwrap_or_default())
    }
}

// ───────────────────── usage_tracker 纯函数（镜像 Python） ─────────────────────

pub const GOOD: f64 = 0.7;
pub const DREAM: f64 = 0.8;

/// usage 段 → 汇总（slot 缺失补 0；cache_miss / reasoning_tokens 仅在出现时输出）。
pub fn aggregate(used: &[UsageRecord]) -> Value {
    let mut total = UsageRecord::default();
    let mut has_miss = false;
    let mut miss = 0i64;
    let mut has_rt = false;
    let mut rt = 0i64;
    for u in used {
        total.input += u.input;
        total.output += u.output;
        total.cache_read += u.cache_read;
        total.cache_write += u.cache_write;
        if let Some(v) = u.cache_miss {
            has_miss = true;
            miss += v;
        }
        if let Some(v) = u.reasoning_tokens {
            has_rt = true;
            rt += v;
        }
    }
    total.cache_miss = if has_miss { Some(miss) } else { None };
    total.reasoning_tokens = if has_rt { Some(rt) } else { None };
    total.to_json()
}

/// 比率 → 档位（None/空 → ""）。
pub fn band_of(ratio: Option<f64>) -> &'static str {
    match ratio {
        None => "",
        Some(r) if r >= DREAM => "dream",
        Some(r) if r >= GOOD => "good",
        Some(_) => "below",
    }
}

/// miss 归因（桶名或 None）。
pub fn miss_reason(usage: &UsageRecord, is_first: bool) -> Option<&'static str> {
    let inp = usage.input;
    if inp <= 0 {
        return None;
    }
    let ratio = usage.cache_read as f64 / inp as f64;
    if ratio >= GOOD {
        return None;
    }
    Some(if is_first { "new_session" } else { "prefix_change" })
}

/// 调用子集 → 类别结构（空 → None）。
pub fn call_category(rows: &[UsageRecord]) -> Option<Value> {
    if rows.is_empty() {
        return None;
    }
    let ti: i64 = rows.iter().map(|r| r.input).sum();
    let tc: i64 = rows.iter().map(|r| r.cache_read).sum();
    let ratio = if ti > 0 {
        Some(tc as f64 / ti as f64)
    } else {
        None
    };
    let mut m = Map::new();
    m.insert("calls".into(), Value::from(rows.len() as i64));
    m.insert("prompt_tokens".into(), Value::from(ti));
    m.insert("cache_read_tokens".into(), Value::from(tc));
    m.insert(
        "ratio".into(),
        match ratio {
            Some(r) => serde_json::Number::from_f64(r)
                .map(Value::Number)
                .unwrap_or(Value::Null),
            None => Value::Null,
        },
    );
    m.insert("band".into(), Value::String(band_of(ratio).to_string()));
    Some(Value::Object(m))
}

/// 单元调用序列 → 首调用/延续三分 + miss 归因。
pub fn split_calls(used: &[UsageRecord]) -> Value {
    let mut reasons: Map<String, Value> = Map::new();
    for (i, u) in used.iter().enumerate() {
        if let Some(r) = miss_reason(u, i == 0) {
            let n = reasons.get(r).and_then(|v| v.as_i64()).unwrap_or(0) + 1;
            reasons.insert(r.to_string(), Value::from(n));
        }
    }
    let first = used.first().cloned();
    let mut out = Map::new();
    out.insert(
        "first".into(),
        first
            .as_ref()
            .and_then(|u| call_category(std::slice::from_ref(u)))
            .unwrap_or(Value::Null),
    );
    out.insert(
        "continuation".into(),
        if used.len() > 1 {
            call_category(&used[1..]).unwrap_or(Value::Null)
        } else {
            Value::Null
        },
    );
    out.insert("miss_reasons".into(), Value::Object(reasons));
    Value::Object(out)
}
