use crate::bridge::media_resolver::{self, VisionImageRef};
use crate::bridge::meme_manager::MemeManager;
use crate::bridge::parsers;
use crate::bridge::sqlcipher::WeChatMessage;
use crate::bridge::worker::WeChatWorker;
use crate::core::agy_driver::AgyDriver;
use crate::core::cognitive_engine::CognitiveEngine;
use crate::core::config_manager::{default_repeat_roasts, ConfigManager};
use crate::core::diary::Diary;
use crate::core::prompt_assembler::PromptAssembler;
use crate::core::rule_engine::RuleEngine;
use crate::core::runtime_paths;
use crate::core::session_manager::SessionManager;
use crate::core::tag_manager::TagManager;
use chrono::{Local, Timelike};
use rand::seq::SliceRandom;
use rand::Rng;
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet, VecDeque};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Sender};
use std::sync::{Arc, Mutex, RwLock};
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

fn now_ts() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BridgeStats {
    pub received_count: u64,
    pub processed_count: u64,
    pub replied_count: u64,
    pub ignored_count: u64,
    pub start_time: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BridgeStatus {
    pub is_running: bool,
    pub wechat_connected: bool,
    pub wechat_listening: bool,
    pub my_wxid: String,
    pub my_nickname: String,
    pub dry_run: bool,
    pub stats: BridgeStats,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MessageLogItem {
    pub time: String,
    pub direction: String,
    pub chat: String,
    pub sender: String,
    pub content: String,
    pub dry_run: bool,
}

#[derive(Clone)]
pub struct BridgeCoordinator {
    pub config_mgr: ConfigManager,
    pub session_mgr: SessionManager,
    pub cognitive: CognitiveEngine,
    pub rule_engine: RuleEngine,
    pub meme_mgr: MemeManager,
    pub prompt_assembler: PromptAssembler,
    pub diary: Diary,
    pub agy_driver: AgyDriver,
    pub wechat_worker: WeChatWorker,
    pub tag_mgr: TagManager,

    pub is_running: Arc<AtomicBool>,
    pub logged_out_confirmed: Arc<AtomicBool>,
    pub stats: Arc<Mutex<BridgeStats>>,
    pub logs_buffer: Arc<Mutex<VecDeque<String>>>,
    pub messages_buffer: Arc<Mutex<VecDeque<MessageLogItem>>>,
    msg_tx: Arc<Mutex<Option<Sender<WeChatMessage>>>>,
    repeat_tracker: Arc<Mutex<HashMap<String, RepeatState>>>,
    recent_user_images: Arc<Mutex<HashMap<(String, String), RecentMediaEntry>>>,
    group_chat_activity: Arc<Mutex<HashMap<String, GroupActivity>>>,
    proactive_jitter: Arc<Mutex<HashMap<String, f64>>>,
    log_emitter: Arc<RwLock<Option<Arc<dyn Fn(String) + Send + Sync>>>>,
    status_emitter: Arc<RwLock<Option<Arc<dyn Fn(BridgeStatus) + Send + Sync>>>>,
    msg_emitter: Arc<RwLock<Option<Arc<dyn Fn(MessageLogItem) + Send + Sync>>>>,
}

#[derive(Default)]
struct RepeatState {
    last_text: String,
    count: usize,
    last_ts: f64,
    last_busted_text: String,
    last_busted_ts: f64,
}

#[derive(Clone)]
struct RecentMediaEntry {
    local_id: i64,
    svrid: String,
    create_time: f64,
    raw_content: String,
    packed_info_data: Vec<u8>,
    is_emoji: bool,
    recorded_ts: f64,
}

#[derive(Clone)]
struct GroupActivity {
    chat_name: String,
    last_msg_time: f64,
    last_reply_time: f64,
    unread_count: usize,
    last_is_self: bool,
}

impl BridgeCoordinator {
    pub fn new() -> Self {
        let config_mgr = ConfigManager::load_default();
        let session_mgr = SessionManager::load_default();
        let cognitive = CognitiveEngine::load_default();
        let rule_engine = RuleEngine::new(config_mgr.clone(), session_mgr.clone());
        let meme_mgr = MemeManager::new(config_mgr.clone());
        let prompt_assembler =
            PromptAssembler::new(config_mgr.clone(), cognitive.clone(), meme_mgr.clone());
        let diary = Diary::new(config_mgr.clone());
        let cli_path = config_mgr.get_str("agy", "cli_path", "agy");
        let timeout = config_mgr.get_i64("agy", "timeout_seconds", 60).max(10) as u64;
        let agy_driver = AgyDriver::new(&cli_path, timeout);
        let wechat_worker = WeChatWorker::new(config_mgr.clone());
        let tag_mgr = TagManager::load_default();

        Self {
            config_mgr,
            session_mgr,
            cognitive,
            rule_engine,
            meme_mgr,
            prompt_assembler,
            diary,
            agy_driver,
            wechat_worker,
            tag_mgr,
            is_running: Arc::new(AtomicBool::new(false)),
            logged_out_confirmed: Arc::new(AtomicBool::new(false)),
            stats: Arc::new(Mutex::new(BridgeStats {
                received_count: 0,
                processed_count: 0,
                replied_count: 0,
                ignored_count: 0,
                start_time: 0.0,
            })),
            logs_buffer: Arc::new(Mutex::new(VecDeque::with_capacity(400))),
            messages_buffer: Arc::new(Mutex::new(VecDeque::with_capacity(200))),
            msg_tx: Arc::new(Mutex::new(None)),
            repeat_tracker: Arc::new(Mutex::new(HashMap::new())),
            recent_user_images: Arc::new(Mutex::new(HashMap::new())),
            group_chat_activity: Arc::new(Mutex::new(HashMap::new())),
            proactive_jitter: Arc::new(Mutex::new(HashMap::new())),
            log_emitter: Arc::new(RwLock::new(None)),
            status_emitter: Arc::new(RwLock::new(None)),
            msg_emitter: Arc::new(RwLock::new(None)),
        }
    }

    pub fn set_emitters(
        &self,
        on_log: Arc<dyn Fn(String) + Send + Sync>,
        on_status: Arc<dyn Fn(BridgeStatus) + Send + Sync>,
        on_msg: Arc<dyn Fn(MessageLogItem) + Send + Sync>,
    ) {
        *self.log_emitter.write().unwrap() = Some(on_log);
        *self.status_emitter.write().unwrap() = Some(on_status);
        *self.msg_emitter.write().unwrap() = Some(on_msg);
    }

    pub fn log(&self, text: &str) {
        let t_str = Local::now().format("%H:%M:%S").to_string();
        let line = format!("[{}] {}", t_str, text);
        println!("{}", line);
        let log_path = runtime_paths::get_log_path();
        if let Some(p) = log_path.parent() {
            let _ = fs::create_dir_all(p);
        }
        if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(log_path) {
            let _ = writeln!(f, "{}", line);
        }
        {
            let mut buf = self.logs_buffer.lock().unwrap();
            buf.push_back(line.clone());
            while buf.len() > 400 {
                buf.pop_front();
            }
        }
        let cb = self.log_emitter.read().unwrap().clone();
        if let Some(cb) = cb {
            cb(line);
        }
    }

    pub fn get_status(&self) -> BridgeStatus {
        let st = self.stats.lock().unwrap().clone();
        BridgeStatus {
            is_running: self.is_running.load(Ordering::Relaxed),
            wechat_connected: self.wechat_worker.is_connected.load(Ordering::Relaxed),
            wechat_listening: self.wechat_worker.is_listening.load(Ordering::Relaxed),
            my_wxid: self.wechat_worker.my_wxid.read().unwrap().clone(),
            my_nickname: self.wechat_worker.my_nickname.read().unwrap().clone(),
            dry_run: self.config_mgr.get_bool("general", "dry_run", true),
            stats: st,
        }
    }

    pub fn emit_status(&self) {
        let st = self.get_status();
        let cb = self.status_emitter.read().unwrap().clone();
        if let Some(cb) = cb {
            cb(st);
        }
    }

    fn emit_msg(&self, item: MessageLogItem) {
        {
            let mut buf = self.messages_buffer.lock().unwrap();
            buf.push_back(item.clone());
            while buf.len() > 200 {
                buf.pop_front();
            }
        }
        let cb = self.msg_emitter.read().unwrap().clone();
        if let Some(cb) = cb {
            cb(item);
        }
    }

    pub fn start_bridge(&self) -> (bool, String) {
        if self.is_running.load(Ordering::Relaxed) {
            return (true, "桥接已在运行中".to_string());
        }
        self.log("正在启动桥接服务...");
        {
            let mut st = self.stats.lock().unwrap();
            st.start_time = now_ts();
        }
        let cli = self.config_mgr.get_str("agy", "cli_path", "agy");
        let to = self.config_mgr.get_i64("agy", "timeout_seconds", 60).max(10) as u64;
        let proxy = self.config_mgr.get_str("agy", "proxy", "");
        self.agy_driver.update_settings(&cli, to, &proxy);
        if !crate::core::agy_driver::has_inherited_proxy_env() {
            if let Some(p) = crate::core::agy_driver::resolve_agy_proxy(&proxy) {
                self.log(&format!(
                    "🌐 [AGY CLI] 桌面启动未继承终端代理，已自动为 agy 启用本地代理 {}（微信保持直连）",
                    p
                ));
            }
        }

        let (ok, msg) = self.wechat_worker.connect();
        if !ok {
            self.log(&format!("微信连接失败: {}", msg));
            return (false, msg);
        }

        let (tx, rx) = mpsc::channel::<WeChatMessage>();
        *self.msg_tx.lock().unwrap() = Some(tx.clone());

        let coord_for_cb = self.clone();
        let tx_for_cb = tx.clone();
        let ok_listen = self.wechat_worker.start_listener(move |msg| {
            {
                let mut st = coord_for_cb.stats.lock().unwrap();
                st.received_count += 1;
            }
            let _ = tx_for_cb.send(msg);
        });
        if !ok_listen {
            return (false, "启动微信消息监听失败".to_string());
        }

        self.logged_out_confirmed.store(false, Ordering::Relaxed);
        let leaks = self.wechat_worker.detect_wechat_proxy_env();
        if !leaks.is_empty() {
            let desc = leaks
                .iter()
                .map(|(pid, vars)| format!("PID {} [{}]", pid, vars.join(", ")))
                .collect::<Vec<_>>()
                .join("; ");
            self.log(&format!(
                "⚠️ [防掉登录告警] 检测到当前微信进程携带代理环境变量 ({})，与国内直连混用极易触发「为了你的账号安全，请重新登录」，建议前往「系统诊断」点击「纯净重启微信」！",
                desc
            ));
        }

        self.is_running.store(true, Ordering::Relaxed);
        let coord_worker = self.clone();
        thread::spawn(move || {
            while coord_worker.is_running.load(Ordering::Relaxed) {
                match rx.recv_timeout(Duration::from_millis(500)) {
                    Ok(msg) => coord_worker.process_single_message(msg),
                    Err(mpsc::RecvTimeoutError::Timeout) => continue,
                    Err(mpsc::RecvTimeoutError::Disconnected) => break,
                }
            }
        });

        self.sync_group_activity_from_db();
        self.spawn_proactive_chat_loop();

        let is_mock = *self.agy_driver.mock_mode.lock().unwrap();
        if !is_mock {
            let (cli_ok, cli_msg) = self.agy_driver.check_cli_available();
            if !cli_ok {
                self.log(&format!(
                    "⚠️ {}（微信消息监听已启动，但 AI 自动回复将无法生效）",
                    cli_msg
                ));
            } else {
                let cli = self.config_mgr.get_str("agy", "cli_path", "agy");
        let to = self.config_mgr.get_i64("agy", "timeout_seconds", 60).max(10) as u64;
        let proxy = self.config_mgr.get_str("agy", "proxy", "");
        self.agy_driver.update_settings(&cli, to, &proxy);
        let model = self.config_mgr.get_str("agy", "model", "");
                let effort = self.config_mgr.get_str("agy", "effort", "");
                let skip_perm = self.config_mgr.get_bool("agy", "skip_permissions", true);
                let extra = self.config_mgr.get_str("agy", "extra_args", "");
                self.agy_driver.prewarm(
                    None,
                    if model.is_empty() { None } else { Some(&model) },
                    if effort.is_empty() { None } else { Some(&effort) },
                    skip_perm,
                    if extra.is_empty() { None } else { Some(&extra) },
                );
            }
        }

        self.emit_status();
        self.log("桥接服务已全面启动！");
        (true, "桥接服务运行中".to_string())
    }

    pub fn stop_bridge(&self) {
        self.logged_out_confirmed.store(false, Ordering::Relaxed);
        if !self.is_running.swap(false, Ordering::Relaxed) {
            return;
        }
        self.log("正在停止桥接服务...");
        self.wechat_worker.stop_listener();
        *self.msg_tx.lock().unwrap() = None;
        self.agy_driver.close();
        self.emit_status();
        self.log("桥接服务已停止。");
    }

    fn dispatch_reply(&self, chat_id: &str, chat_name: &str, text: &str, images: &[String]) -> bool {
        let dry_run = self.config_mgr.get_bool("general", "dry_run", true);
        if !dry_run && self.logged_out_confirmed.load(Ordering::Relaxed) {
            self.log(&format!(
                "⚠️ 微信处于掉线守卫状态，已跳过发送给 [{}]",
                chat_name
            ));
            return false;
        }
        let disp_content = if images.is_empty() {
            text.to_string()
        } else {
            format!("{} [附图 {}张]", text, images.len())
                .trim()
                .to_string()
        };
        if dry_run {
            self.log(&format!("🧪 [试运行模式] 拦截发送给 [{}]: {}", chat_name, disp_content));
            if let Some(act) = self.group_chat_activity.lock().unwrap().get_mut(chat_id) {
                act.last_reply_time = now_ts();
                act.unread_count = 0;
                act.last_is_self = true;
            }
            self.emit_msg(MessageLogItem {
                time: Local::now().format("%H:%M:%S").to_string(),
                direction: "out".to_string(),
                chat: chat_name.to_string(),
                sender: "Antigravity (Dry-Run)".to_string(),
                content: disp_content,
                dry_run: true,
            });
            return true;
        }

        let (ok, err) = self.wechat_worker.send_message(chat_name, text, images);
        if ok {
            self.log(&format!("📤 成功回复 [{}]: {}", chat_name, disp_content));
            self.rule_engine.record_bot_send(chat_name, chat_id, text);
            if let Some(act) = self.group_chat_activity.lock().unwrap().get_mut(chat_id) {
                act.last_reply_time = now_ts();
                act.unread_count = 0;
                act.last_is_self = true;
            }
            {
                let mut st = self.stats.lock().unwrap();
                st.replied_count += 1;
            }
            self.emit_msg(MessageLogItem {
                time: Local::now().format("%H:%M:%S").to_string(),
                direction: "out".to_string(),
                chat: chat_name.to_string(),
                sender: "Antigravity".to_string(),
                content: disp_content,
                dry_run: false,
            });
            self.emit_status();
            true
        } else {
            self.log(&format!("❌ 发送给 [{}] 失败: {}", chat_name, err));
            false
        }
    }

    fn process_single_message(&self, msg: WeChatMessage) {
        let username = msg.username.trim().to_string();
        if username.is_empty() {
            return;
        }
        let skip_older = self
            .config_mgr
            .get_f64("general", "skip_older_seconds", 15.0);
        if msg.create_time > 0.0 && (now_ts() - msg.create_time) > skip_older {
            return;
        }

        let is_group = username.ends_with("@chatroom");
        let chat_name = self.wechat_worker.get_display_name(&username, None);
        if is_group && !self.rule_engine.is_group_whitelisted(&username, &chat_name) {
            {
                let mut st = self.stats.lock().unwrap();
                st.ignored_count += 1;
            }
            return;
        }
        let my_wxid = self.wechat_worker.my_wxid.read().unwrap().clone();
        let my_nick = self.wechat_worker.my_nickname.read().unwrap().clone();
        let is_self_sent = msg.status == 2
            || msg.origin_source == 1
            || (!my_wxid.is_empty() && msg.sender_username == my_wxid);

        let (extracted_sender, body_content) = if is_group {
            parsers::extract_group_sender_and_content(&msg.raw_content)
        } else {
            (None, msg.raw_content.clone())
        };

        let sender_id = if is_self_sent {
            my_wxid.clone()
        } else if let Some(ref s) = extracted_sender {
            s.clone()
        } else if !msg.sender_username.is_empty() {
            msg.sender_username.clone()
        } else {
            username.clone()
        };

        let sender_name = if is_self_sent {
            if my_nick.is_empty() {
                "我".to_string()
            } else {
                my_nick.clone()
            }
        } else {
            self.wechat_worker.get_display_name(&sender_id, Some(&username))
        };
        let global_sender_name = if is_self_sent {
            sender_name.clone()
        } else {
            self.wechat_worker.get_display_name(&sender_id, None)
        };

        // Parse quote / chat record if XML
        let quote_info = parsers::parse_quote_message(&body_content);
        let chat_record = if quote_info.is_none() {
            parsers::parse_chat_record(&body_content)
        } else {
            None
        };

        let bot_name = self.config_mgr.get_bot_name();
        let bot_group_name = if is_group && !my_wxid.is_empty() {
            self.wechat_worker.get_display_name(&my_wxid, Some(&username))
        } else {
            String::new()
        };
        let mut candidate_names = Vec::new();
        if !bot_name.is_empty() {
            candidate_names.push(bot_name.clone());
        } else {
            if !my_nick.is_empty() {
                candidate_names.push(my_nick.clone());
            }
            if !bot_group_name.is_empty() {
                candidate_names.push(bot_group_name);
            }
            candidate_names.extend(self.config_mgr.get_string_list("group_chat", "aliases"));
        }

        let is_direct_img = media_resolver::is_image_message(msg.local_type, &body_content);
        let is_direct_emoji = media_resolver::is_emoji_message(msg.local_type, &body_content);
        let media_summary = if quote_info.is_none() && chat_record.is_none() {
            media_resolver::summarize_media_message(msg.local_type, &body_content)
        } else {
            None
        };

        let mut is_quoted_me = false;
        let clean_content = if let Some(ref qi) = quote_info {
            is_quoted_me = (!my_wxid.is_empty() && qi.ref_chatusr == my_wxid)
                || candidate_names
                    .iter()
                    .any(|bn| !bn.is_empty() && qi.ref_display == *bn);
            let clean_title = parsers::clean_message_text(&qi.title);
            let q_who = self.wechat_worker.get_quoted_display_name(
                &username,
                &qi.ref_chatusr,
                &qi.ref_display,
            );
            let ref_desc = parsers::summarize_quoted_content(&qi.ref_type, &qi.ref_content);
            if ref_desc.is_empty() {
                clean_title
            } else {
                format!("「引用 {}：“{}”」 {}", q_who, ref_desc, clean_title)
                    .trim()
                    .to_string()
            }
        } else if let Some(ref cr) = chat_record {
            format!("【聊天记录：{}】\n{}", cr.title, cr.content)
                .trim()
                .to_string()
        } else if let Some(ref summary) = media_summary {
            summary.clone()
        } else {
            parsers::clean_message_text(&body_content)
        };

        if clean_content.is_empty() || msg.local_type == 10000 {
            return;
        }

        let is_self_from_me = is_self_sent
            || (!my_wxid.is_empty() && sender_id == my_wxid);
        if is_group {
            let now = now_ts();
            let mut gmap = self.group_chat_activity.lock().unwrap();
            let act = gmap.entry(username.clone()).or_insert_with(|| GroupActivity {
                chat_name: chat_name.clone(),
                last_msg_time: now,
                last_reply_time: now,
                unread_count: 0,
                last_is_self: false,
            });
            act.chat_name = chat_name.clone();
            act.last_msg_time = now;
            act.last_is_self = is_self_from_me;
            if is_self_from_me {
                act.unread_count = 0;
                act.last_reply_time = now;
            } else {
                act.unread_count += 1;
            }
        }
        if is_self_from_me && username != "filehelper" {
            return;
        }
        if self
            .rule_engine
            .is_loopback_echo(&sender_id, &username, &clean_content, &my_wxid, msg.status)
        {
            return;
        }

        {
            let mut st = self.stats.lock().unwrap();
            st.processed_count += 1;
        }
        self.log(&format!("📥 收到消息 [{} | {}]: {}", chat_name, sender_name, clean_content));
        self.emit_msg(MessageLogItem {
            time: Local::now().format("%H:%M:%S").to_string(),
            direction: "in".to_string(),
            chat: chat_name.clone(),
            sender: sender_name.clone(),
            content: clean_content.clone(),
            dry_run: false,
        });

        if is_group {
            self.diary.append_entry(
                &chat_name,
                &sender_name,
                &clean_content,
                Some(msg.create_time),
            );
        }

        // Cache lightweight metadata for inbound image/emoji for 60s follow-up on-demand vision
        if (is_direct_img || is_direct_emoji)
            && !is_self_from_me
            && !sender_id.is_empty()
            && !self
                .rule_engine
                .is_blocked(&chat_name, &sender_name, &username, &sender_id)
        {
            let now = now_ts();
            let mut cache = self.recent_user_images.lock().unwrap();
            cache.insert(
                (username.clone(), sender_id.clone()),
                RecentMediaEntry {
                    local_id: msg.local_id,
                    svrid: msg.server_id.clone(),
                    create_time: msg.create_time,
                    raw_content: body_content.clone(),
                    packed_info_data: msg.packed_info_data.clone(),
                    is_emoji: is_direct_emoji,
                    recorded_ts: now,
                },
            );
            if cache.len() > 100 {
                cache.retain(|_, v| now - v.recorded_ts <= 300.0);
            }
        }

        // Ignore passive non-text XML/voice/video messages after logging/diary archiving
        let is_non_vision_media = media_summary.is_some() && !is_direct_img && !is_direct_emoji;
        if is_non_vision_media {
            return;
        }

        let is_master = self
            .rule_engine
            .is_master(&sender_id, &sender_name, &global_sender_name);

        // Master "标记【xx】" command
        let tag_cmd_re = Regex::new(r"标记【([^】]{1,30})】").unwrap();
        if is_master {
            if let Some(cap) = tag_cmd_re.captures(&clean_content) {
                let tag_name = cap[1].trim();
                if let Some(ref qi) = quote_info {
                    let is_emoji_ref = qi.ref_type == "47" || qi.ref_content.contains("<emoji");
                    let is_img_ref = qi.ref_type == "3" || qi.ref_content.contains("<img");
                    if is_emoji_ref || is_img_ref {
                        let ref_ct = qi.ref_createtime.trim().parse::<f64>().unwrap_or(0.0);
                        if let Some(img_p) = self.wechat_worker.resolve_message_image(
                            &username,
                            None,
                            &qi.ref_svrid,
                            ref_ct,
                            &qi.ref_content,
                            &[],
                            is_emoji_ref,
                        ) {
                            self.tag_mgr.add_tag(
                                tag_name,
                                "image",
                                &img_p.to_string_lossy(),
                                &sender_name,
                                &chat_name,
                                "",
                                "",
                                "",
                                "",
                            );
                            let kind_lbl = if is_emoji_ref { "表情包" } else { "图片" };
                            self.dispatch_reply(
                                &username,
                                &chat_name,
                                &format!("记住了，以后发【{}】就回这个{}。", tag_name, kind_lbl),
                                &[],
                            );
                            return;
                        }
                    } else if !qi.ref_content.trim().is_empty() {
                        let q_nick = self.wechat_worker.get_quoted_display_name(
                            &username,
                            &qi.ref_chatusr,
                            &qi.ref_display,
                        );
                        self.tag_mgr.add_tag(
                            tag_name,
                            "text",
                            &qi.ref_content,
                            &sender_name,
                            &chat_name,
                            &qi.ref_chatusr,
                            &q_nick,
                            "",
                            "",
                        );
                        self.dispatch_reply(
                            &username,
                            &chat_name,
                            &format!("语录【{}】已存好！", tag_name),
                            &[],
                        );
                        return;
                    }
                }
            }
        }

        // Tag macro lookup
        if let Some(tag_item) = self.tag_mgr.get_tag(&clean_content) {
            if tag_item.tag_type == "image" {
                self.dispatch_reply(&username, &chat_name, "", &[tag_item.content]);
                return;
            }
            if let Some(card_p) = self.tag_mgr.ensure_quote_card(&tag_item.tag) {
                self.dispatch_reply(&username, &chat_name, "", &[card_p]);
                return;
            }
            self.dispatch_reply(&username, &chat_name, &tag_item.content, &[]);
            return;
        }

        // Repeat Buster on group chats (never repeat/roast media placeholder strings like [动画表情])
        let rb_enabled = self
            .config_mgr
            .get_value("group_chat", "repeat_buster")
            .and_then(|v| v.get("enabled").and_then(|b| b.as_bool()))
            .unwrap_or(true);
        let rb_eligible = is_group
            && rb_enabled
            && !is_direct_img
            && !is_direct_emoji
            && media_summary.is_none()
            && !Self::is_media_placeholder_text(&clean_content);
        if rb_eligible {
            let trig_cnt = self
                .config_mgr
                .get_value("group_chat", "repeat_buster")
                .and_then(|v| v.get("trigger_count").and_then(|n| n.as_u64()))
                .unwrap_or(2) as usize;
            let win_sec = self
                .config_mgr
                .get_value("group_chat", "repeat_buster")
                .and_then(|v| v.get("window_seconds").and_then(|n| n.as_f64()))
                .unwrap_or(180.0);

            let should_bust = {
                let mut tr = self.repeat_tracker.lock().unwrap();
                let st = tr.entry(username.clone()).or_default();
                let now = now_ts();
                if st.last_text == clean_content && (now - st.last_ts) <= win_sec {
                    st.count += 1;
                } else {
                    st.last_text = clean_content.clone();
                    st.count = 1;
                }
                st.last_ts = now;
                if st.count >= trig_cnt.max(2)
                    && (st.last_busted_text != clean_content || now - st.last_busted_ts > 60.0)
                {
                    st.last_busted_text = clean_content.clone();
                    st.last_busted_ts = now;
                    st.count = 0;
                    true
                } else {
                    false
                }
            };
            if should_bust {
                let mode = self
                    .config_mgr
                    .get_value("group_chat", "repeat_buster")
                    .and_then(|v| v.get("mode").and_then(|s| s.as_str()).map(|s| s.to_string()))
                    .unwrap_or_else(|| "random".to_string());
                let roasts = default_repeat_roasts();
                let mut rng = rand::thread_rng();
                let reply = match mode.as_str() {
                    "echo_only" => clean_content.clone(),
                    "roast_only" => roasts.choose(&mut rng).cloned().unwrap_or_else(|| "别复读了。".into()),
                    _ => {
                        if rng.gen_bool(0.5) {
                            clean_content.clone()
                        } else {
                            roasts.choose(&mut rng).cloned().unwrap_or_else(|| "别复读了。".into())
                        }
                    }
                };
                self.log(&format!("🔁 检测到群聊复读 -> 回复: {}", reply));
                self.dispatch_reply(&username, &chat_name, &reply, &[]);
                return;
            }
        }

        let decision = self.rule_engine.evaluate_message(
            &username,
            &chat_name,
            &sender_id,
            &sender_name,
            &global_sender_name,
            &body_content,
            &clean_content,
            is_group,
            &candidate_names,
            is_quoted_me,
            false,
        );
        if decision.is_new_session_cmd {
            self.dispatch_reply(&username, &chat_name, "好的，已清空当前对话记忆，我们重新开始吧。", &[]);
            return;
        }
        if !decision.should_reply {
            {
                let mut st = self.stats.lock().unwrap();
                st.ignored_count += 1;
            }
            self.emit_status();
            return;
        }

        let conv_id = self.session_mgr.get_conversation_id(&username);
        let is_first_turn = conv_id.is_none();
        let ctx_limit = self
            .config_mgr
            .get_i64("group_chat", "context_history_count", 6)
            .clamp(1, 30) as usize;
        let (ctx_lines, ctx_media_msgs) = if is_group {
            let (lines, media) = self
                .wechat_worker
                .get_recent_context_with_media(&username, ctx_limit, true);
            (Some(lines), media)
        } else {
            let (_lines, media) = self
                .wechat_worker
                .get_recent_context_with_media(&username, 4, true);
            (None, media)
        };

        let vision_images = self.collect_vision_images_for_turn(
            &username,
            &sender_id,
            &msg,
            &body_content,
            is_direct_img,
            is_direct_emoji,
            quote_info.as_ref(),
            &ctx_media_msgs,
            is_group,
            false,
            &clean_content,
        );
        if !vision_images.is_empty() {
            let names: Vec<String> = vision_images
                .iter()
                .map(|v| {
                    Path::new(&v.path)
                        .file_name()
                        .and_then(|s| s.to_str())
                        .unwrap_or(&v.path)
                        .to_string()
                })
                .collect();
            self.log(&format!(
                "👁️ [按需识图] 已提取 {} 张关联图片供 AI 查看: {}",
                vision_images.len(),
                names.join(", ")
            ));
        } else if is_direct_img
            || is_direct_emoji
            || quote_info
                .as_ref()
                .map(|q| {
                    q.ref_type == "3"
                        || q.ref_type == "47"
                        || q.ref_content.contains("<img")
                        || q.ref_content.contains("<emoji")
                })
                .unwrap_or(false)
        {
            if let Some(ref q) = quote_info {
                self.log(&format!(
                    "⚠️ [按需识图] 未能在本地缓存/网络中提取到被引用图片 (svrid={}, type={})，已禁止回退无关上下文表情，按文本摘要继续回复",
                    q.ref_svrid, q.ref_type
                ));
            } else {
                self.log("⚠️ [按需识图] 未能在本地缓存/网络中提取到图片文件，按文本摘要继续回复");
            }
        }

        let prompt = self.prompt_assembler.assemble(
            &clean_content,
            &sender_name,
            &sender_id,
            &chat_name,
            is_group,
            decision.is_master,
            is_quoted_me || decision.reason.contains("被@"),
            ctx_lines.as_deref(),
            None,
            &vision_images,
            is_first_turn,
            Some(&username),
        );

        self.execute_ai_and_dispatch(
            &username,
            &chat_name,
            is_group,
            &sender_id,
            &sender_name,
            conv_id.as_deref(),
            &prompt,
        );
    }

    pub(crate) fn is_media_placeholder_text(text: &str) -> bool {
        let t = text.trim();
        matches!(
            t,
            "[动画表情]"
                | "[图片]"
                | "[语音]"
                | "[视频]"
                | "[文件]"
                | "[位置]"
                | "[卡片/链接]"
                | "[小程序]"
                | "[表情]"
        ) || t.starts_with("[聊天记录")
    }

    pub(crate) fn has_visual_intent(text: &str) -> bool {
        let lower = text.trim().to_lowercase();
        if lower.is_empty() {
            return false;
        }
        const KEYWORDS: &[&str] = &[
            "图",
            "看",
            "表情",
            "截图",
            "照片",
            "画面",
            "长啥样",
            "啥意思",
            "发啥",
            "拍的",
            "这张",
            "那张",
            "上面",
            "刚才发",
            "识图",
            "画的",
            "p的",
        ];
        KEYWORDS.iter().any(|kw| lower.contains(kw))
    }

    pub(crate) fn should_fallback_to_context_media(
        is_proactive: bool,
        visual_intent: bool,
        explicit_quote_media: bool,
    ) -> bool {
        (is_proactive || visual_intent) && !explicit_quote_media
    }

    #[allow(clippy::too_many_arguments)]
    fn collect_vision_images_for_turn(
        &self,
        chat_id: &str,
        sender_id: &str,
        cur_msg: &WeChatMessage,
        cur_body: &str,
        is_direct_img: bool,
        is_direct_emoji: bool,
        quote_info: Option<&parsers::QuoteInfo>,
        ctx_media_msgs: &[WeChatMessage],
        is_group: bool,
        is_proactive: bool,
        clean_content: &str,
    ) -> Vec<VisionImageRef> {
        if !self.config_mgr.get_bool("vision", "enabled", true) {
            return Vec::new();
        }
        const MAX_IMAGES: usize = 3;
        let mut results: Vec<VisionImageRef> = Vec::new();
        let mut seen_paths: HashSet<String> = HashSet::new();
        let mut seen_lids: HashSet<i64> = HashSet::new();

        fn push_if_resolved(
            results: &mut Vec<VisionImageRef>,
            seen_paths: &mut HashSet<String>,
            seen_lids: &mut HashSet<i64>,
            path_opt: Option<std::path::PathBuf>,
            lid: Option<i64>,
            label: String,
        ) {
            if results.len() >= MAX_IMAGES {
                return;
            }
            if let Some(p) = path_opt {
                let ps = p.to_string_lossy().to_string();
                if seen_paths.insert(ps.clone()) {
                    if let Some(id) = lid.filter(|&v| v > 0) {
                        seen_lids.insert(id);
                    }
                    results.push(VisionImageRef { path: ps, label });
                }
            }
        }

        // 1. Direct inbound image or sticker
        if is_direct_img || is_direct_emoji {
            let p = self.wechat_worker.resolve_message_image(
                chat_id,
                Some(cur_msg.local_id),
                &cur_msg.server_id,
                cur_msg.create_time,
                cur_body,
                &cur_msg.packed_info_data,
                is_direct_emoji,
            );
            let lbl = if is_direct_emoji {
                "当前消息表情包"
            } else {
                "当前消息图片"
            };
            push_if_resolved(
                &mut results,
                &mut seen_paths,
                &mut seen_lids,
                p,
                Some(cur_msg.local_id),
                lbl.to_string(),
            );
        }

        // 2. Quoted image or sticker
        let mut explicit_quote_media = false;
        if let Some(qi) = quote_info {
            let is_q_emoji = qi.ref_type == "47" || qi.ref_content.contains("<emoji");
            let is_q_img = qi.ref_type == "3" || qi.ref_content.contains("<img");
            if is_q_img || is_q_emoji {
                explicit_quote_media = true;
            }
            if (is_q_img || is_q_emoji) && results.len() < MAX_IMAGES {
                let ref_ct = qi.ref_createtime.trim().parse::<f64>().unwrap_or(0.0);
                let p = self.wechat_worker.resolve_message_image(
                    chat_id,
                    None,
                    &qi.ref_svrid,
                    ref_ct,
                    &qi.ref_content,
                    &[],
                    is_q_emoji,
                );
                let lbl = if is_q_emoji {
                    "被引用表情包"
                } else {
                    "被引用图片"
                };
                push_if_resolved(
                    &mut results,
                    &mut seen_paths,
                    &mut seen_lids,
                    p,
                    None,
                    lbl.to_string(),
                );
            }
        }

        // 3. Recent image from same sender within follow-up window (e.g. photo followed by text question)
        let visual_intent = Self::has_visual_intent(clean_content);
        if results.len() < MAX_IMAGES && !sender_id.is_empty() && quote_info.is_none() {
            let win_sec = self
                .config_mgr
                .get_f64("vision", "followup_window_seconds", 60.0)
                .max(10.0);
            let cached_opt = {
                let map = self.recent_user_images.lock().unwrap();
                map.get(&(chat_id.to_string(), sender_id.to_string())).cloned()
            };
            if let Some(cached) = cached_opt {
                let allow_followup = !is_group || !cached.is_emoji || visual_intent;
                if allow_followup
                    && (now_ts() - cached.recorded_ts) <= win_sec
                    && !(cached.local_id > 0 && seen_lids.contains(&cached.local_id))
                {
                    let mut map = self.recent_user_images.lock().unwrap();
                    map.remove(&(chat_id.to_string(), sender_id.to_string()));
                    drop(map);
                    let p = self.wechat_worker.resolve_message_image(
                        chat_id,
                        Some(cached.local_id),
                        &cached.svrid,
                        cached.create_time,
                        &cached.raw_content,
                        &cached.packed_info_data,
                        cached.is_emoji,
                    );
                    let lbl = if cached.is_emoji {
                        "对方刚发的表情包"
                    } else {
                        "对方刚发的图片"
                    };
                    push_if_resolved(
                        &mut results,
                        &mut seen_paths,
                        &mut seen_lids,
                        p,
                        Some(cached.local_id),
                        lbl.to_string(),
                    );
                }
            }
        }

        // 4. Recent context images/emojis in group or private window (strictly on-demand; never substitute when an explicit quoted image/emoji failed)
        if Self::should_fallback_to_context_media(is_proactive, visual_intent, explicit_quote_media)
        {
            for m in ctx_media_msgs.iter().rev() {
                if results.len() >= MAX_IMAGES {
                    break;
                }
                if m.local_id > 0 && seen_lids.contains(&m.local_id) {
                    continue;
                }
                if m.local_id == cur_msg.local_id && cur_msg.local_id > 0 {
                    continue;
                }
                let (sid_opt, body) = if chat_id.ends_with("@chatroom") {
                    parsers::extract_group_sender_and_content(&m.raw_content)
                } else {
                    (None, m.raw_content.clone())
                };
                let is_emo = media_resolver::is_emoji_message(m.local_type, &body);
                let sender_disp = if let Some(ref sid) = sid_opt {
                    self.wechat_worker.get_display_name(sid, Some(chat_id))
                } else if !m.sender_username.is_empty() {
                    self.wechat_worker
                        .get_display_name(&m.sender_username, Some(chat_id))
                } else {
                    "群友".to_string()
                };
                let p = self.wechat_worker.resolve_message_image(
                    chat_id,
                    Some(m.local_id),
                    &m.server_id,
                    m.create_time,
                    &body,
                    &m.packed_info_data,
                    is_emo,
                );
                let kind = if is_emo { "表情包" } else { "图片" };
                push_if_resolved(
                    &mut results,
                    &mut seen_paths,
                    &mut seen_lids,
                    p,
                    Some(m.local_id),
                    format!("上下文{} ({})", kind, sender_disp),
                );
            }
        }

        results
    }

    #[allow(clippy::too_many_arguments)]
    fn execute_ai_and_dispatch(
        &self,
        chat_id: &str,
        chat_name: &str,
        is_group: bool,
        sender_id: &str,
        sender_name: &str,
        conv_id: Option<&str>,
        prompt: &str,
    ) {
        let cli = self.config_mgr.get_str("agy", "cli_path", "agy");
        let to = self.config_mgr.get_i64("agy", "timeout_seconds", 60).max(10) as u64;
        let proxy = self.config_mgr.get_str("agy", "proxy", "");
        self.agy_driver.update_settings(&cli, to, &proxy);
        let model = self.config_mgr.get_str("agy", "model", "");
        let effort = self.config_mgr.get_str("agy", "effort", "");
        let mode = self.config_mgr.get_str("agy", "mode", "");
        let skip_perm = self.config_mgr.get_bool("agy", "skip_permissions", true);
        let extra = self.config_mgr.get_str("agy", "extra_args", "");

        self.log(&format!("🤖 正在调用 Antigravity AI 生成回复 [{}]...", chat_id));
        let res = self.agy_driver.execute_prompt(
            prompt,
            conv_id,
            if model.is_empty() { None } else { Some(&model) },
            if effort.is_empty() { None } else { Some(&effort) },
            if mode.is_empty() { None } else { Some(&mode) },
            skip_perm,
            if extra.is_empty() { None } else { Some(&extra) },
        );

        if !res.success {
            self.log(&format!("⚠️ AI 回复生成失败: {}", res.error));
            return;
        }

        let new_cid = if !res.conversation_id.is_empty() {
            Some(res.conversation_id.as_str())
        } else {
            conv_id
        };
        self.session_mgr.record_activity(
            chat_id,
            chat_name,
            if is_group { "group" } else { "private" },
            new_cid,
        );
        self.session_mgr.increment_conv_turns(chat_id);

        let no_tags = self
            .cognitive
            .parse_and_process_tags(&res.reply, chat_id, sender_id, sender_name);
        let (clean_text, images) = self.meme_mgr.process_reply_text(&no_tags);
        if clean_text.is_empty() && images.is_empty() {
            return;
        }
        self.dispatch_reply(chat_id, chat_name, &clean_text, &images);
    }

    fn sync_group_activity_from_db(&self) {
        let avail_groups = self.wechat_worker.get_available_groups();
        if avail_groups.is_empty() {
            return;
        }
        let mut fetched: Vec<(String, String, f64)> = Vec::new();
        for g in avail_groups {
            if !self.rule_engine.is_group_whitelisted(&g.id, &g.name)
                || self.rule_engine.is_blocked(&g.name, "", &g.id, "")
            {
                continue;
            }
            let recent = self.wechat_worker.get_recent_messages(&g.id, 1);
            let last_msg_time = recent.last().map(|m| m.create_time).unwrap_or(0.0);
            fetched.push((g.id, g.name, last_msg_time));
        }
        if fetched.is_empty() {
            return;
        }
        let now = now_ts();
        let mut gmap = self.group_chat_activity.lock().unwrap();
        for (id, name, last_msg_time) in fetched {
            let act = gmap.entry(id).or_insert_with(|| GroupActivity {
                chat_name: name.clone(),
                last_msg_time,
                last_reply_time: now,
                unread_count: 0,
                last_is_self: false,
            });
            act.chat_name = name;
            if last_msg_time > act.last_msg_time {
                act.last_msg_time = last_msg_time;
            }
        }
    }

    fn spawn_proactive_chat_loop(&self) {
        let coord = self.clone();
        thread::spawn(move || {
            let mut last_sync = 0.0f64;
            let mut last_wan_probe = 0.0f64;
            let mut last_heartbeat = now_ts();
            let mut last_wan_ip = String::new();
            let mut logged_out_streak = 0u32;
            let mut logout_alerted = false;
            let mut forensics_captured = false;

            while coord.is_running.load(Ordering::Relaxed) {
                for _ in 0..15 {
                    if !coord.is_running.load(Ordering::Relaxed) {
                        return;
                    }
                    thread::sleep(Duration::from_secs(1));
                }

                let now = now_ts();
                let hour = Local::now().hour();
                let is_night = (1..7).contains(&hour);

                // 1. Direct WAN IP baseline probe every 15 minutes (bypasses proxy)
                if now - last_wan_probe >= 900.0 {
                    last_wan_probe = now;
                    if let Some(ip) = coord.wechat_worker.probe_direct_wan_ip() {
                        if !last_wan_ip.is_empty() && ip != last_wan_ip {
                            coord.log(&format!(
                                "🌐 [网络监测] 检测到直连公网 IP 变动: {} -> {}（可能导致微信重连）",
                                last_wan_ip, ip
                            ));
                        }
                        last_wan_ip = ip;
                    }
                }

                // 2. Two-tick safe logout guard + adaptive DB polling rate
                let logged_out = coord.wechat_worker.is_wechat_logged_out();
                logged_out_streak = if logged_out {
                    logged_out_streak.saturating_add(1)
                } else {
                    0
                };
                let confirmed_logged_out =
                    logged_out_streak >= 2 || (logged_out && logout_alerted);
                coord
                    .logged_out_confirmed
                    .store(confirmed_logged_out, Ordering::Relaxed);
                let interval_ms = coord
                    .wechat_worker
                    .update_listener_interval(confirmed_logged_out);

                // 3. Heartbeat audit log every 30 minutes
                if now - last_heartbeat >= 1800.0 {
                    last_heartbeat = now;
                    let ip_lbl = if last_wan_ip.is_empty() {
                        "未知"
                    } else {
                        last_wan_ip.as_str()
                    };
                    if confirmed_logged_out {
                        coord.log(&format!(
                            "⚠️ [桥接巡检] 服务运行中 | 微信状态: 已退出登录(守卫暂停) | 轮询间隔: {}ms | 直连IP: {}",
                            interval_ms, ip_lbl
                        ));
                    } else {
                        let listening = coord.wechat_worker.is_listening.load(Ordering::Relaxed);
                        coord.log(&format!(
                            "💓 [桥接巡检] 服务持续运行中 | 微信监听: {} | 轮询间隔: {}ms | 直连IP: {}",
                            if listening { "正常" } else { "异常" },
                            interval_ms,
                            ip_lbl
                        ));
                    }
                }

                // 4. Pause proactive & capture forensics on confirmed logout; resume on recovery
                if confirmed_logged_out {
                    if !logout_alerted {
                        logout_alerted = true;
                        coord.log(
                            "⚠️ 检测到微信已退出登录（安全守卫模式已启用），已暂停自动发送与主动搭话，请在微信重新确认登录后自动恢复",
                        );
                    }
                    if !forensics_captured {
                        forensics_captured = true;
                        let (summary, wan_opt) =
                            coord.wechat_worker.collect_logout_forensics(&last_wan_ip);
                        if let Some(ip) = wan_opt {
                            last_wan_ip = ip;
                        }
                        coord.log(&format!("🔍 [掉线取证] {}", summary));
                    }
                    continue;
                } else if !logged_out && (logout_alerted || forensics_captured) {
                    logout_alerted = false;
                    forensics_captured = false;
                    coord.log("✅ 微信已恢复登录状态，自动恢复发送与主动搭话");
                }

                let sync_interval = if is_night { 1800.0 } else { 300.0 };
                if now - last_sync >= sync_interval {
                    last_sync = now;
                    coord.sync_group_activity_from_db();
                }

                let proactive_cfg = coord.config_mgr.get_value("group_chat", "proactive_chat");
                let enabled = proactive_cfg
                    .as_ref()
                    .and_then(|v| v.get("enabled").and_then(|b| b.as_bool()))
                    .unwrap_or(false);
                if !enabled || is_night {
                    continue;
                }

                let interval_min = proactive_cfg
                    .as_ref()
                    .and_then(|v| v.get("interval_minutes").and_then(|n| n.as_f64()))
                    .unwrap_or(30.0)
                    .max(1.0);
                let base_interval = interval_min * 60.0;

                let snapshot: Vec<(String, GroupActivity)> = {
                    let gmap = coord.group_chat_activity.lock().unwrap();
                    gmap.iter().map(|(k, v)| (k.clone(), v.clone())).collect()
                };

                let mut triggered: Option<(String, String)> = None;
                for (chat_id, act) in snapshot {
                    if !coord
                        .rule_engine
                        .is_group_whitelisted(&chat_id, &act.chat_name)
                        || coord.rule_engine.is_blocked(&act.chat_name, "", &chat_id, "")
                    {
                        coord.group_chat_activity.lock().unwrap().remove(&chat_id);
                        continue;
                    }
                    let jitter = {
                        let mut jmap = coord.proactive_jitter.lock().unwrap();
                        *jmap
                            .entry(chat_id.clone())
                            .or_insert_with(|| rand::thread_rng().gen_range(0.85..=1.25))
                    };
                    let effective_interval = (base_interval * jitter).max(60.0);
                    let has_recent = if act.last_msg_time > 0.0 {
                        (now - act.last_msg_time) <= 86400.0
                    } else {
                        false
                    };
                    let time_ready = (now - act.last_reply_time) >= effective_interval;
                    let not_monologue = !act.last_is_self || act.unread_count >= 1;
                    if has_recent && time_ready && not_monologue {
                        {
                            let mut jmap = coord.proactive_jitter.lock().unwrap();
                            jmap.insert(
                                chat_id.clone(),
                                rand::thread_rng().gen_range(0.85..=1.25),
                            );
                        }
                        if let Some(entry) = coord.group_chat_activity.lock().unwrap().get_mut(&chat_id) {
                            entry.last_reply_time = now;
                            entry.unread_count = 0;
                            entry.last_is_self = true;
                        }
                        triggered = Some((chat_id, act.chat_name));
                        break;
                    }
                }

                if let Some((chat_id, chat_name)) = triggered {
                    coord.log(&format!("💬 [主动搭话] 触发群聊闲时插话 [{}]", chat_name));
                    let ctx_limit = coord
                        .config_mgr
                        .get_i64("group_chat", "context_history_count", 6)
                        .clamp(1, 30) as usize;
                    let (ctx_lines, ctx_media_msgs) =
                        coord
                            .wechat_worker
                            .get_recent_context_with_media(&chat_id, ctx_limit, false);
                    let dummy_msg = WeChatMessage {
                        username: chat_id.clone(),
                        sender_username: String::new(),
                        local_id: 0,
                        local_type: 1,
                        content: String::new(),
                        raw_content: String::new(),
                        create_time: now,
                        sort_seq: 0,
                        server_id: String::new(),
                        status: 0,
                        origin_source: 0,
                        packed_info_data: Vec::new(),
                    };
                    let vision_images = coord.collect_vision_images_for_turn(
                        &chat_id,
                        "",
                        &dummy_msg,
                        "",
                        false,
                        false,
                        None,
                        &ctx_media_msgs,
                        true,
                        true,
                        "",
                    );
                    if !vision_images.is_empty() {
                        coord.log(&format!(
                            "👁️ [主动搭话·按需识图] 已提取 {} 张上下文图片供 AI 参考",
                            vision_images.len()
                        ));
                    }
                    let conv_id = coord.session_mgr.get_conversation_id(&chat_id);
                    let prompt = coord.prompt_assembler.assemble(
                        "（群聊闲时主动搭话：请结合上方近期群聊记录和附图自然插一句有趣的话，1-2短句即可，不要显得突兀）",
                        "群聊氛围",
                        "",
                        &chat_name,
                        true,
                        false,
                        false,
                        Some(&ctx_lines),
                        None,
                        &vision_images,
                        conv_id.is_none(),
                        Some(&chat_id),
                    );
                    coord.execute_ai_and_dispatch(
                        &chat_id,
                        &chat_name,
                        true,
                        "",
                        "群聊",
                        conv_id.as_deref(),
                        &prompt,
                    );
                }
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_process_single_message_ignored_does_not_deadlock() {
        let _guard = runtime_paths::TEST_DATA_DIR_LOCK
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let tmp = tempfile::tempdir().unwrap();
        let p = tmp.path().to_string_lossy().to_string();
        runtime_paths::set_data_dir_override(Some(&p));

        let coord = BridgeCoordinator::new();
        coord.config_mgr.set_value(
            "group_chat",
            "active_groups",
            serde_json::json!(["test_grp@chatroom"]),
            false,
        );

        let emitted = Arc::new(Mutex::new(Vec::<u64>::new()));
        let emitted_cb = emitted.clone();
        coord.set_emitters(
            Arc::new(|_| {}),
            Arc::new(move |st| {
                emitted_cb.lock().unwrap().push(st.stats.ignored_count);
            }),
            Arc::new(|_| {}),
        );

        for (idx, body) in ["wxid_sender1:\n太惊人了", "wxid_sender2:\n第二条消息"]
            .iter()
            .enumerate()
        {
            coord.process_single_message(WeChatMessage {
                username: "test_grp@chatroom".to_string(),
                sender_username: String::new(),
                local_id: (idx + 1) as i64,
                local_type: 1,
                content: (*body).to_string(),
                raw_content: (*body).to_string(),
                create_time: now_ts(),
                sort_seq: (idx + 1) as i64,
                server_id: format!("srv_{}", idx + 1),
                status: 3,
                origin_source: 2,
                packed_info_data: Vec::new(),
            });
        }

        let st = coord.get_status();
        assert_eq!(st.stats.ignored_count, 2);
        assert_eq!(*emitted.lock().unwrap(), vec![1, 2]);
        runtime_paths::set_data_dir_override(None);
    }

    #[test]
    fn test_repeat_buster_skips_media_placeholders_and_visual_intent() {
        assert!(BridgeCoordinator::is_media_placeholder_text("[动画表情]"));
        assert!(BridgeCoordinator::is_media_placeholder_text("[图片]"));
        assert!(BridgeCoordinator::is_media_placeholder_text("[聊天记录: 群聊]"));
        assert!(!BridgeCoordinator::is_media_placeholder_text("又发你那个扫泰迪"));

        assert!(!BridgeCoordinator::has_visual_intent("想我了吗小皇"));
        assert!(!BridgeCoordinator::has_visual_intent("今晚吃啥"));
        assert!(BridgeCoordinator::has_visual_intent("小皇看看这张图啥意思"));
        assert!(BridgeCoordinator::has_visual_intent("刚刚那个表情包太搞了"));
    }

    #[test]
    fn test_quoted_image_failure_does_not_fallback_to_unrelated_emoji() {
        let _guard = runtime_paths::TEST_DATA_DIR_LOCK
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let tmp = tempfile::tempdir().unwrap();
        let p = tmp.path().to_string_lossy().to_string();
        runtime_paths::set_data_dir_override(Some(&p));

        assert!(!BridgeCoordinator::should_fallback_to_context_media(false, true, true));
        assert!(BridgeCoordinator::should_fallback_to_context_media(false, true, false));
        assert!(BridgeCoordinator::should_fallback_to_context_media(true, false, false));

        let coord = BridgeCoordinator::new();
        let qi = parsers::QuoteInfo {
            title: "让你品鉴一下图中的车牌".to_string(),
            ref_type: "3".to_string(),
            ref_svrid: "999999999".to_string(),
            ref_fromusr: "wxid_north".to_string(),
            ref_chatusr: "47306937811@chatroom".to_string(),
            ref_display: "苏漠北".to_string(),
            ref_content: "[图片]".to_string(),
            ref_createtime: "1796792000".to_string(),
        };
        let cur_msg = WeChatMessage {
            username: "47306937811@chatroom".to_string(),
            sender_username: String::new(),
            local_id: 2900,
            local_type: 49,
            content: "让你品鉴一下图中的车牌".to_string(),
            raw_content: String::new(),
            create_time: 1796792061.0,
            sort_seq: 1796792061000,
            server_id: "2900001".to_string(),
            status: 3,
            origin_source: 2,
            packed_info_data: Vec::new(),
        };
        let unrelated_ctx_emoji = WeChatMessage {
            username: "47306937811@chatroom".to_string(),
            sender_username: "wxid_other".to_string(),
            local_id: 2899,
            local_type: 47,
            content: "[动画表情]".to_string(),
            raw_content: "<msg><emoji md5=\"d6c1cf665a8900001111222233334444\" /></msg>".to_string(),
            create_time: 1796792050.0,
            sort_seq: 1796792050000,
            server_id: "2899001".to_string(),
            status: 3,
            origin_source: 2,
            packed_info_data: Vec::new(),
        };

        let images = coord.collect_vision_images_for_turn(
            "47306937811@chatroom",
            "wxid_sender",
            &cur_msg,
            "",
            false,
            false,
            Some(&qi),
            &[unrelated_ctx_emoji],
            true,
            false,
            "让你品鉴一下图中的车牌",
        );
        assert!(
            images.is_empty(),
            "failed quoted [图片] must not fall back to unrelated context emoji"
        );

        runtime_paths::set_data_dir_override(None);
    }
}
