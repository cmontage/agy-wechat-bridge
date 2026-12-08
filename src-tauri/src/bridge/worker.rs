use crate::bridge::db_locator::DbDirResolution;
use crate::bridge::parsers;
use crate::bridge::sqlcipher::{
    spawn_listener, ChatItem, WeChatDb, WeChatKeyStore, WeChatMessage,
};
use crate::core::config_manager::ConfigManager;
use rand::Rng;
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, RwLock};
use std::time::{SystemTime, UNIX_EPOCH};

#[cfg(target_os = "windows")]
use crate::bridge::windows_backend as os_backend;

#[cfg(target_os = "linux")]
use crate::bridge::linux_backend as os_backend;

fn now_ts() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[derive(Clone)]
pub struct WeChatWorker {
    config_mgr: ConfigManager,
    pub key_store: WeChatKeyStore,
    pub db: Arc<RwLock<Option<WeChatDb>>>,
    pub my_wxid: Arc<RwLock<String>>,
    pub my_nickname: Arc<RwLock<String>>,
    pub is_connected: Arc<AtomicBool>,
    pub is_listening: Arc<AtomicBool>,
    pub last_message_time: Arc<Mutex<f64>>,
    interval_ms: Arc<Mutex<u64>>,
    stop_flag: Arc<RwLock<Option<Arc<AtomicBool>>>>,
    send_lock: Arc<Mutex<()>>,
    name_cache: Arc<RwLock<HashMap<String, String>>>,
    group_names_cache: Arc<RwLock<HashMap<String, HashMap<String, String>>>>,
    pub sent_chunks_cache: Arc<RwLock<HashMap<String, f64>>>,
}

impl WeChatWorker {
    pub fn new(config_mgr: ConfigManager) -> Self {
        Self {
            config_mgr,
            key_store: WeChatKeyStore::load_default(),
            db: Arc::new(RwLock::new(None)),
            my_wxid: Arc::new(RwLock::new(String::new())),
            my_nickname: Arc::new(RwLock::new(String::new())),
            is_connected: Arc::new(AtomicBool::new(false)),
            is_listening: Arc::new(AtomicBool::new(false)),
            last_message_time: Arc::new(Mutex::new(now_ts())),
            interval_ms: Arc::new(Mutex::new(500)),
            stop_flag: Arc::new(RwLock::new(None)),
            send_lock: Arc::new(Mutex::new(())),
            name_cache: Arc::new(RwLock::new(HashMap::new())),
            group_names_cache: Arc::new(RwLock::new(HashMap::new())),
            sent_chunks_cache: Arc::new(RwLock::new(HashMap::new())),
        }
    }

    pub fn resolve_db_dir(&self) -> DbDirResolution {
        let custom = self.config_mgr.get_str("general", "wechat_db_dir", "");
        os_backend::detect_db_dir_detailed(&custom)
    }

    pub fn connect(&self) -> (bool, String) {
        os_backend::keep_system_awake();
        let res = self.resolve_db_dir();
        let Some(db_dir) = res.path else {
            self.is_connected.store(false, Ordering::Relaxed);
            let sample = res
                .checked
                .iter()
                .take(4)
                .cloned()
                .collect::<Vec<_>>()
                .join(", ");
            return (
                false,
                format!(
                    "未找到微信数据目录 (xwechat_files)，请确认微信 4.x 已登录并在「系统诊断」中可手动指定目录（已检查 {} 处，如: {}）",
                    res.checked.len(),
                    sample
                ),
            );
        };
        let db = match WeChatDb::open(db_dir, self.key_store.clone()) {
            Ok(d) => d,
            Err(e) => {
                self.is_connected.store(false, Ordering::Relaxed);
                return (false, e.to_string());
            }
        };

        if !db.has_working_key() {
            let (ok_scan, reason) = os_backend::ensure_keys_for_db(&self.key_store, &db.db_files);
            if !ok_scan {
                *self.db.write().unwrap() = Some(db);
                self.is_connected.store(false, Ordering::Relaxed);
                return (false, reason);
            }
        }

        let nick = db.get_self_nickname();
        let wxid = db.wxid.clone();
        *self.my_wxid.write().unwrap() = wxid.clone();
        *self.my_nickname.write().unwrap() = nick.clone();
        *self.db.write().unwrap() = Some(db);
        self.is_connected.store(true, Ordering::Relaxed);
        (true, format!("成功连接微信 (wxid: {}, 昵称: {})", wxid, if nick.is_empty() { "未获取" } else { &nick }))
    }

