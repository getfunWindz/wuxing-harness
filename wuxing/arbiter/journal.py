"""仲裁决策日志：canonical hash + JSONL 追加 + 可重放查询。

纪律：
- 只存 hash/概率/动作，不存 API key；任务文本只以 hash 形式落盘；
- 写入失败不阻断任务（fail-open，返回 False）；
- 重放键 = (model, state_hash, questions_hash, criteria_hash)；
  模型或标准变化 → 自动失效（查询不到）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import pathlib

from wuxing.filelock import lock_for

logger = logging.getLogger(__name__)


def canonical_hash(obj) -> str:
    """规范化 JSON（key 排序/紧凑分隔）的 SHA-256；跨进程稳定。"""
    text = json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _key(model, state_hash, questions_hash, criteria_hash) -> tuple:
    return (str(model), str(state_hash), str(questions_hash),
            str(criteria_hash))


class DecisionJournal:
    def __init__(self, path):
        self.path = pathlib.Path(path)

    def append(self, record: dict) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with lock_for(self.path), open(
                    self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
            return True
        except (OSError, TypeError, ValueError) as exc:
            logger.debug("仲裁决策日志写入失败（不阻断）：%s", exc)
            return False

    def rows(self) -> list:
        if not self.path.is_file():
            return []
        try:
            with lock_for(self.path):
                text = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.debug("仲裁决策日志读取失败（按空处理）：%s", exc)
            return []
        out = []
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                out.append(row)
        return out

    def lookup(self, model, state_hash, questions_hash, criteria_hash):
        """返回最近一条匹配记录；模型/标准变化 → None（自动失效）。"""
        target = _key(model, state_hash, questions_hash, criteria_hash)
        for row in reversed(self.rows()):
            got = _key(row.get("model"), row.get("state_hash"),
                       row.get("questions_hash"), row.get("criteria_hash"))
            if got == target:
                return row
        return None
