from wuxing.stability_probe import probe_assignments


def test_probe_is_deterministic_with_seed():
    a = probe_assignments(["实现登录接口", "验证登录功能"], runs=5, seed=7)
    b = probe_assignments(["实现登录接口", "验证登录功能"], runs=5, seed=7)
    assert a == b
    assert 0.0 <= a["stable_rate"] <= 1.0


def test_clear_tasks_are_stable_under_noise():
    out = probe_assignments(
        ["验证登录功能", "实现登录接口", "制定方案与路线"], runs=20, seed=3)
    assert out["stable_rate"] >= 0.9
    for t in out["tasks"]:
        assert t["stable_rate"] >= 0.8
