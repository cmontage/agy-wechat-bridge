use crate::core::runtime_paths;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::sync::{Arc, RwLock};
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SessionEntry {
    pub chat_id: String,
    pub chat_name: String,
    #[serde(default = "default_chat_type")]
    pub chat_type: String,
    #[serde(default)]
    pub conversation_id: String,
    #[serde(default)]
    pub created_at: f64,
    #[serde(default)]
    pub last_active_at: f64,
    #[serde(default)]
    pub message_count: u64,
    #[serde(default)]
    pub conv_turns: u64,
}

fn default_chat_type() -> String {
    "private".to_string()
}

fn now_ts() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[derive(Clone)]
pub struct SessionManager {
    sessions: Arc<RwLock<BTreeMap<String, SessionEntry>>>,
}

impl SessionManager {
    pub fn load_default() -> Self {
        let mgr = Self {
            sessions: Arc::new(RwLock::new(BTreeMap::new())),
        };
        mgr.reload();
        mgr
    }

    pub fn reload(&self) {
        let path = runtime_paths::get_sessions_path();
        let data: BTreeMap<String, SessionEntry> = if path.exists() {
            fs::read_to_string(&path)
                .ok()
                .and_then(|s| serde_json::from_str(&s).ok())
                .unwrap_or_default()
        } else {
            BTreeMap::new()
        };
        *self.sessions.write().expect("sessions lock") = data;
    }

    pub fn save(&self) {
        let path = runtime_paths::get_sessions_path();
        if let Some(parent) = path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let guard = self.sessions.read().expect("sessions lock");
        if let Ok(pretty) = serde_json::to_string_pretty(&*guard) {
            let _ = fs::write(&path, pretty);
        }
    }

    pub fn get_session(&self, chat_id: &str) -> Option<SessionEntry> {
        self.sessions.read().expect("sessions lock").get(chat_id).cloned()
    }

    pub fn get_conversation_id(&self, chat_id: &str) -> Option<String> {
        self.sessions
            .read()
            .expect("sessions lock")
            .get(chat_id)
            .map(|s| s.conversation_id.clone())
            .filter(|id| !id.trim().is_empty())
    }

    pub fn record_activity(
        &self,
        chat_id: &str,
        chat_name: &str,
        chat_type: &str,
        conversation_id: Option<&str>,
    ) -> SessionEntry {
        let now = now_ts();
        let entry = {
            let mut guard = self.sessions.write().expect("sessions lock");
            let e = guard
                .entry(chat_id.to_string())
                .or_insert_with(|| SessionEntry {
                    chat_id: chat_id.to_string(),
                    chat_name: chat_name.to_string(),
                    chat_type: chat_type.to_string(),
                    conversation_id: conversation_id.unwrap_or("").to_string(),
                    created_at: now,
                    last_active_at: now,
                    message_count: 0,
                    conv_turns: 0,
                });
            e.chat_name = chat_name.to_string();
            e.chat_type = chat_type.to_string();
            e.last_active_at = now;
            e.message_count += 1;
            if let Some(cid) = conversation_id {
                if !cid.trim().is_empty() {
                    e.conversation_id = cid.to_string();
                }
            }
            e.clone()
        };
        self.save();
        entry
    }

    pub fn increment_conv_turns(&self, chat_id: &str) -> u64 {
        let turns = {
            let mut guard = self.sessions.write().expect("sessions lock");
            if let Some(e) = guard.get_mut(chat_id) {
                e.conv_turns += 1;
                e.conv_turns
            } else {
                0
            }
        };
        if turns > 0 {
            self.save();
        }
        turns
    }

    pub fn set_conversation_id(&self, chat_id: &str, conversation_id: &str) {
        {
            let mut guard = self.sessions.write().expect("sessions lock");
            if let Some(e) = guard.get_mut(chat_id) {
                e.conversation_id = conversation_id.trim().to_string();
                e.conv_turns = 0;
            } else {
                let now = now_ts();
                guard.insert(
                    chat_id.to_string(),
                    SessionEntry {
                        chat_id: chat_id.to_string(),
                        chat_name: chat_id.to_string(),
                        chat_type: if chat_id.ends_with("@chatroom") {
                            "group".to_string()
                        } else {
                            "private".to_string()
                        },
                        conversation_id: conversation_id.trim().to_string(),
                        created_at: now,
                        last_active_at: now,
                        message_count: 0,
                        conv_turns: 0,
                    },
                );
            }
        }
        self.save();
    }

    pub fn reset_conversation(&self, chat_id: &str) -> Option<String> {
        let old = {
            let mut guard = self.sessions.write().expect("sessions lock");
            if let Some(e) = guard.get_mut(chat_id) {
                let prev = if e.conversation_id.is_empty() {
                    None
                } else {
                    Some(e.conversation_id.clone())
                };
                e.conversation_id.clear();
                e.conv_turns = 0;
                prev
            } else {
                None
            }
        };
        self.save();
        old
    }

    pub fn delete_session(&self, chat_id: &str) {
        {
            let mut guard = self.sessions.write().expect("sessions lock");
            guard.remove(chat_id);
        }
        self.save();
    }

    pub fn get_all_sessions(&self) -> Vec<SessionEntry> {
        let mut list: Vec<SessionEntry> = self
            .sessions
            .read()
            .expect("sessions lock")
            .values()
            .cloned()
            .collect();
        list.sort_by(|a, b| {
            b.last_active_at
                .partial_cmp(&a.last_active_at)
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        list
    }
}
