use aes::cipher::{block_padding::Pkcs7, BlockDecryptMut, KeyIvInit};
use cbc::Decryptor;
use once_cell::sync::Lazy;
use regex::Regex;
use roxmltree::Document;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;
use std::time::Duration;

type Aes128CbcDec = Decryptor<aes::Aes128>;

static GROUP_SENDER_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"^([a-zA-Z0-9_-]{4,32}):\s*\n").unwrap());
static AT_MENTION_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"@[^\s@\u{2000}-\u{200b}]{1,24}[\s\u{2000}-\u{200b}]?").unwrap());

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct QuoteInfo {
    pub title: String,
    pub ref_type: String,
    pub ref_svrid: String,
    pub ref_fromusr: String,
    pub ref_chatusr: String,
    pub ref_display: String,
    pub ref_content: String,
    pub ref_createtime: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatRecordInfo {
    pub title: String,
    pub content: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EmojiXmlInfo {
    pub md5: String,
    pub cdnurl: String,
    pub encrypturl: String,
    pub aeskey: String,
    pub thumburl: String,
    pub externurl: String,
}

pub fn extract_group_sender_and_content(raw_content: &str) -> (Option<String>, String) {
    if raw_content.is_empty() {
        return (None, String::new());
    }
    if let Some(m) = GROUP_SENDER_RE.captures(raw_content) {
        if let Some(full) = m.get(0) {
            let sender = m.get(1).map(|g| g.as_str().to_string());
            let body = raw_content[full.end()..].to_string();
            return (sender, body);
        }
    }
    (None, raw_content.to_string())
}

pub fn clean_message_text(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let no_prefix = GROUP_SENDER_RE.replace(text, "");
    let no_at = AT_MENTION_RE.replace_all(&no_prefix, "");
    no_at.split_whitespace().collect::<Vec<_>>().join(" ")
}

pub fn parse_chatroom_ext_buffer(data: &[u8]) -> HashMap<String, String> {
    let mut map = HashMap::new();
    let mut pos = 0usize;
    let total = data.len();
    while pos < total {
        let b = data[pos];
        let wire = b & 7;
        let tag = b >> 3;
        pos += 1;
        if wire == 2 {
            let mut len = 0usize;
            let mut shift = 0u32;
            while pos < total {
                let byte = data[pos];
                pos += 1;
                len |= ((byte & 0x7F) as usize) << shift;
                if byte & 0x80 == 0 {
                    break;
                }
                shift += 7;
            }
            if pos + len > total {
                break;
            }
            let field_data = &data[pos..pos + len];
            pos += len;
            if tag == 1 {
                let mut m_pos = 0usize;
                let m_tot = field_data.len();
                let mut wxid = String::new();
                let mut nick = String::new();
                while m_pos < m_tot {
                    let mb = field_data[m_pos];
                    let mw = mb & 7;
                    let mt = mb >> 3;
                    m_pos += 1;
                    if mw == 2 {
                        let mut mlen = 0usize;
                        let mut mshift = 0u32;
                        while m_pos < m_tot {
                            let b2 = field_data[m_pos];
                            m_pos += 1;
                            mlen |= ((b2 & 0x7F) as usize) << mshift;
                            if b2 & 0x80 == 0 {
                                break;
                            }
                            mshift += 7;
                        }
                        if m_pos + mlen > m_tot {
                            break;
                        }
                        let sub = &field_data[m_pos..m_pos + mlen];
                        m_pos += mlen;
                        if mt == 1 {
                            wxid = String::from_utf8_lossy(sub).to_string();
                        } else if mt == 2 {
                            nick = String::from_utf8_lossy(sub).to_string();
                        }
                    } else if mw == 0 {
                        while m_pos < m_tot && (field_data[m_pos] & 0x80 != 0) {
                            m_pos += 1;
                        }
                        m_pos += 1;
                    } else {
                        break;
                    }
                }
                if !wxid.is_empty() && !nick.is_empty() {
                    map.insert(wxid, nick);
                }
            }
        } else if wire == 0 {
            while pos < total && (data[pos] & 0x80 != 0) {
                pos += 1;
            }
            pos += 1;
        } else {
            break;
        }
    }
    map
}

fn find_xml_slice(raw: &str) -> Option<&str> {
    if let Some(i) = raw.find("<?xml") {
        Some(raw[i..].trim())
    } else if let Some(i) = raw.find("<msg>") {
        Some(raw[i..].trim())
    } else {
        None
    }
}

pub fn parse_quote_message(raw_content: &str) -> Option<QuoteInfo> {
    if raw_content.is_empty()
        || (!raw_content.contains("<refermsg>") && !raw_content.contains("<type>57</type>"))
    {
        return None;
    }
    let xml_str = find_xml_slice(raw_content)?;
    if let Ok(doc) = Document::parse(xml_str) {
        if let Some(appmsg) = doc.descendants().find(|n| n.has_tag_name("appmsg")) {
            let child_text = |parent: roxmltree::Node, name: &str| -> String {
                parent
                    .children()
                    .find(|n| n.has_tag_name(name))
                    .and_then(|n| n.text())
                    .unwrap_or("")
                    .trim()
                    .to_string()
            };
            let msg_type = child_text(appmsg, "type");
            let refer_opt = appmsg.children().find(|n| n.has_tag_name("refermsg"));
            if msg_type == "57" || refer_opt.is_some() {
                let title = child_text(appmsg, "title");
                let (rt, rs, rf, rc, rd, rcnt, rct) = if let Some(r) = refer_opt {
                    let raw_cnt = child_text(r, "content");
                    let clean_cnt = GROUP_SENDER_RE.replace(&raw_cnt, "").trim().to_string();
                    (
                        child_text(r, "type"),
                        child_text(r, "svrid"),
                        child_text(r, "fromusr"),
                        child_text(r, "chatusr"),
                        child_text(r, "displayname"),
                        clean_cnt,
                        child_text(r, "createtime"),
                    )
                } else {
                    Default::default()
                };
                return Some(QuoteInfo {
                    title,
                    ref_type: rt,
                    ref_svrid: rs,
                    ref_fromusr: rf,
                    ref_chatusr: rc,
                    ref_display: rd,
                    ref_content: rcnt,
                    ref_createtime: rct,
                });
            }
        }
    }
    None
}

pub fn parse_chat_record(raw_content: &str) -> Option<ChatRecordInfo> {
    if raw_content.is_empty()
        || (!raw_content.contains("<type>19</type>")
            && !raw_content.contains("<type>24</type>")
            && !raw_content.contains("聊天记录")
            && !raw_content.contains("<recorditem>"))
    {
        return None;
    }
    let xml_str = find_xml_slice(raw_content)?;
    if let Ok(doc) = Document::parse(xml_str) {
        if let Some(appmsg) = doc.descendants().find(|n| n.has_tag_name("appmsg")) {
            let child_text = |parent: roxmltree::Node, name: &str| -> String {
                parent
                    .children()
                    .find(|n| n.has_tag_name(name))
                    .and_then(|n| n.text())
                    .unwrap_or("")
                    .trim()
                    .to_string()
            };
            let m_type = child_text(appmsg, "type");
            let title = child_text(appmsg, "title");
            let des = child_text(appmsg, "des");
            let rec_opt = appmsg.children().find(|n| n.has_tag_name("recorditem"));
            if m_type == "19" || m_type == "24" || title.contains("聊天记录") || rec_opt.is_some() {
                let mut lines = Vec::new();
                if let Some(rec) = rec_opt {
                    for di in rec.descendants().filter(|n| n.has_tag_name("dataitem")) {
                        let src_name = child_text(di, "sourcename");
                        let desc = child_text(di, "datadesc");
                        if !desc.is_empty() {
                            let clean = html_escape::decode_html_entities(&desc).trim().to_string();
                            if src_name.is_empty() {
                                lines.push(clean);
                            } else {
                                lines.push(format!("{}: {}", src_name, clean));
                            }
                        }
                    }
                    if lines.is_empty() {
                        if let Some(txt) = rec.text() {
                            let inner_xml = html_escape::decode_html_entities(txt.trim());
                            if let Ok(inner_doc) = Document::parse(&inner_xml) {
                                for di in inner_doc.descendants().filter(|n| n.has_tag_name("dataitem")) {
                                    let src_name = di
                                        .children()
                                        .find(|n| n.has_tag_name("sourcename"))
                                        .and_then(|n| n.text())
                                        .unwrap_or("")
                                        .trim()
                                        .to_string();
                                    let desc = di
                                        .children()
                                        .find(|n| n.has_tag_name("datadesc"))
                                        .and_then(|n| n.text())
                                        .unwrap_or("")
                                        .trim()
                                        .to_string();
                                    if !desc.is_empty() {
                                        let clean = html_escape::decode_html_entities(&desc).trim().to_string();
                                        if src_name.is_empty() {
                                            lines.push(clean);
                                        } else {
                                            lines.push(format!("{}: {}", src_name, clean));
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
                if lines.is_empty() && !des.is_empty() {
                    lines.push(html_escape::decode_html_entities(&des).trim().to_string());
                }
                let content = lines.join("\n").trim().to_string();
                if !content.is_empty() || !title.is_empty() {
                    return Some(ChatRecordInfo {
                        title: if title.is_empty() {
                            "合并转发的聊天记录".to_string()
                        } else {
                            title
                        },
                        content,
                    });
                }
            }
        }
    }
    None
}

pub fn detect_image_ext(data: &[u8]) -> Option<&'static str> {
    if data.len() < 12 {
        return None;
    }
    if &data[..6] == b"GIF87a" || &data[..6] == b"GIF89a" {
        return Some(".gif");
    }
    if &data[..8] == b"\x89PNG\r\n\x1a\n" {
        return Some(".png");
    }
    if &data[..3] == b"\xff\xd8\xff" {
        return Some(".jpg");
    }
    if &data[..4] == b"RIFF" && &data[8..12] == b"WEBP" {
        return Some(".webp");
    }
    if &data[..2] == b"BM" {
        return Some(".bmp");
    }
    None
}

/// Summarize referenced/quoted message content safely without ever leaking raw XML payloads.
pub fn summarize_quoted_content(ref_type: &str, ref_content: &str) -> String {
    match ref_type.trim() {
        "47" => return "[动画表情]".to_string(),
        "3" => return "[图片]".to_string(),
        "34" => return "[语音]".to_string(),
        "43" => return "[视频]".to_string(),
        _ => {}
    }

    let trimmed = ref_content.trim();
    if trimmed.is_empty() {
        return String::new();
    }

    let decoded = if trimmed.contains("&lt;") {
        html_escape::decode_html_entities(trimmed).to_string()
    } else {
        trimmed.to_string()
    };

    let looks_like_xml = ref_type.trim() == "49"
        || decoded.contains("<msg")
        || decoded.contains("<appmsg")
        || decoded.contains("<?xml");

    if looks_like_xml {
        if let Some(inner_q) = parse_quote_message(&decoded) {
            let t = clean_message_text(&inner_q.title);
            if !t.is_empty() {
                return t;
            }
        }
        if let Some(cr) = parse_chat_record(&decoded) {
            return format!("[聊天记录: {}]", cr.title);
        }
        if let Some(xml_str) = find_xml_slice(&decoded) {
            if let Ok(doc) = Document::parse(xml_str) {
                if let Some(appmsg) = doc.descendants().find(|n| n.has_tag_name("appmsg")) {
                    let title = appmsg
                        .children()
                        .find(|n| n.has_tag_name("title"))
                        .and_then(|n| n.text())
                        .unwrap_or("")
                        .trim();
                    let clean_t = clean_message_text(title);
                    if !clean_t.is_empty() {
                        return clean_t;
                    }
                    let app_type = appmsg
                        .children()
                        .find(|n| n.has_tag_name("type"))
                        .and_then(|n| n.text())
                        .unwrap_or("")
                        .trim();
                    if app_type == "57" {
                        return "[引用消息]".to_string();
                    }
                }
            }
        }
        return "[卡片/链接]".to_string();
    }

    clean_message_text(trimmed)
}

pub fn parse_emoji_xml(ref_content: &str) -> Option<EmojiXmlInfo> {
    if ref_content.is_empty() || !ref_content.contains("<emoji") {
        return None;
    }
    let raw = html_escape::decode_html_entities(ref_content).to_string();
    let extract_attr = |name: &str| -> String {
        let pat = format!(r#"\b{}\s*=\s*["']([^"']*)["']"#, regex::escape(name));
        Regex::new(&pat)
            .ok()
            .and_then(|re| re.captures(&raw))
            .and_then(|c| c.get(1))
            .map(|m| m.as_str().trim().to_string())
            .unwrap_or_default()
    };
    let norm_url = |u: String| -> String {
        if u.is_empty() {
            u
        } else {
            html_escape::decode_html_entities(&u)
                .replace("*#*", ":")
                .trim()
                .to_string()
        }
    };
    let md5 = {
        let m = extract_attr("md5");
        if m.is_empty() {
            extract_attr("androidmd5")
        } else {
            m
        }
    };
    let info = EmojiXmlInfo {
        md5,
        cdnurl: norm_url(extract_attr("cdnurl")),
        encrypturl: norm_url(extract_attr("encrypturl")),
        aeskey: extract_attr("aeskey"),
        thumburl: norm_url(extract_attr("thumburl")),
        externurl: norm_url(extract_attr("externurl")),
    };
    if info.md5.is_empty()
        && info.cdnurl.is_empty()
        && info.encrypturl.is_empty()
        && info.thumburl.is_empty()
    {
        None
    } else {
        Some(info)
    }
}

pub fn extract_quoted_emoji(ref_content: &str) -> Option<PathBuf> {
    let info = parse_emoji_xml(ref_content)?;
    let client = reqwest::blocking::Client::builder()
        .timeout(Duration::from_secs(12))
        .user_agent("MicroMessenger Client")
        .build()
        .ok()?;

    let download = |url: &str| -> Option<Vec<u8>> {
        if !url.starts_with("http://") && !url.starts_with("https://") {
            return None;
        }
        client.get(url).send().ok()?.bytes().ok().map(|b| b.to_vec())
    };

    let mut chosen: Option<(Vec<u8>, &'static str)> = None;
    if !info.cdnurl.is_empty() {
        if let Some(bytes) = download(&info.cdnurl) {
            if let Some(ext) = detect_image_ext(&bytes) {
                chosen = Some((bytes, ext));
            }
        }
    }
    if chosen.is_none() && !info.encrypturl.is_empty() && !info.aeskey.is_empty() {
        if let (Some(enc_data), Ok(key)) = (download(&info.encrypturl), hex::decode(&info.aeskey)) {
            if key.len() >= 16 {
                let mut buf = enc_data;
                if let Ok(dec) = Aes128CbcDec::new_from_slices(&key[..16], &key[..16]) {
                    let dec_res = dec.decrypt_padded_mut::<Pkcs7>(&mut buf);
                    let plain = match dec_res {
                        Ok(slice) => slice.to_vec(),
                        Err(_) => buf,
                    };
                    if let Some(ext) = detect_image_ext(&plain) {
                        chosen = Some((plain, ext));
                    }
                }
            }
        }
    }
    if chosen.is_none() && !info.thumburl.is_empty() {
        if let Some(bytes) = download(&info.thumburl) {
            if let Some(ext) = detect_image_ext(&bytes) {
                chosen = Some((bytes, ext));
            }
        }
    }

    let (bytes, ext) = chosen?;
    let tmp_dir = std::env::temp_dir().join("agy_wechat_emojis");
    let _ = fs::create_dir_all(&tmp_dir);
    let md5_tag = if info.md5.is_empty() {
        "emoji".to_string()
    } else {
        info.md5
    };
    if ext == ".webp" {
        if let Ok(img) = image::load_from_memory(&bytes) {
            let out_png = tmp_dir.join(format!("{}.png", md5_tag));
            if img.save_with_format(&out_png, image::ImageFormat::Png).is_ok() {
                return Some(out_png);
            }
        }
    }
    let out_path = tmp_dir.join(format!("{}{}", md5_tag, ext));
    if fs::write(&out_path, bytes).is_ok() {
        Some(out_path)
    } else {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_quote_and_emoji_and_protobuf_parsers() {
        let qxml = r#"<msg><appmsg><type>57</type><title>看看</title><refermsg><type>1</type><displayname>老哥</displayname><content>wxid_1:
早啊</content></refermsg></appmsg></msg>"#;
        let q = parse_quote_message(qxml).unwrap();
        assert_eq!(q.title, "看看");
        assert_eq!(q.ref_display, "老哥");
        assert_eq!(q.ref_content, "早啊");

        let exml = r#"<msg><emoji md5="abc123" cdnurl="http*#*//wxapp.tc.qq.com/1?a=1&amp;b=2" /></msg>"#;
        let e = parse_emoji_xml(exml).unwrap();
        assert_eq!(e.cdnurl, "http://wxapp.tc.qq.com/1?a=1&b=2");
    }

    #[test]
    fn test_summarize_quoted_content_nested_appmsg_and_media() {
        assert_eq!(summarize_quoted_content("47", "<msg><emoji/></msg>"), "[动画表情]");
        assert_eq!(summarize_quoted_content("3", ""), "[图片]");
        let nested_xml = r#"<?xml version="1.0"?>
<msg>
  <appmsg>
    <title>枪毙</title>
    <type>57</type>
    <refermsg></refermsg>
  </appmsg>
</msg>"#;
        assert_eq!(summarize_quoted_content("49", nested_xml), "枪毙");
        assert_eq!(summarize_quoted_content("57", nested_xml), "枪毙");
        assert!(!summarize_quoted_content("49", "<msg><unknown/></msg>").contains("<msg>"));
    }
}
