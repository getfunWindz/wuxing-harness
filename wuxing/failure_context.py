"""失败/恢复上下文（2026-11-20）：分类 + 已尝试 + 下一步。

模型在重试/恢复轮需要看到确定性失败上下文，而不是重新猜；
用户需要清晰后果。只注入文本，不改变失败裁决。
"""
from __future__ import annotations

from wuxing.prompt_i18n import FAILURE_CONTEXT_EN

_NEXT_STEPS = {
    "provider": "检查 provider/网络/密钥；可切换候选模型或稍后重试；"
                "不要重复完全相同的调用。",
    "budget": "减少探索，先产出最小可验收产物；避免重复读取同一文件。",
    "stalled": "更换策略：缩小目标、换工具、读取缺失依赖；不要重复上一动作。",
    "contract": "核对验收判据与产物路径；补齐缺失证据后再下结论。",
    "acceptance": "机械判据未满足：补齐判据路径或运行测试后再声称通过。",
    "tool": "检查工具参数、白名单与权限；修正参数后重试。",
    "param": "检查参数格式与必填项；按错误提示修正。",
    "unknown": "回顾错误信息，给出下一步最小动作；不要静默重试。",
}

_ERROR_LIMIT = 300


def next_step_for(failure_class, language: str = "zh") -> str:
    key = str(failure_class or "").strip().lower()
    if str(language or "zh") == "en":
        steps = FAILURE_CONTEXT_EN["next_steps"]
        return steps.get(key, steps["unknown"])
    return _NEXT_STEPS.get(key, _NEXT_STEPS["unknown"])


def build_failure_context(*, failure_class="", error="", attempts=0,
                          status="", source="", next_step="",
                          language: str = "zh") -> str:
    """构建模型可见的失败上下文（tail 注入；不含内部键）。

    language="en"（H1 Phase 2）：模型面英文标签/下一步；默认 zh 逐字节不变。
    机器标记与用户可见报告仍用中文调用点（session_transcript 不传 language）。
    """
    _en = str(language or "zh") == "en"
    key = str(failure_class or "").strip().lower()
    if key not in _NEXT_STEPS:
        key = "unknown"
    if _en:
        lines = [FAILURE_CONTEXT_EN["header"]]
        if source:
            lines.append(FAILURE_CONTEXT_EN["source"].format(source=source))
        lines.append(FAILURE_CONTEXT_EN["class"].format(value=key))
        if status:
            lines.append(FAILURE_CONTEXT_EN["status"].format(value=status))
        if attempts:
            lines.append(FAILURE_CONTEXT_EN["attempts"].format(
                value=int(attempts)))
        text = " ".join(str(error or "").split())
        if text:
            lines.append(FAILURE_CONTEXT_EN["reason"].format(
                value=text[:_ERROR_LIMIT]))
        lines.append(FAILURE_CONTEXT_EN["next"].format(
            value=str(next_step) if next_step
            else next_step_for(key, language="en")))
        return "\n".join(lines)
    lines = ["[失败上下文]"]
    if source:
        lines.append(f"来源：{source}")
    lines.append(f"分类：{key}")
    if status:
        lines.append(f"上次状态：{status}")
    if attempts:
        lines.append(f"已尝试：{int(attempts)} 次")
    text = " ".join(str(error or "").split())
    if text:
        lines.append(f"原因：{text[:_ERROR_LIMIT]}")
    lines.append("下一步：" + (str(next_step) if next_step else next_step_for(key)))
    return "\n".join(lines)


def last_failures_by_unit(units) -> dict:
    """state.units → {unit_id: {failure_class,error,status}}（仅未成功且含信息）。"""
    out: dict = {}
    for unit in units or ():
        if str(getattr(unit, "status", "")) == "ok":
            continue
        failure_class = str(getattr(unit, "failure_class", "") or "")
        error = str(getattr(unit, "error", "") or "")
        if not failure_class and not error:
            continue
        out[str(getattr(unit, "unit_id", ""))] = {
            "failure_class": failure_class,
            "error": error[:_ERROR_LIMIT],
            "status": str(getattr(unit, "status", "") or ""),
        }
    return out
