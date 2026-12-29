import pytest

from wuxing.context_handoff import (
    AcceptanceItem,
    Decision,
    HandoffContract,
)


def test_handoff_roundtrip_and_validation():
    h = HandoffContract(
        intent="做一个官网",
        constraints=["不改旧接口"],
        decisions=[Decision(choice="静态站", why="成本低",
                            alternatives_rejected=["SSR"])],
        assumptions=["用户接受静态"],
        acceptance=[AcceptanceItem(id="1", criterion="首页可访问",
                                   evidence_required="HTTP 200")],
        artifacts=[{"path": "site/index.html", "kind": "html"}],
        open_questions=[],
        provenance={"plan_prefix_id": "p1"},
        depth="shallow",
    )
    assert h.validate() == []
    d = h.to_dict()
    assert HandoffContract.from_dict(d).intent == "做一个官网"


def test_handoff_rejects_bad_depth_and_empty_acceptance():
    h = HandoffContract(intent="x", constraints=[], decisions=[],
                        assumptions=[], acceptance=[], artifacts=[],
                        open_questions=[], provenance={}, depth="deep")
    errors = h.validate()
    assert any("depth" in e for e in errors)
    assert any("acceptance" in e for e in errors)


def test_handoff_validate_rejects_bad_element_types():
    h = HandoffContract(
        intent="x", constraints=[1], decisions=["d"], assumptions=[],
        acceptance=[AcceptanceItem(id="1", criterion="c")],
        artifacts=[{"kind": "html"}], open_questions=[],
        provenance={}, depth="shallow")
    errors = h.validate()
    assert any("constraints" in e for e in errors)
    assert any("decisions" in e for e in errors)
    assert any("artifacts" in e for e in errors)


def test_handoff_from_dict_rejects_malformed_payload():
    with pytest.raises(TypeError):
        HandoffContract.from_dict({"decisions": ["x"]})
    with pytest.raises(ValueError):
        HandoffContract.from_dict({"acceptance": [{"criterion": "c"}]})
    with pytest.raises(TypeError):
        HandoffContract.from_dict({"provenance": []})
