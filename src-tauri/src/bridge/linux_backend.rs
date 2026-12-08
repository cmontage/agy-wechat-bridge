use crate::bridge::db_locator::{
    check_candidate_dir, collect_linux_candidate_dirs, extract_db_root_from_fd_path,
    resolve_override_dir, shallow_scan_for_xwechat_files, DbDirResolution,
};
use crate::bridge::sqlcipher::{
    collect_db_files, derive_sqlcipher4_key, extract_candidates_from_memory_slice, find_account_dirs,
    read_db_salt, verify_key_on_db, WeChatKeyStore,
};
use crate::core::platform_detect::{detect_platform, which_exists};
use crate::core::runtime_paths;
use regex::Regex;
use std::collections::{BTreeMap, HashSet};
use std::env;
use std::fs;
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

static INHIBIT_CHILD: once_cell::sync::Lazy<Arc<Mutex<Option<Child>>>> =
    once_cell::sync::Lazy::new(|| Arc::new(Mutex::new(None)));

fn detect_db_dir_from_running_pids() -> Option<PathBuf> {
    for pid in find_linux_wechat_pids() {
        let Ok(entries) = fs::read_dir(format!("/proc/{}/fd", pid)) else {
            continue;
        };
        for entry in entries.flatten() {
            let Ok(target) = fs::read_link(entry.path()) else {
                continue;
            };
            if let Some(cand) = extract_db_root_from_fd_path(&target) {
                if cand.is_dir() && !find_account_dirs(&cand).is_empty() {
                    return Some(cand);
                }
            }
        }
    }
    None
}

pub fn detect_db_dir_detailed(configured_dir: &str) -> DbDirResolution {
    let mut res = DbDirResolution::empty();

    // 1. Explicit manual config override or WECHAT_DB_DIR env var
    let env_dir = env::var("WECHAT_DB_DIR").ok();
    if let Some((hit, src)) = resolve_override_dir(configured_dir, env_dir.as_deref(), &mut res.checked) {
        res.path = Some(hit);
        res.source = src;
        return res;
    }

    // 2. Live reverse-lookup from running WeChat process open file descriptors (/proc/<pid>/fd)
    if let Some(live_dir) = detect_db_dir_from_running_pids() {
        res.push_checked(&live_dir);
        res.path = Some(live_dir);
        res.source = "运行中微信进程 (/proc/<pid>/fd) 实时定位".to_string();
        return res;
    }

    // 3. XDG localized Documents (e.g. Debian 13 XFCE 中文 ~/文档) + Debian/Ubuntu/Arch/Flatpak/Snap table
    if let Some(home) = dirs::home_dir() {
        let xdg_data = env::var("XDG_DATA_HOME").ok();
        let xdg_cfg = env::var("XDG_CONFIG_HOME").ok();
        let user_dirs_path = xdg_cfg
            .as_deref()
            .filter(|s| !s.trim().is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| home.join(".config"))
            .join("user-dirs.dirs");
        let user_dirs_content = fs::read_to_string(&user_dirs_path).ok();

        let candidates = collect_linux_candidate_dirs(
            &home,
            xdg_data.as_deref(),
            xdg_cfg.as_deref(),
            user_dirs_content.as_deref(),
        );
        for (cand, src_label) in candidates {
            if let Some(hit) = check_candidate_dir(&cand, &mut res.checked) {
                res.path = Some(hit);
                res.source = src_label.to_string();
                return res;
            }
        }

        // 4. Bounded fallback search under $HOME (depth <= 3, skipping caches/repos)
        if let Some(fallback) = shallow_scan_for_xwechat_files(&home, 3) {
            res.push_checked(&fallback);
            res.path = Some(fallback);
            res.source = "用户主目录浅层自动搜索".to_string();
            return res;
        }
    }

    res
}

pub fn auto_detect_db_dir() -> Option<PathBuf> {
    detect_db_dir_detailed("").path
}

