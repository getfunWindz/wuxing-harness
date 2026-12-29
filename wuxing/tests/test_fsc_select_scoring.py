"""L1 打分选择：分数排序、祖先保底、预算比例、摘要去重、旧路径不变。"""
from wuxing.fsc_select import select_supplements


def _row(seq, text, unit="F-1", kind="assistant_text"):
    return {"seq": seq, "kind": "message",
            "lineage": {"unit_id": unit, "kind": kind},
            "message": {"role": "user", "content": text}}


def test_scoring_prefers_path_overlap_over_oldest():
    rows = [_row(1, "旧区间：无关内容", "F-OLD"),
            _row(2, "产物：target.py\n完成", "F-NEW"),
            _row(3, "KEPT", "F-K")]
    refs = [{"unit_id": "F-OLD", "domain": "execute", "own_range": (1, 1),
             "last_round": 1, "status": "ok"},
            {"unit_id": "F-NEW", "domain": "execute", "own_range": (2, 2),
             "last_round": 9, "status": "ok"}]
    out = select_supplements(
        rows, given=(3, 3), refs=refs, ancestors=[], domain="execute",
        max_chars=8000, scoring_enabled=True,
        query_text="请修改 target.py", current_deliverables=("target.py",),
        round_now=10, min_score=0.0)
    assert [s.unit_ids for s in out] == [("F-NEW",), ("F-OLD",)]
    assert out[0].score > out[1].score
    assert out[0].parts["art"] == 1.0


def test_scoring_drops_below_min_score():
    rows = [_row(1, "完全无关", "F-X"), _row(2, "KEPT", "F-K")]
    refs = [{"unit_id": "F-X", "domain": "execute", "own_range": (1, 1),
             "last_round": 0}]
    out = select_supplements(
        rows, given=(2, 2), refs=refs, ancestors=[], domain="execute",
        max_chars=8000, scoring_enabled=True, query_text="写 pytest 测试",
        min_score=0.6)
    assert out == []


def test_ancestor_is_guaranteed_even_below_min():
    rows = [_row(1, "祖先的内容", "F-A"), _row(2, "KEPT", "F-K")]
    ancestor = {"unit_id": "F-A", "domain": "plan", "own_range": (1, 1),
                "last_round": 0}
    out = select_supplements(
        rows, given=(2, 2), refs=[], ancestors=[ancestor], domain="execute",
        max_chars=8000, scoring_enabled=True, query_text="无关查询",
        min_score=0.9)
    assert [s.unit_ids for s in out] == [("F-A",)]


def test_budget_ratio_caps_supplement_chars():
    rows = [_row(1, "A" * 3000, "F-A"), _row(2, "B" * 3000, "F-B"),
            _row(3, "KEPT", "F-K")]
    refs = [{"unit_id": "F-A", "domain": "execute", "own_range": (1, 1)},
            {"unit_id": "F-B", "domain": "execute", "own_range": (2, 2)}]
    out = select_supplements(
        rows, given=(3, 3), refs=refs, ancestors=[], domain="execute",
        max_chars=8000, scoring_enabled=True, query_text="内容",
        budget_ratio=0.2, min_score=0.0)      # 折叠 6000 × 0.2 = 1200
    assert sum(len(s.text) for s in out) <= 1200
    assert out and len(out[0].text) <= 1200


def test_checkpoint_duplicate_is_dropped():
    rows = [_row(1, "用户意图：做转换\n产物：a.py", "F-A"),
            _row(2, "KEPT", "F-K")]
    refs = [{"unit_id": "F-A", "domain": "execute", "own_range": (1, 1)}]
    out = select_supplements(
        rows, given=(2, 2), refs=refs, ancestors=[], domain="execute",
        max_chars=8000, scoring_enabled=True, query_text="做转换 a.py",
        dup_text="用户意图：做转换；产物：a.py", dup_threshold=0.5)
    assert out == []


def test_scoring_disabled_keeps_old_chronological_order():
    rows = [_row(1, "OLD-A", "F-A"), _row(2, "OLD-B", "F-B"),
            _row(3, "KEPT", "F-C")]
    refs = [{"unit_id": "F-B", "domain": "execute", "own_range": (2, 2)},
            {"unit_id": "F-A", "domain": "execute", "own_range": (1, 1)}]
    out = select_supplements(rows, given=(3, 3), refs=refs, ancestors=[],
                             domain="execute", max_chars=8000)
    assert [s.unit_ids for s in out] == [("F-A",), ("F-B",)]


def test_render_does_not_double_truncate_structured_text():
    from wuxing.fsc_select import Supplement, render_supplements
    sup = Supplement(source="l1", session_id="s", seq_start=1, seq_end=1,
                     unit_ids=("F-1",), text="X" * 5000)
    msgs = render_supplements([sup], max_chars=6000)
    body = msgs[0]["content"]
    assert body.count("X") == 5000      # 旧实现会二次截到 _SINGLE_MAX_CHARS(4000)
