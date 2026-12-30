# config_manager.py
"""
配置管理器 —— 绕过 AstrBot 框架配置逻辑，自行管理配置文件。
配置文件保存于插件目录的上上级的 plugin_data 中。
安装时若检测到旧版框架配置则迁移，否则按默认配置生成。
"""
import json
import os
import copy
import shutil
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime

from astrbot.api import logger

from .session_sync import normalize_sync_pairs, validate_sync_pair

# ==================== 默认配置 ====================

DEFAULT_CONFIG: Dict[str, Any] = {
    # 基础配置
    "favour_mode": "galgame",
    # 自定义判定提示词：仅当 favour_mode == "custom" 时生效，注入 system_prompt 的 <ScoringMode> 中
    "favour_mode_custom_prompt": (
        "判定规则：\n"
        "1. 依据「当前好感度等级」与「关系」调整判定宽严。\n"
        "2. 用户展现善意、真诚关心或值得肯定的行为 → [好感度 上升]。\n"
        "3. 用户冒犯、敷衍或越界 → [好感度 降低]。\n"
        "4. 其余常规互动 → [好感度 持平]。\n"
        "原则：数值产出贴合剧情自然发展，避免无理由的大幅波动。"
    ),
    "is_global_favour": False,
    "group_sort_by": "default",
    "enable_cold_violence": True,
    "enable_relationship_table": True,
    "min_favour_value": -200,
    "max_favour_value": 1000,
    "default_favour": 0,

    # 好感度分级配置（独立项目，默认7个分级）
    #################
    "favour_levels": [
        {"min": -200, "max": -151, "name": "极度厌恶", "desc": "当前等级下，无论用户说什么内容，你都会感到十分嫌弃。如果没有其他人请求，该等级用户无法提升好感度。"},
        {"min": -150,  "max": -51, "name": "厌恶",     "desc": "当前等级下，你对用户抱有很强烈的抗拒感，你会想尽办法不想与其发生交流。此该等级用户可以通过正向互动稍微恢复好感度。"},
        {"min": -50,  "max": -1,  "name": "反感",     "desc": "当前等级下，你对用户的行为感到反感，会明显表现出自己对TA没有好感。此等级用户可以正常通过对话进行好感度增减。"},
        {"min": 0,    "max": 149,  "name": "普通",     "desc": "当前等级下，你对用户的态度为\u201c普通朋友\u201d。你对于用户的态度很平淡，不会主动表现出喜爱或者厌恶情绪。但是如果用户对你做出冒犯的时，你会反感（降低好感度）。"},
        {"min": 150,   "max": 299,  "name": "喜欢",     "desc": "当前等级下，你对于用户有一定的喜欢。用户的言语、动作主要不是特别冒犯，你都不会介意。此等级用户可以正常通过对话进行好感度增减。"},
        {"min": 300,   "max": 449,  "name": "亲密",     "desc": "当前等级下，你几乎不会对用户的行为感到不适。用户做什么都会引起你的\u201c喜欢\u201d。（除非太过强硬，明显违背你的意愿）此等级用户可以正常通过对话进行好感度增减。"},
        {"min": 450,  "max": 500, "name": "挚爱",     "desc": "此等级为最高等级。你对用户抱有极深的感情，极为重视用户的每一句话。"},
    ],

    # 好感度衰减配置
    "favour_decay": {
        "enabled": False,
        "mode": "linear",  # "linear" 线性衰减 / "advanced" 分级衰减
        # 衰减底线：好感度降低到此值后不再衰减（None 则使用 min_favour_value）
        "floor_favour": None,
        # --- 线性模式 ---
        "inactive_days": 7,    # 无互动 N 日后触发衰减
        "decay_amount": 5,     # 每次减少 int 点
        # --- 分级模式（高级） ---
        # 按好感度区间配置不同衰减速度和底线。规则按 min_favour 从高到低匹配。
        "advanced_rules": [
            {"min_favour": 90, "max_favour": 100, "inactive_days": 1, "decay_amount": 5, "floor": 80},
            {"min_favour": 70, "max_favour": 89,  "inactive_days": 2, "decay_amount": 3, "floor": 60},
            {"min_favour": 0,  "max_favour": 69,  "inactive_days": 7, "decay_amount": 2, "floor": -50},
        ],
    },

    # 主动搭话配置
    "active_chat": {
        "enabled": False,
        "time_start": "08:00",     # 允许搭话的时间范围起点
        "time_end": "23:30",       # 允许搭话的时间范围终点
        "interval_hours": 2,       # 基准巡检间隔（小时）
        "interval_float_hours": 0, # 浮动幅度（小时），实际间隔在 [基准-浮动, 基准+浮动] 之间随机；0=固定间隔
        "max_sessions_per_round": 3,  # 每轮最多触发几个会话，0=不限制
        # 会话级黑白名单：控制哪些会话允许/禁止主动搭话
        "blocked_sessions": [],    # 黑名单：这些会话不会被主动搭话
        "allowed_sessions": [],    # 白名单：为空=全部允许；非空=仅允许列出的会话
        # 白名单用户：这些用户 ID 无论在哪个会话（只要会话不在黑名单中）都有几率被搭话
        # 优先级高于 global_scope；为空则不启用，仅依靠会话白名单/全局生效开关
        "white_list_users": [],
        # 全局生效范围：当 allowed_sessions 和 white_list_users 均为空时生效
        # "all"=全部会话, "private"=仅私信, "group"=仅群聊
        "global_scope": "all",
        # 群聊@功能：在群聊中主动搭话时，是否在消息首部硬编码 @ 目标用户（不经过LLM）
        # 开启后无论何种发送路径都会在第一段消息前插入 @，让用户在群内收到通知
        "group_at": True,
        # 按好感度区间分配触发概率（百分比），按 min_favour 从高到低匹配
        "rules": [
            {"min_favour": 90, "max_favour": 1000, "probability": 15},
            {"min_favour": 70, "max_favour": 89,  "probability": 8},
            {"min_favour": 50, "max_favour": 69,  "probability": 3},
            {"min_favour": 0,  "max_favour": 49,  "probability": 1},
        ],
        # LLM 搭话提示词。可用占位符：{current_time}=当前时间, {last_interaction_ago}=距上次互动时长, {favour}=好感度, {relationship}=关系, {user_name}=用户ID, {is_group}=是否群聊(true/false)
        "llm_prompt": (
            "现在时间是 {current_time}，距离上次互动已经 {last_interaction_ago}。\n"
            "请以自然、不经意的方式向用户 {user_name} 发起聊天。\n"
            "当前好感度：{favour}，关系：{relationship}。\n"
            "请按照你的人设对用户发起对话。\n"
            "注意：这是一条系统触发的主动搭话，不是用户要求你发送的。\n"
            "当前会话类型：{is_group}。若为群聊，请注意你的发言会被群内所有人看到，内容应适合公开场合，不必提及@或通知。"
        ),
    },

    # 好感度查询权限开关
    "query_permission": {
        "group_normal_user": True,        # 群聊普通用户可否查询自己
        "private_normal_user": True,      # 私聊普通用户可否查询自己
        "allow_query_others": False,      # 普通用户可否查询他人好感度（关闭时仅管理员可查他人）
        "allow_query_current_list": False, # 普通用户可否使用「查询当前/本群好感度」批量列表（关闭时仅管理员可查）
    },

    # 按人格独立配置（好感分级 & 判定规则）
    # enabled=False 时所有人格共用全局配置；开启后，profiles 中对应 persona_id 的自定义项优先于全局默认。
    # profiles 示例:
    # {
    #   "高冷大小姐": {
    #     "use_custom_mode": True,
    #     "favour_mode": "custom",
    #     "favour_mode_custom_prompt": "...",
    #     "use_custom_levels": True,
    #     "favour_levels": [...]
    #   }
    # }
    "persona_overrides": {
        "enabled": False,
        "profiles": {},
    },

    # 高级配置
    "advanced_config": {
        "admin_default_favour": 50,
        "favour_envoys": [],
        "favour_increase_min": 1,
        "favour_increase_max": 3,
        "favour_decrease_min": 1,
        "favour_decrease_max": 5,
        "level_threshold": 50,
        "blocked_sessions": [],
        "allowed_sessions": [],
        # 修改好感度指令的最低权限：superuser=仅Bot管理员, owner=群主及以上, admin=管理员及以上
        "modify_favour_permission": "admin",
        # 动态提示词注入更改（每轮请求注入的 <FavourContext> 内容模板）
        # 可用占位符：{user_name}=用户名, {user_id}=用户UID, {admin_status}=身份,
        # {favour}=好感度, {max_favour}=好感上限, {relationship}=关系, {exclusive}=排他关系,
        # {rel_context}=会话关系表, {levels}=等级规则, {limit}=上限约束
        "dynamic_prompt_template": (
            "用户:{user_name} | UID:{user_id} | 身份:{admin_status} | 好感:{favour}/{max_favour} | "
            "用户是你的{relationship}\n"
            "排他关系:{exclusive}{rel_context}\n"
            "等级:{levels}\n"
            "限制:{limit}"
        ),
        # 无关系记录时 {relationship} 渲染显示的默认关系名称
        "default_relationship": "陌生人",
    },

    # 冷暴力配置
    "cold_violence_config": {
        "consecutive_decrease_threshold": 3,
        "duration_minutes": 30,
        "is_global": False,
        "auto_blacklist_on_min": False,  # 好感度达到最低值时拉黑（不再监听该用户信息）
        "replies": {
            "on_trigger": "......（我不想理你了。）",
            "on_message": "[自动回复]不想理你,{time_str}后再找我",
            "on_query": "冷暴力呢，看什么看，{time_str}之后再找我说话"
        }
    },

    # 自动备份配置
    "backup": {
        "enabled": True,
        "interval_hours": 3,
        "retention_hours": 24,
    },

    # 会话同步规则：支持精确/通配符/正则、双向或单向、指定 UID、仅同步已有成员或首次插入拉取
    # 每项: {
    #   "a": "platform:type:id", "b": "webchat:FriendMessage:xxx",
    #   "match_mode": "exact"|"wildcard"|"regex",
    #   "direction": "both"|"a_to_b"|"b_to_a",
    #   "sync_scope": "all"|"existing_only"|"existing_or_insert",
    #   "uid_filter": [], "enabled": true, "note": ""
    # }
    "session_sync": {
        "pairs": [],
    },
}

