use crate::bridge::db_locator::{check_candidate_dir, resolve_override_dir, DbDirResolution};
use crate::bridge::sqlcipher::{verify_key_on_db, WeChatKeyStore};
use regex::Regex;
use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io::Cursor;
use std::mem::{size_of, zeroed};
use std::path::{Path, PathBuf};
use std::thread;
use std::time::Duration;
use windows::core::PCWSTR;
use windows::Win32::Foundation::{BOOL, CloseHandle, HANDLE, HWND, LPARAM, RECT};
use windows::Win32::System::DataExchange::{
    CloseClipboard, EmptyClipboard, OpenClipboard, SetClipboardData,
};
use windows::Win32::System::Diagnostics::Debug::ReadProcessMemory;
use windows::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
};
use windows::Win32::System::Memory::{
    GlobalAlloc, GlobalLock, GlobalUnlock, VirtualQueryEx, GMEM_MOVEABLE, GMEM_ZEROINIT,
    MEM_COMMIT, MEMORY_BASIC_INFORMATION, PAGE_GUARD, PAGE_NOACCESS,
};
use windows::Win32::System::Power::{
    SetThreadExecutionState, ES_CONTINUOUS, ES_DISPLAY_REQUIRED, ES_SYSTEM_REQUIRED,
};
use windows::Win32::System::Threading::{OpenProcess, PROCESS_QUERY_INFORMATION, PROCESS_VM_READ};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    keybd_event, KEYEVENTF_KEYUP, VK_CONTROL, VK_F, VK_MENU, VK_RETURN, VK_V,
};
use windows::Win32::UI::WindowsAndMessaging::{
    EnumWindows, GetForegroundWindow, GetWindowRect, GetWindowTextW, IsIconic, IsWindowVisible,
    SetForegroundWindow, ShowWindow, SW_MINIMIZE, SW_RESTORE,
};

const CF_UNICODETEXT: u32 = 13;
const CF_DIB: u32 = 8;
const CF_HDROP: u32 = 15;

