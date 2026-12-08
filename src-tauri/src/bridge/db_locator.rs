use crate::bridge::sqlcipher::find_account_dirs;
use crate::core::runtime_paths;
use std::collections::HashSet;
use std::path::{Component, Path, PathBuf};
use walkdir::{DirEntry, WalkDir};

#[derive(Debug, Clone)]
pub struct DbDirResolution {
    pub path: Option<PathBuf>,
    pub source: String,
    pub checked: Vec<String>,
}

impl DbDirResolution {
    pub fn empty() -> Self {
        Self {
            path: None,
            source: String::new(),
            checked: Vec::new(),
        }
    }

    pub fn push_checked(&mut self, p: &Path) {
        let s = p.to_string_lossy().to_string();
        if !s.is_empty() && !self.checked.contains(&s) {
            self.checked.push(s);
        }
    }
}

pub fn check_candidate_dir(dir: &Path, checked: &mut Vec<String>) -> Option<PathBuf> {
    let s = dir.to_string_lossy().to_string();
    if !s.is_empty() && !checked.contains(&s) {
        checked.push(s);
    }
    if dir.is_dir() && !find_account_dirs(dir).is_empty() {
        return Some(dir.to_path_buf());
    }
    None
}

pub fn resolve_override_dir(
    configured_dir: &str,
    env_dir: Option<&str>,
    checked: &mut Vec<String>,
) -> Option<(PathBuf, String)> {
    let mut attempts: Vec<(&str, &str)> = Vec::new();
    let cfg_t = configured_dir.trim();
    if !cfg_t.is_empty() {
        attempts.push((cfg_t, "手动配置路径 (general.wechat_db_dir)"));
    }
    if let Some(ev) = env_dir {
        let ev_t = ev.trim();
        if !ev_t.is_empty() {
            attempts.push((ev_t, "环境变量 (WECHAT_DB_DIR)"));
        }
    }

    for (raw, label) in attempts {
        let expanded = runtime_paths::expand_user_path(raw);
        for cand in [expanded.clone(), expanded.join("xwechat_files")] {
            if let Some(hit) = check_candidate_dir(&cand, checked) {
                return Some((hit, label.to_string()));
            }
        }
    }
    None
}

/// Parse `~/.config/user-dirs.dirs` to resolve localized XDG Documents directory (e.g. `~/文档`).
pub fn parse_xdg_documents_dir(user_dirs_content: &str, home: &Path) -> Option<PathBuf> {
    for raw_line in user_dirs_content.lines() {
        let line = raw_line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let Some((k, v)) = line.split_once('=') else {
            continue;
        };
        if k.trim() != "XDG_DOCUMENTS_DIR" {
            continue;
        }
        let unquoted = v.trim().trim_matches('"').trim_matches('\'').trim();
        if unquoted.is_empty() {
            return None;
        }
        if unquoted == "$HOME" || unquoted == "${HOME}" {
            return Some(home.to_path_buf());
        }
        if let Some(rest) = unquoted
            .strip_prefix("$HOME/")
            .or_else(|| unquoted.strip_prefix("${HOME}/"))
        {
            return Some(home.join(rest));
        }
        if let Some(rest) = unquoted.strip_prefix("~/") {
            return Some(home.join(rest));
        }
        return Some(PathBuf::from(unquoted));
    }
    None
}

/// Extract WeChat root (`xwechat_files`) or account directory from a live `/proc/<pid>/fd/<n>` symlink target.
pub fn extract_db_root_from_fd_path(fd_path: &Path) -> Option<PathBuf> {
    let fname = fd_path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_lowercase();
    if !(fname.ends_with(".db") || fname.ends_with(".db-wal") || fname.ends_with(".db-shm")) {
        return None;
    }

    let comps: Vec<Component<'_>> = fd_path.components().collect();
    let db_storage_idx = comps.iter().position(|c| match c {
        Component::Normal(os) => os
            .to_str()
            .map(|s| s.eq_ignore_ascii_case("db_storage"))
            .unwrap_or(false),
        _ => false,
    })?;

    // Standard layout: <root>/xwechat_files/<wxid>/db_storage/<sub...>.db
    // Prefer returning <root>/xwechat_files (2 levels above db_storage) when it contains valid account dirs,
    // or <root>/xwechat_files/<wxid> (1 level above db_storage) which is also handled by find_account_dirs.
    let account_idx = db_storage_idx.checked_sub(1)?;
    if account_idx >= 1 {
        let mut root_buf = PathBuf::new();
        for c in &comps[..account_idx] {
            root_buf.push(c.as_os_str());
        }
        if !root_buf.as_os_str().is_empty() {
            return Some(root_buf);
        }
    }

    let mut acc_buf = PathBuf::new();
    for c in &comps[..db_storage_idx] {
        acc_buf.push(c.as_os_str());
    }
    if acc_buf.as_os_str().is_empty() {
        None
    } else {
        Some(acc_buf)
    }
}

