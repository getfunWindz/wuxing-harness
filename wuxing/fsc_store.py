"""FSC 池的 workspace 级持久化 sidecar。

文件：`<state_root>/.wuxing/fsc/pool.json`
范围：单工作区、单进程内文件锁；跨进程并发不在本模块范围（见 filelock 说明）。
纪律：损坏/版本不匹配/workspace 不匹配 → 返回 None（不阻断启动）；写入原子。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import pathlib
import time

from wuxing.atomic_write import atomic_write_text, read_text_retry
from wuxing.filelock import lock_for

SCHEMA_VERSION = 2
# B1（2026-11-22）：v2 支持 FragmentRef；v1 旧 messages 仍可读
_SUPPORTED_VERSIONS = (1, 2)
logger = logging.getLogger(__name__)


def workspace_id_for(path) -> str:
    """工作区稳定短 ID（路径规范化 + 哈希；Windows 大小写/扩展前缀归一）。"""
    raw = os.path.abspath(str(path))
    try:
        real = os.path.realpath(raw)
    except OSError:
        real = raw
    real = real.removeprefix("\\\\?\\")
    norm = os.path.normcase(real)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def pool_path(state_root) -> pathlib.Path:
    return pathlib.Path(state_root) / ".wuxing" / "fsc" / "pool.json"


def save_pool(path, workspace_id: str, sessions: list[dict]) -> None:
    """原子写池（sessions 由 SessionPool.export_sessions 产生）。"""
    payload = {
        "version": SCHEMA_VERSION,
        "workspace_id": str(workspace_id),
        "saved_at": round(time.time(), 3),
        "sessions": list(sessions or ()),
    }
    text = json.dumps(payload, ensure_ascii=False, indent=1)
    with lock_for(path):
        atomic_write_text(path, text)


def load_pool(path, workspace_id: str) -> list[dict] | None:
    """读池；缺失/损坏/版本不匹配/workspace 不匹配 → None。"""
    with lock_for(path):
        text = read_text_retry(path)
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        logger.debug("FSC 池文件损坏（忽略）：%s", path)
        return None
    if not isinstance(data, dict) or \
            data.get("version") not in _SUPPORTED_VERSIONS:
        logger.debug("FSC 池版本/结构不匹配（忽略）：%s", path)
        return None
    if str(data.get("workspace_id") or "") != str(workspace_id):
        logger.debug("FSC 池 workspace 不匹配（忽略）：%s", path)
        return None
    rows = data.get("sessions")
    return list(rows) if isinstance(rows, list) else None
