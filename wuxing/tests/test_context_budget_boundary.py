"""C 方案（2026-11-30）：自动压缩只在结构化边界（history/digest），不删任意消息。"""
from __future__ import annotations

from wuxing.config import EngineConfig
from wuxing.context_budget import apply_auto_trim, enforce_budget_indexed


def _m(role, content):
    return {"role": role, "content": content}


def test_boundary_only_keeps_non_history_messages():
    msgs = [_m("system", "S"),
            _m("user", "TASK_LAYER"),
            _m("user", "PLAN_LAYER"),
            _m("user", "UNIT_LAYER"),
            _m("user", "[会话历史]\n" + "旧" * 400),
            _m("user", "[上下文清单]")]
    out, trimmed, _kept = enforce_budget_indexed(
        msgs, 120, len, boundary_only=True)
    contents = [m["content"] for m in out]
    for marker in ("TASK_LAYER", "PLAN_LAYER", "UNIT_LAYER", "[上下文清单]"):
        assert marker in contents
    assert not any(t["key"] == "prefix" for t in trimmed)
    assert not any(not m["content"] for m in out)  # 不留空消息


def test_boundary_only_marks_over_budget():
    msgs = [_m("system", "S" * 100), _m("user", "PROMPT" * 100)]
    out, trimmed, _kept = enforce_budget_indexed(
        msgs, 10, len, boundary_only=True)
    assert out == msgs
    assert any(t["key"] == "over_budget" for t in trimmed)


def test_auto_trim_uses_boundary_only():
    cfg = EngineConfig(auto_trim_enabled=True, auto_trim_reserve_tokens=50,
                       auto_trim_output_reserve_tokens=0,
                       auto_trim_trigger_ratio=1.0)
    msgs = [_m("system", "S"),
            _m("user", "MSG-A" * 100),
            _m("user", "MSG-B" * 100),
            _m("user", "PROMPT")]
    out, trimmed, used, auto = apply_auto_trim(msgs, cfg, 300, len)
    assert auto is True and used > 0
    assert [m["content"] for m in out] == [m["content"] for m in msgs]
    assert any(t["key"] == "over_budget" for t in trimmed)


def test_auto_trim_still_shrinks_history():
    cfg = EngineConfig(auto_trim_enabled=True, auto_trim_reserve_tokens=50,
                       auto_trim_output_reserve_tokens=0,
                       auto_trim_trigger_ratio=1.0)
    msgs = [_m("system", "S"),
            _m("user", "[会话历史]\n" + "旧" * 400),
            _m("user", "PROMPT")]
    out, trimmed, _used, auto = apply_auto_trim(msgs, cfg, 300, len)
    assert auto is True
    assert any(t["key"] == "history" for t in trimmed)
    hist = next(m for m in out if m["content"].startswith("[会话历史]"))
    assert len(hist["content"]) < 403
    assert out[-1]["content"] == "PROMPT"


def _split_cfg():
    """window=500 / reserve=50 / output=100 → trigger=350, target=350, cap=400。"""
    return EngineConfig(auto_trim_enabled=True, auto_trim_reserve_tokens=50,
                        auto_trim_output_reserve_tokens=100,
                        auto_trim_trigger_ratio=1.0,
                        auto_trim_target_ratio=0.0,
                        default_context_window=500)


def test_auto_trim_target_miss_marks_over_target():
    """2026-12-06：投影超过滞回目标但未超输入上限 → over_target（软）。"""
    msgs = [_m("system", "S"), _m("user", "A" * 200),
            _m("user", "B" * 150), _m("user", "P")]
    _out, trimmed, _used, auto = apply_auto_trim(msgs, _split_cfg(), 500, len)
    assert auto is True
    assert any(t["key"] == "over_target" for t in trimmed)
    assert not any(t["key"] == "over_budget" for t in trimmed)


def test_auto_trim_cap_exceeded_marks_over_budget():
    """2026-12-06：投影超过模型输入上限 → over_budget（硬）。"""
    msgs = [_m("system", "S"), _m("user", "A" * 300),
            _m("user", "B" * 250), _m("user", "P")]
    _out, trimmed, _used, auto = apply_auto_trim(msgs, _split_cfg(), 500, len)
    assert auto is True
    assert any(t["key"] == "over_budget" for t in trimmed)
    assert not any(t["key"] == "over_target" for t in trimmed)


def test_context_budget_events_split_target_and_cap():
    """runner 层：over_target/over_budget 分别写 trace。"""
    from wuxing.runner_context import RunnerContextMixin

    class _Trace:
        def __init__(self):
            self.rows = []

        def log(self, event, *args, **kwargs):
            self.rows.append({"event": event, **kwargs})

    class _Llm:
        def spec(self):
            return ""

    class _Ctx(RunnerContextMixin):
        def __init__(self, cfg, msgs):
            self.cfg = cfg
            self._messages = list(msgs)
            self.trace = _Trace()

        def _trace_fields(self):
            return {}

    target_msgs = [_m("system", "S"), _m("user", "汉" * 180),
                   _m("user", "P")]
    ctx = _Ctx(_split_cfg(), target_msgs)
    ctx._apply_context_budget(_Llm(), {}, "U-1", "execute", {})
    events = [r["event"] for r in ctx.trace.rows]
    assert "context_over_target" in events
    assert "context_over_budget" not in events

    cap_msgs = [_m("system", "S"), _m("user", "汉" * 250),
                _m("user", "P")]
    ctx2 = _Ctx(_split_cfg(), cap_msgs)
    ctx2._apply_context_budget(_Llm(), {}, "U-2", "execute", {})
    events2 = [r["event"] for r in ctx2.trace.rows]
    assert "context_over_budget" in events2
    assert "context_over_target" not in events2


def test_explicit_budget_keeps_a3_deletion():
    cfg = EngineConfig(auto_trim_enabled=True, auto_trim_reserve_tokens=50,
                       auto_trim_output_reserve_tokens=0,
                       auto_trim_trigger_ratio=1.0)
    msgs = [_m("system", "S"), _m("user", "A" * 100),
            _m("user", "B" * 100), _m("user", "PROMPT")]
    out, trimmed, _used, auto = apply_auto_trim(
        msgs, cfg, 300, len, session_budget=120)
    assert auto is False
    assert len(out) < len(msgs)
    assert any(t["key"] == "prefix" for t in trimmed)
