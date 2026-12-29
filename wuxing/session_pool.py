"""碎片会话延续（FSC）——跨轮工作流键匹配 + 三重成本闸门。

设计：docs/WUXING_碎片会话延续_FSC_设计_2026-09-11.md
键：domain + 目录/标签集合（Top-2 前缀，来自碎片文本路径提及 + 依赖产物路径
+ C 通道工作流标签）；匹配：同域**精确键相等**（方案2 用户裁决 2026-09-12——
推翻初稿 Jaccard，见设计修订记录）；默认不按年龄淘汰（2026-11-15 用户裁决；0=不限，
另以 stale 标记提示陈旧）；
闸门：单会话字符上限 / 复用次数上限 / 池总预算；无键不发动（保守）；
同键并发由 key_lock 串行（orchestrator 持有锁执行单元）。
"""
import dataclasses
import logging
import re
import threading

logger = logging.getLogger(__name__)

_DIR_RE = re.compile(r"(?<![\w./\\-])([\w.-]+(?:/[\w.-]+)+)(?![\w./\\-])")
_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")
# C（用户裁决 2026-09-11）：显式工作流标签通道——plan 标注后碎片可直接键控
_TAG_RE = re.compile(r"(?:workstream[:：]|工作流[:：])\s*([\w\-./]+)")


def extract_dirs(*texts) -> set:
    """文本路径提及 → 目录前缀集合（文件去尾取父目录，再取 Top-2）。"""
    dirs = set()
    for t in texts:
        for m in _DIR_RE.finditer(str(t or "")):
            parts = m.group(1).strip("/").split("/")
            if len(parts) >= 2 and _EXT_RE.search(parts[-1]):
                parts = parts[:-1]  # 文件路径 → 取父目录（docs/api.md → docs）
            if parts:
                dirs.add("/".join(parts[:2]))
    return dirs


def extract_tags(*texts) -> set:
    """显式工作流标签（workstream:xxx / 工作流：xxx）——C 通道。"""
    tags = set()
    for t in texts:
        for m in _TAG_RE.finditer(str(t or "")):
            tags.add(m.group(1).strip("/"))
    return tags


def fsc_key(domain: str, frag_text: str, dep_paths: str):
    """工作流键 = (domain, 路径集合 ∪ 显式标签集合)；无键源 → None（不发动）。

    键源：碎片文本路径 / 依赖产物路径 / 显式工作流标签（C 通道）。
    """
    parts = extract_dirs(frag_text, dep_paths) | extract_tags(frag_text, dep_paths)
    if not parts:
        return None
    return (domain, frozenset(parts))


def _alnum_tokens(text: str) -> set:
    """词元集合（过滤纯标点——防「——」类 token 误配；jieba 缓存复用）。"""
    from wuxing.cache import _tokens_for_sim
    return {t for t in _tokens_for_sim(str(text or ""))
            if any(ch.isalnum() for ch in t)}


def extract_tag_contexts(text: str) -> list:
    """标签 + 上下文行（C 通道注入依据）——逐行扫描，去重保序（首行上下文）。"""
    out, seen = [], set()
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        for m in _TAG_RE.finditer(line):
            tag = m.group(1).strip("/")
            if tag and tag not in seen:
                seen.add(tag)
                out.append((tag, line))
    return out


def assign_tags(frags: list, items: list) -> dict:
    """标签 → 碎片分配（C 通道，A 阶段）：token 重叠取最高分；单标签全量兜底。

    - 多标签：各自寻最高分碎片（>0 才分配——宁缺毋滥，防强行合并幻觉）
    - 单标签：视为同一工作流——全量继承（使 execute 碎片继承标签）
    返回 {fragment_id: [tag, ...]}（保序）。
    """
    result = {f.get("fragment_id"): [] for f in frags}
    if not frags or not items:
        return result
    if len(items) == 1:
        tag = items[0][0]
        for f in frags:
            result[f.get("fragment_id")].append(tag)
        return result
    for tag, ctx in items:
        q = _alnum_tokens(ctx)
        best_fid, best = None, 0
        for f in frags:
            sim = len(q & _alnum_tokens(f.get("text", "")))
            if sim > best:
                best, best_fid = sim, f.get("fragment_id")
        if best_fid is not None and best > 0:
            result[best_fid].append(tag)
    return result


