"""artifact_index 打分：验收文本命中、依赖保底、默认最新优先不变。"""
from wuxing.artifact_index import rank_deliverables


class _Art:
    def __init__(self, path, kind=""):
        self.path, self.kind = path, kind


class _Ws:
    def __init__(self, items):
        self._items = items

    def manifest(self):
        return self._items


def test_default_is_newest_first():
    ws = _Ws([_Art("old.py", "code"), _Art("new.py", "code")])
    got = [p for p, _k in rank_deliverables(ws, limit=10)]
    assert got == ["new.py", "old.py"]


def test_scoring_prefers_acceptance_mention():
    ws = _Ws([_Art("noise.py", "code"), _Art("report.py", "code"),
              _Art("target.py", "code")])
    got = [p for p, _k in rank_deliverables(
        ws, limit=2, scoring_enabled=True,
        query_text="验收 target.py 的运行结果")]
    assert got[0] == "target.py"


def test_verify_paths_are_guaranteed():
    ws = _Ws([_Art("a.py"), _Art("b.py"), _Art("c.py")])
    got = [p for p, _k in rank_deliverables(
        ws, limit=2, scoring_enabled=True,
        query_text="无关", verify_paths=("c.py",))]
    assert "c.py" in got
