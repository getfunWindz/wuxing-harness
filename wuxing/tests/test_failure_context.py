"""失败/恢复上下文（2026-11-20）：分类 + 已尝试 + 下一步，注入到重试/恢复轮。"""
import pathlib

from wuxing.config import EngineConfig
from wuxing.failure_context import (
    build_failure_context,
    last_failures_by_unit,
    next_step_for,
)
from wuxing.protocols import UnitResult


def test_next_step_for_known_classes():
    for failure_class in ("provider", "budget", "stalled", "contract",
                          "acceptance", "tool", "param", "unknown"):
        assert next_step_for(failure_class)


def test_build_failure_context_has_class_attempts_error_next():
    text = build_failure_context(
        failure_class="provider", error="timeout", attempts=2,
        status="failed", source="retry")
    assert text.startswith("[失败上下文]")
    assert "provider" in text
    assert "2 次" in text
    assert "timeout" in text
    assert "下一步" in text
    assert "retry" in text


def test_build_failure_context_truncates_error():
    text = build_failure_context(failure_class="unknown", error="x" * 2000)
    assert len(text) < 900


def test_last_failures_by_unit_filters_ok_and_empty():
    units = [
        UnitResult(unit_id="U1", domain_id="execute", status="failed",
                   failure_class="provider", error="e"),
        UnitResult(unit_id="U2", domain_id="execute", status="ok"),
        UnitResult(unit_id="U3", domain_id="verify", status="failed",
                   error="contract missing"),
        UnitResult(unit_id="U4", domain_id="execute", status="failed"),
    ]
    rows = last_failures_by_unit(units)
    assert set(rows) == {"U1", "U3"}
    assert rows["U1"]["failure_class"] == "provider"
    assert rows["U3"]["error"].startswith("contract")


def test_retry_passes_prior_failure_to_attempt():
    from wuxing.orchestrator import Orchestrator

    obj = object.__new__(Orchestrator)
    obj.cfg = EngineConfig(provider_retry_max=1, provider_retry_backoff_s=0)
    obj.llm_candidate_count = None
    obj.llm_for = None
    obj.session_transcript = None
    obj.trace = None
    calls: list = []

    def attempt(frag, task_text, emit, done, *args, **kwargs):
        calls.append(kwargs.get("prior_failure"))
        if len(calls) == 1:
            return UnitResult(unit_id="U1", domain_id="execute",
                              status="failed", failure_class="provider",
                              error="timeout")
        return UnitResult(unit_id="U1", domain_id="execute", status="ok")

    obj._attempt_unit = attempt
    obj._append_t1_unit = lambda *a, **k: None
    obj._note_auto_retry = lambda *a, **k: None
    result = obj._run_one({"fragment_id": "U1", "domain": "execute"},
                          "task", lambda event: None, {})
    assert result.status == "ok"
    assert calls[0] is None
    assert calls[1]["failure_class"] == "provider"
    assert calls[1]["error"] == "timeout"


def test_runner_injects_failure_context_before_prompt(tmp_path):
    from wuxing.conversation import ConversationState
    from wuxing.registry import DomainRegistry
    from wuxing.runner import Runner
    from wuxing.tools.loader import load_tools
    from wuxing.workspace import Workspace

    class _SeenLlm:
        def __init__(self):
            self.seen = []

        def name(self):
            return "seen"

        def chat(self, messages, tools=None):
            from wuxing.llm.tool_results import ToolCallResult
            self.seen.append([dict(m) for m in messages])
            return ToolCallResult(text="完成", tool_calls=[
                {"name": "write_artifact",
                 "arguments": {"path": "x.md", "kind": "result",
                               "content": "v"}}])

    ws = Workspace(pathlib.Path(tmp_path))
    cfg = EngineConfig(projection_enabled=False)
    llm = _SeenLlm()
    conversation = ConversationState(pathlib.Path(tmp_path) / "conv.jsonl")
    runner = Runner(cfg, DomainRegistry(cfg), ws, llm, load_tools(ws),
                    conversation=conversation)
    context = build_failure_context(failure_class="provider", error="timeout",
                                    attempts=2)
    runner.run_unit("U-1", "execute",
                    {"goal": "g", "task": "t", "failure_context": context})
    contents = [str(m.get("content", "")) for m in llm.seen[0]]
    failure_idx = next(i for i, text in enumerate(contents)
                       if text.startswith("[失败上下文]"))
    prompt_idx = next(i for i, text in enumerate(contents)
                      if "任务背景" in text)
    assert failure_idx < prompt_idx


def test_unit_summary_respects_reply_and_tool_limits(tmp_path):
    from wuxing.session_transcript import SessionTranscript, append_unit_summary

    transcript = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    append_unit_summary(
        transcript, unit_id="U-1", domain="execute", status="ok",
        reply="x" * 1000,
        logs=[f"[tool] call-{i}" for i in range(10)],
        reply_limit=50, tool_ref_limit=2)
    content = transcript.messages()[-1]["content"]
    assert "x" * 50 in content and "x" * 51 not in content
    assert "call-9" in content and "call-8" in content
    assert "call-7" not in content


def test_unit_summary_includes_failure_next_step(tmp_path):
    from wuxing.session_transcript import SessionTranscript, append_unit_summary

    transcript = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    append_unit_summary(
        transcript, unit_id="U-1", domain="execute", status="failed",
        failure_class="provider", error="timeout", attempts=2)
    content = transcript.messages()[-1]["content"]
    assert "provider" in content
    assert "2 次" in content
    assert "下一步" in content
