"""P0 缓存前缀诊断（2026-11-22）：实际前缀指纹与首个差异层。

口径：
- `prefix_fingerprint(system, tools, messages)` = provider 实际 payload 的规范化哈希
  （含 tools；message 内部 `_` 键剥除）。
- `first_diff(prev, cur)` = 首个断层的层名 + 消息索引；无差异 = `none/None`。
- `_chat_traced` 把两者写入 `llm_call` trace 字段，不改消息字节。
"""
from __future__ import annotations

from wuxing.prefix_diff import first_diff, prefix_fingerprint, snapshot
from wuxing.runner_llm import RunnerLlmMixin
from wuxing.trace import TraceLogger
from wuxing.usage_tracker import UsageTracker


def _snap(system="S", tools=None, messages=None):
    return snapshot(system, tools or [], messages or [])


def test_fingerprint_is_stable_for_same_payload():
    a = prefix_fingerprint("S", [{"name": "t"}],
                           [{"role": "user", "content": "hi"}])
    b = prefix_fingerprint("S", [{"name": "t"}],
                           [{"role": "user", "content": "hi"}])
    assert a == b
    assert len(a) == 16


def test_fingerprint_covers_tools_and_messages():
    base = prefix_fingerprint("S", [{"name": "t"}],
                              [{"role": "user", "content": "hi"}])
    assert base != prefix_fingerprint(
        "S", [{"name": "t2"}], [{"role": "user", "content": "hi"}])
    assert base != prefix_fingerprint(
        "S", [{"name": "t"}], [{"role": "user", "content": "bye"}])


def test_fingerprint_ignores_internal_keys():
    a = prefix_fingerprint("S", [], [
        {"role": "user", "content": "hi", "_pinned": True, "_t1": True}])
    b = prefix_fingerprint("S", [], [{"role": "user", "content": "hi"}])
    assert a == b


def test_first_diff_reports_message_index():
    prev = _snap(messages=[
        {"role": "system", "content": "S"},
        {"role": "user", "content": "a"},
    ])
    cur = _snap(messages=[
        {"role": "system", "content": "S"},
        {"role": "user", "content": "b"},
    ])
    assert first_diff(prev, cur) == {"break_layer": "messages",
                                     "first_diff_index": 1}


def test_first_diff_reports_appended_message():
    prev = _snap(messages=[{"role": "user", "content": "a"}])
    cur = _snap(messages=[
        {"role": "user", "content": "a"},
        {"role": "assistant", "content": "b"},
    ])
    assert first_diff(prev, cur) == {"break_layer": "messages",
                                     "first_diff_index": 1}


def test_first_diff_reports_system_and_tools_layers():
    prev = _snap(system="S1", tools=[{"name": "t"}])
    assert first_diff(
        prev, _snap(system="S2", tools=[{"name": "t"}]))["break_layer"] == "system"
    assert first_diff(
        prev, _snap(system="S1", tools=[{"name": "t2"}]))["break_layer"] == "tools"


def test_first_diff_none_when_identical():
    prev = _snap()
    assert first_diff(prev, _snap()) == {"break_layer": "none",
                                         "first_diff_index": None}


class _FakeLlm:
    def name(self):
        return "fake"

    def chat(self, messages, tools=None):
        return "ok"


class _TracedRunner(RunnerLlmMixin):
    """最小桩：只覆盖 `_chat_traced` 需要的属性。"""

    def __init__(self, trace_path):
        self._messages = [
            {"role": "system", "content": "S"},
            {"role": "user", "content": "a"},
        ]
        self._tool_schemas = [{"name": "t"}]
        self.trace = TraceLogger(trace_path)
        self._rounds = 1
        self.emit_event = None
        self._usage = UsageTracker(_FakeLlm())
        self._prev_prefix_snapshot = None

    def _trace_fields(self):
        return {}

    def _chat_with_tools(self, llm, on_delta=None):
        return "ok"


def test_chat_traced_records_actual_prefix_and_diff(tmp_path):
    path = tmp_path / "trace.jsonl"
    runner = _TracedRunner(path)
    llm = _FakeLlm()
    runner._chat_traced(llm, "F-1", "execute")
    runner._messages.append({"role": "assistant", "content": "b"})
    runner._rounds = 2
    runner._chat_traced(llm, "F-1", "execute")

    rows = [r for r in TraceLogger(path).load() if r["event"] == "llm_call"]
    assert len(rows) == 2
    assert rows[0]["prefix_fp_actual"]
    assert rows[0]["cache_prefix_diff"]["break_layer"] == "none"
    assert rows[1]["prefix_fp_actual"] != rows[0]["prefix_fp_actual"]
    assert rows[1]["cache_prefix_diff"]["break_layer"] == "messages"
    assert rows[1]["cache_prefix_diff"]["first_diff_index"] == 2
    assert rows[1]["cache_prefix_diff"]["prefix_fp_actual"] == \
        rows[1]["prefix_fp_actual"]
