"""工作区卫生检查（P2-D，2026-12-11）。

检测：`%VAR%` 字面路径 / 系统缓存目录拷贝 / 大二进制垃圾。
只报告，不删除；是否开跑前阻断由 `workspace_hygiene_block` 决定。
"""
from __future__ import annotations

import os
import pathlib
import re

VAR_RE = re.compile(r"%[A-Za-z_][A-Za-z0-9_]*%")
SYSTEM_CACHE_MARKERS = (
    "programdata/microsoft/windows/caches",
    "windows/system32",
    "windows/syswow64",
    "windows/temp",
    "winsxs",
    "$recycle.bin",
    "appdata/local/temp",
    "pagefile.sys",
    "hiberfil.sys",
    "swapfile.sys",
)
JUNK_SUFFIXES = frozenset({
    ".tmp", ".log", ".dmp", ".etl", ".bak", ".old", ".stackdump",
})
LARGE_BYTES = 50 * 1024 * 1024
_SKIP_DIRS = frozenset({
    ".git", ".wuxing", "node_modules", "__pycache__", ".pytest_cache",
    ".ruff_cache", ".venv", "venv",
})


def _kinds(rel: str, size: int, name: str) -> list[str]:
    """单路径分类（可多命中）；无命中返回空列表。"""
    low = rel.replace("\\", "/").lower()
    kinds: list[str] = []
    if any(VAR_RE.search(part) for part in rel.replace("\\", "/").split("/")):
        kinds.append("var-literal")
    if any(m in low for m in SYSTEM_CACHE_MARKERS):
        kinds.append("system-cache")
    suffix = pathlib.PurePosixPath(name).suffix.lower()
    if size >= LARGE_BYTES and suffix in JUNK_SUFFIXES:
        kinds.append("large-junk")
    return kinds


def scan(root, *, max_entries: int = 20000, max_depth: int = 8) -> dict:
    """有界扫描工作区，返回 {root, findings, scanned, truncated}。"""
    root = pathlib.Path(root)
    findings: list[dict] = []
    scanned = 0
    if not root.exists():
        return {"root": str(root), "findings": [], "scanned": 0,
                "truncated": False}
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = pathlib.Path(dirpath).relative_to(root)
        if len(rel_dir.parts) >= max_depth:
            dirnames[:] = []
        dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS]
        for d in dirnames:
            rel = (rel_dir / d).as_posix()
            for kind in _kinds(rel, 0, d):
                findings.append({"kind": kind, "path": rel, "detail": d})
        for name in filenames:
            scanned += 1
            if scanned > max_entries:
                return {"root": str(root), "findings": findings,
                        "scanned": scanned, "truncated": True}
            p = pathlib.Path(dirpath) / name
            rel = (rel_dir / name).as_posix()
            try:
                size = p.stat().st_size
            except OSError:
                continue
            kind_list = _kinds(rel, size, name)
            for kind in kind_list:
                findings.append({"kind": kind, "path": rel,
                                 "detail": f"{size} B"})
    findings.sort(key=lambda f: (f["kind"], f["path"]))
    return {"root": str(root), "findings": findings, "scanned": scanned,
            "truncated": False}


def format_note(report, limit: int = 10) -> str:
    """扫描结果 → 报告段（无命中返回空串）。"""
    findings = (report or {}).get("findings") or []
    if not findings:
        return ""
    lines = ["## 工作区卫生",
             f"- 发现 {len(findings)} 项可疑污染（只报告，不删除）："]
    for f in findings[:limit]:
        lines.append(f"- [{f['kind']}] {f['path']}（{f['detail']}）")
    if len(findings) > limit:
        lines.append(f"- …（另有 {len(findings) - limit} 项）")
    if (report or {}).get("truncated"):
        lines.append("- 扫描达到条目上限，结果可能不完整")
    return "\n".join(lines)
