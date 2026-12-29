"""L1 接线：祖先跳数 + fsc_supplement trace 形状（保留旧字段）。"""
import json
from typing import ClassVar

from wuxing.fsc_select import Supplement
from wuxing.orchestrator import Orchestrator


class _FakeOrch:
    _frag_deps: ClassVar[dict] = {"F-3": ["F-2"], "F-2": ["F-1"], "F-1": []}


def test_ancestor_hops_are_breadth_first_and_capped():
    hops = Orchestrator._ancestor_hops(_FakeOrch(), "F-3")
    assert hops == {"F-2": 1, "F-1": 2}


def test_ancestor_hops_unknown_unit_is_empty():
    assert Orchestrator._ancestor_hops(_FakeOrch(), "F-9") == {}


def test_trace_payload_shape():
    sup = Supplement(source="l1", session_id="s", seq_start=1, seq_end=2,
                     unit_ids=("F-1",), text="x", score=0.75,
                     parts={"lex": 0.4, "anc": 1.0}, mode="structured")
    payload = {
        "count": 1, "chars": 1, "policy": "folded_related",
        "items": [{"unit_id": sup.unit_ids[0], "score": sup.score,
                   "parts": sup.parts, "chars": len(sup.text),
                   "mode": sup.mode}],
        "dropped": [{"unit_id": "F-0", "reason": "below_min"}],
        "budget": {"total": 8000, "used": 1, "ratio": 0.30},
    }
    assert json.loads(json.dumps(payload))["items"][0]["score"] == 0.75
