# 最终交付输出目录 (`release/`)

本目录用于集中存放 **Tauri v2 + 纯 Rust** 编译打包后的 6 平台最终可交付产物（零 Python 依赖，统一前缀 `agy-wechat-bridge`）：

- `windows/`
  - `agy-wechat-bridge-windows-x86_64.zip`
  - `agy-wechat-bridge-windows-arm64.zip`
- `linux/`
  - `agy-wechat-bridge-linux-x86_64.deb`（Debian 12+ / Ubuntu `amd64`）
  - `agy-wechat-bridge-linux-arm64.deb`（Debian / Ubuntu `arm64`）
  - `agy-wechat-bridge-linux-x86_64.tar.gz`（通用便携 + 内置 Arch `PKGBUILD` / `.desktop` / `systemd` 服务）
  - `agy-wechat-bridge-linux-arm64.tar.gz`（通用便携 + 内置 Arch ARM `PKGBUILD` / `.desktop` / `systemd` 服务）

> 二进制构建产物体积经 `.gitignore` 忽略不入库；推送 `main` 会自动更新 GitHub Releases `latest` 预发布直链下载这 6 个裸文件（无嵌套 zip）。
