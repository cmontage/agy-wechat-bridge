# 最终交付输出目录 (`release/`)

本目录用于集中存放跨平台编译打包后的最终可交付产物：

- `windows/`
  - `AntigravityWeChatBridge/`：Windows PyInstaller `onedir` 便携目录（直接运行 `AntigravityWeChatBridge.exe`）
  - `AntigravityWeChatBridge-windows-x64.zip`：Windows 分发压缩包
- `linux/`
  - `agy-wechat-bridge/`：Linux PyInstaller `onedir` 便携目录
  - `AntigravityWeChatBridge-linux-x64.tar.gz`：Linux 通用便携压缩包（Debian 12 glibc 2.36 基线构建）
  - `agy-wechat-bridge_<version>_amd64.deb`：Debian / Ubuntu 安装包

> 二进制构建产物体积较大，默认通过 `.gitignore` 忽略入库；本机可通过 `packaging/build_windows.ps1` 或 `packaging/build_linux.sh` 重新生成，或由 GitHub Actions 自动产出。
