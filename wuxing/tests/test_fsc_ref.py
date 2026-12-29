"""B1（2026-11-22）：L1 `FragmentRef`（T1 range，不存 messages）。"""
from __future__ import annotations

import pathlib

from wuxing.session_pool import SessionPool
from wuxing.session_transcript import SessionTranscript


def _key():
    return ("execute", frozenset({"x"}))


def test_retain_ref_has_ranges_not_messages(tmp_path):
    pool = SessionPool()
    ref = pool.retain_ref(
        _key(), domain="execute", unit_id="F-1", conversation_id="c1",
        seen_range=(1, 5), own_range=(6, 8), current_round=1, wave_id="w1")
    assert ref.seen_range == (1, 5)
    assert ref.own_range == (6, 8)
    assert ref.conversation_id == "c1"
    assert not hasattr(ref, "messages")


def test_match_ref_filters_conversation_and_scope():
    pool = SessionPool()
    pool.retain_ref(_key(), domain="execute", unit_id="F-1",
                    conversation_id="c1", seen_range=(1, 2),
                    own_range=(3, 4), current_round=1, scope_round=1)
    assert pool.match_ref(_key(), "execute", 2, conversation_id="c1",
                          scope_round=1) is not None
    assert pool.match_ref(_key(), "execute", 2,
                          conversation_id="c2") is None
    assert pool.match_ref(_key(), "execute", 2, conversation_id="c1",
                          scope_round=2) is None


def test_ref_reuse_and_stale_flags():
    pool = SessionPool(stale_rounds=1)
    first = pool.retain_ref(_key(), domain="execute", unit_id="F-1",
                            conversation_id="c1", seen_range=(1, 1),
                            own_range=(2, 2), current_round=1)
    assert first.reuse == 0
    second = pool.retain_ref(_key(), domain="execute", unit_id="F-1",
                             conversation_id="c1", seen_range=(1, 2),
                             own_range=(3, 3), current_round=2)
    assert second.reuse == 1
    assert second.created_round == 1
    hit = pool.match_ref(_key(), "execute", 4, conversation_id="c1")
    assert hit is not None and hit.stale is True


def test_export_restore_ref_shape():
    pool = SessionPool()
    pool.retain_ref(_key(), domain="execute", unit_id="F-1",
                    conversation_id="c1", seen_range=(1, 2),
                    own_range=(3, 4), current_round=1, wave_id="w1",
                    task_fp="T", profile=(0.1, 0.2), deliverables=("a.md",))
    rows = pool.export_sessions()
    assert rows[0]["shape"] == "ref"
    assert "messages" not in rows[0]
    other = SessionPool()
    assert other.restore(rows) == 1
    hit = other.match_ref(_key(), "execute", 2, conversation_id="c1")
    assert hit is not None and hit.own_range == (3, 4)
    assert hit.deliverables == ("a.md",)


def test_old_message_shape_still_restores():
    pool = SessionPool()
    ok = pool.restore([{
        "key": ["execute", ["x"]], "domain": "execute", "unit_id": "U-1",
        "messages": [{"role": "user", "content": "old"}],
        "created_round": 1, "last_round": 2, "reuse": 0,
    }])
    assert ok == 1
    assert pool.match("execute", _key(), current_round=3) is not None


def test_chars_in_range(tmp_path):
    tr = SessionTranscript(pathlib.Path(tmp_path) / "t1.jsonl",
                           session_id="s1")
    tr.append_message({"role": "user", "content": "abc"})
    tr.append_message({"role": "assistant", "content": "defg"})
    tr.append_message({"role": "user", "content": "hijkl"})
    assert tr.chars_in_range((1, 2)) == 7
    assert tr.chars_in_range((1, 1), (3, 3)) == 8