    pub fn start_listener<F>(&self, on_message: F) -> bool
    where
        F: Fn(WeChatMessage) + Send + Sync + 'static,
    {
        if !self.is_connected.load(Ordering::Relaxed) {
            let (ok, _) = self.connect();
            if !ok {
                return false;
            }
        }
        let Some(db) = self.db.read().unwrap().clone() else {
            return false;
        };
        self.stop_listener();
        *self.last_message_time.lock().unwrap() = now_ts();
        *self.interval_ms.lock().unwrap() = 500;
        let stop = Arc::new(AtomicBool::new(false));
        *self.stop_flag.write().unwrap() = Some(stop.clone());
        let last_t = self.last_message_time.clone();
        let iv = self.interval_ms.clone();

        let _handle = spawn_listener(db, iv.clone(), stop, move |msg| {
            *last_t.lock().unwrap() = now_ts();
            *iv.lock().unwrap() = 500;
            on_message(msg);
        });
        self.is_listening.store(true, Ordering::Relaxed);
        true
    }

    pub fn stop_listener(&self) {
        if let Some(flag) = self.stop_flag.write().unwrap().take() {
            flag.store(true, Ordering::Relaxed);
        }
        self.is_listening.store(false, Ordering::Relaxed);
        #[cfg(target_os = "linux")]
        os_backend::stop_keep_awake();
    }

    pub fn import_sqlcipher_keys(&self, raw_text: &str) -> (bool, String) {
        if let Some(ref db) = *self.db.read().unwrap() {
            return self.key_store.import_keys(raw_text, Some(&db.db_files));
        }
        if let Some(dir) = self.resolve_db_dir().path {
            if let Ok(probe_db) = WeChatDb::open(dir, self.key_store.clone()) {
                return self.key_store.import_keys(raw_text, Some(&probe_db.db_files));
            }
        }
        self.key_store.import_keys(raw_text, None)
    }

    pub fn extract_sqlcipher_keys(&self) -> (bool, String) {
        let db_opt = self.db.read().unwrap().clone().or_else(|| {
            self.resolve_db_dir()
                .path
                .and_then(|d| WeChatDb::open(d, self.key_store.clone()).ok())
        });
        let Some(db) = db_opt else {
            return (false, "未找到微信数据目录 (xwechat_files)".to_string());
        };
        #[cfg(target_os = "linux")]
        {
            os_backend::extract_keys_via_pkexec(&self.key_store, &db.db_files, &db.db_dir)
        }
        #[cfg(target_os = "windows")]
        {
            os_backend::ensure_keys_for_db(&self.key_store, &db.db_files)
        }
    }

    pub fn get_group_display_names(&self, chatroom_id: &str) -> HashMap<String, String> {
        if chatroom_id.is_empty() {
            return HashMap::new();
        }
        if let Some(cached) = self.group_names_cache.read().unwrap().get(chatroom_id) {
            return cached.clone();
        }
        let mapping = self
            .db
            .read()
            .unwrap()
            .as_ref()
            .and_then(|db| db.get_chatroom_ext_buffer(chatroom_id))
            .map(|b| parsers::parse_chatroom_ext_buffer(&b))
            .unwrap_or_default();
        self.group_names_cache
            .write()
            .unwrap()
            .insert(chatroom_id.to_string(), mapping.clone());
        mapping
    }

    pub fn get_display_name(&self, username: &str, chat_id: Option<&str>) -> String {
        if username.is_empty() {
            return String::new();
        }
        if let Some(cid) = chat_id {
            if cid.ends_with("@chatroom") {
                let gm = self.get_group_display_names(cid);
                if let Some(n) = gm.get(username) {
                    if !n.is_empty() {
                        return n.clone();
                    }
                }
            }
        }
        if let Some(cached) = self.name_cache.read().unwrap().get(username) {
            return cached.clone();
        }
        let resolved = self
            .db
            .read()
            .unwrap()
            .as_ref()
            .map(|db| db.get_nickname(username))
            .unwrap_or_default();
        if !resolved.is_empty() {
            self.name_cache
                .write()
                .unwrap()
                .insert(username.to_string(), resolved.clone());
            resolved
        } else {
            username.to_string()
        }
    }

