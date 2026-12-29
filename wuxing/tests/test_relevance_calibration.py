"""校准脚本：折叠 → 四臂指标（小夹具）。"""
from scripts.relevance_calibration import run_arm, summarize


def _rows():
    return [
        {"seq": 1, "kind": "task", "text": "实现 a.py 并测试"},
        {"seq": 2, "kind": "unit_start", "unit_id": "F-1", "domain": "execute",
         "goal": "写 a.py"},
        {"seq": 3, "kind": "message",
         "message": {"role": "user", "content": "产物：a.py\n完成"}},
        {"seq": 4, "kind": "unit_start", "unit_id": "F-2", "domain": "verify",
         "goal": "验证 a.py"},
        {"seq": 5, "kind": "message",
         "message": {"role": "user", "content": "测试通过"}},
    ]


def test_four_arms_run_and_metric_shape():
    out = {}
    for arm in ("chrono", "recency", "lex", "full"):
        out[arm] = run_arm(_rows(), arm=arm, fold_at=2, budget=200)
    rows = summarize(out)
    assert set(rows[0]) == {"arm", "recall", "chars", "dup"}
