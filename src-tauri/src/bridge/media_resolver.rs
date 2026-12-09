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
const V1_DAT_AES_KEY: &[u8; 16] = b"cfcd208495d565ef";
const V1_DEFAULT_TAIL_XOR: u8 = 0x37;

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

fn decrypt_v1_dat(data: &[u8]) -> Option<(Vec<u8>, &'static str)> {
    if data.len() <= 15 || &data[..6] != V1_DAT_MAGIC {
        return None;
    }
    let aes_size = u32::from_le_bytes([data[6], data[7], data[8], data[9]]) as usize;
    let xor_size = u32::from_le_bytes([data[10], data[11], data[12], data[13]]) as usize;
    let body = &data[15..];
    if aes_size == 0 || aes_size > body.len() + 16 || xor_size > body.len() {
        return None;
    }

    let cipher = aes::Aes128::new_from_slice(V1_DAT_AES_KEY).ok()?;
    let pad16 = aes_size + (16 - (aes_size % 16));
    let ceil16 = aes_size.div_ceil(16) * 16;
    let mut enc_lens = Vec::with_capacity(2);
    enc_lens.push(ceil16);
    if pad16 != ceil16 {
        enc_lens.push(pad16);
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
            if p > 0 && p <= 16 && head.len() >= p && head[head.len() - p..].iter().all(|&b| b == pad_byte) {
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

        let mut out = Vec::with_capacity(head_plain.len() + middle.len() + tail_enc.len());
        out.extend_from_slice(head_plain);
        out.extend_from_slice(middle);

        // Determine tail XOR key (default 0x37; for JPEG validate/recover trailing FF D9 if mismatched)
        let mut xor_key = V1_DEFAULT_TAIL_XOR;
        if parsers::detect_image_ext(&out) == Some(".jpg") && tail_enc.len() >= 2 {
            let n = tail_enc.len();
            if (tail_enc[n - 2] ^ xor_key) != 0xFF || (tail_enc[n - 1] ^ xor_key) != 0xD9 {
                let candidate = tail_enc[n - 1] ^ 0xD9;
                if (tail_enc[n - 2] ^ candidate) == 0xFF {
                    xor_key = candidate;
                }
            }
        }
        out.extend(tail_enc.iter().map(|b| b ^ xor_key));

        if let Some(ext) = parsers::detect_image_ext(&out) {
            return Some((out, ext));
        }
    }
    None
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

pub fn decrypt_wechat_dat(data: &[u8]) -> Option<(Vec<u8>, &'static str)> {
    if let Some(ext) = parsers::detect_image_ext(data) {
        return Some((data.to_vec(), ext));
    }
    if data.len() > 15 && &data[..6] == V1_DAT_MAGIC {
        if let Some(res) = decrypt_v1_dat(data) {
            return Some(res);
        }
    }
    decrypt_legacy_xor_dat(data)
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
    let short_hash = &hex::encode(Md5::digest(bytes))[..12];

    let norm_ext = if ext.starts_with('.') {
        ext.to_lowercase()
    } else {
        format!(".{}", ext.to_lowercase())
    };

    // Convert WebP / GIF / BMP to static PNG and deduplicate by content hash
    if !matches!(norm_ext.as_str(), ".jpg" | ".jpeg" | ".png") {
        let out_png = dir.join(format!("{}_{}.png", prefix, short_hash));
        if out_png.is_file()
            && fs::metadata(&out_png).map(|m| m.len() > 0).unwrap_or(false)
        {
            cleanup_temp_vision_dir(600, 50);
            return Some(out_png);
        }
        if decoded.save_with_format(&out_png, image::ImageFormat::Png).is_ok() {
            cleanup_temp_vision_dir(600, 50);
            return Some(out_png);
        }
        return None;
    }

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

fn try_stage_file(path: &Path, tag: &str) -> Option<PathBuf> {
    let raw = fs::read(path).ok()?;
    let (plain, ext) = decrypt_wechat_dat(&raw)?;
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

pub fn resolve_image_for_message(
    account_dir: Option<&Path>,
    chat_id: &str,
    local_id: Option<i64>,
    create_time: f64,
    raw_xml: &str,
    is_emoji: bool,
) -> Option<PathBuf> {
    if chat_id.is_empty() && raw_xml.is_empty() {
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

    // 2. Exact match in WeChat 4.x plaintext Thumb directory
    let mut thumb_hits: Vec<(u8, SystemTime, PathBuf)> = Vec::new();
    for tdir in collect_thumb_dirs(acc, &chat_md5) {
        if let Ok(entries) = fs::read_dir(&tdir) {
            for ent in entries.flatten() {
                let p = ent.path();
                if !p.is_file() {
                    continue;
                }
                let fname = p.file_name().and_then(|s| s.to_str()).unwrap_or("");
                if let Some(prio) = match_thumb_filename(fname, local_id, create_time) {
                    let mtime = ent
                        .metadata()
                        .and_then(|m| m.modified())
                        .unwrap_or(SystemTime::UNIX_EPOCH);
                    thumb_hits.push((prio, mtime, p));
                }
            }
        }
    }
    if !thumb_hits.is_empty() {
        thumb_hits.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| b.1.cmp(&a.1)));
        for (_, _, p) in thumb_hits {
            if let Some(staged) = try_stage_file(&p, "thumb") {
                return Some(staged);
            }
        }
    }

    // 3. Offline .dat decryption in <acc>/msg/attach/<chat_md5>/ (plaintext, V1 AES+XOR, legacy XOR)
    let mut attach_roots = Vec::new();
    let base_root = if acc.file_name().and_then(|s| s.to_str()) == Some("db_storage") {
        acc.parent().unwrap_or(acc)
    } else {
        acc
    };
    attach_roots.push(base_root.join("msg").join("attach").join(&chat_md5));
    attach_roots.push(base_root.join("FileStorage").join("MsgAttach").join(&chat_md5));

    let img_info = parse_image_xml(raw_xml);
    let md5_target = img_info
        .as_ref()
        .map(|i| i.md5.clone())
        .filter(|m| !m.is_empty());

    let mut dat_candidates: Vec<(u8, u64, PathBuf)> = Vec::new();
    for aroot in attach_roots {
        if !aroot.is_dir() {
            continue;
        }
        for entry in WalkDir::new(&aroot).max_depth(3).into_iter().flatten() {
            if !entry.file_type().is_file() {
                continue;
            }
            let p = entry.path();
            let fname = p.file_name().and_then(|s| s.to_str()).unwrap_or("").to_lowercase();
            let is_dat_or_img = fname.ends_with(".dat")
                || fname.ends_with(".jpg")
                || fname.ends_with(".png")
                || fname.ends_with(".gif");
            if !is_dat_or_img {
                continue;
            }
            // Skip >15MB HD originals when faster/smaller variants exist
            let fsize = entry.metadata().map(|m| m.len()).unwrap_or(0);
            if fsize == 0 || fsize > 15 * 1024 * 1024 {
                continue;
            }

            if let Some(ref target_md5) = md5_target {
                if fname.contains(target_md5) {
                    let prio = if fname.ends_with("_t.dat") {
                        0
                    } else if fname.ends_with("_h.dat") {
                        2
                    } else {
                        1
                    };
                    dat_candidates.push((prio, fsize, p.to_path_buf()));
                    continue;
                }
            }

            if create_time > 0.0 {
                if let Ok(meta) = entry.metadata() {
                    if let Ok(mtime) = meta.modified() {
                        if let Ok(dur) = mtime.duration_since(UNIX_EPOCH) {
                            let diff = (dur.as_secs_f64() - create_time).abs();
                            if diff <= 8.0 {
                                let prio = if fname.ends_with("_t.dat") { 3 } else { 4 };
                                dat_candidates.push((prio, diff.round() as u64, p.to_path_buf()));
                            }
                        }
                    }
                }
            }
        }
    }

    dat_candidates.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
    for (_, _, p) in dat_candidates.into_iter().take(6) {
        if let Some(staged) = try_stage_file(&p, "dat") {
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
            false,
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
            false,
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
}
