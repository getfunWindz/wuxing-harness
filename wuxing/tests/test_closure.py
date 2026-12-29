import pytest

from wuxing.closure import build_closure, detect_conflicts
from wuxing.context_handoff import AcceptanceItem, Decision


def _kwargs():
    return {
        "task_id": "T1", "phase": "execute", "intent": "完成登录接口",
        "constraints": ["不改数据库结构"],
        "decisions": [Decision(choice="用 JWT", why="现有鉴权栈")],
        "acceptance": [AcceptanceItem(id="A1", criterion="登录成功",
                                      evidence_required="pytest")],
        "artifacts": [{"path": "backend/src/auth.py"}],
        "open_questions": ["刷新令牌是否本期做"],
    }


def test_closure_dual_form_and_id_stable():
    first = build_closure(**_kwargs())
    second = build_closure(**_kwargs())
    assert first["closure_id"] == second["closure_id"]
    assert first["side"]["intent"] == "完成登录接口"
    assert first["side"]["acceptance"][0]["id"] == "A1"
    assert "完成登录接口" in first["main_text"]
    assert "backend/src/auth.py" in first["main_text"]
    assert "不改数据库结构" in first["main_text"]


def test_closure_invalid_raises():
    with pytest.raises(ValueError):
        build_closure(task_id="T1", phase="execute", intent="",
                      depth="shallow")


def _main_messages(*, intent="完成登录接口", artifacts=("auth.py",),
                   status="ok"):
    lines = [f"[单元 U-1 · execute] 状态：{status}"]
    if artifacts:
        lines.append("产物：" + "、".join(artifacts))
    return [
        {"role": "user", "content": intent, "_pinned": True},
        {"role": "assistant", "content": "\n".join(lines),
         "_unit_id": "U-1", "_domain": "execute"},
    ]


def _side(intent="完成登录接口", artifacts=("auth.py",)):
    return {
        "intent": intent,
        "artifacts": [{"path": p, "kind": "code"} for p in artifacts],
        "acceptance": [{"id": "A1", "criterion": f"产物存在：{artifacts[0]}",
                        "evidence_required": "file_exists"}],
        "provenance": {"status": "done"},
    }


def test_no_conflict_when_main_matches_side():
    assert detect_conflicts(_main_messages(), _side()) == []


def test_conflict_intent_mismatch():
    conflicts = detect_conflicts(_main_messages(intent="任务 A"),
                                 _side(intent="任务 B"))
    assert [c["kind"] for c in conflicts] == ["intent_mismatch"]


def test_conflict_artifact_missing_in_main():
    conflicts = detect_conflicts(
        _main_messages(artifacts=("other.py",)),
        _side(artifacts=("auth.py",)))
    kinds = [c["kind"] for c in conflicts]
    assert "artifact_not_in_main" in kinds
    row = next(c for c in conflicts if c["kind"] == "artifact_not_in_main")
    assert row["side"] == ["auth.py"]


def test_conflict_artifact_missing_in_side():
    conflicts = detect_conflicts(
        _main_messages(artifacts=("auth.py", "extra.py")),
        _side(artifacts=("auth.py",)))
    assert [c["kind"] for c in conflicts] == ["artifact_not_in_side"]


def test_conflict_acceptance_path_not_in_main():
    side = _side(artifacts=("auth.py",))
    side["acceptance"] = [{"id": "A1", "criterion": "产物存在：missing.py",
                          "evidence_required": "file_exists"}]
    conflicts = detect_conflicts(_main_messages(), side)
    assert "acceptance_unsupported" in [c["kind"] for c in conflicts]


def test_conflict_failed_unit_vs_status_done():
    conflicts = detect_conflicts(_main_messages(status="failed"), _side())
    assert "failed_unit_vs_status" in [c["kind"] for c in conflicts]


def test_conflict_ignores_internal_report_paths():
    conflicts = detect_conflicts(
        _main_messages(artifacts=("auth.py", ".wuxing/reports/F-1-result.md")),
        _side(artifacts=("auth.py", ".wuxing/reports/F-1-result.md")))
    assert conflicts == []


def test_no_main_units_skips_artifact_conflicts():
    conflicts = detect_conflicts([{"role": "user", "content": "完成登录接口"}],
                                 _side(artifacts=("auth.py",)))
    assert conflicts == []


def test_build_closure_marks_conflicts_in_main_text():
    closure = build_closure(**_kwargs(),
                            main_messages=_main_messages(intent="另一个任务"))
    assert closure["conflicts"]
    assert closure["authority"] == "side"
    assert closure["resolution"]["policy"] == "side_authoritative"
    assert "冲突" in closure["main_text"]
    assert "intent_mismatch" in closure["main_text"]
    assert closure["side"]["intent"] == "完成登录接口"
