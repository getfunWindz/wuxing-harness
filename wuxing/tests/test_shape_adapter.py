"""真测修复（REAL-1）：形状化适配器必须接受引擎 provider 的原生返回形态。

真测发现：`DeepSeekLlmProvider.chat`（无 tools）直接返回 **str**——适配器只认
`.text`/dict，取词为空 → `json.loads("")` 失败 → 真实形状化必然降级 mock。
本文件覆盖：str / 代码围栏 / 对象 / dict 四种返回形态。
"""
from wuxing.llm.shape_adapter import DefaultModelShapeLlm


class _StrProvider:
    def __init__(self, text):
        self._text = text

    def chat(self, messages, tools=None):
        return self._text


class _ObjProvider:
    def __init__(self, text):
        self._text = text

    def chat(self, messages, tools=None):
        class _R:
            pass

        r = _R()
        r.text = self._text
        return r


def test_chat_parses_plain_str_response():
    """真测主症：provider.chat 返回 str（DeepSeek/OpenAI 兼容无 tools 路径）。"""
    llm = DefaultModelShapeLlm(_StrProvider('{"nodes": [1]}'))
    assert llm._chat([{"role": "user", "content": "x"}]) == {"nodes": [1]}


def test_chat_strips_markdown_code_fence():
    """LLM 常见输出形态：```json 围栏——必须容错（否则一次失败即降级）。"""
    llm = DefaultModelShapeLlm(_StrProvider('```json\n{"ok": true}\n```'))
    assert llm._chat([{"role": "user", "content": "x"}]) == {"ok": True}


def test_chat_keeps_object_and_dict_response_shapes():
    """既有形态不回归：对象 .text / dict content。"""
    assert DefaultModelShapeLlm(_ObjProvider('{"a": 1}'))._chat([]) == {"a": 1}

    class _DictProvider:
        def chat(self, messages, tools=None):
            return {"content": '{"b": 2}'}

    assert DefaultModelShapeLlm(_DictProvider())._chat([]) == {"b": 2}


# ---- 2026-12-06：MiMo 形状化结构不合法（孤立节点）的修复/反馈重试 ----

_VALID = {
    "nodes": [
        {"id": "n1", "text": "写文件", "domain_dist": {"execute": 1.0},
         "trades": ["x"], "complexity": "low", "deliverable": "code",
         "color_weight": 0.5},
        {"id": "n2", "text": "跑测试", "domain_dist": {"execute": 1.0},
         "trades": ["x"], "complexity": "low", "deliverable": "code",
         "color_weight": 0.5},
    ],
    "edges": [["n1", "n2"]],
}

_BROKEN_ISOLATED = {
    "nodes": [
        {"id": "n1", "text": "写文件", "domain_dist": {"execute": 1.0},
         "trades": ["x"], "complexity": "low", "deliverable": "code",
         "color_weight": 0.5},
        {"id": "n2", "text": "读输入", "domain_dist": {"execute": 1.0},
         "trades": ["x"], "complexity": "low", "deliverable": "code",
         "color_weight": 0.5},
        {"id": "n3", "text": "跑测试", "domain_dist": {"execute": 1.0},
         "trades": ["x"], "complexity": "low", "deliverable": "code",
         "color_weight": 0.3},
    ],
    "edges": [["n1", "n3"]],
}

_CYCLE = {
    "nodes": [
        {"id": "n1", "text": "a", "domain_dist": {"execute": 1.0},
         "trades": ["x"], "complexity": "low", "deliverable": "code",
         "color_weight": 0.5},
        {"id": "n2", "text": "b", "domain_dist": {"execute": 1.0},
         "trades": ["x"], "complexity": "low", "deliverable": "code",
         "color_weight": 0.5},
    ],
    "edges": [["n1", "n2"], ["n2", "n1"]],
}


class _SeqProvider:
    """按顺序返回预置响应；记录每次调用消息。"""

    def __init__(self, *responses):
        self._responses = list(responses)
        self.calls = []

    def chat(self, messages, tools=None):
        self.calls.append(list(messages))
        if not self._responses:
            return "not json"
        return self._responses.pop(0)


def test_shape_task_repairs_isolated_node_without_extra_call():
    """孤立节点可由 repair_dag 补边 → 不消耗额外 LLM 调用。"""
    import json

    provider = _SeqProvider(json.dumps(_BROKEN_ISOLATED, ensure_ascii=False))
    llm = DefaultModelShapeLlm(provider)
    out = llm.shape_task("写个文件")
    assert out["edges"] == [["n1", "n3"], ["n1", "n2"]]
    assert len(provider.calls) == 1


def test_shape_task_retries_with_feedback_after_unrepairable_output():
    """环等不可机械修复 → 带错误反馈重试，第二次合法即返回。"""
    import json

    provider = _SeqProvider(json.dumps(_CYCLE, ensure_ascii=False),
                            json.dumps(_VALID, ensure_ascii=False))
    llm = DefaultModelShapeLlm(provider)
    out = llm.shape_task("写个文件")
    assert out["edges"] == [["n1", "n2"]]
    assert len(provider.calls) == 2
    assert "不合法" in provider.calls[1][-1]["content"]
    assert "上游边" in provider.calls[1][-1]["content"]


def test_shape_task_retries_malformed_json_with_feedback():
    """JSON 解析失败也要进入反馈重试，而不是直接抛到兜底。"""
    import json

    provider = _SeqProvider("not json at all",
                            json.dumps(_VALID, ensure_ascii=False))
    llm = DefaultModelShapeLlm(provider)
    out = llm.shape_task("写个文件")
    assert out["edges"] == [["n1", "n2"]]
    assert len(provider.calls) == 2
    assert "JSON" in provider.calls[1][-1]["content"]


def test_shape_task_raises_after_max_attempts():
    """连续非法达到上限 → 明确抛错（由引擎兜底并标记）。"""
    import json

    import pytest

    provider = _SeqProvider(*([json.dumps(_CYCLE, ensure_ascii=False)] * 3))
    llm = DefaultModelShapeLlm(provider)
    with pytest.raises(ValueError, match="3 次均非法"):
        llm.shape_task("写个文件")
    assert len(provider.calls) == 3


def test_shape_task_valid_first_call_makes_one_call():
    """合法输出不多花调用（成本回归）。"""
    import json

    provider = _SeqProvider(json.dumps(_VALID, ensure_ascii=False))
    llm = DefaultModelShapeLlm(provider)
    out = llm.shape_task("写个文件")
    assert out["edges"] == [["n1", "n2"]]
    assert len(provider.calls) == 1

