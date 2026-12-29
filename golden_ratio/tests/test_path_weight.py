from golden_ratio.models import DAG, Node
from golden_ratio.path_weight import fragments_priority, layers, path_weights


def nd(i, w=.5):
    return Node(id=i, text=i, domain_dist={"x": 1.0}, trades=["实现"],
                complexity="low", color_weight=w, deliverable="code")


def test_chain_b_level():
    dag = DAG([nd("a", .5), nd("b", .5), nd("c", .5)],
              [("a", "b"), ("b", "c")])
    assert path_weights(dag) == {"a": 1.5, "b": 1.0, "c": .5}
    assert layers(dag) == {"a": 1, "b": 2, "c": 3}


def test_star_and_fragment_priority():
    dag = DAG([nd("r", 1.0), nd("x", .2), nd("y", .8)],
              [("r", "x"), ("r", "y")])
    assert path_weights(dag) == {"r": 1.8, "x": .2, "y": .8}
    frags = [{"fragment_id": "F1", "node_ids": ["r"]},
             {"fragment_id": "F2", "node_ids": ["x", "y"]}]
    out = fragments_priority(dag, frags)
    assert out["F1"]["urgency"] == 1.8
    assert out["F2"]["mass"] == 1.0


def test_weights_clamped_and_defaulted():
    dag = DAG([nd("a", -1.0), nd("b", 2.0), nd("c", None)],
              [("a", "b"), ("b", "c")])
    out = path_weights(dag)
    assert out["a"] == 1.5   # -1 -> 0, b 2 -> 1, c None -> 0.5
    assert out["b"] == 1.5
    assert out["c"] == .5


def test_fragment_priority_empty():
    dag = DAG([nd("a")], [])
    assert fragments_priority(dag, []) == {}


def test_large_chain_is_linear():
    n = 1000
    dag = DAG([nd(f"n{i}", .5) for i in range(n)],
              [(f"n{i}", f"n{i+1}") for i in range(n - 1)])
    out = path_weights(dag)
    assert out["n0"] == 500.0
    assert out[f"n{n-1}"] == .5
