"""针对 Issue #40、#39、#31 的单元测试与回归测试。"""
import ast
import importlib
import logging
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock


ROOT = Path(__file__).resolve().parents[1]


def _install_minimal_astrbot_stubs():
    if "astrbot" not in sys.modules:
        sys.modules["astrbot"] = types.ModuleType("astrbot")
    api = sys.modules.get("astrbot.api") or types.ModuleType("astrbot.api")
    api.logger = logging.getLogger("issues-31-39-40-test")
    sys.modules["astrbot.api"] = api


def _load_pkg_module(mod_name: str):
    """以包名 astrbot_plugin_Favour_Ultra.<mod_name> 加载模块，支持相对导入。"""
    _install_minimal_astrbot_stubs()
    pkg_name = "astrbot_plugin_Favour_Ultra"
    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(ROOT)]
        sys.modules[pkg_name] = pkg
    full_name = f"{pkg_name}.{mod_name}"
    if full_name in sys.modules:
        del sys.modules[full_name]
    return importlib.import_module(full_name)


def _load_main_methods(method_names):
    """从 main.py AST 提取并执行指定方法，无需完整导入 AstrBot 框架。"""
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    cls_node = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "FavourManagerTool"
    )
    selected = []
    for item in cls_node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name in method_names:
            item_copy = ast.fix_missing_locations(
                type(item)(
                    name=item.name,
                    args=item.args,
                    body=item.body,
                    decorator_list=[],
                    returns=item.returns,
                    type_comment=item.type_comment,
                )
            )
            selected.append(item_copy)

    session_sync = _load_pkg_module("session_sync")
    from datetime import datetime, timedelta
    import asyncio
    import re
    from typing import Any, Dict, List, Optional, Set, Tuple

    ns = {
        "Any": Any,
        "Dict": Dict,
        "List": List,
        "Optional": Optional,
        "Set": Set,
        "Tuple": Tuple,
        "AstrMessageEvent": object,
        "FavourRecord": object,
        "PermLevel": types.SimpleNamespace(USER=0, ADMIN=1, OWNER=2, SUPERUSER=3),
        "datetime": datetime,
        "timedelta": timedelta,
        "asyncio": asyncio,
        "re": re,
        "logger": logging.getLogger("main-method-test"),
        "resolve_sync_targets": session_sync.resolve_sync_targets,
        "resolve_seed_sources": session_sync.resolve_seed_sources,
        "resolve_pattern_to_sessions": session_sync.resolve_pattern_to_sessions,
        "normalize_sync_pairs": session_sync.normalize_sync_pairs,
        "validate_sync_pair": session_sync.validate_sync_pair,
        "is_duplicate_pair": session_sync.is_duplicate_pair,
    }
    mod = ast.Module(body=selected, type_ignores=[])
    exec(compile(mod, str(ROOT / "main.py"), "exec"), ns)
    return {name: ns[name] for name in method_names}


class FakeEvent:
    def __init__(
        self,
        sender_id="10001",
        group_id="99999",
        umo="aiocqhttp:GroupMessage:99999",
        is_admin=False,
    ):
        self._sender_id = str(sender_id)
        self._group_id = group_id
        self.unified_msg_origin = umo
        self._is_admin = is_admin

    def get_sender_id(self):
        return self._sender_id

    def get_group_id(self):
        return self._group_id

    def is_admin(self):
        return self._is_admin

    def plain_result(self, text):
        return text


