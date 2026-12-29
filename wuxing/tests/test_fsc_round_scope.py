from wuxing.session_pool import SessionPool


def _pool():
    return SessionPool(retention_rounds=0)


def _key():
    return ("execute", frozenset({"docs"}))


def _retain(pool, *, round_no=1, scope=1):
    pool.retain(_key(), "execute", [{"role": "user", "content": "old"}],
                unit_id="U-1", current_round=round_no, scope_round=scope)


def test_scope_round_hits_same_round_only():
    pool = _pool()
    _retain(pool, round_no=1, scope=1)
    assert pool.match("execute", _key(), 1, scope_round=1) is not None
    assert pool.match("execute", _key(), 2, scope_round=2) is None


def test_scope_none_keeps_legacy_behavior():
    pool = _pool()
    _retain(pool, round_no=1, scope=1)
    assert pool.match("execute", _key(), 2) is not None


def test_scope_round_survives_export_restore():
    pool = _pool()
    _retain(pool, round_no=1, scope=1)
    rows = pool.export_sessions()
    again = _pool()
    assert again.restore(rows) == 1
    assert again.match("execute", _key(), 2, scope_round=2) is None
    assert again.match("execute", _key(), 2) is not None


def test_retain_inherits_current_round_as_scope():
    pool = _pool()
    _retain(pool, round_no=3, scope=None)
    assert pool.match("execute", _key(), 3, scope_round=3) is not None
