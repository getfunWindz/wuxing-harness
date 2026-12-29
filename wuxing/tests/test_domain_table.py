from wuxing.domain_table import DOMAIN_ORDER, build_profile, route_domain


def test_route_basic_domains():
    assert route_domain("实现登录接口")["domain"] == "execute"
    assert route_domain("验证登录功能")["domain"] == "verify"
    assert route_domain("制定方案与路线")["domain"] == "plan"
    assert route_domain("从用户体验验收")["domain"] == "user"


def test_profile_sums_to_one_and_stable_tiebreak():
    p = build_profile("完成任务", open_dist={"编程": 1.0})
    assert abs(sum(p.values()) - 1.0) < 1e-6
    a = route_domain("完成任务", open_dist={"编程": 1.0})
    b = route_domain("完成任务", open_dist={"编程": 1.0})
    assert a["domain"] in DOMAIN_ORDER
    assert a == b


def test_asset_creation_stays_execute():
    assert route_domain("编写 pytest 测试用例")["domain"] == "execute"


def test_empty_task_falls_back_execute():
    assert route_domain("")["domain"] == "execute"


def test_open_label_prior_is_bounded():
    # 纯 open 标签不应压过明确的文本语义。
    r = route_domain("验证登录功能", open_dist={"编程": 1.0})
    assert r["domain"] == "verify"
    assert r["source"] in ("combined", "mechanical_fallback")
