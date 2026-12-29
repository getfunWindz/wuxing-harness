//! 任务级机械形状 + 编排（镜像 `engine_shape._ensure_goal_verify` / `engine._goal_verified` /
//! `artifacts.result_artifacts` 的切片 2 子集 + Phase 3 切片 1 的 T1 transcript 记录）。
use std::collections::{HashMap, HashSet};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{json, Map, Value};
use wuxing_llm::goal::requested_goal_extensions;

use crate::contracts::{Artifact, UnitResult};
use crate::events::Event;
use crate::runner::TaskRunner;
use crate::state::{append_provenance, save_task_state, task_state_json};
use crate::t1::{
    session_transcript_id, DagFragment, SessionTranscript, UnitSummaryInput,
    UNIT_SUMMARY_MAX_CHARS,
};

/// 目标终态验收碎片文本的固定尾段（镜像 `engine_shape._ensure_goal_verify`）。
const GOAL_VERIFY_TAIL: &str = "\n必须核对最终交付物是否真实完成用户目标；计划、方案、报告、样片、验证记录都不得替代最终产物。若依赖产物出现“未达成/未交付/不通过/status=failed”，结论必须不通过。";

/// 目标 verify 碎片文本（`task_text[-1200:]`）。
pub fn goal_verify_text(task_text: &str) -> String {
    let chars: Vec<char> = task_text.chars().collect();
    let tail: String = if chars.len() > 1200 {
        chars[chars.len() - 1200..].iter().collect()
    } else {
        task_text.to_string()
    };
    format!("请验收（任务目标终态验收）：{tail}{GOAL_VERIFY_TAIL}")
}

fn utc_now_rfc3339() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0) as i64;
    let days = secs.div_euclid(86400);
    let rem = secs.rem_euclid(86400);
    let (h, m, s) = (rem / 3600, (rem % 3600) / 60, rem % 60);
    // civil_from_days (Howard Hinnant)
    let z = days + 719468;
    let era = z.div_euclid(146097);
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let mth = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = if mth <= 2 { y + 1 } else { y };
    format!("{y:04}-{mth:02}-{d:02}T{h:02}:{m:02}:{s:02}Z")
}

/// 碎片规格（切片 2 最小面 + 切片 1 T1 文本）。
#[derive(Clone, Debug)]
pub struct FragmentSpec {
    pub fragment_id: String,
    pub domain_id: String,
    pub deps: Vec<String>,
    pub text: String,
    /// 目标扩展名（`completion.requested_goal.extensions` 子集）。
    pub goal_extensions: Vec<String>,
    pub goal: bool,
}

/// 机械形状：单 execute 碎片 `F-0001` + 完成门目标 verify `F-verify-goal`（deps=[F-0001]）。
///
/// 切片 2 边界：golden_ratio 复杂形状化（多碎片/DAG）留后续切片；本形状覆盖两个
/// 回放夹具的 simple path（Python 引擎实测同为 `[F-0001, F-verify-goal]`）。
pub fn mechanical_shape(task_text: &str) -> Vec<FragmentSpec> {
    let exts = requested_goal_extensions(task_text);
    vec![
        FragmentSpec {
            fragment_id: "F-0001".to_string(),
            domain_id: "execute".to_string(),
            deps: Vec::new(),
            text: task_text.to_string(),
            goal_extensions: Vec::new(),
            goal: false,
        },
        FragmentSpec {
            fragment_id: "F-verify-goal".to_string(),
            domain_id: "verify".to_string(),
            deps: vec!["F-0001".to_string()],
            text: goal_verify_text(task_text),
            goal_extensions: exts,
            goal: true,
        },
    ]
}

/// 任务级结果（切片 2 摘要面 + Phase 3 切片 1 T1 字段）。
#[derive(Clone, Debug)]
pub struct TaskOutcome {
    pub status: String,
    pub goal_verified: bool,
    pub units: Vec<UnitResult>,
    pub artifacts: Vec<Artifact>,
    pub event_types: Vec<String>,
    pub llm_calls: usize,
    pub t1_dag_hashes: Vec<String>,
    pub t1_frozen_hashes: Vec<String>,
    pub t1_prefix_sha: String,
}

fn is_internal_artifact(a: &Artifact) -> bool {
    let path = a.path.replace('\\', "/");
    if path.starts_with(".wuxing/") {
        return true;
    }
    matches!(
        a.kind.as_str(),
        "plan" | "result" | "verdict" | "acceptance" | "design"
    )
}

