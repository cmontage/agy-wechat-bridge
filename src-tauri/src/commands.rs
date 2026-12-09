use crate::bridge::sqlcipher::ChatItem;
use crate::core::agy_driver::AgyResponse;
use crate::core::cognitive_engine::{MemoryEntry, TodoEntry, UserProfile};
use crate::core::config_manager::PersonasMap;
use crate::core::coordinator::{BridgeCoordinator, BridgeStatus, MessageLogItem};
use crate::core::platform_detect::{detect_platform, PlatformInfo};
use crate::core::runtime_paths;
use crate::core::session_manager::SessionEntry;
use serde::Serialize;
use serde_json::Value;

pub struct AppState {
    pub coordinator: BridgeCoordinator,
}

#[derive(Serialize)]
pub struct ActionResult {
    pub ok: bool,
    pub message: String,
}

#[derive(Serialize)]
pub struct ExtractKeyResult {
    pub ok: bool,
    pub needs_restart: bool,
    pub message: String,
}

#[derive(Serialize)]
pub struct RuntimePathsInfo {
    pub data_dir: String,
    pub diary_dir: String,
    pub memes_dir: String,
    pub gemini_path: String,
}

#[tauri::command]
pub fn get_runtime_paths_info() -> RuntimePathsInfo {
    RuntimePathsInfo {
        data_dir: runtime_paths::get_data_dir().to_string_lossy().to_string(),
        diary_dir: runtime_paths::get_diary_dir().to_string_lossy().to_string(),
        memes_dir: runtime_paths::get_memes_dir().to_string_lossy().to_string(),
        gemini_path: runtime_paths::get_gemini_path().to_string_lossy().to_string(),
    }
}

#[tauri::command]
pub fn get_platform_info() -> PlatformInfo {
    detect_platform()
}

#[tauri::command]
pub fn get_bridge_status(state: tauri::State<'_, AppState>) -> BridgeStatus {
    state.coordinator.get_status()
}

#[tauri::command]
pub fn get_logs(state: tauri::State<'_, AppState>) -> Vec<String> {
    state.coordinator.logs_buffer.lock().unwrap().iter().cloned().collect()
}

#[tauri::command]
pub fn get_messages_history(state: tauri::State<'_, AppState>) -> Vec<MessageLogItem> {
    state.coordinator.messages_buffer.lock().unwrap().iter().cloned().collect()
}

