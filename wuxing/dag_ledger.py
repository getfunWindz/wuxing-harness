"""Wave3 Phase 1（2026-12-06）：DAG 修订账本、ownership 与冲突边（纯函数）。

边界：
- 纯内存/可 JSON 序列化；不写文件、不接线 Engine、不改调度/default；
- 账本只保留 fragment 公开字段；`_` 开头内部键与 `text` 不入账；
- owner 语义：初始可为空；首个非空 owner append 即认领；此后仅同 owner 可
  append；owner 交接必须经 `handoff(by=current_owner, to=...)`；
- 冲突边只报告（交付物重叠且无依赖），不修改 deps；串行化仍由 shape_lint/调度决定。
"""
from __future__ import annotations

import copy
import json
import os
import pathlib
import tempfile
import time
import uuid

from wuxing.filelock import lock_for

SCHEMA_VERSION = 1
_PUBLIC_FRAGMENT_KEYS = ("fragment_id", "domain", "deps", "deliverables",
                       "text")


def _owner(value) -> str:
    return str(value or "").strip()


def _public_fragment(frag) -> dict:
    if not isinstance(frag, dict):
        return {}
    out = {}
    for key in _PUBLIC_FRAGMENT_KEYS:
        if key == "deps":
            out[key] = [str(x) for x in (frag.get("deps") or ()) if str(x)]
        elif key == "deliverables":
            out[key] = [str(x) for x in (frag.get("deliverables") or ())
                        if str(x)]
        elif key == "text":
            out[key] = str(frag.get("text") or "")
        else:
            out[key] = str(frag.get(key) or "")
    return out


def _normalize_fragments(frags) -> list:
    out: list = []
    seen: set = set()
    for frag in frags or ():
        rec = _public_fragment(frag)
        fid = rec.get("fragment_id") or ""
        if not fid:
            raise ValueError("fragment 缺 fragment_id")
        if fid in seen:
            raise ValueError(f"fragment_id 重复：{fid}")
        seen.add(fid)
        out.append(rec)
    return out


def _write_sets(frags) -> dict:
    return {f["fragment_id"]: sorted(set(f.get("deliverables") or ()))
            for f in frags}


def _reachable(frags, start: str, target: str) -> bool:
    """沿 deps 判断 start 是否（传递）依赖 target。"""
    by_id = {f["fragment_id"]: list(f.get("deps") or ()) for f in frags}
    if start == target:
        return True
    seen: set = set()
    frontier = list(by_id.get(start) or ())
    while frontier:
        cur = frontier.pop()
        if cur == target:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        frontier.extend(by_id.get(cur) or ())
    return False


def conflict_edges(frags) -> list:
    """交付物重叠且无依赖的 fragment 对（确定性顺序；不改入参）。"""
    norm = _normalize_fragments(frags)
    sets = _write_sets(norm)
    out: list = []
    ids = [f["fragment_id"] for f in norm]
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            paths = sorted(set(sets.get(a) or ()) & set(sets.get(b) or ()))
            if not paths:
                continue
            if _reachable(norm, a, b) or _reachable(norm, b, a):
                continue
            out.append({"a": a, "b": b, "paths": paths})
    return out


def _make_revision(frags, *, seq: int, owner: str, task_id: str, reason: str,
                   supersedes, front: bool, now=None,
                   handoff_from=None, tickets=()) -> dict:
    norm = _normalize_fragments(frags)
    rec = {
        "revision_id": f"rev-{int(seq)}-{uuid.uuid4().hex[:8]}",
        "seq": int(seq),
        "task_id": str(task_id or ""),
        "owner": _owner(owner),
        "reason": str(reason or ""),
        "supersedes": supersedes,
        "front": bool(front),
        "created_at": float(now if now is not None else time.time()),
        "tickets": [str(t) for t in (tickets or ()) if str(t)],
        "fragments": norm,
        "write_sets": _write_sets(norm),
        "conflict_edges": conflict_edges(norm),
    }
    if handoff_from is not None:
        rec["handoff_from"] = _owner(handoff_from)
    return rec


