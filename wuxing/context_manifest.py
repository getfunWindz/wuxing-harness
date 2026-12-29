"""每次投影的上下文清单（设计 v0.2 §11：看到/省略/如何取回）。"""
from __future__ import annotations

import dataclasses


@dataclasses.dataclass(frozen=True)
class ContextManifest:
    """一次调用的输入可见性说明（投影层派生；不改变消息内容）。"""

    task_id: str
    profile: str
    layer_sizes: dict
    omitted: tuple
    retrieval: tuple
    prefix_fp: str
    total_tokens: int

    def to_dict(self) -> dict:
        return {"task_id": self.task_id, "profile": self.profile,
                "layer_sizes": dict(self.layer_sizes),
                "omitted": list(self.omitted),
                "retrieval": list(self.retrieval),
                "prefix_fp": self.prefix_fp,
                "total_tokens": self.total_tokens}

    def render(self) -> str:
        seen = " · ".join(f"{k} {int(v)}" for k, v in self.layer_sizes.items())
        omitted = "、".join(self.omitted) if self.omitted else "无"
        retrieval = (" · ".join(self.retrieval) if self.retrieval
                     else "（transcript 未启用）")
        return ("[上下文清单]\n"
                f"任务：{self.task_id} · profile：{self.profile}\n"
                f"看到：{seen}（合计约 {self.total_tokens} tokens）\n"
                f"省略：{omitted}\n"
                f"取回：{retrieval}\n"
                "说明：省略的内容仍在 transcript；需要时用取回工具读取，不要猜测。")


def build_manifest(*, task_id, profile, layer_sizes, omitted, prefix_fp,
                   retrieval=("transcript_read", "transcript_search",
                              "request_context")) -> ContextManifest:
    sizes = {str(k): int(v or 0) for k, v in (layer_sizes or {}).items()}
    return ContextManifest(
        task_id=str(task_id), profile=str(profile), layer_sizes=sizes,
        omitted=tuple(str(x) for x in (omitted or ())),
        retrieval=tuple(str(x) for x in (retrieval or ())),
        prefix_fp=str(prefix_fp),
        total_tokens=sum(sizes.values()))
