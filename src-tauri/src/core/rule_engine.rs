use crate::core::config_manager::ConfigManager;
use crate::core::session_manager::SessionManager;
use regex::Regex;
use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone)]
pub struct EvalDecision {
    pub should_reply: bool,
    pub reason: String,
    pub is_master: bool,
    pub is_new_session_cmd: bool,
}

fn now_ts() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[derive(Clone)]
pub struct RuleEngine {
    config_mgr: ConfigManager,
    session_mgr: SessionManager,
    state: Arc<Mutex<RuleState>>,
}

struct RuleState {
    last_bot_sent_time_to_filehelper: f64,
    recent_sent_texts: HashMap<String, VecDeque<(String, f64)>>,
    group_last_reply_time: HashMap<String, f64>,
    group_hourly_timestamps: HashMap<String, VecDeque<f64>>,
}

impl RuleEngine {
    pub fn new(config_mgr: ConfigManager, session_mgr: SessionManager) -> Self {
        Self {
            config_mgr,
            session_mgr,
            state: Arc::new(Mutex::new(RuleState {
                last_bot_sent_time_to_filehelper: 0.0,
                recent_sent_texts: HashMap::new(),
                group_last_reply_time: HashMap::new(),
                group_hourly_timestamps: HashMap::new(),
            })),
        }
    }

    pub fn is_master(
        &self,
        sender_id: &str,
        sender_name: &str,
        global_sender_name: &str,
    ) -> bool {
        let masters = self.config_mgr.get_string_list("permissions", "masters");
        if masters.is_empty() {
            return false;
        }
        let s_id = sender_id.trim();
        let s_name = sender_name.trim();
        let g_name = global_sender_name.trim();
        masters.iter().any(|m| {
            let mt = m.trim();
            !mt.is_empty() && (mt == s_id || mt == s_name || (!g_name.is_empty() && mt == g_name))
        })
    }

    pub fn is_blocked(
        &self,
        chat_name: &str,
        sender_name: &str,
        chat_id: &str,
        sender_id: &str,
    ) -> bool {
        let blocklist = self.config_mgr.get_string_list("permissions", "blocklist");
        let lower_blk: Vec<String> = blocklist
            .into_iter()
            .map(|b| b.trim().to_lowercase())
            .filter(|b| !b.is_empty())
            .collect();
        for cand in [chat_name, sender_name, chat_id, sender_id] {
            let c = cand.trim().to_lowercase();
            if !c.is_empty() && lower_blk.iter().any(|b| b == &c) {
                return true;
            }
        }
        false
    }

    pub fn record_bot_send(&self, chat_name: &str, chat_id: &str, sent_text: &str) {
        let now = now_ts();
        let mut st = self.state.lock().unwrap();
        if chat_id == "filehelper" || chat_name == "文件传输助手" {
            st.last_bot_sent_time_to_filehelper = now;
        }
        let clean = sent_text.trim().to_string();
        if !clean.is_empty() {
            let q = st
                .recent_sent_texts
                .entry(chat_id.to_string())
                .or_insert_with(VecDeque::new);
            q.push_back((clean, now));
            while q.len() > 20 {
                q.pop_front();
            }
        }
        if chat_id.ends_with("@chatroom") {
            st.group_last_reply_time.insert(chat_id.to_string(), now);
            let hq = st
                .group_hourly_timestamps
                .entry(chat_id.to_string())
                .or_insert_with(VecDeque::new);
            hq.push_back(now);
            while hq.front().map(|t| now - *t > 3600.0).unwrap_or(false) {
                hq.pop_front();
            }
        }
    }

    pub fn is_loopback_echo(
        &self,
        sender_id: &str,
        chat_id: &str,
        content: &str,
        my_wxid: &str,
        status: i64,
    ) -> bool {
        let now = now_ts();
        let st = self.state.lock().unwrap();
        let clean = content.trim();
        let ttl = self
            .config_mgr
            .get_f64("anti_loop", "text_cache_ttl_seconds", 120.0);

        if let Some(q) = st.recent_sent_texts.get(chat_id) {
            for (sent_txt, ts) in q.iter().rev() {
                if now - *ts <= ttl && sent_txt == clean {
                    return true;
                }
            }
        }

        if chat_id == "filehelper" {
            let silence = self
                .config_mgr
                .get_f64("anti_loop", "filehelper_silence_seconds", 12.0);
            if now - st.last_bot_sent_time_to_filehelper < silence {
                return true;
            }
            if status == 2 {
                return false;
            }
            return false;
        }

        if !my_wxid.is_empty() && sender_id == my_wxid {
            return true;
        }
        false
    }

