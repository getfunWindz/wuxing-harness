"""MockLlmProvider：确定性（P1 闭环；P4 换成 DeepSeek 实现，接口不变）。

P0 T3：输出带物证（写/读工具调用）——域契约硬化后纯文本不再通过 execute/verify。
"""
import re

from wuxing.llm.base import BaseLlmProvider
from wuxing.llm.tool_results import ToolCallResult


class MockLlmProvider(BaseLlmProvider):
    def spec(self) -> str:
        return "mock"  # 默认 name()="MockLlmProvider" 不可回构

    def supports_native_tools(self) -> bool:
        return False  # mock 输出文本（TOOLCALL 行解析路径——文本协议兜底）

    def chat(self, messages, tools: list | None = None):
        self.call_count += 1
        # P1 T1：调用记录（usage 未知 → 全 0 条目——调用计数口径一致）
        self._record_usage(None)
        # P0 闭环：messages 已历史化——全量拼接检测（system 域标记 或 旧 user 前缀）
        # P0 T3：mock 输出带物证（写/读工具调用）——域契约硬化后纯文本不再能通过
        text = " ".join(m.get("content", "") for m in messages)
        system = " ".join(str(m.get("content") or "") for m in messages
                          if m.get("role") == "system")
        # 域身份优先看 system；纯文本测试（无域标记）回退全量文本
        _marks = ("域：plan", "域：execute", "域：verify",
                  "plan:", "execute:", "verify:")
        scope = system if any(k in system for k in _marks) else text
        if "域：plan" in scope or "plan:" in scope:
            return ToolCallResult(
                text=("实施工作流：\n- 工作流：docs——方案产物与文档（mock 契约）\n"
                      "方案：1. 收集信息 2. 产出内容 3. 校验\n验收标准：内容完整"),
                tool_calls=[{"name": "write_artifact", "arguments": {
                    "path": "mock-plan.md", "kind": "plan",
                    "content": ("实施工作流：\n- 工作流：docs——方案产物与文档\n"
                                "方案内容：1. 收集信息 2. 产出内容 3. 校验")}}])
        if "域：execute" in scope or "execute:" in scope:
            calls = [{"name": "write_artifact", "arguments": {
                "path": "mock-result.md", "kind": "result",
                "content": "执行成果：已完成"}}]
            # 2026-12-10：完成真实性门要求目标扩展名产物；mock 也产出
            # 任务请求的类型（否则网站/视频类任务会被门正确判失败，
            # 但那是 mock 不完整，不是机制回归）。
            try:
                from wuxing import completion
                # 任务文本通常是第一条短 user 消息（技能索引/目标块更长或带标记）
                users = [str(m.get("content") or "") for m in messages
                         if m.get("role") == "user"]
                task_src = next(
                    (c for c in users
                     if c and len(c) <= 300
                     and not c.startswith(("[", "目标：", "本碎片"))),
                    text)
                goal = completion.requested_goal(task_src, since=0)
            except Exception:
                goal = {"extensions": []}
            for ext in (goal.get("extensions") or [])[:2]:
                if ext == "md":
                    continue  # 已有 mock-result.md；避免重复
                calls.append({"name": "write_artifact", "arguments": {
                    "path": f"mock-goal.{ext}", "kind": "result",
                    "content": "mock goal artifact"}})
            return ToolCallResult(text="执行成果：已完成。产物：result.md",
                                  tool_calls=calls)
        if "域：verify" in scope or "verify:" in scope:
            # 2026-12-10：优先读提示词里的待验路径（引擎注入的依赖产物），
            # 避免 mock 固定读 mock-result.md 在单 execute 形状下读空。
            m = re.search(r"待验产物路径：(\S+)", text)
            dep = "mock-result.md"
            if m and m.group(1).strip():
                dep = m.group(1).strip().split()[0]
            return ToolCallResult(
                text="评审结论：通过。理由：产物满足验收标准",
                tool_calls=[{"name": "read_dependency",
                             "arguments": {"path": dep}}])
        return "（mock 响应）已处理：" + text[:50]
