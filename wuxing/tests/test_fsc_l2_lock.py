import pathlib
import tempfile
import threading

from wuxing.config import EngineConfig
from wuxing.orchestrator import Orchestrator
from wuxing.protocols import UnitResult
from wuxing.registry import DomainRegistry
from wuxing.session_pool import SessionPool
from wuxing.workspace import Workspace


class _Trace:
    def __init__(self):
        self.rows = []

    def log(self, event, unit_id, domain="", **fields):
        self.rows.append({"event": event, "unit_id": unit_id,
                          "domain": domain, **fields})


class _Runner:
    emit_event = None

    def __init__(self, seen):
        self.seen = seen
        self._messages = [{"role": "assistant", "content": "done"}]

    def run_unit(self, unit_id, domain_id, params, **kwargs):
        self.seen["params"] = params
        return UnitResult(unit_id=unit_id, domain_id=domain_id, status="ok")


def test_prefix_lock_race_falls_back_to_readonly_digest(monkeypatch):
    cfg = EngineConfig(fsc_connected_enabled=True,
                       fsc_connected_prefix_score=0.7,
                       max_parallel_units=1)
    pool = SessionPool(retention_rounds=0)
    src_key = ("execute", frozenset({"docs", "shared"}))
    pool.retain(src_key, "execute",
                [{"role": "user", "content": "source history"}],
                unit_id="U-source", current_round=1,
                profile=(0.0, 1.0, 0.0, 0.0), deliverables=("code",))
    src = pool._sessions[src_key]
    ready = threading.Event()
    release = threading.Event()

    def holder():
        pool.acquire_key(src_key)
        ready.set()
        release.wait(timeout=2)
        pool.release_key(src_key)

    t = threading.Thread(target=holder)
    t.start()
    assert ready.wait(timeout=2)
    try:
        # 模拟快照时未锁定、使用时被其他线程锁定的竞态。
        monkeypatch.setattr(pool, "connected_records",
                            lambda exclude_units=(): [(src, False)])
        seen = {}
        o = Orchestrator(cfg, DomainRegistry(cfg),
                         Workspace(pathlib.Path(tempfile.mkdtemp())), None, [],
                         session_pool=pool)
        o._make_runner = lambda: _Runner(seen)
        o.trace = _Trace()
        o.run([{"fragment_id": "F-1", "domain": "execute", "deps": [],
                "text": "更新 docs/a.md", "deliverables": ["code"],
                "domain_profile": {"plan": 0.0, "execute": 1.0,
                                   "verify": 0.0, "user": 0.0}}], "task")
        result = str((seen.get("params") or {}).get("result") or "")
        assert "锁定只读" in result
        events = [r["event"] for r in o.trace.rows]
        assert "fsc_l2_prefix_blocked" in events
        assert "fsc_l2_digest" in events
    finally:
        release.set()
        t.join(timeout=2)
    assert pool.lock_state(src_key) == (False, False)
