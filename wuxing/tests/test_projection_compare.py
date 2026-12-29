import json

from wuxing.config import EngineConfig
from wuxing.engine import Engine
from wuxing.llm.mock import MockLlmProvider


class RecordingMock(MockLlmProvider):
    def __init__(self):
        super().__init__()
        self.seen = []

    def chat(self, messages, tools=None):
        self.seen.append([dict(m) for m in messages])
        return super().chat(messages, tools=tools)


def _run(tmp_path, llm=None, **flags):
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = EngineConfig(use_real_shape=False, fsc_enabled=False, **flags)
    eng = Engine(cfg=cfg, workdir=ws, llm=llm or MockLlmProvider())
    eng.run_task("写一个 hello 文件", conversation=None)
    trace = [json.loads(x) for x in (ws / ".wuxing" / "trace.jsonl")
             .read_text(encoding="utf-8").splitlines()]
    return ws, trace


def test_projection_shadow_logs_compare_without_changing_messages(tmp_path):
    _, trace = _run(tmp_path, transcript_enabled=True,
                    projection_enabled=False, projection_shadow=True)
    rows = [r for r in trace if r.get("event") == "projection_compare"]
    assert rows and "old_tokens" in rows[0] and "prefix_fp" in rows[0]
    assert not [r for r in trace if r.get("event") == "projection_applied"]


def test_projection_enabled_applies_for_plan_and_execute(tmp_path):
    _, trace = _run(tmp_path, transcript_enabled=True, projection_enabled=True,
                    projection_shadow=True)
    applied = [r for r in trace if r.get("event") == "projection_applied"]
    assert applied and {r.get("domain") for r in applied} & {"plan", "execute"}


def test_projected_messages_have_system_role_and_no_manifest_with_unit(tmp_path):
    # F5（2026-11-30）：有 unit 层时不注入 manifest。
    llm = RecordingMock()
    _run(tmp_path, llm=llm, transcript_enabled=True, projection_enabled=True)
    assert llm.seen
    assert llm.seen[0][0]["role"] == "system"
    assert not any(str(m.get("content", "")).startswith("[上下文清单]")
                   for m in llm.seen[0])


def test_projection_manifest_only_without_unit(tmp_path, monkeypatch):
    # F5：无 unit 层时才注入 manifest（保持在最后）。
    from wuxing.runner import Runner
    monkeypatch.setattr(Runner, "_projection_unit_state",
                        lambda self, *a, **k: "")
    llm = RecordingMock()
    _run(tmp_path, llm=llm, transcript_enabled=False, projection_enabled=True)
    assert any(str(m.get("content", "")).startswith("[上下文清单]")
               for m in llm.seen[0])
