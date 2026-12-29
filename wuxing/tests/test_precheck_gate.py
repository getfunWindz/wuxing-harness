"""C2（2026-11-22）：precheck 调度门 + 终态权威。"""
from __future__ import annotations

from wuxing.engine import Engine
from wuxing.orchestrator import _precheck_blocks
from wuxing.protocols import UnitResult


def _u(uid, dom, status="ok", vf=False, precheck=False, terminal=False):
    return UnitResult(unit_id=uid, domain_id=dom, status=status,
                      verdict_fail=vf, precheck=precheck, terminal=terminal)


def test_failed_precheck_blocks_downstream():
    done = {"V": _u("V", "verify", vf=True, precheck=True)}
    assert _precheck_blocks(done, {"deps": ["V"]}) is True
    done_ok = {"V": _u("V", "verify", precheck=True)}
    assert _precheck_blocks(done_ok, {"deps": ["V"]}) is False


def test_precheck_failure_does_not_poison_terminal_pass():
    units = [_u("V", "verify", vf=True, precheck=True),
             _u("E", "execute"), _u("V2", "verify", terminal=True)]
    frags = [
        {"fragment_id": "V", "domain": "verify", "deps": [],
         "precheck": True},
        {"fragment_id": "E", "domain": "execute", "deps": ["V"]},
        {"fragment_id": "V2", "domain": "verify", "deps": ["E"],
         "terminal": True},
    ]
    assert Engine._task_status(units, frags) == "done"


def test_precheck_pass_execute_ok_no_terminal_is_done():
    units = [_u("V", "verify", precheck=True), _u("E", "execute")]
    frags = [
        {"fragment_id": "V", "domain": "verify", "deps": [],
         "precheck": True},
        {"fragment_id": "E", "domain": "execute", "deps": ["V"]},
    ]
    assert Engine._task_status(units, frags) == "done"


def test_mixed_verify_is_not_terminal_authority():
    units = [_u("E1", "execute"), _u("V", "verify", precheck=True),
             _u("E2", "execute")]
    frags = [
        {"fragment_id": "E1", "domain": "execute", "deps": []},
        {"fragment_id": "V", "domain": "verify", "deps": ["E1"],
         "precheck": True, "gate_ids": ["E2"]},
        {"fragment_id": "E2", "domain": "execute", "deps": ["V"]},
    ]
    assert Engine._task_status(units, frags) != "done"


def test_precheck_failed_gate_status_is_failed():
    units = [_u("V", "verify", vf=True, precheck=True), _u("E", "execute")]
    frags = [
        {"fragment_id": "V", "domain": "verify", "deps": [],
         "precheck": True},
        {"fragment_id": "E", "domain": "execute", "deps": ["V"]},
    ]
    assert Engine._task_status(units, frags) == "failed"


def test_precheck_gate_default_and_config():
    """G3（用户 2026-11-22）：开关默认开，可显式关闭回退。"""
    from wuxing.config import EngineConfig
    from wuxing.config_schema import validate_config
    assert EngineConfig().precheck_gate_enabled is True
    assert validate_config({"precheck_gate_enabled": False}) == []


def test_precheck_blocks_can_be_disabled():
    done = {"V": _u("V", "verify", vf=True, precheck=True)}
    assert _precheck_blocks(done, {"deps": ["V"]}) is True
    assert _precheck_blocks(done, {"deps": ["V"]}, enabled=False) is False
