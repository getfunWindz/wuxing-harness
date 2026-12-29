"""TDD：宽 DAG 并发压测（mock）——并行度天花板验证（确定性口径）。

口径：Barrier(4) 强制 4 个单元必须同时在跑才放行——若调度未并行，
会有单元在 3s 内等不到同伴而 BrokenBarrierError（确定性失败，无时序抖动）。
墙钟曲线由 pilot bench 采集（不作为单测断言）。
"""
import pathlib
import tempfile
import threading
import time

from wuxing.config import EngineConfig
from wuxing.orchestrator import Orchestrator
from wuxing.protocols import UnitResult
from wuxing.registry import DomainRegistry
from wuxing.workspace import Workspace


class _CountingRunner:
    emit_event = None

    def __init__(self, state, barrier):
        self.state = state
        self.barrier = barrier

    def run_unit(self, unit_id, domain_id, params, resume_session=None,
                 bypass_confirm=False, continue_from=None, cancel=None,
                 llm_candidate=0):
        with self.state["lock"]:
            self.state["active"] += 1
            self.state["max_active"] = max(self.state["max_active"],
                                           self.state["active"])
        try:
            if self.barrier is not None:
                self.barrier.wait(timeout=3)  # 4 单元必须真正同时在跑
            else:
                time.sleep(0.05)
        finally:
            with self.state["lock"]:
                self.state["active"] -= 1
        return UnitResult(unit_id=unit_id, domain_id=domain_id, status="ok")


def _bench(parallel: int, n_units: int = 4) -> dict:
    cfg = EngineConfig(max_parallel_units=parallel)
    ws = Workspace(pathlib.Path(tempfile.mkdtemp()))
    state = {"lock": threading.Lock(), "active": 0, "max_active": 0}
    barrier = threading.Barrier(n_units) if parallel >= n_units else None
    o = Orchestrator(cfg, DomainRegistry(cfg), ws, None, [])
    o._make_runner = lambda: _CountingRunner(state, barrier)
    frags = [{"fragment_id": f"F-{i}", "domain": "execute", "deps": [],
              "text": f"t{i}"} for i in range(n_units)]
    o.run(frags, "bench")
    return state["max_active"]


def test_wide_dag_concurrency_mock():
    """4 独立单元：parallel=1 严格串行（=1）；parallel=4 必须满并发（=4，屏障证据）。"""
    assert _bench(1) == 1, "串行必须严格 1"
    assert _bench(4) == 4, "并发必须真正同时执行 4 个单元（屏障放行）"


class _TimedRunner:
    """记录每个单元开始时间；按 unit_id 延迟（连续调度证据）。"""
    emit_event = None

    def __init__(self, starts, lock):
        self.starts = starts
        self.lock = lock

    def run_unit(self, unit_id, domain_id, params, resume_session=None,
                 bypass_confirm=False, continue_from=None, cancel=None,
                 llm_candidate=0):
        with self.lock:
            self.starts[unit_id] = time.perf_counter()
        delay = 0.30 if unit_id == "A" else 0.05
        time.sleep(delay)
        return UnitResult(unit_id=unit_id, domain_id=domain_id, status="ok")


def _timed_starts(continuous: bool) -> tuple:
    cfg = EngineConfig(max_parallel_units=2,
                       continuous_scheduling_enabled=continuous)
    ws = Workspace(pathlib.Path(tempfile.mkdtemp()))
    starts: dict = {}
    lock = threading.Lock()
    o = Orchestrator(cfg, DomainRegistry(cfg), ws, None, [])
    o._make_runner = lambda: _TimedRunner(starts, lock)
    frags = [
        {"fragment_id": "A", "domain": "execute", "deps": [], "text": "A"},
        {"fragment_id": "B", "domain": "execute", "deps": [], "text": "B"},
        {"fragment_id": "C", "domain": "execute", "deps": ["B"], "text": "C"},
    ]
    t0 = time.perf_counter()
    o.run(frags, "bench")
    return t0, starts


def test_continuous_scheduling_refills_before_wave_end():
    t0, starts = _timed_starts(True)
    assert starts["C"] - t0 < 0.25, \
        f"C 应在 A 结束前补位（实测 C@{starts['C'] - t0:.2f}s）"


def test_wave_scheduling_waits_for_whole_batch_when_disabled():
    t0, starts = _timed_starts(False)
    assert starts["C"] - t0 >= 0.28, \
        f"关闭连续调度时 C 应等 A+B 整波（实测 C@{starts['C'] - t0:.2f}s）"
