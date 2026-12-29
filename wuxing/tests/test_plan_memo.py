import json

from wuxing.plan_memo import PlanMemo


def test_plan_memo_roundtrip_and_hit(tmp_path):
    memo = PlanMemo(tmp_path)
    memo.store("fp1", "做一个网站", plan_text="步骤1", artifact="p.md",
               depth="shallow")
    hit = memo.lookup("fp1", "做一个网站")
    assert hit is not None
    assert hit.plan_text == "步骤1"
    assert hit.artifact == "p.md"
    assert hit.depth == "shallow"
    assert memo.lookup("fp1", "另一个目标") is None


def test_plan_memo_corrupt_file_fails_open(tmp_path):
    path = tmp_path / ".wuxing" / "plans" / "memo.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not-json", encoding="utf-8")
    assert PlanMemo(tmp_path).lookup("fp1", "g") is None


def test_plan_memo_stores_version_and_rejects_future(tmp_path):
    memo = PlanMemo(tmp_path)
    memo.store("fp1", "g", plan_text="p")
    path = tmp_path / ".wuxing" / "plans" / "memo.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["fp1|g"]["version"] == 1
    assert memo.lookup("fp1", "g").version == 1

    # 旧条目无 version → 视为 v1 命中
    data["fp1|g"].pop("version")
    path.write_text(json.dumps(data), encoding="utf-8")
    assert memo.lookup("fp1", "g").version == 1

    # 未来版本 → 未命中（fail-open，回退重算）
    data["fp1|g"]["version"] = 99
    path.write_text(json.dumps(data), encoding="utf-8")
    assert memo.lookup("fp1", "g") is None


def test_plan_memo_hit_is_reported_and_recorded(tmp_path):
    import json

    from wuxing.config import EngineConfig
    from wuxing.engine import Engine
    from wuxing.llm.mock import MockLlmProvider

    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = EngineConfig(use_real_shape=False, fsc_enabled=False,
                       speed_tier="normal", plan_memo_enabled=True,
                       transcript_enabled=True)
    eng = Engine(cfg=cfg, workdir=ws, llm=MockLlmProvider())
    eng.run_task("写一个 hello 文件", conversation=None)
    events = []
    second = eng.run_task("写一个 hello 文件", conversation=None,
                          on_event=events.append)
    assert "计划复用" in second.report
    assert any(type(e).__name__ == "PlanReused" for e in events),         [type(e).__name__ for e in events]
    trace = [json.loads(x) for x in (ws / ".wuxing" / "trace.jsonl")
             .read_text(encoding="utf-8").splitlines()]
    assert any(r.get("event") == "plan_memo_hit" for r in trace)
    rows = []
    for p in (ws / ".wuxing" / "transcripts").glob("*.jsonl"):
        rows += [json.loads(x) for x in
                 p.read_text(encoding="utf-8").splitlines()]
    assert any(r["kind"] == "plan" for r in rows)
    plan_starts = [r for r in rows
                   if r["kind"] == "unit_start" and r.get("domain") == "plan"]
    assert len(plan_starts) == 1
