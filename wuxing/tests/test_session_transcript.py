import json

from wuxing.session_transcript import SessionTranscript


def test_append_and_replay(tmp_path):
    transcript = SessionTranscript(tmp_path / "session.jsonl", session_id="S1")
    transcript.append_message({"role": "user", "content": "hi"})
    transcript.append_message({"role": "assistant", "content": "ok"})
    assert [m["content"] for m in transcript.messages()] == ["hi", "ok"]


def test_checkpoint_keeps_recent_messages(tmp_path):
    transcript = SessionTranscript(tmp_path / "session.jsonl", session_id="S1")
    transcript.append_message({"role": "user", "content": "old"})
    transcript.append_message({"role": "user", "content": "keep-1"})
    transcript.append_message({"role": "assistant", "content": "keep-2"})
    first_kept = transcript.rows()[-2]["seq"]
    transcript.append_checkpoint("summary", first_kept_seq=first_kept)
    transcript.append_message({"role": "user", "content": "new"})
    contents = [m["content"] for m in transcript.messages()]
    assert contents[0].startswith("[会话检查点]")
    assert "keep-1" in contents and "keep-2" in contents
    assert "old" not in contents
    assert contents[-1] == "new"


def test_reopen_same_session(tmp_path):
    path = tmp_path / "session.jsonl"
    first = SessionTranscript(path, session_id="S1")
    first.append_message({"role": "user", "content": "a"})
    second = SessionTranscript(path, session_id="S1")
    assert second.messages()[0]["content"] == "a"


def test_other_session_rows_ignored(tmp_path):
    path = tmp_path / "session.jsonl"
    path.write_text(json.dumps({
        "seq": 1, "session_id": "OTHER", "kind": "message",
        "message": {"role": "user", "content": "other"}}) + "\n",
        encoding="utf-8")
    transcript = SessionTranscript(path, session_id="S1")
    assert transcript.messages() == []


def test_corrupt_lines_skipped(tmp_path):
    path = tmp_path / "session.jsonl"
    path.write_text("{bad}\n" + json.dumps({
        "seq": 1, "session_id": "S1", "kind": "message",
        "message": {"role": "user", "content": "ok"}}) + "\n",
        encoding="utf-8")
    transcript = SessionTranscript(path, session_id="S1")
    assert transcript.messages()[0]["content"] == "ok"
