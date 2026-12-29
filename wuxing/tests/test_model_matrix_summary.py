"""模型矩阵汇总：纯函数聚合（小夹具）。"""
from scripts.model_matrix_summary import markdown, summarize


def _report(model, ok, status, cost, wall, tier, domains):
    return {"model": model, "rows": [{
        "task_id": "t", "status": status, "ok": ok, "cost": cost,
        "duration_s": wall,
        "trace": {"input_tokens": 100, "output_tokens": 10,
                  "cache_read": 50, "llm_calls": 2,
                  "context_over_budget": 0,
                  "tier": [{"tier": "fast", "effective": tier}],
                  "domains": domains}}]}


def test_summarize_aggregates():
    rows = summarize([_report("m1", True, "done", 0.1, 10, "normal",
                              {"execute": 2}),
                      _report("m2", False, "partial", 0.2, 20, "fast",
                              {"execute": 1, "plan": 1})])
    m1 = next(r for r in rows if r["model"] == "m1")
    assert m1["ok"] == 1 and m1["done"] == 1
    assert m1["cost"] == 0.1 and m1["wall_avg"] == 10.0
    assert m1["tiers"] == "normal"
    assert m1["domains"] == "execute:2"
    assert "| m1 |" in markdown(rows)


def test_summarize_skips_empty():
    assert summarize([{"model": "x", "rows": []}]) == []
