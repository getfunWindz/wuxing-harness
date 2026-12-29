from wuxing.config import EngineConfig
from wuxing.engine import Engine
from wuxing.llm.mock import MockLlmProvider


def test_plan_barrier_adds_dependency(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    eng = Engine(cfg=EngineConfig(use_real_shape=False,
                                  plan_barrier_enabled=True),
                 workdir=ws, llm=MockLlmProvider())
    frags = [
        {"fragment_id": "F-plan0", "domain": "plan", "deps": [], "text": "t"},
        {"fragment_id": "F-0001", "domain": "execute", "deps": [], "text": "e"},
    ]
    eng._ensure_plan(frags, "t")
    assert "F-plan0" in frags[1]["deps"]


def test_plan_memo_seed_hit(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    from wuxing.plan_memo import PlanMemo
    from wuxing.task_identity import task_fingerprint
    fp = task_fingerprint("t", mode="minimal-standard")
    PlanMemo(ws).store(fp, "t", plan_text="计划内容", artifact="p.md")
    eng = Engine(cfg=EngineConfig(use_real_shape=False,
                                  plan_memo_enabled=True),
                 workdir=ws, llm=MockLlmProvider())
    assert eng._plan_memo_seed("t", "minimal-standard", "t") is not None
    frags = [
        {"fragment_id": "P", "domain": "plan", "deps": [], "text": "t"},
        {"fragment_id": "E", "domain": "execute", "deps": [], "text": "e"},
    ]
    seeds, _units = eng._apply_plan_memo(frags, "t", None)
    assert "P" in seeds


def test_plan_barrier_avoids_cycle(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    eng = Engine(cfg=EngineConfig(use_real_shape=False,
                                  plan_barrier_enabled=True),
                 workdir=ws, llm=MockLlmProvider())
    frags = [
        {"fragment_id": "P", "domain": "plan", "deps": ["F1"], "text": "p"},
        {"fragment_id": "F1", "domain": "execute", "deps": [], "text": "e"},
    ]
    eng._ensure_plan(frags, "t")
    assert frags[0]["deps"] == ["F1"]
    assert frags[1]["deps"] == []  # 加边会成环 → 跳过


def test_plan_barrier_includes_all_plans(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    eng = Engine(cfg=EngineConfig(use_real_shape=False,
                                  plan_barrier_enabled=True),
                 workdir=ws, llm=MockLlmProvider())
    frags = [
        {"fragment_id": "P1", "domain": "plan", "deps": [], "text": "p1"},
        {"fragment_id": "P2", "domain": "plan", "deps": [], "text": "p2"},
        {"fragment_id": "E", "domain": "execute", "deps": [], "text": "e"},
    ]
    eng._ensure_plan(frags, "t")
    assert "P1" in frags[2]["deps"]
    assert "P2" in frags[2]["deps"]


def test_apply_plan_memo_seed(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    from wuxing.plan_memo import PlanMemo
    from wuxing.task_identity import task_fingerprint
    fp = task_fingerprint("t", mode="minimal-standard")
    PlanMemo(ws).store(fp, "t", plan_text="计划内容", artifact="")
    eng = Engine(cfg=EngineConfig(use_real_shape=False,
                                  plan_memo_enabled=True),
                 workdir=ws, llm=MockLlmProvider())
    frags = [
        {"fragment_id": "P", "domain": "plan", "deps": [], "text": "t"},
        {"fragment_id": "E", "domain": "execute", "deps": [], "text": "e"},
    ]
    seeds, units = eng._apply_plan_memo(frags, "t", None)
    assert "P" in seeds
    assert units[0].reply == "计划内容"
    assert (ws / units[0].artifacts[0].path).is_file()


def test_remember_plan_stores_memo(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "p.md").write_text("计划内容", encoding="utf-8")
    from wuxing.plan_memo import PlanMemo
    from wuxing.protocols import Artifact, UnitResult
    from wuxing.task_identity import task_fingerprint
    eng = Engine(cfg=EngineConfig(use_real_shape=False,
                                  plan_memo_enabled=True),
                 workdir=ws, llm=MockLlmProvider())
    frags = [{"fragment_id": "P", "domain": "plan", "deps": [], "text": "t"}]
    unit = UnitResult(unit_id="P", domain_id="plan", status="ok",
                      artifacts=[Artifact(path="p.md", kind="plan")],
                      reply="计划内容")
    eng._remember_plan(frags, "t", None, [unit])
    hit = PlanMemo(ws).lookup(task_fingerprint("t", mode="minimal-standard"), "t")
    assert hit is not None and hit.plan_text == "计划内容"
    assert hit.artifact == "p.md"
