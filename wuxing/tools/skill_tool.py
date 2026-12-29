"""load_skill / search_skills 工具（SK T2：渐进披露第二/三层 + 本地检索）。"""
import pathlib

from wuxing.protocols import Tool, ToolResult

SKILL_FILE_MAX_BYTES = 1_048_576
_SKILL_LOAD_LIMIT_CAP = 60000


def _slice_with_hint(text: str, offset: int, limit: int) -> tuple:
    """A6：字符区间切片 + 截断提示。返回 (片段, 提示|None)。"""
    total = len(text)
    if total == 0:
        return "", None
    if offset >= total:
        return "", f"（offset={offset} 已超过总长度 {total} 字符）"
    chunk = text[offset:offset + limit]
    end = offset + len(chunk)
    if end >= total:
        if offset > 0:
            return chunk, (f"（已显示 {offset + 1}-{end} / 共 {total} 字符；"
                           "已到末尾）")
        return chunk, None
    return chunk, (f"…（已截断：共 {total} 字符，已显示 {offset + 1}-{end}；"
                   f"用 offset={end} 继续读取，limit 可调）")


class LoadSkillTool(Tool):
    def __init__(self, skills, max_chars: int = 12000):
        self._skills = skills  # SkillRegistry（Engine 装配）
        self._max_chars = int(max_chars or 0)

    def name(self):
        return "load_skill"

    def description(self):
        return ("加载指定技能的完整内容（渐进披露详情层——按需使用）；"
                "默认读 SKILL.md 并披露 [技能目录]/脚本/附属文件；"
                "超长时用 offset/limit 分段继续读取；"
                "file 参数可读取技能目录内的附属文件（如 references/xxx.md，"
                "仅相对路径）")

    def input_schema(self):
        # L2-2 修正：required 与 properties/execute 对齐（旧 schema required=["name"]
        # 与 skill_name 不一致——参数校验层暴露此不一致，手工校验曾掩盖）
        return {"type": "object", "properties": {
            "skill_name": {"type": "string"},
            "file": {"type": "string"},
            "offset": {"type": "integer"},
            "limit": {"type": "integer"}}, "required": ["skill_name"]}

    def permission(self):
        return {"read": True, "write": False, "execute": False,
                "network": False, "destructive": False}

    @staticmethod
    def _safe_skill_file(skill_dir, rel):
        """A5：技能目录内相对路径校验。返回 (Path|None, error|None)。"""
        raw = str(rel or "").strip().replace("\\", "/")
        if not raw or raw.startswith("/") or ":" in raw:
            return None, (f"load_skill: 非法文件路径（仅允许技能目录内相对路径）："
                          f"{rel!r}")
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if not parts or any(p == ".." for p in parts):
            return None, f"load_skill: 非法文件路径（不得含 ..）：{rel!r}"
        root = pathlib.Path(skill_dir).resolve()
        target = root / "/".join(parts)
        try:
            resolved = target.resolve()
        except OSError:
            return None, f"load_skill: 无法解析路径：{rel!r}"
        if resolved != root and root not in resolved.parents:
            return None, f"load_skill: 非法文件路径（越界）：{rel!r}"
        if not resolved.is_file():
            return None, f"load_skill: 文件不存在：{rel!r}"
        return resolved, None

    def execute(self, skill_name="", file=None, offset=0, limit=None, **kw):
        if not skill_name:
            return ToolResult(status="error", tool_name=self.name(),
                              error="load_skill: skill_name 必填")
        if self._skills is None:
            return ToolResult(status="error", tool_name=self.name(),
                              error="load_skill: 技能注册表未装配")
        from wuxing.skill_state import is_disabled
        if is_disabled(skill_name):
            return ToolResult(status="error", tool_name=self.name(),
                              error=f"load_skill: 技能已停用：{skill_name}")
        # E2-1（B5）：模型调用开关——仅用户技能不可由模型加载（fail-closed）
        try:
            info = (self._skills.index() or {}).get(skill_name)
        except Exception:
            info = None
        if info is not None and info.get("model_invocable", True) is False:
            return ToolResult(
                status="error", tool_name=self.name(),
                error=(f"load_skill: 技能不可由模型调用"
                       f"（model_invocable=false）：{skill_name}"))
        detail = self._skills.get_detail(skill_name)
        if detail is None:
            return ToolResult(status="error", tool_name=self.name(),
                              error=f"load_skill: 未找到技能 {skill_name}")
        try:
            off = max(0, int(offset or 0))
        except (TypeError, ValueError):
            off = 0
        try:
            lim = int(limit) if limit is not None else (
                self._max_chars or 12000)
        except (TypeError, ValueError):
            lim = self._max_chars or 12000
        lim = max(1, min(lim, _SKILL_LOAD_LIMIT_CAP))
        path = str(detail.get("path") or "")
        body_budget = self._max_chars if (limit is None and self._max_chars)             else lim
        # A5：第三层读取——技能目录内附属文件
        if file:
            target, err = self._safe_skill_file(path, file)
            if err:
                return ToolResult(status="error", tool_name=self.name(),
                                  error=err)
            try:
                if target.stat().st_size > SKILL_FILE_MAX_BYTES:
                    return ToolResult(
                        status="error", tool_name=self.name(),
                        error=(f"load_skill: 文件过大（>"
                               f"{SKILL_FILE_MAX_BYTES} 字节）：{file}"))
                text = target.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                return ToolResult(
                    status="error", tool_name=self.name(),
                    error=(f"load_skill: 读取失败 {file}："
                           f"{type(exc).__name__}: {exc}"))
            chunk, hint = _slice_with_hint(text, off, lim)
            head = (f"[技能文件] {str(file).strip()}（技能 {skill_name}；"
                    f"共 {len(text)} 字符）")
            lines = [head]
            if path:
                lines.append(f"[技能目录] {path}")
            lines.append(chunk)
            if hint:
                lines.append(hint)
            return ToolResult(status="ok", tool_name=self.name(),
                              content="\n\n".join(x for x in lines if x))
        content = detail["content"]
        chunk, hint = _slice_with_hint(content, off, body_budget)
        meta: list[str] = []
        if path:
            meta.append(f"[技能目录] {path}")
        scripts = detail.get("scripts") or []
        if scripts:
            parts = []
            for script in scripts:
                if path:
                    full = pathlib.Path(path) / "scripts" / str(script)
                    parts.append(f"scripts/{script}（{full}）")
                else:
                    parts.append(f"scripts/{script}")
            meta.append("（脚本：" + "、".join(parts) + "）")
        aux = detail.get("aux") or {}
        for key in ("references", "assets", "templates", "examples"):
            files = list(aux.get(key) or [])
            if files:
                meta.append(f"[{key}] " + "、".join(str(x) for x in files))
        out = chunk
        if hint:
            out += "\n\n" + hint
        if meta:
            out += "\n\n" + "\n".join(meta)
        # C2：收益台账（复用计数；观测不阻断）
        from wuxing.skill_ledger import record_event
        record_event(getattr(self._skills, "user_dir", None), "loaded",
                     skill_name, source="load_skill")
        return ToolResult(status="ok", content=out, tool_name=self.name())