    pub fn is_group_whitelisted(&self, chat_id: &str, chat_name: &str) -> bool {
        let active_groups = self.config_mgr.get_string_list("group_chat", "active_groups");
        if active_groups.is_empty() {
            return false;
        }
        let cid = chat_id.trim();
        let cname = chat_name.trim();
        active_groups.iter().any(|g| {
            let gt = g.trim();
            !gt.is_empty() && (gt == cid || (!cname.is_empty() && gt == cname))
        })
    }

    pub fn is_group_trigger_match(
        raw_content: &str,
        clean_content: &str,
        candidate_names: &[String],
        is_quoted_me: bool,
        is_patted_me: bool,
    ) -> (bool, String) {
        if is_patted_me {
            return (true, "被拍一拍".to_string());
        }
        if is_quoted_me {
            return (true, "被@/引用".to_string());
        }
        let body = clean_content.trim();
        for name in candidate_names {
            let n = name.trim();
            if n.is_empty() {
                continue;
            }
            if raw_content.contains(&format!("@{}", n)) {
                return (true, format!("被@ ({})", n));
            }
            let is_ascii_word = n.is_ascii() && n.chars().all(|c| c.is_ascii_alphanumeric() || c == '_');
            if is_ascii_word {
                let pat = format!(r"(?i)(?:^|[^a-zA-Z0-9_]){}(?:$|[^a-zA-Z0-9_])", regex::escape(n));
                if let Ok(re) = Regex::new(&pat) {
                    if re.is_match(body) {
                        return (true, format!("命中唤醒词:{}", n));
                    }
                }
            } else if body.contains(n) {
                return (true, format!("命中唤醒词:{}", n));
            }
        }
        (false, String::new())
    }

