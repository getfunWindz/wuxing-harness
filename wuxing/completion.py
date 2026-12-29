"""完成真实性门（2026-12-10 Phase 1）。

职责：把“任务目标产物”变成机械可核的物证，并把产物里的“自述失败”当作
未完成证据——execute 任务没有终态目标验收通过时不得判 done。

边界（Phase 1，不做）：
- 不做视频/图片深检（分辨率/时长/编码）——只做文件级物证；
- 不把 bash 产出纳入 manifest（P1 的 artifact 对账）；
- 不改变单元级 write-only 语义（任务级 gate 兜底）。
"""
from __future__ import annotations

import json
import os
import pathlib
import re

from wuxing.acceptance import AcceptanceItem, evaluate

# 任务文本显式扩展名（点号形式）
_EXPLICIT_EXT_RE = re.compile(
    r"\.(mp4|mov|m4v|webm|mkv|avi|"
    r"md|markdown|pdf|docx|pptx|xlsx|csv|tsv|json|txt|srt|"
    r"html?|css|js|ts|tsx|jsx|vue|py|go|rs|java|cpp|c|h|"
    r"png|jpe?g|svg|gif|webp|"
    r"mp3|wav|m4a|flac|ogg|"
    r"zip|tar|gz|7z)\b", re.IGNORECASE)

# 裸扩展名（"生成出 mp4" / "输出 PDF"）
_BARE_EXT_RE = re.compile(
    r"(?<![A-Za-z0-9])(MP4|MOV|WEBM|PDF|PPTX|DOCX|XLSX|CSV|JSON|HTML|"
    r"PNG|JPG|JPEG|SVG|MP3|WAV|SRT)(?![A-Za-z0-9])", re.IGNORECASE)

_KEYWORD_EXTS = (
    (("宣传视频", "宣传片", "短视频", "视频", "影片", "video"), ("mp4",)),
    (("网站", "网页", "页面", "web site", "website"), ("html",)),
    (("报告", "文档", "说明书", "readme"), ("md",)),
    (("演示", "幻灯片", "ppt", "deck"), ("pptx",)),
    (("表格", "excel", "xlsx"), ("xlsx", "csv")),
    (("图片", "海报", "封面"), ("png", "jpg")),
    (("音频", "音乐", "配乐"), ("mp3", "wav", "m4a")),
    (("字幕",), ("srt",)),
)

# 只扫“自述类”文本：代码/HTML 里的 failed 字样不是完成自述，避免误伤
_TEXT_SUFFIXES = frozenset({
    ".md", ".markdown", ".json", ".jsonl", ".txt", ".yaml", ".yml",
    ".csv", ".tsv", ".log", ".srt",
})

_SKIP_DIRS = frozenset({
    ".wuxing", ".git", "node_modules", "__pycache__", ".venv", "venv",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".idea", ".vscode",
})
_INTERNAL_NAMES = frozenset({
    "manifest.json", "task_state.json", "brain_memory.json",
    "reply_cache.json", "shape_cache.json",
})

# 强失败标记：只收“自述失败”形态，避免把规范句（不满足即判未交付）误判
_MARK_RES = (
    re.compile(r"结论\s*[：:]\s*不通过"),
    re.compile(r"不通过\s*[（(]\s*FAIL\s*[）)]", re.IGNORECASE),
    re.compile(r"[❌×]\s*(未达成|未交付|未完成|不存在|不可用)"),
)
_JSON_FAIL_VALUES = frozenset({
    "failed", "fail", "error", "不通过", "未通过",
})


def requested_goal(task_text: str, since: float = 0) -> dict:
    """任务文本 → 目标契约（扩展名 + 显式路径 + 起始时间）。"""
    from wuxing.contracts import extract_requested_paths

    text = str(task_text or "")
    exts: list[str] = []
    for m in _EXPLICIT_EXT_RE.finditer(text):
        ext = m.group(1).lower().lstrip(".")
        if ext not in exts:
            exts.append(ext)
    for m in _BARE_EXT_RE.finditer(text):
        ext = m.group(1).lower()
        if ext not in exts:
            exts.append(ext)
    low = text.lower()
    for words, mapped in _KEYWORD_EXTS:
        if any(w.lower() in low for w in words):
            for ext in mapped:
                if ext not in exts:
                    exts.append(ext)
    paths = extract_requested_paths(text)
    for path in paths:
        ext = pathlib.PurePosixPath(path).suffix.lower().lstrip(".")
        if ext and ext not in exts:
            exts.append(ext)
    return {"extensions": exts, "paths": paths,
            "since": float(since or 0), "task": text[:500]}