pub fn collect_linux_candidate_dirs(
    home: &Path,
    xdg_data_home: Option<&str>,
    xdg_config_home: Option<&str>,
    user_dirs_content: Option<&str>,
) -> Vec<(PathBuf, &'static str)> {
    let mut list: Vec<(PathBuf, &'static str)> = Vec::new();
    let mut seen: HashSet<PathBuf> = HashSet::new();

    let mut push = |p: PathBuf, label: &'static str| {
        if seen.insert(p.clone()) {
            list.push((p, label));
        }
    };

    // 1. XDG localized Documents dir (e.g. Debian 13 XFCE Chinese ~/文档/xwechat_files)
    if let Some(content) = user_dirs_content {
        if let Some(doc_dir) = parse_xdg_documents_dir(content, home) {
            push(doc_dir.join("xwechat_files"), "XDG 文档目录 (user-dirs.dirs)");
            push(
                doc_dir.join("WeChat_Data").join("xwechat_files"),
                "XDG 文档 WeChat_Data 目录",
            );
        }
    }

    // 2. Common localized & default Desktop/User paths (Debian / Ubuntu / Fedora / openSUSE)
    push(home.join("文档").join("xwechat_files"), "中文默认文档目录 (~/文档)");
    push(home.join("Documents").join("xwechat_files"), "默认文档目录 (~/Documents)");
    push(home.join("xwechat_files"), "用户主目录 (~/xwechat_files)");

    // 3. XDG_DATA_HOME & ~/.local/share (native / custom data dir)
    if let Some(xdg_data) = xdg_data_home.map(str::trim).filter(|s| !s.is_empty()) {
        let base = PathBuf::from(xdg_data);
        push(base.join("xwechat_files"), "XDG_DATA_HOME 目录");
        push(base.join("WeChat_Data").join("xwechat_files"), "XDG_DATA_HOME WeChat_Data 目录");
    }
    let local_share = home.join(".local").join("share");
    push(local_share.join("xwechat_files"), "XDG 本地数据目录 (~/.local/share)");
    push(
        home.join(".xwechat").join("xwechat_files"),
        "隐藏配置目录 (~/.xwechat)",
    );

    // 4. Arch Linux AUR (wechat-universal-bwrap / wechat-bin / wechat) WeChat_Data layouts
    for base in [
        local_share.join("WeChat_Data"),
        local_share.join("WeChat_Data").join("Documents"),
        local_share.join("WeChat_Data").join("文档"),
        home.join("Documents").join("WeChat_Data"),
        home.join("文档").join("WeChat_Data"),
    ] {
        push(base.join("xwechat_files"), "Arch AUR (WeChat_Data) 目录");
    }

    // 5. XDG_CONFIG_HOME & ~/.config
    if let Some(xdg_cfg) = xdg_config_home.map(str::trim).filter(|s| !s.is_empty()) {
        push(PathBuf::from(xdg_cfg).join("xwechat_files"), "XDG_CONFIG_HOME 目录");
    }
    push(home.join(".config").join("xwechat_files"), "配置目录 (~/.config)");

    // 6. Flatpak (com.tencent.WeChat / com.tencent.WeChat.universal)
    for app_id in ["com.tencent.WeChat", "com.tencent.WeChat.universal"] {
        let app_base = home.join(".var").join("app").join(app_id);
        for sub in ["data", "Documents", "文档", "config", ""] {
            let dir = if sub.is_empty() {
                app_base.join("xwechat_files")
            } else {
                app_base.join(sub).join("xwechat_files")
            };
            push(dir, "Flatpak 沙箱目录");
        }
    }

    // 7. Snap (wechat-universal / wechat)
    for snap_name in ["wechat-universal", "wechat"] {
        let snap_base = home.join("snap").join(snap_name);
        push(snap_base.join("common").join("xwechat_files"), "Snap 沙箱目录");
        push(
            snap_base.join("current").join("Documents").join("xwechat_files"),
            "Snap 文档目录",
        );
        push(
            snap_base.join("current").join("文档").join("xwechat_files"),
            "Snap 中文文档目录",
        );
    }

    list
}

fn should_descend(entry: &DirEntry) -> bool {
    if !entry.file_type().is_dir() {
        return false;
    }
    if entry.depth() == 0 {
        return true;
    }
    let name = entry.file_name().to_str().unwrap_or("");
    const SKIP_DIRS: &[&str] = &[
        ".cache",
        ".git",
        ".cargo",
        ".rustup",
        ".npm",
        ".nvm",
        ".Trash",
        "Trash",
        "node_modules",
        "target",
        "venv",
        ".venv",
        "__pycache__",
        ".steam",
        "Steam",
        ".mozilla",
        ".thunderbird",
        ".wine",
    ];
    !SKIP_DIRS.iter().any(|skip| name.eq_ignore_ascii_case(skip))
}