pub fn find_linux_wechat_pids() -> Vec<u32> {
    let mut pids = Vec::new();
    let Ok(entries) = fs::read_dir("/proc") else {
        return pids;
    };
    for e in entries.flatten() {
        let fname = e.file_name();
        let Some(s) = fname.to_str() else { continue };
        let Ok(pid) = s.parse::<u32>() else { continue };
        let comm = fs::read_to_string(format!("/proc/{}/comm", pid))
            .unwrap_or_default()
            .trim()
            .to_lowercase();
        let cmdline = fs::read(format!("/proc/{}/cmdline", pid))
            .map(|mut b| {
                for byte in &mut b {
                    if *byte == 0 {
                        *byte = b' ';
                    }
                }
                String::from_utf8_lossy(&b).to_lowercase()
            })
            .unwrap_or_default();
        if (comm == "wechat"
            || comm == "weixin"
            || cmdline.contains("/wechat")
            || cmdline.contains("/opt/wechat")
            || cmdline.contains("wechat-universal")
            || cmdline.contains("com.tencent.wechat"))
            && !cmdline.contains("agy-wechat-bridge")
        {
            pids.push(pid);
        }
    }
    pids
}

fn prioritize_wechat_pids(pids: Vec<u32>) -> Vec<u32> {
    let mut with_db = Vec::new();
    let mut others = Vec::new();
    for pid in pids {
        let mut holds_db = false;
        if let Ok(entries) = fs::read_dir(format!("/proc/{}/fd", pid)) {
            for e in entries.flatten() {
                if let Ok(target) = fs::read_link(e.path()) {
                    if extract_db_root_from_fd_path(&target).is_some() {
                        holds_db = true;
                        break;
                    }
                }
            }
        }
        if holds_db {
            with_db.push(pid);
        } else {
            others.push(pid);
        }
    }
    with_db.extend(others);
    with_db
}

pub fn scan_process_memory_for_keys(
    pid: u32,
    db_files: &BTreeMap<String, PathBuf>,
) -> (BTreeMap<String, String>, Option<String>) {
    let mut found = BTreeMap::new();
    if db_files.is_empty() {
        return (found, Some("未发现本地微信数据库文件".to_string()));
    }
    let maps_txt = match fs::read_to_string(format!("/proc/{}/maps", pid)) {
        Ok(s) => s,
        Err(e) => {
            return (
                found,
                Some(format!("无法读取 /proc/{}/maps ({})，请点击提权提取或手动导入密钥", pid, e)),
            )
        }
    };
    let mut regions: Vec<(u64, u64)> = Vec::new();
    for line in maps_txt.lines() {
        let parts: Vec<&str> = line.split_whitespace().collect();
        if parts.len() < 2 || !parts[1].contains('r') || !parts[1].contains('w') {
            continue;
        }
        if let Some((a, b)) = parts[0].split_once('-') {
            if let (Ok(start), Ok(end)) = (u64::from_str_radix(a, 16), u64::from_str_radix(b, 16)) {
                let sz = end.saturating_sub(start);
                if sz > 0 && sz <= 256 * 1024 * 1024 {
                    regions.push((start, sz));
                }
            }
        }
    }

    let mut mem_f = match fs::File::open(format!("/proc/{}/mem", pid)) {
        Ok(f) => f,
        Err(_) => {
            return (
                found,
                Some("权限不足（yama ptrace_scope=1），请点击「自动提取密钥」(pkexec) 或手动导入密钥".to_string()),
            )
        }
    };

    let mut db_salts: Vec<(String, [u8; 16], String)> = Vec::new();
    for (rel, full) in db_files {
        if let Some(salt) = read_db_salt(full) {
            db_salts.push((rel.clone(), salt, hex::encode(salt)));
        }
    }

    for (start, sz) in regions {
        if found.len() >= db_files.len() {
            break;
        }
        if mem_f.seek(SeekFrom::Start(start)).is_err() {
            continue;
        }
        let mut buf = vec![0u8; sz as usize];
        if mem_f.read_exact(&mut buf).is_err() {
            continue;
        }
        let candidates = extract_candidates_from_memory_slice(&buf, &db_salts);
        for (target_rel, cand) in candidates {
            if let Some(rel) = target_rel {
                if found.contains_key(&rel) {
                    continue;
                }
                if let Some(full) = db_files.get(&rel) {
                    if verify_key_on_db(full, &cand, false) {
                        found.insert(rel, hex::encode(&cand));
                    } else if cand.len() == 32 && verify_key_on_db(full, &cand, true) {
                        if let Some(salt) = read_db_salt(full) {
                            let derived = derive_sqlcipher4_key(&cand, &salt);
                            found.insert(rel, hex::encode(derived));
                        }
                    }
                }
            } else {
                for (rel, full) in db_files {
                    if found.contains_key(rel) {
                        continue;
                    }
                    if verify_key_on_db(full, &cand, false) {
                        found.insert(rel.clone(), hex::encode(&cand));
                    } else if cand.len() == 32 && verify_key_on_db(full, &cand, true) {
                        if let Some(salt) = read_db_salt(full) {
                            let derived = derive_sqlcipher4_key(&cand, &salt);
                            found.insert(rel.clone(), hex::encode(derived));
                        }
                    }
                }
            }
        }
    }

    if found.is_empty() {
        (
            found,
            Some("未在运行内存中匹配到可解密数据库的密钥，建议使用外部工具提取后在此手动导入。".to_string()),
        )
    } else {
        (found, None)
    }
}