def scan_files(ws, since: float = 0, limit: int = 50,
               extensions=None) -> list[dict]:
    """扫描工作区内不早于 since 的真实文件（排除内部面/依赖目录）。

    extensions=None → 所有扩展名；显式列表 → 仅这些扩展名。
    用于 bash/run_tests/code_mode 产出登记与目标产物扫描。
    """
    exts = None
    if extensions is not None:
        exts = {str(e).lower().lstrip(".")
                for e in extensions if str(e).strip()}
        if not exts:
            return []
    root = pathlib.Path(ws.root)
    out: list[dict] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS]
        for name in filenames:
            suffix = pathlib.Path(name).suffix.lower().lstrip(".")
            if exts is not None and suffix not in exts:
                continue
            if name in _INTERNAL_NAMES:
                continue
            p = pathlib.Path(dirpath) / name
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_size <= 0:
                continue
            if since and st.st_mtime < float(since) - 2.0:
                continue
            try:
                rel = p.relative_to(root).as_posix()
            except ValueError:
                continue
            out.append({"path": rel, "bytes": st.st_size,
                        "mtime": st.st_mtime, "ext": suffix})
    out.sort(key=lambda row: (-row["mtime"], row["path"]))
    return out[:max(0, int(limit or 0))]


def scan_artifacts(ws, extensions, since: float = 0,
                   limit: int = 20) -> list[dict]:
    """扫描工作区内符合扩展名、且不早于 since 的真实文件（排除内部面）。"""
    return scan_files(ws, since=since, limit=limit, extensions=extensions)


def _json_failures(node, depth: int = 0) -> list[str]:
    if depth > 6:
        return []
    hits: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if (str(key).lower() in ("status", "verdict", "result")
                    and isinstance(value, str)
                    and value.strip().lower() in _JSON_FAIL_VALUES):
                hits.append(f"{key}={value}")
            hits.extend(_json_failures(value, depth + 1))
    elif isinstance(node, list):
        for item in node:
            hits.extend(_json_failures(item, depth + 1))
    return hits


def failure_markers(text: str) -> list[str]:
    """文本/JSON 中的强失败标记（自述失败）。"""
    src = str(text or "")
    hits: list[str] = []
    for rx in _MARK_RES:
        hits.extend(m.group(0)[:80] for m in rx.finditer(src))
    data = None
    try:
        data = json.loads(src)
    except (json.JSONDecodeError, ValueError):
        # 非 JSON 文本 → 只走文本规则（不是错误，无需日志）
        pass
    if data is not None:
        hits.extend(_json_failures(data))
    else:
        for line in src.splitlines():
            line = line.strip()
            if line.startswith("{") and '"status"' in line:
                try:
                    hits.extend(_json_failures(json.loads(line)))
                except (json.JSONDecodeError, ValueError):
                    continue
    return list(dict.fromkeys(hits))


def scan_failure_markers(ws, paths) -> list[dict]:
    """只扫文本类依赖产物；二进制/内部面跳过。"""
    out: list[dict] = []
    for raw in paths or []:
        path = str(raw or "").strip()
        if not path or path.startswith(".wuxing/") or "/.wuxing/" in path:
            continue
        if pathlib.PurePosixPath(path).suffix.lower() not in _TEXT_SUFFIXES:
            continue
        text = ws.read(path)
        if not text or len(text) > 2_000_000:
            continue
        for marker in failure_markers(text):
            out.append({"path": path, "marker": marker})
    return out


_MEDIA_FIELDS = {
    "fps": "fps", "framerate": "fps", "frame_rate": "fps",
    "video_codec": "codec", "codec": "codec", "sample_codec": "codec",
    "width": "width", "height": "height",
    "duration_s": "duration", "duration": "duration",
}
_MEDIA_EXTS = frozenset({
    "mp4", "mov", "m4v", "webm", "mkv", "avi",
    "png", "jpg", "jpeg", "webp", "svg",
    "mp3", "wav", "m4a",
})


def _norm_media_value(field: str, value):
    if field == "codec":
        return str(value).strip().lower()
    try:
        return round(float(value), 3)
    except (TypeError, ValueError):
        return str(value).strip().lower()