pub fn detect_db_dir_detailed(configured_dir: &str) -> DbDirResolution {
    let mut res = DbDirResolution::empty();
    let env_dir = env::var("WECHAT_DB_DIR").ok();
    if let Some((hit, src)) = resolve_override_dir(configured_dir, env_dir.as_deref(), &mut res.checked) {
        res.path = Some(hit);
        res.source = src;
        return res;
    }

    if let Ok(appdata) = env::var("APPDATA") {
        let ini_dir = PathBuf::from(&appdata).join("Tencent").join("xwechat").join("config");
        if let Ok(entries) = fs::read_dir(&ini_dir) {
            for e in entries.flatten() {
                if e.path().extension().and_then(|s| s.to_str()) == Some("ini") {
                    if let Ok(txt) = fs::read_to_string(e.path()) {
                        for line in txt.lines() {
                            let val = line.trim();
                            if val.contains(":\\") || val.contains("xwechat_files") {
                                let p = PathBuf::from(val.split('=').next_back().unwrap_or(val).trim());
                                for cand in [p.clone(), p.join("xwechat_files")] {
                                    if let Some(hit) = check_candidate_dir(&cand, &mut res.checked) {
                                        res.path = Some(hit);
                                        res.source = "Windows 微信注册表/INI 配置目录".to_string();
                                        return res;
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    if let Some(home) = dirs::home_dir() {
        for (cand, label) in [
            (home.join("Documents").join("xwechat_files"), "默认文档目录 (Documents)"),
            (home.join("xwechat_files"), "用户主目录 (xwechat_files)"),
        ] {
            if let Some(hit) = check_candidate_dir(&cand, &mut res.checked) {
                res.path = Some(hit);
                res.source = label.to_string();
                return res;
            }
        }
    }
    res
}

pub fn auto_detect_db_dir() -> Option<PathBuf> {
    detect_db_dir_detailed("").path
}

pub fn find_weixin_pids() -> Vec<u32> {
    let mut pids = Vec::new();
    unsafe {
        if let Ok(snap) = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) {
            let mut pe: PROCESSENTRY32W = zeroed();
            pe.dwSize = size_of::<PROCESSENTRY32W>() as u32;
            if Process32FirstW(snap, &mut pe).is_ok() {
                loop {
                    let end = pe.szExeFile.iter().position(|&c| c == 0).unwrap_or(pe.szExeFile.len());
                    let exe = String::from_utf16_lossy(&pe.szExeFile[..end]).to_lowercase();
                    if exe == "weixin.exe" || exe == "wechat.exe" {
                        pids.push(pe.th32ProcessID);
                    }
                    if Process32NextW(snap, &mut pe).is_err() {
                        break;
                    }
                }
            }
            let _ = CloseHandle(snap);
        }
    }
    pids
}

pub fn scan_process_memory_for_keys(
    pid: u32,
    db_files: &BTreeMap<String, PathBuf>,
) -> (BTreeMap<String, String>, Option<String>) {
    let mut found = BTreeMap::new();
    if db_files.is_empty() {
        return (found, Some("未发现本地微信数据库文件".to_string()));
    }
    let hex_re = Regex::new(r"[xX]'([0-9a-fA-F]{64,96})'").unwrap();
    let mut candidates: std::collections::HashSet<Vec<u8>> = std::collections::HashSet::new();

    unsafe {
        let Ok(proc_h) = OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, false, pid) else {
            return (found, Some("无法打开 Weixin.exe 进程进行只读内存扫描（请以当前用户或管理员运行）".to_string()));
        };

        let mut addr: usize = 0;
        let mut mbi: MEMORY_BASIC_INFORMATION = zeroed();
        while VirtualQueryEx(
            proc_h,
            Some(addr as *const _),
            &mut mbi,
            size_of::<MEMORY_BASIC_INFORMATION>(),
        ) != 0
        {
            let region_sz = mbi.RegionSize;
            let next_addr = (mbi.BaseAddress as usize).saturating_add(region_sz);
            if mbi.State == MEM_COMMIT
                && (mbi.Protect.0 & PAGE_GUARD.0) == 0
                && (mbi.Protect.0 & PAGE_NOACCESS.0) == 0
                && region_sz > 0
                && region_sz <= 64 * 1024 * 1024
            {
                let mut buf = vec![0u8; region_sz];
                let mut read_len = 0usize;
                if ReadProcessMemory(
                    proc_h,
                    mbi.BaseAddress,
                    buf.as_mut_ptr() as *mut _,
                    region_sz,
                    Some(&mut read_len),
                )
                .is_ok()
                    && read_len > 0
                {
                    let slice = &buf[..read_len];
                    let text_lossy = String::from_utf8_lossy(slice);
                    for cap in hex_re.captures_iter(&text_lossy) {
                        if let Ok(raw) = hex::decode(&cap[1]) {
                            if raw.len() == 32 || raw.len() == 48 {
                                candidates.insert(raw);
                            }
                        }
                    }
                    let marker = b"com.Tencent.WCDB.Config.Cipher";
                    let mut search_from = 0usize;
                    while let Some(rel) = slice[search_from..].windows(marker.len()).position(|w| w == marker) {
                        let idx = search_from + rel;
                        search_from = idx + marker.len();
                        let win_start = idx.saturating_sub(512);
                        let win_end = (idx + 1024).min(slice.len());
                        let w = &slice[win_start..win_end];
                        let mut off = 0usize;
                        while off + 32 <= w.len() {
                            candidates.insert(w[off..off + 32].to_vec());
                            off += 8;
                        }
                    }
                }
            }
            if next_addr <= addr {
                break;
            }
            addr = next_addr;
        }
        let _ = CloseHandle(proc_h);
    }

    for (rel, full) in db_files {
        for cand in &candidates {
            if verify_key_on_db(full, cand, false) {
                found.insert(rel.clone(), hex::encode(cand));
                break;
            }
        }
    }

    if found.is_empty() {
        (
            found,
            Some("未能从 Weixin.exe 内存自动提取 SQLCipher 密钥，请在诊断页手动粘贴导入密钥。".to_string()),
        )
    } else {
        (found, None)
    }
}

pub fn ensure_keys_for_db(
    key_store: &WeChatKeyStore,
    db_files: &BTreeMap<String, PathBuf>,
) -> (bool, String) {
    for pid in find_weixin_pids() {
        let (found, err) = scan_process_memory_for_keys(pid, db_files);
        if !found.is_empty() {
            key_store.set_db_keys(found, "", "");
            return (true, "scanned".to_string());
        }
        if let Some(e) = err {
            return (false, e);
        }
    }
    (false, "未检测到运行中的 Weixin.exe 进程".to_string())
}

#[derive(Default)]
struct WinEnumState {
    visible: Vec<(isize, String, i32, i32)>,
}

unsafe extern "system" fn enum_cb(hwnd: HWND, lparam: LPARAM) -> BOOL {
    let state = &mut *(lparam.0 as *mut WinEnumState);
    if IsWindowVisible(hwnd).as_bool() {
        let mut buf = [0u16; 256];
        let len = GetWindowTextW(hwnd, &mut buf);
        if len > 0 {
            let title = String::from_utf16_lossy(&buf[..len as usize]).trim().to_string();
            if title == "微信" || title == "Weixin" || title == "WeChat" {
                let mut rect = RECT::default();
                if GetWindowRect(hwnd, &mut rect).is_ok() {
                    let w = rect.right - rect.left;
                    let h = rect.bottom - rect.top;
                    if w > 200 && h > 200 {
                        state.visible.push((hwnd.0 as isize, title, w, h));
                    }
                }
            }
        }
    }
    BOOL(1)
}

pub fn find_wechat_window() -> Option<(isize, String, i32, i32)> {
    let mut st = WinEnumState::default();
    unsafe {
        let _ = EnumWindows(Some(enum_cb), LPARAM(&mut st as *mut _ as isize));
    }
    st.visible.into_iter().next()
}

pub fn keep_system_awake() {
    unsafe {
        let _ = SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED);
    }
}

pub fn is_wechat_logged_out(last_msg_age_secs: f64, is_connected: bool) -> bool {
    if find_weixin_pids().is_empty() {
        return true;
    }
    if is_connected && last_msg_age_secs < 60.0 {
        return false;
    }
    if let Some((_hwnd, _title, w, h)) = find_wechat_window() {
        if w > 0 && w <= 460 && h > 0 && h <= 560 {
            return true;
        }
    }
    false
}

fn copy_bytes_to_clipboard(format_id: u32, payload: &[u8]) -> bool {
    unsafe {
        if OpenClipboard(HWND(std::ptr::null_mut())).is_err() {
            return false;
        }
        let ok = (|| -> bool {
            if EmptyClipboard().is_err() {
                return false;
            }
            let Ok(hmem) = GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, payload.len()) else {
                return false;
            };
            let ptr = GlobalLock(hmem);
            if ptr.is_null() {
                return false;
            }
            std::ptr::copy_nonoverlapping(payload.as_ptr(), ptr as *mut u8, payload.len());
            let _ = GlobalUnlock(hmem);
            SetClipboardData(format_id, HANDLE(hmem.0)).is_ok()
        })();
        let _ = CloseClipboard();
        ok
    }
}

pub fn copy_text_clipboard(text: &str) -> bool {
    let mut wide: Vec<u16> = text.encode_utf16().collect();
    wide.push(0);
    let bytes: &[u8] = unsafe {
        std::slice::from_raw_parts(wide.as_ptr() as *const u8, wide.len() * 2)
    };
    copy_bytes_to_clipboard(CF_UNICODETEXT, bytes)
}

pub fn copy_image_dib_clipboard(image_path: &Path) -> bool {
    let Ok(img) = image::open(image_path) else {
        return false;
    };
    let resized = img.thumbnail(1280, 1280).to_rgb8();
    let mut bmp_buf = Cursor::new(Vec::new());
    if image::DynamicImage::ImageRgb8(resized)
        .write_to(&mut bmp_buf, image::ImageFormat::Bmp)
        .is_err()
    {
        return false;
    }
    let full = bmp_buf.into_inner();
    if full.len() <= 14 {
        return false;
    }
    copy_bytes_to_clipboard(CF_DIB, &full[14..])
}

pub fn copy_file_hdrop_clipboard(file_path: &Path) -> bool {
    let abs = fs::canonicalize(file_path).unwrap_or_else(|_| file_path.to_path_buf());
    let abs_str = abs.to_string_lossy().trim_start_matches(r"\\?\").to_string();
    // DROPFILES struct = 20 bytes: pFiles=20, pt=(0,0), fNC=0, fWide=1
    let mut payload = Vec::with_capacity(64);
    payload.extend_from_slice(&20u32.to_le_bytes());
    payload.extend_from_slice(&0i32.to_le_bytes());
    payload.extend_from_slice(&0i32.to_le_bytes());
    payload.extend_from_slice(&0i32.to_le_bytes());
    payload.extend_from_slice(&1i32.to_le_bytes());
    for u in abs_str.encode_utf16() {
        payload.extend_from_slice(&u.to_le_bytes());
    }
    payload.extend_from_slice(&[0u8; 4]);
    copy_bytes_to_clipboard(CF_HDROP, &payload)
}

unsafe fn send_ctrl_combo(vk: u16) {
    keybd_event(VK_CONTROL.0 as u8, 0, Default::default(), 0);
    keybd_event(vk as u8, 0, Default::default(), 0);
    thread::sleep(Duration::from_millis(30));
    keybd_event(vk as u8, 0, KEYEVENTF_KEYUP, 0);
    keybd_event(VK_CONTROL.0 as u8, 0, KEYEVENTF_KEYUP, 0);
}

unsafe fn send_return() {
    keybd_event(VK_RETURN.0 as u8, 0, Default::default(), 0);
    thread::sleep(Duration::from_millis(25));
    keybd_event(VK_RETURN.0 as u8, 0, KEYEVENTF_KEYUP, 0);
}

pub fn send_message(chat_name: &str, text: &str, images: &[String]) -> (bool, String) {
    let Some((hwnd_raw, _title, _w, _h)) = find_wechat_window() else {
        return (false, "未找到可见的 Windows 微信窗口，请确认微信已打开并登录".to_string());
    };
    let hwnd = HWND(hwnd_raw as *mut _);
    unsafe {
        let prev_fg = GetForegroundWindow();
        let was_iconic = IsIconic(hwnd).as_bool();
        if was_iconic {
            let _ = ShowWindow(hwnd, SW_RESTORE);
            thread::sleep(Duration::from_millis(100));
        }
        keybd_event(VK_MENU.0 as u8, 0, Default::default(), 0);
        keybd_event(VK_MENU.0 as u8, 0, KEYEVENTF_KEYUP, 0);
        let _ = SetForegroundWindow(hwnd);
        thread::sleep(Duration::from_millis(160));

        if !chat_name.trim().is_empty() {
            send_ctrl_combo(VK_F.0);
            thread::sleep(Duration::from_millis(160));
            if !copy_text_clipboard(chat_name) {
                return (false, "复制目标聊天对象名称到剪贴板失败".to_string());
            }
            send_ctrl_combo(VK_V.0);
            thread::sleep(Duration::from_millis(380));
            send_return();
            thread::sleep(Duration::from_millis(280));
        }

        if !text.trim().is_empty() {
            if !copy_text_clipboard(text) {
                return (false, "复制消息文本到剪贴板失败".to_string());
            }
            send_ctrl_combo(VK_V.0);
            thread::sleep(Duration::from_millis(120));
            send_return();
            thread::sleep(Duration::from_millis(150));
        }

        for img in images {
            let p = Path::new(img);
            if !p.exists() {
                continue;
            }
            let ext = p.extension().and_then(|e| e.to_str()).unwrap_or("").to_lowercase();
            let copied = if ext == "gif" {
                copy_file_hdrop_clipboard(p) || copy_image_dib_clipboard(p)
            } else {
                copy_image_dib_clipboard(p) || copy_file_hdrop_clipboard(p)
            };
            if !copied {
                return (false, format!("复制图片到剪贴板失败: {}", img));
            }
            send_ctrl_combo(VK_V.0);
            thread::sleep(Duration::from_millis(350));
            send_return();
            thread::sleep(Duration::from_millis(200));
        }

        if was_iconic {
            let _ = ShowWindow(hwnd, SW_MINIMIZE);
        } else if !prev_fg.0.is_null() && prev_fg != hwnd {
            let _ = SetForegroundWindow(prev_fg);
        }
    }
    let _ = PCWSTR::null();
    (true, String::new())
}

pub fn detect_wechat_proxy_env() -> Vec<(u32, Vec<String>)> {
    Vec::new()
}

pub fn restart_wechat_clean_no_proxy() -> (bool, String) {
    (
        false,
        "Windows 请在微信设置中确认未使用海外代理后手动重启微信".to_string(),
    )
}

pub fn summarize_wechat_runtime_state() -> String {
    let pids = find_weixin_pids();
    let win_desc = match find_wechat_window() {
        Some((_hwnd, title, w, h)) => format!("[{}] {}x{}", title, w, h),
        None => "none".to_string(),
    };
    format!("pids={}, win={}", pids.len(), win_desc)
}

pub fn diagnose_environment(
    db_ok: bool,
    wxid: &str,
    nickname: &str,
    db_msg: &str,
    db_res: &DbDirResolution,
) -> Vec<String> {
    let mut lines = Vec::new();
    if let Some(ref p) = db_res.path {
        lines.push(format!("✔ 微信数据目录: {} ({})", p.display(), db_res.source));
    } else {
        let preview = db_res
            .checked
            .iter()
            .take(4)
            .cloned()
            .collect::<Vec<_>>()
            .join(", ");
        lines.push(format!(
            "✘ 微信数据目录: 未定位到 xwechat_files（已排查 {} 处: {}）",
            db_res.checked.len(),
            preview
        ));
    }
    if let Some((hwnd, title, w, h)) = find_wechat_window() {
        lines.push(format!("✔ 微信窗口: 已找到 [{}] (HWND={}, {}x{})", title, hwnd, w, h));
    } else {
        lines.push("✘ 微信窗口: 未找到或隐藏 (请先在任务栏启动并登录微信)".to_string());
    }
    if db_ok {
        lines.push(format!("✔ 微信 SQLCipher 数据库: 连接成功 (wxid: {})", wxid));
        if !nickname.is_empty() {
            lines.push(format!("✔ 登录账号昵称: {}", nickname));
        }
    } else {
        lines.push(format!("✘ 微信数据库连接失败: {}", db_msg));
    }
    lines
}

pub fn extract_v2_image_aes_key() -> Option<String> {
    None
}
