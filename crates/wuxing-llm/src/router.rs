//! 域级模型路由（镜像 `wuxing/llm/router.py:ModelRouter` 确定性路径 + brain 纯函数）。
//!
//! 切片 1 范围：域候选解析 / 候选 clamp / 缓存 / cache_key 透传 / `picked_by_brain=false`
//! + `case_success_rate` / `strong_evidence` / `wheel` 纯函数；智脑在线选择（random 轮盘）
//! 留切片 2。
use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use serde_json::{json, Value};

use crate::factory::{create_provider, FactoryOptions};
use crate::provider::LlmProvider;
use crate::types::LlmError;

pub const STRONG_SIM: f64 = 0.7;
pub const STRONG_RATE: f64 = 0.8;
pub const EXPLORE_PRIOR: f64 = 0.25;

fn is_truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map(|f| f != 0.0).unwrap_or(false),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// 案例成功率 = success_count / attempts（4 位小数；旧数据回退 latest 布尔）。
pub fn case_success_rate(case: &Value) -> f64 {
    let attempts = case
        .get("attempts")
        .map(|v| crate::util::py_int_or_zero(Some(v)))
        .unwrap_or(0);
    if attempts <= 0 {
        return 0.0;
    }
    if let Some(sc) = case.get("success_count") {
        let sc = crate::util::py_int_or_zero(Some(sc));
        let v = sc as f64 / attempts as f64;
        return (v * 10000.0).round() / 10000.0;
    }
    if case.get("success").map(is_truthy).unwrap_or(false) {
        1.0
    } else {
        0.0
    }
}

/// 强证据判定：相似≥0.7 且 成功率≥0.8。
pub fn strong_evidence(case: &Value) -> bool {
    let sim = case.get("similarity").and_then(Value::as_f64).unwrap_or(0.0);
    sim >= STRONG_SIM && case_success_rate(case) >= STRONG_RATE
}

/// 轮盘权重：记忆案例（成功率×相似度）+ 未探索候选（探索先验）。
pub fn wheel(hits: &[Value], candidates: &[Value]) -> (Vec<f64>, Vec<Value>) {
    let mut weights: Vec<f64> = Vec::new();
    let mut picked: Vec<Value> = Vec::new();
    for h in hits.iter().take(3) {
        let rate = case_success_rate(h);
        let sim = h.get("similarity").and_then(Value::as_f64).unwrap_or(0.0);
        weights.push(rate * sim);
        let spec = match h.get("spec") {
            Some(v) if is_truthy(v) => v.clone(),
            _ => h.get("model").cloned().unwrap_or(Value::Null),
        };
        picked.push(spec);
    }
    for cand in candidates {
        if !picked.iter().any(|p| p == cand) {
            weights.push(EXPLORE_PRIOR);
            picked.push(cand.clone());
        }
    }
    (weights, picked)
}

/// 域级路由（确定性候选路径 + 缓存）。
pub struct ModelRouter {
    spec: serde_json::Map<String, Value>,
    cache: Mutex<HashMap<String, Arc<dyn LlmProvider>>>,
    max_retries: Option<u32>,
    timeout: Option<f64>,
    cache_key: String,
    opts: FactoryOptions,
}

impl ModelRouter {
    /// `spec`：`{"<domain>": "<spec>"|[...]|{...}, "_default": ...}`。
    pub fn new(spec: Value, opts: FactoryOptions) -> Self {
        let spec_map = spec.as_object().cloned().unwrap_or_default();
        let max_retries = opts.max_retries;
        let timeout = opts.timeout;
        Self {
            spec: spec_map,
            cache: Mutex::new(HashMap::new()),
            max_retries,
            timeout,
            cache_key: String::new(),
            opts,
        }
    }

    pub fn set_cache_key(&mut self, key: &str) {
        self.cache_key = key.to_string();
    }

    pub fn resolve_candidates(&self, domain_id: &str) -> Vec<Value> {
        let spec = self
            .spec
            .get(domain_id)
            .or_else(|| self.spec.get("_default"))
            .cloned()
            .unwrap_or_else(|| json!("mock"));
        match spec {
            Value::Array(items) => items,
            other => vec![other],
        }
    }

    pub fn candidate_count(&self, domain_id: &str) -> usize {
        self.resolve_candidates(domain_id).len().max(1)
    }

    fn cache_key_of(&self, domain_id: &str, idx: usize, candidates: &[Value]) -> String {
        let parts: Vec<String> = candidates
            .iter()
            .map(|c| {
                serde_json::to_string(c).unwrap_or_default()
            })
            .collect();
        format!("{domain_id}|{idx}|{}", parts.join("\u{1f}"))
    }

    /// 确定性域路由：候选[min(candidate_index, len-1)]（无 brain 路径）。
    pub fn for_domain(
        &self,
        domain_id: &str,
        candidate_index: usize,
    ) -> Result<Arc<dyn LlmProvider>, LlmError> {
        let candidates = self.resolve_candidates(domain_id);
        let idx = candidate_index.min(candidates.len().saturating_sub(1));
        let key = self.cache_key_of(domain_id, idx, &candidates);
        if let Some(hit) = self.cache.lock().unwrap().get(&key) {
            return Ok(hit.clone());
        }
        let mut sub = self.opts.clone();
        sub.max_retries = self.max_retries;
        sub.timeout = self.timeout;
        let provider = create_provider(&candidates[idx], &sub)?;
        if !self.cache_key.is_empty() {
            provider.set_cache_key(&self.cache_key);
        }
        let arc: Arc<dyn LlmProvider> = Arc::from(provider);
        self.cache.lock().unwrap().insert(key, arc.clone());
        Ok(arc)
    }

    pub fn default_provider(&self) -> Result<Arc<dyn LlmProvider>, LlmError> {
        self.for_domain("_default", 0)
    }
}
