use crate::bridge::parsers;
use crate::core::runtime_paths;
use aes::cipher::{generic_array::GenericArray, BlockDecrypt, KeyInit};
use md5::{Digest, Md5};
use once_cell::sync::Lazy;
use regex::Regex;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};
use walkdir::WalkDir;

static IMAGE_MD5_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r#"(?i)\bmd5\s*=\s*["']([0-9a-f]{16,64})["']"#).unwrap()
});
static IMAGE_LEN_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r#"(?i)\b(?:hd)?length\s*=\s*["'](\d+)["']"#).unwrap()
});
static TITLE_TAG_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?is)<title>(.*?)</title>").unwrap());

const V1_DAT_MAGIC: &[u8; 6] = b"\x07\x08V1\x08\x07";
const V2_DAT_MAGIC: &[u8; 6] = b"\x07\x08V2\x08\x07";
const V1_DAT_AES_KEY: &[u8; 16] = b"cfcd208495d565ef";
const V1_DEFAULT_TAIL_XOR: u8 = 0x37;
const PNG_IEND_MARKER: [u8; 8] = [0x49, 0x45, 0x4E, 0x44, 0xAE, 0x42, 0x60, 0x82];
const MAX_VISION_DIMENSION: u32 = 1280;

pub fn parse_v2_aes_key_bytes(key_str: &str) -> Option<[u8; 16]> {
    let trimmed = key_str.trim();
    if trimmed.len() < 16 {
        return None;
    }
    let mut out = [0u8; 16];
    out.copy_from_slice(&trimmed.as_bytes()[..16]);
    Some(out)
}

