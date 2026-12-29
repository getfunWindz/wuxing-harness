"""P2-C：任务级成功闸——目标门未通过不得写 success。"""
from wuxing.llm.brain import BrainGate


class _Memory:
    def __init__(self):
        self.rows = []

    def record(self, **kwargs):
        self.rows.append(dict(kwargs))


def test_gate_drops_success_when_unverified():
    mem = _Memory()
    gate = BrainGate(mem)
    gate.defer(key="k", domain="execute", model="m", spec="s", tier="normal")
    assert gate.commit(False) == 0
    assert mem.rows == []


def test_gate_writes_success_when_verified():
    mem = _Memory()
    gate = BrainGate(mem)
    gate.defer(key="k", domain="execute", model="m", spec="s", tier="normal")
    assert gate.commit(True) == 1
    assert mem.rows == [{"key": "k", "domain": "execute", "model": "m",
                         "spec": "s", "tier": "normal", "success": True}]


def test_gate_without_memory_drops_safely():
    gate = BrainGate(None)
    gate.defer(key="k", domain="execute", model="m")
    assert gate.commit(True) == 0
