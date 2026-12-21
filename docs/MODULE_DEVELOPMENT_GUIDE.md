# 模块开发规范

以**同一规则 ID、一个计算入口、前后端独立目录**为原则。新增看盘规则优先复用已有扫描和展示链路，而不是再建页面、数据库或定时器。

## 工作树与数据边界

| 位置 | 维护范围 |
| --- | --- |
| `US_stock_screener`（`main`） | 行情、看盘规则、GUI、HTTP/WS/MCP、通知和汇丰本机记录；不在看盘请求中训练模型。 |
| `US_stock_screener-model`（`feature/trading-model`） | 数仓、因果特征、策略训练、回测、模拟账本和归档；不读取或改写汇丰交易和持仓。 |
| `~/.us_stock_screener/registry/` | 共享量化运行态：数仓、Parquet 缓存、权重、清单镜像与模拟账本。可用 `QUANT_REGISTRY_DIR` 指定隔离目录；`QUANT_MANIFESTS_DIR` 仅覆盖仓库清单目录。 |

源码、轻量清单与可复现测试可以提交；新增 `.duckdb`、`.sqlite`、`model.txt`、`.parquet` 和本地 `backend/data/` 运行态文件不得入 Git。不要为整理规范而删除已有数据或覆盖用户改动；测试使用独立目录，不使用真实凭证、生产配置或共享账本。

## 新增规则：五步流程

### 1. 定义规则与验收测试

选择稳定的 `snake_case` `rule_id`，同时用于后端注册、配置、事件及前端目录。先写测试，锁定输入周期、触发条件、缺数与未收盘行为；使用隔离 SQLite、冻结时钟、模拟行情响应，不依赖外网。新实验规则默认关闭。

### 2. 实现并注册后端规则

新增 `backend/app/watch_rules/<rule_id>/`，包含 `__init__.py` 和 `rule.py`。遵循 [WatchRuleHandler](../backend/app/watch_rules/base.py) 约定：`definition` 描述版本和参数，`normalize` 校验并补齐配置，`intervals` 声明所需周期，`evaluate` 接收已经按时间裁切的行情并返回命中或 `None`。在 [registry.py](../backend/app/watch_rules/registry.py) 的 `RULES` 显式注册。不扫描目录自动加载插件，不在规则内取行情、写库、外发或下单。

### 3. 复用存储与通信

`WatchRuleEngine` 统一读取配置、确定标的、合并行情请求并调用规则。通用配置与事件使用 SQLite 的 `watch_rule_configs` / `watch_rule_events`。

| 接口 | 用途 |
| --- | --- |
| `GET /api/watch-rules` | 列出规则定义及当前配置。 |
| `PUT /api/watch-rules/{rule_id}` | 校验并保存指定规则配置。 |
| `POST /api/watch-rules/{rule_id}/scan` | 无事件副作用的试扫（支持传入可选 `draft_config` 预览未保存草稿）。 |
| `POST /api/watch-rules/scan-batch` | 多规则共享切片批量试扫与共振排序，不写入触发历史。 |
| `GET /api/watch-rules/events` | 读取本机触发历史。 |
| `QuoteUpdate.rule_events` | 有看盘连接时，由独立约 60 秒扫描循环写入和推送新增事件；无新增时不重复推送历史。 |
| `screener_list_watch_rules`、`screener_scan_watch_rules` | HTTP MCP 与 Stdio MCP 的只读规则工具；Stdio 通过 `/api/mcp/watch-rules` 和 `/api/mcp/watch-rules/scan` 桥接。本体与 REST、WS 共用后端规则逻辑。 |

新增或调整 MCP 工具时，同步更新 [mcp_server.py](../backend/app/mcp_server.py)、[mcp_stdio.py](../backend/app/mcp_stdio.py) 和 [test_mcp_parity.py](../backend/tests/test_mcp_parity.py)。不要在传输层复制规则算法。

### 4. 按规则组织 GUI

新增 `frontend/src/rules/<rule_id>/`，以 `index.ts` 导出模块，在 `ConfigPanel.tsx` 管理规则专属参数，在 `HitCard.tsx` 解释命中的行情来源、时间及条件。使用同 ID 在 [registry.tsx](../frontend/src/rules/registry.tsx) 注册；没有专属模块时用 `GenericConfig` / `GenericHit`。页面级的启停、试扫、历史和看盘跳转仍由公共组件负责；前端不重算交易逻辑。

### 5. 回归与文档同步

在 [test_watch_rules.py](../backend/tests/test_watch_rules.py) 覆盖收盘边界、配置校验、重启持久化、扫不到和重复事件等情况。涉及共享指标时回归知行双线和均线预判，涉及量化读接口时回归模型 API。按[主线 README](../README.md#常用测试与构建命令)运行测试和构建。手工验收逐项检查规则启停、参数保存、关闭时试扫、历史、横幅及标的跳转；不能以构建成功代替。同步更新 README 的目录映射、默认状态和已知限制。

## 规则硬性约束

- **收盘与快照。** `filter_completed_candles` 用 `now` 与 `observed_at_ts` 中较早的时点裁切。真实数据缺快照时间、周期之间来源混用或真实模式回退 Mock 时拒绝评估。日线按美东 16:00 名义收盘，兼容 UTC 午夜日期标签，尚无完整节假日与提前收市日历；真实非日线保留美东工作日常规时段标签。禁止让未来柱参与当时的决策；例如枢轴须等右侧确认柱收盘后才可见。
- **试扫与实时。** 明确指定 `rule_id` 可对关闭规则试扫；它不落事件表、不外发。显式 Mock 可试扫，不产出扩展实时事件。`scope='all'` 是自选与正持仓并集，去重后最多 50 只；不代表全市场。
- **幂等与版本。** 事件键为 `(rule_id, version, symbol, interval, closed_ts, stage)`，冷却按 `(rule_id, symbol, stage)` 和 `cooldown_minutes` 执行。改变计算口径、触发阶段语义或其他影响解释的行为时递增规则 `version`，保留旧事件口径，不重写历史。
- **既有监控的例外。** `defense_lines` 只读写 `notification_settings.defense_lines`，不双写 `watch_rule_configs`；既有 Ras 自动告警不迁移，也不在 `WatchRuleEngine.live_events()` 重复触发。
- **并发快照保护。** `WatchRuleEngine` 在扫描开始时为每条规则计算 `config_digest` 快照指纹；`live_events()` 落库前同时校验 `enabled` 与指纹未变化，丢弃扫描途中参数或范围被修改的陈旧命中。
- **操作边界。** 扩展命中只在本机展示。禁止接入未授权的 Ras 外发、操作汇丰网银或凭证、自动下单。参考价位不能当作实际成交价格，历史结果不能当作收益承诺。

## 模型模块变更

模型研究使用独立 `v0.x.y` 版本号，可附目标/方案后缀；新训练必须用未占用版本。清单双写仓库轻量清单和共享镜像，不覆盖已归档权重或擅自切换默认版本。Train / Val / Holdout 按交易日日历和标签终点隔离；训练内部 Walk-Forward 保留 5 个交易日 Embargo。阈值在校准区间确定，不能用历史留出来选模型或调参。同步、训练、风险配置与版本表见同级模型工作树的 [README.md](../../US_stock_screener-model/README.md)（需检出该工作树）。
