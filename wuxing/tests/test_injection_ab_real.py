"""两臂真实 harness：配置叠加与单 run 结果形状（mock，无网络）。"""
import json

from scripts.injection_ab_real import arm_overlay, has_fallback_units, run_single


def test_has_fallback_units():
    assert has_fallback_units([{"unit_id": "F-fallback0"}]) is True
    assert has_fallback_units([{"unit_id": "F-0001"}]) is False
    assert has_fallback_units(None) is False


def test_arm_overlay_flags():
    a = arm_overlay("A")
    b = arm_overlay("B")
    assert a["session_transcript_enabled"] is False
    assert a["context_pipeline_enabled"] is False
    assert b["session_transcript_enabled"] is True
    assert b["context_pipeline_enabled"] is True
    assert b["context_pipeline_budget_tokens"] == 0
    merged = arm_overlay("A", extra={"providers": {"zhipu": {}},
                                     "model_context_windows": {"x": 1}})
    assert merged["providers"] == {"zhipu": {}}
    assert merged["session_transcript_enabled"] is False


def test_run_single_with_mock_writes_row(tmp_path):
    task = {"id": "smoke", "task": "创建 hello.txt，内容为 ok",
            "files": [], "pytest": False, "expect_status": "done"}
    row = run_single(task, arm="A", rep=0, root=tmp_path, llm="mock",
                     timeout=120)
    assert row["task_id"] == "smoke"
    assert row["arm"] == "A"
    assert row["status"] in ("done", "partial", "failed", "pending", "error")
    assert "checks" in row and "cost" in row
    cfg = tmp_path / "smoke" / "A-r0" / "config.jsonc"
    assert cfg.is_file()
    assert json.loads(cfg.read_text(encoding="utf-8"))[
        "session_transcript_enabled"] is False
