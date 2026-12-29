from types import SimpleNamespace

from wuxing.fsc_connected import L2Snapshot


def _s(unit="U-1", domain="execute", parts=("docs",), profile=(0.1, 0.8, 0.1, 0.0),
       deliverables=("code",), stale=False, created=1, messages=None):
    return SimpleNamespace(
        unit_id=unit, domain=domain, key=(domain, frozenset(parts)),
        profile=profile, deliverables=deliverables, stale=stale,
        created_round=created, last_round=created,
        messages=messages or [{"role": "user", "content": "old work"}],
    )


def _cfg(**kw):
    base = {"fsc_connected_min_score": 0.60,
            "fsc_connected_prefix_score": 0.85,
            "fsc_connected_cross_domain_digest": True,
            "fsc_connected_max_sources": 2,
            "fsc_connected_digest_chars": 1000}
    base.update(kw)
    return SimpleNamespace(**base)


def test_same_domain_high_score_is_prefix():
    snap = L2Snapshot([_s()], _cfg())
    out = snap.match(("execute", frozenset({"docs"})), "execute",
                     {"plan": 0.1, "execute": 0.8, "verify": 0.1, "user": 0.0},
                     ("code",), allow_prefix=True)
    assert len(out) == 1 and out[0].mode == "prefix"
    assert "只读" in snap.label(out[0])


def test_cross_domain_never_prefix():
    snap = L2Snapshot([_s(domain="verify")], _cfg())
    out = snap.match(("execute", frozenset({"docs"})), "execute",
                     {"plan": 0.1, "execute": 0.8, "verify": 0.1, "user": 0.0},
                     ("code",), allow_prefix=True)
    assert len(out) == 1 and out[0].mode == "digest"


def test_keyless_requires_high_profile_and_digest_only():
    snap = L2Snapshot([_s()], _cfg())
    out = snap.match(None, "execute",
                     {"plan": 0.02, "execute": 0.94, "verify": 0.02, "user": 0.02},
                     (), allow_prefix=True)
    assert len(out) == 1 and out[0].mode == "digest"
    assert "keyless" in out[0].reason


def test_stale_never_prefix():
    snap = L2Snapshot([_s(stale=True)], _cfg())
    out = snap.match(("execute", frozenset({"docs"})), "execute",
                     {"plan": 0.0, "execute": 1.0, "verify": 0.0, "user": 0.0},
                     ("code",), allow_prefix=True)
    assert len(out) == 1 and out[0].mode == "digest"
    assert "stale" in out[0].reason


def test_ambiguous_prefix_downgrades_to_digest():
    a = _s(unit="U-1", created=1)
    b = _s(unit="U-2", created=2)
    snap = L2Snapshot([a, b], _cfg())
    out = snap.match(("execute", frozenset({"docs"})), "execute",
                     {"plan": 0.0, "execute": 1.0, "verify": 0.0, "user": 0.0},
                     ("code",), allow_prefix=True)
    assert len(out) == 1 and out[0].mode == "digest"
    assert out[0].session.unit_id == "U-2"  # 同分按 created_round 新者优先


def test_digest_contains_messages_and_truncates():
    snap = L2Snapshot([_s(messages=[{"role": "user", "content": "x" * 5000}])],
                      _cfg(fsc_connected_digest_chars=200))
    cand = snap.match(("execute", frozenset({"docs"})), "execute",
                      {"plan": 0.0, "execute": 1.0, "verify": 0.0, "user": 0.0},
                      ("code",), allow_prefix=False)[0]
    text = snap.digest(cand)
    assert len(text) < 400 and "只读" in text and "x" in text


def test_task_fp_mismatch_marks_stale_and_blocks_prefix():
    src = _s(parts=("docs", "shared"), created=1)
    src.task_fp = "old-task"
    snap = L2Snapshot([src], _cfg())
    out = snap.match(("execute", frozenset({"docs"})), "execute",
                     {"plan": 0.0, "execute": 1.0, "verify": 0.0, "user": 0.0},
                     ("code",), allow_prefix=True, task_fp="new-task")
    assert len(out) == 1 and out[0].mode == "digest"
    assert "stale" in out[0].reason


def test_locked_source_readonly_digest_only():
    snap = L2Snapshot([(_s(), True)], _cfg())
    out = snap.match(("execute", frozenset({"docs"})), "execute",
                     {"plan": 0.0, "execute": 1.0, "verify": 0.0, "user": 0.0},
                     ("code",), allow_prefix=True)
    assert len(out) == 1 and out[0].mode == "digest"
    assert out[0].locked is True and "locked_readonly" in out[0].reason
    assert "锁定只读" in snap.label(out[0])


def test_locked_digest_can_be_disabled():
    snap = L2Snapshot([(_s(), True)], _cfg(fsc_connected_locked_digest=False))
    out = snap.match(("execute", frozenset({"docs"})), "execute",
                     {"plan": 0.0, "execute": 1.0, "verify": 0.0, "user": 0.0},
                     ("code",), allow_prefix=True)
    assert out == []