pub fn run_privileged_key_extract_cli(out_json_path: &str, db_dir_override: Option<&str>) -> i32 {
    let res = detect_db_dir_detailed(db_dir_override.unwrap_or(""));
    let Some(db_dir) = res.path else {
        eprintln!("未找到 Linux 微信 xwechat_files 目录");
        return 2;
    };
    let accounts = find_account_dirs(&db_dir);
    let Some(acc) = accounts.last() else {
        eprintln!("未找到有效账号 db_storage 目录");
        return 3;
    };
    let db_files = collect_db_files(acc);
    let pids = prioritize_wechat_pids(find_linux_wechat_pids());
    if pids.is_empty() {
        eprintln!("未检测到正在运行的 Linux 微信进程");
        return 4;
    }
    let mut merged = BTreeMap::new();
    let mut last_err = None;
    for pid in pids {
        let (found, err) = scan_process_memory_for_keys(pid, &db_files);
        merged.extend(found);
        if err.is_some() {
            last_err = err;
        }
        if merged.len() >= db_files.len() {
            break;
        }
    }
    if merged.is_empty() {
        eprintln!("{}", last_err.unwrap_or_else(|| "未能提取到有效数据库密钥".to_string()));
        return 5;
    }
    let p = Path::new(out_json_path);
    if let Some(parent) = p.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let payload = serde_json::json!({ "keys": merged });
    if fs::write(p, serde_json::to_string_pretty(&payload).unwrap_or_default()).is_err() {
        return 6;
    }
    use std::os::unix::fs::PermissionsExt;
    let _ = fs::set_permissions(p, fs::Permissions::from_mode(0o644));
    println!("Extracted {} database keys.", merged.len());
    0
}

pub fn ensure_keys_for_db(
    key_store: &WeChatKeyStore,
    db_files: &BTreeMap<String, PathBuf>,
) -> (bool, String) {
    let pids = prioritize_wechat_pids(find_linux_wechat_pids());
    if pids.is_empty() {
        return (false, "未检测到正在运行的 Linux 微信进程，请先登录微信".to_string());
    }
    let mut merged = BTreeMap::new();
    let mut last_err = None;
    for pid in pids {
        let (found, err) = scan_process_memory_for_keys(pid, db_files);
        merged.extend(found);
        if err.is_some() {
            last_err = err;
        }
        if !merged.is_empty() && merged.len() >= db_files.len() {
            break;
        }
    }
    if !merged.is_empty() {
        let count = merged.len();
        key_store.set_db_keys(merged, "", "");
        return (true, format!("成功自动提取并缓存 {} 个数据库密钥", count));
    }
    (
        false,
        last_err.unwrap_or_else(|| {
            "未能自动获取密钥（可能是 yama ptrace 限制），请点击「自动提取密钥」(pkexec) 或手动导入密钥".to_string()
        }),
    )
}

