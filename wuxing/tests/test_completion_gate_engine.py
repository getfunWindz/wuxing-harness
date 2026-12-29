"""端到端：只有报告、没有 mp4 → 终态目标 verify 必须让任务 failed。"""
import pathlib

from wuxing.config import EngineConfig
from wuxing.engine import Engine


class _FakeLlm:
    """execute 只写 report.md；verify 永远说通过（模拟模型自欺）。"""

    def name(self):
        return "fake"

    def chat(self, messages, tools=None):
        joined = "\n".join(str(m.get("content") or "") for m in messages)
        if "请验收" in joined or "终态验收" in joined:
            return "TOOLCALL:read_dependency path=report.md\n结论：通过"
        return ("TOOLCALL:write_artifact path=report.md kind=result "
                "content=完成了\n完成声明")


def test_goal_gate_turns_false_done_into_failed(tmp_path):
    eng = Engine(cfg=EngineConfig(
        completion_gate_enabled=True,
        speed_tier="normal", auto_tier=False,
        max_loop_rounds=2, max_unit_budget=2,
        verify_acceptance_stop_rounds=2,
    ), workdir=pathlib.Path(tmp_path), llm=_FakeLlm(), auto_confirm=True)
    eng._task_started_at = 0
    eng._fixed_fragments = [
        {"fragment_id": "F-1", "domain": "execute", "deps": [],
         "text": "生成一个 mp4 视频", "deliverables": ["text"], "attempts": 0},
    ]
    res = eng.run_task("生成一个 mp4 视频")
    assert res.status == "failed", res.report
    assert res.goal_verified is False
    # P2-C：目标门未通过——execute 单元的 success 不得写入智脑
    assert not any(c.get("success") and c.get("domain") == "execute"
                   for c in eng.brain_memory.cases)
    assert any(u.domain_id == "verify" and u.unit_id == "F-verify-goal"
               for u in res.units)
    assert "验收判据未满足" in res.report


class _SelfContradictingLlm:
    """execute 产出 mp4 样片 + 自述“未达成”报告；verify 仍说通过。"""

    def name(self):
        return "self-contradicting"

    def chat(self, messages, tools=None):
        from wuxing.llm.tool_results import ToolCallResult

        joined = "\n".join(str(m.get("content") or "") for m in messages)
        if "请验收" in joined or "终态验收" in joined:
            return ToolCallResult(
                text="结论：通过",
                tool_calls=[{"name": "read_dependency",
                             "arguments": {"path": "deliverables/report.md"}}])
        return ToolCallResult(
            text="完成声明",
            tool_calls=[
                {"name": "write_artifact", "arguments": {
                    "path": "deliverables/media/out.mp4", "kind": "result",
                    "content": "\x00\x00\x00\x18ftypisom" + "0" * 100}},
                {"name": "write_artifact", "arguments": {
                    "path": "deliverables/report.md", "kind": "result",
                    "content": "| 4K | ❌ 未达成 |"}},
            ])


def test_self_reported_failure_blocks_done_even_with_mp4(tmp_path):
    """复现工作区三：mp4 样片存在，但交付清单自述“未达成” → 不得 done。"""
    eng = Engine(cfg=EngineConfig(
        completion_gate_enabled=True,
        speed_tier="normal", auto_tier=False,
        max_loop_rounds=2, max_unit_budget=2,
        verify_acceptance_stop_rounds=2,
    ), workdir=pathlib.Path(tmp_path), llm=_SelfContradictingLlm(),
        auto_confirm=True)
    eng._task_started_at = 0
    eng._fixed_fragments = [
        {"fragment_id": "F-1", "domain": "execute", "deps": [],
         "text": "生成一个 mp4 视频", "deliverables": ["text"], "attempts": 0},
    ]
    res = eng.run_task("生成一个 mp4 视频")
    assert res.status == "failed", res.report
    assert (pathlib.Path(tmp_path) / "deliverables/report.md").is_file()
    assert (pathlib.Path(tmp_path) / "deliverables/media/out.mp4").is_file()


def test_goal_verified_requires_goal_unit_ok():
    from wuxing.engine import Engine
    from wuxing.protocols import UnitResult

    frags = [{"fragment_id": "F-verify-goal",
              "goal": {"extensions": ["mp4"]}}]
    bad = [UnitResult(unit_id="F-verify-goal", domain_id="verify",
                      status="failed")]
    good = [UnitResult(unit_id="F-verify-goal", domain_id="verify",
                       status="ok")]
    assert Engine._goal_verified(bad, frags, "done") is False
    assert Engine._goal_verified(good, frags, "done") is True
    # 旧形状（无目标门）：done 即视为已验证（保持学习循环旧行为）
    assert Engine._goal_verified(good, [], "done") is True


class _GoodLlm:
    """execute 产出真实 mp4；verify 读产物后判通过。"""

    def name(self):
        return "good"

    def chat(self, messages, tools=None):
        from wuxing.llm.tool_results import ToolCallResult

        joined = "\n".join(str(m.get("content") or "") for m in messages)
        if "请验收" in joined or "终态验收" in joined:
            return ToolCallResult(
                text="结论：通过",
                tool_calls=[{"name": "read_dependency",
                             "arguments": {"path": "deliverables/out.mp4"}}])
        return ToolCallResult(
            text="完成声明",
            tool_calls=[{"name": "write_artifact", "arguments": {
                "path": "deliverables/out.mp4", "kind": "result",
                "content": "\x00\x00\x00\x18ftypisom" + "0" * 100}}])


def test_verified_goal_commits_brain_success(tmp_path):
    eng = Engine(cfg=EngineConfig(
        completion_gate_enabled=True,
        speed_tier="normal", auto_tier=False,
        max_loop_rounds=3, max_unit_budget=3,
        verify_acceptance_stop_rounds=2,
    ), workdir=pathlib.Path(tmp_path), llm=_GoodLlm(), auto_confirm=True)
    eng._task_started_at = 0
    eng._fixed_fragments = [
        {"fragment_id": "F-1", "domain": "execute", "deps": [],
         "text": "生成一个 mp4 视频", "deliverables": ["text"], "attempts": 0},
    ]
    res = eng.run_task("生成一个 mp4 视频")
    assert res.status == "done", res.report
    assert res.goal_verified is True
    assert any(c.get("success") and c.get("domain") == "execute"
               for c in eng.brain_memory.cases)