    #[allow(clippy::too_many_arguments)]
    pub fn evaluate_message(
        &self,
        chat_id: &str,
        chat_name: &str,
        sender_id: &str,
        sender_name: &str,
        global_sender_name: &str,
        raw_content: &str,
        clean_content: &str,
        is_group: bool,
        candidate_names: &[String],
        is_quoted_me: bool,
        is_patted_me: bool,
    ) -> EvalDecision {
        let is_master = self.is_master(sender_id, sender_name, global_sender_name);

        if self.is_blocked(chat_name, sender_name, chat_id, sender_id) {
            return EvalDecision {
                should_reply: false,
                reason: "命中屏蔽名单".to_string(),
                is_master,
                is_new_session_cmd: false,
            };
        }

        let whitelist = self
            .config_mgr
            .get_string_list("permissions", "inbound_whitelist");
        if !is_group && !whitelist.is_empty() && !is_master {
            let allowed = whitelist.iter().any(|w| {
                let wt = w.trim();
                !wt.is_empty()
                    && (wt == chat_id
                        || wt == chat_name
                        || wt == sender_id
                        || wt == sender_name)
            });
            if !allowed {
                return EvalDecision {
                    should_reply: false,
                    reason: "未在私聊入站白名单内".to_string(),
                    is_master,
                    is_new_session_cmd: false,
                };
            }
        }

        let trimmed = clean_content.trim();
        if trimmed == "/new" || trimmed == "/reset" || trimmed == "重置记忆" {
            self.session_mgr.reset_conversation(chat_id);
            return EvalDecision {
                should_reply: false,
                reason: "已重置当前会话上下文".to_string(),
                is_master,
                is_new_session_cmd: true,
            };
        }

        if is_group {
            if !self.is_group_whitelisted(chat_id, chat_name) {
                return EvalDecision {
                    should_reply: false,
                    reason: "该群聊未加入识别白名单".to_string(),
                    is_master,
                    is_new_session_cmd: false,
                };
            }

            let (matched, hit_reason) = Self::is_group_trigger_match(
                raw_content,
                clean_content,
                candidate_names,
                is_quoted_me,
                is_patted_me,
            );
            if !matched {
                return EvalDecision {
                    should_reply: false,
                    reason: "未被@、未被引用且未命中唤醒词".to_string(),
                    is_master,
                    is_new_session_cmd: false,
                };
            }

            let now = now_ts();
            let st = self.state.lock().unwrap();
            let cooldown = self
                .config_mgr
                .get_f64("group_chat", "reply_interval_seconds", 30.0);
            if let Some(last) = st.group_last_reply_time.get(chat_id) {
                if now - *last < cooldown {
                    return EvalDecision {
                        should_reply: false,
                        reason: format!("群聊冷却中 ({:.0}s)", cooldown),
                        is_master,
                        is_new_session_cmd: false,
                    };
                }
            }
            let max_hr = self
                .config_mgr
                .get_i64("group_chat", "max_replies_per_hour", 6)
                .max(1) as usize;
            if let Some(hq) = st.group_hourly_timestamps.get(chat_id) {
                let recent_cnt = hq.iter().filter(|t| now - **t <= 3600.0).count();
                if recent_cnt >= max_hr {
                    return EvalDecision {
                        should_reply: false,
                        reason: format!("达到单群每小时上限 ({})", max_hr),
                        is_master,
                        is_new_session_cmd: false,
                    };
                }
            }

            return EvalDecision {
                should_reply: true,
                reason: hit_reason,
                is_master,
                is_new_session_cmd: false,
            };
        }

        EvalDecision {
            should_reply: true,
            reason: "私聊消息触发".to_string(),
            is_master,
            is_new_session_cmd: false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core::runtime_paths;

    #[test]
    fn test_rule_engine_loopback_and_ascii_word_boundary() {
        let _guard = runtime_paths::TEST_DATA_DIR_LOCK
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let tmp = tempfile::tempdir().unwrap();
        let p = tmp.path().to_string_lossy().to_string();
        runtime_paths::set_data_dir_override(Some(&p));
        let cm = ConfigManager::load_default();
        let sm = SessionManager::load_default();
        let re = RuleEngine::new(cm, sm);
        re.record_bot_send("文件传输助手", "filehelper", "测试回复");
        assert!(re.is_loopback_echo("other", "filehelper", "测试回复", "wxid_me", 1));

        let names = vec!["AGY".to_string(), "小皇".to_string()];
        assert!(!RuleEngine::is_group_trigger_match("pagy", "pagy", &names, false, false).0);
        assert!(RuleEngine::is_group_trigger_match("hello AGY!", "hello AGY!", &names, false, false).0);
        runtime_paths::set_data_dir_override(None);
    }

    #[test]
    fn test_group_whitelist_default_deny_and_private_decoupling() {
        let _guard = runtime_paths::TEST_DATA_DIR_LOCK
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let tmp = tempfile::tempdir().unwrap();
        let p = tmp.path().to_string_lossy().to_string();
        runtime_paths::set_data_dir_override(Some(&p));
        let cm = ConfigManager::load_default();
        let sm = SessionManager::load_default();
        let re = RuleEngine::new(cm.clone(), sm);

        // 1. Default empty active_groups => deny all groups
        assert!(!re.is_group_whitelisted("47306937811@chatroom", "测试群"));
        let deny_empty = re.evaluate_message(
            "47306937811@chatroom",
            "测试群",
            "wxid_other",
            "群友",
            "群友",
            "@AGY hi",
            "@AGY hi",
            true,
            &["AGY".to_string()],
            false,
            false,
        );
        assert!(!deny_empty.should_reply);

        // 2. Private inbound_whitelist only applies to private chats and does not block whitelisted groups
        cm.set_value(
            "permissions",
            "inbound_whitelist",
            serde_json::json!(["wxid_friend_only"]),
            false,
        );
        cm.set_value(
            "group_chat",
            "active_groups",
            serde_json::json!(["47306937811@chatroom", "旧群名"]),
            false,
        );

        assert!(re.is_group_whitelisted("47306937811@chatroom", "改名后的群"));
        assert!(re.is_group_whitelisted("99999@chatroom", "旧群名"));
        assert!(!re.is_group_whitelisted("88888@chatroom", "未选群"));

        let allow_group = re.evaluate_message(
            "47306937811@chatroom",
            "改名后的群",
            "wxid_stranger_in_group",
            "路人甲",
            "路人甲",
            "@AGY 看看",
            "@AGY 看看",
            true,
            &["AGY".to_string()],
            false,
            false,
        );
        assert!(allow_group.should_reply);

        let deny_private = re.evaluate_message(
            "wxid_not_whitelisted",
            "陌生人",
            "wxid_not_whitelisted",
            "陌生人",
            "陌生人",
            "你好",
            "你好",
            false,
            &["AGY".to_string()],
            false,
            false,
        );
        assert!(!deny_private.should_reply);

        let allow_private = re.evaluate_message(
            "wxid_friend_only",
            "好友",
            "wxid_friend_only",
            "好友",
            "好友",
            "你好",
            "你好",
            false,
            &["AGY".to_string()],
            false,
            false,
        );
        assert!(allow_private.should_reply);

        runtime_paths::set_data_dir_override(None);
    }
}
