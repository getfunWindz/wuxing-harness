// 本文件由脚本生成——禁止手改。
//
// 契约源：
//   - wuxing/shell/web/version.py
//   - wuxing/events.py
//   - wuxing/shell/web/contracts.py
// 生成命令：python -m scripts.gen_protocol_rs
// 对拍检查：python -m scripts.gen_protocol_rs --check
use serde::{Deserialize, Serialize};

pub const API_VERSION: i64 = 1;
pub const API_PREFIX: &str = "/api/v1";
pub const SHELL_VERSION: &str = "p1";
pub const CONTRACT_VERSION: i64 = 1;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct EventEnvelope {
    pub v: i64,
    pub epoch: String,
    pub seq: i64,
    pub ts: f64,
    pub workspace_id: String,
    pub run_id: String,
    #[serde(rename = "type")]
    pub event_type: String,
    pub data: serde_json::Value,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub enum EventType {
    #[serde(rename = "unit_started")]
    UnitStarted,
    #[serde(rename = "unit_done")]
    UnitDone,
    #[serde(rename = "unit_auto_retry")]
    UnitAutoRetry,
    #[serde(rename = "artifact_written")]
    ArtifactWritten,
    #[serde(rename = "task_done")]
    TaskDone,
    #[serde(rename = "task_cancelled")]
    TaskCancelled,
    #[serde(rename = "progress")]
    ProgressReport,
    #[serde(rename = "unit_needs_confirm")]
    UnitNeedsConfirm,
    #[serde(rename = "unit_needs_answer")]
    UnitNeedsAnswer,
    #[serde(rename = "question_answered")]
    QuestionAnswered,
    #[serde(rename = "unit_state_changed")]
    UnitStateChanged,
    #[serde(rename = "unit_confirmed")]
    UnitConfirmed,
    #[serde(rename = "safety_blocked")]
    SafetyBlocked,
    #[serde(rename = "fsc_audit")]
    FscAudit,
    #[serde(rename = "fsc_switch")]
    FscSwitch,
    #[serde(rename = "plan_reused")]
    PlanReused,
    #[serde(rename = "context_manifest")]
    ContextManifestReady,
    #[serde(rename = "unit_reasoning")]
    UnitReasoning,
    #[serde(rename = "unit_reasoning_delta")]
    UnitReasoningDelta,
    #[serde(rename = "usage_updated")]
    UsageUpdated,
    #[serde(rename = "unit_summary")]
    UnitSummary,
    #[serde(rename = "needs_design")]
    NeedsDesign,
    #[serde(rename = "design_phase_changed")]
    DesignPhaseChanged,
    #[serde(rename = "map_written")]
    MapWritten,
    #[serde(rename = "decision_ticket_changed")]
    DecisionTicketChanged,
    #[serde(rename = "spec_written")]
    SpecWritten,
    #[serde(rename = "impl_ticket_changed")]
    ImplTicketChanged,
    #[serde(rename = "subagent_started")]
    SubagentStarted,
    #[serde(rename = "subagent_stopped")]
    SubagentStopped,
    #[serde(rename = "pre_compact")]
    PreCompact,
    #[serde(rename = "post_compact")]
    PostCompact,
    #[serde(rename = "user_prompt_submit")]
    UserPromptSubmit,
    #[serde(rename = "task_submitted")]
    TaskSubmittedData,
    #[serde(rename = "task_failed")]
    TaskFailedData,
    #[serde(rename = "confirm_error")]
    ConfirmErrorData,
    #[serde(rename = "resume_error")]
    ResumeErrorData,
    #[serde(rename = "answer_error")]
    AnswerErrorData,
    #[serde(rename = "worktree_ready")]
    WorktreeReadyData,
    #[serde(rename = "worktree_applied")]
    WorktreeAppliedData,
    #[serde(rename = "worktree_apply_error")]
    WorktreeApplyErrorData,
    #[serde(rename = "worktree_discarded")]
    WorktreeDiscardedData,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnitStarted {
    pub unit_id: String,
    pub domain_id: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnitDone {
    pub unit_id: String,
    pub domain_id: String,
    pub status: String,
    pub failure_class: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnitAutoRetry {
    pub unit_id: String,
    pub domain_id: String,
    pub kind: String,
    pub attempt: i64,
    pub candidate: i64,
    pub model: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ArtifactWritten {
    pub unit_id: String,
    pub path: String,
    pub kind: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TaskDone {
    pub status: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TaskCancelled {
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ProgressReport {
    pub unit_id: String,
    pub domain_id: String,
    pub stage: String,
    pub eta: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnitNeedsConfirm {
    pub unit_id: String,
    pub domain_id: String,
    pub reason: String,
    pub impact: serde_json::Value,
    pub view: serde_json::Value,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnitNeedsAnswer {
    pub unit_id: String,
    pub domain_id: String,
    pub question_id: String,
    pub questions: Vec<serde_json::Value>,
    pub reason: String,
    pub kind: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct QuestionAnswered {
    pub unit_id: String,
    pub question_id: String,
    pub answer: String,
    pub source: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnitStateChanged {
    pub unit_id: String,
    pub domain_id: String,
    pub state: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnitConfirmed {
    pub unit_id: String,
    pub approve: bool,
    pub reason: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SafetyBlocked {
    pub unit_id: String,
    pub domain_id: String,
    pub tool: String,
    pub command: String,
    pub reason: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct FscAudit {
    pub unit_id: String,
    pub domain_id: String,
    pub ratio: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct FscSwitch {
    pub unit_id: String,
    pub domain_id: String,
    pub ratio: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PlanReused {
    pub unit_id: String,
    pub domain_id: String,
    pub artifact: String,
    pub goal: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ContextManifestReady {
    pub unit_id: String,
    pub domain_id: String,
    pub profile: String,
    pub prefix_fp: String,
    pub total_tokens: i64,
    pub omitted: Vec<serde_json::Value>,
    pub retrieval: Vec<serde_json::Value>,
    pub layer_sizes: serde_json::Value,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnitReasoning {
    pub unit_id: String,
    pub domain_id: String,
    pub round: i64,
    pub text: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnitReasoningDelta {
    pub unit_id: String,
    pub domain_id: String,
    pub round: i64,
    pub text: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UsageUpdated {
    pub unit_id: String,
    pub domain_id: String,
    pub input: i64,
    pub output: i64,
    pub cache_read: i64,
    pub cache_write: i64,
    pub reasoning_tokens: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnitSummary {
    pub unit_id: String,
    pub domain_id: String,
    pub summary: String,
    pub source: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NeedsDesign {
    pub phase: String,
    pub round: i64,
    pub questions: Vec<serde_json::Value>,
    pub map_path: String,
    pub map_hash: String,
    pub reason: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DesignPhaseChanged {
    pub session: String,
    pub from_phase: String,
    pub to_phase: String,
    pub round: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MapWritten {
    pub path: String,
    pub hash: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DecisionTicketChanged {
    pub session: String,
    pub id: String,
    pub status: String,
    pub statement: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SpecWritten {
    pub path: String,
    pub slug: String,
    pub hash: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ImplTicketChanged {
    pub id: String,
    pub status: String,
    pub spec: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SubagentStarted {
    pub parent_unit_id: String,
    pub goal: String,
    pub domain: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SubagentStopped {
    pub parent_unit_id: String,
    pub goal: String,
    pub domain: String,
    pub status: String,
    pub artifacts: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PreCompact {
    pub unit_id: String,
    pub domain_id: String,
    pub from_round: i64,
    pub to_round: i64,
    pub source_tokens: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PostCompact {
    pub unit_id: String,
    pub domain_id: String,
    pub from_round: i64,
    pub to_round: i64,
    pub status: String,
    pub summary_tokens: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UserPromptSubmit {
    pub unit_id: String,
    pub domain_id: String,
    pub prompt: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TaskSubmittedData {
    pub task_text: String,
    pub session: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TaskFailedData {
    pub error: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConfirmErrorData {
    pub error: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ResumeErrorData {
    pub error: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AnswerErrorData {
    pub error: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WorktreeReadyData {
    pub path: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WorktreeAppliedData {
    pub files: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WorktreeApplyErrorData {
    pub error: String,
    pub conflicts: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WorktreeDiscardedData {
    pub path: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HealthDto {
    pub status: String,
    pub version: String,
    pub pid: i64,
    pub epoch: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct FolderDto {
    pub id: String,
    pub name: String,
    pub collapsed: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WorkspaceDto {
    pub id: String,
    pub path: String,
    pub name: String,
    pub auto_confirm: bool,
    pub status: String,
    pub folder: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WorkspaceListDto {
    pub workspaces: Vec<WorkspaceDto>,
    pub folders: Vec<FolderDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ArtifactDto {
    pub path: String,
    pub kind: String,
    pub mtime: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ResultDto {
    pub status: String,
    pub report: String,
    pub artifacts: Vec<ArtifactDto>,
    pub metrics: serde_json::Value,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConfirmDto {
    pub unit_id: String,
    pub domain_id: String,
    pub reason: String,
    pub impact: serde_json::Value,
    pub view: serde_json::Value,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AskQuestionDto {
    pub title: String,
    pub options: Vec<String>,
    pub multi: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct QuestionListDto {
    pub unit_id: String,
    pub domain_id: String,
    pub question_id: String,
    pub questions: Vec<AskQuestionDto>,
    pub kind: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RunDto {
    pub run_id: String,
    pub workspace_id: String,
    pub status: String,
    pub error: String,
    pub task_text: String,
    pub pending_confirms: Vec<ConfirmDto>,
    pub pending_answers: Vec<QuestionListDto>,
    pub result: Option<ResultDto>,
    pub session: String,
    pub isolated: bool,
    pub worktree_path: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WorktreeFileDto {
    pub status: String,
    pub path: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WorktreeConflictDto {
    pub path: String,
    pub reason: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WorktreeOverlapDto {
    pub run_id: String,
    pub paths: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WorktreeReviewDto {
    pub run_id: String,
    pub path: String,
    pub status: String,
    pub files: Vec<WorktreeFileDto>,
    pub diff: String,
    pub applicable: bool,
    pub apply_error: String,
    pub conflicts: Vec<WorktreeConflictDto>,
    pub overlaps: Vec<WorktreeOverlapDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WorktreeActionResultDto {
    pub ok: bool,
    pub files: i64,
    pub path: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DagFragmentDto {
    pub fragment_id: String,
    pub domain: String,
    pub deps: Vec<String>,
    pub deliverables: Vec<String>,
    pub text: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DagConflictDto {
    pub a: String,
    pub b: String,
    pub paths: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DagRevisionDto {
    pub revision_id: String,
    pub seq: i64,
    pub task_id: String,
    pub owner: String,
    pub reason: String,
    pub supersedes: Option<String>,
    pub front: bool,
    pub created_at: f64,
    pub tickets: Vec<String>,
    pub handoff_from: String,
    pub fragments: Vec<DagFragmentDto>,
    pub conflict_edges: Vec<DagConflictDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DagLedgerDto {
    pub run_id: String,
    pub enabled: bool,
    pub available: bool,
    pub path: String,
    pub task_id: String,
    pub error: String,
    pub current: Option<DagRevisionDto>,
    pub revisions: Vec<DagRevisionDto>,
    pub live: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnitDto {
    pub unit_id: String,
    pub domain_id: String,
    pub status: String,
    pub failure_class: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SnapshotDto {
    pub workspace: WorkspaceDto,
    pub active_run: Option<RunDto>,
    pub result: Option<ResultDto>,
    pub task_text: String,
    pub run_id: String,
    pub units: Vec<UnitDto>,
    pub pending_confirms: Vec<ConfirmDto>,
    pub pending_answers: Vec<QuestionListDto>,
    pub last_seq: i64,
    pub session: String,
    pub pending_resume: Option<serde_json::Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SubmitDto {
    pub run_id: String,
    pub workspace_id: String,
    pub session: String,
    pub unit: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConfigDto {
    pub values: serde_json::Value,
    pub sources: serde_json::Value,
    pub revision: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CredentialDto {
    pub r#ref: String,
    pub configured: bool,
    pub source: Option<String>,
    pub writable: bool,
    pub shadowed: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ProviderCatalogDto {
    pub providers: Vec<serde_json::Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DiscoverModelsDto {
    pub models: Vec<serde_json::Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SkillDto {
    pub name: String,
    pub description: String,
    pub level: String,
    pub enabled: bool,
    pub model_invocable: bool,
    pub user_invocable: bool,
    pub allowed_tools: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SkillListDto {
    pub skills: Vec<SkillDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct McpServerToolDto {
    pub name: String,
    pub permissions: serde_json::Value,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct McpServerStatsDto {
    pub connections: i64,
    pub calls: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct McpServerDto {
    pub name: String,
    pub command: String,
    pub args: Vec<String>,
    pub tools: Vec<McpServerToolDto>,
    pub stats: McpServerStatsDto,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct McpStatusDto {
    pub enabled: bool,
    pub servers: Vec<McpServerDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RecycleEntryDto {
    pub id: String,
    pub kind: String,
    pub name: String,
    pub state: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RecycleListDto {
    pub entries: Vec<RecycleEntryDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SessionDto {
    pub name: String,
    pub size: i64,
    pub mtime: f64,
    pub path: String,
    pub title: String,
    pub branched_from: Option<serde_json::Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SessionListDto {
    pub sessions: Vec<SessionDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SessionTitleDto {
    pub name: String,
    pub title: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConversationBranchResultDto {
    pub created: bool,
    pub session: String,
    pub path: String,
    pub source: String,
    pub from_round: i64,
    pub mode: String,
    pub summary_mode_requested: String,
    pub summary_mode: String,
    pub summary: String,
    pub prefix_rounds: i64,
    pub abandoned_rounds: i64,
    pub redo_text: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RoundFragmentDto {
    pub unit_id: String,
    pub domain: String,
    pub goal: String,
    pub status: String,
    pub ts: f64,
    pub artifacts: Vec<String>,
    pub duration_ms: Option<i64>,
    pub tool_calls: i64,
    pub key: String,
    pub reuse: i64,
    pub session_file: String,
    pub parallel: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SessionRoundDto {
    pub round: i64,
    pub user_text: String,
    pub summary: String,
    pub ts: f64,
    pub artifacts: Vec<String>,
    pub parallel: bool,
    pub fragments: Vec<RoundFragmentDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SessionRoundsDto {
    pub name: String,
    pub rounds: Vec<SessionRoundDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnitSessionGroupDto {
    pub file: String,
    pub round: i64,
    pub state: String,
    pub status: String,
    pub ts: f64,
    pub messages: Vec<serde_json::Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BoundRoundDto {
    pub round: i64,
    pub user_text: String,
    pub summary: String,
    pub ts: f64,
    pub artifacts: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnitSessionDto {
    pub unit_id: String,
    pub files: Vec<String>,
    pub groups: Vec<UnitSessionGroupDto>,
    pub meta: serde_json::Value,
    pub bound_rounds: Vec<BoundRoundDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ContextSegmentDto {
    pub key: String,
    pub label: String,
    pub chars: i64,
    pub est_tokens: i64,
    pub reference: bool,
    pub detail: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ContextRoundDto {
    pub round: i64,
    pub summary: String,
    pub chars: i64,
    pub est_tokens: i64,
    pub omitted: bool,
    pub replaced: bool,
    pub unit_marked: bool,
    pub compacted: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ContextUnknownDto {
    pub key: String,
    pub label: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ContextSourcesDto {
    pub history: bool,
    pub digest: bool,
    pub skills: bool,
    pub prefix: bool,
    pub budget_tokens: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ContextTrimmedDto {
    pub key: String,
    pub chars: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ContextMessageDto {
    pub index: i64,
    pub role: String,
    pub text: String,
    pub fp_in: String,
    pub fp_out: String,
    pub omitted: bool,
    pub replaced: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ContextPreviewDto {
    pub session: String,
    pub unit_id: String,
    pub window: i64,
    pub est_tokens: i64,
    pub percent: f64,
    pub band: String,
    pub golden_pct: f64,
    pub managed_pct: f64,
    pub segments: Vec<ContextSegmentDto>,
    pub rounds: Vec<ContextRoundDto>,
    pub anchor_tokens: Option<i64>,
    pub anchor_ts: Option<f64>,
    pub anchor_unit: String,
    pub unknown: Vec<ContextUnknownDto>,
    pub sources: ContextSourcesDto,
    pub available: bool,
    pub reason: String,
    pub messages: Vec<ContextMessageDto>,
    pub budget_tokens: i64,
    pub trimmed: Vec<ContextTrimmedDto>,
    pub budget_auto: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ContextPreviewRowDto {
    pub session: String,
    pub window: i64,
    pub est_tokens: i64,
    pub percent: f64,
    pub available: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ContextPreviewListDto {
    pub items: Vec<ContextPreviewRowDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ContextEditDto {
    pub ok: bool,
    pub preview: ContextPreviewDto,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ContextSourcesAckDto {
    pub ok: bool,
    pub sources: ContextSourcesDto,
    pub preview: ContextPreviewDto,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SessionModeDto {
    pub mode: String,
    pub variant: String,
    pub source: String,
    pub editable: bool,
    pub picker_enabled: bool,
    pub default_mode: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DesignQuestionDto {
    pub q: String,
    pub recommend: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DesignDecisionTicketDto {
    pub id: String,
    pub statement: String,
    pub recommend: String,
    pub blocked_by: Vec<String>,
    pub status: String,
    pub resolution: String,
    pub frontier: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DesignDriftDto {
    pub round: i64,
    pub kind: String,
    pub id: String,
    pub detail: String,
    pub ts: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DesignStateDto {
    pub session: String,
    pub phase: String,
    pub round: i64,
    pub questions: Vec<DesignQuestionDto>,
    pub tickets: Vec<DesignDecisionTicketDto>,
    pub facts: Vec<String>,
    pub map_path: String,
    pub map_hash: String,
    pub map_changed: bool,
    pub map_ready: bool,
    pub available: bool,
    pub spec: Option<SpecDto>,
    pub drift: Vec<DesignDriftDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SpecDto {
    pub slug: String,
    pub path: String,
    pub hash: String,
    pub ready: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ImplTicketDto {
    pub id: String,
    pub title: String,
    pub goal: String,
    pub acceptance: Vec<String>,
    pub deps: Vec<String>,
    pub status: String,
    pub spec: String,
    pub artifacts: Vec<String>,
    pub fragment_ids: Vec<String>,
    pub error: String,
    pub claimed_by: String,
    pub claimed_at: Option<f64>,
    pub stale: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TicketListDto {
    pub tickets: Vec<ImplTicketDto>,
    pub spec: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MapDecisionDto {
    pub id: String,
    pub date: String,
    pub text: String,
    pub why: String,
    pub upstream: Vec<String>,
    pub supersedes: Vec<String>,
    pub source: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MapViewDto {
    pub available: bool,
    pub project: String,
    pub destination: String,
    pub route: Vec<String>,
    pub decisions: Vec<MapDecisionDto>,
    pub fog: Vec<String>,
    pub out_of_scope: Vec<String>,
    pub hash: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct HandoffBriefDto {
    pub available: bool,
    pub source_session: String,
    pub rounds: i64,
    pub brief: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TrajectoryRoundDto {
    pub round: i64,
    pub user_text: String,
    pub summary: String,
    pub ts: f64,
    pub artifacts: Vec<String>,
    pub parallel: bool,
    pub fragments: Vec<RoundFragmentDto>,
    pub session: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TrajectoryDto {
    pub rounds: Vec<TrajectoryRoundDto>,
    pub sessions: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MaintenanceDto {
    pub user_dir: String,
    pub shell_dir: String,
    pub skills: MaintenanceSkillsDto,
    pub events: MaintenanceEventsDto,
    pub workspaces: Vec<String>,
    pub workspace: Option<MaintenanceWorkspaceDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MaintenanceCleanDto {
    pub ok: bool,
    pub removed: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BrowserAllowEntryDto {
    pub address: String,
    pub label: String,
    pub fingerprint: String,
    pub exe: String,
    pub reason: String,
    pub first_approved_at: String,
    pub last_confirmed_at: String,
    pub last_seen_at: String,
    pub kind: String,
    pub resolved_ips: Vec<serde_json::Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BrowserAllowListDto {
    pub entries: Vec<BrowserAllowEntryDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BrowserAllowRevokeDto {
    pub removed: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BrowserStorageStateDto {
    pub path: String,
    pub valid: bool,
    pub cookies: i64,
    pub origins: i64,
    pub error: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DomainPromptEntryDto {
    pub domain: String,
    pub title: String,
    pub builtin_notes: String,
    pub notes_user: String,
    pub notes_workspace: String,
    pub notes_effective: String,
    pub notes_source: String,
    pub addendum_user: String,
    pub addendum_workspace: String,
    pub addendum_effective: String,
    pub addendum_source: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DomainPromptsDto {
    pub entries: Vec<DomainPromptEntryDto>,
    pub problems: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DomainPromptsSaveDto {
    pub entries: Vec<DomainPromptEntryDto>,
    pub problems: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct InteractionPrefsDto {
    pub user: serde_json::Value,
    pub workspace: serde_json::Value,
    pub effective: serde_json::Value,
    pub sources: serde_json::Value,
    pub problems: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct InteractionSaveDto {
    pub user: serde_json::Value,
    pub workspace: serde_json::Value,
    pub effective: serde_json::Value,
    pub sources: serde_json::Value,
    pub problems: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DecisionEntryDto {
    pub kind: String,
    pub ts: f64,
    pub asked_ts: f64,
    pub unit_id: String,
    pub domain: String,
    pub object: String,
    pub status: String,
    pub reason: String,
    pub source: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DecisionListDto {
    pub entries: Vec<DecisionEntryDto>,
    pub problems: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BrowserIdentityEntryDto {
    pub key: String,
    pub workspace: String,
    pub mode: String,
    pub first_used_at: String,
    pub last_used_at: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BrowserIdentityDto {
    pub mode: String,
    pub current_key: String,
    pub entries: Vec<BrowserIdentityEntryDto>,
    pub problems: Vec<String>,
    pub storage_state: Option<BrowserStorageStateDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BrowserIdentityClearDto {
    pub removed_key: String,
    pub entries: Vec<BrowserIdentityEntryDto>,
    pub problems: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MaintenanceSkillsDto {
    pub path: String,
    pub count: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MaintenanceEventsDto {
    pub path: String,
    pub size: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MaintenanceCacheDto {
    pub name: String,
    pub size: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MaintenanceWorkspaceDto {
    pub id: String,
    pub path: String,
    pub caches: Vec<MaintenanceCacheDto>,
    pub has_state: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AboutDto {
    pub shell_version: String,
    pub api_version: i64,
    pub python: String,
    pub platform: String,
    pub data_dir: String,
    pub log_dir: String,
    pub workspace_count: i64,
    pub assemblies: Vec<AssemblyDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ExtCommandDto {
    pub name: String,
    pub description: String,
    pub source: String,
    pub args: Vec<ExtCommandArgDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ExtCommandArgDto {
    pub name: String,
    pub label: String,
    pub r#type: String,
    pub required: bool,
    pub default: Option<serde_json::Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AssemblyPresetDto {
    pub name: String,
    pub description: String,
    pub builtin: bool,
    pub chain: Vec<String>,
    pub hash: String,
    pub error: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AssemblyPresetListDto {
    pub presets: Vec<AssemblyPresetDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SessionPresetDto {
    pub session: String,
    pub name: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ExtCommandListDto {
    pub commands: Vec<ExtCommandDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ExtCommandRunDto {
    pub status: String,
    pub text: String,
    pub error: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AssemblyDto {
    pub workspace_id: String,
    pub path: String,
    pub id: String,
    pub computed_at: f64,
    pub degraded: Vec<AssemblyDegradedDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AssemblyDegradedDto {
    pub component: String,
    pub name: String,
    pub reason: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TaskHistoryRowDto {
    pub run_id: String,
    pub ws_id: String,
    pub task_text: String,
    pub status: String,
    pub started_at: f64,
    pub ended_at: f64,
    pub artifacts: i64,
    pub error: String,
    pub isolated: bool,
    pub worktree_path: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TaskHistoryDto {
    pub history: Vec<TaskHistoryRowDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NotificationDto {
    pub seq: i64,
    pub ts: f64,
    pub r#type: String,
    pub level: String,
    pub workspace_id: String,
    pub workspace_name: String,
    pub run_id: String,
    pub status: String,
    pub reason: String,
    pub tool: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct NotificationListDto {
    pub items: Vec<NotificationDto>,
    pub unread: i64,
    pub last_seq: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BrainTierStatsDto {
    pub high: i64,
    pub normal: i64,
    pub low: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BrainCaseDto {
    pub key: String,
    pub domain: String,
    pub model: String,
    pub tier: String,
    pub attempts: i64,
    pub success_rate: f64,
    pub last_at: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BrainStatsDto {
    pub cases: i64,
    pub attempts: i64,
    pub success_count: i64,
    pub success_rate: f64,
    pub tiers: BrainTierStatsDto,
    pub capacity: i64,
    pub enabled: bool,
    pub recent: Vec<BrainCaseDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ReportEntryDto {
    pub name: String,
    pub path: String,
    pub size: i64,
    pub mtime: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ReportListDto {
    pub reports: Vec<ReportEntryDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ProvenanceListDto {
    pub rows: Vec<serde_json::Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TraceListDto {
    pub rows: Vec<serde_json::Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct EventLogDto {
    pub rows: Vec<serde_json::Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SkillDetailDto {
    pub name: String,
    pub content: String,
    pub scripts: serde_json::Value,
    pub builtin: bool,
    pub level: String,
    pub allowed_tools: Vec<String>,
    pub allowed_tools_missing: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SkillInstallDto {
    pub ok: bool,
    pub name: String,
    pub path: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SkillRemoveDto {
    pub ok: bool,
    pub name: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SkillDiscoverDto {
    pub ok: bool,
    pub items: Vec<serde_json::Value>,
    pub error: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct McpReloadDto {
    pub ok: bool,
    pub reloaded: i64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SearchTaskDto {
    pub kind: String,
    pub ws_id: String,
    pub ws_name: String,
    pub run_id: String,
    pub text: String,
    pub status: String,
    pub ts: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SearchSessionDto {
    pub kind: String,
    pub ws_id: String,
    pub ws_name: String,
    pub name: String,
    pub snippet: String,
    pub mtime: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SearchResultDto {
    pub tasks: Vec<SearchTaskDto>,
    pub sessions: Vec<SearchSessionDto>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DialogPickDto {
    pub paths: Vec<String>,
}
