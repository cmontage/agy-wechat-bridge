use crate::core::runtime_paths;
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::collections::BTreeMap;
use std::fs;
use std::sync::{Arc, RwLock};

pub const BOT_NAME_OVERRIDE_START: &str = "<!-- AGY_BOT_NAME_OVERRIDE_START -->";
pub const BOT_NAME_OVERRIDE_END: &str = "<!-- AGY_BOT_NAME_OVERRIDE_END -->";

pub fn default_repeat_roasts() -> Vec<String> {
    vec![
        "复读机？别逗你皇笑了。".to_string(),
        "别几把复读了。".to_string(),
        "不是哥们，压力一个ai？".to_string(),
        "这世界就是一个巨大的复读机，都怪小废。".to_string(),
    ]
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PersonaPreset {
    pub name: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub prompt: String,
}

pub type PersonasMap = BTreeMap<String, PersonaPreset>;

pub fn default_config_value() -> Value {
    serde_json::json!({
        "general": {
            "enabled": true,
            "dry_run": true,
            "poll_interval": 0.5,
            "skip_older_seconds": 15.0,
            "wechat_db_dir": ""
        },
        "agy": {
            "cli_path": "agy",
            "model": "gemini-4-hydrogen",
            "effort": "",
            "mode": "",
            "timeout_seconds": 60,
            "skip_permissions": true,
            "extra_args": "",
            "proxy": ""
        },
        "persona": {
            "bot_name": "",
            "active_preset": "default_companion",
            "custom_prompt": ""
        },
        "permissions": {
            "masters": [],
            "stranger_chat_only": true,
            "inbound_whitelist": [],
            "blocklist": [
                "微信团队", "微信支付", "微信运动", "服务通知", "订阅号消息", "折叠的群聊"
            ]
        },
        "group_chat": {
            "context_history_count": 6,
            "reply_interval_seconds": 30.0,
            "max_replies_per_hour": 6,
            "aliases": ["小皇", "小黄", "神秘人小皇"],
            "active_groups": [],
            "diary_enabled": true,
            "diary_dir": "",
            "proactive_chat": {
                "enabled": false,
                "interval_minutes": 30
            },
            "repeat_buster": {
                "enabled": true,
                "trigger_count": 2,
                "window_seconds": 180,
                "mode": "random",
                "roast_replies": default_repeat_roasts()
            }
        },
        "anti_loop": {
            "filehelper_silence_seconds": 12.0,
            "text_cache_ttl_seconds": 120.0
        },
        "memes": {
            "enabled": true,
            "meme_dir": "",
            "send_probability": 35
        },
        "vision": {
            "enabled": true,
            "followup_window_seconds": 60
        }
    })
}

fn merge_defaults(target: &mut Value, defaults: &Value) {
    if let (Some(t_obj), Some(d_obj)) = (target.as_object_mut(), defaults.as_object()) {
        for (k, dv) in d_obj {
            match t_obj.get_mut(k) {
                None => {
                    t_obj.insert(k.clone(), dv.clone());
                }
                Some(tv) => {
                    if tv.is_object() && dv.is_object() {
                        merge_defaults(tv, dv);
                    } else if !tv.is_object() && dv.is_object() {
                        *tv = dv.clone();
                    }
                }
            }
        }
    }
}

#[derive(Clone)]
pub struct ConfigManager {
    config: Arc<RwLock<Value>>,
    personas: Arc<RwLock<PersonasMap>>,
}

impl ConfigManager {
    pub fn load_default() -> Self {
        runtime_paths::ensure_default_assets();
        let mgr = Self {
            config: Arc::new(RwLock::new(default_config_value())),
            personas: Arc::new(RwLock::new(BTreeMap::new())),
        };
        mgr.reload();
        mgr
    }

    pub fn reload(&self) {
        let cfg_path = runtime_paths::get_config_path();
        let mut loaded_cfg = if cfg_path.exists() {
            fs::read_to_string(&cfg_path)
                .ok()
                .and_then(|s| serde_json::from_str::<Value>(&s).ok())
                .unwrap_or_else(|| Value::Object(Map::new()))
        } else {
            Value::Object(Map::new())
        };
        if !loaded_cfg.is_object() {
            loaded_cfg = Value::Object(Map::new());
        }
        merge_defaults(&mut loaded_cfg, &default_config_value());

        let personas_path = runtime_paths::get_personas_path();
        let mut loaded_personas: PersonasMap = if personas_path.exists() {
            fs::read_to_string(&personas_path)
                .ok()
                .and_then(|s| serde_json::from_str::<PersonasMap>(&s).ok())
                .unwrap_or_default()
        } else {
            BTreeMap::new()
        };

        if let Ok(builtin) = serde_json::from_str::<PersonasMap>(runtime_paths::BUILTIN_PERSONAS_JSON) {
            for (k, v) in builtin {
                loaded_personas.entry(k).or_insert(v);
            }
        }

        // Sync GEMINI.md into custom_prompt if GEMINI.md non-empty and custom_prompt empty
        let gemini_path = runtime_paths::get_gemini_path();
        if gemini_path.exists() {
            if let Ok(raw_gem) = fs::read_to_string(&gemini_path) {
                let cleaned = Self::strip_bot_name_override(&raw_gem);
                let cur_custom = loaded_cfg
                    .get("persona")
                    .and_then(|p| p.get("custom_prompt"))
                    .and_then(|v| v.as_str())
                    .unwrap_or("");
                if !cleaned.is_empty() && cur_custom.trim().is_empty() {
                    if let Some(p_obj) = loaded_cfg.get_mut("persona").and_then(|v| v.as_object_mut()) {
                        p_obj.insert("custom_prompt".to_string(), Value::String(cleaned));
                    }
                }
            }
        }

        *self.config.write().expect("config lock") = loaded_cfg;
        *self.personas.write().expect("personas lock") = loaded_personas;
    }

    pub fn get_all(&self) -> Value {
        self.config.read().expect("config lock").clone()
    }

    pub fn get_value(&self, section: &str, key: &str) -> Option<Value> {
        self.config
            .read()
            .expect("config lock")
            .get(section)
            .and_then(|s| s.get(key))
            .cloned()
    }

    pub fn get_str(&self, section: &str, key: &str, default: &str) -> String {
        self.get_value(section, key)
            .and_then(|v| v.as_str().map(|s| s.to_string()))
            .unwrap_or_else(|| default.to_string())
    }

    pub fn get_bool(&self, section: &str, key: &str, default: bool) -> bool {
        self.get_value(section, key)
            .and_then(|v| v.as_bool())
            .unwrap_or(default)
    }

    pub fn get_f64(&self, section: &str, key: &str, default: f64) -> f64 {
        self.get_value(section, key)
            .and_then(|v| v.as_f64())
            .unwrap_or(default)
    }

    pub fn get_i64(&self, section: &str, key: &str, default: i64) -> i64 {
        self.get_value(section, key)
            .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f.round() as i64)))
            .unwrap_or(default)
    }

    pub fn get_string_list(&self, section: &str, key: &str) -> Vec<String> {
        self.get_value(section, key)
            .and_then(|v| v.as_array().cloned())
            .map(|arr| {
                arr.into_iter()
                    .filter_map(|x| x.as_str().map(|s| s.to_string()))
                    .collect()
            })
            .unwrap_or_default()
    }

    pub fn get_bot_name(&self) -> String {
        self.get_str("persona", "bot_name", "").trim().to_string()
    }

    pub fn set_value(&self, section: &str, key: &str, val: Value, auto_save: bool) {
        let mut should_sync_gemini = false;
        let mut explicit_content: Option<String> = None;
        {
            let mut cfg = self.config.write().expect("config lock");
            if let Some(root) = cfg.as_object_mut() {
                let sec = root
                    .entry(section.to_string())
                    .or_insert_with(|| Value::Object(Map::new()));
                if let Some(sec_obj) = sec.as_object_mut() {
                    sec_obj.insert(key.to_string(), val.clone());
                }
            }
            if section == "persona"
                && matches!(key, "custom_prompt" | "bot_name" | "active_preset")
            {
                should_sync_gemini = true;
                if key == "custom_prompt" {
                    explicit_content = val.as_str().map(|s| s.to_string());
                }
            }
        }
        if should_sync_gemini {
            self.sync_gemini_md(explicit_content.as_deref());
        }
        if auto_save {
            self.save();
        }
    }

    pub fn update_section(&self, section: &str, patch: Map<String, Value>, auto_save: bool) {
        {
            let mut cfg = self.config.write().expect("config lock");
            if let Some(root) = cfg.as_object_mut() {
                let sec = root
                    .entry(section.to_string())
                    .or_insert_with(|| Value::Object(Map::new()));
                if let Some(sec_obj) = sec.as_object_mut() {
                    for (k, v) in patch {
                        sec_obj.insert(k, v);
                    }
                }
            }
        }
        if section == "persona" {
            self.sync_gemini_md(None);
        }
        if auto_save {
            self.save();
        }
    }

    pub fn save(&self) {
        let cfg_path = runtime_paths::get_config_path();
        if let Some(parent) = cfg_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let data = self.config.read().expect("config lock");
        if let Ok(pretty) = serde_json::to_string_pretty(&*data) {
            let _ = fs::write(&cfg_path, pretty);
        }
    }

    pub fn get_personas(&self) -> PersonasMap {
        self.personas.read().expect("personas lock").clone()
    }

    pub fn save_personas(&self) {
        let p_path = runtime_paths::get_personas_path();
        if let Some(parent) = p_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let data = self.personas.read().expect("personas lock");
        if let Ok(pretty) = serde_json::to_string_pretty(&*data) {
            let _ = fs::write(&p_path, pretty);
        }
    }

    pub fn get_active_persona_prompt(&self) -> String {
        let active_key = self.get_str("persona", "active_preset", "default_companion");
        if active_key == "custom" {
            return self.get_str("persona", "custom_prompt", "");
        }
        let personas = self.personas.read().expect("personas lock");
        if let Some(p) = personas.get(&active_key) {
            if !p.prompt.is_empty() {
                return p.prompt.clone();
            }
        }
        drop(personas);
        self.get_str("persona", "custom_prompt", "")
    }

    pub fn strip_bot_name_override(text: &str) -> String {
        if text.is_empty() {
            return String::new();
        }
        let pat = format!(
            "(?s){}.*?{}\\s*",
            regex::escape(BOT_NAME_OVERRIDE_START),
            regex::escape(BOT_NAME_OVERRIDE_END)
        );
        let re = Regex::new(&pat).unwrap();
        let cleaned = re.replace_all(text, "");
        let fb = Regex::new(
            r"(?m)^\s*##\s*最高优先级身份覆盖（机器人名称设定）\s*\n(?:-\s*.*\n)*\s*",
        )
        .unwrap();
        fb.replace_all(&cleaned, "").trim().to_string()
    }

    pub fn build_bot_name_override_block(bot_name: &str) -> String {
        let name = bot_name.trim();
        if name.is_empty() {
            return String::new();
        }
        format!(
            "{}\n## 最高优先级身份覆盖（机器人名称设定）\n\
            - 你当前的名字必须且只能是「{}」。\n\
            - 此名称由 GUI 系统配置直接指定，拥有最高优先级，高于下文预设人设或系统提示词中出现的任何其他名字与自称。\n\
            - 无论下方系统提示词原本写着什么名字，你在所有自我介绍、自称、回应点名与落款中都必须统一使用「{}」，严禁使用被覆盖的旧名字自称。\n{}",
            BOT_NAME_OVERRIDE_START, name, name, BOT_NAME_OVERRIDE_END
        )
    }

    pub fn sync_gemini_md(&self, content: Option<&str>) {
        let raw = content
            .map(|s| s.to_string())
            .unwrap_or_else(|| self.get_active_persona_prompt());
        if raw.trim().is_empty() {
            return;
        }
        let mut final_content = Self::strip_bot_name_override(&raw);
        if !final_content.contains("[profile:") && !final_content.contains("认知沉淀与记忆指令") {
            final_content.push_str(
                "\n\n## 认知沉淀与记忆指令（后台静默执行）\n\
                你在对话中可自主使用以下标记来管理长期记忆、人物特征与待办。所有标记必须置于回复文本最后末尾，前端会自动截获落盘且不会发给微信对方，微信正文必须是自然流畅的人类语言：\n\n\
                - 用户画像沉淀 [profile: 特征描述]：\n  \
                  - 何时记录：交谈对象主动透露、确认或表现出具体的个人属性时输出，如职业/学业、设备、喜好、生活习惯、雷点忌讳等。例如：[profile: 职业: 前端工程师]、[profile: 喜好: 无糖乌龙茶]。\n  \
                  - 何时调用：当收到【当前交谈对象画像】上下文时，结合人设自然借题调侃、关照其喜好或避开雷点。\n\n\
                - 长期记忆沉淀 [memory: 分类: 事实/约定]：\n  \
                  - 何时记录：当对话中出现明确约定或重要关键事实时输出。例如：[memory: 约定: 周六下午两点老地方见]。\n\n\
                - 任务待办追踪 [todo: 动作]：\n  \
                  - 创建待办：[todo: +任务内容]；闭环核销：[todo: done:任务内容]；清空待办：[todo: clear]。"
            );
        }
        let bot_name = self.get_bot_name();
        let override_block = Self::build_bot_name_override_block(&bot_name);
        if !override_block.is_empty() {
            final_content = format!("{}\n\n{}", override_block, final_content).trim().to_string();
        }
        let gemini_path = runtime_paths::get_gemini_path();
        if let Some(parent) = gemini_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let _ = fs::write(gemini_path, format!("{}\n", final_content));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_config_and_bot_name_override() {
        let _guard = runtime_paths::TEST_DATA_DIR_LOCK
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let tmp = tempfile::tempdir().unwrap();
        let p = tmp.path().to_string_lossy().to_string();
        runtime_paths::set_data_dir_override(Some(&p));
        let cm = ConfigManager::load_default();
        assert!(cm.get_personas().contains_key("tieba_bro"));
        cm.set_value("persona", "bot_name", Value::String("阿强".into()), true);
        cm.sync_gemini_md(Some("你叫小皇，是一个群聊助手。"));
        let g = fs::read_to_string(runtime_paths::get_gemini_path()).unwrap();
        assert!(g.contains("「阿强」"));
        assert!(g.contains("[profile:"));
        let stripped = ConfigManager::strip_bot_name_override(&g);
        assert!(!stripped.contains(BOT_NAME_OVERRIDE_START));
        runtime_paths::set_data_dir_override(None);
    }
}
