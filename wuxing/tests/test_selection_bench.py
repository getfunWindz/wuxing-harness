"""默认路径选择面离线对照：SharedContext / artifact_index（旧 vs 打分）。"""
import json

from scripts.selection_bench import artifact_arm, shared_arm


def _write_run(tmp_path):
    run = tmp_path / "run"
    (run / ".wuxing" / "reports").mkdir(parents=True)
    (run / ".wuxing" / "reports" / "F-1-result.md").write_text(
        "实现 a.py 的计算逻辑", encoding="utf-8")
    (run / ".wuxing" / "reports" / "F-2-result.md").write_text(
        "实现 target.py 的计算逻辑", encoding="utf-8")
    (run / "a.py").write_text("print(0)", encoding="utf-8")
    (run / "target.py").write_text("print(1)", encoding="utf-8")
    manifest = [
        {"path": ".wuxing/reports/F-1-result.md", "kind": "result"},
        {"path": ".wuxing/reports/F-2-result.md", "kind": "result"},
        {"path": "target.py", "kind": "code"},
        {"path": "a.py", "kind": "code"},
        {"path": "noise1.py", "kind": "code"},
        {"path": "noise2.py", "kind": "code"},
        {"path": "noise3.py", "kind": "code"},
    ]
    (run / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    rows = [
        {"seq": 1, "kind": "unit_start", "unit_id": "F-1", "domain": "execute",
         "goal": "写 a.py", "deps": []},
        {"seq": 2, "kind": "assistant", "unit_id": "F-1", "round": 1,
         "text": "完成",
         "tool_calls": [{"name": "write_file",
                         "arguments": {"path": "a.py"}}]},
        {"seq": 3, "kind": "unit_end", "unit_id": "F-1", "status": "ok",
         "artifacts": [".wuxing/reports/F-1-result.md"]},
        {"seq": 4, "kind": "unit_start", "unit_id": "F-2", "domain": "execute",
         "goal": "写 target.py", "deps": []},
        {"seq": 5, "kind": "assistant", "unit_id": "F-2", "round": 1,
         "text": "完成",
         "tool_calls": [{"name": "write_file",
                         "arguments": {"path": "target.py"}}]},
        {"seq": 6, "kind": "unit_end", "unit_id": "F-2", "status": "ok",
         "artifacts": [".wuxing/reports/F-2-result.md"]},
        {"seq": 7, "kind": "unit_start", "unit_id": "F-3", "domain": "verify",
         "goal": "验证 target.py", "deps": ["F-2"]},
        {"seq": 8, "kind": "assistant", "unit_id": "F-3", "round": 1,
         "text": "开始",
         "tool_calls": [{"name": "read_file",
                         "arguments": {"path": "target.py"}}]},
        {"seq": 9, "kind": "unit_end", "unit_id": "F-3", "status": "ok",
         "artifacts": [".wuxing/reports/F-3-verdict.md"]},
    ]
    (run / ".wuxing" / "transcripts" / "t.jsonl").parent.mkdir(
        parents=True, exist_ok=True)
    (run / ".wuxing" / "transcripts" / "t.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows),
        encoding="utf-8")
    return run


def test_artifact_arm_new_hits_referenced_path(tmp_path):
    run = _write_run(tmp_path)
    out = artifact_arm(run, limit=3)
    assert out["old_hit"] is False      # 旧：最新 3 个，target.py 被挤出
    assert out["new_hit"] is True       # 新：query 命中 + verify_paths 保底
    assert out["samples"] == 1


def test_shared_arm_new_keeps_referenced_unit(tmp_path):
    run = _write_run(tmp_path)
    out = shared_arm(run, cap=40)
    assert out["old_ref"] is False      # 旧：按插入序留最早的 F-1（无查询），丢掉新单元
    assert out["new_ref"] is True       # 新：F-1 产物路径命中
    assert out["samples"] == 1