/// Bounded fallback search under `$HOME` (default depth 3) for `xwechat_files`.
pub fn shallow_scan_for_xwechat_files(root: &Path, max_depth: usize) -> Option<PathBuf> {
    if !root.is_dir() {
        return None;
    }
    for entry in WalkDir::new(root)
        .max_depth(max_depth)
        .follow_links(false)
        .into_iter()
        .filter_entry(should_descend)
        .flatten()
    {
        if !entry.file_type().is_dir() {
            continue;
        }
        let name = entry.file_name().to_str().unwrap_or("");
        if name.eq_ignore_ascii_case("xwechat_files") && !find_account_dirs(entry.path()).is_empty() {
            return Some(entry.path().to_path_buf());
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn test_parse_xdg_documents_dir_chinese_and_english() {
        let home = Path::new("/home/jun");
        let zh = "# comment\nXDG_DESKTOP_DIR=\"$HOME/桌面\"\nXDG_DOCUMENTS_DIR=\"$HOME/文档\"\n";
        assert_eq!(
            parse_xdg_documents_dir(zh, home),
            Some(PathBuf::from("/home/jun/文档"))
        );
        let en = "XDG_DOCUMENTS_DIR=\"${HOME}/My Docs\"\n";
        assert_eq!(
            parse_xdg_documents_dir(en, home),
            Some(PathBuf::from("/home/jun/My Docs"))
        );
        let abs = "XDG_DOCUMENTS_DIR=\"/mnt/data/docs\"\n";
        assert_eq!(
            parse_xdg_documents_dir(abs, home),
            Some(PathBuf::from("/mnt/data/docs"))
        );
    }

    #[test]
    fn test_extract_db_root_from_fd_path() {
        let p = Path::new("/home/jun/文档/xwechat_files/wxid_abc123/db_storage/message/message_0.db");
        assert_eq!(
            extract_db_root_from_fd_path(p),
            Some(PathBuf::from("/home/jun/文档/xwechat_files"))
        );
        let wal = Path::new("/data/WeChat_Data/xwechat_files/wxid_xyz/db_storage/session/session.db-wal");
        assert_eq!(
            extract_db_root_from_fd_path(wal),
            Some(PathBuf::from("/data/WeChat_Data/xwechat_files"))
        );
        let non_db = Path::new("/home/jun/文档/xwechat_files/wxid_abc123/temp/foo.log");
        assert_eq!(extract_db_root_from_fd_path(non_db), None);
    }

    #[test]
    fn test_find_account_dirs_three_level_tolerance() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path().join("xwechat_files");
        let acc = root.join("wxid_demo");
        let storage = acc.join("db_storage");
        fs::create_dir_all(&storage).unwrap();

        assert_eq!(find_account_dirs(&root), vec![acc.clone()]);
        assert_eq!(find_account_dirs(&acc), vec![acc.clone()]);
        assert_eq!(find_account_dirs(&storage), vec![acc]);
    }

    #[test]
    fn test_linux_candidates_hit_zh_documents_and_override_and_shallow_scan() {
        let tmp = tempfile::tempdir().unwrap();
        let home = tmp.path();

        // Simulate Debian 13 XFCE Chinese ~/文档/xwechat_files/<wxid>/db_storage
        let zh_xwechat = home.join("文档").join("xwechat_files");
        let storage = zh_xwechat.join("wxid_debian13").join("db_storage");
        fs::create_dir_all(&storage).unwrap();

        let user_dirs = "XDG_DOCUMENTS_DIR=\"$HOME/文档\"\n";
        let cands = collect_linux_candidate_dirs(home, None, None, Some(user_dirs));
        assert!(!cands.is_empty());
        assert_eq!(cands[0].0, zh_xwechat);

        let mut checked = Vec::new();
        let mut hit = None;
        for (cand, src) in &cands {
            if let Some(found) = check_candidate_dir(cand, &mut checked) {
                hit = Some((found, *src));
                break;
            }
        }
        let (found_dir, _) = hit.expect("should hit ~/文档/xwechat_files");
        assert_eq!(found_dir, zh_xwechat);

        // Shallow scan under home finds nested custom dir
        let custom_dir = home.join("AppsData").join("xwechat_files");
        fs::create_dir_all(custom_dir.join("wxid_2").join("db_storage")).unwrap();
        let ov_res = resolve_override_dir(
            &custom_dir.to_string_lossy(),
            None,
            &mut checked,
        );
        assert_eq!(ov_res.map(|x| x.0), Some(custom_dir));

        // Direct pointer to db_storage works via override too
        let mut checked2 = Vec::new();
        let db_storage_ov = resolve_override_dir(
            &storage.to_string_lossy(),
            None,
            &mut checked2,
        );
        assert_eq!(db_storage_ov.map(|x| x.0), Some(storage));
    }

    #[test]
    fn test_shallow_scan_skips_noise_and_finds_custom_path() {
        let tmp = tempfile::tempdir().unwrap();
        let home = tmp.path();
        // Should be skipped inside node_modules
        fs::create_dir_all(
            home.join("node_modules")
                .join("xwechat_files")
                .join("wxid_bad")
                .join("db_storage"),
        )
        .unwrap();
        // Real custom dir within depth 3
        let real = home.join("CustomMount").join("xwechat_files");
        fs::create_dir_all(real.join("wxid_good").join("db_storage")).unwrap();

        assert_eq!(shallow_scan_for_xwechat_files(home, 3), Some(real));
    }
}