/// 任务产物聚合（镜像 `wuxing/artifacts.py::result_artifacts`）：过滤内部契约产物。
pub fn result_artifacts(units: &[UnitResult]) -> Vec<Artifact> {
    let mut out: Vec<Artifact> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    let mut internal_paths: HashSet<String> = HashSet::new();
    for u in units {
        for a in &u.artifacts {
            let path = a.path.clone();
            if is_internal_artifact(a) {
                internal_paths.insert(path.replace('\\', "/"));
            }
            if !path.is_empty() && !seen.contains(&path) && !is_internal_artifact(a) {
                seen.insert(path.clone());
                out.push(a.clone());
            }
        }
    }
    for u in units {
        for p in &u.deliverables {
            let text = p.trim().to_string();
            if text.is_empty() || seen.contains(&text) {
                continue;
            }
            let norm = text.replace('\\', "/");
            if norm.starts_with(".wuxing/") || internal_paths.contains(&norm) {
                continue;
            }
            seen.insert(text.clone());
            out.push(Artifact {
                path: text,
                kind: String::new(),
                producer_unit: u.unit_id.clone(),
            });
        }
    }
    out
}

impl<'a> TaskRunner<'a> {
    /// 执行任务（切片 2：依序跑碎片；依赖产物路径 = deliverables + 契约产物路径）。
    pub fn run_task(&mut self, task_text: &str) -> TaskOutcome {
        self.events.clear();
        self.llm_calls = 0;
        let frags = mechanical_shape(task_text);
        // T1 transcript 初始化（镜像 Engine：先 user_turn → 形状后 dag_snapshot）
        self.transcript = None;
        if self.config.session_transcript_enabled {
            let conv_path = self
                .workspace
                .join(".wuxing")
                .join("conversation-rs.jsonl");
            let session_id = session_transcript_id(&conv_path.to_string_lossy(), "");
            let t1_path = self
                .workspace
                .join(".wuxing")
                .join("transcripts")
                .join("t1")
                .join(format!("{session_id}.jsonl"));
            let mut t1 = SessionTranscript::with_path(t1_path, &session_id);
            let user_seq = t1.append_user_turn(task_text);
            {
                let dag_frags: Vec<DagFragment> = frags
                    .iter()
                    .map(|f| DagFragment {
                        fragment_id: &f.fragment_id,
                        domain: &f.domain_id,
                        deps: &f.deps,
                        text: &f.text,
                    })
                    .collect();
                let round_id = if user_seq > 0 {
                    format!("r{user_seq}")
                } else {
                    "r0".to_string()
                };
                let settled_at = utc_now_rfc3339();
                t1.append_dag_snapshot(&dag_frags, &round_id, &settled_at, "");
            }
            self.transcript = Some(t1);
        }
        let mut units: Vec<UnitResult> = Vec::new();
        let mut done_map: HashMap<String, usize> = HashMap::new();

        for (idx, frag) in frags.iter().enumerate() {
            self.emit(Event::UnitStarted {
                unit_id: frag.fragment_id.clone(),
                domain_id: frag.domain_id.clone(),
            });
            let mut dep_paths: Vec<String> = Vec::new();
            for dep in &frag.deps {
                if let Some(&dep_idx) = done_map.get(dep) {
                    let u = &units[dep_idx];
                    let candidates = u
                        .deliverables
                        .iter()
                        .cloned()
                        .chain(u.artifacts.iter().map(|a| a.path.clone()));
                    for d in candidates {
                        if !d.is_empty() && !dep_paths.contains(&d) {
                            dep_paths.push(d);
                        }
                    }
                }
            }
            let res = self.run_unit(&frag.fragment_id, &frag.domain_id, task_text, &dep_paths);
            self.emit(Event::UnitDone {
                unit_id: frag.fragment_id.clone(),
                domain_id: frag.domain_id.clone(),
                status: res.status.clone(),
            });
            for a in &res.artifacts {
                self.emit(Event::ArtifactWritten {
                    unit_id: frag.fragment_id.clone(),
                    path: a.path.clone(),
                    kind: a.kind.clone(),
                });
            }
            // T1：单元 t1_delta（assistant_text/tool_result）+ unit_summary（镜像 _commit_t1_wave）
            if let Some(t1) = self.transcript.as_mut() {
                let wave_id = format!("w{idx}");
                for msg in &res.t1_delta {
                    let mut clean = Map::new();
                    if let Some(obj) = msg.as_object() {
                        for (k, v) in obj {
                            if !k.starts_with('_') {
                                clean.insert(k.clone(), v.clone());
                            }
                        }
                    }
                    let kind = msg
                        .get("_t1_kind")
                        .and_then(Value::as_str)
                        .unwrap_or("assistant_text");
                    let lineage = json!({
                        "task_id": "",
                        "fragment_id": frag.fragment_id,
                        "unit_id": frag.fragment_id,
                        "attempt": 1,
                        "wave_id": wave_id,
                        "kind": kind
                    });
                    t1.append_message(Value::Object(clean), Some(lineage));
                }
                let artifact_paths: Vec<String> = res
                    .artifacts
                    .iter()
                    .filter(|a| !is_internal_artifact(a))
                    .map(|a| a.path.clone())
                    .collect();
                let input = UnitSummaryInput {
                    unit_id: &frag.fragment_id,
                    // 镜像 Python `_commit_t1_wave`：`_value(res, "domain", "")` → 空（UnitResult 无 domain 字段）
                    domain: "",
                    status: &res.status,
                    artifacts: &artifact_paths,
                    deliverables: &res.deliverables,
                    reply: &res.reply,
                    verdict_fail: res.verdict_fail,
                    failure_class: "",
                    error: res.error.as_deref().unwrap_or(""),
                    attempts: 0,
                    reply_limit: UNIT_SUMMARY_MAX_CHARS,
                };
                let lineage = json!({
                    "task_id": "",
                    "fragment_id": frag.fragment_id,
                    "unit_id": frag.fragment_id,
                    "attempt": 1,
                    "wave_id": wave_id,
                    "kind": "unit_summary"
                });
                t1.append_unit_summary(lineage, &input);
            }
            // 溯源记录（镜像 runner._provenance_record；归档前取 unit.artifacts 路径）
            let prov_artifacts: Vec<String> = res.artifacts.iter().map(|a| a.path.clone()).collect();
            let model_name = self.llm.name();
            let _ = append_provenance(
                &self.workspace,
                &frag.fragment_id,
                "",
                &frag.text,
                &frag.text,
                &frag.domain_id,
                &model_name,
                &res.status,
                &prov_artifacts,
            );
            done_map.insert(frag.fragment_id.clone(), units.len());
            units.push(res);
        }

        let all_ok = !units.is_empty() && units.iter().all(|u| u.status == "ok");
        let any_ok = units.iter().any(|u| u.status == "ok");
        let status = if all_ok {
            "done"
        } else if any_ok {
            "partial"
        } else {
            "failed"
        };
        let goal_ok = frags.iter().filter(|f| f.goal).all(|f| {
            done_map
                .get(&f.fragment_id)
                .map(|&i| units[i].status == "ok" && !units[i].verdict_fail)
                .unwrap_or(false)
        });
        let goal_verified = status == "done" && goal_ok;
        self.emit(Event::TaskDone {
            status: status.to_string(),
        });

        // 任务终态冻结当前轮 T1（镜像 Engine._freeze_t1_round；pending/needs_design 不冻结）
        let (t1_dag_hashes, t1_frozen_hashes, t1_prefix_sha) = match self.transcript.as_mut() {
            Some(t1) => {
                if matches!(status, "done" | "failed" | "partial" | "cancelled") {
                    t1.freeze_round("", "non_ok", true, 50000, 16384);
                }
                (t1.dag_hashes(), t1.frozen_hashes(), t1.prefix_sha())
            }
            None => (Vec::new(), Vec::new(), String::new()),
        };

        // 任务产物聚合 + task_state.json（镜像 engine._save_state；归档前写盘）
        let artifacts = result_artifacts(&units);
        let state = task_state_json(task_text, &frags, &units, &artifacts, status);
        let _ = save_task_state(&self.workspace, &state);

        // 归档内部契约产物到 .wuxing/reports/（镜像 engine._maybe_archive_reports）
        self.archive_internal_reports(&mut units);

        let event_types = self.events.iter().map(|e| e.type_name().to_string()).collect();
        let llm_calls = self.llm_calls;
        TaskOutcome {
            status: status.to_string(),
            goal_verified,
            units,
            artifacts,
            event_types,
            llm_calls,
            t1_dag_hashes,
            t1_frozen_hashes,
            t1_prefix_sha,
        }
    }

    fn archive_internal_reports(&mut self, units: &mut [UnitResult]) {
        for u in units.iter_mut() {
            for a in u.artifacts.iter_mut() {
                if !matches!(
                    a.kind.as_str(),
                    "plan" | "result" | "verdict" | "acceptance" | "design"
                ) {
                    continue;
                }
                let path = a.path.replace('\\', "/");
                if path.is_empty() || path.starts_with(".wuxing/") {
                    continue;
                }
                let src = self.workspace.join(&path);
                if !src.is_file() {
                    continue;
                }
                let dst_rel = format!(".wuxing/reports/{path}");
                let dst = self.workspace.join(&dst_rel);
                if let Some(parent) = dst.parent() {
                    let _ = std::fs::create_dir_all(parent);
                }
                if std::fs::rename(&src, &dst).is_ok() {
                    a.path = dst_rel;
                }
            }
        }
    }
}
