import { invoke } from "@tauri-apps/api/core";

export interface ActionResult {
  ok: boolean;
  message: string;
}

export interface ExtractKeyResult {
  ok: boolean;
  needs_restart: boolean;
  message: string;
}

export interface PlatformInfo {
  os_name: string;
  arch: string;
  distro_id: string;
  distro_pretty: string;
  display_server: string;
  tools: Record<string, boolean>;
  has_tray_caveat: boolean;
}

export interface RuntimePathsInfo {
  data_dir: string;
  diary_dir: string;
  memes_dir: string;
  gemini_path: string;
}

export interface BridgeStats {
  received_count: number;
  processed_count: number;
  replied_count: number;
  ignored_count: number;
  start_time: number;
}

export interface BridgeStatus {
  is_running: boolean;
  wechat_connected: boolean;
  wechat_listening: boolean;
  my_wxid: string;
  my_nickname: string;
  dry_run: boolean;
  stats: BridgeStats;
}

export interface MessageLogItem {
  time: string;
  direction: string;
  chat: string;
  sender: string;
  content: string;
  dry_run: boolean;
}

export interface PersonaPreset {
  name: string;
  description: string;
  prompt: string;
}

export interface SessionEntry {
  chat_id: string;
  chat_name: string;
  chat_type: string;
  conversation_id: string;
  created_at: number;
  last_active_at: number;
  message_count: number;
  conv_turns: number;
}

export interface UserProfile {
  user_id: string;
  nickname: string;
  tags: string[];
  updated_at: number;
}

export interface MemoryEntry {
  id: number;
  chat_id: string;
  content: string;
  category: string;
  importance: number;
  is_active: number;
  created_at: number;
}

export interface TodoEntry {
  id: number;
  chat_id: string;
  task_text: string;
  status: string;
  created_at: number;
  completed_at: number | null;
}

export interface ChatItem {
  id: string;
  name: string;
  nickname: string;
  remark: string;
  member_count: number;
  type: string;
}

export interface AgyResponse {
  success: boolean;
  response: string;
  reply: string;
  conversation_id: string;
  error: string;
  duration: number;
  cot_leaked: boolean;
}

export const api = {
  getRuntimePathsInfo: () => invoke<RuntimePathsInfo>("get_runtime_paths_info"),
  getPlatformInfo: () => invoke<PlatformInfo>("get_platform_info"),
  getBridgeStatus: () => invoke<BridgeStatus>("get_bridge_status"),
  getLogs: () => invoke<string[]>("get_logs"),
  getMessagesHistory: () => invoke<MessageLogItem[]>("get_messages_history"),
  startBridge: () => invoke<ActionResult>("start_bridge"),
  stopBridge: () => invoke<ActionResult>("stop_bridge"),
  getConfig: () => invoke<Record<string, any>>("get_config"),
  setConfigValue: (section: string, key: string, value: unknown) =>
    invoke<ActionResult>("set_config_value", { section, key, value }),
  updateConfigSection: (section: string, values: Record<string, unknown>) =>
    invoke<ActionResult>("update_config_section", { section, values }),
  getPersonas: () => invoke<Record<string, PersonaPreset>>("get_personas"),
  getSessions: () => invoke<SessionEntry[]>("get_sessions"),
  resetSession: (chatId: string) => invoke<ActionResult>("reset_session", { chatId }),
  bindSession: (chatId: string, conversationId: string) =>
    invoke<ActionResult>("bind_session", { chatId, conversationId }),
  deleteSession: (chatId: string) => invoke<ActionResult>("delete_session", { chatId }),
  listProfiles: () => invoke<UserProfile[]>("list_profiles"),
  saveProfile: (userId: string, nickname: string, tags: string[]) =>
    invoke<ActionResult>("save_profile", { userId, nickname, tags }),
  deleteProfile: (userId: string) => invoke<ActionResult>("delete_profile", { userId }),
  listMemories: () => invoke<MemoryEntry[]>("list_memories"),
  saveMemory: (
    id: number | null,
    chatId: string,
    content: string,
    category: string,
    importance: number
  ) => invoke<ActionResult>("save_memory", { id, chatId, content, category, importance }),
  deleteMemory: (id: number) => invoke<ActionResult>("delete_memory", { id }),
  listTodos: () => invoke<TodoEntry[]>("list_todos"),
  saveTodo: (id: number | null, chatId: string, taskText: string, status: string) =>
    invoke<ActionResult>("save_todo", { id, chatId, taskText, status }),
  deleteTodo: (id: number) => invoke<ActionResult>("delete_todo", { id }),
  listWechatChats: () => invoke<ChatItem[]>("list_wechat_chats"),
  runEnvCheck: () => invoke<string[]>("run_env_check"),
  testSendWechat: (target: string, content: string) =>
    invoke<ActionResult>("test_send_wechat", { target, content }),
  testMemeQuery: (query: string) =>
    invoke<{ matched_path: string | null; emotions: string[] }>("test_meme_query", { query }),
  getMemeEmotions: () => invoke<string[]>("get_meme_emotions"),
  testAgyCli: (prompt: string) => invoke<AgyResponse>("test_agy_cli", { prompt }),
  importSqlcipherKeys: (rawText: string) =>
    invoke<ActionResult>("import_sqlcipher_keys", { rawText }),
  extractSqlcipherKeys: (allowRestartWechat = false) =>
    invoke<ExtractKeyResult>("extract_sqlcipher_keys", { allowRestartWechat }),
  restartWechatClean: () => invoke<ActionResult>("restart_wechat_clean"),
};

export async function copyTextSafe(text: string): Promise<boolean> {
  if (!text) return false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fallback for WebKitGTK / non-secure contexts
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}
