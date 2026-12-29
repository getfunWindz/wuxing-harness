"""B2（2026-11-22）：折叠区间补充选择、去重、排序与预算。"""
from __future__ import annotations

from wuxing.fsc_select import Supplement, render_supplements, select_supplements


def _row(seq, text, unit="F-1", kind="assistant_text"):
    return {"seq": seq, "kind": "message",
            "lineage": {"unit_id": unit, "kind": kind},
            "message": {"role": "user", "content": text}}


def test_no_checkpoint_means_no_supplement():
    rows = [_row(1, "A"), _row(2, "B")]
    out = select_supplements(rows, given=(0, 2), refs=[], ancestors=[],
                             max_chars=8000)
    assert out == []


def test_only_folded_ranges_are_selected_and_ordered():
    rows = [_row(1, "OLD-A", "F-A"), _row(2, "OLD-B", "F-B"),
            _row(3, "KEPT", "F-C")]
    refs = [{"unit_id": "F-B", "own_range": (2, 2), "seq_start": 2}]
    ancestors = [{"unit_id": "F-A", "own_range": (1, 1)}]
    out = select_supplements(rows, given=(3, 3), refs=refs,
                             ancestors=ancestors, max_chars=8000)
    assert [s.unit_ids for s in out] == [("F-A",), ("F-B",)]
    assert all(s.seq_end < 3 for s in out)
    assert [s.seq_start for s in out] == [1, 2]


def test_overlap_with_given_is_rejected():
    rows = [_row(1, "A"), _row(2, "B")]
    out = select_supplements(rows, given=(1, 2), refs=[], ancestors=[],
                             max_chars=8000)
    assert out == []


def test_folded_related_includes_same_domain_by_default():
    rows = [_row(1, "OLD-SAME", "F-S"), _row(2, "KEPT", "F-K")]
    refs = [{"unit_id": "F-S", "domain": "execute", "own_range": (1, 1)}]
    out = select_supplements(rows, given=(2, 2), refs=refs, ancestors=[],
                             domain="execute", max_chars=8000)
    assert [s.unit_ids for s in out] == [("F-S",)]


def test_policy_controls_cross_domain_and_off():
    rows = [_row(1, "OLD-X", "F-X"), _row(2, "KEPT", "F-K")]
    refs = [{"unit_id": "F-X", "domain": "plan", "own_range": (1, 1)}]
    assert select_supplements(rows, given=(2, 2), refs=refs, ancestors=[],
                              domain="execute", policy="off",
                              max_chars=8000) == []
    assert select_supplements(rows, given=(2, 2), refs=refs, ancestors=[],
                              domain="execute",
                              policy="folded_ancestors",
                              max_chars=8000) == []
    out = select_supplements(rows, given=(2, 2), refs=refs, ancestors=[],
                             domain="execute", policy="folded_all",
                             max_chars=8000)
    assert [s.unit_ids for s in out] == [("F-X",)]


def test_budget_truncates_and_preserves_order():
    rows = [_row(1, "A" * 5000, "F-A"), _row(2, "B" * 5000, "F-B")]
    refs = [{"unit_id": "F-A", "own_range": (1, 1)},
            {"unit_id": "F-B", "own_range": (2, 2)}]
    out = select_supplements(rows, given=(3, 3), refs=refs, ancestors=[],
                             max_chars=6000)
    assert len(out) == 2
    assert len(out[0].text) == 4000       # 单条上限
    assert len(out[1].text) == 2000       # 总预算余额
    assert all(isinstance(x, Supplement) for x in out)


def test_render_supplements_is_user_only_and_marked_reference():
    sup = Supplement(source="l1", session_id="s1", seq_start=1, seq_end=2,
                     unit_ids=("F-1",), text="OLD", priority=0)
    msgs = render_supplements([sup], max_chars=8000)
    assert msgs and all(m["role"] == "user" for m in msgs)
    text = msgs[0]["content"]
    assert text.startswith("[补充上下文")
    assert "OLD" in text
    assert "仅参考" in text
