"""任务身份：task fingerprint（计划记忆）与 context fingerprint（前缀缓存）。"""
from __future__ import annotations

import hashlib
import json
import pathlib
import subprocess


def normalize_task(text) -> str:
    return " ".join(str(text or "").split())


def _git_head(root) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=3, check=False)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        # git 不可用/超时 → 空 head（指纹降级为路径，不阻断）
        return ""


def workspace_fingerprint(workdir) -> str:
    root = pathlib.Path(workdir)
    payload = {"path": str(root.resolve()) if root.exists() else str(root),
               "git_head": _git_head(root)}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def task_fingerprint(task_text, mode: str = "") -> str:
    """计划记忆键：只含任务文本 + 模式（不随 git 提交/文件变化）。"""
    payload = {"task": normalize_task(task_text), "mode": str(mode or "")}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def context_fingerprint(task_text, workdir, mode: str = "",
                        snapshot_id: str = "") -> str:
    """前缀缓存键：任务 + 工作区快照 + 能力快照。"""
    payload = {"task": task_fingerprint(task_text, mode),
               "workspace": workspace_fingerprint(workdir),
               "snapshot": str(snapshot_id or "")}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def transcript_task_id(workdir, task_text, mode: str = "",
                       conversation_path="", ) -> str:
    """transcript 任务谱系键：工作区 + 任务 + 模式 +（可选）会话路径。

    默认 headless（无会话）保持旧键形状；有会话时加入规范化路径，
    使同任务在不同会话的 T2 文件隔离。
    """
    root = pathlib.Path(workdir)
    payload = {"workspace": str(root.resolve()) if root.exists() else str(root),
               "task": normalize_task(task_text), "mode": str(mode or "")}
    if conversation_path:
        conv = pathlib.Path(conversation_path)
        try:
            canonical = str(conv.resolve())
        except OSError:
            canonical = str(conv)
        payload["conversation"] = canonical
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def conversation_id(conversation_path, mode: str = "") -> str:
    """会话键别名（缓存/回复/提供方 key 共用同一口径）。"""
    return session_transcript_id(conversation_path, mode)


def session_transcript_id(conversation_path, mode: str = "") -> str:
    """会话级主 transcript 键：会话文件路径 + 模式（跨轮稳定）。

    与 `transcript_task_id` 的区别：不包含每轮任务文本——同一会话的
    多轮共享一条主 transcript；不同会话/工作区不同。
    """
    root = pathlib.Path(conversation_path)
    try:
        canonical = str(root.resolve())
    except OSError:
        canonical = str(root)
    payload = {"conversation": canonical, "mode": str(mode or "")}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
