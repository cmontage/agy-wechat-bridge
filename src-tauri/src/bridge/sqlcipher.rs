use crate::core::runtime_paths;
use aes::cipher::{BlockDecryptMut, KeyIvInit};
use cbc::Decryptor;
use hmac::{Hmac, Mac};
use md5::{Digest, Md5};
use pbkdf2::pbkdf2_hmac;
use regex::Regex;
use rusqlite::{params, Connection, OpenFlags, Row};
use serde::{Deserialize, Serialize};
use sha2::Sha512;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Duration, UNIX_EPOCH};
use walkdir::WalkDir;

type Aes256CbcDec = Decryptor<aes::Aes256>;
type HmacSha512 = Hmac<Sha512>;

pub const PAGE_SZ: usize = 4096;
pub const RESERVE_SZ: usize = 80;
pub const KDF_ITER: u32 = 256_000;
pub const SQLITE_MAGIC: &[u8; 16] = b"SQLite format 3\0";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatItem {
    pub id: String,
    pub name: String,
    pub nickname: String,
    pub remark: String,
    pub member_count: usize,
    #[serde(rename = "type")]
    pub chat_type: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WeChatMessage {
    pub username: String,
    pub sender_username: String,
    pub local_id: i64,
    pub local_type: i64,
    pub content: String,
    pub raw_content: String,
    pub create_time: f64,
    pub sort_seq: i64,
    pub server_id: String,
    pub status: i64,
    pub origin_source: i64,
    #[serde(default)]
    pub packed_info_data: Vec<u8>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct KeyStoreData {
    #[serde(default)]
    pub keys: BTreeMap<String, String>,
    #[serde(default)]
    pub master_key: String,
    #[serde(default)]
    pub passphrase: String,
    #[serde(default)]
    pub image_aes_key: String,
    #[serde(default)]
    pub image_xor_key: Option<u8>,
}

#[derive(Clone)]
pub struct WeChatKeyStore {
    keys_path: PathBuf,
    data: Arc<RwLock<KeyStoreData>>,
}

impl WeChatKeyStore {
    pub fn load_default() -> Self {
        Self::new(runtime_paths::get_keys_path())
    }

    pub fn new(keys_path: PathBuf) -> Self {
        let store = Self {
            keys_path,
            data: Arc::new(RwLock::new(KeyStoreData::default())),
        };
        store.reload();
        store
    }

    pub fn reload(&self) {
        if self.keys_path.exists() {
            if let Ok(txt) = fs::read_to_string(&self.keys_path) {
                if let Ok(parsed) = serde_json::from_str::<KeyStoreData>(&txt) {
                    *self.data.write().unwrap() = parsed;
                }
            }
        }
    }

    pub fn save(&self) {
        if let Some(parent) = self.keys_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let guard = self.data.read().unwrap();
        if let Ok(pretty) = serde_json::to_string_pretty(&*guard) {
            let _ = fs::write(&self.keys_path, pretty);
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = fs::set_permissions(&self.keys_path, fs::Permissions::from_mode(0o600));
        }
    }

    pub fn get_key_for_db(&self, rel_path: &str) -> Option<(Vec<u8>, bool)> {
        let norm = normalize_rel_db_key(rel_path);
        let base = Path::new(&norm)
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("");
        let guard = self.data.read().unwrap();
        if let Some(h) = guard.keys.get(&norm).or_else(|| guard.keys.get(base)) {
            if let Ok(bytes) = hex::decode(h.trim()) {
                return Some((bytes, false));
            }
        }
        let mk = guard.master_key.trim();
        if !mk.is_empty() {
            if let Ok(bytes) = hex::decode(mk) {
                return Some((bytes, false));
            }
            return Some((mk.as_bytes().to_vec(), true));
        }
        let pp = guard.passphrase.trim();
        if !pp.is_empty() {
            return Some((pp.as_bytes().to_vec(), true));
        }
        None
    }

    pub fn set_db_keys(
        &self,
        per_db_hex: BTreeMap<String, String>,
        master_key: &str,
        passphrase: &str,
    ) {
        {
            let mut guard = self.data.write().unwrap();
            for (k, v) in per_db_hex {
                guard.keys.insert(k, v);
            }
            if !master_key.trim().is_empty() {
                guard.master_key = master_key.trim().to_string();
            }
            if !passphrase.trim().is_empty() {
                guard.passphrase = passphrase.trim().to_string();
            }
        }
        self.save();
    }

    pub fn get_image_keys(&self) -> (Option<String>, Option<u8>) {
        let guard = self.data.read().unwrap();
        let aes = guard.image_aes_key.trim().to_string();
        let aes_opt = if aes.is_empty() { None } else { Some(aes) };
        (aes_opt, guard.image_xor_key)
    }

    pub fn set_image_keys(&self, aes_key: Option<&str>, xor_key: Option<u8>) {
        let mut changed = false;
        {
            let mut guard = self.data.write().unwrap();
            if let Some(k) = aes_key {
                let k = k.trim();
                if !k.is_empty() && guard.image_aes_key != k {
                    guard.image_aes_key = k.to_string();
                    changed = true;
                }
            }
            if let Some(x) = xor_key {
                if guard.image_xor_key != Some(x) {
                    guard.image_xor_key = Some(x);
                    changed = true;
                }
            }
        }
        if changed {
            self.save();
        }
    }

    pub fn import_keys(
        &self,
        raw_text: &str,
        db_files: Option<&BTreeMap<String, PathBuf>>,
    ) -> (bool, String) {
        let text = raw_text.trim();
        if text.is_empty() {
            return (
                false,
                "输入为空，请粘贴 JSON 密钥映射或 64/96 位十六进制密钥".to_string(),
            );
        }

        let hex_re = Regex::new(r"^[0-9a-fA-F]{64}$|^[0-9a-fA-F]{96}$").unwrap();
        let single_re = Regex::new(r"^(?:[xX]')?([0-9a-fA-F]{64}|[0-9a-fA-F]{96})'?$").unwrap();
        let mut parsed_per_db: BTreeMap<String, String> = BTreeMap::new();
        let mut parsed_master = String::new();
        let mut parsed_passphrase = String::new();

        if text.starts_with('{') {
            match serde_json::from_str::<serde_json::Value>(text) {
                Ok(serde_json::Value::Object(map)) => {
                    if let Some(serde_json::Value::Object(kmap)) = map.get("keys") {
                        for (k, v) in kmap {
                            if let Some(hex_k) = extract_hex_key_from_value(v, &hex_re) {
                                parsed_per_db.insert(normalize_rel_db_key(k), hex_k);
                            }
                        }
                    }
                    if let Some(mk) = map.get("master_key").and_then(|v| v.as_str()) {
                        if !mk.trim().is_empty() {
                            parsed_master = mk.trim().to_string();
                        }
                    }
                    if let Some(pp) = map.get("passphrase").and_then(|v| v.as_str()) {
                        if !pp.trim().is_empty() {
                            parsed_passphrase = pp.trim().to_string();
                        }
                    }
                    for (k, v) in map {
                        if !matches!(
                            k.as_str(),
                            "keys"
                                | "master_key"
                                | "passphrase"
                                | "version"
                                | "binary"
                                | "hook_off"
                                | "captured_at"
                        ) {
                            if let Some(hex_k) = extract_hex_key_from_value(&v, &hex_re) {
                                parsed_per_db.insert(normalize_rel_db_key(&k), hex_k);
                            }
                        }
                    }
                    if parsed_per_db.is_empty()
                        && parsed_master.is_empty()
                        && parsed_passphrase.is_empty()
                    {
                        return (
                            false,
                            "JSON 中未找到有效的 64/96 位 hex 密钥或 passphrase 字段".to_string(),
                        );
                    }
                }
                Ok(_) => return (false, "JSON 顶层必须是对象".to_string()),
                Err(e) => return (false, format!("JSON 格式解析失败: {}", e)),
            }
        } else if let Some(cap) = single_re.captures(text) {
            parsed_master = cap[1].to_lowercase();
        } else {
            for line in text.lines() {
                let ln = line.trim();
                if ln.is_empty() {
                    continue;
                }
                if let Some((k, v)) = ln.split_once('=') {
                    let vt = v.trim().trim_matches('\'').trim_matches('"');
                    if hex_re.is_match(vt) {
                        parsed_per_db.insert(normalize_rel_db_key(k), vt.to_lowercase());
                    }
                }
            }
            if parsed_per_db.is_empty() {
                return (
                    false,
                    "未识别到有效的 64/96 位十六进制 SQLCipher 密钥或 JSON 配置".to_string(),
                );
            }
        }

        let mut verified = 0usize;
        if let Some(files) = db_files {
            if !parsed_per_db.is_empty() {
                let mut upgraded: BTreeMap<String, String> = BTreeMap::new();
                for (rel, full) in files {
                    let base = Path::new(rel)
                        .file_name()
                        .and_then(|s| s.to_str())
                        .unwrap_or("");
                    if let Some(h) = parsed_per_db.get(rel).or_else(|| parsed_per_db.get(base)) {
                        if let Ok(kb) = hex::decode(h) {
                            if verify_key_on_db(full, &kb, false) {
                                upgraded.insert(rel.clone(), h.clone());
                                verified += 1;
                            } else if kb.len() == 32 {
                                if let Some(derived) = try_derive_verified_key_for_db(full, &kb, true) {
                                    upgraded.insert(rel.clone(), hex::encode(derived));
                                    verified += 1;
                                } else if let Some(derived) =
                                    try_derive_verified_key_for_db(full, h.as_bytes(), true)
                                {
                                    upgraded.insert(rel.clone(), hex::encode(derived));
                                    verified += 1;
                                }
                            }
                        }
                    }
                }
                for (k, v) in upgraded {
                    parsed_per_db.insert(k, v);
                }
            } else {
                let mut modes: Vec<(Vec<u8>, bool)> = Vec::new();
                let seed = if !parsed_master.is_empty() {
                    &parsed_master
                } else {
                    &parsed_passphrase
                };
                if let Some(cap) = single_re.captures(seed.trim()) {
                    let hex_str = cap[1].to_lowercase();
                    if let Ok(kb) = hex::decode(&hex_str) {
                        modes.push((kb.clone(), false));
                        if kb.len() == 32 {
                            modes.push((kb, true));
                        }
                    }
                    modes.push((hex_str.into_bytes(), true));
                } else if !seed.trim().is_empty() {
                    modes.push((seed.trim().as_bytes().to_vec(), true));
                }

                let mut winning_mode: Option<(Vec<u8>, bool)> = None;
                if let Some((_first_rel, first_full)) =
                    files.iter().find(|(_, p)| read_db_salt(p).is_some())
                {
                    for mode in &modes {
                        if try_derive_verified_key_for_db(first_full, &mode.0, mode.1).is_some() {
                            winning_mode = Some(mode.clone());
                            break;
                        }
                    }
                }
                let active_modes: Vec<(Vec<u8>, bool)> = match winning_mode {
                    Some(m) => vec![m],
                    None => modes,
                };
                for (rel, full) in files {
                    for mode in &active_modes {
                        if let Some(derived) = try_derive_verified_key_for_db(full, &mode.0, mode.1)
                        {
                            parsed_per_db.insert(rel.clone(), hex::encode(derived));
                            verified += 1;
                            break;
                        }
                    }
                }
                if verified > 0 {
                    parsed_master.clear();
                    parsed_passphrase.clear();
                }
            }
            if verified == 0 {
                return (
                    false,
                    "提供的密钥无法通过当前本地微信数据库首页校验，请确认密钥与当前账号匹配"
                        .to_string(),
                );
            }
        }

        self.set_db_keys(parsed_per_db, &parsed_master, &parsed_passphrase);
        let detail = if db_files.is_some() {
            format!("已校验并缓存 {} 个数据库", verified)
        } else {
            "已保存密钥（待连接数据库时校验）".to_string()
        };
        (true, format!("SQLCipher 密钥导入成功 ({})", detail))
    }
}

fn normalize_rel_db_key(k: &str) -> String {
    let mut s = k.trim().replace('\\', "/");
    while let Some(rest) = s.strip_prefix("./") {
        s = rest.to_string();
    }
    if let Some(rest) = s.strip_prefix("db_storage/") {
        s = rest.to_string();
    }
    s
}

fn extract_hex_key_from_value(v: &serde_json::Value, hex_re: &Regex) -> Option<String> {
    match v {
        serde_json::Value::String(s) => {
            let t = s
                .trim()
                .trim_start_matches("x'")
                .trim_start_matches("X'")
                .trim_end_matches('\'');
            if hex_re.is_match(t) {
                Some(t.to_lowercase())
            } else {
                None
            }
        }
        serde_json::Value::Object(obj) => {
            for field in ["enc_key", "key", "aes_key", "hex"] {
                if let Some(s) = obj.get(field).and_then(|x| x.as_str()) {
                    let t = s
                        .trim()
                        .trim_start_matches("x'")
                        .trim_start_matches("X'")
                        .trim_end_matches('\'');
                    if hex_re.is_match(t) {
                        return Some(t.to_lowercase());
                    }
                }
            }
            None
        }
        _ => None,
    }
}

pub fn derive_sqlcipher4_key(passphrase: &[u8], salt: &[u8]) -> [u8; 32] {
    let mut out = [0u8; 32];
    pbkdf2_hmac::<Sha512>(passphrase, salt, KDF_ITER, &mut out);
    out
}

pub fn read_db_salt(db_path: &Path) -> Option<[u8; 16]> {
    let mut f = File::open(db_path).ok()?;
    let mut salt = [0u8; 16];
    f.read_exact(&mut salt).ok()?;
    if &salt == SQLITE_MAGIC {
        return None;
    }
    Some(salt)
}

pub fn verify_page1_hmac_sha512(aes_key: &[u8], page1: &[u8]) -> bool {
    if page1.len() != PAGE_SZ || aes_key.len() < 32 {
        return false;
    }
    let mut mac_salt = [0u8; 16];
    for i in 0..16 {
        mac_salt[i] = page1[i] ^ 0x3a;
    }
    let mut mac_key = [0u8; 32];
    pbkdf2_hmac::<Sha512>(&aes_key[..32], &mac_salt, 2, &mut mac_key);
    let Ok(mut mac) = HmacSha512::new_from_slice(&mac_key) else {
        return false;
    };
    mac.update(&page1[16..PAGE_SZ - 64]);
    mac.update(&1u32.to_le_bytes());
    mac.verify_slice(&page1[PAGE_SZ - 64..PAGE_SZ]).is_ok()
}

fn is_valid_sqlite_page1_header(plain1: &[u8]) -> bool {
    if plain1.len() < PAGE_SZ || &plain1[..16] != SQLITE_MAGIC {
        return false;
    }
    let pgsz = u16::from_be_bytes([plain1[16], plain1[17]]);
    if pgsz != PAGE_SZ as u16 && pgsz != 1 {
        return false;
    }
    matches!(plain1[18], 1 | 2)
        && matches!(plain1[19], 1 | 2)
        && plain1[21] == 64
        && plain1[22] == 32
        && plain1[23] == 32
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CandidateKind {
    PragmaLiteral,
    SaltHexConcat,
    BinaryStruct,
    WcdbMarker,
}

#[derive(Debug, Clone)]
pub struct KeyCandidate {
    pub target_rel: Option<String>,
    pub bytes: Vec<u8>,
    pub kind: CandidateKind,
}

/// Single-pass O(N) 64KB 2-byte LUT scanner for SQLCipher 4 key candidates in process memory.
/// Avoids multi-pass scanning and heap UTF-8/Regex overhead inside hot memory region loops.
pub fn extract_candidates_from_memory_slice(
    buf: &[u8],
    db_salts: &[(String, [u8; 16], String)],
) -> Vec<KeyCandidate> {
    let mut out: Vec<KeyCandidate> = Vec::new();
    if buf.len() < 32 {
        return out;
    }

    let mut seen_general: HashSet<Vec<u8>> = HashSet::new();
    let mut seen_targeted: HashSet<(String, Vec<u8>)> = HashSet::new();

    const TAG_PRAGMA: u8 = 0x01;
    const TAG_BIN_SALT: u8 = 0x02;
    const TAG_HEX_SALT: u8 = 0x04;
    const TAG_WCDB: u8 = 0x08;

    let mut lut = vec![0u8; 65536];
    let mut bin_salts: HashMap<[u8; 2], Vec<usize>> = HashMap::new();
    let mut hex_salts: HashMap<[u8; 2], Vec<usize>> = HashMap::new();

    lut[((b'x' as usize) << 8) | (b'\'' as usize)] |= TAG_PRAGMA;
    lut[((b'X' as usize) << 8) | (b'\'' as usize)] |= TAG_PRAGMA;
    lut[((b'c' as usize) << 8) | (b'o' as usize)] |= TAG_WCDB;

    for (db_idx, (_, salt_bytes, salt_hex)) in db_salts.iter().enumerate() {
        let bk = [salt_bytes[0], salt_bytes[1]];
        lut[((bk[0] as usize) << 8) | (bk[1] as usize)] |= TAG_BIN_SALT;
        bin_salts.entry(bk).or_default().push(db_idx);

        let hb = salt_hex.as_bytes();
        if hb.len() == 32 {
            let h0 = hb[0].to_ascii_lowercase();
            let h1 = hb[1].to_ascii_lowercase();
            let hk = [h0, h1];
            hex_salts.entry(hk).or_default().push(db_idx);
            for a in [h0, h0.to_ascii_uppercase()] {
                for b in [h1, h1.to_ascii_uppercase()] {
                    lut[((a as usize) << 8) | (b as usize)] |= TAG_HEX_SALT;
                }
            }
        }
    }

    let marker = b"com.Tencent.WCDB.Config.Cipher";
    let end = buf.len() - 1;
    let mut i = 0usize;
    while i < end {
        let tag = lut[((buf[i] as usize) << 8) | (buf[i + 1] as usize)];
        if tag == 0 {
            i += 1;
            continue;
        }

        if (tag & TAG_PRAGMA) != 0 && i + 67 <= buf.len() {
            let start = i + 2;
            let matched_hex = if start + 97 <= buf.len()
                && buf[start + 96] == b'\''
                && buf[start..start + 96].iter().all(|b| b.is_ascii_hexdigit())
            {
                Some(&buf[start..start + 96])
            } else if buf[start + 64] == b'\''
                && buf[start..start + 64].iter().all(|b| b.is_ascii_hexdigit())
            {
                Some(&buf[start..start + 64])
            } else {
                None
            };
            if let Some(hex_slice) = matched_hex {
                if let Ok(raw) = hex::decode(hex_slice) {
                    if (raw.len() == 32 || raw.len() == 48) && seen_general.insert(raw.clone()) {
                        out.push(KeyCandidate {
                            target_rel: None,
                            bytes: raw,
                            kind: CandidateKind::PragmaLiteral,
                        });
                    }
                }
            }
        }

        if (tag & TAG_BIN_SALT) != 0 && i + 16 <= buf.len() {
            if let Some(db_indices) = bin_salts.get(&[buf[i], buf[i + 1]]) {
                for &db_idx in db_indices {
                    let (ref rel, salt_bytes, _) = db_salts[db_idx];
                    if &buf[i..i + 16] == salt_bytes {
                        let ws = i.saturating_sub(128);
                        let we = (i + 128).min(buf.len());
                        let w = &buf[ws..we];
                        let mut off = 0usize;
                        while off + 32 <= w.len() {
                            let cand = w[off..off + 32].to_vec();
                            if cand != [0u8; 32]
                                && seen_targeted.insert((rel.clone(), cand.clone()))
                            {
                                out.push(KeyCandidate {
                                    target_rel: Some(rel.clone()),
                                    bytes: cand,
                                    kind: CandidateKind::BinaryStruct,
                                });
                            }
                            off += 8;
                        }
                    }
                }
            }
        }

        if (tag & TAG_HEX_SALT) != 0 && i >= 64 && i + 32 <= buf.len() {
            let lk = [buf[i].to_ascii_lowercase(), buf[i + 1].to_ascii_lowercase()];
            if let Some(db_indices) = hex_salts.get(&lk) {
                for &db_idx in db_indices {
                    let (ref rel, salt_bytes, ref salt_hex) = db_salts[db_idx];
                    if buf[i..i + 32].eq_ignore_ascii_case(salt_hex.as_bytes())
                        && buf[i - 64..i].iter().all(|b| b.is_ascii_hexdigit())
                    {
                        if let Ok(mut raw) = hex::decode(&buf[i - 64..i]) {
                            raw.extend_from_slice(&salt_bytes);
                            if seen_targeted.insert((rel.clone(), raw.clone())) {
                                out.push(KeyCandidate {
                                    target_rel: Some(rel.clone()),
                                    bytes: raw,
                                    kind: CandidateKind::SaltHexConcat,
                                });
                            }
                        }
                    }
                }
            }
        }

        if (tag & TAG_WCDB) != 0 && i + marker.len() <= buf.len() && &buf[i..i + marker.len()] == marker {
            let ws = i.saturating_sub(512);
            let we = (i + 1024).min(buf.len());
            let w = &buf[ws..we];
            let mut off = 0usize;
            while off + 32 <= w.len() {
                let cand = w[off..off + 32].to_vec();
                if cand != [0u8; 32] && seen_general.insert(cand.clone()) {
                    out.push(KeyCandidate {
                        target_rel: None,
                        bytes: cand,
                        kind: CandidateKind::WcdbMarker,
                    });
                }
                off += 8;
            }
        }

        i += 1;
    }

    out
}

pub fn decrypt_page(
    key_material: &[u8],
    page: &[u8],
    pgno: usize,
    is_passphrase: bool,
    page1_salt: &[u8],
) -> anyhow::Result<Vec<u8>> {
    if page.len() != PAGE_SZ {
        anyhow::bail!("Expected {}-byte page, got {}", PAGE_SZ, page.len());
    }
    let aes_key: Vec<u8> = if is_passphrase || (key_material.len() != 32 && key_material.len() != 48) {
        derive_sqlcipher4_key(key_material, page1_salt).to_vec()
    } else {
        key_material[..32].to_vec()
    };

    let iv = &page[PAGE_SZ - RESERVE_SZ..PAGE_SZ - RESERVE_SZ + 16];
    let dec = Aes256CbcDec::new_from_slices(&aes_key, iv)
        .map_err(|e| anyhow::anyhow!("Cipher init error: {:?}", e))?;

    let mut out = vec![0u8; PAGE_SZ];
    if pgno == 1 {
        let mut body = page[16..PAGE_SZ - RESERVE_SZ].to_vec();
        let plain_slice = dec
            .decrypt_padded_mut::<aes::cipher::block_padding::NoPadding>(&mut body)
            .map_err(|e| anyhow::anyhow!("CBC decrypt error: {:?}", e))?;
        out[..16].copy_from_slice(SQLITE_MAGIC);
        out[16..PAGE_SZ - RESERVE_SZ].copy_from_slice(plain_slice);
    } else {
        let mut body = page[..PAGE_SZ - RESERVE_SZ].to_vec();
        let plain_slice = dec
            .decrypt_padded_mut::<aes::cipher::block_padding::NoPadding>(&mut body)
            .map_err(|e| anyhow::anyhow!("CBC decrypt error: {:?}", e))?;
        out[..PAGE_SZ - RESERVE_SZ].copy_from_slice(plain_slice);
    }
    Ok(out)
}

pub fn try_derive_verified_key_from_page1(
    page1: &[u8; PAGE_SZ],
    key_material: &[u8],
    is_passphrase: bool,
) -> Option<[u8; 32]> {
    if &page1[..16] == SQLITE_MAGIC {
        let mut raw = [0u8; 32];
        let n = key_material.len().min(32);
        raw[..n].copy_from_slice(&key_material[..n]);
        return Some(raw);
    }
    let salt = &page1[..16];
    if !is_passphrase && key_material.len() == 48 && &key_material[32..48] != salt {
        return None;
    }
    let aes_key: [u8; 32] = if is_passphrase || (key_material.len() != 32 && key_material.len() != 48) {
        derive_sqlcipher4_key(key_material, salt)
    } else {
        let mut k = [0u8; 32];
        k.copy_from_slice(&key_material[..32]);
        k
    };
    if !verify_page1_hmac_sha512(&aes_key, page1) {
        return None;
    }
    // Pass already-derived 32-byte raw AES key (`is_passphrase = false`) so PBKDF2 never runs twice
    match decrypt_page(&aes_key, page1, 1, false, salt) {
        Ok(plain1) if is_valid_sqlite_page1_header(&plain1) => Some(aes_key),
        _ => None,
    }
}

pub fn try_derive_verified_key_for_db(
    db_path: &Path,
    key_material: &[u8],
    is_passphrase: bool,
) -> Option<[u8; 32]> {
    let mut f = File::open(db_path).ok()?;
    let mut page1 = [0u8; PAGE_SZ];
    f.read_exact(&mut page1).ok()?;
    try_derive_verified_key_from_page1(&page1, key_material, is_passphrase)
}

pub fn verify_key_on_page1(page1: &[u8; PAGE_SZ], key_material: &[u8], is_passphrase: bool) -> bool {
    try_derive_verified_key_from_page1(page1, key_material, is_passphrase).is_some()
}

pub fn verify_key_on_db(db_path: &Path, key_material: &[u8], is_passphrase: bool) -> bool {
    try_derive_verified_key_for_db(db_path, key_material, is_passphrase).is_some()
}

/// Scan a 4-byte aligned memory region for SQLCipher 4 / WCDB `codec_ctx` struct field signatures.
/// Returns byte offsets in `buf` deduplicated within 64-byte windows.
pub fn find_sqlcipher_struct_offsets(buf: &[u8]) -> Vec<usize> {
    let mut offsets = Vec::new();
    if buf.len() < 16 {
        return offsets;
    }
    let mut i = 0usize;
    while i + 16 <= buf.len() {
        let w0 = u32::from_le_bytes([buf[i], buf[i + 1], buf[i + 2], buf[i + 3]]);
        let hit = if w0 == 256_000 {
            let w1 = u32::from_le_bytes([buf[i + 4], buf[i + 5], buf[i + 6], buf[i + 7]]);
            w1 == 2
        } else if w0 == 4096 {
            let w1 = u32::from_le_bytes([buf[i + 4], buf[i + 5], buf[i + 6], buf[i + 7]]);
            let w2 = u32::from_le_bytes([buf[i + 8], buf[i + 9], buf[i + 10], buf[i + 11]]);
            (w1 == 80 && w2 == 64) || w1 == 48
        } else if w0 == 16 {
            let w1 = u32::from_le_bytes([buf[i + 4], buf[i + 5], buf[i + 6], buf[i + 7]]);
            let w2 = u32::from_le_bytes([buf[i + 8], buf[i + 9], buf[i + 10], buf[i + 11]]);
            let w3 = u32::from_le_bytes([buf[i + 12], buf[i + 13], buf[i + 14], buf[i + 15]]);
            w1 == 32 && w2 == 16 && w3 == 16
        } else {
            false
        };
        if hit {
            if offsets
                .last()
                .map(|&prev| i.saturating_sub(prev) >= 64)
                .unwrap_or(true)
            {
                offsets.push(i);
            }
            i += 16;
            continue;
        }
        i += 4;
    }
    offsets
}

fn read_wal_frames(wal_path: &Path) -> HashMap<usize, Vec<u8>> {
    let mut frames = HashMap::new();
    let meta = match fs::metadata(wal_path) {
        Ok(m) => m,
        Err(_) => return frames,
    };
    if meta.len() < (32 + 24 + PAGE_SZ) as u64 {
        return frames;
    }
    let mut f = match File::open(wal_path) {
        Ok(f) => f,
        Err(_) => return frames,
    };
    let mut hdr = [0u8; 32];
    if f.read_exact(&mut hdr).is_err() {
        return frames;
    }
    let magic = u32::from_be_bytes([hdr[0], hdr[1], hdr[2], hdr[3]]);
    if magic != 0x377F0682 && magic != 0x377F0683 {
        return frames;
    }
    let wal_pgsz = u32::from_be_bytes([hdr[8], hdr[9], hdr[10], hdr[11]]) as usize;
    if wal_pgsz != PAGE_SZ {
        return frames;
    }
    let salt1 = &hdr[16..20];
    let salt2 = &hdr[20..24];
    let mut fh = [0u8; 24];
    let mut pending: Vec<(usize, Vec<u8>)> = Vec::new();
    loop {
        if f.read_exact(&mut fh).is_err() {
            break;
        }
        let pgno = u32::from_be_bytes([fh[0], fh[1], fh[2], fh[3]]) as usize;
        let db_size = u32::from_be_bytes([fh[4], fh[5], fh[6], fh[7]]);
        let mut page = vec![0u8; PAGE_SZ];
        if f.read_exact(&mut page).is_err() {
            break;
        }
        if &fh[8..12] != salt1 || &fh[12..16] != salt2 {
            break;
        }
        if pgno >= 1 {
            pending.push((pgno, page));
        }
        // Only apply WAL frames once their transaction commit marker (db_size > 0) is reached
        if db_size > 0 {
            for (p, data) in pending.drain(..) {
                frames.insert(p, data);
            }
        }
    }
    frames
}

fn build_stamp(src_db: &Path) -> String {
    let db_meta = fs::metadata(src_db).ok();
    let db_mtime = db_meta
        .as_ref()
        .and_then(|m| m.modified().ok())
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let db_sz = db_meta.as_ref().map(|m| m.len()).unwrap_or(0);

    let wal_path = PathBuf::from(format!("{}-wal", src_db.to_string_lossy()));
    let (wm, ws) = if let Ok(wm_meta) = fs::metadata(&wal_path) {
        let mt = wm_meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        (mt, wm_meta.len())
    } else {
        (0, 0)
    };
    format!("v1,{},{},{}:{}", db_mtime, db_sz, wm, ws)
}

pub fn decrypt_db_to_snapshot(
    src_db: &Path,
    dst_db: &Path,
    key_material: &[u8],
    is_passphrase: bool,
) -> bool {
    if !src_db.exists() {
        return false;
    }
    let stamp_path = PathBuf::from(format!("{}.stamp", dst_db.to_string_lossy()));
    let cur_stamp = build_stamp(src_db);
    if dst_db.exists() && stamp_path.exists() {
        if let Ok(prev) = fs::read_to_string(&stamp_path) {
            if prev.trim() == cur_stamp {
                return true;
            }
        }
    }

    if let Some(parent) = dst_db.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let tmp_dst = PathBuf::from(format!("{}.tmp.{}", dst_db.to_string_lossy(), std::process::id()));

    let res = (|| -> bool {
        let file_sz = fs::metadata(src_db).map(|m| m.len() as usize).unwrap_or(0);
        if file_sz < PAGE_SZ {
            return false;
        }
        let mut src_f = match File::open(src_db) {
            Ok(f) => f,
            Err(_) => return false,
        };
        let mut first_page = [0u8; PAGE_SZ];
        if src_f.read_exact(&mut first_page).is_err() {
            return false;
        }
        let is_plain = &first_page[..16] == SQLITE_MAGIC;
        let page1_salt = first_page[..16].to_vec();
        let _ = src_f.seek(SeekFrom::Start(0));

        let wal_path = PathBuf::from(format!("{}-wal", src_db.to_string_lossy()));
        let wal_frames = read_wal_frames(&wal_path);
        let total_pages = (file_sz / PAGE_SZ).max(*wal_frames.keys().max().unwrap_or(&0));

        let mut out_f = match File::create(&tmp_dst) {
            Ok(f) => f,
            Err(_) => return false,
        };

        for pgno in 1..=total_pages {
            let mut file_buf = vec![0u8; PAGE_SZ];
            let has_file_page = if (pgno - 1) * PAGE_SZ < file_sz {
                src_f.read_exact(&mut file_buf).is_ok()
            } else {
                false
            };
            let raw_page = match wal_frames.get(&pgno) {
                Some(wp) => wp.as_slice(),
                None if has_file_page => file_buf.as_slice(),
                None => continue,
            };
            if is_plain {
                if out_f.write_all(raw_page).is_err() {
                    return false;
                }
            } else {
                match decrypt_page(key_material, raw_page, pgno, is_passphrase, &page1_salt) {
                    Ok(plain) => {
                        if out_f.write_all(&plain).is_err() {
                            return false;
                        }
                    }
                    Err(_) => return false,
                }
            }
        }
        drop(out_f);

        let conn = match Connection::open_with_flags(&tmp_dst, OpenFlags::SQLITE_OPEN_READ_ONLY) {
            Ok(c) => c,
            Err(_) => return false,
        };
        let ok_check = conn
            .query_row("PRAGMA quick_check", [], |r| r.get::<_, String>(0))
            .map(|s| s.eq_ignore_ascii_case("ok"))
            .unwrap_or(false);
        drop(conn);
        if !ok_check {
            return false;
        }

        if fs::rename(&tmp_dst, dst_db).is_err() {
            if fs::copy(&tmp_dst, dst_db).is_err() {
                return false;
            }
            let _ = fs::remove_file(&tmp_dst);
        }
        let _ = fs::write(&stamp_path, cur_stamp);
        true
    })();

    if !res {
        let _ = fs::remove_file(&tmp_dst);
    }
    res
}

fn looks_like_text(t: &str) -> bool {
    if t.is_empty() {
        return false;
    }
    let mut bad = 0usize;
    let mut printable = 0usize;
    let total = t.chars().count();
    for ch in t.chars() {
        if matches!(ch, '\n' | '\r' | '\t') {
            printable += 1;
        } else if ch.is_control() {
            bad += 1;
        } else {
            printable += 1;
        }
    }
    (printable as f64 / total as f64) >= 0.7 && (bad as f64 / total as f64) <= 0.1
}

fn extract_text_from_blob(content: &[u8]) -> Option<String> {
    let ctrl_re = Regex::new(r"[\x00-\x09\x0b\x0c\x0e-\x1f\x7f]+").unwrap();
    for &off in &[10usize, 0, 1, 2, 4, 8, 9, 11, 12] {
        if off >= content.len() {
            continue;
        }
        let mut chunk = &content[off..];
        if let Some(idx) = chunk.windows(2).position(|w| w == b"\x01\x00") {
            chunk = &chunk[..idx];
        }
        if let Ok(s) = std::str::from_utf8(chunk) {
            let clean = ctrl_re.replace_all(s, "").trim().to_string();
            if !clean.is_empty() && looks_like_text(&clean) {
                return Some(clean);
            }
        }
    }
    None
}

fn decode_message_payload(raw_bytes: Option<&[u8]>, raw_str: Option<&str>, comp: Option<&[u8]>) -> String {
    for cand in [comp, raw_bytes].into_iter().flatten() {
        if cand.len() >= 4 && &cand[..4] == b"\x28\xb5\x2f\xfd" {
            if let Ok(dec) = zstd::bulk::decompress(cand, 262_144) {
                let s = String::from_utf8_lossy(&dec).trim().to_string();
                if !s.is_empty() {
                    return s;
                }
            }
        }
        if let Some(ext) = extract_text_from_blob(cand) {
            return ext;
        }
        if let Ok(s) = std::str::from_utf8(cand) {
            let trimmed = s.trim();
            if !trimmed.is_empty() && looks_like_text(trimmed) {
                return trimmed.to_string();
            }
        }
    }
    raw_str.unwrap_or("").to_string()
}

pub fn find_account_dirs(db_dir: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    // Level 3 tolerance: user pointed directly to .../xwechat_files/<wxid>/db_storage
    if db_dir
        .file_name()
        .and_then(|s| s.to_str())
        .map(|s| s.eq_ignore_ascii_case("db_storage"))
        .unwrap_or(false)
        && db_dir.is_dir()
    {
        if let Some(parent) = db_dir.parent() {
            return vec![parent.to_path_buf()];
        }
    }
    // Level 2 tolerance: user pointed directly to .../xwechat_files/<wxid>
    if db_dir.join("db_storage").is_dir() {
        return vec![db_dir.to_path_buf()];
    }
    // Level 1 (standard): .../xwechat_files containing <wxid>/db_storage
    if let Ok(entries) = fs::read_dir(db_dir) {
        for e in entries.flatten() {
            let p = e.path();
            if p.join("db_storage").is_dir() {
                out.push(p);
            }
        }
    }
    out.sort();
    out
}

pub fn collect_db_files(account_dir: &Path) -> BTreeMap<String, PathBuf> {
    let storage = account_dir.join("db_storage");
    let mut files = BTreeMap::new();
    if !storage.is_dir() {
        return files;
    }
    for entry in WalkDir::new(&storage).into_iter().flatten() {
        if !entry.file_type().is_file() {
            continue;
        }
        let p = entry.path();
        let fname = p.file_name().and_then(|s| s.to_str()).unwrap_or("");
        if fname.ends_with(".db") && !fname.ends_with("-wal") && !fname.ends_with("-shm") {
            if let Ok(rel) = p.strip_prefix(&storage) {
                let rel_str = rel.to_string_lossy().replace('\\', "/");
                files.insert(rel_str, p.to_path_buf());
            }
        }
    }
    files
}

#[derive(Clone)]
pub struct WeChatDb {
    pub db_dir: PathBuf,
    pub wxid: String,
    pub account_dir: PathBuf,
    pub workdir: PathBuf,
    pub key_store: WeChatKeyStore,
    pub db_files: BTreeMap<String, PathBuf>,
    pub msg_shards: Vec<String>,
    open_lock: Arc<Mutex<()>>,
}

/// Normalize Linux/Windows WeChat 4.x account directory names such as
/// `wxid_bkqhqgia26m522_9c5d` by stripping the trailing `_<4 hex chars>` suffix.
pub fn normalize_account_wxid(dir_name: &str) -> String {
    let trimmed = dir_name.trim();
    if trimmed.starts_with("wxid_") {
        if let Some((base, suffix)) = trimmed.rsplit_once('_') {
            if base.len() > "wxid_".len()
                && suffix.len() == 4
                && suffix.chars().all(|c| c.is_ascii_hexdigit())
            {
                return base.to_string();
            }
        }
    }
    trimmed.to_string()
}

pub fn is_numeric_message_shard(rel: &str) -> bool {
    rel.strip_prefix("message/message_")
        .and_then(|s| s.strip_suffix(".db"))
        .map(|mid| !mid.is_empty() && mid.chars().all(|c| c.is_ascii_digit()))
        .unwrap_or(false)
}

impl WeChatDb {
    pub fn open(db_dir: PathBuf, key_store: WeChatKeyStore) -> anyhow::Result<Self> {
        let accounts = find_account_dirs(&db_dir);
        if accounts.is_empty() {
            anyhow::bail!("在 {} 下未发现有效账号 db_storage 目录", db_dir.display());
        }
        let mut best = accounts[0].clone();
        let mut best_mtime = 0u128;
        for acc in &accounts {
            let mut latest = 0u128;
            for entry in WalkDir::new(acc.join("db_storage")).into_iter().flatten() {
                if let Ok(meta) = entry.metadata() {
                    if let Ok(mt) = meta.modified() {
                        let ns = mt.duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
                        latest = latest.max(ns);
                    }
                }
            }
            if latest >= best_mtime {
                best_mtime = latest;
                best = acc.clone();
            }
        }
        let raw_dir_name = best
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("")
            .to_string();
        let wxid = normalize_account_wxid(&raw_dir_name);
        let workdir = std::env::temp_dir()
            .join("agy_rust_wechat_db")
            .join(&raw_dir_name);
        let _ = fs::create_dir_all(&workdir);
        // Clean stale temporary snapshot artifacts left over from killed processes
        if let Ok(entries) = fs::read_dir(&workdir) {
            for entry in entries.flatten() {
                let p = entry.path();
                if p.is_file() {
                    let fname = p.file_name().and_then(|s| s.to_str()).unwrap_or("");
                    if fname.contains(".tmp.") {
                        let _ = fs::remove_file(&p);
                    }
                }
            }
        }
        let db_files = collect_db_files(&best);
        let mut msg_shards: Vec<String> = db_files
            .keys()
            .filter(|r| is_numeric_message_shard(r))
            .cloned()
            .collect();
        if msg_shards.is_empty() {
            msg_shards = db_files
                .keys()
                .filter(|r| {
                    r.contains("message")
                        && r.ends_with(".db")
                        && !r.contains("fts")
                        && !r.contains("resource")
                        && !r.contains("biz_message")
                        && !r.contains("media")
                        && !r.contains("weclaw")
                })
                .cloned()
                .collect();
        }
        msg_shards.sort();

        Ok(Self {
            db_dir,
            wxid,
            account_dir: best,
            workdir,
            key_store,
            db_files,
            msg_shards,
            open_lock: Arc::new(Mutex::new(())),
        })
    }

    pub fn has_working_key(&self) -> bool {
        let test_rel = ["contact/contact.db", "session/session.db"]
            .into_iter()
            .find(|r| self.db_files.contains_key(*r))
            .map(|s| s.to_string())
            .or_else(|| self.db_files.keys().next().cloned());

        let Some(rel) = test_rel else {
            return false;
        };
        let Some(src) = self.db_files.get(&rel) else {
            return false;
        };
        if let Some((kb, is_pp)) = self.key_store.get_key_for_db(&rel) {
            if verify_key_on_db(src, &kb, is_pp) {
                return true;
            }
        }
        if let Ok(mut f) = File::open(src) {
            let mut magic = [0u8; 16];
            if f.read_exact(&mut magic).is_ok() && &magic == SQLITE_MAGIC {
                return true;
            }
        }
        false
    }

    pub fn open_conn(&self, rel: &str) -> Option<Connection> {
        let norm = rel.replace('\\', "/");
        let src = self.db_files.get(&norm)?;
        let _g = self.open_lock.lock().unwrap();
        let dst = self.workdir.join(norm.replace('/', "__"));

        if let Some((kb, is_pp)) = self.key_store.get_key_for_db(&norm) {
            let _ = decrypt_db_to_snapshot(src, &dst, &kb, is_pp);
        } else {
            let mut is_plain = false;
            if let Ok(mut f) = File::open(src) {
                let mut m = [0u8; 16];
                is_plain = f.read_exact(&mut m).is_ok() && &m == SQLITE_MAGIC;
            }
            if is_plain {
                let _ = decrypt_db_to_snapshot(src, &dst, &[0u8; 32], false);
            }
        }

        if dst.exists() {
            Connection::open_with_flags(&dst, OpenFlags::SQLITE_OPEN_READ_ONLY).ok()
        } else {
            None
        }
    }

    pub fn get_self_nickname(&self) -> String {
        let Some(c) = self.open_conn("contact/contact.db") else {
            return String::new();
        };
        let raw_dir_name = self
            .account_dir
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("")
            .to_string();
        for cand in [self.wxid.as_str(), raw_dir_name.as_str()] {
            if cand.is_empty() {
                continue;
            }
            if let Ok(nick) = c.query_row(
                "SELECT nick_name, remark FROM contact WHERE username = ?",
                [cand],
                |r| {
                    let n: Option<String> = r.get(0)?;
                    let rm: Option<String> = r.get(1)?;
                    Ok(n.filter(|s| !s.trim().is_empty())
                        .or(rm)
                        .unwrap_or_default()
                        .trim()
                        .to_string())
                },
            ) {
                if !nick.is_empty() {
                    return nick;
                }
            }
        }
        String::new()
    }

    pub fn get_nickname(&self, username: &str) -> String {
        let Some(c) = self.open_conn("contact/contact.db") else {
            return String::new();
        };
        for tbl in ["contact", "stranger"] {
            let sql = format!("SELECT remark, nick_name FROM {} WHERE username = ?", tbl);
            if let Ok(name) = c.query_row(&sql, [username], |r| {
                let rm: Option<String> = r.get(0)?;
                let nk: Option<String> = r.get(1)?;
                Ok(rm
                    .filter(|s| !s.trim().is_empty())
                    .or(nk)
                    .unwrap_or_default()
                    .trim()
                    .to_string())
            }) {
                if !name.is_empty() {
                    return name;
                }
            }
        }
        String::new()
    }

    pub fn get_chatroom_ext_buffer(&self, chatroom_id: &str) -> Option<Vec<u8>> {
        let c = self.open_conn("contact/contact.db")?;
        c.query_row(
            "SELECT ext_buffer FROM chat_room WHERE username = ?",
            [chatroom_id],
            |r| r.get::<_, Vec<u8>>(0),
        )
        .ok()
    }

    pub fn get_available_groups(&self) -> Vec<ChatItem> {
        let mut map: HashMap<String, (ChatItem, i64)> = HashMap::new();

        // 1. Saved group contacts & chat_room entries from contact.db
        if let Some(c) = self.open_conn("contact/contact.db") {
            if let Ok(mut stmt) = c.prepare(
                "SELECT username, nick_name, remark FROM contact WHERE username LIKE '%@chatroom'",
            ) {
                if let Ok(rows) = stmt.query_map([], |r| {
                    let id: String = r.get(0)?;
                    let nick: String = r.get::<_, Option<String>>(1)?.unwrap_or_default();
                    let remark: String = r.get::<_, Option<String>>(2)?.unwrap_or_default();
                    let name = if !remark.trim().is_empty() {
                        remark.trim().to_string()
                    } else if !nick.trim().is_empty() {
                        nick.trim().to_string()
                    } else {
                        id.clone()
                    };
                    Ok(ChatItem {
                        id,
                        name,
                        nickname: nick,
                        remark,
                        member_count: 0,
                        chat_type: "group".to_string(),
                    })
                }) {
                    for item in rows.flatten() {
                        if !item.id.is_empty() {
                            map.insert(item.id.clone(), (item, 0));
                        }
                    }
                }
            }
            if let Ok(mut stmt) =
                c.prepare("SELECT username FROM chat_room WHERE username LIKE '%@chatroom'")
            {
                if let Ok(rows) = stmt.query_map([], |r| r.get::<_, String>(0)) {
                    for id in rows.flatten() {
                        if !id.is_empty() {
                            map.entry(id.clone()).or_insert_with(|| {
                                (
                                    ChatItem {
                                        id: id.clone(),
                                        name: id,
                                        nickname: String::new(),
                                        remark: String::new(),
                                        member_count: 0,
                                        chat_type: "group".to_string(),
                                    },
                                    0,
                                )
                            });
                        }
                    }
                }
            }
        }

        // 2. Unsaved & recent groups from session.db (SessionTable / session)
        if let Some(sc) = self.open_conn("session/session.db") {
            for tbl in ["SessionTable", "session"] {
                let sql = format!(
                    "SELECT username, last_timestamp FROM {} WHERE username LIKE '%@chatroom'",
                    tbl
                );
                if let Ok(mut stmt) = sc.prepare(&sql) {
                    if let Ok(rows) = stmt.query_map([], |r| {
                        Ok((
                            r.get::<_, String>(0)?,
                            r.get::<_, Option<i64>>(1)?.unwrap_or(0),
                        ))
                    }) {
                        for (id, ts) in rows.flatten() {
                            if id.is_empty() {
                                continue;
                            }
                            let entry = map.entry(id.clone()).or_insert_with(|| {
                                (
                                    ChatItem {
                                        id: id.clone(),
                                        name: id,
                                        nickname: String::new(),
                                        remark: String::new(),
                                        member_count: 0,
                                        chat_type: "group".to_string(),
                                    },
                                    0,
                                )
                            });
                            if ts > entry.1 {
                                entry.1 = ts;
                            }
                        }
                        break;
                    }
                }
            }
        }

        // 3. Groups discovered in message shards (Name2Id + Msg_* latest create_time fallback)
        for shard in &self.msg_shards {
            let Some(mc) = self.open_conn(shard) else {
                continue;
            };
            if let Ok(mut stmt) =
                mc.prepare("SELECT user_name FROM Name2Id WHERE user_name LIKE '%@chatroom'")
            {
                if let Ok(rows) = stmt.query_map([], |r| r.get::<_, String>(0)) {
                    for id in rows.flatten() {
                        if !id.is_empty() {
                            map.entry(id.clone()).or_insert_with(|| {
                                (
                                    ChatItem {
                                        id: id.clone(),
                                        name: id,
                                        nickname: String::new(),
                                        remark: String::new(),
                                        member_count: 0,
                                        chat_type: "group".to_string(),
                                    },
                                    0,
                                )
                            });
                        }
                    }
                }
            }
            let msg_tables = Self::list_msg_tables(&mc);
            for (id, (_, ts)) in map.iter_mut() {
                if *ts > 0 {
                    continue;
                }
                let tbl = Self::msg_table_for_username(id);
                if msg_tables.iter().any(|t| t == &tbl) {
                    let sql = format!("SELECT MAX(create_time) FROM {}", tbl);
                    if let Ok(max_ts) = mc.query_row(&sql, [], |r| r.get::<_, Option<f64>>(0)) {
                        if let Some(t) = max_ts {
                            *ts = (t as i64).max(*ts);
                        }
                    }
                }
            }
        }

        let mut items: Vec<(ChatItem, i64)> = map.into_values().collect();
        items.sort_by(|(a, ta), (b, tb)| {
            let a_named = a.name != a.id;
            let b_named = b.name != b.id;
            tb.cmp(ta)
                .then_with(|| b_named.cmp(&a_named))
                .then_with(|| a.name.cmp(&b.name))
        });
        items.into_iter().map(|(item, _)| item).collect()
    }

    pub fn get_available_contacts(&self) -> Vec<ChatItem> {
        let mut out = Vec::new();
        let mut seen = std::collections::HashSet::new();
        if let Some(c) = self.open_conn("contact/contact.db") {
            if let Ok(mut stmt) = c.prepare(
                "SELECT username, nick_name, remark FROM contact \
                 WHERE username NOT LIKE '%@chatroom' AND username NOT LIKE 'gh_%' \
                 AND username NOT IN ('notifymessage', 'weixin', 'fmessage', 'medianote', 'filehelper') \
                 ORDER BY CASE WHEN remark IS NOT NULL AND remark != '' THEN 0 ELSE 1 END, nick_name ASC",
            ) {
                if let Ok(rows) = stmt.query_map([], |r| {
                    Ok((
                        r.get::<_, String>(0)?,
                        r.get::<_, Option<String>>(1)?.unwrap_or_default(),
                        r.get::<_, Option<String>>(2)?.unwrap_or_default(),
                    ))
                }) {
                    for (uid, nick, remark) in rows.flatten() {
                        if uid.is_empty() || !seen.insert(uid.clone()) {
                            continue;
                        }
                        let disp = if !remark.trim().is_empty() {
                            remark.trim().to_string()
                        } else if !nick.trim().is_empty() {
                            nick.trim().to_string()
                        } else {
                            uid.clone()
                        };
                        out.push(ChatItem {
                            id: uid,
                            name: disp,
                            nickname: nick,
                            remark,
                            member_count: 0,
                            chat_type: "contact".to_string(),
                        });
                    }
                }
            }
        }
        out
    }

    pub fn msg_table_for_username(username: &str) -> String {
        let mut hasher = Md5::new();
        hasher.update(username.as_bytes());
        format!("Msg_{}", hex::encode(hasher.finalize()))
    }

    fn list_msg_tables(c: &Connection) -> Vec<String> {
        let mut stmt = match c.prepare(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%'",
        ) {
            Ok(s) => s,
            Err(_) => return vec![],
        };
        stmt.query_map([], |r| r.get::<_, String>(0))
            .map(|it| it.flatten().collect())
            .unwrap_or_default()
    }

    fn row_to_msg(&self, username: &str, r: &Row) -> rusqlite::Result<WeChatMessage> {
        let get_i64 = |col: &str, def: i64| -> i64 {
            r.get::<_, Option<i64>>(col).ok().flatten().unwrap_or(def)
        };
        let get_f64 = |col: &str, def: f64| -> f64 {
            r.get::<_, Option<f64>>(col).ok().flatten().unwrap_or(def)
        };
        let raw_str = r.get::<_, Option<String>>("message_content").ok().flatten();
        let raw_bytes = r.get::<_, Option<Vec<u8>>>("message_content").ok().flatten();
        let comp_bytes = r.get::<_, Option<Vec<u8>>>("compress_content").ok().flatten();
        let text = decode_message_payload(raw_bytes.as_deref(), raw_str.as_deref(), comp_bytes.as_deref());

        let status = get_i64("status", 0);
        let origin_source = get_i64("origin_source", 0);
        let create_time = get_f64("create_time", 0.0);
        let sort_seq = get_i64("sort_seq", (create_time * 1000.0) as i64);
        let packed_info_data = r
            .get::<_, Option<Vec<u8>>>("packed_info_data")
            .ok()
            .flatten()
            .unwrap_or_default();
        let server_id = r
            .get::<_, Option<i64>>("server_id")
            .ok()
            .flatten()
            .map(|v| v.to_string())
            .or_else(|| r.get::<_, Option<String>>("server_id").ok().flatten())
            .unwrap_or_default();

        let sender_username = if status == 2 || origin_source == 1 {
            self.wxid.clone()
        } else if !username.ends_with("@chatroom") {
            username.to_string()
        } else {
            String::new()
        };

        Ok(WeChatMessage {
            username: username.to_string(),
            sender_username,
            local_id: get_i64("local_id", 0),
            local_type: get_i64("local_type", 1),
            content: text.clone(),
            raw_content: text,
            create_time,
            sort_seq,
            server_id,
            status,
            origin_source,
            packed_info_data,
        })
    }

    pub fn get_messages(&self, username: &str, limit: usize) -> Vec<WeChatMessage> {
        if username.is_empty() {
            return vec![];
        }
        let target_tbl = Self::msg_table_for_username(username);
        let mut out = Vec::new();
        for shard in &self.msg_shards {
            let Some(c) = self.open_conn(shard) else {
                continue;
            };
            if !Self::list_msg_tables(&c).iter().any(|t| t == &target_tbl) {
                continue;
            }
            let sql = format!(
                "SELECT * FROM {} ORDER BY create_time DESC, sort_seq DESC LIMIT ?",
                target_tbl
            );
            if let Ok(mut stmt) = c.prepare(&sql) {
                if let Ok(rows) = stmt.query_map([limit.max(1) as i64], |r| self.row_to_msg(username, r)) {
                    let mut batch: Vec<WeChatMessage> = rows.flatten().collect();
                    batch.reverse();
                    out.extend(batch);
                }
            };
        }
        out.sort_by(|a, b| {
            a.create_time
                .partial_cmp(&b.create_time)
                .unwrap_or(std::cmp::Ordering::Equal)
                .then(a.sort_seq.cmp(&b.sort_seq))
        });
        if out.len() > limit {
            out.drain(0..out.len() - limit);
        }
        out
    }

    pub fn lookup_message_by_svrid(
        &self,
        username: &str,
        svrid: &str,
        create_time: f64,
    ) -> Option<WeChatMessage> {
        if username.is_empty() || (svrid.trim().is_empty() && create_time <= 0.0) {
            return None;
        }
        let target_tbl = Self::msg_table_for_username(username);
        let svrid_trim = svrid.trim();
        for shard in &self.msg_shards {
            let Some(c) = self.open_conn(shard) else {
                continue;
            };
            if !Self::list_msg_tables(&c).iter().any(|t| t == &target_tbl) {
                continue;
            }
            if !svrid_trim.is_empty() {
                let sql = format!(
                    "SELECT * FROM {} WHERE CAST(server_id AS TEXT) = ?1 LIMIT 1",
                    target_tbl
                );
                if let Ok(mut stmt) = c.prepare(&sql) {
                    if let Ok(mut rows) = stmt.query_map([svrid_trim], |r| self.row_to_msg(username, r)) {
                        if let Some(Ok(msg)) = rows.next() {
                            return Some(msg);
                        }
                    }
                }
            }
            if create_time > 0.0 {
                let sql = format!(
                    "SELECT * FROM {} WHERE ABS(create_time - ?1) <= 2.5 AND local_type IN (3, 47) ORDER BY ABS(create_time - ?1) ASC LIMIT 1",
                    target_tbl
                );
                if let Ok(mut stmt) = c.prepare(&sql) {
                    if let Ok(mut rows) = stmt.query_map([create_time], |r| self.row_to_msg(username, r)) {
                        if let Some(Ok(msg)) = rows.next() {
                            return Some(msg);
                        }
                    }
                }
            }
        }
        None
    }

    pub fn init_watermarks(&self) -> HashMap<String, (f64, i64)> {
        let mut wm = HashMap::new();
        for shard in &self.msg_shards {
            let Some(c) = self.open_conn(shard) else {
                continue;
            };
            for tbl in Self::list_msg_tables(&c) {
                let sql = format!(
                    "SELECT create_time, sort_seq FROM {} ORDER BY create_time DESC, sort_seq DESC LIMIT 1",
                    tbl
                );
                let pair = c
                    .query_row(&sql, [], |r| {
                        Ok((
                            r.get::<_, Option<f64>>(0)?.unwrap_or(0.0),
                            r.get::<_, Option<i64>>(1)?.unwrap_or(0),
                        ))
                    })
                    .unwrap_or((0.0, 0));
                wm.insert(tbl, pair);
            }
        }
        wm
    }

    pub fn scan_new_messages_since(
        &self,
        watermarks: &mut HashMap<String, (f64, i64)>,
    ) -> Vec<WeChatMessage> {
        let mut hash_to_user: HashMap<String, String> = HashMap::new();
        if let Some(cc) = self.open_conn("contact/contact.db") {
            if let Ok(mut stmt) = cc.prepare("SELECT username FROM contact") {
                if let Ok(rows) = stmt.query_map([], |r| r.get::<_, String>(0)) {
                    for u in rows.flatten() {
                        hash_to_user.insert(Self::msg_table_for_username(&u), u);
                    }
                }
            }
        }
        if let Some(sc) = self.open_conn("session/session.db") {
            for tbl in ["SessionTable", "session"] {
                let sql = format!("SELECT username FROM {}", tbl);
                if let Ok(mut stmt) = sc.prepare(&sql) {
                    if let Ok(rows) = stmt.query_map([], |r| r.get::<_, String>(0)) {
                        for u in rows.flatten() {
                            hash_to_user.insert(Self::msg_table_for_username(&u), u);
                        }
                        break;
                    }
                }
            }
        }

        let mut new_msgs = Vec::new();
        for shard in &self.msg_shards {
            let Some(c) = self.open_conn(shard) else {
                continue;
            };
            if let Ok(mut nstmt) = c.prepare("SELECT user_name FROM Name2Id") {
                if let Ok(nrows) = nstmt.query_map([], |r| r.get::<_, String>(0)) {
                    for u in nrows.flatten() {
                        if !u.is_empty() {
                            hash_to_user.insert(Self::msg_table_for_username(&u), u);
                        }
                    }
                }
            }
            for tbl in Self::list_msg_tables(&c) {
                let uname = hash_to_user.get(&tbl).cloned().unwrap_or_else(|| tbl.clone());
                let (last_ct, last_seq) = watermarks.get(&tbl).copied().unwrap_or((0.0, 0));
                let sql = format!(
                    "SELECT * FROM {} WHERE create_time > ?1 OR (create_time = ?1 AND sort_seq > ?2) \
                     ORDER BY create_time ASC, sort_seq ASC",
                    tbl
                );
                {
                    if let Ok(mut stmt) = c.prepare(&sql) {
                        if let Ok(rows) = stmt.query_map(params![last_ct, last_seq], |r| self.row_to_msg(&uname, r)) {
                            for m in rows.flatten() {
                                let cur = watermarks.get(&tbl).copied().unwrap_or((0.0, 0));
                                if m.create_time > cur.0
                                    || (m.create_time == cur.0 && m.sort_seq > cur.1)
                                {
                                    watermarks.insert(tbl.clone(), (m.create_time, m.sort_seq));
                                }
                                new_msgs.push(m);
                            }
                        }
                    }
                }
            }
        }
        new_msgs.sort_by(|a, b| {
            a.create_time
                .partial_cmp(&b.create_time)
                .unwrap_or(std::cmp::Ordering::Equal)
                .then(a.sort_seq.cmp(&b.sort_seq))
        });
        new_msgs
    }
}

pub fn spawn_listener<F>(
    db: WeChatDb,
    interval_ms: Arc<Mutex<u64>>,
    stop_flag: Arc<std::sync::atomic::AtomicBool>,
    on_msg: F,
) -> std::thread::JoinHandle<()>
where
    F: Fn(WeChatMessage) + Send + Sync + 'static,
{
    std::thread::spawn(move || {
        let mut watermarks = db.init_watermarks();
        while !stop_flag.load(std::sync::atomic::Ordering::Relaxed) {
            let msgs = db.scan_new_messages_since(&mut watermarks);
            for m in msgs {
                if stop_flag.load(std::sync::atomic::Ordering::Relaxed) {
                    break;
                }
                on_msg(m);
            }
            let ms = *interval_ms.lock().unwrap();
            std::thread::sleep(Duration::from_millis(ms.max(200)));
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use aes::cipher::{block_padding::NoPadding, BlockEncryptMut};
    use cbc::Encryptor;

    type Aes256CbcEnc = Encryptor<aes::Aes256>;

    fn encrypt_sqlite_for_test(plain_path: &Path, enc_path: &Path, key: &[u8]) {
        let mut raw = fs::read(plain_path).unwrap();
        if raw[20] != RESERVE_SZ as u8 {
            let tmp_copy = plain_path.with_extension("rsv_tmp");
            fs::copy(plain_path, &tmp_copy).unwrap();
            let mut f = fs::OpenOptions::new().write(true).open(&tmp_copy).unwrap();
            f.seek(SeekFrom::Start(20)).unwrap();
            f.write_all(&[RESERVE_SZ as u8]).unwrap();
            drop(f);
            let vc = Connection::open(&tmp_copy).unwrap();
            vc.execute_batch("VACUUM;").unwrap();
            drop(vc);
            raw = fs::read(&tmp_copy).unwrap();
            let _ = fs::remove_file(tmp_copy);
        }

        let salt = b"\x11\x22\x33\x44\x55\x66\x77\x88\x99\xaa\xbb\xcc\xdd\xee\xff\x00";
        let mut mac_salt = [0u8; 16];
        for i in 0..16 {
            mac_salt[i] = salt[i] ^ 0x3a;
        }
        let mut mac_key = [0u8; 32];
        pbkdf2_hmac::<Sha512>(&key[..32], &mac_salt, 2, &mut mac_key);

        let total = raw.len() / PAGE_SZ;
        let mut out = Vec::with_capacity(raw.len());
        for pgno in 1..=total {
            let page = &raw[(pgno - 1) * PAGE_SZ..pgno * PAGE_SZ];
            let mut iv = [0u8; 16];
            for (i, b) in iv.iter_mut().enumerate() {
                *b = ((pgno + i) & 0xFF) as u8;
            }
            let enc = Aes256CbcEnc::new_from_slices(&key[..32], &iv).unwrap();
            let mut buf = if pgno == 1 {
                page[16..PAGE_SZ - RESERVE_SZ].to_vec()
            } else {
                page[..PAGE_SZ - RESERVE_SZ].to_vec()
            };
            let len = buf.len();
            let cipher = enc.encrypt_padded_mut::<NoPadding>(&mut buf, len).unwrap();
            if pgno == 1 {
                out.extend_from_slice(salt);
            }
            out.extend_from_slice(cipher);
            out.extend_from_slice(&iv);
            let mut mac = HmacSha512::new_from_slice(&mac_key).unwrap();
            mac.update(cipher);
            mac.update(&iv);
            mac.update(&(pgno as u32).to_le_bytes());
            out.extend_from_slice(&mac.finalize().into_bytes());
        }
        fs::create_dir_all(enc_path.parent().unwrap()).unwrap();
        fs::write(enc_path, out).unwrap();
    }

    #[test]
    fn test_verify_and_decrypt_48_byte_key_plus_salt() {
        let tmp = tempfile::tempdir().unwrap();
        let plain = tmp.path().join("plain48.db");
        {
            let c = Connection::open(&plain).unwrap();
            c.execute_batch("PRAGMA page_size = 4096; CREATE TABLE t (id INTEGER PRIMARY KEY);")
                .unwrap();
        }
        let key32: Vec<u8> = (10u8..=41u8).collect();
        let enc = tmp.path().join("enc48.db");
        encrypt_sqlite_for_test(&plain, &enc, &key32);

        let salt = read_db_salt(&enc).unwrap();
        let mut key48 = key32.clone();
        key48.extend_from_slice(&salt);
        assert!(verify_key_on_db(&enc, &key48, false));

        let mut wrong_salt_key48 = key32.clone();
        wrong_salt_key48.extend_from_slice(&[0u8; 16]);
        assert!(!verify_key_on_db(&enc, &wrong_salt_key48, false));

        let wrong_key48 = vec![0x55u8; 48];
        assert!(!verify_key_on_db(&enc, &wrong_key48, false));

        let out_snap = tmp.path().join("snap48.db");
        assert!(decrypt_db_to_snapshot(&enc, &out_snap, &key48, false));
        let conn = Connection::open(&out_snap).unwrap();
        let count: i64 = conn
            .query_row("SELECT count(*) FROM t", [], |r| r.get(0))
            .unwrap();
        assert_eq!(count, 0);
    }

    #[test]
    fn test_memory_salt_anchor_extraction() {
        let key32: Vec<u8> = (0x20u8..=0x3fu8).collect();
        let salt: [u8; 16] = *b"\x11\x22\x33\x44\x55\x66\x77\x88\x99\xaa\xbb\xcc\xdd\xee\xff\x00";
        let key_hex = hex::encode(&key32);
        let salt_hex = hex::encode(salt);

        let mut mem = vec![0u8; 768];
        // Case A: bare 64-hex + 32-salt-hex ASCII string (mixed uppercase)
        let bare = format!("{}{}", key_hex.to_uppercase(), salt_hex.to_uppercase());
        mem[32..32 + 96].copy_from_slice(bare.as_bytes());
        // Case B: binary struct [key32][u64 pad][salt16]
        mem[240..272].copy_from_slice(&key32);
        mem[280..296].copy_from_slice(&salt);
        // Case C: SQLCipher pragma x'<96hex>'
        let pragma = format!("PRAGMA key = \"x'{}{}'\";", key_hex, salt_hex);
        mem[350..350 + pragma.len()].copy_from_slice(pragma.as_bytes());
        // Case D: WCDB marker + nearby 32-byte key
        let wcdb_key: Vec<u8> = (0x41u8..=0x60u8).collect();
        mem[464..496].copy_from_slice(&wcdb_key);
        let wcdb_marker = b"com.Tencent.WCDB.Config.Cipher";
        mem[520..520 + wcdb_marker.len()].copy_from_slice(wcdb_marker);

        let salts = vec![("contact/contact.db".to_string(), salt, salt_hex)];
        let cands = extract_candidates_from_memory_slice(&mem, &salts);
        let mut expected48 = key32.clone();
        expected48.extend_from_slice(&salt);
        assert!(cands
            .iter()
            .any(|c| c.kind == CandidateKind::PragmaLiteral && c.bytes == expected48));
        assert!(cands
            .iter()
            .any(|c| c.kind == CandidateKind::SaltHexConcat && c.target_rel.as_deref() == Some("contact/contact.db") && c.bytes == expected48));
        assert!(cands
            .iter()
            .any(|c| c.kind == CandidateKind::BinaryStruct && c.target_rel.as_deref() == Some("contact/contact.db") && c.bytes == key32));
        assert!(cands
            .iter()
            .any(|c| c.kind == CandidateKind::WcdbMarker && c.bytes == wcdb_key));
    }

    #[test]
    fn test_find_sqlcipher_struct_offsets() {
        let mut buf = vec![0u8; 512];
        // Struct A at offset 32: kdf_iter=256000, fast_kdf_iter=2, and within 64B (at 48): page_sz=4096, reserve_sz=80, hmac_sz=64
        buf[32..36].copy_from_slice(&256_000u32.to_le_bytes());
        buf[36..40].copy_from_slice(&2u32.to_le_bytes());
        buf[48..52].copy_from_slice(&4096u32.to_le_bytes());
        buf[52..56].copy_from_slice(&80u32.to_le_bytes());
        buf[56..60].copy_from_slice(&64u32.to_le_bytes());

        // Struct B at offset 200: kdf_salt_sz=16, key_sz=32, iv_sz=16, block_sz=16
        buf[200..204].copy_from_slice(&16u32.to_le_bytes());
        buf[204..208].copy_from_slice(&32u32.to_le_bytes());
        buf[208..212].copy_from_slice(&16u32.to_le_bytes());
        buf[212..216].copy_from_slice(&16u32.to_le_bytes());

        // Struct C at offset 320: page_sz=4096, reserve_sz=48
        buf[320..324].copy_from_slice(&4096u32.to_le_bytes());
        buf[324..328].copy_from_slice(&48u32.to_le_bytes());

        let offs = find_sqlcipher_struct_offsets(&buf);
        assert_eq!(offs, vec![32, 200, 320]);
    }

    #[test]
    fn test_sqlcipher_decrypt_and_watermark() {
        let tmp = tempfile::tempdir().unwrap();
        let db_root = tmp.path().join("xwechat_files");
        let acc = db_root.join("wxid_test_rust");
        let storage = acc.join("db_storage");
        fs::create_dir_all(storage.join("contact")).unwrap();
        fs::create_dir_all(storage.join("message")).unwrap();

        let key: Vec<u8> = (1u8..=32u8).collect();
        let plain_c = tmp.path().join("plain_c.db");
        {
            let c = Connection::open(&plain_c).unwrap();
            c.execute_batch(
                "PRAGMA page_size = 4096;
                 CREATE TABLE contact (username TEXT PRIMARY KEY, nick_name TEXT, remark TEXT);
                 CREATE TABLE chat_room (username TEXT PRIMARY KEY, ext_buffer BLOB);
                 INSERT INTO contact VALUES ('wxid_test_rust', 'RustBot', '');
                 INSERT INTO contact VALUES ('grp@chatroom', 'Rust测试群', '');",
            )
            .unwrap();
        }
        let enc_c = storage.join("contact").join("contact.db");
        encrypt_sqlite_for_test(&plain_c, &enc_c, &key);
        assert!(verify_key_on_db(&enc_c, &key, false));

        let tbl = WeChatDb::msg_table_for_username("grp@chatroom");
        let plain_m = tmp.path().join("plain_m.db");
        {
            let c = Connection::open(&plain_m).unwrap();
            c.execute_batch(&format!(
                "PRAGMA page_size = 4096;
                 CREATE TABLE {} (local_id INTEGER PRIMARY KEY, local_type INTEGER, create_time REAL, message_content TEXT, compress_content BLOB, server_id TEXT, sort_seq INTEGER, status INTEGER, origin_source INTEGER);
                 INSERT INTO {} VALUES (1, 1, 1700000000, '历史消息', NULL, 's1', 1, 3, 0);",
                tbl, tbl
            ))
            .unwrap();
        }
        let enc_m = storage.join("message").join("message_0.db");
        encrypt_sqlite_for_test(&plain_m, &enc_m, &key);

        let ks = WeChatKeyStore::new(tmp.path().join("keys.json"));
        let db = WeChatDb::open(db_root, ks.clone()).unwrap();
        let (ok, _) = ks.import_keys(&hex::encode(&key), Some(&db.db_files));
        assert!(ok);
        assert!(db.has_working_key());
        assert_eq!(db.get_self_nickname(), "RustBot");

        let mut wm = db.init_watermarks();
        assert!(db.scan_new_messages_since(&mut wm).is_empty());

        {
            let c = Connection::open(&plain_m).unwrap();
            c.execute(
                &format!("INSERT INTO {} VALUES (2, 1, 1700000100, '新消息到来', NULL, 's2', 2, 3, 0)", tbl),
                [],
            )
            .unwrap();
        }
        encrypt_sqlite_for_test(&plain_m, &enc_m, &key);
        let news = db.scan_new_messages_since(&mut wm);
        assert_eq!(news.len(), 1);
        assert_eq!(news[0].content, "新消息到来");
    }

    #[test]
    fn test_import_keys_passphrase_json_and_all_keys_json() {
        let tmp = tempfile::tempdir().unwrap();
        let db_root = tmp.path().join("xwechat_files");
        let storage = db_root.join("wxid_pp").join("db_storage");
        fs::create_dir_all(storage.join("contact")).unwrap();

        // Prepare encrypted contact.db derived from a 32-byte binary passphrase
        let plain_c = tmp.path().join("plain_pp.db");
        {
            let c = Connection::open(&plain_c).unwrap();
            c.execute_batch("PRAGMA page_size = 4096; CREATE TABLE contact (username TEXT PRIMARY KEY);")
                .unwrap();
        }
        let salt = *b"\x11\x22\x33\x44\x55\x66\x77\x88\x99\xaa\xbb\xcc\xdd\xee\xff\x00";
        let bin_passphrase: Vec<u8> = (0x50u8..=0x6fu8).collect();
        let derived = derive_sqlcipher4_key(&bin_passphrase, &salt);
        let enc_c = storage.join("contact").join("contact.db");
        encrypt_sqlite_for_test(&plain_c, &enc_c, &derived);

        let mut db_files = BTreeMap::new();
        db_files.insert("contact/contact.db".to_string(), enc_c.clone());

        // 1. wxextract passphrase.json format
        let ks1 = WeChatKeyStore::new(tmp.path().join("ks1.json"));
        let pp_json = serde_json::json!({
            "version": 1,
            "passphrase": hex::encode(&bin_passphrase),
            "binary": "/opt/wechat/wechat"
        })
        .to_string();
        let (ok1, msg1) = ks1.import_keys(&pp_json, Some(&db_files));
        assert!(ok1, "passphrase.json import failed: {}", msg1);
        assert_eq!(
            ks1.get_key_for_db("contact/contact.db"),
            Some((derived.to_vec(), false))
        );

        // 2. wxextract all_keys.json nested format
        let ks2 = WeChatKeyStore::new(tmp.path().join("ks2.json"));
        let all_json = serde_json::json!({
            "db_storage/contact/contact.db": {
                "enc_key": hex::encode(derived),
                "salt": hex::encode(salt)
            }
        })
        .to_string();
        let (ok2, msg2) = ks2.import_keys(&all_json, Some(&db_files));
        assert!(ok2, "all_keys.json import failed: {}", msg2);
        assert_eq!(
            ks2.get_key_for_db("contact/contact.db"),
            Some((derived.to_vec(), false))
        );
    }

    #[test]
    fn test_is_numeric_message_shard_excludes_fts_and_resource() {
        assert!(is_numeric_message_shard("message/message_0.db"));
        assert!(is_numeric_message_shard("message/message_12.db"));
        assert!(!is_numeric_message_shard("message/message_fts.db"));
        assert!(!is_numeric_message_shard("message/message_resource.db"));
        assert!(!is_numeric_message_shard("message/biz_message_0.db"));
        assert!(!is_numeric_message_shard("message/media_0.db"));
        assert!(!is_numeric_message_shard("message/weclaw.db"));
    }

    #[test]
    fn test_normalize_account_wxid() {
        assert_eq!(
            normalize_account_wxid("wxid_bkqhqgia26m522_9c5d"),
            "wxid_bkqhqgia26m522"
        );
        assert_eq!(
            normalize_account_wxid("wxid_bkqhqgia26m522"),
            "wxid_bkqhqgia26m522"
        );
        assert_eq!(normalize_account_wxid("custom_account"), "custom_account");
    }

    #[test]
    fn test_read_wal_frames_ignores_uncommitted_tail() {
        let tmp = tempfile::tempdir().unwrap();
        let wal_path = tmp.path().join("test.db-wal");
        let mut raw = Vec::new();
        // 32-byte WAL header: magic=0x377F0682, fmt=3007000, pgsz=4096, ck=1, salt1=1..4, salt2=5..8
        raw.extend_from_slice(&0x377F0682u32.to_be_bytes());
        raw.extend_from_slice(&3007000u32.to_be_bytes());
        raw.extend_from_slice(&(PAGE_SZ as u32).to_be_bytes());
        raw.extend_from_slice(&1u32.to_be_bytes());
        let salt1 = [0x11u8, 0x22, 0x33, 0x44];
        let salt2 = [0x55u8, 0x66, 0x77, 0x88];
        raw.extend_from_slice(&salt1);
        raw.extend_from_slice(&salt2);
        raw.extend_from_slice(&[0u8; 8]); // checksum placeholder

        // Frame 1: committed (pgno=2, db_size=2)
        raw.extend_from_slice(&2u32.to_be_bytes());
        raw.extend_from_slice(&2u32.to_be_bytes());
        raw.extend_from_slice(&salt1);
        raw.extend_from_slice(&salt2);
        raw.extend_from_slice(&[0u8; 8]);
        raw.extend_from_slice(&vec![0xAAu8; PAGE_SZ]);

        // Frame 2: uncommitted tail (pgno=3, db_size=0)
        raw.extend_from_slice(&3u32.to_be_bytes());
        raw.extend_from_slice(&0u32.to_be_bytes());
        raw.extend_from_slice(&salt1);
        raw.extend_from_slice(&salt2);
        raw.extend_from_slice(&[0u8; 8]);
        raw.extend_from_slice(&vec![0xBBu8; PAGE_SZ]);

        fs::write(&wal_path, raw).unwrap();
        let frames = read_wal_frames(&wal_path);
        assert!(frames.contains_key(&2), "committed page 2 should be retained");
        assert!(!frames.contains_key(&3), "uncommitted page 3 should be ignored");
    }

    #[test]
    fn test_get_available_groups_merges_contact_session_and_name2id() {
        let tmp = tempfile::tempdir().unwrap();
        let db_root = tmp.path().join("xwechat_files");
        let acc = db_root.join("wxid_abc123_9c5d");
        let storage = acc.join("db_storage");
        fs::create_dir_all(storage.join("contact")).unwrap();
        fs::create_dir_all(storage.join("session")).unwrap();
        fs::create_dir_all(storage.join("message")).unwrap();

        {
            let c = Connection::open(storage.join("contact").join("contact.db")).unwrap();
            c.execute_batch(
                "CREATE TABLE contact (username TEXT PRIMARY KEY, nick_name TEXT, remark TEXT);
                 CREATE TABLE chat_room (username TEXT PRIMARY KEY, ext_buffer BLOB);
                 INSERT INTO contact VALUES ('wxid_abc123', 'SelfNick', '');
                 INSERT INTO contact VALUES ('111@chatroom', '已保存旧群', '');",
            )
            .unwrap();
        }
        {
            let s = Connection::open(storage.join("session").join("session.db")).unwrap();
            s.execute_batch(
                "CREATE TABLE SessionTable (username TEXT PRIMARY KEY, last_timestamp INTEGER);
                 INSERT INTO SessionTable VALUES ('111@chatroom', 1000);
                 INSERT INTO SessionTable VALUES ('222@chatroom', 2000);",
            )
            .unwrap();
        }
        {
            let m = Connection::open(storage.join("message").join("message_0.db")).unwrap();
            let tbl3 = WeChatDb::msg_table_for_username("333@chatroom");
            m.execute_batch(&format!(
                "CREATE TABLE Name2Id (user_name TEXT PRIMARY KEY);
                 INSERT INTO Name2Id VALUES ('333@chatroom');
                 CREATE TABLE {} (local_id INTEGER PRIMARY KEY, create_time REAL);",
                tbl3
            ))
            .unwrap();
            m.execute(&format!("INSERT INTO {} VALUES (1, 3000)", tbl3), [])
                .unwrap();
        }

        let ks = WeChatKeyStore::new(tmp.path().join("keys.json"));
        let db = WeChatDb::open(db_root, ks).unwrap();
        assert_eq!(db.wxid, "wxid_abc123");
        assert_eq!(db.get_self_nickname(), "SelfNick");

        let groups = db.get_available_groups();
        let ids: Vec<&str> = groups.iter().map(|g| g.id.as_str()).collect();
        assert_eq!(ids, vec!["333@chatroom", "222@chatroom", "111@chatroom"]);
        assert_eq!(groups[2].name, "已保存旧群");
    }
}
