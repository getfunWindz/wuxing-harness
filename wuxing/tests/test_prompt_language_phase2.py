"""H1 Phase 2（2026-12-06）：域 notes / 工具描述 / prompt / failure 英文变体。

边界：机器标记（完成声明/结论：通过/#n/【额外发现】/工作流/产物存在：）保持中文；
中文默认路径逐字节不变；未覆盖项回退中文。
"""
from __future__ import annotations

from wuxing.context_preview import estimate_tokens
from wuxing.domains.defaults import DEFAULT_DOMAINS, DESIGN_DOMAIN
from wuxing.failure_context import build_failure_context, next_step_for
from wuxing.prompt_builder import (
    build_prompt,
    build_system_text,
    system_sections,
    tool_schemas,
)
from wuxing.prompt_i18n import DOMAIN_TEXT_EN, TOOL_DESCRIPTIONS_EN


class _Tool:
    def __init__(self, name, desc="中文描述"):
        self._name = name
        self._desc = desc

    def name(self):
        return self._name

    def description(self):
        return self._desc

    def input_schema(self):
        return {"type": "object", "properties": {}}


def _all_domains():
    return list(DEFAULT_DOMAINS.values()) + [DESIGN_DOMAIN]


def test_english_domain_notes_and_titles():
    for domain in _all_domains():
        secs = system_sections(domain, [], True, 5, language="en")
        domain_text = secs[1]["text"]
        spec = DOMAIN_TEXT_EN[domain.domain_id]
        assert spec["quality_notes"][:40] in domain_text
        assert domain.quality_notes[:20] not in domain_text


def test_english_tool_descriptions_override_chinese():
    for name in ("bash", "write_artifact", "read_file", "grep", "run_tests"):
        text = build_system_text(
            DEFAULT_DOMAINS["execute"], [_Tool(name)], True, 5,
            language="en")
        assert TOOL_DESCRIPTIONS_EN[name][:30] in text
        assert "中文描述" not in text


def test_tool_schemas_english_and_chinese_paths():
    en = tool_schemas([_Tool("bash")], language="en")
    zh = tool_schemas([_Tool("bash")], language="zh")
    assert en[0]["function"]["description"].startswith("Run a shell command")
    assert zh[0]["function"]["description"] == "中文描述"


def test_build_prompt_english_skeleton_and_deliverables():
    domain = DEFAULT_DOMAINS["plan"]
    en = build_prompt(domain, {"goal": "G", "task": "T"}, "T",
                      ["code"], language="en")
    zh = build_prompt(domain, {"goal": "G", "task": "T"}, "T",
                      ["code"], language="zh")
    assert en.startswith("Task: T") and "Create a plan for this task: G" in en
    assert "Deliverable types for this fragment: code" in en
    assert "任务背景" not in en
    assert zh.startswith("任务背景：T")
    assert "本碎片交付物类型：code" in zh


def test_english_verify_keeps_chinese_contract_markers():
    domain = DEFAULT_DOMAINS["verify"]
    text = build_system_text(domain, [], True, 5, language="en")
    prompt = build_prompt(domain, {"task": "T", "result": "R", "paths": "p"},
                          "T", [], language="en")
    for marker in ("结论：通过", "结论：不通过", "#n：通过｜不通过｜存疑｜证据：",
                   "【额外发现（不影响本次验收）】", "交付摘要（模型无收口文本——自动生成）",
                   "产物缺失"):
        assert marker in text or marker in prompt


def test_english_plan_keeps_workflow_marker():
    domain = DEFAULT_DOMAINS["plan"]
    text = build_system_text(domain, [], True, 5, language="en")
    assert "工作流：docs" in text


def test_failure_context_english_and_chinese_default():
    en = build_failure_context(failure_class="stalled", error="no progress",
                               attempts=2, status="failed", source="retry",
                               language="en")
    assert en.startswith("[Failure context]")
    assert "Class: stalled" in en and "Attempts: 2" in en
    assert "Next: Change strategy" in en
    zh = build_failure_context(failure_class="stalled", error="no progress",
                               attempts=2, status="failed", source="retry")
    assert zh.startswith("[失败上下文]")
    assert "下一步：" in zh
    assert next_step_for("stalled").startswith("更换策略")


def test_english_system_tokens_less_than_chinese():
    savings = {}
    for domain in _all_domains():
        zh = build_system_text(domain, [], True, 5, language="zh")
        en = build_system_text(domain, [], True, 5, language="en")
        zh_t, en_t = estimate_tokens(zh), estimate_tokens(en)
        savings[domain.domain_id] = zh_t - en_t
        assert en_t < zh_t, (domain.domain_id, en_t, zh_t)
    assert all(v > 0 for v in savings.values()), savings


def test_machine_markers_and_acceptance_stay_chinese():
    from wuxing.acceptance import derive_from_artifacts
    from wuxing.protocols import Artifact

    items = derive_from_artifacts([Artifact(path="a.py", kind="code")])
    assert items[0].criterion == "产物存在：a.py"
    assert next_step_for("unknown").startswith("回顾错误信息")
