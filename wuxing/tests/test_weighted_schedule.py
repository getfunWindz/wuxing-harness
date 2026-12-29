import pathlib
import tempfile

from wuxing.config import EngineConfig
from wuxing.orchestrator import Orchestrator
from wuxing.protocols import UnitResult
from wuxing.registry import DomainRegistry
from wuxing.workspace import Workspace


class _Trace:
    def __init__(self):
        self.rows = []

    def log(self, event, unit_id, domain="", **fields):
        self.rows.append({"event": event, "unit_id": unit_id,
                          "domain": domain, **fields})


class _OrderRunner:
    emit_event = None

    def __init__(self, order):
        self.order = order

    def run_unit(self, unit_id, domain_id, params, **kwargs):
        self.order.append(unit_id)
        return UnitResult(unit_id=unit_id, domain_id=domain_id, status="ok")


def _orch(cfg, order):
    ws = Workspace(pathlib.Path(tempfile.mkdtemp()))
    o = Orchestrator(cfg, DomainRegistry(cfg), ws, None, [])
    o._make_runner = lambda: _OrderRunner(order)
    return o


def _frags():
    return [
        {"fragment_id": "F-1", "domain": "execute", "deps": [],
         "text": "a", "path_weight": 1.0, "weight": 1.0},
        {"fragment_id": "F-2", "domain": "execute", "deps": [],
         "text": "b", "path_weight": 3.0, "weight": 1.0},
        {"fragment_id": "F-3", "domain": "execute", "deps": [],
         "text": "c", "path_weight": 2.0, "weight": 1.0},
    ]


def test_weighted_schedule_orders_ready_by_path_weight():
    order = []
    o = _orch(EngineConfig(max_parallel_units=1,
                           weighted_scheduling_enabled=True,
                           weighted_scheduling_shadow=False), order)
    o.run(_frags(), "task")
    assert order == ["F-2", "F-3", "F-1"]


def test_weighted_schedule_shadow_does_not_change_order():
    order = []
    o = _orch(EngineConfig(max_parallel_units=1,
                           weighted_scheduling_enabled=False,
                           weighted_scheduling_shadow=True), order)
    o.trace = _Trace()
    o.run(_frags(), "task")
    assert order == ["F-1", "F-2", "F-3"]
    rows = [r for r in o.trace.rows if r["event"] == "schedule_priority_shadow"]
    assert rows and rows[0]["suggested"] == ["F-2", "F-3", "F-1"]
    assert rows[0]["applied"] is False
