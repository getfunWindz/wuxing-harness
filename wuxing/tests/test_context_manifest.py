from wuxing.context_manifest import build_manifest


def test_manifest_render_lists_seen_omitted_and_retrieval():
    m = build_manifest(
        task_id="t1", profile="execute",
        layer_sizes={"system": 10, "capability": 5, "task": 3,
                     "plan": 4, "unit": 2, "tail": 6},
        omitted=("tail", "plan"), prefix_fp="abc",
        retrieval=("transcript_read", "transcript_search"))
    text = m.render()
    assert "[上下文清单]" in text
    assert "看到" in text and "省略" in text and "取回" in text
    assert "tail" in text and "plan" in text
    assert "transcript_read" in text
    assert m.total_tokens == 30
    assert m.to_dict()["prefix_fp"] == "abc"
