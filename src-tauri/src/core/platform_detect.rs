use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::env;
use std::fs;
use std::path::Path;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PlatformInfo {
    pub os_name: String,
    pub arch: String,
    pub distro_id: String,
    pub distro_pretty: String,
    pub display_server: String,
    pub tools: HashMap<String, bool>,
    pub has_tray_caveat: bool,
}

pub fn parse_os_release(content: &str) -> (String, String) {
    let mut id = String::new();
    let mut pretty = String::new();
    for raw in content.lines() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some((k, v)) = line.split_once('=') {
            let key = k.trim();
            let val = v.trim().trim_matches('"').trim_matches('\'').to_string();
            if key == "ID" {
                id = val.to_lowercase();
            } else if key == "PRETTY_NAME" {
                pretty = val;
            }
        }
    }
    (id, pretty)
}

pub fn detect_display_server_with_env(
    os_name: &str,
    xdg_session_type: Option<&str>,
    wayland_display: Option<&str>,
    display: Option<&str>,
) -> String {
    if os_name == "windows" {
        return "win32".to_string();
    }
    if os_name != "linux" {
        return "headless".to_string();
    }
    if let Some(st) = xdg_session_type {
        let lower = st.trim().to_lowercase();
        if lower == "wayland" || lower == "x11" {
            return lower;
        }
    }
    if wayland_display.map(|s| !s.trim().is_empty()).unwrap_or(false) {
        return "wayland".to_string();
    }
    if display.map(|s| !s.trim().is_empty()).unwrap_or(false) {
        return "x11".to_string();
    }
    "headless".to_string()
}

pub fn which_exists(bin_name: &str) -> bool {
    let path_var = match env::var_os("PATH") {
        Some(v) => v,
        None => return false,
    };
    let exts: &[&str] = if cfg!(windows) {
        &["", ".exe", ".cmd", ".bat"]
    } else {
        &[""]
    };
    for dir in env::split_paths(&path_var) {
        for ext in exts {
            let candidate = dir.join(format!("{}{}", bin_name, ext));
            if candidate.is_file() {
                return true;
            }
        }
    }
    false
}

pub fn detect_platform() -> PlatformInfo {
    let os_name = env::consts::OS.to_string();
    let arch = env::consts::ARCH.to_string();

    let (distro_id, distro_pretty) = if os_name == "linux" {
        let raw = fs::read_to_string(Path::new("/etc/os-release")).unwrap_or_default();
        let (id, pretty) = parse_os_release(&raw);
        (
            id,
            if pretty.is_empty() {
                "Linux".to_string()
            } else {
                pretty
            },
        )
    } else if os_name == "windows" {
        ("windows".to_string(), "Windows".to_string())
    } else {
        (os_name.clone(), os_name.clone())
    };

    let display_server = detect_display_server_with_env(
        &os_name,
        env::var("XDG_SESSION_TYPE").ok().as_deref(),
        env::var("WAYLAND_DISPLAY").ok().as_deref(),
        env::var("DISPLAY").ok().as_deref(),
    );

    let tool_names = [
        "xdotool",
        "xclip",
        "xsel",
        "wl-copy",
        "wl-paste",
        "ydotool",
        "wtype",
        "wmctrl",
        "pkexec",
        "systemd-inhibit",
        "agy",
    ];
    let mut tools = HashMap::new();
    for t in tool_names {
        tools.insert(t.to_string(), which_exists(t));
    }

    let desktop = env::var("XDG_CURRENT_DESKTOP")
        .unwrap_or_default()
        .to_lowercase();
    let has_tray_caveat =
        os_name == "linux" && (desktop.contains("gnome") || display_server == "wayland");

    PlatformInfo {
        os_name,
        arch,
        distro_id,
        distro_pretty,
        display_server,
        tools,
        has_tray_caveat,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_os_release_and_display_server() {
        let (id, pretty) = parse_os_release("ID=\"arch\"\nPRETTY_NAME=\"Arch Linux\"\n");
        assert_eq!(id, "arch");
        assert_eq!(pretty, "Arch Linux");
        assert_eq!(
            detect_display_server_with_env("linux", Some("wayland"), Some("wayland-0"), None),
            "wayland"
        );
        assert_eq!(
            detect_display_server_with_env("linux", None, None, Some(":0")),
            "x11"
        );
        assert_eq!(
            detect_display_server_with_env("linux", None, None, None),
            "headless"
        );
        assert_eq!(
            detect_display_server_with_env("windows", None, None, None),
            "win32"
        );
    }
}
