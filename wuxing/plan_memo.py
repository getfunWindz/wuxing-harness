"""A0 计划记忆：同 task fingerprint + goal 复用计划产物。"""
from __future__ import annotations

import dataclasses
import json
import pathlib
import time

from wuxing.atomic_write import atomic_write_text
from wuxing.filelock import lock_for

PLAN_MEMO_VERSION = 1


@dataclasses.dataclass(frozen=True)
class PlanMemoEntry:
    fingerprint: str
    goal: str
    plan_text: str
    artifact: str
    depth: str
    ts: float
    version: int = PLAN_MEMO_VERSION


class PlanMemo:
    def __init__(self, workdir):
        self.path = pathlib.Path(workdir) / ".wuxing" / "plans" / "memo.json"

    def _load(self) -> dict:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # 损坏/不可读 → 视为无记忆（fail-open；不阻断任务）
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _key(fingerprint: str, goal: str) -> str:
        return f"{fingerprint}|{goal}"

    def lookup(self, fingerprint: str, goal: str):
        item = self._load().get(self._key(fingerprint, goal))
        if not isinstance(item, dict):
            return None
        try:
            version = int(item.get("version", 1))
        except (TypeError, ValueError):
            # 版本字段损坏 → 未命中（fail-open；调用方回退重算）
            return None
        if version < 1 or version > PLAN_MEMO_VERSION:
            # 旧/未来 schema → 未命中（fail-open；调用方回退重算）
            return None
        try:
            return PlanMemoEntry(
                fingerprint=str(item["fingerprint"]), goal=str(item["goal"]),
                plan_text=str(item.get("plan_text") or ""),
                artifact=str(item.get("artifact") or ""),
                depth=str(item.get("depth") or "shallow"),
                ts=float(item.get("ts") or 0.0), version=version)
        except (KeyError, TypeError, ValueError):
            # 缓存项结构漂移 → 视为未命中（fail-open；调用方回退重算）
            return None

    def store(self, fingerprint: str, goal: str, *, plan_text: str,
              artifact: str = "", depth: str = "shallow") -> None:
        with lock_for(self.path):
            data = self._load()
            data[self._key(fingerprint, goal)] = {
                "fingerprint": fingerprint, "goal": goal,
                "plan_text": plan_text, "artifact": artifact,
                "depth": depth, "ts": time.time(),
                "version": PLAN_MEMO_VERSION}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self.path,
                              json.dumps(data, ensure_ascii=False, indent=2))
