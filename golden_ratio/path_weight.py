"""节点权重与路径权（Phase 0：纯函数，不接线）。

- `node_weight`: color_weight clamp 到 [0,1]。
- `path_weights`: b-level = 自身权重 + max(后继 b-level)，逆拓扑 DP O(N+E)。
- `layers`: 从源点的最长路径层号（同层无依赖）。
- `fragments_priority`: fragment 级 mass/urgency（Phase 1 调度排序用）。
"""
from __future__ import annotations

from golden_ratio.models import DAG


def _clamp(w) -> float:
    try:
        return max(0.0, min(1.0, float(w)))
    except (TypeError, ValueError):
        return 0.5


def node_weight(node, default: float = 0.5) -> float:
    return _clamp(getattr(node, "color_weight", default))


def path_weights(dag: DAG, weights: dict | None = None) -> dict:
    """b-level：从节点到汇点的最长加权路径和。"""
    w = {n.id: (weights or {}).get(n.id, node_weight(n)) for n in dag.nodes}
    out: dict = {}
    for nid in reversed(DAG.topological_order(dag)):
        succ = DAG.successors(dag, nid)
        out[nid] = round(w[nid] + max((out[s] for s in succ), default=0.0), 6)
    return out


def layers(dag: DAG) -> dict:
    """从源点出发的最长路径节点数（同层节点必无依赖）。"""
    pred = {n.id: DAG.predecessors(dag, n.id) for n in dag.nodes}
    out: dict = {}
    for nid in DAG.topological_order(dag):
        out[nid] = 1 + max((out[p] for p in pred[nid]), default=0)
    return out


def fragments_priority(dag: DAG, frags: list, weights: dict | None = None) -> dict:
    """fragment 级：mass=Σ节点路径权，urgency=max 节点路径权。"""
    b = path_weights(dag, weights)
    out: dict = {}
    for f in frags or ():
        ids = [str(x) for x in (f.get("node_ids") or [])]
        vals = [b.get(i, 0.0) for i in ids]
        out[str(f.get("fragment_id"))] = {
            "mass": round(sum(vals), 6),
            "urgency": round(max(vals, default=0.0), 6),
        }
    return out