class SearchSkillsTool(Tool):
    """本地技能检索（P2-A A2）：按关键词找候选，再用 load_skill 读全文。"""

    def __init__(self, skills):
        self._skills = skills

    def name(self):
        return "search_skills"

    def description(self):
        return ("按关键词检索本地技能（name/description/正文）——返回候选 "
                "name 与 description；需要全文再调用 load_skill")

    def input_schema(self):
        return {"type": "object", "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer"}}, "required": []}

    def permission(self):
        return {"read": True, "write": False, "execute": False,
                "network": False, "destructive": False}

    def execute(self, query="", limit=5, **kw):
        if self._skills is None:
            return ToolResult(status="error", tool_name=self.name(),
                              error="search_skills: 技能注册表未装配")
        try:
            lim = max(1, min(int(limit or 5), 10))
        except (TypeError, ValueError):
            lim = 5
        from wuxing.skill_state import load_disabled
        try:
            disabled = set(load_disabled())
        except Exception:
            disabled = set()
        from wuxing.skills import search_skills
        rows = search_skills(self._skills, str(query or ""), limit=lim,
                             disabled=disabled)
        q = str(query or "").strip()
        if not rows:
            return ToolResult(
                status="ok", tool_name=self.name(),
                content=(f"未找到匹配技能（查询：{q}）——可用 load_skill "
                         "查看现有技能，或用 find-skill 发现新技能"))
        lines = [f"找到 {len(rows)} 个技能（用 load_skill(skill_name) 读全文）："]
        for row in rows:
            desc = str(row.get("description") or "")
            if len(desc) > 200:
                desc = desc[:200] + "…"
            lines.append(f"- {row['name']}: {desc}")
        return ToolResult(status="ok", tool_name=self.name(),
                          content="\n".join(lines))


