# 美股量化模型实验室

本工作树（`feature/trading-model`）负责历史行情、训练、回测与模拟决策，不执行实盘交易。桌面看盘、规则提示及汇丰同步由同级 `US_stock_screener`（`main`）维护，参见[模块开发规范](../US_stock_screener/docs/MODULE_DEVELOPMENT_GUIDE.md)（需同时检出主线工作树）。入场三要素尚未纳入模型策略或特征。

## 模块地图

| 模块 | 职责 |
| --- | --- |
| [cli.py](trading_model_lab/cli.py)、[config.py](trading_model_lab/config.py) | `sync` / `train` 命令、标的池和共享路径。 |
| [warehouse.py](trading_model_lab/warehouse.py)、[data_providers.py](trading_model_lab/data_providers.py) | 行情来源、DuckDB 入库与 Parquet 缓存。 |
| [time_alignment.py](trading_model_lab/time_alignment.py)、[features.py](trading_model_lab/features.py)、[indicators.py](trading_model_lab/indicators.py)、[regime.py](trading_model_lab/regime.py) | 点时数据对齐、特征、技术指标与大盘宏观门控。 |
| [strategies.py](trading_model_lab/strategies.py)、[risk.py](trading_model_lab/risk.py) | S1～S5 白盒先验、退出配置和风险限制。 |
| [trainer.py](trading_model_lab/trainer.py)、[models.py](trading_model_lab/models.py) | 元标签、时序验证、独立阈值校准和模型推断。 |
| [simulator.py](trading_model_lab/simulator.py)、[ledger.py](trading_model_lab/ledger.py) | 回测、虚拟持仓及本地模拟账本，不读写真实订单。 |
| [evidence.py](trading_model_lab/evidence.py)、[composite.py](trading_model_lab/composite.py) | 回测数据/权重 SHA-256 指纹与自动前视抽检、跨策略排名归一与退出信号来源投影（防幽灵平仓）。 |
| [registry.py](trading_model_lab/registry.py)、[sync_registry.py](trading_model_lab/sync_registry.py)、[model_manifests/](model_manifests/) | 注册与分发模型清单；仓库仅归档轻量元数据。 |

## 共享运行态

默认根目录 `~/.us_stock_screener/registry/`；要隔离实验或测试，设置 `QUANT_REGISTRY_DIR` 为单独目录。`QUANT_MANIFESTS_DIR` 覆盖仓库侧清单目录，不改变共享权重目录。

| 运行态路径 | 内容 |
| --- | --- |
| `market_warehouse.duckdb`、`market_cache/` | 历史行情和 Parquet 分区缓存。 |
| `weights/<version>/model.txt` | 模型权重。 |
| `manifests/<version>/` | 共享清单镜像。 |
| `simulation_ledger.sqlite` | 回测和模拟账本，与汇丰仓位、订单隔离。 |

归档时用 `v0.x.y` 加可读方案后缀，并将 `manifest.json`、`params.json`、`eval_summary.json` 保存到仓库和共享镜像。已归档的轻量 LightGBM 文本权重（`model_manifests/*/model.txt`，约 70 KB）已随仓库追踪，其他设备 clone 后缺失本机 `registry/weights/` 时会自动回退读取仓库权重（本机 `registry/weights/` 仍优先）。**不覆盖旧权重，不自动切换默认模型。** 不将新增 `.duckdb`、`.sqlite`、`.parquet` 或仓库外散落的 `model.txt`、本机配置、凭证入 Git。

## 同步与训练

示例从模型工作树根目录运行，使用已准备的主线 Python 3.12 虚拟环境。若缺实验室依赖，先执行 `../US_stock_screener/backend/.venv/bin/python -m pip install -e .`，依赖声明见 [pyproject.toml](pyproject.toml)。

```sh
# 按核心池增量同步已有数仓
../US_stock_screener/backend/.venv/bin/python -m trading_model_lab.cli sync --universe core
# 限定标的；--symbols 优先于 --universe
../US_stock_screener/backend/.venv/bin/python -m trading_model_lab.cli sync --symbols NVDA AMD
# 显式历史回补，范围较大，结果受上游权限与保留期限制
../US_stock_screener/backend/.venv/bin/python -m trading_model_lab.cli sync --universe all --full
```

