"""完成真实性门：自动补终态 verify + 参数增强 + 门槛。"""
import pathlib
import time

from wuxing.config import EngineConfig
from wuxing.engine import Engine
from wuxing.protocols import UnitResult
from wuxing.runner import Runner
from wuxing.workspace import Workspace


def _eng(tmp_path, *, enabled=True):
    eng = Engine(cfg=EngineConfig(completion_gate_enabled=enabled,
                                  speed_tier="normal", auto_tier=False),
                 workdir=pathlib.Path(tmp_path), auto_confirm=True)
    eng._task_started_at = time.time() - 60
    eng._fixed_fragments = [
        {"fragment_id": "F-1", "domain": "plan", "deps": [],
         "text": "规划", "deliverables": ["decision"], "attempts": 0},
        {"fragment_id": "F-2", "domain": "execute", "deps": ["F-1"],
         "text": "生成 mp4 视频", "deliverables": ["text"], "attempts": 0},
        {"fragment_id": "F-3", "domain": "execute", "deps": ["F-1"],
         "text": "校验产物", "deliverables": ["decision"], "attempts": 0},
    ]
    return eng


def test_execute_task_gets_terminal_goal_verify(tmp_path):
    frags = _eng(tmp_path)._build_fragments("生成一个 mp4 视频")
    goals = [f for f in frags if f.get("goal")]
    assert len(goals) == 1
    frag = goals[0]
    assert frag["domain"] == "verify" and frag.get("terminal") is True
    assert set(frag["deps"]) >= {"F-1", "F-2", "F-3"}
    assert "mp4" in frag["goal"]["extensions"]


def test_existing_terminal_verify_gets_goal_verify_too(tmp_path):
    eng = _eng(tmp_path)
    eng._fixed_fragments.append(
        {"fragment_id": "V-1", "domain": "verify", "deps": ["F-2", "F-3"],
         "text": "验收", "deliverables": ["decision"], "attempts": 0})
    frags = eng._build_fragments("生成一个 mp4 视频")
    goals = [f for f in frags if f.get("goal")]
    assert [f["fragment_id"] for f in goals] == ["F-verify-goal"]
    assert "V-1" in goals[0]["deps"]


def test_no_execute_no_goal_verify(tmp_path):
    eng = _eng(tmp_path)
    eng._fixed_fragments = [
        {"fragment_id": "F-1", "domain": "plan", "deps": [],
         "text": "规划", "deliverables": ["decision"], "attempts": 0}]
    frags = eng._build_fragments("解释一下这个概念")
    assert not [f for f in frags if f.get("goal")]


def test_disabled_flag_keeps_old_shape(tmp_path):
    frags = _eng(tmp_path, enabled=False)._build_fragments("生成一个 mp4 视频")
    assert not [f for f in frags if f.get("goal")]


def test_goal_verify_is_idempotent(tmp_path):
    eng = _eng(tmp_path)
    first = eng._build_fragments("生成一个 mp4 视频")
    eng._fixed_fragments = first
    second = eng._build_fragments("生成一个 mp4 视频")
    assert len([f for f in second if f.get("goal")]) == 1


def test_augment_params_injects_goal_and_paths(tmp_path):
    from wuxing import completion

    ws = Workspace(pathlib.Path(tmp_path))
    media = pathlib.Path(tmp_path) / "deliverables/media/out.mp4"
    media.parent.mkdir(parents=True)
    media.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"0" * 100)
    frag = {"goal": {"extensions": ["mp4"], "paths": [],
                     "since": time.time() - 60}}
    params = {"paths": "deliverables/report.md",
              "result": "旧上下文"}
    out = completion.augment_params(params, frag, ws)
    assert out["require_acceptance"] is True
    assert out["goal_contract"]["extensions"] == ["mp4"]
    assert "deliverables/media/out.mp4" in out["paths"].splitlines()
    assert "任务目标产物" in out["result"]


