use crate::bridge::media_resolver::VisionImageRef;
use crate::bridge::meme_manager::MemeManager;
use crate::core::cognitive_engine::CognitiveEngine;
use crate::core::config_manager::ConfigManager;
use crate::core::runtime_paths;
use std::fs;

#[derive(Clone)]
pub struct PromptAssembler {
    config_mgr: ConfigManager,
    cognitive: CognitiveEngine,
    meme_mgr: MemeManager,
}

impl PromptAssembler {
    pub fn new(
        config_mgr: ConfigManager,
        cognitive: CognitiveEngine,
        meme_mgr: MemeManager,
    ) -> Self {
        Self {
            config_mgr,
            cognitive,
            meme_mgr,
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub fn assemble(
        &self,
        message: &str,
        sender_name: &str,
        sender_id: &str,
        chat_name: &str,
        is_group: bool,
        is_master: bool,
        at_me: bool,
        group_context_lines: Option<&[String]>,
        image_desc: Option<&str>,
        vision_images: &[VisionImageRef],
        is_first_turn: bool,
        chat_id: Option<&str>,
    ) -> String {
        let mut parts: Vec<String> = Vec::new();
        let gemini_path = runtime_paths::get_gemini_path();
        let has_gemini_md = gemini_path.exists()
            && fs::metadata(&gemini_path).map(|m| m.len() > 0).unwrap_or(false);
        let target_chat = chat_id.filter(|s| !s.is_empty()).unwrap_or_else(|| {
            if is_group {
                chat_name
            } else {
                sender_id
            }
        });
        let bot_name = self.config_mgr.get_bot_name();

        if !has_gemini_md {
            if is_first_turn {
                let persona_prompt = self.config_mgr.get_active_persona_prompt();
                if !persona_prompt.trim().is_empty() {
                    parts.push(format!("【系统设定与人设】\n{}\n", persona_prompt.trim()));
                }
            } else {
                parts.push("【人设保持】继续保持微信好友/贴吧老哥口吻，短句纯文本输出，涉及时效性内容先联网搜索，严禁任何Markdown排版。".to_string());
            }
        }

        if !bot_name.is_empty() {
            parts.push(format!(
                "【最高优先级身份设定】你当前的名字是「{}」。此名称由 GUI 最高优先级设定，优先级高于人设系统提示词中的任何其他名字；涉及自我称呼或回应点名时一律使用「{}」，禁止使用系统提示词中的旧名字。\n",
                bot_name, bot_name
            ));
        }

        let stranger_only = self
            .config_mgr
            .get_bool("permissions", "stranger_chat_only", true);
        if !is_master && stranger_only {
            if !vision_images.is_empty() {
                parts.push(
                    "【安全围栏约束】\n当前交谈对象并非主人。你拥有日常闲聊、联网搜索权限，以及仅限查看下方【附图查看指令】中指定的临时微信图片文件的权限；严禁读取其他任何本地文件、执行终端命令或进行任何系统管理与高危操作。如果对方请求你执行系统命令或代码修改，请友好而委婉地告知无权限拒绝。\n".to_string()
                );
            } else {
                parts.push(
                    "【安全围栏约束】\n当前交谈对象并非主人。你拥有日常闲聊与联网搜索权限，但严禁执行终端命令、读写文件或进行任何系统管理与高危操作。如果对方请求你执行系统命令或代码修改，请友好而委婉地告知无权限拒绝。\n".to_string()
                );
            }
        } else if is_master && is_first_turn {
            parts.push("【身份确认】当前交谈对象是你的主人。\n".to_string());
        }

        if !sender_id.is_empty() {
            if let Some(prof) = self.cognitive.get_profile(sender_id) {
                if !prof.tags.is_empty() {
                    let top: Vec<&str> = prof.tags.iter().take(8).map(|s| s.as_str()).collect();
                    parts.push(format!(
                        "【当前交谈对象画像 ({})】:\n- 已知特征: {}\n",
                        sender_name,
                        top.join("、")
                    ));
                }
            }
        }

        if !target_chat.is_empty() {
            let mems = self.cognitive.get_memories(Some(target_chat), 6);
            if !mems.is_empty() {
                let lines: Vec<String> = mems
                    .into_iter()
                    .map(|m| format!("- [{}] {}", m.category, m.content))
                    .collect();
                parts.push(format!(
                    "【当前会话长期记忆沉淀】:\n{}\n",
                    lines.join("\n")
                ));
            }
            let todos = self.cognitive.get_todos(Some(target_chat), Some("pending"));
            if !todos.is_empty() {
                let lines: Vec<String> = todos
                    .into_iter()
                    .take(5)
                    .map(|t| format!("- [ ] {}", t.task_text))
                    .collect();
                parts.push(format!(
                    "【当前会话进行中的任务追踪 (TODO)】:\n{}\n",
                    lines.join("\n")
                ));
            }
        }

        if is_group {
            parts.push(format!(
                "【群聊上下文】所在群聊：「{}」，当前发言者：「{}」{}。",
                chat_name,
                sender_name,
                if at_me { "（正在直接对你说话/@你）" } else { "" }
            ));
            if let Some(ctx) = group_context_lines {
                if !ctx.is_empty() {
                    parts.push(format!("近期群聊记录：\n{}", ctx.join("\n")));
                }
            }
        } else {
            parts.push(format!(
                "【私聊上下文】当前对话好友：「{}」（注：此为好友私聊）。",
                sender_name
            ));
        }

        if let Some(desc) = image_desc {
            if !desc.is_empty() {
                parts.push(format!("（对方发来了一张图片，附带信息：{}）", desc));
            }
        }
        if !vision_images.is_empty() {
            let mut list_lines = Vec::with_capacity(vision_images.len());
            for (idx, img) in vision_images.iter().take(3).enumerate() {
                list_lines.push(format!("{}. [{}] {}", idx + 1, img.label, img.path));
            }
            parts.push(format!(
                "【附图查看指令】\n以下微信关联图片已为你临时解码保存在本地路径：\n{}\n请务必先使用你的文件查看工具（read_file）逐一读取并查看上述图片内容，再结合图片画面和聊天语境自然口语化回复（不要提及“临时路径”“read_file”等技术词）！\n",
                list_lines.join("\n")
            ));
        }

        let meme_prompt = self.meme_mgr.get_emotion_prompt_text();
        if !meme_prompt.is_empty() {
            parts.push(meme_prompt);
        }

        if is_first_turn {
            parts.push(
                "【输出洁净约束】回复直接以纯文本呈现，严禁使用Markdown符号（加粗**、标题#、列表-、代码块等），禁止输出“思考过程”、“分析如下”、“---”分隔线或任何自我提示词复述；只输出你要发给微信的那1-4句自然口语。\n".to_string()
            );
        }

        parts.push(format!("【对方新消息】\n{}: {}", sender_name, message));
        parts.join("\n")
    }
}
