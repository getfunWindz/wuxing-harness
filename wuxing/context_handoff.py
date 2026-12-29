"""四域交接契约（设计 v0.2 §2/§4）。"""
from __future__ import annotations

import dataclasses

_DEPTHS = ("none", "shallow", "full")


@dataclasses.dataclass(frozen=True)
class AcceptanceItem:
    id: str
    criterion: str
    evidence_required: str = ""


@dataclasses.dataclass(frozen=True)
class Decision:
    choice: str
    why: str
    alternatives_rejected: tuple = ()


@dataclasses.dataclass
class HandoffContract:
    intent: str
    constraints: list
    decisions: list
    assumptions: list
    acceptance: list
    artifacts: list
    open_questions: list
    provenance: dict
    depth: str = "shallow"

    def validate(self) -> list:
        errors = []
        if not str(self.intent or "").strip():
            errors.append("intent 不能为空")
        if self.depth not in _DEPTHS:
            errors.append(f"depth 非法：{self.depth}")
        if self.depth != "none" and not self.acceptance:
            errors.append("acceptance 不能为空（depth != none）")
        if not isinstance(self.acceptance, list):
            errors.append("acceptance 必须是 list")
        else:
            for item in self.acceptance:
                if not isinstance(item, AcceptanceItem) or not item.id:
                    errors.append("acceptance item 缺 id")
        for name, values in (("constraints", self.constraints),
                             ("assumptions", self.assumptions),
                             ("open_questions", self.open_questions)):
            if not isinstance(values, list):
                errors.append(f"{name} 必须是 list")
            elif any(not isinstance(v, str) for v in values):
                errors.append(f"{name} 元素必须是 str")
        if not isinstance(self.decisions, list):
            errors.append("decisions 必须是 list")
        elif any(not isinstance(d, Decision) for d in self.decisions):
            errors.append("decisions 元素必须是 Decision")
        if not isinstance(self.artifacts, list):
            errors.append("artifacts 必须是 list")
        elif any(
            not isinstance(a, dict) or not str(a.get("path") or "").strip()
            for a in self.artifacts
        ):
            errors.append("artifacts 元素必须是含 path 的 dict")
        if not isinstance(self.provenance, dict):
            errors.append("provenance 必须是 dict")
        return errors

    def to_dict(self) -> dict:
        return {
            "intent": self.intent,
            "constraints": list(self.constraints),
            "decisions": [dataclasses.asdict(d) for d in self.decisions],
            "assumptions": list(self.assumptions),
            "acceptance": [dataclasses.asdict(a) for a in self.acceptance],
            "artifacts": list(self.artifacts),
            "open_questions": list(self.open_questions),
            "provenance": dict(self.provenance),
            "depth": self.depth,
        }

    @classmethod
    def from_dict(cls, data: dict):
        if not isinstance(data, dict):
            raise TypeError("HandoffContract 数据必须是 dict")

        def _list(key: str) -> list:
            value = data.get(key)
            if value is None:
                value = []
            if not isinstance(value, list):
                raise TypeError(f"{key} 必须是 list")
            return value

        decisions = []
        for raw in _list("decisions"):
            if not isinstance(raw, dict):
                raise TypeError("decisions 元素必须是 dict")
            try:
                decisions.append(Decision(**raw))
            except TypeError as exc:
                raise ValueError(f"decisions 元素字段非法：{exc}") from exc
        acceptance = []
        for raw in _list("acceptance"):
            if not isinstance(raw, dict):
                raise TypeError("acceptance 元素必须是 dict")
            try:
                acceptance.append(AcceptanceItem(**raw))
            except TypeError as exc:
                raise ValueError(f"acceptance 元素字段非法：{exc}") from exc
        provenance = data.get("provenance")
        if provenance is None:
            provenance = {}
        if not isinstance(provenance, dict):
            raise TypeError("provenance 必须是 dict")
        return cls(
            intent=str(data.get("intent") or ""),
            constraints=list(_list("constraints")),
            decisions=decisions,
            assumptions=list(_list("assumptions")),
            acceptance=acceptance,
            artifacts=list(_list("artifacts")),
            open_questions=list(_list("open_questions")),
            provenance=dict(provenance),
            depth=str(data.get("depth") or "shallow"),
        )
