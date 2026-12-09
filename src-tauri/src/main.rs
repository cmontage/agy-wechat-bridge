#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod bridge;
mod commands;
mod core;

use clap::Parser;
use commands::AppState;
use core::agy_driver::AgyDriver;
use core::coordinator::BridgeCoordinator;
use core::platform_detect::detect_platform;
use core::runtime_paths;
use fs2::FileExt;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{Emitter, Manager};

#[derive(Parser, Debug)]
#[command(name = "agy-wechat-bridge", version, about = "Antigravity WeChat Bridge (Windows & Linux)")]
struct CliArgs {
    /// Run bridge service in headless daemon mode without opening GUI
    #[arg(long)]
    headless: bool,

    /// Override writable runtime data directory
    #[arg(long)]
    data_dir: Option<String>,

    /// Run non-interactive environment diagnostic check and exit
    #[arg(long)]
    check: bool,

    /// Internal helper (Linux): extract SQLCipher keys to JSON file
    #[arg(long)]
    extract_linux_keys: Option<String>,

    /// Internal helper (Linux): explicit WeChat DB directory passed under pkexec
    #[arg(long)]
    db_dir: Option<String>,

    /// Debug WeChat SQLCipher memory scan with masked stats and exit
    #[arg(long)]
    debug_scan_keys: bool,

    /// Locate WeChat ELF WCDB cipher hook offset and exit (Linux)
    #[arg(long)]
    debug_find_hook: bool,
}

fn get_wakeup_port_path() -> PathBuf {
    runtime_paths::get_data_dir().join(".bridge_instance.port")
}

fn try_wake_existing_instance() -> bool {
    let Ok(raw) = fs::read_to_string(get_wakeup_port_path()) else {
        return false;
    };
    let Ok(port) = raw.trim().parse::<u16>() else {
        return false;
    };
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(500)) else {
        return false;
    };
    let _ = stream.write_all(b"SHOW\n");
    true
}

fn acquire_single_instance_lock() -> Option<std::fs::File> {
    let lock_path = runtime_paths::get_lockfile_path();
    if let Some(p) = lock_path.parent() {
        let _ = fs::create_dir_all(p);
    }
    let file = OpenOptions::new()
        .create(true)
        .read(true)
        .write(true)
        .open(&lock_path)
        .ok()?;
    if file.try_lock_exclusive().is_err() {
        return None;
    }
    Some(file)
}

fn run_check_cli() -> i32 {
    let pinfo = detect_platform();
    let coord = BridgeCoordinator::new();
    let agy = AgyDriver::new(
        &coord.config_mgr.get_str("agy", "cli_path", "agy"),
        coord.config_mgr.get_i64("agy", "timeout_seconds", 60).max(10) as u64,
    );

    let mut lines = vec![
        "=== Antigravity WeChat Bridge Environment Check ===".to_string(),
        format!(
            "OS: {} ({} {}) | Display: {}",
            pinfo.os_name, pinfo.distro_pretty, pinfo.arch, pinfo.display_server
        ),
        format!("Data Dir: {}", runtime_paths::get_data_dir().display()),
        format!("App Dir:  {}", runtime_paths::get_app_dir().display()),
    ];
    lines.extend(coord.wechat_worker.diagnose_environment());
    let (agy_ok, agy_msg) = agy.test_cli();
    lines.push(format!("{} {}", if agy_ok { "✔" } else { "✘" }, agy_msg));

    let report = format!("{}\n", lines.join("\n"));
    print!("{}", report);
    let report_path = runtime_paths::get_data_dir().join("last_check_report.txt");
    let _ = fs::write(&report_path, &report);

    if coord.wechat_worker.is_connected.load(std::sync::atomic::Ordering::Relaxed) && agy_ok {
        0
    } else {
        1
    }
}

fn run_headless_daemon() -> i32 {
    println!("============================================================");
    println!("   Antigravity WeChat Bridge (Headless Daemon Mode)");
    println!("============================================================");
    let coord = BridgeCoordinator::new();
    let (ok, msg) = coord.start_bridge();
    if !ok {
        eprintln!("[Headless] 启动桥接失败: {}", msg);
        return 1;
    }
    loop {
        std::thread::sleep(std::time::Duration::from_secs(1));
        if !coord.is_running.load(std::sync::atomic::Ordering::Relaxed) {
            break;
        }
    }
    0
}

