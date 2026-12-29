"""任务产物聚合（骨架分期 P5：自 engine.py 提取——中性共享模块）。

2026-12-10 P1：TaskResult.artifacts 只暴露用户面产物——过滤 `.wuxing/`
与内部契约类型（plan/result/verdict/acceptance/design）；内部报告仍保留在
unit.artifacts/deliverables 与 workspace manifest，供 verify/恢复读取。


来源：`wuxing/engine.py`（2026-10-06 迁移；函数体逐字节保持）。
理由：`_run_design_round` 迁 `engine_session` 后仍需本函数（mixin 禁 import engine）——
落中性模块供 engine / engine_session 共用（F-4 共享工具先例）。
"""


_INTERNAL_KINDS = frozenset({"plan", "result", "verdict", "acceptance", "design"})


def result_artifacts(units) -> list:
    """任务产物清单 = 契约产物 + 单元真实交付物（去重保序）。

    2026-10-01 真机修复（用户反馈「只生产了报告没有生成网站本身」）：
    模型用 write_file 写出真实交付物（index.html/src/* 等），但此前只把
    write_artifact 的契约文件计入 TaskResult.artifacts——UI/报告只看到
    F-*-result.md 等报告文件。现把单元 deliverables（写工具真实产物）一并
    汇总（同一路径保留首个——契约产物优先）。
    """
    from wuxing.protocols import Artifact

    def _is_internal(a) -> bool:
        path = str(getattr(a, "path", "") or "").replace("\\", "/")
        if path.startswith(".wuxing/"):
            return True
        return str(getattr(a, "kind", "") or "") in _INTERNAL_KINDS

    out: list = []
    seen: set[str] = set()
    internal_paths: set[str] = set()
    for u in units or []:
        for a in (getattr(u, "artifacts", None) or []):
            path = str(getattr(a, "path", "") or "")
            if _is_internal(a):
                internal_paths.add(path.replace("\\", "/"))
            if path and path not in seen and not _is_internal(a):
                seen.add(path)
                out.append(a)
    for u in units or []:
        for p in (getattr(u, "deliverables", None) or []):
            text = str(p or "")
            if not text or text in seen:
                continue
            norm = text.replace("\\", "/")
            if norm.startswith(".wuxing/") or norm in internal_paths:
                continue
            seen.add(text)
            out.append(Artifact(path=text, kind="",
                                producer_unit=str(getattr(u, "unit_id", "") or "")))
    return out
