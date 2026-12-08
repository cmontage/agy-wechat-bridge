# Antigravity WeChat Bridge (微信桥接客户端)

让 **Google Antigravity (AGY)** 本地智能体住进你的 **Windows / Linux (Debian / Arch)** 微信：支持接个人号或单独小号。**不注入、不修改微信内存、极低封号风险**。

基于现代 **PySide6** 打造的跨平台独立 GUI 控制台（亦支持 `--headless` 守护运行），具备丰富的人设预设（含「温柔AI搭档」、「贴吧老哥」、「傲娇猫娘（鲸鲸）」、「专业高效管家」、「硬核极客程序员」及自定义人设）、群聊防刷屏、文件传输助手防回环、主人特权与陌生人安全围栏等全套机制。

---

## 项目目录结构

```text
agy-wechat-bridge/
├── src/                    # 核心源码与只读模板
│   ├── app.py              # 统一入口（支持 --headless / --data-dir / --check）
│   ├── core/               # 配置、人设、规则、认知记忆、日记、AGY 驱动、平台与路径解析
│   ├── bridge/             # 跨平台微信抽象 + windows/ 与 linux/ 后端实现
│   ├── ui/                 # PySide6 夜色光学玻璃控制台
│   └── templates/          # 内置只读预设模板 (personas.json)
├── tests/                  # 自动化测试套件 (test_suite.py, test_cross_platform.py)
├── scripts/                # 开发期批处理启动与环境配置脚本
├── packaging/              # 双平台 PyInstaller 打包脚本、Docker、deb 与 PKGBUILD
└── release/                # 最终交付输出目录（windows/ 与 linux/）
```

> 源码运行产生的本地配置、数据库、日志与 `GEMINI.md` 均自动保存在 `runtime/`（已 `.gitignore`），与源码及 `release/` 交付物完全隔离。

---

## 核心特性

- **自动识别 Windows / Linux 方案**：
  - **Windows**：只读解密本地 SQLite 数据库 + 原生 UI Automation (UIA) 静默发送。
  - **Linux（Debian / Arch 等）**：纯 Python `cryptography` 按页解密原生 Linux 微信 4.x SQLCipher 4 数据库 + 自动识别 X11 (`xdotool` + `xclip`) / Wayland (`AT-SPI2` + `wl-copy` + `ydotool/wtype`) 发送，支持渐进式密钥缓存、GUI 一键提权提取与手动导入。
- **双模式运行与智能数据目录**：
  - 默认启动 PySide6 桌面控制台（自动兼容无系统托盘桌面），亦可通过 `--headless` 启动纯命令行守护模式。
  - 绿色解压包读写同级目录；Linux `.deb` / `PKGBUILD` 系统只读安装自动切换至 `~/.local/share/agy-wechat-bridge/`（可通过 `--data-dir` 指定）。
- **聊天人设库与认知记忆**：内置「贴吧老哥」等多款预设，支持热加载、用户画像/长期记忆/TODO 沉淀，以及群聊每日日记（默认保存在 `<data_dir>/data/diary/<日期>/<群名>.md`）。
- **多会话上下文记忆隔离**：自动为每个微信好友/群聊持久化独立的 Antigravity `conversation_id`，支持一键重置或微信内发送 `/new` 清空记忆。

---

## 启动与构建方式

### 1. 源码开发启动
```powershell
# Windows（使用内置 Python 3.11 环境）
.\python\python.exe src\app.py
# 或直接运行：
scripts\run.bat
```

```bash
# Linux 命令行或无头守护启动
python3 src/app.py
python3 src/app.py --headless
python3 src/app.py --check
```

### 2. 打包最终交付二进制（输出至 `release/`）
```powershell
# Windows 打包 -> release/windows/AntigravityWeChatBridge/ 与 .zip
.\packaging\build_windows.ps1
```

```bash
# Linux（推荐通过 Debian 12 容器打包以兼容 Debian / Arch）-> release/linux/
bash packaging/build_linux.sh --docker
```

---

## 自动化测试
```powershell
$env:QT_QPA_PLATFORM='offscreen'
.\python\python.exe tests\test_suite.py
.\python\python.exe tests\test_cross_platform.py
```