#[cfg(target_os = "linux")]
fn apply_linux_webkit_workarounds() {
    // WebKitGTK's DMABUF renderer and GPU compositing can freeze the UI on Linux when
    // /dev/dri/renderD128 is inaccessible (PermissionDenied) or under driver/XFCE quirks.
    if std::env::var_os("WEBKIT_DISABLE_DMABUF_RENDERER").is_none() {
        std::env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1");
    }
    if std::env::var_os("WEBKIT_DISABLE_COMPOSITING_MODE").is_none() {
        let render_node = std::path::Path::new("/dev/dri/renderD128");
        if render_node.exists()
            && OpenOptions::new()
                .read(true)
                .write(true)
                .open(render_node)
                .is_err()
        {
            std::env::set_var("WEBKIT_DISABLE_COMPOSITING_MODE", "1");
        }
    }
}

fn main() {
    let args = CliArgs::parse();
    if let Some(ref d) = args.data_dir {
        runtime_paths::set_data_dir_override(Some(d));
    }

    if args.debug_scan_keys {
        #[cfg(target_os = "linux")]
        {
            std::process::exit(bridge::linux_backend::run_debug_scan_keys_cli(
                args.db_dir.as_deref(),
            ));
        }
        #[cfg(not(target_os = "linux"))]
        {
            eprintln!("--debug-scan-keys is currently implemented for Linux.");
            std::process::exit(2);
        }
    }

    if args.debug_find_hook {
        #[cfg(target_os = "linux")]
        {
            std::process::exit(bridge::linux_backend::run_debug_find_hook_cli());
        }
        #[cfg(not(target_os = "linux"))]
        {
            eprintln!("--debug-find-hook is currently implemented for Linux.");
            std::process::exit(2);
        }
    }

    if let Some(ref out_json) = args.extract_linux_keys {
        #[cfg(target_os = "linux")]
        {
            std::process::exit(bridge::linux_backend::run_privileged_key_extract_cli(
                out_json,
                args.db_dir.as_deref(),
            ));
        }
        #[cfg(not(target_os = "linux"))]
        {
            let _ = out_json;
            eprintln!("Linux key extraction is only supported on Linux.");
            std::process::exit(2);
        }
    }

    runtime_paths::ensure_default_assets();
    let data_dir = runtime_paths::get_data_dir();
    let _ = std::env::set_current_dir(&data_dir);

    if args.check {
        std::process::exit(run_check_cli());
    }

    let _lock_guard = match acquire_single_instance_lock() {
        Some(f) => f,
        None => {
            if !args.headless && try_wake_existing_instance() {
                println!("[提示] 已唤醒正在运行的主窗口。");
            } else {
                eprintln!(
                    "[提示] 检测到已有实例正在运行（可能驻留在系统托盘或后台守护模式）。如需重启请先退出托盘进程或执行 pkill -f agy-wechat-bridge。"
                );
            }
            return;
        }
    };

    if args.headless {
        std::process::exit(run_headless_daemon());
    }

    #[cfg(target_os = "linux")]
    apply_linux_webkit_workarounds();

    let coordinator = BridgeCoordinator::new();
    let coord_for_setup = coordinator.clone();
    let coord_for_close = coordinator.clone();
    let tray_ready = Arc::new(AtomicBool::new(false));
    let tray_ready_setup = tray_ready.clone();
    let tray_ready_close = tray_ready.clone();

    tauri::Builder::default()
        .manage(AppState { coordinator })
        .setup(move |app| {
            let handle = app.handle().clone();
            let h1 = handle.clone();
            let h2 = handle.clone();
            let h3 = handle.clone();
            coord_for_setup.set_emitters(
                Arc::new(move |line| {
                    let _ = h1.emit("bridge-log", line);
                }),
                Arc::new(move |st| {
                    let _ = h2.emit("bridge-status", st);
                }),
                Arc::new(move |msg| {
                    let _ = h3.emit("bridge-message", msg);
                }),
            );

            // Spawn loopback wake-up listener so relaunching brings the existing window to front
            let wake_handle = handle.clone();
            std::thread::spawn(move || {
                if let Ok(listener) = TcpListener::bind(("127.0.0.1", 0)) {
                    if let Ok(addr) = listener.local_addr() {
                        let _ = fs::write(get_wakeup_port_path(), addr.port().to_string());
                    }
                    for conn in listener.incoming().flatten() {
                        drop(conn);
                        if let Some(win) = wake_handle.get_webview_window("main") {
                            let _ = win.unminimize();
                            let _ = win.show();
                            let _ = win.set_focus();
                        }
                    }
                }
            });

            // Optional System Tray
            if let (Ok(show_i), Ok(quit_i)) = (
                MenuItem::with_id(app, "show", "显示主窗口", true, None::<&str>),
                MenuItem::with_id(app, "quit", "退出程序", true, None::<&str>),
            ) {
                if let Ok(menu) = Menu::with_items(app, &[&show_i, &quit_i]) {
                    let mut builder = TrayIconBuilder::new()
                        .menu(&menu)
                        .tooltip("Antigravity WeChat Bridge")
                        .on_menu_event(|app_h, event| match event.id.as_ref() {
                            "show" => {
                                if let Some(win) = app_h.get_webview_window("main") {
                                    let _ = win.unminimize();
                                    let _ = win.show();
                                    let _ = win.set_focus();
                                }
                            }
                            "quit" => {
                                if let Some(st) = app_h.try_state::<AppState>() {
                                    st.coordinator.stop_bridge();
                                }
                                let _ = fs::remove_file(get_wakeup_port_path());
                                app_h.exit(0);
                            }
                            _ => {}
                        })
                        .on_tray_icon_event(|tray, event| {
                            if let TrayIconEvent::Click {
                                button: MouseButton::Left,
                                button_state: MouseButtonState::Up,
                                ..
                            } = event
                            {
                                if let Some(win) = tray.app_handle().get_webview_window("main") {
                                    let visible = win.is_visible().unwrap_or(true);
                                    if visible {
                                        let _ = win.hide();
                                    } else {
                                        let _ = win.unminimize();
                                        let _ = win.show();
                                        let _ = win.set_focus();
                                    }
                                }
                            }
                        });
                    if let Some(icon) = app.default_window_icon().cloned() {
                        builder = builder.icon(icon);
                    }
                    if builder.build(app).is_ok() {
                        tray_ready_setup.store(true, Ordering::Relaxed);
                    }
                }
            }

            if coord_for_setup.config_mgr.get_bool("general", "enabled", false) {
                let c_auto = coord_for_setup.clone();
                std::thread::spawn(move || {
                    std::thread::sleep(std::time::Duration::from_millis(700));
                    if !c_auto.is_running.load(std::sync::atomic::Ordering::Relaxed) {
                        let _ = c_auto.start_bridge();
                    }
                });
            }
            Ok(())
        })
        .on_window_event(move |window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                let platform = detect_platform();
                let bridge_running = coord_for_close.is_running.load(Ordering::Relaxed);
                if tray_ready_close.load(Ordering::Relaxed) && !platform.has_tray_caveat && bridge_running {
                    api.prevent_close();
                    let _ = window.hide();
                } else {
                    coord_for_close.stop_bridge();
                    let _ = fs::remove_file(get_wakeup_port_path());
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            commands::get_runtime_paths_info,
            commands::get_platform_info,
            commands::get_bridge_status,
            commands::get_logs,
            commands::get_messages_history,
            commands::start_bridge,
            commands::stop_bridge,
            commands::get_config,
            commands::set_config_value,
            commands::update_config_section,
            commands::get_personas,
            commands::get_sessions,
            commands::reset_session,
            commands::bind_session,
            commands::delete_session,
            commands::list_profiles,
            commands::save_profile,
            commands::delete_profile,
            commands::list_memories,
            commands::save_memory,
            commands::delete_memory,
            commands::list_todos,
            commands::save_todo,
            commands::delete_todo,
            commands::list_wechat_chats,
            commands::run_env_check,
            commands::test_send_wechat,
            commands::test_meme_query,
            commands::get_meme_emotions,
            commands::test_agy_cli,
            commands::import_sqlcipher_keys,
            commands::extract_sqlcipher_keys,
            commands::restart_wechat_clean,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}