class InstallSkillTool(Tool):
    """P2-A A4：安装技能（确认门——用户明确同意才落盘；安装前查重）。"""

    def __init__(self, skills):
        self._skills = skills
        self._pending: dict = {}
        self._approved: dict = {}
        self._seq = 0

    def name(self):
        return "install_skill"

    def description(self):
        return ("安装一个新技能到用户级技能库（写入 SKILL.md 与可选 scripts）。"
                "必须先经用户确认：首次调用只发起确认（不落盘），用户允许后用相同参数"
                "再次调用才安装；同名技能已存在会拒绝；"
                "不得绕过本工具直接写 ~/.wuxing/skills")

    def input_schema(self):
        return {"type": "object", "properties": {
            "name": {"type": "string"},
            "description": {"type": "string"},
            "content": {"type": "string"},
            "scripts": {"type": "object"},
            "reason": {"type": "string"}},
            "required": ["name", "description", "content"]}

    def permission(self):
        return {"read": True, "write": True, "execute": False,
                "network": False, "destructive": False}

    @staticmethod
    def _hash(name, content, scripts) -> str:
        import hashlib
        import json
        payload = json.dumps(
            {"name": name, "content": content,
             "scripts": {str(k): str(v) for k, v in (scripts or {}).items()}},
            ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def execute(self, name="", description="", content="", scripts=None,
                reason="", **kw):
        if self._skills is None:
            return ToolResult(status="error", tool_name=self.name(),
                              error="install_skill: 技能注册表未装配")
        nm = str(name or "").strip()
        sk_md = str(content or "")
        scripts = ({str(k): str(v) for k, v in scripts.items()}
                   if isinstance(scripts, dict) else {})
        from wuxing.skills import validate_install_inputs
        try:
            validate_install_inputs(nm, sk_md)
        except ValueError as exc:
            return ToolResult(status="error", tool_name=self.name(),
                              error=str(exc))
        try:
            existing = self._skills.index().get(nm)
        except Exception:
            existing = None
        if existing is not None:
            return ToolResult(
                status="error", tool_name=self.name(),
                error=(f"install_skill: 同名技能已存在（{nm}；路径 "
                       f"{existing.get('path', '')}）——请换名或先卸载"))
        h = self._hash(nm, sk_md, scripts)
        if h in self._approved:
            self._approved.pop(h, None)
            try:
                from wuxing.skills import install_skill as _install
                path = _install(self._skills.user_dir, nm,
                                str(description or ""), sk_md, scripts or None)
            except (ValueError, OSError) as exc:
                return ToolResult(
                    status="error", tool_name=self.name(),
                    error=f"install_skill: {type(exc).__name__}: {exc}")
            return ToolResult(
                status="ok", tool_name=self.name(),
                content=(f"已安装技能 {nm} → {path}（注册表立即可见；"
                         "再用 load_skill 查看或 search_skills 检索）"))
        pid = next((k for k, v in self._pending.items()
                    if v.get("hash") == h), "")
        if not pid:
            self._seq += 1
            pid = f"ski-{h}-{self._seq}"
            self._pending[pid] = {"name": nm, "hash": h}
        from wuxing import confirm_copy
        payload = confirm_copy.skill_install_view(
            name=nm, agent_reason=str(reason or ""))
        return ToolResult(
            status="needs_answer", tool_name=self.name(),
            content=(f"[skill] 安装待确认：{nm}（尚未写入——等待用户选择 "
                     f"「{confirm_copy.INSTALL_ALLOW_LABEL}」或「拒绝」；"
                     "允许后用相同参数再次调用 install_skill 即可完成安装）"),
            pending_questions=[payload],
            pending_meta={"kind": "skill_install", "pending_id": pid,
                          "name": nm, "hash": h})

    def resolve(self, pending_id: str, approved: bool) -> dict:
        """确认答复 → 批准（标记 hash 待安装）/拒绝（丢弃待决）。"""
        pending = self._pending.pop(str(pending_id or ""), None)
        if pending is None:
            return {"resolved": False, "reason": "unknown_pending"}
        if approved:
            self._approved[pending["hash"]] = pending
        return {"resolved": True, "approved": bool(approved),
                "name": pending.get("name", "")}
