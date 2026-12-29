from wuxing.session_pool import SessionPool


def test_snapshot_stats_empty():
    p = SessionPool()
    s = p.snapshot_stats(10)
    assert s["pool_size"] == 0
    assert s["age_max"] == 0
    assert s["age_p50"] == 0
    assert s["stale"] == 0


def test_snapshot_stats_age_and_reuse():
    p = SessionPool()
    key = ("execute", frozenset({"docs"}))
    p.retain(key, "execute", [{"role": "user", "content": "x"}], "F-1", 1)
    s = p.snapshot_stats(5)
    assert s["pool_size"] == 1
    assert s["age_max"] == 4
    assert s["age_p50"] == 4
    assert s["chars_max"] == 1
    assert s["stale"] == 0
    assert s["reuse_max"] == 0