pub fn extract_keys_via_pkexec(
    key_store: &WeChatKeyStore,
    db_files: &BTreeMap<String, PathBuf>,
    db_dir: &Path,
) -> (bool, String) {
    let (ok, msg) = ensure_keys_for_db(key_store, db_files);
    if ok {
        return (true, msg);
    }
    if !which_exists("pkexec") {
        return (false, "系统未安装 pkexec（polkit），请手动赋权 CAP_SYS_PTRACE 或粘贴导入密钥".to_string());
    }
    let exe = match env::current_exe() {
        Ok(e) => e,
        Err(e) => return (false, format!("获取当前程序路径失败: {}", e)),
    };
    let tmp_out = std::env::temp_dir().join(format!("agy_wx_keys_{}.json", std::process::id()));
    let data_dir = runtime_paths::get_data_dir();
    let res = Command::new("pkexec")
        .arg(&exe)
        .arg("--extract-linux-keys")
        .arg(&tmp_out)
        .arg("--data-dir")
        .arg(&data_dir)
        .arg("--db-dir")
        .arg(db_dir)
        .output();

    let out = match res {
        Ok(o) if o.status.success() && tmp_out.exists() => {
            let raw = fs::read_to_string(&tmp_out).unwrap_or_default();
            let _ = fs::remove_file(&tmp_out);
            key_store.import_keys(&raw, Some(db_files))
        }
        Ok(o) => {
            let _ = fs::remove_file(&tmp_out);
            let err = String::from_utf8_lossy(&o.stderr).trim().to_string();
            (false, format!("提权提取未成功: {}", err))
        }
        Err(e) => (false, format!("执行 pkexec 异常: {}", e)),
    };
    out
}

pub fn keep_system_awake() {
    let mut guard = INHIBIT_CHILD.lock().unwrap();
    if let Some(ref mut ch) = *guard {
        if ch.try_wait().ok().flatten().is_none() {
            return;
        }
    }
    if which_exists("systemd-inhibit") {
        if let Ok(child) = Command::new("systemd-inhibit")
            .args([
                "--what=idle",
                "--who=agy-wechat-bridge",
                "--why=Keep WeChat bridge online",
                "--mode=block",
                "sleep",
                "infinity",
            ])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
        {
            *guard = Some(child);
        }
    }
}

pub fn stop_keep_awake() {
    let mut guard = INHIBIT_CHILD.lock().unwrap();
    if let Some(mut ch) = guard.take() {
        let _ = ch.kill();
        let _ = ch.wait();
    }
}

fn run_cmd_capture(args: &[&str]) -> (i32, String, String) {
    if args.is_empty() {
        return (1, String::new(), String::new());
    }
    match Command::new(args[0]).args(&args[1..]).output() {
        Ok(o) => (
            o.status.code().unwrap_or(1),
            String::from_utf8_lossy(&o.stdout).trim().to_string(),
            String::from_utf8_lossy(&o.stderr).trim().to_string(),
        ),
        Err(e) => (127, String::new(), e.to_string()),
    }
}

fn pipe_to_cmd(args: &[&str], data: &[u8]) -> bool {
    if args.is_empty() {
        return false;
    }
    let Ok(mut child) = Command::new(args[0])
        .args(&args[1..])
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
    else {
        return false;
    };
    if let Some(mut stdin) = child.stdin.take() {
        let _ = stdin.write_all(data);
    }
    child.wait().map(|s| s.success()).unwrap_or(false)
}

fn copy_text_linux(text: &str, ds: &str) -> bool {
    let bytes = text.as_bytes();
    if ds == "wayland" && which_exists("wl-copy") {
        if pipe_to_cmd(&["wl-copy", "--type", "text/plain;charset=utf-8"], bytes) {
            return true;
        }
    }
    if which_exists("xclip") && pipe_to_cmd(&["xclip", "-selection", "clipboard"], bytes) {
        return true;
    }
    if which_exists("xsel") && pipe_to_cmd(&["xsel", "--clipboard", "--input"], bytes) {
        return true;
    }
    false
}