pub fn extract_dat_stem_from_packed_info(packed: &[u8]) -> Option<String> {
    if packed.is_empty() {
        return None;
    }
    let mut i = 0usize;
    while i < packed.len() {
        if packed[i].is_ascii_hexdigit() {
            let start = i;
            while i < packed.len() && packed[i].is_ascii_hexdigit() {
                i += 1;
            }
            if i - start == 32 {
                if let Ok(s) = std::str::from_utf8(&packed[start..i]) {
                    return Some(s.to_ascii_lowercase());
                }
            }
        } else {
            i += 1;
        }
    }
    None
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VisionImageRef {
    pub path: String,
    pub label: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ImageXmlInfo {
    pub md5: String,
    pub length: u64,
}

pub fn is_image_message(local_type: i64, body: &str) -> bool {
    local_type == 3 || body.contains("<img ") || body.contains("<img\t") || body.contains("<img\n")
}

pub fn is_emoji_message(local_type: i64, body: &str) -> bool {
    local_type == 47 || body.contains("<emoji ") || body.contains("<emoji>")
}

pub fn summarize_media_message(local_type: i64, body: &str) -> Option<String> {
    if is_image_message(local_type, body) {
        return Some("[图片]".to_string());
    }
    if is_emoji_message(local_type, body) {
        return Some("[动画表情]".to_string());
    }
    if local_type == 34 || body.contains("<voicemsg") {
        return Some("[语音]".to_string());
    }
    if local_type == 43 || body.contains("<videomsg") {
        return Some("[视频]".to_string());
    }
    let trimmed = body.trim_start();
    if trimmed.starts_with("<msg") || trimmed.starts_with("<?xml") {
        if let Some(cap) = TITLE_TAG_RE.captures(trimmed) {
            let t = html_escape::decode_html_entities(cap[1].trim()).trim().to_string();
            if !t.is_empty() {
                let short: String = t.chars().take(60).collect();
                let ellipsis = if t.chars().count() > 60 { "..." } else { "" };
                return Some(format!("[链接/卡片: {}{}]", short, ellipsis));
            }
        }
        return Some("[媒体/卡片消息]".to_string());
    }
    None
}

pub fn parse_image_xml(raw: &str) -> Option<ImageXmlInfo> {
    if raw.is_empty() || (!raw.contains("<img") && !raw.contains("md5")) {
        return None;
    }
    let decoded = html_escape::decode_html_entities(raw);
    let md5 = IMAGE_MD5_RE
        .captures(&decoded)
        .map(|c| c[1].to_lowercase())
        .unwrap_or_default();
    let length = IMAGE_LEN_RE
        .captures(&decoded)
        .and_then(|c| c[1].parse::<u64>().ok())
        .unwrap_or(0);
    if md5.is_empty() && length == 0 {
        None
    } else {
        Some(ImageXmlInfo { md5, length })
    }
}

fn decrypt_aes_xor_dat(
    data: &[u8],
    magic: &[u8; 6],
    aes_key: &[u8; 16],
    xor_key_hint: Option<u8>,
    is_v2: bool,
) -> Option<(Vec<u8>, &'static str, Option<u8>)> {
    if data.len() <= 15 || &data[..6] != magic {
        return None;
    }
    let aes_size = u32::from_le_bytes([data[6], data[7], data[8], data[9]]) as usize;
    let xor_size = u32::from_le_bytes([data[10], data[11], data[12], data[13]]) as usize;
    let body = &data[15..];
    if aes_size == 0 || aes_size > body.len() + 16 || xor_size > body.len() {
        return None;
    }

    let cipher = aes::Aes128::new_from_slice(aes_key).ok()?;
    let pad16 = aes_size + (16 - (aes_size % 16));
    let ceil16 = aes_size.div_ceil(16) * 16;
    let mut enc_lens = Vec::with_capacity(2);
    enc_lens.push(pad16);
    if ceil16 != pad16 {
        enc_lens.push(ceil16);
    }

    for enc_len in enc_lens {
        if enc_len == 0 || enc_len > body.len() || enc_len + xor_size > body.len() {
            continue;
        }
        let mut head = body[..enc_len].to_vec();
        for chunk in head.chunks_exact_mut(16) {
            cipher.decrypt_block(GenericArray::from_mut_slice(chunk));
        }

        // Validate PKCS#7 padding if present, otherwise slice to aes_size
        let head_plain = if let Some(&pad_byte) = head.last() {
            let p = pad_byte as usize;
            if p > 0
                && p <= 16
                && head.len() >= p
                && head[head.len() - p..].iter().all(|&b| b == pad_byte)
            {
                &head[..head.len() - p]
            } else {
                &head[..aes_size.min(head.len())]
            }
        } else {
            &head[..]
        };

        let tail_start = body.len().saturating_sub(xor_size);
        let middle = &body[enc_len..tail_start];
        let tail_enc = &body[tail_start..];

        let mut prefix = Vec::with_capacity(head_plain.len() + middle.len() + tail_enc.len());
        prefix.extend_from_slice(head_plain);
        prefix.extend_from_slice(middle);

        let head_ext = parsers::detect_image_ext(&prefix);
        if tail_enc.is_empty() {
            if let Some(ext) = head_ext {
                return Some((prefix, ext, xor_key_hint));
            }
            continue;
        }

        let mut candidates: Vec<(u8, bool)> = Vec::new();
        let push_cand = |cands: &mut Vec<(u8, bool)>, k: u8, exact: bool| {
            if let Some(pos) = cands.iter().position(|(x, _)| *x == k) {
                if exact {
                    cands[pos].1 = true;
                }
            } else {
                cands.push((k, exact));
            }
        };

        if let Some(h) = xor_key_hint {
            push_cand(&mut candidates, h, false);
        }
        if !is_v2 {
            push_cand(&mut candidates, V1_DEFAULT_TAIL_XOR, false);
        }

        // PNG 8-byte IEND trailer is virtually collision-free
        if head_ext == Some(".png") && tail_enc.len() >= 8 {
            let scan_start = tail_enc.len().saturating_sub(128);
            for pos in (scan_start..=tail_enc.len() - 8).rev() {
                let k = tail_enc[pos] ^ PNG_IEND_MARKER[0];
                if (1..8).all(|idx| (tail_enc[pos + idx] ^ k) == PNG_IEND_MARKER[idx]) {
                    push_cand(&mut candidates, k, true);
                    break;
                }
            }
        }

        // JPEG EOI FF D9: check end-of-tail first, then scan trailing 128B (some WeChat 4.1 JPEGs append metadata after EOI)
        if head_ext == Some(".jpg") && tail_enc.len() >= 2 {
            let n = tail_enc.len();
            let k_end = tail_enc[n - 1] ^ 0xD9;
            if (tail_enc[n - 2] ^ k_end) == 0xFF {
                push_cand(&mut candidates, k_end, true);
            }
            let scan_start = n.saturating_sub(128);
            let mut extra = 0usize;
            for pos in (scan_start..=n - 2).rev() {
                let k = tail_enc[pos] ^ 0xFF;
                if (tail_enc[pos + 1] ^ k) == 0xD9 {
                    push_cand(&mut candidates, k, false);
                    extra += 1;
                    if extra >= 12 {
                        break;
                    }
                }
            }
        }

        if candidates.is_empty() {
            candidates.push((V1_DEFAULT_TAIL_XOR, false));
        }

        // Fast path when a single candidate exists (e.g. V1 or known account xor_key_hint)
        if candidates.len() == 1 {
            let (k, exact) = candidates[0];
            let mut out = prefix;
            out.extend(tail_enc.iter().map(|b| b ^ k));
            if let Some(ext) = parsers::detect_image_ext(&out) {
                if is_v2 && image::load_from_memory(&out).is_err() {
                    continue;
                }
                return Some((out, ext, if exact { Some(k) } else { xor_key_hint }));
            }
            continue;
        }

        // Disambiguate multiple candidates with full image decode when available
        let mut fallback: Option<(Vec<u8>, &'static str, Option<u8>)> = None;
        for &(k, exact) in &candidates {
            let mut out = prefix.clone();
            out.extend(tail_enc.iter().map(|b| b ^ k));
            if let Some(ext) = parsers::detect_image_ext(&out) {
                if image::load_from_memory(&out).is_ok() {
                    let conf = if exact || is_v2 { Some(k) } else { xor_key_hint };
                    return Some((out, ext, conf));
                }
                if !is_v2 && fallback.is_none() {
                    let conf = if exact { Some(k) } else { None };
                    fallback = Some((out, ext, conf));
                }
            }
        }
        if let Some(fb) = fallback {
            return Some(fb);
        }
    }
    None
}

fn decrypt_v1_dat(data: &[u8]) -> Option<(Vec<u8>, &'static str)> {
    let (plain, ext, _) = decrypt_aes_xor_dat(data, V1_DAT_MAGIC, V1_DAT_AES_KEY, None, false)?;
    Some((plain, ext))
}

pub fn decrypt_v2_dat(
    data: &[u8],
    v2_aes_key: &[u8; 16],
    xor_key_hint: Option<u8>,
) -> Option<(Vec<u8>, &'static str, Option<u8>)> {
    decrypt_aes_xor_dat(data, V2_DAT_MAGIC, v2_aes_key, xor_key_hint, true)
}

fn decrypt_legacy_xor_dat(data: &[u8]) -> Option<(Vec<u8>, &'static str)> {
    if data.len() < 12 {
        return None;
    }
    const MAGICS: &[(&[u8], &str)] = &[
        (b"\xff\xd8\xff", ".jpg"),
        (b"\x89PNG\r\n\x1a\n", ".png"),
        (b"GIF87a", ".gif"),
        (b"GIF89a", ".gif"),
        (b"RIFF", ".webp"),
        (b"BM", ".bmp"),
    ];
    for &(magic, _ext) in MAGICS {
        if data.len() < magic.len() {
            continue;
        }
        let key = data[0] ^ magic[0];
        if magic
            .iter()
            .enumerate()
            .all(|(idx, &m)| (data[idx] ^ key) == m)
        {
            let plain: Vec<u8> = data.iter().map(|b| b ^ key).collect();
            if let Some(ext) = parsers::detect_image_ext(&plain) {
                return Some((plain, ext));
            }
        }
    }
    None
}

pub fn decrypt_wechat_dat_with_keys(
    data: &[u8],
    v2_aes_key: Option<&[u8; 16]>,
    xor_key_hint: Option<u8>,
) -> Option<(Vec<u8>, &'static str, Option<u8>)> {
    if let Some(ext) = parsers::detect_image_ext(data) {
        return Some((data.to_vec(), ext, None));
    }
    if data.len() > 15 && &data[..6] == V1_DAT_MAGIC {
        if let Some((plain, ext)) = decrypt_v1_dat(data) {
            return Some((plain, ext, None));
        }
    }
    if data.len() > 15 && &data[..6] == V2_DAT_MAGIC {
        if let Some(aes_key) = v2_aes_key {
            if let Some(res) = decrypt_v2_dat(data, aes_key, xor_key_hint) {
                return Some(res);
            }
        }
    }
    decrypt_legacy_xor_dat(data).map(|(p, e)| (p, e, None))
}

pub fn decrypt_wechat_dat(data: &[u8]) -> Option<(Vec<u8>, &'static str)> {
    let (plain, ext, _) = decrypt_wechat_dat_with_keys(data, None, None)?;
    Some((plain, ext))
}

fn account_base_root(account_dir: &Path) -> &Path {
    if account_dir.file_name().and_then(|s| s.to_str()) == Some("db_storage") {
        account_dir.parent().unwrap_or(account_dir)
    } else {
        account_dir
    }
}

fn collect_account_dat_samples(account_dir: &Path, limit: usize) -> Vec<PathBuf> {
    let base = account_base_root(account_dir);
    let roots = [base.join("msg").join("attach"), base.join("cache")];
    let mut hits: Vec<(u8, SystemTime, PathBuf)> = Vec::new();
    for root in roots {
        if !root.is_dir() {
            continue;
        }
        for entry in WalkDir::new(&root).max_depth(6).into_iter().flatten() {
            if !entry.file_type().is_file() {
                continue;
            }
            let p = entry.path();
            let fname = p
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .to_ascii_lowercase();
            if !fname.ends_with(".dat") {
                continue;
            }
            let fsize = entry.metadata().map(|m| m.len()).unwrap_or(0);
            if fsize <= 64 || fsize > 4 * 1024 * 1024 {
                continue;
            }
            let prio = if fname.ends_with("_t.dat") {
                2
            } else if fname.ends_with("_h.dat") {
                1
            } else {
                0
            };
            let mtime = entry
                .metadata()
                .ok()
                .and_then(|m| m.modified().ok())
                .unwrap_or(SystemTime::UNIX_EPOCH);
            hits.push((prio, mtime, p.to_path_buf()));
            if hits.len() >= limit * 4 {
                break;
            }
        }
    }
    hits.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| b.1.cmp(&a.1)));
    hits.into_iter().take(limit).map(|(_, _, p)| p).collect()
}

pub fn detect_account_xor_key(account_dir: &Path, v2_aes_key: &[u8; 16]) -> Option<u8> {
    let samples = collect_account_dat_samples(account_dir, 40);
    let mut counts: std::collections::BTreeMap<u8, usize> = std::collections::BTreeMap::new();
    for p in samples {
        let Ok(raw) = fs::read(&p) else {
            continue;
        };
        if raw.len() <= 15 || &raw[..6] != V2_DAT_MAGIC {
            continue;
        }
        if let Some((plain, ext, Some(xk))) = decrypt_v2_dat(&raw, v2_aes_key, None) {
            if image::load_from_memory(&plain).is_ok() {
                if ext == ".png" {
                    return Some(xk);
                }
                let e = counts.entry(xk).or_insert(0);
                *e += 1;
                if *e >= 2 {
                    return Some(xk);
                }
            }
        }
    }
    counts.into_iter().max_by_key(|(_, c)| *c).map(|(k, _)| k)
}

pub fn verify_v2_image_keys_on_account(
    account_dir: &Path,
    v2_aes_key: &[u8; 16],
    xor_key_hint: Option<u8>,
) -> Result<(PathBuf, &'static str, u32, u32), String> {
    let samples = collect_account_dat_samples(account_dir, 24);
    let mut saw_v2 = false;
    for p in samples {
        let Ok(raw) = fs::read(&p) else {
            continue;
        };
        if raw.len() <= 15 || &raw[..6] != V2_DAT_MAGIC {
            continue;
        }
        saw_v2 = true;
        if let Some((plain, ext, _)) = decrypt_v2_dat(&raw, v2_aes_key, xor_key_hint) {
            if let Ok(img) = image::load_from_memory(&plain) {
                return Ok((p, ext, img.width(), img.height()));
            }
        }
    }
    if saw_v2 {
        Err("检测到 V2 .dat 图片文件但未能通过当前密钥解密验证".to_string())
    } else {
        Err("当前账号目录下暂未发现 V2 .dat 图片样本".to_string())
    }
}

pub fn get_temp_vision_dir() -> PathBuf {
    let dir = runtime_paths::get_storage_dir().join("temp_vision");
    let _ = fs::create_dir_all(&dir);
    dir
}

pub fn cleanup_temp_vision_dir(max_age_secs: u64, max_files: usize) {
    let dir = get_temp_vision_dir();
    let Ok(entries) = fs::read_dir(&dir) else {
        return;
    };
    let now = SystemTime::now();
    let mut kept: Vec<(PathBuf, SystemTime)> = Vec::new();
    for entry in entries.flatten() {
        let p = entry.path();
        if !p.is_file() {
            continue;
        }
        let modified = entry
            .metadata()
            .and_then(|m| m.modified())
            .unwrap_or(SystemTime::UNIX_EPOCH);
        let age = now.duration_since(modified).map(|d| d.as_secs()).unwrap_or(0);
        if age > max_age_secs {
            let _ = fs::remove_file(&p);
        } else {
            kept.push((p, modified));
        }
    }
    if kept.len() > max_files {
        kept.sort_by_key(|(_, ts)| *ts);
        let remove_cnt = kept.len() - max_files;
        for (p, _) in kept.into_iter().take(remove_cnt) {
            let _ = fs::remove_file(p);
        }
    }
}

pub fn stage_vision_image_bytes(bytes: &[u8], ext: &str, tag: &str) -> Option<PathBuf> {
    if bytes.is_empty() || parsers::detect_image_ext(bytes).is_none() {
        return None;
    }
    // Fully decode image before staging so corrupted/truncated payloads never reach AI API
    let decoded = image::load_from_memory(bytes).ok()?;
    let dir = get_temp_vision_dir();
    let safe_tag: String = tag
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-')
        .take(40)
        .collect();
    let prefix = if safe_tag.is_empty() {
        "img".to_string()
    } else {
        safe_tag
    };

    let norm_ext = if ext.starts_with('.') {
        ext.to_lowercase()
    } else {
        format!(".{}", ext.to_lowercase())
    };

    let needs_resize = decoded.width() > MAX_VISION_DIMENSION || decoded.height() > MAX_VISION_DIMENSION;
    let target_img = if needs_resize {
        decoded.thumbnail(MAX_VISION_DIMENSION, MAX_VISION_DIMENSION)
    } else {
        decoded
    };

    // Re-encode when oversized (>1280px) or when format is non-PNG/JPEG (e.g. WebP / GIF / BMP)
    if needs_resize || !matches!(norm_ext.as_str(), ".jpg" | ".jpeg" | ".png") {
        let is_jpeg = matches!(norm_ext.as_str(), ".jpg" | ".jpeg");
        let out_ext = if is_jpeg { ".jpg" } else { ".png" };
        let fmt = if is_jpeg {
            image::ImageFormat::Jpeg
        } else {
            image::ImageFormat::Png
        };
        let mut encoded = std::io::Cursor::new(Vec::new());
        target_img.write_to(&mut encoded, fmt).ok()?;
        let out_bytes = encoded.into_inner();
        let short_hash = &hex::encode(Md5::digest(&out_bytes))[..12];
        let out_path = dir.join(format!("{}_{}{}", prefix, short_hash, out_ext));
        if out_path.is_file()
            && fs::metadata(&out_path).map(|m| m.len() > 0).unwrap_or(false)
        {
            cleanup_temp_vision_dir(600, 50);
            return Some(out_path);
        }
        if fs::write(&out_path, &out_bytes).is_ok() {
            cleanup_temp_vision_dir(600, 50);
            return Some(out_path);
        }
        return None;
    }

    let short_hash = &hex::encode(Md5::digest(bytes))[..12];
    let out_path = dir.join(format!("{}_{}{}", prefix, short_hash, norm_ext));
    if out_path.is_file()
        && fs::metadata(&out_path).map(|m| m.len() > 0).unwrap_or(false)
    {
        cleanup_temp_vision_dir(600, 50);
        return Some(out_path);
    }
    if fs::write(&out_path, bytes).is_ok() {
        cleanup_temp_vision_dir(600, 50);
        Some(out_path)
    } else {
        None
    }
}

fn try_stage_file(
    path: &Path,
    tag: &str,
    v2_aes_key: Option<&[u8; 16]>,
    xor_key_hint: Option<u8>,
) -> Option<PathBuf> {
    let raw = fs::read(path).ok()?;
    let (plain, ext, _) = decrypt_wechat_dat_with_keys(&raw, v2_aes_key, xor_key_hint)?;
    stage_vision_image_bytes(&plain, ext, tag)
}

fn chat_md5_hex(chat_id: &str) -> String {
    let mut h = Md5::new();
    h.update(chat_id.as_bytes());
    hex::encode(h.finalize())
}

fn collect_thumb_dirs(account_dir: &Path, chat_md5: &str) -> Vec<PathBuf> {
    let mut roots = vec![account_dir.to_path_buf()];
    if account_dir.file_name().and_then(|s| s.to_str()) == Some("db_storage") {
        if let Some(p) = account_dir.parent() {
            roots.push(p.to_path_buf());
        }
    }
    let mut dirs = Vec::new();
    for root in roots {
        let cache_dir = root.join("cache");
        if !cache_dir.is_dir() {
            continue;
        }
        let direct = cache_dir.join("Message").join(chat_md5).join("Thumb");
        if direct.is_dir() {
            dirs.push(direct);
        }
        if let Ok(entries) = fs::read_dir(&cache_dir) {
            for ent in entries.flatten() {
                let sub = ent.path().join("Message").join(chat_md5).join("Thumb");
                if sub.is_dir() {
                    dirs.push(sub);
                }
            }
        }
    }
    dirs
}

fn match_thumb_filename(
    fname: &str,
    local_id: Option<i64>,
    create_time: f64,
) -> Option<u8> {
    let low = fname.to_lowercase();
    if !low.ends_with(".jpg") && !low.ends_with(".png") && !low.ends_with(".dat") {
        return None;
    }
    let ct_int = if create_time > 0.0 {
        Some(create_time.round() as i64)
    } else {
        None
    };

    if let (Some(lid), Some(ct)) = (local_id, ct_int) {
        if lid > 0 {
            let exact = format!("{}_{}_thumb", lid, ct);
            if low.starts_with(&exact) {
                return Some(0);
            }
            for delta in [-2i64, -1, 1, 2] {
                let near = format!("{}_{}_thumb", lid, ct + delta);
                if low.starts_with(&near) {
                    return Some(1);
                }
            }
        }
    }
    if let Some(lid) = local_id {
        if lid > 0 && low.starts_with(&format!("{}_", lid)) && low.contains("thumb") {
            return Some(2);
        }
    }
    if let Some(ct) = ct_int {
        if low.contains(&format!("_{}_thumb", ct)) {
            return Some(3);
        }
        for delta in [-1i64, 1] {
            if low.contains(&format!("_{}_thumb", ct + delta)) {
                return Some(4);
            }
        }
    }
    None
}

fn dat_variant_priority(fname_lower: &str) -> u8 {
    if fname_lower.ends_with("_b.dat") {
        1
    } else if fname_lower.ends_with("_h.dat") {
        2
    } else if fname_lower.ends_with("_t.dat") {
        3
    } else if fname_lower.ends_with("_w.dat") {
        5
    } else {
        0
    }
}

fn collect_chat_image_roots(acc: &Path, chat_md5: &str) -> Vec<PathBuf> {
    let base_root = account_base_root(acc);
    let mut roots = vec![
        base_root.join("msg").join("attach").join(chat_md5),
        base_root.join("FileStorage").join("MsgAttach").join(chat_md5),
        base_root.join("cache").join("Message").join(chat_md5),
    ];
    let cache_dir = base_root.join("cache");
    if let Ok(entries) = fs::read_dir(&cache_dir) {
        for ent in entries.flatten() {
            let p = ent.path();
            if p.is_dir() {
                let candidate = p.join("Message").join(chat_md5);
                if candidate.is_dir() {
                    roots.push(candidate);
                }
            }
        }
    }
    roots
}

pub fn resolve_image_for_message(
    account_dir: Option<&Path>,
    chat_id: &str,
    local_id: Option<i64>,
    create_time: f64,
    raw_xml: &str,
    packed_info: &[u8],
    is_emoji: bool,
    v2_aes_key: Option<&[u8; 16]>,
    xor_key_hint: Option<u8>,
) -> Option<PathBuf> {
    if chat_id.is_empty() && raw_xml.is_empty() && packed_info.is_empty() {
        return None;
    }

    // 1. Quoted/inbound custom emoji XML (CDN / AES encrypted / thumb URL)
    if is_emoji || raw_xml.contains("<emoji") {
        if let Some(emoji_path) = parsers::extract_quoted_emoji(raw_xml) {
            if let Ok(bytes) = fs::read(&emoji_path) {
                if let Some(ext) = parsers::detect_image_ext(&bytes) {
                    if let Some(staged) = stage_vision_image_bytes(&bytes, ext, "emoji") {
                        return Some(staged);
                    }
                }
            }
        }
    }

    let acc = account_dir?;
    let chat_md5 = chat_md5_hex(chat_id);

    let mut target_stems: Vec<String> = Vec::new();
    if let Some(stem) = extract_dat_stem_from_packed_info(packed_info) {
        target_stems.push(stem);
    }
    if let Some(info) = parse_image_xml(raw_xml) {
        if !info.md5.is_empty() && !target_stems.contains(&info.md5) {
            target_stems.push(info.md5);
        }
    }

    // 2. Collect candidates across msg/attach, FileStorage/MsgAttach, cache/**/Bubble, and Thumb
    // Priority order (lower = preferred):
    //   0: <stem>.dat / plain image (crisp medium/decoded)
    //   1: <stem>_b.dat (bubble medium)
    //   2: <stem>_h.dat (HD full image, resized <= 1280px during staging)
    //   3: <stem>_t.dat (thumbnail)
    //   4: Thumb exact local_id match
    //   5: <stem>_w.dat / other stem match
    //   6..11: create_time fallback when no stem matched
    let mut candidates: Vec<(u8, u64, PathBuf, &'static str)> = Vec::new();
    for aroot in collect_chat_image_roots(acc, &chat_md5) {
        if !aroot.is_dir() {
            continue;
        }
        for entry in WalkDir::new(&aroot).max_depth(3).into_iter().flatten() {
            if !entry.file_type().is_file() {
                continue;
            }
            let p = entry.path();
            let fname = p
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .to_lowercase();
            let is_dat_or_img = fname.ends_with(".dat")
                || fname.ends_with(".jpg")
                || fname.ends_with(".png")
                || fname.ends_with(".gif");
            if !is_dat_or_img {
                continue;
            }
            let fsize = entry.metadata().map(|m| m.len()).unwrap_or(0);
            if fsize == 0 || fsize > 15 * 1024 * 1024 {
                continue;
            }

            if target_stems.iter().any(|stem| fname.contains(stem.as_str())) {
                let prio = dat_variant_priority(&fname);
                candidates.push((prio, fsize, p.to_path_buf(), "dat"));
                continue;
            }

            if target_stems.is_empty() && create_time > 0.0 {
                if let Ok(meta) = entry.metadata() {
                    if let Ok(mtime) = meta.modified() {
                        if let Ok(dur) = mtime.duration_since(UNIX_EPOCH) {
                            let diff = (dur.as_secs_f64() - create_time).abs();
                            if diff <= 8.0 {
                                let prio = 6 + dat_variant_priority(&fname);
                                candidates.push((prio, diff.round() as u64, p.to_path_buf(), "dat"));
                            }
                        }
                    }
                }
            }
        }
    }

    for tdir in collect_thumb_dirs(acc, &chat_md5) {
        if let Ok(entries) = fs::read_dir(&tdir) {
            for ent in entries.flatten() {
                let p = ent.path();
                if !p.is_file() {
                    continue;
                }
                let fname = p.file_name().and_then(|s| s.to_str()).unwrap_or("");
                if let Some(t_prio) = match_thumb_filename(fname, local_id, create_time) {
                    // match_thumb_filename returns 0/1 for exact local_id match, 2 for ts proximity
                    if t_prio >= 2 && !target_stems.is_empty() {
                        continue;
                    }
                    let prio = if t_prio < 2 { 4 } else { 11 };
                    let ts_key = ent
                        .metadata()
                        .and_then(|m| m.modified())
                        .ok()
                        .and_then(|m| m.duration_since(UNIX_EPOCH).ok())
                        .map(|d| d.as_secs())
                        .unwrap_or(0);
                    candidates.push((prio, u64::MAX - ts_key, p, "thumb"));
                }
            }
        }
    }

    candidates.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
    for (_, _, p, tag) in candidates.into_iter().take(8) {
        if let Some(staged) = try_stage_file(&p, tag, v2_aes_key, xor_key_hint) {
            return Some(staged);
        }
    }

    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use aes::cipher::BlockEncrypt;

    #[test]
    fn test_summarize_media_and_parse_image_xml() {
        let emoji_xml = r#"<msg><emoji md5="217c5139de466c06912d803ff6265a97" len="214730"></emoji></msg>"#;
        assert!(is_emoji_message(47, emoji_xml));
        assert_eq!(
            summarize_media_message(47, emoji_xml).as_deref(),
            Some("[动画表情]")
        );

        let img_xml = r#"<msg><img md5="0123456789abcdef0123456789abcdef" length="12345" /></msg>"#;
        assert!(is_image_message(3, img_xml));
        assert_eq!(
            summarize_media_message(3, img_xml).as_deref(),
            Some("[图片]")
        );
        let info = parse_image_xml(img_xml).unwrap();
        assert_eq!(info.md5, "0123456789abcdef0123456789abcdef");
        assert_eq!(info.length, 12345);

        let link_xml = r#"<msg><appmsg><title>分享一篇长文章测试链接</title><type>5</type></appmsg></msg>"#;
        assert_eq!(
            summarize_media_message(49, link_xml).as_deref(),
            Some("[链接/卡片: 分享一篇长文章测试链接]")
        );
    }

    #[test]
    fn test_decrypt_wechat_dat_plaintext_and_legacy_xor() {
        let mut fake_png = vec![0x89, b'P', b'N', b'G', 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3, 4, 5, 6];
        let (p_plain, ext1) = decrypt_wechat_dat(&fake_png).unwrap();
        assert_eq!(ext1, ".png");
        assert_eq!(p_plain, fake_png);

        let xor_dat: Vec<u8> = fake_png.iter().map(|b| b ^ 0x5A).collect();
        let (p_xor, ext2) = decrypt_wechat_dat(&xor_dat).unwrap();
        assert_eq!(ext2, ".png");
        assert_eq!(p_xor, fake_png);

        fake_png[0] = 0x00; // invalid magic
        assert!(decrypt_wechat_dat(&fake_png).is_none());
    }

    #[test]
    fn test_decrypt_wechat_dat_v1_aes_ecb_middle_xor() {
        // Construct a synthetic valid JPEG payload (>= 40 bytes) encrypted in WeChat 4.x V1 format
        let mut plain_jpg = vec![0xFF, 0xD8, 0xFF, 0xE0];
        plain_jpg.extend_from_slice(&[0x11u8; 32]);
        plain_jpg.extend_from_slice(&[0x22u8; 10]);
        plain_jpg.extend_from_slice(&[0x33u8; 6]);
        plain_jpg.extend_from_slice(&[0xFF, 0xD9]);

        let aes_size = 20usize;
        let xor_size = 8usize;
        let head_slice = &plain_jpg[..aes_size];
        let middle_slice = &plain_jpg[aes_size..plain_jpg.len() - xor_size];
        let tail_slice = &plain_jpg[plain_jpg.len() - xor_size..];

        let cipher = aes::Aes128::new_from_slice(V1_DAT_AES_KEY).unwrap();
        let pad_len = 16 - (head_slice.len() % 16);
        let mut padded_head = head_slice.to_vec();
        padded_head.resize(head_slice.len() + pad_len, pad_len as u8);
        for chunk in padded_head.chunks_exact_mut(16) {
            cipher.encrypt_block(GenericArray::from_mut_slice(chunk));
        }

        let mut v1_blob = Vec::new();
        v1_blob.extend_from_slice(V1_DAT_MAGIC);
        v1_blob.extend_from_slice(&(aes_size as u32).to_le_bytes());
        v1_blob.extend_from_slice(&(xor_size as u32).to_le_bytes());
        v1_blob.push(0x00);
        v1_blob.extend_from_slice(&padded_head);
        v1_blob.extend_from_slice(middle_slice);
        v1_blob.extend(tail_slice.iter().map(|b| b ^ 0x37));

        let (dec, ext) = decrypt_wechat_dat(&v1_blob).unwrap();
        assert_eq!(ext, ".jpg");
        assert_eq!(dec, plain_jpg);
    }

    #[test]
    fn test_resolve_thumb_and_temp_vision_cleanup() {
        let _guard = runtime_paths::TEST_DATA_DIR_LOCK
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let tmp = tempfile::tempdir().unwrap();
        let data_dir = tmp.path().join("appdata");
        runtime_paths::set_data_dir_override(Some(&data_dir.to_string_lossy()));

        let acc = tmp.path().join("wxid_acc");
        let chat_id = "wxid_friend_1";
        let md5_hex = chat_md5_hex(chat_id);
        let thumb_dir = acc
            .join("cache")
            .join("2026-12")
            .join("Message")
            .join(&md5_hex)
            .join("Thumb");
        fs::create_dir_all(&thumb_dir).unwrap();

        let mut jpg_buf = std::io::Cursor::new(Vec::new());
        image::DynamicImage::ImageRgb8(image::RgbImage::new(2, 2))
            .write_to(&mut jpg_buf, image::ImageFormat::Jpeg)
            .unwrap();
        let jpg_bytes = jpg_buf.into_inner();
        fs::write(thumb_dir.join("42_1700000123_thumb.jpg"), &jpg_bytes).unwrap();
        // Unrelated older thumb must not be returned when target doesn't match
        fs::write(thumb_dir.join("99_1700000999_thumb.jpg"), &jpg_bytes).unwrap();

        let found = resolve_image_for_message(
            Some(&acc),
            chat_id,
            Some(42),
            1700000123.0,
            "",
            &[],
            false,
            None,
            None,
        );
        assert!(found.is_some());
        let staged_path = found.unwrap();
        assert!(staged_path.starts_with(get_temp_vision_dir()));
        assert!(staged_path.exists());

        // Non-matching target must return None instead of grabbing thumb #99
        let missed = resolve_image_for_message(
            Some(&acc),
            chat_id,
            Some(777),
            1600000000.0,
            "",
            &[],
            false,
            None,
            None,
        );
        assert!(missed.is_none());

        // Rolling cleanup cap check
        let vdir = get_temp_vision_dir();
        for i in 0..8 {
            fs::write(vdir.join(format!("extra_{}.jpg", i)), &jpg_bytes).unwrap();
        }
        cleanup_temp_vision_dir(600, 3);
        let remaining = fs::read_dir(&vdir).unwrap().count();
        assert_eq!(remaining, 3);

        runtime_paths::set_data_dir_override(None);
    }

    #[test]
    fn test_stage_vision_image_deduplicates_by_hash_and_rejects_corrupted() {
        let _guard = runtime_paths::TEST_DATA_DIR_LOCK
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let tmp = tempfile::tempdir().unwrap();
        let data_dir = tmp.path().join("appdata");
        runtime_paths::set_data_dir_override(Some(&data_dir.to_string_lossy()));

        let mut png_buf = std::io::Cursor::new(Vec::new());
        image::DynamicImage::ImageRgb8(image::RgbImage::new(2, 2))
            .write_to(&mut png_buf, image::ImageFormat::Png)
            .unwrap();
        let valid_png = png_buf.into_inner();

        let p1 = stage_vision_image_bytes(&valid_png, ".png", "emoji").unwrap();
        let p2 = stage_vision_image_bytes(&valid_png, ".png", "emoji").unwrap();
        assert_eq!(p1, p2, "identical bytes should reuse deterministic hash file");

        // Truncated/corrupted PNG with valid 8-byte header must be rejected
        let corrupted = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDRcorrupted";
        assert!(stage_vision_image_bytes(corrupted, ".png", "emoji").is_none());

        runtime_paths::set_data_dir_override(None);
    }

    #[test]
    fn test_extract_dat_stem_and_v2_dat_decrypt_and_priority() {
        let _guard = runtime_paths::TEST_DATA_DIR_LOCK
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let tmp = tempfile::tempdir().unwrap();
        let data_dir = tmp.path().join("appdata");
        runtime_paths::set_data_dir_override(Some(&data_dir.to_string_lossy()));

        // 1. Packed info stem extraction matches protobuf format observed on Linux WeChat 4.1
        let packed = b"\x08\x06\x10\x07\x1a\"2205c5945c73108315ede3fa74b128cbX\x00";
        assert_eq!(
            extract_dat_stem_from_packed_info(packed).as_deref(),
            Some("2205c5945c73108315ede3fa74b128cb")
        );

        // 2. Build a real 48x48 PNG (different from a 16x16 _t thumb) and encrypt both as V2 .dat
        let v2_key_str = "b0cf2542cf1d54f841c8e52d83f77ea6";
        let v2_key = parse_v2_aes_key_bytes(v2_key_str).unwrap();
        let xor_key: u8 = 0xF6;

        let make_v2_dat = |w: u32, h: u32, extra_tail: &[u8]| -> Vec<u8> {
            let mut png_cur = std::io::Cursor::new(Vec::new());
            image::DynamicImage::ImageRgb8(image::RgbImage::new(w, h))
                .write_to(&mut png_cur, image::ImageFormat::Png)
                .unwrap();
            let mut plain = png_cur.into_inner();
            plain.extend_from_slice(extra_tail);

            let aes_size = plain.len().min(32);
            let xor_size = 12usize.min(plain.len().saturating_sub(aes_size));
            let head_slice = &plain[..aes_size];
            let mid_slice = &plain[aes_size..plain.len() - xor_size];
            let tail_slice = &plain[plain.len() - xor_size..];

            let cipher = aes::Aes128::new_from_slice(&v2_key).unwrap();
            let pad_len = 16 - (head_slice.len() % 16);
            let mut enc_head_real = head_slice.to_vec();
            enc_head_real.resize(head_slice.len() + pad_len, pad_len as u8);
            for chunk in enc_head_real.chunks_exact_mut(16) {
                cipher.encrypt_block(GenericArray::from_mut_slice(chunk));
            }

            let mut out = Vec::new();
            out.extend_from_slice(V2_DAT_MAGIC);
            out.extend_from_slice(&(aes_size as u32).to_le_bytes());
            out.extend_from_slice(&(xor_size as u32).to_le_bytes());
            out.push(0x01);
            out.extend_from_slice(&enc_head_real);
            out.extend_from_slice(mid_slice);
            for &b in tail_slice {
                out.push(b ^ xor_key);
            }
            out
        };

        let acc_dir = tmp.path().join("wxid_test");
        let chat_id = "47306937811@chatroom";
        let attach_dir = acc_dir
            .join("msg")
            .join("attach")
            .join(chat_md5_hex(chat_id))
            .join("2026-12")
            .join("Img");
        fs::create_dir_all(&attach_dir).unwrap();

        let dat_thumb = make_v2_dat(16, 16, &[]);
        let dat_medium = make_v2_dat(48, 48, &[]);
        fs::write(attach_dir.join("2205c5945c73108315ede3fa74b128cb_t.dat"), &dat_thumb).unwrap();
        fs::write(attach_dir.join("2205c5945c73108315ede3fa74b128cb.dat"), &dat_medium).unwrap();

        assert_eq!(detect_account_xor_key(&acc_dir, &v2_key), Some(xor_key));

        // 3. Should prefer medium .dat (48x48) over _t.dat (16x16), and decode via packed_info_data even with empty XML md5
        let staged = resolve_image_for_message(
            Some(&acc_dir),
            chat_id,
            None,
            0.0,
            "<msg><img length=\"123\" /></msg>",
            packed,
            false,
            Some(&v2_key),
            Some(xor_key),
        )
        .expect("should decrypt V2 dat via packed_info_data");
        let loaded = image::open(&staged).unwrap();
        assert_eq!((loaded.width(), loaded.height()), (48, 48));

        // 4. Verify verify_v2_image_keys_on_account reports decoded dimensions
        let verify = verify_v2_image_keys_on_account(&acc_dir, &v2_key, Some(xor_key)).unwrap();
        assert_eq!(verify.1, ".png");

        runtime_paths::set_data_dir_override(None);
    }
}
