def test_state_card_sections_and_determinism():
    from wuxing.state_card import build_state_card
    rows = [
        {"seq": 1, "kind": "task", "text": "做一个网站"},
        {"seq": 2, "kind": "phase", "phase": "plan"},
        {"seq": 3, "kind": "plan", "plan_id": "P", "summary": "1. 页面 2. 测试"},
        {"seq": 4, "kind": "unit_start", "unit_id": "P", "domain": "plan",
         "goal": "规划", "deps": [], "deliverables": []},
        {"seq": 5, "kind": "unit_end", "unit_id": "P", "domain": "plan",
         "status": "ok", "artifacts": ["plan.md"], "evidence": [],
         "failure_class": ""},
        {"seq": 6, "kind": "unit_start", "unit_id": "E", "domain": "execute",
         "goal": "写首页", "deps": ["P"], "deliverables": ["html"]},
        {"seq": 7, "kind": "unit_end", "unit_id": "E", "domain": "execute",
         "status": "failed", "artifacts": ["index.html"], "evidence": [],
         "failure_class": "budget", "error": "budget exhausted"},
    ]
    a = build_state_card(rows)
    b = build_state_card(rows)
    assert a == b
    for key in ("[任务状态]", "目标", "阶段", "计划", "已完成", "当前",
                "未决", "改动文件", "下一步"):
        assert key in a, key
    assert "budget" in a and "index.html" in a


def test_state_card_caps_tokens():
    from wuxing.context_preview import estimate_tokens
    from wuxing.state_card import build_state_card
    rows = [{"seq": 1, "kind": "task", "text": "x" * 2000}]
    rows += [{"seq": i + 2, "kind": "unit_end", "unit_id": f"U{i}",
              "domain": "execute", "status": "ok",
              "artifacts": [f"f{i}.py"], "evidence": []}
             for i in range(50)]
    card = build_state_card(rows, max_tokens=200)
    assert estimate_tokens(card) <= 200


def test_state_card_empty_rows_is_empty():
    from wuxing.state_card import build_state_card
    assert build_state_card([]) == ""


def test_projection_injects_state_card_when_transcript(tmp_path):
    import pathlib

    from wuxing.config import EngineConfig
    from wuxing.llm.mock import MockLlmProvider
    from wuxing.registry import DomainRegistry
    from wuxing.runner import Runner
    from wuxing.tools.loader import load_tools
    from wuxing.transcript import TranscriptRecorder, TranscriptStore
    from wuxing.workspace import Workspace

    cfg = EngineConfig(projection_enabled=True)
    ws = Workspace(pathlib.Path(tmp_path))
    r = Runner(cfg, DomainRegistry(cfg), ws, MockLlmProvider(), load_tools(ws))
    rec = TranscriptRecorder(TranscriptStore(pathlib.Path(tmp_path) / "t.jsonl"),
                             "t1")
    rec.task(text="做网站", fingerprint="fp", workspace=str(tmp_path),
             mode="m")
    rec.unit_start(unit_id="E", domain="execute", goal="写首页")
    r.transcript = rec
    msgs, _result, manifest = r._build_projected_messages(
        unit_id="E", domain_id="execute", prompt="p", system_text="S",
        skill_index_msg=None, params={"task": "T", "goal": "g"},
        old_messages=[{"role": "system", "content": "S"}], skip=False)
    assert any("[任务状态]" in str(m.get("content", "")) for m in msgs)
    assert manifest.layer_sizes["unit"] > 0


def test_state_card_uses_masked_summary_ranges():
    from wuxing.state_card import build_state_card
    rows = [
        {"seq": 1, "kind": "task", "text": "任务"},
        {"seq": 2, "kind": "unit_end", "unit_id": "OLD", "domain": "execute",
         "status": "failed", "artifacts": ["old.py"], "failure_class": "stalled"},
        {"seq": 3, "kind": "summary", "range": [2, 2], "text": "旧单元已摘要"},
        {"seq": 4, "kind": "unit_end", "unit_id": "NEW", "domain": "execute",
         "status": "ok", "artifacts": ["new.py"], "failure_class": ""},
    ]
    card = build_state_card(rows)
    assert "NEW" in card
    assert "OLD" not in card
    assert "任务" in card


def test_state_card_reflects_auto_summary(tmp_path):
    from wuxing.state_card import build_state_card
    from wuxing.transcript import TranscriptRecorder, TranscriptStore
    store = TranscriptStore(tmp_path / "t.jsonl")
    rec = TranscriptRecorder(store, "t1")
    rec.task(text="任务", fingerprint="fp", workspace="w", mode="m")
    for i in range(6):
        rec.unit_end(unit_id=f"OLD{i}", status="failed",
                     artifacts=[f"o{i}.py"], failure_class="stalled")
    rec.ensure_summary(max_entries=4, keep_entries=2, token_budget=10**9)
    card = build_state_card(store.read())
    assert "OLD0" not in card
    assert "任务" in card
