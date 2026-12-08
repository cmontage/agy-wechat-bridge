---
name: night-optical-glass-ui
description: >-
  定义 agy-wechat-bridge 的夜色光学玻璃拟态设计系统、PySide6 组件实现规范与无头离屏渲染验收流程。当在 ui/ 下新建或修改 GUI 视图、弹窗、玻璃卡片或 QSS 样式时使用。
---

# 夜色光学玻璃拟态 UI 指南

修改 `ui/effects.py`、`ui/styles.py`、`ui/main_window.py`、`ui/views/*` 或自定义弹窗时，须遵循以下视觉 Token、PySide6 组件约定与验收步骤。

## 1. 色彩与排版 Token

- **夜景与中性玻璃色板**：
  - **Night Deep (`#060a13`)**：最深一层底色，用于终端/日志内嵌区与模态遮罩。
  - **Night (`#0b1322`)**：默认主画布底色，所有柔光斑均绘制在该层之上。
  - **Night Steel (`#16233a`)**：次级嵌套面板与暗场输入底色。
  - **Moon Steel (`#33517a`)**：结构分隔线、弱描边及底层大光斑光源色之一。
  - **Moonlight (`#7c9cc4`)**：次级说明文字、小标签、图标与辅助高亮。
  - **Glass Fill (`rgba(255, 255, 255, 0.08)`)**：标准玻璃填充保持 `5%`–`12%` 中性半透明白（严禁超过 `15%`），hover 态升至 `rgba(255, 255, 255, 0.14)`。
- **唯一强调色**：
  - **Champagne (`#e4b863`)**：全站唯一强调色，仅用于单页唯一主 CTA 按钮、服务运行中状态高亮与极少数核心焦点数字。
- **字体与层级**：
  - 首选 `Inter`，回退 `SF Pro Display`、`system-ui`、`-apple-system`、`sans-serif`。
  - 字重仅使用 `400`（正文）、`500`（副标题/标签/CTA）、`600`（主标题/关键数字）。
  - 字号体系：`12px`（全大写标签，字距 `0.14em`）、`14px`（正文）、`16px`（大号正文）、`24px`（副标题）、`40px`（标题）、`64px`（展示标题）。

## 2. 圆角与 QSS 安全规范

- 卡片 `24px`、大面板 `28px`–`32px`、常规按钮 `16px`、输入框 `14px`。
- **Qt QSS 胶囊圆角写法**：不要使用 `border-radius: 999px`，改为按控件实际高度的一半显式填写圆角（例如高度 `38px` 的主 CTA 使用 `border-radius: 19px`）。

## 3. PySide6 组件实现模式

1. **背景柔光斑（`NightOpticalCanvas` / `paint_night_optical_backdrop`）**：在 `#0b1322` / `#060a13` 底色上绘制 2–3 个大半径低饱和径向光斑（`#33517a`、`#e4b863`、`#7c9cc4`），确保透明玻璃卡片背后有光影变化可折射。
2. **玻璃卡片（`GlassPanel`，位于 `ui/effects.py`）**：
   - 采用纯 `QPainter` 绘制三层方向光：外层深阴影 `rgba(3,7,18,0.5)`、顶边 1px 白色内高光 `rgba(255,255,255,0.22)`、底边 1px 深色内暗缘 `rgba(2,6,16,0.35)`。
   - 过渡缓动统一使用 `420ms`–`500ms` 的 `QEasingCurve.Type.OutExpo`；严禁对 `GlassPanel` 挂载 `QGraphicsDropShadowEffect`（会与 `AnimatedStackedWidget` 的透明度动画冲突）。
3. **香槟金主 CTA**：每个页面或弹窗最多只放置一个香槟金实心 CTA（深墨文字 `#060a13`），hover 时上浮并带柔和金色光晕。
4. **Glass Input 输入框**：透明或极低透明度底，1px `rgba(255,255,255,0.15)` 描边，`14px` 圆角，Moonlight 占位符，聚焦时描边升至约 40% 白且不改变控件尺寸。
5. **Stat Tile 指标卡**：轻量 `5%` 白填充与 `16px` 圆角，上方 `12px` Moonlight 大写标签，下方 `40px` `600` 字重白色数字。

## 4. 明确禁忌

- 严禁使用紫粉 AI 渐变背景（如 `#667eea`、`#764ba2`、`#f093fb`）。
- 严禁在无光斑的纯色底上叠加玻璃面板，或给玻璃卡片本身上色变成实心色块。
- 严禁使用 `100ms`–`150ms` 的生硬快切动画。

## 5. 验收步骤

每次修改 UI 后依次执行单元测试与离屏视觉校验：

```powershell
.\python\python.exe _test_suite.py
```

在 `QT_QPA_PLATFORM=offscreen` 下启动界面验证脚本（务必先桩掉 `MainWindow._auto_start_bridge = lambda self: None`），检查桌面尺寸 `(1120, 740)` 与窄屏尺寸 `(940, 600)` 下的全部 6 个主视图，以及 `ChatPickerDialog`、`MemoryEditDialog`、`TodoEditDialog` 弹窗，确认 Qt paint/QSS 警告数量为 0。