def initial_revision(frags, *, owner: str = "", task_id: str = "",
                     reason: str = "initial", now=None,
                     tickets=()) -> dict:
    rec = _make_revision(
        frags, seq=1, owner=owner, task_id=task_id, reason=reason,
        supersedes=None, front=True, now=now, tickets=tickets)
    return {
        "schema_version": SCHEMA_VERSION,
        "task_id": str(task_id or ""),
        "current": rec["revision_id"],
        "revisions": [rec],
    }


def current_revision(ledger) -> dict | None:
    if not isinstance(ledger, dict):
        return None
    revs = ledger.get("revisions")
    if not isinstance(revs, list) or not revs:
        return None
    last = revs[-1]
    return last if isinstance(last, dict) else None


def can_replan(ledger, owner) -> bool:
    cur = current_revision(ledger)
    if cur is None:
        return False
    by = _owner(owner)
    cur_owner = _owner(cur.get("owner"))
    if not by:
        return False
    return (not cur_owner) or cur_owner == by


def append_revision(ledger, frags, *, owner: str, reason: str = "replan",
                    task_id: str = "", now=None, tickets=None) -> dict:
    errors = validate_ledger(ledger)
    if errors:
        raise ValueError("账本非法：" + "；".join(errors))
    cur = current_revision(ledger)
    by = _owner(owner)
    if not by:
        raise ValueError("owner 不能为空（replan 必须声明认领者）")
    cur_owner = _owner(cur.get("owner"))
    if cur_owner and by != cur_owner:
        raise PermissionError(
            f"replan owner 不匹配：{by!r} != {cur_owner!r}")
    if tickets is None:
        tickets = cur.get("tickets") or ()
    rec = _make_revision(
        frags, seq=int(cur.get("seq") or 0) + 1, owner=by,
        task_id=str(task_id or ledger.get("task_id") or ""),
        reason=reason, supersedes=cur.get("revision_id"), front=False,
        now=now, tickets=tickets)
    out = copy.deepcopy(ledger)
    out["revisions"].append(rec)
    out["current"] = rec["revision_id"]
    if not out.get("task_id") and rec["task_id"]:
        out["task_id"] = rec["task_id"]
    return out


def handoff(ledger, *, by: str, to: str, reason: str = "handoff",
            now=None) -> dict:
    errors = validate_ledger(ledger)
    if errors:
        raise ValueError("账本非法：" + "；".join(errors))
    cur = current_revision(ledger)
    by_owner = _owner(by)
    to_owner = _owner(to)
    if not by_owner or by_owner != _owner(cur.get("owner")):
        raise PermissionError(
            f"handoff by 不是当前 owner：{by_owner!r} != "
            f"{_owner(cur.get('owner'))!r}")
    if not to_owner:
        raise ValueError("handoff to 不能为空")
    rec = _make_revision(
        cur.get("fragments") or (), seq=int(cur.get("seq") or 0) + 1,
        owner=to_owner, task_id=str(ledger.get("task_id") or ""),
        reason=reason, supersedes=cur.get("revision_id"), front=False,
        now=now, handoff_from=by_owner, tickets=cur.get("tickets") or ())
    out = copy.deepcopy(ledger)
    out["revisions"].append(rec)
    out["current"] = rec["revision_id"]
    return out


