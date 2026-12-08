use crate::core::config_manager::ConfigManager;
use crate::core::runtime_paths;
use once_cell::sync::Lazy;
use rand::seq::SliceRandom;
use rand::Rng;
use regex::Regex;
use std::collections::BTreeSet;
use std::fs;
use std::path::PathBuf;
use std::sync::{Arc, RwLock};
use std::time::UNIX_EPOCH;
use walkdir::WalkDir;

static TRAILING_IDX_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"([\s_\-]*\d+|[\s_\-]*[\(（]\d+[\)）])$").unwrap());
static MEME_TAG_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"\[表情[:：]\s*([^\]]+)\]").unwrap());

#[derive(Debug, Clone)]
pub struct MemeItem {
    pub filename: String,
    pub name: String,
    pub path: String,
}

#[derive(Clone)]
pub struct MemeManager {
    config_mgr: ConfigManager,
    state: Arc<RwLock<MemeState>>,
}

struct MemeState {
    memes: Vec<MemeItem>,
    last_dir_mtime: u128,
    available_emotions: Vec<String>,
}

impl MemeManager {
    pub fn new(config_mgr: ConfigManager) -> Self {
        let mgr = Self {
            config_mgr,
            state: Arc::new(RwLock::new(MemeState {
                memes: Vec::new(),
                last_dir_mtime: 0,
                available_emotions: Vec::new(),
            })),
        };
        mgr.reload();
        mgr
    }

    pub fn get_meme_dir(&self) -> PathBuf {
        let custom = self.config_mgr.get_str("memes", "meme_dir", "");
        let trimmed = custom.trim();
        if !trimmed.is_empty() {
            let p = runtime_paths::expand_user_path(trimmed);
            if p.exists() {
                return p;
            }
        }
        runtime_paths::get_memes_dir()
    }

    fn check_auto_reload(&self) {
        let folder = self.get_meme_dir();
        if let Ok(meta) = fs::metadata(&folder) {
            if let Ok(mod_t) = meta.modified() {
                let ns = mod_t
                    .duration_since(UNIX_EPOCH)
                    .map(|d| d.as_nanos())
                    .unwrap_or(0);
                let prev = self.state.read().unwrap().last_dir_mtime;
                if ns > prev {
                    self.reload();
                }
            }
        }
    }

    pub fn reload(&self) {
        let folder = self.get_meme_dir();
        let mut memes = Vec::new();
        let mut emotions = BTreeSet::new();
        let mut mtime = 0u128;

        if folder.is_dir() {
            if let Ok(meta) = fs::metadata(&folder) {
                if let Ok(mod_t) = meta.modified() {
                    mtime = mod_t
                        .duration_since(UNIX_EPOCH)
                        .map(|d| d.as_nanos())
                        .unwrap_or(0);
                }
            }
            for entry in WalkDir::new(&folder).into_iter().flatten() {
                if !entry.file_type().is_file() {
                    continue;
                }
                let p = entry.path();
                let ext = p
                    .extension()
                    .and_then(|e| e.to_str())
                    .unwrap_or("")
                    .to_lowercase();
                if matches!(ext.as_str(), "png" | "jpg" | "jpeg" | "gif" | "webp") {
                    let fname = p
                        .file_name()
                        .and_then(|s| s.to_str())
                        .unwrap_or("")
                        .to_string();
                    let stem = p
                        .file_stem()
                        .and_then(|s| s.to_str())
                        .unwrap_or("")
                        .trim()
                        .to_string();
                    memes.push(MemeItem {
                        filename: fname,
                        name: stem.to_lowercase(),
                        path: p.to_string_lossy().to_string(),
                    });
                    let base = TRAILING_IDX_RE.replace(&stem, "").trim().to_string();
                    if !base.is_empty() {
                        emotions.insert(base);
                    }
                }
            }
        }

        let mut st = self.state.write().unwrap();
        st.memes = memes;
        st.last_dir_mtime = mtime;
        st.available_emotions = emotions.into_iter().collect();
    }

    pub fn get_send_probability(&self) -> i64 {
        self.config_mgr
            .get_i64("memes", "send_probability", 35)
            .clamp(0, 100)
    }

