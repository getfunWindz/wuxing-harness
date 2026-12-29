"""Rust LLM 协议层差分对照（Python ↔ Rust）：`crates/wuxing-llm` vs `wuxing/llm/`。

用法：
  python -m scripts.llm_parity          # 全量对拍（不一致 → 退出码 1）
  python -m scripts.llm_parity --verbose

调用面：mock / 文本协议 / requested_goal / OpenAI 兼容 + Responses + Anthropic + DeepSeek
请求载荷与响应解析 / SSE 流解析 / factory spec 解析 / presets / usage / router 确定性 /
sha256 / ToolCallingLlm。真 provider 不联网（Python 侧 fake `_http`；Rust 侧 scripted transport）。
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


# ───────────────────── Python 侧 fake HTTP ─────────────────────

class _Resp:
    def __init__(self, status: int, body: str):
        self.status_code = status
        self.text = body
        self._body = body
        self._data = None

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(
                f"HTTP {self.status_code}",
                response=type("_R", (), {"status_code": self.status_code})())

    def json(self):
        if self._data is None:
            self._data = json.loads(self._body)
        return self._data


class _HttpError(Exception):
    pass


class _StreamResp(_Resp):
    def __init__(self, status: int, body: str, lines: list):
        super().__init__(status, body)
        self._lines = lines

    def iter_lines(self):
        return iter(self._lines)


class FakeHttp:
    """按脚本依次回放响应；记录每次 post 的 url/headers/json/timeout。"""

    def __init__(self, script: list):
        self._script = list(script)
        self.requests: list = []

    def post(self, url, headers=None, json=None, timeout=None, stream=False, **kw):
        self.requests.append({
            "url": url,
            "headers": dict(headers or {}),
            "json": json,
            "timeout": float(timeout) if timeout is not None else None,
        })
        step = self._script.pop(0) if self._script else {"err": {"message": "no scripted response", "status": None}}
        if "ok" in step:
            status = int(step["ok"].get("status", 200))
            body = step["ok"].get("body", "")
            if stream and "lines" in step["ok"]:
                return _StreamResp(status, body, step["ok"]["lines"])
            return _Resp(status, body)
        err = step.get("err") or {}
        status = err.get("status")
        import requests
        if status is not None and err.get("message") == f"HTTP {status}":
            raise requests.HTTPError(
                f"HTTP {status}",
                response=type("_R", (), {"status_code": status})())
        raise requests.ConnectionError(err.get("message", "error"))


def _norm_reply(o) -> dict:
    from wuxing.llm.tool_results import ToolCallResult
    if isinstance(o, str):
        return {"kind": "text", "text": o}
    if isinstance(o, ToolCallResult):
        return {"kind": "tool_calls", "text": o.text, "tool_calls": o.tool_calls}
    return {"kind": "other", "value": str(o)}


def _non_tool_result(reply: dict) -> dict:
    return {"text": reply["text"], "tool_calls": reply.get("tool_calls", [])}


def _describe(p) -> dict:
    d = {
        "name": p.name(),
        "spec": p.spec(),
        "cache_capabilities": p.cache_capabilities(),
        "supports_native_tools": p.supports_native_tools(),
        "call_count": getattr(p, "call_count", 0),
    }
    cls = type(p).__name__
    if cls in ("OpenAIChatProvider", "DeepSeekLlmProvider"):
        d.update({
            "model": p.model,
            "base_url": p.base_url,
            "temperature": p._temperature,
            "reasoning_effort": getattr(p, "_reasoning_effort", None),
            "max_tokens": p._max_tokens,
            "context_window": p.context_window,
            "max_retries": p.max_retries,
            "timeout": p.timeout,
            "headers": dict(p._headers),
            "explicit": dict(p._explicit),
            "max_tokens_field": getattr(p, "_max_tokens_field", "max_tokens"),
            "credential_ref": getattr(p, "_credential_ref", None),
        })
    elif cls == "AnthropicProvider":
        d.update({
            "model": p.model,
            "base_url": p.base_url,
            "temperature": p._temperature,
            "max_tokens": p._max_tokens,
            "context_window": p.context_window,
            "max_retries": p.max_retries,
            "timeout": p.timeout,
            "headers": dict(p._headers),
            "explicit": dict(p._explicit),
            "credential_ref": getattr(p, "_credential_ref", None),
        })
    elif cls == "OpenAIResponsesProvider":
        d.update({
            "model": p.model,
            "base_url": p.base_url,
            "temperature": p._temperature,
            "reasoning_effort": getattr(p, "_reasoning_effort", None),
            "max_tokens": p._max_tokens,
            "context_window": p.context_window,
            "max_retries": p.max_retries,
            "timeout": p.timeout,
            "explicit": dict(p._explicit),
            "credential_ref": getattr(p, "_credential_ref", None),
            "stream_unsupported": bool(getattr(p, "_stream_unsupported", False)),
            "last_stream_error": getattr(p, "last_stream_error", ""),
        })
    return d


@contextlib.contextmanager
def _env_overlay(env: dict | None):
    """按 env map 覆盖 os.environ（缺失的已知 key 清空）；并 patch 凭据存储为 env-only。"""
    from wuxing import credentials
    from wuxing.llm import base as llm_base

    old_env = dict(os.environ)
    old_resolve = credentials.resolve
    old_sleep = llm_base.time.sleep
    try:
        known = ("OPENAI_API_KEY", "DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY",
                 "RESPONSES_API_KEY", "GLM_API_KEY", "MY_CUSTOM_KEY")
        for k in known:
            os.environ.pop(k, None)
        for k, v in (env or {}).items():
            os.environ[k] = str(v)
        credentials.resolve = lambda ref, allow_store=True: os.environ.get(ref)
        llm_base.time.sleep = lambda s: None  # 退避不真睡（只影响调用计数/序列）
        yield
    finally:
        os.environ.clear()
        os.environ.update(old_env)
        credentials.resolve = old_resolve
        llm_base.time.sleep = old_sleep


# ───────────────────── Python 侧调用实现 ─────────────────────

def _make_provider(kind: str, opts: dict, http):
    from wuxing.llm.anthropic import AnthropicProvider
    from wuxing.llm.deepseek import DeepSeekLlmProvider
    from wuxing.llm.openai import OpenAIChatProvider, OpenAIResponsesProvider
    kw = dict(opts or {})
    kw["_http"] = http
    ref = kw.pop("credential_ref", None)
    if kind == "openai":
        p = OpenAIChatProvider(**kw)
    elif kind == "deepseek":
        p = DeepSeekLlmProvider(**kw)
    elif kind == "anthropic":
        p = AnthropicProvider(**kw)
    elif kind == "responses":
        p = OpenAIResponsesProvider(**kw)
    else:
        raise ValueError(kind)
    if ref is not None:
        p._credential_ref = ref
    return p


def _py_provider_chat(args: dict) -> dict:
    kind = args["kind"]
    opts = args.get("options") or {}
    transport = args.get("transport") or {}
    http = FakeHttp(transport.get("script") or [])
    with _env_overlay(args.get("env")):
        p = _make_provider(kind, opts, http)
        if args.get("cache_key"):
            p._cache_key = args["cache_key"]
        out = {}
        if args.get("build_payload") is not None:
            bp = args["build_payload"]
            if kind in ("openai", "deepseek"):
                out["build_payload"] = p.build_payload(
                    bp.get("prefix_parts") or [], tools=bp.get("tools"))
            else:
                out["build_payload"] = None
        if args.get("chat") is not None:
            chat = args["chat"]
            messages = chat.get("messages") or []
            tools = chat.get("tools")
            try:
                reply = p.chat(messages, tools=tools)
                out["reply"] = _norm_reply(reply)
                out["error"] = None
            except Exception as exc:
                out["reply"] = None
                out["error"] = str(exc)
                resp = getattr(exc, "response", None)
                out["error_status"] = (getattr(resp, "status_code", None)
                                       or getattr(exc, "status_code", None))
            out["call_count"] = p.call_count
            out["usage_history"] = [dict(u) for u in p.usage_history]
            out["reasoning"] = p._take_reasoning() if hasattr(p, "_take_reasoning") else ""
            out["requests"] = http.requests
        out["describe"] = _describe(p)
        return out


def _py_anthropic_helpers(args: dict) -> dict:
    from wuxing.llm.anthropic import AnthropicProvider
    op = args["op"]
    if op == "to_tools":
        return {"tools": AnthropicProvider._to_anthropic_tools(args.get("tools") or [])}
    if op == "last_message_cache":
        payload = json.loads(json.dumps(args.get("payload") or {}))
        AnthropicProvider._with_last_message_cache(payload)
        return {"payload": payload}
    if op == "build_prefix":
        p = AnthropicProvider(api_key="x", _http=FakeHttp([]))
        return {"prefix": p.build_messages_prefix(
            args.get("system_parts") or [], None)}
    if op == "parse_content":
        return {"reply": _norm_reply(AnthropicProvider._parse_content(
            args.get("blocks") or []))}
    raise ValueError(op)


def _py_responses_stream(args: dict) -> dict:
    from wuxing.llm.openai import OpenAIResponsesProvider
    lines = args.get("lines") or []
    http = FakeHttp([{"ok": {"status": 200, "body": "", "lines": lines}}])
    opts = dict(args.get("options") or {})
    opts["_http"] = http
    with _env_overlay(args.get("env")):
        p = OpenAIResponsesProvider(**opts)
        emitted = []
        reply = p.chat_stream([{"role": "user", "content": "x"}], None,
                              on_delta=lambda kind, text: emitted.append([kind, text]))
        return {
            "reply": _norm_reply(reply),
            "call_count": p.call_count,
            "usage_history": [dict(u) for u in p.usage_history],
            "reasoning": p._take_reasoning(),
            "last_stream_error": p.last_stream_error,
            "describe": _describe(p),
            "emitted": emitted,
        }


def _py_factory_create(args: dict) -> dict:
    from wuxing.llm.factory import create_provider
    with _env_overlay(args.get("env")):
        try:
            p = create_provider(
                args.get("spec"),
                max_retries=args.get("max_retries"),
                timeout=args.get("timeout"),
                providers=args.get("providers") or {},
            )
            return {"describe": _describe(p), "name": p.name(), "spec": p.spec()}
        except Exception as exc:
            return {"error": str(exc)}


def _py_factory_resolve_key(args: dict) -> dict:
    from wuxing.llm.factory import resolve_api_key_for
    with _env_overlay(args.get("env")):
        try:
            key = resolve_api_key_for(args.get("spec"),
                                      args.get("providers") or {})
            return {"key": key}
        except Exception as exc:
            return {"error": str(exc)}


def _py_router_for_domain(args: dict) -> dict:
    from wuxing.llm.router import ModelRouter
    with _env_overlay(args.get("env")):
        try:
            r = ModelRouter(args.get("spec") or {},
                            max_retries=args.get("max_retries"),
                            timeout=args.get("timeout"),
                            providers=args.get("providers") or {})
            p = r.for_domain(args.get("domain", "_default"),
                             candidate_index=args.get("candidate_index", 0))
            return {"describe": _describe(p),
                    "candidate_count": r.candidate_count(args.get("domain", "_default"))}
        except Exception as exc:
            return {"error": str(exc)}


def _py_presets(args: dict) -> dict:
    from wuxing import model_presets as mp
    catalog = args.get("catalog")
    op = args.get("op", "lookup")
    if op == "lookup":
        return {"preset": mp.lookup(args.get("model") or "",
                                    args.get("provider_id"), catalog)}
    if op == "lookup_many":
        return {"results": [mp.lookup(q[0], q[1], catalog)
                            for q in (args.get("queries") or [])]}
    if op == "effective":
        return {"settings": mp.effective_settings(
            args.get("model") or "", args.get("provider_id"),
            args.get("overrides") or {}, catalog)}
    if op == "middle_effort":
        return {"value": mp.middle_effort(args.get("efforts") or [])}
    if op == "clamp_effort":
        return {"value": mp.clamp_effort(args.get("efforts") or [],
                                         args.get("requested") or "")}
    raise ValueError(op)


def _py_usage(args: dict) -> dict:
    from wuxing.usage_tracker import UsageTracker, band_of, miss_reason, split_calls
    op = args["op"]
    records = args.get("records") or []
    if op == "aggregate":
        return {"value": UsageTracker.aggregate(records)}
    if op == "split_calls":
        return {"value": split_calls(records)}
    if op == "band_of":
        return {"value": band_of(args.get("ratio"))}
    if op == "miss_reason":
        return {"value": miss_reason(args.get("record"), bool(args.get("is_first")))}
    if op == "normalize":
        from wuxing.llm.base import BaseLlmProvider

        class _P(BaseLlmProvider):
            def name(self):
                return "p"

            def chat(self, messages, tools=None):
                return "x"

        p = _P(max_retries=0)
        p._record_usage(args.get("usage"))
        return {"value": p.usage_history[-1]}
    raise ValueError(op)


def _py_router_fns(args: dict) -> dict:
    from wuxing.llm.brain import case_success_rate
    from wuxing.llm.router import _wheel, strong_evidence
    op = args["op"]
    if op == "case_success_rate":
        return {"value": case_success_rate(args["case"])}
    if op == "strong_evidence":
        return {"value": strong_evidence(args["case"])}
    if op == "wheel":
        weights, picked = _wheel(args.get("hits") or [],
                                 args.get("candidates") or [])
        return {"weights": weights, "picked": picked}
    raise ValueError(op)


def _py_mock_chat(args: dict) -> dict:
    from wuxing.llm.mock import MockLlmProvider
    p = MockLlmProvider()
    reply = p.chat(args.get("messages") or [], None)
    return {
        "reply": _norm_reply(reply),
        "call_count": p.call_count,
        "usage_history": [dict(u) for u in p.usage_history],
        "describe": _describe(p),
    }


def _py_parse_toolcall(args: dict) -> dict:
    from wuxing.llm.tool_client import ToolCallingLlm
    r = ToolCallingLlm._parse_text(None, args.get("raw", ""))
    return {"result": {"text": r.text, "tool_calls": r.tool_calls}}


def _py_infer_schema(args: dict) -> dict:
    from wuxing.llm.tool_client import ToolCallingLlm
    return {"tools": ToolCallingLlm._infer_schema(args.get("tools") or [])}


def _py_text_fallback(args: dict) -> dict:
    from wuxing.llm.tool_client import ToolCallingLlm

    class _Cap:
        def __init__(self):
            self.messages = None

        def name(self):
            return "cap"

        def chat(self, messages, tools=None):
            self.messages = messages
            return ""

    cap = _Cap()
    llm = ToolCallingLlm(cap, lambda: args.get("tools") or [])
    llm._chat_text_fallback(args.get("messages") or [])
    return {"messages": cap.messages}


def _py_goal(args: dict) -> dict:
    from wuxing.completion import requested_goal
    return {"extensions": requested_goal(args.get("text") or "")["extensions"]}


def _py_toolcalling_chat(args: dict) -> dict:
    from wuxing.llm.mock import MockLlmProvider
    from wuxing.llm.tool_client import ToolCallingLlm
    llm = ToolCallingLlm(MockLlmProvider(), lambda: args.get("tools_desc") or [])
    res = llm.chat(args.get("messages") or [])
    return {
        "result": {"text": res.text, "tool_calls": res.tool_calls},
        "call_count": llm.call_count,
        "name": llm.name(),
        "spec": llm.spec(),
    }


def _py_sha256(args: dict) -> dict:
    import hashlib
    return {"hex": hashlib.sha256((args.get("text") or "").encode("utf-8")).hexdigest()}


_PY_DISPATCH = {
    "mock_chat": _py_mock_chat,
    "parse_toolcall": _py_parse_toolcall,
    "infer_schema": _py_infer_schema,
    "text_fallback_messages": _py_text_fallback,
    "requested_goal_extensions": _py_goal,
    "provider_chat": _py_provider_chat,
    "anthropic_helpers": _py_anthropic_helpers,
    "responses_stream": _py_responses_stream,
    "factory_create": _py_factory_create,
    "factory_resolve_key": _py_factory_resolve_key,
    "router_for_domain": _py_router_for_domain,
    "presets": _py_presets,
    "usage": _py_usage,
    "router_fns": _py_router_fns,
    "sha256": _py_sha256,
    "toolcalling_chat": _py_toolcalling_chat,
}


# ───────────────────── parity 调用集 ─────────────────────

def _openai_chat_ok(content="hi-oa", **extra):
    msg = {"role": "assistant", "content": content}
    msg.update(extra)
    return {"ok": {"status": 200, "body": json.dumps({"choices": [{"message": msg}]})}}


def build_calls() -> list:
    calls: list = []

    def add(name, args):
        calls.append({"id": len(calls), "call": name, "args": args})

    # ── mock ──
    add("mock_chat", {"messages": [{"role": "user", "content": "为写一篇请假邮件制定方案"}]})
    add("mock_chat", {"messages": [{"role": "user", "content": "plan:写一篇请假邮件"}]})
    add("mock_chat", {"messages": [{"role": "user", "content": "域：execute 建一个网页计算器 index.html"}]})
    add("mock_chat", {"messages": [{"role": "user", "content": "域：execute 写一个项目 README.md 文档"}]})
    add("mock_chat", {"messages": [{"role": "user", "content": "execute: 输出一个 PDF 报告"}]})
    add("mock_chat", {"messages": [{"role": "system", "content": "域：plan 规划"}, {"role": "user", "content": "x"}]})
    add("mock_chat", {"messages": [{"role": "user", "content": "verify: 评审 待验产物路径：out/final.md 其它"}]})
    add("mock_chat", {"messages": [{"role": "user", "content": "域：verify 请评审"}]})
    add("mock_chat", {"messages": [{"role": "user", "content": "随便聊两句"}]})
    add("mock_chat", {"messages": [{"role": "system", "content": "execute: 上下文"}, {"role": "user", "content": "目标：做网站"}]})

    # ── 文本协议 ──
    for raw in [
        "TOOLCALL:read_file path=a.txt limit=5\n其余文本",
        "第一行\nTOOLCALL:write_file path=out/x.md content=hello\n第三行",
        "TOOLCALL:demo a=1 a=2 b=ok",
        "  TOOLCALL:demo k=v  ",
        "TOOLCALL:no_kv_here",
        "无工具调用",
        "TOOLCALL:demo a= spaced=1",
        "",
    ]:
        add("parse_toolcall", {"raw": raw})
    add("infer_schema", {"tools": [
        {"name": "read_file", "description": "读", "input_schema": {"type": "object"}},
        {"name": "no_desc"},
    ]})
    add("text_fallback_messages", {
        "messages": [{"role": "user", "content": "x"}],
        "tools": [{"name": "read_file", "description": "读", "input_schema": {"type": "object"}}],
    })
    for text in [
        "建一个网页计算器 index.html",
        "写一个项目 README.md 文档",
        "生成一个宣传视频",
        "做一个表格统计销售",
        "输出 PDF",
        "无扩展名的任务",
        "把数据导出为 report.csv，并截图 cover.png",
    ]:
        add("requested_goal_extensions", {"text": text})

    # ── sha256 ──
    for text in ["", "abc", "a|b|c", "长文本" * 10]:
        add("sha256", {"text": text})

    # ── usage ──
    recs = [
        {"input": 100, "output": 10, "cache_read": 80, "cache_write": 0},
        {"input": 50, "output": 5, "cache_read": 10, "cache_write": 2,
         "cache_miss": 40, "reasoning_tokens": 3},
    ]
    add("usage", {"op": "aggregate", "records": recs})
    add("usage", {"op": "split_calls", "records": recs})
    add("usage", {"op": "aggregate", "records": []})
    for ratio in [0.0, 0.5, 0.7, 0.79, 0.8, 1.0, None]:
        add("usage", {"op": "band_of", "ratio": ratio})
    for rec, first in [(recs[0], True), (recs[0], False), (recs[1], True),
                       ({"input": 0}, True), ({"input": 100, "cache_read": 90}, False)]:
        add("usage", {"op": "miss_reason", "record": rec, "is_first": first})
    for raw in [None, {"input": "12", "output": 3, "cache_read": None, "cache_write": "0"},
                {"input": 5, "cache_miss": "7", "reasoning_tokens": "x"},
                {"input": 1.9, "output": True}]:
        add("usage", {"op": "normalize", "usage": raw})

    # ── presets ──
    add("presets", {"op": "lookup", "model": "claude-sonnet-4-5"})
    add("presets", {"op": "lookup", "model": "deepseek-chat"})
    add("presets", {"op": "lookup", "model": "vendor/glm-5.1"})
    add("presets", {"op": "lookup", "model": "totally-unknown-model"})
    add("presets", {"op": "lookup", "model": "mimo-v2", "provider_id": "p1"})
    add("presets", {"op": "effective", "model": "deepseek-chat"})
    add("presets", {"op": "effective", "model": "claude-sonnet-4-5",
                    "overrides": {"reasoning_effort": "high", "max_tokens": 1234}})
    add("presets", {"op": "effective", "model": "glm-5.1",
                    "overrides": {"temperature": 0.7}})
    add("presets", {"op": "effective", "model": "unknown-x"})
    add("presets", {"op": "middle_effort", "efforts": ["low", "high", "max"]})
    add("presets", {"op": "middle_effort", "efforts": ["xhigh", "max"]})
    add("presets", {"op": "middle_effort", "efforts": ["none", "low"]})
    add("presets", {"op": "middle_effort", "efforts": []})
    add("presets", {"op": "clamp_effort", "efforts": ["low", "high", "max"], "requested": "medium"})
    add("presets", {"op": "clamp_effort", "efforts": ["high", "max"], "requested": "low"})
    add("presets", {"op": "clamp_effort", "efforts": ["low", "high"], "requested": "max"})
    add("presets", {"op": "clamp_effort", "efforts": ["high"], "requested": "bogus"})
    add("presets", {"op": "clamp_effort", "efforts": [], "requested": "high"})
    # 全量预设模型 × pattern 对拍（lookup_many）
    cat = json.loads((REPO_ROOT / "wuxing" / "resources" / "model_presets.json")
                     .read_text(encoding="utf-8"))
    queries = [[m, None] for m in sorted((cat.get("models") or {}).keys())]
    queries += [[m, None] for m in [
        "deepseek-chat", "deepseek-reasoner", "glm-5", "glm-5.9", "glm-4.6",
        "glm-4.5-air", "kimi-k2-0905", "mimo-7b", "minimax-m3", "minimax-m2.5",
        "claude-sonnet-4-5", "qwen-max", "unknown-zzz", "", "DeepSeek-Chat",
    ]]
    add("presets", {"op": "lookup_many", "queries": queries})
    # 自定义目录：provider 精确/fallback
    custom_cat = {
        "version": 1, "defaults": {}, "models": {"m-exact": {"context_window": 1000},
                                                 "m-merge": {"context_window": 2000, "max_tokens": 100}},
        "providers": {"p1": {"models": {"m-merge": {"max_tokens": 500, "temperature": 0.2}},
                             "fallback": {"context_window": 4096, "max_tokens_field": "max_completion_tokens"}}},
        "patterns": [{"match": "^m-p-", "preset": {"context_window": 777}}],
    }
    for model, pid in [("m-exact", None), ("m-merge", "p1"), ("m-p-1", None),
                       ("m-exact", "p1"), ("m-other", "p1"), ("m-other", None)]:
        add("presets", {"op": "lookup", "model": model, "provider_id": pid,
                        "catalog": custom_cat})
    add("presets", {"op": "effective", "model": "m-merge", "provider_id": "p1",
                    "overrides": {}, "catalog": custom_cat})

    # ── router 纯函数 ──
    for case in [
        {"attempts": 4, "success_count": 3}, {"attempts": 5, "success_count": 4},
        {"attempts": 2, "success": True}, {"attempts": 0, "success": True},
        {"attempts": 3, "success_count": 0, "similarity": 0.9},
    ]:
        add("router_fns", {"op": "case_success_rate", "case": case})
    for case in [
        {"similarity": 0.7, "attempts": 5, "success_count": 4},
        {"similarity": 0.69, "attempts": 5, "success_count": 5},
        {"similarity": 0.9, "attempts": 5, "success_count": 3},
        {"similarity": 0.9, "attempts": 0},
    ]:
        add("router_fns", {"op": "strong_evidence", "case": case})
    add("router_fns", {"op": "wheel", "hits": [
        {"similarity": 0.8, "attempts": 5, "success_count": 4, "spec": "openai:gpt-4o"},
        {"similarity": 0.5, "attempts": 2, "success_count": 1, "model": "deepseek:deepseek-chat"},
    ], "candidates": ["openai:gpt-4o", "mock"]})

    # ── toolcalling wrapper ──
    add("toolcalling_chat", {"messages": [{"role": "user", "content": "域：plan 规划"}],
                             "tools_desc": [{"name": "write_artifact", "description": "d", "input_schema": {"type": "object"}}]})
    add("toolcalling_chat", {"messages": [{"role": "user", "content": "随便"}], "tools_desc": []})

    # ── OpenAI 兼容：请求/解析/usage/reasoning/retry ──
    base_opts = {"model": "gpt-test", "base_url": "https://api.example.com/v1",
                 "api_key": "k", "temperature": 0.2}
    oai_ok = _openai_chat_ok("hi-oa")
    add("provider_chat", {"kind": "openai", "options": base_opts,
                          "transport": {"script": [oai_ok]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None}})
    # tools + reasoning + usage + cache fields
    oai_rich = {"ok": {"status": 200, "body": json.dumps({
        "choices": [{"message": {
            "content": "带工具",
            "reasoning_content": "先想一步",
            "tool_calls": [{"function": {"name": "read_file", "arguments": "{\"path\": \"a.txt\"}"}},
                           {"function": {"name": "bad", "arguments": "not-json"}}],
        }}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20,
                  "prompt_tokens_details": {"cached_tokens": 60},
                  "completion_tokens_details": {"reasoning_tokens": 5}},
    })}}
    tools_payload = [{"type": "function", "function": {"name": "read_file", "description": "d",
                                                       "parameters": {"type": "object"}}}]
    add("provider_chat", {"kind": "openai", "options": base_opts,
                          "transport": {"script": [oai_rich]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": tools_payload}})
    # DeepSeek 风格 usage（prompt_cache_hit/miss 顶层）
    oai_ds = {"ok": {"status": 200, "body": json.dumps({
        "choices": [{"message": {"content": "ds", "reasoning": "r2"}}],
        "usage": {"prompt_tokens": 90, "completion_tokens": 9,
                  "prompt_cache_hit_tokens": 30},
    })}}
    add("provider_chat", {"kind": "openai", "options": {**base_opts, "temperature": None},
                          "transport": {"script": [oai_ds]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None}})
    # 重试：第 1 次网络错 → 第 2 次成功（温度递增）
    add("provider_chat", {"kind": "openai", "options": {**base_opts, "temperature": 0.1, "max_retries": 2},
                          "transport": {"script": [{"err": {"message": "boom", "status": None}}, _openai_chat_ok("retry-ok")]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None}})
    # 非重试 4xx：401 不重试
    add("provider_chat", {"kind": "openai", "options": {**base_opts, "max_retries": 3},
                          "transport": {"script": [{"err": {"message": "HTTP 401", "status": 401}}, _openai_chat_ok("never")]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None}})
    # HTTP 500 重试耗尽
    add("provider_chat", {"kind": "openai", "options": {**base_opts, "max_retries": 1},
                          "transport": {"script": [{"ok": {"status": 500, "body": "err"}}, {"ok": {"status": 500, "body": "err"}}]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None}})
    # 缺 key（无 fake transport 检查只在 factory 场景；此处 fake transport 不报错）
    add("provider_chat", {"kind": "openai", "options": {**base_opts, "api_key": ""},
                          "transport": {"script": [_openai_chat_ok("nokey-ok")]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None}})
    # cache_key 透传（clamp 64）+ build_payload
    add("provider_chat", {"kind": "openai",
                          "options": {**base_opts, "headers": {"X-Custom": "1"}},
                          "cache_key": "k" * 70,
                          "transport": {"script": [_openai_chat_ok("ck")]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None},
                          "build_payload": {"prefix_parts": ["sys", "tools"], "tools": None}})
    # spec() 形态
    add("provider_chat", {"kind": "openai", "options": {"model": "gpt-4o", "api_key": "k"},
                          "transport": {"script": []}})
    add("provider_chat", {"kind": "openai", "options": {"model": "gpt-4o", "api_key": "k",
                                                        "base_url": "https://api.openai.com/v1",
                                                        "credential_ref": "MY_CUSTOM_KEY",
                                                        "explicit": {"max_tokens": 999}},
                          "transport": {"script": []}})

    # ── DeepSeek ──
    ds_opts = {"model": "deepseek-chat", "base_url": "https://api.deepseek.com", "api_key": "dk"}
    add("provider_chat", {"kind": "deepseek", "options": ds_opts,
                          "transport": {"script": [oai_ok]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None},
                          "build_payload": {"prefix_parts": ["a", "b"], "tools": None}})
    add("provider_chat", {"kind": "deepseek", "options": {**ds_opts, "headers": {"UA": "x"},
                                                          "explicit": {"temperature": 0.0}},
                          "transport": {"script": []}})
    # env key 优先级（DeepSeek 优先 DEEPSEEK_API_KEY）经 factory：
    with_env = {"DEEPSEEK_API_KEY": "ds-env", "OPENAI_API_KEY": "oa-env"}
    add("factory_create", {"spec": "deepseek:deepseek-chat", "env": with_env})
    add("factory_create", {"spec": "openai:gpt-4o", "env": with_env})

    # ── Anthropic ──
    anth_opts = {"model": "claude-sonnet-4-5", "api_key": "ak"}
    anth_resp = {"ok": {"status": 200, "body": json.dumps({
        "content": [{"type": "text", "text": "你好"},
                    {"type": "tool_use", "name": "read_file", "input": {"path": "a"}}],
        "usage": {"input_tokens": 10, "output_tokens": 5,
                  "cache_read_input_tokens": 20, "cache_creation_input_tokens": 3},
    })}}
    add("provider_chat", {"kind": "anthropic", "options": anth_opts,
                          "transport": {"script": [anth_resp]},
                          "chat": {"messages": [{"role": "system", "content": "系统A"},
                                                {"role": "system", "content": "系统B"},
                                                {"role": "user", "content": "你好"}],
                                   "tools": tools_payload}})
    add("provider_chat", {"kind": "anthropic", "options": {**anth_opts, "temperature": 0.5, "max_tokens": 1024},
                          "transport": {"script": [{"ok": {"status": 200, "body": json.dumps({
                              "content": [{"type": "text", "text": "p"}], "usage": {}})}}]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None}})
    # 200 非 JSON
    add("provider_chat", {"kind": "anthropic", "options": {**anth_opts, "max_retries": 0},
                          "transport": {"script": [{"ok": {"status": 200, "body": "<html>err</html>"}}]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None}})
    # 401 不重试
    add("provider_chat", {"kind": "anthropic", "options": {**anth_opts, "max_retries": 3},
                          "transport": {"script": [{"err": {"message": "HTTP 401", "status": 401}}]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None}})
    add("anthropic_helpers", {"op": "to_tools", "tools": tools_payload})
    add("anthropic_helpers", {"op": "to_tools", "tools": [
        {"name": "a", "description": "d", "input_schema": {"type": "object"}}]})
    add("anthropic_helpers", {"op": "last_message_cache", "payload": {
        "model": "m", "messages": [{"role": "user", "content": "hi"}]}})
    add("anthropic_helpers", {"op": "last_message_cache", "payload": {
        "model": "m", "messages": [{"role": "user", "content": [{"type": "text", "text": "a"},
                                                                 {"type": "tool_result", "tool_use_id": "1", "content": "r"}]}]}})
    add("anthropic_helpers", {"op": "last_message_cache", "payload": {
        "model": "m", "messages": [{"role": "user", "content": [{"type": "image", "source": {}}]},
                                   {"role": "assistant", "content": "x"}]}})
    add("anthropic_helpers", {"op": "build_prefix", "system_parts": ["A", "B"]})
    add("anthropic_helpers", {"op": "parse_content", "blocks": [
        {"type": "text", "text": "a"}, {"type": "text", "text": "b"}]})
    add("anthropic_helpers", {"op": "parse_content", "blocks": [
        {"type": "text", "text": "a"}, {"type": "tool_use", "name": "t", "input": {"x": 1}}]})

    # ── Responses ──
    resp_opts = {"model": "gpt-4o-mini", "api_key": "rk"}
    add("provider_chat", {"kind": "responses", "options": resp_opts,
                          "transport": {"script": [{"ok": {"status": 200, "body": json.dumps({
                              "output": [{"content": [{"type": "output_text", "text": "resp-ok"}]}]})}}]},
                          "chat": {"messages": [{"role": "system", "content": "sys1"},
                                                {"role": "system", "content": "sys2"},
                                                {"role": "user", "content": "x"}],
                                   "tools": None}})
    add("provider_chat", {"kind": "responses",
                          "options": {**resp_opts, "temperature": 0.3, "reasoning_effort": "high",
                                      "max_tokens": 2048, "explicit": {"reasoning_effort": "high"}},
                          "cache_key": "c" * 70,
                          "transport": {"script": [{"ok": {"status": 200, "body": json.dumps({
                              "output": [
                                  {"type": "reasoning", "summary": [{"type": "summary_text", "text": "先分析需求"}]},
                                  {"type": "function_call", "name": "write_file",
                                   "arguments": "{\"path\": \"a.txt\"}"},
                                  {"type": "message", "content": [{"type": "output_text", "text": "我来写文件"}]},
                              ],
                              "usage": {"input_tokens": 1000, "output_tokens": 50,
                                        "input_tokens_details": {"cached_tokens": 800},
                                        "output_tokens_details": {"reasoning_tokens": 30}},
                          })}}]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": tools_payload}})
    # DeepSeek reasoning_text 形状 + 空响应
    add("provider_chat", {"kind": "responses", "options": resp_opts,
                          "transport": {"script": [{"ok": {"status": 200, "body": json.dumps({
                              "output": [
                                  {"type": "reasoning", "content": [{"type": "reasoning_text", "text": "深度思考"}]},
                                  {"type": "message", "content": [{"type": "output_text", "text": "ok"}]},
                              ]})}}]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None}})
    add("provider_chat", {"kind": "responses", "options": resp_opts,
                          "transport": {"script": [{"ok": {"status": 200, "body": json.dumps({"output": []})}}]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None}})
    # 500 重试无退避
    add("provider_chat", {"kind": "responses", "options": {**resp_opts, "max_retries": 1},
                          "transport": {"script": [{"ok": {"status": 500, "body": "e"}},
                                                   {"ok": {"status": 200, "body": json.dumps({
                                                       "output": [{"content": [{"type": "output_text", "text": "after-retry"}]}]})}}]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None}})
    add("provider_chat", {"kind": "responses", "options": {**resp_opts, "max_retries": 1},
                          "transport": {"script": [{"ok": {"status": 502, "body": "e"}},
                                                   {"ok": {"status": 503, "body": "e"}}]},
                          "chat": {"messages": [{"role": "user", "content": "x"}], "tools": None}})
    # spec 形态
    add("provider_chat", {"kind": "responses", "options": {"model": "gpt-4o-mini", "api_key": "rk"},
                          "transport": {"script": []}})
    add("provider_chat", {"kind": "responses", "options": {"model": "gpt-4o", "api_key": "rk",
                                                           "base_url": "https://proxy/v1",
                                                           "explicit": {"max_tokens": 77}},
                          "transport": {"script": []}})

    # ── Responses SSE 流解析 ──
    sse_1 = [
        "",
        ": ping",
        "event: response.reasoning_text.delta",
        "data: " + json.dumps({"type": "response.reasoning_text.delta", "delta": "先"}),
        "data: " + json.dumps({"type": "response.reasoning_text.delta", "delta": "想"}),
        "data: " + json.dumps({"type": "response.output_text.delta", "item_id": "i1", "delta": "你"}),
        "data: " + json.dumps({"type": "response.output_text.delta", "item_id": "i1", "delta": "好"}),
        "data: " + json.dumps({"type": "response.output_text.delta", "item_id": "i2", "delta": "!"}),
        "data: " + json.dumps({"type": "response.function_call_arguments.delta", "item_id": "fc1", "delta": "{\"a\":"}),
        "data: " + json.dumps({"type": "response.function_call_arguments.delta", "item_id": "fc1", "delta": "1}"}),
        "data: " + json.dumps({"type": "response.output_item.done", "item": {"type": "function_call", "id": "fc1", "name": "read_file"}}),
        "data: " + json.dumps({"type": "response.completed", "response": {
            "output": [], "usage": {"input_tokens": 100, "output_tokens": 20,
                                     "input_tokens_details": {"cached_tokens": 50},
                                     "output_tokens_details": {"reasoning_tokens": 4}}}}),
        "data: [DONE]",
    ]
    add("responses_stream", {"options": resp_opts, "lines": sse_1})
    # completed-only 兜底（无增量）
    sse_2 = [
        "data: " + json.dumps({"type": "response.completed", "response": {
            "output": [
                {"type": "reasoning", "summary": [{"text": "完成态推理"}]},
                {"type": "function_call", "name": "write_file", "arguments": "{\"path\": \"b\"}"},
                {"type": "message", "content": [{"type": "output_text", "text": "兜底文本"}]},
            ],
            "usage": {"input_tokens": 10, "output_tokens": 2}}}),
    ]
    add("responses_stream", {"options": resp_opts, "lines": sse_2})
    # failed 事件 → last_stream_error
    sse_3 = [
        "data: " + json.dumps({"type": "response.failed", "response": {"error": {"message": "上游失败"}}}),
    ]
    add("responses_stream", {"options": resp_opts, "lines": sse_3})
    # 无任何有效事件 → (empty response)
    add("responses_stream", {"options": resp_opts, "lines": ["data: not-json", ""]})

    # ── factory ──
    env_all = {"OPENAI_API_KEY": "oa-key", "DEEPSEEK_API_KEY": "ds-key",
               "ANTHROPIC_API_KEY": "an-key", "MY_CUSTOM_KEY": "custom-key"}
    add("factory_create", {"spec": "mock", "env": env_all})
    add("factory_create", {"spec": "deepseek:deepseek-chat", "env": env_all})
    add("factory_create", {"spec": "openai:gpt-4o", "env": env_all})
    add("factory_create", {"spec": "responses:gpt-4o-mini", "env": env_all})
    add("factory_create", {"spec": "anthropic:claude-sonnet-4-5", "env": env_all})
    add("factory_create", {"spec": "openai:gpt-4o", "env": {}})
    add("factory_create", {"spec": "responses:gpt-4o-mini", "env": {}})
    add("factory_create", {"spec": {"type": "openai", "model": "gpt-4o",
                                    "base_url": "https://x/v1",
                                    "api_key_env": "MY_CUSTOM_KEY"}, "env": env_all})
    add("factory_create", {"spec": {"type": "openai", "model": "gpt-4o",
                                    "credential_ref": ""}, "env": env_all})
    add("factory_create", {"spec": {"type": "openai", "model": "gpt-4o",
                                    "api_key": "direct", "temperature": 0.4,
                                    "max_tokens": 321, "max_tokens_field": "max_completion_tokens",
                                    "context_window": 128000, "reasoning_effort": "low"},
                           "env": env_all})
    add("factory_create", {"spec": {"type": "anthropic", "model": "claude-sonnet-4-5",
                                    "headers": {"X-A": "1"}, "max_tokens": 2000,
                                    "timeout": 12.5}, "env": env_all})
    add("factory_create", {"spec": {"type": "deepseek", "model": "deepseek-reasoner",
                                    "timeout": "bad"}, "env": env_all})
    add("factory_create", {"spec": {"type": "deepseek", "model": "deepseek-reasoner",
                                    "timeout": -1}, "env": env_all})
    add("factory_create", {"spec": {"type": "openai", "model": "gpt-4o",
                                    "provider": "missing-provider"}, "env": env_all})
    add("factory_create", {"spec": {"type": "nope", "model": "x"}, "env": env_all})
    add("factory_create", {"spec": "bad-spec-no-colon", "env": env_all})
    # provider 引用展开 + heal credentials_ref
    providers = {
        "myprov": {"type": "openai", "base_url": "https://api.example.com/v1",
                   "display_name": "My", "models": {"gpt-4o": {}},
                   "credential_refs": ["MY_CUSTOM_KEY"]},
        "glm": {"type": "openai", "base_url": "https://glm.example/v1",
                "credential_ref": "MY_CUSTOM_KEY"},
    }
    add("factory_create", {"spec": "myprov/gpt-4o", "env": env_all, "providers": providers})
    add("factory_create", {"spec": {"provider": "glm", "model": "glm-4.6"},
                           "env": env_all, "providers": providers})
    add("factory_create", {"spec": {"type": "openai", "model": "gpt-4o",
                                    "base_url": "https://glm.example/v1"},
                           "env": env_all, "providers": providers})
    add("factory_create", {"spec": {"provider": "nope", "model": "x"},
                           "env": env_all, "providers": providers})
    add("factory_create", {"spec": "openai:gpt-4o", "env": env_all,
                           "max_retries": 1, "timeout": 7.5})
    # resolve_api_key_for
    add("factory_resolve_key", {"spec": "openai:gpt-4o", "env": env_all})
    add("factory_resolve_key", {"spec": "deepseek:deepseek-chat", "env": env_all})
    add("factory_resolve_key", {"spec": "mock", "env": env_all})
    add("factory_resolve_key", {"spec": "anthropic:claude-sonnet-4-5", "env": {}})
    add("factory_resolve_key", {"spec": {"type": "openai", "model": "x",
                                         "api_key_env": "MY_CUSTOM_KEY"}, "env": env_all})
    add("factory_resolve_key", {"spec": {"type": "openai", "model": "x",
                                         "credential_ref": ""}, "env": env_all})

    # ── router 确定性路径 ──
    add("router_for_domain", {"spec": {"execute": "openai:gpt-4o", "_default": "mock"},
                              "domain": "execute", "env": env_all})
    add("router_for_domain", {"spec": {"execute": "openai:gpt-4o", "_default": "mock"},
                              "domain": "other", "env": env_all})
    add("router_for_domain", {"spec": {"verify": ["deepseek:deepseek-chat", "anthropic:claude-sonnet-4-5"],
                                       "_default": "mock"},
                              "domain": "verify", "candidate_index": 1, "env": env_all})
    add("router_for_domain", {"spec": {"verify": ["deepseek:deepseek-chat", "anthropic:claude-sonnet-4-5"],
                                       "_default": "mock"},
                              "domain": "verify", "candidate_index": 9, "env": env_all})
    add("router_for_domain", {"spec": {}, "domain": "_default", "env": env_all})
    add("router_for_domain", {"spec": {"plan": "mock"}, "domain": "plan",
                              "max_retries": 2, "timeout": 9.0, "env": env_all})

    return calls


# ───────────────────── 运行与对比 ─────────────────────

def _ascii_target_dir() -> str:
    env = os.environ.get("CARGO_TARGET_DIR", "").strip()
    if env and env.isascii():
        return env
    return tempfile.mkdtemp(prefix="wuxing-llm-parity-target-")


def _cargo_env(target_dir: str) -> dict:
    env = dict(os.environ)
    env["CARGO_TARGET_DIR"] = target_dir
    return env


def _build_bin(target_dir: str) -> pathlib.Path:
    proc = subprocess.run(
        ["cargo", "build", "--offline", "--manifest-path",
         str(REPO_ROOT / "crates" / "Cargo.toml"),
         "-p", "wuxing-llm", "--bin", "wuxing-llm"],
        cwd=str(REPO_ROOT), env=_cargo_env(target_dir), capture_output=True,
        text=True, encoding="utf-8", errors="replace", check=False)
    if proc.returncode != 0:
        raise RuntimeError("cargo build 失败：\n" + proc.stdout[-2000:] + proc.stderr[-2000:])
    name = "wuxing-llm.exe" if os.name == "nt" else "wuxing-llm"
    return pathlib.Path(target_dir) / "debug" / name


def run_parity(target_dir: str | None = None) -> list:
    """逐调用对拍；返回差异列表（空 = 全量一致）。"""
    target_dir = target_dir or _ascii_target_dir()
    binary = _build_bin(target_dir)
    calls = build_calls()
    payload = "\n".join(json.dumps(c, ensure_ascii=False) for c in calls) + "\n"
    proc = subprocess.run(
        [str(binary)], input=payload, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=600, check=False)
    if proc.returncode != 0:
        raise RuntimeError("wuxing-llm runner 失败：\n" + proc.stderr[-2000:])
    rust_out = {}
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        rust_out[row["id"]] = row["out"]

    diffs = []
    for c in calls:
        py = _PY_DISPATCH[c["call"]](c["args"])
        py_norm = json.loads(json.dumps(py, ensure_ascii=False, default=str))
        rs = rust_out.get(c["id"])
        if py_norm != rs:
            diffs.append({
                "id": c["id"], "call": c["call"],
                "expected": py_norm, "got": rs,
            })
    return diffs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)
    diffs = run_parity()
    total = len(build_calls())
    if diffs:
        print(f"[llm_parity] 不一致 {len(diffs)}/{total}")
        for d in diffs[: (10 if not args.verbose else len(diffs))]:
            print(json.dumps(d, ensure_ascii=False)[:1200])
        return 1
    print(f"[llm_parity] OK：{total} 个调用一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
