Winux File Manager
A lightweight, dual-pane file manager built with PySide6 (Qt6). Originally developed as a TUI (terminal user interface) application, now fully ported to a modern GUI with rich features.
一款基于 PySide6 (Qt6) 的轻量级双面板文件管理器。最初作为终端用户界面（TUI）应用开发，现已完整移植为现代化图形界面，功能丰富。
Features / 功能
Dual‑pane browsing​ – Two synchronized panels with keyboard navigation, drag‑adjustable splitter.
Built‑in text editor​ – Syntax highlighting, find & replace, go‑to‑line, undo/redo.
Real‑time file search​ – Filter files instantly while typing, supports recursive global search.
Plain‑text web browser​ – Fetch any URL, convert HTML to clean readable text (no JavaScript).
Package manager frontend​ – Unified interface for winget, choco, scoop, apt, dnf, yum, pacman, brew.
Right‑click context menu​ – Open, open with, rename, copy, cut, paste, delete, properties.
Cross‑panel clipboard​ – Copy/cut between panels with clear visual indicators.
Background tasks​ – File operations run in threads with progress bar and cancel support.
Background log panel​ – Timestamped logs with INFO/WARN/ERROR levels.
Minimalist UI​ – Flat, no emoji, clean gray‑and‑white theme, fully localized in Chinese or English.
双面板浏览​ – 两个同步面板，支持键盘导航、拖拽调整分割器。
内置文本编辑器​ – 语法高亮、查找替换、跳转到行、撤销/重做。
实时文件搜索​ – 输入即过滤，支持递归全局搜索。
纯文本网页浏览器​ – 抓取任意 URL，将 HTML 转换为清晰的纯文本（无 JavaScript）。
包管理器前端​ – 统一接口支持 winget、choco、scoop、apt、dnf、yum、pacman、brew。
右键菜单​ – 打开、打开方式、重命名、复制、剪切、粘贴、删除、属性。
跨面板剪贴板​ – 在面板间复制/剪切，带有清晰的视觉指示。
后台任务​ – 文件操作在线程中执行，带进度条和取消支持。
后台日志面板​ – 带时间戳的日志，支持 INFO/WARN/ERROR 级别。
极简 UI​ – 扁平风格，无表情符号，干净的灰白主题，支持中文或英文界面。
Requirements / 依赖
Python 3.10+
PySide6 >= 6.7
requests
beautifulsoup4
lxml (recommended for better HTML parsing)
Install all dependencies:
