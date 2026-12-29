import pathlib
import tempfile

from wuxing.config import EngineConfig
from wuxing.llm.mock import MockLlmProvider
from wuxing.orchestrator import Orchestrator
from wuxing.protocols import UnitResult
from wuxing.registry import DomainRegistry
from wuxing.tools.builtin import BUILTIN_TOOLS
from wuxing.workspace import Workspace


class Trace:
    def __init__(self):
        self.rows = []

    def log(self, event, unit_id, domain="", **fields):
        self.rows.append({"event": event, "unit_id": unit_id,
                          "domain": domain, **fields})


class _FailRunner:
    emit_event = None

    def run_unit(self, unit_id, domain_id, params, **kwargs):
        return UnitResult(unit_id=unit_id, domain_id=domain_id,
                          status="failed", error="boom")


def _mk_orch():
    cfg = EngineConfig()
    ws = Workspace(pathlib.Path(tempfile.mkdtemp()))
    return Orchestrator(cfg, DomainRegistry(cfg), ws,
                        MockLlmProvider(), BUILTIN_TOOLS(ws))


def test_schedule_wave_trace():
    o = _mk_orch()
    o.trace = Trace()
    frags = [{"fragment_id": "F-1", "domain": "execute", "deps": []},
             {"fragment_id": "F-2", "domain": "execute", "deps": []}]
    o.run(frags, "trace")
    waves = [r for r in o.trace.rows if r["event"] == "schedule_wave"]
    assert waves and waves[0]["ready"] >= 1
    assert waves[0]["overflow"] == 0


def test_dep_failed_start_trace():
    o = _mk_orch()
    o._make_runner = lambda: _FailRunner()
    o.trace = Trace()
    frags = [{"fragment_id": "F-1", "domain": "execute", "deps": []},
             {"fragment_id": "F-2", "domain": "execute", "deps": ["F-1"]}]
    o.run(frags, "trace")
    rows = [r for r in o.trace.rows if r["event"] == "dep_failed_start"]
    assert rows and rows[0]["unit_id"] == "F-2"
    assert rows[0]["deps"] == ["F-1"]