#[tauri::command]
pub async fn start_bridge(state: tauri::State<'_, AppState>) -> Result<ActionResult, String> {
    let coord = state.coordinator.clone();
    tokio::task::spawn_blocking(move || {
        let (ok, message) = coord.start_bridge();
        ActionResult { ok, message }
    })
    .await
    .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn stop_bridge(state: tauri::State<'_, AppState>) -> Result<ActionResult, String> {
    let coord = state.coordinator.clone();
    tokio::task::spawn_blocking(move || {
        coord.stop_bridge();
        ActionResult {
            ok: true,
            message: "桥接服务已停止".to_string(),
        }
    })
    .await
    .map_err(|e| e.to_string())
}

#[tauri::command]
pub fn get_config(state: tauri::State<'_, AppState>) -> Value {
    state.coordinator.config_mgr.get_all()
}

fn sync_agy_driver_if_needed(coord: &BridgeCoordinator, section: &str) {
    if section == "agy" {
        let cli = coord.config_mgr.get_str("agy", "cli_path", "agy");
        let timeout = coord.config_mgr.get_i64("agy", "timeout_seconds", 60).max(10) as u64;
        let proxy = coord.config_mgr.get_str("agy", "proxy", "");
        coord.agy_driver.update_settings(&cli, timeout, &proxy);
    }
}

#[tauri::command]
pub async fn set_config_value(
    state: tauri::State<'_, AppState>,
    section: String,
    key: String,
    value: Value,
) -> Result<ActionResult, String> {
    let coord = state.coordinator.clone();
    tokio::task::spawn_blocking(move || {
        coord.config_mgr.set_value(&section, &key, value, true);
        sync_agy_driver_if_needed(&coord, &section);
        coord.emit_status();
        ActionResult {
            ok: true,
            message: "已保存".to_string(),
        }
    })
    .await
    .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn update_config_section(
    state: tauri::State<'_, AppState>,
    section: String,
    values: serde_json::Map<String, Value>,
) -> Result<ActionResult, String> {
    let coord = state.coordinator.clone();
    tokio::task::spawn_blocking(move || {
        coord.config_mgr.update_section(&section, values, true);
        sync_agy_driver_if_needed(&coord, &section);
        if section == "memes" {
            coord.meme_mgr.reload();
        }
        coord.emit_status();
        ActionResult {
            ok: true,
            message: "配置已保存".to_string(),
        }
    })
    .await
    .map_err(|e| e.to_string())
}

#[tauri::command]
pub fn get_personas(state: tauri::State<'_, AppState>) -> PersonasMap {
    state.coordinator.config_mgr.get_personas()
}

#[tauri::command]
pub fn get_sessions(state: tauri::State<'_, AppState>) -> Vec<SessionEntry> {
    state.coordinator.session_mgr.get_all_sessions()
}

#[tauri::command]
pub fn reset_session(state: tauri::State<'_, AppState>, chat_id: String) -> ActionResult {
    state.coordinator.session_mgr.reset_conversation(&chat_id);
    ActionResult {
        ok: true,
        message: "已清空会话记忆".to_string(),
    }
}

#[tauri::command]
pub fn bind_session(
    state: tauri::State<'_, AppState>,
    chat_id: String,
    conversation_id: String,
) -> ActionResult {
    state
        .coordinator
        .session_mgr
        .set_conversation_id(&chat_id, &conversation_id);
    ActionResult {
        ok: true,
        message: "绑定更新成功".to_string(),
    }
}

#[tauri::command]
pub fn delete_session(state: tauri::State<'_, AppState>, chat_id: String) -> ActionResult {
    state.coordinator.session_mgr.delete_session(&chat_id);
    ActionResult {
        ok: true,
        message: "已删除会话记录".to_string(),
    }
}

#[tauri::command]
pub fn list_profiles(state: tauri::State<'_, AppState>) -> Vec<UserProfile> {
    state.coordinator.cognitive.list_profiles()
}

#[tauri::command]
pub fn save_profile(
    state: tauri::State<'_, AppState>,
    user_id: String,
    nickname: String,
    tags: Vec<String>,
) -> ActionResult {
    let ok = state.coordinator.cognitive.save_profile(&user_id, &nickname, tags);
    ActionResult {
        ok,
        message: if ok { "画像已保存" } else { "保存失败" }.to_string(),
    }
}

#[tauri::command]
pub fn delete_profile(state: tauri::State<'_, AppState>, user_id: String) -> ActionResult {
    state.coordinator.cognitive.delete_profile(&user_id);
    ActionResult {
        ok: true,
        message: "已删除".to_string(),
    }
}

#[tauri::command]
pub fn list_memories(state: tauri::State<'_, AppState>) -> Vec<MemoryEntry> {
    state.coordinator.cognitive.get_memories(None, 200)
}

#[tauri::command]
pub fn save_memory(
    state: tauri::State<'_, AppState>,
    id: Option<i64>,
    chat_id: String,
    content: String,
    category: String,
    importance: i64,
) -> ActionResult {
    let ok = if let Some(mid) = id {
        state
            .coordinator
            .cognitive
            .update_memory(mid, &content, &category, importance, &chat_id)
    } else {
        state
            .coordinator
            .cognitive
            .add_memory(&chat_id, &content, &category, importance)
            > 0
    };
    ActionResult {
        ok,
        message: if ok { "记忆已保存" } else { "保存失败" }.to_string(),
    }
}

#[tauri::command]
pub fn delete_memory(state: tauri::State<'_, AppState>, id: i64) -> ActionResult {
    state.coordinator.cognitive.delete_memory(id);
    ActionResult {
        ok: true,
        message: "已删除".to_string(),
    }
}

#[tauri::command]
pub fn list_todos(state: tauri::State<'_, AppState>) -> Vec<TodoEntry> {
    state.coordinator.cognitive.get_todos(None, None)
}

#[tauri::command]
pub fn save_todo(
    state: tauri::State<'_, AppState>,
    id: Option<i64>,
    chat_id: String,
    task_text: String,
    status: String,
) -> ActionResult {
    let ok = if let Some(tid) = id {
        state
            .coordinator
            .cognitive
            .update_todo(tid, &task_text, &status, &chat_id)
    } else {
        state.coordinator.cognitive.add_todo(&chat_id, &task_text) > 0
    };
    ActionResult {
        ok,
        message: if ok { "待办已保存" } else { "保存失败" }.to_string(),
    }
}

#[tauri::command]
pub fn delete_todo(state: tauri::State<'_, AppState>, id: i64) -> ActionResult {
    state.coordinator.cognitive.delete_todo(id);
    ActionResult {
        ok: true,
        message: "已删除".to_string(),
    }
}

#[tauri::command]
pub async fn list_wechat_chats(state: tauri::State<'_, AppState>) -> Result<Vec<ChatItem>, String> {
    let coord = state.coordinator.clone();
    tokio::task::spawn_blocking(move || coord.wechat_worker.get_all_available_chats())
        .await
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn run_env_check(state: tauri::State<'_, AppState>) -> Result<Vec<String>, String> {
    let coord = state.coordinator.clone();
    tokio::task::spawn_blocking(move || {
        let mut lines = coord.wechat_worker.diagnose_environment();
        let (agy_ok, agy_msg) = coord.agy_driver.test_cli();
        lines.push(format!("{} {}", if agy_ok { "✔" } else { "✘" }, agy_msg));
        lines
    })
    .await
    .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn test_send_wechat(
    state: tauri::State<'_, AppState>,
    target: String,
    content: String,
) -> Result<ActionResult, String> {
    let coord = state.coordinator.clone();
    tokio::task::spawn_blocking(move || {
        let (ok, err) = coord.wechat_worker.send_message(&target, &content, &[]);
        ActionResult {
            ok,
            message: if ok {
                format!("测试消息已成功发送至 [{}]", target)
            } else {
                err
            },
        }
    })
    .await
    .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn test_meme_query(
    state: tauri::State<'_, AppState>,
    query: String,
) -> Result<serde_json::Value, String> {
    let coord = state.coordinator.clone();
    tokio::task::spawn_blocking(move || {
        coord.meme_mgr.reload();
        let emotions = coord.meme_mgr.get_available_emotions();
        let matched = coord.meme_mgr.match_meme(&query);
        serde_json::json!({
            "matched_path": matched,
            "emotions": emotions,
        })
    })
    .await
    .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn get_meme_emotions(state: tauri::State<'_, AppState>) -> Result<Vec<String>, String> {
    let coord = state.coordinator.clone();
    tokio::task::spawn_blocking(move || coord.meme_mgr.get_available_emotions())
        .await
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn test_agy_cli(
    state: tauri::State<'_, AppState>,
    prompt: String,
) -> Result<AgyResponse, String> {
    let coord = state.coordinator.clone();
    tokio::task::spawn_blocking(move || {
        let cli = coord.config_mgr.get_str("agy", "cli_path", "agy");
        let to = coord.config_mgr.get_i64("agy", "timeout_seconds", 60).max(10) as u64;
        let proxy = coord.config_mgr.get_str("agy", "proxy", "");
        coord.agy_driver.update_settings(&cli, to, &proxy);
        let model = coord.config_mgr.get_str("agy", "model", "");
        let effort = coord.config_mgr.get_str("agy", "effort", "");
        let skip_perm = coord.config_mgr.get_bool("agy", "skip_permissions", true);
        let extra = coord.config_mgr.get_str("agy", "extra_args", "");
        coord.agy_driver.execute_prompt(
            &prompt,
            None,
            if model.is_empty() { None } else { Some(&model) },
            if effort.is_empty() { None } else { Some(&effort) },
            None,
            skip_perm,
            if extra.is_empty() { None } else { Some(&extra) },
        )
    })
    .await
    .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn import_sqlcipher_keys(
    state: tauri::State<'_, AppState>,
    raw_text: String,
) -> Result<ActionResult, String> {
    let coord = state.coordinator.clone();
    tokio::task::spawn_blocking(move || {
        let (ok, message) = coord.wechat_worker.import_sqlcipher_keys(&raw_text);
        ActionResult { ok, message }
    })
    .await
    .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn extract_sqlcipher_keys(
    state: tauri::State<'_, AppState>,
    allow_restart_wechat: Option<bool>,
) -> Result<ExtractKeyResult, String> {
    let coord = state.coordinator.clone();
    let allow_restart = allow_restart_wechat.unwrap_or(false);
    tokio::task::spawn_blocking(move || {
        let (ok, needs_restart, message) =
            coord.wechat_worker.extract_sqlcipher_keys(allow_restart);
        ExtractKeyResult {
            ok,
            needs_restart,
            message,
        }
    })
    .await
    .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn restart_wechat_clean(state: tauri::State<'_, AppState>) -> Result<ActionResult, String> {
    let coord = state.coordinator.clone();
    tokio::task::spawn_blocking(move || {
        let was_running = coord
            .is_running
            .load(std::sync::atomic::Ordering::Relaxed);
        if was_running {
            coord.log("🔄 正在执行纯净重启微信，已自动停止桥接服务；待微信重新登录后请重新点击「启动桥接」恢复监听。");
            coord.stop_bridge();
        }
        let (ok, mut message) = coord.wechat_worker.restart_wechat_clean();
        coord.emit_status();
        if was_running && ok {
            message.push_str("（桥接服务已同步停止，请在微信登录完成后重新启动桥接）");
        }
        ActionResult { ok, message }
    })
    .await
    .map_err(|e| e.to_string())
}
