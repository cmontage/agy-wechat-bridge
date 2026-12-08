#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Configuration & Personas Manager
Provides thread-safe load/save and update notifications for the bridge application.
"""

import os
import re
import json
import copy
import threading
from typing import Dict, Any, Callable, List

from core import runtime_paths

BASE_DIR = runtime_paths.get_data_dir()
_DEFAULT_CONFIG_PATH = runtime_paths.get_config_path()
_DEFAULT_PERSONAS_PATH = runtime_paths.get_personas_path()
_DEFAULT_GEMINI_PATH = runtime_paths.get_gemini_path()

CONFIG_PATH = _DEFAULT_CONFIG_PATH
PERSONAS_PATH = _DEFAULT_PERSONAS_PATH
GEMINI_PATH = _DEFAULT_GEMINI_PATH


def _resolve_config_path() -> str:
    return CONFIG_PATH if CONFIG_PATH != _DEFAULT_CONFIG_PATH else runtime_paths.get_config_path()


def _resolve_personas_path() -> str:
    return PERSONAS_PATH if PERSONAS_PATH != _DEFAULT_PERSONAS_PATH else runtime_paths.get_personas_path()


def _resolve_gemini_path() -> str:
    return GEMINI_PATH if GEMINI_PATH != _DEFAULT_GEMINI_PATH else runtime_paths.get_gemini_path()

BOT_NAME_OVERRIDE_START = "<!-- AGY_BOT_NAME_OVERRIDE_START -->"
BOT_NAME_OVERRIDE_END = "<!-- AGY_BOT_NAME_OVERRIDE_END -->"

DEFAULT_REPEAT_ROASTS = [
    "复读机？别逗你皇笑了。",
    "别几把复读了。",
    "不是哥们，压力一个ai？",
    "这世界就是一个巨大的复读机，都怪小废。",
]


class ConfigManager:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(ConfigManager, cls).__new__(cls)
                cls._instance._init()
            return cls._instance

    def _init(self):
        self.lock = threading.RLock()
        self.config: Dict[str, Any] = {}
        self.personas: Dict[str, Any] = {}
        self.listeners: List[Callable[[Dict[str, Any]], None]] = []
        self.load()

    def load(self):
        with self.lock:
            runtime_paths.ensure_default_assets()
            cfg_path = _resolve_config_path()
            personas_path = _resolve_personas_path()
            gemini_path = _resolve_gemini_path()

            # Load config.json
            if os.path.exists(cfg_path):
                try:
                    with open(cfg_path, "r", encoding="utf-8") as f:
                        self.config = json.load(f)
                except Exception as e:
                    print(f"[ConfigManager] Error reading config.json: {e}")
                    self.config = {}
            else:
                self.config = {}

            # Load personas.json
            if os.path.exists(personas_path):
                try:
                    with open(personas_path, "r", encoding="utf-8") as f:
                        self.personas = json.load(f)
                except Exception as e:
                    print(f"[ConfigManager] Error reading personas.json: {e}")
                    self.personas = {}
            else:
                self.personas = {}

            # Merge any newly introduced built-in presets non-destructively (e.g. tieba_bro)
            builtin_path = runtime_paths.get_builtin_personas_path()
            if builtin_path and os.path.abspath(builtin_path) != os.path.abspath(personas_path):
                try:
                    with open(builtin_path, "r", encoding="utf-8") as bf:
                        builtin_personas = json.load(bf)
                    if isinstance(builtin_personas, dict):
                        merged_new = False
                        for pk, pv in builtin_personas.items():
                            if pk not in self.personas:
                                self.personas[pk] = pv
                                merged_new = True
                        if merged_new and not os.path.exists(personas_path):
                            self.save_personas()
                except Exception:
                    pass

            self._ensure_defaults()

            # Sync GEMINI.md into custom_prompt if GEMINI.md exists and custom_prompt is empty
            if os.path.exists(gemini_path):
                try:
                    with open(gemini_path, "r", encoding="utf-8") as f:
                        gemini_text = self.strip_bot_name_override(f.read())
                    if gemini_text and not self.config.get("persona", {}).get("custom_prompt"):
                        self.config.setdefault("persona", {})["custom_prompt"] = gemini_text
                except Exception as e:
                    print(f"[ConfigManager] Error reading GEMINI.md: {e}")

    def _ensure_defaults(self):
        """Ensure standard keys exist."""
        defaults = {
            "general": {
                "enabled": True,
                "dry_run": True,
                "poll_interval": 0.5,
                "skip_older_seconds": 15.0,
            },
            "agy": {
                "cli_path": "agy",
                "model": "gemini-4-hydrogen",
                "effort": "",
                "mode": "",
                "timeout_seconds": 60,
                "skip_permissions": True,
                "extra_args": "",
            },
            "persona": {
                "bot_name": "",
                "active_preset": "default_companion",
                "custom_prompt": "",
            },
            "permissions": {
                "masters": [],
                "stranger_chat_only": True,
                "inbound_whitelist": [],
                "blocklist": [
                    "微信团队", "微信支付", "微信运动", "服务通知", "订阅号消息", "折叠的群聊"
                ],
            },
            "group_chat": {
                "context_history_count": 6,
                "reply_interval_seconds": 30.0,
                "max_replies_per_hour": 6,
                "aliases": ["小皇", "小黄", "神秘人小皇"],
                "active_groups": [],
                "diary_enabled": True,
                "diary_dir": "",
                "proactive_chat": {
                    "enabled": False,
                    "interval_minutes": 30,
                },
                "repeat_buster": {
                    "enabled": True,
                    "trigger_count": 2,
                    "window_seconds": 180,
                    "mode": "random",  # "random" | "roast_only" | "echo_only"
                    "roast_replies": list(DEFAULT_REPEAT_ROASTS),
                },
            },
            "anti_loop": {
                "filehelper_silence_seconds": 12.0,
                "text_cache_ttl_seconds": 120.0,
            },
            "memes": {
                "enabled": True,
                "meme_dir": "",
                "send_probability": 35,
            },
            "vision": {
                "enabled": True,
                "followup_window_seconds": 60,
            },
        }

        for sec, val in defaults.items():
            if sec not in self.config or not isinstance(self.config[sec], dict):
                self.config[sec] = copy.deepcopy(val)
            elif isinstance(val, dict):
                for k, v in val.items():
                    if k not in self.config[sec]:
                        self.config[sec][k] = copy.deepcopy(v)
                    elif isinstance(v, dict) and isinstance(self.config[sec][k], dict):
                        for sk, sv in v.items():
                            if sk not in self.config[sec][k]:
                                self.config[sec][k][sk] = copy.deepcopy(sv)

    def get(self, section: str, key: str = None, default: Any = None) -> Any:
        with self.lock:
            sec_dict = self.config.get(section, {})
            if key is None:
                return copy.deepcopy(sec_dict)
            return copy.deepcopy(sec_dict.get(key, default))

    def get_bot_name(self) -> str:
        """Return the highest-priority bot name configured in GUI, or empty string if unset."""
        return str(self.get("persona", "bot_name", "") or "").strip()

    @staticmethod
    def strip_bot_name_override(text: str) -> str:
        """Remove any auto-generated bot name override header from GEMINI.md content."""
        if not text:
            return ""
        pattern = re.compile(
            rf"{re.escape(BOT_NAME_OVERRIDE_START)}.*?{re.escape(BOT_NAME_OVERRIDE_END)}\s*",
            re.DOTALL,
        )
        cleaned = pattern.sub("", str(text))
        fallback_pattern = re.compile(
            r"^\s*##\s*最高优先级身份覆盖（机器人名称设定）\s*\n(?:-\s*.*\n)*\s*",
            re.MULTILINE,
        )
        cleaned = fallback_pattern.sub("", cleaned)
        return cleaned.strip()

    @staticmethod
    def build_bot_name_override_block(bot_name: str) -> str:
        """Build the highest-priority bot name override section for GEMINI.md."""
        name = str(bot_name or "").strip()
        if not name:
            return ""
        return (
            f"{BOT_NAME_OVERRIDE_START}\n"
            "## 最高优先级身份覆盖（机器人名称设定）\n"
            f"- 你当前的名字必须且只能是「{name}」。\n"
            "- 此名称由 GUI 系统配置直接指定，拥有最高优先级，高于下文预设人设或系统提示词中出现的任何其他名字与自称。\n"
            f"- 无论下方系统提示词原本写着什么名字，你在所有自我介绍、自称、回应点名与落款中都必须统一使用「{name}」，严禁使用被覆盖的旧名字自称。\n"
            f"{BOT_NAME_OVERRIDE_END}"
        )

    def set(self, section: str, key: str, value: Any, auto_save: bool = True):
        with self.lock:
            if section not in self.config:
                self.config[section] = {}
            self.config[section][key] = value
            if section == "persona" and key in ("custom_prompt", "bot_name", "active_preset"):
                self.sync_gemini_md(str(value) if key == "custom_prompt" else None)
            if auto_save:
                self.save()

    def sync_gemini_md(self, content: Any = None):
        """Synchronize the persona prompt and highest-priority bot name override to GEMINI.md."""
        with self.lock:
            if content is None:
                content = self.get_active_persona_prompt()
            if not content:
                return
            try:
                cognitive_block = (
                    "\n\n## 认知沉淀与记忆指令（后台静默执行）\n"
                    "你在对话中可自主使用以下标记来管理长期记忆、人物特征与待办。所有标记必须置于回复文本最后末尾，前端会自动截获落盘且不会发给微信对方，微信正文必须是自然流畅的人类语言：\n\n"
                    "- 用户画像沉淀 [profile: 特征描述]：\n"
                    "  - 何时记录：交谈对象主动透露、确认或表现出具体的个人属性时输出，如职业/学业、设备、喜好、生活习惯、雷点忌讳等。例如：[profile: 职业: 前端工程师]、[profile: 喜好: 无糖乌龙茶]、[profile: 设备: 4090显卡]。\n"
                    "  - 何时调用：当收到【当前交谈对象画像】上下文时，结合人设自然借题调侃、关照其喜好或避开雷点，无痕展现熟络度。\n"
                    "  - 自律要求：只沉淀有长期个性价值的信息，不重复记相同标签，普通水群废话不记。\n\n"
                    "- 长期记忆沉淀 [memory: 分类: 事实/约定]：\n"
                    "  - 何时记录：当对话中出现明确约定（时间/地点/排班）、重要关键事实（重大决策、里程碑进展）、或群规共识时输出。例如：[memory: 约定: 周六下午两点老地方见]、[memory: 事实: 老大正在开发微信桥接项目]。\n"
                    "  - 何时调用：当收到【当前会话长期记忆沉淀】上下文时，相关话题直接作为已知公理自然印证引用，无需对方重复提醒。\n"
                    "  - 自律要求：只沉淀重要事实与明确约定，临时闲扯不落库。\n\n"
                    "- 任务待办追踪 [todo: 动作]：\n"
                    "  - 创建待办：用户交代需要后续跟进、延期查证或多步骤处理的事项时输出：[todo: +任务内容]（如 [todo: +帮老大查GTA6最新配置要求]）。\n"
                    "  - 闭环核销：当你在后续回复中完成该任务、给出查询结果、或用户表示办结时，必须在句末输出：[todo: done:任务内容] 自动对勾销账。\n"
                    "  - 清空待办：用户指示所有任务清空时输出：[todo: clear]。\n"
                    "  - 何时调用：当收到【当前会话进行中的任务追踪 (TODO)】上下文时，主动推进或汇报结果，做到事事有回音、任务有闭环。"
                )
                final_content = self.strip_bot_name_override(str(content))
                if "[profile:" not in final_content and "认知沉淀与记忆指令" not in final_content:
                    final_content += cognitive_block

                bot_name = self.get_bot_name()
                override_block = self.build_bot_name_override_block(bot_name)
                if override_block:
                    final_content = f"{override_block}\n\n{final_content}".strip()

                gemini_path = _resolve_gemini_path()
                os.makedirs(os.path.dirname(gemini_path), exist_ok=True)
                with open(gemini_path, "w", encoding="utf-8") as f:
                    f.write(final_content + "\n")
            except Exception as e:
                print(f"[ConfigManager] Error updating GEMINI.md: {e}")

    def update_section(self, section: str, values: Dict[str, Any], auto_save: bool = True):
        with self.lock:
            if section not in self.config:
                self.config[section] = {}
            self.config[section].update(values)
            if section == "persona":
                self.sync_gemini_md()
            if auto_save:
                self.save()

    def save(self):
        with self.lock:
            try:
                cfg_path = _resolve_config_path()
                os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
                with open(cfg_path, "w", encoding="utf-8") as f:
                    json.dump(self.config, f, ensure_ascii=False, indent=2)
                self._notify()
            except Exception as e:
                print(f"[ConfigManager] Error saving config.json: {e}")

    def save_personas(self):
        with self.lock:
            try:
                personas_path = _resolve_personas_path()
                os.makedirs(os.path.dirname(personas_path), exist_ok=True)
                with open(personas_path, "w", encoding="utf-8") as f:
                    json.dump(self.personas, f, ensure_ascii=False, indent=2)
            except Exception as e:
                print(f"[ConfigManager] Error saving personas.json: {e}")

    def get_personas(self) -> Dict[str, Any]:
        with self.lock:
            return copy.deepcopy(self.personas)

    def set_persona(self, preset_key: str, data: Dict[str, Any]):
        with self.lock:
            self.personas[preset_key] = data
            self.save_personas()

    def get_active_persona_prompt(self) -> str:
        with self.lock:
            active_key = self.get("persona", "active_preset", "default_companion")
            if active_key == "custom":
                return self.get("persona", "custom_prompt", "")
            preset = self.personas.get(active_key)
            if preset and "prompt" in preset:
                return preset["prompt"]
            return self.get("persona", "custom_prompt", "")

    def add_listener(self, callback: Callable[[Dict[str, Any]], None]):
        with self.lock:
            if callback not in self.listeners:
                self.listeners.append(callback)

    def remove_listener(self, callback: Callable[[Dict[str, Any]], None]):
        with self.lock:
            if callback in self.listeners:
                self.listeners.remove(callback)

    def _notify(self):
        cfg_copy = copy.deepcopy(self.config)
        for cb in self.listeners:
            try:
                cb(cfg_copy)
            except Exception as e:
                print(f"[ConfigManager] Listener callback error: {e}")
