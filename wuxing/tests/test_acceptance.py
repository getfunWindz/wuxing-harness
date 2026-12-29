"""验收判据统一门槛（2026-11-18）：verify 与 closure 共用同一 schema。"""
from wuxing.context_handoff import AcceptanceItem


def _item(item_id, evidence="file_exists"):
    return AcceptanceItem(id=item_id, criterion=f"判据 {item_id}",
                          evidence_required=evidence)


def test_validate_items_accepts_known_evidence():
    from wuxing.acceptance import validate_items
    assert validate_items([_item("A1"), _item("A2", "run_tests")]) == []


def test_validate_items_rejects_unknown_evidence():
    from wuxing.acceptance import validate_items
    errors = validate_items([_item("A1", "feel_good")])
    assert any("evidence_required" in e for e in errors)


def test_validate_items_rejects_duplicate_and_empty():
    from wuxing.acceptance import validate_items
    assert any("重复" in e for e in validate_items([_item("A1"), _item("A1")]))
    assert any("不能为空" in e for e in validate_items([_item("", "file_exists")]))


def test_validate_items_caps_count():
    from wuxing.acceptance import MAX_ITEMS, validate_items
    items = [_item(f"A{i}") for i in range(MAX_ITEMS + 1)]
    assert any("上限" in e for e in validate_items(items))


def test_derive_task_acceptance_from_artifacts_and_verify():
    from wuxing.acceptance import build_task_acceptance
    from wuxing.protocols import Artifact, UnitResult

    units = [
        UnitResult(unit_id="U-1", domain_id="execute", status="ok"),
        UnitResult(unit_id="V-1", domain_id="verify", status="ok"),
        UnitResult(unit_id="V-2", domain_id="verify", status="ok",
                   verdict_fail=True),
    ]
    items, derived = build_task_acceptance(
        [Artifact(path="a.py", kind="code"), Artifact(path="a.py", kind="code"),
         Artifact(path="b.md", kind="result")], units)
    assert derived is True
    assert [i.criterion for i in items
            if i.evidence_required == "file_exists"] == [
        "产物存在：a.py", "产物存在：b.md"]
    verify = [i for i in items if i.evidence_required == "verify_verdict"]
    assert [i.id for i in verify] == ["V1"]


def test_build_task_acceptance_empty():
    from wuxing.acceptance import build_task_acceptance
    items, derived = build_task_acceptance([], [])
    assert items == [] and derived is False


def test_evaluate_requires_mechanical_evidence():
    from wuxing.acceptance import evaluate
    items = [_item("A1", "manual_review")]
    result = evaluate(items, {"A1": True})
    assert result["verdict"] == "unproven"
    assert result["reason"] == "no_mechanical_evidence"


def test_evaluate_pass_requires_all_items():
    from wuxing.acceptance import evaluate
    items = [_item("A1"), _item("A2", "run_tests")]
    assert evaluate(items, {"A1": True})["verdict"] == "unproven"
    assert evaluate(items, {"A1": True, "A2": True})["verdict"] == "pass"


def test_evaluate_no_items_is_unproven():
    from wuxing.acceptance import evaluate
    assert evaluate([], {})["verdict"] == "unproven"


def test_derive_verify_acceptance_from_paths_and_run():
    from wuxing.acceptance import derive_verify_acceptance
    items = derive_verify_acceptance(
        paths=["a.py", "a.py", "b.md"], require_run=True)
    assert [i.criterion for i in items] == [
        "产物存在：a.py", "产物存在：b.md", "测试运行通过"]
    assert [i.evidence_required for i in items] == [
        "file_exists", "file_exists", "run_tests"]


def test_derive_verify_acceptance_empty():
    from wuxing.acceptance import derive_verify_acceptance
    assert derive_verify_acceptance(paths=[]) == []
