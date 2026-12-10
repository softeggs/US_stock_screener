# 项目集成说明

扩展使用 Edge Manifest V3，适用于 macOS/Windows 上的 Edge。安装步骤和权限说明见 `edge-extension/README.md`。

- 目标页面：`https://investments4.personal-banking.hsbc.com.hk/stb/zh-hk/portfolio`
- 默认每 60 秒检查；仅检查该汇丰投资平台域名。
- 读取可见持仓列表，变化后由用户确认同步；同步为非全量 upsert，避免删除分页或未加载数据。
- 会话过期则跳过仓位处理；仅在登录路径有明确过期状态时报告 `expired`，即将超时提醒报告 `unknown`。
- 状态超过 3 分钟未更新时，MCP 与看盘 UI 显示 `unknown`。
- 启用扩展前应停用旧 Tampermonkey 汇丰同步脚本。

开发者模式安装：Edge 打开 `edge://extensions` → 开启 Developer mode → Load unpacked → 选择 `edge-extension`。扩展解析与定时检查需本机看盘服务运行在 `127.0.0.1:8000`。