def _gate_obj(tmp_path):
    obj = object.__new__(Runner)
    obj.cfg = EngineConfig(completion_gate_enabled=True,
                           verify_acceptance_enabled=False,
                           verify_acceptance_stop_rounds=2)
    obj.ws = Workspace(pathlib.Path(tmp_path))
    obj.trace = None
    obj._run_ok = False
    obj._require_run = False
    obj._acceptance_no_progress = 0
    obj._acceptance_last_evidence = None
    obj._acceptance_nudge = False
    obj._messages = []
    obj._fail_reason = ""
    obj._deliverables = []
    return obj


def _goal_params(report="deliverables/report.md"):
    return {"paths": report,
            "goal_contract": {"extensions": ["mp4"], "paths": [],
                              "since": time.time() - 60},
            "require_acceptance": True}


def _verdict():
    return UnitResult(unit_id="V", domain_id="verify", status="ok")


def test_goal_gate_rejects_missing_mp4(tmp_path):
    obj = _gate_obj(tmp_path)
    pathlib.Path(tmp_path, "deliverables").mkdir()
    pathlib.Path(tmp_path, "deliverables/report.md").write_text(
        "完成", encoding="utf-8")
    assert obj._gate_verify_acceptance(
        "V", "verify", _goal_params(), _verdict()) is None
    assert obj._messages and "目标" in obj._messages[-1]["content"]


def test_goal_gate_rejects_self_reported_failure(tmp_path):
    obj = _gate_obj(tmp_path)
    d = pathlib.Path(tmp_path, "deliverables")
    d.mkdir()
    (d / "report.md").write_text("| 4K | ❌ 未达成 |", encoding="utf-8")
    (d / "out.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom" + b"0" * 100)
    assert obj._gate_verify_acceptance(
        "V", "verify", _goal_params(), _verdict()) is None


def test_goal_gate_passes_with_artifact_and_clean_report(tmp_path):
    obj = _gate_obj(tmp_path)
    d = pathlib.Path(tmp_path, "deliverables")
    d.mkdir()
    (d / "report.md").write_text("已完成", encoding="utf-8")
    (d / "out.mp4").write_bytes(b"\x00\x00\x00\x18ftypisom" + b"0" * 100)
    verdict = _verdict()
    assert obj._gate_verify_acceptance(
        "V", "verify", _goal_params(), verdict) is verdict


def test_task_status_goal_verify_overrides_plan_terminal_verify():
    units = [
        UnitResult(unit_id="V-1", domain_id="verify", status="ok",
                   verdict_fail=True),
        UnitResult(unit_id="F-verify-goal", domain_id="verify", status="ok"),
        UnitResult(unit_id="E-1", domain_id="execute", status="ok"),
    ]
    frags = [
        {"fragment_id": "V-1", "domain": "verify", "deps": ["E-1"],
         "terminal": True},
        {"fragment_id": "E-1", "domain": "execute", "deps": []},
        {"fragment_id": "F-verify-goal", "domain": "verify",
         "deps": ["V-1", "E-1"], "terminal": True,
         "goal": {"extensions": ["mp4"]}},
    ]
    assert Engine._task_status(units, frags) == "done"


def test_track_external_outputs_records_bash_file(tmp_path):
    obj = object.__new__(Runner)
    obj.cfg = EngineConfig(external_artifact_tracking_enabled=True)
    obj.ws = Workspace(pathlib.Path(tmp_path))
    obj.trace = None
    obj._deliverables = []
    obj._current_domain_id = "execute"
    (pathlib.Path(tmp_path) / "out.bin").write_bytes(b"x")
    obj._track_external_outputs(time.time() - 60, "E1")
    assert "out.bin" in obj._deliverables
    assert any(a.path == "out.bin" for a in obj.ws.manifest())


