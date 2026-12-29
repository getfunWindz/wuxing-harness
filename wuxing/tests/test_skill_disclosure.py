"""P2-A A1/A2：技能披露（路径/附属文件）与本地 search_skills。"""
from wuxing.skills import SkillRegistry
from wuxing.tools.skill_tool import LoadSkillTool


def _mk(root, name, desc="演示技能", body="正文", extra=None):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {desc}\n---\n{body}",
        encoding="utf-8")
    for rel, content in (extra or {}).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return d


def test_load_skill_discloses_path_scripts_and_assets(tmp_path):
    d = _mk(tmp_path, "demo", extra={
        "scripts/run.py": "print(1)",
        "references/guide.md": "guide",
        "assets/logo.txt": "logo",
    })
    reg = SkillRegistry(user_dir=tmp_path)
    r = LoadSkillTool(reg).execute(skill_name="demo")
    assert r.status == "ok", r.error
    assert "[技能目录]" in r.content and str(d) in r.content
    assert "scripts/run.py" in r.content
    assert "references/guide.md" in r.content
    assert "assets/logo.txt" in r.content
    assert "演示技能" in r.content  # 原正文仍保留


def test_search_skills_ranks_name_description_and_body(tmp_path):
    from wuxing.tools.skill_tool import SearchSkillsTool

    _mk(tmp_path, "video-render", "视频渲染", "ffmpeg 合成")
    _mk(tmp_path, "report-writer", "写报告", "markdown 结构")
    tool = SearchSkillsTool(SkillRegistry(user_dir=tmp_path))
    r = tool.execute(query="视频", limit=3)
    assert r.status == "ok", r.error
    assert "video-render" in r.content
    assert "report-writer" not in r.content
    assert "ffmpeg 合成" not in r.content  # 只给 name+desc，不吐正文


def test_search_skills_body_hit_and_limit(tmp_path):
    from wuxing.tools.skill_tool import SearchSkillsTool

    _mk(tmp_path, "alpha", "甲", "包含 ffmpeg 合成步骤")
    _mk(tmp_path, "beta", "乙", "无关正文")
    tool = SearchSkillsTool(SkillRegistry(user_dir=tmp_path))
    r = tool.execute(query="ffmpeg", limit=5)
    assert "alpha" in r.content and "beta" not in r.content


def test_search_skills_filters_model_hidden_and_disabled(tmp_path):
    from wuxing.skills import search_skills

    _mk(tmp_path, "hidden", "隐藏技能", "正文")
    _mk(tmp_path, "shown", "可见技能", "包含关键词")
    (tmp_path / "hidden" / "SKILL.md").write_text(
        "---\nname: hidden\ndescription: 隐藏技能\nmodel_invocable: false\n"
        "---\n正文", encoding="utf-8")
    # hidden 是 model_invocable=false → 过滤
    reg = SkillRegistry(user_dir=tmp_path)
    rows = search_skills(reg, "关键词", limit=5)
    names = [r["name"] for r in rows]
    assert "hidden" not in names and "shown" in names
    # 显式 disabled → 过滤
    rows2 = search_skills(reg, "关键词", limit=5, disabled=("shown",))
    assert rows2 == []


def test_search_skills_empty_query_lists_enabled(tmp_path):
    from wuxing.tools.skill_tool import SearchSkillsTool

    _mk(tmp_path, "aaa", "甲")
    _mk(tmp_path, "bbb", "乙")
    r = SearchSkillsTool(SkillRegistry(user_dir=tmp_path)).execute(query="")
    assert "aaa" in r.content and "bbb" in r.content


def test_search_skills_registered_in_all_model_domains():
    from wuxing.domains.defaults import DEFAULT_DOMAINS, DESIGN_DOMAIN

    for d in list(DEFAULT_DOMAINS.values()) + [DESIGN_DOMAIN]:
        assert "search_skills" in d.tool_whitelist, d.domain_id


def test_engine_keeps_search_skills_tool(tmp_path):
    from wuxing.config import EngineConfig
    from wuxing.engine import Engine

    eng = Engine(cfg=EngineConfig(llm="mock"), workdir=tmp_path)
    assert "search_skills" in eng.tools._tools