def _iter_media_records(node, depth: int = 0):
    """递归产出 (文件路径, 媒体字段 dict)。"""
    if depth > 8:
        return
    if isinstance(node, dict):
        path = next((node[key] for key in ("path", "file", "output", "artifact")
                     if isinstance(node.get(key), str)), "")
        if path:
            meta = {field: node[key] for key, field in _MEDIA_FIELDS.items()
                    if key in node and node[key] not in (None, "")}
            if meta:
                yield path, meta
        for value in node.values():
            yield from _iter_media_records(value, depth + 1)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_media_records(item, depth + 1)


def manifest_conflicts(ws, paths) -> list[dict]:
    """同一路径的 manifest 声明冲突（fps/codec/宽高/时长）。

    场景（工作区三）：F-0006 声明 24fps/h264，sample_manifest 声明
    12fps/jpeg——同一 mp4，两个交付物互相矛盾。只读 JSON 声明，不猜
    二进制；真实媒体探针留 P2。
    """
    groups: dict[str, dict[str, dict]] = {}
    for raw in paths or []:
        dep = str(raw or "").strip()
        if not dep or pathlib.PurePosixPath(dep).suffix.lower() != ".json":
            continue
        text = ws.read(dep)
        if not text or len(text) > 2_000_000:
            continue
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            continue
        for path, meta in _iter_media_records(data):
            rel = str(path).replace("\\", "/").lstrip("./")
            suffix = pathlib.PurePosixPath(rel).suffix.lower().lstrip(".")
            if suffix not in _MEDIA_EXTS:
                continue
            for field, value in meta.items():
                norm = _norm_media_value(field, value)
                bucket = groups.setdefault(rel, {}).setdefault(field, {})
                bucket.setdefault(norm, set()).add(dep)
    conflicts = []
    for rel, fields in sorted(groups.items()):
        for field, values in sorted(fields.items()):
            if len(values) <= 1:
                continue
            sources = sorted({src for srcs in values.values() for src in srcs})
            conflicts.append({"path": rel, "field": field,
                              "values": sorted(values, key=str),
                              "sources": sources})
    return conflicts


def dependency_paths(done, frag) -> list[str]:
    """当前碎片依赖产物路径（deliverables + artifacts，去重保序）。"""
    out: list[str] = []
    for dep in (frag or {}).get("deps") or []:
        unit = (done or {}).get(str(dep))
        if unit is None:
            continue
        candidates = list(getattr(unit, "deliverables", None) or [])
        candidates += [getattr(a, "path", "")
                       for a in (getattr(unit, "artifacts", None) or [])]
        for raw in candidates:
            path = str(raw or "").strip()
            if path and path not in out:
                out.append(path)
    return out


def _norm_bind_path(path) -> str:
    text = str(path or "").replace("\\", "/").strip()
    while text.startswith("./"):
        text = text[2:]
    return text


def dependency_allowed(path: str, allowed_paths) -> bool:
    """read_dependency 绑定判定；allowed_paths=None → 不启用绑定（兼容旧路径）。"""
    if allowed_paths is None:
        return True
    allowed = {_norm_bind_path(p) for p in str(allowed_paths).splitlines()
               if p.strip()}
    return _norm_bind_path(path) in allowed


def missing_dependency_paths(done, frag, root) -> list[str]:
    """依赖单元声明的产物缺失清单（"unit:path"）。"""
    base = pathlib.Path(root).resolve()
    out: list[str] = []
    for dep in (frag or {}).get("deps") or []:
        unit = (done or {}).get(str(dep))
        if unit is None:
            continue
        candidates = list(getattr(unit, "deliverables", None) or [])
        candidates += [getattr(a, "path", "")
                       for a in (getattr(unit, "artifacts", None) or [])]
        seen: set[str] = set()
        for raw in candidates:
            path = str(raw or "").strip()
            if not path or path in seen:
                continue
            seen.add(path)
            try:
                target = (base / path).resolve()
            except (OSError, ValueError):
                out.append(f"{dep}:{path}")
                continue
            if not target.is_relative_to(base) or not target.exists():
                out.append(f"{dep}:{path}")
    return out


