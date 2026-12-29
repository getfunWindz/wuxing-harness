from wuxing.task_identity import (
    context_fingerprint,
    normalize_task,
    task_fingerprint,
    workspace_fingerprint,
)


def test_normalize_task_collapses_whitespace():
    assert normalize_task("  做\n一个\t网站  ") == "做 一个 网站"


def test_task_fingerprint_is_stable_and_mode_sensitive(tmp_path):
    a = task_fingerprint("做一个网站", mode="minimal-standard")
    b = task_fingerprint("  做一个网站  ", mode="minimal-standard")
    c = task_fingerprint("做一个网站", mode="theroad")
    assert a == b
    assert a != c
    assert len(a) == 16


def test_workspace_fingerprint_changes_with_git_head(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    root.mkdir()
    (root / ".git").mkdir()
    import wuxing.task_identity as ti
    monkeypatch.setattr(ti, "_git_head", lambda _root: "a" * 40)
    f1 = workspace_fingerprint(root)
    monkeypatch.setattr(ti, "_git_head", lambda _root: "b" * 40)
    f2 = workspace_fingerprint(root)
    assert f1 != f2


def test_context_fingerprint_combines_task_workspace_snapshot(tmp_path):
    f1 = context_fingerprint("做一个网站", tmp_path, mode="minimal-standard",
                             snapshot_id="s1")
    f2 = context_fingerprint("做一个网站", tmp_path, mode="minimal-standard",
                             snapshot_id="s2")
    assert f1 != f2
    assert len(f1) == 16


def test_task_fingerprint_stable_across_git_commits(tmp_path, monkeypatch):
    import wuxing.task_identity as ti
    monkeypatch.setattr(ti, "_git_head", lambda _root: "a" * 40)
    f1 = task_fingerprint("做一个网站", mode="minimal-standard")
    monkeypatch.setattr(ti, "_git_head", lambda _root: "b" * 40)
    f2 = task_fingerprint("做一个网站", mode="minimal-standard")
    assert f1 == f2


def test_context_fingerprint_changes_with_git_head(tmp_path, monkeypatch):
    import wuxing.task_identity as ti
    monkeypatch.setattr(ti, "_git_head", lambda _root: "a" * 40)
    f1 = context_fingerprint("做一个网站", tmp_path, mode="minimal-standard",
                             snapshot_id="s1")
    monkeypatch.setattr(ti, "_git_head", lambda _root: "b" * 40)
    f2 = context_fingerprint("做一个网站", tmp_path, mode="minimal-standard",
                             snapshot_id="s1")
    assert f1 != f2


def test_transcript_task_id_stable_across_task_whitespace(tmp_path):
    from wuxing.task_identity import transcript_task_id
    ws = tmp_path / "ws"
    ws.mkdir()
    a = transcript_task_id(ws, "写一个 hello 文件", mode="minimal-standard")
    b = transcript_task_id(ws, "  写一个 hello 文件  ", mode="minimal-standard")
    assert a == b
    assert transcript_task_id(ws, "别的任务", mode="minimal-standard") != a
    assert transcript_task_id(ws, "写一个 hello 文件", mode="theroad") != a
