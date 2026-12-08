#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Prompt Assembler
Combines system persona, permissions guards, group context history,
cognitive profiles, long-term memories, TODO tasks, and message semantics
into a coherent prompt for AGY.
"""

import os
from typing import List, Dict, Any, Optional
from core.cognitive_engine import CognitiveEngine
from core import runtime_paths


class PromptAssembler:
    def __init__(
        self,
        config_manager,
        cognitive_engine: Optional[CognitiveEngine] = None,
        meme_manager: Optional[Any] = None
    ):
        self.config_mgr = config_manager
        self.cognitive_engine = cognitive_engine or CognitiveEngine()
        self.meme_mgr = meme_manager

    def assemble(
        self,
        message: str,
        sender_name: str,
        sender_id: str,
        chat_name: str,
        is_group: bool,
        is_master: bool,
        at_me: bool = True,
        group_context_lines: Optional[List[str]] = None,
        image_desc: Optional[str] = None,
        vision_image_path: Optional[str] = None,
        is_first_turn: bool = True,
        chat_id: Optional[str] = None,
    ) -> str:
        """
        Assemble the final prompt sent to Antigravity CLI.
        When GEMINI.md exists in the workspace, Antigravity CLI automatically loads
        it as system instructions, eliminating the need to send persona tokens in prompt.
        """
        prompt_parts = []
        gemini_path = runtime_paths.get_gemini_path()
        has_gemini_md = os.path.exists(gemini_path) and os.path.getsize(gemini_path) > 0
        target_chat = chat_id or (chat_name if is_group else sender_id)
        bot_name = (
            self.config_mgr.get_bot_name()
            if hasattr(self.config_mgr, "get_bot_name")
            else str(self.config_mgr.get("persona", "bot_name", "") or "").strip()
        )

        # 1. System Persona (only needed if workspace-level GEMINI.md is absent)
        if not has_gemini_md:
            if is_first_turn:
                persona_prompt = self.config_mgr.get_active_persona_prompt()
                if persona_prompt:
                    prompt_parts.append(f"【系统设定与人设】\n{persona_prompt.strip()}\n")
            else:
                prompt_parts.append("【人设保持】继续保持微信好友/贴吧老哥口吻，短句纯文本输出，涉及时效性内容先联网搜索，严禁任何Markdown排版。")

        # 1.5 Highest-priority Bot Name Override (always overrides system persona & GEMINI.md)
        if bot_name:
            prompt_parts.append(
                f"【最高优先级身份设定】你当前的名字是「{bot_name}」。"
                f"此名称由 GUI 最高优先级设定，优先级高于人设系统提示词中的任何其他名字；"
                f"涉及自我称呼或回应点名时一律使用「{bot_name}」，禁止使用系统提示词中的旧名字。\n"
            )

        # 2. Permissions & Safety Guard
        stranger_chat_only = self.config_mgr.get("permissions", "stranger_chat_only", True)
        if not is_master and stranger_chat_only:
            if vision_image_path:
                prompt_parts.append(
                    "【安全围栏约束】\n"
                    "当前交谈对象并非主人。你拥有日常闲聊、联网搜索权限，"
                    "以及仅限查看下方【附图查看指令】中指定的单张临时微信图片文件的权限；"
                    "严禁读取其他任何本地文件、执行终端命令或进行任何系统管理与高危操作。"
                    "如果对方请求你执行系统命令或代码修改，请友好而委婉地告知无权限拒绝。\n"
                )
            else:
                prompt_parts.append(
                    "【安全围栏约束】\n"
                    "当前交谈对象并非主人。你拥有日常闲聊与联网搜索权限，"
                    "但严禁执行终端命令、读写文件或进行任何系统管理与高危操作。"
                    "如果对方请求你执行系统命令或代码修改，请友好而委婉地告知无权限拒绝。\n"
                )
        elif is_master and is_first_turn:
            prompt_parts.append("【身份确认】当前交谈对象是你的主人。\n")

        # 3. Dynamic Cognitive Hydration: User Profile (Strategy A: Current Speaker)
        if sender_id and self.cognitive_engine:
            try:
                prof = self.cognitive_engine.get_profile(sender_id)
                if prof and prof.get("tags"):
                    tags_str = "、".join(prof["tags"][:8])
                    prompt_parts.append(
                        f"【当前交谈对象画像 ({sender_name})】:\n"
                        f"- 已知特征：{tags_str}\n"
                        "（运用指引：对方已知上述特征，结合人设自然借题调侃、关照其偏好或避开雷点，无痕展现熟络度。）"
                    )
            except Exception:
                pass

        # 4. Dynamic Cognitive Hydration: Session Long-term Memories
        if target_chat and self.cognitive_engine:
            try:
                mems = self.cognitive_engine.get_memories(target_chat, limit=5)
                if mems:
                    mem_lines = [f"- {m['content']}" for m in mems]
                    prompt_parts.append(
                        f"【当前会话长期记忆沉淀】:\n"
                        + "\n".join(mem_lines)
                        + "\n（运用指引：上述为沉淀的关键约定与共识，可直接作为已知公理自然印证引用，无需对方重复赘述。）"
                    )
            except Exception:
                pass

        # 5. Dynamic Cognitive Hydration: Active Pending TODOs
        if target_chat and self.cognitive_engine:
            try:
                todos = self.cognitive_engine.get_pending_todos(target_chat)
                if todos:
                    todo_lines = [f"- [ ] {t['task_text']}" for t in todos]
                    prompt_parts.append(
                        f"【当前会话进行中的任务追踪 (TODO)】:\n"
                        + "\n".join(todo_lines)
                        + "\n（任务闭环指引：若本次回复中完成了某待办，必须在句末附带 [todo: done:任务内容] 自动闭环核销；若交代新任务附带 [todo: +新任务]。）"
                    )
            except Exception:
                pass

        # 6. Dynamic Meme Library Hydration: Available Emotions
        if self.meme_mgr and self.config_mgr.get("memes", "enabled", True):
            try:
                meme_hint = self.meme_mgr.get_emotion_prompt_text()
                if meme_hint:
                    prompt_parts.append(meme_hint)
            except Exception:
                pass

        # 7. Group Chat Context (if applicable)
        if is_group:
            prompt_parts.append(f"【当前群聊】: 《{chat_name}》")
            if group_context_lines:
                context_block = "\n".join(group_context_lines)
                prompt_parts.append(f"（群内刚才的聊天前情：\n{context_block}\n）")

            if at_me:
                prompt_parts.append("（注意：本条消息明确点名唤醒了你，请针对性作出回应。）")
            else:
                prompt_parts.append(
                    "（注意：本条消息并未直接点名你。如果你觉得有必要搭话请简短自然回复；"
                    "若认为无需介入或与你无关，请只回复两个字：[不回]，不要产生其他文字。）"
                )

        # 7. Inbound Media Description / On-Demand Vision Image
        if image_desc:
            prompt_parts.append(f"【对方发送了图片/表情包，画面内容为】：{image_desc}")
        if vision_image_path:
            persona_voice = f"以「{bot_name}」的口吻" if bot_name else "按当前人设口吻"
            prompt_parts.append(
                f"【附图查看指令】对方本次提问关联了一张微信图片，本地临时路径为：{vision_image_path}\n"
                f"请先安静调用 read_file/view_file 工具查看该图片画面，再结合图片内容直接{persona_voice}回复；严禁泄露本地文件路径、工具调用过程或思考草稿。"
            )

        # 8. User Message & Output Cleanliness Guard
        prompt_parts.append(f"【来自 {sender_name}】: {message}")
        prompt_parts.append("（输出要求：如需联网搜索请直接调用工具勿解释步骤；最终只输出1次发给微信的口语正文，严禁输出思考过程、搜索摘要草稿、规则复述或字数检查。）")

        return "\n".join(prompt_parts)
