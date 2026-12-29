import pathlib
import tempfile

from wuxing.config import EngineConfig
from wuxing.orchestrator import Orchestrator
from wuxing.protocols import UnitResult
from wuxing.registry import DomainRegistry
from wuxing.session_pool import SessionPool, fsc_key
from wuxing.workspace import Workspace


class _Runner:
    emit_event = None

    def __init__(self, seen):
        self.seen = seen
        self._messages = [{"role": "assistant", "content": "done"}]

    def run_unit(self, unit_id, domain_id, params, **kwargs):
        self.seen["continue_from"] = kwargs.get("continue_from")
        return UnitResult(unit_id=unit_id, domain_id=domain_id, status="ok")


def test_stale_session_injects_warning():
    cfg = EngineConfig()
    ws = Workspace(pathlib.Path(tempfile.mkdtemp()))
    pool = SessionPool(retention_rounds=0, stale_rounds=1)
    key = fsc_key("execute", "更新 docs/a.md", "")
    pool.retain(key, "execute", [{"role": "user", "content": "old"}],
                unit_id="U-1", current_round=1, task_fp="old-task")
    seen = {}
    o = Orchestrator(cfg, DomainRegistry(cfg), ws, None, [],
                     session_pool=pool)
    o._make_runner = lambda: _Runner(seen)
    o.run([{"fragment_id": "F-1", "domain": "execute", "deps": [],
            "text": "更新 docs/a.md", "deliverables": ["code"]}], "new task")
    msgs = seen.get("continue_from") or []
    assert msgs and "[FSC 陈旧提示]" in str(msgs[0].get("content", ""))
