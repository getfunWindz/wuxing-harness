"""H1（2026-11-22）：英文内置注入 Phase 1（开关式，默认中文）。"""
from __future__ import annotations

from wuxing.config import EngineConfig
from wuxing.domains.defaults import DEFAULT_DOMAINS
from wuxing.prompt_builder import build_system_text, system_sections


def _text(language):
    return build_system_text(DEFAULT_DOMAINS["execute"], [], True, 5,
                             language=language)


def test_default_is_chinese_and_byte_identical():
    assert EngineConfig().prompt_language == "zh"
    assert EngineConfig().response_language == "auto"
    text = _text("zh")
    assert "安全声明" in text
    assert "Safety:" not in text


def test_english_system_surface_phase1():
    text = _text("en")
    assert "Safety:" in text
    assert "Completion:" in text
    assert "Budget:" in text
    assert "Available tools:" in text
    # 机器成功标记保持中文（runner/closure/测试解析依赖）
    assert "完成声明" in text


def test_machine_markers_stay_chinese():
    from wuxing.task_header import build_task_header
    header = build_task_header(initial_task="任务", session_id="s")
    assert header["content"].startswith("[任务头]")


def test_sections_join_equals_build_system_text_en():
    secs = system_sections(DEFAULT_DOMAINS["execute"], [], True, 5,
                           language="en")
    assert "".join(s["text"] for s in secs) == _text("en")


def test_runner_injects_response_language_line_when_english(tmp_path):
    import pathlib

    from wuxing.registry import DomainRegistry
    from wuxing.runner import Runner
    from wuxing.tools.loader import load_tools
    from wuxing.workspace import Workspace

    class _Llm:
        def __init__(self):
            self.seen = []

        def name(self):
            return "seen"

        def chat(self, messages, tools=None):
            self.seen.append([dict(m) for m in messages])
            return "方案：完成"

    ws = Workspace(pathlib.Path(tmp_path))
    cfg = EngineConfig(prompt_language="en", response_language="auto")
    llm = _Llm()
    runner = Runner(cfg, DomainRegistry(cfg), ws, llm, load_tools(ws))
    runner.run_unit("U-1", "plan", {"goal": "plan:x"})
    system = str(llm.seen[0][0].get("content", ""))
    assert system.rstrip().endswith(
        "Respond in the user's language. Keep code, paths, identifiers, "
        "and tool arguments unchanged.")
