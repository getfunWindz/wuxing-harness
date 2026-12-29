//! `wuxing-runner` CLI（`scripts/runner_parity.py` 用）：
//!   wuxing-runner <fixture.json>...
//! 每个夹具输出一行 JSON：`{"id":..., "ok":bool, "got":{摘要子集}, "diff":{...}}`；
//! 全部一致退出 0，否则 1。
use std::path::PathBuf;

use serde_json::json;
use wuxing_runner::replay::{diff_summary, expected_subset, load_fixture, run_fixture_summary};

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.is_empty() {
        eprintln!("用法：wuxing-runner <fixture.json>...");
        std::process::exit(2);
    }
    let mut all_ok = true;
    for arg in args {
        let path = PathBuf::from(&arg);
        let fixture = match load_fixture(&path) {
            Ok(f) => f,
            Err(e) => {
                all_ok = false;
                println!("{}", json!({"id": null, "ok": false, "error": e}));
                continue;
            }
        };
        let id = fixture.get("id").cloned().unwrap_or(json!(null));
        match run_fixture_summary(&fixture) {
            Ok(got) => {
                let expected = fixture.get("expected").cloned().unwrap_or_else(|| json!({}));
                let exp_sub = expected_subset(&expected);
                let diff = diff_summary(&exp_sub, &got);
                let ok = diff.as_object().map(|m| m.is_empty()).unwrap_or(false);
                if !ok {
                    all_ok = false;
                }
                println!(
                    "{}",
                    json!({"id": id, "ok": ok, "got": got, "diff": diff})
                );
            }
            Err(e) => {
                all_ok = false;
                println!("{}", json!({"id": id, "ok": false, "error": e}));
            }
        }
    }
    if !all_ok {
        std::process::exit(1);
    }
}
