# 仓库工程规范（`agy-wechat-bridge`）

- **目录结构规范**：
  - `src/`：全部业务源码（`src/app.py`、`src/core/`、`src/bridge/`、`src/ui/`、`src/assets/`）与只读预设模板（`src/templates/personas.json`）。
  - `tests/`：自动化测试套件（`tests/test_suite.py`、`tests/test_cross_platform.py`）。
  - `scripts/`：本地开发辅助脚本（`scripts/run.bat`、`scripts/setup_runtime.bat`）。
  - `packaging/`：跨平台 PyInstaller 打包配置、Docker 基线镜像、`.deb` 与 `PKGBUILD` 模板。
  - `release/`：最终可交付产物输出目录（`release/windows/`、`release/linux/`），二进制产物经 `.gitignore` 忽略不入库。
  - `runtime/`：开发期源码运行自动落盘的数据目录（`config/`、`data/`、`memes/`、`GEMINI.md`、`bridge.log`），已加入 `.gitignore`。
- **内置 Python 运行时**：运行测试、语法检查和 Windows 打包脚本时，统一使用项目自带的 `.\python\python.exe`（Python 3.11 + PySide6），不要依赖系统全局 Python。
- **`GEMINI.md` 归属权**：`GEMINI.md` 位于运行数据目录 `<data_dir>/GEMINI.md`（源码开发态为 `runtime/GEMINI.md`），由 `src/core/config_manager.py` 的 `sync_gemini_md()` 在自定义人设或覆盖名称时动态生成。严禁将开发工程规范写入 `GEMINI.md`，开发规范统一沉淀在 `AGENTS.md` 或 `.agents/` 目录中。
- **无头 GUI 验收防挂起**：由于 `runtime/config/config.json` 可能开启 `general.enabled: true`，在 `QT_QPA_PLATFORM=offscreen` 下实例化并显示 `MainWindow` 会在 600ms 后触发 `_auto_start_bridge()` 导致测试挂起。编写无头渲染或冒烟脚本时，必须先桩掉 `MainWindow._auto_start_bridge = lambda self: None`。
- **PySide6 玻璃拟态 UI 硬约束**：
  - 严禁给 `GlassPanel`（`src/ui/effects.py`）挂载 `QGraphicsDropShadowEffect`，否则会与 `AnimatedStackedWidget` 的 `QGraphicsOpacityEffect` 发生渲染冲突；面板阴影与高光统一依赖 `GlassPanel` 的纯 `QPainter` 三层方向光绘制。
  - Qt QSS 中避免写 `border-radius: 999px`（圆角半径超过控件半高时 Qt 可能渲染异常），胶囊按钮必须改用显式半高圆角（例如 `38px` 高按钮使用 `19px`）。
  - 单个视图内最多只保留一个香槟金（`#e4b863`）主 CTA 按钮，严禁使用紫粉 AI 渐变背景。
- **交付产物洁净约束**：执行 `packaging/build_windows.ps1` 或 `packaging/build_linux.sh` 时，严禁将本地 `runtime/` 下的实盘 `config.json`、`sessions.json`、`data/`、`GEMINI.md`、`memes/` 或 `*.log` 打入 `release/`。