fn copy_image_linux(path: &Path, ds: &str) -> bool {
    let Ok(img) = image::open(path) else {
        return false;
    };
    let mut buf = std::io::Cursor::new(Vec::new());
    if img
        .thumbnail(1280, 1280)
        .write_to(&mut buf, image::ImageFormat::Png)
        .is_err()
    {
        return false;
    }
    let bytes = buf.into_inner();
    if ds == "wayland" && which_exists("wl-copy") {
        if pipe_to_cmd(&["wl-copy", "--type", "image/png"], &bytes) {
            return true;
        }
    }
    if which_exists("xclip")
        && pipe_to_cmd(&["xclip", "-selection", "clipboard", "-t", "image/png"], &bytes)
    {
        return true;
    }
    false
}

pub fn find_x11_wechat_window() -> Option<(String, String, i32, i32)> {
    if !which_exists("xdotool") {
        return None;
    }
    let my_pid = std::process::id().to_string();
    let wx_pids: HashSet<String> = find_linux_wechat_pids()
        .into_iter()
        .map(|p| p.to_string())
        .collect();

    let mut fallback: Option<(String, String, i32, i32)> = None;
    let mut seen_wids = HashSet::new();

    for query in [
        vec!["xdotool", "search", "--onlyvisible", "--class", "wechat"],
        vec!["xdotool", "search", "--onlyvisible", "--class", "weixin"],
        vec!["xdotool", "search", "--onlyvisible", "--name", "^微信$"],
        vec!["xdotool", "search", "--onlyvisible", "--name", "微信"],
        vec!["xdotool", "search", "--onlyvisible", "--name", "WeChat"],
        vec!["xdotool", "search", "--onlyvisible", "--name", "Weixin"],
    ] {
        let (rc, out, _) = run_cmd_capture(&query);
        if rc != 0 {
            continue;
        }
        for line in out.lines() {
            let wid = line.trim();
            if wid.is_empty() || !wid.chars().all(|c| c.is_ascii_digit()) {
                continue;
            }
            if !seen_wids.insert(wid.to_string()) {
                continue;
            }
            let (_, win_pid, _) = run_cmd_capture(&["xdotool", "getwindowpid", wid]);
            let (_, title, _) = run_cmd_capture(&["xdotool", "getwindowname", wid]);
            let t_lower = title.to_lowercase();
            if win_pid.trim() == my_pid
                || t_lower.contains("antigravity wechat bridge")
                || t_lower.contains("agy-wechat-bridge")
            {
                continue;
            }
            let (_, geo, _) = run_cmd_capture(&["xdotool", "getwindowgeometry", "--shell", wid]);
            let w = Regex::new(r"WIDTH=(\d+)")
                .ok()
                .and_then(|r| r.captures(&geo))
                .and_then(|c| c[1].parse::<i32>().ok())
                .unwrap_or(0);
            let h = Regex::new(r"HEIGHT=(\d+)")
                .ok()
                .and_then(|r| r.captures(&geo))
                .and_then(|c| c[1].parse::<i32>().ok())
                .unwrap_or(0);
            if wx_pids.contains(win_pid.trim()) || title == "微信" || title == "WeChat" || title == "Weixin" {
                return Some((wid.to_string(), title, w, h));
            }
            if fallback.is_none() && w > 0 && h > 0 {
                fallback = Some((wid.to_string(), title, w, h));
            }
        }
    }
    fallback
}

pub fn is_wechat_logged_out(last_msg_age_secs: f64, is_connected: bool) -> bool {
    if find_linux_wechat_pids().is_empty() {
        return true;
    }
    if is_connected && last_msg_age_secs < 60.0 {
        return false;
    }
    if let Some((_wid, _t, w, h)) = find_x11_wechat_window() {
        if w > 0 && w <= 460 && h > 0 && h <= 560 {
            return true;
        }
    }
    false
}

