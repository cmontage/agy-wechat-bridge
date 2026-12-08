use once_cell::sync::Lazy;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::RwLock;

pub const APP_DIR_NAME: &str = "agy-wechat-bridge";
pub const BUILTIN_PERSONAS_JSON: &str = include_str!("../../templates/personas.json");

const LINUX_READONLY_PREFIXES: &[&str] = &[
    "/usr/", "/opt/", "/lib/", "/lib64/", "/bin/", "/snap/", "/app/",
];

static DATA_DIR_OVERRIDE: Lazy<RwLock<Option<PathBuf>>> = Lazy::new(|| RwLock::new(None));

#[cfg(test)]
pub static TEST_DATA_DIR_LOCK: Lazy<std::sync::Mutex<()>> = Lazy::new(|| std::sync::Mutex::new(()));

pub fn set_data_dir_override(path: Option<&str>) {
    let mut guard = DATA_DIR_OVERRIDE.write().expect("DATA_DIR_OVERRIDE lock");
    *guard = path
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .map(expand_user_path);
}

pub fn expand_user_path(raw: &str) -> PathBuf {
    let trimmed = raw.trim();
    if trimmed == "~" || trimmed.starts_with("~/") || trimmed.starts_with("~\\") {
        if let Some(home) = dirs::home_dir() {
            let rest = trimmed[1..].trim_start_matches(['/', '\\']);
            return if rest.is_empty() { home } else { home.join(rest) };
        }
    }
    PathBuf::from(trimmed)
}

/// Detect whether we are running directly from a source/cargo checkout (`cargo run` / `cargo test`).
/// In `target/debug` or `target/release` inside the repo tree, `src-tauri/Cargo.toml` sits 2–3 levels up.
pub fn find_source_repo_root() -> Option<PathBuf> {
    if let Ok(exe) = env::current_exe() {
        let mut cur = exe.parent();
        for _ in 0..5 {
            if let Some(dir) = cur {
                if dir.join("src-tauri").join("Cargo.toml").is_file()
                    && dir.join("package.json").is_file()
                {
                    return Some(dir.to_path_buf());
                }
                cur = dir.parent();
            } else {
                break;
            }
        }
    }
    if let Ok(cwd) = env::current_dir() {
        let mut cur = Some(cwd.as_path());
        for _ in 0..3 {
            if let Some(dir) = cur {
                if dir.join("src-tauri").join("Cargo.toml").is_file()
                    && dir.join("package.json").is_file()
                {
                    return Some(dir.to_path_buf());
                }
                cur = dir.parent();
            }
        }
    }
    None
}

pub fn get_app_dir() -> PathBuf {
    env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .or_else(|| env::current_dir().ok())
        .unwrap_or_else(|| PathBuf::from("."))
}

pub fn is_dir_writable(dir: &Path) -> bool {
    if !dir.is_dir() {
        return false;
    }
    let probe = dir.join(format!(".agy_write_probe_{}", std::process::id()));
    match fs::write(&probe, b"") {
        Ok(_) => {
            let _ = fs::remove_file(&probe);
            true
        }
        Err(_) => false,
    }
}

pub fn is_portable_dir(path: &Path, target_os: &str) -> bool {
    if target_os == "linux" {
        let norm = path.to_string_lossy().replace('\\', "/");
        let with_slash = if norm.ends_with('/') {
            norm
        } else {
            format!("{}/", norm)
        };
        if LINUX_READONLY_PREFIXES
            .iter()
            .any(|prefix| with_slash.starts_with(prefix))
        {
            return false;
        }
    }
    is_dir_writable(path)
}

pub fn get_user_data_dir(target_os: &str) -> PathBuf {
    if target_os == "windows" {
        if let Ok(appdata) = env::var("APPDATA") {
            if !appdata.trim().is_empty() {
                return PathBuf::from(appdata).join(APP_DIR_NAME);
            }
        }
        return dirs::data_dir()
            .unwrap_or_else(|| PathBuf::from("."))
            .join(APP_DIR_NAME);
    }
    if let Ok(xdg) = env::var("XDG_DATA_HOME") {
        if !xdg.trim().is_empty() {
            return PathBuf::from(xdg).join(APP_DIR_NAME);
        }
    }
    dirs::home_dir()
        .map(|h| h.join(".local").join("share").join(APP_DIR_NAME))
        .unwrap_or_else(|| PathBuf::from(".").join(APP_DIR_NAME))
}

