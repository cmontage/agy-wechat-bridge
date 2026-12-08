#[cfg(target_os = "linux")]
pub mod linux_backend;
pub mod meme_manager;
pub mod parsers;
pub mod sqlcipher;
#[cfg(target_os = "windows")]
pub mod windows_backend;
pub mod worker;