    pub fn get_quoted_display_name(&self, chat_id: &str, ref_wxid: &str, ref_display: &str) -> String {
        if chat_id.ends_with("@chatroom") && !ref_wxid.is_empty() {
            let gm = self.get_group_display_names(chat_id);
            if let Some(n) = gm.get(ref_wxid) {
                if !n.is_empty() {
                    return n.clone();
                }
            }
        }
        if !ref_display.trim().is_empty() {
            return ref_display.trim().to_string();
        }
        if !ref_wxid.is_empty() {
            let r = self.get_display_name(ref_wxid, Some(chat_id));
            if !r.is_empty() {
                return r;
            }
        }
        "群友".to_string()
    }

    pub fn get_available_groups(&self) -> Vec<ChatItem> {
        self.db
            .read()
            .unwrap()
            .as_ref()
            .map(|db| db.get_available_groups())
            .unwrap_or_default()
    }

    pub fn get_available_contacts(&self) -> Vec<ChatItem> {
        self.db
            .read()
            .unwrap()
            .as_ref()
            .map(|db| db.get_available_contacts())
            .unwrap_or_default()
    }

    pub fn get_all_available_chats(&self) -> Vec<ChatItem> {
        let mut all = self.get_available_groups();
        all.extend(self.get_available_contacts());
        all
    }

    pub fn get_recent_messages(&self, chat_id: &str, limit: usize) -> Vec<WeChatMessage> {
        self.db
            .read()
            .unwrap()
            .as_ref()
            .map(|db| db.get_messages(chat_id, limit))
            .unwrap_or_default()
    }

    pub fn get_group_recent_context(
        &self,
        chat_id: &str,
        limit: usize,
        skip_last: bool,
    ) -> Vec<String> {
        let fetch_n = limit + if skip_last { 2 } else { 0 } + 4;
        let mut msgs = self.get_recent_messages(chat_id, fetch_n);
        if skip_last && msgs.len() > 1 {
            msgs.pop();
        }
        let my_nick = self.my_nickname.read().unwrap().clone();
        let mut lines = Vec::new();
        for m in msgs {
            let raw = &m.raw_content;
            let txt = match m.local_type {
                3 => "[图片]".to_string(),
                47 => "[动画表情]".to_string(),
                34 => "[语音]".to_string(),
                43 => "[视频]".to_string(),
                49 => parsers::parse_quote_message(raw)
                    .map(|q| parsers::clean_message_text(&q.title))
                    .filter(|s| !s.is_empty())
                    .unwrap_or_else(|| "[卡片/链接]".to_string()),
                _ => parsers::clean_message_text(raw),
            };
            if txt.is_empty() {
                continue;
            }
            let (sid_opt, _) = parsers::extract_group_sender_and_content(raw);
            let sname = if m.status == 2 || m.origin_source == 1 {
                if my_nick.is_empty() {
                    "我".to_string()
                } else {
                    my_nick.clone()
                }
            } else if let Some(sid) = sid_opt {
                self.get_display_name(&sid, Some(chat_id))
            } else if !m.sender_username.is_empty() {
                self.get_display_name(&m.sender_username, Some(chat_id))
            } else {
                "群友".to_string()
            };
            lines.push(format!("{}：{}", sname, txt));
        }
        if lines.len() > limit {
            lines.drain(0..lines.len() - limit);
        }
        lines
    }

    pub fn is_wechat_logged_out(&self) -> bool {
        let age = (now_ts() - *self.last_message_time.lock().unwrap()).max(0.0);
        os_backend::is_wechat_logged_out(age, self.is_connected.load(Ordering::Relaxed))
    }

    pub fn send_message(&self, chat_name: &str, text: &str, images: &[String]) -> (bool, String) {
        let _g = self.send_lock.lock().unwrap();
        if self.is_wechat_logged_out() {
            return (false, "微信已退出登录或未启动，请先在微信客户端登录".to_string());
        }
        if !text.trim().is_empty() {
            let jitter: f64 = rand::thread_rng().gen_range(0.30..0.75)
                + (text.chars().count() as f64) * 0.008;
            std::thread::sleep(std::time::Duration::from_secs_f64(jitter.min(1.30)));
        }
        let res = os_backend::send_message(chat_name, text, images);
        if res.0 && !text.trim().is_empty() {
            self.sent_chunks_cache
                .write()
                .unwrap()
                .insert(text.to_string(), now_ts());
        }
        res
    }

    pub fn diagnose_environment(&self) -> Vec<String> {
        let db_res = self.resolve_db_dir();
        let (ok, msg) = self.connect();
        let wxid = self.my_wxid.read().unwrap().clone();
        let nick = self.my_nickname.read().unwrap().clone();
        os_backend::diagnose_environment(ok, &wxid, &nick, &msg, &db_res)
    }
}
