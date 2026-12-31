# 应用说明：engulfing_boundary v3

空间已实现、项目待实现接入。verdict=insufficient_data，状态 candidate，不建议作为正式进攻规则启用；如接入项目，应默认关闭、实验观察。

本地开发建议：
1. 在 worktree 中新建 backend/app/watch_rules/engulfing_boundary/（__init__.py + rule.py，遵循 WatchRuleHandler 契约，default_enabled=False）。
2. 在 backend/app/watch_rules/registry.py 注册；前端 frontend/src/rules/engulfing_boundary/ 或复用 GenericConfig/SignalHitCard，并在 registry.tsx 注册。
3. 进攻规则接入 backend/app/rule_replay.py 时复用同一信号函数，避免定义漂移。
4. 在本机 DuckDB 数仓复跑 all25/core13，与本报告对照；量比阈值需按本机量口径重标定。
5. 补测试：未收盘不触发、前缀一致性、确认作废、跳空止损、参数校验、注册完整性。
