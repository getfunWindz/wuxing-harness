from wuxing.config import EngineConfig
from wuxing.domains.defaults import DEFAULT_DOMAINS, DESIGN_DOMAIN
from wuxing.engine import Engine
from wuxing.llm.mock import MockLlmProvider
from wuxing.tools.transcript_tools import (
    RequestContextTool,
    TranscriptReadTool,
    TranscriptSearchTool,
)

_NAMES = ("transcript_read", "transcript_search", "request_context")


def _recorder(tmp_path):
    from wuxing.transcript import TranscriptRecorder, TranscriptStore
    store = TranscriptStore(tmp_path / "t.jsonl")
    rec = TranscriptRecorder(store, "task-1")
    rec.task(text="做一个网站", fingerprint="fp", workspace=str(tmp_path),
             mode="minimal-standard")
    rec.unit_start(unit_id="E", domain="execute", goal="写首页")
    rec.assistant(unit_id="E", round=1, text="首页方案")
    rec.tool_result(unit_id="E", round=1, call_id="c1", tool="write_file",
                    status="ok", content="<html>")
    return rec


def test_transcript_tools_read_search_and_request(tmp_path):
    rec = _recorder(tmp_path)
    read = TranscriptReadTool(lambda: rec)
    assert "做一个网站" in read.execute(seq=1).content
    search = TranscriptSearchTool(lambda: rec)
    assert "首页" in search.execute(query="首页").content
    req = RequestContextTool(lambda: rec)
    out = req.execute(reason="需要看首轮", seq_from=1, seq_to=4)
    assert "做一个网站" in out.content
    assert any(r["kind"] == "request_context" for r in rec.store.read())


def test_transcript_tools_return_error_when_disabled():
    res = TranscriptReadTool(lambda: None).execute(seq=1)
    assert res.status == "error"


def test_transcript_tools_registered_only_when_enabled(tmp_path):
    off = Engine(cfg=EngineConfig(use_real_shape=False,
                                  transcript_enabled=False),
                 workdir=tmp_path / "off", llm=MockLlmProvider())
    assert off.tools.get("transcript_read") is None
    on = Engine(cfg=EngineConfig(use_real_shape=False, transcript_enabled=True),
                workdir=tmp_path / "on", llm=MockLlmProvider())
    for name in _NAMES:
        assert on.tools.get(name) is not None, name


def test_transcript_tools_in_domain_whitelists():
    for domain in (*DEFAULT_DOMAINS.values(), DESIGN_DOMAIN):
        for name in _NAMES:
            assert name in domain.tool_whitelist, (domain.domain_id, name)
