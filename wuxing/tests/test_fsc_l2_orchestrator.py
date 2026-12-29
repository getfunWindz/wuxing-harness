import pathlib
import tempfile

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
        self.seen["continue_from"] = kwargs.get("continue_from")
        return UnitResult(unit_id=unit_id, domain_id=domain_id, status="ok")


def _orch(cfg, pool, seen):
    ws = Workspace(pathlib.Path(tempfile.mkdtemp()))
    o = Orchestrator(cfg, DomainRegistry(cfg), ws, None, [],
                     session_pool=pool)
    o._make_runner = lambda: _Runner(seen)
    o.trace = _Trace()
    return o


def test_l2_cross_domain_digest_injected():
    cfg = EngineConfig(fsc_connected_enabled=True)
    pool = SessionPool(retention_rounds=0)
    pool.retain(("verify", frozenset({"docs"})), "verify",
                [{"role": "user", "content": "verification history"}],
                unit_id="U-0", current_round=1,
                profile=(0.0, 0.0, 1.0, 0.0), deliverables=("code",))
    seen = {}
    o = _orch(cfg, pool, seen)
    frag = {"fragment_id": "F-1", "domain": "execute", "deps": [],
            "text": "更新 docs/a.md", "deliverables": ["code"],
            "domain_profile": {"plan": 0.0, "execute": 0.0,
                               "verify": 1.0, "user": 0.0}}
    o.run([frag], "task")
    result = str((seen.get("params") or {}).get("result") or "")
    assert "[跨键连通上下文" in result
    assert "verification history" in result
    events = {r["event"] for r in o.trace.rows}
    assert "fsc_l2_match" in events and "fsc_l2_digest" in events


def test_l2_prefix_when_l1_miss():
    cfg = EngineConfig(fsc_connected_enabled=True)
    pool = SessionPool(retention_rounds=0, max_reuse=99)
    key = ("execute", frozenset({"docs"}))
    pool.retain(key, "execute",
                [{"role": "user", "content": "prefix history"}],
                unit_id="U-0", current_round=1,
                profile=(0.0, 1.0, 0.0, 0.0), deliverables=("code",))
    pool._sessions[key].reuse = 99  # force L1 reuse gate miss; L2 still admissible
    seen = {}
    o = _orch(cfg, pool, seen)
    frag = {"fragment_id": "F-1", "domain": "execute", "deps": [],
            "text": "更新 docs/a.md", "deliverables": ["code"],
            "domain_profile": {"plan": 0.0, "execute": 1.0,
                               "verify": 0.0, "user": 0.0}}
    o.run([frag], "task")
    cont = seen.get("continue_from") or []
    assert cont and "prefix history" in str(cont[0].get("content", ""))
    events = {r["event"] for r in o.trace.rows}
    assert "fsc_l2_prefix" in events


def test_same_wave_siblings_not_visible_to_l2():
    cfg = EngineConfig(fsc_connected_enabled=True, max_parallel_units=1)
    pool = SessionPool(retention_rounds=0)
    seen = {}
    o = _orch(cfg, pool, seen)
    profile = {"plan": 0.0, "execute": 1.0, "verify": 0.0, "user": 0.0}
    frags = [
        {"fragment_id": "F-1", "domain": "execute", "deps": [],
         "text": "更新 docs/a.md", "deliverables": ["code"],
         "domain_profile": profile},
        {"fragment_id": "F-2", "domain": "execute", "deps": [],
         "text": "更新 backend/src/a.py", "deliverables": ["code"],
         "domain_profile": profile},
    ]
    o.run(frags, "task")
    events = [r["event"] for r in o.trace.rows]
    assert "fsc_l2_snapshot" in events
    # 同波次 F-1 完成后不得被 F-2 的 L2 快照看见（快照在波次开始冻结）。
    assert "fsc_l2_digest" not in events
    assert "fsc_l2_prefix" not in events


def test_l2_does_not_duplicate_l1_same_source():
    cfg = EngineConfig(fsc_connected_enabled=True)
    pool = SessionPool(retention_rounds=0)
    key = ("execute", frozenset({"docs"}))
    pool.retain(key, "execute", [{"role": "user", "content": "l1 history"}],
                unit_id="U-0", current_round=1,
                profile=(0.0, 1.0, 0.0, 0.0), deliverables=("code",))
    seen = {}
    o = _orch(cfg, pool, seen)
    frag = {"fragment_id": "F-1", "domain": "execute", "deps": [],
            "text": "更新 docs/a.md", "deliverables": ["code"],
            "domain_profile": {"plan": 0.0, "execute": 1.0,
                               "verify": 0.0, "user": 0.0}}
    o.run([frag], "task")
    events = [r["event"] for r in o.trace.rows]
    assert "fsc_l1_lookup" in events
    assert "fsc_l2_digest" not in events
    assert "fsc_l2_prefix" not in events


def test_cross_turn_same_unit_id_not_excluded():
    cfg = EngineConfig(fsc_connected_enabled=True)
    pool = SessionPool(retention_rounds=0)
    # 历史轮会话 unit_id 与当前碎片相同（unit_id 跨轮复用）——仍应可 L2。
    src_key = ("execute", frozenset({"docs", "shared"}))
    pool.retain(src_key, "execute",
                [{"role": "user", "content": "old turn history"}],
                unit_id="F-1", current_round=1,
                profile=(0.0, 1.0, 0.0, 0.0), deliverables=("code",))
    seen = {}
    o = _orch(cfg, pool, seen)
    frag = {"fragment_id": "F-1", "domain": "execute", "deps": [],
            "text": "更新 docs/a.md", "deliverables": ["code"],
            "domain_profile": {"plan": 0.0, "execute": 1.0,
                               "verify": 0.0, "user": 0.0}}
    o.run([frag], "task")
    result = str((seen.get("params") or {}).get("result") or "")
    assert "[跨键连通上下文" in result


def test_l2_match_trace_has_stale_and_similarity_fields():
    cfg = EngineConfig(fsc_connected_enabled=True)
    pool = SessionPool(retention_rounds=0)
    pool.retain(("execute", frozenset({"docs"})), "execute",
                [{"role": "user", "content": "old"}],
                unit_id="U-0", current_round=1,
                profile=(0.0, 1.0, 0.0, 0.0), deliverables=("code",),
                task_fp="old-fp")
    seen = {}
    o = _orch(cfg, pool, seen)
    frag = {"fragment_id": "F-1", "domain": "execute", "deps": [],
            "text": "更新 docs/a.md", "deliverables": ["code"],
            "domain_profile": {"plan": 0.0, "execute": 1.0,
                               "verify": 0.0, "user": 0.0}}
    o.run([frag], "task")
    row = next(r for r in o.trace.rows if r["event"] == "fsc_l2_match")
    assert row["stale"] is True
    assert row["same_domain"] is True
    assert 0.0 <= row["profile_sim"] <= 1.0
    assert 0.0 <= row["score"] <= 1.0
