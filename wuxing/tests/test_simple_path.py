"""简单任务快速路径：只裁剪结构，不改变单元内容。"""
from wuxing.simple_path import plan_skip_candidate


def _frag(uid, domain, deps=()):
    return {"fragment_id": uid, "domain": domain, "deps": list(deps),
            "text": f"goal-{uid}"}


def test_single_execute_skips_plan_insertion():
    frags, dropped = plan_skip_candidate([_frag("E1", "execute")])
    assert [f["domain"] for f in frags] == ["execute"]
    assert dropped == []


def test_plan_plus_execute_drops_plan():
    frags, dropped = plan_skip_candidate([
        _frag("P1", "plan"), _frag("E1", "execute", ["P1"])])
    assert [f["domain"] for f in frags] == ["execute"]
    assert frags[0]["deps"] == []
    assert dropped == ["P1"]


def test_verify_present_is_not_simple():
    assert plan_skip_candidate([
        _frag("P1", "plan"), _frag("E1", "execute", ["P1"]),
        _frag("V1", "verify", ["E1"])]) is None


def test_multiple_execute_is_not_simple():
    assert plan_skip_candidate([
        _frag("P1", "plan"), _frag("E1", "execute", ["P1"]),
        _frag("E2", "execute", ["P1"])]) is None


def test_cross_domain_dependency_is_not_simple():
    assert plan_skip_candidate([
        _frag("P1", "plan"), _frag("E1", "execute", ["P1", "X"])]) is None


def test_user_domain_is_not_simple():
    assert plan_skip_candidate([_frag("U1", "user")]) is None


def test_skip_verify_drops_plan_and_verify_for_single_execute():
    frags, dropped = plan_skip_candidate([
        _frag("P1", "plan"),
        _frag("E1", "execute", ["P1"]),
        _frag("V1", "verify", ["E1"]),
    ], skip_verify=True)
    assert [f["domain"] for f in frags] == ["execute"]
    assert frags[0]["deps"] == []
    assert dropped == ["P1", "V1"]


def test_skip_verify_off_keeps_verify_flow():
    assert plan_skip_candidate([
        _frag("P1", "plan"),
        _frag("E1", "execute", ["P1"]),
        _frag("V1", "verify", ["E1"]),
    ]) is None


def test_skip_verify_rejects_cross_dependency():
    assert plan_skip_candidate([
        _frag("P1", "plan"),
        _frag("E1", "execute", ["P1"]),
        _frag("V1", "verify", ["X"]),
    ], skip_verify=True) is None