@dataclasses.dataclass
class FragmentRef:
    """L1 会话内索引（B1）：只存 T1 seq range，不存 messages。

    T1 off 仍用 `FragmentSession`（旧 messages 路径）；T1 on 走 ref。
    """

    key: tuple
    conversation_id: str
    domain: str
    unit_id: str
    seen_range: tuple
    own_range: tuple
    wave_id: str = ""
    created_round: int = 0
    last_round: int = 0
    reuse: int = 0
    scope_round: int = 0
    task_fp: str = ""
    profile: tuple = ()
    deliverables: tuple = ()
    stale: bool = False
    audited: bool = False
    audit_pending: bool = False
    chars: int = 0
    status: str = ""            # P0（2026-12-05）：单元终态（ok/failed/...）
    failure_class: str = ""     # P0：S1 失败分类（provider/budget/stalled）


class FragmentSession:
    __slots__ = (
        "audit_pending",
        "audited",
        "chars",
        "created_round",
        "deliverables",
        "domain",
        "key",
        "last_round",
        "messages",
        "profile",
        "reuse",
        "scope_round",
        "stale",
        "task_fp",
        "unit_id",
    )

    def __init__(self, key, domain, messages, unit_id, current_round, reused,
                 *, stale=False, task_fp="", profile=(), deliverables=(),
                 scope_round=None):
        self.key = key
        self.domain = domain
        self.messages = messages
        self.unit_id = unit_id
        self.created_round = current_round
        self.last_round = current_round
        self.chars = sum(len(str(m.get("content", ""))) for m in messages)
        self.reuse = 1 if reused else 0
        self.scope_round = int(scope_round if scope_round is not None
                               else current_round)
        self.audited = False        # 60% 审计已注入（一次）
        self.audit_pending = False  # 本次匹配时需注入审计指令
        self.stale = bool(stale)    # 陈旧提示（不硬淘汰）
        self.task_fp = str(task_fp or "")
        if isinstance(profile, dict):
            from wuxing.domain_table import DOMAIN_ORDER
            profile = tuple(profile.get(d, 0.0) for d in DOMAIN_ORDER)
        self.profile = tuple(float(x) for x in (profile or ()))
        self.deliverables = tuple(str(x) for x in (deliverables or ()))


