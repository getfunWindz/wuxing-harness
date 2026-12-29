from wuxing.real_test import PROFILES
from wuxing.session_pool import extract_dirs


def test_natural_profiles_shape():
    for name in ("natural_repo", "natural_mixed"):
        p = PROFILES[name]
        assert len(p["turns"]) == 8
        assert all(t["kind"] == "static" for t in p["turns"])


def test_natural_repo_has_path_mentions_but_no_explicit_tags():
    turns = [t["text"] for t in PROFILES["natural_repo"]["turns"]]
    keyed = [t for t in turns if extract_dirs(t)]
    assert len(keyed) == 8
    assert all("工作流：" not in t and "workstream:" not in t for t in turns)


def test_natural_mixed_has_both_keyed_and_unkeyed():
    turns = [t["text"] for t in PROFILES["natural_mixed"]["turns"]]
    keyed = sum(1 for t in turns if extract_dirs(t))
    # 4 轮提到路径；其中「docs/」只有目录尾斜杠，不产生键 → 可提取键 3 轮。
    assert keyed == 3
    assert any("docs/" in t for t in turns)