def test_track_external_outputs_can_be_disabled(tmp_path):
    obj = object.__new__(Runner)
    obj.cfg = EngineConfig(external_artifact_tracking_enabled=False)
    obj.ws = Workspace(pathlib.Path(tmp_path))
    obj.trace = None
    obj._deliverables = []
    (pathlib.Path(tmp_path) / "out.bin").write_bytes(b"x")
    obj._track_external_outputs(time.time() - 60, "E1")
    assert "out.bin" not in obj._deliverables


def test_acceptance_gate_enabled_by_completion_flag():
    obj = object.__new__(Runner)
    obj.cfg = EngineConfig(completion_gate_enabled=True,
                           verify_acceptance_enabled=False)
    assert obj._acceptance_gate_enabled("verify", {}) is True
    assert obj._acceptance_gate_enabled("execute", {}) is False
    obj.cfg = EngineConfig(completion_gate_enabled=False,
                           verify_acceptance_enabled=False)
    assert obj._acceptance_gate_enabled("verify", {}) is False
    assert obj._acceptance_gate_enabled(
        "verify", {"require_acceptance": True}) is True


def test_read_dependency_guard_blocks_unbound_path(tmp_path):
    from wuxing.registry import DomainRegistry
    from wuxing.tools.builtin import BUILTIN_TOOLS

    class _Llm:
        def __init__(self):
            self.calls = 0

        def name(self):
            return "dep-guard"

        def chat(self, messages, tools=None):
            from wuxing.llm.tool_results import ToolCallResult
            self.calls += 1
            if self.calls == 1:
                return ToolCallResult(
                    text="", tool_calls=[{
                        "name": "read_dependency",
                        "arguments": {"path": "wrong.md"}}])
            return ToolCallResult(
                text="结论：通过", tool_calls=[{
                    "name": "read_dependency",
                    "arguments": {"path": "dep.md"}}])

    cfg = EngineConfig(completion_gate_enabled=True, max_loop_rounds=4,
                       max_unit_budget=4)
    ws = Workspace(pathlib.Path(tmp_path))
    (pathlib.Path(tmp_path) / "dep.md").write_text("依赖", encoding="utf-8")
    r = Runner(cfg, DomainRegistry(cfg), ws, _Llm(), BUILTIN_TOOLS(ws))
    res = r.run_unit("V-1", "verify", {
        "goal": "验收", "paths": "dep.md",
        "dependency_paths": "dep.md"})
    assert res.status == "ok", res.error
    assert any("[guard] read_dependency" in str(line) for line in res.logs)


def test_goal_gate_skips_mechanical_when_no_contract(tmp_path):
    """无机械目标契约（无扩展名/显式路径）：目标 verify 仍由模型终态裁决。"""
    obj = _gate_obj(tmp_path)
    verdict = _verdict()
    params = {"paths": "",
              "goal_contract": {"extensions": [], "paths": [],
                                 "since": 0},
              "require_acceptance": False}
    assert obj._gate_verify_acceptance(
        "V", "verify", params, verdict) is verdict
    assert obj._messages == []


def test_augment_params_no_contract_does_not_require_acceptance(tmp_path):
    from wuxing import completion

    ws = Workspace(pathlib.Path(tmp_path))
    frag = {"goal": {"extensions": [], "paths": [], "since": 0}}
    out = completion.augment_params({"paths": "", "result": ""}, frag, ws)
    assert out["require_acceptance"] is False
    assert out["goal_contract"]["extensions"] == []


def test_missing_dependency_blocks_before_llm(tmp_path):
    from wuxing.orchestrator import Orchestrator

    orch = object.__new__(Orchestrator)
    orch.cfg = EngineConfig(completion_gate_enabled=True)
    orch.ws = Workspace(pathlib.Path(tmp_path))
    done = {"A": UnitResult(unit_id="A", domain_id="execute", status="ok",
                            deliverables=["missing.md"])}
    frag = {"fragment_id": "B", "domain": "execute", "deps": ["A"]}
    res = orch._attempt_unit(frag, "t", lambda event: None, done)
    assert res.status == "failed"
    assert "dependency: missing" in (res.error or "")
