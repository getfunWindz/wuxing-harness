"""FragmentRef 状态字段：默认值、retain_ref、pool.json 往返。"""
from wuxing.session_pool import FragmentRef, SessionPool


def _key():
    return ("execute", frozenset({"a.py"}))


def test_ref_defaults_are_empty_and_backward_compatible():
    ref = FragmentRef(key=_key(), conversation_id="c1", domain="execute",
                      unit_id="F-1", seen_range=(1, 2), own_range=(1, 2))
    assert ref.status == "" and ref.failure_class == ""


def test_retain_ref_persists_status(tmp_path):
    pool = SessionPool(persist_path=tmp_path / "pool.json", workspace_id="w")
    pool.retain_ref(_key(), domain="execute", unit_id="F-1",
                    conversation_id="c1", seen_range=(1, 2),
                    own_range=(1, 2), current_round=1,
                    status="failed", failure_class="provider")
    rows = pool.export_sessions()
    ref_row = next(r for r in rows if r.get("shape") == "ref")
    assert ref_row["status"] == "failed"
    assert ref_row["failure_class"] == "provider"

    other = SessionPool(persist_path=tmp_path / "pool.json", workspace_id="w")
    assert other.restore(rows) == 1
    ref = next(iter(other._refs.values()))
    assert (ref.status, ref.failure_class) == ("failed", "provider")


def test_restore_old_pool_without_status(tmp_path):
    old = {"shape": "ref", "key": ["execute", ["a.py"]],
           "conversation_id": "c1", "domain": "execute", "unit_id": "F-1",
           "seen_range": [1, 2], "own_range": [1, 2]}
    pool = SessionPool(persist_path=tmp_path / "pool.json", workspace_id="w")
    assert pool.restore([old]) == 1
    ref = next(iter(pool._refs.values()))
    assert (ref.status, ref.failure_class) == ("", "")
