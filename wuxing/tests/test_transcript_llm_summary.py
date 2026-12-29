"""4B-3：LLM 摘要影子观测（默认关；只生成 + trace，不替换输入）。"""
from wuxing.config import EngineConfig
from wuxing.registry import DomainRegistry
from wuxing.runner import Runner
from wuxing.workspace import Workspace


class _Trace:
    def __init__(self):
        self.events = []

    def log(self, event, *args, **kwargs):
        self.events.append((event, kwargs))


class _FakeLlm:
    def __init__(self, reply="LLM摘要：完成 A；产物 a.py", fail=False):
        self.reply = reply
        self.fail = fail
        self.calls = []
        self.usage_history = []

    def chat(self, messages, tools=None):
        self.calls.append(messages)
        if self.fail:
            raise RuntimeError("summary provider down")
        self.usage_history.append({"input": 120, "output": 30,
                                   "cache_read": 0, "cache_write": 0})
        return self.reply


def _rows():
    return [
        {"seq": 1, "kind": "task", "text": "任务T"},
        {"seq": 2, "kind": "assistant", "unit_id": "U1", "round": 1,
         "text": "实现 a.py"},
        {"seq": 3, "kind": "tool_result", "unit_id": "U1", "round": 1,
         "tool": "write_file", "status": "ok", "text": "written a.py"},
        {"seq": 4, "kind": "unit_end", "unit_id": "U1", "domain": "execute",
         "status": "ok", "artifacts": ["a.py"]},
        {"seq": 5, "kind": "assistant", "unit_id": "U2", "round": 1,
         "text": "范围外不应出现"},
    ]


def test_build_llm_summary_messages_range_and_cap():
    from wuxing.transcript_summary import build_llm_summary_messages
    msgs = build_llm_summary_messages(_rows(), 2, 4, max_input_chars=2000)
    assert [m["role"] for m in msgs] == ["system", "user"]
    body = msgs[1]["content"]
    assert "a.py" in body and "U1" in body
    assert "范围外不应出现" not in body
    assert "压缩" in msgs[0]["content"] or "压缩" in body
    msgs2 = build_llm_summary_messages(_rows(), 2, 4, max_input_chars=80)
    assert len(msgs2[1]["content"]) < 400


def test_parse_llm_summary_strips_fence_and_caps():
    from wuxing.transcript_summary import parse_llm_summary
    assert parse_llm_summary("```\n摘要A\n```") == "摘要A"
    assert parse_llm_summary("   ") == ""
    assert len(parse_llm_summary("x" * 100, max_chars=10)) == 10


def test_llm_summary_shadow_success_observes_only():
    from wuxing.transcript_summary import llm_summary_shadow
    tr = _Trace()
    llm = _FakeLlm()
    out = llm_summary_shadow(llm, _rows(), seq_from=2, seq_to=4,
                             trace=tr, unit_id="U1", domain_id="execute",
                             mechanical_chars=12)
    assert out["ok"] is True and "完成 A" in out["text"]
    assert len(llm.calls) == 1
    ev = [k for e, k in tr.events if e == "transcript_llm_summary"]
    assert ev and ev[0]["shadow"] is True and ev[0]["applied"] is False
    assert ev[0]["cache_bypass"] is True
    assert ev[0]["usage"]["input"] == 120
    assert ev[0]["mechanical_chars"] == 12


def test_llm_summary_shadow_failure_falls_back():
    from wuxing.transcript_summary import llm_summary_shadow
    tr = _Trace()
    out = llm_summary_shadow(_FakeLlm(fail=True), _rows(), seq_from=2,
                             seq_to=4, trace=tr)
    assert out["ok"] is False and out["fallback"] == "mechanical"
    ev = [k for e, k in tr.events if e == "transcript_llm_summary"]
    assert ev and ev[0]["ok"] is False and ev[0]["fallback"] == "mechanical"


def test_llm_summary_shadow_empty_response_falls_back():
    from wuxing.transcript_summary import llm_summary_shadow
    tr = _Trace()
    out = llm_summary_shadow(_FakeLlm(reply="   "), _rows(), seq_from=2,
                             seq_to=4, trace=tr)
    assert out["ok"] is False and out["fallback"] == "mechanical"


