from wuxing.arbiter.mock import MockArbiter
from wuxing.arbiter.protocol import MergeQuestion, decide_action


def test_decide_action_thresholds():
    assert decide_action(0.9, high=0.7, low=0.3) == "merge"
    assert decide_action(0.7, high=0.7, low=0.3) == "merge"
    assert decide_action(0.1, high=0.7, low=0.3) == "split"
    assert decide_action(0.3, high=0.7, low=0.3) == "split"
    assert decide_action(0.5, high=0.7, low=0.3) == "fallback"
    assert decide_action(float("nan")) == "fallback"
    assert decide_action(float("inf")) == "fallback"
    assert decide_action(1.5) == "fallback"
    assert decide_action(-0.1) == "fallback"
    assert decide_action("oops") == "fallback"


def test_mock_arbiter_deterministic_and_bounded():
    questions = [MergeQuestion("p1", ("a",), ("b",), "state"),
                 MergeQuestion("p2", ("c",), ("d",), "state")]
    arbiter = MockArbiter({"p1": 0.9, "p2": 0.5})
    first = arbiter.decide_merges(questions, "state")
    second = arbiter.decide_merges(questions, "state")
    assert [d.action for d in first] == ["merge", "fallback"]
    assert [(d.pair_id, d.probability) for d in first] == \
           [(d.pair_id, d.probability) for d in second]
    assert all(d.source == "mock" for d in first)
    assert all(0.0 <= d.probability <= 1.0 for d in first)


def test_mock_arbiter_invalid_probability_falls_back():
    out = MockArbiter({"p1": "bad"}).decide_merges(
        [MergeQuestion("p1", ("a",), ("b",))])
    assert out[0].action == "fallback"
    assert out[0].probability == 0.5