    pub fn get_available_emotions(&self) -> Vec<String> {
        self.check_auto_reload();
        self.state.read().unwrap().available_emotions.clone()
    }

    pub fn get_emotion_prompt_text(&self) -> String {
        if !self.config_mgr.get_bool("memes", "enabled", true)
            || self.get_send_probability() <= 0
        {
            return String::new();
        }
        let emotions = self.get_available_emotions();
        if emotions.is_empty() {
            return String::new();
        }
        format!(
            "【当前可用表情包情绪库】: {}\n（表情使用规范：仅在情绪到位时偶尔使用，不要每条回复都带；句末输出上述已收录情绪的 [表情: 描述]，单次最多1个；若表达其他情绪严禁凭空捏造库外不存在的标签。）",
            emotions.join("、")
        )
    }

    pub fn match_meme(&self, description: &str) -> Option<String> {
        self.check_auto_reload();
        let st = self.state.read().unwrap();
        let desc = description.trim().to_lowercase();
        if desc.is_empty() || st.memes.is_empty() {
            return None;
        }
        let base_raw = TRAILING_IDX_RE.replace(&desc, "").trim().to_string();
        let base_desc = if base_raw.is_empty() {
            desc.clone()
        } else {
            base_raw
        };

        let pat = format!(
            r"(?i)^{}(?:[\s_\-]*\d+|[\s_\-]*[\(（]\d+[\)）])?$",
            regex::escape(&base_desc)
        );
        let mut rng = rand::thread_rng();

        if let Ok(re) = Regex::new(&pat) {
            let tier1: Vec<&str> = st
                .memes
                .iter()
                .filter(|m| re.is_match(&m.name))
                .map(|m| m.path.as_str())
                .collect();
            if let Some(pick) = tier1.choose(&mut rng) {
                return Some((*pick).to_string());
            }
        }

        let tier2: Vec<&str> = st
            .memes
            .iter()
            .filter(|m| m.name.starts_with(&desc) || m.name.starts_with(&base_desc))
            .map(|m| m.path.as_str())
            .collect();
        if let Some(pick) = tier2.choose(&mut rng) {
            return Some((*pick).to_string());
        }

        let tier3: Vec<&str> = st
            .memes
            .iter()
            .filter(|m| m.name.contains(&desc) || desc.contains(&m.name))
            .map(|m| m.path.as_str())
            .collect();
        if let Some(pick) = tier3.choose(&mut rng) {
            return Some((*pick).to_string());
        }

        let token_re = Regex::new(r"[\s,，。.!！?？]+").unwrap();
        let tokens: Vec<&str> = token_re
            .split(&desc)
            .filter(|t| t.chars().count() >= 2)
            .collect();
        if !tokens.is_empty() {
            let tier4: Vec<&str> = st
                .memes
                .iter()
                .filter(|m| tokens.iter().any(|t| m.name.contains(t)))
                .map(|m| m.path.as_str())
                .collect();
            if let Some(pick) = tier4.choose(&mut rng) {
                return Some((*pick).to_string());
            }
        }
        None
    }

    pub fn process_reply_text(&self, text: &str) -> (String, Vec<String>) {
        let mut images = Vec::new();
        let cleaned = MEME_TAG_RE.replace_all(text, |caps: &regex::Captures| {
            let desc = caps.get(1).map(|m| m.as_str()).unwrap_or("").trim();
            if let Some(path) = self.match_meme(desc) {
                images.push(path);
            }
            ""
        });
        let ws = Regex::new(r"[ \t]+").unwrap();
        let cleaned_text = ws.replace_all(cleaned.trim(), " ").trim().to_string();

        if !self.config_mgr.get_bool("memes", "enabled", true) {
            return (cleaned_text, vec![]);
        }
        let prob = self.get_send_probability();
        if prob <= 0 || images.is_empty() {
            return (cleaned_text, vec![]);
        }
        if prob < 100 && !cleaned_text.is_empty() {
            let roll: f64 = rand::thread_rng().gen_range(0.0..100.0);
            if roll >= prob as f64 {
                return (cleaned_text, vec![]);
            }
        }
        (cleaned_text, images)
    }
}
