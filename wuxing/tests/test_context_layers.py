"""批6 收尾（2026-11-29）：ContextPipeline 层内容渲染（纯函数）。"""
from __future__ import annotations

from wuxing.closure import build_closure
from wuxing.context_handoff import AcceptanceItem
from wuxing.context_layers import (
    build_artifact_index_message,
    build_handoff_message,
    render_manifest_message,
    select_latest_closure,
    strip_closure_contract,
)
from wuxing.context_manifest import build_manifest


def _closure(session_id="s1", task_id="T-1", intent="完成登录"):
    return build_closure(
        task_id=task_id, phase="task", intent=intent,
        constraints=["不改数据库"],
        acceptance=[AcceptanceItem(id="A1", criterion="登录成功",
                                   evidence_required="file_exists")],
        artifacts=[{"path": "auth.py", "kind": "code"}],
        open_questions=["token 过期策略？"], depth="shallow",
        session_id=session_id)


def test_handoff_message_carries_structured_contract_only():
    text = build_handoff_message(_closure())
    assert text.startswith("[任务交接]")
    assert "验收：A1 登录成功（证据：file_exists）" in text
    assert "产物：auth.py（code）" in text
    assert "未决：token 过期策略？" in text
    # 意图/约束留在 closure 叙述，避免重复注入
    assert "完成登录" not in text
    assert "不改数据库" not in text


def test_handoff_message_empty_returns_none():
    empty = build_closure(task_id="T", phase="task", intent="x",
                          depth="none", session_id="s1")
    assert build_handoff_message(empty) is None


def test_handoff_message_includes_assumptions():
    closure = build_closure(
        task_id="T", phase="task", intent="x", assumptions=["假设 A"],
        acceptance=[AcceptanceItem(id="A1", criterion="c",
                                   evidence_required="file_exists")],
        depth="shallow", session_id="s1")
    assert "假设：假设 A" in build_handoff_message(closure)


def test_strip_closure_contract_only_matching_latest():
    # 生产路径：engine 追加 closure 时不带 lineage，`_t1_kind` 可能为空；
    # 以 `_closure_id` 作为权威匹配键。
    msgs = [
        {"role": "assistant", "_closure_id": "c-old",
         "content": "[任务收口 c-old]\n意图：旧\n验收：A1 x"},
        {"role": "assistant", "_closure_id": "c1",
         "content": "[任务收口 c1]\n意图：新\n验收：A1 y\n产物：a.py\n"
                    "未决：q\n冲突：1 项"},
        {"role": "user", "_t1_kind": "user_turn", "content": "验收：不是 closure"},
    ]
    out = strip_closure_contract(msgs, "c1")
    assert "验收：" not in out[1]["content"]
    assert "产物：" not in out[1]["content"]
    assert "未决：" not in out[1]["content"]
    assert "意图：新" in out[1]["content"]
    assert "冲突：1 项" in out[1]["content"]
    assert out[0]["content"].endswith("验收：A1 x")   # 非最新不删
    assert out[2]["content"] == "验收：不是 closure"  # 非 closure 不删


def test_strip_closure_contract_noop_without_id():
    msgs = [{"role": "assistant", "_closure_id": "c1",
             "content": "验收：A1"}]
    assert strip_closure_contract(msgs, "") == tuple(msgs)


def test_select_latest_closure_filters_session():
    rows = [{"closure_id": "c2", "session_id": "s1"},
            {"closure_id": "c1", "session_id": "s2"}]
    assert select_latest_closure(rows, "s1")["closure_id"] == "c2"
    assert select_latest_closure(rows, "s9") is None
    assert select_latest_closure(rows, "") is None
    assert select_latest_closure([], "s1") is None


def test_artifact_index_message_dedupes_and_limits():
    text = build_artifact_index_message(
        [("a.py", "code"), ("b.py", "code")],
        exclude={"a.py"}, limit=10)
    assert text.startswith("[产物索引]")
    assert "a.py" not in text
    assert "- b.py（code）" in text
    assert build_artifact_index_message([], exclude=set()) is None
    assert build_artifact_index_message([("a.py", "code")], limit=0) is None


def test_artifact_index_message_accepts_bare_paths():
    text = build_artifact_index_message(["a.py"])
    assert "- a.py" in text
    assert "（" not in text.splitlines()[-1]


def test_manifest_message_reuses_render():
    man = build_manifest(task_id="t1", profile="verify",
                         layer_sizes={"system": 10, "t1": 20},
                         omitted=(), prefix_fp="fp")
    text = render_manifest_message(man)
    assert text.startswith("[上下文清单]")
    assert "看到：" in text
    assert "取回：" in text