def validate_ledger(ledger) -> list:
    """返回错误列表（空 = 合法）；覆盖 I1-I4。"""
    if not isinstance(ledger, dict):
        return ["ledger 必须是 dict"]
    errors: list = []
    try:
        schema = int(ledger.get("schema_version") or 0)
    except (TypeError, ValueError):
        schema = 0
    if schema != SCHEMA_VERSION:
        errors.append(f"schema_version 必须为 {SCHEMA_VERSION}")
    revs = ledger.get("revisions")
    if not isinstance(revs, list) or not revs:
        errors.append("revisions 缺失或为空")
        return errors
    ids: list = []
    for idx, rev in enumerate(revs):
        if not isinstance(rev, dict):
            errors.append(f"revisions[{idx}] 不是 dict")
            ids.append("")
            continue
        rid = str(rev.get("revision_id") or "")
        ids.append(rid)
        if not rid:
            errors.append(f"revisions[{idx}] 缺 revision_id")
        try:
            seq = int(rev.get("seq") or 0)
        except (TypeError, ValueError):
            seq = 0
        if seq != idx + 1:
            errors.append(f"revisions[{idx}] seq 必须为 {idx + 1}")
        if idx == 0:
            if rev.get("supersedes") is not None:
                errors.append("首条 supersedes 必须为 None")
            if not rev.get("front"):
                errors.append("首条 front 必须为 True")
        else:
            if rev.get("supersedes") != ids[idx - 1]:
                errors.append(
                    f"revisions[{idx}] supersedes 必须为前一条 revision_id")
            if rev.get("front"):
                errors.append(f"revisions[{idx}] front 必须为 False")
        if not isinstance(rev.get("fragments"), list):
            errors.append(f"revisions[{idx}] fragments 必须是 list")
    if len(set(ids)) != len(ids):
        errors.append("revision_id 重复")
    current = str(ledger.get("current") or "")
    if current != ids[-1]:
        errors.append("current 必须指向最后一条 revision")
    return errors


def save_ledger(path, ledger) -> pathlib.Path:
    """原子写账本（路径级锁；先校验再写）。"""
    errors = validate_ledger(ledger)
    if errors:
        raise ValueError("账本非法：" + "；".join(errors))
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with lock_for(path):
        fd, tmp = tempfile.mkstemp(
            prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(ledger, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                # 清理临时文件失败可忽略（原异常仍会抛出）
                pass
            raise
    return path


def load_ledger(path):
    """读取账本；不存在 → None；损坏/非法 → ValueError（不静默覆盖）。"""
    path = pathlib.Path(path)
    if not path.is_file():
        return None
    with lock_for(path):
        data = json.loads(path.read_text(encoding="utf-8"))
    errors = validate_ledger(data)
    if errors:
        raise ValueError("账本非法：" + "；".join(errors))
    return data


def ledger_view(ledger) -> dict:
    """账本 → 壳/CLI 只读视图（仅公开字段；不返回内部键）。"""
    if not isinstance(ledger, dict):
        return {"schema_version": 0, "task_id": "", "current": None,
                "revisions": []}
    revs: list = []
    for rev in ledger.get("revisions") or ():
        if not isinstance(rev, dict):
            continue
        revs.append({
            "revision_id": str(rev.get("revision_id") or ""),
            "seq": int(rev.get("seq") or 0),
            "task_id": str(rev.get("task_id") or ""),
            "owner": str(rev.get("owner") or ""),
            "reason": str(rev.get("reason") or ""),
            "supersedes": (None if rev.get("supersedes") is None
                           else str(rev.get("supersedes"))),
            "front": bool(rev.get("front")),
            "created_at": float(rev.get("created_at") or 0.0),
            "tickets": [str(t) for t in (rev.get("tickets") or ()) if str(t)],
            "handoff_from": str(rev.get("handoff_from") or ""),
            "fragments": [_public_fragment(f)
                          for f in (rev.get("fragments") or ())],
            "write_sets": {
                str(k): [str(x) for x in (v or ())]
                for k, v in (rev.get("write_sets") or {}).items()},
            "conflict_edges": [
                {"a": str(e.get("a") or ""), "b": str(e.get("b") or ""),
                 "paths": [str(p) for p in (e.get("paths") or ())]}
                for e in (rev.get("conflict_edges") or ())
                if isinstance(e, dict)],
        })
    return {"schema_version": int(ledger.get("schema_version") or 0),
            "task_id": str(ledger.get("task_id") or ""),
            "current": revs[-1] if revs else None,
            "revisions": revs}
