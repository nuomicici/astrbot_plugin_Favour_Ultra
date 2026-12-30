# session_sync.py
"""
会话同步规则引擎（支持精确匹配 / 通配符 / 正则表达式、双向/单向方向、UID 过滤、同步范围控制）。

规则字典规范（兼容旧版 {"a": ..., "b": ..., "enabled": true, "note": ""}）：
{
    "a": "aiocqhttp:GroupMessage:123456_*",
    "b": "aiocqhttp:FriendMessage:123456",
    "match_mode": "exact" | "wildcard" | "regex",
    "direction": "both" | "a_to_b" | "b_to_a",
    "sync_scope": "all" | "existing_only" | "existing_or_insert",
    "uid_filter": ["123456"],
    "enabled": true,
    "note": "",
}
"""
from __future__ import annotations

import fnmatch
import re
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

VALID_MATCH_MODES = ("exact", "wildcard", "regex")
VALID_DIRECTIONS = ("both", "a_to_b", "b_to_a")
VALID_SYNC_SCOPES = ("all", "existing_only", "existing_or_insert")

_REGEX_META_CHARS = set(".^$*+?{}[]\\|()")
_WILDCARD_META_CHARS = set("*?[")


def normalize_umo(raw: str) -> str:
    """去除 UMO 首尾空白。"""
    return (raw or "").strip()


def is_shared_session_id(session_id: Optional[str]) -> bool:
    """判断 session_id 是否为共享/全局模式格式（不含两段冒号）。"""
    if not session_id:
        return True
    sid = str(session_id).strip()
    if not sid or sid == "global":
        return True
    return sid.count(":") < 2


def parse_uid_filter(raw: Any) -> List[str]:
    """将 uid_filter 规范化为去重保序的非空字符串列表。支持 list/tuple/set 或逗号/空白分隔字符串。"""
    if raw is None:
        return []
    items: List[str] = []
    if isinstance(raw, str):
        parts = re.split(r"[\s,，;；]+", raw.strip())
        items = [p.strip() for p in parts if p.strip()]
    elif isinstance(raw, (list, tuple, set)):
        for x in raw:
            s = str(x or "").strip()
            if s:
                items.append(s)
    seen: Set[str] = set()
    result: List[str] = []
    for uid in items:
        if uid not in seen:
            seen.add(uid)
            result.append(uid)
    return result


@lru_cache(maxsize=256)
def compile_regex_pattern(pattern: str) -> re.Pattern:
    """编译正则表达式（带缓存），非法正则抛出 re.error。"""
    if len(pattern) > 512:
        raise re.error("正则表达式长度不能超过 512 个字符")
    return re.compile(pattern)


def validate_sync_pair(pair: Dict[str, Any]) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """校验并规范化单条同步规则。

    Returns:
        (ok, error_message, normalized_pair)
    """
    if not isinstance(pair, dict):
        return False, "同步规则必须是对象", None

    a = normalize_umo(pair.get("a", ""))
    b = normalize_umo(pair.get("b", ""))
    if not a or not b:
        return False, "源/目标会话 UMO（a/b）不能为空", None

    match_mode = str(pair.get("match_mode") or "exact").strip().lower()
    if match_mode not in VALID_MATCH_MODES:
        match_mode = "exact"

    direction = str(pair.get("direction") or "both").strip().lower()
    if direction not in VALID_DIRECTIONS:
        direction = "both"

    sync_scope = str(pair.get("sync_scope") or "all").strip().lower()
    if sync_scope not in VALID_SYNC_SCOPES:
        sync_scope = "all"

    if match_mode == "exact" and a == b:
        return False, "精确匹配模式下源与目标会话不能相同", None

    if match_mode == "regex":
        try:
            compile_regex_pattern(a)
        except re.error as e:
            return False, f"会话 A 正则表达式无效: {e}", None
        try:
            compile_regex_pattern(b)
        except re.error as e:
            return False, f"会话 B 正则表达式无效: {e}", None

    uid_filter = parse_uid_filter(pair.get("uid_filter"))

    normalized = {
        "a": a,
        "b": b,
        "match_mode": match_mode,
        "direction": direction,
        "sync_scope": sync_scope,
        "uid_filter": uid_filter,
        "enabled": bool(pair.get("enabled", True)),
        "note": str(pair.get("note", "") or ""),
    }
    return True, "", normalized


def normalize_sync_pairs(pairs: Any) -> List[Dict[str, Any]]:
    """批量规范化同步规则列表，静默跳过损坏项。"""
    if not isinstance(pairs, list):
        return []
    cleaned: List[Dict[str, Any]] = []
    for raw in pairs:
        ok, _, norm = validate_sync_pair(raw)
        if ok and norm is not None:
            cleaned.append(norm)
    return cleaned


