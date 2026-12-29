//! WUXING Runner 单元循环（Rust 执行层 Phase 2 切片 2）——镜像 `wuxing/runner*.py` 子集。
//!
//! 范围（切片 2，见 `docs/WUXING_Rust迁移_Phase0_ADR_2026-12-24.md` §19）：
//! - 机械形状：单 execute 碎片 `F-0001` + 完成门目标 verify `F-verify-goal`；
//! - T1 会话 transcript 子集（Phase 3 切片 1）：user turn / dag_snapshot / assistant_text /
//!   tool_result / unit_summary / frozen_chunk，哈希逐字节对齐 Python；
//! - 单元循环：消息装配 → `LlmProvider::chat` → 工具分发（write_artifact / write_file /
//!   read_dependency / read_file）→ 域契约校验 → 事件序列
//!   （UnitStarted / ContextManifestReady（占位）/ UserPromptSubmit / UnitStateChanged /
//!   UsageUpdated / UnitDone / ArtifactWritten / TaskDone）；
//! - mock LLM 离线回放：读 `e2e/replay/fixtures/*.json`，输出 ADR §6 摘要子集
//!   （status / goal_verified / units / artifacts / event_types / llm_calls）。
//!
//! 边界：不改默认引擎、不接线生产路径；T1/projection/FSC/回复缓存/智脑/扩展/确认门/
//! 技能索引留 Phase 3+；`ContextManifestReady` 为占位（Phase 3 填真）。

pub mod context_manifest;
pub mod contracts;
pub mod events;
pub mod pyjson;
pub mod replay;
pub mod runner;
pub mod state;
pub mod t1;
pub mod task;

pub use contracts::{Artifact, DomainSpec, UnitResult};
pub use events::Event;
pub use runner::{RunnerConfig, TaskRunner};
pub use t1::SessionTranscript;
pub use task::TaskOutcome;
