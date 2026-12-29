"""简单任务快速路径（2026-11-20 速度批次）：跳过冗余 plan。

适用（保守）：
- 仅 execute 一个单元 → 不补 plan；
- plan + 单个 execute（execute 只依赖 plan）→ 丢弃 plan，执行碎片 deps 清空；
- 出现 verify/user、多个 execute、或跨域依赖 → 不适用（走原流程）。

只做结构裁剪，不改变单元内容；调用方负责 trace/回退。
"""
from __future__ import annotations


def plan_skip_candidate(frags: list, *, skip_verify: bool = False):
    """返回 (new_frags, dropped_ids) 或 None（不适用）。

    skip_verify=True 时额外允许 plan+verify+单一 execute（verify 只依赖
    plan/execute），并丢弃 verify；默认 False（质量优先）。
    """
    if not frags:
        return None
    allowed = ({"plan", "execute", "verify"} if skip_verify
               else {"plan", "execute"})
    domains = {str(f.get("domain") or "") for f in frags}
    if not domains <= allowed:
        return None
    executes = [f for f in frags if f.get("domain") == "execute"]
    plans = [f for f in frags if f.get("domain") == "plan"]
    verifies = [f for f in frags if f.get("domain") == "verify"]
    if len(executes) != 1:
        return None
    execute = executes[0]
    plan_ids = {str(f.get("fragment_id") or "") for f in plans}
    deps = [str(dep) for dep in (execute.get("deps") or [])]
    if any(dep not in plan_ids for dep in deps):
        return None
    dropped = set(plan_ids)
    if verifies:
        if not skip_verify or len(verifies) != 1:
            return None
        verify = verifies[0]
        execute_id = str(execute.get("fragment_id") or "")
        verify_deps = [str(dep) for dep in (verify.get("deps") or [])]
        if any(dep not in (plan_ids | {execute_id}) for dep in verify_deps):
            return None
        dropped.add(str(verify.get("fragment_id") or ""))
    trimmed = dict(execute)
    trimmed["deps"] = []
    return [trimmed], sorted(x for x in dropped if x)