pub fn get_data_dir() -> PathBuf {
    if let Some(ref ov) = *DATA_DIR_OVERRIDE.read().expect("DATA_DIR_OVERRIDE lock") {
        let _ = fs::create_dir_all(ov);
        return ov.clone();
    }
    if let Ok(env_dir) = env::var("AGY_BRIDGE_DATA_DIR") {
        if !env_dir.trim().is_empty() {
            let p = expand_user_path(&env_dir);
            let _ = fs::create_dir_all(&p);
            return p;
        }
    }

    let target = if let Some(repo) = find_source_repo_root() {
        // When running compiled release artifact under <repo>/release/..., still treat as portable exe dir
        let app_dir = get_app_dir();
        if app_dir.starts_with(repo.join("release")) {
            app_dir
        } else {
            repo.join("runtime")
        }
    } else {
        let app_dir = get_app_dir();
        if is_portable_dir(&app_dir, env::consts::OS) {
            app_dir
        } else {
            get_user_data_dir(env::consts::OS)
        }
    };

    let _ = fs::create_dir_all(&target);
    target
}

pub fn get_config_dir() -> PathBuf {
    let p = get_data_dir().join("config");
    let _ = fs::create_dir_all(&p);
    p
}

pub fn get_config_path() -> PathBuf {
    get_config_dir().join("config.json")
}

pub fn get_personas_path() -> PathBuf {
    get_config_dir().join("personas.json")
}

pub fn get_sessions_path() -> PathBuf {
    get_config_dir().join("sessions.json")
}

pub fn get_gemini_path() -> PathBuf {
    get_data_dir().join("GEMINI.md")
}

pub fn get_storage_dir() -> PathBuf {
    let p = get_data_dir().join("data");
    let _ = fs::create_dir_all(&p);
    p
}

pub fn get_cognitive_db_path() -> PathBuf {
    get_storage_dir().join("cognitive.db")
}

pub fn get_tags_path() -> PathBuf {
    get_storage_dir().join("tags.json")
}

pub fn get_tags_img_dir() -> PathBuf {
    let p = get_storage_dir().join("tags_images");
    let _ = fs::create_dir_all(&p);
    p
}

pub fn get_diary_dir() -> PathBuf {
    let p = get_storage_dir().join("diary");
    let _ = fs::create_dir_all(&p);
    p
}

pub fn get_memes_dir() -> PathBuf {
    let p = get_data_dir().join("memes");
    let _ = fs::create_dir_all(&p);
    p
}

pub fn get_log_path() -> PathBuf {
    get_data_dir().join("bridge.log")
}

pub fn get_keys_path() -> PathBuf {
    get_storage_dir().join("wechat_keys.json")
}

pub fn get_lockfile_path() -> PathBuf {
    get_data_dir().join(".bridge_instance.lock")
}

pub fn ensure_default_assets() {
    let personas = get_personas_path();
    if !personas.exists() {
        let _ = fs::write(&personas, BUILTIN_PERSONAS_JSON);
    }
    let _ = get_storage_dir();
    let _ = get_memes_dir();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_linux_readonly_prefix_detection() {
        assert!(!is_portable_dir(Path::new("/opt/agy-wechat-bridge"), "linux"));
        assert!(!is_portable_dir(Path::new("/usr/bin"), "linux"));
    }

    #[test]
    fn test_data_dir_override_and_assets() {
        let _guard = TEST_DATA_DIR_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        let tmp = tempfile::tempdir().unwrap();
        let path_str = tmp.path().to_string_lossy().to_string();
        set_data_dir_override(Some(&path_str));
        ensure_default_assets();
        assert!(get_personas_path().exists());
        let txt = fs::read_to_string(get_personas_path()).unwrap();
        assert!(txt.contains("tieba_bro"));
        assert!(get_diary_dir().ends_with(Path::new("data").join("diary")));
        set_data_dir_override(None);
    }
}