class SessionPool:
    def __init__(self, retention_rounds: int = 0,
                 max_session_chars: int = 65536, max_reuse: int = 3,
                 total_char_budget: int = 262144,
                 context_window: int = 200000,
                 audit_ratio: float = 0.6, switch_ratio: float = 0.8,
                 stale_rounds: int = 4, workspace_id: str = "",
                 persist_path=None):
        self.retention_rounds = max(0, int(retention_rounds))
        self.stale_rounds = max(0, int(stale_rounds))
        self.max_session_chars = max_session_chars
        self.max_reuse = max_reuse
        self.total_char_budget = total_char_budget
        # 上下文窗口机制（2026-09-11 设计）：会话单独计算占用率
        self.context_window = max(1, int(context_window))
        self.audit_ratio = audit_ratio
        self.switch_ratio = switch_ratio
        self.workspace_id = str(workspace_id or "")
        self.persist_path = persist_path
        self.round_base = 0
        self._sessions = {}          # key -> FragmentSession（同键一条，T1 off）
        self._refs = {}              # key -> FragmentRef（T1 on；不存 messages）
        self._locks = {}             # key -> threading.Lock（同键串行）
        self._owners = {}            # key -> 持锁线程 ident（L1 所有权跟踪）
        self._guard = threading.Lock()
        self._events = []            # 窗口事件队列（编排层 drain 落 trace）
        self._switched = set()       # 刚触发切换的键（编排层 80% 询问判定）
        self._stats = {"matched": 0, "reused": 0, "evicted": 0,
                       "over_window": 0, "pool_size": 0,
                       "audited": 0, "switched": 0,
                       "keyed": 0, "unkeyed": 0}

    def key_lock(self, key) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def acquire_key(self, key, blocking: bool = True) -> bool:
        """获取同键锁并登记持锁线程（L1 单元执行期）。"""
        lock = self.key_lock(key)
        ok = lock.acquire(blocking=blocking)
        if ok:
            with self._guard:
                self._owners[key] = threading.get_ident()
        return ok

    def release_key(self, key) -> None:
        """释放同键锁；先清所有权，任何异常不阻断锁释放。"""
        with self._guard:
            self._owners.pop(key, None)
        self.key_lock(key).release()

    def lock_state(self, key) -> tuple[bool, bool]:
        """返回 (是否被持, 持锁者是否当前线程)——L2 只读判定用。"""
        with self._guard:
            owner = self._owners.get(key)
        return (owner is not None, owner == threading.get_ident())

    def mark_audited(self, key):
        """审计指令已注入（一次）——清除待办，后续不重复。"""
        with self._guard:
            s = self._sessions.get(key)
            if s is not None:
                s.audited = True
                s.audit_pending = False
                self._stats["audited"] += 1

    def drain_events(self) -> list:
        """取走窗口事件（编排层落 trace）。"""
        with self._guard:
            ev, self._events = self._events, []
            return ev

    def match(self, domain, key, current_round, task_fp=None,
              scope_round=None):
        """匹配保留会话：同域 + 轮龄/字符/复用闸门内；窗口双阈值：
        60% 标记审计（一次）；80% 切换（不再延续 + 事件）。

        retention_rounds=0 → 不按年龄淘汰；超过 stale_rounds 或 task_fp 变化
        只标记 stale（编排层注入陈旧提示），不拒绝复用。
        """
        if key is None:
            return None
        with self._guard:
            s = self._sessions.get(key)
        if s is None or s.domain != domain:
            return None
        if (scope_round is not None
                and int(s.scope_round) != int(scope_round)):
            # 同轮 scope：跨轮不命中（不淘汰——其他 scope 可能仍在使用）
            return None
        age = max(0, int(current_round) - int(s.last_round))
        if self.retention_rounds and age > self.retention_rounds:
            self._evict(s.key, "age")
            return None
        if s.chars > self.max_session_chars or s.reuse >= self.max_reuse:
            return None
        s.stale = bool(
            (self.stale_rounds and age > self.stale_rounds)
            or (task_fp and s.task_fp and str(task_fp) != s.task_fp))
        ratio = s.chars / self.context_window
        if ratio >= self.switch_ratio:
            # 80%：切换新会话（旧会话归档不复用；共享机制在新会话交接）
            self._evict(s.key, "switch")
            with self._guard:
                self._stats["switched"] += 1
                self._switched.add(s.key)
                self._events.append({"event": "session_switched", "key": s.key,
                                     "ratio": round(ratio, 3)})
            return None
        s.audit_pending = bool(ratio >= self.audit_ratio and not s.audited)
        with self._guard:
            self._stats["matched"] += 1
        return s

    def match_ref(self, key, domain, current_round, *, conversation_id,
                  scope_round=None, task_fp=None):
        """T1 on：匹配 FragmentRef（同会话 + 同 scope；跨会话永不命中）。"""
        if key is None:
            return None
        with self._guard:
            ref = self._refs.get(key)
        if ref is None or ref.domain != domain:
            return None
        if str(ref.conversation_id) != str(conversation_id or ""):
            return None
        if (scope_round is not None
                and int(ref.scope_round) != int(scope_round)):
            return None
        age = max(0, int(current_round) - int(ref.last_round))
        if self.retention_rounds and age > self.retention_rounds:
            self._evict_ref(ref.key)
            return None
        if ref.chars > self.max_session_chars or ref.reuse >= self.max_reuse:
            return None
        ref.stale = bool(
            (self.stale_rounds and age > self.stale_rounds)
            or (task_fp and ref.task_fp and str(task_fp) != ref.task_fp))
        ratio = ref.chars / self.context_window
        if ratio >= self.switch_ratio:
            self._evict_ref(ref.key)
            with self._guard:
                self._stats["switched"] += 1
                self._switched.add(ref.key)
                self._events.append({"event": "session_switched",
                                     "key": ref.key,
                                     "ratio": round(ratio, 3)})
            return None
        ref.audit_pending = bool(ratio >= self.audit_ratio and not ref.audited)
        with self._guard:
            self._stats["matched"] += 1
        return ref

    def retain_ref(self, key, *, domain, unit_id, conversation_id, seen_range,
                   own_range, current_round, wave_id="", task_fp="",
                   profile=(), deliverables=(), scope_round=None, chars=0,
                   status="", failure_class=""):
        """T1 on：保留/更新 FragmentRef（不存 messages；chars 由调用方传入）。"""
        if key is None:
            return None
        with self._guard:
            old = self._refs.get(key)
        base_profile = profile or (old.profile if old is not None else ())
        if isinstance(base_profile, dict):
            from wuxing.domain_table import DOMAIN_ORDER
            base_profile = tuple(base_profile.get(d, 0.0)
                                 for d in DOMAIN_ORDER)
        base_deliverables = (deliverables if deliverables
                             else (old.deliverables if old is not None else ()))
        ref = FragmentRef(
            key=key, conversation_id=str(conversation_id or ""),
            domain=str(domain), unit_id=str(unit_id),
            seen_range=(int(seen_range[0]), int(seen_range[1])),
            own_range=(int(own_range[0]), int(own_range[1])),
            wave_id=str(wave_id or ""),
            created_round=int(old.created_round if old is not None
                              else current_round),
            last_round=int(current_round),
            reuse=int(old.reuse + 1 if old is not None else 0),
            scope_round=int(scope_round if scope_round is not None
                            else current_round),
            task_fp=str(task_fp or (old.task_fp if old is not None else "")),
            profile=tuple(float(x) for x in (base_profile or ())),
            deliverables=tuple(str(x) for x in (base_deliverables or ())),
            stale=bool(old.stale if old is not None else False),
            audited=bool(old.audited if old is not None else False),
            chars=int(chars or 0),
            status=str(status or ""),
            failure_class=str(failure_class or ""))
        with self._guard:
            self._refs[key] = ref
            self._stats["reused"] += 1 if old is not None else 0
            self._evict_budget()
            self._stats["pool_size"] = len(self._sessions) + len(self._refs)
        return ref

    def _evict_ref(self, key):
        with self._guard:
            if self._refs.pop(key, None) is not None:
                self._stats["evicted"] += 1
                self._stats["pool_size"] = len(self._sessions) + len(self._refs)

    def note_fragment(self, keyed: bool) -> None:
        """碎片键覆盖口径（A2）：每次单元运行登记一次。

        覆盖率 = keyed/(keyed+unkeyed)——mock 验收与真机报告共用同一口径。
        """
        with self._guard:
            self._stats["keyed" if keyed else "unkeyed"] += 1

    def consume_switched(self, key) -> bool:
        """取走该键的「刚发生切换」标记（编排层 80% 询问判定——至多一次）。

        B4（六轮审查）：设计 §4——auto_confirm=False 时应询问用户；
        该标记使编排层可区分「未命中」与「切换」。
        """
        with self._guard:
            if key in self._switched:
                self._switched.discard(key)
                return True
            return False

    def retain(self, key, domain, messages, unit_id, current_round, reused=False,
               *, task_fp="", profile=(), deliverables=(), scope_round=None):
        """保留（或更新）会话——延续时继承创建轮与复用计数。"""
        if key is None:
            return None
        msgs = [dict(m) for m in messages]
        old = self._sessions.get(key)
        s = FragmentSession(
            key, domain, msgs, unit_id, current_round, reused,
            task_fp=task_fp or (old.task_fp if old is not None else ""),
            profile=profile or (old.profile if old is not None else ()),
            deliverables=deliverables or (old.deliverables if old is not None else ()),
            scope_round=scope_round)
        if reused and old is not None:
            s.created_round = old.created_round
            s.reuse = old.reuse + 1
            # B1（六轮审查）：审计「一次」语义跨换代保持——retain 新建对象
            # 若不继承 audited，60% 审计会在每次延续时重复注入
            s.audited = old.audited
        with self._guard:
            self._sessions[key] = s
            self._stats["reused"] += 1 if reused else 0
            self._evict_budget()
            self._stats["pool_size"] = len(self._sessions) + len(self._refs)
            # C1（六轮审查）：统计自增必须在 _guard 内（并发口径）
            if s.chars > self.max_session_chars * 0.6:
                self._stats["over_window"] += 1
        return s

    def _evict_locked(self, key):
        """淘汰（调用方持 _guard）。"""
        if self._sessions.pop(key, None) is not None:
            self._stats["evicted"] += 1
            self._stats["pool_size"] = len(self._sessions) + len(self._refs)

    def _evict(self, key, reason):
        with self._guard:
            self._evict_locked(key)

    def _evict_budget(self):
        """池总预算淘汰（调用方必须持 _guard——避免重入死锁）。"""
        while True:
            items = ([("session", s) for s in self._sessions.values()]
                     + [("ref", r) for r in self._refs.values()])
            if (not items
                    or sum(int(s.chars) for _, s in items)
                    <= self.total_char_budget):
                return
            kind, oldest = min(items, key=lambda x: int(x[1].last_round))
            if kind == "session":
                self._evict_locked(oldest.key)
            else:
                self._refs.pop(oldest.key, None)
                self._stats["evicted"] += 1
                self._stats["pool_size"] = (len(self._sessions)
                                            + len(self._refs))

    def snapshot_stats(self, current_round, stale_rounds: int | None = None) -> dict:
        """池快照统计（Phase 0 观测；不改行为）。"""
        threshold = self.stale_rounds if stale_rounds is None else int(stale_rounds)
        with self._guard:
            sessions = (list(self._sessions.values())
                        + list(self._refs.values()))
        ages = sorted(max(0, int(current_round) - int(s.last_round))
                      for s in sessions)
        chars = [int(s.chars) for s in sessions]
        reuse = [int(s.reuse) for s in sessions]
        return {
            "pool_size": len(sessions),
            "age_max": ages[-1] if ages else 0,
            "age_p50": ages[len(ages) // 2] if ages else 0,
            "reuse_max": max(reuse, default=0),
            "chars_max": max(chars, default=0),
            "stale": sum(1 for a in ages if a > threshold),
        }

    def refs(self) -> list:
        """B3：当前池内 L1 refs（只读快照）。"""
        with self._guard:
            return list(self._refs.values())

    def connected_records(self, exclude_units=()) -> list:
        """L2 快照候选：[(session|ref, locked_by_other)]；排除同波兄弟。"""
        excluded = {str(x) for x in (exclude_units or ())}
        with self._guard:
            items = ([s for s in self._sessions.values()
                      if str(s.unit_id) not in excluded]
                     + [r for r in self._refs.values()
                        if str(r.unit_id) not in excluded])
        out = []
        for s in items:
            held, owner_current = self.lock_state(s.key)
            out.append((s, bool(held and not owner_current)))
        return out

    def max_last_round(self) -> int:
        with self._guard:
            return max((int(s.last_round) for s in
                        list(self._sessions.values()) + list(self._refs.values())),
                       default=0)

    def export_sessions(self) -> list[dict]:
        """导出可持久化记录（T1 on=ref ranges；T1 off=messages）。"""
        with self._guard:
            sessions = list(self._sessions.values())
            refs = list(self._refs.values())
        rows = []
        for s in sessions:
            domain, parts = s.key
            rows.append({
                "key": [str(domain), sorted(str(x) for x in parts)],
                "domain": str(s.domain),
                "unit_id": str(s.unit_id),
                "messages": [dict(m) for m in s.messages],
                "created_round": int(s.created_round),
                "last_round": int(s.last_round),
                "reuse": int(s.reuse),
                "audited": bool(s.audited),
                "stale": bool(s.stale),
                "task_fp": str(s.task_fp),
                "scope_round": int(s.scope_round),
                "profile": list(s.profile),
                "deliverables": list(s.deliverables),
            })
        for r in refs:
            domain, parts = r.key
            rows.append({
                "shape": "ref",
                "key": [str(domain), sorted(str(x) for x in parts)],
                "conversation_id": str(r.conversation_id),
                "domain": str(r.domain),
                "unit_id": str(r.unit_id),
                "seen_range": [int(r.seen_range[0]), int(r.seen_range[1])],
                "own_range": [int(r.own_range[0]), int(r.own_range[1])],
                "wave_id": str(r.wave_id),
                "created_round": int(r.created_round),
                "last_round": int(r.last_round),
                "reuse": int(r.reuse),
                "audited": bool(r.audited),
                "stale": bool(r.stale),
                "task_fp": str(r.task_fp),
                "scope_round": int(r.scope_round),
                "profile": list(r.profile),
                "deliverables": list(r.deliverables),
                "chars": int(r.chars),
                "status": str(r.status),
                "failure_class": str(r.failure_class),
            })
        return rows

    def restore(self, rows) -> int:
        """从持久化记录恢复（坏行跳过；不阻断启动）。"""
        restored = 0
        with self._guard:
            for row in rows or ():
                try:
                    kd, kp = row["key"]
                    if not isinstance(kp, (list, tuple, set)):
                        raise TypeError("key parts 非集合")
                    key = (str(kd), frozenset(str(x) for x in kp))
                    if str(row.get("shape") or "") == "ref":
                        seen = row["seen_range"]
                        own = row["own_range"]
                        self._refs[key] = FragmentRef(
                            key=key,
                            conversation_id=str(
                                row.get("conversation_id") or ""),
                            domain=str(row.get("domain") or kd),
                            unit_id=str(row.get("unit_id") or ""),
                            seen_range=(int(seen[0]), int(seen[1])),
                            own_range=(int(own[0]), int(own[1])),
                            wave_id=str(row.get("wave_id") or ""),
                            created_round=int(row.get("created_round") or 0),
                            last_round=int(row.get("last_round") or 0),
                            reuse=int(row.get("reuse") or 0),
                            scope_round=int(row.get("scope_round") or 0),
                            task_fp=str(row.get("task_fp") or ""),
                            profile=tuple(row.get("profile") or ()),
                            deliverables=tuple(row.get("deliverables") or ()),
                            stale=bool(row.get("stale")),
                            audited=bool(row.get("audited")),
                            chars=int(row.get("chars") or 0),
                            status=str(row.get("status") or ""),
                            failure_class=str(row.get("failure_class") or ""))
                        restored += 1
                        continue
                    msgs = [dict(m) for m in (row.get("messages") or [])
                            if isinstance(m, dict)]
                    s = FragmentSession(
                        key, str(row.get("domain") or kd), msgs,
                        str(row.get("unit_id") or ""),
                        int(row.get("created_round") or 0),
                        bool(row.get("reuse")),
                        stale=bool(row.get("stale")),
                        task_fp=str(row.get("task_fp") or ""),
                        profile=row.get("profile") or (),
                        deliverables=row.get("deliverables") or (),
                        scope_round=row.get("scope_round"),
                    )
                    s.last_round = int(row.get("last_round") or s.created_round)
                    s.reuse = int(row.get("reuse") or 0)
                    s.audited = bool(row.get("audited"))
                    s.audit_pending = False
                    self._sessions[key] = s
                    restored += 1
                except (KeyError, TypeError, ValueError):
                    # 单行损坏跳过（启动不阻断；不静默丢整池）
                    continue
            self._stats["pool_size"] = len(self._sessions) + len(self._refs)
            self.round_base = max(
                (int(s.last_round) for s in
                 list(self._sessions.values()) + list(self._refs.values())),
                default=0)
        return restored

    def load_persisted(self) -> int:
        if not self.persist_path:
            return 0
        from wuxing.fsc_store import load_pool
        rows = load_pool(self.persist_path, self.workspace_id)
        return self.restore(rows) if rows else 0

    def persist(self) -> bool:
        """原子写池；失败只记日志（不阻断任务）。"""
        if not self.persist_path:
            return False
        try:
            from wuxing.fsc_store import save_pool
            save_pool(self.persist_path, self.workspace_id,
                      self.export_sessions())
            return True
        except (OSError, TypeError, ValueError) as exc:
            logger.debug("FSC 池持久化失败（不阻断）：%s", exc)
            return False

    def stats(self) -> dict:
        with self._guard:
            self._stats["pool_size"] = len(self._sessions) + len(self._refs)
            return dict(self._stats)
