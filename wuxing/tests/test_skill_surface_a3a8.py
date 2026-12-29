"""P2-A A3-A8 技能面（2026-12-24）。"""
from __future__ import annotations

import pathlib

from wuxing.skills import SkillRegistry


def _mk(root, name, desc="演示技能", body="正文", extra=None):
    d = pathlib.Path(root) / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {desc}\n---\n{body}",
        encoding="utf-8")
    for rel, content in (extra or {}).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return d


def test_plan_domain_has_read_file_readonly():
    from wuxing.domains.defaults import DEFAULT_DOMAINS

    wl = DEFAULT_DOMAINS["plan"].tool_whitelist
    assert "read_file" in wl
    assert "bash" not in wl and "run_script" not in wl


def test_skill_budget_config_defaults():
    from wuxing.config import EngineConfig
    from wuxing.config_schema import FIELD_SPECS

    cfg = EngineConfig()
    assert cfg.skill_load_max_chars == 12000
    assert cfg.skill_index_max_chars == 8000
    names = {s.name: s for s in FIELD_SPECS}
    assert names["skill_load_max_chars"].default == 12000
    assert names["skill_index_max_chars"].default == 8000


def test_load_skill_truncates_body_with_paging_hint(tmp_path):
    from wuxing.tools.skill_tool import LoadSkillTool

    _mk(tmp_path, "big", "大技能", "A" * 20000)
    tool = LoadSkillTool(SkillRegistry(user_dir=tmp_path), max_chars=12000)
    r = tool.execute(skill_name="big")
    assert r.status == "ok", r.error
    assert "已截断" in r.content and "offset=12000" in r.content
    assert "[技能目录]" in r.content          # A1 meta 仍在
    r2 = tool.execute(skill_name="big", offset=12000)
    assert r2.status == "ok"
    assert "已到末尾" in r2.content
    assert "A" * 2000 in r2.content


def test_load_skill_reads_references_and_guards_paths(tmp_path):
    from wuxing.tools.skill_tool import LoadSkillTool

    _mk(tmp_path, "demo", extra={"references/guide.md": "GUIDE-CONTENT"})
    tool = LoadSkillTool(SkillRegistry(user_dir=tmp_path))
    r = tool.execute(skill_name="demo", file="references/guide.md")
    assert r.status == "ok", r.error
    assert "GUIDE-CONTENT" in r.content
    for bad in ("../secret.txt", "/etc/passwd", "..\\x.txt",
                "references/../../x"):
        assert tool.execute(skill_name="demo", file=bad).status == "error", bad
    assert tool.execute(skill_name="demo",
                        file="references/nope.md").status == "error"


def test_skill_index_budget_lists_top_n_with_search_hint(tmp_path):
    from wuxing.prompt_builder import build_skill_index_msg

    for i in range(40):
        _mk(tmp_path, f"skill-{i:02d}", "描述" * 30, "正文")
    reg = SkillRegistry(user_dir=tmp_path)
    msg = build_skill_index_msg(reg, max_chars=1200)
    assert msg is not None
    txt = msg["content"]
    assert len(txt) <= 1200 + 80
    assert "search_skills" in txt and "未列出" in txt
    listed = [ln for ln in txt.splitlines()
              if ln.startswith("- ") and "未列出" not in ln]
    assert 0 < len(listed) < 40


def test_skill_index_no_hint_when_under_budget(tmp_path):
    from wuxing.prompt_builder import build_skill_index_msg

    _mk(tmp_path, "aaa", "甲", "正文")
    _mk(tmp_path, "bbb", "乙", "正文")
    msg = build_skill_index_msg(SkillRegistry(user_dir=tmp_path), max_chars=8000)
    assert msg is not None
    assert "aaa" in msg["content"] and "bbb" in msg["content"]
    assert "未列出" not in msg["content"]


def test_install_skill_needs_confirm_then_installs(tmp_path):
    from wuxing.tools.skill_tool import InstallSkillTool

    user = tmp_path / "user"
    reg = SkillRegistry(user_dir=user)
    tool = InstallSkillTool(reg)
    sk = "---\nname: demo-new\ndescription: 演示技能\n---\n正文"
    r = tool.execute(name="demo-new", description="演示技能", content=sk)
    assert r.status == "needs_answer"
    assert r.pending_meta.get("kind") == "skill_install"
    assert not (user / "demo-new").exists()          # 未确认不落盘
    pid = r.pending_meta["pending_id"]
    # 未批准就重试 → 仍只挂起（且复用同一待决）
    r2 = tool.execute(name="demo-new", description="演示技能", content=sk)
    assert r2.status == "needs_answer"
    assert r2.pending_meta["pending_id"] == pid
    out = tool.resolve(pid, True)
    assert out["resolved"] and out["approved"]
    r3 = tool.execute(name="demo-new", description="演示技能", content=sk)
    assert r3.status == "ok", r3.error
    assert (user / "demo-new" / "SKILL.md").is_file()
    assert "demo-new" in reg.index()
    # 已存在同名 → 拒绝（不覆盖）
    assert tool.execute(name="demo-new", description="x",
                        content=sk).status == "error"


def test_install_skill_deny_and_validation(tmp_path):
    from wuxing.tools.skill_tool import InstallSkillTool

    user = tmp_path / "user"
    reg = SkillRegistry(user_dir=user)
    tool = InstallSkillTool(reg)
    sk = "---\nname: demo-deny\ndescription: 演示技能\n---\n正文"
    r = tool.execute(name="demo-deny", description="演示技能", content=sk)
    assert r.status == "needs_answer"
    assert tool.resolve(r.pending_meta["pending_id"], False)["approved"] is False
    assert tool.execute(name="demo-deny", description="演示技能",
                        content=sk).status == "needs_answer"  # 拒绝后需重新确认
    assert not (user / "demo-deny").exists()
    # 非法输入 loud
    assert tool.execute(name="Bad Name", description="x",
                        content=sk).status == "error"
    assert tool.execute(name="demo-x", description="x",
                        content="no frontmatter").status == "error"


def test_parse_skill_install_decision_fail_closed():
    from wuxing.confirm_copy import INSTALL_ALLOW_LABEL, parse_skill_install_decision

    assert parse_skill_install_decision(
        f"Q1 题面：{INSTALL_ALLOW_LABEL}") is True
    assert parse_skill_install_decision("允许") is False
    assert parse_skill_install_decision("拒绝") is False
    assert parse_skill_install_decision("") is False


def test_install_skill_registration_and_whitelists(tmp_path):
    from wuxing.config import EngineConfig
    from wuxing.domains.defaults import DEFAULT_DOMAINS, DESIGN_DOMAIN
    from wuxing.engine import Engine

    for d in (DEFAULT_DOMAINS["plan"], DEFAULT_DOMAINS["execute"], DESIGN_DOMAIN):
        assert "install_skill" in d.tool_whitelist, d.domain_id
    assert "install_skill" not in DEFAULT_DOMAINS["verify"].tool_whitelist
    eng = Engine(cfg=EngineConfig(llm="mock"), workdir=tmp_path)
    assert "install_skill" in eng.tools._tools


def test_find_skill_md_uses_skill_dir_abs_path_and_install_tool():
    root = pathlib.Path(__file__).resolve().parents[2]
    text = (root / "wuxing" / "resources" / "skills" / "find-skill"
            / "SKILL.md").read_text(encoding="utf-8")
    assert "[技能目录]" in text
    assert "<技能目录>/scripts/discover.py" in text
    assert "切换到本技能所在目录" not in text
    assert "install_skill" in text
