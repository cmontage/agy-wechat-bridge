use crate::bridge::db_locator::{
    check_candidate_dir, collect_linux_candidate_dirs, extract_db_root_from_fd_path,
    resolve_override_dir, shallow_scan_for_xwechat_files, DbDirResolution,
};
use crate::bridge::sqlcipher::{
    collect_db_files, derive_sqlcipher4_key, extract_candidates_from_memory_slice, find_account_dirs,
    find_sqlcipher_struct_offsets, read_db_salt, try_derive_verified_key_for_db,
    verify_key_on_db, verify_key_on_page1, CandidateKind, WeChatKeyStore, PAGE_SZ,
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
use std::time::{Duration, Instant};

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

struct ScanStats {
    regions_total: usize,
    regions_scanned: usize,
    bytes_scanned: u64,
    pragma_cands: usize,
    salt_hex_cands: usize,
    binary_cands: usize,
    wcdb_cands: usize,
    codec_structs: usize,
    ptr_keys_tested: usize,
    passphrase_checks: usize,
    elapsed_ms: u128,
    timed_out: bool,
    mem_error: Option<String>,
}

fn find_valid_range_end(ranges: &[(u64, u64)], addr: u64, min_len: u64) -> Option<u64> {
    if addr < 0x10000 {
        return None;
    }
    let idx = ranges.partition_point(|&(s, _)| s <= addr);
    if idx == 0 {
        return None;
    }
    let (s, e) = ranges[idx - 1];
    if addr >= s && addr.saturating_add(min_len) <= e {
        Some(e)
    } else {
        None
    }
}

fn read_mem_at(
    mem_f: &mut fs::File,
    ranges: &[(u64, u64)],
    addr: u64,
    want_len: usize,
) -> Option<Vec<u8>> {
    let range_end = find_valid_range_end(ranges, addr, 32)?;
    let avail = (range_end - addr) as usize;
    let take = want_len.min(avail).max(32);
    if mem_f.seek(SeekFrom::Start(addr)).is_err() {
        return None;
    }
    let mut buf = vec![0u8; take];
    if mem_f.read_exact(&mut buf).is_err() {
        return None;
    }
    Some(buf)
}

fn split_wechat_pids_by_db_handle(pids: Vec<u32>) -> (Vec<u32>, Vec<u32>) {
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
    (with_db, others)
}

fn select_target_wechat_pids() -> Vec<u32> {
    let (with_db, others) = split_wechat_pids_by_db_handle(find_linux_wechat_pids());
    if !with_db.is_empty() {
        with_db
    } else {
        others
    }
}

fn scan_process_memory_with_stats(
    pid: u32,
    db_files: &BTreeMap<String, PathBuf>,
    budget_secs: u64,
) -> (BTreeMap<String, String>, ScanStats) {
    let t0 = Instant::now();
    let mut found = BTreeMap::new();
    let mut stats = ScanStats {
        regions_total: 0,
        regions_scanned: 0,
        bytes_scanned: 0,
        pragma_cands: 0,
        salt_hex_cands: 0,
        binary_cands: 0,
        wcdb_cands: 0,
        codec_structs: 0,
        ptr_keys_tested: 0,
        passphrase_checks: 0,
        elapsed_ms: 0,
        timed_out: false,
        mem_error: None,
    };

    if db_files.is_empty() {
        stats.mem_error = Some("未发现本地微信数据库文件".to_string());
        stats.elapsed_ms = t0.elapsed().as_millis();
        return (found, stats);
    }

    let maps_txt = match fs::read_to_string(format!("/proc/{}/maps", pid)) {
        Ok(s) => s,
        Err(e) => {
            stats.mem_error = Some(format!(
                "无法读取 /proc/{}/maps ({})，请点击提权提取或手动导入密钥",
                pid, e
            ));
            stats.elapsed_ms = t0.elapsed().as_millis();
            return (found, stats);
        }
    };

    let mut regions: Vec<(u8, u64, u64)> = Vec::new();
    for line in maps_txt.lines() {
        let parts: Vec<&str> = line.split_whitespace().collect();
        if parts.len() < 2 || !parts[1].contains('r') || !parts[1].contains('w') {
            continue;
        }
        let pathname = if parts.len() >= 6 { parts[5] } else { "" };
        if pathname.starts_with("/dev/")
            || matches!(pathname, "[vvar]" | "[vdso]" | "[vsyscall]")
        {
            continue;
        }
        let prio: u8 = if pathname == "[heap]" {
            0
        } else if pathname.is_empty() || pathname.starts_with("[anon:") {
            1
        } else if !pathname.starts_with('/') {
            2
        } else {
            3
        };
        if let Some((a, b)) = parts[0].split_once('-') {
            if let (Ok(start), Ok(end)) = (u64::from_str_radix(a, 16), u64::from_str_radix(b, 16)) {
                let sz = end.saturating_sub(start);
                if sz > 0 && sz <= 256 * 1024 * 1024 {
                    regions.push((prio, start, sz));
                }
            }
        }
    }
    regions.sort_by_key(|r| (r.0, r.1));
    stats.regions_total = regions.len();

    let mut valid_ranges: Vec<(u64, u64)> = regions
        .iter()
        .map(|&(_, start, sz)| (start, start.saturating_add(sz)))
        .collect();
    valid_ranges.sort_by_key(|r| r.0);

    let mut mem_f = match fs::File::open(format!("/proc/{}/mem", pid)) {
        Ok(f) => f,
        Err(_) => {
            stats.mem_error = Some(
                "权限不足（yama ptrace_scope=1），请点击「自动提取密钥」(pkexec) 或手动导入密钥"
                    .to_string(),
            );
            stats.elapsed_ms = t0.elapsed().as_millis();
            return (found, stats);
        }
    };

    let mut db_salts: Vec<(String, [u8; 16], String)> = Vec::new();
    let mut db_page1s: Vec<(String, [u8; PAGE_SZ])> = Vec::new();
    for (rel, full) in db_files {
        if let Some(salt) = read_db_salt(full) {
            db_salts.push((rel.clone(), salt, hex::encode(salt)));
        }
        if let Ok(mut f) = fs::File::open(full) {
            let mut p1 = [0u8; PAGE_SZ];
            if f.read_exact(&mut p1).is_ok() {
                db_page1s.push((rel.clone(), p1));
            }
        }
    }

    const MAX_PASSPHRASE_CHECKS: usize = 16;
    let mut visited_ptrs: HashSet<u64> = HashSet::new();

    for (_prio, start, sz) in regions {
        if found.len() >= db_files.len() {
            break;
        }
        if t0.elapsed().as_secs() >= budget_secs {
            stats.timed_out = true;
            break;
        }
        if mem_f.seek(SeekFrom::Start(start)).is_err() {
            continue;
        }
        let mut buf = vec![0u8; sz as usize];
        if mem_f.read_exact(&mut buf).is_err() {
            continue;
        }
        stats.regions_scanned += 1;
        stats.bytes_scanned += sz;

        // Pass A: SQLCipher 4 / WCDB codec_ctx struct signature + 2-level pointer chasing
        let struct_offsets = find_sqlcipher_struct_offsets(&buf);
        stats.codec_structs += struct_offsets.len();
        for off in struct_offsets {
            if found.len() >= db_files.len() || t0.elapsed().as_secs() >= budget_secs {
                break;
            }
            let ws = off.saturating_sub(128);
            let we = (off + 256).min(buf.len());
            // Align `pos` to 8 bytes relative to virtual address (`start`)
            let mut pos = ws + ((8 - ((start as usize + ws) & 7)) & 7);
            while pos + 8 <= we {
                let p1 = u64::from_le_bytes([
                    buf[pos],
                    buf[pos + 1],
                    buf[pos + 2],
                    buf[pos + 3],
                    buf[pos + 4],
                    buf[pos + 5],
                    buf[pos + 6],
                    buf[pos + 7],
                ]);
                pos += 8;
                if (p1 & 3) != 0 || !visited_ptrs.insert(p1) {
                    continue;
                }
                let Some(d1) = read_mem_at(&mut mem_f, &valid_ranges, p1, 96) else {
                    continue;
                };
                if d1.len() >= 32 && d1[..32] != [0u8; 32] {
                    stats.ptr_keys_tested += 1;
                    for (rel, p1_bytes) in &db_page1s {
                        if !found.contains_key(rel)
                            && verify_key_on_page1(p1_bytes, &d1[..32], false)
                        {
                            found.insert(rel.clone(), hex::encode(&d1[..32]));
                        }
                    }
                }
                // Depth 2: follow pointers inside p1 (e.g. codec_ctx -> cipher_ctx *read_ctx -> *key)
                let mut inner = 0usize;
                while inner + 8 <= d1.len() {
                    let p2 = u64::from_le_bytes([
                        d1[inner],
                        d1[inner + 1],
                        d1[inner + 2],
                        d1[inner + 3],
                        d1[inner + 4],
                        d1[inner + 5],
                        d1[inner + 6],
                        d1[inner + 7],
                    ]);
                    inner += 8;
                    if (p2 & 3) != 0 || !visited_ptrs.insert(p2) {
                        continue;
                    }
                    let Some(d2) = read_mem_at(&mut mem_f, &valid_ranges, p2, 32) else {
                        continue;
                    };
                    if d2.len() >= 32 && d2[..32] != [0u8; 32] {
                        stats.ptr_keys_tested += 1;
                        for (rel, p1_bytes) in &db_page1s {
                            if !found.contains_key(rel)
                                && verify_key_on_page1(p1_bytes, &d2[..32], false)
                            {
                                found.insert(rel.clone(), hex::encode(&d2[..32]));
                            }
                        }
                    }
                }
            }
        }

        if found.len() >= db_files.len() {
            break;
        }

        // Pass B: Direct literal / salt-anchored LUT scan
        let candidates = extract_candidates_from_memory_slice(&buf, &db_salts);
        for cand in candidates {
            match cand.kind {
                CandidateKind::PragmaLiteral => stats.pragma_cands += 1,
                CandidateKind::SaltHexConcat => stats.salt_hex_cands += 1,
                CandidateKind::BinaryStruct => stats.binary_cands += 1,
                CandidateKind::WcdbMarker => stats.wcdb_cands += 1,
            }

            if let Some(ref rel) = cand.target_rel {
                if found.contains_key(rel) {
                    continue;
                }
                if let Some((_, p1_bytes)) = db_page1s.iter().find(|(r, _)| r == rel) {
                    if verify_key_on_page1(p1_bytes, &cand.bytes, false) {
                        found.insert(rel.clone(), hex::encode(&cand.bytes));
                    }
                }
            } else {
                for (rel, p1_bytes) in &db_page1s {
                    if found.contains_key(rel) {
                        continue;
                    }
                    if verify_key_on_page1(p1_bytes, &cand.bytes, false) {
                        found.insert(rel.clone(), hex::encode(&cand.bytes));
                    }
                }
                // Only PragmaLiteral x'<64hex>' is ever tested as a passphrase (256k PBKDF2 iter), strictly capped
                if cand.kind == CandidateKind::PragmaLiteral
                    && cand.bytes.len() == 32
                    && stats.passphrase_checks < MAX_PASSPHRASE_CHECKS
                {
                    if let Some((probe_rel, probe_full)) = db_files.iter().find(|(r, _)| !found.contains_key(*r)) {
                        stats.passphrase_checks += 1;
                        if verify_key_on_db(probe_full, &cand.bytes, true) {
                            if let Some(salt) = read_db_salt(probe_full) {
                                let derived = derive_sqlcipher4_key(&cand.bytes, &salt);
                                found.insert(probe_rel.clone(), hex::encode(derived));
                            }
                            for (rel, full) in db_files {
                                if !found.contains_key(rel) && verify_key_on_db(full, &cand.bytes, true) {
                                    if let Some(salt) = read_db_salt(full) {
                                        let derived = derive_sqlcipher4_key(&cand.bytes, &salt);
                                        found.insert(rel.clone(), hex::encode(derived));
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    stats.elapsed_ms = t0.elapsed().as_millis();
    if found.is_empty() && stats.mem_error.is_none() {
        stats.mem_error = Some(if stats.timed_out {
            format!(
                "内存扫描超时（{}s，已扫 {} 个区域 / {} MB），建议使用外部工具提取后手动导入密钥",
                budget_secs,
                stats.regions_scanned,
                stats.bytes_scanned / (1024 * 1024)
            )
        } else {
            "未在运行内存中匹配到可解密数据库的密钥，建议使用外部工具提取后在此手动导入。".to_string()
        });
    }
    (found, stats)
}

pub fn scan_process_memory_for_keys(
    pid: u32,
    db_files: &BTreeMap<String, PathBuf>,
) -> (BTreeMap<String, String>, Option<String>) {
    let (found, stats) = scan_process_memory_with_stats(pid, db_files, 12);
    (found, stats.mem_error)
}

pub fn run_debug_scan_keys_cli(db_dir_override: Option<&str>) -> i32 {
    println!("=== AGY WeChat Bridge Linux Key Scan Debugger ===");
    let uid = fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|s| {
            s.lines()
                .find(|l| l.starts_with("Uid:"))
                .map(|l| l.trim().to_string())
        })
        .unwrap_or_else(|| "Uid: unknown".to_string());
    let ptrace_scope = fs::read_to_string("/proc/sys/kernel/yama/ptrace_scope")
        .map(|s| s.trim().to_string())
        .unwrap_or_else(|_| "N/A".to_string());
    println!("Process {} | yama/ptrace_scope = {}", uid, ptrace_scope);

    let res = detect_db_dir_detailed(db_dir_override.unwrap_or(""));
    let Some(ref db_dir) = res.path else {
        println!("✘ WeChat DB root NOT found. Checked:");
        for c in &res.checked {
            println!("  - {}", c);
        }
        return 2;
    };
    println!("✔ DB Root: {} (source: {})", db_dir.display(), res.source);

    let accounts = find_account_dirs(db_dir);
    let Some(acc) = accounts.last() else {
        println!("✘ No account db_storage dir under {}", db_dir.display());
        return 3;
    };
    println!("✔ Account Dir: {}", acc.display());

    let db_files = collect_db_files(acc);
    println!("Found {} .db files. Sample salts:", db_files.len());
    for (rel, full) in db_files.iter().take(4) {
        let sz = fs::metadata(full).map(|m| m.len()).unwrap_or(0);
        let salt_s = read_db_salt(full)
            .map(|s| hex::encode(s))
            .unwrap_or_else(|| "<plain/unreadable>".to_string());
        println!("  - {} ({} bytes, salt={})", rel, sz, salt_s);
    }

    let all_pids = find_linux_wechat_pids();
    let (db_holders, children) = split_wechat_pids_by_db_handle(all_pids);
    println!(
        "WeChat PIDs: {} total | DB-holders: {:?} | other children: {:?}",
        db_holders.len() + children.len(),
        db_holders,
        children
    );
    let target_pids = if !db_holders.is_empty() {
        db_holders
    } else {
        children
    };
    if target_pids.is_empty() {
        println!("✘ No running WeChat process detected.");
        return 4;
    }

    let mut total_found = 0usize;
    for pid in target_pids {
        let comm = fs::read_to_string(format!("/proc/{}/comm", pid))
            .unwrap_or_default()
            .trim()
            .to_string();
        println!("Scanning PID {} (comm={})...", pid, comm);
        let (found, st) = scan_process_memory_with_stats(pid, &db_files, 30);
        println!(
            "  Stats: regions={}/{}, read={:.1} MB, time={}ms, timeout={}",
            st.regions_scanned,
            st.regions_total,
            st.bytes_scanned as f64 / (1024.0 * 1024.0),
            st.elapsed_ms,
            st.timed_out
        );
        println!(
            "  Candidates: codec_structs={}, ptr_keys={}, pragma={}, salt_hex={}, binary={}, wcdb={}, pbkdf2_checks={}",
            st.codec_structs,
            st.ptr_keys_tested,
            st.pragma_cands,
            st.salt_hex_cands,
            st.binary_cands,
            st.wcdb_cands,
            st.passphrase_checks
        );
        if let Some(ref err) = st.mem_error {
            println!("  Note/Err: {}", err);
        }
        for (rel, hex_k) in &found {
            let preview = if hex_k.len() >= 12 {
                format!("{}...{} (len={})", &hex_k[..6], &hex_k[hex_k.len() - 6..], hex_k.len())
            } else {
                format!("len={}", hex_k.len())
            };
            println!("  ✔ MATCHED {}: {}", rel, preview);
        }
        total_found += found.len();
    }

    if total_found == 0 && ptrace_scope != "0" && !uid.contains("\t0\t") {
        println!(
            "Tip: ptrace_scope is {}, try running as root: sudo $0 --debug-scan-keys --db-dir \"{}\"",
            ptrace_scope,
            db_dir.display()
        );
    }
    if total_found > 0 { 0 } else { 1 }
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
    let pids = select_target_wechat_pids();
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

pub struct KeyExtractOutcome {
    pub ok: bool,
    pub needs_restart: bool,
    pub message: String,
}

fn try_import_wxextract_cache(
    key_store: &WeChatKeyStore,
    db_files: &BTreeMap<String, PathBuf>,
) -> Option<(bool, String)> {
    let mut dirs_to_check: Vec<PathBuf> = Vec::new();
    if let Ok(xdg) = env::var("XDG_DATA_HOME") {
        if !xdg.trim().is_empty() {
            dirs_to_check.push(PathBuf::from(xdg).join("wxextract"));
        }
    }
    if let Some(home) = dirs::home_dir() {
        dirs_to_check.push(home.join(".local").join("share").join("wxextract"));
    }
    for dir in dirs_to_check {
        for fname in ["passphrase.json", "all_keys.json"] {
            let p = dir.join(fname);
            if p.is_file() {
                if let Ok(raw) = fs::read_to_string(&p) {
                    let (ok, msg) = key_store.import_keys(&raw, Some(db_files));
                    if ok {
                        return Some((
                            true,
                            format!("已从本地缓存 {} 自动导入 ({})", p.display(), msg),
                        ));
                    }
                }
            }
        }
    }
    None
}

fn key_store_covers_db(
    key_store: &WeChatKeyStore,
    db_files: &BTreeMap<String, PathBuf>,
) -> usize {
    let mut ok_cnt = 0usize;
    for (rel, full) in db_files {
        if let Some((mat, is_pp)) = key_store.get_key_for_db(rel) {
            if let Some(derived) = try_derive_verified_key_for_db(full, &mat, is_pp) {
                if is_pp {
                    let mut one = BTreeMap::new();
                    one.insert(rel.clone(), hex::encode(derived));
                    key_store.set_db_keys(one, "", "");
                }
                ok_cnt += 1;
            }
        }
    }
    ok_cnt
}

pub fn run_debug_find_hook_cli() -> i32 {
    println!("=== AGY WeChat Bridge Linux ELF Hook Finder ===");
    let Some(bin) = crate::bridge::linux_ptrace::locate_wechat_binary() else {
        println!("✘ 未找到微信 Linux 主程序 (如 /opt/wechat/wechat)");
        return 2;
    };
    println!("✔ 微信主程序: {}", bin.display());
    match crate::bridge::linux_ptrace::find_wcdb_cipher_hook_offset(&bin) {
        Ok(off) => {
            println!("✔ 定位 WCDB Cipher Hook 偏移: 0x{:x}", off);
            0
        }
        Err(e) => {
            println!("✘ 定位失败: {}", e);
            1
        }
    }
}

pub fn ensure_keys_for_db(
    key_store: &WeChatKeyStore,
    db_files: &BTreeMap<String, PathBuf>,
) -> (bool, String) {
    if let Some((true, msg)) = try_import_wxextract_cache(key_store, db_files) {
        return (true, msg);
    }
    let pids = select_target_wechat_pids();
    if pids.is_empty() {
        return (false, "未检测到正在运行的 Linux 微信进程，请先登录微信或前往「系统诊断」自动提取密钥".to_string());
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
            "微信 4.1+ 内存未保留明文密钥，请前往「系统诊断」点击「自动提取」通过内置 ptrace 断点捕获".to_string()
        }),
    )
}

pub fn extract_keys_smart(
    key_store: &WeChatKeyStore,
    db_files: &BTreeMap<String, PathBuf>,
    db_dir: &Path,
    allow_restart_wechat: bool,
) -> KeyExtractOutcome {
    let existing = key_store_covers_db(key_store, db_files);
    if existing > 0 {
        return KeyExtractOutcome {
            ok: true,
            needs_restart: false,
            message: format!("当前已缓存并校验通过 {} 个数据库密钥，无需重复提取", existing),
        };
    }

    if let Some((_, msg)) = try_import_wxextract_cache(key_store, db_files) {
        return KeyExtractOutcome {
            ok: true,
            needs_restart: false,
            message: msg,
        };
    }

    let Some(wechat_bin) = crate::bridge::linux_ptrace::locate_wechat_binary() else {
        let (ok, msg) = extract_keys_via_pkexec(key_store, db_files, db_dir);
        return KeyExtractOutcome {
            ok,
            needs_restart: false,
            message: msg,
        };
    };

    if !allow_restart_wechat {
        return KeyExtractOutcome {
            ok: false,
            needs_restart: true,
            message: format!(
                "未在本地缓存中找到可用密钥。微信 4.1+ 需使用内置 ptrace 断点短暂重启 {}，并在弹窗后点击绿色「进入微信」完成捕获（无需 root/sudo 密码）。",
                wechat_bin.display()
            ),
        };
    }

    match crate::bridge::linux_ptrace::capture_passphrase_via_ptrace(&wechat_bin, db_files, 90) {
        Ok((passphrase, derived_map)) => {
            let count = derived_map.len();
            key_store.set_db_keys(derived_map, "", &passphrase);
            KeyExtractOutcome {
                ok: true,
                needs_restart: false,
                message: format!(
                    "内置 ptrace 断点成功捕获主密钥并派生 {} 个数据库密钥！",
                    count
                ),
            }
        }
        Err(e) => KeyExtractOutcome {
            ok: false,
            needs_restart: false,
            message: format!("内置 ptrace 提取失败: {}", e),
        },
    }
}

fn extract_keys_via_pkexec(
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

pub fn detect_wechat_proxy_env() -> Vec<(u32, Vec<String>)> {
    let mut leaks = Vec::new();
    for pid in find_linux_wechat_pids() {
        if let Ok(raw) = fs::read(format!("/proc/{}/environ", pid)) {
            let vars = crate::bridge::linux_ptrace::parse_proxy_env_blob(&raw);
            if !vars.is_empty() {
                leaks.push((pid, vars));
            }
        }
    }
    leaks
}

pub fn restart_wechat_clean_no_proxy() -> (bool, String) {
    let Some(bin) = crate::bridge::linux_ptrace::locate_wechat_binary() else {
        return (
            false,
            "未找到 Linux 微信主程序（如 /opt/wechat/wechat），请确认微信已安装".to_string(),
        );
    };
    crate::bridge::linux_ptrace::stop_existing_wechat_gracefully();

    use std::os::unix::process::CommandExt;
    let mut cmd = Command::new(&bin);
    for key in crate::bridge::linux_ptrace::PROXY_ENV_KEYS {
        cmd.env_remove(key);
    }
    cmd.env("no_proxy", "*")
        .env("NO_PROXY", "*")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    unsafe {
        cmd.pre_exec(|| {
            let _ = libc::setsid();
            Ok(())
        });
    }
    match cmd.spawn() {
        Ok(child) => (
            true,
            format!(
                "已无代理纯净重启微信 (PID: {}, {})，请在弹出的微信窗口点击「登录 / 进入微信」确认",
                child.id(),
                bin.display()
            ),
        ),
        Err(e) => (false, format!("启动微信失败 ({}): {}", bin.display(), e)),
    }
}

pub fn summarize_wechat_runtime_state() -> String {
    let pids = find_linux_wechat_pids();
    let win_desc = match find_x11_wechat_window() {
        Some((_wid, title, w, h)) => format!("[{}] {}x{}", title, w, h),
        None => "none".to_string(),
    };
    let leaks = detect_wechat_proxy_env();
    let leak_desc = if leaks.is_empty() {
        "none".to_string()
    } else {
        leaks
            .iter()
            .map(|(p, vs)| format!("PID {}:{}", p, vs.join(",")))
            .collect::<Vec<_>>()
            .join("; ")
    };
    format!(
        "pids={}, win={}, proxy_env={}",
        pids.len(),
        win_desc,
        leak_desc
    )
}

pub fn keep_system_awake() {
    let mut guard = INHIBIT_CHILD.lock().unwrap();
    if let Some(ref mut ch) = *guard {
        if ch.try_wait().ok().flatten().is_none() {
            return;
        }
    }
    if which_exists("systemd-inhibit") {
        for what in ["sleep:idle", "idle"] {
            if let Ok(mut child) = Command::new("systemd-inhibit")
                .args([
                    &format!("--what={}", what),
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
                thread::sleep(Duration::from_millis(80));
                if child.try_wait().ok().flatten().is_none() {
                    *guard = Some(child);
                    return;
                }
            }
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

fn search_x11_wechat_candidate(
    queries: &[Vec<&str>],
    my_pid: &str,
    wx_pids: &HashSet<String>,
) -> Option<(String, String, i32, i32)> {
    let w_re = Regex::new(r"WIDTH=(\d+)").ok();
    let h_re = Regex::new(r"HEIGHT=(\d+)").ok();
    let mut seen_wids = HashSet::new();
    let mut best: Option<(i32, i64, String, String, i32, i32)> = None;

    for query in queries {
        let (rc, out, _) = run_cmd_capture(query);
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
                || t_lower.contains("wechatappex")
            {
                continue;
            }
            let (_, geo, _) = run_cmd_capture(&["xdotool", "getwindowgeometry", "--shell", wid]);
            let w = w_re
                .as_ref()
                .and_then(|r| r.captures(&geo))
                .and_then(|c| c[1].parse::<i32>().ok())
                .unwrap_or(0);
            let h = h_re
                .as_ref()
                .and_then(|r| r.captures(&geo))
                .and_then(|c| c[1].parse::<i32>().ok())
                .unwrap_or(0);
            // Ignore tiny 10x10 / helper windows
            if w < 200 || h < 200 {
                continue;
            }
            let mut score = 0i32;
            if wx_pids.contains(win_pid.trim()) {
                score += 1000;
            }
            if title == "微信" || title == "WeChat" || title == "Weixin" {
                score += 500;
            }
            let area = (w as i64) * (h as i64);
            let replace = match &best {
                None => true,
                Some((b_score, b_area, _, _, _, _)) => {
                    score > *b_score || (score == *b_score && area > *b_area)
                }
            };
            if replace {
                best = Some((score, area, wid.to_string(), title, w, h));
            }
        }
    }
    best.map(|(_, _, wid, title, w, h)| (wid, title, w, h))
}

pub fn find_x11_wechat_window_ex(allow_unmapped: bool) -> Option<(String, String, i32, i32, bool)> {
    if !which_exists("xdotool") {
        return None;
    }
    let my_pid = std::process::id().to_string();
    let wx_pids: HashSet<String> = find_linux_wechat_pids()
        .into_iter()
        .map(|p| p.to_string())
        .collect();

    let visible_queries = [
        vec!["xdotool", "search", "--onlyvisible", "--class", "wechat"],
        vec!["xdotool", "search", "--onlyvisible", "--class", "weixin"],
        vec!["xdotool", "search", "--onlyvisible", "--name", "^微信$"],
        vec!["xdotool", "search", "--onlyvisible", "--name", "微信"],
        vec!["xdotool", "search", "--onlyvisible", "--name", "WeChat"],
        vec!["xdotool", "search", "--onlyvisible", "--name", "Weixin"],
    ];
    if let Some((wid, title, w, h)) = search_x11_wechat_candidate(&visible_queries, &my_pid, &wx_pids) {
        return Some((wid, title, w, h, true));
    }

    if !allow_unmapped {
        return None;
    }

    let hidden_queries = [
        vec!["xdotool", "search", "--class", "wechat"],
        vec!["xdotool", "search", "--class", "weixin"],
        vec!["xdotool", "search", "--name", "^微信$"],
        vec!["xdotool", "search", "--name", "微信"],
        vec!["xdotool", "search", "--name", "WeChat"],
        vec!["xdotool", "search", "--name", "Weixin"],
    ];
    search_x11_wechat_candidate(&hidden_queries, &my_pid, &wx_pids)
        .map(|(wid, title, w, h)| (wid, title, w, h, false))
}

pub fn find_x11_wechat_window() -> Option<(String, String, i32, i32)> {
    find_x11_wechat_window_ex(false).map(|(wid, title, w, h, _)| (wid, title, w, h))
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
        let Some((wid, _, _, _, is_visible)) = find_x11_wechat_window_ex(true) else {
            return (false, "未找到可用的 Linux 微信窗口，请确认微信已打开并登录".to_string());
        };
        let (_, prev_win, _) = run_cmd_capture(&["xdotool", "getactivewindow"]);
        if !is_visible {
            run_cmd_capture(&["xdotool", "windowmap", &wid]);
            thread::sleep(Duration::from_millis(180));
            run_cmd_capture(&["xdotool", "windowraise", &wid]);
        }
        let (mut rc, _, mut err) = run_cmd_capture(&["xdotool", "windowactivate", "--sync", &wid]);
        if rc != 0 {
            run_cmd_capture(&["xdotool", "windowmap", &wid]);
            thread::sleep(Duration::from_millis(150));
            (rc, _, err) = run_cmd_capture(&["xdotool", "windowactivate", "--sync", &wid]);
        }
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
        let s: Vec<String> = pids.iter().map(|p| p.to_string()).collect();
        lines.push(format!("✔ Linux 微信进程: 运行中 (PID: {})", s.join(", ")));
        let leaks = detect_wechat_proxy_env();
        if leaks.is_empty() {
            lines.push("✔ 微信进程网络隔离: 未携带代理环境变量（直连纯净）".to_string());
        } else {
            for (pid, vars) in leaks {
                lines.push(format!(
                    "⚠ 微信进程代理泄漏: PID {} 携带 {}（与国内直连混用易触发半夜风控掉登录，建议点击「纯净重启微信」）",
                    pid,
                    vars.join(", ")
                ));
            }
        }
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

pub fn extract_v2_image_aes_key() -> Option<String> {
    crate::bridge::linux_ptrace::extract_v2_image_aes_key_from_wechat_pid()
}