pub fn send_message(chat_name: &str, text: &str, images: &[String]) -> (bool, String) {
    let pinfo = detect_platform();
    let ds = pinfo.display_server.as_str();
    if ds == "headless" {
        return (
            false,
            "当前为无头终端环境（未检测到 X11 DISPLAY 或 Wayland），无法模拟桌面发送".to_string(),
        );
    }

    if ds == "x11" || (ds == "wayland" && !which_exists("ydotool") && !which_exists("wtype") && find_x11_wechat_window().is_some()) {
        if !which_exists("xdotool") {
            return (false, "缺少 xdotool 工具，无法在 X11 下控制微信窗口".to_string());
        }
        if !which_exists("xclip") && !which_exists("xsel") {
            return (false, "缺少 xclip / xsel 工具，无法粘贴消息".to_string());
        }
        let Some((wid, _, _, _)) = find_x11_wechat_window() else {
            return (false, "未找到可见的 Linux 微信窗口，请确认微信已打开并登录".to_string());
        };
        let (_, prev_win, _) = run_cmd_capture(&["xdotool", "getactivewindow"]);
        let (rc, _, err) = run_cmd_capture(&["xdotool", "windowactivate", "--sync", &wid]);
        if rc != 0 {
            return (false, format!("激活微信窗口失败: {}", err));
        }
        thread::sleep(Duration::from_millis(180));

        if !chat_name.trim().is_empty() {
            run_cmd_capture(&["xdotool", "key", "--window", &wid, "ctrl+f"]);
            thread::sleep(Duration::from_millis(150));
            if !copy_text_linux(chat_name, "x11") {
                return (false, "复制目标聊天对象名称失败".to_string());
            }
            run_cmd_capture(&["xdotool", "key", "--window", &wid, "ctrl+v"]);
            thread::sleep(Duration::from_millis(350));
            run_cmd_capture(&["xdotool", "key", "--window", &wid, "Return"]);
            thread::sleep(Duration::from_millis(280));
        }
        if !text.trim().is_empty() {
            if !copy_text_linux(text, "x11") {
                return (false, "复制文本失败".to_string());
            }
            run_cmd_capture(&["xdotool", "key", "--window", &wid, "ctrl+v"]);
            thread::sleep(Duration::from_millis(150));
            run_cmd_capture(&["xdotool", "key", "--window", &wid, "Return"]);
            thread::sleep(Duration::from_millis(150));
        }
        for img in images {
            let p = Path::new(img);
            if !p.exists() {
                continue;
            }
            if !copy_image_linux(p, "x11") {
                return (false, format!("复制图片失败: {}", img));
            }
            run_cmd_capture(&["xdotool", "key", "--window", &wid, "ctrl+v"]);
            thread::sleep(Duration::from_millis(350));
            run_cmd_capture(&["xdotool", "key", "--window", &wid, "Return"]);
            thread::sleep(Duration::from_millis(200));
        }
        if !prev_win.is_empty() && prev_win.chars().all(|c| c.is_ascii_digit()) && prev_win != wid {
            run_cmd_capture(&["xdotool", "windowactivate", &prev_win]);
        }
        return (true, String::new());
    }

    // Wayland path
    if !which_exists("wl-copy") {
        return (false, "Wayland 环境下缺少 wl-clipboard (wl-copy)".to_string());
    }
    let injector = if which_exists("ydotool") {
        "ydotool"
    } else if which_exists("wtype") {
        "wtype"
    } else {
        return (
            false,
            "Wayland 环境下缺少输入注入工具 (ydotool 或 wtype)，或请切换至 X11 会话".to_string(),
        );
    };

    let paste_and_enter = || {
        if injector == "ydotool" {
            run_cmd_capture(&["ydotool", "key", "29:1", "47:1", "47:0", "29:0"]);
            thread::sleep(Duration::from_millis(180));
            run_cmd_capture(&["ydotool", "key", "28:1", "28:0"]);
        } else {
            run_cmd_capture(&["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"]);
            thread::sleep(Duration::from_millis(180));
            run_cmd_capture(&["wtype", "-k", "Return"]);
        }
    };

    if !chat_name.trim().is_empty() {
        if injector == "ydotool" {
            run_cmd_capture(&["ydotool", "key", "29:1", "33:1", "33:0", "29:0"]);
        } else {
            run_cmd_capture(&["wtype", "-M", "ctrl", "-k", "f", "-m", "ctrl"]);
        }
        thread::sleep(Duration::from_millis(150));
        if !copy_text_linux(chat_name, "wayland") {
            return (false, "Wayland 复制目标聊天对象名称失败".to_string());
        }
        paste_and_enter();
        thread::sleep(Duration::from_millis(280));
    }
    if !text.trim().is_empty() {
        if !copy_text_linux(text, "wayland") {
            return (false, "Wayland 复制文本失败".to_string());
        }
        paste_and_enter();
        thread::sleep(Duration::from_millis(150));
    }
    for img in images {
        let p = Path::new(img);
        if !p.exists() {
            continue;
        }
        if !copy_image_linux(p, "wayland") {
            return (false, format!("Wayland 复制图片失败: {}", img));
        }
        paste_and_enter();
        thread::sleep(Duration::from_millis(200));
    }
    (true, String::new())
}