def extract_literal_umo(pattern: str, match_mode: str) -> Optional[str]:
    """若模式本身唯一对应一个确定 UMO（无通配符/正则元字符），返回该字面量 UMO；否则返回 None。

    兼容如 `^aiocqhttp:FriendMessage:123456$` 这类带起止锚点的纯字面量正则。
    """
    pat = normalize_umo(pattern)
    if not pat:
        return None
    if match_mode == "exact":
        return pat
    if match_mode == "wildcard":
        if any(ch in _WILDCARD_META_CHARS for ch in pat):
            return None
        return pat
    if match_mode == "regex":
        inner = pat
        if inner.startswith("^"):
            inner = inner[1:]
        if inner.endswith("$") and not inner.endswith("\\$"):
            inner = inner[:-1]
        # 还原简单转义字面量（如 \. \_ \:）
        unescaped_chars: List[str] = []
        i = 0
        while i < len(inner):
            ch = inner[i]
            if ch == "\\" and i + 1 < len(inner):
                nxt = inner[i + 1]
                # 字符类/边界转义不是纯字面量
                if nxt in "dDwWsSbBAZz0123456789":
                    return None
                unescaped_chars.append(nxt)
                i += 2
                continue
            if ch in _REGEX_META_CHARS:
                return None
            unescaped_chars.append(ch)
            i += 1
        literal = "".join(unescaped_chars).strip()
        return literal or None
    return None


def _session_candidates(session_id: str) -> Set[str]:
    """展开 session_id 匹配候选：若为平台全局池 `platform:uid`，同时允许匹配纯 `platform`。"""
    sid = normalize_umo(session_id)
    if not sid:
        return set()
    cands = {sid}
    if is_shared_session_id(sid) and ":" in sid:
        cands.add(sid.split(":", 1)[0])
    return cands


def match_session_pattern(session_id: str, pattern: str, match_mode: str = "exact") -> bool:
    """判断具体 session_id 是否匹配规则端 pattern。"""
    pat = normalize_umo(pattern)
    if not pat or not session_id:
        return False
    cands = _session_candidates(session_id)
    if match_mode == "exact":
        return pat in cands
    if match_mode == "wildcard":
        return any(fnmatch.fnmatchcase(c, pat) for c in cands)
    if match_mode == "regex":
        try:
            compiled = compile_regex_pattern(pat)
        except re.error:
            return False
        return any(compiled.fullmatch(c) is not None for c in cands)
    return False


def expand_target_for_user(target_pattern: str, user_id: Optional[str]) -> str:
    """将纯平台名目标（如 'aiocqhttp'）按 user_id 展开为平台全局池键 'aiocqhttp:{user_id}'。"""
    target = normalize_umo(target_pattern)
    if user_id and is_shared_session_id(target) and target != "global" and ":" not in target:
        return f"{target}:{user_id}"
    return target


def resolve_pattern_to_sessions(
    pattern: str,
    match_mode: str,
    known_sessions: Iterable[str],
    user_id: Optional[str] = None,
) -> List[str]:
    """将规则的一端（可能是精确 UMO、通配符或正则）解析为具体的目标/源 session_id 列表。"""
    literal = extract_literal_umo(pattern, match_mode)
    if literal is not None:
        return [expand_target_for_user(literal, user_id)]

    matched: List[str] = []
    seen: Set[str] = set()
    for raw_sid in known_sessions or ():
        sid = normalize_umo(raw_sid)
        if not sid:
            continue
        if match_session_pattern(sid, pattern, match_mode):
            resolved = expand_target_for_user(sid, user_id)
            if resolved not in seen:
                seen.add(resolved)
                matched.append(resolved)
    return matched


def _uid_allowed(rule: Dict[str, Any], user_id: Optional[str]) -> bool:
    uid_filter = rule.get("uid_filter") or []
    if not uid_filter:
        return True
    if not user_id:
        return False
    return str(user_id) in {str(u) for u in uid_filter}


