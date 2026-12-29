"""SharedContext 打分：失败保底、路径相关优先、默认行为不变。"""
from wuxing.shared_context import SharedContext


class _Res:
    def __init__(self, uid, status="ok", fc="", deliv=()):
        self.unit_id, self.domain_id, self.status = uid, "execute", status
        self.failure_class, self.deliverables, self.artifacts = fc, list(deliv), []
        self.logs = []


def test_default_keeps_insertion_order_head_truncation():
    sc = SharedContext(max_chars=120)
    sc.record(_Res("F-1", deliv=("a.py",)), "k1")
    sc.record(_Res("F-2", deliv=("b.py",)), "k2")
    text = sc.for_next("F-3")
    assert "F-1" in text       # 旧行为：保旧丢新


def test_scoring_prefers_path_match_and_keeps_failed():
    sc = SharedContext(max_chars=200, scoring_enabled=True)
    sc.record(_Res("F-1", deliv=("a.py",)), "k1")
    sc.record(_Res("F-2", deliv=("b.py",)), "k2")
    sc.record(_Res("F-3", status="failed", fc="provider",
                   deliv=("c.py",)), "k3")
    text = sc.for_next("F-9", query_text="修改 b.py",
                       deliverables=("b.py",), now_round=5)
    assert "F-2" in text and "F-3" in text


def test_max_chars_still_enforced():
    sc = SharedContext(max_chars=60, scoring_enabled=True)
    sc.record(_Res("F-1", deliv=("a.py",)), "k1")
    assert len(sc.for_next("F-9", query_text="a.py",
                           deliverables=("a.py",))) <= 60


def test_tiny_cap_keeps_top_block_instead_of_empty():
    sc = SharedContext(max_chars=10, scoring_enabled=True)
    sc.record(_Res("F-1", deliv=("a.py",)), "k1")
    text = sc.for_next("F-9", query_text="a.py", deliverables=("a.py",))
    assert text and "F-1" in text


def test_record_stores_deps_and_domain():
    sc = SharedContext()
    sc.record(_Res("F-1", deliv=("a.py",)), "k1",
              deps=(), domain="plan")
    rec = sc._records[-1]
    assert rec["deps"] == ()
    assert rec["domain"] == "plan"


def test_dependency_unit_is_pinned_under_tight_cap():
    sc = SharedContext(max_chars=40, scoring_enabled=True)
    sc.record(_Res("F-1", deliv=("a.py",)), "k1", domain="execute")
    sc.record(_Res("F-2", deliv=("b.py",)), "k2", domain="execute")
    text = sc.for_next("F-9", query_text="无关查询",
                       deliverables=(), deps=("F-1",))
    assert "F-1" in text


class _BadWs:
    def read(self, path):
        raise UnicodeDecodeError("utf-8", b"\xe3", 0, 1, "bad")


def test_binary_artifact_does_not_drop_record():
    sc = SharedContext()
    sc.record(_Res("F-1", deliv=("img.png",)), "k1", ws=_BadWs())
    assert sc._records and sc._records[-1]["deliverable_analysis"] == ""


def test_referenced_path_producer_is_pinned_under_tight_cap():
    sc = SharedContext(max_chars=40, scoring_enabled=True)
    sc.record(_Res("F-1", deliv=("a.py",)), "k1", domain="execute")
    sc.record(_Res("F-2", deliv=("b.py",)), "k2", domain="execute")
    text = sc.for_next("F-9", query_text="无关",
                       referenced_paths=("a.py",))
    assert "F-1" in text
