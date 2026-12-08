# Antigravity WeChat Bridge (微信桥接客户端)

基于 **Tauri v2 + 纯 Rust 原生后端 + React 19** 打造的跨平台微信智能体桥接客户端（零 Python 运行时依赖），让 **Google Antigravity (AGY)** 住进你的 **Windows (x86_64 / ARM64)** 或 **Linux (Debian / Ubuntu / Arch x86_64 / ARM64)** 微信。

---

## 核心特性

- **100% 纯 Rust 原生单文件（约 10–25MB，零 Python 依赖）**：
  - 同一个原生二进制默认启动「夜色光学玻璃」桌面 GUI，亦支持 `--headless` 守护运行、`--check` 环境自检与 `--data-dir` 指定数据目录。
- **自动识别 Windows / Linux 方案**：
  - **Windows**：纯 Rust SQLCipher 4 解密 + `ReadProcessMemory` 扫 key + 原生 Win32 窗口/剪贴板收发与防休眠。
  - **Linux**：纯 Rust SQLCipher 4 解密 + 自动识别 X11 (`xdotool`/`xclip`) 与 Wayland (`wl-copy`/`ydotool`/`wtype`)，支持 GUI `pkexec` 提权扫 key 与手动导入。
- **完整业务与数据兼容**：
  - 内置「温柔AI搭档」、「贴吧老哥」、「傲娇猫娘（鲸鲸）」、「专业高效管家」、「硬核极客程序员」及自定义人设。
  - 长期认知记忆（用户画像、长期记忆、TODO）、语录卡片渲染、表情包匹配、群聊复读打断与 `<data_dir>/data/diary/<日期>/<群名>.md` 每日归档。

---

## 下载与安装（GitHub Releases，零套娃直下）

在 [Releases](https://github.com/cmontage/agy-wechat-bridge/releases) 页面直接下载对应平台的单包文件：

- **Windows**：
  - `agy-wechat-bridge-windows-x86_64.zip`
  - `agy-wechat-bridge-windows-arm64.zip`
- **Debian / Ubuntu**：
  - `agy-wechat-bridge-linux-x86_64.deb` (`sudo apt install ./agy-wechat-bridge-linux-x86_64.deb`)
  - `agy-wechat-bridge-linux-arm64.deb` (`sudo apt install ./agy-wechat-bridge-linux-arm64.deb`)
- **Arch Linux / 通用便携**：
  - `agy-wechat-bridge-linux-x86_64.tar.gz`（解压后可直接运行 `./agy-wechat-bridge`，或直接执行 `makepkg -si` 安装系统包）
  - `agy-wechat-bridge-linux-arm64.tar.gz`（适配 `aarch64`）

---

## 本地开发与构建

```powershell
# 安装前端依赖并启动开发窗口
npm install
npm run tauri dev

# 运行 Rust 单元测试
cargo test --manifest-path src-tauri/Cargo.toml

# 构建 Windows 发布包至 release/windows/
.\packaging\build_windows.ps1 -Arch x86_64
```

```bash
# Linux 构建 .deb 与 Arch-ready .tar.gz 至 release/linux/
bash packaging/build_linux.sh
```