def goal_context(ws, goal: dict, dep_paths: str = "") -> tuple:
    """给 verify 的上下文：目标产物路径 + 自述失败块 + 失败明细。"""
    goal = goal if isinstance(goal, dict) else {}
    deps = [p.strip() for p in str(dep_paths or "").splitlines() if p.strip()]
    found = scan_artifacts(ws, goal.get("extensions") or [],
                           float(goal.get("since") or 0))
    failures = scan_failure_markers(ws, deps)
    conflicts = manifest_conflicts(ws, deps)
    lines: list[str] = []
    if found:
        lines.append("[任务目标产物]（引擎扫描，非模型自述）：")
        lines.extend(f"- {row['path']}（{row['bytes']} B）" for row in found)
    elif (goal or {}).get("extensions"):
        lines.append("[任务目标产物] 引擎未找到："
                     + "、".join(f"*.{e}" for e in goal["extensions"]))
    if failures:
        lines.append("[依赖产物自述失败]（不得当作完成）：")
        lines.extend(f"- {row['path']}：{row['marker']}"
                     for row in failures[:10])
    if conflicts:
        lines.append("[跨产物声明冲突]（同一文件字段不一致）：")
        lines.extend(
            f"- {c['path']} {c['field']}="
            + "/".join(str(v) for v in c["values"]) for c in conflicts[:10])
    return [row["path"] for row in found], "\n".join(lines), failures


def augment_params(params: dict, frag: dict, ws) -> dict:
    """终态目标 verify 的参数增强（幂等；无 goal 原样返回）。"""
    goal = (frag or {}).get("goal") if isinstance(frag, dict) else None
    if not isinstance(goal, dict) or not goal:
        return params
    deps = str((params or {}).get("paths") or "")
    found, block, _failures = goal_context(ws, goal, deps)
    merged: list[str] = []
    for raw in [*deps.splitlines(), *found]:
        path = str(raw or "").strip()
        if path and path not in merged:
            merged.append(path)
    criteria = bool(goal.get("extensions") or goal.get("paths"))
    params["paths"] = "\n".join(merged)
    params["goal_contract"] = dict(goal)
    # 无机械目标契约（无扩展名/显式路径）→ 目标 verify 仍由模型终态裁决，
    # 但不启用机械门（避免“实现登录功能”这类无类型任务一律 unproven）。
    params["require_acceptance"] = criteria
    if block:
        base = str(params.get("result") or "").strip()
        params["result"] = f"{base}\n\n{block}".strip() if base else block
    return params


def evaluate_goal(goal: dict, ws, dep_paths: str = "",
                  *, require: bool = True) -> dict:
    """目标验收：目标扩展名/请求路径/依赖产物存在 + 自述失败排除。"""
    goal = dict(goal) if isinstance(goal, dict) else {}
    deps = [p.strip() for p in str(dep_paths or "").splitlines() if p.strip()]
    found = scan_artifacts(ws, goal.get("extensions") or [],
                           float(goal.get("since") or 0))
    items: list[AcceptanceItem] = []
    evidence: dict[str, bool] = {}
    seen: set[str] = set()

    def add(criterion: str, ok: bool) -> None:
        item_id = f"A{len(items) + 1}"
        items.append(AcceptanceItem(id=item_id, criterion=criterion,
                                    evidence_required="file_exists"))
        evidence[item_id] = bool(ok)

    for ext in goal.get("extensions") or []:
        hit = [row for row in found if row["ext"] == ext]
        add(f"最终产物存在：*.{ext}", bool(hit))
    for path in goal.get("paths") or []:
        if path in seen:
            continue
        seen.add(path)
        add(f"请求产物存在：{path}", ws.exists(path))
    for path in deps:
        if path in seen or path.startswith(".wuxing/"):
            continue
        seen.add(path)
        add(f"依赖产物存在：{path}", ws.exists(path))

    failures = scan_failure_markers(ws, deps)
    if failures:
        detail = "；".join(f"{row['path']}:{row['marker']}"
                          for row in failures[:3])
        add(f"依赖产物自述失败：{detail}", False)
    conflicts = manifest_conflicts(ws, deps)
    if conflicts:
        detail = "；".join(
            f"{c['path']} {c['field']}="
            + "/".join(str(v) for v in c["values"]) for c in conflicts[:3])
        add(f"跨产物声明冲突：{detail}", False)

    if not items:
        return {"verdict": "unproven", "missing": [],
                "reason": "no_goal_artifacts", "items": [], "evidence": {},
                "artifacts": found, "failures": failures,
                "conflicts": conflicts}
    result = evaluate(items, evidence)
    result.update({"items": items, "evidence": evidence,
                   "artifacts": found, "failures": failures,
                   "conflicts": conflicts, "require": bool(require)})
    return result
