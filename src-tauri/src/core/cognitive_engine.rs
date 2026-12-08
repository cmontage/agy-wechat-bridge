use crate::core::agy_driver::strip_leaked_thinking;
use crate::core::runtime_paths;
use once_cell::sync::Lazy;
use regex::Regex;
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

static PROFILE_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"\[(?:profile|画像)[:：]\s*([^\]]+)\]").unwrap());
static MEMORY_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"\[(?:memory|记忆)[:：]\s*([^\]]+)\]").unwrap());
static TODO_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"\[(?:todo|待办)[:：]\s*([^\]]+)\]").unwrap());
static ANY_TAG_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"\[(?:profile|画像|memory|记忆|todo|待办)[:：]\s*[^\]]+\]").unwrap()
});

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UserProfile {
    pub user_id: String,
    pub nickname: String,
    pub tags: Vec<String>,
    pub updated_at: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MemoryEntry {
    pub id: i64,
    pub chat_id: String,
    pub content: String,
    pub category: String,
    pub importance: i64,
    pub is_active: i64,
    pub created_at: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TodoEntry {
    pub id: i64,
    pub chat_id: String,
    pub task_text: String,
    pub status: String,
    pub created_at: f64,
    pub completed_at: Option<f64>,
}

fn now_ts() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[derive(Clone)]
pub struct CognitiveEngine {
    db_path: PathBuf,
    lock: Arc<Mutex<()>>,
}

impl CognitiveEngine {
    pub fn load_default() -> Self {
        Self::new(runtime_paths::get_cognitive_db_path())
    }

    pub fn new(db_path: PathBuf) -> Self {
        if let Some(parent) = db_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let eng = Self {
            db_path,
            lock: Arc::new(Mutex::new(())),
        };
        eng.init_db();
        eng
    }

    fn conn(&self) -> rusqlite::Result<Connection> {
        let c = Connection::open(&self.db_path)?;
        let _ = c.execute_batch("PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;");
        Ok(c)
    }

    fn init_db(&self) {
        let _g = self.lock.lock().unwrap();
        if let Ok(c) = self.conn() {
            let _ = c.execute_batch(
                "CREATE TABLE IF NOT EXISTS user_profiles (
                    user_id TEXT PRIMARY KEY,
                    nickname TEXT,
                    tags_json TEXT,
                    updated_at REAL
                );
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id TEXT NOT NULL,
                    content TEXT NOT NULL,
                    category TEXT DEFAULT 'general',
                    importance INTEGER DEFAULT 3,
                    is_active INTEGER DEFAULT 1,
                    created_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_memories_chat ON memories(chat_id, is_active);
                CREATE TABLE IF NOT EXISTS todos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id TEXT NOT NULL,
                    task_text TEXT NOT NULL,
                    status TEXT DEFAULT 'pending',
                    created_at REAL,
                    completed_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_todos_chat_status ON todos(chat_id, status);",
            );
        }
    }

    // ------------------ User Profiles ------------------

    pub fn get_profile(&self, user_id: &str) -> Option<UserProfile> {
        let _g = self.lock.lock().unwrap();
        let c = self.conn().ok()?;
        let row: Option<(String, Option<String>, Option<String>, Option<f64>)> = c
            .query_row(
                "SELECT user_id, nickname, tags_json, updated_at FROM user_profiles WHERE user_id = ?",
                [user_id],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
            )
            .optional()
            .ok()?;

        row.map(|(uid, nick, tags_json, updated_at)| {
            let tags: Vec<String> = tags_json
                .as_deref()
                .and_then(|s| serde_json::from_str(s).ok())
                .unwrap_or_default();
            UserProfile {
                user_id: uid,
                nickname: nick.unwrap_or_default(),
                tags,
                updated_at: updated_at.unwrap_or(0.0),
            }
        })
    }

    pub fn list_profiles(&self) -> Vec<UserProfile> {
        let _g = self.lock.lock().unwrap();
        let c = match self.conn() {
            Ok(c) => c,
            Err(_) => return vec![],
        };
        let mut stmt = match c.prepare(
            "SELECT user_id, nickname, tags_json, updated_at FROM user_profiles ORDER BY updated_at DESC",
        ) {
            Ok(s) => s,
            Err(_) => return vec![],
        };
        stmt.query_map([], |r| {
            let tags_json: Option<String> = r.get(2)?;
            let tags: Vec<String> = tags_json
                .as_deref()
                .and_then(|s| serde_json::from_str(s).ok())
                .unwrap_or_default();
            Ok(UserProfile {
                user_id: r.get(0)?,
                nickname: r.get::<_, Option<String>>(1)?.unwrap_or_default(),
                tags,
                updated_at: r.get::<_, Option<f64>>(3)?.unwrap_or(0.0),
            })
        })
        .map(|it| it.flatten().collect())
        .unwrap_or_default()
    }

    pub fn upsert_profile_tag(&self, user_id: &str, nickname: &str, new_tag: &str) {
        let tag = new_tag.trim();
        if user_id.trim().is_empty() || tag.is_empty() {
            return;
        }
        let _g = self.lock.lock().unwrap();
        if let Ok(c) = self.conn() {
            let existing: Option<(Option<String>, Option<String>)> = c
                .query_row(
                    "SELECT tags_json, nickname FROM user_profiles WHERE user_id = ?",
                    [user_id],
                    |r| Ok((r.get(0)?, r.get(1)?)),
                )
                .optional()
                .ok()
                .flatten();

            let mut tags: Vec<String> = existing
                .as_ref()
                .and_then(|(tj, _)| tj.as_deref())
                .and_then(|s| serde_json::from_str(s).ok())
                .unwrap_or_default();

            if !tags.iter().any(|t| t == tag) {
                tags.push(tag.to_string());
                if tags.len() > 20 {
                    let drop_n = tags.len() - 20;
                    tags.drain(0..drop_n);
                }
            }
            let final_nick = if !nickname.trim().is_empty() {
                nickname.trim().to_string()
            } else {
                existing.and_then(|(_, n)| n).unwrap_or_default()
            };
            let tags_json = serde_json::to_string(&tags).unwrap_or_else(|_| "[]".into());
            let _ = c.execute(
                "INSERT INTO user_profiles (user_id, nickname, tags_json, updated_at)
                 VALUES (?1, ?2, ?3, ?4)
                 ON CONFLICT(user_id) DO UPDATE SET
                    nickname = COALESCE(NULLIF(?2, ''), nickname),
                    tags_json = ?3,
                    updated_at = ?4",
                params![user_id, final_nick, tags_json, now_ts()],
            );
        }
    }

    pub fn save_profile(&self, user_id: &str, nickname: &str, tags: Vec<String>) -> bool {
        if user_id.trim().is_empty() {
            return false;
        }
        let clean: Vec<String> = tags
            .into_iter()
            .map(|t| t.trim().to_string())
            .filter(|t| !t.is_empty())
            .collect();
        let _g = self.lock.lock().unwrap();
        if let Ok(c) = self.conn() {
            let tags_json = serde_json::to_string(&clean).unwrap_or_else(|_| "[]".into());
            return c
                .execute(
                    "INSERT INTO user_profiles (user_id, nickname, tags_json, updated_at)
                     VALUES (?1, ?2, ?3, ?4)
                     ON CONFLICT(user_id) DO UPDATE SET nickname=?2, tags_json=?3, updated_at=?4",
                    params![user_id.trim(), nickname.trim(), tags_json, now_ts()],
                )
                .is_ok();
        }
        false
    }

    pub fn delete_profile(&self, user_id: &str) {
        let _g = self.lock.lock().unwrap();
        if let Ok(c) = self.conn() {
            let _ = c.execute("DELETE FROM user_profiles WHERE user_id = ?", [user_id]);
        }
    }

    // ------------------ Long-Term Memories ------------------

    pub fn add_memory(&self, chat_id: &str, content: &str, category: &str, importance: i64) -> i64 {
        let txt = content.trim();
        if chat_id.trim().is_empty() || txt.is_empty() {
            return 0;
        }
        let _g = self.lock.lock().unwrap();
        if let Ok(c) = self.conn() {
            let mut stmt = match c.prepare(
                "SELECT id, content FROM memories WHERE chat_id = ? AND is_active = 1 ORDER BY id DESC LIMIT 30",
            ) {
                Ok(s) => s,
                Err(_) => return 0,
            };
            if let Ok(rows) = stmt.query_map([chat_id], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?))) {
                for row in rows.flatten() {
                    if row.1 == txt {
                        return row.0;
                    }
                }
            }
            if c.execute(
                "INSERT INTO memories (chat_id, content, category, importance, is_active, created_at)
                 VALUES (?1, ?2, ?3, ?4, 1, ?5)",
                params![chat_id.trim(), txt, category.trim(), importance, now_ts()],
            )
            .is_ok()
            {
                return c.last_insert_rowid();
            }
        }
        0
    }

    pub fn get_memories(&self, chat_id: Option<&str>, limit: usize) -> Vec<MemoryEntry> {
        let _g = self.lock.lock().unwrap();
        let c = match self.conn() {
            Ok(c) => c,
            Err(_) => return vec![],
        };
        if let Some(cid) = chat_id {
            if !cid.trim().is_empty() {
                let mut stmt = match c.prepare(
                    "SELECT id, chat_id, content, category, importance, is_active, created_at
                     FROM memories WHERE chat_id = ? AND is_active = 1
                     ORDER BY importance DESC, created_at DESC LIMIT ?",
                ) {
                    Ok(s) => s,
                    Err(_) => return vec![],
                };
                return stmt
                    .query_map(params![cid, limit as i64], |r| {
                        Ok(MemoryEntry {
                            id: r.get(0)?,
                            chat_id: r.get(1)?,
                            content: r.get(2)?,
                            category: r.get::<_, Option<String>>(3)?.unwrap_or_else(|| "general".into()),
                            importance: r.get::<_, Option<i64>>(4)?.unwrap_or(3),
                            is_active: r.get::<_, Option<i64>>(5)?.unwrap_or(1),
                            created_at: r.get::<_, Option<f64>>(6)?.unwrap_or(0.0),
                        })
                    })
                    .map(|it| it.flatten().collect())
                    .unwrap_or_default();
            }
        }
        let mut stmt = match c.prepare(
            "SELECT id, chat_id, content, category, importance, is_active, created_at
             FROM memories WHERE is_active = 1 ORDER BY created_at DESC LIMIT ?",
        ) {
            Ok(s) => s,
            Err(_) => return vec![],
        };
        stmt.query_map(params![limit as i64], |r| {
            Ok(MemoryEntry {
                id: r.get(0)?,
                chat_id: r.get(1)?,
                content: r.get(2)?,
                category: r.get::<_, Option<String>>(3)?.unwrap_or_else(|| "general".into()),
                importance: r.get::<_, Option<i64>>(4)?.unwrap_or(3),
                is_active: r.get::<_, Option<i64>>(5)?.unwrap_or(1),
                created_at: r.get::<_, Option<f64>>(6)?.unwrap_or(0.0),
            })
        })
        .map(|it| it.flatten().collect())
        .unwrap_or_default()
    }

    pub fn update_memory(&self, id: i64, content: &str, category: &str, importance: i64, chat_id: &str) -> bool {
        let _g = self.lock.lock().unwrap();
        if let Ok(c) = self.conn() {
            return c
                .execute(
                    "UPDATE memories SET content = ?1, category = ?2, importance = ?3, chat_id = ?4 WHERE id = ?5",
                    params![content.trim(), category.trim(), importance, chat_id.trim(), id],
                )
                .map(|n| n > 0)
                .unwrap_or(false);
        }
        false
    }

    pub fn delete_memory(&self, id: i64) {
        let _g = self.lock.lock().unwrap();
        if let Ok(c) = self.conn() {
            let _ = c.execute("DELETE FROM memories WHERE id = ?", [id]);
        }
    }

    // ------------------ TODOs ------------------

    pub fn add_todo(&self, chat_id: &str, task_text: &str) -> i64 {
        let txt = task_text.trim();
        if chat_id.trim().is_empty() || txt.is_empty() {
            return 0;
        }
        let _g = self.lock.lock().unwrap();
        if let Ok(c) = self.conn() {
            if let Ok(Some(id)) = c
                .query_row(
                    "SELECT id FROM todos WHERE chat_id = ? AND task_text = ? AND status = 'pending'",
                    params![chat_id.trim(), txt],
                    |r| r.get::<_, i64>(0),
                )
                .optional()
            {
                return id;
            }
            if c.execute(
                "INSERT INTO todos (chat_id, task_text, status, created_at) VALUES (?1, ?2, 'pending', ?3)",
                params![chat_id.trim(), txt, now_ts()],
            )
            .is_ok()
            {
                return c.last_insert_rowid();
            }
        }
        0
    }

    pub fn complete_todo(&self, chat_id: &str, keyword: &str) -> bool {
        let kw = keyword.trim().to_lowercase();
        let _g = self.lock.lock().unwrap();
        if let Ok(c) = self.conn() {
            let mut stmt = match c.prepare(
                "SELECT id, task_text FROM todos WHERE chat_id = ? AND status = 'pending'",
            ) {
                Ok(s) => s,
                Err(_) => return false,
            };
            let rows: Vec<(i64, String)> = stmt
                .query_map([chat_id], |r| Ok((r.get(0)?, r.get(1)?)))
                .map(|it| it.flatten().collect())
                .unwrap_or_default();
            for (id, txt) in rows {
                let low = txt.to_lowercase();
                if kw.is_empty() || low.contains(&kw) || kw.contains(&low) {
                    let _ = c.execute(
                        "UPDATE todos SET status = 'completed', completed_at = ?1 WHERE id = ?2",
                        params![now_ts(), id],
                    );
                    return true;
                }
            }
        }
        false
    }

    pub fn clear_todos(&self, chat_id: &str) {
        let _g = self.lock.lock().unwrap();
        if let Ok(c) = self.conn() {
            let _ = c.execute(
                "UPDATE todos SET status = 'completed', completed_at = ?1 WHERE chat_id = ?2 AND status = 'pending'",
                params![now_ts(), chat_id],
            );
        }
    }

    pub fn get_todos(&self, chat_id: Option<&str>, status: Option<&str>) -> Vec<TodoEntry> {
        let _g = self.lock.lock().unwrap();
        let c = match self.conn() {
            Ok(c) => c,
            Err(_) => return vec![],
        };
        let mut sql = String::from(
            "SELECT id, chat_id, task_text, status, created_at, completed_at FROM todos WHERE 1=1",
        );
        let mut bind_vals: Vec<String> = Vec::new();
        if let Some(cid) = chat_id {
            if !cid.trim().is_empty() {
                sql.push_str(" AND chat_id = ?");
                bind_vals.push(cid.trim().to_string());
            }
        }
        if let Some(st) = status {
            if !st.trim().is_empty() {
                sql.push_str(" AND status = ?");
                bind_vals.push(st.trim().to_string());
            }
        }
        sql.push_str(" ORDER BY created_at DESC");

        let mut stmt = match c.prepare(&sql) {
            Ok(s) => s,
            Err(_) => return vec![],
        };
        let params_refs: Vec<&dyn rusqlite::ToSql> =
            bind_vals.iter().map(|s| s as &dyn rusqlite::ToSql).collect();
        stmt.query_map(&*params_refs, |r| {
            Ok(TodoEntry {
                id: r.get(0)?,
                chat_id: r.get(1)?,
                task_text: r.get(2)?,
                status: r.get::<_, Option<String>>(3)?.unwrap_or_else(|| "pending".into()),
                created_at: r.get::<_, Option<f64>>(4)?.unwrap_or(0.0),
                completed_at: r.get(5)?,
            })
        })
        .map(|it| it.flatten().collect())
        .unwrap_or_default()
    }

    pub fn update_todo(&self, id: i64, task_text: &str, status: &str, chat_id: &str) -> bool {
        let _g = self.lock.lock().unwrap();
        if let Ok(c) = self.conn() {
            let comp_at: Option<f64> = if status == "completed" {
                Some(now_ts())
            } else {
                None
            };
            return c
                .execute(
                    "UPDATE todos SET task_text = ?1, status = ?2, completed_at = ?3, chat_id = ?4 WHERE id = ?5",
                    params![task_text.trim(), status.trim(), comp_at, chat_id.trim(), id],
                )
                .map(|n| n > 0)
                .unwrap_or(false);
        }
        false
    }

    pub fn delete_todo(&self, id: i64) {
        let _g = self.lock.lock().unwrap();
        if let Ok(c) = self.conn() {
            let _ = c.execute("DELETE FROM todos WHERE id = ?", [id]);
        }
    }

    // ------------------ Tag Extraction & Stripping ------------------

    pub fn parse_and_process_tags(
        &self,
        raw_reply: &str,
        chat_id: &str,
        sender_id: &str,
        sender_name: &str,
    ) -> String {
        if raw_reply.trim().is_empty() {
            return String::new();
        }
        let safe_reply = strip_leaked_thinking(raw_reply);
        for cap in PROFILE_RE.captures_iter(&safe_reply) {
            if let Some(m) = cap.get(1) {
                let tag = m.as_str().trim();
                if !tag.is_empty() && !sender_id.is_empty() {
                    self.upsert_profile_tag(sender_id, sender_name, tag);
                }
            }
        }
        for cap in MEMORY_RE.captures_iter(&safe_reply) {
            if let Some(m) = cap.get(1) {
                let mem_raw = m.as_str().trim();
                if !mem_raw.is_empty() && !chat_id.is_empty() {
                    let (cat, content) = if let Some((c, rest)) = mem_raw.split_once(':').or_else(|| mem_raw.split_once('：')) {
                        if c.trim().chars().count() <= 10 {
                            (c.trim(), rest.trim())
                        } else {
                            ("general", mem_raw)
                        }
                    } else {
                        ("general", mem_raw)
                    };
                    self.add_memory(chat_id, content, cat, 3);
                }
            }
        }
        for cap in TODO_RE.captures_iter(&safe_reply) {
            if let Some(m) = cap.get(1) {
                let td = m.as_str().trim();
                if !td.is_empty() && !chat_id.is_empty() {
                    let low = td.to_lowercase();
                    if low == "clear" || low == "清空" {
                        self.clear_todos(chat_id);
                    } else if let Some(rest) = td.strip_prefix("done:").or_else(|| td.strip_prefix("done：")).or_else(|| td.strip_prefix("完成:")).or_else(|| td.strip_prefix("完成：")) {
                        self.complete_todo(chat_id, rest.trim());
                    } else if let Some(rest) = td.strip_prefix('+') {
                        self.add_todo(chat_id, rest.trim());
                    } else {
                        self.add_todo(chat_id, td);
                    }
                }
            }
        }

        let cleaned = ANY_TAG_RE.replace_all(&safe_reply, "");
        let ws = Regex::new(r"[ \t]+\n").unwrap();
        let cleaned = ws.replace_all(&cleaned, "\n");
        let nl = Regex::new(r"\n{3,}").unwrap();
        nl.replace_all(&cleaned, "\n\n").trim().to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_cognitive_profile_memory_todo_and_tags() {
        let tmp = tempfile::tempdir().unwrap();
        let eng = CognitiveEngine::new(tmp.path().join("cognitive.db"));
        let raw = "收到老大！[profile: 设备: 4090显卡][memory: 约定: 周末聚餐][todo: +买可乐]";
        let clean = eng.parse_and_process_tags(raw, "grp@chatroom", "wxid_1", "张三");
        assert_eq!(clean, "收到老大！");
        let prof = eng.get_profile("wxid_1").unwrap();
        assert!(prof.tags.iter().any(|t| t.contains("4090显卡")));
        assert_eq!(eng.get_memories(Some("grp@chatroom"), 10).len(), 1);
        assert_eq!(eng.get_todos(Some("grp@chatroom"), Some("pending")).len(), 1);
        let clean2 = eng.parse_and_process_tags("买好了[todo: done:买可乐]", "grp@chatroom", "wxid_1", "张三");
        assert_eq!(clean2, "买好了");
        assert_eq!(eng.get_todos(Some("grp@chatroom"), Some("pending")).len(), 0);
    }
}