# 配置文件名
CONFIG_FILENAME = "config.json"
PLUGIN_NAME_FOR_CONFIG = "astrbot_plugin_favour_ultra"

# 动态提示词注入模板支持的占位符。
# 保存配置时要求模板中必须完整包含以下全部占位符。
DYNAMIC_PROMPT_PLACEHOLDERS: Tuple[str, ...] = (
    "{user_name}",
    "{user_id}",
    "{admin_status}",
    "{favour}",
    "{max_favour}",
    "{relationship}",
    "{exclusive}",
    "{rel_context}",
    "{levels}",
    "{limit}",
)


def get_missing_dynamic_prompt_placeholders(template: str) -> List[str]:
    """返回模板中缺失的必填占位符列表（按 DYNAMIC_PROMPT_PLACEHOLDERS 顺序）。"""
    if not isinstance(template, str):
        return list(DYNAMIC_PROMPT_PLACEHOLDERS)
    missing = [p for p in DYNAMIC_PROMPT_PLACEHOLDERS if p not in template]
    return missing


class PluginConfigManager:
    """插件配置管理器，绕过框架配置逻辑。"""

    def __init__(self, plugin_dir: Path, context_data_dir: Optional[Path] = None):
        """
        Args:
            plugin_dir: 插件自身目录 (如 .../data/plugins/astrbot_plugin_Favour_Ultra)
            context_data_dir: AstrBot 框架的 data 目录（优先用于统一定位 plugin_data 与检测旧配置）
        """
        self.plugin_dir = Path(plugin_dir)
        # 优先使用 AstrBot 官方 data 目录下的 plugin_data，缺失时回退至插件目录的上上级
        base_data_dir = Path(context_data_dir) if context_data_dir else self.plugin_dir.parent.parent
        self.plugin_data_dir = base_data_dir / "plugin_data" / PLUGIN_NAME_FOR_CONFIG
        self.config_path = self.plugin_data_dir / CONFIG_FILENAME

        # 框架旧配置路径（用于迁移）
        # 兼容不同大小写：框架在不同版本/平台下可能生成不同大小写的文件名
        if context_data_dir:
            config_dir = Path(context_data_dir) / "config"
            candidates = [
                config_dir / "astrbot_plugin_Favour_Ultra_config.json",
                config_dir / "astrbot_plugin_favour_ultra_config.json",
                config_dir / "astrbot_plugin_Favour_Ultra-main_config.json",
                config_dir / "astrbot_plugin_favour_ultra-main_config.json",
            ]
            self.old_config_path = None
            for candidate in candidates:
                if candidate.exists():
                    self.old_config_path = candidate
                    break
        else:
            self.old_config_path = None

        self._config: Dict[str, Any] = {}
        self._migrated = False

    def _deep_merge(self, base: Dict, override: Dict) -> Dict:
        """深度合并两个字典，override 覆盖 base。"""
        result = base.copy()
        for key, value in override.items():
            if key in result and isinstance(result[key], dict) and isinstance(value, dict):
                result[key] = self._deep_merge(result[key], value)
            else:
                result[key] = value
        return result

    def _restore_from_backup(self) -> bool:
        """尝试从 backups 目录恢复最近的 config 备份。

        扫描 plugin_data/backups 下 config_*.json，按修改时间取最新一份加载并写回 config.json。
        Returns: True 表示已成功恢复。
        """
        try:
            backups_dir = self.plugin_data_dir / "backups"
            if not backups_dir.exists():
                return False
            config_backups = sorted(
                [p for p in backups_dir.iterdir()
                 if p.is_file() and p.name.startswith("config_") and p.suffix == ".json"],
                key=lambda p: p.stat().st_mtime,
            )
            if not config_backups:
                return False
            latest = config_backups[-1]
            with open(latest, "r", encoding="utf-8-sig") as bf:
                loaded = json.load(bf)
            loaded = self._normalize_config_after_load(loaded)
            self._config = self._deep_merge(copy.deepcopy(DEFAULT_CONFIG), loaded)
            self._save()
            logger.warning(f"已从备份恢复配置: {latest}")
            return True
        except Exception as rerr:
            logger.error(f"从备份恢复配置失败: {rerr}")
            return False

    def load_or_create(self) -> Dict[str, Any]:
        """
        加载配置。若配置文件不存在：
          1. 检测旧版本框架配置（data/config/...）→ 有则迁移（仅迁移，之后不再读取）
          2. 无则按默认配置生成
        若配置文件存在但损坏：备份损坏文件 → 尝试从 backups 恢复 → 否则默认配置。
        若配置文件不存在但有 backups：优先从 backups 恢复，避免重装/误删导致配置丢失。
        """
        if self._config:
            return self._config

        # 确保目录存在
        self.plugin_data_dir.mkdir(parents=True, exist_ok=True)

        if self.config_path.exists():
            # 已有配置文件，直接加载
            try:
                with open(self.config_path, "r", encoding="utf-8-sig") as f:
                    loaded = json.load(f)
                loaded = self._normalize_config_after_load(loaded)
                self._config = self._deep_merge(copy.deepcopy(DEFAULT_CONFIG), loaded)
                self._save()
                logger.info(f"已加载插件配置: {self.config_path}")
                return self._config
            except Exception as e:
                # 配置文件损坏（如上次写入被中断导致 JSON 不完整）。
                # 恢复顺序：1) 备份损坏文件 → 2) 尝试从 backups/ 下最近的 config 备份恢复 → 3) 找不到备份才用默认配置
                logger.error(f"加载配置文件失败: {e}，尝试从备份恢复。")
                try:
                    backup_path = self.config_path.with_suffix(".json.corrupt_backup")
                    shutil.copy2(self.config_path, backup_path)
                    logger.warning(f"损坏的配置文件已备份至: {backup_path}，可手动检查恢复。")
                except Exception as be:
                    logger.error(f"备份损坏配置文件失败: {be}")
                if not self._restore_from_backup():
                    self._config = copy.deepcopy(DEFAULT_CONFIG)
                    self._save()
                return self._config

        # 配置文件不存在 → 优先从 backups 恢复（避免重装/误删 plugin_data 导致配置丢失）
        if self._restore_from_backup():
            return self._config

        # 配置文件不存在 → 尝试迁移旧版框架配置（仅首次安装时）
        if self.old_config_path and self.old_config_path.exists():
            try:
                with open(self.old_config_path, "r", encoding="utf-8-sig") as f:
                    old_config = json.load(f)
                logger.info(f"检测到旧版框架配置，正在迁移: {self.old_config_path}")
                self._config = self._migrate_old_config(old_config)
                self._save()
                self._migrated = True
                # 迁移后备份旧文件
                backup_path = self.old_config_path.with_suffix(".json.v3_1_backup")
                shutil.copy(self.old_config_path, backup_path)
                logger.info(f"旧配置已备份至: {backup_path}，迁移完成。")
                return self._config
            except Exception as e:
                logger.error(f"迁移旧配置失败: {e}\n{traceback.format_exc()}，将使用默认配置。")

        # 无旧配置 → 按默认配置生成
        logger.info("未检测到旧配置，按默认配置生成新配置文件。")
        self._config = copy.deepcopy(DEFAULT_CONFIG)
        self._save()
        return self._config

    def _normalize_json_field(self, value: Any, default: Any) -> Any:
        """将可能来自 WebUI JSON 编辑器的字符串解析为 Python 对象。"""
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                logger.warning(f"JSON 字段解析失败，使用默认值。")
                return default
        return value

    def _normalize_favour_levels(self, levels: Any) -> list:
        """将 favour_levels 规范化。"""
        return self._normalize_json_field(levels, DEFAULT_CONFIG["favour_levels"].copy())

    def _normalize_config_after_load(self, config: dict) -> dict:
        """加载配置后规范化所有可能的 JSON 编辑器字段。"""
        if "favour_levels" in config:
            config["favour_levels"] = self._normalize_favour_levels(config["favour_levels"])

        # 动态提示词注入模板：为空或缺少占位符时回退默认模板，避免注入残缺或 KeyError。
        adv_conf = config.get("advanced_config")
        if isinstance(adv_conf, dict):
            if not str(adv_conf.get("default_relationship") or "").strip():
                adv_conf["default_relationship"] = DEFAULT_CONFIG["advanced_config"]["default_relationship"]
            tpl = adv_conf.get("dynamic_prompt_template")
            if not isinstance(tpl, str) or not tpl.strip():
                adv_conf["dynamic_prompt_template"] = DEFAULT_CONFIG["advanced_config"]["dynamic_prompt_template"]
                logger.info("[配置升级] 动态提示词注入模板为空，已使用默认模板。")
            else:
                missing = get_missing_dynamic_prompt_placeholders(tpl)
                if missing:
                    logger.warning(
                        f"[配置升级] 动态提示词注入模板缺少占位符 {', '.join(missing)}，已尝试自动补齐缺失占位符。"
                    )
                    patch = "\n".join(missing)
                    adv_conf["dynamic_prompt_template"] = tpl.rstrip() + "\n" + patch
        
        if "favour_decay" in config and isinstance(config["favour_decay"], dict):
            fd = config["favour_decay"]
            if "advanced_rules" in fd:
                fd["advanced_rules"] = self._normalize_json_field(
                    fd["advanced_rules"], 
                    DEFAULT_CONFIG["favour_decay"]["advanced_rules"]
                )
        
        if "active_chat" in config and isinstance(config["active_chat"], dict):
            ac = config["active_chat"]
            if "rules" in ac:
                ac["rules"] = self._normalize_json_field(
                    ac["rules"],
                    DEFAULT_CONFIG["active_chat"]["rules"]
                )
                # 配置升级：确保搭话规则覆盖低好感度区间（含 0）。
                # 旧版默认规则最低只覆盖 50 好感度，导致好感度不足 50 的用户永远无法被搭话。
                # 若用户现有规则未覆盖到 0，则补一条低好感度兜底规则。
                rules = ac["rules"] if isinstance(ac["rules"], list) else []
                if rules and all(isinstance(r, dict) for r in rules):
                    covered_min = min((r.get("min_favour", 0) for r in rules), default=999)
                    if covered_min > 0:
                        ac["rules"] = rules + [
                            {"min_favour": 0, "max_favour": covered_min - 1, "probability": 1}
                        ]
                        logger.info(f"[配置升级] 主动搭话规则未覆盖 0~{covered_min-1} 好感度区间，已自动补充兜底规则(概率1%)。")

            # 配置升级：llm_prompt —— 若用户使用旧版默认提示词（无群组相关内容），
            # 则自动迁移到新版默认提示词（含群组场景说明）。
            # 判断依据：旧版默认提示词末尾为"…不是用户要求你发送的。"（无群组句）
            _old_default_prompts = [
                # v1 旧默认（无群组说明，最后一行无句号）
                "现在时间是 {current_time}，距离上次互动已经 {last_interaction_ago}。\n"
                "请以自然、不经意的方式向用户 {user_name} 发起聊天。\n"
                "当前好感度：{favour}，关系：{relationship}。\n"
                "请按照你的人设对用户发起对话\n"
                "注意：这是一条系统触发的主动搭话，不是用户要求你发送的。",
            ]
            current_prompt = ac.get("llm_prompt", "")
            if current_prompt in _old_default_prompts:
                ac["llm_prompt"] = DEFAULT_CONFIG["active_chat"]["llm_prompt"]
                logger.info("[配置升级] 主动搭话提示词已更新为新版默认（含群组场景说明）。")

        if "session_sync" in config and isinstance(config["session_sync"], dict):
            pairs = config["session_sync"].get("pairs", [])
            config["session_sync"]["pairs"] = normalize_sync_pairs(pairs)

        if "persona_overrides" in config and isinstance(config["persona_overrides"], dict):
            po = config["persona_overrides"]
            po["enabled"] = bool(po.get("enabled", False))
            raw_profiles = po.get("profiles")
            cleaned_profiles: Dict[str, Any] = {}
            if isinstance(raw_profiles, dict):
                for pid, prof in raw_profiles.items():
                    pid_str = str(pid or "").strip()
                    if not pid_str or not isinstance(prof, dict):
                        continue
                    mode = str(prof.get("favour_mode") or DEFAULT_CONFIG["favour_mode"]).strip().lower()
                    if mode not in ("galgame", "realistic", "custom"):
                        mode = DEFAULT_CONFIG["favour_mode"]
                    lv_raw = prof.get("favour_levels")
                    lv_norm = self._normalize_favour_levels(lv_raw) if lv_raw is not None else []
                    cleaned_profiles[pid_str] = {
                        "use_custom_mode": bool(prof.get("use_custom_mode", False)),
                        "favour_mode": mode,
                        "favour_mode_custom_prompt": str(prof.get("favour_mode_custom_prompt") or ""),
                        "use_custom_levels": bool(prof.get("use_custom_levels", False)),
                        "favour_levels": lv_norm if isinstance(lv_norm, list) else [],
                    }
            po["profiles"] = cleaned_profiles

        return config

    def _migrate_old_config(self, old: Dict[str, Any]) -> Dict[str, Any]:
        """将旧版框架配置迁移为新版格式。"""
        new_config = copy.deepcopy(DEFAULT_CONFIG)

        # 基础字段直接迁移（不含 min/max_favour_value，单独处理）
        simple_keys = [
            "favour_mode", "is_global_favour", "group_sort_by",
            "enable_cold_violence", "enable_relationship_table",
            "default_favour"]
        for key in simple_keys:
            if key in old:
                new_config[key] = old[key]

        # min/max_favour_value 特殊处理：仅当旧值不是 v3.x 默认值时才迁移，
        # 避免用旧版默认 -100/100 覆盖新版 -200/1000，导致 favour_levels 中的分级不可达
        V3_DEFAULT_MIN = -100
        V3_DEFAULT_MAX = 100
        if "min_favour_value" in old and old["min_favour_value"] != V3_DEFAULT_MIN:
            new_config["min_favour_value"] = old["min_favour_value"]
        if "max_favour_value" in old and old["max_favour_value"] != V3_DEFAULT_MAX:
            new_config["max_favour_value"] = old["max_favour_value"]

        # 好感度分级（支持从 WebUI JSON 编辑器来的字符串）
        if "favour_levels" in old:
            new_config["favour_levels"] = self._normalize_favour_levels(old["favour_levels"])

        # 好感度衰减配置（兼容旧版线性 → 新版结构）
        if "favour_decay" in old:
            old_decay = old["favour_decay"]
            for k in new_config["favour_decay"]:
                if k in old_decay:
                    new_config["favour_decay"][k] = old_decay[k]
            # 旧版没有 mode 字段 → 默认 linear
            if "mode" not in old_decay:
                new_config["favour_decay"]["mode"] = "linear"

        # 主动搭话配置
        if "active_chat" in old:
            for k in new_config["active_chat"]:
                if k in old["active_chat"]:
                    new_config["active_chat"][k] = old["active_chat"][k]

        # 查询权限配置
        if "query_permission" in old:
            for k in new_config["query_permission"]:
                if k in old["query_permission"]:
                    new_config["query_permission"][k] = old["query_permission"][k]

        # 高级配置
        if "advanced_config" in old:
            adv = old["advanced_config"]
            for k in new_config["advanced_config"]:
                if k in adv:
                    new_config["advanced_config"][k] = adv[k]
        # 兼容：旧版没有 modify_favour_permission → 保持默认 "admin"
        if "modify_favour_permission" not in new_config.get("advanced_config", {}):
            new_config["advanced_config"]["modify_favour_permission"] = "admin"

        # 冷暴力配置
        if "cold_violence_config" in old:
            cv = old["cold_violence_config"]
            for k in new_config["cold_violence_config"]:
                if k in cv:
                    new_config["cold_violence_config"][k] = cv[k]

        # 自动备份配置
        if "backup" in old and isinstance(old["backup"], dict):
            for k in new_config["backup"]:
                if k in old["backup"]:
                    new_config["backup"][k] = old["backup"][k]

        # 规范化所有 JSON 编辑器字段
        new_config = self._normalize_config_after_load(new_config)
        logger.info("旧配置迁移完成（新增项使用默认值，可在 WebUI 中修改）。")
        return new_config

    def _save(self) -> None:
        """保存配置到文件（仅保存到 plugin_data 目录）。

        采用「写临时文件 + 原子 rename」：先写入同目录临时文件，写入成功后再替换正式文件，
        避免写入过程中进程被杀/重启导致配置文件被截断成非法 JSON，进而触发加载失败→配置清空。
        """
        try:
            self.plugin_data_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = self.config_path.with_suffix(".json.tmp")
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self._config, f, ensure_ascii=False, indent=2)
            # os.replace 是原子操作（同文件系统内），不会留下半写文件
            os.replace(tmp_path, self.config_path)
        except Exception as e:
            logger.error(f"保存配置文件失败: {e}")

    def save(self) -> None:
        """公开的保存方法。"""
        self._save()

    def get(self, key: str, default: Any = None) -> Any:
        """获取配置项。"""
        if not self._config:
            self.load_or_create()
        return self._config.get(key, default)

    @property
    def config(self) -> Dict[str, Any]:
        """获取完整配置字典。"""
        if not self._config:
            self.load_or_create()
        return self._config

    def _validate_levels_list(self, levels: Any, scope_label: str = "全局") -> Tuple[bool, str]:
        """校验一份好感度分级列表是否合法（至少3个分级，第8个起 desc 必填）。"""
        if not isinstance(levels, list) or len(levels) < 3:
            return False, f"{scope_label}好感度分级至少需要 3 个"
        for i, lv in enumerate(levels):
            if not isinstance(lv, dict):
                return False, f"{scope_label}第 {i+1} 个分级数据格式无效"
            if i >= 7:  # 第8个起（index 7+）
                if not str(lv.get("desc", "") or "").strip():
                    return False, f"{scope_label}第 {i+1} 个分级（{lv.get('name', '未命名')}）的描述为必填项"
            lv.setdefault("name", f"等级{i+1}")
            lv.setdefault("desc", "")
        return True, ""

    def update_from_webui(self, webui_config: Dict[str, Any]) -> bool:
        """
        从 WebUI 接收配置更新并保存。
        验证分级配置合法性（至少3个分级，第8个起必填desc），以及按人格覆盖配置、同步对正则合法性。
        Returns: True 表示保存成功（失败原因记录于 self.last_validation_error）。
        """
        self.last_validation_error: str = ""

        # 验证全局分级配置
        levels = webui_config.get("favour_levels", [])
        ok, err = self._validate_levels_list(levels, "全局")
        if not ok:
            self.last_validation_error = err
            logger.error(f"{err}，保存失败。")
            return False

        # 验证动态提示词注入模板：必须保留全部占位符
        adv = webui_config.get("advanced_config")
        if isinstance(adv, dict) and "dynamic_prompt_template" in adv:
            tpl = adv.get("dynamic_prompt_template")
            missing = get_missing_dynamic_prompt_placeholders(tpl)
            if missing:
                self.last_validation_error = f"动态提示词注入模板缺少占位符: {', '.join(missing)}"
                logger.error(f"{self.last_validation_error}，保存失败。")
                return False

        # 验证按人格独立配置
        po = webui_config.get("persona_overrides")
        normalized_profiles: Optional[Dict[str, Any]] = None
        if isinstance(po, dict):
            raw_profiles = po.get("profiles") or {}
            if not isinstance(raw_profiles, dict):
                self.last_validation_error = "persona_overrides.profiles 必须是对象"
                logger.error(f"{self.last_validation_error}，保存失败。")
                return False
            normalized_profiles = {}
            for pid, prof in raw_profiles.items():
                pid_str = str(pid or "").strip()
                if not pid_str or not isinstance(prof, dict):
                    continue
                use_custom_mode = bool(prof.get("use_custom_mode", False))
                use_custom_levels = bool(prof.get("use_custom_levels", False))
                mode = str(prof.get("favour_mode") or "galgame").strip().lower()
                if mode not in ("galgame", "realistic", "custom"):
                    mode = "galgame"
                p_levels = prof.get("favour_levels") or []
                if use_custom_levels:
                    lv_ok, lv_err = self._validate_levels_list(p_levels, f"人格「{pid_str}」")
                    if not lv_ok:
                        self.last_validation_error = lv_err
                        logger.error(f"{lv_err}，保存失败。")
                        return False
                # 如果两个子开关都关且无自定义内容，不强制保留空壳，也可保留以便 UI 展示
                normalized_profiles[pid_str] = {
                    "use_custom_mode": use_custom_mode,
                    "favour_mode": mode,
                    "favour_mode_custom_prompt": str(prof.get("favour_mode_custom_prompt") or ""),
                    "use_custom_levels": use_custom_levels,
                    "favour_levels": p_levels if isinstance(p_levels, list) else [],
                }

        # 验证同步对（若随配置提交）
        ss = webui_config.get("session_sync")
        normalized_pairs: Optional[List[Dict[str, Any]]] = None
        if isinstance(ss, dict) and "pairs" in ss:
            raw_pairs = ss.get("pairs") or []
            if not isinstance(raw_pairs, list):
                self.last_validation_error = "session_sync.pairs 必须是数组"
                logger.error(f"{self.last_validation_error}，保存失败。")
                return False
            normalized_pairs = []
            for idx, p in enumerate(raw_pairs):
                p_ok, p_err, p_norm = validate_sync_pair(p)
                if not p_ok or p_norm is None:
                    self.last_validation_error = f"第 {idx+1} 条同步规则无效: {p_err}"
                    logger.error(f"{self.last_validation_error}，保存失败。")
                    return False
                normalized_pairs.append(p_norm)

        self._config = self._deep_merge(self._config, webui_config)
        self._config["favour_levels"] = levels  # 确保分级完全按 WebUI 的来
        if normalized_profiles is not None:
            self._config.setdefault("persona_overrides", {})
            self._config["persona_overrides"]["enabled"] = bool(po.get("enabled", False))
            # 全量替换 profiles，支持在 WebUI 中删除某个人格的独立配置
            self._config["persona_overrides"]["profiles"] = normalized_profiles
        if normalized_pairs is not None:
            self._config.setdefault("session_sync", {})
            self._config["session_sync"]["pairs"] = normalized_pairs
        self._save()
        logger.info("配置已通过 WebUI 更新并保存。")
        return True