pub fn diagnose_environment(
    db_ok: bool,
    wxid: &str,
    nickname: &str,
    db_msg: &str,
    db_res: &DbDirResolution,
) -> Vec<String> {
    let info = detect_platform();
    let mut lines = vec![format!(
        "✔ 运行平台: {} ({}) | 显示协议: {}",
        info.distro_pretty,
        info.arch,
        info.display_server.to_uppercase()
    )];
    if let Some(ref p) = db_res.path {
        lines.push(format!("✔ 微信数据目录: {} ({})", p.display(), db_res.source));
    } else {
        let preview = db_res
            .checked
            .iter()
            .take(6)
            .cloned()
            .collect::<Vec<_>>()
            .join(", ");
        lines.push(format!(
            "✘ 微信数据目录: 未定位到 xwechat_files（已排查 {} 处，如: {}）",
            db_res.checked.len(),
            preview
        ));
    }
    let pids = find_linux_wechat_pids();
    if pids.is_empty() {
        lines.push("✘ Linux 微信进程: 未运行 (请先启动原生 Linux 微信 4.x)".to_string());
    } else {
        let s: Vec<String> = pids.into_iter().map(|p| p.to_string()).collect();
        lines.push(format!("✔ Linux 微信进程: 运行中 (PID: {})", s.join(", ")));
    }
    if let Some((wid, title, w, h)) = find_x11_wechat_window() {
        lines.push(format!("✔ 微信窗口: 已定位 [{}] (X11 WID={}, {}x{})", title, wid, w, h));
    } else {
        lines.push("⚠ 微信窗口: 未定位到可见 X11 主窗口（Wayland/无头下请确保微信运行）".to_string());
    }

    if info.display_server == "x11" {
        let has_xdo = *info.tools.get("xdotool").unwrap_or(&false);
        let has_clip = *info.tools.get("xclip").unwrap_or(&false)
            || *info.tools.get("xsel").unwrap_or(&false);
        lines.push(format!(
            "{} X11 窗口控制 (xdotool): {}",
            if has_xdo { "✔" } else { "✘" },
            if has_xdo { "可用" } else { "缺失" }
        ));
        lines.push(format!(
            "{} X11 剪贴板 (xclip/xsel): {}",
            if has_clip { "✔" } else { "✘" },
            if has_clip { "可用" } else { "缺失" }
        ));
        if !has_xdo || !has_clip {
            if info.distro_id == "arch" {
                lines.push("  💡 Arch 安装命令: sudo pacman -S xdotool xclip".to_string());
            } else {
                lines.push("  💡 Debian/Ubuntu 安装命令: sudo apt install -y xdotool xclip".to_string());
            }
        }
    } else if info.display_server == "wayland" {
        let has_wl = *info.tools.get("wl-copy").unwrap_or(&false);
        let has_inj = *info.tools.get("ydotool").unwrap_or(&false)
            || *info.tools.get("wtype").unwrap_or(&false);
        lines.push(format!(
            "{} Wayland 剪贴板 (wl-clipboard): {}",
            if has_wl { "✔" } else { "✘" },
            if has_wl { "可用" } else { "缺失" }
        ));
        lines.push(format!(
            "{} Wayland 输入注入 (ydotool/wtype): {}",
            if has_inj { "✔" } else { "✘" },
            if has_inj { "可用" } else { "缺失" }
        ));
    }

    if db_ok {
        lines.push(format!("✔ 微信 SQLCipher 数据库: 连接成功 (wxid: {})", wxid));
        if !nickname.is_empty() {
            lines.push(format!("✔ 登录账号昵称: {}", nickname));
        }
    } else {
        lines.push(format!("✘ 微信数据库未就绪: {}", db_msg));
    }
    lines
}