def resolve_sync_targets(
    pairs: Sequence[Dict[str, Any]],
    source_session_id: str,
    user_id: Optional[str] = None,
    known_sessions: Iterable[str] = (),
) -> List[Tuple[str, Dict[str, Any]]]:
    """根据写入发生的源会话与 user_id，返回所有应被同步的目标 `(target_session_id, rule)`。

    - 尊重 `enabled`、`direction`（both / a_to_b / b_to_a）、`match_mode`、`uid_filter`。
    - 若同一目标命中多条规则，按“更宽 scope 优先（all > existing_or_insert > existing_only）”合并去重。
    """
    src_sid = normalize_umo(source_session_id)
    if not src_sid:
        return []

    scope_rank = {"existing_only": 1, "existing_or_insert": 2, "all": 3}
    chosen: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    known_list = list(known_sessions or ())

    for raw_pair in pairs or ():
        ok, _, rule = validate_sync_pair(raw_pair)
        if not ok or not rule or not rule["enabled"]:
            continue
        if not _uid_allowed(rule, user_id):
            continue

        match_mode = rule["match_mode"]
        direction = rule["direction"]
        a_pat, b_pat = rule["a"], rule["b"]

        target_patterns: List[str] = []
        if direction in ("both", "a_to_b") and match_session_pattern(src_sid, a_pat, match_mode):
            target_patterns.append(b_pat)
        if direction in ("both", "b_to_a") and match_session_pattern(src_sid, b_pat, match_mode):
            target_patterns.append(a_pat)

        for t_pat in target_patterns:
            resolved_targets = resolve_pattern_to_sessions(
                t_pat, match_mode, known_list, user_id=user_id
            )
            for tgt in resolved_targets:
                if not tgt or tgt == src_sid:
                    continue
                if tgt not in chosen:
                    chosen[tgt] = rule
                    order.append(tgt)
                else:
                    old_rank = scope_rank.get(chosen[tgt].get("sync_scope", "all"), 3)
                    new_rank = scope_rank.get(rule.get("sync_scope", "all"), 3)
                    if new_rank > old_rank:
                        chosen[tgt] = rule

    return [(sid, chosen[sid]) for sid in order]


def resolve_seed_sources(
    pairs: Sequence[Dict[str, Any]],
    target_session_id: str,
    user_id: str,
    known_sessions: Iterable[str] = (),
) -> List[str]:
    """当目标会话首次即将插入某 user_id 记录时，查找 `sync_scope == "existing_or_insert"`
    （以及允许从源流向目标的规则）所对应的源会话列表，用于懒拉取初始数据。
    """
    tgt_sid = normalize_umo(target_session_id)
    if not tgt_sid or not user_id:
        return []

    sources: List[str] = []
    seen: Set[str] = set()
    known_list = list(known_sessions or ())

    for raw_pair in pairs or ():
        ok, _, rule = validate_sync_pair(raw_pair)
        if not ok or not rule or not rule["enabled"]:
            continue
        if rule["sync_scope"] != "existing_or_insert":
            continue
        if not _uid_allowed(rule, user_id):
            continue

        match_mode = rule["match_mode"]
        direction = rule["direction"]
        a_pat, b_pat = rule["a"], rule["b"]

        src_patterns: List[str] = []
        # 如果规则允许 A -> B 且当前会话是 B，则 A 是源
        if direction in ("both", "a_to_b") and match_session_pattern(tgt_sid, b_pat, match_mode):
            src_patterns.append(a_pat)
        # 如果规则允许 B -> A 且当前会话是 A，则 B 是源
        if direction in ("both", "b_to_a") and match_session_pattern(tgt_sid, a_pat, match_mode):
            src_patterns.append(b_pat)

        for s_pat in src_patterns:
            for src in resolve_pattern_to_sessions(s_pat, match_mode, known_list, user_id=user_id):
                if src and src != tgt_sid and src not in seen:
                    seen.add(src)
                    sources.append(src)

    return sources


def is_duplicate_pair(existing_pairs: Sequence[Dict[str, Any]], candidate: Dict[str, Any], skip_index: Optional[int] = None) -> bool:
    """判断候选取向规则是否与现有规则完全重复（考虑 direction、match_mode、uid_filter）。"""
    c_a = candidate["a"]
    c_b = candidate["b"]
    c_mode = candidate["match_mode"]
    c_dir = candidate["direction"]
    c_uids = tuple(sorted(candidate.get("uid_filter") or []))

    for idx, raw in enumerate(existing_pairs or ()):
        if skip_index is not None and idx == skip_index:
            continue
        ok, _, p = validate_sync_pair(raw)
        if not ok or not p:
            continue
        if p["match_mode"] != c_mode:
            continue
        if tuple(sorted(p.get("uid_filter") or [])) != c_uids:
            continue
        if p["direction"] == "both" and c_dir == "both":
            if {p["a"], p["b"]} == {c_a, c_b}:
                return True
        else:
            if p["a"] == c_a and p["b"] == c_b and p["direction"] == c_dir:
                return True
    return False
