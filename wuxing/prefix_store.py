"""PrefixSnapshot / PrefixGate（设计 v0.2 §4.4）。"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import pathlib

from wuxing.filelock import lock_for

_STATUSES = ("staged", "published", "superseded")
logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class PrefixSnapshot:
    prefix_id: str
    parent_id: str
    task_id: str
    scope: str
    domain: str
    phase: str
    seq_from: int
    seq_to: int
    variant: str
    hash: str
    token_count: int
    status: str
    snapshot_id: str
    supersedes: str = ""

    def __post_init__(self):
        if self.status not in _STATUSES:
            raise ValueError(f"status 非法：{self.status}")


def _prefix_id(**kw) -> str:
    raw = json.dumps(kw, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class PrefixStore:
    def __init__(self, path):
        self.path = pathlib.Path(path)

    def _load(self) -> dict:
        out = {}
        if not self.path.is_file():
            return out
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("prefix_id"):
                fields = {f.name for f in dataclasses.fields(PrefixSnapshot)}
                try:
                    snap = PrefixSnapshot(
                        **{k: v for k, v in row.items() if k in fields})
                except (TypeError, ValueError) as exc:
                    # 旧/未来 schema 或非法状态 → 跳过该条（fail-closed）
                    logger.debug("PrefixSnapshot 记录无效，已跳过：%s", exc)
                    continue
                out[str(row["prefix_id"])] = snap
        return out

    def _append(self, snap: PrefixSnapshot) -> None:
        with lock_for(self.path):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(dataclasses.asdict(snap),
                                   ensure_ascii=False) + "\n")

    def get(self, prefix_id: str):
        return self._load().get(str(prefix_id))

    def create(self, *, task_id: str, scope: str, domain: str, phase: str,
               seq_from: int, seq_to: int, variant: str, hash: str,
               token_count: int, parent_id: str, snapshot_id: str,
               supersedes: str = "") -> PrefixSnapshot:
        pid = _prefix_id(task_id=task_id, scope=scope, domain=domain,
                         phase=phase, seq_from=seq_from, seq_to=seq_to,
                         variant=variant, hash=hash, parent_id=parent_id,
                         snapshot_id=snapshot_id, supersedes=supersedes)
        snap = PrefixSnapshot(
            prefix_id=pid, parent_id=parent_id, task_id=task_id,
            scope=scope, domain=domain, phase=phase, seq_from=seq_from,
            seq_to=seq_to, variant=variant, hash=hash,
            token_count=token_count, status="staged",
            snapshot_id=snapshot_id, supersedes=supersedes)
        self._append(snap)
        return snap

    def publish(self, prefix_id: str) -> PrefixSnapshot:
        return self._replace(prefix_id, status="published")

    def supersede(self, prefix_id: str, *, hash: str, seq_to: int,
                  variant: str = "") -> PrefixSnapshot:
        old = self.get(prefix_id)
        if old is None:
            raise KeyError(prefix_id)
        self._replace(prefix_id, status="superseded")
        created = self.create(
            task_id=old.task_id, scope=old.scope, domain=old.domain,
            phase=old.phase, seq_from=old.seq_from, seq_to=seq_to,
            variant=variant or old.variant, hash=hash,
            token_count=old.token_count, parent_id=old.parent_id,
            snapshot_id=old.snapshot_id, supersedes=prefix_id)
        self.publish(created.prefix_id)
        return self.get(created.prefix_id)

    def _replace(self, prefix_id: str, **changes) -> PrefixSnapshot:
        old = self.get(prefix_id)
        if old is None:
            raise KeyError(prefix_id)
        new = dataclasses.replace(old, **changes)
        self._append(new)
        return new


def gate_ok(store: PrefixStore, deps, require: str = "published") -> tuple:
    for dep in deps or ():
        snap = store.get(str(dep))
        if snap is None:
            return False, "missing"
        if snap.status == "superseded":
            return False, "superseded"
        if require == "published" and snap.status != "published":
            return False, "not_published"
    return True, ""
