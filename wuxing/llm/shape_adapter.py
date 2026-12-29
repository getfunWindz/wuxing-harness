"""默认模型的形状化适配（2026-09-19 用户裁决）。

真实形状化使用**用户配置的默认模型**（`cfg.llm`）——非域级路由、非供应商专用
（此前硬编码 DeepSeek）。做法：把引擎 provider（工厂统一构造，任意供应商类型）
适配进 golden_ratio 的 LLMClient 协议——基类 DeepSeekLLM 的四个方法
（shape_task/merge_nodes/rebalance_suggest/score_keys）只依赖 `_chat` 的 JSON 契约，
本适配仅覆写 `_chat` 委托 `provider.chat`。

真测修复（2026-09-25 · REAL-1）：引擎 provider（无 tools 路径）直接返回 **str**——
此前只认 `.text`/dict → 取词为空 → `json.loads("")` 失败 → 真实形状化必然降级 mock。
现接受 str / 对象 `.text` / dict `content|text`，并容错 ```json 围栏与前后说明文字。
"""
import json
import re

from golden_ratio.realllm import SHAPE_SYSTEM_PROMPT, DeepSeekLLM

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)
_MAX_SHAPE_ATTEMPTS = 3


def _response_text(resp) -> str:
    """provider 返回形态 → 文本（str / 对象 .text / dict content|text）。"""
    if isinstance(resp, str):
        return resp
    text = getattr(resp, "text", None)
    if text is None and isinstance(resp, dict):
        text = resp.get("content") or resp.get("text") or ""
    return str(text or "")


def _json_payload(text: str) -> str:
    """抽取 JSON 载荷：剥 ``` 围栏；有前后说明文字时取首尾括号段。"""
    s = str(text or "").strip()
    m = _FENCE_RE.search(s)
    if m:
        return m.group(1).strip()
    if s and not s.startswith(("{", "[")):
        start = next((i for i, ch in enumerate(s) if ch in "{["), -1)
        if start >= 0:
            end = max(s.rfind("}"), s.rfind("]"))
            if end > start:
                return s[start:end + 1]
    return s


class DefaultModelShapeLlm(DeepSeekLLM):
    """引擎默认 provider → golden_ratio 形状化客户端（4 方法沿用基类）。"""

    def __init__(self, provider, model_name: str = "default"):
        super().__init__(model=str(model_name or "default"),
                         api_key="engine-provider")
        self._provider = provider

    def _chat(self, messages, json_mode=True, temperature=0.0):
        """委托引擎 provider；输出契约与基类一致（解析后的 JSON）。

        注：json_mode/temperature 不当前透传（provider.chat 无对应参数）——
        基类 `_chat_with_retry` 的重试多样性在适配层不生效（已知限制）。
        """
        resp = self._provider.chat(messages)
        return json.loads(_json_payload(_response_text(resp)))

    def _call_text(self, messages) -> str:
        """单次调用并计账（与基类 _chat_with_retry 的 call_count 口径一致）。"""
        self.call_count += 1
        return _response_text(self._provider.chat(messages))

    def shape_task(self, task_text):
        """形状化 + 结构仲裁：机械修复孤立根，仍非法则带错误反馈重试。

        MiMo 实测（2026-12-06）：JSON 可解析但偶发漏边（孤立节点）——旧路径
        直接抛到引擎兜底。这里先用 `repair_dag` 机械补边（零额外调用），
        不可修复时把校验错误回传给模型重试，最多 `_MAX_SHAPE_ATTEMPTS` 次。
        """
        from golden_ratio.validate import repair_dag, validate_shape_output

        base = [{"role": "system", "content": SHAPE_SYSTEM_PROMPT},
                {"role": "user", "content": task_text}]
        messages = base
        last_error = ""
        for _attempt in range(_MAX_SHAPE_ATTEMPTS):
            text = self._call_text(messages)
            try:
                raw = json.loads(_json_payload(text))
            except (json.JSONDecodeError, TypeError, ValueError) as exc:
                last_error = f"输出无法解析为 JSON: {exc}"
                messages = base + [
                    {"role": "assistant", "content": text[:4000] or "(空输出)"},
                    {"role": "user", "content": (
                        "上次输出无法解析为 JSON。请只输出严格 JSON："
                        "不要 Markdown 围栏、不要前后说明；格式为 "
                        '{"nodes": [...], "edges": [["上游id", "下游id"], ...]}。')},
                ]
                continue
            if not isinstance(raw, dict):
                last_error = "根节点必须是 JSON 对象"
                messages = base + [
                    {"role": "assistant", "content": text[:4000]},
                    {"role": "user", "content": (
                        "上次输出根节点不是 JSON 对象。请输出 "
                        '{"nodes": [...], "edges": [...]}。')},
                ]
                continue
            ok, norm, errs = validate_shape_output(raw)
            if ok:
                return norm
            # 机械修复：孤立根挂前驱（不引入环；合法即返回，不耗额外调用）
            try:
                nodes, edges, changed = repair_dag(raw)
            except Exception:
                changed = False
            if changed:
                repaired = {"nodes": nodes, "edges": edges}
                if "total_size" in raw:
                    repaired["total_size"] = raw.get("total_size")
                ok2, norm2, errs2 = validate_shape_output(repaired)
                if ok2:
                    return norm2
                errs = errs2 or errs
            last_error = "；".join(str(e) for e in errs[:3])
            messages = base + [
                {"role": "assistant", "content": text[:4000]},
                {"role": "user", "content": (
                    f"上次输出不合法：{last_error}。请重新输出完整 JSON"
                    "（无 Markdown、无解释），确保：节点 id 为字符串且唯一；"
                    "除根节点外每个节点至少有一条上游边（edges 必须覆盖所有非根节点）；"
                    "无环、无孤立节点。")},
            ]
        raise ValueError(
            f"形状化输出 {_MAX_SHAPE_ATTEMPTS} 次均非法: {last_error}")
