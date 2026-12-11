use crate::bridge::db_locator::DbDirResolution;
use crate::bridge::media_resolver;
use crate::bridge::parsers;
use crate::bridge::sqlcipher::{
    spawn_listener, ChatItem, WeChatDb, WeChatKeyStore, WeChatMessage,
};
use crate::core::config_manager::ConfigManager;
use chrono::{Local, Timelike};
use rand::Rng;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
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
        let acc_dir = db.account_dir.clone();
        *self.my_wxid.write().unwrap() = wxid.clone();
        *self.my_nickname.write().unwrap() = nick.clone();
        *self.db.write().unwrap() = Some(db);
        self.is_connected.store(true, Ordering::Relaxed);
        let _ = self.ensure_v2_image_keys(Some(&acc_dir));
        (true, format!("成功连接微信 (wxid: {}, 昵称: {})", wxid, if nick.is_empty() { "未获取" } else { &nick }))
    }

    pub fn ensure_v2_image_keys(
        &self,
        account_dir: Option<&Path>,
    ) -> (Option<[u8; 16]>, Option<u8>) {
        let (mut aes_str_opt, mut xor_opt) = self.key_store.get_image_keys();
        if aes_str_opt.is_none() {
            if let Some(found_aes) = os_backend::extract_v2_image_aes_key() {
                self.key_store.set_image_keys(Some(&found_aes), None);
                aes_str_opt = Some(found_aes);
            }
        }
        let aes_bytes = aes_str_opt
            .as_deref()
            .and_then(media_resolver::parse_v2_aes_key_bytes);
        if let (Some(ref k), None, Some(acc)) = (&aes_bytes, xor_opt, account_dir) {
            if let Some(found_xor) = media_resolver::detect_account_xor_key(acc, k) {
                self.key_store.set_image_keys(None, Some(found_xor));
                xor_opt = Some(found_xor);
            }
        }
        (aes_bytes, xor_opt)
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

    pub fn extract_sqlcipher_keys(&self, allow_restart_wechat: bool) -> (bool, bool, String) {
        let db_opt = self.db.read().unwrap().clone().or_else(|| {
            self.resolve_db_dir()
                .path
                .and_then(|d| WeChatDb::open(d, self.key_store.clone()).ok())
        });
        let Some(db) = db_opt else {
            return (false, false, "未找到微信数据目录 (xwechat_files)".to_string());
        };
        #[cfg(target_os = "linux")]
        {
            let res = os_backend::extract_keys_smart(
                &self.key_store,
                &db.db_files,
                &db.db_dir,
                allow_restart_wechat,
            );
            (res.ok, res.needs_restart, res.message)
        }
        #[cfg(target_os = "windows")]
        {
            let _ = allow_restart_wechat;
            let (ok, msg) = os_backend::ensure_keys_for_db(&self.key_store, &db.db_files);
            (ok, false, msg)
        }
    }

    pub fn resolve_message_image(
        &self,
        chat_id: &str,
        local_id: Option<i64>,
        svrid: &str,
        create_time: f64,
        raw_xml: &str,
        packed_info: &[u8],
        is_emoji: bool,
    ) -> Option<PathBuf> {
        if chat_id.is_empty() && raw_xml.is_empty() && packed_info.is_empty() {
            return None;
        }
        let db_opt = self.db.read().unwrap().clone();
        let mut resolved_lid = local_id.filter(|&v| v > 0);
        let mut resolved_ct = create_time;
        let mut resolved_xml = raw_xml.to_string();
        let mut resolved_packed = packed_info.to_vec();
        let mut resolved_emoji = is_emoji || resolved_xml.contains("<emoji");

        if let Some(ref db) = db_opt {
            if (resolved_lid.is_none() || resolved_xml.is_empty() || resolved_packed.is_empty())
                && (!svrid.trim().is_empty() || resolved_ct > 0.0)
            {
                if let Some(looked) = db.lookup_message_by_svrid(chat_id, svrid, resolved_ct) {
                    if resolved_lid.is_none() && looked.local_id > 0 {
                        resolved_lid = Some(looked.local_id);
                    }
                    if resolved_ct <= 0.0 && looked.create_time > 0.0 {
                        resolved_ct = looked.create_time;
                    }
                    if !looked.raw_content.is_empty()
                        && (resolved_xml.is_empty()
                            || (!resolved_xml.contains("<img") && looked.raw_content.contains("<img")))
                    {
                        resolved_xml = looked.raw_content;
                    }
                    if resolved_packed.is_empty() && !looked.packed_info_data.is_empty() {
                        resolved_packed = looked.packed_info_data;
                    }
                    if looked.local_type == 47 || resolved_xml.contains("<emoji") {
                        resolved_emoji = true;
                    }
                }
            }
        }

        let acc_dir = db_opt.as_ref().map(|d| d.account_dir.as_path());
        let (v2_aes, v2_xor) = self.ensure_v2_image_keys(acc_dir);
        media_resolver::resolve_image_for_message(
            acc_dir,
            chat_id,
            resolved_lid,
            resolved_ct,
            &resolved_xml,
            &resolved_packed,
            resolved_emoji,
            v2_aes.as_ref(),
            v2_xor,
        )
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

    fn ensure_db_opened_cached(&self) {
        if self.db.read().unwrap().is_some() {
            return;
        }
        let Some(db_dir) = self.resolve_db_dir().path else {
            return;
        };
        let Ok(db) = WeChatDb::open(db_dir, self.key_store.clone()) else {
            return;
        };
        if !db.has_working_key() {
            return;
        }
        let nick = db.get_self_nickname();
        let wxid = db.wxid.clone();
        *self.my_wxid.write().unwrap() = wxid;
        *self.my_nickname.write().unwrap() = nick;
        *self.db.write().unwrap() = Some(db);
    }

    pub fn get_available_groups(&self) -> Vec<ChatItem> {
        self.ensure_db_opened_cached();
        self.db
            .read()
            .unwrap()
            .as_ref()
            .map(|db| db.get_available_groups())
            .unwrap_or_default()
    }

    pub fn get_available_contacts(&self) -> Vec<ChatItem> {
        self.ensure_db_opened_cached();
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

    pub fn get_recent_context_with_media(
        &self,
        chat_id: &str,
        limit: usize,
        skip_last: bool,
    ) -> (Vec<String>, Vec<WeChatMessage>) {
        let fetch_n = limit + if skip_last { 2 } else { 0 } + 4;
        let mut msgs = self.get_recent_messages(chat_id, fetch_n);
        if skip_last && msgs.len() > 1 {
            msgs.pop();
        }
        let my_nick = self.my_nickname.read().unwrap().clone();
        let my_wxid = self.my_wxid.read().unwrap().clone();
        let mut lines = Vec::new();
        let mut media_msgs = Vec::new();

        for m in msgs {
            let (sid_opt, body) = if chat_id.ends_with("@chatroom") {
                parsers::extract_group_sender_and_content(&m.raw_content)
            } else {
                (None, m.raw_content.clone())
            };
            let is_img = media_resolver::is_image_message(m.local_type, &body);
            let is_emoji = media_resolver::is_emoji_message(m.local_type, &body);
            let txt = if let Some(summary) = media_resolver::summarize_media_message(m.local_type, &body) {
                summary
            } else if m.local_type == 49 {
                if let Some(q) = parsers::parse_quote_message(&body) {
                    parsers::clean_message_text(&q.title)
                } else if let Some(cr) = parsers::parse_chat_record(&body) {
                    format!("[聊天记录: {}]", cr.title)
                } else {
                    media_resolver::summarize_media_message(m.local_type, &body)
                        .unwrap_or_else(|| "[卡片/链接]".to_string())
                }
            } else {
                parsers::clean_message_text(&body)
            };
            if txt.is_empty() {
                continue;
            }
            let is_self = m.status == 2
                || m.origin_source == 1
                || (!my_wxid.is_empty() && m.sender_username == my_wxid);
            let sname = if is_self {
                if my_nick.is_empty() {
                    "我".to_string()
                } else {
                    my_nick.clone()
                }
            } else if let Some(ref sid) = sid_opt {
                self.get_display_name(sid, Some(chat_id))
            } else if !m.sender_username.is_empty() {
                self.get_display_name(&m.sender_username, Some(chat_id))
            } else if chat_id.ends_with("@chatroom") {
                "群友".to_string()
            } else {
                self.get_display_name(chat_id, None)
            };
            lines.push(format!("{}：{}", sname, txt));
            if (is_img || is_emoji) && !is_self {
                media_msgs.push(m);
            }
        }
        if lines.len() > limit {
            lines.drain(0..lines.len() - limit);
        }
        (lines, media_msgs)
    }

    pub fn is_wechat_logged_out(&self) -> bool {
        let age = (now_ts() - *self.last_message_time.lock().unwrap()).max(0.0);
        os_backend::is_wechat_logged_out(age, self.is_connected.load(Ordering::Relaxed))
    }

    pub fn detect_wechat_proxy_env(&self) -> Vec<(u32, Vec<String>)> {
        os_backend::detect_wechat_proxy_env()
    }

    pub fn restart_wechat_clean(&self) -> (bool, String) {
        self.stop_listener();
        self.is_connected.store(false, Ordering::Relaxed);
        os_backend::restart_wechat_clean_no_proxy()
    }

    pub fn update_listener_interval(&self, logged_out: bool) -> u64 {
        let idle = (now_ts() - *self.last_message_time.lock().unwrap()).max(0.0);
        let cur_hour = Local::now().hour();
        let target_ms: u64 = if logged_out {
            5000
        } else if idle >= 600.0 || ((1..7).contains(&cur_hour) && idle >= 120.0) {
            3000
        } else if idle >= 120.0 {
            1200
        } else {
            500
        };
        *self.interval_ms.lock().unwrap() = target_ms;
        target_ms
    }

    pub fn probe_direct_wan_ip(&self) -> Option<String> {
        let client = reqwest::blocking::Client::builder()
            .no_proxy()
            .timeout(std::time::Duration::from_secs(4))
            .user_agent("agy-wechat-bridge/2.1")
            .build()
            .ok()?;
        for url in [
            "https://4.ipw.cn",
            "https://api.ipify.org",
            "https://ifconfig.me/ip",
        ] {
            if let Ok(resp) = client.get(url).send() {
                if resp.status().is_success() {
                    if let Ok(txt) = resp.text() {
                        let ip_str = txt.trim();
                        if ip_str.parse::<std::net::IpAddr>().is_ok() {
                            return Some(ip_str.to_string());
                        }
                    }
                }
            }
        }
        None
    }

    pub fn collect_logout_forensics(&self, prev_wan_ip: &str) -> (String, Option<String>) {
        let wan_opt = self.probe_direct_wan_ip();
        let wan_desc = match (&wan_opt, prev_wan_ip.is_empty()) {
            (Some(ip), false) if ip != prev_wan_ip => {
                format!("{} (CHANGED from {})", ip, prev_wan_ip)
            }
            (Some(ip), _) => ip.clone(),
            (None, _) => "unreachable".to_string(),
        };
        let rt_state = os_backend::summarize_wechat_runtime_state();
        let summary = format!("直连公网IP={}, {}", wan_desc, rt_state);
        (summary, wan_opt)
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
        let mut lines = os_backend::diagnose_environment(ok, &wxid, &nick, &msg, &db_res);
        let acc_dir = self.db.read().unwrap().as_ref().map(|d| d.account_dir.clone());
        let (v2_aes, v2_xor) = self.ensure_v2_image_keys(acc_dir.as_deref());
        let (aes_raw_opt, _) = self.key_store.get_image_keys();
        if let Some(aes_key) = v2_aes {
            let masked = aes_raw_opt
                .as_deref()
                .filter(|s| s.len() >= 8)
                .map(|s| format!("{}***", &s[..8]))
                .unwrap_or_else(|| "已就绪".to_string());
            let xor_desc = v2_xor
                .map(|x| format!("0x{:02X}", x))
                .unwrap_or_else(|| "待探测".to_string());
            lines.push(format!("✔ V2 图片密钥: AES={} | XOR={}", masked, xor_desc));
            if let Some(acc) = acc_dir.as_deref() {
                match media_resolver::verify_v2_image_keys_on_account(acc, &aes_key, v2_xor) {
                    Ok((sample, ext, w, h)) => {
                        let fname = sample
                            .file_name()
                            .and_then(|s| s.to_str())
                            .unwrap_or("sample.dat");
                        lines.push(format!(
                            "✔ V2 图片实时解码验真: 通过 ({} -> {} {}x{})",
                            fname, ext, w, h
                        ));
                    }
                    Err(e) => {
                        lines.push(format!("⚠ V2 图片实时解码验真: {}", e));
                    }
                }
            }
        } else if ok {
            lines.push("✘ V2 图片 AES 密钥: 尚未提取（请确认微信运行且同用户权限可读 /proc/<pid>/mem）".to_string());
        }
        lines
    }
}
