from wuxing.task_identity import session_transcript_id


def test_same_conversation_same_id(tmp_path):
    path = tmp_path / ".wuxing" / "conversation.jsonl"
    a = session_transcript_id(path, mode="minimal-standard")
    b = session_transcript_id(path, mode="minimal-standard")
    assert a == b


def test_different_conversation_different_id(tmp_path):
    a = session_transcript_id(tmp_path / "a.jsonl", mode="m")
    b = session_transcript_id(tmp_path / "b.jsonl", mode="m")
    assert a != b


def test_mode_changes_id(tmp_path):
    path = tmp_path / "conversation.jsonl"
    assert session_transcript_id(path, mode="m1") != \
        session_transcript_id(path, mode="m2")
