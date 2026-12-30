"""回归测试：多同类型平台适配器实例下，主动搭话合成事件必须精确匹配 platform_meta.id。"""
import ast
import logging
import sys
import types
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _load_resolve_platform_inst():
    """从 main.py AST 提取 _resolve_platform_inst 方法，无需完整导入 AstrBot 框架。"""
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    cls_node = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "FavourManagerTool"
    )
    fn_node = next(
        item
        for item in cls_node.body
        if isinstance(item, ast.FunctionDef) and item.name == "_resolve_platform_inst"
    )
    fn_copy = ast.fix_missing_locations(
        ast.FunctionDef(
            name=fn_node.name,
            args=fn_node.args,
            body=fn_node.body,
            decorator_list=[],
            returns=fn_node.returns,
            type_comment=fn_node.type_comment,
        )
    )
    test_logger = logging.getLogger("active-chat-multi-adapter-test")
    ns = {"logger": test_logger}
    mod = ast.Module(body=[fn_copy], type_ignores=[])
    exec(compile(mod, str(ROOT / "main.py"), "exec"), ns)
    return ns["_resolve_platform_inst"], test_logger


def _load_active_chat_scheduler_once_check():
    """检查 main.py 中合成事件构造段落确实使用 _resolve_platform_inst 并同步 platform_meta。"""
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    return source


class FakeMeta:
    def __init__(self, pid: str, name: str):
        self.id = pid
        self.name = name


class FakeEvent:
    def __init__(self, inst_meta: FakeMeta, msg_obj):
        self.platform_meta = inst_meta
        self.message_obj = msg_obj
        self.unified_msg_origin = ""


class FakePlatformInst:
    def __init__(self, pid: str, name: str):
        self._meta = FakeMeta(pid, name)
        self.created_events = []

    def meta(self):
        return self._meta

    def create_event(self, msg_obj):
        ev = FakeEvent(self._meta, msg_obj)
        self.created_events.append(ev)
        return ev


class TestActiveChatMultiAdapter(unittest.TestCase):
    def setUp(self):
        self.resolve_fn, self.test_logger = _load_resolve_platform_inst()
        self.inst_other = FakePlatformInst("other", "aiocqhttp")
        self.inst_default = FakePlatformInst("default", "aiocqhttp")
        self.dummy = types.SimpleNamespace(
            context=types.SimpleNamespace(
                platform_manager=types.SimpleNamespace(
                    platform_insts=[self.inst_other, self.inst_default]
                )
            )
        )
        self.dummy._resolve_platform_inst = types.MethodType(self.resolve_fn, self.dummy)

    def test_prefers_exact_id_over_earlier_same_type_name(self):
        # 列表中第一个是 id="other" (name="aiocqhttp")，第二个是 id="default" (name="aiocqhttp")
        # 目标会话为 default:FriendMessage:123 -> platform="default", meta_name="aiocqhttp"
        matched = self.dummy._resolve_platform_inst("default", "aiocqhttp")
        self.assertIs(matched, self.inst_default)
        self.assertIsNot(matched, self.inst_other)

        synth_msg = types.SimpleNamespace(session_id="123")
        ev = matched.create_event(synth_msg)
        self.assertEqual(ev.platform_meta.id, "default")
        self.assertEqual(ev.platform_meta.name, "aiocqhttp")

    def test_fallback_to_name_logs_warning_when_id_missing(self):
        with self.assertLogs(self.test_logger.name, level="WARNING") as cm:
            matched = self.dummy._resolve_platform_inst("removed_id", "aiocqhttp")
        self.assertIs(matched, self.inst_other)
        self.assertTrue(any("兜底回退" in line and "removed_id" in line for line in cm.output))

    def test_returns_none_when_neither_id_nor_name_matches(self):
        matched = self.dummy._resolve_platform_inst("unknown_id", "telegram")
        self.assertIsNone(matched)

    def test_main_uses_exact_id_matching_and_no_or_bug(self):
        source = _load_active_chat_scheduler_once_check()
        self.assertNotIn("if _pmeta.name == meta_name or _pmeta.id == platform:", source)
        self.assertIn("platform_inst = self._resolve_platform_inst(platform, meta_name)", source)
        self.assertIn("getattr(_platform_meta, \"id\", None) != getattr(inst_meta, \"id\", None)", source)


if __name__ == "__main__":
    unittest.main()
