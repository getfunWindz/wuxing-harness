"""FSC-L2：跨键只读连通层（Phase 2.4-2.6）。

只读：不修改源会话；prefix 只复制消息，digest 只读取摘要。
稳定性：快照由编排器在波次开始时冻结；本模块只做确定性评分/选择。
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from wuxing.domain_table import DOMAIN_ORDER


def _parts(key) -> set:
    try:
        return {str(x) for x in key[1]}
    except (TypeError, IndexError):
        return set()


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _vec(profile) -> tuple:
    if isinstance(profile, dict):
        return tuple(float(profile.get(d, 0.0)) for d in DOMAIN_ORDER)
    if isinstance(profile, (list, tuple)) and len(profile) == len(DOMAIN_ORDER):
        return tuple(float(x) for x in profile)
    return (0.0, 0.0, 0.0, 0.0)


def _cosine(a, b) -> float:
    va, vb = _vec(a), _vec(b)
    na = sum(x * x for x in va) ** 0.5
    nb = sum(x * x for x in vb) ** 0.5
    if na <= 0 or nb <= 0:
        return 0.0
    return sum(x * y for x, y in zip(va, vb)) / (na * nb)


def _q(x: float) -> float:
    return round(round(float(x) / 0.05) * 0.05, 2)


@dataclass(frozen=True)
class L2Candidate:
    session: object
    score: float
    key_overlap: float
    profile_sim: float
    deliverable_overlap: float
    mode: str          # "digest" | "prefix"
    reason: str
    locked: bool = False


class ClosureSnapshot:
    """FSC-L2 的 closure 适配器（批6b）：只读、digest-only。

    closure 没有 FragmentSession 的 key/profile/messages；这里用 side.artifacts
    做键与交付物，用 main_text 做 digest 正文。匹配策略在 L2Snapshot 内：
    只接受 task_fp 相同或交付物重叠，永不 prefix。
    """

    kind = "closure"

    def __init__(self, closure: dict):
        data = closure if isinstance(closure, dict) else {}
        side = data.get("side") or {}
        paths: list = []
        for item in side.get("artifacts") or ():
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "")
            if path and path not in paths:
                paths.append(path)
        text = str(data.get("main_text") or "")
        self.closure = data
        self.closure_id = str(data.get("closure_id") or "")
        self.task_fp = str(data.get("task_id") or "")
        self.conversation_id = str(data.get("session_id") or "")
        self.key = ("closure", frozenset(paths))
        self.domain = "closure"
        self.profile = ()
        self.deliverables = tuple(paths)
        self.messages = ({"role": "assistant", "content": text},)
        self.stale = False
        self.created_round = 0
        self.last_round = 0
        self.unit_id = self.closure_id
        self.chars = len(text)


class L2Snapshot:
    """波次开始冻结的只读候选集；同波兄弟不进入（由编排器排除）。"""

    def __init__(self, sessions, cfg=None, resolver=None,
                 scope="conversation", current_conversation_id="",
                 closures=()):
        items = []
        for item in (sessions or ()):
            if isinstance(item, tuple) and len(item) == 2:
                sess, locked = item
            else:
                sess, locked = item, False
            items.append((sess, bool(locked)))
        for closure in (closures or ()):
            items.append((ClosureSnapshot(closure), False))
        self.sessions = tuple(items)
        self.min_score = float(getattr(cfg, "fsc_connected_min_score", 0.60))
        self.prefix_score = float(getattr(cfg, "fsc_connected_prefix_score", 0.85))
        self.cross_domain = bool(
            getattr(cfg, "fsc_connected_cross_domain_digest", True))
        self.locked_digest = bool(
            getattr(cfg, "fsc_connected_locked_digest", True))
        self.max_sources = max(1, int(getattr(cfg, "fsc_connected_max_sources", 2)))
        self.digest_chars = max(200, int(
            getattr(cfg, "fsc_connected_digest_chars", 4000)))
        # B1：T1 ref 的 messages 由 resolver 从 range 物化（不依赖 session.messages）
        self.resolver = resolver
        # D2：默认 conversation scope；workspace 为显式跨会话只读
        self.scope = str(scope or "conversation")
        self.current_conversation_id = str(current_conversation_id or "")

    def _score(self, session, key, domain, profile, deliverables,
               allow_prefix: bool, task_fp=None,
               locked: bool = False) -> L2Candidate | None:
        if getattr(session, "kind", "") == "closure":
            return self._score_closure(session, deliverables, task_fp)
        cur_parts = _parts(key)
        ses_parts = _parts(getattr(session, "key", None))
        key_overlap = _jaccard(cur_parts, ses_parts)
        profile_sim = _cosine(profile, getattr(session, "profile", ()))
        deliv = _jaccard({str(x) for x in (deliverables or ())},
                         {str(x) for x in (getattr(session, "deliverables", ()) or ())})
        keyless = not cur_parts
        if keyless:
            # 无键只能靠 profile/交付物；key_overlap 恒 0，不应把它算成低分。
            score = _q(0.70 * profile_sim + 0.30 * deliv)
        else:
            # 真实数据：碎片 deliverables 常为空，不能让它把跨键 digest
            # 压到 min 以下；digest 主要看 profile + 键重叠。
            score = _q(0.60 * profile_sim + 0.40 * key_overlap)
        same_domain = str(getattr(session, "domain", "")) == str(domain)
        stale = bool(getattr(session, "stale", False)) or bool(
            task_fp and getattr(session, "task_fp", "")
            and str(task_fp) != str(getattr(session, "task_fp", "")))

        prefix = (allow_prefix and same_domain and not stale and not keyless
                  and not locked and score >= self.prefix_score
                  and profile_sim >= 0.85)
        digest_ok = (score >= self.min_score and profile_sim >= 0.75
                     and (same_domain or self.cross_domain))
        if locked:
            digest_ok = digest_ok and self.locked_digest
        if keyless:
            digest_ok = digest_ok and profile_sim >= 0.90
        if prefix:
            return L2Candidate(session, score, round(key_overlap, 4),
                               round(profile_sim, 4), round(deliv, 4),
                               "prefix", "same_domain_high_score",
                               locked=locked)
        if digest_ok:
            reason = "cross_domain" if not same_domain else "same_domain"
            if stale:
                reason += "_stale"
            if keyless:
                reason += "_keyless"
            if locked:
                reason += "_locked_readonly"
            return L2Candidate(session, score, round(key_overlap, 4),
                               round(profile_sim, 4), round(deliv, 4),
                               "digest", reason, locked=locked)
        return None

    @staticmethod
    def _score_closure(session, deliverables, task_fp) -> L2Candidate | None:
        """closure 只做 digest：task_fp 相同或交付物重叠；永不 prefix。"""
        cur = {str(x) for x in (deliverables or ())}
        ref = {str(x) for x in (getattr(session, "deliverables", ()) or ())}
        overlap = _jaccard(cur, ref)
        task_match = bool(task_fp and getattr(session, "task_fp", "")
                          and str(task_fp) == str(session.task_fp))
        if task_match:
            score, reason = 0.90, "closure_task"
        elif overlap >= 0.5:
            score, reason = _q(0.70 + 0.30 * overlap), "closure_artifacts"
        else:
            return None
        return L2Candidate(session, score, round(overlap, 4), 0.0,
                           round(overlap, 4), "digest", reason)

    def match(self, key, domain, profile, deliverables,
              allow_prefix: bool = True, task_fp=None, *,
              current_conversation_id=None, scope=None) -> list[L2Candidate]:
        """返回确定性候选（按分数/轮次/ID）；margin 内 prefix 降级 digest。"""
        cands = []
        _scope = str(scope if scope is not None else self.scope)
        _conv = str(current_conversation_id
                    if current_conversation_id is not None
                    else self.current_conversation_id)
        for session, locked in self.sessions:
            if _scope == "conversation" and _conv:
                _cid = str(getattr(session, "conversation_id", "") or "")
                if getattr(session, "kind", "") == "closure":
                    # closure 必须带会话 ID；旧 closure 无 ID 不跨会话命中
                    if _cid != _conv:
                        continue
                elif _cid and _cid != _conv:
                    continue
            c = self._score(session, key, domain, profile, deliverables,
                            allow_prefix, task_fp=task_fp, locked=locked)
            if c is not None:
                cands.append(c)
        cands.sort(key=lambda c: (-c.score,
                                  -int(getattr(c.session, "created_round", 0)),
                                  str(getattr(c.session, "unit_id", ""))))
        if len(cands) >= 2 and (cands[0].score - cands[1].score) < 0.10:
            if cands[0].mode == "prefix":
                cands[0] = replace(cands[0], mode="digest",
                                   reason="prefix_ambiguous")
            cands = cands[:1]
        return cands[:self.max_sources]

    @staticmethod
    def _digest_messages(messages, max_chars: int) -> str:
        lines = []
        for m in list(messages or ())[-8:]:
            role = str(m.get("role") or "")
            text = " ".join(str(m.get("content") or "").split())
            if text:
                lines.append(f"- {role}: {text[:300]}")
        body = "\n".join(lines)
        return body[:max_chars]

    def label(self, candidate: L2Candidate) -> str:
        s = candidate.session
        key = getattr(s, "key", ("", ()))
        parts = ",".join(sorted(_parts(key)))
        lock_txt = " · 锁定只读" if candidate.locked else ""
        return (f"[跨键连通上下文 · 只读 · 来源 {parts or '(无键)'} · "
                f"轮次 {getattr(s, 'last_round', 0)} · "
                f"相似度 {candidate.score:.2f}{lock_txt} · {candidate.reason}]")

    def digest(self, candidate: L2Candidate) -> str:
        if getattr(candidate.session, "kind", "") == "closure":
            messages = getattr(candidate.session, "messages", ())
        elif self.resolver is not None:
            messages = self.resolver(candidate.session)
        else:
            messages = getattr(candidate.session, "messages", ())
        body = self._digest_messages(messages, self.digest_chars)
        if not body:
            return ""
        tail = "若与当前任务/计划/验收冲突，以当前任务/计划/验收为准。"
        return f"{self.label(candidate)}\n{body}\n{tail}"
