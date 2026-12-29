from wuxing.session_transcript import SessionTranscript


def test_ensure_checkpoint_folds_old_keeps_recent_and_pinned(tmp_path):
    t = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    t.append_user_turn("初始任务")
    for i in range(12):
        t.append_message({"role": "assistant", "_unit_id": f"U-{i}",
                          "content": f"[单元 U-{i} · execute] 状态：ok\n产物：f{i}.py"})
    assert t.ensure_checkpoint(max_chars=300, keep_chars=100) is not None
    messages = t.messages()
    assert messages[0]["content"].startswith("[会话检查点]")
    assert messages[1]["content"] == "初始任务"
    assert "f11.py" in messages[-1]["content"]
    assert not any("f0.py" in m["content"] for m in messages)


def test_ensure_checkpoint_noop_under_threshold(tmp_path):
    t = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    t.append_user_turn("任务")
    t.append_message({"role": "assistant", "content": "x" * 100})
    assert t.ensure_checkpoint(max_chars=1000, keep_chars=300) is None
    assert not any(m.get("_checkpoint") for m in t.messages())


def test_ensure_checkpoint_keeps_pinned_older_than_boundary(tmp_path):
    t = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    t.append_user_turn("初始任务")
    for i in range(10):
        t.append_message({"role": "assistant", "content": f"m{i}-" + "x" * 200})
    assert t.ensure_checkpoint(max_chars=600, keep_chars=200) is not None
    contents = [m["content"] for m in t.messages()]
    assert contents[0].startswith("[会话检查点]")
    assert "初始任务" in contents


def test_repeat_checkpoint_noop_when_projection_under_threshold(tmp_path):
    """2026-12-06：已折叠消息不得再次计入阈值（否则同一 first_kept 重复折叠）。"""
    t = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    t.append_user_turn("初始任务")
    for i in range(12):
        t.append_message({"role": "assistant",
                          "content": f"m{i}-" + "x" * 200})
    assert t.ensure_checkpoint(max_chars=300, keep_chars=100) is not None
    first = [r for r in t.rows() if r.get("kind") == "checkpoint"]
    assert len(first) == 1
    # 投影 = 检查点摘要 + keep 100 字符，低于 300；不应再折叠
    assert t.ensure_checkpoint(max_chars=300, keep_chars=100) is None
    assert len([r for r in t.rows() if r.get("kind") == "checkpoint"]) == 1


def test_refold_advances_boundary_and_merges_covers(tmp_path):
    """2026-12-06：再次折叠时 first_kept 前进，covers 合并旧区间。"""
    t = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    t.append_user_turn("初始任务")
    for i in range(12):
        t.append_message({"role": "assistant",
                          "content": f"m{i}-" + "x" * 200})
    assert t.ensure_checkpoint(max_chars=300, keep_chars=100) is not None
    old = [r for r in t.rows() if r.get("kind") == "checkpoint"][-1]
    old_first = int(old["first_kept_seq"])
    old_start = min(int(c["seq_start"]) for c in old["covers"])
    for i in range(12, 40):
        t.append_message({"role": "assistant",
                          "content": f"m{i}-" + "x" * 200})
    assert t.ensure_checkpoint(max_chars=300, keep_chars=100) is not None
    latest = [r for r in t.rows() if r.get("kind") == "checkpoint"][-1]
    assert int(latest["first_kept_seq"]) > old_first
    assert min(int(c["seq_start"]) for c in latest["covers"]) <= old_start


def test_refold_preserves_prior_summary(tmp_path):
    """2026-12-06：再次折叠必须携带旧检查点摘要（否则早期上下文丢失）。"""
    t = SessionTranscript(tmp_path / "t1.jsonl", session_id="S1")
    t.append_user_turn("初始任务")
    for i in range(12):
        t.append_message({"role": "assistant",
                          "content": f"m{i}-" + "x" * 200})
    assert t.ensure_checkpoint(max_chars=300, keep_chars=100) is not None
    t.append_checkpoint("PRIOR-SUMMARY", first_kept_seq=5)
    for i in range(12, 40):
        t.append_message({"role": "assistant",
                          "content": f"m{i}-" + "x" * 200})
    assert t.ensure_checkpoint(max_chars=300, keep_chars=100) is not None
    latest = [r for r in t.rows() if r.get("kind") == "checkpoint"][-1]
    assert "PRIOR-SUMMARY" in latest["summary"]
