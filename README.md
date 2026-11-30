# `riela.ippure` v2 — 岛仔 IPPure 实时纯净度插件

支持通用多目标出口（`direct` / `proxy` 含 HTTP & SOCKS5 / `probe_exe`）、Clash 自动切换纯净 IP 引擎、零依赖本地配置控制台（`http://127.0.0.1:18766/`）与本机时区显示。

## Windows 快速开始

从仓库根目录运行（Python 3.10 或更新版本；守护程序只依赖标准库）：

```powershell
python ippure/scripts/run_daemon.py
```

打开 `http://127.0.0.1:18766/` 配置监测目标。将 `ippure/plugin/plugin.json` 导入岛仔，授权只读数据源 `http://127.0.0.1:18766/api/daozai/snapshot`。启用的出口会向 IPPure 查询；本机显示 IP 掩码并不会向该服务隐藏出口 IP。

仅「灯塔」目标需要 Windows 探针。仓库只跟踪 Rust 源码；装有 Rust 工具链时，在仓库根目录运行 `./ippure/probe/build_windows.ps1`，产物为 `ippure/dist/ippure-lighthouse-probe.exe`。不使用探针时，在控制台停用「灯塔」即可。

## 核心能力

- **多目标去定制化（`targets[]`）**：首次启动自动将 v1 配置无损迁移至 `%LOCALAPPDATA%\daozai-ippure\config.json`（默认预设：灯塔 · Clash · 本机），支持任意增删改排序、独立开关「启用」「上岛」「Clash 联动」。
- **纯标准库 SOCKS5 + HTTP 代理**：无需安装 `PySocks`，零新增依赖。
- **Clash 自动优选纯净 IP**：单策略组作用域、单轮最多试探 5 节点、30 分钟脏节点冷却池、429 熔断与最低分回滚、10 分钟全局冷却、5 分钟手动切换宽限期与优选期静默单条汇总通知。
- **零依赖本地控制台**：浏览器打开 `http://127.0.0.1:18766/` 即可管理所有条目与 Clash 优选；运行 `python ippure/scripts/create_console_shortcut.py` 可生成桌面 `.url` 快捷方式。
- **岛仔自适应 UI 与时区根治**：顶部常驻纯数字最多 5 条；详情页 1–3 条大卡片、4–6 条紧凑双行、>6 条上岛优先取前 6；后端输出本机时区 `updated_at_local` 绕开 QuickJS UTC+0 偏差。
