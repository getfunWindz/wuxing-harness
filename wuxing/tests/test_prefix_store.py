import json

import pytest

from wuxing.prefix_store import PrefixSnapshot, PrefixStore, gate_ok


def test_create_publish_gate_and_supersede(tmp_path):
    store = PrefixStore(tmp_path / "p.jsonl")
    snap = store.create(task_id="t1", scope="phase", domain="plan",
                        phase="plan", seq_from=1, seq_to=5,
                        variant="handoff", hash="h1", token_count=100,
                        parent_id="", snapshot_id="s1")
    assert snap.status == "staged"
    assert gate_ok(store, [snap.prefix_id]) == (False, "not_published")
    store.publish(snap.prefix_id)
    assert gate_ok(store, [snap.prefix_id]) == (True, "")
    new = store.supersede(snap.prefix_id, hash="h2", seq_to=6)
    assert store.get(snap.prefix_id).status == "superseded"
    assert store.get(new.prefix_id).status == "published"
    assert gate_ok(store, [snap.prefix_id]) == (False, "superseded")


def test_prefix_id_is_deterministic(tmp_path):
    store = PrefixStore(tmp_path / "p.jsonl")
    a = store.create(task_id="t1", scope="unit", domain="execute", phase="execute",
                     seq_from=1, seq_to=3, variant="full", hash="h",
                     token_count=10, parent_id="", snapshot_id="s")
    b = store.create(task_id="t1", scope="unit", domain="execute", phase="execute",
                     seq_from=1, seq_to=3, variant="full", hash="h",
                     token_count=10, parent_id="", snapshot_id="s")
    assert a.prefix_id == b.prefix_id


def test_unknown_field_is_skipped(tmp_path):
    import json

    path = tmp_path / "p.jsonl"
    path.write_text(json.dumps({
        "prefix_id": "x", "parent_id": "", "task_id": "t", "scope": "phase",
        "domain": "plan", "phase": "plan", "seq_from": 1, "seq_to": 2,
        "variant": "handoff", "hash": "h", "token_count": 1,
        "status": "published", "snapshot_id": "s", "extra": "future",
    }) + "\n", encoding="utf-8")
    snap = PrefixStore(path).get("x")
    assert snap is not None
    assert snap.status == "published"


def test_invalid_status_is_rejected(tmp_path):
    path = tmp_path / "p.jsonl"
    path.write_text(json.dumps({
        "prefix_id": "x", "parent_id": "", "task_id": "t", "scope": "phase",
        "domain": "plan", "phase": "plan", "seq_from": 1, "seq_to": 2,
        "variant": "handoff", "hash": "h", "token_count": 1,
        "status": "bogus", "snapshot_id": "s",
    }) + "\n", encoding="utf-8")
    assert PrefixStore(path).get("x") is None

    with pytest.raises(ValueError):
        PrefixSnapshot(
            prefix_id="x", parent_id="", task_id="t", scope="phase",
            domain="plan", phase="plan", seq_from=1, seq_to=2,
            variant="handoff", hash="h", token_count=1,
            status="bogus", snapshot_id="s")
