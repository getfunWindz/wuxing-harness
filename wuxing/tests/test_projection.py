from wuxing.projection import ProjectionSpec, project, shadow_report


def _spec(**kw):
    base = {"profile": "execute", "domain": "execute", "unit_id": "F-1",
            "phase": "execute", "max_input_tokens": 0}
    base.update(kw)
    return ProjectionSpec(**base)


def test_layer_order_and_prefix_stability():
    a = project(_spec(),
                system="S", capability="C", task_brief="T", plan="P",
                unit_state="U1", tail=["t1"])
    b = project(_spec(),
                system="S", capability="C", task_brief="T", plan="P",
                unit_state="U1", tail=["t2"])
    assert [m["content"] for m in a.messages] == [
        "S", "C", "T", "P", "U1", "t1"]
    assert a.prefix_fp == b.prefix_fp
    assert a.messages != b.messages


def test_budget_trims_tail_before_unit_and_never_task():
    r = project(_spec(max_input_tokens=2),
                system="S", capability="C", task_brief="TASK",
                plan="PLAN", unit_state="UNIT", tail=["TAIL"])
    assert r.layer_sizes["task"] > 0
    assert r.omitted
    assert any("tail" in x for x in r.omitted)


def test_profiles_exclude_layers():
    r = project(_spec(profile="verify", domain="verify"),
                system="S", capability="C", task_brief="T", plan="P",
                unit_state="U", tail=[])
    assert "skills" not in r.layer_sizes or r.layer_sizes["skills"] == 0
    assert r.layer_sizes["acceptance"] >= 0


def test_shadow_report_does_not_require_transcript():
    rep = shadow_report(system_text="S", skill_text="K",
                        history_text="H", digest_text="D",
                        shared_text="X", prompt_text="P",
                        profile="execute")
    assert rep["profile"] == "execute"
    assert rep["prefix_fp"]
    assert rep["layer_sizes"]["system"] > 0


def test_budget_trims_plan_and_flags_over_budget():
    base = project(_spec(), system="S", capability="C", task_brief="T",
                   plan="P" * 200, unit_state="", tail=[])
    others = sum(base.layer_sizes[k]
                 for k in ("system", "capability", "task"))
    r = project(_spec(max_input_tokens=others + 1), system="S",
                capability="C", task_brief="T", plan="P" * 200,
                unit_state="", tail=[])
    assert r.layer_sizes["plan"] < base.layer_sizes["plan"]
    assert "plan" in r.omitted
    assert not r.over_budget


def test_budget_flags_over_budget_when_fixed_layers_exceed():
    r = project(_spec(max_input_tokens=1), system="S", capability="C",
                task_brief="TASK", plan="P", unit_state="U", tail=[])
    assert r.over_budget
    assert "budget_exceeded" in r.omitted


def test_shadow_prefix_matches_projection_stable_layers():
    rep = shadow_report(
        system_text="S", skill_text="K", history_text="H",
        digest_text="D", shared_text="X", prompt_text="P",
        capability_text="C", task_text="T", plan_text="PL",
        profile="execute")
    proj = project(_spec(), system="S", capability="C", task_brief="T",
                   plan="PL", unit_state="", tail=[])
    assert rep["prefix_scope"] == "system+capability+task+plan"
    assert rep["prefix_complete"] is True
    assert rep["prefix_fp"] == proj.prefix_fp


def test_shadow_prefix_marks_incomplete_without_task_and_plan():
    rep = shadow_report(system_text="S", skill_text="K",
                        history_text="H", digest_text="D",
                        shared_text="X", prompt_text="P")
    assert rep["prefix_complete"] is False


def test_project_accepts_dict_tail_and_system_role():
    r = project(_spec(), system="S", capability="C", task_brief="T",
                plan="P", unit_state="U",
                tail=[{"role": "user", "content": "[历史]",
                       "_call_time": True}])
    assert r.messages[0]["role"] == "system"
    assert r.messages[-1]["content"] == "[历史]"
    assert r.messages[-1]["_call_time"] is True


def test_compare_projections_does_not_double_count_manifest():
    from wuxing.context_manifest import build_manifest
    from wuxing.projection import compare_projections
    m = build_manifest(task_id="t", profile="execute",
                       layer_sizes={"system": 5}, omitted=(),
                       prefix_fp="fp")
    old = [{"role": "system", "content": "S"}]
    new = old + [{"role": "user", "content": m.render()}]
    out = compare_projections(old, new, layer_sizes={}, prefix_fp="fp",
                              manifest=m)
    from wuxing.context_preview import estimate_tokens
    assert out["new_messages"] == 2
    assert out["new_tokens"] == sum(
        estimate_tokens(str(x["content"])) for x in new)