class TestIssue39SessionSync(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ss = _load_pkg_module("session_sync")

    def test_wildcard_and_regex_matching_and_direction(self):
        pairs = [
            {
                "a": "aiocqhttp:GroupMessage:123456_*",
                "b": "aiocqhttp:FriendMessage:123456",
                "match_mode": "wildcard",
                "direction": "a_to_b",
                "sync_scope": "all",
                "uid_filter": ["123456"],
                "enabled": True,
            },
            {
                "a": r"^aiocqhttp:GroupMessage:777_[0-9]+$",
                "b": r"^aiocqhttp:FriendMessage:777$",
                "match_mode": "regex",
                "direction": "both",
                "sync_scope": "existing_only",
                "uid_filter": [],
                "enabled": True,
            },
        ]

        # 1. 通配符 + 单向 A->B + UID 过滤命中
        targets = self.ss.resolve_sync_targets(
            pairs, "aiocqhttp:GroupMessage:123456_99", user_id="123456"
        )
        self.assertEqual([t for t, _ in targets], ["aiocqhttp:FriendMessage:123456"])

        # 2. UID 不在 uid_filter 内 → 不触发同步
        targets_blocked = self.ss.resolve_sync_targets(
            pairs, "aiocqhttp:GroupMessage:123456_99", user_id="888888"
        )
        self.assertEqual(targets_blocked, [])

        # 3. 单向 A->B 反向写入 B → 不回写 A
        targets_rev = self.ss.resolve_sync_targets(
            pairs, "aiocqhttp:FriendMessage:123456", user_id="123456",
            known_sessions=["aiocqhttp:GroupMessage:123456_99"],
        )
        self.assertEqual(targets_rev, [])

        # 4. 正则双向：带 ^...$ 的字面量目标应直接解析为精确 UMO
        targets_re = self.ss.resolve_sync_targets(
            pairs, "aiocqhttp:GroupMessage:777_42", user_id="777"
        )
        self.assertEqual([t for t, _ in targets_re], ["aiocqhttp:FriendMessage:777"])
        self.assertEqual(targets_re[0][1]["sync_scope"], "existing_only")

        # 5. 正则双向：从 B 反向写入 → 从 known_sessions 解析所有匹配 A 的具体会话
        targets_re_rev = self.ss.resolve_sync_targets(
            pairs,
            "aiocqhttp:FriendMessage:777",
            user_id="777",
            known_sessions=[
                "aiocqhttp:GroupMessage:777_1",
                "aiocqhttp:GroupMessage:777_2",
                "aiocqhttp:GroupMessage:777_abc",
            ],
        )
        self.assertEqual(
            [t for t, _ in targets_re_rev],
            ["aiocqhttp:GroupMessage:777_1", "aiocqhttp:GroupMessage:777_2"],
        )

    def test_global_pool_to_non_global_sync_and_seed_sources(self):
        pairs = [
            {
                "a": "aiocqhttp",
                "b": "aiocqhttp:GroupMessage:555",
                "match_mode": "exact",
                "direction": "a_to_b",
                "sync_scope": "existing_or_insert",
                "uid_filter": [],
                "enabled": True,
            }
        ]
        # 全局池记录 session_id="aiocqhttp:10001" 写入时匹配纯平台名 "aiocqhttp"
        targets = self.ss.resolve_sync_targets(
            pairs, "aiocqhttp:10001", user_id="10001"
        )
        self.assertEqual([t for t, _ in targets], ["aiocqhttp:GroupMessage:555"])

        # 目标群首次插入 10001 时，可找到源会话 "aiocqhttp:10001" 做懒拉取
        seeds = self.ss.resolve_seed_sources(
            pairs, "aiocqhttp:GroupMessage:555", user_id="10001"
        )
        self.assertEqual(seeds, ["aiocqhttp:10001"])

    def test_invalid_regex_rejected(self):
        ok, err, norm = self.ss.validate_sync_pair({
            "a": "[unclosed",
            "b": "aiocqhttp:FriendMessage:1",
            "match_mode": "regex",
        })
        self.assertFalse(ok)
        self.assertIsNone(norm)
        self.assertIn("正则", err)

    async def test_propagate_existing_only_skips_missing_and_updates_existing(self):
        methods = _load_main_methods(["_get_sync_targets", "_propagate_favour_sync", "_collect_known_session_ids"])
        src_umo = "aiocqhttp:GroupMessage:10001"
        dst_umo = "aiocqhttp:GroupMessage:20002"
        # 模拟内存 DB
        records = {
            ("u1", src_umo): types.SimpleNamespace(id=1, user_id="u1", session_id=src_umo, favour=80, relationship="挚友", is_unique=False, username="Alice", last_interaction=None),
            ("u2", src_umo): types.SimpleNamespace(id=2, user_id="u2", session_id=src_umo, favour=60, relationship="", is_unique=False, username="Bob", last_interaction=None),
            ("u1", dst_umo): types.SimpleNamespace(id=3, user_id="u1", session_id=dst_umo, favour=10, relationship="", is_unique=False, username="Alice", last_interaction=None),
        }
        updated_calls = []

        async def get_favour(uid, sid):
            return records.get((uid, sid))

        async def update_favour(uid, sid, favour=None, relationship=None, is_unique=None, touch_interaction=True):
            updated_calls.append((uid, sid, favour))
            records[(uid, sid)] = types.SimpleNamespace(
                id=99, user_id=uid, session_id=sid, favour=favour, relationship=relationship or "", is_unique=bool(is_unique), username="", last_interaction=None
            )
            return True

        dummy = types.SimpleNamespace(
            session_sync_pairs=[{
                "a": src_umo,
                "b": dst_umo,
                "match_mode": "exact",
                "direction": "a_to_b",
                "sync_scope": "existing_only",
                "uid_filter": [],
                "enabled": True,
            }],
            _sync_propagating=False,
            _last_events={},
            _normalize_umo=lambda s: (s or "").strip(),
            _get_known_platform_ids=lambda: set(),
            db_manager=types.SimpleNamespace(
                get_favour=get_favour,
                update_favour=update_favour,
                update_record=AsyncMock(return_value=True),
                delete_favour=AsyncMock(return_value=True),
                list_sessions=AsyncMock(return_value=[]),
            ),
        )
        dummy._collect_known_session_ids = types.MethodType(methods["_collect_known_session_ids"], dummy)
        dummy._get_sync_targets = types.MethodType(methods["_get_sync_targets"], dummy)
        dummy._propagate_favour_sync = types.MethodType(methods["_propagate_favour_sync"], dummy)

        # u1 在 dst 已存在 → 应当同步更新
        await dummy._propagate_favour_sync("u1", src_umo, favour=80)
        # u2 在 dst 不存在 → existing_only 应当跳过
        await dummy._propagate_favour_sync("u2", src_umo, favour=60)

        self.assertEqual(updated_calls, [("u1", dst_umo, 80)])
        self.assertNotIn(("u2", dst_umo), records)


class TestIssue40QueryPermission(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.methods = _load_main_methods([
            "query_favour",
            "query_current_session_favour",
            "_check_query_permission",
            "help_menu",
        ])

    def _make_dummy(self, *, is_admin=False, group_normal=True, private_normal=True, allow_others=False, allow_list=False):
        dummy = types.SimpleNamespace(
            query_group_normal=group_normal,
            query_private_normal=private_normal,
            query_allow_others=allow_others,
            query_allow_current_list=allow_list,
            enable_cold_violence=False,
            is_global_favour=False,
            modify_favour_permission="admin",
            _get_target_uid=lambda ev, arg: (arg.strip() or None),
            _get_session_id=lambda ev, target_uid=None: ev.unified_msg_origin,
            _check_permission=AsyncMock(return_value=is_admin),
            _resolve_seed_record_for_session=AsyncMock(return_value=None),
            _get_initial_favour=AsyncMock(return_value=0),
            _get_user_display_name=AsyncMock(side_effect=lambda ev, uid: f"User_{uid}"),
            _sort_records=AsyncMock(side_effect=lambda ev, recs: recs),
            _escape_markdown=lambda s: str(s),
            _send_chunked_t2i=AsyncMock(),
            db_manager=types.SimpleNamespace(
                get_favour=AsyncMock(return_value=types.SimpleNamespace(favour=42, relationship="朋友", is_unique=False)),
                get_all_in_session=AsyncMock(return_value=[types.SimpleNamespace(user_id="10001", favour=42, relationship="朋友", is_unique=False)]),
            ),
        )
        for name, fn in self.methods.items():
            setattr(dummy, name, types.MethodType(fn, dummy))
        return dummy

    async def test_normal_user_can_only_query_self_by_default(self):
        dummy = self._make_dummy(is_admin=False, group_normal=True, allow_others=False, allow_list=False)
        ev = FakeEvent(sender_id="10001", group_id="99999")

        # 查自己 → 允许
        self_msgs = [m async for m in dummy.query_favour(ev, "")]
        self.assertTrue(any("42" in m for m in self_msgs))

        # 查他人 → 拦截
        other_msgs = [m async for m in dummy.query_favour(ev, "20002")]
        self.assertTrue(any("仅允许查询自己的好感度" in m for m in other_msgs))

        # 查当前会话列表 → 拦截（堵住绕过漏洞）
        list_msgs = [m async for m in dummy.query_current_session_favour(ev)]
        self.assertTrue(any("仅管理员可查询会话好感度列表" in m for m in list_msgs))
        dummy._send_chunked_t2i.assert_not_awaited()

    async def test_allow_others_and_allow_list_toggles(self):
        dummy = self._make_dummy(is_admin=False, group_normal=True, allow_others=True, allow_list=True)
        ev = FakeEvent(sender_id="10001", group_id="99999")

        other_msgs = [m async for m in dummy.query_favour(ev, "20002")]
        self.assertTrue(any("User_20002" in m for m in other_msgs))

        list_msgs = [m async for m in dummy.query_current_session_favour(ev)]
        self.assertEqual(list_msgs, [])
        dummy._send_chunked_t2i.assert_awaited_once()

    async def test_admin_always_allowed(self):
        dummy = self._make_dummy(is_admin=True, group_normal=False, allow_others=False, allow_list=False)
        ev = FakeEvent(sender_id="10001", group_id="99999", is_admin=True)

        other_msgs = [m async for m in dummy.query_favour(ev, "20002")]
        self.assertTrue(any("User_20002" in m for m in other_msgs))

        list_msgs = [m async for m in dummy.query_current_session_favour(ev)]
        self.assertEqual(list_msgs, [])
        dummy._send_chunked_t2i.assert_awaited_once()


class TestIssue31PersonaOverrides(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cm = _load_pkg_module("config_manager")
        self.methods = _load_main_methods([
            "_resolve_active_persona_id",
            "_get_effective_persona_rules",
            "_build_mode_instruction",
            "_build_custom_mode_override",
            "_build_favour_levels_prompt",
            "_build_fallback_level_prompt",
            "_get_level_name",
        ])

    async def test_resolve_active_persona_prefers_conversation_then_default(self):
        conv_mgr = types.SimpleNamespace(
            get_curr_conversation_id=AsyncMock(return_value="cid_1"),
            get_conversation=AsyncMock(return_value=types.SimpleNamespace(persona_id="高冷大小姐")),
        )
        persona_mgr = types.SimpleNamespace(
            get_default_persona_v3=AsyncMock(return_value={"name": "默认人格"}),
        )
        dummy = types.SimpleNamespace(
            context=types.SimpleNamespace(conversation_manager=conv_mgr, persona_manager=persona_mgr)
        )
        dummy._resolve_active_persona_id = types.MethodType(self.methods["_resolve_active_persona_id"], dummy)

        ev = FakeEvent(umo="aiocqhttp:GroupMessage:123")
        pid = await dummy._resolve_active_persona_id(ev)
        self.assertEqual(pid, "高冷大小姐")

        # 对话未绑定人格（或为 [%NONE]）时回退默认人格
        conv_mgr.get_conversation = AsyncMock(return_value=types.SimpleNamespace(persona_id="[%NONE]"))
        pid2 = await dummy._resolve_active_persona_id(ev)
        self.assertEqual(pid2, "默认人格")

    def test_effective_rules_and_fallback(self):
        global_levels = [
            {"min": -100, "max": -1, "name": "全局反感", "desc": "冷淡"},
            {"min": 0, "max": 99, "name": "全局普通", "desc": "平淡"},
            {"min": 100, "max": 500, "name": "全局喜欢", "desc": "热情"},
        ]
        tsundere_levels = [
            {"min": -100, "max": -1, "name": "傲娇无视", "desc": "哼，别跟我说话"},
            {"min": 0, "max": 99, "name": "傲娇别扭", "desc": "才不是在意你"},
            {"min": 100, "max": 500, "name": "傲娇沦陷", "desc": "勉强喜欢你啦"},
        ]
        dummy = types.SimpleNamespace(
            favour_mode="galgame",
            favour_mode_custom_prompt="全局自定义",
            favour_levels=global_levels,
            persona_overrides_enabled=True,
            persona_override_profiles={
                "傲娇大小姐": {
                    "use_custom_mode": True,
                    "favour_mode": "custom",
                    "favour_mode_custom_prompt": "傲娇专属规则：嘴硬心软",
                    "use_custom_levels": True,
                    "favour_levels": tsundere_levels,
                },
                "只改分级": {
                    "use_custom_mode": False,
                    "favour_mode": "realistic",
                    "favour_mode_custom_prompt": "",
                    "use_custom_levels": True,
                    "favour_levels": tsundere_levels,
                },
            },
        )
        for name, fn in self.methods.items():
            setattr(dummy, name, types.MethodType(fn, dummy))

        # 命中独立人格
        m, cp, lvs = dummy._get_effective_persona_rules("傲娇大小姐")
        self.assertEqual(m, "custom")
        self.assertEqual(cp, "傲娇专属规则：嘴硬心软")
        self.assertIn("傲娇别扭", dummy._build_favour_levels_prompt(20, favour_levels=lvs))
        self.assertIn("傲娇专属规则", dummy._build_custom_mode_override(favour_mode=m, custom_prompt=cp))
        self.assertEqual(dummy._get_level_name(20, favour_levels=lvs), "傲娇别扭")

        # 仅覆写分级的人格 → 判定模式回退全局
        m2, cp2, lvs2 = dummy._get_effective_persona_rules("只改分级")
        self.assertEqual(m2, "galgame")
        self.assertEqual(cp2, "全局自定义")
        self.assertEqual(lvs2[1]["name"], "傲娇别扭")

        # 未配置人格 → 完全回退全局
        m3, cp3, lvs3 = dummy._get_effective_persona_rules("路人甲")
        self.assertEqual(m3, "galgame")
        self.assertEqual(lvs3[1]["name"], "全局普通")

        # 总开关关闭 → 即使命中也回退全局
        dummy.persona_overrides_enabled = False
        m4, cp4, lvs4 = dummy._get_effective_persona_rules("傲娇大小姐")
        self.assertEqual(m4, "galgame")
        self.assertEqual(lvs4[1]["name"], "全局普通")

    def test_config_manager_validates_persona_levels_and_sync_regex(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr = self.cm.PluginConfigManager(Path(tmp) / "plugin", Path(tmp))
            cfg = mgr.load_or_create()
            self.assertFalse(cfg["query_permission"]["allow_query_others"])
            self.assertFalse(cfg["query_permission"]["allow_query_current_list"])
            self.assertFalse(cfg["persona_overrides"]["enabled"])

            # 非法人格分级（少于3个）应保存失败并给出明确错误
            bad_cfg = dict(cfg)
            bad_cfg["persona_overrides"] = {
                "enabled": True,
                "profiles": {
                    "坏人格": {
                        "use_custom_mode": False,
                        "favour_mode": "galgame",
                        "favour_mode_custom_prompt": "",
                        "use_custom_levels": True,
                        "favour_levels": [{"min": 0, "max": 100, "name": "唯一", "desc": ""}],
                    }
                },
            }
            self.assertFalse(mgr.update_from_webui(bad_cfg))
            self.assertIn("坏人格", mgr.last_validation_error)

            # 合法配置保存成功
            good_cfg = dict(cfg)
            good_cfg["persona_overrides"] = {
                "enabled": True,
                "profiles": {
                    "好人格": {
                        "use_custom_mode": True,
                        "favour_mode": "realistic",
                        "favour_mode_custom_prompt": "",
                        "use_custom_levels": True,
                        "favour_levels": [
                            {"min": -100, "max": -1, "name": "讨厌", "desc": ""},
                            {"min": 0, "max": 99, "name": "一般", "desc": ""},
                            {"min": 100, "max": 500, "name": "喜爱", "desc": ""},
                        ],
                    }
                },
            }
            self.assertTrue(mgr.update_from_webui(good_cfg))
            self.assertTrue(mgr.config["persona_overrides"]["enabled"])
            self.assertIn("好人格", mgr.config["persona_overrides"]["profiles"])


if __name__ == "__main__":
    unittest.main()
