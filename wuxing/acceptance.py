"""验收判据统一门槛（2026-11-18 用户裁决）：verify 与 closure 共用同一 schema。

背景：verify 契约强但「可执行判据/证据」弱（历史 6–14 轮，模型可自报告完成）；
closure 需要 acceptance 但单元结果没有统一字段。本模块给出唯一判据集：

- `evidence_required` 必须来自封闭集合；
- 至少 1 条**机械可核**判据（`manual_review` 不算）；
- 全部判据有证据才 `pass`，否则 `unproven`（不得当 `ok`）；
- 数量上限 8（防判据通胀）。

阈值是本轮基线，A/B 后可调；不得以「模型说通过」替代证据。
"""
from __future__ import annotations

from wuxing.context_handoff import AcceptanceItem

# 证据类别（封闭集合；新增类别必须同步 verify 证据匹配与文档）
EVIDENCE_KINDS = frozenset({
    "file_exists",        # 路径存在
    "run_tests",          # 测试运行成功（run_tests 工具物证）
    "content_contains",   # 文件包含指定文本
    "command_exit_zero",  # 命令退出码 0
    "artifact_produced",  # 写工具产出
    "verify_verdict",     # verify 单元结论「通过」
    "manual_review",      # 人工确认（不得作为唯一通过依据）
})
# 机械可核证据（manual_review 不在内）
MECHANICAL_KINDS = EVIDENCE_KINDS - {"manual_review"}

MAX_ITEMS = 8


def validate_items(items) -> list:
    """返回错误列表（空 = 合法）；不接受非 AcceptanceItem 元素。"""
    if not isinstance(items, list):
        return ["acceptance 必须是 list"]
    errors: list = []
    if len(items) > MAX_ITEMS:
        errors.append(f"acceptance 数量超过上限 {MAX_ITEMS}")
    seen: set = set()
    for item in items:
        if not isinstance(item, AcceptanceItem):
            errors.append("acceptance 元素必须是 AcceptanceItem")
            continue
        item_id = str(item.id or "").strip()
        if not item_id:
            errors.append("acceptance id 不能为空")
        if not str(item.criterion or "").strip():
            errors.append(f"acceptance {item_id or '?'} criterion 不能为空")
        evidence = str(item.evidence_required or "")
        if evidence not in EVIDENCE_KINDS:
            errors.append(
                f"acceptance {item_id or '?'} evidence_required 非法：{evidence!r}"
                f"（允许：{'/'.join(sorted(EVIDENCE_KINDS))}）")
        if item_id and item_id in seen:
            errors.append(f"acceptance id 重复：{item_id}")
        seen.add(item_id)
    return errors


def derive_from_artifacts(artifacts, *, limit: int = MAX_ITEMS) -> list:
    """任务产物 → `file_exists` 判据（去重、保序）。"""
    paths: list = []
    for artifact in artifacts or ():
        path = str(getattr(artifact, "path", "") or "")
        if path and path not in paths:
            paths.append(path)
        if len(paths) >= limit:
            break
    return [AcceptanceItem(id=f"A{i}", criterion=f"产物存在：{path}",
                           evidence_required="file_exists")
            for i, path in enumerate(paths, start=1)]


def derive_from_units(units, *, limit: int = MAX_ITEMS) -> list:
    """verify 单元通过 → `verify_verdict` 判据（失败/未过不计入）。"""
    items: list = []
    for unit in units or ():
        if len(items) >= limit:
            break
        if str(getattr(unit, "domain_id", "")) != "verify":
            continue
        if str(getattr(unit, "status", "")) != "ok":
            continue
        if bool(getattr(unit, "verdict_fail", False)):
            continue
        unit_id = str(getattr(unit, "unit_id", "") or "")
        if not unit_id:
            continue
        items.append(AcceptanceItem(
            id=f"V{len(items) + 1}",
            criterion=f"verify 单元通过：{unit_id}",
            evidence_required="verify_verdict"))
    return items


def build_task_acceptance(artifacts, units, *,
                          limit: int = MAX_ITEMS) -> tuple:
    """任务收口判据：产物优先，verify 结论补位；返回 (items, derived)。"""
    items = derive_from_artifacts(artifacts, limit=limit)
    remaining = max(0, limit - len(items))
    if remaining:
        items.extend(derive_from_units(units, limit=remaining))
    return items, bool(items)


def derive_verify_acceptance(*, paths=(), require_run: bool = False,
                             limit: int = MAX_ITEMS) -> list:
    """verify 机械判据：待验路径存在 + （可选）测试运行成功。

    同一路径去重；无路径且未要求跑测试 → 空（由调用方决定是否降级/
    跳过，不嬽造判据）。
    """
    items: list = []
    seen: set = set()
    for raw in paths or ():
        path = str(raw or "").strip()
        if not path or path in seen:
            continue
        seen.add(path)
        items.append(AcceptanceItem(
            id=f"A{len(items) + 1}", criterion=f"产物存在：{path}",
            evidence_required="file_exists"))
        if len(items) >= limit:
            return items
    if require_run and len(items) < limit:
        items.append(AcceptanceItem(
            id=f"A{len(items) + 1}", criterion="测试运行通过",
            evidence_required="run_tests"))
    return items


def evaluate(items, evidence: dict) -> dict:
    """按证据裁决：`pass` 仅当全部判据有证据且至少 1 条机械判据。

    返回 {"verdict": "pass"|"unproven", "missing": [...], "reason": str}。
    """
    if not items:
        return {"verdict": "unproven", "missing": [], "reason": "no_acceptance"}
    missing = [str(item.id) for item in items
               if not bool((evidence or {}).get(str(item.id)))]
    if missing:
        return {"verdict": "unproven", "missing": missing,
                "reason": "missing_evidence"}
    if not any(str(item.evidence_required) in MECHANICAL_KINDS
               for item in items):
        return {"verdict": "unproven", "missing": [],
                "reason": "no_mechanical_evidence"}
    return {"verdict": "pass", "missing": [], "reason": ""}
