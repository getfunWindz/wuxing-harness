"""确定性 mock 仲裁器（无网络；测试与无 key 场景）。"""
from __future__ import annotations

from wuxing.arbiter.protocol import MergeDecision, _finite, decide_action


class MockArbiter:
    """按 pair_id 返回固定概率；缺失走 default；非法输入回退 fallback。"""

    def __init__(self, probabilities: dict | None = None,
                 default: float = 0.5):
        self.probabilities = dict(probabilities or {})
        self.default = default

    def decide_merges(self, questions: list, state: str = "") -> list:
        out = []
        for q in questions:
            raw = self.probabilities.get(q.pair_id, self.default)
            value = _finite(raw)
            if value is None:
                out.append(MergeDecision(q.pair_id, 0.5, "fallback",
                                         source="mock"))
                continue
            out.append(MergeDecision(q.pair_id, value, decide_action(value),
                                     source="mock"))
        return out
