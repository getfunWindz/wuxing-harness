//! 上下文清单（镜像 `wuxing/context_manifest.py` + `wuxing/prompt_sections.py::hash_text`）。
//!
//! `build_manifest` / `ContextManifest::render` 与 Python 逐字一致（render 输出用于
//! prompt 注入的 `[上下文清单]` 消息）；`layer_sizes` 用保序 Vec 镜像 Python dict 顺序。
use wuxing_llm::sha256::sha256_hex;

/// 短哈希（sha256 前 12 位）——节/段内容指纹（镜像 `prompt_sections.hash_text`）。
pub fn hash_text(text: &str) -> String {
    sha256_hex(text.as_bytes())[..12].to_string()
}

/// 一次调用的输入可见性说明（镜像 `ContextManifest`）。
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ContextManifest {
    pub task_id: String,
    pub profile: String,
    pub layer_sizes: Vec<(String, i64)>,
    pub omitted: Vec<String>,
    pub retrieval: Vec<String>,
    pub prefix_fp: String,
    pub total_tokens: i64,
}

/// 镜像 `context_manifest.build_manifest`（`total_tokens = sum(layer_sizes)`）。
pub fn build_manifest(
    task_id: &str,
    profile: &str,
    layer_sizes: &[(String, i64)],
    omitted: &[String],
    prefix_fp: &str,
    retrieval: &[String],
) -> ContextManifest {
    let sizes: Vec<(String, i64)> = layer_sizes
        .iter()
        .map(|(k, v)| (k.clone(), *v))
        .collect();
    let total_tokens: i64 = sizes.iter().map(|(_, v)| *v).sum();
    ContextManifest {
        task_id: task_id.to_string(),
        profile: profile.to_string(),
        layer_sizes: sizes,
        omitted: omitted.to_vec(),
        retrieval: retrieval.to_vec(),
        prefix_fp: prefix_fp.to_string(),
        total_tokens,
    }
}

impl ContextManifest {
    /// 镜像 `ContextManifest.render()`（`[上下文清单]` 消息正文）。
    pub fn render(&self) -> String {
        let seen = self
            .layer_sizes
            .iter()
            .map(|(k, v)| format!("{k} {v}"))
            .collect::<Vec<_>>()
            .join(" · ");
        let omitted = if self.omitted.is_empty() {
            "无".to_string()
        } else {
            self.omitted.join("、")
        };
        let retrieval = if self.retrieval.is_empty() {
            "（transcript 未启用）".to_string()
        } else {
            self.retrieval.join(" · ")
        };
        format!(
            "[上下文清单]\n任务：{} · profile：{}\n看到：{}（合计约 {} tokens）\n省略：{}\n取回：{}\n说明：省略的内容仍在 transcript；需要时用取回工具读取，不要猜测。",
            self.task_id, self.profile, seen, self.total_tokens, omitted, retrieval
        )
    }
}

/// 镜像 `context_layers.render_manifest_message`（复用 `render()`）。
pub fn render_manifest_message(manifest: &ContextManifest) -> String {
    manifest.render()
}
