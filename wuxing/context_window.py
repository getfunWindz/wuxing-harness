"""上下文窗口解析（骨架分期 P1/F-4：自 engine.py 提取——消除反向互引）。

解析链（2026-11-14 模型预设）：显式值 → 厂商预设 → 配置表 → 默认兜底。
预设数据：wuxing/model_presets.py（官方/pi-ai 口径）。
使用方：engine（任务级窗口）、runner（单元装配）、context_preview（预览口径）。
"""
import logging

logger = logging.getLogger(__name__)


def resolve_context_window(spec, table=None, default=None, providers=None) -> int:
    """模型上下文窗口解析链：显式 → 用户配置表 → 预设 → 默认。

    用户配置表（model_context_windows）优先于厂商预设——自定义权不被预设覆盖。
    """
    from wuxing.model_presets import effective_settings

    pid = None
    name = ""
    explicit = None
    if isinstance(spec, str):
        if "/" in spec:
            pid, name = spec.split("/", 1)
        elif ":" in spec:
            pid, name = spec.split(":", 1)
        else:
            name = spec
    elif isinstance(spec, dict):
        name = str(spec.get("model", ""))
        pid = spec.get("provider") or spec.get("type")
        try:
            value = int(spec.get("context_window") or 0)
            explicit = value if value > 0 else None
        except (TypeError, ValueError):
            explicit = None
    if explicit:
        return explicit
    merged = dict(table or {})
    if name in merged:
        return int(merged[name])
    preset = effective_settings(name, str(pid) if pid else None)
    if preset["known"] and preset["context_window"]:
        return int(preset["context_window"])
    return int(default if default is not None else 200_000)
