import pytest

from wuxing.transcript import TranscriptStore


def test_append_read_and_monotonic_seq(tmp_path):
    store = TranscriptStore(tmp_path / "t.jsonl")
    assert store.append("task", text="做一个网站") == 1
    assert store.append("phase", phase="plan") == 2
    assert store.last_seq() == 2
    rows = store.read()
    assert [r["kind"] for r in rows] == ["task", "phase"]
    assert [r["seq"] for r in rows] == [1, 2]


def test_content_ref_written_and_read(tmp_path):
    store = TranscriptStore(tmp_path / "t.jsonl")
    ref = store.write_content("hello", name="plan.md")
    assert (tmp_path / ref).is_file()
    assert store.read_content(ref) == "hello"


def test_corrupt_line_is_skipped(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text('{"seq":1,"kind":"task"}\n{not-json}\n', encoding="utf-8")
    rows = TranscriptStore(path).read()
    assert len(rows) == 1 and rows[0]["kind"] == "task"


def test_concurrent_append_has_unique_seq(tmp_path):
    import threading
    store = TranscriptStore(tmp_path / "t.jsonl")
    errors = []

    def worker(i):
        try:
            store.append("x", i=i)
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rows = store.read()
    assert not errors
    assert len(rows) == 20
    assert sorted(r["seq"] for r in rows) == list(range(1, 21))


def test_write_content_refs_are_unique(tmp_path):
    store = TranscriptStore(tmp_path / "t.jsonl")
    r1 = store.write_content("a", name="x.txt")
    r2 = store.write_content("b", name="x.txt")
    assert r1 != r2
    assert store.read_content(r1) == "a"
    assert store.read_content(r2) == "b"


def test_read_content_rejects_path_escape(tmp_path):
    store = TranscriptStore(tmp_path / "transcripts" / "t.jsonl")
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    with pytest.raises(ValueError):
        store.read_content("../secret.txt")
    with pytest.raises(ValueError):
        store.read_content(str(secret))


def test_recorder_writes_task_unit_and_content_ref(tmp_path):
    from wuxing.transcript import TranscriptRecorder, TranscriptStore
    store = TranscriptStore(tmp_path / "t.jsonl")
    rec = TranscriptRecorder(store, "task-1", content_threshold=20)
    rec.task(text="做一个网站", fingerprint="fp", workspace=str(tmp_path),
             mode="minimal-standard")
    rec.phase("plan")
    rec.phase("plan")  # 去重
    rec.unit_start(unit_id="P", domain="plan", goal="规划", deps=[],
                   deliverables=[], profile="plan")
    rec.assistant(unit_id="P", round=1, text="x" * 600,
                  tool_calls=[{"name": "write_artifact"}])
    rec.tool_result(unit_id="P", round=1, call_id="c1", tool="write_artifact",
                    status="ok", content="y" * 50)
    rec.unit_end(unit_id="P", status="ok", artifacts=["p.md"],
                 evidence=["p.md"], verdict="ok")
    rows = store.read()
    assert [r["kind"] for r in rows] == [
        "task", "phase", "unit_start", "assistant", "tool_result", "unit_end"]
    assert sum(1 for r in rows if r["kind"] == "phase") == 1
    a = next(r for r in rows if r["kind"] == "assistant")
    assert a["content_ref"] and len(a["text"]) == 500
    assert a["chars"] == 600
    assert store.read_content(a["content_ref"]) == "x" * 600
    assert rows[0]["task_id"] == "task-1"


def test_summary_entry_and_task_dedupe(tmp_path):
    from wuxing.transcript import TranscriptRecorder, TranscriptStore
    store = TranscriptStore(tmp_path / "t.jsonl")
    rec = TranscriptRecorder(store, "t1")
    rec.task(text="T", fingerprint="fp", workspace="w", mode="m")
    rec.task(text="T", fingerprint="fp", workspace="w", mode="m")
    rec.summary(seq_from=1, seq_to=2, text="S")
    rows = store.read()
    assert sum(1 for r in rows if r["kind"] == "task") == 1
    assert any(r["kind"] == "summary" and r["range"] == [1, 2] for r in rows)


def test_ensure_summary_masks_old_and_keeps_recent(tmp_path):
    from wuxing.transcript import TranscriptRecorder, TranscriptStore
    from wuxing.transcript_summary import apply_summaries
    store = TranscriptStore(tmp_path / "t.jsonl")
    rec = TranscriptRecorder(store, "t1")
    rec.task(text="T", fingerprint="fp", workspace="w", mode="m")
    for i in range(8):
        rec.unit_end(unit_id=f"U{i}", status="ok", artifacts=[f"f{i}.py"])
    seq = rec.ensure_summary(max_entries=4, keep_entries=2, token_budget=10**9)
    assert seq
    rows = store.read()
    assert any(r["kind"] == "summary" for r in rows)
    assert len(apply_summaries(rows)) < len(rows)
    assert rec.ensure_summary(max_entries=4, keep_entries=2,
                              token_budget=10**9) is None


def test_ensure_summary_respects_token_budget(tmp_path):
    from wuxing.transcript import TranscriptRecorder, TranscriptStore
    store = TranscriptStore(tmp_path / "t.jsonl")
    rec = TranscriptRecorder(store, "t1")
    rec.task(text="T", fingerprint="fp", workspace="w", mode="m")
    for i in range(4):
        rec.unit_end(unit_id=f"U{i}", status="ok", artifacts=["x" * 200])
    assert rec.ensure_summary(max_entries=100, keep_entries=2,
                              token_budget=50)


def test_ensure_summary_exposes_last_summary(tmp_path):
    """4B-3：ensure_summary 仍返回 seq，并暴露 last_summary 供影子调用。"""
    from wuxing.transcript import TranscriptRecorder, TranscriptStore
    store = TranscriptStore(tmp_path / "t.jsonl")
    rec = TranscriptRecorder(store, "t1")
    rec.task(text="T", fingerprint="fp", workspace="w", mode="m")
    for i in range(8):
        rec.unit_end(unit_id=f"U{i}", status="ok", artifacts=[f"f{i}.py"])
    seq = rec.ensure_summary(max_entries=4, keep_entries=2, token_budget=10**9)
    assert seq
    assert rec.last_summary and rec.last_summary["seq"] == seq
    assert rec.last_summary["range"][0] == 1
    assert rec.last_summary["text"]
    assert rec.ensure_summary(max_entries=4, keep_entries=2,
                              token_budget=10**9) is None
    assert rec.last_summary is None


class _SummaryLlm:
    def __init__(self, reply="LLM 摘要：完成 A", fail=False):
        self.reply, self.fail = reply, fail
        self.calls = 0
        self.usage_history = []

    def chat(self, messages, tools=None):
        self.calls += 1
        if self.fail:
            raise RuntimeError("summary down")
        self.usage_history.append({"input": 100, "output": 20,
                                   "cache_read": 0, "cache_write": 0})
        return self.reply


def _summary_recorder(tmp_path):
    from wuxing.transcript import TranscriptRecorder, TranscriptStore
    store = TranscriptStore(tmp_path / "t.jsonl")
    rec = TranscriptRecorder(store, "t1")
    rec.task(text="T", fingerprint="fp", workspace="w", mode="m")
    for i in range(8):
        rec.unit_end(unit_id=f"U{i}", status="ok", artifacts=[f"f{i}.py"])
    return rec, store


def test_ensure_summary_applies_llm_and_marks_source(tmp_path):
    from wuxing.transcript_summary import apply_summaries
    rec, store = _summary_recorder(tmp_path)
    llm = _SummaryLlm()
    seq = rec.ensure_summary(max_entries=4, keep_entries=2,
                             token_budget=10**9, llm=llm, apply_llm=True)
    rows = store.read()
    summaries = [r for r in rows if r["kind"] == "summary"]
    assert seq and len(summaries) == 1
    assert summaries[0]["text"] == "LLM 摘要：完成 A"
    assert summaries[0]["source"] == "llm"
    assert rec.last_summary["source"] == "llm"
    assert len(apply_summaries(rows)) < len(rows)
    assert llm.calls == 1


def test_ensure_summary_llm_failure_falls_back_to_mechanical(tmp_path):
    rec, store = _summary_recorder(tmp_path)
    seq = rec.ensure_summary(max_entries=4, keep_entries=2,
                             token_budget=10**9, llm=_SummaryLlm(fail=True),
                             apply_llm=True)
    rows = store.read()
    summary = next(r for r in rows if r["kind"] == "summary")
    assert seq and summary["source"] == "mechanical"
    assert "任务：T" in summary["text"]
    assert rec.last_summary["source"] == "mechanical"
