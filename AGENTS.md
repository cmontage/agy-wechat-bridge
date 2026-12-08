# 仓库工程规范（`agy-wechat-bridge`）

- **技术架构**：项目已切换为 **Tauri v2 + 纯 Rust 原生后端 + React 19 + TypeScript + Tailwind CSS v4**（零 Python 依赖；原 Python 版本归档在 `legacy-python` 分支）。
- **目录结构规范**：
  - `src/`：React 19 + TypeScript 前端界面（夜色光学玻璃 6 大视图）。
  - `src-tauri/`：纯 Rust 核心业务引擎、SQLCipher 4 引擎、Windows/Linux 原生后台、Tauri 命令与内置模板 `src-tauri/templates/personas.json`。
  - `packaging/`：跨平台构建脚本（`build_windows.ps1`、`build_linux.sh`）、`.desktop` 与 `systemd` 单元模板。
  - `release/`：最终可交付产物输出目录（`release/windows/`、`release/linux/`），二进制产物经 `.gitignore` 忽略不入库。
  - `runtime/`：开发期运行态数据目录（`config/`、`data/`、`memes/`、`GEMINI.md`、`bridge.log`），与源码和 `release/` 彻底隔离。
- **`GEMINI.md` 归属权**：`GEMINI.md` 位于运行数据目录 `<data_dir>/GEMINI.md`（源码开发态为 `runtime/GEMINI.md`），由 `src-tauri/src/core/config_manager.py`（现 `config_manager.rs`）在自定义人设或覆盖名称时动态生成。严禁将开发工程规范写入 `GEMINI.md`。
- **夜色光学玻璃 UI 规范**：
  - 保持 `#060a13` / `#0b1322` 深色底板 + 径向柔光斑 + 原生 CSS `backdrop-filter` 玻璃面板。
  - 单视图最多保留一个香槟金（`#e4b863`）主 CTA 按钮，严禁使用紫粉 AI 渐变背景。
- **交付产物洁净约束**：执行打包脚本时，严禁将本地 `runtime/` 下的实盘 `config.json`、`sessions.json`、`data/`、`GEMINI.md`、`memes/` 或 `*.log` 打入 `release/`。