> [!WARNING]
> `train` 必须显式指定未占用的 `--version`。CLI 默认值 `v0.2.0-lgbm-tech-oos` 已归档，不要照抄默认值重训。运行前检查仓库清单、共享清单和权重目录均无该版本。

```sh
# 将占位后缀替换为本次唯一的实验标识；日期仅示范协议
../US_stock_screener/backend/.venv/bin/python -m trading_model_lab.cli train \
  --version 'v0.4.0-lgbm-<唯一实验标识>' --interval 15m --universe all \
  --strategies S1,S4,S5 --pure-signals-only --exit-v2 --threshold 0.52 \
  --train-end 2025-09-30 --val-start 2025-10-08 --val-end 2026-03-31 \
  --holdout-start 2026-04-08
```

- `--interval` 支持 `5m` / `15m`；`--universe` 支持 `all` / `core`；`--strategies` 接受逗号分隔的简写或完整 ID。
- `--pure-signals-only` 默认生效；`--exit-v2` 选择 V2 退出配置。`--threshold` 是独立验证集无法校准时的回退值，不代表策略达标。
- `--train-end`、`--val-start`、`--val-end`、`--holdout-start` 定义日历边界。`train` 生成模型归档，不等于已经执行历史留出回测。

## 风险退出与时间切分

- `EXIT_PROFILE_V2`：执行周期止损系数 `sl_atr_mult=2.4`、目标系数 `tp_atr_mult=3.6`、小时 ATR 系数 `atr_1h_mult=1.15`、持有上限 `max_hold_bars=48`、止损比例上限 `max_stop_pct=0.065`。按归档选择对应退出口径，不跨版本替换。
- 用决策时已收盘且当时可见的 K 线对齐多周期特征；不能用当日未收盘日线，也不能用后见数据回填决策时点。当前元标签与模拟退出不完全等价：元标签用下一执行柱开盘和静态三栏，遇同柱止盈止损先计止损；独立回测须用约定的模拟退出和成本口径。
- Train / Val / Holdout 按交易日日历划段，决策时间与标签终点均须落在所属区间，剔除跨界样本。训练内部 Walk-Forward 留 5 个交易日 Embargo。只用 Val 校准阈值；先冻结参数和验收门槛，达标才运行历史留出，不能看过留出后回头调参。

## 版本清单

### 内置白盒（无需权重）

| 版本 | 特征数 | 策略及退出 |
| --- | ---: | --- |
| `v0.0.0-rule-baseline` | 28 | S1～S5，既有默认白盒基线。 |
| `v0.0.2-rule-v2` | 34 | S1～S5，V2 退出。 |
| `v0.0.3-rule-core-v2` | 34 | S1/S4/S5，V2 退出。 |
| `v0.0.4-rule-s5-v2` | 34 | 仅 S5，V2 退出。 |
| `v0.0.5-rule-lightweight-3p` | 34 | 1h S6/S7，3%/6%/70% 三参数追踪止损（纯白盒双核基线）。 |

当前未注册 `v0.0.1`。

### 已归档 LightGBM（均非默认）

| 版本 | 特征数 | 策略 | 评估摘要 |
| --- | ---: | --- | --- |
| [v0.1.0-lgbm-tech-v1](model_manifests/v0.1.0-lgbm-tech-v1/manifest.json) | 28 | S1～S5 | 旧协议 Walk-Forward OOS AUC 0.5011。 |
| [v0.2.0-lgbm-tech-oos](model_manifests/v0.2.0-lgbm-tech-oos/manifest.json) | 34 | S1～S5 | Walk-Forward 折均 AUC 0.5047，Val AUC 0.4940，校准未找到正期望阈值。 |
| [v0.2.1-lgbm-core-oos](model_manifests/v0.2.1-lgbm-core-oos/manifest.json) | 34 | S1/S4/S5 | Walk-Forward 折均 AUC 0.5059，Val AUC 0.5034。 |
| [v0.3.0-lgbm-s5-oos](model_manifests/v0.3.0-lgbm-s5-oos/manifest.json) | 34 | 仅 S5 | Walk-Forward 折均 AUC 0.5461，Val AUC 0.5307；两项均未过 V0.3-A 门槛。 |
| [v0.4.0-lgbm-lightweight-3p-oos](model_manifests/v0.4.0-lgbm-lightweight-3p-oos/manifest.json) | 34 | 1h S6/S7（3p） | Train 410 / Val 40，Walk-Forward OOS AUC 0.4973（折均 0.5420），Val AUC 0.5188，校准 `no_positive_ev_threshold`；5 棵树理论最大概率 0.4804 < 0.50 回退阈值，研发段与独立验证段回测均 0 成交，未跑赢 `v0.0.5-rule-lightweight-3p`。 |

