import pathlib

from wuxing.config import EngineConfig
from wuxing.llm.mock import MockLlmProvider
from wuxing.registry import DomainRegistry
from wuxing.runner import Runner
from wuxing.tools.loader import load_tools
from wuxing.workspace import Workspace


def _runner(tmp_path):
    cfg = EngineConfig(projection_enabled=True)
    ws = Workspace(pathlib.Path(tmp_path))
    return Runner(cfg, DomainRegistry(cfg), ws, MockLlmProvider(),
                  load_tools(ws))


def test_verify_unit_state_includes_result_and_paths(tmp_path):
    r = _runner(tmp_path)
    state = r._projection_unit_state(
        "verify", {"goal": "验收", "result": "待验内容", "paths": "a.py"})
    assert "待验内容" in state and "a.py" in state


def test_user_unit_state_includes_deliverables_and_paths(tmp_path):
    r = _runner(tmp_path)
    state = r._projection_unit_state(
        "user", {"goal": "体验", "paths": "site/index.html",
                 "deliverables": ["html"]})
    assert "site/index.html" in state and "html" in state


def test_projected_verify_messages_include_acceptance_layer(tmp_path):
    r = _runner(tmp_path)
    old = [{"role": "system", "content": "S"}]
    msgs, _result, _manifest = r._build_projected_messages(
        unit_id="V", domain_id="verify", prompt="p", system_text="S",
        skill_index_msg=None,
        params={"task": "T", "goal": "g", "plan": "plan-slice",
                "result": "待验内容", "paths": "a.py",
                "acceptance": "A-1 通过"},
        old_messages=old, skip=False)
    contents = [str(m.get("content", "")) for m in msgs]
    assert any("A-1 通过" in c for c in contents)
    assert any("待验内容" in c for c in contents)


def test_projected_user_messages_include_paths(tmp_path):
    r = _runner(tmp_path)
    old = [{"role": "system", "content": "S"}]
    msgs, _result, _manifest = r._build_projected_messages(
        unit_id="U", domain_id="user", prompt="p", system_text="S",
        skill_index_msg=None,
        params={"task": "T", "goal": "g", "paths": "site/index.html"},
        old_messages=old, skip=False)
    assert any("site/index.html" in str(m.get("content", "")) for m in msgs)
