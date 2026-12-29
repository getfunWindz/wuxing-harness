from golden_ratio.models import DAG, Node
from golden_ratio.segment import segment


def _node(node_id):
    return Node(id=node_id, text=node_id, domain_dist={"execute": 1.0},
                trades=["实现"], complexity="low", color_weight=0.5,
                deliverable="code")


def _setup():
    dag = DAG([_node("a"), _node("b"), _node("c"), _node("d")],
              [("a", "b"), ("b", "c"), ("c", "d")])
    shape = type("S", (), {"difficulty": 1, "total_size": 4.0,
                           "total_effort": 40.0, "fast_path": True})()
    return dag, shape


def _ids(frags):
    return [sorted(f.node_ids) for f in frags]


def test_cut_hook_can_merge_adjacent_blocks():
    dag, shape = _setup()

    def hook(blocks, metas, cfg, task_text="", level=1):
        assert level == 1
        return [["a", "b", "c", "d"]]

    frags = segment(dag, shape, None, cut_hook=hook)
    assert _ids(frags) == [["a", "b", "c", "d"]]


def test_cut_hook_failure_falls_back():
    dag, shape = _setup()

    def hook(blocks, metas, cfg, task_text="", level=1):
        raise RuntimeError("boom")

    frags = segment(dag, shape, None, cut_hook=hook)
    assert sorted(x for f in frags for x in f.node_ids) == \
        ["a", "b", "c", "d"]
    assert len(frags) >= 2


def test_cut_hook_invalid_groups_fall_back():
    dag, shape = _setup()

    def hook(blocks, metas, cfg, task_text="", level=1):
        return [["a", "b"]]  # 漏掉 c/d → _validate_groups 拒绝

    frags = segment(dag, shape, None, cut_hook=hook)
    assert sorted(x for f in frags for x in f.node_ids) == \
        ["a", "b", "c", "d"]


def test_no_hook_behavior_unchanged():
    dag, shape = _setup()
    assert _ids(segment(dag, shape, None)) == _ids(
        segment(dag, shape, None, cut_hook=None))


def test_cut_hook_works_in_hierarchical_mode():
    from golden_ratio.config import AlgorithmConfig

    dag = DAG([_node("a"), _node("b"), _node("c")],
              [("a", "b"), ("b", "c")])
    # 领域变化 → 分层分割产生 2 个组（plan / execute）。
    dag.nodes[0].domain_dist = {"plan": 1.0}
    dag.nodes[1].domain_dist = {"plan": 1.0}
    dag.nodes[2].domain_dist = {"execute": 1.0}
    shape = type("S", (), {"difficulty": 1, "total_size": 3.0,
                           "total_effort": 30.0, "fast_path": False})()
    calls = []

    def hook(blocks, metas, cfg, task_text="", level=1):
        calls.append(len(blocks))
        return [sorted(m["id"] for m in metas)]

    frags = segment(dag, shape, None, cfg=AlgorithmConfig(), cut_hook=hook)
    assert calls  # 至少一个组触发
    assert sorted(x for f in frags for x in f.node_ids) == ["a", "b", "c"]
