import json

from wuxing.fsc_store import load_pool, save_pool, workspace_id_for
from wuxing.session_pool import SessionPool


def _key():
    return ("execute", frozenset({"docs"}))


def test_pool_roundtrip(tmp_path):
    path = tmp_path / "pool.json"
    ws = "w1"
    p = SessionPool(persist_path=path, workspace_id=ws, retention_rounds=0)
    p.retain(_key(), "execute", [{"role": "user", "content": "h"}],
             unit_id="U-1", current_round=3, task_fp="T",
             profile=(0.1, 0.2, 0.3, 0.4), deliverables=("code",))
    assert p.persist() is True
    assert path.exists()

    q = SessionPool(persist_path=path, workspace_id=ws, retention_rounds=0)
    assert q.load_persisted() == 1
    assert q.round_base == 3
    hit = q.match("execute", _key(), current_round=4, task_fp="T")
    assert hit is not None
    assert hit.unit_id == "U-1"
    assert hit.profile == (0.1, 0.2, 0.3, 0.4)
    assert hit.deliverables == ("code",)


def test_workspace_mismatch_ignored(tmp_path):
    path = tmp_path / "pool.json"
    save_pool(path, "w1", [{"key": ["execute", ["docs"]], "messages": []}])
    assert load_pool(path, "w2") is None
    assert load_pool(path, "w1") == [{"key": ["execute", ["docs"]],
                                      "messages": []}]


def test_corrupt_pool_ignored(tmp_path):
    path = tmp_path / "pool.json"
    path.write_text("not json", encoding="utf-8")
    q = SessionPool(persist_path=path, workspace_id="w1")
    assert q.load_persisted() == 0


def test_restore_skips_bad_rows(tmp_path):
    path = tmp_path / "pool.json"
    payload = {
        "version": 1, "workspace_id": "w1", "sessions": [
            {"key": ["execute", ["docs"]], "domain": "execute",
             "messages": [{"role": "user", "content": "ok"}],
             "created_round": 1, "last_round": 2, "reuse": 0},
            {"key": "bad", "messages": []},
        ],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    q = SessionPool(persist_path=path, workspace_id="w1")
    assert q.load_persisted() == 1
    assert q.match("execute", _key(), current_round=3) is not None


def test_workspace_id_stable_and_distinct(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    assert workspace_id_for(a) == workspace_id_for(a)
    assert workspace_id_for(a) != workspace_id_for(b)


def test_engine_reload_restores_pool(tmp_path):
    from wuxing.config import EngineConfig
    from wuxing.engine import Engine
    cfg = EngineConfig(fsc_enabled=True, use_real_shape=False)
    e = Engine(cfg=cfg, workdir=tmp_path, auto_confirm=True)
    key = _key()
    e.session_pool.retain(key, "execute", [{"role": "user", "content": "h"}],
                          unit_id="U-1", current_round=3)
    assert e.session_pool.persist() is True
    e2 = Engine(cfg=cfg, workdir=tmp_path, auto_confirm=True)
    assert e2.session_pool.match("execute", key, current_round=4) is not None
    assert e2.orchestrator._task_round == 3
