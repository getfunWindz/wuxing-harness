"""任务状态聚合：终态 verify 为验收权威（2026-11-20 真跑缺陷）。"""
from wuxing.engine import Engine
from wuxing.protocols import UnitResult


def _u(uid, domain, status="ok", verdict_fail=False):
    return UnitResult(unit_id=uid, domain_id=domain, status=status,
                      verdict_fail=verdict_fail)


def _frag(uid, domain, deps=()):
    return {"fragment_id": uid, "domain": domain, "deps": list(deps)}


def test_intermediate_verify_failure_is_superseded_by_terminal_pass():
    units = [
        _u("V1", "verify", verdict_fail=True),
        _u("E1", "execute"),
        _u("V2", "verify"),
    ]
    fragments = [
        _frag("V1", "verify"),
        _frag("E1", "execute", ["V1"]),
        _frag("V2", "verify", ["E1"]),
    ]
    assert Engine._task_status(units, fragments) == "done"


def test_terminal_verify_failure_still_fails():
    units = [
        _u("V1", "verify"),
        _u("E1", "execute"),
        _u("V2", "verify", verdict_fail=True),
    ]
    fragments = [
        _frag("V1", "verify"),
        _frag("E1", "execute", ["V1"]),
        _frag("V2", "verify", ["E1"]),
    ]
    assert Engine._task_status(units, fragments) == "failed"


def test_terminal_verify_self_failure_fails():
    units = [_u("V1", "verify", status="failed"), _u("E1", "execute")]
    fragments = [_frag("V1", "verify"), _frag("E1", "execute", ["V1"])]
    assert Engine._task_status(units, fragments) == "failed"


def test_no_fragments_keeps_legacy_any_verify_fail():
    units = [_u("V1", "verify", verdict_fail=True), _u("V2", "verify")]
    assert Engine._task_status(units) == "failed"


def test_all_verify_intermediate_falls_back_to_all():
    units = [_u("V1", "verify", verdict_fail=True), _u("E1", "execute")]
    fragments = [
        _frag("V1", "verify"),
        _frag("E1", "execute", ["V1"]),
        _frag("V0", "verify", ["V1"]),  # V1 仍被依赖；V0 无结果
    ]
    # 终态集合只含 V0（无结果），回退为全部 verify → V1 失败仍判 failed
    assert Engine._task_status(units, fragments) == "failed"
