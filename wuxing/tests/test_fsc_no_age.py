from wuxing.session_pool import SessionPool


def _key():
    return ("execute", frozenset({"docs"}))


def test_zero_retention_never_evicts_by_age():
    p = SessionPool(retention_rounds=0)
    p.retain(_key(), "execute", [{"role": "user", "content": "h"}],
             unit_id="U-1", current_round=1)
    hit = p.match("execute", _key(), current_round=100)
    assert hit is not None and hit.unit_id == "U-1"
    assert p.stats()["evicted"] == 0


def test_positive_retention_still_evicts():
    p = SessionPool(retention_rounds=2)
    p.retain(_key(), "execute", [], unit_id="U-1", current_round=1)
    assert p.match("execute", _key(), current_round=3) is not None
    assert p.match("execute", _key(), current_round=4) is None


def test_stale_by_age_and_task_fp():
    p = SessionPool(retention_rounds=0, stale_rounds=2)
    p.retain(_key(), "execute", [], unit_id="U-1", current_round=1,
             task_fp="task-A")
    hit = p.match("execute", _key(), current_round=2, task_fp="task-A")
    assert hit is not None and hit.stale is False
    hit = p.match("execute", _key(), current_round=10, task_fp="task-A")
    assert hit is not None and hit.stale is True
    hit = p.match("execute", _key(), current_round=2, task_fp="task-B")
    assert hit is not None and hit.stale is True


def test_snapshot_stale_uses_pool_threshold():
    p = SessionPool(retention_rounds=0, stale_rounds=1)
    p.retain(_key(), "execute", [], unit_id="U-1", current_round=1)
    st = p.snapshot_stats(5)
    assert st["stale"] == 1


def test_profile_dict_normalized_to_domain_order():
    p = SessionPool(retention_rounds=0)
    p.retain(_key(), "execute", [], unit_id="U-1", current_round=1,
             profile={"plan": 0.1, "execute": 0.7, "verify": 0.2, "user": 0.0})
    hit = p.match("execute", _key(), current_round=2)
    assert hit is not None
    assert hit.profile == (0.1, 0.7, 0.2, 0.0)
