"""任务收口双形态（设计 2026-11-17）：主 transcript 完整 / 旁路精简。

- side 复用 `HandoffContract`（事实/ID 权威，供压缩/检索/交接）；
- main_text 是模型可读叙述（意图/决策/产物/未决），供主 transcript；
- 2026-11-18：新增 `save_closure`/`load_closures`（旁路 JSON，幂等）；
- 2026-11-20：旁路职责补冲突标记——主/旁路事实不一致只标记、不静默合并。
"""
from __future__ import annotations

import hashlib
import json
import pathlib

from wuxing.atomic_write import atomic_write_text
from wuxing.context_handoff import HandoffContract
from wuxing.filelock import lock_for

# 内部过程报告（不是用户交付物；归档后路径会变，不参与冲突比对）
_INTERNAL_KINDS = frozenset({"plan", "result", "verdict", "acceptance", "design"})


def _field(obj, name, default=""):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def is_internal_artifact(artifact) -> bool:
    """内部过程报告/`.wuxing` 账本路径——closure 与冲突比对都跳过。"""
    path = str(_field(artifact, "path", "") or "").replace("\\", "/")
    if path.startswith(".wuxing/") or "/.wuxing/" in path:
        return True
    return str(_field(artifact, "kind", "") or "") in _INTERNAL_KINDS


def _closure_id(task_id: str, phase: str, side: dict,
                conflicts=(), session_id: str = "") -> str:
    payload = {"task_id": str(task_id), "phase": str(phase),
               "side": side, "conflicts": list(conflicts or ())}
    if session_id:
        payload["session_id"] = str(session_id)
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _short(value, limit: int = 120) -> str:
    text = (value if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, sort_keys=True))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "…"


def _conflict_detail(conflict: dict) -> str:
    parts = []
    if conflict.get("main"):
        parts.append("主=" + "、".join(_short(x) for x in conflict["main"]))
    if conflict.get("side"):
        parts.append("旁路=" + "、".join(_short(x) for x in conflict["side"]))
    return "；".join(parts)


def _render_main(contract: HandoffContract, closure_id: str,
                 conflicts=()) -> str:
    lines = [f"[任务收口 {closure_id}]", f"意图：{contract.intent}"]
    if contract.constraints:
        lines.append("约束：" + "；".join(contract.constraints))
    if contract.decisions:
        lines.append("决策：" + "；".join(
            f"{d.choice}（{d.why}）" for d in contract.decisions))
    if contract.acceptance:
        lines.append("验收：" + "；".join(
            f"{a.id}:{a.criterion}" for a in contract.acceptance))
    if contract.artifacts:
        lines.append("产物：" + "、".join(
            str(a.get("path")) for a in contract.artifacts))
    if contract.open_questions:
        lines.append("未决：" + "；".join(contract.open_questions))
    if conflicts:
        lines.append(
            f"冲突：{len(conflicts)} 项（仅标记，不合并；主/旁路原文均保留）")
        for conflict in conflicts:
            lines.append(
                f"- {conflict.get('kind')}：{_conflict_detail(conflict)}")
    return "\n".join(lines)


def _main_claims(messages) -> dict:
    """从 T1 消息提取主张：用户意图、单元产物、非 ok 单元。"""
    artifacts: set = set()
    failed: list = []
    intents: list = []
    saw_units = False
    for message in messages or ():
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "")
        content = str(message.get("content") or "")
        kind = str(message.get("_t1_kind") or "")
        if role == "user" and not message.get("_checkpoint"):
            # A5：raw 工具/助手文本不是用户意图（T1 现在保存完整消息）。
            if kind in ("assistant_text", "tool_result"):
                continue
            text = content.strip()
            if text:
                intents.append(text)
            continue
        if role != "assistant" or not message.get("_unit_id"):
            continue
        saw_units = True
        unit_id = str(message.get("_unit_id"))
        for raw_line in content.splitlines():
            line = raw_line.strip()
            if line.startswith("产物："):
                for raw_path in line[len("产物："):].split("、"):
                    path = raw_path.strip()
                    if path and not is_internal_artifact({"path": path}):
                        artifacts.add(path)
            elif line.startswith("[单元 "):
                if "状态：ok" not in line and unit_id not in failed:
                    failed.append(unit_id)
            elif line == "验收：不通过" and unit_id not in failed:
                failed.append(unit_id)
    return {"artifacts": artifacts, "failed": failed, "intents": intents,
            "saw_units": saw_units}