def _runner(tmp_path, flag, llm):
    cfg = EngineConfig(transcript_llm_summary_shadow=flag,
                       transcript_llm_summary_enabled=False)
    r = Runner(cfg, DomainRegistry(cfg), Workspace(tmp_path), llm, [])
    r.trace = _Trace()
    return r


class _Rec:
    def __init__(self, rows):
        self.last_summary = {"seq": 9, "range": [2, 4],
                             "text": "机械摘要"}
        self.store = type("S", (), {"read": staticmethod(lambda: rows)})()


def test_runner_shadow_respects_flag(tmp_path):
    llm = _FakeLlm()
    r = _runner(tmp_path, False, llm)
    r.transcript = _Rec(_rows())
    r._maybe_llm_summary_shadow("U1", "execute")
    assert llm.calls == []

    llm2 = _FakeLlm()
    r2 = _runner(tmp_path, True, llm2)
    r2.transcript = _Rec(_rows())
    r2._maybe_llm_summary_shadow("U1", "execute")
    assert len(llm2.calls) == 1
    assert [k for e, k in r2.trace.events if e == "transcript_llm_summary"]


def test_build_projected_messages_triggers_shadow(tmp_path):
    """接线：_build_projected_messages 在机械摘要后触发影子调用。"""
    llm = _FakeLlm()
    r = _runner(tmp_path, True, llm)

    class _Rec:
        def __init__(self):
            self.last_summary = {"seq": 9, "range": [1, 4], "text": "机械摘要"}
            self.store = type("S", (), {"read": staticmethod(lambda: _rows())})()

        def ensure_summary(self, **kwargs):
            return 9

    r.transcript = _Rec()
    r._build_projected_messages(
        unit_id="U1", domain_id="plan", prompt="p", system_text="s",
        skill_index_msg=None, params={"task": "T"}, old_messages=[],
        skip=False, heartbeat=False)
    assert len(llm.calls) == 1
    assert [k for e, k in r.trace.events if e == "transcript_llm_summary"]


def test_shadow_does_not_write_summary_entry(tmp_path):
    """影子只观测：机械 summary 条数不变（不新增 LLM summary 条目）。"""
    from wuxing.transcript import TranscriptRecorder, TranscriptStore
    store = TranscriptStore(tmp_path / "t.jsonl")
    rec = TranscriptRecorder(store, "t1")
    rec.task(text="T", fingerprint="fp", workspace="w", mode="m")
    for i in range(8):
        rec.unit_end(unit_id=f"U{i}", status="ok", artifacts=[f"f{i}.py"])
    rec.ensure_summary(max_entries=4, keep_entries=2, token_budget=10**9)
    before = sum(1 for x in store.read() if x["kind"] == "summary")

    r = _runner(tmp_path, True, _FakeLlm())
    r.transcript = rec
    r._maybe_llm_summary_shadow("U1", "execute")
    after = sum(1 for x in store.read() if x["kind"] == "summary")
    assert after == before == 1


def test_build_projected_messages_applies_llm_by_default(tmp_path):
    """默认应用档：ensure_summary 收到 llm + apply_llm=True。"""
    cfg = EngineConfig(transcript_llm_summary_enabled=True)
    llm = _FakeLlm()
    r = Runner(cfg, DomainRegistry(cfg), Workspace(tmp_path), llm, [])
    r.trace = _Trace()

    class _Rec:
        def __init__(self):
            self.last_summary = None
            self.kwargs = {}
            self.store = type("S", (), {"read": staticmethod(lambda: _rows())})()

        def ensure_summary(self, **kwargs):
            self.kwargs = kwargs
            self.last_summary = {"seq": 9, "range": [1, 4],
                                 "text": "机械摘要", "source": "mechanical"}
            return 9

    rec = _Rec()
    r.transcript = rec
    r._build_projected_messages(
        unit_id="U1", domain_id="plan", prompt="p", system_text="s",
        skill_index_msg=None, params={"task": "T"}, old_messages=[],
        skip=False, heartbeat=False)
    assert rec.kwargs.get("apply_llm") is True
    assert rec.kwargs.get("llm") is llm
