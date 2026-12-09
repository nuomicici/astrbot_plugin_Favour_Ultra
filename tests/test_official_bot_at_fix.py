import os
import sys
import unittest
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import utils


class FakeAt:
    def __init__(self, qq: str, name: str = ""):
        self.type = "at"
        self.qq = qq
        self.name = name


class FakePlain:
    def __init__(self, text: str = ""):
        self.type = "plain"
        self.text = text


class FakeEvent:
    def __init__(self, sender_id="USER_OPENID_123", umo="qq_official:FriendMessage:USER_OPENID_123", group_id="", self_id="unknown_selfid", components=None):
        self.message_obj = types.SimpleNamespace(
            sender=types.SimpleNamespace(user_id=sender_id, nickname="官方测试昵称"),
            self_id=self_id,
            message=components or [],
            group_id=group_id
        )
        self.platform_meta = types.SimpleNamespace(name="qq_official", id="qq_official")
        self.unified_msg_origin = umo
        self.role = "member"

    def get_sender_id(self):
        return self.message_obj.sender.user_id

    def get_sender_name(self):
        return self.message_obj.sender.nickname

    def get_group_id(self):
        return self.message_obj.group_id

    def is_private_chat(self):
        return not bool(self.get_group_id())

    def is_admin(self):
        return self.role == "admin"


class TestOfficialBotAtFix(unittest.TestCase):
    def setUp(self):
        import ast
        tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
        target_names = {
            "_get_target_uid",
            "_extract_mentioned_users",
        }
        methods = [
            node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in target_names
        ]

        from typing import Optional, List, Tuple, Dict, Any, Set
        ns = {
            "Optional": Optional,
            "List": List,
            "Tuple": Tuple,
            "Dict": Dict,
            "Any": Any,
            "Set": Set,
            "AstrMessageEvent": FakeEvent,
            "At": FakeAt,
            "Plain": FakePlain,
            "is_valid_userid": utils.is_valid_userid,
        }
        mod = ast.Module(body=methods, type_ignores=[])
        exec(compile(mod, "main.py", "exec"), ns)

        self.stub = types.SimpleNamespace()
        self.stub._get_target_uid = types.MethodType(ns["_get_target_uid"], self.stub)
        self.stub._extract_mentioned_users = types.MethodType(ns["_extract_mentioned_users"], self.stub)

    def test_official_c2c_target_uid_not_adapter_name(self):
        """测试官方机器人私信场景下 _get_target_uid 绝不将自动添加的 At(qq='qq_official') 误判为目标用户"""
        # 官方机器人私信时框架默认向 message 插入 At(qq='qq_official')，self_id='unknown_selfid'
        event = FakeEvent(
            sender_id="ABC_OPENID_12345",
            umo="qq_official:FriendMessage:ABC_OPENID_12345",
            group_id="",
            self_id="unknown_selfid",
            components=[FakeAt(qq="qq_official", name="")]
        )

        target = self.stub._get_target_uid(event, text_arg="")
        # 必须为 None，让调用方取 event.get_sender_id()，绝不能取到 'qq_official'
        self.assertIsNone(target)
        actual_query_uid = target or str(event.get_sender_id())
        self.assertEqual(actual_query_uid, "ABC_OPENID_12345")

    def test_group_at_filtering_bot_and_adapter_names(self):
        """测试群聊中 At 过滤机器人自身、平台适配器名及系统保留字"""
        event = FakeEvent(
            sender_id="USER1",
            umo="qq_official:GroupMessage:GROUP1",
            group_id="GROUP1",
            self_id="BOT_OFFICIAL_123",
            components=[
                FakeAt(qq="qq_official"),
                FakeAt(qq="BOT_OFFICIAL_123"),
                FakeAt(qq="REAL_TARGET_USER_888", name="小明"),
            ]
        )

        target = self.stub._get_target_uid(event, text_arg="")
        self.assertEqual(target, "REAL_TARGET_USER_888")

    def test_mentioned_users_excludes_adapter_names(self):
        """测试上下文被提及用户列表不会包含 qq_official 等保留字"""
        event = FakeEvent(
            sender_id="USER1",
            umo="qq_official:GroupMessage:GROUP1",
            group_id="GROUP1",
            self_id="BOT_OFFICIAL_123",
            components=[
                FakeAt(qq="qq_official"),
                FakeAt(qq="BOT_OFFICIAL_123"),
                FakeAt(qq="NORMAL_USER_999", name="小红"),
            ]
        )

        mentioned = self.stub._extract_mentioned_users(event, sender_uid="USER1")
        uids = [uid for uid, _ in mentioned]
        self.assertNotIn("qq_official", uids)
        self.assertNotIn("BOT_OFFICIAL_123", uids)
        self.assertIn("NORMAL_USER_999", uids)
