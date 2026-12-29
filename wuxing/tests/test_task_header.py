"""TaskHeader / PinnedLedger（2026-11-20 用户裁决）。

- TaskHeader：会话初始任务 + 会话键，放 system 之后；跨轮稳定（缓存优先）。
- PinnedLedger：closure constraints/acceptance 的追加式常驻台账；
  不新增用户 pin；预算裁剪不淘汰。
"""
from wuxing.context_handoff import AcceptanceItem
from wuxing.session_transcript import SessionTranscript
from wuxing.task_header import build_ledger_message, build_task_header


def test_task_header_is_stable_and_has_no_unit_state():
    first = build_task_header(initial_task="  写一个 hello 文件  ",
                              session_id="S1")
    second = build_task_header(initial_task="写一个 hello 文件",
                               session_id="S1")
    assert first["content"] == second["content"]
    assert first["_task_header"] is True
    assert first["content"].startswith("[任务头]")
    assert "写一个 hello 文件" in first["content"]
    assert "单元" not in first["content"]


def test_task_header_empty_task_returns_none():
    assert build_task_header(initial_task="   ", session_id="S1") is None


def test_ledger_message_contains_constraints_and_acceptance():
    ledger = build_ledger_message(
        constraints=["不改数据库结构"],
        acceptance=[AcceptanceItem(id="A1", criterion="产物存在：a.py",
                                   evidence_required="file_exists")],
        closure_id="C1")
    assert ledger["_pinned_ledger"] is True
    assert "不改数据库结构" in ledger["content"]
    assert "A1" in ledger["content"] and "a.py" in ledger["content"]
    assert ledger["_ledger_key"]


def test_ledger_message_empty_returns_none():
    assert build_ledger_message(constraints=[], acceptance=[]) is None


def test_ledger_message_key_is_stable():
    item = AcceptanceItem(id="A1", criterion="产物存在：a.py",
                          evidence_required="file_exists")
    first = build_ledger_message(acceptance=[item], closure_id="C1")
    second = build_ledger_message(acceptance=[item], closure_id="C2")
    assert first["_ledger_key"] == second["_ledger_key"]


def test_pinned_ledger_survives_projection_trimming(tmp_path):
    transcript = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    transcript.append_user_turn("初始任务")
    ledger = build_ledger_message(
        acceptance=[AcceptanceItem(id="A1", criterion="产物存在：a.py",
                                   evidence_required="file_exists")],
        closure_id="C1")
    transcript.append_message(ledger)
    for _ in range(10):
        transcript.append_message({"role": "assistant", "content": "x" * 100})
    messages = transcript.messages(max_chars=200)
    assert any(m.get("_pinned_ledger") for m in messages)
    assert messages[0]["content"] == "初始任务"
