use crate::core::config_manager::ConfigManager;
use crate::core::runtime_paths;
use chrono::{Local, TimeZone};
use regex::Regex;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;

#[derive(Clone)]
pub struct Diary {
    config_mgr: ConfigManager,
}

impl Diary {
    pub fn new(config_mgr: ConfigManager) -> Self {
        Self { config_mgr }
    }

    pub fn get_diary_dir(&self) -> PathBuf {
        let custom = self.config_mgr.get_str("group_chat", "diary_dir", "");
        let trimmed = custom.trim();
        if !trimmed.is_empty() {
            let expanded = runtime_paths::expand_user_path(trimmed);
            if fs::create_dir_all(&expanded).is_ok() {
                return expanded;
            }
        }
        runtime_paths::get_diary_dir()
    }

    pub fn append_entry(
        &self,
        chat_name: &str,
        sender_name: &str,
        content: &str,
        timestamp: Option<f64>,
    ) {
        if !self.config_mgr.get_bool("group_chat", "diary_enabled", true) {
            return;
        }
        let dt = match timestamp {
            Some(ts) if ts > 0.0 => Local
                .timestamp_opt(ts as i64, 0)
                .single()
                .unwrap_or_else(Local::now),
            _ => Local::now(),
        };
        let day_str = dt.format("%Y-%m-%d").to_string();
        let time_str = dt.format("%H:%M").to_string();

        let day_dir = self.get_diary_dir().join(&day_str);
        if fs::create_dir_all(&day_dir).is_err() {
            return;
        }

        let re = Regex::new(r#"[\\/:*?"<>|\s]+"#).unwrap();
        let cleaned = re.replace_all(chat_name, "_");
        let trimmed = cleaned.trim_matches('_');
        let mut safe_name: String = trimmed.chars().take(60).collect();
        if safe_name.is_empty() {
            safe_name = "群聊".to_string();
        }
        let file_path = day_dir.join(format!("{}.md", safe_name));
        let is_new = !file_path.exists();

        if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&file_path) {
            if is_new {
                let _ = writeln!(f, "# {} · {}\n", chat_name, day_str);
            }
            let _ = writeln!(f, "- {} {}：{}", time_str, sender_name, content);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_diary_writes_to_data_diary_dir() {
        let _guard = runtime_paths::TEST_DATA_DIR_LOCK
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let tmp = tempfile::tempdir().unwrap();
        let p = tmp.path().to_string_lossy().to_string();
        runtime_paths::set_data_dir_override(Some(&p));
        let cm = ConfigManager::load_default();
        let diary = Diary::new(cm);
        diary.append_entry("测试群", "小皇", "Rust 日记路径测试", Some(1700000000.0));
        let expected_dir = tmp.path().join("data").join("diary");
        assert!(expected_dir.exists());
        let mut found_md = false;
        for entry in walkdir::WalkDir::new(&expected_dir).into_iter().flatten() {
            if entry.path().extension().and_then(|e| e.to_str()) == Some("md") {
                let txt = fs::read_to_string(entry.path()).unwrap();
                assert!(txt.contains("Rust 日记路径测试"));
                found_md = true;
            }
        }
        assert!(found_md);
        runtime_paths::set_data_dir_override(None);
    }
}
