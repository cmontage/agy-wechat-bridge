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
use chrono::Local;
use rand::seq::SliceRandom;
use rand::Rng;
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, VecDeque};
use std::fs::{self, OpenOptions};
use std::io::Write;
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
    pub stats: Arc<Mutex<BridgeStats>>,
    pub logs_buffer: Arc<Mutex<VecDeque<String>>>,
    pub messages_buffer: Arc<Mutex<VecDeque<MessageLogItem>>>,
    msg_tx: Arc<Mutex<Option<Sender<WeChatMessage>>>>,
    repeat_tracker: Arc<Mutex<HashMap<String, RepeatState>>>,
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
        self.agy_driver.update_settings(&cli, to);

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

        let is_mock = *self.agy_driver.mock_mode.lock().unwrap();
        if !is_mock {
            let (cli_ok, cli_msg) = self.agy_driver.check_cli_available();
            if !cli_ok {
                self.log(&format!(
                    "⚠️ {}（微信消息监听已启动，但 AI 自动回复将无法生效）",
                    cli_msg
                ));
            } else {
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
        let disp_content = if images.is_empty() {
            text.to_string()
        } else {
            format!("{} [附图 {}张]", text, images.len())
                .trim()
                .to_string()
        };
        if dry_run {
            self.log(&format!("🧪 [试运行模式] 拦截发送给 [{}]: {}", chat_name, disp_content));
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
            let ref_desc = match qi.ref_type.as_str() {
                "47" => "[动画表情]".to_string(),
                "3" => "[图片]".to_string(),
                _ => parsers::clean_message_text(&qi.ref_content),
            };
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
        } else {
            parsers::clean_message_text(&body_content)
        };

        if clean_content.is_empty() || msg.local_type == 10000 {
            return;
        }

        let is_self_from_me = is_self_sent
            || (!my_wxid.is_empty() && sender_id == my_wxid);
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

        let is_master = self
            .rule_engine
            .is_master(&sender_id, &sender_name, &global_sender_name);

        // Master "标记【xx】" command
        let tag_cmd_re = Regex::new(r"标记【([^】]{1,30})】").unwrap();
        if is_master {
            if let Some(cap) = tag_cmd_re.captures(&clean_content) {
                let tag_name = cap[1].trim();
                if let Some(ref qi) = quote_info {
                    if qi.ref_type == "47" {
                        if let Some(img_p) = parsers::extract_quoted_emoji(&qi.ref_content) {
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
                            self.dispatch_reply(
                                &username,
                                &chat_name,
                                &format!("记住了，以后发【{}】就回这个表情包。", tag_name),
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

        // Repeat Buster on group chats
        let rb_enabled = self
            .config_mgr
            .get_value("group_chat", "repeat_buster")
            .and_then(|v| v.get("enabled").and_then(|b| b.as_bool()))
            .unwrap_or(true);
        if is_group && rb_enabled {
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
            let mut st = self.stats.lock().unwrap();
            st.ignored_count += 1;
            self.emit_status();
            return;
        }

        let conv_id = self.session_mgr.get_conversation_id(&username);
        let is_first_turn = conv_id.is_none();
        let ctx_lines = if is_group {
            let lim = self
                .config_mgr
                .get_i64("group_chat", "context_history_count", 6)
                .clamp(1, 30) as usize;
            Some(self.wechat_worker.get_group_recent_context(&username, lim, true))
        } else {
            None
        };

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
            None,
            is_first_turn,
            Some(&username),
        );

        let model = self.config_mgr.get_str("agy", "model", "");
        let effort = self.config_mgr.get_str("agy", "effort", "");
        let mode = self.config_mgr.get_str("agy", "mode", "");
        let skip_perm = self.config_mgr.get_bool("agy", "skip_permissions", true);
        let extra = self.config_mgr.get_str("agy", "extra_args", "");

        self.log(&format!("🤖 正在调用 Antigravity AI 生成回复 [{}]...", username));
        let res = self.agy_driver.execute_prompt(
            &prompt,
            conv_id.as_deref(),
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
            conv_id.as_deref()
        };
        self.session_mgr.record_activity(
            &username,
            &chat_name,
            if is_group { "group" } else { "private" },
            new_cid,
        );
        self.session_mgr.increment_conv_turns(&username);

        let no_tags = self
            .cognitive
            .parse_and_process_tags(&res.reply, &username, &sender_id, &sender_name);
        let (clean_text, images) = self.meme_mgr.process_reply_text(&no_tags);
        if clean_text.is_empty() && images.is_empty() {
            return;
        }
        self.dispatch_reply(&username, &chat_name, &clean_text, &images);
    }
}
