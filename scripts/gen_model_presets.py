"""生成 wuxing/resources/model_presets.json（离线工具，不参与运行时）。

用法：
  python scripts/gen_model_presets.py --source real_test/model_catalog/pi_ai_models.json \
      --out wuxing/resources/model_presets.json

数据来源：pi 0.87.1 自带 pi-ai 目录（models.dev 口径）+ 人工官方补录。
缺官方数据的模型仍由 pi 目录提供，`source` 标注为 `pi-ai`，不声称官方核验。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

# WUXING provider id → pi-ai catalog 键（顺序即优先级：先写入者优先）
PROVIDER_MAP = {
    "deepseek": ["DEEPSEEK_MODELS"],
    "moonshot": ["MOONSHOTAI_CN_MODELS", "KIMI_CODING_MODELS"],
    "zhipu": ["ZAI_MODELS", "ZAI_CODING_CN_MODELS"],
    "xiaomi": ["XIAOMI_MODELS"],
    "minimax": ["MINIMAX_CN_MODELS"],
    "anthropic": ["ANTHROPIC_MODELS"],
    "openai": ["OPENAI_MODELS"],
    "google": ["GOOGLE_MODELS"],
    "xai": ["XAI_MODELS"],
    "mistral": ["MISTRAL_MODELS"],
    "groq": ["GROQ_MODELS"],
    "cerebras": ["CEREBRAS_MODELS"],
    "together": ["TOGETHER_MODELS"],
    "fireworks": ["FIREWORKS_MODELS"],
    "nvidia": ["NVIDIA_MODELS"],
    "baseten": ["BASETEN_MODELS"],
    "openrouter": ["OPENROUTER_MODELS"],
}

# pi openai-completions defaultCompat 口径（provider 级）
MAX_TOKENS_FIELD = {
    "deepseek": "max_tokens",
    "moonshot": "max_tokens",
    "zhipu": "max_tokens",
    "xiaomi": "max_completion_tokens",
    "minimax": "max_completion_tokens",
    "openai": "max_completion_tokens",
    "google": "max_completion_tokens",
    "xai": "max_completion_tokens",
    "mistral": "max_completion_tokens",
    "groq": "max_completion_tokens",
    "cerebras": "max_completion_tokens",
    "together": "max_completion_tokens",
    "fireworks": "max_completion_tokens",
    "nvidia": "max_completion_tokens",
    "baseten": "max_completion_tokens",
    "openrouter": "max_completion_tokens",
    "anthropic": "max_tokens",
}

# 人工官方补录（2026-11-14 抓取）：数值与 pi 目录一致时仍以官方 URL 标注来源
OFFICIAL = {
    "deepseek": {
        "source": "official:https://api-docs.deepseek.com/quick_start/pricing",
        "models": {"deepseek-flash", "deepseek-v4-pro"},
        "numbers": {"context_window": 1_000_000, "max_tokens": 384_000},
    },
    "zhipu": {
        "source": "official:https://docs.bigmodel.cn/cn/guide/start/model-overview",
        "models": {"glm-5.2", "glm-5.3", "glm-5.3-flash", "glm-5.3-highspeed",
                   "glm-5.2-highspeed"},
        "numbers": {"context_window": 1_000_000, "max_tokens": 131_072},
    },
}

# 中转站常见 id 的族级兜底（官方/pi 精确 id 未命中时）
PATTERNS = [
    {"match": r"^deepseek-(chat|reasoner|v3|v4)",
     "name": "DeepSeek 历史/兼容 id",
     "preset": {"context_window": 1_000_000, "max_tokens": 384_000,
                "max_tokens_field": "max_tokens",
                "efforts": ["low", "high", "max"],
                "source": "official:api-docs.deepseek.com", "checked": "2026-11-14"}},
    {"match": r"^glm-5(\.[0-9]+)?(-|$)",
     "name": "GLM-5 系列",
     "preset": {"context_window": 1_000_000, "max_tokens": 131_072,
                "max_tokens_field": "max_tokens",
                "efforts": ["low", "high", "max"],
                "source": "official:docs.bigmodel.cn", "checked": "2026-11-14"}},
    {"match": r"^glm-4\.6",
     "name": "GLM-4.6",
     "preset": {"context_window": 200_000, "max_tokens": 131_072,
                "max_tokens_field": "max_tokens", "efforts": [],
                "source": "official:docs.bigmodel.cn", "checked": "2026-11-14"}},
    {"match": r"^glm-4\.5",
     "name": "GLM-4.5",
     "preset": {"context_window": 128_000, "max_tokens": 98_304,
                "max_tokens_field": "max_tokens", "efforts": [],
                "source": "official:docs.bigmodel.cn", "checked": "2026-11-14"}},
    {"match": r"^kimi-k2",
     "name": "Kimi K2 系列",
     "preset": {"context_window": 262_144, "max_tokens": 262_144,
                "max_tokens_field": "max_tokens", "efforts": [],
                "source": "pi-ai", "checked": "2026-11-14"}},
    {"match": r"^mimo-",
     "name": "MiMo 系列",
     "preset": {"context_window": 1_048_576, "max_tokens": 131_072,
                "max_tokens_field": "max_completion_tokens", "efforts": [],
                "source": "pi-ai", "checked": "2026-11-14"}},
    {"match": r"^minimax-m3",
     "name": "MiniMax M3",
     "preset": {"context_window": 1_048_576, "max_tokens": 512_000,
                "max_tokens_field": "max_completion_tokens", "efforts": [],
                "source": "pi-ai", "checked": "2026-11-14"}},
    {"match": r"^minimax-m2",
     "name": "MiniMax M2 系列",
     "preset": {"context_window": 204_800, "max_tokens": 131_072,
                "max_tokens_field": "max_completion_tokens", "efforts": [],
                "source": "pi-ai", "checked": "2026-11-14"}},
    {"match": r"^claude-",
     "name": "Claude（旧/快照 id）",
     "preset": {"context_window": 200_000, "max_tokens": 64_000,
                "max_tokens_field": "max_tokens", "efforts": [],
                "source": "pi-ai", "checked": "2026-11-14"}},
    {"match": r"^qwen",
     "name": "Qwen 系列",
     "preset": {"context_window": 262_144, "max_tokens": 65_536,
                "max_tokens_field": "max_completion_tokens", "efforts": [],
                "source": "pi-ai", "checked": "2026-11-14"}},
]

OPENROUTER_PREFIXES = ("qwen/", "stepfun/")


def _efforts(model: dict) -> list[str]:
    """可发送的 reasoning_effort 档位：只取 pi thinkingLevelMap 明确非 null 的键。

    无 map 的模型只有在 pi compat 明确 supportsReasoningEffort=true 时
    才用保守集合；否则不发送（不猜厂商行为）。
    """
    if not model.get("reasoning"):
        return []
    compat = model.get("compat") or {}
    if compat.get("supportsReasoningEffort") is False:
        return []
    tmap = model.get("thinkingLevelMap") or {}
    if tmap:
        supported = [level for level in ("none", "minimal", "low", "medium", "high",
                                         "xhigh", "max")
                     if tmap.get(level) is not None]
        if tmap.get("off") is not None and "none" not in supported:
            supported.insert(0, "none")
        return supported
    if compat.get("supportsReasoningEffort") is True:
        return ["low", "medium", "high"]
    return []


def _preset_of(model: dict, provider: str) -> dict:
    out = {
        "context_window": model.get("contextWindow"),
        "max_tokens": model.get("maxTokens"),
        "max_tokens_field": MAX_TOKENS_FIELD.get(provider, "max_tokens"),
        "efforts": _efforts(model),
        "source": "pi-ai",
        "checked": "2026-11-14",
    }
    return {k: v for k, v in out.items() if v is not None}


def build(source: dict) -> dict:
    models: dict[str, dict] = {}
    for pid, keys in PROVIDER_MAP.items():
        for key in keys:
            for mid, model in (source.get(key) or {}).items():
                raw_id = str(mid)
                if pid == "openrouter" and not raw_id.startswith(OPENROUTER_PREFIXES):
                    continue
                norm = raw_id.rsplit("/", 1)[-1].strip().lower()
                models.setdefault(norm, _preset_of(model, pid))
    for pid, official in OFFICIAL.items():
        for mid in official["models"]:
            entry = models.setdefault(mid, {})
            entry.update(official["numbers"])
            entry["source"] = official["source"]
            entry["checked"] = "2026-11-14"
    return {
        "version": 1,
        "checked": "2026-11-14",
        "defaults": {"effort_policy": "middle", "temperature": None},
        "models": dict(sorted(models.items())),
        "patterns": PATTERNS,
        "providers": {},
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, help="pi-ai 目录导出 JSON")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    source = json.loads(Path(args.source).read_text(encoding="utf-8"))
    data = build(source)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(
        json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {args.out}: {len(data['models'])} models, "
          f"{len(data['patterns'])} patterns")


if __name__ == "__main__":
    main()
