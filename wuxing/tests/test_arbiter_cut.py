from types import SimpleNamespace

from wuxing.arbiter.cut import apply_merges, candidate_pairs, make_cut_hook
from wuxing.arbiter.journal import DecisionJournal
from wuxing.arbiter.mock import MockArbiter
from wuxing.arbiter.protocol import MergeDecision


def _cfg():
    return SimpleNamespace(
        merge_window_by_level={1: 2, 2: 3},
        effort_interval=(8.0, 80.0), effort_ceiling=1.15,
        _total_effort=200.0)


def _metas():
    return [
        {"id": "a", "domain": "execute", "deliverable": "code",
         "share": 0.5, "effort": 10.0},
        {"id": "b", "domain": "execute", "deliverable": "code",
         "share": 0.4, "effort": 10.0},
        {"id": "c", "domain": "execute", "deliverable": "code",
         "share": 0.3, "effort": 10.0},
    ]


def test_candidate_pairs_only_same_group_and_within_limits():
    blocks = [["a"], ["b"], ["c"]]
    pairs = candidate_pairs(blocks, _metas(), _cfg(), level=1)
    assert [q.pair_id for q in pairs] == ["b0-b1", "b1-b2"]

    other = _metas()
    other[1]["domain"] = "verify"
    pairs = candidate_pairs(blocks, other, _cfg(), level=1)
    assert pairs == []


def test_candidate_pairs_respects_window():
    blocks = [["a", "b"], ["c"]]
    assert candidate_pairs(blocks, _metas(), _cfg(), level=1) == []


def test_apply_merges_respects_thresholds_and_keeps_nodes():
    blocks = [["a"], ["b"], ["c"]]
    decisions = [MergeDecision("b0-b1", 0.9, "merge"),
                 MergeDecision("b1-b2", 0.2, "split")]
    out, applied = apply_merges(blocks, decisions, high=0.7)
    assert out == [["a", "b"], ["c"]]
    assert applied == {"b0-b1": "merge"}
    assert sorted(x for group in out for x in group) == ["a", "b", "c"]


def test_apply_merges_fallback_keeps_boundary():
    blocks = [["a"], ["b"]]
    out, _ = apply_merges(
        blocks, [MergeDecision("b0-b1", 0.5, "fallback")], 0.7)
    assert out == [["a"], ["b"]]


def test_hook_shadow_does_not_apply():
    hook = make_cut_hook(MockArbiter({"b0-b1": 0.95}), cfg=_cfg(),
                         shadow=True)
    out = hook([["a"], ["b"]], _metas(), _cfg(), "task", 1)
    assert out == [["a"], ["b"]]


def test_hook_merges_when_high_and_journals(tmp_path):
    journal = DecisionJournal(tmp_path / "decisions.jsonl")
    hook = make_cut_hook(MockArbiter({"b0-b1": 0.95}), cfg=_cfg(),
                         journal=journal, shadow=False)
    out = hook([["a"], ["b"]], _metas(), _cfg(), "task", 1)
    assert out == [["a", "b"]]
    rows = journal.rows()
    assert rows and rows[0]["applied"]["b0-b1"] == "merge"
    assert rows[0]["source"] == "arbiter"


class _CountingArbiter(MockArbiter):
    def __init__(self, probabilities):
        super().__init__(probabilities)
        self.calls = 0

    def decide_merges(self, questions, state=""):
        self.calls += 1
        return super().decide_merges(questions, state)


def test_hook_replays_from_journal_without_second_call(tmp_path):
    journal = DecisionJournal(tmp_path / "decisions.jsonl")
    arbiter = _CountingArbiter({"b0-b1": 0.95})
    hook = make_cut_hook(arbiter, cfg=_cfg(), journal=journal, shadow=False)
    first = hook([["a"], ["b"]], _metas(), _cfg(), "task", 1)
    second = hook([["a"], ["b"]], _metas(), _cfg(), "task", 1)
    assert first == second == [["a", "b"]]
    assert arbiter.calls == 1
    assert journal.rows()[-1]["source"] == "journal"


def test_hook_failure_falls_back():
    class _Boom:
        model = "boom"

        def decide_merges(self, questions, state=""):
            raise RuntimeError("boom")

    hook = make_cut_hook(_Boom(), cfg=_cfg(), shadow=False)
    out = hook([["a"], ["b"]], _metas(), _cfg(), "task", 1)
    assert out == [["a"], ["b"]]


def test_hook_respects_call_budget():
    cfg = _cfg()
    cfg.arbiter_max_calls_per_task = 1
    cfg.arbiter_max_input_tokens_per_task = 100000
    hook = make_cut_hook(MockArbiter({"b0-b1": 0.95}), cfg=cfg, shadow=False)
    first = hook([["a"], ["b"]], _metas(), cfg, "task", 1)
    second = hook([["a"], ["b"]], _metas(), cfg, "task", 1)
    assert first == [["a", "b"]]
    assert second == [["a"], ["b"]]
