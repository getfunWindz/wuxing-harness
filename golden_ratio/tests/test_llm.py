from golden_ratio.llm import MockLLM

TASKS = {
    "email": "写一封请假邮件",
    "report": "写一份季度报告",
    "website": "开发一个带用户系统的网站",
    "selection": "分析两款产品并选择一款",
}


def test_mock_returns_shape_json_for_known_task():
    llm = MockLLM()
    raw = llm.shape_task(TASKS["email"])
    assert "nodes" in raw and "edges" in raw and "total_size" in raw
    assert len(raw["nodes"]) == 1


def test_mock_is_deterministic():
    llm = MockLLM()
    assert llm.shape_task(TASKS["report"]) == llm.shape_task(TASKS["report"])


def test_mock_merge_returns_groups_of_node_ids():
    llm = MockLLM()
    nodes = [{"id": "n1"}, {"id": "n2"}, {"id": "n3"}]
    groups = llm.merge_nodes(nodes)
    assert isinstance(groups, list)
    assert all(isinstance(g, list) for g in groups)
    flat = [x for g in groups for x in g]
    assert sorted(flat) == ["n1", "n2", "n3"]


def test_mock_counts_calls_for_cost_metric():
    llm = MockLLM()
    llm.shape_task(TASKS["email"])
    llm.shape_task(TASKS["email"])
    assert llm.call_count == 2


def test_mock_rebalance_suggest_has_moves_field():
    llm = MockLLM()
    out = llm.rebalance_suggest({"node_ids": ["n1"], "low_importance_nodes": ["n2"],
                                 "candidates": [{"fragment_id": "F-0002"}]})
    assert "moves" in out


def test_unknown_task_fallback_is_task_derived():
    """4B-2：未知任务必须回退到任务文本派生形状，而不是固定请假模板。"""
    task = "创建 csv_sum.py，读取 data.csv，并生成 test_csv_sum.py 运行 pytest"
    node = MockLLM().shape_task(task)["nodes"][0]
    assert "csv_sum.py" in node["text"]
    assert "请假" not in node["text"]
    assert node["deliverable"] == "code"


def test_unknown_task_fallback_passes_shape_validation():
    from golden_ratio.validate import validate_shape_output
    ok, _norm, errors = validate_shape_output(
        MockLLM().shape_task("整理一次会议纪要"))
    assert ok, errors


def test_known_templates_unchanged():
    """回退修复不得改动 4 个已知模板（写请假邮件仍是固定模板）。"""
    node = MockLLM().shape_task("写一封请假邮件")["nodes"][0]
    assert node["text"] == "撰写请假邮件"


def test_unknown_task_fallback_ignores_substring_hints():
    """ASCII 代码提示按词边界匹配（capital 不因含 api 被判为代码任务）。"""
    node = MockLLM().shape_task("写一篇关于 capital city 的旅行指南")["nodes"][0]
    assert node["deliverable"] == "text"
