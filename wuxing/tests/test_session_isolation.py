"""D1（2026-11-22）：T2/closure/cache/provider 键按会话隔离。"""
from __future__ import annotations

from wuxing.closure import build_closure
from wuxing.task_identity import transcript_task_id


def test_t2_key_separates_conversations(tmp_path):
    a = transcript_task_id(tmp_path, "task", "m", conversation_path="c1")
    b = transcript_task_id(tmp_path, "task", "m", conversation_path="c2")
    assert a != b
    assert a == transcript_task_id(tmp_path, "task", "m",
                                   conversation_path="c1")


def test_t2_key_headless_keeps_legacy_shape(tmp_path):
    assert transcript_task_id(tmp_path, "task", "m") == \
        transcript_task_id(tmp_path, "task", "m", conversation_path="")


def test_closure_id_differs_by_session():
    kwargs = {"task_id": "t", "phase": "task", "intent": "i",
              "depth": "none", "acceptance": [], "artifacts": [],
              "provenance": {"status": "done"}}
    a = build_closure(session_id="s1", **kwargs)
    b = build_closure(session_id="s2", **kwargs)
    assert a["closure_id"] != b["closure_id"]


def test_openai_responses_payload_has_prompt_cache_key():
    from wuxing.llm.openai import OpenAIResponsesProvider

    provider = OpenAIResponsesProvider(api_key="x", _http=object())
    provider._cache_key = "abc123"
    payload = provider._build_payload([{"role": "user", "content": "hi"}])
    assert payload["prompt_cache_key"] == "abc123"


def test_engine_cache_key_refreshes_by_conversation(tmp_path):
    from wuxing.config import EngineConfig
    from wuxing.conversation import ConversationState
    from wuxing.engine import Engine

    engine = Engine(cfg=EngineConfig(use_real_shape=False), workdir=tmp_path)
    c1 = ConversationState(tmp_path / "c1.jsonl")
    c2 = ConversationState(tmp_path / "c2.jsonl")
    engine._refresh_cache_key(c1)
    key1 = engine._cache_key
    engine._refresh_cache_key(c2)
    assert engine._cache_key != key1
    assert engine.llm._cache_key == engine._cache_key


def test_default_scopes_do_not_share():
    from wuxing.config import EngineConfig
    cfg = EngineConfig()
    assert cfg.fsc_connected_scope == "conversation"
    assert cfg.reply_cache_scope == "conversation"
    assert cfg.provider_cache_scope == "conversation"


def test_workspace_scope_is_explicit():
    from wuxing.config import EngineConfig
    cfg = EngineConfig(fsc_connected_scope="workspace",
                       reply_cache_scope="workspace",
                       provider_cache_scope="workspace")
    assert cfg.fsc_connected_scope == "workspace"
    assert cfg.reply_cache_scope == "workspace"
    assert cfg.provider_cache_scope == "workspace"


def test_l2_conversation_scope_filters_other_sessions():
    from wuxing.config import EngineConfig
    from wuxing.fsc_connected import L2Snapshot
    from wuxing.session_pool import FragmentRef

    key = ("execute", frozenset({"docs"}))
    ref = FragmentRef(key=key, conversation_id="c1", domain="execute",
                      unit_id="F-1", seen_range=(1, 2), own_range=(3, 4),
                      profile=(1.0, 1.0, 1.0, 1.0), deliverables=("a.py",))
    snap = L2Snapshot([(ref, False)], EngineConfig())
    hits = snap.match(key, "execute", (1.0, 1.0, 1.0, 1.0), ("a.py",),
                      current_conversation_id="c1")
    assert hits
    assert not snap.match(key, "execute", (1.0, 1.0, 1.0, 1.0), ("a.py",),
                          current_conversation_id="c2")
    assert snap.match(key, "execute", (1.0, 1.0, 1.0, 1.0), ("a.py",),
                      current_conversation_id="c2", scope="workspace")


def test_provider_cache_scope_workspace_ignores_conversation(tmp_path):
    from wuxing.config import EngineConfig
    from wuxing.conversation import ConversationState
    from wuxing.engine import Engine

    engine = Engine(cfg=EngineConfig(use_real_shape=False,
                                     provider_cache_scope="workspace"),
                    workdir=tmp_path)
    c1 = ConversationState(tmp_path / "c1.jsonl")
    c2 = ConversationState(tmp_path / "c2.jsonl")
    engine._refresh_cache_key(c1)
    key1 = engine._cache_key
    engine._refresh_cache_key(c2)
    assert engine._cache_key == key1
