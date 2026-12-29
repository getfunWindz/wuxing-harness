"""C1（2026-11-22）：由 DAG 边推导 precheck / terminal。"""
from __future__ import annotations

from wuxing.shape_lint import apply_shape_lint


def test_verify_with_execute_dependent_is_precheck():
    frags = [
        {"fragment_id": "V", "domain": "verify", "deps": []},
        {"fragment_id": "E", "domain": "execute", "deps": ["V"]},
    ]
    out, findings, _note = apply_shape_lint(frags)
    v = next(f for f in out if f["domain"] == "verify")
    assert v["precheck"] is True
    assert v["gate_ids"] == ["E"]
    assert v["terminal"] is False
    assert findings["verify_anchored"] == {}   # 不再强行锚定


def test_verify_after_execute_is_terminal_not_precheck():
    frags = [
        {"fragment_id": "E", "domain": "execute", "deps": []},
        {"fragment_id": "V", "domain": "verify", "deps": ["E"]},
    ]
    out, _findings, _note = apply_shape_lint(frags)
    v = next(f for f in out if f["domain"] == "verify")
    assert v["precheck"] is False
    assert v["terminal"] is True
    assert v["gate_ids"] == []


def test_non_precheck_unanchored_verify_still_anchored():
    frags = [
        {"fragment_id": "E", "domain": "execute", "deps": []},
        {"fragment_id": "V", "domain": "verify", "deps": []},
    ]
    out, findings, _note = apply_shape_lint(frags)
    v = next(f for f in out if f["domain"] == "verify")
    assert v["precheck"] is False
    assert findings["verify_anchored"]["V"] == ["E"]
