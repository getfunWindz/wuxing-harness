import threading

from wuxing.session_pool import SessionPool


def _key():
    return ("execute", frozenset({"docs"}))


def test_lock_state_and_nonblocking_acquire():
    p = SessionPool(retention_rounds=0)
    key = _key()
    assert p.acquire_key(key) is True
    assert p.lock_state(key) == (True, True)
    assert p.acquire_key(key, blocking=False) is False
    p.release_key(key)
    assert p.lock_state(key) == (False, False)
    assert p.acquire_key(key, blocking=False) is True
    p.release_key(key)


def test_connected_records_marks_other_thread_lock():
    p = SessionPool(retention_rounds=0)
    key = _key()
    p.retain(key, "execute", [{"role": "user", "content": "h"}],
             unit_id="U-1", current_round=1)
    ready = threading.Event()
    release = threading.Event()

    def holder():
        p.acquire_key(key)
        ready.set()
        release.wait(timeout=2)
        p.release_key(key)

    t = threading.Thread(target=holder)
    t.start()
    assert ready.wait(timeout=2)
    try:
        pairs = p.connected_records()
        assert len(pairs) == 1 and pairs[0][1] is True
        assert p.lock_state(key) == (True, False)
        assert p.acquire_key(key, blocking=False) is False
    finally:
        release.set()
        t.join(timeout=2)
    assert p.lock_state(key) == (False, False)