def detect_conflicts(main_messages, side: dict) -> list:
    """主 transcript 主张 vs 旁路 side 事实——不一致项列表（空=一致）。

    只标记，不改写任何一侧；产物路径只比对用户交付物（内部报告跳过）。
    """
    side = side if isinstance(side, dict) else {}
    claims = _main_claims(main_messages)
    conflicts: list = []
    intents = claims["intents"]
    if intents:
        main_intent = " ".join(intents[-1].split())
        side_intent = " ".join(str(side.get("intent") or "").split())
        if main_intent and side_intent and main_intent != side_intent:
            conflicts.append({
                "kind": "intent_mismatch",
                "main": [intents[-1][:200]], "side": [side_intent[:200]]})
    side_artifacts: set = set()
    for artifact in side.get("artifacts") or ():
        if is_internal_artifact(artifact):
            continue
        path = str(_field(artifact, "path", "") or "").strip()
        if path:
            side_artifacts.add(path)
    if claims["saw_units"]:
        missing_in_main = sorted(side_artifacts - claims["artifacts"])
        if missing_in_main:
            conflicts.append({"kind": "artifact_not_in_main",
                              "main": [], "side": missing_in_main})
        missing_in_side = sorted(claims["artifacts"] - side_artifacts)
        if missing_in_side:
            conflicts.append({"kind": "artifact_not_in_side",
                              "main": missing_in_side, "side": []})
        unsupported = []
        for item in side.get("acceptance") or ():
            criterion = str(_field(item, "criterion", "") or "")
            prefix = "产物存在："
            if not criterion.startswith(prefix):
                continue
            path = criterion[len(prefix):].strip()
            if (path and not is_internal_artifact({"path": path})
                    and path not in claims["artifacts"]):
                unsupported.append({"id": str(_field(item, "id", "") or ""),
                                    "path": path})
        if unsupported:
            conflicts.append({"kind": "acceptance_unsupported",
                              "main": [], "side": unsupported})
    provenance = side.get("provenance")
    status = (str(provenance.get("status") or "")
              if isinstance(provenance, dict) else "")
    if claims["failed"] and status == "done":
        conflicts.append({"kind": "failed_unit_vs_status",
                          "main": list(claims["failed"]), "side": [status]})
    return conflicts


def build_closure(*, task_id: str, phase: str, intent: str,
                  constraints=(), decisions=(), assumptions=(),
                  acceptance=(), artifacts=(), open_questions=(),
                  provenance=None, depth: str = "shallow",
                  main_messages=None, session_id: str = "") -> dict:
    """构建双形态收口；side 事实冲突/非法 → ValueError（不静默）。

    `main_messages`（T1 投影）非空时做冲突标记：只写入 `conflicts` 与
    `main_text`，不改写 side 事实。
    """
    contract = HandoffContract(
        intent=str(intent),
        constraints=[str(x) for x in constraints],
        decisions=list(decisions),
        assumptions=[str(x) for x in assumptions],
        acceptance=list(acceptance),
        artifacts=[dict(a) for a in artifacts],
        open_questions=[str(x) for x in open_questions],
        provenance=dict(provenance or {}),
        depth=str(depth),
    )
    errors = contract.validate()
    if errors:
        raise ValueError("closure 非法：" + "；".join(errors))
    side = contract.to_dict()
    conflicts = detect_conflicts(main_messages or [], side)
    closure_id = _closure_id(task_id, phase, side, conflicts,
                             session_id=session_id)
    return {
        "closure_id": closure_id,
        "task_id": str(task_id),
        "phase": str(phase),
        "session_id": str(session_id),
        "main_text": _render_main(contract, closure_id, conflicts),
        "side": side,
        "conflicts": conflicts,
        "authority": "side",
        "resolution": {"policy": "side_authoritative",
                       "conflicts": len(conflicts)},
    }


def _closures_dir(state_root) -> pathlib.Path:
    return pathlib.Path(state_root) / ".wuxing" / "closures"


def save_closure(state_root, closure: dict) -> str:
    """写旁路 closure（幂等：同 closure_id 已存在则不覆盖）；返回路径。"""
    if not isinstance(closure, dict):
        raise TypeError("closure 必须是 dict")
    closure_id = str(closure.get("closure_id") or "")
    if not closure_id:
        raise ValueError("closure 缺 closure_id")
    target = _closures_dir(state_root) / f"{closure_id}.json"
    with lock_for(target):
        if not target.is_file():
            atomic_write_text(
                target, json.dumps(closure, ensure_ascii=False,
                                   sort_keys=True))
    return str(target)


def _mtime(path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        # stat 失败（并发删除/权限）→ 排序退化到 0，不阻断列表读取
        return 0.0


def load_closures(state_root) -> list:
    """读全部旁路 closure（损坏文件跳过）；新→旧。"""
    folder = _closures_dir(state_root)
    if not folder.is_dir():
        return []
    rows = []
    for path in sorted(folder.glob("*.json"), key=_mtime, reverse=True):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # 损坏/不可读 closure 文件跳过（读取列表不因单条坏文件阻断）
            continue
        if isinstance(row, dict) and row.get("closure_id"):
            rows.append(row)
    return rows
