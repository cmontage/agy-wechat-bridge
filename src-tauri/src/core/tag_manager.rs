use crate::core::quote_card;
use crate::core::runtime_paths;
use chrono::Local;
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::path::Path;
use std::sync::{Arc, RwLock};
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TagItem {
    pub tag: String,
    #[serde(rename = "type")]
    pub tag_type: String,
    pub content: String,
    #[serde(default)]
    pub created_by: String,
    #[serde(default)]
    pub created_at: String,
    #[serde(default)]
    pub chat_name: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub quoted_user_id: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub quoted_nickname: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub avatar_path: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub card_path: String,
}

#[derive(Clone)]
pub struct TagManager {
    tags: Arc<RwLock<BTreeMap<String, TagItem>>>,
}

impl TagManager {
    pub fn load_default() -> Self {
        let mgr = Self {
            tags: Arc::new(RwLock::new(BTreeMap::new())),
        };
        mgr.reload();
        mgr
    }

    pub fn reload(&self) {
        let path = runtime_paths::get_tags_path();
        let data: BTreeMap<String, TagItem> = if path.exists() {
            fs::read_to_string(&path)
                .ok()
                .and_then(|s| serde_json::from_str(&s).ok())
                .unwrap_or_default()
        } else {
            BTreeMap::new()
        };
        *self.tags.write().expect("tags lock") = data;
    }

    pub fn save(&self) {
        let path = runtime_paths::get_tags_path();
        if let Some(parent) = path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let guard = self.tags.read().expect("tags lock");
        if let Ok(pretty) = serde_json::to_string_pretty(&*guard) {
            let _ = fs::write(&path, pretty);
        }
    }

    #[allow(clippy::too_many_arguments)]
    pub fn add_tag(
        &self,
        tag: &str,
        tag_type: &str,
        content: &str,
        created_by: &str,
        chat_name: &str,
        quoted_user_id: &str,
        quoted_nickname: &str,
        avatar_path: &str,
        card_path: &str,
    ) -> bool {
        let clean_tag = tag.trim();
        if clean_tag.is_empty() {
            return false;
        }
        let img_dir = runtime_paths::get_tags_img_dir();
        let safe_re = Regex::new(r#"[\\/*?:"<>|]"#).unwrap();
        let safe_tag = safe_re.replace_all(clean_tag, "_").to_string();
        let ts = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);

        let mut final_content = if tag_type == "text" {
            content.trim().to_string()
        } else {
            content.to_string()
        };

        if tag_type == "image" && Path::new(content).exists() {
            let ext = Path::new(content)
                .extension()
                .and_then(|e| e.to_str())
                .unwrap_or("jpg");
            let dest = img_dir.join(format!("{}_{}.{}", safe_tag, ts, ext));
            if fs::copy(content, &dest).is_ok() {
                final_content = dest.to_string_lossy().to_string();
            }
        }

        let mut stored_avatar = String::new();
        let mut stored_card = card_path.to_string();
        if tag_type == "text"
            && (!quoted_nickname.is_empty()
                || !quoted_user_id.is_empty()
                || !avatar_path.is_empty())
        {
            if !avatar_path.is_empty() && Path::new(avatar_path).exists() {
                let av_dir = img_dir.join("avatars");
                let _ = fs::create_dir_all(&av_dir);
                let av_ext = Path::new(avatar_path)
                    .extension()
                    .and_then(|e| e.to_str())
                    .unwrap_or("jpg");
                let uid_base = if quoted_user_id.is_empty() {
                    safe_tag.as_str()
                } else {
                    quoted_user_id
                };
                let safe_uid = safe_re.replace_all(uid_base, "_");
                let av_dest = av_dir.join(format!("{}_{}.{}", safe_uid, ts, av_ext));
                if fs::copy(avatar_path, &av_dest).is_ok() {
                    stored_avatar = av_dest.to_string_lossy().to_string();
                }
            }

            if stored_card.is_empty() || !Path::new(&stored_card).exists() {
                let card_dest = img_dir.join(format!("quote_{}_{}.png", safe_tag, ts));
                let av_opt = if !stored_avatar.is_empty() {
                    Some(Path::new(&stored_avatar))
                } else {
                    None
                };
                let nick = if quoted_nickname.is_empty() {
                    "群友"
                } else {
                    quoted_nickname
                };
                if let Ok(saved) = quote_card::render_quote_card(
                    &final_content,
                    nick,
                    av_opt,
                    Some(&card_dest),
                ) {
                    stored_card = saved.to_string_lossy().to_string();
                }
            }
        }

        let entry = TagItem {
            tag: clean_tag.to_string(),
            tag_type: tag_type.to_string(),
            content: final_content,
            created_by: if created_by.is_empty() {
                "主人".to_string()
            } else {
                created_by.to_string()
            },
            created_at: Local::now().format("%Y-%m-%d %H:%M:%S").to_string(),
            chat_name: chat_name.to_string(),
            quoted_user_id: quoted_user_id.to_string(),
            quoted_nickname: quoted_nickname.to_string(),
            avatar_path: stored_avatar,
            card_path: stored_card,
        };

        {
            let mut guard = self.tags.write().expect("tags lock");
            guard.insert(clean_tag.to_string(), entry);
        }
        self.save();
        true
    }

    pub fn get_tag(&self, text: &str) -> Option<TagItem> {
        self.tags
            .read()
            .expect("tags lock")
            .get(text.trim())
            .cloned()
    }

    pub fn ensure_quote_card(&self, tag: &str) -> Option<String> {
        let item = self.get_tag(tag)?;
        if item.tag_type != "text" {
            return None;
        }
        if !item.card_path.is_empty() && Path::new(&item.card_path).exists() {
            return Some(item.card_path);
        }
        if item.quoted_nickname.is_empty()
            && item.quoted_user_id.is_empty()
            && item.avatar_path.is_empty()
        {
            return None;
        }
        let img_dir = runtime_paths::get_tags_img_dir();
        let safe_re = Regex::new(r#"[\\/*?:"<>|]"#).unwrap();
        let safe_tag = safe_re.replace_all(&item.tag, "_");
        let ts = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        let card_dest = img_dir.join(format!("quote_{}_{}.png", safe_tag, ts));
        let av_opt = if !item.avatar_path.is_empty() && Path::new(&item.avatar_path).exists() {
            Some(Path::new(&item.avatar_path))
        } else {
            None
        };
        let nick = if item.quoted_nickname.is_empty() {
            "群友"
        } else {
            &item.quoted_nickname
        };
        if let Ok(saved) =
            quote_card::render_quote_card(&item.content, nick, av_opt, Some(&card_dest))
        {
            let path_str = saved.to_string_lossy().to_string();
            {
                let mut guard = self.tags.write().expect("tags lock");
                if let Some(entry) = guard.get_mut(tag.trim()) {
                    entry.card_path = path_str.clone();
                }
            }
            self.save();
            return Some(path_str);
        }
        None
    }

    pub fn get_all_tags(&self) -> BTreeMap<String, TagItem> {
        self.tags.read().expect("tags lock").clone()
    }

    pub fn delete_tag(&self, tag: &str) -> bool {
        let removed = {
            let mut guard = self.tags.write().expect("tags lock");
            guard.remove(tag.trim()).is_some()
        };
        if removed {
            self.save();
        }
        removed
    }
}
