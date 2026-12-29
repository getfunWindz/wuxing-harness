"""TypeSafe Jev（System One）薄 adapter。

只做 pairwise `noul` 判断；不新增 SDK 依赖（用现有 requests）。
- 未启用 → `from_config` 返回 None（不构造、不联网）；
- 已启用但缺 key → `ArbiterConfigError`（明确提示，不静默降级成 mock）；
- 429/529 → 有界指数退避；400/401/413/415/422 → 不重试，抛 `ArbiterError`；
- 响应非法/概率越界 → 该问题 `fallback`（由调用方走机械规则）。
"""
from __future__ import annotations

import os
import time

import requests

from wuxing.arbiter.protocol import MergeDecision, _finite, decide_action


class ArbiterError(RuntimeError):
    pass


class ArbiterConfigError(ArbiterError):
    pass


class JevArbiter:
    def __init__(self, base_url, model, api_key, timeout_ms: int = 3000,
                 session=None, max_retries: int = 1,
                 backoff_s: float = 0.5):
        self.base_url = str(base_url).rstrip("/")
        self.model = str(model)
        self.api_key = str(api_key)
        self.timeout_s = max(0.1, float(timeout_ms) / 1000.0)
        self.session = session or requests.Session()
        self.max_retries = max(0, int(max_retries))
        self.backoff_s = max(0.0, float(backoff_s))

    @classmethod
    def from_config(cls, cfg, env=None):
        def get(key, default=None):
            if isinstance(cfg, dict):
                return cfg.get(key, default)
            return getattr(cfg, key, default)

        if not bool(get("arbiter_enabled", False)):
            return None
        name = str(get("arbiter_api_key_env", "TYPESAFE_API_KEY"))
        source = env if env is not None else os.environ
        key = str(source.get(name, "") or "")
        if not key:
            raise ArbiterConfigError(
                f"仲裁已启用但缺少 API key（环境变量 {name}）；"
                "请设置后重启，或关闭 arbiter_enabled。")
        return cls(get("arbiter_base_url", "https://api.typesafe.ai/v1"),
                   get("arbiter_model", "jev-1.14.0"), key,
                   timeout_ms=get("arbiter_timeout_ms", 3000))

    def _payload(self, questions, state: str) -> dict:
        qs = {}
        for q in questions:
            qs[q.pair_id] = {
                "type": "noul",
                "instructions": "这两个相邻工作块是否应合并为一个？只判断语义边界。",
                "criteria": {
                    "true": "同一交付物、同一执行者、同一验收面",
                    "false": "不同交付物或不同验收面",
                },
            }
        return {"model": self.model, "state": state, "questions": qs}

    def _post(self, payload):
        url = f"{self.base_url}/systemone"
        headers = {"Authorization": f"Bearer {self.api_key}",
                   "Content-Type": "application/json"}
        last = None
        for attempt in range(self.max_retries + 1):
            resp = self.session.post(url, json=payload, headers=headers,
                                     timeout=self.timeout_s)
            code = int(getattr(resp, "status_code", 0) or 0)
            if code == 200:
                return resp
            last = code
            if code not in (429, 529):
                raise ArbiterError(f"Jev HTTP {code}")
            if attempt < self.max_retries:
                time.sleep(self.backoff_s * (2 ** attempt))
        raise ArbiterError(f"Jev 限流/过载（最后状态 {last}）")

    def decide_merges(self, questions: list, state: str = "", **kwargs) -> list:
        if not questions:
            return []
        resp = self._post(self._payload(questions, state))
        try:
            answers = (resp.json() or {}).get("answers") or {}
        except ValueError as exc:
            raise ArbiterError("Jev 响应非 JSON") from exc
        out = []
        for q in questions:
            raw = answers.get(q.pair_id) or {}
            probability = (_finite(raw.get("noul"))
                           if isinstance(raw, dict) else None)
            if probability is None:
                out.append(MergeDecision(q.pair_id, 0.5, "fallback",
                                         source="invalid"))
            else:
                out.append(MergeDecision(q.pair_id, probability,
                                         decide_action(probability),
                                         source="jev"))
        return out