V0.3-A 未进入本轮历史留出回测，V0.3-B 尚未实现；这不影响早期版本已有的历史留出记录。归档仅表示可复现和可比较，不代表模型通过验收或具有实盘收益。

## 本地测试

```sh
./backend/.venv/bin/python -m pytest -v trading_model_lab/tests
```

使用隔离路径与固定时序样本验证，不向共享账本写入、不运行实盘。涉及主线展示或 MCP 契约的改动，还需按[主线 README](../README.md#常用测试与构建命令)回归看盘接口和构建。

## 行情数仓快照导出与校验（跨端 / Muse 同步）

> [!WARNING]
> **只导出行情数仓 `market_warehouse.duckdb`**，严禁打包 `backend/data/screener.db`（含个人汇丰会话日志、持仓与告警）或 `settings.json`。也不要直接将 `.duckdb` 提交进 Git（超过 GitHub 100 MB 单文件限制），或让多台设备挂载网络盘同时写入同一个 DuckDB 文件。

### 1. macOS 导出压缩包与 SHA-256（建议先关闭正在运行的后端/回放）

```sh
SNAP_DATE=$(date +%Y%m%d)
SRC="$HOME/.us_stock_screener/registry/market_warehouse.duckdb"
OUT_DIR="$HOME/Downloads/us_stock_warehouse_export"
mkdir -p "$OUT_DIR"

# 若存在 WAL 日志，先确保没有进程占用并做只读校验后复制打包
test ! -f "${SRC}.wal" || { echo "检测到 .wal 文件，请先停止占用 DuckDB 的进程"; exit 1; }
gzip -c "$SRC" > "$OUT_DIR/market_warehouse-${SNAP_DATE}.duckdb.gz"
shasum -a 256 "$SRC" "$OUT_DIR/market_warehouse-${SNAP_DATE}.duckdb.gz" > "$OUT_DIR/SHA256SUMS-${SNAP_DATE}.txt"
cat "$OUT_DIR/SHA256SUMS-${SNAP_DATE}.txt"
```

可将生成的 `.duckdb.gz` 与 `SHA256SUMS-*.txt` 上传至 **GitHub Release 附件**（单文件上限 2 GB，不污染 Git 历史）或群晖 NAS 共享目录，供 Windows 端 / Muse 对账使用。

### 2. macOS / Linux 解压导入并校验

```sh
SNAP_DATE=20261231
DEST_DIR="$HOME/.us_stock_screener/registry"
mkdir -p "$DEST_DIR"
gzip -dc "market_warehouse-${SNAP_DATE}.duckdb.gz" > "$DEST_DIR/market_warehouse.duckdb"
shasum -a 256 "$DEST_DIR/market_warehouse.duckdb"   # 与 SHA256SUMS 中原始 .duckdb 哈希对比
```

### 3. Windows PowerShell 校验（解压后对比哈希）

```powershell
# 使用 7-Zip 或 tar 解压到 $env:USERPROFILE\.us_stock_screener\registry\market_warehouse.duckdb 后执行：
Get-FileHash "$env:USERPROFILE\.us_stock_screener\registry\market_warehouse.duckdb" -Algorithm SHA256
```

### 4. 可选：为 Muse 轻量验证导出单个 DuckDB 校验摘要

```sh
./backend/.venv/bin/python -c "
import duckdb, pathlib
p = pathlib.Path.home() / '.us_stock_screener/registry/market_warehouse.duckdb'
con = duckdb.connect(str(p), read_only=True)
print('tables:', con.execute('SHOW TABLES').fetchall())
con.close()
"
```
