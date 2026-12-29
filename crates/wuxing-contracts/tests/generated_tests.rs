//! 契约类型层 smoke 单测（`generated.rs` 禁手改；生成一致性由 `gen_protocol_rs --check` 守卫）。
use serde_json::json;

use wuxing_contracts::generated::{
    API_PREFIX, API_VERSION, ArtifactWritten, CONTRACT_VERSION, EventEnvelope, EventType,
    TaskDone, UnitDone, SHELL_VERSION,
};

#[test]
fn generated_constants() {
    assert_eq!(API_VERSION, 1);
    assert_eq!(API_PREFIX, "/api/v1");
    assert_eq!(SHELL_VERSION, "p1");
    assert_eq!(CONTRACT_VERSION, 1);
}

#[test]
fn event_type_serde_names() {
    assert_eq!(
        serde_json::to_string(&EventType::UnitStarted).unwrap(),
        "\"unit_started\""
    );
    assert_eq!(
        serde_json::to_string(&EventType::ArtifactWritten).unwrap(),
        "\"artifact_written\""
    );
    assert_eq!(
        serde_json::to_string(&EventType::ContextManifestReady).unwrap(),
        "\"context_manifest\""
    );
    let back: EventType = serde_json::from_str("\"usage_updated\"").unwrap();
    assert_eq!(back, EventType::UsageUpdated);
    let back2: EventType = serde_json::from_str("\"task_done\"").unwrap();
    assert_eq!(back2, EventType::TaskDone);
}

#[test]
fn event_envelope_renames_type_field() {
    let env = EventEnvelope {
        v: 1,
        epoch: "e1".to_string(),
        seq: 7,
        ts: 123.5,
        workspace_id: "w1".to_string(),
        run_id: "r1".to_string(),
        event_type: "unit_started".to_string(),
        data: json!({"unit_id": "F-0001"}),
    };
    let v = serde_json::to_value(&env).unwrap();
    assert_eq!(v["type"], json!("unit_started"));
    assert!(v.get("event_type").is_none());
    let back: EventEnvelope = serde_json::from_value(v).unwrap();
    assert_eq!(back, env);
}

#[test]
fn event_payload_structs_roundtrip() {
    let aw = ArtifactWritten {
        unit_id: "F-0001".to_string(),
        path: "mock-result.md".to_string(),
        kind: "result".to_string(),
    };
    let v = serde_json::to_value(&aw).unwrap();
    assert_eq!(
        v,
        json!({"unit_id": "F-0001", "path": "mock-result.md", "kind": "result"})
    );
    let back: ArtifactWritten = serde_json::from_value(v).unwrap();
    assert_eq!(back, aw);

    let td = TaskDone {
        status: "done".to_string(),
    };
    assert_eq!(serde_json::to_value(&td).unwrap(), json!({"status": "done"}));

    let ud = UnitDone {
        unit_id: "F-0001".to_string(),
        domain_id: "execute".to_string(),
        status: "ok".to_string(),
        failure_class: String::new(),
    };
    let back: UnitDone = serde_json::from_value(serde_json::to_value(&ud).unwrap()).unwrap();
    assert_eq!(back, ud);
}
